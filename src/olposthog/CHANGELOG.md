
<a id='changelog-2026.12.30'></a>
## [2026.12.30] - 2026-12-30

### Changed

- Raised the minimum supported Django to 5.2. Django 4.2 reached end of life on
  2026-04-07, and 5.0 and 5.1 before it (2025-04-02 and 2025-12-03), leaving
  5.2 as the only supported LTS, so the 4.2, 5.0 and 5.1 CI legs are gone.

### Fixed

- `is_enabled` calls PostHog's `get_feature_flag_result` instead of
  `get_feature_flag`, which emits a `DeprecationWarning` since posthog 7.14.0.

### Security

- Require `sqlparse>=0.6.1`. Django depends on sqlparse with a lower floor, and
  earlier releases are affected by GHSA-xmww-55xg-h3vc (CVE-2026-112307) and
  GHSA-3r5h-5jcg-gmgg.

<a id='changelog-2026.10.30'></a>
## [2026.10.30] - 2026-10-30

### Removed

- Removed support for Python 3.10

- Removed the `default_app_config` module attribute. Django deprecated it in 3.2 and dropped support in 4.1, so it has been dead for every version this package now supports.

### Added

- Added  support for django version to 5.2
- Add tox and expand gh action test matrix

### Changed

- Removed `pkg_resources.declare_namespace()` from the `mitol` namespace package declaration in favour of implicit namespace packages (PEP 420), eliminating the runtime dependency on `setuptools`/`pkg_resources`.

- Raised the minimum supported Django to 4.2. The previous `django>=3.0` had not been true for some time: CI's lowest matrix leg is already 4.2, and the last 3.x release (3.2 LTS) reached end-of-life in April 2024.

- Declare `certifi>=2026.10.19` as a direct dependency. certifi below that
  release still trusts the eMudhra root CAs whose intermediate private keys
  are publicly recoverable ([GHSA-6q48-6c7w-9gw2][advisory]). certifi arrives
  here transitively, and a transitive dependency carries no floor of its own,
  so without this declaration a consumer of this package can resolve a
  vulnerable certifi.

[advisory]: https://github.com/advisories/GHSA-6q48-6c7w-9gw2

<a id='changelog-2026.3.6'></a>
## [2026.3.6] - 2026-03-06

### Added

- Added posthog application.

- Added a time-based circuit breaker to PostHog feature flag evaluation. If PostHog calls are slow or failing, the circuit opens and subsequent calls return default values immediately, preventing PostHog outages from degrading service for users. The trip threshold and cooldown are configurable.
- Added support for local evaluation of PostHog feature flags via `POSTHOG_PERSONAL_API_KEY`. When set, flag definitions are retrieved locally and evaluated without hitting PostHog, reducing latency and outage impact.

### Changed

- Version date from using 04 to 4.

<a id='changelog-2025.8.1'></a>
## [2025.8.1] - 2025-08-01

### Added

- Added posthog application.

### Changed

- Version date from using 04 to 4.

- Updated PostHog dependency to >=6.3.1,<7.

### Fixed

- Renamed `api_key` to `project_api_key` named keyword argument when creating PostHog client after posthog update.

<a id='changelog-2025.3.17'></a>
## [2025.3.17] - 2025-03-17

- Support for Python 3.13

### Added

- Added posthog application.

### Changed

- Version date from using 04 to 4.

- Update paths in pyproject.toml to ensure versioning continues to work.

### added

### removed

- support for python 3.8 and 3.9.
