# Changelog

All notable changes to this project are documented here.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Separate `docker/` and `windows/` editions running the same
  `shelf_auditor.py`, byte for byte.
- Windows launcher `ShelfAuditor.pyw` with a small status window, plus
  `install-requirements.bat` and `create-desktop-shortcut.bat`.
- `docker-compose.host.yml` for a NAS where the page can't be reached.
- Automated releases: bumping the version and pushing to `main` tests the
  app, builds the zips, publishes the release and starts the Docker image.
  `tools/bump_version.py` updates every version spot. See
  [RELEASING.md](RELEASING.md).
- `CONTRIBUTING.md`, `SECURITY.md`, a pull request template and issue
  templates.

### Changed

- The app is served by `waitress` instead of Flask's development server.
- The Portainer stack uses host networking.

### Removed

- `Start Shelf Auditor.bat`, replaced by `windows/ShelfAuditor.pyw`.

## [1.2.0] - 2026-12-24

### Added

- Logo and icon, and the version number in the browser tab and page heading.
- Portainer stack and automatic tests.

### Changed

- The program file is `shelf_auditor.py` (was `abs_metadata_cleaner.py`).
- Author initials are written "J. K. Rowling", whichever way the source
  spells them.

### Fixed

- A number that belongs to the title was taken for a series number, so
  "Fahrenheit 451: A Novel" became "A Novel", book 51 of "Fahrenheit 4".
- A change of capitals alone in an author's name was not shown in the
  comparison.
- The names on the result tabs were white on white.

## [1.1.0] - 2026-09-01

### Added

- Stop button, filter box, subtitle switch and CSV report.
- Optional dashboard password.

### Changed

- Online lookups are remembered until restart and spaced out.
- Series numbers are tidied ("03" becomes 3).
- Podcast libraries are skipped.

### Fixed

- Authors and series are sent by name only, so Audiobookshelf matches or
  creates them reliably.

[Unreleased]: https://github.com/gmwestrup/shelf-auditor/compare/v1.2.0...HEAD
[1.2.0]: https://github.com/gmwestrup/shelf-auditor/releases/tag/v1.2.0
[1.1.0]: https://github.com/gmwestrup/shelf-auditor/commit/2028cee0ba226ef035b93c03042e6ad7577d0ba8
