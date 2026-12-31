"""Test Cases for Djoser Views"""

import pytest
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response

pytestmark = pytest.mark.django_db
EMAIL = "email@example.com"


@pytest.fixture
def user():
    from mitol.common.factories import UserFactory  # noqa: PLC0415

    return UserFactory.create(email=EMAIL)


class TestDjoserView:
    """Tests for views that modify Djoser views"""

    @pytest.mark.parametrize(
        "response_status,expected_session_update",  # noqa: PT006
        [
            [status.HTTP_200_OK, True],  # noqa: PT007
            [status.HTTP_204_NO_CONTENT, True],  # noqa: PT007
            [status.HTTP_400_BAD_REQUEST, False],  # noqa: PT007
        ],
    )
    def test_password_change_session_update(
        self, mocker, response_status, expected_session_update, client, user
    ):
        """
        Tests that the password change view updates the Django session when the
        request succeeds.
        """
        mocker.patch(
            "mitol.authentication.views.djoser_views.UserViewSet.set_password",
            return_value=Response(data={}, status=response_status),
        )
        update_session_patch = mocker.patch(
            "mitol.authentication.views.djoser_views.update_session_auth_hash",
            return_value=mocker.Mock(),
        )
        client.force_login(user)
        client.post(reverse("set-password-api"), {})
        assert update_session_patch.called is expected_session_update

    @pytest.mark.parametrize("set_notification_backend", [False, True])
    def test_password_reset_email(  # noqa: PLR0913, PLR0917
        self, mocker, settings, mailoutbox, client, user, set_notification_backend
    ):
        """Password reset uses the package's reply-to and an optional backend"""
        settings.MITOL_AUTHENTICATION_FROM_EMAIL = "from@example.com"
        settings.MITOL_AUTHENTICATION_REPLY_TO_EMAIL = "reply-to@example.com"
        if set_notification_backend:
            settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
            settings.NOTIFICATION_EMAIL_BACKEND = (
                "django.core.mail.backends.locmem.EmailBackend"
            )
        # apps supply the password_reset templates
        mocker.patch(
            "mitol.authentication.views.djoser_views.render_email_templates",
            return_value=("subject", "text", "<p>html</p>"),
        )

        response = client.post(reverse("password-reset-api"), {"email": user.email})

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert [message.to for message in mailoutbox] == [[user.email]]
        assert mailoutbox[0].from_email == "from@example.com"
        assert mailoutbox[0].extra_headers == {"Reply-To": "reply-to@example.com"}

    @pytest.mark.parametrize("email", [EMAIL, "unknown@example.com"])
    @pytest.mark.usefixtures("user")
    def test_password_reset_mail_server_down(self, mocker, settings, client, email):
        """A mail server outage doesn't reveal which accounts exist"""
        settings.NOTIFICATION_EMAIL_BACKEND = (
            "django.core.mail.backends.smtp.EmailBackend"
        )
        mocker.patch("smtplib.SMTP", side_effect=ConnectionRefusedError)
        mocker.patch(
            "mitol.authentication.views.djoser_views.render_email_templates",
            return_value=("subject", "text", "<p>html</p>"),
        )

        response = client.post(reverse("password-reset-api"), {"email": email})

        assert response.status_code == status.HTTP_204_NO_CONTENT
