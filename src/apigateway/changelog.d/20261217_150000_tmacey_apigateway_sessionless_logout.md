### Added

- `ApiGatewayLogoutView.get_idp_logout_url(request, state)`, a hook for ending the
  identity provider's session when the gateway session has already expired. It
  returns `None` by default, which keeps the current behavior of redirecting
  straight to `next`.
