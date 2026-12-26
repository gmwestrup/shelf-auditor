# Contributing

Thanks for looking at this. The cleanup rules in Shelf Auditor come from
real, messy audiobook libraries, and that is the most valuable kind of
contribution it can get.

## The single most useful thing you can do

Open an issue with **a real (anonymized) title or author the tool gets
wrong**. Concretely:

1. The value exactly as Audiobookshelf has it (change private details if you
   must, but keep the *shape*: numbers, brackets, dashes, colons, initials,
   comma order)
2. What the tool proposed, with the tab, source and match score
3. What it should have proposed

## Code contributions

- The whole app is one file, `shelf_auditor.py`: `clean_title` and
  `clean_authors` (cleanup rules), the `*_lookup` functions and `SOURCES` and
  `_score_candidate` (online matching), `build_proposal` (what is proposed
  and in which tab), `apply_one` and `undo_one`, the `/api/...` routes, and `PAGE` (the browser page).
- **The copies in `docker/` and `windows/` must stay byte-identical.** Make
  the change once and copy the file to the other folder.
- Add a case to `tests/test_smoke.py` for any rule or matching change: the
  value that was wrong, plus one that must *not* change. It uses plain
  asserts and needs no internet:

  ```
  pip install -r requirements.txt
  python tests/test_smoke.py
  ```

- Add a line under `## [Unreleased]` in `CHANGELOG.md`. Don't bump the
  version in a PR (see [RELEASING.md](RELEASING.md)).

## Hard invariants

A contribution must never break these:

- **A scan writes nothing.** Only `/api/apply` changes anything, only for
  the items it is given, after the user ticks them and confirms.
- **Nothing is ticked for the user.**
- **Files are never touched.** No moving, renaming, tagging or deleting. The
  app changes details through the Audiobookshelf API and nothing else.
- **Only title, subtitle, authors and series are written**, and only the ones
  shown as changed.
- **Old values are stored before anything is written**, and undo never
  overwrites a newer change.
- **An online match below 86% never supplies values.** It only marks the
  item for review.
- **Keys are never logged, sent back to the browser, or sent to any address
  other than their own.** They are saved only when the user asks.

## What NOT to send

- Anything that applies changes automatically or on a schedule
- File or folder operations, or direct access to Audiobookshelf's database
- Looser match limits without test cases that show it is safe
- Real library data, server addresses, tokens or personal paths in the diff

## Questions / ideas

Open an issue. A short description of the real cleanup problem is more
useful than a spec.
