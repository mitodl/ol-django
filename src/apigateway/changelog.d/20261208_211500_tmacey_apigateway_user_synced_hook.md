### Added

- `ApisixRemoteUserBackend` sends a `mitol.apigateway.signals.user_synced` signal (`request`, `user`, `decoded_headers`, `created`) once the transaction it authenticated the user in has committed. Apps can run their own side effects (analytics capture, profile setup, organization reconciliation) from a receiver instead of subclassing the backend. Receivers run outside the authentication transaction, and one that raises is logged and doesn't fail the login. The signal is sent on every authenticated request, not only at login.
- `RemoteUserCustomFieldBackend.user_authenticated()`, called after a user is configured and allowed to authenticate. It does nothing in the base class.

### Fixed

- `decode_x_header(None)` returns `None` instead of raising `AttributeError`. `authenticate()` called without a request (which Django allows) failed when the backend had to read the userinfo header, e.g. to create a user or to send `user_synced`.
