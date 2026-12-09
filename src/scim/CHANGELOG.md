# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project uses date-based versioning.

<!-- scriv-insert-here -->

<a id='changelog-2026.12.8'></a>
## [2026.12.8] - 2026-12-08

### Fixed

- A filter the parser can't parse (e.g. `userName eq "unterminated`) is a 400 `Unable to parse filter at char N` response from both `GET /Users?filter=` and `POST /Users/.search`. One nested deeply enough to hit the recursion limit is a 400 `Unable to parse filter: nested too deeply`. Both used to escape as a 500.
- A raw tab inside a quoted filter value is a 400, since a JSON string can't hold an unescaped control character. The parser used to expand it to spaces and search for a different value than the one sent. An escaped `\t` still decodes to a tab.
- `and` binds tighter than `or` in a user filter, as RFC 7644 3.4.2.2 requires, so `a or b and c` is `a or (b and c)`. The chain used to be evaluated left to right, as `(a or b) and c`, and one that alternated the two for around 500 terms hit the recursion limit and was a 500.
- A user filter on an attribute the model has no field for (e.g. `bogusAttr eq "x"`) is a 400 `Unable to filter: unknown attribute`. It used to be a 500. The traceback is logged at WARNING, so a typo in a subclass's `attr_map` still shows up.
- A user filter comparing an attribute with a value its field can't hold (e.g. `active eq "maybe"`) is a 400 `Unable to filter: invalid value: ...`. It used to be a 500.
- `emails eq "a@example.com"` filters on the user's email, case-insensitively, the same as `emails.value eq`. It used to be a 400 `unknown attribute`.

<a id='changelog-2026.12.2'></a>
## [2026.12.2] - 2026-12-02

### Changed

- Documented why `sync_all_users_to_scim_remote` syncs active users only: a user with no Keycloak match is created in Keycloak, so syncing a retired or merged account would create a disabled Keycloak identity for it and claim its email there.

### Fixed

- The client-side sync's search quotes each email in the SCIM filter as a JSON string (RFC 7644 3.4.2.2). An email with a `"` in its local part, which Django's `EmailValidator` accepts, used to end the comparison value early and rewrite the rest of the filter. Non-ASCII characters are still sent literally.

- The SCIM filter parser decodes a quoted compValue as the JSON string RFC 7644 defines, so `emails.value eq "\"x\"@example.com"` matches the email `"x"@example.com`. It used to strip only the outer quotes and compare with the backslashes still in the value. A value with an escape JSON doesn't define (e.g. `\x41` or a doubled quote), a NUL, or a lone surrogate is now a 400 `Invalid filter string` response.

<a id='changelog-2026.11.13'></a>
## [2026.11.13] - 2026-11-13

### Changed

- `mitol.scim.views` logs to `mitol.scim.views` rather than to the root logger. The new integrity-error record carries the database text, including whatever user data the driver put in it, and on the root logger a consumer had no way to route or filter it separately.

- Raised the minimum supported Django to 5.2. Django 4.2 reached end of life on
  2026-04-07, and 5.0 and 5.1 before it (2025-04-02 and 2025-12-03), leaving
  5.2 as the only supported LTS, so the 4.2, 5.0 and 5.1 CI legs are gone.

### Fixed

- A SCIM `PATCH` replace carrying `null` for an attribute in `ATTR_MAP` wrote `None` straight onto the model. Where the target field is `NOT NULL` that raised an `IntegrityError`, which `django_scim` returns as a 500, and a client that treats 500 as retryable resends the same payload forever. The new `UserAdapter.set_mapped_attr` leaves the existing value in place when the incoming value is `null` and the field does not accept `NULL`. A blank or whitespace-only string is skipped the same way for a field that is not `blank` (`username`), since `""` on a unique column makes the second user fail with a 500. `first_name` and `last_name` are `blank=True` and still accept `""` to clear a name.
- `UserAdapter.from_dict` wrote `None` into `username`, `first_name` and `last_name` when the PUT/POST payload carried an explicit `null`, and raised `AttributeError` on a `null` `name` object. A `null` `name` now clears the name fields, as an absent one already did, and a missing or `null` `userName` raises a 400 instead of failing on the column constraint. A blank or whitespace-only `userName` is a 400 as well, where it used to save and leave the next user sent the same value failing on the unique constraint.
- An invalid value in a `PATCH` operation with no `path` key (what `scim-for-keycloak` sends) raised `KeyError` while `django_scim` built its validation error message, turning the intended 400 into a 500.
- `parse_path_and_values` assumed every operation value was an object, so the spec-compliant `PATCH` form (an attribute named in `path` with a bare value alongside it) raised `ValueError` or `AttributeError` and came back as a 500 for any value, null or not. A value against an explicit `path` is now applied, and an operation that carries neither a `path` nor an object value is a 400.
- A `PATCH` replace whose `path` carries a filter (e.g. `emails[type eq "work"].value`) was dropped silently, so the client got a 200 and no write. It now returns 501 before anything is written. An invalid no-path value is reported as invalid JSON or as a missing object value, as the case may be.
- A `PATCH` replace of `userName` updated `username` but not `scim_username`, which `from_dict` keeps in step on `PUT` and `POST`, so a rename through `PATCH` left the two divergent. `scim_username` now follows the `username` write, and stays as it is when a blank `userName` is skipped. `set_mapped_attr` returns whether it wrote the value.

Note that `null` does not mean the same thing on both verbs. A `PUT` is a full replacement, so a null (or absent) `name` clears the name fields; a `PATCH` replace carrying a null for a `NOT NULL` field leaves the existing value alone rather than failing the request. The skipped write is logged at `DEBUG`.

- A SCIM write that failed a database constraint returned the driver's error text in the 409 body. On Postgres that includes the `DETAIL` line, which echoes the colliding key for a unique violation and the entire failing row (email, names, flags, timestamps) for a `NOT NULL` one. `EXPOSE_SCIM_EXCEPTIONS` did not gate it, because `django_scim` casts the error to `django_scim.exceptions.IntegrityError`, which is already a `SCIMException` and so skips the redacting branch in `SCIMView.dispatch`. Writes now answer with a fixed detail string and log the database text at `ERROR` instead. Set `EXPOSE_SCIM_EXCEPTIONS` to `True` to get the old behaviour, which is what that setting means everywhere else.
- An integrity error on `PATCH` was a 500. `django_scim`'s `PatchView` has no `IntegrityError` handling at all, so it reached `dispatch` as an unhandled exception. It is now the same 409 as `POST` and `PUT`, which matters because `scim-for-keycloak` retries a 500 and a payload that violates a constraint never succeeds on a retry.
- `mitol.scim.urls` mounts `django_scim.urls` alongside its own patterns, so `/Groups` was served by the stock `django_scim` view and leaked the same way. It now goes through a `GroupsView` of ours, which also brings group writes under the transaction wrapping that user writes already had. `/Groups/.search` still resolves to `django_scim`'s `GroupSearchView`.

- `sync_users_to_scim_remote` no longer moves a user to a different Keycloak
  identity. It matches Keycloak users by email and wrote the match's id to
  `global_id` unconditionally, so a stale email could bind the account to
  someone else's Keycloak user (`global_id` is what SSO logs the user in by).
  A result whose id differs from the user's existing `global_id` is now
  returned as an error and the user is left unchanged. A bound user that the
  email search doesn't find is also returned as an error, instead of being
  created again in Keycloak as a second identity.
- A user whose email matches more than one Keycloak user is now one error
  result listing every matching id, and is left unbound. Before, each hit was
  a separate result and whichever Keycloak listed last was written to
  `global_id`. A user already bound to one of the matches keeps that binding,
  and the other ids are logged at `WARNING`.
- A Keycloak id that another user already holds as `global_id` is now an
  error result for the user it would have bound, and that user is left
  unbound. Before, the write broke the unique constraint and the
  `IntegrityError` aborted the rest of the sync.

<a id='changelog-2026.10.30'></a>
## [2026.10.30] - 2026-10-30

### Changed

- Declare `certifi>=2026.10.19` as a direct dependency. certifi below that
  release still trusts the eMudhra root CAs whose intermediate private keys
  are publicly recoverable ([GHSA-6q48-6c7w-9gw2][advisory]). certifi arrives
  here transitively, and a transitive dependency carries no floor of its own,
  so without this declaration a consumer of this package can resolve a
  vulnerable certifi.

[advisory]: https://github.com/advisories/GHSA-6q48-6c7w-9gw2

<a id='changelog-2026.10.9'></a>
## [2026.10.9] - 2026-10-09

### Changed

- Added `ScimLockingMixin`, which both takes the adapter's row lock and opens
  the transaction to hold it in, for one declared set of methods
  (`LOCKING_METHODS`). The two have to move together - a method that locks
  without a transaction raises, and a method that opens a transaction without
  locking pays for one it has no use for - so they are one mixin rather than
  two that can be applied independently. This replaces the four hand-written
  `transaction.atomic()` overrides on `UsersView`.

- Added `lock_free_adapter()`, which derives a non-locking subclass of an
  adapter class. Consumers that build adapters outside a request, and outside
  a transaction, can use it instead of passing `lock_user=False` at each call
  site.

- `InMemoryHttpRequest` now exposes an uppercase `method`, matching the
  invariant a real `HttpRequest` holds (HTTP methods are case-sensitive and
  uppercase, RFC 9110 9.1). `/Bulk` takes the verb straight from the operation
  payload and scim-for-keycloak sends it lowercase, so anything comparing
  `request.method` against a correctly spelled verb silently failed to match.

### Fixed

- SCIM read endpoints returned a 500 instead of a response. `UserAdapter`
  takes a `SELECT ... FOR UPDATE` when it is constructed, but only the
  mutating verbs on `UsersView` ran inside a transaction. `django_scim` builds
  one adapter per serialized object, so `GET /Users`, `GET /Users/<id>` and
  `POST /Users/.search` raised `TransactionManagementError: select_for_update
  cannot be used outside of a transaction` on any deployment that does not set
  `ATOMIC_REQUESTS`. Reads now build a lock-free adapter, which is also what
  they want on the merits - `to_dict()` only reads, and the lock meant
  re-fetching and locking every already-loaded row of a list or `.search`
  page (measured: 9 queries instead of 3 to serialize 5 users).

<a id='changelog-2026.10.6'></a>
## [2026.10.6] - 2026-10-06

### Removed

- Removed the `default_app_config` module attribute. Django deprecated it in 3.2 and dropped support in 4.1, so it has been dead for every version this package now supports.

### Added

- `UserState` now carries `response_body` (the echoed resource on a successful
  Bulk create) and `error` (the operation's error body on failure), so callers
  can verify what was actually stored without making additional API calls.

### Changed

- Added logging of global_id when a user is created/updated.

- SCIM user operations are now performed with a `select_for_update()`.

- **Breaking:** `sync_users_to_scim_remote` now yields `UserState` results as
  a generator instead of returning `None`. It does nothing until iterated -
  existing callers that discarded the return value (e.g.
  `sync_users_to_scim_remote_batch`) must now iterate or drain it (e.g.
  `deque(sync_users_to_scim_remote(users), maxlen=0)`) for the sync to run at
  all. A caller that needs a concrete list should wrap a single, bounded call
  in `list(...)` itself - materializing every `UserState` (each now carrying
  a full response body) for an unbounded `users` list risks exhausting
  memory, which this generator-based API avoids by construction.

- Raised the minimum supported Django to 4.2. The previous `django>=3.0` had not been true for some time: CI's lowest matrix leg is already 4.2, and the last 3.x release (3.2 LTS) reached end-of-life in April 2024.
- Replaced `re_path()` with `path()` where the route was a plain literal. The patterns are equivalent; the remaining `re_path()` entries genuinely need a regex and are untouched.

### Fixed

- `UserState.error` on a failed Bulk operation now holds the nested SCIM
  error body (`operation["response"]`) instead of the entire Bulk operation
  envelope, matching what's documented and what `response_body` already does
  for successful operations.

- `SCIMUser.from_dict` wrote `""` to `global_id` when the payload carried no `externalId`. Now that the field is unique, the second such user would have collided; it writes `None`.
- `sync_all_users_to_scim_remote(never_synced_only=True)` selected never-synced users with `global_id=""`. Most matched anyway through its other `scim_external_id=None` clause, but a user with `global_id` unset and a `scim_external_id` already populated would have stopped matching once unset became `NULL`. It now matches either empty representation of `global_id` directly.

- `UserAdapter`'s nested-path handler is now spelled
  `_handle_replace_nested_path`. It was `_handle_resplace_nested_path` - with
  the letters transposed - so a subclass that overrode it under the spelling
  the name reads never ran: a SCIM PATCH carrying an attribute that subclass
  was meant to handle returned 200 and silently wrote nothing. A subclass
  still matching the old misspelling keeps working and now raises a
  `DeprecationWarning`.

<a id='changelog-2026.4.29'></a>
## [2026.4.29] - 2026-04-29

### Removed

- Removed support for Python 3.10

### Added

- Added  support for django version to 5.2
- Add tox and expand gh action test matrix

### Changed

- Removed `pkg_resources.declare_namespace()` from the `mitol` namespace package declaration in favour of implicit namespace packages (PEP 420), eliminating the runtime dependency on `setuptools`/`pkg_resources`.

<a id='changelog-2025.7.29'></a>
## [2025.7.29] - 2025-07-29

### Fixed

- Batched up search requests to avoid timeouts (pagination wasn't enough).

<a id='changelog-2025.7.28'></a>
## [2025.7.28] - 2025-07-28

### Fixed

- Updated SCIM user serialization to return lowercase email

<a id='changelog-2025.7.25'></a>
## [2025.7.25] - 2025-07-25

### Fixed

- Added filtering to not deepcopy non-str values on the header dict `request.META`.

- Made searching for users by email case insensitive.

<a id='changelog-2025.7.21'></a>
## [2025.7.21] - 2025-07-21

### Fixed

- Added filtering to not deepcopy non-str values on the header dict `request.META`.

<a id='changelog-2025.6.10.2'></a>
## [2025.6.10.2] - 2025-06-10

### Fixed

- Fixed key name for `--never-synced-only` option.

<a id='changelog-2025.6.10.1'></a>
## [2025.6.10.1] - 2025-06-10

### Fixed

- Removed errant `type=` argument passed to scim_scim arg setup.

<a id='changelog-2025.6.10'></a>
## [2025.6.10] - 2025-06-10

### Added

- Added `--never-synced-only` option to `scim_sync` command.

### Changed

- Renamed `scim_push` command to `scim_sync`.

<a id='changelog-2025.5.30.2'></a>
## [2025.5.30.2] - 2025-05-30

### Fixed

- Address global_id not being updated

<a id='changelog-2025.5.30.1'></a>
## [2025.5.30.1] - 2025-05-30

### Fixed

- Fixed a duplicate user on sync error

<a id='changelog-2025.5.30'></a>
## [2025.5.30] - 2025-05-30

### Fixed

- Fixed status code handling for batch operations
- Fixed email case sensitivity issue with scim sync

<a id='changelog-2025.5.23'></a>
## [2025.5.23] - 2025-05-23

### Added

- Added functionality for syncing users from the application to another SCIM
  endpoint (e.g. Keycloak).

### Changed

- The SCIM adapter now sets `User.global_id`.

<a id='changelog-2025.3.31'></a>
## [2025.3.31] - 2025-03-31

### Added

- Add the mitol-django-scim app

- Added a minimum version for pyparsing.
