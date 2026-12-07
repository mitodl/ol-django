import logging
import operator
from collections.abc import Callable
from functools import reduce

from django.contrib.auth import get_user_model
from django.core.exceptions import FieldError, ValidationError
from django.db.models import Model, Q
from mitol.scim.parser import Filters, TermType
from pyparsing import ParseBaseException, ParseResults

logger = logging.getLogger(__name__)


class FilterQuery:
    """Filters for users"""

    model_cls: type[Model]

    attr_map: dict[tuple[str, str | None], tuple[str, ...]]

    related_selects: list[str] = []

    dj_op_mapping = {
        "eq": "exact",
        "ne": "exact",
        "gt": "gt",
        "ge": "gte",
        "lt": "lt",
        "le": "lte",
        "pr": "isnull",
        "co": "contains",
        "sw": "startswith",
        "ew": "endswith",
    }

    dj_negated_ops = ("ne", "pr")

    dj_op_mapping_per_field_overrides: dict[tuple[str, str | None], dict[str, str]] = {}

    @classmethod
    def _filter_expr(cls, parsed: ParseResults) -> Q:
        if parsed is None:
            msg = "Expected a filter, got: None"
            raise ValueError(msg)

        if parsed.term_type == TermType.attr_expr:
            return cls._attr_expr(parsed)

        msg = f"Unsupported term type: {parsed.term_type}"
        raise ValueError(msg)

    @classmethod
    def _attr_expr(cls, parsed: ParseResults) -> Q:
        scim_keys = (parsed.attr_name, parsed.sub_attr)

        field_op_overrides = cls.dj_op_mapping_per_field_overrides.get(scim_keys, {})

        op_name = parsed.comparison_operator.lower()
        dj_op = field_op_overrides.get(op_name, cls.dj_op_mapping[op_name])

        path_parts = list(
            filter(
                lambda part: part is not None,
                (
                    *cls.attr_map.get(scim_keys, scim_keys),
                    dj_op,
                ),
            )
        )
        path = "__".join(path_parts)

        q = Q(**{path: parsed.value})

        if parsed.comparison_operator in cls.dj_negated_ops:
            q = ~q

        return q

    @classmethod
    def _filters(cls, parsed: ParseResults) -> Q:
        """
        Combine a chain of filter expressions joined by and/or.

        RFC 7644 3.4.2.2 binds "and" tighter than "or", so the chain is an OR
        of AND groups. Built that way, the Q() stays two levels deep however
        long the chain is. Folding it left to right instead nested one level
        per change of operator, which overflowed Django's recursion in
        Query._add_q.
        """
        parsed_iter = iter(parsed)
        or_groups = [[cls._filter_expr(next(parsed_iter))]]

        for logical_op, filter_expr in zip(parsed_iter, parsed_iter, strict=True):
            q = cls._filter_expr(filter_expr)
            if cls._logical_op(logical_op) is operator.and_:
                or_groups[-1].append(q)
            else:
                or_groups.append([q])

        return reduce(operator.or_, (reduce(operator.and_, qs) for qs in or_groups))

    @classmethod
    def _logical_op(cls, parsed: ParseResults) -> Callable[[Q, Q], Q] | None:
        """Convert a defined operator to the corresponding bitwise operator"""
        if parsed is None:
            return None

        if parsed.logical_operator.lower() == "and":
            return operator.and_
        elif parsed.logical_operator.lower() == "or":
            return operator.or_
        else:
            msg = f"Unexpected operator: {parsed.operator}"
            raise ValueError(msg)

    @classmethod
    def search(cls, filter_query, request=None):  # noqa: ARG003
        """
        Create a search query.

        :raises ValueError: if the filter can't be parsed, names an attribute
            the model has no field for, or compares one with a value its field
            can't hold, which the search views return as a 400
        """
        try:
            parsed = Filters.parse_string(filter_query, parse_all=True)
        except ParseBaseException as exc:
            # pyparsing's message can be a repr of the grammar it expected,
            # which tells a client nothing, so report only where parsing stopped
            msg = f"Unable to parse filter at char {exc.loc}"
            raise ValueError(msg) from exc
        except RecursionError as exc:
            # nested "not (" or valuePath brackets recurse several frames per level
            msg = "Unable to parse filter: nested too deeply"
            raise ValueError(msg) from exc

        users = cls.model_cls.objects.select_related(*cls.related_selects)
        try:
            return users.filter(cls._filters(parsed))
        except FieldError as exc:
            # an attribute missing from attr_map is passed through as a field
            # name (which is how `id eq` works), so one the model lacks lands
            # here, and so does a typo in a subclass's attr_map: log it so the
            # second doesn't hide behind a 400
            logger.warning("SCIM filter names no model field", exc_info=True)
            msg = "Unable to filter: unknown attribute"
            raise ValueError(msg) from exc
        except ValidationError as exc:
            # e.g. `active eq "maybe"`, which a BooleanField can't hold
            msg = f"Unable to filter: invalid value: {'; '.join(exc.messages)}"
            raise ValueError(msg) from exc


class UserFilterQuery(FilterQuery):
    """FilterQuery for User"""

    attr_map: dict[tuple[str, str | None], tuple[str, ...]] = {
        ("userName", None): ("username",),
        ("emails", "value"): ("email",),
        ("emails", None): ("email",),
        ("active", None): ("is_active",),
        ("name", "givenName"): ("first_name",),
        ("name", "familyName"): ("last_name",),
    }

    related_selects = []

    dj_op_mapping_per_field_overrides = {
        ("emails", "value"): {
            "eq": "iexact",
            "ne": "iexact",
            "co": "contains",
            "sw": "startswith",
            "ew": "endswith",
        },
        ("emails", None): {
            "eq": "iexact",
            "ne": "iexact",
            "co": "contains",
            "sw": "startswith",
            "ew": "endswith",
        },
    }

    model_cls = get_user_model()
