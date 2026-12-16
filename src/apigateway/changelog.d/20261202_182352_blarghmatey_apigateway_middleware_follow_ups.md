### Fixed

- A userinfo header that carries no usable ID (it doesn't decode, isn't a JSON object, or has no ID field) is handled like a missing header, so `PersistentApisixUserMiddleware` keeps the session instead of logging it out.
- When the header names the session user but `authenticate()` no longer returns that user (e.g. `configure_user` raised, which `ApisixRemoteUserBackend` turns into `None`), the middleware acts on that result directly. It used to fall through to `RemoteUserMiddleware`, which authenticated a second time, running `configure_user` twice and sending `user_login_failed` twice. As `RemoteUserMiddleware` does, it logs the session out only if a `RemoteUserBackend` logged it in (a `ModelBackend` session stays logged in), then logs in the user `authenticate()` returned, if it returned a different one. This also applies when `USERNAME_FIELD` is the lookup field, where the old fall-through kept the session.
- For a request with an authenticated user, the middleware leaves the same-user check to the backend's `authenticate()`, which resolves the header on its own `lookup_field` and `clean_username()` and compares the values as strings, and keeps the session when it returns the session user. A non-string lookup field (e.g. a `UUIDField`) or a backend subclass that overrides either one no longer logs the user out and back in on every request.
- A header for someone other than a user attached to the request without a login session (e.g. by other middleware) switches to the header user. It used to raise `KeyError` from `RemoteUserMiddleware.clean_username()`.

### Changed

- With no gateway header, or one with no usable ID, the middleware ignores a `REMOTE_USER` that the app server set in `request.META`. Only the gateway's userinfo header can log a user in.
- A userinfo header that decodes but has no ID field logs a warning naming the field, so a misconfigured `MITOL_APIGATEWAY_USERINFO_ID_FIELD` shows up in the logs instead of the header being dropped silently.
