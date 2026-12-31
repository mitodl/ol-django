"""
Custom views to override default djoser behaviours
"""

from anymail.message import AnymailMessage
from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.core import mail as django_mail
from djoser.email import PasswordResetEmail as DjoserPasswordResetEmail
from djoser.utils import ActionViewMixin
from djoser.views import UserViewSet
from mitol.mail.api import render_email_templates, send_message
from rest_framework import status
from rest_framework.decorators import action


class CustomDjoserAPIView(UserViewSet, ActionViewMixin):
    """
    Overrides the post method of a Djoser view to update session after successful password change
    """  # noqa: E501

    @action(["post"], detail=False)
    def set_password(self, request, *args, **kwargs):
        """
        Overrides CustomDjoserAPIView.set_password to update the session after a successful
        password change. Without this explicit refresh, the user's session would be
        invalid and they would be logged out.
        """  # noqa: E501, D401
        response = super().set_password(request, *args, **kwargs)
        if response.status_code in (status.HTTP_200_OK, status.HTTP_204_NO_CONTENT):
            update_session_auth_hash(self.request, self.request.user)
        return response


class CustomPasswordResetEmail(DjoserPasswordResetEmail):
    """Custom class to modify base functionality in Djoser's PasswordResetEmail class"""

    def send(self, to, *args, **kwargs):  # noqa: ARG002
        """
        Overrides djoser.email.PasswordResetEmail#send to use our mail API.
        """  # noqa: D401
        context = self.get_context_data()
        context.update(self.context)
        subject, text_body, html_body = render_email_templates(
            "password_reset", context
        )
        msg = AnymailMessage(
            subject=subject,
            body=text_body,
            to=to,
            from_email=settings.MITOL_AUTHENTICATION_FROM_EMAIL,
            # None falls back to EMAIL_BACKEND
            connection=django_mail.get_connection(
                getattr(settings, "NOTIFICATION_EMAIL_BACKEND", None)
            ),
            headers={"Reply-To": settings.MITOL_AUTHENTICATION_REPLY_TO_EMAIL},
        )
        msg.attach_alternative(html_body, "text/html")
        # Opens the connection itself, so an outage is logged instead of returning
        # a 500 only for emails that have an account
        send_message(msg)

    def get_context_data(self):
        """Adds base_url to the template context"""  # noqa: D401
        context = super().get_context_data()
        context["base_url"] = settings.SITE_BASE_URL
        return context
