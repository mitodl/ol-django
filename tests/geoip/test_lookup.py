"""Tests for lookups where IPv4 and IPv6 ranges overlap as integers."""

import pytest
from mitol.geoip.api import ip_to_country_code
from mitol.geoip.factories import (
    GeonameFactory,
    NetBlockIPv4Factory,
    NetBlockIPv6Factory,
)

pytestmark = pytest.mark.django_db

IPV4_ADDRESS = "192.0.2.10"
# The IPv6 address with the same integer value as IPV4_ADDRESS
LOW_IPV6_ADDRESS = "::c000:20a"


@pytest.fixture
def ipv4_block():
    """Create a US IPv4 netblock that contains IPV4_ADDRESS"""
    geoname = GeonameFactory.create(country_iso_code="US")
    return NetBlockIPv4Factory.create(
        network="192.0.2.0/24", geoname_id=geoname.geoname_id
    )


@pytest.fixture
def low_ipv6_block():
    """Create a PK IPv6 netblock whose integers cover the whole IPv4 range"""
    geoname = GeonameFactory.create(country_iso_code="PK")
    return NetBlockIPv6Factory.create(network="::/96", geoname_id=geoname.geoname_id)


@pytest.mark.usefixtures("low_ipv6_block")
def test_ipv4_address_ignores_ipv6_block():
    """An IPv4 address should not match an IPv6 netblock"""
    assert ip_to_country_code(IPV4_ADDRESS) is None


@pytest.mark.usefixtures("ipv4_block")
def test_ipv6_address_ignores_ipv4_block():
    """An IPv6 address should not match an IPv4 netblock"""
    assert ip_to_country_code(LOW_IPV6_ADDRESS) is None


@pytest.mark.usefixtures("ipv4_block", "low_ipv6_block")
@pytest.mark.parametrize(
    ("address", "country_code"), [(IPV4_ADDRESS, "US"), (LOW_IPV6_ADDRESS, "PK")]
)
def test_overlapping_blocks_match_own_family(address, country_code):
    """Each address should match only the netblock of its own family"""
    assert ip_to_country_code(address) == country_code
