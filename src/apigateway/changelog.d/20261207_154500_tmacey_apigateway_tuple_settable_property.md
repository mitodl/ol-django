### Fixed

- A `user_fields` tuple entry that names a settable property, e.g. `("display_name", False)`, no longer fails the login with `FieldDoesNotExist`. The property counts as unset while it returns `None` or an empty or whitespace-only string, where a concrete field counts as unset while it holds its default.
- `create_userinfo_header()` reads the field a `user_fields` tuple entry names instead of raising `TypeError: attribute name must be string`.
