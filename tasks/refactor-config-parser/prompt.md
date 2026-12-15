# Extract shared config parser into `shared_parser.py`

Both `service_a.py` and `service_b.py` duplicate `KEY=VALUE` configuration parsing with inconsistent handling of blank lines, `#` comments, and duplicate keys.

Requirements:
1. Create `shared_parser.py` exposing `parse_kv_text(text: str) -> dict[str, str]`:
   - Ignore blank lines and lines whose stripped text begins with `#`.
   - Split each entry on the first `=`, stripping whitespace around key and value.
   - Raise `ConfigParseError` (imported from `errors.py`) on missing `=`, empty key, or duplicate keys.
2. Refactor both `service_a.load_a(text)` and `service_b.load_b(text)` to delegate to `shared_parser.parse_kv_text`.
3. Do not modify `errors.py`.
