### Fixed

- A filter the parser can't parse (e.g. `userName eq "unterminated`) is a 400 `Unable to parse filter at char N` response from both `GET /Users?filter=` and `POST /Users/.search`. One nested deeply enough to hit the recursion limit is a 400 `Unable to parse filter: nested too deeply`. Both used to escape as a 500.
- A raw tab inside a quoted filter value is a 400, since a JSON string can't hold an unescaped control character. The parser used to expand it to spaces and search for a different value than the one sent. An escaped `\t` still decodes to a tab.
- `and` binds tighter than `or` in a user filter, as RFC 7644 3.4.2.2 requires, so `a or b and c` is `a or (b and c)`. The chain used to be evaluated left to right, as `(a or b) and c`, and one that alternated the two for around 500 terms hit the recursion limit and was a 500.
- A user filter on an attribute the model has no field for (e.g. `bogusAttr eq "x"`) is a 400 `Unable to filter: unknown attribute`. It used to be a 500. The traceback is logged at WARNING, so a typo in a subclass's `attr_map` still shows up.
- A user filter comparing an attribute with a value its field can't hold (e.g. `active eq "maybe"`) is a 400 `Unable to filter: invalid value: ...`. It used to be a 500.
- `emails eq "a@example.com"` filters on the user's email, case-insensitively, the same as `emails.value eq`. It used to be a 400 `unknown attribute`.
