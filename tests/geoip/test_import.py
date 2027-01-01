"""Tests for importing the MaxMind netblock files."""

import pytest
from mitol.geoip.api import (
    MAXMIND_CSV_COUNTRY_BLOCKS_IPV4_LITE,
    MAXMIND_CSV_COUNTRY_BLOCKS_IPV6_LITE,
    import_maxmind_database,
    ip_to_country_code,
)
from mitol.geoip.factories import GeonameFactory
from mitol.geoip.models import NetBlock

pytestmark = pytest.mark.django_db

IPV4 = MAXMIND_CSV_COUNTRY_BLOCKS_IPV4_LITE
IPV6 = MAXMIND_CSV_COUNTRY_BLOCKS_IPV6_LITE

# Ranges reserved for documentation (RFC 5737 and RFC 3849)
NETWORKS = {IPV4: "192.0.2.0/24", IPV6: "2001:db8::/32"}
ADDRESSES = {IPV4: "192.0.2.10", IPV6: "2001:db8::10"}
GEONAME_IDS = {IPV4: 1001, IPV6: 1002}
COUNTRY_CODES = {IPV4: "US", IPV6: "PK"}


@pytest.fixture
def import_blocks(tmp_path):
    """Return a function that imports a one-row netblock file"""

    def _import_blocks(import_type, network=None):
        csv_path = tmp_path / f"{import_type}.csv"
        csv_path.write_text(
            "network,geoname_id\n"
            f"{network or NETWORKS[import_type]},{GEONAME_IDS[import_type]}\n"
        )
        import_maxmind_database(import_type, str(csv_path))

    return _import_blocks


def stored_networks():
    """Return every stored network, sorted, so duplicates are visible"""
    return sorted(NetBlock.objects.values_list("network", flat=True))


@pytest.mark.parametrize(("existing", "imported"), [(IPV4, IPV6), (IPV6, IPV4)])
def test_import_keeps_other_family(import_blocks, existing, imported):
    """Importing one address family should keep the other family's netblocks"""
    import_blocks(existing)
    import_blocks(imported)

    assert stored_networks() == sorted(NETWORKS.values())


@pytest.mark.parametrize(
    ("import_type", "new_network"),
    [(IPV4, "198.51.100.0/24"), (IPV6, "2001:db8:1::/48")],
)
def test_reimport_replaces_same_family(import_blocks, import_type, new_network):
    """Importing a family again should replace its netblocks"""
    import_blocks(import_type)
    import_blocks(import_type, new_network)

    assert stored_networks() == [new_network]


@pytest.mark.parametrize("passes", [1, 2])
@pytest.mark.parametrize("order", [(IPV4, IPV6), (IPV6, IPV4)])
def test_lookup_after_importing_both_families(import_blocks, order, passes):
    """Lookups should work for both families, whichever file is imported first"""
    for import_type in order:
        GeonameFactory.create(
            geoname_id=GEONAME_IDS[import_type],
            locale_code="en",
            country_iso_code=COUNTRY_CODES[import_type],
        )

    # A second pass is a routine data refresh
    for import_type in order * passes:
        import_blocks(import_type)

    assert {
        import_type: ip_to_country_code(address)
        for import_type, address in ADDRESSES.items()
    } == COUNTRY_CODES
