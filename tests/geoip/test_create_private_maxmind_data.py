"""Tests for the create_private_maxmind_data command."""

import pytest
from django.core.management import CommandError, call_command
from mitol.geoip.factories import GeonameFactory
from mitol.geoip.models import Geoname, NetBlock

pytestmark = pytest.mark.django_db


def test_create_without_geoname():
    """Creating blocks for a country that isn't imported should say so"""
    with pytest.raises(CommandError, match="Could not find a Geoname record for US"):
        call_command("create_private_maxmind_data", "US")

    assert not NetBlock.objects.exists()


def test_remove_without_geoname():
    """Removing the blocks should not need the country to be imported"""
    GeonameFactory.create(country_iso_code="US")
    call_command("create_private_maxmind_data", "US")
    Geoname.objects.all().delete()

    call_command("create_private_maxmind_data", "US", "--remove")

    assert not NetBlock.objects.exists()
