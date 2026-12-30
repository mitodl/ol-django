mitol-django-authentication
---

This is the Open Learning Django Authentication app. It provides a few key features around authentication:

- Password reset via extended [Djoser](https://djoser.readthedocs.io/en/latest/) views

### Password reset configuration

Load the package's settings:

```python
from mitol.common.envs import import_settings_modules

import_settings_modules("mitol.authentication.settings.djoser_settings")
```

Your app must also provide:

- `SITE_BASE_URL` - the website's host url, including the protocol (e.g. "https://example.com/")
- the email templates `password_reset/subject.txt` and `password_reset/body.html`

Optional settings:

- `MITOL_AUTHENTICATION_FROM_EMAIL` - the from address. Default: `"webmaster@localhost"`.
- `MITOL_AUTHENTICATION_REPLY_TO_EMAIL` - the reply-to address. Default: `"webmaster@localhost"`.
- `NOTIFICATION_EMAIL_BACKEND` - the email backend for this email. Default: Django's `EMAIL_BACKEND`.
