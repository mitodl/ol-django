### Fixed

- Declares `more-itertools`, `oauthlib` and `requests-oauthlib`, which `mitol.scim.api` imports. They were missing from the package's dependencies, so in an app that doesn't get them from another dependency, importing `mitol.scim.api` (the `scim_sync` command and the sync tasks) fails with `ModuleNotFoundError: No module named 'more_itertools'`.
- Declares `scim2-filter-parser`, which `mitol.scim.adapters` imports. Until now it was only installed through `django-scim2`.
- The `celery` extra now declares `celery` itself. `mitol.scim.tasks`, which `scim_sync` imports, imports it, and until now it was only installed through `mitol-django-common[celery]`.
