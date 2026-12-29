# apigateway: Support for APISIX Remote User Authentication

The `apigateway` app provides some common code for building in support for external authentication for OL applications that sit behind an API Gateway.

Applications that sit behind an API gateway (such as APISIX) need to be able to pull the authenticated user from headers that the gateway attaches to the request. For some apps, this also includes updating or creating the user object in the application.

The app accomplishes this with a set of API functions to parse the user data from the headers, an authentication backend that handles managing the user record, and a middleware that authenticates the user based on the header data.

The backend and middleware build upon existing Django classes. They should also work in sychrnonous (WSGI) and asynchronous (ASGI) modes. Separate middleware is included for use with Django Channels.

**The goal of apigateway is to lift authentication out of your Django app, and allow APISIX to manage it.** While your app will still maintain a session, it doesn't need to use it to handle authenticated user data. (Depending on how the app is structured, you could potentially not maintain a session at all.)

## Prerequisites

Your app will need to sit behind an APISIX gateway, with routes configured for OIDC authentication. You can find examples of this in the Learn, Learn AI, and Unified Ecommerce apps.

### APISIX Configuration/Routing

APISIX maintains its own routing configuration to determine what should service an incoming request. These routes can be configured to match various URI paths and hostnames, and can use any number of APISIX plugins to manipulate the request, including handling authentication.

Setting this up correctly is critical to making your app work properly using `apigateway`. Read through the `README-routing.md` for details and an example APISIX routing configuration.

### What the Gateway Sends, and What to Trust

On the APISIX gateway that ol-infrastructure runs, every request has client-supplied `X-Userinfo`, `X-ID-Token`, `X-Raw-ID-Token` and `X-Refresh-Token` removed before the matched route's own plugins run (the `identity-header-strip` global rule, list in `GATEWAY_IDENTITY_HEADERS`). The route's `openid-connect` plugin then attaches its own, as configured by `OLApisixOIDCConfig`. An app may rely on the following, and on nothing else:

- `X-Userinfo` is the only identity header this library reads (`MITOL_APIGATEWAY_USERINFO_HEADER_NAME`). It is base64-encoded JSON: the Keycloak userinfo for the session, as of the user's last login.
- `sub` is the identity key. `MITOL_APIGATEWAY_USERINFO_ID_FIELD` names it in the userinfo, and `MITOL_APIGATEWAY_USER_LOOKUP_FIELD` names the user model field it is matched against (default `global_id`). Email and username can change in Keycloak, so they are not identity.
- `organization` is the B2B claim: the Keycloak organizations the user belonged to at login. This library doesn't read it; apps that need it read it from the decoded userinfo (e.g. MITx Online's `ApisixRemoteUserOrgBackend`).
- `X-ID-Token` is absent unless the app's ol-infrastructure stack opts in with `oidc_set_id_token_header` on its `OLApisixOIDCConfig`. `X-Access-Token` likewise needs `oidc_set_access_token_header`, and is only gateway-set on a route that carries `openid-connect` (see below). A route can also set the plugin's own `set_id_token_header` or `set_access_token_header` straight on its `openid-connect` plugin config without going through `OLApisixOIDCConfig`, as `ol_analytics_api` and `marimo_data` do for the access token. An app that starts reading either header has to add the opt-in in the same change, or the header never arrives.

`X-Access-Token` and `Authorization` are not in the global strip list, because some services take them from clients as their own credentials (e.g. Tika's shared secret in `X-Access-Token`). On a route with `openid-connect`, the plugin clears a client's `X-Access-Token` and sets it again only when the route opts in. On a route without `openid-connect`, a client's `X-Access-Token` reaches the app unchanged. So read `X-Access-Token` as a gateway-issued token only on routes protected by `openid-connect` that opt in to it, and never treat `Authorization` as an identity the gateway vouches for.

The plugin clears only the dash spelling, though, so a client's `X_Access_Token` gets past it, and nginx forwards it because APISIX runs with `underscores_in_headers on`. Django's ASGI handler and gunicorn 22.0+ (with its default `header_map`) drop a header with an underscore in its name, but a server that maps it onto `HTTP_X_ACCESS_TOKEN` hands the app the client's value under the same key it reads the gateway's from. A route whose app relies on the gateway's access token should also remove `X_Access_Token` itself, as `marimo_data`'s published routes do with `proxy-rewrite`. The global strip rule already clears every dash and underscore spelling of the four headers it covers.

Stripping and NetworkPolicies keep forged headers out, but on their own the app can't tell whether they worked. Set `MITOL_APIGATEWAY_PROOF_SECRETS` to have it check: the gateway adds a secret in `X-Gateway-Secret` on every route that runs `openid-connect` for the app, and `X-Userinfo` is ignored, with a warning in the log, on a request without it. Configure the gateway to send the secret first. If the app requires it before the gateway sends it, nobody can log in. Every route matters, not only the login ones: a signed-in user's request without the secret is treated as having no user, which logs them out. The secret shows that the gateway handled the request, not that anyone is signed in, so the gateway has to remove a client's own `X-Userinfo` before it adds the secret. The check covers the middlewares, the backends and `decode_x_header`. The logout view reads the header without it, only to choose where to redirect; a view that reads `X-Userinfo` or `X-ID-Token` from `request.META` itself has to call `mitol.apigateway.api.has_gateway_proof` first.

### App Configuration

The `apigateway` app needs to be added to the `INSTALLED_APPS` in your Django project:

```python
INSTALLED_APPS = [
    ...
    "mitol.apigateway.apps.ApigatewayApp",
]
```

Then, add the backend and the middleware:

```python
# You may need to add authentication backends as-is

AUTHENTICATION_BACKENDS = [
    "mitol.apigateway.backends.ApisixRemoteUserBackend",
]

# Make sure the middleware goes after SessionMiddleware and AuthenticationMiddleware.

MIDDLEWARE = [
    ...
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    ...
    "mitol.apigateway.middleware.ApisixUserMiddleware",
    ...
]
```

> There is also a PersistentApisixUserMiddleware, which fulfills the same role as PersistentRemoteUserMiddleware. The difference is only that the Persistent version won't log the user out if the APISIX header disappears.

Finally, import the settings:

```python
# in your project's settings.py
from mitol.common.envs import import_settings_modules
import_settings_modules(globals(), "mitol.apigateway.settings")
```

### User Model Configuration

OL applications have standardized on adding a field called `global_id` to the `User` model to store the immutable ID that Keycloak generates for the user. Your app must have a custom user model so that the `global_id` field can be added.

The backend looks users up on the field named by `MITOL_APIGATEWAY_USER_LOOKUP_FIELD` (default `global_id`), so it doesn't need to be the `USERNAME_FIELD`. Where the two differ, the middleware still keeps the session of a user who already matches the header instead of logging them out and back in on every request.

You can use other fields, but you probably shouldn't. The immutable ID in Keycloak is the "Subscriber" field (sub) and it's a UUID that Keycloak generates when the user registers their account.

### Channels Configuration

If your app uses Django Channels, read the `README-channels.md` for additional considerations and setup. This is especially true if your app is _only_ Channels, or if that's the main way people access the app.

## Setup

Your application configuration will need some settings added to it. Reasonable defaults are provided in the settings that are included with the app; you should include that and then just change the things you need.

These settings are needed for your environment:

- `MITOL_APIGATEWAY_LOGOUT_URL` - the gateway's logout path (the `openid-connect` plugin's `logout_path`). Defaults to `/logout/oidc`. Don't set it to the path your logout view is mounted at: where the gateway doesn't intercept that path, the view would redirect to itself.
- `MITOL_APIGATEWAY_DEFAULT_POST_LOGOUT_DEST` - where the logout view sends users when no usable `next` was given. Defaults to `/app`.
- `MITOL_APIGATEWAY_DEFAULT_POST_LOGIN_DEST` - where the login view sends users when no usable `next` was given. Defaults to `/app`.
- `MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS` - hosts, besides the request's own, that `next` may point at. Relative URLs are always allowed, so a frontend that sends a path doesn't need its host listed. Defaults to `["localhost"]`.
- `MITOL_APIGATEWAY_NEW_USER_LOGIN_URL` - the onboarding URL the login view sends a first login to. Empty (the default) turns onboarding off.

These settings are likely to need adjustment for your environment:

- `MITOL_APIGATEWAY_PROOF_SECRETS` - secrets that prove a request came through the gateway, read from the environment as a comma-separated list. Empty (the default) turns the check off. Give each app its own secret, and add `x-gateway-secret` to the app's Sentry scrubber denylist before setting this: Django's own error reports mask the header, but Sentry's defaults don't. To rotate, list the new secret and the old one, switch the gateway to the new one, then remove the old one.
- `MITOL_APIGATEWAY_USER_LOOKUP_FIELD` - the user model field matched against the userinfo field named by `MITOL_APIGATEWAY_USERINFO_ID_FIELD`. Defaults to `global_id`.
- `MITOL_APIGATEWAY_USERINFO_CREATE` - controls if the backend will create _new_ users or not. If set to False, users will have to be pre-created within the system before they can be authenticated. Defaults to True.
- `MITOL_APIGATEWAY_USERINFO_UPDATE` - controls if the backend will update _existing_ users or not. Defaults to False, since the userinfo attached to a request is only refreshed at login and will otherwise clobber newer data written by a backchannel process. Set this to True only if your app has no backchannel (SCIM, etc) keeping users in sync. A mapped value that violates a constraint (e.g. an email another user still holds after it moved between accounts) keeps its stored value, and an error log names the column and the constraint. The user's other changes still save, and the user authenticates as stored (unless one of those changes deactivated them). If the deactivation is the value that fails, authentication fails and none of the changes save. After a conflict each column saves separately, so the user model's `pre_save` and `post_save` receivers fire once per column (`pre_save` also for each save that fails), and a `post_save` receiver never sees a rejected value. Until the conflict is fixed, the user's stored email or username may be stale, so don't authorize on them.

Both of these can also be set from the environment - they're read via `get_bool`, so `MITOL_APIGATEWAY_USERINFO_CREATE` / `MITOL_APIGATEWAY_USERINFO_UPDATE` in the environment will override the defaults above.

These settings are unlikely to need adjustment:

- `MITOL_APIGATEWAY_USERINFO_HEADER_NAME` - the name of the header the API gateway will use to attach user data to the request. For APISIX's `openid-connect` plugin, this will be `HTTP_X_USERINFO` and it isn't changeable (at time of writing). **This should be formatted as it will be after Django normalizes the header names.**
- `MITOL_APIGATEWAY_USERINFO_ID_FIELD` - the name of the field to use to identify the user. This will depend on your SSO provider; for Keycloak, this is usually `sub`. You should use whatever immutable ID is available for this - email and username are not good choices unless there's no other option.


> ### Account management considerations
>
> The _tl;dr_: if your app's user database gets populated through a back-channel (for example, via SCIM), you can set the `CREATE_USER` and `UPDATE_USER` options to `False`. If it doesn't, then set them both to `True`.
>
> Remote users are matched to users in the app database based on the `ID_FIELD` setting above. If the middleware can't find the user, it can optionally create a new user. You may want to turn this off if the application syncs the user database with the identity provider in some way (e.g. SCIM) or if users have to be vetted through some other means. This does mean that users will either be denied access to the system or will be unrecognized (and thus anonymous) until their accounts are created.
>
> A new user is inserted with the mapped userinfo values, an unusable password (the identity provider holds the credentials) and `is_active=True`. An unknown identity whose email matches only _inactive_ accounts is refused and logged as `refused_inactive_email_match` rather than given a second, active account; whether to reactivate or relink the old account is an administrator's decision.
>
> When an existing user is matched to the remote user, the backend can update the user's data with what has been attached to the request. Only columns whose values changed are written, so `post_save` receivers on the user and the `additional_models` fire only when something changed. A header value for a model field is converted to that field's type before it is compared (a header `123` for a text field holding `"123"` is not a change, and with `USE_TZ` on a naive datetime is read in the default time zone), and a value the field can't convert fails the login. Turn this on only when nothing else writes your users. The userinfo is only refreshed at login, so with a backchannel such as SCIM it overwrites newer changes (e.g. an email change) on every request until the user logs in again. Without a backchannel, it is how existing users pick up changes from the identity provider.

_If you've turned on user creation or update_, you should additionally check the field mappings. The fields present in the user info attached to the request are often not a 1-to-1 map to what's in your `User` model, so the backend uses a setting that contains a map between the userinfo field and the `User` model field. This mapping is in `MITOL_APIGATEWAY_USERINFO_MODEL_MAP`.

The `MITOL_APIGATEWAY_USERINFO_MODEL_MAP` is a dict with two root keys:

- `user_fields`: Maps data into the user model. Contains a dict.
   - Keys are the userinfo field name and values are the target user model field.
   - Ex: `{ "preferred_username": "username", }` maps the `preferred_username` field from your IdP to the `username` field in the user model.
   - A value can also be a `("model_field", override)` tuple. With `override` set to `False` the header value only fills in an unset field, one still holding its default, so a value the user changed in the app is kept. The target can be a settable property, which counts as unset while it returns `None` or an empty or whitespace-only string (a concrete field holding `"   "` is not at its default, so it counts as set). A value the user clears back to unset is filled from the header again on the next update.
- `additional_models`: Maps additional data into related models. A related row is created if the user has none, and otherwise updated when a mapped value changes. Contains a dict.
   - Keys are the model name (like you'd specify a foreign key without directly importing the model class). E.g.: `users.UserProfile`
   - Values are a list of tuples that represent the field maps. The tuples should contain `("userinfo_field", "model_field", "default value")`.
   - Defaults can be specified mainly for `CharField` (since setting these `null=True` is not recommended).
   - The default applies only when the related row is created. A key absent from the userinfo leaves an existing row's field alone, as it does for `user_fields`.
   - The target model's reference to the user model should be called `user`.

## Using

At its core, this is the `RemoteUserMiddleware` that comes with Django, so you can use any of the normal methods to control access to routes or retrieve user information. The authenticated user will be attached to the request as per usual.

### Running app code when a user authenticates

To act on a gateway user (e.g. record an analytics event when an account is created, or reconcile organization membership from a userinfo claim), connect a receiver to `mitol.apigateway.signals.user_synced` rather than subclassing the backend:

```python
from django.dispatch import receiver
from mitol.apigateway.signals import user_synced


@receiver(user_synced)
def on_user_synced(sender, request, user, decoded_headers, created, **kwargs):
    if created:
        ...  # e.g. record an account-created event
```

The receiver gets:

- `request`: the HTTP request, the scope dict for a Channels connection, or `None` if `authenticate()` was called without a request
- `user`: the authenticated user, after any create or update has been applied
- `decoded_headers`: the decoded userinfo header (`{}` if it didn't decode)
- `created`: `True` if this request created the user

The signal is sent once the transaction the user was found, created or updated in has committed, so a receiver's network calls don't hold that transaction open and a receiver can't roll the user back. Under the middleware that is right after authentication, before the view runs, since `ATOMIC_REQUESTS` wraps only the view. If you call the backend inside your own transaction, it is sent when that commits, and not at all if it rolls back. A receiver that raises is logged by `send_robust()` and doesn't fail the login.

The middleware authenticates every request that carries the userinfo header, so the signal is sent on every request whose header resolves to a user allowed to authenticate, not only at login, and whether or not `MITOL_APIGATEWAY_USERINFO_UPDATE` is on. Receivers should be cheap when there's nothing to do. It isn't sent for a malformed header, for an unknown user when `MITOL_APIGATEWAY_USERINFO_CREATE` is off, or for a user who isn't allowed to authenticate (e.g. an inactive one).

Some things to keep in mind when writing a receiver:

- On a fresh login it runs before the middleware logs the user in, so `request.user` and `request.session` still belong to the previous (usually anonymous) user. Use the `user` argument.
- `created` is `True` on one request only, and a receiver that raised then isn't called again with it. Key setup the user can't do without (e.g. a profile row) on what is stored, not on `created`, so a failed first attempt is repaired on a later request.
- `sender` is always `ApisixRemoteUserBackend`, even when `AUTHENTICATION_BACKENDS` lists a subclass of it, and for Channels connections as well as HTTP requests, so `sender=ApisixRemoteUserBackend` receives every send.
- For a Channels connection `request` is the scope dict, which has no `META`.
- A plain `@pytest.mark.django_db` test never commits, so receivers don't run. Use `django_capture_on_commit_callbacks(execute=True)` or `django_db(transaction=True)` in tests that check a receiver's effect.

### Logging Out and User Sessions

By default, if the user's APISIX session disappears, it will stop putting the userinfo header in the request. When this happens, the middleware will log the user out. Your application should handle this gracefully.

To log a user out, route them through `ApiGatewayLogoutView`, not straight to the gateway's `logout_path`. Include `mitol.apigateway.urls` to mount it at `applogout/` (URL name `apigateway-logout`), or mount the view yourself.

- With a gateway session (the userinfo header is present), the view ends the Django session and redirects to `MITOL_APIGATEWAY_LOGOUT_URL`, which ends the gateway and Keycloak sessions. Keycloak then returns the user to the gateway's `post_logout_redirect_uri`, which is static, so `next` can't travel in the URL. The view puts it in a signed cookie (`MITOL_APIGATEWAY_LOGOUT_NEXT_COOKIE_NAME`, HttpOnly, SameSite=Lax, Secure on HTTPS, 60 seconds). Point `post_logout_redirect_uri` at this view, on a route that lets anonymous requests through (`unauth_action: pass`), since the gateway session is gone by then. On the return leg the view reads the cookie, deletes it, and redirects.
- Without a gateway session, the view ends the Django session and redirects straight to `next`. Sending a sessionless request to the gateway's logout path would reach Keycloak with no `id_token_hint`, and Keycloak rejects it.

`next` is checked when the cookie is written and again when it's read: it must be a relative URL or point at the request's host or one of `MITOL_APIGATEWAY_ALLOWED_REDIRECT_HOSTS`, and on an HTTPS request it must be HTTPS. Behind the gateway, Django only sees a request as HTTPS (and so marks the cookie Secure and refuses `http://` targets) when `SECURE_PROXY_SSL_HEADER` is set. The cookie is signed with the app's `SECRET_KEY`, so a cookie planted from a sibling domain is ignored.

### Logging In

`ApiGatewayLoginView` (`applogin/`, URL name `apigateway-login`) sends a user on to `next` once the gateway has logged them in. Mount it on a route where the gateway requires authentication. The `openid-connect` plugin keeps the original request URI, query string included, across the Keycloak round trip, so `next` arrives as a query parameter. An anonymous request that reaches the view anywhere other than `settings.LOGIN_URL` is redirected to `LOGIN_URL` with its query string, so it goes through the gateway's login rather than on to `next` unauthenticated. That makes `LOGIN_URL` part of the setup: set it to a path the gateway protects (a path or a URL name). With Django's default, `/accounts/login/`, an anonymous request is sent there instead.

For first-login handling, subclass it and override `is_first_login` (and, as needed, `handle_first_login`, `get_onboarding_url`, `should_skip_onboarding`, `get_onboarding_redirect_url` and `get_first_login_redirect_url`). A first login goes to the onboarding URL with `next` set to `?signup_next=` (or `?next=`), unless `?skip_onboarding=` is set to anything but `0`. When onboarding isn't shown, it goes to `get_first_login_redirect_url`, which defaults to that same `next` (override it to e.g. flag the destination page that the account is new). `handle_first_login` runs on every first login, including one that skips onboarding, so a side effect that should only happen when onboarding is shown (e.g. marking it complete) belongs in `get_onboarding_redirect_url`.

The middleware no longer copies `?next=` into a `next` cookie on every response. If your app read that cookie, read `?next=` instead.

> If your app uses Django Channels, make sure to read through the `README-channels.md` too.
