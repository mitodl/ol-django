### Fixed

- A filter the parser can't parse (e.g. `userName eq "unterminated`) is a 400 `Unable to parse filter at char N` response from both `GET /Users?filter=` and `POST /Users/.search`. One nested deeply enough to hit the recursion limit is a 400 `Unable to parse filter: nested too deeply`. Both used to escape as a 500.
- A raw tab inside a quoted filter value is a 400, since a JSON string can't hold an unescaped control character. The parser used to expand it to spaces and search for a different value than the one sent. An escaped `\t` still decodes to a tab.
