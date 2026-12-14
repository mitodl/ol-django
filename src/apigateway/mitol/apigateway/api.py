"""API functions."""

import base64
import json
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest

log = logging.getLogger(__name__)
User = get_user_model()


def decode_x_header(request: HttpRequest | dict | None) -> dict | None:
    """
    Decode an 'X-' header.

    API gateways put the user information in a header, typically X-Userinfo, as
    a base64 encoded JSON string. This function decodes and de-JSONs that string
    and returns the resulting dict.

    This will work for both HttpRequest and Channel scopes.

    Args:
        request (HttpRequest | dict | None): the HTTP request, a Channels
            scope dict, or None when the caller of authenticate() didn't pass
            one
    Returns:
    dict of decoded values, or None if there is no request, the header isn't
    found, or it isn't a base64-encoded JSON object
    """

    if request is None:
        return None

    if isinstance(request, HttpRequest):
        x_userinfo = request.META.get(
            settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME, False
        )
    else:
        # We've likely got a scope dict from Channels.
        # We need to do some processing - scopes don't append HTTP_, don't upper
        # the header name, and don't convert - to _. (Also these get stored as
        # bytes.)
        check_header = (
            settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME.lower()
            .replace("http_", "")
            .replace("_", "-")
        )
        scope_headers = request.get("headers", [])
        x_userinfo = [x[1] for x in scope_headers if x[0].decode() == check_header]

        if len(x_userinfo) == 0:
            log.warning("No %s header found", check_header)
            return None

        x_userinfo = x_userinfo.pop()

    if not x_userinfo:
        log.warning(
            "No %s header found", settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME
        )
        return None

    try:
        decoded_x_userinfo = json.loads(base64.b64decode(x_userinfo, validate=True))
    except ValueError as exc:
        log.warning(
            "Unable to decode %s header: %s",
            settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME,
            exc,
        )
        return None

    if not isinstance(decoded_x_userinfo, dict):
        log.warning(
            "%s header is not a JSON object",
            settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME,
        )
        return None

    return decoded_x_userinfo


def get_user_id_from_userinfo_header(request: HttpRequest | dict) -> str | None:
    """Return the user ID from the userinfo header."""

    decoded_headers = decode_x_header(request)

    if decoded_headers is None:
        return None

    user_id = decoded_headers.get(settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD)
    if not user_id:
        log.warning(
            "%s header has no %s field",
            settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME,
            settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD,
        )
    return user_id


def get_username_from_userinfo_header(request: HttpRequest | dict) -> str | None:
    """Return the username from the userinfo header."""

    user_id = get_user_id_from_userinfo_header(request)

    if not user_id:
        return None

    return User.objects.get(
        **{settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD: user_id}
    ).username


def mapped_field_name(model_field) -> str:
    """
    Return the user model field a user_fields value names.

    :param model_field: a field name, or a ("field_name", override) tuple
    :returns: the field name
    """
    return model_field[0] if isinstance(model_field, tuple) else model_field


def create_userinfo_header(user):
    """
    Create an X_USERINFO header, so we can fake out auth properly.
    APIClient has a force_authenticate method that adds the user account to the
    fake request, but the middleware in apigateway will kick it out because the
    header won't be there. So, use this to add the header when creating APIClients.
    Ex: new APIClient(headers=create_userinfo_header(myuser))
    This will use the model map in reverse. It will only care about the
    user_fields
    """

    model_map = settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP
    header_name = settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME.replace("HTTP_", "")
    header_data = {
        header_field: str(getattr(user, mapped_field_name(model_field), None))
        for header_field, model_field in model_map["user_fields"].items()
    }

    return {header_name: base64.b64encode(json.dumps(header_data).encode())}
