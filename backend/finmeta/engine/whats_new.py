"""Parse CHANGELOG.md into the entries shown on the in-app "What's new" page."""

from __future__ import annotations

import re
from pathlib import Path

_HEAD = re.compile(r"^## \[(\d+\.\d+\.\d+)\] - (\d{4}-\d{2}-\d{2})\s*$")


def changelog_path() -> Path | None:
    for p in (
        Path.cwd() / "CHANGELOG.md",
        Path(__file__).resolve().parents[3] / "CHANGELOG.md",
        Path("/app/CHANGELOG.md"),
    ):
        if p.is_file():
            return p
    return None


def parse(text: str, limit: int = 5) -> list[dict]:
    out: list[dict] = []
    cur: dict | None = None
    section: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            m = _HEAD.match(line)
            cur = None if not m else {"version": m[1], "date": m[2], "summary": "", "sections": {}}
            section = None
            if cur:
                out.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("### "):
            section = line[4:].strip()
        elif line.startswith("- ") and section:
            cur["sections"].setdefault(section, []).append(line[2:].strip())
        elif section and line.startswith((" ", "\t")) and line.strip():
            items = cur["sections"].get(section)
            if not items:
                continue
            s = line.strip()
            if s.startswith("- "):
                items.append("\u21b3 " + s[2:].strip())
            else:
                items[-1] += " " + s
        elif line.startswith("> ") and section is None and not cur["summary"]:
            cur["summary"] = line[2:].strip()
    for v in out:
        if not v["summary"]:
            first = next((b for bs in v["sections"].values() for b in bs), "")
            v["summary"] = first
    return out[:limit]
