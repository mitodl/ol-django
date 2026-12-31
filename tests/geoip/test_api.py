"""
Tests for the MaxMind IP lookup stuff.
"""

import pytest
from mitol.geoip.api import ip_to_country_code
from mitol.geoip.factories import (
    GeonameFactory,
    NetBlockIPv4Factory,
    NetBlockIPv6Factory,
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("factory", "network", "address", "in_block"),
    [
        (NetBlockIPv4Factory, "192.0.2.0/24", "192.0.2.10", True),
        (NetBlockIPv4Factory, "192.0.2.0/24", "192.0.2.0", True),
        (NetBlockIPv4Factory, "192.0.2.0/24", "192.0.2.255", True),
        (NetBlockIPv4Factory, "192.0.2.0/24", "198.51.100.10", False),
        (NetBlockIPv4Factory, "192.0.2.0/24", "192.0.1.10", False),
        (NetBlockIPv6Factory, "2001:db8:1::/48", "2001:db8:1::10", True),
        (NetBlockIPv6Factory, "2001:db8:1::/48", "2001:db8:1::", True),
        (
            NetBlockIPv6Factory,
            "2001:db8:1::/48",
            "2001:db8:1:ffff:ffff:ffff:ffff:ffff",
            True,
        ),
        (NetBlockIPv6Factory, "2001:db8:1::/48", "2001:db8:2::10", False),
        (NetBlockIPv6Factory, "2001:db8:1::/48", "2001:db8::10", False),
    ],
)
def test_ip_lookup(factory, network, address, in_block):
    """
    Test to see if a given IP address can be looked up. If the IP is in a
    netblock we've seen, then you should get a country code back. If not, you
    should get None.
    """
    geoname = GeonameFactory.create()
    factory.create(network=network, geoname_id=geoname.geoname_id)

    expected = geoname.country_iso_code if in_block else None
    assert ip_to_country_code(address) == expected
