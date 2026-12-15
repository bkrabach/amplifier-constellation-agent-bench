"""Automated Microsoft OSS compliance and ecosystem-map consistency checks."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_required_microsoft_oss_boilerplate_files_present():
    for name in ("LICENSE", "CODE_OF_CONDUCT.md", "SECURITY.md", "SUPPORT.md", "README.md", "AGENTS.md"):
        p = ROOT / name
        assert p.is_file() and p.stat().st_size > 100, f"Missing or empty {name}"
    assert "Copyright (c) Microsoft Corporation." in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Microsoft Open Source Code of Conduct" in (ROOT / "CODE_OF_CONDUCT.md").read_text(encoding="utf-8")
    assert "BEGIN MICROSOFT SECURITY.MD V1.0.0 BLOCK" in (ROOT / "SECURITY.md").read_text(encoding="utf-8")


def test_readme_has_canonical_contributing_and_trademarks_sections_in_order():
    lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    assert "## Contributing" in lines
    assert "## Trademarks" in lines
    contrib_idx = lines.index("## Contributing")
    trade_idx = lines.index("## Trademarks")
    assert contrib_idx < trade_idx
    readme_text = "\n".join(lines)
    assert "Contributor License Agreement (CLA)" in readme_text
    assert "https://cla.opensource.microsoft.com" in readme_text
    assert "Microsoft's Trademark & Brand Guidelines" in readme_text


def test_ecosystem_map_record_and_rendered_svg_exist():
    record = json.loads((ROOT / "docs" / "ecosystem-map.json").read_text(encoding="utf-8"))
    assert record["visibility"] == "public"
    assert record["repository"] == "bkrabach/amplifier-constellation-agent-bench"
    assert (ROOT / "docs" / "ecosystem-map.svg").is_file()
    assert (ROOT / "docs" / "product" / "map.svg").read_bytes() == (ROOT / "docs" / "ecosystem-map.svg").read_bytes()
