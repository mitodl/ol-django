"""Login and logout redirect views for apps behind the API gateway."""

import logging
from collections.abc import Iterable
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.contrib.auth import logout
from django.core import signing
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, resolve_url
from django.utils.encoding import iri_to_uri
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

log = logging.getLogger(__name__)

LOGOUT_NEXT_COOKIE_SALT = "mitol.apigateway.logout-next"
LOGOUT_STATE_SALT = "mitol.apigateway.logout-state"
# The longest encoded next the logout cookie or state carries. A longer one (e.g. a few
# hundred non-ASCII characters) can push the response headers past a proxy's
# header buffer (nginx's proxy_buffer_size is 4k by default), which fails the
# logout with a 502 after the Django session has already ended. The same
# number as url_has_allowed_host_and_scheme's limit, applied to the encoded URL.
LOGOUT_NEXT_COOKIE_MAX_URL_LENGTH = 2048
# How much of a rejected URL to log.
LOGGED_URL_MAX_LENGTH = 200


def _with_query(url: str, query: str) -> str:
    """Return url with query appended to its query string, before any fragment."""
    if not query:
        return url
    parts = urlsplit(url)
    return urlunsplit(
        parts._replace(query=f"{parts.query}&{query}" if parts.query else query)
    )


def is_safe_redirect_url(request: HttpRequest, url: str | None) -> bool:
    """
    Return True if url is a relative URL or points at an allowed host.

    The request's own host is always allowed, alongside
    MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS. On a secure request only https
    URLs are allowed. is_secure() is only True behind a TLS-terminating proxy
    when SECURE_PROXY_SSL_HEADER is set.
    """
    if not url:
        return False
    return url_has_allowed_host_and_scheme(
        url,
        allowed_hosts={
            request.get_host(),
            *settings.MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS,
        },
        require_https=request.is_secure(),
    )


def get_redirect_url(
    request: HttpRequest,
    *,
    param_names: Iterable[str] = ("next",),
    cookie_values: Iterable[str | None] = (),
    default: str,
) -> str:
    """
    Return the first safe redirect URL from the query string, then cookie values.

    Every candidate is validated, so an unsafe ?next= doesn't hide a safe
    cookie value behind it.
    """
    candidates = [request.GET.get(name) for name in param_names]
    candidates.extend(cookie_values)
    for candidate in candidates:
        if is_safe_redirect_url(request, candidate):
            return candidate  # type: ignore[return-value]
        if candidate:
            log.info(
                "Ignoring unsafe redirect URL %.*r", LOGGED_URL_MAX_LENGTH, candidate
            )
    return default


def _logout_next_cookie_value(request: HttpRequest) -> str | None:
    """Return the logout next URL cookie if its signature and age check out."""
    try:
        return request.get_signed_cookie(
            settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME,
            salt=LOGOUT_NEXT_COOKIE_SALT,
            max_age=settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE,
        )
    except KeyError:
        return None
    except signing.SignatureExpired:
        # e.g. the Keycloak round trip took longer than the cookie's max age.
        log.info("Ignoring an expired logout next cookie")
        return None
    except signing.BadSignature:
        # e.g. a cookie planted from a sibling domain, or a SECRET_KEY mismatch.
        log.info("Ignoring a logout next cookie with a bad signature")
        return None


def _logout_state_next(state: str | None) -> str | None:
    """Return the next URL in the identity provider's state if its signature is ours."""
    if not state:
        return None
    try:
        return signing.loads(state, salt=LOGOUT_STATE_SALT)
    except signing.BadSignature:
        log.info("Ignoring a logout state with a bad signature")
        return None


class ApiGatewayLogoutView(View):
    """
    Log the user out of the app, the gateway and Keycloak, then send them to next.

    With a gateway session (the userinfo header is present) this ends the
    Django session and redirects to the gateway's logout path
    (MITOL_APIGATEWAY_LOGOUT_URL), which ends the gateway and Keycloak sessions.
    Keycloak returns the user to the gateway's static post_logout_redirect_uri,
    so next can't travel in the URL. It goes in a signed, short-lived cookie
    instead, and this view (which post_logout_redirect_uri should point at)
    reads and deletes it on the return leg.

    Without a gateway session it ends the Django session and redirects straight
    to next. Sending a sessionless request to the gateway's logout path would
    reach Keycloak with no id_token_hint, which Keycloak rejects.

    The Keycloak session can outlive the gateway's, though, and then the next
    login needs no password. Override get_idp_logout_url to end it too.
    """

    state_param = "state"
    # Open edX adds this when it loads each IDA_LOGOUT_URI_LIST entry in a
    # hidden iframe, where nobody can answer a logout confirmation.
    no_redirect_param = "no_redirect"

    def get_default_redirect_url(self) -> str:
        """Return where to send the user when no usable next was given."""
        return resolve_url(settings.MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST)

    def get_idp_logout_url(
        self,
        request: HttpRequest,  # noqa: ARG002
        state: str,  # noqa: ARG002
    ) -> str | None:
        """
        Return the identity provider's logout URL for a request with no gateway session.

        None (the default) skips the identity provider. Otherwise return its
        end-session endpoint with client_id, a post_logout_redirect_uri that
        points back at this view, and the given state, unchanged. The identity
        provider must send state back: it marks the return leg, so without it
        the user would be redirected in a loop.
        """
        return None

    def _idp_logout_redirect(
        self, request: HttpRequest, next_url: str
    ) -> HttpResponse | None:
        """Return a redirect to the identity provider's logout, if this app uses it."""
        state_next_url = iri_to_uri(next_url)
        next_length = len(state_next_url)
        if next_length > LOGOUT_NEXT_COOKIE_MAX_URL_LENGTH:
            state_next_url = iri_to_uri(self.get_default_redirect_url())
        idp_logout_url = self.get_idp_logout_url(
            request, signing.dumps(state_next_url, salt=LOGOUT_STATE_SALT)
        )
        if idp_logout_url is None:
            return None
        if next_length > LOGOUT_NEXT_COOKIE_MAX_URL_LENGTH:
            log.info(
                "Ignoring a %d-character next, too long for the logout state",
                next_length,
            )
        return HttpResponseRedirect(idp_logout_url)

    def get(
        self,
        request: HttpRequest,
        *args,  # noqa: ARG002
        **kwargs,  # noqa: ARG002
    ) -> HttpResponse:
        """Log the user out and redirect."""
        cookie_name = settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME
        cookie_next_value = _logout_next_cookie_value(request)
        next_url = get_redirect_url(
            request,
            cookie_values=[
                _logout_state_next(request.GET.get(self.state_param)),
                cookie_next_value,
            ],
            default=self.get_default_redirect_url(),
        )

        if request.user.is_authenticated:
            logout(request)

        if request.META.get(settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME):
            # A cookie value can only carry Latin-1, so encode the URL the way
            # HttpResponseRedirect encodes Location.
            cookie_next_url = iri_to_uri(next_url)
            if len(cookie_next_url) > LOGOUT_NEXT_COOKIE_MAX_URL_LENGTH:
                log.info(
                    "Ignoring a %d-character next, too long for the logout cookie",
                    len(cookie_next_url),
                )
                cookie_next_url = iri_to_uri(self.get_default_redirect_url())
            response = redirect(settings.MITOL_APIGATEWAY_LOGOUT_URL)
            response.set_signed_cookie(
                cookie_name,
                cookie_next_url,
                salt=LOGOUT_NEXT_COOKIE_SALT,
                max_age=settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE,
                secure=request.is_secure(),
                httponly=True,
                samesite="Lax",
            )
            return response

        # A signed cookie means a gateway logout started in the last minute. Any
        # state, even one that doesn't verify, means the identity provider sent
        # the user back: returning there over a bad signature would loop.
        is_return_leg = cookie_next_value is not None or self.state_param in request.GET
        if not is_return_leg and self.no_redirect_param not in request.GET:
            idp_response = self._idp_logout_redirect(request, next_url)
            if idp_response is not None:
                return idp_response

        response = HttpResponseRedirect(next_url)
        if cookie_name in request.COOKIES:
            response.delete_cookie(cookie_name, samesite="Lax")
        return response


class ApiGatewayLoginView(View):
    """
    Send the user on to next after the gateway has logged them in.

    The gateway's openid-connect plugin keeps the original request URI,
    query string included, across the Keycloak round trip, so next arrives as
    a query parameter.

    For first-login handling (e.g. an onboarding flow), subclass and override:

    - is_first_login: whether this login needs first-login handling. Defaults
      to False, which makes this a plain redirect.
    - get_onboarding_url: where onboarding lives, or None to skip it.
      Defaults to MITOL_APIGATEWAY_NEW_USER_LOGIN_URL.
    - should_skip_onboarding: whether to bypass onboarding for this request.
      Defaults to ?skip_onboarding= being set to anything but "0".
    - get_onboarding_redirect_url: the onboarding URL with next attached.
    - get_first_login_redirect_url: where a first login goes when onboarding
      isn't shown (skipped, or no onboarding URL). Defaults to next.
    - handle_first_login: side effects of a first login (set a flag, send a
      welcome email). It runs whether or not onboarding is shown, e.g. with
      ?skip_onboarding=1. Put side effects that only belong to showing
      onboarding in get_onboarding_redirect_url.

    A first login is sent to ?signup_next= if it's safe, else to next.
    """

    next_param_names = ("next",)
    signup_next_param_names = ("signup_next", "next")
    skip_onboarding_param = "skip_onboarding"

    def get_default_redirect_url(self) -> str:
        """Return where to send the user when no usable next was given."""
        return resolve_url(settings.MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST)

    def is_first_login(self, request: HttpRequest) -> bool:  # noqa: ARG002
        """Return True if this is the user's first login."""
        return False

    def should_skip_onboarding(self, request: HttpRequest) -> bool:
        """Return True if the onboarding redirect should be skipped."""
        return request.GET.get(self.skip_onboarding_param, "0") != "0"

    def get_onboarding_url(self, request: HttpRequest) -> str | None:  # noqa: ARG002
        """Return the onboarding URL, or None if there is no onboarding flow."""
        onboarding_url = settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL
        return resolve_url(onboarding_url) if onboarding_url else None

    def get_onboarding_redirect_url(
        self,
        request: HttpRequest,  # noqa: ARG002
        onboarding_url: str,
        next_url: str,
    ) -> str:
        """Return the onboarding URL with next_url attached."""
        return _with_query(onboarding_url, urlencode({"next": next_url}))

    def get_first_login_redirect_url(
        self,
        request: HttpRequest,  # noqa: ARG002
        next_url: str,
    ) -> str:
        """Return where a first login goes when onboarding isn't shown."""
        return next_url

    def handle_first_login(self, request: HttpRequest) -> None:
        """Run side effects of a first login, whether or not onboarding is shown."""

    def get_gateway_login_redirect(self, request: HttpRequest) -> HttpResponse | None:
        """
        Return a redirect through the gateway's login path for an anonymous user.

        The gateway requires authentication on settings.LOGIN_URL, but a
        variant of it (e.g. with or without a trailing slash) can fall to a
        route that passes anonymous requests through. Rather than send such a
        user on to next without logging them in, send them through LOGIN_URL
        with the query string intact. Returns None on LOGIN_URL itself, since
        redirecting there again would loop.
        """
        login_url = resolve_url(settings.LOGIN_URL)
        login_path = urlsplit(login_url).path
        if login_path in {request.path, request.path_info}:
            return None
        return HttpResponseRedirect(_with_query(login_url, request.GET.urlencode()))

    def get(
        self,
        request: HttpRequest,
        *args,  # noqa: ARG002
        **kwargs,  # noqa: ARG002
    ) -> HttpResponse:
        """Redirect the user after login."""
        if not request.user.is_authenticated:
            gateway_redirect = self.get_gateway_login_redirect(request)
            if gateway_redirect is not None:
                return gateway_redirect

        first_login = request.user.is_authenticated and self.is_first_login(request)
        redirect_url = get_redirect_url(
            request,
            param_names=(
                self.signup_next_param_names if first_login else self.next_param_names
            ),
            default=self.get_default_redirect_url(),
        )

        if first_login:
            onboarding_url = self.get_onboarding_url(request)
            if onboarding_url and not self.should_skip_onboarding(request):
                redirect_url = self.get_onboarding_redirect_url(
                    request, onboarding_url, redirect_url
                )
            else:
                redirect_url = self.get_first_login_redirect_url(request, redirect_url)
            self.handle_first_login(request)

        return HttpResponseRedirect(redirect_url)
