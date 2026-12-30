"""Tests for the geoip factories."""

import ipaddress
from itertools import combinations

import pytest
from mitol.geoip.factories import (
    GeonameFactory,
    NetBlockIPv4Factory,
    NetBlockIPv6Factory,
)


@pytest.mark.parametrize(
    "field", ["continent_name", "country_iso_code", "country_name"]
)
def test_geoname_values_vary(field):
    """Each geoname should get its own values, not ones shared by the class"""
    geonames = GeonameFactory.build_batch(20)

    assert len({getattr(geoname, field) for geoname in geonames}) > 1


@pytest.mark.parametrize("factory", [NetBlockIPv4Factory, NetBlockIPv6Factory])
def test_netblocks_do_not_overlap(factory):
    """No address should be in more than one generated netblock"""
    netblocks = factory.build_batch(20, geoname_id=1)
    networks = [ipaddress.ip_network(netblock.network) for netblock in netblocks]

    assert not any(a.overlaps(b) for a, b in combinations(networks, 2))
