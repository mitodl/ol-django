"""
Settings for the apigateway app. See the README.md for more detail.

These should be reasonable defaults - override (or pull from env) as necessary.
"""

from mitol.common.envs import get_bool, get_delimited_list

# apigateway configuration

# Disable middleware. For local testing - you can have the middleware in place
# but not use it and use Django's built-in users instead.
MITOL_APIGATEWAY_DISABLE_MIDDLEWARE = False

# The header that contains the user data from the upstream API gateway.
MITOL_APIGATEWAY_USERINFO_HEADER_NAME = "HTTP_X_USERINFO"

# Secrets that prove a request came through the API gateway. When any are set,
# the userinfo header is ignored unless the proof header holds one of them.
# Empty turns the check off. To rotate, list the new secret and the old one
# until the gateway sends the new one.
# Blank entries are dropped, so a variable set to an empty string is off too.
MITOL_APIGATEWAY_PROOF_SECRETS = [
    secret.strip()
    for secret in get_delimited_list(
        name="MITOL_APIGATEWAY_PROOF_SECRETS",
        default=[],
        description=(
            "Comma-separated secrets, one of which the API gateway must send for "
            "the userinfo header to be trusted"
        ),
    )
    if secret.strip()
]

# The header the gateway sends its secret in. Django's error reports mask it
# because its name contains SECRET, so a replacement name should contain one of
# the words Django looks for too (API, AUTH, TOKEN, KEY, SECRET, PASS, SIGNATURE).
MITOL_APIGATEWAY_PROOF_HEADER_NAME = "HTTP_X_GATEWAY_SECRET"

# The header that contains the value we want for user ID.
# This should match with USERNAME_FIELD in the user model.
MITOL_APIGATEWAY_USERINFO_ID_FIELD = "sub"

# Maps user data from the upstream API gateway to the user model(s)
MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
    # Mappings to the user model.
    "user_fields": {
        # Keys are data returned from the API gateway.
        # Values are the user object field name.
        "preferred_username": "username",
        "email": "email",
        "sub": "global_id",
        "name": "name",
    },
    # Additional models to map in.
    # Key is the model name, then a list of tuples of header field name, model
    # field name, and default. The FK for the related user should be "user".
    "additional_models": {
        # Sample:
        # "users.UserProfile": [
        #     ("email_optin", "email_optin", False),  # noqa: ERA001
        #     ("country_code", "country_code", ""),  # noqa: ERA001
        # ],
        # ..then add additional ones here if needed
    },
}

# Set to True to create users that we see but aren't aware of.
# Set to False if you're managing that elsewhere (like with social-auth).
MITOL_APIGATEWAY_USERINFO_CREATE = get_bool(
    name="MITOL_APIGATEWAY_USERINFO_CREATE",
    default=True,
    description="Create users that we see but aren't aware of",
)

# Set to True to update users we've seen before. This defaults to False because
# the userinfo the gateway attaches to a request is only refreshed when the user
# logs in, so updating on every request will clobber newer data written by a
# backchannel process (SCIM, etc). Only set this to True if there is no such
# backchannel, otherwise user info will fall out of sync with the IdP.
MITOL_APIGATEWAY_USERINFO_UPDATE = get_bool(
    name="MITOL_APIGATEWAY_USERINFO_UPDATE",
    default=False,
    description="Update users we've seen before",
)

# This is the name of the field used to lookup the user
MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "global_id"

# URL configuration

# The gateway's logout path (the openid-connect plugin's logout_path). The
# logout view redirects here when the request has a gateway session. Don't set
# it to the path the logout view itself is mounted at: on a route where the
# gateway doesn't intercept that path, the view would redirect to itself.
MITOL_APIGATEWAY_LOGOUT_URL = "/logout/oidc"

# Where the logout view sends the user when no usable next was given.
MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST = "/app"

# Where the login view sends the user when no usable next was given.
MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST = "/app"

# Onboarding URL the login view sends a first login to. Empty disables it.
MITOL_APIGATEWAY_NEW_USER_LOGIN_URL = ""

# Hosts, besides the request's own, that next may point at. Relative URLs are
# always allowed.
MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS = [
    "localhost",
]

# Signed cookie that carries next across the gateway and Keycloak logout hop,
# since the gateway's post_logout_redirect_uri is static.
MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME = "mitol_apigateway_logout_next"
MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE = 60
