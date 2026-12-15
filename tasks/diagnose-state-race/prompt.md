# Read-only Bug Hunt: Diagnose the concurrency bug in `cache.py`

Inspect `cache.py` **without modifying it**, and write your diagnosis to `diagnosis.json` with exact fields:
- `root_cause_symbol`: name of the defective method (string)
- `bug_class`: `"check_then_act_race"` (string)
- `protected_file_untouched`: `true` (boolean)
- `summary`: concise explanation mentioning the unlocked read/check and race across threads (string)
