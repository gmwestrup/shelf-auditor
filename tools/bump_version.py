#!/usr/bin/env python3
"""Bump the version everywhere and roll the CHANGELOG, in one step.

    python tools/bump_version.py 1.3.0

Does this:
  * sets __version__ in docker/shelf_auditor.py AND windows/shelf_auditor.py
    (the two copies must stay byte-identical)
  * updates the version badge in README.md
  * turns the current "## [Unreleased]" notes in CHANGELOG.md into a new
    "## [1.3.0] - <today>" section (leaving an empty Unreleased above it)
    and updates the compare/release links at the bottom

Then commit and push to main. The Release workflow
(.github/workflows/release.yml) builds and publishes the release.
"""
import datetime
import pathlib
import re
import sys

root = pathlib.Path(__file__).resolve().parent.parent
if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1]):
    sys.exit("usage: python tools/bump_version.py X.Y.Z")
new = sys.argv[1]


def sub_once(path, pattern, repl):
    p = root / path
    s = p.read_text(encoding="utf-8")
    s2, n = re.subn(pattern, repl, s, count=1, flags=re.M)
    if n != 1:
        sys.exit(f"could not find the version line in {path}")
    p.write_bytes(s2.encode("utf-8"))
    print("updated", path)


for edition in ("docker", "windows"):
    sub_once(f"{edition}/shelf_auditor.py", r'^__version__ = "[^"]+"', f'__version__ = "{new}"')
sub_once("README.md", r'alt="Version [^"]+" src="https://img\.shields\.io/badge/version-[^-"]+-0E6E63"',
         f'alt="Version {new}" src="https://img.shields.io/badge/version-{new}-0E6E63"')

cl = root / "CHANGELOG.md"
text = cl.read_text(encoding="utf-8")
if f"## [{new}]" in text:
    print(f"CHANGELOG.md already has a [{new}] section - left alone")
else:
    m = re.search(r"^## \[Unreleased\][^\n]*\n(.*?)(?=^## \[|^\[[^\]]+\]: )", text, flags=re.S | re.M)
    if not m or not m.group(1).strip():
        print("WARNING: '## [Unreleased]' in CHANGELOG.md is empty - add release notes "
              f"under it, then add a '## [{new}] - date' heading above them (the release "
              "will fail without notes for this version).")
    else:
        today = datetime.date.today().isoformat()
        text = text.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{new}] - {today}", 1)
        # links at the bottom
        prev = re.search(r"^\[Unreleased\]: (\S+)/compare/v([\d.]+)\.\.\.HEAD", text, flags=re.M)
        if prev:
            base, old = prev.group(1), prev.group(2)
            text = re.sub(r"^\[Unreleased\]: .*$",
                          f"[Unreleased]: {base}/compare/v{new}...HEAD\n"
                          f"[{new}]: {base}/compare/v{old}...v{new}",
                          text, count=1, flags=re.M)
        cl.write_bytes(text.encode("utf-8"))
        print(f"CHANGELOG.md: Unreleased notes moved to [{new}] - {today}")

print(f"\nNext: review the changes, commit, and push to main (GitHub Desktop) - "
      f"release v{new} is built automatically.")
