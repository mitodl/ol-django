"""Utilities for the Payment Gateway"""

from decimal import Decimal


# To delete None values in Input Request Json body
def clean_request_data(request_data):
    # Cybersource would not accept None values in payload that get generated through CyberSource's Data models  # noqa: E501
    # This functions cleans the request of any None values

    if isinstance(request_data, dict):
        return {key: value for key, value in request_data.items() if value is not None}
    return request_data


def strip_nones(datasource):
    """Strips None values from the supplied iterable. Does not recurse."""  # noqa: D401

    retval = {}

    for key in datasource:
        if datasource[key] is not None:
            retval[key] = datasource[key]

    return retval


def quantize_decimal(value, precision=2):
    """Quantize a decimal value to the specified precision"""
    return Decimal(value).quantize(Decimal("0.{}".format("0" * precision)))


# Currencies whose smallest unit isn't 1/100 of the major unit.
# See https://docs.stripe.com/currencies#zero-decimal
ZERO_DECIMAL_CURRENCIES = frozenset(
    {
        "bif",
        "clp",
        "djf",
        "gnf",
        "jpy",
        "kmf",
        "krw",
        "mga",
        "pyg",
        "rwf",
        "vnd",
        "vuv",
        "xaf",
        "xof",
        "xpf",
    }
)
# See https://docs.stripe.com/currencies#three-decimal
THREE_DECIMAL_CURRENCIES = frozenset({"bhd", "iqd", "jod", "kwd", "lyd", "omr", "tnd"})


def currency_exponent(currency: str | None) -> int:
    """Return the number of decimal places the currency uses (default is 2)."""
    currency = (currency or "").lower()
    if currency in ZERO_DECIMAL_CURRENCIES:
        return 0
    if currency in THREE_DECIMAL_CURRENCIES:
        return 3
    return 2


def to_minor_units(amount, currency: str | None) -> int:
    """Convert a major-unit amount (e.g. dollars) to the currency's smallest unit."""
    exponent = currency_exponent(currency)
    minor = Decimal(str(amount)) * (Decimal(10) ** exponent)
    if minor != minor.to_integral_value():
        msg = f"Amount {amount} has more precision than {currency} supports."
        raise ValueError(msg)
    return int(minor)


def from_minor_units(amount, currency: str | None) -> Decimal:
    """Convert a smallest-unit amount (e.g. cents) to the major unit."""
    return Decimal(str(amount)) / (Decimal(10) ** currency_exponent(currency))
