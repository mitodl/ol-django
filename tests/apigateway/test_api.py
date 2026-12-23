"""Tests for the Apigateway API."""

import base64
import importlib
import json

import faker
import pytest
from django.conf import settings
from django.views.debug import SafeExceptionReporterFilter
from mitol.apigateway import api
from mitol.apigateway import settings as apigateway_settings
from mitol.common.envs import env
from mitol.common.factories.defaults import SsoUserFactory

from testapp.main.utils import generate_apisix_request, generate_fake_apisix_payload

FAKE = faker.Faker()
pytestmark = [pytest.mark.django_db]


@pytest.mark.parametrize("obj_type", ["request", "scope"])
def test_decode_x_header(obj_type):
    """Test decoding the userinfo header."""

    payload, user_info = generate_fake_apisix_payload()
    request = generate_apisix_request(obj_type, payload)

    decoded = api.decode_x_header(request)
    assert decoded == user_info


@pytest.mark.parametrize("obj_type", ["request", "scope"])
def test_get_user_id(obj_type):
    """Test getting the user ID (sub)."""

    payload, user_info = generate_fake_apisix_payload()
    request = generate_apisix_request(obj_type, payload)

    decoded = api.get_user_id_from_userinfo_header(request)
    assert decoded == user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD]


@pytest.mark.parametrize("obj_type", ["request", "scope"])
def test_get_username(obj_type):
    """Test getting the user ID (sub)."""

    user = SsoUserFactory.create()

    payload, user_info = generate_fake_apisix_payload(user=user)

    request = generate_apisix_request(obj_type, payload)

    decoded = api.get_username_from_userinfo_header(request)
    assert decoded != user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD]
    assert decoded == user.username


def test_create_userinfo_header():
    """Test that the userinfo header gets created properly."""

    user = SsoUserFactory.create()
    header_name = settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME.replace("HTTP_", "")
    header_data = api.create_userinfo_header(user)
    result = json.loads(base64.b64decode(header_data[header_name]).decode())

    assert result["sub"] == user.global_id


def test_create_userinfo_header_tuple_mapped_field(settings):
    """A ("field", override) entry reads the field it names."""
    settings.MITOL_APIGATEWAY_USERINFO_MODEL_MAP = {
        "user_fields": {"sub": "global_id", "name": ("first_name", False)},
        "additional_models": {},
    }
    user = SsoUserFactory.create(first_name="Mary")
    header_name = settings.MITOL_APIGATEWAY_USERINFO_HEADER_NAME.replace("HTTP_", "")
    header_data = api.create_userinfo_header(user)
    result = json.loads(base64.b64decode(header_data[header_name]).decode())

    assert result == {"sub": user.global_id, "name": "Mary"}


@pytest.mark.parametrize("obj_type", ["request", "scope"])
@pytest.mark.parametrize(
    "raw_header",
    [
        "abcde",
        base64.b64encode(b"not json").decode(),
        base64.b64encode(b"\xff\xfe").decode(),
        base64.b64encode(json.dumps(["a", "list"]).encode()).decode(),
        base64.b64encode(json.dumps("a string").encode()).decode(),
        "!!!!" + base64.b64encode(json.dumps({"sub": "someone"}).encode()).decode(),
    ],
)
def test_decode_x_header_malformed(caplog, obj_type, raw_header):
    """A header that isn't a base64-encoded JSON object is treated as missing."""

    request = generate_apisix_request(obj_type, raw_header)

    assert api.decode_x_header(request) is None
    assert api.get_user_id_from_userinfo_header(request) is None
    assert any(record.levelname == "WARNING" for record in caplog.records)


@pytest.mark.parametrize("obj_type", ["request", "scope"])
@pytest.mark.parametrize("user_info", [{}, {"email": "no-id@example.com"}])
def test_get_user_id_warns_without_id_field(caplog, obj_type, user_info):
    """A decoded header with no ID field logs a warning naming the field."""

    payload = base64.b64encode(json.dumps(user_info).encode()).decode()
    request = generate_apisix_request(obj_type, payload)

    assert api.get_user_id_from_userinfo_header(request) is None
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD in caplog.text


def test_get_username_honors_lookup_field(settings):
    """The username lookup uses MITOL_APIGATEWAY_USER_LOOKUP_FIELD."""

    settings.MITOL_APIGATEWAY_USER_LOOKUP_FIELD = "scim_external_id"
    user = SsoUserFactory.create(scim_external_id=FAKE.unique.uuid4())
    _, user_info = generate_fake_apisix_payload(user=user)
    user_info[settings.MITOL_APIGATEWAY_USERINFO_ID_FIELD] = user.scim_external_id
    payload = base64.b64encode(json.dumps(user_info).encode()).decode()

    request = generate_apisix_request("request", payload)

    assert api.get_username_from_userinfo_header(request) == user.username


def add_proof(request, *values):
    """Add X-Gateway-Secret headers to a generated request or scope."""

    if isinstance(request, dict):
        request["headers"] += [(b"x-gateway-secret", v.encode()) for v in values]
    elif values:
        # WSGI and ASGI both join a repeated header into one value
        request.META["HTTP_X_GATEWAY_SECRET"] = ",".join(values)
    return request


@pytest.mark.parametrize("obj_type", ["request", "scope"])
@pytest.mark.parametrize(
    ("secrets", "proofs", "accepted"),
    [
        ([], [], True),
        ([], ["anything"], True),
        (["current"], ["current"], True),
        (["new", "old"], ["old"], True),
        (["current"], [], False),
        (["current"], [""], False),
        (["current"], ["wrong"], False),
        (["current"], ["curren"], False),
        (["current"], ["\u00e9"], False),
        (["current"], ["current", "wrong"], False),
        (["current"], ["wrong", "current"], False),
        ([""], [], False),
        ([""], [""], False),
    ],
)
def test_decode_x_header_gateway_proof(  # noqa: PLR0913, PLR0917
    settings, caplog, obj_type, secrets, proofs, accepted
):
    """With secrets configured, userinfo needs a matching proof header."""

    settings.MITOL_APIGATEWAY_PROOF_SECRETS = secrets
    payload, user_info = generate_fake_apisix_payload()
    request = add_proof(generate_apisix_request(obj_type, payload), *proofs)

    assert api.decode_x_header(request) == (user_info if accepted else None)
    assert ("HTTP_X_GATEWAY_SECRET" in caplog.text) is not accepted


def test_create_userinfo_header_includes_proof(settings):
    """A test client using the helper gets past the proof check."""

    settings.MITOL_APIGATEWAY_PROOF_SECRETS = ["new", "old"]

    headers = api.create_userinfo_header(SsoUserFactory.create())

    assert headers.get("X_GATEWAY_SECRET") == "new"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", []), (" , ", []), ("one", ["one"]), ("new, old,\n", ["new", "old"])],
)
def test_proof_secrets_from_environment(monkeypatch, value, expected):
    """A blank variable leaves the check off instead of refusing every login."""

    monkeypatch.setenv("MITOL_APIGATEWAY_PROOF_SECRETS", value)
    env.reset()
    importlib.reload(apigateway_settings)
    try:
        assert expected == apigateway_settings.MITOL_APIGATEWAY_PROOF_SECRETS
    finally:
        monkeypatch.undo()
        env.reload()
        importlib.reload(apigateway_settings)


def test_django_error_reports_mask_the_secret(rf):
    """The header's name has to keep matching Django's sensitive-name pattern."""

    request = rf.get("/", headers={"X-Gateway-Secret": "value"})
    report = SafeExceptionReporterFilter().get_safe_request_meta(request)

    assert report["HTTP_X_GATEWAY_SECRET"] == (
        SafeExceptionReporterFilter.cleansed_substitute
    )
