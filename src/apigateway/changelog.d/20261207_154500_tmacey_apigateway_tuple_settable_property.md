### Fixed

- A `user_fields` tuple entry that names a settable property, e.g. `("display_name", False)`, no longer fails the login with `FieldDoesNotExist`. The property counts as unset while it returns what it returns on a new user instance, as a concrete field counts as unset while it holds its default.
