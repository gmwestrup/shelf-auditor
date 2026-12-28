<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg">
    <img src="docs/brand/logo.svg" alt="Shelf Auditor" width="560">
  </picture>
</p>

# Shelf Auditor

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-0E6E63"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-19231F">
  <img alt="Docker ready" src="https://img.shields.io/badge/docker-ready-19231F">
  <img alt="Windows" src="https://img.shields.io/badge/windows-supported-19231F">
  <img alt="Status: beta" src="https://img.shields.io/badge/status-beta-A96A00">
  <img alt="Version 1.3.0" src="https://img.shields.io/badge/version-1.3.0-0E6E63">
</p>

Checks and tidies the titles, subtitles, authors and series in your
[Audiobookshelf](https://www.audiobookshelf.org/) library, in your browser.
You see every change next to the old value, nothing is written until you
approve it, and every change can be undone.

![Connect, scan, review, apply: only the last step writes to Audiobookshelf](assets/workflow.svg)

## What it does

- **Tidies names:** `Sanderson, Brandon` becomes `Brandon Sanderson`,
  `J.K. Rowling` becomes `J. K. Rowling`, and joined authors are split
- **Clears clutter:** `(Unabridged)`, `[Audiobook]`, `[MP3]`, `(2019)` and
  "narrated by" notes are taken out of titles
- **Puts the series where it belongs:** `Dresden Files 03 - Grave Peril`
  becomes *Grave Peril*, with *Dresden Files* #3 in the series field
- **Checks online:** Audible, Hardcover, Google Books and Open Library, with a
  match score on each result
- **Shows everything as Author / Series / Title**
- **Undo:** put back a whole group of changes or a single book, even weeks later
- **Remembers** your server, API key and online sources
- **Your colors:** eight themes, or pick your own five colors
- **Leaves your files alone:** it changes details in Audiobookshelf only, and
  never moves, renames or tags files

![Results: old values struck out, new values underlined, with source and match score](assets/dashboard.svg)

*Illustration with sample books.*

## Two editions, one program

| | Windows | Docker / NAS |
|---|---|---|
| Where it runs | your PC | your NAS or server |
| Opens at | `http://127.0.0.1:8710` | `http://<host-ip>:8710` |
| Setup | one `.exe`, nothing to install | a Portainer stack or `docker compose` |

Both run the same `shelf_auditor.py`. Your library can be anywhere: the app
only needs to reach your Audiobookshelf server.

## Install

**Windows:** download `ShelfAuditor-v….exe` from
[Releases](https://github.com/gmwestrup/shelf-auditor/releases) and
double-click it. The exe isn't signed, so Windows may warn you the first time:
choose **More info > Run anyway**. To run it with Python instead, see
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
   account. It is remembered unless you untick the box.
2. Optional: open **Online sources**, add your free keys, and press **Save and
   test**.
3. Choose a library, set **Max items** to 25 for a first try, and press
   **Scan library**.
4. Look through the tabs:

   | Tab | Meaning |
   |---|---|
   | Verified fixes | An online match of 86% or more. Its values are used |
   | Needs review | An online match of 75–85%. Only the cleanup rules are used, not the online values |
   | Rule cleanups | No online match. Only the cleanup rules are used |
   | Already clean | Nothing to change |
   | Errors | The item could not be read |

5. Tick what you agree with, press **Apply selected changes**, and confirm.
6. Changed your mind? Press **Undo these changes**, or open **History & undo**
   at any time.

### Online sources

| Source | Key | Notes |
|---|---|---|
| Audible | none | Best for audiobooks. Choose your country's store |
| Hardcover | free token, required | Good for series. From [hardcover.app/account/api](https://hardcover.app/account/api) |
| Google Books | free key, recommended | Without a key Google allows very few questions a day. [Enable the Books API](https://console.cloud.google.com/apis/library/books.googleapis.com), then **Credentials > Create credentials > API key** |
| Open Library | none | No series |

If a source stops answering during a scan, the page says so.

## Safety

- **Undo** puts the old title, subtitle, authors and series back. A book that
  was changed again since then is left alone. For a very large batch, an
  Audiobookshelf backup (**Settings > Backups**) is still a good idea.
- **Read the row, not only the score.** Two books in one series can have
  nearly the same title. If the right book isn't found online, its neighbour
  can score above 86%.
- **Home network only.** Never port-forward it. Set `DASHBOARD_PASSWORD` if
  others share your network: with a saved connection, anyone who can open the
  page can change your library.
- With the online check on, titles and author names are sent to the
  sources you have switched on. Untick it to keep them private.

Details are in [SECURITY.md](SECURITY.md).

## How matching works

1. The cleanup rules run on the title and authors.
2. The cleaned title and first author are looked up on Audible. If nothing
   scores 95% or more, Hardcover, Google Books and Open Library are asked in
   turn.
3. Each result is scored: 60% for how alike the titles are, 40% for the
   author. The best one wins.
4. At 86% or more, its title, subtitle, authors and series are proposed.
   Existing series are kept. Author names then go through the same rules, so
   initials stay in one style.
5. Answers are remembered until the app restarts or you change the sources, so
   a second scan is faster.

## Known limitations

- A title like `Catch 22 - Heller` is read as series, number, title.
- Splitting `Title: Subtitle` doesn't suit every library. Untick it if your
  titles are meant to have colons.
- Audiobookshelf ignores a change of capitals alone in an author's name
  ("STEPHEN KING"). Shelf Auditor says so; rename the author in Audiobookshelf.
- It doesn't rename folders. Audiobookshelf keeps your files where they are.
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
