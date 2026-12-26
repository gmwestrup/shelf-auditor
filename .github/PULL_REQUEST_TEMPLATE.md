## What this changes

## Checklist
- [ ] `python tests/test_smoke.py` passes
- [ ] If I touched `shelf_auditor.py`, I made the same change in BOTH `docker/` and `windows/` (the test checks they are identical)
- [ ] Cleanup or matching change? I added a case to `tests/test_smoke.py` for the title or name that was wrong, and one that must NOT change
- [ ] A scan still writes nothing, and nothing is ticked for the user
- [ ] I added a line under `## [Unreleased]` in `CHANGELOG.md` (and did not bump the version)
- [ ] No personal paths, IPs, tokens or real library data in the diff
