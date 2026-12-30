"""
Factories for MaxMind data
"""

import ipaddress

import faker
from factory import LazyAttribute, LazyFunction, Sequence, fuzzy
from factory.django import DjangoModelFactory
from mitol.geoip import models

fake = faker.Faker()


class GeonameFactory(DjangoModelFactory):
    """Factory for Geoname"""

    geoname_id = fuzzy.FuzzyInteger(0, 2147483647)
    locale_code = "en"
    continent_code = fuzzy.FuzzyText(length=2)
    continent_name = LazyFunction(fake.last_name)
    country_iso_code = LazyFunction(fake.country_code)
    country_name = LazyFunction(fake.country)

    class Meta:
        model = models.Geoname


class NetBlockIPv4Factory(DjangoModelFactory):
    """Factory for NetBlock (IPv4 version)"""

    is_ipv6 = False

    # Not 10.0.0.0/8, which create_private_maxmind_data adds as a netblock
    network = Sequence(lambda n: f"11.{n // 256}.{n % 256}.0/24")

    geoname_id = LazyFunction(lambda: GeonameFactory.create().geoname_id)

    decimal_ip_start = LazyAttribute(
        lambda obj: int(ipaddress.IPv4Network(obj.network)[0])
    )
    decimal_ip_end = LazyAttribute(
        lambda obj: int(ipaddress.IPv4Network(obj.network)[-1])
    )
    ip_start = LazyAttribute(lambda obj: ipaddress.IPv4Network(obj.network)[0])
    ip_end = LazyAttribute(lambda obj: ipaddress.IPv4Network(obj.network)[-1])

    class Meta:
        model = models.NetBlock


class NetBlockIPv6Factory(DjangoModelFactory):
    """Factory for NetBlock (IPv6 version)"""

    is_ipv6 = True

    network = Sequence(lambda n: f"2001:db8:{n:x}::/48")

    geoname_id = LazyFunction(lambda: GeonameFactory.create().geoname_id)

    decimal_ip_start = LazyAttribute(
        lambda obj: int(ipaddress.IPv6Network(obj.network)[0])
    )
    decimal_ip_end = LazyAttribute(
        lambda obj: int(ipaddress.IPv6Network(obj.network)[-1])
    )
    ip_start = LazyAttribute(lambda obj: ipaddress.IPv6Network(obj.network)[0])
    ip_end = LazyAttribute(lambda obj: ipaddress.IPv6Network(obj.network)[-1])

    class Meta:
        model = models.NetBlock
