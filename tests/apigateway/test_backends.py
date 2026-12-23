"""Tests for the API gateway authentication backends."""

import base64
import datetime
import json
import logging

import faker
import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import is_password_usable
from django.db import IntegrityError, connection, transaction
from django.db.models.signals import post_save, pre_save
from django.test.utils import CaptureQueriesContext
from main.utils import generate_apisix_request, generate_fake_apisix_payload
from mitol.apigateway.backends import (
    ApisixRemoteUserBackend,
    RemoteUserCustomFieldBackend,
)
from mitol.apigateway.signals import user_synced
from mitol.common.factories.defaults import SsoUserFactory
from users.models import UserProfile

FAKE = faker.Faker()
User = get_user_model()


@pytest.mark.django_db
@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("has_value", [False, True])
def test_configure_user_updates_fields(settings, override, has_value):
    """configure_user only overwrites a tuple-mapped field when allowed to."""
    # Mock settings
    id_field = settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {
            "email": ("email", override),
            "preferred_username": "username",
        },
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True

    # Create user and request
    test_user = SsoUserFactory.create()

    payload, user_info = generate_fake_apisix_payload(user=test_user)
    assert test_user.email == user_info.get("email")
    request = generate_apisix_request("request", payload)
    if has_value:
        test_user.email = "updated@email.com"
    else:
        test_user.email = User._meta.get_field("email").get_default()  # noqa: SLF001

    test_user.save()

    backend = ApisixRemoteUserBackend()
    backend.configure_user(request, test_user, created=True)
    test_user = User.objects.get(global_id=user_info.get(id_field))
    if override or not has_value:
        assert test_user.email == user_info.get("email")
    else:
        # If not overriding, the email should remain unchanged
        assert test_user.email == "updated@email.com"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_aauthenticate_existing_user():
    """Async authenticate should resolve an existing user, matching authenticate()."""
    test_user = await sync_to_async(SsoUserFactory.create)()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = await sync_to_async(generate_apisix_request)("request", payload)

    backend = ApisixRemoteUserBackend()
    result = await backend.aauthenticate(request, remote_user=test_user.global_id)

    assert result is not None
    assert result.global_id == test_user.global_id


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_aauthenticate_unknown_remote_user():
    """Async authenticate should return None when there's no remote_user."""
    backend = ApisixRemoteUserBackend()
    result = await backend.aauthenticate(None, remote_user=None)

    assert result is None


def test_settings_read_at_call_time(settings):
    """The backend's flags follow settings changed after it was created."""
    backend = ApisixRemoteUserBackend()

    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "scim_external_id"
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = False
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True

    assert backend.lookup_field == "scim_external_id"
    assert backend.create_unknown_user is False
    assert backend.update_known_user is True

    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "global_id"
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = False

    assert backend.lookup_field == "global_id"
    assert backend.create_unknown_user is True
    assert backend.update_known_user is False


@pytest.mark.django_db
@pytest.mark.parametrize("create_unknown_user", [False, True])
def test_authenticate_honors_lookup_field(settings, create_unknown_user):
    """Existing users are found on MITOL_APIGATEWAY_USER_LOOKUP_FIELD."""
    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "scim_external_id"
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = create_unknown_user
    test_user = SsoUserFactory.create(scim_external_id=FAKE.unique.uuid4())
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=test_user.scim_external_id
    )

    assert result == test_user
    assert User.objects.count() == 1


@pytest.mark.django_db
def test_authenticate_unknown_user_without_create(settings):
    """With creation off, an unknown remote user doesn't authenticate."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = False
    payload, user_info = generate_fake_apisix_payload()
    request = generate_apisix_request("request", payload)

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD]
    )

    assert result is None
    assert not User.objects.exists()


@pytest.mark.django_db
def test_authenticate_channels_scope():
    """A Channels scope dict, which has no user attribute, still authenticates."""
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    scope = generate_apisix_request("scope", payload)

    result = ApisixRemoteUserBackend().authenticate(
        scope, remote_user=test_user.global_id
    )

    assert result == test_user


@pytest.mark.django_db
def test_authenticate_same_user_configures_without_lookup(
    mocker, settings, django_assert_num_queries
):
    """
    A request user matching the remote user is reused but still configured.
    """
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = False
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)
    request.user = test_user
    backend = ApisixRemoteUserBackend()
    configure_user = mocker.spy(backend, "configure_user")

    # Only the savepoint from transaction.atomic(), no user lookup.
    with django_assert_num_queries(2):
        result = backend.authenticate(request, remote_user=test_user.global_id)

    assert result is test_user
    configure_user.assert_called_once_with(request, test_user, created=False)


@pytest.mark.django_db
def test_authenticate_same_user_non_string_lookup_field(
    settings, django_assert_num_queries
):
    """
    The request user is reused when its lookup field isn't a string (here the
    integer pk; a UUIDField behaves the same), since the header value is.
    """
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = False
    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "id"
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)
    request.user = test_user

    # Only the savepoint from transaction.atomic(), no user lookup.
    with django_assert_num_queries(2):
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=str(test_user.pk)
        )

    assert result is test_user


class KeywordCreatedBackend(RemoteUserCustomFieldBackend):
    """Minimal subclass whose configure_user takes created as keyword-only."""

    lookup_field = "global_id"
    create_unknown_user = False

    def configure_user(self, request, user, *, created=True):  # noqa: ARG002
        """Record the call."""
        user.configured_as_created = created
        return user


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_base_aauthenticate_delegates_to_authenticate():
    """RemoteUserCustomFieldBackend.aauthenticate runs the sync path."""
    test_user = await sync_to_async(SsoUserFactory.create)()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = await sync_to_async(generate_apisix_request)("request", payload)

    result = await KeywordCreatedBackend().aauthenticate(
        request, remote_user=test_user.global_id
    )

    assert result.pk == test_user.pk
    assert result.configured_as_created is False


def _userinfo_request(user_info):
    """Build a request carrying user_info as the encoded userinfo header."""
    payload = base64.b64encode(json.dumps(user_info).encode()).decode()
    return generate_apisix_request("request", payload)


def _user_updates(queries):
    """Return the UPDATE statements on the user table."""
    table = User._meta.db_table  # noqa: SLF001
    return [q["sql"] for q in queries if q["sql"].startswith(f'UPDATE "{table}"')]


def _profile_updates(queries):
    """Return the UPDATE statements on the UserProfile table."""
    table = UserProfile._meta.db_table  # noqa: SLF001
    return [q["sql"] for q in queries if q["sql"].startswith(f'UPDATE "{table}"')]


@pytest.mark.django_db
def test_configure_user_skips_absent_header_keys(settings):
    """A mapped key missing from the userinfo leaves the field alone."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    email = test_user.email
    request = _userinfo_request(
        {"sub": test_user.global_id, "preferred_username": "renamed"}
    )

    ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    test_user.refresh_from_db()
    assert test_user.email == email
    assert test_user.username == "renamed"


@pytest.mark.django_db
def test_configure_user_writes_nothing_when_unchanged(settings):
    """Headers matching the stored user don't write the row."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    assert _user_updates(queries.captured_queries) == []


@pytest.mark.django_db
def test_configure_user_updates_only_changed_columns(settings):
    """A changed header writes that column and updated_on, nothing else."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    updated_on = test_user.updated_on
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "email": "changed@example.com"})

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    [update] = _user_updates(queries.captured_queries)
    assert '"email"' in update
    assert '"updated_on"' in update
    assert '"username"' not in update
    assert '"first_name"' not in update
    test_user.refresh_from_db()
    assert test_user.email == "changed@example.com"
    assert test_user.updated_on > updated_on


@pytest.mark.django_db
def test_configure_user_keeps_stored_value_on_unique_conflict(settings, caplog):
    """A new value taken by another row leaves the user as stored, unsaved."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    SsoUserFactory.create(username="taken")
    test_user = SsoUserFactory.create()
    username, updated_on = test_user.username, test_user.updated_on
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "preferred_username": "taken"})

    with caplog.at_level(logging.ERROR, logger="mitol.apigateway.backends"):
        result = ApisixRemoteUserBackend().configure_user(
            request, test_user, created=False
        )

    assert result is test_user
    assert (test_user.username, test_user.updated_on) == (username, updated_on)
    test_user.refresh_from_db()
    assert (test_user.username, test_user.updated_on) == (username, updated_on)
    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert f"['username'] of {User._meta.label} pk={test_user.pk}" in caplog.text  # noqa: SLF001
    assert "users_user_username_key" in caplog.text
    assert "taken" not in caplog.text


@pytest.mark.django_db
def test_authenticate_saves_other_changes_on_unique_conflict(settings, caplog):
    """
    The user found by sub authenticates when one mapped value conflicts, and
    the other changes still save, so the failed write didn't abort the
    authentication transaction.
    """
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    SsoUserFactory.create(username="taken")
    test_user = SsoUserFactory.create()
    username = test_user.username
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request(
        {**user_info, "preferred_username": "taken", "email": "moved@example.com"}
    )

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=test_user.global_id
    )

    assert result == test_user
    test_user.refresh_from_db()
    assert (test_user.username, test_user.email) == (username, "moved@example.com")
    assert "kept the stored ['username'] of" in caplog.text


@pytest.mark.django_db
def test_configure_user_logs_unnamed_constraint_without_none(settings, caplog, mocker):
    """A driver that gives no constraint name doesn't log the string "None"."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    mocker.patch("mitol.apigateway.backends._constraint_name", return_value=None)
    SsoUserFactory.create(username="taken")
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "preferred_username": "taken"})

    with caplog.at_level(logging.ERROR, logger="mitol.apigateway.backends"):
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    assert "the new values violate an unnamed constraint" in caplog.text
    assert "None" not in caplog.text


@pytest.mark.django_db
def test_authenticate_fails_when_deactivation_violates_a_constraint(settings):
    """
    A deactivation that a constraint rejects on its own (e.g. one that needs a
    timestamp saved with it) fails authentication rather than leaving the
    user active, and the transaction rolls back the other changes.
    """
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {
            "sub": "global_id",
            "preferred_username": "username",
            "given_name": "first_name",
            "active": "is_active",
        },
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    SsoUserFactory.create(username="taken")
    test_user = SsoUserFactory.create(first_name="Old", is_active=True)
    request = _userinfo_request(
        {
            "sub": test_user.global_id,
            "preferred_username": "taken",
            "given_name": "New",
            "active": False,
        }
    )

    def reject_is_active(sender, instance, update_fields, **kwargs):  # noqa: ARG001
        if update_fields and "is_active" in update_fields:
            msg = "is_active needs a deactivation timestamp"
            raise IntegrityError(msg)

    pre_save.connect(reject_is_active, sender=User)
    try:
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=test_user.global_id
        )
    finally:
        pre_save.disconnect(reject_is_active, sender=User)

    assert result is None
    test_user.refresh_from_db()
    assert (test_user.is_active, test_user.first_name) == (True, "Old")


@pytest.mark.django_db
def test_configure_user_instance_matches_row_after_partial_conflict(settings):
    """
    When a column after a saved one fails, a post_save receiver never sees the
    rejected value, and the instance's auto_now timestamp is the row's, not
    the one the failed save stamped.
    """
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"given_name": "first_name", "sub": "global_id"},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    other = SsoUserFactory.create()
    test_user = SsoUserFactory.create(first_name="Old")
    global_id = test_user.global_id
    request = _userinfo_request({"sub": other.global_id, "given_name": "New"})

    seen = []

    def record_save(sender, instance, **kwargs):  # noqa: ARG001
        seen.append(instance.global_id)

    post_save.connect(record_save, sender=User)
    try:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)
    finally:
        post_save.disconnect(record_save, sender=User)

    stored = User.objects.get(pk=test_user.pk)
    assert (stored.first_name, stored.global_id) == ("New", global_id)
    assert (test_user.first_name, test_user.global_id) == ("New", global_id)
    assert seen == [global_id]
    assert test_user.updated_on == stored.updated_on


@pytest.mark.django_db
def test_configure_user_compares_header_values_as_the_field_type(settings):
    """A header 123 for a CharField holding "123" writes nothing and sends no signal."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"given_name": "first_name"},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create(first_name="123")
    request = _userinfo_request({"sub": test_user.global_id, "given_name": 123})
    saves = []

    def record_save(sender, instance, **kwargs):  # noqa: ARG001
        saves.append(instance)

    post_save.connect(record_save, sender=User)
    try:
        with CaptureQueriesContext(connection) as queries:
            ApisixRemoteUserBackend().configure_user(request, test_user, created=False)
    finally:
        post_save.disconnect(record_save, sender=User)

    assert _user_updates(queries.captured_queries) == []
    assert saves == []


@pytest.mark.django_db
def test_authenticate_creates_user_from_a_header_needing_conversion(settings):
    """A header 123 for a CharField is inserted as "123" and not saved again."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"preferred_username": "username", "given_name": "first_name"},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "given_name": 123})
    update_fields = []

    def record_save(sender, instance, created, **kwargs):  # noqa: ARG001
        if not created:
            update_fields.append(kwargs["update_fields"])

    post_save.connect(record_save, sender=User)
    try:
        with CaptureQueriesContext(connection) as queries:
            user = ApisixRemoteUserBackend().authenticate(
                request, remote_user=user_info["sub"]
            )
    finally:
        post_save.disconnect(record_save, sender=User)

    assert user.first_name == "123"
    assert not [
        update
        for update in _user_updates(queries.captured_queries)
        if '"first_name"' in update
    ]
    assert not [fields for fields in update_fields if "first_name" in (fields or ())]


@pytest.mark.django_db
def test_configure_user_compares_related_header_values_as_the_field_type(settings):
    """A header 12 for a related CharField holding "12" writes nothing."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {},
        "additional_models": {
            "users.UserProfile": [("country_code", "country_code", "")],
        },
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    UserProfile.objects.create(user=test_user, country_code="12")
    request = _userinfo_request({"sub": test_user.global_id, "country_code": 12})

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    assert _profile_updates(queries.captured_queries) == []


@pytest.mark.django_db
def test_configure_user_compares_a_naive_datetime_header_as_aware(settings):
    """A naive datetime header equal to the stored value writes nothing."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"joined": "date_joined"},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create(
        date_joined=datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC)
    )
    request = _userinfo_request(
        {"sub": test_user.global_id, "joined": "2024-01-01T00:00:00"}
    )

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    assert _user_updates(queries.captured_queries) == []


@pytest.mark.django_db
def test_authenticate_refuses_an_unconvertible_header_value(settings, caplog):
    """A header value the field can't convert fails the login and is logged."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {},
        "additional_models": {
            "users.UserProfile": [("email_optin", "email_optin", False)],
        },
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    UserProfile.objects.create(user=test_user, email_optin=True)
    request = _userinfo_request(
        {"sub": test_user.global_id, "email_optin": "not a boolean"}
    )

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=test_user.global_id
    )

    assert result is None
    assert "Unable to authenticate api gateway user" in caplog.text
    assert "ValidationError" in caplog.text
    assert UserProfile.objects.get(user=test_user).email_optin is True


@pytest.mark.django_db
def test_authenticate_creates_user_from_header_values(settings):
    """A new user is inserted with its mapped values, active, without a password."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request(user_info)

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info["sub"]
    )

    user = User.objects.get(global_id=user_info["sub"])
    assert result == user
    assert user.username == user_info["preferred_username"]
    assert user.email == user_info["email"]
    assert user.is_active
    assert not user.has_usable_password()


@pytest.mark.django_db
def test_authenticate_creates_user_beside_a_blank_username(settings):
    """
    Creating a user doesn't insert placeholder values first.

    An insert with username="" would collide with an existing blank username,
    as two concurrent first logins collide with each other.
    """
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    SsoUserFactory.create(username="")
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request(user_info)

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info["sub"]
    )

    assert result is not None
    assert result.username == user_info["preferred_username"]


@pytest.mark.django_db
def test_authenticate_refuses_unknown_identity_with_inactive_email(settings, caplog):
    """An unknown identity with an inactive account's email gets no new account."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    inactive = SsoUserFactory.create(is_active=False, email="Someone@Example.com")
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "email": "someone@example.com"})

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info["sub"]
    )

    assert result is None
    assert User.objects.count() == 1
    assert "refused_inactive_email_match" in caplog.text
    assert f"inactive_user_id={inactive.pk}" in caplog.text


@pytest.mark.django_db
def test_authenticate_known_identity_unaffected_by_inactive_email(settings):
    """The inactive-email refusal applies only to identities with no user."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    SsoUserFactory.create(
        is_active=False, email="someone@example.com", username="retired"
    )
    test_user = SsoUserFactory.create(email="someone@example.com")
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=test_user.global_id
    )

    assert result == test_user


@pytest.mark.django_db
def test_authenticate_known_identity_whose_header_email_is_inactive_only(settings):
    """A known identity is found before the inactive-email check runs."""
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = False
    SsoUserFactory.create(is_active=False, email="Old@Example.com", username="retired")
    test_user = SsoUserFactory.create(email="current@example.com")
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "email": "old@example.com"})

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=test_user.global_id
    )

    assert result == test_user


@pytest.mark.django_db
def test_authenticate_unknown_identity_with_a_non_string_email(settings):
    """A non-string email claim skips the inactive-email check, not the login."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "email": ["someone@example.com"]})

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info["sub"]
    )

    assert result is not None
    assert result.global_id == user_info["sub"]


@pytest.fixture
def profile_map(settings):
    """Map country_code and email_optin onto users.UserProfile."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        **settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP,
        "additional_models": {
            "users.UserProfile": [
                ("country_code", "country_code", ""),
                ("email_optin", "email_optin", False),
            ],
        },
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True


@pytest.mark.django_db
@pytest.mark.usefixtures("profile_map")
def test_configure_user_creates_additional_model_with_defaults():
    """An absent key takes the mapped default when the related row is created."""
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "country_code": "US"})

    ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    profile = UserProfile.objects.get(user=test_user)
    assert profile.country_code == "US"
    assert profile.email_optin is False


@pytest.mark.django_db
@pytest.mark.usefixtures("profile_map")
def test_configure_user_additional_model_keeps_absent_and_unchanged():
    """An existing related row isn't written for absent or matching keys."""
    test_user = SsoUserFactory.create()
    UserProfile.objects.create(user=test_user, country_code="US", email_optin=True)
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "country_code": "US"})

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    table = UserProfile._meta.db_table  # noqa: SLF001
    assert not [
        q for q in queries.captured_queries if q["sql"].startswith(f'UPDATE "{table}"')
    ]
    assert UserProfile.objects.get(user=test_user).email_optin is True


@pytest.mark.django_db
@pytest.mark.usefixtures("profile_map")
def test_configure_user_additional_model_updates_changed_field():
    """A changed key on an existing related row writes only that field."""
    test_user = SsoUserFactory.create()
    UserProfile.objects.create(user=test_user, country_code="US", email_optin=True)
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = _userinfo_request({**user_info, "country_code": "CA"})

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    [update] = _profile_updates(queries.captured_queries)
    assert '"country_code"' in update
    assert '"updated_on"' in update
    assert '"email_optin"' not in update
    profile = UserProfile.objects.get(user=test_user)
    assert profile.country_code == "CA"
    assert profile.email_optin is True


@pytest.mark.django_db
def test_configure_user_additional_model_settable_property(settings, monkeypatch):
    """A mapped settable property on a related model saves the column it set."""
    monkeypatch.setattr(
        UserProfile,
        "country",
        property(
            lambda profile: profile.country_code,
            lambda profile, value: setattr(profile, "country_code", value.upper()),
        ),
        raising=False,
    )
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {},
        "additional_models": {"users.UserProfile": [("country", "country", "")]},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    UserProfile.objects.create(user=test_user, country_code="US", email_optin=True)
    request = _userinfo_request({"sub": test_user.global_id, "country": "ca"})

    with CaptureQueriesContext(connection) as queries:
        ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    [update] = _profile_updates(queries.captured_queries)
    assert '"country_code"' in update
    assert '"email_optin"' not in update
    assert UserProfile.objects.get(user=test_user).country_code == "CA"


def _display_name(user):
    """Join the name columns, as a settable name property's getter would."""
    return f"{user.first_name} {user.last_name}"


def _set_display_name(user, value):
    """Split a full name into the name columns, normalizing whitespace."""
    user.first_name, _, user.last_name = " ".join(value.split()).partition(" ")


def _display_name_or_none(user):
    """Join the name columns, or return None while both are empty."""
    return _display_name(user).strip() or None


@pytest.mark.django_db
def test_configure_user_settable_property_saves_its_columns(settings, monkeypatch):
    """
    A mapped settable property saves the columns it changed, once.

    The getter normalizes whitespace, so it never returns the header value
    as given; a second request with the same header must not write again.
    """
    monkeypatch.setattr(
        User, "display_name", property(_display_name, _set_display_name), raising=False
    )
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"name": "display_name"},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create(first_name="Old", last_name="Name")
    request = _userinfo_request({"sub": test_user.global_id, "name": "Mary  Smith"})
    backend = ApisixRemoteUserBackend()

    with CaptureQueriesContext(connection) as first:
        backend.configure_user(request, test_user, created=False)
    with CaptureQueriesContext(connection) as second:
        backend.configure_user(request, test_user, created=False)

    [update] = _user_updates(first.captured_queries)
    assert '"first_name"' in update
    assert '"last_name"' in update
    assert '"email"' not in update
    assert _user_updates(second.captured_queries) == []
    test_user.refresh_from_db()
    assert (test_user.first_name, test_user.last_name) == ("Mary", "Smith")


@pytest.mark.parametrize(
    ("getter", "names", "expected"),
    [
        (_display_name, ("", ""), ("Mary", "Smith")),
        (_display_name_or_none, ("", ""), ("Mary", "Smith")),
        (_display_name, ("Old", "Name"), ("Old", "Name")),
    ],
)
@pytest.mark.django_db
def test_configure_user_tuple_mapped_settable_property(
    settings, monkeypatch, getter, names, expected
):
    """
    A ("prop", False) entry fills a settable property only while it is unset.

    Unset means the getter returns None or an empty or whitespace-only string;
    with both name columns empty _display_name returns " " and
    _display_name_or_none returns None.
    """
    monkeypatch.setattr(
        User, "display_name", property(getter, _set_display_name), raising=False
    )
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"name": ("display_name", False)},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    first_name, last_name = names
    test_user = SsoUserFactory.create(first_name=first_name, last_name=last_name)
    request = _userinfo_request({"sub": test_user.global_id, "name": "Mary Smith"})

    ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    test_user.refresh_from_db()
    assert (test_user.first_name, test_user.last_name) == expected


def _group_label(user):
    """Read a relation, as a getter can only do on a saved user."""
    return user.first_name if user.groups.exists() else ""


@pytest.mark.django_db
def test_configure_user_tuple_mapped_property_reading_a_relation(settings, monkeypatch):
    """The unset check reads the getter on this user, not on an unsaved one."""
    monkeypatch.setattr(
        User,
        "group_label",
        property(_group_label, lambda user, value: setattr(user, "first_name", value)),
        raising=False,
    )
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"name": ("group_label", False)},
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create(first_name="")
    request = _userinfo_request({"sub": test_user.global_id, "name": "Mary"})

    ApisixRemoteUserBackend().configure_user(request, test_user, created=False)

    test_user.refresh_from_db()
    assert test_user.first_name == "Mary"


@pytest.mark.django_db
def test_authenticate_creates_user_when_an_active_account_shares_the_email(settings):
    """An inactive match is not refused when an active account has the email too."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    SsoUserFactory.create(
        is_active=False, email="someone@example.com", username="retired"
    )
    SsoUserFactory.create(email="someone@example.com", username="current")
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "email": "someone@example.com"})

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user=user_info["sub"]
    )

    assert result is not None
    assert result.global_id == user_info["sub"]


@pytest.mark.django_db
def test_new_user_defaults_are_active_without_a_usable_password():
    """A gateway-created user starts active, with an unusable password."""
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request(user_info)

    defaults = ApisixRemoteUserBackend().new_user_defaults(request)

    assert defaults["is_active"] is True
    assert not is_password_usable(defaults["password"])
    assert defaults["username"] == user_info["preferred_username"]
    assert "global_id" not in defaults


@pytest.mark.django_db
def test_authenticate_refuses_inactive_email_when_email_is_the_lookup_field(
    settings, caplog
):
    """With email as the lookup field, a case variant of an inactive one is refused."""
    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "email"
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    inactive = SsoUserFactory.create(is_active=False, email="Someone@Example.com")
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "email": "someone@example.com"})

    result = ApisixRemoteUserBackend().authenticate(
        request, remote_user="someone@example.com"
    )

    assert result is None
    assert User.objects.count() == 1
    assert f"inactive_user_id={inactive.pk}" in caplog.text


@pytest.mark.django_db
def test_authenticate_creates_user_with_tuple_mapped_field_in_one_insert(settings):
    """A tuple entry, e.g. ("first_name", False), is part of the INSERT too."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {
            "email": "email",
            "preferred_username": "username",
            "name": ("first_name", False),
        },
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "name": "Mary"})

    with CaptureQueriesContext(connection) as queries:
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=user_info["sub"]
        )

    assert result.first_name == "Mary"
    assert not [
        update
        for update in _user_updates(queries.captured_queries)
        if '"first_name"' in update
    ]


@pytest.mark.parametrize("model_field", ["display_name", ("display_name", False)])
@pytest.mark.django_db
def test_authenticate_creates_user_with_settable_property_in_one_insert(
    settings, monkeypatch, model_field
):
    """A mapped settable property, plain or in a tuple, is part of the INSERT."""
    # Options caches the model's property names on first use. Read the cache
    # before adding the property, so teardown restores it without display_name.
    property_names = User._meta._property_names  # noqa: SLF001
    monkeypatch.setitem(
        User._meta.__dict__,  # noqa: SLF001
        "_property_names",
        frozenset({*property_names, "display_name"}),
    )
    monkeypatch.setattr(
        User, "display_name", property(_display_name, _set_display_name), raising=False
    )
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {
            "email": "email",
            "preferred_username": "username",
            "name": model_field,
        },
        "additional_models": {},
    }
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    _, user_info = generate_fake_apisix_payload()
    request = _userinfo_request({**user_info, "name": "Mary Smith"})

    with CaptureQueriesContext(connection) as queries:
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=user_info["sub"]
        )

    assert (result.first_name, result.last_name) == ("Mary", "Smith")
    # The testapp's SCIM mixin stamps scim_id after create; nothing else writes.
    assert not [
        update
        for update in _user_updates(queries.captured_queries)
        if '"first_name"' in update or '"last_name"' in update
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("existing", [False, True])
def test_user_synced_sent_after_commit(
    settings, synced_receiver, django_capture_on_commit_callbacks, existing
):
    """user_synced waits for the commit and says whether the user is new."""
    settings.MITOL_APIGATEWAY_USERINFO_CREATE = True
    test_user = SsoUserFactory.create() if existing else None
    payload, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    with django_capture_on_commit_callbacks() as callbacks:
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=user_info["sub"]
        )
        synced_receiver.assert_not_called()

    assert len(callbacks) == 1
    callbacks[0]()
    synced_receiver.assert_called_once_with(
        signal=user_synced,
        sender=ApisixRemoteUserBackend,
        request=request,
        user=result,
        decoded_headers=user_info,
        created=not existing,
    )


@pytest.mark.django_db
def test_user_synced_sent_for_channels_scope(
    synced_receiver, django_capture_on_commit_callbacks
):
    """A Channels authentication sends user_synced with the scope."""
    test_user = SsoUserFactory.create()
    payload, user_info = generate_fake_apisix_payload(user=test_user)
    scope = generate_apisix_request("scope", payload)

    with django_capture_on_commit_callbacks(execute=True):
        ApisixRemoteUserBackend().authenticate(scope, remote_user=test_user.global_id)

    synced_receiver.assert_called_once()
    assert synced_receiver.call_args.kwargs["request"] is scope
    assert synced_receiver.call_args.kwargs["decoded_headers"] == user_info


@pytest.mark.django_db
@pytest.mark.usefixtures("failing_synced_receiver")
def test_user_synced_receiver_error_is_logged_and_later_receivers_run(
    mocker, django_capture_on_commit_callbacks, caplog
):
    """A receiver that raises is logged, and receivers after it still run."""
    later_receiver = mocker.Mock()
    # The fixture's receiver was connected first, so it runs first.
    user_synced.connect(later_receiver, dispatch_uid="test_later_receiver")
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    try:
        with django_capture_on_commit_callbacks(execute=True):
            ApisixRemoteUserBackend().authenticate(
                request, remote_user=test_user.global_id
            )
    finally:
        user_synced.disconnect(dispatch_uid="test_later_receiver")

    later_receiver.assert_called_once()
    assert "_failing_receiver" in caplog.text
    assert "crm down" in caplog.text


class _FailingCallableReceiver:
    """A callable instance receiver, which has no __qualname__."""

    def __call__(self, **kwargs):  # noqa: ARG002
        msg = "crm down"
        raise RuntimeError(msg)


@pytest.mark.django_db
def test_user_synced_callable_receiver_error_does_not_fail_authenticate(
    django_capture_on_commit_callbacks, caplog
):
    """
    A raising receiver without __qualname__ doesn't fail authenticate().

    send_robust() raises AttributeError logging such a receiver, so the commit
    callback must be robust too.
    """
    receiver = _FailingCallableReceiver()
    user_synced.connect(receiver, dispatch_uid="test_failing_callable_receiver")
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    try:
        with django_capture_on_commit_callbacks(execute=True):
            result = ApisixRemoteUserBackend().authenticate(
                request, remote_user=test_user.global_id
            )
    finally:
        user_synced.disconnect(dispatch_uid="test_failing_callable_receiver")

    assert result == test_user
    assert "send_user_synced" in caplog.text


@pytest.mark.django_db
def test_user_synced_not_sent_for_inactive_user(
    synced_receiver, django_capture_on_commit_callbacks
):
    """A user who isn't allowed to authenticate isn't synced."""
    test_user = SsoUserFactory.create(is_active=False)
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        result = ApisixRemoteUserBackend().authenticate(
            request, remote_user=test_user.global_id
        )

    assert result is None
    assert callbacks == []
    synced_receiver.assert_not_called()


class _CallerFailedError(Exception):
    """Rolls back the caller's transaction."""


@pytest.mark.django_db
def test_user_synced_not_sent_when_the_outer_transaction_rolls_back(
    synced_receiver, django_capture_on_commit_callbacks
):
    """A caller's transaction that rolls back takes the signal with it."""
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    def failing_request():
        with transaction.atomic():
            ApisixRemoteUserBackend().authenticate(
                request, remote_user=test_user.global_id
            )
            raise _CallerFailedError

    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(_CallerFailedError),
    ):
        failing_request()

    assert callbacks == []
    synced_receiver.assert_not_called()


@pytest.mark.django_db
def test_user_synced_not_scheduled_without_receivers(
    django_capture_on_commit_callbacks,
):
    """With no receiver connected, no commit callback is registered."""
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    with django_capture_on_commit_callbacks() as callbacks:
        ApisixRemoteUserBackend().authenticate(request, remote_user=test_user.global_id)

    assert callbacks == []


class _SubclassBackend(ApisixRemoteUserBackend):
    """A downstream subclass, as mitxonline's ApisixRemoteUserOrgBackend is."""


@pytest.mark.django_db
def test_user_synced_sender_is_always_the_base_backend(
    mocker, django_capture_on_commit_callbacks
):
    """
    A receiver scoped to ApisixRemoteUserBackend runs under a subclass backend.

    With only a receiver scoped to the subclass connected, nothing is sent and
    no commit callback is registered.
    """
    base_scoped = mocker.Mock()
    subclass_scoped = mocker.Mock()
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    user_synced.connect(
        subclass_scoped, sender=_SubclassBackend, dispatch_uid="test_subclass"
    )
    try:
        with django_capture_on_commit_callbacks() as subclass_only_callbacks:
            _SubclassBackend().authenticate(request, remote_user=test_user.global_id)
        user_synced.connect(
            base_scoped, sender=ApisixRemoteUserBackend, dispatch_uid="test_base"
        )
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            _SubclassBackend().authenticate(request, remote_user=test_user.global_id)
    finally:
        user_synced.disconnect(sender=_SubclassBackend, dispatch_uid="test_subclass")
        user_synced.disconnect(sender=ApisixRemoteUserBackend, dispatch_uid="test_base")

    assert subclass_only_callbacks == []
    assert len(callbacks) == 1
    base_scoped.assert_called_once()
    assert base_scoped.call_args.kwargs["sender"] is ApisixRemoteUserBackend
    subclass_scoped.assert_not_called()


@pytest.mark.django_db
def test_user_synced_sent_when_authenticate_gets_no_request(
    synced_receiver, django_capture_on_commit_callbacks
):
    """authenticate() without a request still authenticates and sends empty headers."""
    test_user = SsoUserFactory.create()

    with django_capture_on_commit_callbacks(execute=True):
        result = ApisixRemoteUserBackend().authenticate(
            None, remote_user=test_user.global_id
        )

    assert result == test_user
    assert synced_receiver.call_args.kwargs["decoded_headers"] == {}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("headers", "accepted"),
    [
        (None, False),
        ({}, False),
        ({"X-Gateway-Secret": "wrong"}, False),
        ({"X-Gateway-Secret": "value"}, True),
    ],
)
def test_authenticate_needs_gateway_proof(rf, settings, headers, accepted):
    """A caller that skips decode_x_header() can't look up or create a user."""

    settings.MITOL_APIGATEWAY_PROOF_SECRETS = ["value"]
    request = None if headers is None else rf.get("/", headers=headers)
    existing = SsoUserFactory.create()
    backend = ApisixRemoteUserBackend()

    known = backend.authenticate(request, remote_user=existing.global_id)
    backend.authenticate(request, remote_user="unknown-id")

    assert known == (existing if accepted else None)
    assert User.objects.filter(global_id="unknown-id").exists() is accepted
