### Added

- The README now says which gateway headers an app may trust: `X-Userinfo` (base64 JSON, keyed by `sub`, with `organization` as the B2B claim), `X-ID-Token` only when the app's ol-infrastructure stack opts in, and `X-Access-Token` only on `openid-connect` routes that opt in and remove the client's `X_Access_Token`, since neither spelling is stripped elsewhere.
