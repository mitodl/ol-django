### Fixed

- `ApiGatewayLoginView` logs a user the app refuses (e.g. an inactive one) out of the gateway, by redirecting to `MITOL_APIGATEWAY_LOGOUT_URL` without `next`. Before, it sent them on to `next`, and a restricted page there sent them back to the login path, which loops for as long as the gateway session lasts. A user whose authentication failed on an error is logged out too, because the view can't tell that from a refusal.
