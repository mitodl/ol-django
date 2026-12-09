### Added

- `ApisixRemoteUserBackend` sends a `mitol.apigateway.signals.user_synced` signal (`request`, `user`, `decoded_headers`, `created`) once the transaction it authenticated the user in has committed. The sender is always `ApisixRemoteUserBackend`, including under a subclass backend and for Channels connections. Apps can run their own side effects (analytics capture, profile setup, organization reconciliation) from a receiver instead of subclassing the backend. Receivers run outside the authentication transaction, and one that raises is logged and doesn't fail the login. The signal is sent on every authenticated request, not only at login.

### Fixed

- `decode_x_header(None)` returns `None` instead of raising `AttributeError`. `authenticate()` called without a request (which Django allows) failed when the backend had to read the userinfo header to create or update a user.
- With `MITOL_APIGATEWAY_USERINFO_UPDATE` on, a request in a session already logged in as the header user no longer logs the user out and back in. The middleware passes the session user, a `SimpleLazyObject`, to `configure_user`, and applying a mapped value raised `AttributeError` on it, so `authenticate()` returned `None`.
