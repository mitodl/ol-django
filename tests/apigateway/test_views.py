"""Tests for the login and logout views."""

import logging
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.test.utils import override_script_prefix
from django.urls import reverse
from mitol.apigateway.views import (
    LOGOUT_NEXT_COOKIE_SALT,
    ApiGatewayLoginView,
    ApiGatewayLogoutView,
    get_redirect_url,
)
from mitol.common.factories.defaults import SsoUserFactory

from testapp.main.utils import generate_fake_apisix_payload

pytestmark = pytest.mark.django_db

LOGOUT_PATH = "/applogout/"
LOGIN_PATH = "/applogin/"
COOKIE_NAME = "mitol_apigateway_logout_next"


@pytest.fixture(autouse=True)
def _apigateway_reqs(settings):
    """Run requests through the APISIX backend and middleware."""
    settings.AUTHENTICATION_BACKENDS = (
        "mitol.apigateway.backends.ApisixRemoteUserBackend",
    )
    if "mitol.apigateway.middleware.ApisixUserMiddleware" not in settings.MIDDLEWARE:
        settings.MIDDLEWARE = [
            *settings.MIDDLEWARE,
            "mitol.apigateway.middleware.ApisixUserMiddleware",
        ]
    settings.MITOL_APIGATEWAY_LOGOUT_URL = "/logout/oidc"
    settings.MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST = "/after-logout"
    settings.MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST = "/after-login"
    settings.MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS = ["ocw.mit.edu"]


@pytest.fixture
def user():
    """Create a user with a global ID."""
    return SsoUserFactory.create()


@pytest.fixture
def gateway_header(user):
    """Return the userinfo header the gateway would send for user."""
    payload, _ = generate_fake_apisix_payload(user=user)
    return {"HTTP_X_USERINFO": payload}


def signed_cookie_value(client, value):
    """Sign value the way the logout view does."""
    response = client.get("/")
    response.set_signed_cookie(COOKIE_NAME, value, salt=LOGOUT_NEXT_COOKIE_SALT)
    return response.cookies[COOKIE_NAME].value


def test_url_names():
    """The URL names are namespaced so they don't collide with an app's own."""
    assert reverse("apigateway-login") == LOGIN_PATH
    assert reverse("apigateway-logout") == LOGOUT_PATH


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("/search?q=1", "/search?q=1"),
        ("https://ocw.mit.edu/courses", "https://ocw.mit.edu/courses"),
        ("https://testserver/x", "https://testserver/x"),
        ("https://evil.example.com/", "/after-logout"),
        ("//evil.example.com/", "/after-logout"),
        ("///evil.example.com/", "/after-logout"),
        ("/\\evil.example.com/", "/after-logout"),
        ("HTTPS://evil.example.com/", "/after-logout"),
        ("https://ocw.mit.edu@evil.example.com/", "/after-logout"),
        ("javascript:alert(1)", "/after-logout"),
        ("jAvAsCrIpT:alert(1)", "/after-logout"),
        # Not Latin-1, so it has to be encoded before it can go in a cookie.
        ("/caf\u00e9\u20ac", "/caf%C3%A9%E2%82%AC"),
        # A bare word is a relative URL, not a URL name to reverse.
        ("search", "search"),
        (None, "/after-logout"),
    ],
)
def test_logout_with_gateway_session(
    client, gateway_header, next_url, expected, secure
):
    """
    With a gateway session the view ends the Django session, sends the user to
    the gateway's logout path, and carries a validated next in a signed cookie.
    """
    query = {"next": next_url} if next_url else {}
    response = client.get(LOGOUT_PATH, query, secure=secure, **gateway_header)

    assert response.status_code == 302  # noqa: PLR2004
    assert response.url == "/logout/oidc"
    assert "_auth_user_id" not in client.session

    cookie = response.cookies[COOKIE_NAME]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["max-age"] == 60  # noqa: PLR2004
    assert bool(cookie["secure"]) is secure

    # Keycloak returns the user to this view with no gateway session.
    client.cookies[COOKIE_NAME] = cookie.value
    return_leg = client.get(LOGOUT_PATH, secure=secure)
    assert return_leg.url == expected
    assert return_leg.cookies[COOKIE_NAME]["max-age"] == 0
    assert return_leg.cookies[COOKIE_NAME]["samesite"] == "Lax"


def test_logout_too_long_next_falls_back_to_default(client, gateway_header, caplog):
    """
    A next too long to carry in the cookie falls back to the default rather
    than overflowing a proxy's header buffer.
    """
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    response = client.get(LOGOUT_PATH, {"next": "/" + "中" * 500}, **gateway_header)

    assert response.url == "/logout/oidc"
    client.cookies[COOKIE_NAME] = response.cookies[COOKIE_NAME].value
    assert client.get(LOGOUT_PATH).url == "/after-logout"
    assert "too long for the logout cookie" in caplog.text


@pytest.mark.parametrize("idp_logout_url", [None, "", "https://idp.example.com/"])
def test_logout_long_next_dropped_only_for_idp(caplog, mocker, idp_logout_url):
    """A plain redirect carries next itself, so the state's limit doesn't apply."""
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    mocker.patch.object(
        IdpLogoutView, "get_idp_logout_url", return_value=idp_logout_url
    )
    response = idp_logout({"next": "/" + "中" * 500})

    assert response.url == (idp_logout_url or "/" + "%E4%B8%AD" * 500)
    assert ("too long for the logout state" in caplog.text) is bool(idp_logout_url)


@pytest.fixture(params=[False, True], ids=["http", "https"])
def secure(request):
    """Run a test over plain and secure requests."""
    return request.param


def test_logout_secure_request_rejects_http_next(client, gateway_header):
    """On a secure request an http next is not a safe redirect."""
    response = client.get(
        LOGOUT_PATH,
        {"next": "http://ocw.mit.edu/"},
        secure=True,
        **gateway_header,
    )
    client.cookies[COOKIE_NAME] = response.cookies[COOKIE_NAME].value
    assert client.get(LOGOUT_PATH, secure=True).url == "/after-logout"


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [("/search", "/search"), (None, "/after-logout")],
)
def test_logout_without_gateway_session(client, user, next_url, expected):
    """Without a gateway session the view skips the gateway hop."""
    client.force_login(user)
    query = {"next": next_url} if next_url else {}
    response = client.get(LOGOUT_PATH, query)

    assert response.url == expected
    assert "_auth_user_id" not in client.session
    assert COOKIE_NAME not in response.cookies


def test_logout_ignores_unsigned_cookie(client, caplog):
    """A cookie planted without the app's signature (e.g. from a sibling domain)
    is ignored.
    """
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    client.cookies[COOKIE_NAME] = "/planted"
    response = client.get(LOGOUT_PATH)

    assert response.url == "/after-logout"
    assert response.cookies[COOKIE_NAME]["max-age"] == 0
    assert "logout next cookie with a bad signature" in caplog.text


def test_logout_validates_cookie_on_read(client):
    """A signed cookie naming a host that isn't allowed is still refused."""
    client.cookies[COOKIE_NAME] = signed_cookie_value(
        client, "https://evil.example.com/"
    )
    assert client.get(LOGOUT_PATH).url == "/after-logout"


def test_logout_query_wins_over_cookie(client):
    """A safe ?next= takes precedence over the cookie."""
    client.cookies[COOKIE_NAME] = signed_cookie_value(client, "/from-cookie")
    assert client.get(LOGOUT_PATH, {"next": "/from-query"}).url == "/from-query"


def test_logout_unsafe_query_falls_through_to_cookie(client):
    """An unsafe ?next= doesn't hide a safe cookie value."""
    client.cookies[COOKIE_NAME] = signed_cookie_value(client, "/from-cookie")
    response = client.get(LOGOUT_PATH, {"next": "https://evil.example.com/"})
    assert response.url == "/from-cookie"


def test_logout_expired_cookie(client, settings, caplog):
    """A cookie older than its max age is ignored."""
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    client.cookies[COOKIE_NAME] = signed_cookie_value(client, "/from-cookie")
    settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE = -1
    assert client.get(LOGOUT_PATH).url == "/after-logout"
    assert "expired logout next cookie" in caplog.text


class IdpLogoutView(ApiGatewayLogoutView):
    """A logout view that also ends the identity provider's session."""

    def get_idp_logout_url(self, request, state):  # noqa: ARG002
        """Return an end-session URL carrying state."""
        return f"https://idp.example.com/logout?{urlencode({'state': state})}"


def idp_logout(query=None, **extra):
    """Send an anonymous request to IdpLogoutView."""
    request = RequestFactory().get(LOGOUT_PATH, query or {}, **extra)
    request.user = AnonymousUser()
    return IdpLogoutView.as_view()(request)


def idp_state(response):
    """Return the state a logout redirect sent to the identity provider."""
    url = urlsplit(response.url)
    assert url.netloc == "idp.example.com"
    return parse_qs(url.query)["state"][0]


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("/search?q=1", "/search?q=1"),
        ("https://ocw.mit.edu/courses", "https://ocw.mit.edu/courses"),
        ("https://evil.example.com/", "/after-logout"),
        ("/caf\u00e9\u20ac", "/caf%C3%A9%E2%82%AC"),
        ("/" + "\u4e2d" * 500, "/after-logout"),
        (None, "/after-logout"),
    ],
)
def test_logout_without_gateway_session_ends_idp_session(next_url, expected):
    """The user goes to the identity provider once, then on to a validated next."""
    response = idp_logout({"next": next_url} if next_url else {})

    assert idp_logout({"state": idp_state(response)}).url == expected


def test_logout_bad_idp_state_does_not_loop(caplog):
    """A state that doesn't verify still marks the return leg."""
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")

    assert idp_logout({"state": "forged"}).url == "/after-logout"
    assert "bad signature" in caplog.text


def test_logout_validates_idp_state_on_read(settings):
    """A next that was allowed when state was signed is checked again on return."""
    state = idp_state(idp_logout({"next": "https://ocw.mit.edu/courses"}))
    settings.MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS = []

    assert idp_logout({"state": state}).url == "/after-logout"


def test_logout_framed_skips_idp():
    """Open edX's hidden iframe can't show the identity provider's confirmation."""
    response = idp_logout({"no_redirect": "1", "next": "/search"})

    assert response.url == "/search"


def test_logout_gateway_return_leg_skips_idp(client):
    """The gateway already ended the identity provider's session."""
    cookie = signed_cookie_value(client, "/search")

    assert idp_logout(HTTP_COOKIE=f"{COOKIE_NAME}={cookie}").url == "/search"


def test_logout_with_gateway_session_goes_through_gateway(gateway_header):
    """The gateway's logout sends the ID token, so it needs no confirmation."""
    assert idp_logout(**gateway_header).url == "/logout/oidc"


def test_middleware_writes_no_next_cookie(client, gateway_header):
    """The middleware no longer copies ?next= into a cookie on every response."""
    response = client.get("/", {"next": "/somewhere"}, **gateway_header)
    assert "next" not in response.cookies


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("/dashboard", "/dashboard"),
        ("https://ocw.mit.edu/", "https://ocw.mit.edu/"),
        ("https://evil.example.com/", "/after-login"),
        ("dashboard", "dashboard"),
        (None, "/after-login"),
    ],
)
def test_login_redirects_to_next(client, gateway_header, next_url, expected):
    """An authenticated login goes to a safe next or the default."""
    query = {"next": next_url} if next_url else {}
    response = client.get(LOGIN_PATH, query, **gateway_header)

    assert response.url == expected
    assert "_auth_user_id" in client.session


def test_login_anonymous_goes_through_gateway_login(client, settings):
    """An anonymous request off LOGIN_URL is sent to LOGIN_URL, query intact."""
    settings.LOGIN_URL = "/login"
    response = client.get(LOGIN_PATH, {"next": "/dashboard"})
    assert response.url == "/login?next=%2Fdashboard"


def test_login_anonymous_keeps_login_url_query(client, settings):
    """A LOGIN_URL with its own query string gets the request's query appended."""
    settings.LOGIN_URL = "/login?kc_idp_hint=x"
    response = client.get(LOGIN_PATH, {"next": "/dashboard"})
    assert response.url == "/login?kc_idp_hint=x&next=%2Fdashboard"


def test_login_anonymous_on_login_url_does_not_loop(client, settings):
    """On LOGIN_URL itself an anonymous request goes on to next."""
    settings.LOGIN_URL = LOGIN_PATH
    response = client.get(LOGIN_PATH, {"next": "/dashboard"})
    assert response.url == "/dashboard"


def test_login_anonymous_on_login_url_name_under_script_prefix(settings):
    """
    A LOGIN_URL given as a URL name resolves under the script prefix, and
    matches the request's full path rather than its path_info.
    """
    settings.LOGIN_URL = "apigateway-login"
    request = RequestFactory().get(
        LOGIN_PATH, {"next": "/dashboard"}, SCRIPT_NAME="/prefix"
    )
    request.user = AnonymousUser()
    assert request.path == f"/prefix{LOGIN_PATH}"

    with override_script_prefix("/prefix/"):
        response = ApiGatewayLoginView.as_view()(request)

    assert response.url == "/dashboard"


def test_login_anonymous_off_login_url_name(client, settings):
    """A LOGIN_URL given as a URL name is resolved before redirecting to it."""
    settings.LOGIN_URL = "apigateway-logout"
    response = client.get(LOGIN_PATH, {"next": "/dashboard"})
    assert response.url == f"{LOGOUT_PATH}?next=%2Fdashboard"


class FirstLoginView(ApiGatewayLoginView):
    """Login view that treats every login as a first login."""

    handled = False

    def is_first_login(self, request):  # noqa: ARG002
        """Treat every login as a first login."""
        return True

    def handle_first_login(self, request):  # noqa: ARG002
        """Record that the hook ran."""
        type(self).handled = True


@pytest.mark.parametrize(
    ("query", "onboarding_url", "expected"),
    [
        (
            {"next": "/a", "signup_next": "/b"},
            "/onboarding",
            "/onboarding?next=%2Fb",
        ),
        ({"next": "/a"}, "/onboarding?step=1", "/onboarding?step=1&next=%2Fa"),
        (
            {"next": "/a", "signup_next": "https://evil.example.com/"},
            "/onboarding",
            "/onboarding?next=%2Fa",
        ),
        (
            {"next": "/a", "signup_next": "/b"},
            "/onboarding#step1",
            "/onboarding?next=%2Fb#step1",
        ),
        (
            {"next": "/a", "signup_next": "/b"},
            "apigateway-logout",
            f"{LOGOUT_PATH}?next=%2Fb",
        ),
        ({"next": "/a", "signup_next": "/b", "skip_onboarding": "1"}, "/o", "/b"),
        ({"next": "/a", "signup_next": "/b", "skip_onboarding": "true"}, "/o", "/b"),
        (
            {"next": "/a", "signup_next": "/b", "skip_onboarding": "0"},
            "/o",
            "/o?next=%2Fb",
        ),
        ({"next": "/a", "signup_next": "/b"}, "", "/b"),
    ],
)
def test_login_first_login(settings, user, query, onboarding_url, expected):
    """A first login goes through onboarding to signup_next, or next."""
    settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL = onboarding_url
    FirstLoginView.handled = False
    request = RequestFactory().get(LOGIN_PATH, query)
    request.user = user

    response = FirstLoginView.as_view()(request)

    assert response.url == expected
    assert FirstLoginView.handled


class NewUserFlagLoginView(FirstLoginView):
    """First-login view that flags the destination when onboarding is skipped."""

    def get_first_login_redirect_url(self, request, next_url):  # noqa: ARG002
        """Tell the destination page about the new account."""
        return f"{next_url}?is_new_user=1"


@pytest.mark.parametrize(
    ("query", "onboarding_url", "expected"),
    [
        ({"next": "/a", "skip_onboarding": "1"}, "/o", "/a?is_new_user=1"),
        ({"next": "/a"}, "", "/a?is_new_user=1"),
        ({"next": "/a"}, "/o", "/o?next=%2Fa"),
    ],
)
def test_login_first_login_redirect_hook(
    settings, user, query, onboarding_url, expected
):
    """get_first_login_redirect_url sets the destination when onboarding isn't shown."""
    settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL = onboarding_url
    request = RequestFactory().get(LOGIN_PATH, query)
    request.user = user

    assert NewUserFlagLoginView.as_view()(request).url == expected


def test_login_first_login_logs_unsafe_next_once(settings, user, caplog):
    """A first login looks next up once, so an unsafe one is logged once."""
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL = ""
    request = RequestFactory().get(LOGIN_PATH, {"next": "https://evil.example.com/"})
    request.user = user

    assert FirstLoginView.as_view()(request).url == "/after-login"
    assert caplog.text.count("Ignoring unsafe redirect URL") == 1


def test_login_first_login_needs_authenticated_user(settings):
    """Onboarding hooks don't run for an anonymous request."""
    settings.LOGIN_URL = LOGIN_PATH
    settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL = "/onboarding"
    FirstLoginView.handled = False
    request = RequestFactory().get(LOGIN_PATH, {"next": "/a"})
    request.user = AnonymousUser()

    assert FirstLoginView.as_view()(request).url == "/a"
    assert not FirstLoginView.handled


def test_get_redirect_url_checks_every_candidate():
    """The first safe candidate wins, in param order then cookie order."""
    request = RequestFactory().get(
        "/", {"next": "https://evil.example.com/", "other": "/ok"}
    )
    assert (
        get_redirect_url(
            request,
            param_names=("next", "other"),
            cookie_values=["/cookie"],
            default="/d",
        )
        == "/ok"
    )
    assert (
        get_redirect_url(request, cookie_values=[None, "/cookie"], default="/d")
        == "/cookie"
    )


def test_get_redirect_url_truncates_logged_url(caplog):
    """An unsafe URL is logged truncated, not whole."""
    caplog.set_level(logging.INFO, logger="mitol.apigateway.views")
    request = RequestFactory().get("/", {"next": "/" + "a" * 5000})

    assert get_redirect_url(request, default="/d") == "/d"
    (record,) = caplog.records
    assert len(record.getMessage()) < 300  # noqa: PLR2004
