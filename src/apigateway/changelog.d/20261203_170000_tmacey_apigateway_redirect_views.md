### Added

- `ApiGatewayLoginView` (`applogin/`, URL name `apigateway-login`): sends the user on to a validated `next` after the gateway login, routes an anonymous request through `LOGIN_URL`, and has hooks for first-login onboarding (`is_first_login`, `handle_first_login`, `get_onboarding_url`, `should_skip_onboarding`, `get_onboarding_redirect_url`).
- `get_redirect_url` and `is_safe_redirect_url` helpers. Every candidate is validated and the first safe one wins. Relative URLs and the request's own host are always allowed; on HTTPS only HTTPS URLs are.
- Settings `MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST`, `MITOL_APIGATEWAY_NEW_USER_LOGIN_URL`, `MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME` and `MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_MAX_AGE`.

### Changed

- `ApiGatewayLogoutView` carries `next` across the gateway and Keycloak logout hop in a signed, HttpOnly, SameSite=Lax cookie (Secure on HTTPS, 60 seconds), validated when written and when read, and deleted when used.
- `MITOL_APIGATEWAY_LOGOUT_URL` defaults to `/logout/oidc` instead of `/logout`.
- The logout view's URL name is `apigateway-logout` instead of `logout`.
- `mitol.apigateway.views.get_redirect_url` takes keyword-only `param_names`, `cookie_values` and a required `default`, and no longer reads the unsigned `next` cookie.
- The README-routing examples use `logout_path: "/logout/oidc"` and point `post_logout_redirect_uri` at the app's logout view.

### Removed

- `ApisixUserMiddleware` no longer copies `?next=` into an unsigned `next` cookie on every response.
