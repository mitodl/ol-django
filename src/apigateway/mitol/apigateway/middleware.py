"""
Middleware to fetch the user out of the headers.
Middleware for channels is in middleware_channels.py.
"""

import logging

from asgiref.sync import sync_to_async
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
        """Run auth processing, unless the middleware is disabled."""
        if settings.MITOL_APIGATEWAY_DISABLE_MIDDLEWARE:
            return self.get_response(request)

        return super().__call__(request)

    def process_request(self, request):
        """
        Modify the header to contain username, pass off to RemoteUserMiddleware.

        RemoteUserMiddleware only recognizes the session user as the header
        user by comparing on USERNAME_FIELD, while REMOTE_USER holds the value
        of MITOL_APIGATEWAY_USER_LOOKUP_FIELD. Where the two fields differ it
        logs the session out and back in on every request, which flushes the
        session, rotates the session key and CSRF token, and rewrites
        last_login. So when the session user already matches on the lookup
        field, the session is kept, but the user is still passed through
        authenticate() so the backend's configure_user runs on every request
        (e.g. to apply userinfo updates or reconcile related data).
        """

        log.debug("ApisixUserMiddleware.process_request: started")

        if settings.MITOL_APIGATEWAY_DISABLE_MIDDLEWARE:
            return

        if request.META.get(settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME):
            user_id = get_user_id_from_userinfo_header(request)
            request.META["REMOTE_USER"] = user_id

            lookup_field = settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD
            if (
                user_id
                and request.user.is_authenticated
                and getattr(request.user, lookup_field, None) == user_id
            ):
                user = auth.authenticate(request, remote_user=user_id)
                if user is not None and user.pk == request.user.pk:
                    request.user = user
                    return
                # The header no longer resolves to the session user (e.g. it
                # was deactivated). Fall through to RemoteUserMiddleware, which
                # handles it as on main: it logs out a session stored by a
                # RemoteUserBackend and tries a fresh login, unless
                # USERNAME_FIELD is the lookup field, where its own same-user
                # check returns early.

        super().process_request(request)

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
