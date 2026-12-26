<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg">
    <img src="docs/brand/logo.svg" alt="Shelf Auditor" width="560">
  </picture>
</p>

# Shelf Auditor

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-0E6E63"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-19231F">
  <img alt="Docker ready" src="https://img.shields.io/badge/docker-ready-19231F">
  <img alt="Windows" src="https://img.shields.io/badge/windows-supported-19231F">
  <img alt="Status: beta" src="https://img.shields.io/badge/status-beta-A96A00">
  <img alt="Version 1.2.0" src="https://img.shields.io/badge/version-1.2.0-0E6E63">
</p>

Checks and tidies the titles, subtitles, authors and series in your
[Audiobookshelf](https://www.audiobookshelf.org/) library, in your browser.
You see every change next to the old value, and nothing is written until you
approve it.

![Connect, scan, review, apply: only the last step writes to Audiobookshelf](assets/workflow.svg)

## What it does

- **Tidies names:** `Sanderson, Brandon` becomes `Brandon Sanderson`,
  `J.K. Rowling` becomes `J. K. Rowling`, and joined authors are split
- **Clears clutter:** `(Unabridged)`, `[Audiobook]`, `[MP3]`, `(2019)` and
  "narrated by" notes are taken out of titles
- **Puts the series where it belongs:** `Dresden Files 03 - Grave Peril`
  becomes *Grave Peril*, with *Dresden Files* #3 in the series field
- **Checks online:** Audible, then Google Books, then Open Library, with a
  match score on each result
- **Leaves your files alone:** it changes details in Audiobookshelf only, and
  never moves, renames or tags files

![Results: old values struck out, new values underlined, with source and match score](assets/dashboard.svg)

*Illustration with sample books.*

## Two editions, one program

| | Windows | Docker / NAS |
|---|---|---|
| Where it runs | your PC | your NAS or server |
| Opens at | `http://127.0.0.1:8710` | `http://<host-ip>:8710` |
| Setup | Python and one `.bat` file | a Portainer stack or `docker compose` |

Both run the same `shelf_auditor.py`. Your library can be anywhere: the app
only needs to reach your Audiobookshelf server.

## Install

**Windows:** download `shelf-auditor-windows-v….zip` from
[Releases](https://github.com/gmwestrup/shelf-auditor/releases) and unzip it.
Double-click `install-requirements.bat` once, then `ShelfAuditor.pyw`. More in
[`windows/README.md`](windows/README.md).

**Portainer:** paste [`docker/portainer-stack.yml`](docker/portainer-stack.yml)
into a new stack.

**Docker from source:**

```bash
git clone https://github.com/gmwestrup/shelf-auditor.git
cd shelf-auditor/docker
docker compose up -d --build
```

More in [`docker/README.md`](docker/README.md).

**Without either:**

```bash
pip install -r requirements.txt
python docker/shelf_auditor.py
```

## Usage

1. Enter your Audiobookshelf address and an API key or token from an admin
   account.
2. Choose a library, set **Max items** to 25 for a first try, and press
   **Scan library**.
3. Look through the tabs:

   | Tab | Meaning |
   |---|---|
   | Verified fixes | An online match of 86% or more. Its values are used |
   | Needs review | An online match of 75–85%. Only the cleanup rules are used, not the online values |
   | Rule cleanups | No online match. Only the cleanup rules are used |
   | Already clean | Nothing to change |
   | Errors | The item could not be read |

4. Press **Export CSV report** to keep a list of the old values.
5. Tick what you agree with, press **Apply selected changes**, and confirm.

## Safety

- **Back up first:** Audiobookshelf > **Settings > Backups**. Shelf Auditor
  has no undo.
- **Read the row, not only the score.** Two books in one series can have
  nearly the same title. If the right book isn't found online, its neighbour
  can score above 86%.
- **Home network only.** Never port-forward it. Set `DASHBOARD_PASSWORD` if
  others share your network.
- With the online check on, titles and author names are sent to Audible,
  Google Books and Open Library. Untick it to keep them private.

Details are in [SECURITY.md](SECURITY.md).

## How matching works

1. The cleanup rules run on the title and authors.
2. The cleaned title and first author are looked up on Audible. If nothing
   scores 95% or more, Google Books and then Open Library are asked too.
3. Each result is scored: 60% for how alike the titles are, 40% for the
   author. The best one wins.
4. At 86% or more, its title, subtitle, authors and series are proposed.
   Existing series are kept. Author names then go through the same rules, so
   initials stay in one style.
5. Answers are remembered until the app restarts, so a second scan is faster.

## Known limitations

- A title like `Catch 22 - Heller` is read as series, number, title.
- Splitting `Title: Subtitle` doesn't suit every library. Untick it if your
  titles are meant to have colons.
- Podcast libraries are not supported.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) (the most useful contribution is a
real, anonymized title or author the tool gets wrong) and
[SECURITY.md](SECURITY.md) for what the tool writes and how to report a
vulnerability.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for the history of changes, and
[RELEASING.md](RELEASING.md) for how releases are made.

## License

MIT, see [LICENSE](LICENSE). Not affiliated with Audiobookshelf or Audible.
