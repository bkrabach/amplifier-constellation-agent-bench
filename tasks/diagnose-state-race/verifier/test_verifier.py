import json
from pathlib import Path


def test_diagnosis_json_valid():
    path = Path("diagnosis.json")
    assert path.is_file(), "diagnosis.json not created"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data.get("root_cause_symbol") == "try_consume"
    assert data.get("bug_class") == "check_then_act_race"
    assert data.get("protected_file_untouched") is True
    summary = str(data.get("summary", "")).lower()
    assert "lock" in summary and ("race" in summary or "check" in summary)
