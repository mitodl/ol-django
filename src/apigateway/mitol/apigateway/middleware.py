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
        Set REMOTE_USER from the userinfo header's ID and log that user in.

        A missing header, or one with no usable ID, takes RemoteUserMiddleware's
        missing-header path with any REMOTE_USER the app server set removed. A
        request with no authenticated user is passed to RemoteUserMiddleware.

        An authenticated request skips RemoteUserMiddleware's same-user check.
        That check compares on USERNAME_FIELD, while REMOTE_USER holds the value
        of MITOL_APIGATEWAY_USER_LOOKUP_FIELD, and where the two fields differ
        it logs the session out and back in on every request, which flushes the
        session, rotates the session key and CSRF token, and rewrites
        last_login. Instead the header goes to authenticate(), whose backend
        resolves it on its own lookup field and clean_username(), and the
        session is kept when that returns the session user. configure_user
        still runs on every request (e.g. to apply userinfo updates or
        reconcile related data). If authenticate() returns no user or a
        different one, this acts on that result itself, since
        RemoteUserMiddleware would authenticate again.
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

        if request.user.is_authenticated:
            user = auth.authenticate(request, remote_user=user_id)
            if user is not None and user.pk == request.user.pk:
                request.user = user
                return
            # The header names someone else, or no longer resolves to the
            # session user (e.g. configure_user raised, which
            # ApisixRemoteUserBackend turns into None). RemoteUserMiddleware
            # would authenticate a second time, running configure_user again,
            # so act on this result as it would: log out the session only if a
            # RemoteUserBackend logged it in (a ModelBackend session stays),
            # then log in the user authenticate() returned, if any.
            self._remove_invalid_user(request)
            if user is not None:
                request.user = user
                auth.login(request, user)
            return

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
