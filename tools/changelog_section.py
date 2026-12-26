#!/usr/bin/env python3
"""Print the CHANGELOG.md section for one version (used as GitHub release notes).

Usage: changelog_section.py 1.2.0
Exits non-zero if the version has no section, so a release can't go out
without notes.
"""
import pathlib
import re
import sys

if len(sys.argv) != 2:
    sys.exit("usage: python tools/changelog_section.py X.Y.Z")
sys.stdout.reconfigure(encoding="utf-8")
version = sys.argv[1].lstrip("v")
text = (pathlib.Path(__file__).resolve().parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")

m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: )",
              text, flags=re.S | re.M)
if not m or not m.group(1).strip():
    sys.exit(f"CHANGELOG.md has no section for version {version}")
print(m.group(1).strip())
