<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
  <img src="docs/images/logo.svg" alt="Shelf Auditor" width="520">
</picture>

Checks and tidies the titles, subtitles, authors and series in your [Audiobookshelf](https://www.audiobookshelf.org/) library, in your web browser. You see every change before anything is written.

![Proposed changes, old and new side by side](docs/images/dashboard.png)

- **Tidies names:** "Sanderson, Brandon" becomes "Brandon Sanderson", "J.K. Rowling" becomes "J. K. Rowling", and "(Unabridged)", "[Audiobook]" and narrator credits go
- **Puts the series where it belongs:** "Dresden Files 03 - Grave Peril" becomes *Grave Peril*, Dresden Files, book 3
- **Checks online:** Audible, then Google Books, then Open Library, with a match score on each result
- **Shows you first:** results are sorted into Verified fixes, Needs review, Rule cleanups and Already clean. Nothing is ticked for you
- **Leaves your files alone:** it changes details in Audiobookshelf only, and never moves or renames files

There is no undo inside Shelf Auditor. Before a large batch, make a backup in Audiobookshelf (**Settings > Backups**) and use **Export CSV report** to keep a list of the old values.

## Start it on Windows
1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/). Tick "Add Python to PATH".
2. Download this repository and unzip it.
3. Double-click `Start Shelf Auditor.bat`. Your browser opens.

For a desktop shortcut with the icon, right-click the `.bat` file, create a shortcut, then **Properties > Change Icon** and choose `docs\images\icon.ico`.

## Start it in Docker
```bash
git clone https://github.com/gmwestrup/shelf-auditor.git
cd shelf-auditor
docker compose up -d --build
```
Then open `http://YOUR-SERVER:8710`. For Portainer, paste `docker-compose.portainer.yml` into a new stack.

## Use it
1. Enter your Audiobookshelf address and an admin API key or token.
2. Choose a library. Try 25 items first.
3. Look through the tabs, tick what you agree with, and press **Apply selected changes**.

| Setting | What it does |
|---|---|
| `DASHBOARD_PASSWORD` | Asks for this password in the Connect panel. Recommended if others share your network |
| `PORT` | The port, normally 8710 |

It is made for a home network. Don't open it to the internet.

## Tests
```bash
python tests/test_shelf_auditor.py
```

MIT License. Not affiliated with Audiobookshelf.
