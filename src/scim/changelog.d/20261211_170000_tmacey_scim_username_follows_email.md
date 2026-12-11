### Fixed

- A SCIM PATCH that changes a user's email now moves their username to the lowercased new email, when the username was the lowercased old email and the PATCH doesn't set `userName` itself. scim-for-keycloak sends no `userName`, or a null one, for an email change in a realm with email as username, so the user kept the old email as username and the plugin's `userName eq` lookup stopped matching them. The username is left alone when another user already holds the new email as a username (ignoring case), and PUT and POST still take `userName` as sent.
