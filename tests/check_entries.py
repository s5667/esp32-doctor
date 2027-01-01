#!/usr/bin/env python3
"""Validate entries/entries.json. Run in CI so a bad entry cannot be merged."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "entries" / "entries.json"
STAGES = {"upload", "build", "ros2", "runtime"}
REQUIRED = ("id", "stage", "title", "error", "means", "fixes", "sources", "arabic", "tags")
ARABIC = re.compile(r"[\u0600-\u06FF]")


def main():
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    entries = payload["entries"]
    problems = []

    if len(entries) < 25:
        problems.append("only %d entries; the index is meant to hold at least 25" % len(entries))
    if payload.get("count") != len(entries):
        problems.append("count field says %s, file holds %d" % (payload.get("count"), len(entries)))

    seen_ids, seen_errors = set(), {}
    for entry in entries:
        name = entry.get("id", "<no id>")
        for field in REQUIRED:
            if not entry.get(field):
                problems.append("%s: missing %s" % (name, field))
        if name in seen_ids:
            problems.append("%s: duplicate id" % name)
        seen_ids.add(name)

        if entry.get("stage") not in STAGES:
            problems.append("%s: stage %r is not one of %s" % (name, entry.get("stage"), sorted(STAGES)))
        if len(entry.get("error", "")) < 8:
            problems.append("%s: error text is too short to be a real message" % name)
        error = entry.get("error", "").strip()
        if error in seen_errors:
            problems.append("%s: same error text as %s" % (name, seen_errors[error]))
        seen_errors[error] = name

        if not ARABIC.search(entry.get("arabic", "")):
            problems.append("%s: arabic field holds no Arabic" % name)
        for source in entry.get("sources", []):
            if not source.startswith("http"):
                problems.append("%s: source %r is not a URL" % (name, source))
        for fix in entry.get("fixes", []):
            if not isinstance(fix, str) or not fix.strip():
                problems.append("%s: empty fix" % name)

    if problems:
        print("entries.json has problems:")
        for p in problems:
            print("  - " + p)
        return 1

    stages = {}
    for entry in entries:
        stages[entry["stage"]] = stages.get(entry["stage"], 0) + 1
    print("entries ok: %d total, %s" % (len(entries), stages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
