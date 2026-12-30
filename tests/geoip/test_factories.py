"""Tests for the geoip factories."""

import ipaddress
from itertools import combinations

import pytest
from django.core.management import call_command
from mitol.geoip.api import ip_to_country_code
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


@pytest.mark.django_db
def test_ipv4_netblock_does_not_overlap_private_blocks():
    """A generated netblock should work alongside create_private_maxmind_data"""
    private = GeonameFactory.create(country_iso_code="US")
    call_command("create_private_maxmind_data", private.country_iso_code)
    geoname = GeonameFactory.create(country_iso_code="PK")
    netblock = NetBlockIPv4Factory.create(geoname_id=geoname.geoname_id)

    assert ip_to_country_code(str(netblock.ip_start)) == "PK"
