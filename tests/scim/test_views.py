import contextlib
import itertools
import json
import logging
import operator
import random
import sys
from collections.abc import Callable
from functools import reduce
from http import HTTPStatus
from math import floor
from types import SimpleNamespace

import pytest
from anys import ANY_STR
from deepmerge import always_merger
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.utils import IntegrityError
from django.test import Client
from django.urls import reverse
from django_scim.settings import scim_settings
from main.factories import UserFactory
from mitol.scim import constants
from mitol.scim.adapters import UserAdapter, lock_free_adapter
from mitol.scim.requests import InMemoryHttpRequest
from mitol.scim.view_mixins import ScimLockingMixin
from mitol.scim.views import INTEGRITY_ERROR_DETAIL, UsersView

User = get_user_model()


@pytest.fixture
def scim_client(staff_user):
    """Test client for scim"""
    client = Client()
    client.force_login(staff_user)
    return client


@pytest.fixture(scope="module")
def large_user_set(django_db_blocker):
    """Large set of users"""
    # per https://pytest-django.readthedocs.io/en/latest/database.html#populate-the-test-database-if-you-don-t-use-transactional-or-live-server
    with django_db_blocker.unblock():
        yield UserFactory.create_batch(1100)


USER_FIELD_TYPES: dict[str, type] = {
    "username": str,
    "email": str,
    "first_name": str,
    "last_name": str,
}

USER_FIELDS_TO_SCIM: dict[str, Callable] = {
    "username": lambda value: {"userName": value},
    "email": lambda value: {"emails": [{"value": value, "primary": True}]},
    "first_name": lambda value: {"name": {"givenName": value}},
    "last_name": lambda value: {"name": {"familyName": value}},
}


def _post_operation(data, bulk_id_gen):
    """Operation for a bulk POST"""
    bulk_id = str(next(bulk_id_gen))
    return SimpleNamespace(
        payload={
            "method": "post",
            "bulkId": bulk_id,
            "path": "/Users",
            "data": _user_to_scim_payload(data),
        },
        user=None,
        expected_user_state=data,
        expected_response={
            "method": "post",
            "location": ANY_STR,
            "bulkId": bulk_id,
            "status": "201",
            "id": ANY_STR,
        },
    )


def _put_operation(user, data, bulk_id_gen):
    """Operation for a bulk PUT"""
    bulk_id = str(next(bulk_id_gen))
    return SimpleNamespace(
        payload={
            "method": "put",
            "bulkId": bulk_id,
            "path": f"/Users/{user.scim_id}",
            "data": _user_to_scim_payload(data),
        },
        user=user,
        expected_user_state=data,
        expected_response={
            "method": "put",
            "location": ANY_STR,
            "bulkId": bulk_id,
            "status": "200",
            "id": str(user.scim_id),
        },
    )


def _patch_operation(user, data, fields_to_patch, bulk_id_gen):
    """Operation for a bulk PUT"""

    def _expected_patch_value(field):
        field_getter = operator.attrgetter(field)
        return field_getter(data if field in fields_to_patch else user)

    bulk_id = str(next(bulk_id_gen))
    field_updates = [
        mk_scim_value(operator.attrgetter(user_path)(data))
        for user_path, mk_scim_value in USER_FIELDS_TO_SCIM.items()
        if user_path in fields_to_patch
    ]

    return SimpleNamespace(
        payload={
            "method": "patch",
            "bulkId": bulk_id,
            "path": f"/Users/{user.scim_id}",
            "data": {
                "schemas": [constants.SchemaURI.PATCH_OP],
                "Operations": [
                    {
                        "op": "replace",
                        "value": reduce(always_merger.merge, field_updates, {}),
                    }
                ],
            },
        },
        user=user,
        expected_user_state=SimpleNamespace(
            email=_expected_patch_value("email"),
            username=_expected_patch_value("username"),
            first_name=_expected_patch_value("first_name"),
            last_name=_expected_patch_value("last_name"),
        ),
        expected_response={
            "method": "patch",
            "location": ANY_STR,
            "bulkId": bulk_id,
            "status": "200",
            "id": str(user.scim_id),
        },
    )


def _delete_operation(user, bulk_id_gen):
    """Operation for a bulk DELETE"""
    bulk_id = str(next(bulk_id_gen))
    return SimpleNamespace(
        payload={
            "method": "delete",
            "bulkId": bulk_id,
            "path": f"/Users/{user.scim_id}",
        },
        user=user,
        expected_user_state=None,
        expected_response={
            "method": "delete",
            "bulkId": bulk_id,
            "status": "204",
        },
    )


@pytest.fixture
def bulk_test_data():
    """Test data for the /Bulk API tests"""
    existing_users = UserFactory.create_batch(500)
    remaining_users = set(existing_users)

    users_to_put = random.sample(sorted(remaining_users, key=lambda user: user.id), 100)
    remaining_users = remaining_users - set(users_to_put)

    users_to_patch = random.sample(
        sorted(remaining_users, key=lambda user: user.id), 100
    )
    remaining_users = remaining_users - set(users_to_patch)
    # The factory's usernames are the email, which an email-only PATCH would
    # move (test_bulk_patch_email_change_moves_username covers that). Keep
    # these usernames off the email so they only change when patched.
    for user in users_to_patch:
        user.username = user.scim_username = f"handle-{user.id}"
    User.objects.bulk_update(users_to_patch, ["username", "scim_username"])

    users_to_delete = random.sample(
        sorted(remaining_users, key=lambda user: user.id), 100
    )
    remaining_users = remaining_users - set(users_to_delete)

    user_post_data = UserFactory.build_batch(100)
    user_put_data = UserFactory.build_batch(len(users_to_put))
    user_patch_data = UserFactory.build_batch(len(users_to_patch))

    bulk_id_gen = itertools.count()

    post_operations = [_post_operation(data, bulk_id_gen) for data in user_post_data]
    put_operations = [
        _put_operation(user, data, bulk_id_gen)
        for user, data in zip(users_to_put, user_put_data)
    ]
    patch_operations = [
        _patch_operation(user, patch_data, fields_to_patch, bulk_id_gen)
        for user, patch_data, fields_to_patch in [
            (
                user,
                patch_data,
                # random number of field updates
                list(
                    random.sample(
                        list(USER_FIELDS_TO_SCIM.keys()),
                        random.randint(1, len(USER_FIELDS_TO_SCIM.keys())),  # noqa: S311
                    )
                ),
            )
            for user, patch_data in zip(users_to_patch, user_patch_data)
        ]
    ]
    delete_operations = [
        _delete_operation(user, bulk_id_gen) for user in users_to_delete
    ]

    operations = [
        *post_operations,
        *patch_operations,
        *put_operations,
        *delete_operations,
    ]
    random.shuffle(operations)

    return SimpleNamespace(
        existing_users=existing_users,
        remaining_users=remaining_users,
        post_operations=post_operations,
        patch_operations=patch_operations,
        put_operations=put_operations,
        delete_operations=delete_operations,
        operations=operations,
    )


def test_bulk_post(scim_client, bulk_test_data):
    """Verify that bulk operations work as expected"""
    user_count = User.objects.count()

    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    operation.payload for operation in bulk_test_data.operations
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK

    # singular user is the staff user
    assert User.objects.count() == user_count + len(bulk_test_data.post_operations)

    results_by_bulk_id = {
        op_result["bulkId"]: op_result for op_result in resp.json()["Operations"]
    }

    for operation in bulk_test_data.operations:
        assert (
            results_by_bulk_id[operation.payload["bulkId"]]
            == operation.expected_response
        )

        if operation in bulk_test_data.delete_operations:
            user = User.objects.get(id=operation.user.id)
            assert not user.is_active
        else:
            if operation in bulk_test_data.post_operations:
                user = User.objects.get(username=operation.expected_user_state.username)
            else:
                user = User.objects.get(id=operation.user.id)

            for key, key_type in USER_FIELD_TYPES.items():
                attr_getter = operator.attrgetter(key)

                actual_value = attr_getter(user)
                expected_value = attr_getter(operation.expected_user_state)

                if key_type is bool or key_type is None:
                    assert actual_value is expected_value
                else:
                    assert actual_value == expected_value


def _randomize_local_part_casing(email: str) -> str:
    """Randomize the casing of the local part of the email"""
    local, hostname = email.split("@")

    local = "".join(random.choice((str.lower, str.upper))(char) for char in local)  # noqa: S311

    return f"{local}@{hostname}"


@pytest.mark.parametrize(
    ("sort_by", "sort_order"),
    [
        (None, None),
        ("id", None),
        ("id", "ascending"),
        ("id", "descending"),
        ("email", None),
        ("email", "ascending"),
        ("email", "descending"),
        ("userName", None),
        ("userName", "ascending"),
        ("userName", "descending"),
    ],
)
@pytest.mark.parametrize("count", [None, 100, 500])
def test_user_search(large_user_set, scim_client, sort_by, sort_order, count):
    """Test the user search endpoint"""
    search_users = large_user_set[: floor(len(large_user_set) / 2)]
    emails = [_randomize_local_part_casing(user.email) for user in search_users]

    expected = search_users

    effective_count = count or 50
    effective_sort_by = constants.SORT_MAPPING[sort_by or "id"]
    effective_sort_order = sort_order or "ascending"

    def _sort(user):
        value = getattr(user, effective_sort_by)

        # postgres sort is case-insensitive
        return value.lower() if isinstance(value, str) else value

    expected = sorted(
        expected,
        key=_sort,
        reverse=effective_sort_order == "descending",
    )

    for page in range(int(len(emails) / effective_count)):
        start_index = page * effective_count  # zero based index
        resp = scim_client.post(
            reverse("ol-scim:users-search"),
            content_type="application/scim+json",
            data=json.dumps(
                {
                    "schemas": [constants.SchemaURI.SERACH_REQUEST],
                    "filter": " OR ".join(
                        [f"emails.value EQ {json.dumps(email)}" for email in emails]
                    ),
                    # SCIM API is 1-based index
                    # Additionally, scim-for-keycloak sends this as a string,
                    # but spec examples have ints
                    "startIndex": str(start_index + 1),
                    **({"sortBy": sort_by} if sort_by is not None else {}),
                    **({"sortOrder": sort_order} if sort_order is not None else {}),
                    **({"count": str(count)} if count is not None else {}),
                }
            ),
        )

        expected_in_resp = expected[start_index : start_index + effective_count]

        assert resp.status_code == HTTPStatus.OK, f"Got error: {resp.content}"
        assert resp.json() == {
            "totalResults": len(emails),
            "itemsPerPage": effective_count,
            "startIndex": start_index + 1,
            "schemas": [constants.SchemaURI.LIST_RESPONSE],
            "Resources": [
                {
                    "id": user.scim_id,
                    "active": user.is_active,
                    "userName": user.username,
                    "displayName": f"{user.first_name} {user.last_name}",
                    "emails": [{"value": user.email.lower(), "primary": True}],
                    "externalId": None,
                    "name": {
                        "givenName": user.first_name,
                        "familyName": user.last_name,
                    },
                    "meta": {
                        "resourceType": "User",
                        "location": f"https://localhost/scim/v2/Users/{user.scim_id}",
                        "lastModified": user.updated_on.isoformat(
                            timespec="milliseconds"
                        ),
                        "created": user.created_on.isoformat(timespec="milliseconds"),
                    },
                    "groups": [],
                    "schemas": [constants.SchemaURI.USER],
                }
                for user in expected_in_resp
            ],
        }


def test_scim_user_post(scim_client):
    """Test that we can create a user via SCIM API"""
    user_q = User.objects.filter(scim_external_id="1")
    assert not user_q.exists()

    resp = scim_client.post(
        reverse("scim:users"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": "jdoe@example.com", "primary": True}],
                "active": True,
                "userName": "jdoe",
                "externalId": "1",
                "name": {
                    "familyName": "Doe",
                    "givenName": "John",
                },
            }
        ),
    )

    assert resp.status_code == HTTPStatus.CREATED, f"Error response: {resp.content}"

    user = user_q.first()

    assert user is not None
    assert user.email == "jdoe@example.com"
    assert user.username == "jdoe"
    assert user.first_name == "John"
    assert user.last_name == "Doe"


def test_scim_user_put(scim_client):
    """Test that a user can be updated via PUT"""
    user = UserFactory.create()

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": "jsmith@example.com", "primary": True}],
                "active": True,
                "userName": "jsmith",
                "externalId": "1",
                "name": {
                    "familyName": "Smith",
                    "givenName": "Jimmy",
                },
                "fullName": "Jimmy Smith",
                "emailOptIn": 0,
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert user.email == "jsmith@example.com"
    assert user.username == "jsmith"
    assert user.first_name == "Jimmy"
    assert user.last_name == "Smith"


def test_scim_user_patch(scim_client):
    """Test that a user can be updated via PATCH"""
    user = UserFactory.create()

    resp = scim_client.patch(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.PATCH_OP],
                "Operations": [
                    {
                        "op": "replace",
                        # yes, the value we get from scim-for-keycloak is a JSON encoded
                        # string...inside JSON...
                        "value": json.dumps(
                            {
                                "schemas": [constants.SchemaURI.USER],
                                "emailOptIn": 1,
                                "fullName": "Billy Bob",
                                "name": {
                                    "givenName": "Billy",
                                    "familyName": "Bob",
                                },
                            }
                        ),
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user_updated = User.objects.get(pk=user.id)

    assert user_updated.email == user.email
    assert user_updated.username == user.username
    assert user_updated.first_name == "Billy"
    assert user_updated.last_name == "Bob"


def test_scim_user_post_is_atomic(scim_client, mocker):
    """A failed POST must not leave a partial user in the DB"""
    user_count = User.objects.count()

    mocker.patch(
        "mitol.scim.adapters.UserAdapter._save_user",
        side_effect=Exception("simulated failure"),
    )
    with contextlib.suppress(Exception):
        scim_client.post(
            reverse("scim:users"),
            content_type="application/scim+json",
            data=json.dumps(
                {
                    "schemas": [constants.SchemaURI.USER],
                    "emails": [{"value": "atomic@example.com", "primary": True}],
                    "active": True,
                    "userName": "atomic_test_user",
                    "externalId": "atomic-ext-1",
                    "name": {"familyName": "Test", "givenName": "Atomic"},
                }
            ),
        )

    assert User.objects.count() == user_count


def test_scim_user_put_acquires_row_lock(scim_client):
    """PUT must acquire a select_for_update lock on the target user"""
    user = UserFactory.create()
    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": user.email, "primary": True}],
                "active": True,
                "userName": user.username,
                "externalId": "lock-test-1",
                "name": {
                    "familyName": user.last_name,
                    "givenName": user.first_name,
                },
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK


def _user_to_scim_payload(user):
    """Test util to serialize a user to a SCIM representation"""
    return {
        "schemas": [constants.SchemaURI.USER],
        "emails": [{"value": user.email, "primary": True}],
        "userName": user.username,
        "name": {
            "givenName": user.first_name,
            "familyName": user.last_name,
        },
    }


@pytest.mark.django_db
def test_user_adapter_init_locks_existing_user(mocker):
    """UserAdapter acquires a row lock when instantiated with an existing user"""
    user = UserFactory.create()
    locked_qs = mocker.MagicMock()
    locked_qs.get.return_value = user

    mock_sfu = mocker.patch(
        "mitol.scim.adapters.User.objects.select_for_update",
        return_value=locked_qs,
    )
    UserAdapter(user)

    mock_sfu.assert_called_once_with()
    locked_qs.get.assert_called_once_with(pk=user.pk)


@pytest.mark.django_db
def test_user_adapter_init_no_lock_for_new_user(mocker):
    """UserAdapter skips the row lock for a new (unsaved) user with no PK"""
    user = UserFactory.build()

    mock_sfu = mocker.patch("mitol.scim.adapters.User.objects.select_for_update")
    UserAdapter(user)

    mock_sfu.assert_not_called()


@pytest.mark.django_db
def test_user_adapter_init_lock_user_false(mocker):
    """UserAdapter skips the row lock when lock_user=False"""
    user = UserFactory.create()

    mock_sfu = mocker.patch("mitol.scim.adapters.User.objects.select_for_update")
    UserAdapter(user, lock_user=False)

    mock_sfu.assert_not_called()


@pytest.mark.django_db
def test_bulk_rejects_wrong_schema(scim_client):
    """A bulk request with the wrong schema should name the one it needs"""
    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps({"schemas": ["bogus"], "Operations": []}),
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert resp.json()["detail"] == "Invalid schema uri. Must be BulkRequest."


@pytest.mark.django_db
def test_bulk_post_dispatches_to_custom_users_view(scim_client, mocker):
    """BulkView must route POST operations through our UsersView"""
    mock_post = mocker.patch.object(
        UsersView, "post", autospec=True, wraps=UsersView.post
    )
    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "post",
                        "bulkId": "bulk-dispatch-post",
                        "path": "/Users",
                        "data": {
                            "schemas": [constants.SchemaURI.USER],
                            "emails": [
                                {
                                    "value": "bulk-dispatch@example.com",
                                    "primary": True,
                                }
                            ],
                            "userName": "bulk_dispatch_user",
                            "name": {"givenName": "Bulk", "familyName": "Dispatch"},
                        },
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    mock_post.assert_called_once()


@pytest.mark.django_db
def test_bulk_put_dispatches_to_custom_users_view(scim_client, mocker):
    """BulkView must route PUT operations through our UsersView"""
    user = UserFactory.create()

    mock_put = mocker.patch.object(UsersView, "put", autospec=True, wraps=UsersView.put)
    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "put",
                        "bulkId": "bulk-dispatch-put",
                        "path": f"/Users/{user.scim_id}",
                        "data": _user_to_scim_payload(user),
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    mock_put.assert_called_once()


@pytest.mark.django_db
def test_bulk_patch_dispatches_to_custom_users_view(scim_client, mocker):
    """BulkView must route PATCH operations through our UsersView"""
    user = UserFactory.create()

    mock_patch = mocker.patch.object(
        UsersView, "patch", autospec=True, wraps=UsersView.patch
    )
    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "patch",
                        "bulkId": "bulk-dispatch-patch",
                        "path": f"/Users/{user.scim_id}",
                        "data": {
                            "schemas": [constants.SchemaURI.PATCH_OP],
                            "Operations": [
                                {
                                    "op": "replace",
                                    "value": json.dumps(
                                        {
                                            "schemas": [constants.SchemaURI.USER],
                                            "active": True,
                                        }
                                    ),
                                }
                            ],
                        },
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    mock_patch.assert_called_once()


@pytest.mark.django_db
def test_bulk_delete_dispatches_to_custom_users_view(scim_client, mocker):
    """BulkView must route DELETE operations through our UsersView"""
    user = UserFactory.create()

    mock_delete = mocker.patch.object(
        UsersView, "delete", autospec=True, wraps=UsersView.delete
    )
    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "delete",
                        "bulkId": "bulk-dispatch-delete",
                        "path": f"/Users/{user.scim_id}",
                        "data": None,
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    mock_delete.assert_called_once()


@pytest.fixture
def autocommit_scim_client():
    """SCIM client for tests that run without an enclosing transaction.

    The `scim_client` fixture depends on `staff_user(db)`, which wraps the test
    in a transaction. That hides anything that depends on autocommit -- which
    is how production actually serves these requests.
    """
    client = Client()
    client.force_login(UserFactory.create(is_staff=True))
    return client


@pytest.mark.django_db(transaction=True)
def test_get_single_without_enclosing_transaction(autocommit_scim_client):
    """GET of one user must not require a transaction"""
    user = UserFactory.create()

    resp = autocommit_scim_client.get(f"{reverse('scim:users')}/{user.scim_id}")

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert resp.json()["id"] == str(user.scim_id)


@pytest.mark.django_db(transaction=True)
def test_get_many_without_enclosing_transaction(autocommit_scim_client):
    """GET of the user list must not require a transaction"""
    UserFactory.create_batch(3)

    resp = autocommit_scim_client.get(reverse("scim:users"))

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert resp.json()["totalResults"] == User.objects.count()


@pytest.mark.django_db(transaction=True)
def test_search_without_enclosing_transaction(autocommit_scim_client):
    """POST /.search must not require a transaction"""
    users = UserFactory.create_batch(3)

    resp = autocommit_scim_client.post(
        reverse("ol-scim:users-search"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.SERACH_REQUEST],
                "filter": " OR ".join(
                    [f"emails.value EQ {json.dumps(user.email)}" for user in users]
                ),
                "startIndex": "1",
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert resp.json()["totalResults"] == len(users)


def test_user_search_decodes_escaped_filter_value(scim_client):
    """An escaped quote in a filter value matches the unescaped email"""
    email = '"x"@example.com'
    user = UserFactory.create(username="quoted-local-part", email=email)
    UserFactory.create()

    resp = scim_client.post(
        reverse("ol-scim:users-search"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.SERACH_REQUEST],
                "filter": f"emails.value EQ {json.dumps(email)}",
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert [found["id"] for found in resp.json()["Resources"]] == [user.scim_id]


@pytest.mark.parametrize("filter_value", [r'"\x41@example.com"', r'"a\u0000b"'])
def test_user_search_rejects_undecodable_value(scim_client, filter_value):
    """A value that can't be decoded or bound is a 400 naming the filter string"""
    resp = scim_client.post(
        reverse("ol-scim:users-search"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.SERACH_REQUEST],
                "filter": f"emails.value EQ {filter_value}",
            }
        ),
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert "Invalid filter string" in resp.json()["detail"]


def _post_search(scim_client, filter_query):
    return scim_client.post(
        reverse("ol-scim:users-search"),
        content_type="application/scim+json",
        data=json.dumps(
            {"schemas": [constants.SchemaURI.SERACH_REQUEST], "filter": filter_query}
        ),
    )


UNPARSEABLE_FILTER = 'userName eq "unterminated'
# pyparsing's own message also ends "(at char 25)", so match the whole phrase
UNPARSEABLE_DETAIL = "Unable to parse filter at char 25"


def test_user_search_rejects_unparseable_filter(scim_client):
    """A filter the parser can't parse is a 400 from POST /.search, not a 500"""
    resp = _post_search(scim_client, UNPARSEABLE_FILTER)

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert UNPARSEABLE_DETAIL in resp.json()["detail"]


@pytest.mark.parametrize(("opening", "closing"), [("not (", ")"), ("emails[", "]")])
def test_user_search_rejects_deeply_nested_filter(scim_client, opening, closing):
    """Nesting deep enough to hit the recursion limit is a 400, not a 500"""
    # every level takes at least one frame, so this overflows whatever the limit
    depth = sys.getrecursionlimit()
    nested = opening * depth + 'userName eq "x"' + closing * depth
    resp = _post_search(scim_client, nested)

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert "nested too deeply" in resp.json()["detail"]


def test_user_search_and_binds_tighter_than_or(scim_client):
    """RFC 7644 3.4.2.2: `a or b and c` is `a or (b and c)`"""
    user_a = UserFactory.create(username="a")
    UserFactory.create(username="b")
    UserFactory.create(username="c")

    resp = _post_search(
        scim_client, 'userName eq "a" or userName eq "b" and userName eq "c"'
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert [found["id"] for found in resp.json()["Resources"]] == [user_a.scim_id]


@pytest.mark.parametrize("method", ["post", "get"])
def test_user_search_long_alternating_chain(scim_client, method):
    """A long chain that alternates and/or is searched, not a 500"""
    user = UserFactory.create(username="u0")
    UserFactory.create()
    # each change of operator used to nest the Q() one level deeper, so a chain
    # as long as the recursion limit overflowed it whatever the limit
    terms = [f'userName eq "u{i}"' for i in range(sys.getrecursionlimit())]
    # u0 or u1 and u2 or u3 and u4 ..., which only u0 matches
    filter_query = terms[0] + "".join(
        f" {'or' if i % 2 else 'and'} {term}" for i, term in enumerate(terms[1:], 1)
    )

    if method == "post":
        resp = _post_search(scim_client, filter_query)
    else:
        resp = scim_client.get(reverse("ol-scim:users"), {"filter": filter_query})

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert [found["id"] for found in resp.json()["Resources"]] == [user.scim_id]


@pytest.mark.parametrize("filter_query", ['bogusAttr eq "x"', 'name.middleName eq "x"'])
def test_user_search_rejects_unknown_attribute(scim_client, filter_query):
    """An attribute the model can't filter on is a 400, not a 500"""
    resp = _post_search(scim_client, filter_query)

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert "unknown attribute" in resp.json()["detail"]


def test_user_search_logs_unknown_attribute(scim_client, caplog):
    """An unknown attribute is logged with its traceback, so a bad attr_map shows"""
    with caplog.at_level(logging.WARNING, logger="mitol.scim.filters"):
        _post_search(scim_client, 'bogusAttr eq "x"')

    (record,) = (r for r in caplog.records if r.name == "mitol.scim.filters")
    assert record.exc_info is not None
    assert "bogusAttr" in str(record.exc_info[1])


@pytest.mark.parametrize("method", ["post", "get"])
def test_user_search_rejects_wrong_value_type(scim_client, method):
    """A value the field can't hold, e.g. a non-boolean for active, is a 400"""
    filter_query = 'active eq "maybe"'
    if method == "post":
        resp = _post_search(scim_client, filter_query)
    else:
        resp = scim_client.get(reverse("ol-scim:users"), {"filter": filter_query})

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert "Unable to filter: invalid value" in resp.json()["detail"]


def test_user_search_by_emails_without_value(scim_client):
    """`emails eq` matches the email case-insensitively, as `emails.value eq` does"""
    user = UserFactory.create(email="Someone@Example.com")
    UserFactory.create()

    resp = _post_search(scim_client, 'emails eq "someone@example.com"')

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    assert [found["id"] for found in resp.json()["Resources"]] == [user.scim_id]


def test_user_list_rejects_unparseable_filter(scim_client):
    """A filter the parser can't parse is a 400 from GET /Users?filter=, not a 500"""
    resp = scim_client.get(reverse("ol-scim:users"), {"filter": UNPARSEABLE_FILTER})

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert UNPARSEABLE_DETAIL in resp.json()["detail"]


@pytest.mark.django_db(transaction=True)
def test_patch_without_enclosing_transaction(autocommit_scim_client):
    """PATCH still takes its lock and commits when there is no outer transaction"""
    user = UserFactory.create()

    resp = autocommit_scim_client.patch(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.PATCH_OP],
                "Operations": [
                    {
                        "op": "replace",
                        "value": json.dumps(
                            {
                                "schemas": [constants.SchemaURI.USER],
                                "name": {"givenName": "Billy", "familyName": "Bob"},
                            }
                        ),
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()
    assert user.first_name == "Billy"
    assert user.last_name == "Bob"


@pytest.mark.django_db
def test_reads_do_not_requery_each_user(scim_client, django_assert_num_queries):
    """Serializing a page of users must not re-fetch each row.

    A locking adapter issues one `SELECT ... FOR UPDATE` per serialized object
    on top of the queryset that already loaded them, so the query count is what
    catches a reintroduction of the lock on a read path.
    """
    UserFactory.create_batch(5)

    with django_assert_num_queries(3):
        # session, user list, group prefetch -- and crucially no per-user query
        resp = scim_client.get(reverse("scim:users"))

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"


@pytest.mark.django_db
def test_read_uses_lock_free_adapter(scim_client, mocker):
    """A read path must never construct a locking adapter"""
    user = UserFactory.create()

    mock_sfu = mocker.patch("mitol.scim.adapters.User.objects.select_for_update")

    resp = scim_client.get(f"{reverse('scim:users')}/{user.scim_id}")

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    mock_sfu.assert_not_called()


@pytest.mark.django_db
def test_write_still_uses_locking_adapter(scim_client, mocker):
    """A write path must still construct a locking adapter"""
    user = UserFactory.create()

    locked_qs = mocker.MagicMock()
    locked_qs.get.return_value = user
    mock_sfu = mocker.patch(
        "mitol.scim.adapters.User.objects.select_for_update",
        return_value=locked_qs,
    )

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(_user_to_scim_payload(user)),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    mock_sfu.assert_called()


def _in_atomic_block(*args, **kwargs):  # noqa: ARG001
    """Report whether this handler is running inside a transaction"""
    return transaction.get_connection().in_atomic_block


@pytest.mark.django_db(transaction=True)
def test_locking_mixin_wraps_a_subclass_own_handler():
    """A subclass that defines its own handler still gets the transaction.

    An inherited `post` override would be shadowed by the subclass's own,
    which is the failure mode the mixin exists to remove.
    """

    class View(ScimLockingMixin):
        post = _in_atomic_block

    assert View().post(None) is True


@pytest.mark.django_db(transaction=True)
def test_locking_mixin_honors_narrowed_locking_methods():
    """A subclass that narrows LOCKING_METHODS leaves the rest unwrapped"""

    class View(ScimLockingMixin):
        LOCKING_METHODS = frozenset({"PUT"})

        post = _in_atomic_block
        put = _in_atomic_block

    assert View().post(None) is False
    assert View().put(None) is True


def test_locking_mixin_does_not_double_wrap():
    """An inheritance chain wraps each handler once"""

    class Base(ScimLockingMixin):
        post = _in_atomic_block

    class Child(Base):
        pass

    assert Child.post is Base.post


@pytest.mark.parametrize(
    ("method", "expects_lock"),
    [
        ("GET", False),
        ("POST", True),
        ("PUT", True),
        ("PATCH", True),
        ("DELETE", True),
    ],
)
def test_locking_mixin_adapter_choice(mocker, method, expects_lock):
    """The adapter locks on exactly the declared methods"""

    class Base:
        scim_adapter = UserAdapter

    # mixin first, so its property resolves ahead of the base's attribute --
    # the same ordering the real views use against djs_views.SCIMView
    class View(ScimLockingMixin, Base):
        pass

    view = View()
    view.request = mocker.Mock(method=method)

    if expects_lock:
        assert view.scim_adapter is UserAdapter
    else:
        assert view.scim_adapter is not UserAdapter
        assert issubclass(view.scim_adapter, UserAdapter)


def test_lock_free_adapter_is_cached():
    """One lock-free class per adapter, not one per call"""
    assert lock_free_adapter(UserAdapter) is lock_free_adapter(UserAdapter)


def test_lock_free_adapter_keeps_class_attributes():
    """Class attributes the views read off the adapter still resolve"""
    lock_free = lock_free_adapter(UserAdapter)

    assert lock_free.id_field == UserAdapter.id_field
    assert lock_free.resource_type == UserAdapter.resource_type


@pytest.mark.django_db
def test_bulk_write_still_locks(scim_client, mocker):
    """A write dispatched through /Bulk must still take the row lock.

    Bulk operations carry the verb as it appears in the payload, which
    scim-for-keycloak sends lowercase, so the adapter choice has to normalize
    it. Comparing it raw hands a bulk write the lock-free adapter.
    """
    user = UserFactory.create()

    locked_qs = mocker.MagicMock()
    locked_qs.get.return_value = user
    mock_sfu = mocker.patch(
        "mitol.scim.adapters.User.objects.select_for_update",
        return_value=locked_qs,
    )

    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "put",
                        "bulkId": "bulk-lock-put",
                        "path": f"/Users/{user.scim_id}",
                        "data": _user_to_scim_payload(user),
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    mock_sfu.assert_called()


@pytest.mark.parametrize("method", ["put", "PUT", "Put"])
def test_in_memory_request_uppercases_the_method(method):
    """An in-memory request exposes an uppercase method, like a real one.

    /Bulk takes its verb from the operation payload, and scim-for-keycloak
    sends it lowercase. HTTP methods are case-sensitive and uppercase
    (RFC 9110 9.1), and Django never hands a view anything else, so anything
    comparing `request.method` is entitled to assume that.
    """
    request = InMemoryHttpRequest.stub(method=method)

    assert request.method == "PUT"


def _patch_ops(scim_client, user, operations):
    """Send a PATCH with the given operations for a single user"""
    return scim_client.patch(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.PATCH_OP],
                "Operations": operations,
            }
        ),
    )


def _patch_replace(scim_client, user, value):
    """Send a scim-for-keycloak style PATCH replace for a single user"""
    return _patch_ops(
        scim_client,
        user,
        [
            {
                "op": "replace",
                # no `path`, and the value is a JSON-encoded string inside JSON
                "value": json.dumps({"schemas": [constants.SchemaURI.USER], **value}),
            }
        ],
    )


@pytest.mark.parametrize(
    ("value", "attname"),
    [
        ({"name": {"givenName": None}}, "first_name"),
        ({"name": {"familyName": None}}, "last_name"),
        ({"userName": None}, "username"),
    ],
)
def test_scim_user_patch_null_leaves_non_nullable_field(scim_client, value, attname):
    """A replace carrying null must not blank a NOT NULL column"""
    user = UserFactory.create()
    original = getattr(user, attname)

    resp = _patch_replace(scim_client, user, value)

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert getattr(user, attname) == original


def test_scim_user_patch_null_does_not_block_other_attrs(scim_client):
    """The rest of a replace still applies when one attribute is null"""
    user = UserFactory.create()
    first_name = user.first_name

    resp = _patch_replace(
        scim_client, user, {"name": {"givenName": None, "familyName": "Bob"}}
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert user.first_name == first_name
    assert user.last_name == "Bob"


@pytest.mark.parametrize(
    ("path", "attname", "value"),
    [
        ("userName", "username", "renamed"),
        ("name.givenName", "first_name", "Billy"),
        ("name.familyName", "last_name", "Bob"),
    ],
)
def test_scim_user_patch_with_path_replaces_value(scim_client, path, attname, value):
    """The spec-compliant form, a path plus a bare value, has to work"""
    user = UserFactory.create()

    resp = _patch_ops(
        scim_client, user, [{"op": "replace", "path": path, "value": value}]
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert getattr(user, attname) == value


@pytest.mark.parametrize(
    ("path", "attname"),
    [
        ("userName", "username"),
        ("name.givenName", "first_name"),
        ("name.familyName", "last_name"),
    ],
)
def test_scim_user_patch_with_path_null_leaves_non_nullable_field(
    scim_client, path, attname
):
    """A null against an explicit path must not blank a NOT NULL column"""
    user = UserFactory.create()
    original = getattr(user, attname)

    resp = _patch_ops(
        scim_client, user, [{"op": "replace", "path": path, "value": None}]
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert getattr(user, attname) == original


def test_scim_user_patch_without_path_needs_an_object_value(scim_client):
    """A bare value and no path names no attribute, so it is a client error"""
    user = UserFactory.create()

    resp = _patch_ops(scim_client, user, [{"op": "replace", "value": None}])

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"


def test_scim_user_patch_null_active_is_bad_request(scim_client):
    """
    django_scim requires `active` to be a bool. Its type error must surface as
    a 400 even though scim-for-keycloak sends no `path` in the operation.
    """
    user = UserFactory.create(is_active=True)

    resp = _patch_replace(scim_client, user, {"active": None})

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.is_active is True


def test_scim_user_put_null_active_is_bad_request(scim_client):
    """django_scim rejects a non-bool `active` on the PUT path too"""
    user = UserFactory.create(is_active=True)

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": user.email, "primary": True}],
                "active": None,
                "userName": user.username,
                "name": {"givenName": "Jimmy", "familyName": "Smith"},
            }
        ),
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.is_active is True


def test_set_mapped_attr_writes_null_to_nullable_field(db):  # noqa: ARG001
    """A null for a field that does accept NULL is still applied"""
    user = UserFactory.create(global_id="abc123")

    adapter = UserAdapter(user, lock_user=False)
    adapter.set_mapped_attr("global_id", None)

    assert adapter.obj.global_id is None


@pytest.mark.parametrize("blank", ["", "   "])
@pytest.mark.parametrize(
    "operation",
    [
        lambda blank: {"op": "replace", "value": json.dumps({"userName": blank})},
        lambda blank: {"op": "replace", "path": "userName", "value": blank},
    ],
)
def test_scim_user_patch_blank_username_is_ignored(scim_client, operation, blank):
    """
    A blank userName must not be written. username is unique, so a second user
    would get an IntegrityError (500).
    """
    user = UserFactory.create()
    original = user.username
    original_scim_username = user.scim_username

    resp = _patch_ops(scim_client, user, [operation(blank)])

    assert resp.status_code == HTTPStatus.OK, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.username == original
    assert user.scim_username == original_scim_username


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "replace", "value": json.dumps({"userName": "renamed"})},
        {"op": "replace", "path": "userName", "value": "renamed"},
    ],
)
def test_scim_user_patch_username_updates_scim_username(scim_client, operation):
    """from_dict keeps scim_username in step with username, so PATCH must too"""
    user = UserFactory.create()

    resp = _patch_ops(scim_client, user, [operation])

    assert resp.status_code == HTTPStatus.OK, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.username == "renamed"
    assert user.scim_username == "renamed"


@pytest.mark.parametrize(
    "operation",
    [
        {
            "op": "replace",
            "path": 'emails[type eq "work"].value',
            "value": "new@example.com",
        },
        {
            "op": "replace",
            "value": json.dumps({'emails[type eq "work"].value': "new@example.com"}),
        },
    ],
)
def test_scim_user_patch_filtered_path_is_not_implemented(scim_client, operation):
    """A filtered path can't be applied, so it must not come back as a 200"""
    user = UserFactory.create()
    email = user.email

    resp = _patch_ops(scim_client, user, [operation])

    assert resp.status_code == HTTPStatus.NOT_IMPLEMENTED, f"Response: {resp.content}"
    assert resp.json()["detail"] == (
        'PATCH with a filtered path is not supported: emails[type eq "work"].value'
    )

    user.refresh_from_db()

    assert user.email == email


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ({"op": "replace", "value": "{not json"}, "not valid JSON"),
        ({"op": "replace", "value": None}, "must carry an object value"),
    ],
)
def test_scim_user_patch_no_path_errors_name_the_failure(
    scim_client, operation, message
):
    """Each way a path-less PATCH can be malformed reports its own cause"""
    user = UserFactory.create()

    resp = _patch_ops(scim_client, user, [operation])

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert message in resp.content.decode()


def test_scim_user_patch_blank_name_clears_name(scim_client):
    """first_name is blank=True, so an empty string is a legitimate clear"""
    user = UserFactory.create(first_name="Jimmy")

    resp = _patch_replace(scim_client, user, {"name.givenName": ""})

    assert resp.status_code == HTTPStatus.OK, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.first_name == ""


def test_scim_user_put_null_name_clears_names(scim_client):
    """A PUT with a null name object clears the names rather than erroring"""
    user = UserFactory.create()

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": user.email, "primary": True}],
                "active": True,
                "userName": user.username,
                "externalId": "1",
                "name": None,
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"

    user.refresh_from_db()

    assert user.first_name == ""
    assert user.last_name == ""


@pytest.mark.parametrize("username", [None, "", "   "])
def test_scim_user_put_without_username_is_bad_request(scim_client, username):
    """A PUT missing the required userName is a client error, not a 500"""
    user = UserFactory.create()
    original = user.username

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": user.email, "primary": True}],
                "active": True,
                "userName": username,
                "name": {"givenName": "Jimmy", "familyName": "Smith"},
            }
        ),
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"

    user.refresh_from_db()

    assert user.username == original


@pytest.mark.django_db
@pytest.mark.parametrize("username", [None, "", "   "])
def test_scim_user_post_without_username_is_bad_request(scim_client, username):
    """A POST missing the required userName is a client error, not a 500"""
    user_count = User.objects.count()

    resp = scim_client.post(
        reverse("scim:users"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": "nousername@example.com", "primary": True}],
                "active": True,
                "userName": username,
                "name": {"givenName": "No", "familyName": "Username"},
            }
        ),
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, f"Response: {resp.content}"
    assert User.objects.count() == user_count


def _post_user(scim_client, username, email):
    """POST a new user carrying the given userName"""
    return scim_client.post(
        reverse("scim:users"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": email, "primary": True}],
                "active": True,
                "userName": username,
                "name": {"givenName": "Dupe", "familyName": "User"},
            }
        ),
    )


def test_scim_user_post_duplicate_is_redacted_conflict(scim_client):
    """A POST that fails a unique constraint answers 409 without the row"""
    existing = UserFactory.create()
    user_count = User.objects.count()

    resp = _post_user(scim_client, existing.username, "duplicate@example.com")

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {resp.content}"
    assert resp.json()["detail"] == INTEGRITY_ERROR_DETAIL
    assert User.objects.count() == user_count


def test_scim_user_put_duplicate_is_redacted_conflict(scim_client):
    """A PUT that fails a unique constraint answers 409 without the row"""
    user = UserFactory.create()
    other = UserFactory.create()

    resp = scim_client.put(
        f"{reverse('scim:users')}/{user.scim_id}",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.USER],
                "emails": [{"value": user.email, "primary": True}],
                "active": True,
                "userName": other.username,
                "name": {"givenName": "Jimmy", "familyName": "Smith"},
            }
        ),
    )

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {resp.content}"
    assert resp.json()["detail"] == INTEGRITY_ERROR_DETAIL

    user.refresh_from_db()

    assert user.username != other.username


def test_scim_user_patch_duplicate_is_conflict_not_server_error(scim_client):
    """
    A PATCH that fails a unique constraint answers 409, not 500.

    django_scim's PatchView has no IntegrityError handling at all, so this
    reached dispatch as an unhandled exception. A duplicate userName never
    succeeds on a retry, and a client that treats 500 as retryable will keep
    sending it.
    """
    user = UserFactory.create()
    other = UserFactory.create()

    resp = _patch_replace(scim_client, user, {"userName": other.username})

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {resp.content}"
    assert resp.json()["detail"] == INTEGRITY_ERROR_DETAIL

    user.refresh_from_db()

    assert user.username != other.username


def test_scim_integrity_error_logs_what_it_withholds(scim_client, caplog):
    """The database text belongs in the application log, not the response"""
    existing = UserFactory.create()

    with caplog.at_level(logging.ERROR):
        resp = _post_user(scim_client, existing.username, "duplicate@example.com")

    body = resp.content.decode("utf-8")

    assert "DETAIL" not in body
    assert existing.username not in body
    assert "users_user" not in body

    assert "violates unique constraint" in caplog.text


def test_scim_integrity_error_honors_expose_scim_exceptions(scim_client, mocker):
    """
    EXPOSE_SCIM_EXCEPTIONS decides whether internal exception text reaches the
    client, and it now covers integrity errors like every other exception.
    """
    existing = UserFactory.create()

    mocker.patch.object(scim_settings, "EXPOSE_SCIM_EXCEPTIONS", new=True)

    resp = _post_user(scim_client, existing.username, "duplicate@example.com")

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {resp.content}"
    assert "violates unique constraint" in resp.json()["detail"]


# The shape the issue was filed over: a NOT NULL violation, where Postgres puts
# the whole failing row in DETAIL rather than just the colliding key. Both known
# routes to one are closed upstream of the write, so the error is injected here.
NOT_NULL_VIOLATION = (
    'null value in column "name" of relation "users_user" '
    "violates not-null constraint\n"
    "DETAIL:  Failing row contains (1863408, , 2026-08-07 18:38:14.503726+00, "
    "f, victim@example.com, victim@example.com, null, f, t).\n"
)


def test_scim_integrity_error_does_not_echo_the_failing_row(scim_client, mocker):
    """A NOT NULL violation must not put the row it failed on in the body"""
    mocker.patch.object(
        UserAdapter, "save", side_effect=IntegrityError(NOT_NULL_VIOLATION)
    )

    resp = _post_user(scim_client, "rowecho@example.com", "rowecho@example.com")

    body = resp.content.decode("utf-8")

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {body}"
    assert resp.json()["detail"] == INTEGRITY_ERROR_DETAIL
    assert "victim@example.com" not in body
    assert "Failing row contains" not in body


def test_scim_group_post_duplicate_is_redacted_conflict(scim_client):
    """
    Groups is served by django_scim's stock view unless we shadow it.

    `mitol.scim.urls` mounts `django_scim.urls` alongside its own patterns, so
    the endpoint is live on the default adapter and `auth.Group`, and leaked
    the driver text exactly as Users did.
    """
    Group.objects.create(name="dupegroup")

    resp = scim_client.post(
        reverse("scim:groups"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.GROUP],
                "displayName": "dupegroup",
            }
        ),
    )

    assert resp.status_code == HTTPStatus.CONFLICT, f"Response: {resp.content}"
    assert resp.json()["detail"] == INTEGRITY_ERROR_DETAIL
    assert "auth_group" not in resp.content.decode("utf-8")
    assert Group.objects.filter(name="dupegroup").count() == 1


def test_scim_group_search_is_not_shadowed_by_group_detail(scim_client):
    """`Groups/.search` must reach the search view, not `Groups/<uuid>`"""
    group = Group.objects.create(name="searchablegroup")

    resp = scim_client.post(
        "/scim/v2/Groups/.search",
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.SERACH_REQUEST],
                "filter": f"id eq {json.dumps(str(group.pk))}",
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Response: {resp.content}"
    assert resp.json()["schemas"] == [constants.SchemaURI.LIST_RESPONSE]


def test_scim_bulk_integrity_error_is_redacted(scim_client):
    """A per-operation 409 inside a Bulk response carries the fixed detail too"""
    existing = UserFactory.create()

    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "post",
                        "bulkId": "bulk-duplicate",
                        "path": "/Users",
                        "data": {
                            "schemas": [constants.SchemaURI.USER],
                            "emails": [
                                {"value": "duplicate@example.com", "primary": True}
                            ],
                            "active": True,
                            "userName": existing.username,
                            "name": {"givenName": "Dupe", "familyName": "User"},
                        },
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK, f"Response: {resp.content}"

    body = resp.content.decode("utf-8")
    operation = resp.json()["Operations"][0]

    assert operation["status"] == str(HTTPStatus.CONFLICT.value)
    assert operation["response"]["detail"] == INTEGRITY_ERROR_DETAIL
    assert "DETAIL" not in body
    assert existing.username not in body


def _emails(value):
    """Return a SCIM emails attribute holding one primary address"""
    return [{"value": value, "primary": True}]


@pytest.mark.parametrize(
    "value",
    [
        {"emails": _emails("New.Address@example.com")},
        {"emails": _emails("New.Address@example.com"), "userName": None},
        {"emails": _emails("New.Address@example.com"), "userName": ""},
        {"emails": _emails("New.Address@example.com"), "userName": "  "},
    ],
)
def test_scim_user_patch_email_change_moves_username(scim_client, value):
    """A username that was the old email follows the new one"""
    user = UserFactory.create(email="old@example.com", username="old@example.com")

    resp = _patch_replace(scim_client, user, value)

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == "New.Address@example.com"
    assert user.username == "new.address@example.com"
    assert user.scim_username == "new.address@example.com"


def test_scim_user_patch_email_change_with_path_moves_username(scim_client):
    """The spec-compliant form of an email change moves the username too"""
    user = UserFactory.create(email="old@example.com", username="old@example.com")

    resp = _patch_ops(
        scim_client,
        user,
        [{"op": "replace", "path": "emails", "value": _emails("new@example.com")}],
    )

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.username == "new@example.com"


@pytest.mark.parametrize("sent_username", ["chosen", "old@example.com"])
@pytest.mark.parametrize("username_first", [True, False])
def test_scim_user_patch_email_change_keeps_a_sent_username(
    scim_client, sent_username, username_first
):
    """A userName anywhere in the same PATCH is taken as sent"""
    user = UserFactory.create(email="old@example.com", username="old@example.com")
    attrs = [("userName", sent_username), ("emails", _emails("new@example.com"))]
    if not username_first:
        attrs.reverse()

    resp = _patch_replace(scim_client, user, dict(attrs))

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == "new@example.com"
    assert user.username == sent_username


@pytest.mark.parametrize("username_first", [True, False])
def test_scim_user_patch_email_change_keeps_a_username_sent_in_another_op(
    scim_client, username_first
):
    """A userName in a separate operation of the same PATCH is taken as sent"""
    user = UserFactory.create(email="old@example.com", username="old@example.com")
    ops = [
        {"op": "replace", "path": "userName", "value": "old@example.com"},
        {"op": "replace", "path": "emails", "value": _emails("new@example.com")},
    ]
    if not username_first:
        ops.reverse()

    resp = _patch_ops(scim_client, user, ops)

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == "new@example.com"
    assert user.username == "old@example.com"


def test_scim_user_patch_email_change_moves_a_mixed_case_username(scim_client):
    """A username that was the old email in another case moves too"""
    user = UserFactory.create(email="Old@Example.com", username="old@EXAMPLE.com")

    resp = _patch_replace(scim_client, user, {"emails": _emails("new@example.com")})

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.username == "new@example.com"


def test_scim_user_patch_email_change_keeps_a_username_that_was_not_the_email(
    scim_client,
):
    """Only a username that tracked the email moves with it"""
    user = UserFactory.create(email="old@example.com", username="handle")

    resp = _patch_replace(scim_client, user, {"emails": _emails("new@example.com")})

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == "new@example.com"
    assert user.username == "handle"


def test_scim_user_patch_email_change_keeps_username_on_collision(scim_client, caplog):
    """The email still updates when another user holds it as a username"""
    UserFactory.create(email="other@example.com", username="New@example.com")
    user = UserFactory.create(email="old@example.com", username="old@example.com")

    with caplog.at_level(logging.WARNING, logger="mitol.scim.adapters"):
        resp = _patch_replace(scim_client, user, {"emails": _emails("new@example.com")})

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == "new@example.com"
    assert user.username == "old@example.com"
    assert "another user already has it as a username" in caplog.text


def test_scim_user_patch_email_change_keeps_username_when_email_is_too_long(
    scim_client, caplog
):
    """The email still updates when it won't fit the username column"""
    long_email = f"{'a' * 60}@{'b' * 60}.{'c' * 60}.com"
    username_max_length = User._meta.get_field("username").max_length  # noqa: SLF001
    assert len(long_email) > username_max_length
    user = UserFactory.create(email="old@example.com", username="old@example.com")

    with caplog.at_level(logging.WARNING, logger="mitol.scim.adapters"):
        resp = _patch_replace(scim_client, user, {"emails": _emails(long_email)})

    assert resp.status_code == HTTPStatus.OK, f"Error response: {resp.content}"
    user.refresh_from_db()
    assert user.email == long_email
    assert user.username == "old@example.com"
    assert "it is longer than username allows" in caplog.text


def test_bulk_patch_email_change_moves_username(scim_client):
    """A /Bulk PATCH of only the email moves a username that was the email"""
    user = UserFactory.create(email="old@example.com", username="old@example.com")

    resp = scim_client.post(
        reverse("ol-scim:bulk"),
        content_type="application/scim+json",
        data=json.dumps(
            {
                "schemas": [constants.SchemaURI.BULK_REQUEST],
                "Operations": [
                    {
                        "method": "patch",
                        "bulkId": "1",
                        "path": f"/Users/{user.scim_id}",
                        "data": {
                            "schemas": [constants.SchemaURI.PATCH_OP],
                            "Operations": [
                                {
                                    "op": "replace",
                                    "value": {"emails": _emails("New@example.com")},
                                }
                            ],
                        },
                    }
                ],
            }
        ),
    )

    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["Operations"][0]["status"] == "200"
    user.refresh_from_db()
    assert user.email == "New@example.com"
    assert user.username == "new@example.com"
