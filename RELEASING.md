# Releasing

Releases are automatic. Bump the version, push to `main`, and GitHub
Actions builds and publishes the release (and creates the `vX.Y.Z` tag
itself). Don't create tags by hand: a tag without a release makes the
workflow skip that version.

Each release has these files attached:

- `ShelfAuditor-vX.Y.Z.exe` - Windows, nothing to install
- `shelf-auditor-windows-vX.Y.Z.zip` - the Windows edition for Python
- `shelf-auditor-docker-vX.Y.Z.zip` - the Docker / NAS edition
- `shelf-auditor-vX.Y.Z.zip` - the whole project

Each zip opens into a folder named `shelf-auditor`. The release notes come
from the matching `CHANGELOG.md` section, and the Docker image is published
as `ghcr.io/gmwestrup/shelf-auditor:X.Y.Z`.

## Steps (GitHub Desktop)

1. Add your notes under `## [Unreleased]` in `CHANGELOG.md`.
2. In GitHub Desktop, choose **Repository > Open in Command Prompt** and run:

   ```
   python tools/bump_version.py X.Y.Z
   ```

   Patch (`1.2.1`) for fixes, minor (`1.3.0`) for new features, major
   (`2.0.0`) for breaking changes. It updates `docker/shelf_auditor.py`,
   `windows/shelf_auditor.py` and the README badge, moves the Unreleased
   notes into a new dated section, and fixes the links at the bottom.
3. Review the changes in GitHub Desktop, **Commit to main** (for example
   "Release 1.3.0"), then **Push origin**.
4. Open the **Actions** tab on github.com. When *Release* and then
   *Publish Docker image* are green, the release is under **Releases**.

## What the workflow checks

- Both editions and the README badge have the same `X.Y.Z` version
- `tests/test_smoke.py` passes (this includes: both editions identical)
- `CHANGELOG.md` has a section for that version (no notes, no release)
- The exe builds on Windows, starts, and serves the page

If release or tag `vX.Y.Z` already exists the workflow does nothing, so
ordinary pushes are safe. You can also run it from
**Actions > Release > Run workflow**.

The separate *CI* workflow runs the tests on Python 3.10 and 3.12 for every
push and pull request.

## One-time settings on github.com

- **Settings > Actions > General > Workflow permissions**: choose **Read and
  write permissions**, then **Save**.
- After the first Docker run: your profile > **Packages** > `shelf-auditor` >
  **Package settings** > change the visibility to **Public**, so a NAS can
  pull the image without signing in.

## If a run fails

- **Before "Create the release":** nothing was published. Fix the cause
  (usually a missing changelog section or a version mismatch), commit and
  push. If the fix doesn't touch a version file, use
  **Actions > Release > Run workflow**.
- **403 creating the release:** fix *Workflow permissions* (above), then
  **Re-run all jobs**.
- **"Tag exists but has no release":** on github.com open **Code > Tags**,
  delete that tag, and run the workflow again.
- **Release made, but no versioned Docker image:** open
  **Actions > Publish Docker image > Run workflow** and choose the tag
  `vX.Y.Z` under *Use workflow from*.
