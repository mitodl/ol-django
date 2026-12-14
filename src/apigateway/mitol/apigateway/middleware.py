"""
Middleware to fetch the user out of the headers.
Middleware for channels is in middleware_channels.py.
"""

import contextlib
import logging

from asgiref.sync import iscoroutinefunction, sync_to_async
from django.conf import settings
from django.contrib import auth
from django.contrib.auth.middleware import (
    PersistentRemoteUserMiddleware,
    RemoteUserMiddleware,
)
from mitol.apigateway.api import get_user_id_from_userinfo_header

log = logging.getLogger(__name__)


class ApisixUserMiddleware(RemoteUserMiddleware):
    """Checks for and processes APISIX-specific headers."""

    def __call__(self, request):
        """Run auth processing and set post-logout redirect cookie on response."""
        if settings.MITOL_APIGATEWAY_DISABLE_MIDDLEWARE:
            return self.get_response(request)

        if iscoroutinefunction(self.get_response):
            return self._acall(request)

        response = super().__call__(request)
        return self._set_next_cookie(request, response)

    async def _acall(self, request):
        """Async version of __call__()."""
        response = await super().__acall__(request)
        return self._set_next_cookie(request, response)

    def _set_next_cookie(self, request, response):
        """Copy the next query parameter into a short-lived cookie."""
        next_param = request.GET.get("next") if request.GET else None
        if next_param:
            log.debug(
                "ApisixUserMiddleware.__call__: Setting next cookie to %s",
                next_param,
            )
            response.set_cookie("next", next_param, max_age=30, secure=False)

        log.debug(
            "ApisixUserMiddleware.__call__: Next cookie is %s",
            response.cookies.get("next"),
        )

        return response

    def process_request(self, request):
        """
        Set REMOTE_USER from the userinfo header's ID and log that user in.

        A missing header, or one with no usable ID, takes RemoteUserMiddleware's
        missing-header path with any REMOTE_USER the app server set removed.
        Otherwise a header for a user other than the session user is passed to
        RemoteUserMiddleware.

        RemoteUserMiddleware only recognizes the session user as the header
        user by comparing on USERNAME_FIELD, while REMOTE_USER holds the value
        of MITOL_APIGATEWAY_USER_LOOKUP_FIELD. Where the two fields differ it
        logs the session out and back in on every request, which flushes the
        session, rotates the session key and CSRF token, and rewrites
        last_login. So when the session user already matches on the lookup
        field, the session is kept, but the user is still passed through
        authenticate() so the backend's configure_user runs on every request
        (e.g. to apply userinfo updates or reconcile related data). If
        authenticate() returns no user or a different one, this acts on that
        result itself, since RemoteUserMiddleware would authenticate again.
        """

        log.debug("ApisixUserMiddleware.process_request: started")

        if settings.MITOL_APIGATEWAY_DISABLE_MIDDLEWARE:
            return

        user_id = None
        if request.META.get(settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME):
            user_id = get_user_id_from_userinfo_header(request)

        if not user_id:
            # No header, or one with no usable ID (it didn't decode, or has no
            # ID field). Either way RemoteUserMiddleware's missing-header path
            # applies, so PersistentApisixUserMiddleware keeps the session.
            request.META.pop("REMOTE_USER", None)
            super().process_request(request)
            return

        request.META["REMOTE_USER"] = user_id

        if request.user.is_authenticated and self._is_session_user(request, user_id):
            user = auth.authenticate(request, remote_user=user_id)
            if user is not None and user.pk == request.user.pk:
                request.user = user
                return
            # The header no longer resolves to the session user (e.g.
            # configure_user raised, which ApisixRemoteUserBackend turns into
            # None). RemoteUserMiddleware would authenticate a second time,
            # running configure_user again, so act on this result as it would:
            # log out the session only if a RemoteUserBackend logged it in
            # (a ModelBackend session stays), then log in the user
            # authenticate() returned, if any.
            self._remove_invalid_user(request)
            if user is not None:
                request.user = user
                auth.login(request, user)
            return

        super().process_request(request)

    def _is_session_user(self, request, user_id) -> bool:
        """
        Return whether the session user is the one the header identifies.

        Compares on the session backend's lookup field after its
        clean_username(), as strings, so a non-string lookup field (e.g. a
        UUIDField) or a backend that overrides either one still matches. A user
        that some other middleware attached, with no login session or with a
        session backend that no longer imports, falls back to the lookup field
        setting and the raw header value.
        """
        backend = None
        backend_path = request.session.get(auth.BACKEND_SESSION_KEY)
        if backend_path:
            # RemoteUserMiddleware._remove_invalid_user() tolerates this too.
            with contextlib.suppress(ImportError):
                backend = auth.load_backend(backend_path)
        lookup_field = getattr(
            backend, "lookup_field", settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD
        )
        session_value = getattr(request.user, lookup_field, None)
        if session_value is None:
            return False
        clean_username = getattr(backend, "clean_username", None)
        if clean_username is not None:
            user_id = clean_username(user_id)
        return str(session_value) == str(user_id)

    async def aprocess_request(self, request):
        """
        See process_request().

        RemoteUserMiddleware stops calling an overridden process_request()
        from its async path in Django 6.1, so this delegates to it explicitly.
        """
        await sync_to_async(self.process_request, thread_sensitive=True)(request)


class PersistentApisixUserMiddleware(
    PersistentRemoteUserMiddleware, ApisixUserMiddleware
):
    """Persistent version of the ApisixUserMiddleware."""
