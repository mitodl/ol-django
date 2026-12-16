# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project uses date-based versioning.

<!-- scriv-insert-here -->

<a id='changelog-2026.12.16'></a>
## [2026.12.16] - 2026-12-16

### Removed

- `ApisixUserMiddleware` no longer copies `?next=` into an unsigned `next` cookie on every response.

### Added

- `ApiGatewayLoginView` (`applogin/`, URL name `apigateway-login`): sends the user on to a validated `next` after the gateway login, routes an anonymous request through `LOGIN_URL`, and has hooks for first-login onboarding (`is_first_login`, `handle_first_login`, `get_onboarding_url`, `should_skip_onboarding`, `get_onboarding_redirect_url`, `get_first_login_redirect_url`).
- `is_safe_redirect_url` helper. Relative URLs and the request's own host are always allowed; on HTTPS only HTTPS URLs are.
- Settings `MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST`, `MITOL_APIGATEWAY_NEW_USER_LOGIN_URL`, `MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME` and `MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE`.

### Changed

- With no gateway header, or one with no usable ID, the middleware ignores a `REMOTE_USER` that the app server set in `request.META`. Only the gateway's userinfo header can log a user in.
- A userinfo header that decodes but has no ID field logs a warning naming the field, so a misconfigured `MITOL_APIGATEWAY_USERINFO_ID_FIELD` shows up in the logs instead of the header being dropped silently.

- `ApiGatewayLogoutView` carries `next` across the gateway and Keycloak logout hop in a signed, HttpOnly, SameSite=Lax cookie (Secure on HTTPS, 60 seconds), validated when written and when read, and deleted when used. A `next` longer than 2048 characters once encoded falls back to the default destination.
- `MITOL_APIGATEWAY_LOGOUT_URL` defaults to `/logout/oidc` instead of `/logout`.
- The logout view's URL name is `apigateway-logout` instead of `logout`.
- `mitol.apigateway.views.get_redirect_url` takes keyword-only `param_names`, `cookie_values` and a required `default`, and no longer reads the unsigned `next` cookie. It validates every candidate and returns the first safe one, always allows the request's own host, and on HTTPS only allows HTTPS URLs.
- The README-routing examples use `logout_path: "/logout/oidc"` and point `post_logout_redirect_uri` at the app's logout view.

### Fixed

- A userinfo header that carries no usable ID (it doesn't decode, isn't a JSON object, or has no ID field) is handled like a missing header, so `PersistentApisixUserMiddleware` keeps the session instead of logging it out.
- When the header names the session user but `authenticate()` no longer returns that user (e.g. `configure_user` raised, which `ApisixRemoteUserBackend` turns into `None`), the middleware acts on that result directly. It used to fall through to `RemoteUserMiddleware`, which authenticated a second time, running `configure_user` twice and sending `user_login_failed` twice. As `RemoteUserMiddleware` does, it logs the session out only if a `RemoteUserBackend` logged it in (a `ModelBackend` session stays logged in), then logs in the user `authenticate()` returned, if it returned a different one. This also applies when `USERNAME_FIELD` is the lookup field, where the old fall-through kept the session.
- For a request with an authenticated user, the middleware leaves the same-user check to the backend's `authenticate()`, which resolves the header on its own `lookup_field` and `clean_username()` and compares the values as strings, and keeps the session when it returns the session user. A non-string lookup field (e.g. a `UUIDField`) or a backend subclass that overrides either one no longer logs the user out and back in on every request.
- A header for someone other than a user attached to the request without a login session (e.g. by other middleware) switches to the header user. It used to raise `KeyError` from `RemoteUserMiddleware.clean_username()`.

- A userinfo update that violates a constraint (e.g. a username or email the identity provider moved to this user before the other user's row was updated) no longer fails the login. The changed columns are applied and saved one at a time, each in a savepoint, so only the failing column keeps its stored value and the user's other changes still save. On that path the user model's `pre_save` and `post_save` receivers fire once per column rather than once per update. An error log names the columns, the constraint and the user's pk. A deactivation that fails this way fails the login instead of leaving the user active. Before, `authenticate()` caught the `IntegrityError` and returned `None`, so with the default lookup field a user already found by `sub` was anonymous on every request until the conflict was fixed by hand.

<a id='changelog-2026.12.10'></a>
## [2026.12.10] - 2026-12-10

### Added

- The README now says which gateway headers an app may trust: `X-Userinfo` (base64 JSON, keyed by `sub`, with `organization` as the B2B claim), `X-ID-Token` only when the app's ol-infrastructure stack opts in, and `X-Access-Token` only on `openid-connect` routes that opt in and remove the client's `X_Access_Token`, since neither spelling is stripped elsewhere.

- `ApisixRemoteUserBackend` sends a `mitol.apigateway.signals.user_synced` signal (`request`, `user`, `decoded_headers`, `created`) once the transaction it authenticated the user in has committed. The sender is always `ApisixRemoteUserBackend`, including under a subclass backend and for Channels connections. Apps can run their own side effects (analytics capture, profile setup, organization reconciliation) from a receiver instead of subclassing the backend. Receivers run outside the authentication transaction, and one that raises is logged and doesn't fail the login. The signal is sent on every authenticated request, not only at login.

### Changed

- An unknown gateway identity whose email (compared case-insensitively on the user model's `EMAIL_FIELD`) belongs only to inactive accounts is refused, logged as `refused_inactive_email_match`, rather than given a new active account. Reactivating or relinking the old account is left to an administrator. An email that an active account also holds is not refused.
- `RemoteUserCustomFieldBackend` creates users through two new overridable methods, `get_or_create_user()` and `new_user_defaults()`.

### Fixed

- `ApisixRemoteUserBackend.configure_user` skips a mapped userinfo key that is absent from the header instead of writing `None` to the field (a `NOT NULL` column raised, which failed the login). On an existing `additional_models` row an absent key now leaves the field alone; its default applies only when the row is created.
- `configure_user` writes the user only when a column's value changed, and then saves only those columns plus any `auto_now` timestamp. Columns are compared before and after applying the map, so a mapped settable property or FK attname saves the columns it touched. With `MITOL_APIGATEWAY_USERINFO_UPDATE` on it runs on every request, so it used to write the whole row each time and could overwrite concurrent writes to unmapped columns. `additional_models` rows are dirty-checked the same way. A header value for a concrete field is converted with the field's `to_python()` before the comparison, so a header `123` for a `CharField` holding `"123"` is not a change, and with `USE_TZ` on a naive datetime is made aware in the default time zone, so it matches the stored value; a value the field can't convert raises `ValidationError`, which fails the login and is logged as before. Apps with `post_save` receivers on these models (e.g. a CRM sync on a profile or address model) no longer get a save signal on requests where nothing changed.
- A user created from the gateway is inserted with its mapped header values (columns and settable properties), an unusable password and `is_active=True`, and gets one `post_save(created=True)` carrying that data. The values are converted the same way before the insert, so `configure_user` doesn't save the new user a second time. It used to be inserted with only the lookup field and filled in by a second save, so the row briefly held `username=""`, two concurrent first logins collided on it, and Django counted the empty password as usable. Users created before this release keep their empty password. A unique column whose header key is missing still gets the field's default on insert.

- A `user_fields` tuple entry that names a settable property, e.g. `("display_name", False)`, no longer fails the login with `FieldDoesNotExist`. The property counts as unset while it returns `None` or an empty or whitespace-only string, where a concrete field counts as unset while it holds its default.
- `create_userinfo_header()` reads the field a `user_fields` tuple entry names instead of raising `TypeError: attribute name must be string`.

- `decode_x_header(None)` returns `None` instead of raising `AttributeError`. `authenticate()` called without a request (which Django allows) failed when the backend had to read the userinfo header to create or update a user.

<a id='changelog-2026.11.24'></a>
## [2026.11.24] - 2026-11-24

### Changed

- Require `mitol-django-common>=2026.10.29`, the first release that declares
  the `certifi>=2026.10.19` floor for the eMudhra CA compromise
  ([GHSA-6q48-6c7w-9gw2][advisory]). This package reaches certifi only through
  `mitol-django-common`, so it inherits the floor rather than declaring one of
  its own — but `>=2026.10.23` is satisfied by `2026.10.23`, which predates the
  floor.

[advisory]: https://github.com/advisories/GHSA-6q48-6c7w-9gw2

<a id='changelog-2026.11.10'></a>
## [2026.11.10] - 2026-11-10

### Changed

- Depends on `mitol-django-common>=2026.10.23`, which provides the `SettingsRef` descriptor the backend flags now use. `mitol.apigateway.settings` already imported `mitol.common.envs` without declaring it.

- Raised the minimum supported Django to 5.2. Django 4.2 reached end of life on
  2026-04-07, and 5.0 and 5.1 before it (2025-04-02 and 2025-12-03), leaving
  5.2 as the only supported LTS, so the 4.2, 5.0 and 5.1 CI legs are gone.

### Fixed

- `decode_x_header` now logs a warning and treats a userinfo header that isn't strictly base64-encoded JSON (characters outside the base64 alphabet are rejected rather than skipped), or that decodes to something other than a JSON object, as missing. It used to raise out of the middleware as a 500. The middleware still sets `REMOTE_USER` to `None` for such a header, so a logged-in session is logged out, even under `PersistentApisixUserMiddleware` (the same as for a header without the ID field).
- `ApisixRemoteUserBackend` now looks users up on `MITOL_APIGATEWAY_USER_LOOKUP_FIELD` instead of a hardcoded `global_id`, including when `MITOL_APIGATEWAY_USERINFO_CREATE` is off (it used `get_by_natural_key`, which matched the gateway ID against `USERNAME_FIELD`). `get_username_from_userinfo_header` honors the setting too.
- `ApisixRemoteUserBackend` reads `MITOL_APIGATEWAY_USER_LOOKUP_FIELD`, `MITOL_APIGATEWAY_USERINFO_CREATE` and `MITOL_APIGATEWAY_USERINFO_UPDATE` when it uses them rather than when it is created, so `override_settings` and test fixtures take effect. Assigning `lookup_field`, `create_unknown_user` or `update_known_user` on a backend instance still overrides the setting for that instance, and deleting it (or leaving a `mock.patch.object` block) falls back to the setting.
- The Channels middleware now resolves the gateway user. The backend read `request.user`, which a Channels scope dict doesn't have, so authentication always failed and the scope user resolved to `None` rather than a user. A header user the backend rejects now resolves to `AnonymousUser` instead of `None`.
- `RemoteUserCustomFieldBackend.aauthenticate` delegates to the sync `authenticate()`. It called `aconfigure_user`, which doesn't exist before Django 5.2 and passes `created` positionally, which a keyword-only `configure_user` rejects.
- `ApisixUserMiddleware` keeps the session when the session user already matches the header on `MITOL_APIGATEWAY_USER_LOOKUP_FIELD`. `RemoteUserMiddleware` compares on `USERNAME_FIELD`, so where the two differ it logged the session out and back in on every request, flushing session data and rotating the session key and CSRF token. The matching user still goes through `authenticate()` on every request, so `configure_user` (and any subclass override of it) keeps running mid-session. With `MITOL_APIGATEWAY_USERINFO_UPDATE` off that costs one `transaction.atomic()` block (a savepoint when nested, `BEGIN`/`COMMIT` otherwise) and no lookup query.
- `ApisixUserMiddleware` works under an async handler. `__call__` treated the coroutine from the async path as a response and failed with an `AttributeError`. It also defines `aprocess_request`, which Django 6.1's `RemoteUserMiddleware` calls instead of an overridden `process_request`.

<a id='changelog-2026.9.8'></a>
## [2026.9.8] - 2026-09-08

### Removed

- Removed the `default_app_config` module attribute. Django deprecated it in 3.2 and dropped support in 4.1, so it has been dead for every version this package now supports.

### Changed

- `MITOL_APIGATEWAY_USERINFO_CREATE` and `MITOL_APIGATEWAY_USERINFO_UPDATE` are now read from the environment, so they can be configured per-deployment without a settings override.
- **Breaking:** `MITOL_APIGATEWAY_USERINFO_UPDATE` now defaults to `False`. The userinfo the gateway attaches to a request is only refreshed at login, so updating on every request clobbers newer user data written by a backchannel process (SCIM, etc). Apps that rely on the middleware to keep users in sync must now set `MITOL_APIGATEWAY_USERINFO_UPDATE=True` explicitly.

- Raised the minimum supported Django to 4.2. The previous `django>=3.0` had not been true for some time: CI's lowest matrix leg is already 4.2, and the last 3.x release (3.2 LTS) reached end-of-life in April 2024.

### Fixed

- Fixed `ApisixRemoteUserBackend.aauthenticate` always returning `None`: it awaited nothing (missing `await`) and wrapped async ORM calls in a sync `transaction.atomic()`, which raises `SynchronousOnlyOperation` under a real event loop. Now delegates to the tested sync `authenticate()` via `sync_to_async`.

<a id='changelog-2026.4.29'></a>
## [2026.4.29] - 2026-04-29

### Removed

- Removed support for Python 3.10

### Added

- Added  support for django version to 5.2
- Add tox and expand gh action test matrix

### Changed

- Removed `pkg_resources.declare_namespace()` from the `mitol` namespace package declaration in favour of implicit namespace packages (PEP 420), eliminating the runtime dependency on `setuptools`/`pkg_resources`.

<a id='changelog-2025.8.14'></a>
## [2025.8.14] - 2025-08-14

### Changed

- Gateway middleware no longer updates the user on every request. Updates now only occur when `request.user` changes

<a id='changelog-2025.8.7'></a>
## [2025.8.7] - 2025-08-07

### Added

- Added a new `override` flag to configure_user,
allowing to set the flag to 'False' to prevent overriding existing value.

<a id='changelog-2025.4.25.1'></a>
## [2025.4.25.1] - 2025-04-25

### Fixed

- Made authentication for users transactional to avoid incomplete state.

<a id='changelog-2025.4.25'></a>
## [2025.4.25] - 2025-04-25

### Changed

- Switch the backend to lookup the user based off a configurable field,
  defaulting to `global_id`.

<a id='changelog-2025.4.15'></a>
## [2025.4.15] - 2025-04-15

### Added

- Added create_userinfo_header to assist with creating test clients.

<a id='changelog-2025.4.4.1'></a>
## [2025.4.4.1] - 2025-04-04

### Added

- Adds the apigateway app to pull API gateway (APISIX) authentication code into one reusable implementation.

<a id='changelog-2024.10.24'></a>
## [2024.10.24] - 2024-10-24

### Added

- Added this test/template app.
