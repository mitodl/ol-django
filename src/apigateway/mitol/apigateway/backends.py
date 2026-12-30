"""Authentication backends for the API Gateway."""

import contextlib
import datetime
import logging

from asgiref.sync import sync_to_async
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import RemoteUserBackend
from django.contrib.auth.hashers import make_password
from django.core.exceptions import FieldDoesNotExist, PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.utils import timezone
from mitol.apigateway.api import decode_x_header, mapped_field_name
from mitol.apigateway.signals import user_synced
from mitol.common.utils.config import SettingsRef

log = logging.getLogger(__name__)
User = get_user_model()


def _concrete_field_names(model) -> set[str]:
    """Return the names and attnames (e.g. ``org_id``) of the concrete fields."""
    fields = model._meta.concrete_fields  # noqa: SLF001
    return {field.name for field in fields} | {field.attname for field in fields}


def _save_changed(instance, changed: list[str]):
    """
    Save only the changed fields, plus any auto_now timestamp.

    update_fields skips an auto_now field's pre_save unless it is listed, so
    a timestamp like updated_on would otherwise go stale.
    """
    auto_now = [
        column for column in _auto_now_columns(instance) if column not in changed
    ]
    instance.save(update_fields=[*changed, *auto_now])


def _auto_now_columns(instance) -> list[str]:
    """Return the attnames of the instance's auto_now columns."""
    return [
        field.attname
        for field in instance._meta.concrete_fields  # noqa: SLF001
        if getattr(field, "auto_now", False)
    ]


def _constraint_name(exc: IntegrityError) -> str | None:
    """
    Return the violated constraint's name, if the database driver gives one.

    The name, unlike the error's message, carries no column values.
    """
    return getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)


def _field_value(model, name: str, value):
    """
    Convert a mapped header value to the concrete field's type.

    A header 123 for a CharField holding "123" then compares equal and doesn't
    write. A naive datetime is made aware in the default time zone, as Django
    does when it saves one, so it compares equal to the stored aware value.
    A settable property has no field to convert with and gets the value as
    given.

    :raises ValidationError: if the field can't convert the value
    """
    with contextlib.suppress(FieldDoesNotExist):
        field = model._meta.get_field(name)  # noqa: SLF001
        if field.concrete:
            value = field.to_python(value)
    if (
        isinstance(value, datetime.datetime)
        and settings.USE_TZ
        and timezone.is_naive(value)
    ):
        value = timezone.make_aware(value, timezone.get_default_timezone())
    return value


def _set_mapped_value(instance, name: str, value):
    """
    Set a mapped header value, converted by _field_value().

    instance.__class__ rather than type(instance): the middleware's session
    user is a SimpleLazyObject, which proxies __class__ to the model but whose
    type() has no _meta.
    """
    setattr(instance, name, _field_value(instance.__class__, name, value))


def _is_unset(user, name: str) -> bool:
    """
    Return whether a mapped user field has not been set yet.

    A concrete field is unset while it holds its default. A settable property
    has no default, so it is unset while it returns None or a blank string.
    Its getter is only read on this user: one that reads a relation would
    raise on an unsaved instance.
    """
    value = getattr(user, name)
    try:
        field = User._meta.get_field(name)  # noqa: SLF001
    except FieldDoesNotExist:
        return value is None or (isinstance(value, str) and not value.strip())
    return value == field.get_default()


def _column_values(instance) -> dict:
    """Return the instance's concrete column values, keyed by attname."""
    return {
        field.attname: getattr(instance, field.attname)
        for field in instance._meta.concrete_fields  # noqa: SLF001
    }


def _save_changed_columns(instance, before: dict) -> list[str]:
    """
    Save the columns whose values differ from ``before``.

    Comparing columns rather than mapped names lets a mapped settable property
    save the columns it changed; update_fields accepts only concrete fields.

    A new value can violate a constraint, e.g. an email the identity provider
    moved from one account to another before the other account's row here was
    updated. The changes are then applied and saved one column at a time, each
    in a savepoint. A column whose value fails keeps its stored value, the
    other changes (a deactivation among them) still land, and the caller keeps
    authenticating the user it already found by the lookup field instead of
    failing the login over a profile update. Which column fails a constraint
    spanning several columns depends on the order they are tried in.

    :param instance: the model instance after the mapped values were applied
    :param before: the instance's column values from _column_values()
    :returns: the attnames that changed and were saved
    """
    changed = [
        column
        for column, value in _column_values(instance).items()
        if value != before[column]
    ]
    if not changed:
        return changed
    try:
        with transaction.atomic():
            _save_changed(instance, changed)
    except IntegrityError:
        kept = _save_columns_separately(instance, before, changed)
    else:
        return changed

    if kept:
        # Column and constraint names only: the values and the error's message
        # can carry an email.
        log.error(
            "configure_user: kept the stored %s of %s pk=%s, the new values violate %s",
            list(kept),
            instance._meta.label,  # noqa: SLF001
            instance.pk,
            sorted({name for name in kept.values() if name}) or "an unnamed constraint",
        )
    return [column for column in changed if column not in kept]


def _save_columns_separately(instance, before: dict, changed: list[str]) -> dict:
    """
    Apply and save each changed column on its own, each in a savepoint.

    The instance starts from its stored values and takes each new value only
    as it is saved, so a post_save receiver never sees a value that won't be
    saved.

    Each column is its own save, so the model's pre_save and post_save
    receivers fire once per column rather than once for the update, and
    pre_save also fires for each save that fails, the first full attempt
    included. This happens only after a conflict; an update that saves in one
    go sends each signal once.

    :returns: the columns that kept their stored values, mapped to the name of
        the constraint each violated (None if the driver gives none)
    """
    new_values = {column: getattr(instance, column) for column in changed}
    for column in changed:
        setattr(instance, column, before[column])
    kept = {}
    for column in changed:
        setattr(instance, column, new_values[column])
        try:
            with transaction.atomic():
                _save_changed(instance, [column])
        except IntegrityError as exc:
            setattr(instance, column, before[column])
            kept[column] = _constraint_name(exc)
    # A failed save's pre_save stamped the auto_now columns on the instance only.
    auto_now = _auto_now_columns(instance)
    if auto_now:
        instance.refresh_from_db(fields=auto_now)
    return kept


class RemoteUserCustomFieldBackend(RemoteUserBackend):
    """
    RemoteUserBackend variant that allows the field for the lookup to be configured
    """

    lookup_field: str

    def authenticate(self, request, remote_user):
        """
        Authenticate the user.

        If the request's current user already matches ``remote_user`` on the
        lookup field, that user is reused rather than looked up again, but it
        still goes through ``configure_user`` so updates can be applied.

        :param request: the HTTP request, or a Channels scope dict
        :param remote_user: the lookup field value from the gateway
        :returns: the authenticated user, or None
        """
        if not remote_user:
            return None
        created = False
        user = None
        username = self.clean_username(remote_user)

        # A Channels scope is a dict, so it has no user attribute.
        request_user = getattr(request, "user", None)
        request_user_id = getattr(request_user, self.lookup_field, None)
        # Compared as strings: the header value is a string, the field may not
        # be (e.g. a UUIDField).
        if request_user_id is not None and str(request_user_id) == str(username):
            user = request_user
        elif self.create_unknown_user:
            user, created = self.get_or_create_user(request, username)
        else:
            with contextlib.suppress(User.DoesNotExist):
                user = User.objects.get(**{self.lookup_field: username})

        if user is None:
            return None

        user = self.configure_user(request, user, created=created)
        if not self.user_can_authenticate(user):
            return None
        self._user_authenticated(request, user, created=created)
        return user

    def _user_authenticated(self, request, user, *, created):
        """
        Run after ``user`` has been configured and allowed to authenticate.

        Private because ApisixRemoteUserBackend sends ``user_synced`` from it,
        and a subclass that overrode it without calling super() would stop the
        signal. Apps act on an authenticated user through ``user_synced``.

        :param request: the HTTP request, or a Channels scope dict
        :param user: the authenticated user
        :param created: True if the user was created by this call
        """

    def get_or_create_user(self, request, username):
        """
        Find the user whose lookup field is ``username``, creating it if absent.

        The row is inserted with ``new_user_defaults()`` already applied. Left
        to ``configure_user`` to fill in afterward, it would be inserted with
        empty values, and two concurrent first logins would collide on any
        unique column holding the same empty value (e.g. ``username=""``).

        :param request: the HTTP request, or a Channels scope dict
        :param username: the cleaned lookup field value
        :returns: a ``(user, created)`` pair; ``user`` is None if creation was
            refused
        """
        return User.objects.get_or_create(
            **{self.lookup_field: username},
            defaults=self.new_user_defaults(request),
        )

    def new_user_defaults(self, request):  # noqa: ARG002
        """
        Return the field values a user created from the gateway starts with.

        The identity provider holds the credentials, so the user gets an
        unusable password: an empty one counts as usable to Django, so password
        reset would offer to set one.

        :param request: the HTTP request, or a Channels scope dict
        :returns: a dict of model field values
        """
        defaults = {"password": make_password(None)}
        if "is_active" in _concrete_field_names(User):
            defaults["is_active"] = True
        return defaults

    async def aauthenticate(self, request, remote_user):
        """
        See authenticate().

        Delegates to the sync ``authenticate()`` via ``sync_to_async``. A
        subclass may wrap ``authenticate()`` in ``transaction.atomic()``,
        which raises ``SynchronousOnlyOperation`` from an async context.
        """
        if not remote_user:
            return None
        return await sync_to_async(self.authenticate, thread_sensitive=True)(
            request, remote_user
        )


class ApisixRemoteUserBackend(RemoteUserCustomFieldBackend):
    """
    Custom RemoteUserBackend that updates users using the APISIX headers.

    RemoteUserBackend already has some support for creating an unknown user, but
    it won't fill out all the data we'll generally want to capture. Additionally,
    we'll want to toggle the user creation code with a setting.
    """

    lookup_field = SettingsRef("MITOL_APIGATEWAY_USER_LOOKUP_FIELD")
    create_unknown_user = SettingsRef("MITOL_APIGATEWAY_USERINFO_CREATE")
    update_known_user = SettingsRef("MITOL_APIGATEWAY_USERINFO_UPDATE")

    def authenticate(self, request, remote_user):
        """
        Authenticate the user, or stop Django from trying any other backend.

        Returning None for a refused user would let Django go on to the next
        backend with the same credentials. django-oauth-toolkit's accepts any
        credentials, so a refused user's request that also carries an access
        token would be logged in as the token's owner.

        :param request: the HTTP request, or a Channels scope dict
        :param remote_user: the lookup field value from the gateway
        :returns: the authenticated user, or None if ``remote_user`` is empty
        :raises PermissionDenied: if the user is refused (e.g. inactive, or
            unknown with MITOL_APIGATEWAY_USERINFO_CREATE off) or an error
            stopped them from being authenticated
        """
        if not remote_user:
            return None
        try:
            with transaction.atomic():
                user = super().authenticate(request, remote_user)
        except Exception as exc:
            log.exception("Unable to authenticate api gateway user")
            msg = "Unable to authenticate api gateway user"
            raise PermissionDenied(msg) from exc
        if user is None:
            msg = "The api gateway user was refused"
            raise PermissionDenied(msg)
        return user

    def _user_authenticated(self, request, user, *, created):
        """
        Send ``user_synced`` once the authentication transaction commits.

        Receivers run outside that transaction, so a network call in one (e.g.
        an analytics capture or a CRM sync) neither holds it open nor rolls the
        user back. send_robust() logs a receiver that raises rather than
        failing the login. If the transaction rolls back, the signal isn't
        sent.

        The callback is registered robust as well: send_robust() itself raises
        AttributeError when a receiver without ``__qualname__`` (e.g. a
        callable instance) raises, and a non-robust callback's error would
        escape the commit and fail authenticate() after the user was saved.
        It is a named function because on_commit() logs a robust callback's
        error by its ``__qualname__``, which a partial doesn't have.

        The sender is always ApisixRemoteUserBackend, not ``type(self)``, so a
        ``sender=ApisixRemoteUserBackend`` receiver fires under a subclass
        backend too, and the Channels middleware, which always builds the base
        class, sends the same sender as the HTTP middleware.
        """
        if not user_synced.has_listeners(ApisixRemoteUserBackend):
            return
        decoded_headers = decode_x_header(request) or {}

        def send_user_synced():
            user_synced.send_robust(
                ApisixRemoteUserBackend,
                request=request,
                user=user,
                decoded_headers=decoded_headers,
                created=created,
            )

        transaction.on_commit(send_user_synced, robust=True)

    def get_or_create_user(self, request, username):
        """
        See RemoteUserCustomFieldBackend.get_or_create_user().

        An unknown identity whose email belongs only to inactive accounts is
        refused rather than given a new, active account. The inactive account
        was deactivated deliberately (retired, merged, banned), and a second
        account with the same email would undo that and split the person's
        data. Reactivating or relinking the old account is an administrator's
        call. An email that an active account also holds is not refused here;
        matching an existing account by email is a separate adoption policy.
        """
        with contextlib.suppress(User.DoesNotExist):
            return User.objects.get(**{self.lookup_field: username}), False

        inactive_user_id = self.inactive_user_with_email(request, username)
        if inactive_user_id is not None:
            log.warning(
                "get_or_create_user: refused_inactive_email_match %s=%s "
                "inactive_user_id=%s",
                self.lookup_field,
                username,
                inactive_user_id,
            )
            return None, False

        return super().get_or_create_user(request, username)

    def inactive_user_with_email(self, request, username):
        """
        Return the pk of an inactive user with the header's email.

        Emails compare case-insensitively through Lower(), which an index on
        LOWER(email) can serve; __iexact compiles to UPPER() on Postgres.

        :param request: the HTTP request, or a Channels scope dict
        :param username: the cleaned lookup field value, which is the email
            when the email field is the lookup field
        :returns: an inactive user's pk, or None if there is none or an active
            user also holds the email
        """
        if "is_active" not in _concrete_field_names(User):
            return None
        email_field = User.get_email_field_name()
        if self.lookup_field == email_field:
            email = username
        else:
            email = self.mapped_user_defaults(request).get(email_field)
        if not email or not isinstance(email, str):
            return None
        matches = list(
            User.objects.alias(_email_lower=Lower(email_field))
            .filter(_email_lower=email.lower())
            .order_by("pk")
            .values_list("pk", "is_active")
        )
        if any(is_active for _, is_active in matches):
            return None
        return next((pk for pk, _ in matches), None)

    def new_user_defaults(self, request):
        """Add the mapped header values to the base defaults."""
        return {
            **super().new_user_defaults(request),
            **self.mapped_user_defaults(request),
        }

    def mapped_user_defaults(self, request):
        """
        Map the header values present in the request onto user model fields.

        These feed get_or_create(), which accepts concrete fields and settable
        properties, so only those are returned. Any other mapped name is an
        attribute nothing persists. Values are converted by _field_value(), as
        configure_user() converts them, so configure_user() on the new user
        finds nothing changed and doesn't save it again.

        :param request: the HTTP request, or a Channels scope dict
        :returns: a dict of model field values
        """
        decoded_headers = decode_x_header(request) or {}
        settable = _concrete_field_names(User) | {
            name
            for name in User._meta._property_names  # noqa: SLF001
            if getattr(User, name).fset is not None
        }
        defaults = {}
        for header_field, model_field in settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP[
            "user_fields"
        ].items():
            field_name = mapped_field_name(model_field)
            if (
                header_field in decoded_headers
                and field_name in settable
                and field_name != self.lookup_field
            ):
                defaults[field_name] = _field_value(
                    User, field_name, decoded_headers[header_field]
                )
        return defaults

    def configure_user(self, request, user, *, created=True):
        """
        Configure the user - use the mapping to fill out the object(s).

        See MITOL_APIGATEWAY_USERINFO_MODEL_MAP in settings.py for the mapping.
        See also the flags above to configure when this updates the user object.

        A field whose header key is absent from the userinfo is left as it is
        on an existing row, and a model is only written when a mapped value
        differs from what it holds. With MITOL_APIGATEWAY_USERINFO_UPDATE on
        this runs on every request, so an unconditional save would put the
        app's whole request volume onto the users table, and a full-row save
        would overwrite concurrent writes to columns the map doesn't cover.
        """

        if not created and not self.update_known_user:
            log.debug("configure_user: Not updating known user %s", user)
            return user

        if created and not self.create_unknown_user:
            log.debug("configure_user: Not updating created user %s", user)
            return user

        infomap = settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP
        decoded_headers = decode_x_header(request) or {}

        self._sync_user_fields(user, infomap["user_fields"], decoded_headers)
        self._sync_additional_models(
            user, infomap["additional_models"], decoded_headers
        )

        return user

    def _sync_user_fields(self, user, user_fields, decoded_headers):
        """
        Copy the mapped header values onto the user, saving only changed columns.

        Columns are compared before and after, rather than per mapped name, so
        a mapped settable property (e.g. a name split into first and last)
        saves the columns it changed, and one whose getter normalizes the value
        it was given doesn't write on every request.

        :raises PermissionDenied: if a deactivation violated a constraint and
            kept the stored is_active, so the user isn't authenticated as active
        """
        before = _column_values(user)

        for header_field, model_field in user_fields.items():
            if header_field not in decoded_headers:
                continue
            value = decoded_headers[header_field]
            if isinstance(model_field, tuple):
                # A tuple carries a flag: when False, only fill in an unset value.
                field_name, override = model_field
                if not override and not _is_unset(user, field_name):
                    continue
            else:
                field_name = model_field

            _set_mapped_value(user, field_name, value)

        deactivating = (
            "is_active" in before and before["is_active"] and not user.is_active
        )
        changed = _save_changed_columns(user, before)
        if deactivating and "is_active" not in changed:
            msg = (
                f"configure_user: the deactivation of {user._meta.label} "  # noqa: SLF001
                f"pk={user.pk} violates a constraint and was not saved"
            )
            raise PermissionDenied(msg)
        if changed:
            log.debug("configure_user: Updated user %s fields %s", user, changed)

    def _sync_additional_models(self, user, additional_models, decoded_headers):
        """
        Update the mapped related models, saving only those that changed.

        A field's default applies only when the related row is created. On an
        existing row a header key absent from the userinfo leaves the field as
        it is.
        """
        for model_name, field_specs in additional_models.items():
            AdditionalModel = apps.get_model(model_name)
            addl_model, created = AdditionalModel.objects.get_or_create(
                user=user,
                defaults={
                    model_field: decoded_headers.get(header_field, default_value)
                    for header_field, model_field, default_value in field_specs
                },
            )
            if created:
                log.debug(
                    "configure_user: Created model %s: %s", model_name, addl_model
                )
                continue

            before = _column_values(addl_model)
            for header_field, model_field, _ in field_specs:
                if header_field in decoded_headers:
                    _set_mapped_value(
                        addl_model, model_field, decoded_headers[header_field]
                    )
            changed = _save_changed_columns(addl_model, before)
            if changed:
                log.debug(
                    "configure_user: Updated model %s: %s fields %s",
                    model_name,
                    addl_model,
                    changed,
                )
