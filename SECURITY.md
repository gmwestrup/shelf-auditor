# Security

## What this tool can change

Shelf Auditor changes four details of the books you select in
Audiobookshelf: **title, subtitle, authors and series**. It does this only
through the Audiobookshelf API (`PATCH /api/items/<id>/media`).

- **A scan writes nothing.** Changes are written only for items you tick,
  after you press *Apply selected changes* and confirm.
- **All four details are sent for each selected item**, including the ones
  that stay the same. Audiobookshelf creates any author or series that
  doesn't exist yet.
- **It never touches your files itself.** Audiobookshelf may update its own
  `metadata.json` files afterwards, depending on its settings.
- **There is no undo in Shelf Auditor.**

The main risk is approving a wrong change, for example another book in the
same series that has a very similar title. A high match score is not proof.

## Reduce the risk

- Make a backup in Audiobookshelf first (**Settings > Backups**).
- Press **Export CSV report** before you apply. It lists the old and new
  values of everything scanned.
- Start with 25 items, and read each row before you tick it.
- Don't run another metadata tool, or a library match in Audiobookshelf, at
  the same time.

## The web page has no real login

Out of the box, anyone who can reach the port can open the page. They still
need an Audiobookshelf API token to see or change a library, but they can
make the app send requests to an address they choose.

- Run it on your own PC or home network only. **Never port-forward it** or
  expose it to the internet.
- `DASHBOARD_PASSWORD` makes the app refuse requests without that password.
  It is a simple shared password sent over plain HTTP, with no limit on
  attempts, so it is not enough for the internet.
- The Windows edition listens on `127.0.0.1` (this PC only). The Docker
  edition listens on all addresses so your network can reach it.

## Your API token

You type it into the page. It stays in that browser tab, passes through
Shelf Auditor with each request, and goes to the server address you entered.
It is not saved. On a plain `http://` network it travels unencrypted. Use a
separate API key if your Audiobookshelf version has them, and delete it when
you are done.

## What leaves your network

- With the online check on, the **title and first author** of each book are
  sent to Audible, and to Google Books and Open Library when Audible has no
  near-exact match. Open Library gets the title only. Untick the online check
  to send nothing.
- Your browser loads two fonts from Google Fonts when the page opens.

Nothing else is sent, and there is no telemetry.

## Reporting a vulnerability

Please use GitHub's private reporting: **Security > Report a vulnerability**
on this repository. Include what you found and how to reproduce it. Please
don't open a public issue for security problems.
