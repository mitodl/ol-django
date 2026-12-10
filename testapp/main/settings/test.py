"""Test-only settings"""

import os

from mitol.common.envs import import_settings_modules

os.environ.setdefault("OTEL_SERVICE_NAME", "testapp")

import_settings_modules("main.settings.shared")

MITOL_DIGITAL_CREDENTIALS_VERIFY_SERVICE_BASE_URL = "http://localhost:5000/"
MITOL_DIGITAL_CREDENTIALS_BUILD_CREDENTIAL_FUNC = "main.integration.build_credential"
MITOL_DIGITAL_CREDENTIALS_HMAC_SECRET = "abc123"  # noqa: S105

# mail app settings
MITOL_MAIL_MESSAGE_CLASSES = ["main.messages.SampleMessage"]

MITOL_MAIL_FROM_EMAIL = "invalid@localhost"
MITOL_MAIL_REPLY_TO_ADDRESS = "invalid@localhost"
MITOL_MAIL_ENABLE_EMAIL_DEBUGGER = True

# hubspot settings
MITOL_HUBSPOT_API_PRIVATE_TOKEN = "testtoken"  # noqa: S105

CACHES = {
    # general durable cache (redis should be considered ephemeral)
    "durable": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "durable_cache",
    },
}

FEATURES = {}

MITOL_APIGATEWAY_LOGOUT_URL = "/logout/oidc"
MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST = "/app-after-logout"
