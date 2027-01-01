# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project uses date-based versioning.

<!-- scriv-insert-here -->

<a id='changelog-2027.1.1'></a>
## [2027.1.1] - 2027-01-01

### Fixed

- Password reset no longer raises `AttributeError` for two settings this package
  didn't define. `MITOL_AUTHENTICATION_REPLY_TO_ADDRESS`, which nothing read, is
  renamed to `MITOL_AUTHENTICATION_REPLY_TO_EMAIL`, the name the password reset
  email uses. `NOTIFICATION_EMAIL_BACKEND` is now optional and falls back to
  `EMAIL_BACKEND`.
- Password reset no longer returns a 500 when the mail server can't be reached.
  That happened only for emails with an account, which revealed who has one. The
  error is now logged and the response is the same 204 as for an unknown email.

<a id='changelog-2026.12.30'></a>
## [2026.12.30] - 2026-12-30

### Changed

- Raised the minimum supported Django to 5.2. Django 4.2 reached end of life on
  2026-04-07, and 5.0 and 5.1 before it (2025-04-02 and 2025-12-03), leaving
  5.2 as the only supported LTS, so the 4.2, 5.0 and 5.1 CI legs are gone.

- `social-auth-app-django` 7.2.0 and `social-auth-core` 6.2.0 are major upgrades
  for consumers (see the [social-app-django] and [social-core] changelogs):
  - `social:begin` now only accepts POST, so login links that use GET must
    become forms. Email and username login forms that submit to
    `social:complete` must also use POST, with a CSRF token.
  - Most exceptions are gone from `social_core.exceptions`, including
    `MissingBackend`, `AuthAlreadyAssociated` and `AuthForbidden`.
  - Code that creates `UserSocialAuth` rows directly must set `id_key` (`"email"`
    for the email backend), or those users can't log in.
  - Migration 0020 sets `id_key` on existing rows only for a fixed list of
    providers. Apps with other provider names must set `SOCIAL_AUTH_OLD_ID_KEYS`
    before migrating, or some of those users may not be able to log in.
  - Apps with `social_django` installed must run its new migrations (0018 to
    0022). Apps on `social-auth-app-django` 5.4.3 or older also pick up 0017,
    which requires a non-empty `uid`. Upgrade web and workers together: the new
    code can't read or create social-auth rows before migration 0018, and the
    old code can't create them after it.

[social-app-django]: https://github.com/python-social-auth/social-app-django/blob/master/CHANGELOG.md
[social-core]: https://github.com/python-social-auth/social-core/blob/master/CHANGELOG.md

### Security

- Require `djangorestframework>=3.18.3`. Earlier releases are affected by
  GHSA-3547-9m27-7rxg, GHSA-33wh-fxxf-88vv and GHSA-xw6w-gcfp-cf8m, and 3.18.2
  has a regression in `order_by_precedence`.
  This moves consumers below DRF 3.18 past a breaking change in 3.18.0: list
  serializer (`many=True`) errors are now a dict keyed by index instead of a
  list. Setting `LIST_SERIALIZER_ERRORS_AS_DICT` to `False` in
  `REST_FRAMEWORK` keeps the old format until DRF 3.20.

- Require `sqlparse>=0.6.1`. Django depends on sqlparse with a lower floor, and
  earlier releases are affected by GHSA-xmww-55xg-h3vc (CVE-2026-112307) and
  GHSA-3r5h-5jcg-gmgg.

- Require `social-auth-app-django>=7.2.0`, which brings in
  `social-auth-core>=6.2.0`, and update `djoser` to 2.3.5, the first release
  that allows them. Earlier `social-auth-core` releases are affected by
  GHSA-h2r5-x5m7-3935 (CVE-2026-115910), GHSA-vq6g-g6c7-5f2j (CVE-2026-57175)
  and others.

<a id='changelog-2026.10.30'></a>
## [2026.10.30] - 2026-10-30

### Removed

- Removed Touchstone/SAML authentication support and the `[touchstone]` optional extra.

### Changed

- Raised the minimum supported Django to 4.2. The previous `django>=3.0` had not been true for some time: CI's lowest matrix leg is already 4.2, and the last 3.x release (3.2 LTS) reached end-of-life in April 2024.

- Declare `certifi>=2026.10.19` as a direct dependency. certifi below that
  release still trusts the eMudhra root CAs whose intermediate private keys
  are publicly recoverable ([GHSA-6q48-6c7w-9gw2][advisory]). certifi arrives
  here transitively, and a transitive dependency carries no floor of its own,
  so without this declaration a consumer of this package can resolve a
  vulnerable certifi.

[advisory]: https://github.com/advisories/GHSA-6q48-6c7w-9gw2

<a id='changelog-2026.4.29'></a>
## [2026.4.29] - 2026-04-29

- Moved xmlsec dependency pin from root project into authentication

### Removed

- Removed support for Python 3.10

### Added

- Added  support for django version to 5.2
- Add tox and expand gh action test matrix

### Changed

- Removed `pkg_resources.declare_namespace()` from the `mitol` namespace package declaration in favour of implicit namespace packages (PEP 420), eliminating the runtime dependency on `setuptools`/`pkg_resources`.

<a id='changelog-2025.3.17'></a>
## [2025.3.17] - 2025-03-17

- Support for SAML/Touchstone authentication and views.
- Support for Python 3.13

### added

### removed

- support for python 3.8 and 3.9.

<a id='changelog-2025.2.12'></a>
## [2025.2.12] - 2025-02-13

### Security

- Bump djoser to 2.3.1

<a id='changelog-2024.10.24.6'></a>
## [2024.10.24.6] - 2024-10-24

### Changed

- Updated changelog management and versioning scheme.

- Updated requirements and lockfiles to support Django 4.
- Removed support for Django 2.2.

- Added posthog application.

- Update paths in pyproject.toml to ensure versioning continues to work.

<a id='changelog-2024.10.24.5'></a>
## [2024.10.24.5] - 2024-10-24

### Changed

- Updated changelog management and versioning scheme.

- Updated requirements and lockfiles to support Django 4.
- Removed support for Django 2.2.

- Added posthog application.

- Update paths in pyproject.toml to ensure versioning continues to work.

<a id='changelog-2024.10.24.4'></a>
## [2024.10.24.4] - 2024-10-24

### Changed

- Updated changelog management and versioning scheme.

- Updated requirements and lockfiles to support Django 4.
- Removed support for Django 2.2.

- Added posthog application.

- Update paths in pyproject.toml to ensure versioning continues to work.

<a id='changelog-2024.10.24.2'></a>
## [2024.10.24.2] - 2024-10-24

### Changed

- Updated changelog management and versioning scheme.

- Updated requirements and lockfiles to support Django 4.
- Removed support for Django 2.2.

- Added posthog application.

- Update paths in pyproject.toml to ensure versioning continues to work.

<a id='changelog-2023.12.19'></a>
## [2023.12.19] - 2023-12-19

### Changed

- Updated changelog management and versioning scheme.

- Updated requirements and lockfiles to support Django 4.
- Removed support for Django 2.2.

## [1.6.0] - 2023-01-17

## [1.5.1] - 2022-10-31

## [1.5.0] - 2022-06-24

## [1.4.1] - 2022-05-16

## [1.4.0] - 2022-05-12

### Changed
- Bump `mitol-django-common` to `2.2.0`.

## [1.3.1] - 2021-11-16

## [1.3.0] - 2021-10-28

### Added
- Added custom `djoser` views and emails for password and email resets

## [1.2.0] - 2021-07-01

### Changed

- Support newer versions of `factory_boy`

### Added
- Support for Python 3.9

### Changed

- Allowed for a wider range of dependency versions

### Removed
- Support for Python 3.6

## [1.1.0] - 2021-04-07

### Changed
- Added usage of `SOCIAL_AUTH_SAML_IDP_ATTRIBUTE_NAME` to `SOCIAL_AUTH_SAML_ENABLED_IDPS`

## [1.0.0] - 2021-03-31

### Changed
- Bumped `mitol-django-mail` to `^1.0.0`

## [0.7.0] - 2021-03-30

### Changed
- Bumped `mitol-django-common` requirement to `~0.7.0`

## [0.6.0] - 2021-03-29

### Added
- Support django 3.x

## [0.5.0] - 2021-03-29
### Fixed
- App configuration import error fixed

## [0.4.0] - 2021-03-29
### Fixed
- Fix app configuration w/ namespace packages

## [0.3.0] - 2021-03-29

### Fixed
- Don't install test/dev dependencies

## [0.2.0] - 2021-03-29

### Added
- Barebones implementation of authentication app
- SAML metadata endpoint and boilerplate configuration
