# Security

## What this tool can change

Shelf Auditor changes four details of the books you select in
Audiobookshelf: **title, subtitle, authors and series**. It does this only
through the Audiobookshelf API (`PATCH /api/items/<id>/media`).

- **A scan writes nothing.** Changes are written only for items you tick,
  after you press *Apply selected changes* and confirm.
- **Only the details shown as changed are sent.** Audiobookshelf creates any
  author or series that doesn't exist yet, and removes one that has no books
  left (an author with a photo or description is kept).
- **Each book is read before and after writing.** The old values are stored
  first; if that fails, nothing is changed.
- **It never touches your files itself.** Audiobookshelf may update its own
  `metadata.json` files afterwards, depending on its settings.
- **Undo** puts those old values back, unless the book was changed again since.

The main risk is approving a wrong change, for example another book in the
same series that has a very similar title. A high match score is not proof.

## Reduce the risk

- Before a very large batch, make a backup in Audiobookshelf (**Settings >
  Backups**).
- Start with 25 items, and read each row before you tick it.
- Don't run another metadata tool, or a library match in Audiobookshelf, at
  the same time.

## The web page has no real login

Out of the box, anyone who can reach the port can open the page. **If you saved
your connection, they can also use it** to scan, change and undo. They can't
read the key itself. They can also make the app send requests to an address they
choose, though never with your saved key.

- Run it on your own PC or home network only. **Never port-forward it** or
  expose it to the internet.
- **On a shared network, set `DASHBOARD_PASSWORD`** or don't save the
  connection. It makes the app refuse requests without that password.
  It is a simple shared password sent over plain HTTP, with no limit on
  attempts, so it is not enough for the internet.
- Requests from other websites open in your browser are refused.
- The Windows edition listens on `127.0.0.1` (this PC only). The Docker
  edition listens on all addresses so your network can reach it.

## Your API token

With **Remember this connection** ticked, the key is saved where Shelf Auditor
runs, in `settings.json`, together with any keys for online sources:

- Windows: `%APPDATA%\ShelfAuditor`
- Docker: the `/config` volume

The file is **not encrypted**. Anyone who can read that folder can read the
keys, so don't share it or include it in public backups. A saved key is never
sent back to the browser, only goes to the address it was saved with, and is
never logged. **Forget saved key** deletes it.

Untick the box and the key stays in the browser tab only. Either way, on a plain
`http://` network it travels unencrypted. Use a separate API key if your
Audiobookshelf version has them, so you can delete just that one.

The undo history (`history.db` in the same folder) holds titles and authors from
your library, but no keys.

## What leaves your network

- With the online check on, the **title and first author** of each book are
  sent to the sources you switched on, one after another until there is a
  near-exact match. Open Library gets the title only. Hardcover and Google also
  get the key you entered for them. Untick the online check to send nothing.
- Your browser loads two fonts from Google Fonts when the page opens.

Nothing else is sent, and there is no telemetry.

## Reporting a vulnerability

Please use GitHub's private reporting: **Security > Report a vulnerability**
on this repository. Include what you found and how to reproduce it. Please
don't open a public issue for security problems.
