### Added

- `MITOL_APIGATEWAY_PROOF_SECRETS`: when set, the userinfo header is ignored unless the request's `X-Gateway-Secret` header holds one of the listed secrets, over HTTP and Channels. Empty by default, which leaves behavior unchanged. `mitol.apigateway.api.has_gateway_proof` does the check for code that reads gateway headers itself.
