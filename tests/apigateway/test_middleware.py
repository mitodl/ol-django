"""Test the regular Django middleware."""

import base64
import json
from datetime import timedelta

import faker
import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpResponse, QueryDict
from django.test import RequestFactory
from django.utils import timezone
from mitol.apigateway.backends import ApisixRemoteUserBackend
from mitol.apigateway.middleware import (
    ApisixUserMiddleware,
    PersistentApisixUserMiddleware,
)
from mitol.apigateway.signals import user_synced
from mitol.common.factories.defaults import SsoUserFactory
from oauth2_provider.models import AccessToken

from testapp.main.utils import generate_apisix_request, generate_fake_apisix_payload

FAKE = faker.Faker()
pytestmark = [pytest.mark.django_db]
User = get_user_model()


@pytest.mark.parametrize("new_user", [False, True])
def test_middleware(new_user):
    """
    Test that the middleware extracts the data properly.

    This has the side-effect of testing the backend too.
    """

    id_field = settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD
    backends = settings.AUTHENTICATION_BACKENDS
    settings.AUTHENTICATION_BACKENDS = [
        "mitol.apigateway.backends.ApisixRemoteUserBackend",
    ]

    test_user = None if new_user else SsoUserFactory.create()

    payload, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005

    middleware.process_request(request)

    assert request.META["REMOTE_USER"] == user_info.get(id_field)

    test_user = User.objects.get(global_id=user_info.get(id_field))
    assert request.user == test_user

    settings.AUTHENTICATION_BACKENDS = backends


@pytest.mark.parametrize("new_user", [False, True])
def test_middleware_logs_out(new_user):
    """
    Test that the middleware logs out the user if the header is not present.
    """
    id_field = settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD
    backends = settings.AUTHENTICATION_BACKENDS
    settings.AUTHENTICATION_BACKENDS = [
        "mitol.apigateway.backends.ApisixRemoteUserBackend",
    ]

    test_user = None if new_user else SsoUserFactory.create()

    payload, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.META["REMOTE_USER"] == user_info.get(id_field)

    test_user = User.objects.get(global_id=user_info.get(id_field))
    assert request.user == test_user

    no_header_request = generate_apisix_request("request", payload)
    no_header_request.META["HTTP_X_USERINFO"] = None
    middleware.process_request(no_header_request)
    assert "REMOTE_USER" not in no_header_request
    assert no_header_request.user.is_anonymous

    settings.AUTHENTICATION_BACKENDS = backends


BACKEND = "mitol.apigateway.backends.ApisixRemoteUserBackend"


def encode_payload(user_info):
    """Encode userinfo the way the gateway does."""

    return base64.b64encode(json.dumps(user_info).encode()).decode()


def logged_in_request(user, payload):
    """Return a request whose session is already logged in as the user."""

    request = generate_apisix_request("request", payload)
    auth.login(request, user, backend=BACKEND)
    request.session.save()
    return request


@pytest.fixture
def apisix_backend(settings):
    """Use the APISIX backend, with userinfo updates off by default."""

    settings.AUTHENTICATION_BACKENDS = [BACKEND]
    settings.MITOL_APIGATEWAY_USERINFO_UPDATE = False
    return settings


@pytest.mark.parametrize("update_known_user", [False, True])
def test_middleware_keeps_session_for_same_user(
    mocker, apisix_backend, update_known_user
):
    """
    A session that already belongs to the header user is kept as is.

    RemoteUserMiddleware compares REMOTE_USER against USERNAME_FIELD. REMOTE_USER
    holds the gateway lookup field, so where the two differ it logs the session
    out and back in on every request.
    """
    apisix_backend.MITOL_APIGATEWAY_USERINFO_UPDATE = update_known_user
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    user_info["email"] = FAKE.unique.email()
    request = logged_in_request(test_user, encode_payload(user_info))

    session_key = request.session.session_key
    csrf_token = request.META["CSRF_COOKIE"]
    last_login = User.objects.get(pk=test_user.pk).last_login

    authenticate = mocker.spy(auth, "authenticate")
    configure_user = mocker.spy(ApisixRemoteUserBackend, "configure_user")
    logout = mocker.spy(auth, "logout")
    login = mocker.spy(auth, "login")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key
    assert request.META["CSRF_COOKIE"] == csrf_token
    logout.assert_not_called()
    login.assert_not_called()
    authenticate.assert_called_once_with(
        request, remote_user=user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD]
    )
    configure_user.assert_called_once()
    assert configure_user.call_args.kwargs["created"] is False

    test_user.refresh_from_db()
    assert test_user.last_login == last_login
    if update_known_user:
        assert test_user.email == user_info["email"]
    else:
        assert test_user.email != user_info["email"]


class ReconcilingBackend(ApisixRemoteUserBackend):
    """
    Mimics a downstream backend that reconciles related data in configure_user.

    mitxonline's ApisixRemoteUserOrgBackend does this regardless of
    MITOL_APIGATEWAY_USERINFO_UPDATE.
    """

    reconciled = []

    def configure_user(self, request, user, *, created=True):
        """Configure the user, then record a reconcile."""
        user = super().configure_user(request, user, created=created)
        self.reconciled.append(user.pk)
        return user


def test_middleware_same_user_reconciles_every_request(apisix_backend):
    """With updates off, a subclass's configure_user still runs per request."""
    apisix_backend.AUTHENTICATION_BACKENDS = [
        f"{ReconcilingBackend.__module__}.ReconcilingBackend"
    ]
    ReconcilingBackend.reconciled = []
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)
    auth.login(request, test_user, backend=apisix_backend.AUTHENTICATION_BACKENDS[0])
    request.session.save()
    session_key = request.session.session_key

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)
    middleware.process_request(request)

    assert ReconcilingBackend.reconciled == [test_user.pk, test_user.pk]
    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


def test_middleware_same_user_honors_lookup_field(mocker, apisix_backend):
    """The same-user check compares on MITOL_APIGATEWAY_USER_LOOKUP_FIELD."""
    apisix_backend.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "scim_external_id"
    test_user = SsoUserFactory.create(scim_external_id=FAKE.unique.uuid4())
    _, user_info = generate_fake_apisix_payload(user=test_user)
    user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD] = test_user.scim_external_id
    request = logged_in_request(test_user, encode_payload(user_info))
    session_key = request.session.session_key

    logout = mocker.spy(auth, "logout")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    logout.assert_not_called()
    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_switches_to_different_header_user():
    """A header for a different user replaces the session user."""
    session_user = SsoUserFactory.create()
    header_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=header_user)
    request = logged_in_request(session_user, payload)
    session_key = request.session.session_key

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == header_user.pk
    assert request.session.session_key != session_key


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_resolving_elsewhere_logs_in_once(mocker):
    """
    If authenticate() resolves a matching session user to someone else, that
    user is logged in without authenticating a second time.
    """
    session_user = SsoUserFactory.create()
    other_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=session_user)
    request = logged_in_request(session_user, payload)
    session_key = request.session.session_key

    authenticate = mocker.patch.object(auth, "authenticate", return_value=other_user)
    login = mocker.spy(auth, "login")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    authenticate.assert_called_once()
    login.assert_called_once_with(request, other_user)
    assert request.user.pk == other_user.pk
    assert request.session.session_key != session_key


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_deactivated_logs_out_once(mocker):
    """
    A session user the backend now rejects is logged out, and configure_user
    and user_login_failed run once, not again through RemoteUserMiddleware.
    """
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = logged_in_request(test_user, payload)
    request.user.is_active = False
    request.user.save()

    authenticate = mocker.spy(auth, "authenticate")
    configure_user = mocker.spy(ApisixRemoteUserBackend, "configure_user")
    login_failed = mocker.Mock()
    auth.signals.user_login_failed.connect(login_failed)
    try:
        middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
        middleware.process_request(request)
    finally:
        auth.signals.user_login_failed.disconnect(login_failed)

    assert request.user.is_anonymous
    authenticate.assert_called_once()
    configure_user.assert_called_once()
    login_failed.assert_called_once()


@pytest.mark.parametrize("has_session", [False, True])
def test_middleware_refused_user_is_not_logged_in_by_token(settings, has_session):
    """
    A refused user's request isn't logged in as the owner of its access token.

    django-oauth-toolkit's backend accepts any credentials, so Django would try
    it next. The session it starts would outlive the gateway's and the token's.
    """
    settings.AUTHENTICATION_BACKENDS = [
        BACKEND,
        "oauth2_provider.backends.OAuth2Backend",
    ]
    token = AccessToken.objects.create(
        user=SsoUserFactory.create(),
        token="test-token",  # noqa: S106
        expires=timezone.now() + timedelta(hours=1),
    )
    refused = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=refused)
    request = (
        logged_in_request(refused, payload)
        if has_session
        else generate_apisix_request("request", payload)
    )
    request.META |= {
        "HTTP_AUTHORIZATION": f"Bearer {token.token}",
        # OAuth2Backend builds the absolute URI
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
    }
    User.objects.filter(pk=refused.pk).update(is_active=False)
    if has_session:
        request.user.refresh_from_db()

    ApisixUserMiddleware(lambda req: HttpResponse()).process_request(request)  # noqa: ARG005

    assert request.user.is_anonymous
    assert auth.SESSION_KEY not in request.session


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_rejected_keeps_model_backend_session(mocker):
    """
    As in RemoteUserMiddleware, a rejected session user stays logged in when
    the session came from a backend that isn't a RemoteUserBackend.
    """
    test_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)
    auth.login(request, test_user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.save()
    session_key = request.session.session_key
    mocker.patch.object(auth, "authenticate", return_value=None)

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


@pytest.mark.parametrize(
    "header",
    [
        "not base64 json",
        encode_payload(["a", "list"]),
        encode_payload({"email": "no-id@example.com"}),
    ],
)
@pytest.mark.usefixtures("apisix_backend")
def test_persistent_middleware_keeps_session_on_unusable_header(mocker, header):
    """
    A header with no usable ID is treated like a missing header, which
    PersistentApisixUserMiddleware doesn't log out on, and a REMOTE_USER the
    app server set is dropped rather than compared to the session user.
    """
    test_user = SsoUserFactory.create()
    request = logged_in_request(test_user, header)
    request.META["REMOTE_USER"] = test_user.global_id
    session_key = request.session.session_key
    logout = mocker.spy(auth, "logout")

    middleware = PersistentApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    logout.assert_not_called()
    assert "REMOTE_USER" not in request.META
    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_ignores_server_remote_user_without_header():
    """A REMOTE_USER the app server set, with no gateway header, logs no one in."""
    test_user = SsoUserFactory.create()
    request = generate_apisix_request("request", None)
    request.META["REMOTE_USER"] = test_user.global_id

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert "REMOTE_USER" not in request.META
    assert request.user.is_anonymous


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_logs_out_on_unusable_header():
    """The non-persistent middleware still logs out on a header with no ID."""
    test_user = SsoUserFactory.create()
    request = logged_in_request(test_user, "not base64 json")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.is_anonymous


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_non_string_lookup_field(mocker, settings):
    """
    The same-user check compares as strings, so a non-string lookup field
    (here the integer pk; a UUIDField behaves the same) keeps the session.
    """
    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "id"
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD] = str(test_user.pk)
    request = logged_in_request(test_user, encode_payload(user_info))
    session_key = request.session.session_key
    logout = mocker.spy(auth, "logout")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    logout.assert_not_called()
    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_without_login_session():
    """
    A user that other middleware attached, with no backend recorded in the
    session, is matched by the backend instead of raising.
    """
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", encode_payload(user_info))
    request.user = test_user
    assert auth.BACKEND_SESSION_KEY not in request.session

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == test_user.pk


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_switches_user_without_login_session():
    """
    A header for someone other than a user that other middleware attached,
    with no backend recorded in the session, switches to the header user.
    """
    attached_user = SsoUserFactory.create()
    header_user = SsoUserFactory.create()
    payload, _ = generate_fake_apisix_payload(user=header_user)
    request = generate_apisix_request("request", payload)
    request.user = attached_user
    assert auth.BACKEND_SESSION_KEY not in request.session

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == header_user.pk


@pytest.mark.usefixtures("apisix_backend")
def test_middleware_same_user_with_stale_session_backend():
    """A session naming a backend that no longer imports doesn't raise."""
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", encode_payload(user_info))
    request.user = test_user
    request.session[auth.BACKEND_SESSION_KEY] = "gone.Backend"

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.pk == test_user.pk


class ScimLookupBackend(ApisixRemoteUserBackend):
    """A backend that looks users up on scim_external_id, case-insensitively."""

    lookup_field = "scim_external_id"

    def clean_username(self, username):
        """Lower-case the header value."""
        return username.lower()


def test_middleware_same_user_uses_session_backend(mocker, apisix_backend):
    """
    The same-user check uses the backend's lookup_field and clean_username,
    not MITOL_APIGATEWAY_USER_LOOKUP_FIELD and the raw value.
    """
    backend_path = f"{ScimLookupBackend.__module__}.ScimLookupBackend"
    apisix_backend.AUTHENTICATION_BACKENDS = [backend_path]
    test_user = SsoUserFactory.create(scim_external_id=FAKE.unique.uuid4().lower())
    _, user_info = generate_fake_apisix_payload(user=test_user)
    user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD] = (
        test_user.scim_external_id.upper()
    )
    request = generate_apisix_request("request", encode_payload(user_info))
    auth.login(request, test_user, backend=backend_path)
    request.session.save()
    session_key = request.session.session_key
    logout = mocker.spy(auth, "logout")

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    logout.assert_not_called()
    assert request.user.pk == test_user.pk
    assert request.session.session_key == session_key


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.usefixtures("apisix_backend")
async def test_middleware_aprocess_request():
    """aprocess_request runs the same header handling as process_request."""
    payload, user_info = generate_fake_apisix_payload()
    request = await sync_to_async(generate_apisix_request)("request", payload)

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    await middleware.aprocess_request(request)

    id_field = settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD
    assert request.META["REMOTE_USER"] == user_info[id_field]
    assert request.user.global_id == user_info[id_field]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.usefixtures("apisix_backend")
async def test_middleware_async_call():
    """Under an async handler the middleware awaits the response, adds no cookie."""

    async def get_response(request):  # noqa: ARG001
        return HttpResponse()

    payload, user_info = generate_fake_apisix_payload()
    request = await sync_to_async(generate_apisix_request)("request", payload)
    request.GET = QueryDict("next=/somewhere")

    middleware = ApisixUserMiddleware(get_response)
    response = await middleware(request)

    assert isinstance(response, HttpResponse)
    assert "next" not in response.cookies
    id_field = settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD
    assert request.user.global_id == user_info[id_field]


@pytest.mark.parametrize("header", ["not base64 json", encode_payload(["a", "list"])])
@pytest.mark.usefixtures("apisix_backend")
def test_middleware_malformed_header(header):
    """A header that doesn't decode to a JSON object leaves the user anonymous."""
    request = generate_apisix_request("request", header)

    middleware = ApisixUserMiddleware(lambda req: HttpResponse())  # noqa: ARG005
    middleware.process_request(request)

    assert request.user.is_anonymous


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("new_user", [False, True])
def test_middleware_sends_user_synced_before_the_view(mocker, settings, new_user):
    """Under the middleware, user_synced runs after the commit, before the view."""
    settings.AUTHENTICATION_BACKENDS = [
        "mitol.apigateway.backends.ApisixRemoteUserBackend",
    ]
    test_user = None if new_user else SsoUserFactory.create()
    payload, user_info = generate_fake_apisix_payload(user=test_user)
    request = generate_apisix_request("request", payload)
    receiver = mocker.Mock()
    seen_by_view = []

    def view(req):  # noqa: ARG001
        seen_by_view.append(receiver.call_count)
        return HttpResponse()

    user_synced.connect(receiver, dispatch_uid="test_middleware_receiver")
    try:
        ApisixUserMiddleware(view)(request)
    finally:
        user_synced.disconnect(dispatch_uid="test_middleware_receiver")

    assert seen_by_view == [1]
    assert receiver.call_args.kwargs["user"].global_id == user_info["sub"]
    assert receiver.call_args.kwargs["created"] is new_user


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("failing_synced_receiver")
def test_middleware_logs_in_despite_a_failing_user_synced_receiver(settings):
    """A receiver that raises after the commit doesn't fail the login."""
    settings.AUTHENTICATION_BACKENDS = [
        "mitol.apigateway.backends.ApisixRemoteUserBackend",
    ]
    payload, user_info = generate_fake_apisix_payload()
    request = generate_apisix_request("request", payload)

    ApisixUserMiddleware(lambda req: HttpResponse())(request)  # noqa: ARG005

    assert request.user.is_authenticated
    assert request.user.global_id == user_info["sub"]


def _next_request_in_session(session_key, payload):
    """
    Return a later request in the session, through the session and auth middleware.

    AuthenticationMiddleware makes request.user a SimpleLazyObject, as in a real
    request, where logged_in_request() leaves the User that login() set.
    """
    request = RequestFactory().get("/", HTTP_X_USERINFO=payload)
    request.COOKIES[settings.SESSION_COOKIE_NAME] = session_key
    SessionMiddleware(lambda req: HttpResponse()).process_request(request)  # noqa: ARG005
    AuthenticationMiddleware(lambda req: HttpResponse()).process_request(request)  # noqa: ARG005
    return request


def test_middleware_sends_user_synced_when_reusing_the_session(
    apisix_backend,  # noqa: ARG001
    synced_receiver,
    django_capture_on_commit_callbacks,
):
    """A request in a session already logged in as the header user is synced."""
    test_user = SsoUserFactory.create()
    payload, user_info = generate_fake_apisix_payload(user=test_user)
    first_request = logged_in_request(test_user, payload)
    session_key = first_request.session.session_key
    request = _next_request_in_session(session_key, payload)

    with django_capture_on_commit_callbacks(execute=True):
        ApisixUserMiddleware(lambda req: HttpResponse()).process_request(request)  # noqa: ARG005

    assert request.session.session_key == session_key
    synced_receiver.assert_called_once()
    assert synced_receiver.call_args.kwargs["user"].pk == test_user.pk
    assert synced_receiver.call_args.kwargs["decoded_headers"] == user_info
    assert synced_receiver.call_args.kwargs["created"] is False


def test_middleware_updates_lazy_session_user(mocker, apisix_backend):
    """
    A later request in the session applies userinfo updates and keeps the session.

    The session-reuse branch passes the lazy request.user to configure_user.
    """
    apisix_backend.MITOL_APIGATEWAY_USERINFO_UPDATE = True
    test_user = SsoUserFactory.create()
    _, user_info = generate_fake_apisix_payload(user=test_user)
    user_info["email"] = FAKE.unique.email()
    payload = encode_payload(user_info)
    session_key = logged_in_request(test_user, payload).session.session_key
    request = _next_request_in_session(session_key, payload)
    logout = mocker.spy(auth, "logout")

    ApisixUserMiddleware(lambda req: HttpResponse()).process_request(request)  # noqa: ARG005

    logout.assert_not_called()
    assert request.session.session_key == session_key
    test_user.refresh_from_db()
    assert test_user.email == user_info["email"]
