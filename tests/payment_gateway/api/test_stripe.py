"""Tests for the Stripe Payment Gateway"""

import json
import logging
import sys
from dataclasses import asdict
from decimal import Decimal

import faker
import pytest
import stripe
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django.urls import path, resolve
from main.factories import CartItemFactory, OrderFactory
from mitol.payment_gateway import api, constants
from mitol.payment_gateway.exceptions import (
    BadStripeWebhookSecretError,
    ImproperStripeWebhookRequestError,
    InvalidStripeCheckoutSessionError,
    NoStripeWebhookSecretError,
)
from mitol.payment_gateway.factories import (
    StripeCheckoutSessionWithPIEventFactory,
    StripePaymentMethodTypeFactory,
    StripeSimpleCheckoutSessionFactory,
    StripeWebhookSecretRouteFactory,
)
from mitol.payment_gateway.fixtures import stripe_event
from mitol.payment_gateway.models import PaymentMethodType, StripePaymentMethodType

FAKE = faker.Factory.create()
pytestmark = [pytest.mark.django_db]


class MockCheckoutSession:
    """A mocked checkout session."""

    url = FAKE.url()


class MockStripeEventData:
    """Stores the "object" for the event below."""

    object = {"type": "some-sort-of-stripe-data"}


class MockStripeEvent:
    """A mocked out Stripe event."""

    id = ""
    data = None

    def __init__(self):
        """Make the data"""

        self.data = MockStripeEventData()


@pytest.fixture(autouse=True)
def stripe_settings_factory(settings):
    """Set the app to use the Stripe gateway."""

    settings.ECOMMERCE_DEFAULT_PAYMENT_GATEWAY = constants.MITOL_PAYMENT_GATEWAY_STRIPE
    settings.MITOL_PAYMENT_GATEWAY_STRIPE_API_KEY = (
        f"sk_test_{FAKE.random_letters(length=32)}"
    )


@pytest.fixture
def stripe_gateway():
    """Return the Stripe gateway."""

    return api.PaymentGateway.get_gateway_class(constants.MITOL_PAYMENT_GATEWAY_STRIPE)


@pytest.mark.parametrize(
    ("enable_payment_method_types", "include_custom"),
    [(True, True), (True, False), (False, True)],
)
def test_start_payment(mocker, settings, enable_payment_method_types, include_custom):
    """
    Test that calling start_payment generates the proper payload for Stripe.

    This should exercise the order payload generation code, ensure the gateway
    API is calling the proper Stripe API, and check to make sure the returned
    data has the correct return type. The preview API version should only be
    requested if the session includes custom payment method types.
    """

    receipt_url = FAKE.url()
    cancel_url = FAKE.url()

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_ENABLE_PAYMENT_METHOD_TYPES = (
        enable_payment_method_types
    )
    settings.MITOL_PAYMENT_GATEWAY_STRIPE_PREVIEW_API_VERSION = "2026-01-28.preview"
    custom_method = StripePaymentMethodTypeFactory.create(is_default=include_custom)
    builtin_method = StripePaymentMethodTypeFactory.create(builtin=True)

    order = OrderFactory.create()
    item = CartItemFactory.create()
    order.items.append(item)

    stripe_session_data = {
        "client_reference_id": order.reference,
        "customer_email": order.email,
        "line_items": [
            {
                "quantity": item.quantity,
                "price_data": {
                    "currency": "USD",
                    "unit_amount_decimal": (
                        Decimal(item.unitprice + item.taxable).quantize(Decimal("1.00"))
                        * 100
                    ),
                    "tax_behavior": "inclusive",
                    "product_data": {
                        "name": item.name,
                        "description": item.name,
                        "metadata": asdict(item),
                    },
                },
            },
        ],
        "mode": "payment",
        "ui_mode": "hosted_page",
        "success_url": receipt_url,
        "cancel_url": cancel_url,
        "metadata": {},
    }

    use_preview = enable_payment_method_types and include_custom
    if use_preview:
        stripe_session_data["custom_payment_method_types"] = [custom_method.stripe_id]
    if enable_payment_method_types:
        stripe_session_data["allowed_payment_method_types"] = [builtin_method.stripe_id]

    mocked_stripe_session_create = mocker.patch(
        "stripe.checkout._session_service.SessionService.create",
        side_effect=lambda *_, **__: MockCheckoutSession(),
    )

    result = api.PaymentGateway.start_payment(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE, order, receipt_url, cancel_url
    )

    assert "method" in result
    assert result["method"] == "GET"
    if use_preview:
        mocked_stripe_session_create.assert_called_with(
            stripe_session_data, options={"stripe_version": "2026-01-28.preview"}
        )
    else:
        mocked_stripe_session_create.assert_called_with(stripe_session_data)


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("2026-01-28.preview", "2026-01-28.preview"),
        (None, "2026-08-26.preview"),
        ("", "2026-08-26.preview"),
    ],
)
def test_get_preview_api_version(
    mocker, settings, stripe_gateway, configured, expected
):
    """Test the preview API version uses the setting, or the SDK version date."""

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_PREVIEW_API_VERSION = configured
    mocker.patch("stripe._api_version._ApiVersion.CURRENT", "2026-08-26.dahlia")
    # StripeClient ignores the module-level version, so this shouldn't either.
    mocker.patch("stripe.api_version", "2024-06-20")

    assert stripe_gateway._get_preview_api_version() == expected  # noqa: SLF001


def _setup_webhook_test(mocker):
    """Set up the data for a webhook test."""

    route_match = StripeWebhookSecretRouteFactory.create()
    url_name = route_match.url_name

    event = MockStripeEvent()
    event.id = "ev_test1234"

    class TestUrlconf:
        urlpatterns = [
            path("", lambda _: HttpResponse("OK"), name=url_name),
        ]

    mocked_construct_event = mocker.patch(
        "stripe._stripe_client.StripeClient.construct_event",
        return_value=event,
    )

    request = RequestFactory().post(
        "/",
        {"id": event.id},
        content_type="application/json",
        headers={"Stripe-Signature": "test1234"},
    )

    with override_settings(ROOT_URLCONF=TestUrlconf):
        request.resolver_match = resolve("/")

    assert request.resolver_match
    assert request.resolver_match.url_name == url_name

    return (route_match, event, mocked_construct_event, request)


@pytest.mark.parametrize(
    "multimatch",
    [
        False,
        True,
    ],
)
def test_webhook_validation(mocker, multimatch):
    """
    Test that the webhook validation works as expected in normal circumstances.

    Webhook data is submitted with a signature that is encrypted with a shared
    key. Keys are generated per configured webhook target, so there may be
    multiple keys; Stripe allows multiple webhooks to be configured with the same
    target, so the same app endpoint may receive messages signed with different
    valid keys.

    The top-level get_formatted_response calls decode_processor_response, which
    in turn is a wrapper for perform_processor_response_validation in the Stripe
    gateway, so we just need to call that.

    This tests the case where everything matches - there's a webhook key set up
    for the current request - and where there's multiple positive matches.
    """

    route_match, event, mocked_construct_event, request = _setup_webhook_test(mocker)

    match_secrets = [route_match.secret.webhook_secret]

    if multimatch:
        # We can have multiple routes match for a given key.
        second_route_match = StripeWebhookSecretRouteFactory.create(
            url_name=route_match.url_name
        )
        match_secrets.append(second_route_match.secret.webhook_secret)

    def _construct_event_key_matcher(secret):
        """Check that the secret is one of the ones we're supposed to find."""

        assert secret in match_secrets
        return event

    mocked_construct_event.side_effect = lambda _, __, secret: (
        _construct_event_key_matcher(secret)
    )

    result = api.PaymentGateway.validate_processor_response(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
    )

    mocked_construct_event.assert_called()
    assert result == event


@pytest.mark.parametrize(
    "error_type",
    [
        "bad_payload",
        "bad_json",
        "bad_id",
    ],
)
def test_webhook_validation_setup_errors(mocker, error_type):
    """
    Test that the webhook validation works as expected when the request payload is bad.

    The payload must exist, be proper JSON, and have an "id" prop or we won't be
    able to process it further.
    """

    _setup_webhook_test(mocker)

    exc_msg = "Empty payload received."
    request_body = ""
    if error_type == "bad_json":
        exc_msg = "Improper JSON payload found."
        request_body = "this is just a bare string"
    elif error_type == "bad_id":
        exc_msg = "Improper JSON payload found (no 'id' prop)."
        request_body = {
            "some_other_field": "test1234",
        }

    request = RequestFactory().post(
        "/",
        request_body,
        content_type="application/json",
        headers={"Stripe-Signature": "test1234"},
    )

    with pytest.raises(ImproperStripeWebhookRequestError) as exc:
        api.PaymentGateway.validate_processor_response(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
        )

    assert exc_msg in str(exc.value)


def test_webhook_validation_bad_url_name(mocker, caplog):
    """
    Test that the webhook validation works as expected when the URL name is bad.

    Not sure why this would happen but if the resolver in the request can't figure
    out what the URL route is, then it should use the path_info instead.
    """

    route_match, _, _, request = _setup_webhook_test(mocker)

    route_match.url_name = "/"
    route_match.save()

    request.resolver_match.url_name = None

    with caplog.at_level(logging.WARNING):
        api.PaymentGateway.validate_processor_response(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
        )

    assert "using path_info" in caplog.text


def test_webhook_validation_no_route_match(mocker):
    """
    Test that the webhook validation works as expected when there is no route match.

    If there's no match for the requested URL, then our API should raise an
    exception.
    """

    route_match, _, _, request = _setup_webhook_test(mocker)

    route_match.url_name = FAKE.url()
    route_match.save()

    with pytest.raises(NoStripeWebhookSecretError):
        api.PaymentGateway.validate_processor_response(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
        )


def test_webhook_validation_no_secret_match(mocker):
    """
    Test that the webhook validation works as expected when there is no secret match.

    If the secret we supply isn't valid, the Stripe SDK raises an exception, and
    we move on to the next secret to try. If none of them match, we should raise
    an exception and stop.
    """

    route_match, _, mocked_construct_event, request = _setup_webhook_test(mocker)
    StripeWebhookSecretRouteFactory.create(url_name=route_match.url_name)

    mocked_construct_event.side_effect = stripe.error.SignatureVerificationError(
        "bad times", "header"
    )

    with pytest.raises(BadStripeWebhookSecretError):
        api.PaymentGateway.validate_processor_response(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
        )


def test_webhook_validation_stripe_payload_error(mocker):
    """
    Test that the webhook validation works when there is a Stripe payload error.

    construct_event will raise a ValueError if it finds some sort of issue beyond
    the signature or secret being invalid.
    """

    route_match, _, mocked_construct_event, request = _setup_webhook_test(mocker)
    StripeWebhookSecretRouteFactory.create(url_name=route_match.url_name)

    mocked_construct_event.side_effect = ValueError("something went wrong")

    with pytest.raises(ImproperStripeWebhookRequestError):
        api.PaymentGateway.validate_processor_response(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
        )


def test_webhook_validation_some_secret_match(mocker):
    """
    Test that the webhook validation works as expected when there is no secret match.

    If the secret we supply isn't valid, the Stripe SDK raises an exception, and
    we move on to the next secret to try. We should get a valid return value back
    if one matches, though.
    """

    route_match, event, mocked_construct_event, request = _setup_webhook_test(mocker)
    second_route_match = StripeWebhookSecretRouteFactory.create(
        url_name=route_match.url_name
    )

    def _raise_if_not_second(secret, sig_header):
        """Raise SignatureVerificationError if the secret isn't the second one."""

        if secret != second_route_match.secret.webhook_secret:
            raise stripe.error.SignatureVerificationError("bad times", sig_header)  # noqa: EM101,TRY003

        return event

    mocked_construct_event.side_effect = lambda _, sig_header, secret: (
        _raise_if_not_second(secret, sig_header)
    )

    result = api.PaymentGateway.validate_processor_response(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE, request
    )

    mocked_construct_event.assert_called()
    assert result == event


@pytest.mark.parametrize(
    "transaction_dict_source",
    [
        "event",
        "session",
    ],
)
@pytest.mark.parametrize(
    "use_pi_object",
    [
        True,
        False,
    ],
)
def test_get_refund_request(transaction_dict_source, use_pi_object):
    """Test that we are generating a refund request properly."""

    if transaction_dict_source == "event":
        transaction_dict = StripeCheckoutSessionWithPIEventFactory.create()
    elif transaction_dict_source == "session":
        transaction_dict = StripeSimpleCheckoutSessionFactory.create(expanded=True)

    if not use_pi_object:
        if transaction_dict_source == "event":
            transaction_dict.data.object.payment_intent = (
                transaction_dict.data.object.payment_intent.id
            )
        else:
            transaction_dict.payment_intent = transaction_dict.payment_intent.id

    transaction_dict = transaction_dict.to_dict(for_json=True)

    refund_request = api.PaymentGateway.create_refund_request(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE, transaction_dict
    )

    assert refund_request.transaction_id
    assert refund_request.transaction_id[:3] == "pi_"


def test_get_refund_request_bad_data():
    """Test that get_refund_request raises if bad data is passed."""

    test_dict = {}

    with pytest.raises(InvalidStripeCheckoutSessionError) as exc:
        api.PaymentGateway.create_refund_request(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, test_dict
        )

    assert "supported object type" in str(exc)

    test_dict = {
        "object": "event",
    }

    with pytest.raises(InvalidStripeCheckoutSessionError) as exc:
        api.PaymentGateway.create_refund_request(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, test_dict
        )

    assert "no data" in str(exc)

    test_dict = {
        "object": "checkout.session",
        "amount_total": 1000,
        "currency": "usd",
    }

    with pytest.raises(InvalidStripeCheckoutSessionError) as exc:
        api.PaymentGateway.create_refund_request(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE, test_dict
        )


@pytest.mark.parametrize(
    "event_type",
    [constants.STRIPE_EVENT_CHECKOUT_SESSION_COMPLETED, "some.other.event"],
)
def test_filter_event(event_type, stripe_gateway):
    """Test that filter_event works as expected."""

    event = stripe_event(type=event_type)

    if event_type in constants.STRIPE_EVENTS_CHECKOUT_SESSION:
        assert stripe_gateway.filter_event(event)
    else:
        assert not stripe_gateway.filter_event(event)


@pytest.mark.parametrize(
    (
        "cs_status",
        "cs_payment_status",
        "pi_status",
        "pi_cancel_reason",
        "expected_status",
    ),
    [
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_OPEN,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            "",
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_PAID,
            "",
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PAID,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_NPR,
            "",
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PAID,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_EXPIRED,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            "",
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_CANCELLED,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_OPEN,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_PROCESSING,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_PROCESSING,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_SUCCEEDED,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PAID,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_PAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_SUCCEEDED,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PAID,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_CANCELLED,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_CANCELLED,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_REQUIRES_ACTION,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING_ACTION,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_REQUIRES_CAPTURE,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING_ACTION,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_REQUIRES_CONFIRMATION,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING_ACTION,
        ),
        (
            constants.STRIPE_CHECKOUT_SESSION_STATUS_COMPLETE,
            constants.STRIPE_PAYMENT_STATUS_UNPAID,
            constants.STRIPE_PAYMENT_INTENT_STATUS_REQUIRES_PAYMENT_METHOD,
            None,
            constants.STRIPE_OVERALL_CHECKOUT_STATUS_PENDING_ACTION,
        ),
    ],
)
def test_checkout_session_status_calculation(  # noqa: PLR0913, PLR0917
    mocker,
    stripe_gateway,
    cs_status,
    cs_payment_status,
    pi_status,
    pi_cancel_reason,
    expected_status,
):
    """Test that the checkout session status is being calculated properly."""

    if not (pi_status or pi_cancel_reason):
        checkout_session = StripeSimpleCheckoutSessionFactory(
            status=cs_status,
            payment_status=cs_payment_status,
            payment_intent=None,
        )
    else:
        checkout_session = StripeSimpleCheckoutSessionFactory(
            status=cs_status,
            payment_status=cs_payment_status,
            expanded=True,
        )
        checkout_session.payment_intent.status = pi_status
        checkout_session.payment_intent.cancellation_reason = pi_cancel_reason

    mocked_cs_v1_retrieve = mocker.patch(
        "stripe.checkout._session_service.SessionService.retrieve",
        return_value=checkout_session,
    )

    calculated_status = stripe_gateway.calculate_checkout_session_status(
        checkout_session
    )

    mocked_cs_v1_retrieve.assert_called()
    assert calculated_status.status == expected_status


@pytest.fixture
def payment_method_types_enabled(settings):
    """Enable payment method types for the Stripe gateway."""

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_ENABLE_PAYMENT_METHOD_TYPES = True


@pytest.mark.usefixtures("payment_method_types_enabled")
def test_payment_method_types_defaults(stripe_gateway):
    """Test that only default Stripe payment method types are used by default."""

    custom = StripePaymentMethodTypeFactory.create_batch(2)
    builtin = StripePaymentMethodTypeFactory.create(
        builtin=True, gateway_data={"type": "builtin", "id": "card"}
    )
    StripePaymentMethodTypeFactory.create(is_default=False)
    PaymentMethodType.objects.create(
        name="not stripe",
        gateway=constants.MITOL_PAYMENT_GATEWAY_CYBERSOURCE,
        gateway_data={"type": "custom", "id": "cpmt_cybersource"},
        is_default=True,
    )

    pmts = stripe_gateway._generate_payment_method_types(None)  # noqa: SLF001

    assert sorted(pmts["custom_payment_method_types"]) == sorted(
        method.stripe_id for method in custom
    )
    assert pmts["allowed_payment_method_types"] == [
        builtin.stripe_id,
    ]
    assert isinstance(
        json.loads(json.dumps(pmts["allowed_payment_method_types"])), list
    )
    assert isinstance(json.loads(json.dumps(pmts["custom_payment_method_types"])), list)


@pytest.mark.usefixtures("payment_method_types_enabled")
def test_payment_method_types_empty_list(stripe_gateway):
    """Test that an empty list adds no payment method types, even with defaults."""

    StripePaymentMethodTypeFactory.create()

    assert stripe_gateway._generate_payment_method_types([]) == {}  # noqa: SLF001


@pytest.mark.usefixtures("payment_method_types_enabled")
def test_payment_method_types_no_defaults(stripe_gateway):
    """Test that nothing is added if there are no default payment method types."""

    StripePaymentMethodTypeFactory.create(is_default=False)

    assert stripe_gateway._generate_payment_method_types(None) == {}  # noqa: SLF001


@pytest.mark.usefixtures("payment_method_types_enabled")
def test_payment_method_types_explicit(stripe_gateway):
    """Test an explicit list of objects and IDs, which ignores the defaults."""

    StripePaymentMethodTypeFactory.create()
    custom = StripePaymentMethodTypeFactory.create(is_default=False)

    result = stripe_gateway._generate_payment_method_types(  # noqa: SLF001
        [custom, "cpmt_explicit", "card", custom.stripe_id, "card"]
    )

    assert sorted(result["custom_payment_method_types"]) == sorted(
        [custom.stripe_id, "cpmt_explicit"]
    )
    assert result["allowed_payment_method_types"] == ["card"]


@pytest.mark.usefixtures("payment_method_types_enabled")
@pytest.mark.parametrize(
    "gateway_data",
    [
        {},
        {"type": "custom"},
        {"type": "nope", "id": "cpmt_abc"},
        {"id": "card"},
        {"type": "custom", "id": 123},
        {"type": "custom", "id": "paypal"},
        "cpmt_abc",
        ["cpmt_abc"],
    ],
)
def test_payment_method_types_bad_data(stripe_gateway, caplog, gateway_data):
    """Test that payment method types with bad gateway data are skipped."""

    good = StripePaymentMethodTypeFactory.create()
    StripePaymentMethodTypeFactory.create(gateway_data=gateway_data)

    with caplog.at_level(logging.WARNING):
        result = stripe_gateway._generate_payment_method_types(None)  # noqa: SLF001

    assert result == {
        "custom_payment_method_types": [
            good.stripe_id,
        ]
    }
    assert "invalid gateway data" in caplog.text


@pytest.mark.usefixtures("payment_method_types_enabled")
def test_payment_method_types_bad_type(stripe_gateway):
    """Test that unsupported list items raise an error."""

    with pytest.raises(TypeError):
        stripe_gateway._generate_payment_method_types([1])  # noqa: SLF001


def test_payment_method_types_disabled(stripe_gateway, settings, caplog):
    """Test that nothing is added when payment method types are disabled."""

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_ENABLE_PAYMENT_METHOD_TYPES = False
    method = StripePaymentMethodTypeFactory.create()

    assert stripe_gateway._generate_payment_method_types(None) == {}  # noqa: SLF001
    assert not caplog.text

    with caplog.at_level(logging.WARNING):
        assert stripe_gateway._generate_payment_method_types([method]) == {}  # noqa: SLF001

    assert "ignoring" in caplog.text


def test_invalid_gateway_data_raises():
    """Test that we get an error if the gateway data is invalid (i.e. not a dict)"""

    new_type = StripePaymentMethodType()

    assert new_type._gateway_data_dict == {}  # noqa: SLF001

    new_type.stripe_type = "builtin"
    # The id isn't validated for builtin against the actual types Stripe
    # allows.
    new_type.stripe_id = "fancy-card"
    new_type.save()

    new_type.gateway_data = ""

    with pytest.raises(TypeError) as exc:
        _ = new_type._gateway_data_dict  # noqa: SLF001

    assert "Invalid gateway data" in str(exc)


@pytest.mark.parametrize("configured", ["2026-08-26.dahlia", "2026-08-26"])
def test_get_preview_api_version_not_preview(settings, configured):
    """Test that a version that isn't a .preview version fails at gateway init."""

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_PREVIEW_API_VERSION = configured

    with pytest.raises(ImproperlyConfigured, match="PREVIEW_API_VERSION"):
        api.PaymentGateway.get_gateway_class(constants.MITOL_PAYMENT_GATEWAY_STRIPE)

    with pytest.raises(ImproperlyConfigured, match="PREVIEW_API_VERSION"):
        api.StripePaymentGateway._get_preview_api_version()  # noqa: SLF001


def test_get_preview_api_version_private_module_missing(
    mocker, settings, stripe_gateway
):
    """Test the fallback uses stripe.api_version if the SDK internals move."""

    settings.MITOL_PAYMENT_GATEWAY_STRIPE_PREVIEW_API_VERSION = None
    mocker.patch.dict(sys.modules, {"stripe._api_version": None})
    mocker.patch("stripe.api_version", "2026-01-28.clover")

    assert stripe_gateway._get_preview_api_version() == "2026-01-28.preview"  # noqa: SLF001


def _make_refund_request(currency="usd", amount_total=1000):
    return api.PaymentGateway.create_refund_request(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE,
        {
            "object": "checkout.session",
            "amount_total": amount_total,
            "currency": currency,
            "payment_intent": "pi_123",
        },
    )


def test_stripe_refund_reason_constant():
    """The fraud refund reason must match Stripe's spelling."""

    assert constants.STRIPE_REFUND_REASON_FRAUD == "fraudulent"


def test_get_refund_request_no_payment_intent_message():
    """A missing payment_intent should come with a useful message."""

    with pytest.raises(InvalidStripeCheckoutSessionError, match="payment_intent"):
        api.PaymentGateway.create_refund_request(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE,
            {"object": "checkout.session", "amount_total": 1000, "currency": "usd"},
        )


def test_get_refund_request_partial_amount():
    """Processor-specific options pass through create_refund_request."""

    request = api.PaymentGateway.create_refund_request(
        constants.MITOL_PAYMENT_GATEWAY_STRIPE,
        {
            "object": "checkout.session",
            "amount_total": 1000,
            "currency": "usd",
            "payment_intent": "pi_123",
        },
        amount=Decimal("2.50"),
    )

    assert request.refund_amount == Decimal("2.50")


@pytest.mark.parametrize(
    ("currency", "amount_total", "major"),
    [
        ("usd", 1050, Decimal("10.50")),
        ("jpy", 1050, Decimal("1050")),
        ("kwd", 10500, Decimal("10.500")),
        ("ugx", 1050, Decimal("10.50")),
    ],
)
def test_perform_refund_currency_units(
    mocker, stripe_gateway, currency, amount_total, major
):
    """Refund amounts are converted using the currency's decimal places."""

    create = mocker.patch("stripe._refund_service.RefundService.create")
    create.return_value = stripe.Refund.construct_from(
        {"id": "re_1", "object": "refund", "status": "succeeded"}, "key"
    )

    request = _make_refund_request(currency, amount_total)
    assert request.refund_amount == major
    stripe_gateway.perform_refund(request)

    params = create.call_args.args[0]
    # The amount sent to Stripe is the same minor-unit amount the session had.
    assert params["amount"] == amount_total


@pytest.mark.parametrize("amount", [Decimal("0"), Decimal("-1")])
def test_get_refund_request_rejects_non_positive_amount(amount):
    """An explicit zero or negative amount is rejected, not treated as a full refund."""

    with pytest.raises(ValueError, match="positive"):
        api.PaymentGateway.create_refund_request(
            constants.MITOL_PAYMENT_GATEWAY_STRIPE,
            {
                "object": "checkout.session",
                "amount_total": 1000,
                "currency": "usd",
                "payment_intent": "pi_123",
            },
            amount=amount,
        )


@pytest.mark.parametrize("amount_total", [0, -100])
def test_get_refund_request_rejects_non_positive_total(amount_total):
    """A session with a zero or negative total can't be turned into a refund."""

    with pytest.raises(ValueError, match="positive"):
        _make_refund_request("usd", amount_total)


def test_perform_refund_rejects_over_precise_amount(mocker, stripe_gateway):
    """Amounts finer than the currency allows raise rather than round."""

    create = mocker.patch("stripe._refund_service.RefundService.create")
    request = _make_refund_request()
    request.refund_amount = Decimal("10.555")

    with pytest.raises(ValueError, match="precision"):
        stripe_gateway.perform_refund(request)
    create.assert_not_called()


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("succeeded", "ACCEPT"),
        ("pending", "PENDING"),
        ("requires_action", "PENDING"),
        ("failed", "ERROR"),
        ("canceled", "CANCEL"),
    ],
)
def test_perform_refund_response(mocker, stripe_gateway, status, state):
    """perform_refund returns a ProcessorResponse and uses an idempotency key."""

    create = mocker.patch("stripe._refund_service.RefundService.create")
    create.return_value = stripe.Refund.construct_from(
        {"id": "re_1", "object": "refund", "status": status}, "key"
    )

    request = _make_refund_request()
    response = stripe_gateway.perform_refund(request)

    assert response.state == state
    assert response.transaction_id == "re_1"
    assert response.response_code == status
    assert response.response_data["id"] == "re_1"

    first_key = create.call_args.kwargs["options"]["idempotency_key"]
    assert first_key

    stripe_gateway.perform_refund(request)
    assert create.call_args.kwargs["options"]["idempotency_key"] == first_key

    stripe_gateway.perform_refund(request, idempotency_key="custom")
    assert create.call_args.kwargs["options"]["idempotency_key"] == "custom"
