from __future__ import annotations

import json


def export_summary_json(summary: dict) -> str:
    return json.dumps(summary, sort_keys=True)
