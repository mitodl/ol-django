"""Tests for the login and logout views."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import reverse
from mitol.apigateway.views import (
    LOGOUT_NEXT_COOKIE_SALT,
    ApiGatewayLoginView,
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


def test_logout_ignores_unsigned_cookie(client):
    """A cookie planted without the app's signature (e.g. from a sibling domain)
    is ignored.
    """
    client.cookies[COOKIE_NAME] = "/planted"
    response = client.get(LOGOUT_PATH)

    assert response.url == "/after-logout"
    assert response.cookies[COOKIE_NAME]["max-age"] == 0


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


def test_logout_expired_cookie(client, settings):
    """A cookie older than its max age is ignored."""
    client.cookies[COOKIE_NAME] = signed_cookie_value(client, "/from-cookie")
    settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE = -1
    assert client.get(LOGOUT_PATH).url == "/after-logout"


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
        ({"next": "/a", "signup_next": "/b", "skip_onboarding": "1"}, "/o", "/b"),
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
