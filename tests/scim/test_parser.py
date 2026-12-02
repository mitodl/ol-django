import pytest
from faker import Faker
from mitol.scim.parser import Filters

faker = Faker()


def test_scim_filter_parser():
    """Runer the parser tests"""
    success, _results = Filters.run_tests(
        """\
        userName eq "bjensen"

        name.familyName co "O'Malley"

        userName sw "J"

        urn:ietf:params:scim:schemas:core:2.0:User:userName sw "J"

        title pr

        meta.lastModified gt "2011-05-13T04:42:34Z"

        meta.lastModified ge "2011-05-13T04:42:34Z"

        meta.lastModified lt "2011-05-13T04:42:34Z"

        meta.lastModified le "2011-05-13T04:42:34Z"

        title pr and userType eq "Employee"

        title pr or userType eq "Intern"

        schemas eq "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"

        userType eq "Employee" and (emails co "example.com" or emails.value co "example.org")

        userType ne "Employee" and not (emails co "example.com" or emails.value co "example.org")

        userType eq "Employee" and (emails.type eq "work")

        userType eq "Employee" and emails[type eq "work" and value co "@example.com"]

        emails[type eq "work" and value co "@example.com"] or ims[type eq "xmpp" and value co "@foo.com"]
        """  # noqa: E501
    )

    # run_tests will output error messages
    assert success


@pytest.mark.parametrize("count", [10, 100, 1000, 5000])
def test_large_filter(count):
    """Test that the parser can handle large filters"""

    filter_str = " OR ".join(
        [f'email.value eq "{faker.email()}"' for _ in range(count)]
    )

    success, _ = Filters.run_tests(filter_str)

    # run_tests will output error messages
    assert success


@pytest.mark.parametrize(
    ("filter_value", "expected"),
    [
        (r'"\"x\"@example.com"', '"x"@example.com'),
        (r'"back\\slash"', "back\\slash"),
        ('"caf\\u00e9"', "café"),
        ('"café"', "café"),
        ('"O\'Malley"', "O'Malley"),
    ],
)
def test_string_value_is_json_decoded(filter_value, expected):
    """A compValue string is a JSON string, so its escapes are decoded"""
    parsed = Filters.parse_string(f"userName eq {filter_value}", parse_all=True)

    assert parsed[0].value == expected


@pytest.mark.parametrize(
    "filter_value", [r'"\x41"', '"a""b"', '"a\\u0000b"', '"\\ud800"']
)
def test_string_value_rejects_non_json_escapes(filter_value):
    """A non-JSON escape, NUL, or lone surrogate is a ValueError (a 400 in the view)"""
    with pytest.raises(ValueError, match="filter string"):
        Filters.parse_string(f"userName eq {filter_value}", parse_all=True)


def test_string_value_rejects_raw_tab():
    """
    A raw tab is an unescaped control character, which a JSON string forbids.

    pyparsing would otherwise expand it to spaces and search for a different
    value than the one sent.
    """
    with pytest.raises(ValueError, match="Invalid control character"):
        Filters.parse_string('userName eq "a\tb"', parse_all=True)


def test_tab_between_tokens_is_whitespace():
    """Keeping tabs for quoted values doesn't stop a tab separating tokens"""
    parsed = Filters.parse_string(
        'userName\teq\t"x"\tand\tactive eq true', parse_all=True
    )

    assert [parsed[0].value, parsed[2].value] == ["x", True]


def test_string_value_keeps_escaped_tab():
    """An escaped tab is decoded to a tab"""
    parsed = Filters.parse_string('userName eq "a\\tb"', parse_all=True)

    assert parsed[0].value == "a\tb"
