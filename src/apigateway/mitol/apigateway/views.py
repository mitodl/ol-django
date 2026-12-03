"""Login and logout redirect views for apps behind the API gateway."""

import logging
from collections.abc import Iterable
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, resolve_url
from django.utils.encoding import iri_to_uri
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

log = logging.getLogger(__name__)

LOGOUT_NEXT_COOKIE_SALT = "mitol.apigateway.logout-next"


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
            log.info("Ignoring unsafe redirect URL %r", candidate)
    return default


def _logout_next_cookie_value(request: HttpRequest) -> str | None:
    """Return the logout next URL cookie if its signature and age check out."""
    return request.get_signed_cookie(
        settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME,
        default=None,
        salt=LOGOUT_NEXT_COOKIE_SALT,
        max_age=settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE,
    )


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
    """

    def get_default_redirect_url(self) -> str:
        """Return where to send the user when no usable next was given."""
        return resolve_url(settings.MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST)

    def get(
        self,
        request: HttpRequest,
        *args,  # noqa: ARG002
        **kwargs,  # noqa: ARG002
    ) -> HttpResponse:
        """Log the user out and redirect."""
        cookie_name = settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME
        next_url = get_redirect_url(
            request,
            cookie_values=[_logout_next_cookie_value(request)],
            default=self.get_default_redirect_url(),
        )

        if request.user.is_authenticated:
            logout(request)

        if request.META.get(settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME):
            response = redirect(settings.MITOL_APIGATEWAY_LOGOUT_URL)
            response.set_signed_cookie(
                cookie_name,
                # A cookie value can only carry Latin-1, so encode the URL the
                # way HttpResponseRedirect encodes Location.
                iri_to_uri(next_url),
                salt=LOGOUT_NEXT_COOKIE_SALT,
                max_age=settings.MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE,
                secure=request.is_secure(),
                httponly=True,
                samesite="Lax",
            )
            return response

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
        return settings.MITOL_APIGATEWAY_NEW_USER_LOGIN_URL or None

    def get_onboarding_redirect_url(
        self,
        request: HttpRequest,  # noqa: ARG002
        onboarding_url: str,
        next_url: str,
    ) -> str:
        """Return the onboarding URL with next_url attached."""
        separator = "&" if "?" in onboarding_url else "?"
        return f"{onboarding_url}{separator}{urlencode({'next': next_url})}"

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
        query = request.GET.urlencode()
        if not query:
            return HttpResponseRedirect(login_url)
        separator = "&" if urlsplit(login_url).query else "?"
        return HttpResponseRedirect(f"{login_url}{separator}{query}")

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

        default = self.get_default_redirect_url()
        redirect_url = get_redirect_url(
            request, param_names=self.next_param_names, default=default
        )

        if request.user.is_authenticated and self.is_first_login(request):
            redirect_url = get_redirect_url(
                request, param_names=self.signup_next_param_names, default=default
            )
            onboarding_url = self.get_onboarding_url(request)
            if onboarding_url and not self.should_skip_onboarding(request):
                redirect_url = self.get_onboarding_redirect_url(
                    request, onboarding_url, redirect_url
                )
            self.handle_first_login(request)

        return HttpResponseRedirect(redirect_url)
