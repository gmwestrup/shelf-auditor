#!/usr/bin/env python3
"""
Shelf Auditor
=============
A web dashboard that scans your Audiobookshelf library, checks every title and
author against Audible, Hardcover, Google Books and Open Library, tidies them up, and
shows you each proposed change. Nothing is written to your server until you
review and click Apply, and every applied change can be undone. Your audiobook
files are never touched.

    pip install flask requests waitress
    python shelf_auditor.py               ->  http://localhost:8710

The copies in docker/ and windows/ are byte-identical (tests/test_smoke.py checks).

Settings (environment): HOST, PORT, DASHBOARD_PASSWORD, DATA_DIR
DATA_DIR holds the saved connection and online sources (settings.json) and the undo history
(history.db). Default: %APPDATA%\\ShelfAuditor on Windows, else ~/.shelf-auditor.
"""

import os
import re
import json
import hmac
import time
import difflib
import sqlite3
import datetime
import threading
import contextlib
import concurrent.futures
from urllib.parse import quote

import requests
from flask import Flask, request, jsonify, Response

__version__ = "1.3.0"

app = Flask(__name__)
HTTP_TIMEOUT = 12

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": f"ShelfAuditor/{__version__}"})
DASH_KEY = os.environ.get("DASHBOARD_PASSWORD", "")
VERIFY_CACHE = {}
LOOPBACK_ONLY = False      # the launcher sets this: then only this PC's own addresses are answered
WRITE_LOCK = threading.Lock()
SETTINGS_LOCK = threading.Lock()


class UserError(Exception):
    """A problem worth showing to the user as it is."""


@app.before_request
def _gate():
    if LOOPBACK_ONLY and request.host.rsplit(":", 1)[0] not in ("localhost", "127.0.0.1"):
        return jsonify({"ok": False, "error": "Open this page as http://localhost"}), 403
    if not request.path.startswith("/api/"):
        return None
    # Browsers don't let another website add this header, so a page you happen to
    # visit can't use your saved connection behind your back.
    if request.headers.get("X-Shelf-Auditor") != "1":
        return jsonify({"ok": False, "error": "Request refused"}), 403
    # Optional protection for shared networks: DASHBOARD_PASSWORD
    if DASH_KEY and not hmac.compare_digest(request.headers.get("X-Dash-Key", "").encode(), DASH_KEY.encode()):
        return jsonify({"ok": False, "needPassword": True,
                        "error": "Dashboard password required or incorrect"}), 401
    return None


@app.errorhandler(Exception)
def _error(e):
    if not request.path.startswith("/api/"):
        return getattr(e, "description", "Not found"), getattr(e, "code", 500)
    return jsonify({"ok": False, "error": explain(e)}), 400


def explain(e):
    """An error in plain words. Never contains the API key."""
    if isinstance(e, UserError):
        return str(e)
    if isinstance(e, requests.HTTPError) and e.response is not None:
        return {401: "Audiobookshelf refused the API key. It may be wrong, expired or deleted.",
                403: "This Audiobookshelf account isn't allowed to do that.",
                404: "Not found in Audiobookshelf."}.get(
                    e.response.status_code, f"Audiobookshelf answered with error {e.response.status_code}.")
    if isinstance(e, requests.Timeout):
        return "Audiobookshelf took too long to answer."
    if isinstance(e, requests.ConnectionError):
        return "Could not reach Audiobookshelf at that address."
    return f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# Saved connection and undo history
# ---------------------------------------------------------------------------

def _default_data_dir():
    if os.environ.get("DATA_DIR"):
        return os.environ["DATA_DIR"]
    if os.name == "nt" and os.environ.get("APPDATA"):
        return os.path.join(os.environ["APPDATA"], "ShelfAuditor")
    return os.path.join(os.path.expanduser("~"), ".shelf-auditor")


DATA_DIR = _default_data_dir()


def _data_path(name):
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, name)


def load_settings():
    try:
        with open(os.path.join(DATA_DIR, "settings.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes):
    """Merge changes into settings.json; a value of None removes that entry."""
    with SETTINGS_LOCK:
        d = {k: v for k, v in {**load_settings(), **changes}.items() if v is not None}
        try:
            path = _data_path("settings.json")
            fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # this user only
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=1)
            os.replace(path + ".tmp", path)
        except OSError as e:
            raise UserError(f"The settings in {DATA_DIR} can't be written. ({e})")


def saved_connection():
    d = load_settings()
    return {"url": d["url"], "token": d["token"]} if d.get("url") and d.get("token") else {}


def connection(d):
    """(address, key) for this request. The saved key is only ever sent to the
    address it was saved with, and is never given back to the browser."""
    url = (d.get("url") or "").strip().rstrip("/")
    token = (d.get("token") or "").strip()
    if token:
        if not re.match(r"https?://", url):
            raise UserError("The server address must start with http:// or https://")
        return url, token
    saved = saved_connection()
    if not saved:
        raise UserError("Enter the server address and an API key.")
    if url and url != saved["url"]:
        raise UserError("That isn't the saved address. Enter the API key for it.")
    return saved["url"], saved["token"]


@contextlib.contextmanager
def history():
    try:
        db = sqlite3.connect(_data_path("history.db"), timeout=15)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS batches (id INTEGER PRIMARY KEY, created TEXT, server TEXT);
            CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, batch_id INTEGER, item_id TEXT,
                fields TEXT, before TEXT, after TEXT, state TEXT);
            CREATE INDEX IF NOT EXISTS changes_batch ON changes (batch_id);""")
    except (OSError, sqlite3.Error) as e:
        raise UserError(f"The undo history in {DATA_DIR} can't be written, so nothing was changed. ({e})")
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Normalization / cleanup rules (applied even without an external match)
# ---------------------------------------------------------------------------

TITLE_JUNK_PATTERNS = [
    r"\s*[\(\[]\s*unabridged\s*[\)\]]",
    r"\s*[\(\[]\s*abridged\s*[\)\]]",
    r"\s*[\(\[]\s*audio\s*book\s*[\)\]]",
    r"\s*[\(\[]\s*audiobook\s*[\)\]]",
    r"\s*[\(\[]\s*(?:m4b|mp3|flac|aac)\s*[\)\]]",
    r"\s*[\(\[]\s*\d{2,3}\s*kbps\s*[\)\]]",
    r"\s*[\(\[]\s*(?:retail|web|libgen|graphic audio)\s*[\)\]]",
    r"\s*-\s*(?:m4b|mp3|flac)\s*$",
    r"\s*[\(\[]\s*\d{4}\s*[\)\]]\s*$",          # trailing (2019)
    r"\s*[\(\[][^)\]]*(?:read by|narrated by)[^)\]]*[\)\]]",
]

# "Title (Series Name, Book 3)" / "Title (Series Name #3)" / "Title (Series Name Book 3)"
SERIES_IN_TITLE = re.compile(
    r"^(?P<title>.+?)\s*[\(\[]\s*(?P<series>[^()\[\]#]+?)"
    r"(?:,)?\s*(?:book|bk\.?|#|no\.?|vol\.?|volume)\s*(?P<seq>\d+(?:\.\d+)?)\s*[\)\]]\s*$",
    re.IGNORECASE,
)
# "Series Name 03 - Title" / "Series Name #3: Title" / "Series Name Book 3: Title"
# A bare number followed by a colon is left alone: "Fahrenheit 451: A Novel"
SERIES_PREFIX = re.compile(
    r"^(?P<series>[A-Za-z][^:#]{1,60}?)"
    r"(?:(?:\s*#\s*|,?\s+book\s+)(?P<seq>\d{1,2}(?:\.\d)?)\s*[-:\u2013]"
    r"|\s+(?P<seq2>\d{1,2}(?:\.\d)?)\s+[-\u2013])\s*(?P<title>\S.+)$",
    re.IGNORECASE,
)

AUTHOR_STRIP_PATTERNS = [
    r"\s*[\(\[][^)\]]*(?:narrator|narrated|translator|translated|editor|foreword|introduction|illustrator)[^)\]]*[\)\]]",
    r"\s*[-\u2013]\s*(?:narrator|translator|editor)\s*$",
    r"\s*\b(?:ph\.?d\.?|m\.?d\.?|esq\.?)\s*$",
]

NAME_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "phd", "md"}
AUTHOR_SPLIT = re.compile(r"\s*(?:;|&|\band\b|\bwith\b|/)\s*", re.IGNORECASE)

SMALL_WORDS = {"a", "an", "the", "and", "but", "or", "nor", "for", "of",
               "on", "in", "to", "at", "by", "vs", "via", "as"}


def _collapse_ws(s):
    return re.sub(r"\s+", " ", s or "").strip()


def smart_title_case(s):
    """Title-case only strings that are ALL CAPS or all lowercase; leave
    intentional casing (McCarthy, iRobot, LotR) alone."""
    if not s or (s != s.upper() and s != s.lower()):
        return s
    words = s.lower().split()
    out = []
    for i, w in enumerate(words):
        if 0 < i < len(words) - 1 and w in SMALL_WORDS:
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def clean_title(raw, split_subtitle=True):
    """Returns (title, subtitle_extracted, series_name, series_seq)."""
    t = _collapse_ws(raw)
    series_name, series_seq = None, None

    for pat in TITLE_JUNK_PATTERNS:
        t = re.sub(pat, "", t, flags=re.IGNORECASE)
    t = _collapse_ws(t)

    m = SERIES_IN_TITLE.match(t)
    if m:
        t = _collapse_ws(m.group("title"))
        series_name = _collapse_ws(m.group("series"))
        series_seq = m.group("seq")
    else:
        m = SERIES_PREFIX.match(t)
        if m and len(m.group("title")) > 2:
            t = _collapse_ws(m.group("title"))
            series_name = _collapse_ws(m.group("series"))
            series_seq = m.group("seq") or m.group("seq2")

    t = _collapse_ws(t.strip(" -\u2013:"))

    subtitle = None
    if split_subtitle and ": " in t:
        head, tail = t.split(": ", 1)
        # Only split into subtitle when the tail looks like a real subtitle
        if len(head) >= 3 and len(tail) >= 8 and not tail[:1].isdigit():
            t, subtitle = head, tail

    if series_seq:
        series_seq = series_seq.lstrip("0") or "0"

    return smart_title_case(t), (smart_title_case(subtitle) if subtitle else None), series_name, series_seq


def flip_last_first(name):
    """'Sanderson, Brandon' -> 'Brandon Sanderson' (avoids 'Jr.' traps)."""
    if name.count(",") != 1:
        return name
    last, first = [p.strip() for p in name.split(",")]
    if not first or first.lower().rstrip(".") in NAME_SUFFIXES:
        return name
    if len(first.split()) > 3:  # probably not a name flip
        return name
    return f"{first} {last}"


def space_initials(name):
    """'J.K. Rowling' / 'J K Rowling' -> 'J. K. Rowling'."""
    name = re.sub(r"\b([A-Z])\.(?=[A-Z])", r"\1. ", name)
    return re.sub(r"\b([A-Z])(?=\s+\S)", r"\1.", name)


def clean_authors(raw_list):
    """Takes list of author-name strings; returns cleaned, deduped list."""
    out, seen = [], set()
    for raw in raw_list:
        s = _collapse_ws(raw)
        for pat in AUTHOR_STRIP_PATTERNS:
            s = re.sub(pat, "", s, flags=re.IGNORECASE)
        s = _collapse_ws(s)
        # A comma might be Last,First OR a multi-author list; flip first
        s = flip_last_first(s)
        for part in AUTHOR_SPLIT.split(s):
            part = _collapse_ws(part.strip(","))
            if not part:
                continue
            part = flip_last_first(part)
            part = re.sub(r"\b(\w)\.(?=\w\b)", r"\1. ", part)   # before the capitals are fixed
            part = space_initials(smart_title_case(part))
            key = _norm(part) or part.lower()
            if key not in seen:
                seen.add(key)
                out.append(part)
    return out


# ---------------------------------------------------------------------------
# External verification sources
# ---------------------------------------------------------------------------

def _norm(s):
    s = re.sub(r"[^a-z0-9 ]", "", (s or "").lower())
    return _collapse_ws(s)


def similarity(a, b):
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _score_candidate(cand, title, authors):
    ts = similarity(cand["title"], title)
    a_scores = [max((similarity(ca, a) for a in authors), default=0)
                for ca in cand["authors"]] or [0]
    return 0.6 * ts + 0.4 * max(a_scores)


class SourceProblem(Exception):
    """An online source refused or didn't answer. Never contains its key."""


AUDIBLE_REGIONS = {"us": ("United States", "com"), "uk": ("United Kingdom", "co.uk"), "ca": ("Canada", "ca"),
                   "au": ("Australia", "com.au"), "de": ("Germany", "de"), "fr": ("France", "fr"),
                   "it": ("Italy", "it"), "es": ("Spain", "es"), "in": ("India", "in"), "jp": ("Japan", "co.jp")}
SOURCE_LOCK = threading.Lock()
SOURCE_NEXT = {}        # source -> when it may be asked again (they limit how fast)
SOURCE_OFF = {}         # source -> (until, why) after it refused us


def ask(source, gap, method, url, **kw):
    with SOURCE_LOCK:
        start = max(time.time(), SOURCE_NEXT.get(source, 0))
        SOURCE_NEXT[source] = start + gap
    time.sleep(max(0, start - time.time()))
    try:
        r = SESSION.request(method, url, timeout=HTTP_TIMEOUT, **kw)
    except requests.RequestException:
        raise SourceProblem("no answer") from None
    if r.status_code >= 400:
        why = {400: "the key was refused", 401: "the key was refused", 403: "access refused (key or daily limit)",
               429: "too many requests, or the daily limit is used up"}.get(r.status_code, f"error {r.status_code}")
        raise SourceProblem(why)
    try:
        return r.json()
    except ValueError:
        raise SourceProblem("an answer that makes no sense") from None


def audible_lookup(title, authors, conf):
    tld = AUDIBLE_REGIONS.get(conf.get("region"), AUDIBLE_REGIONS["us"])[1]
    data = ask("audible", 0.15, "GET", f"https://api.audible.{tld}/1.0/catalog/products", params={
        "num_results": 6, "products_sort_by": "Relevance",
        "keywords": f"{title} {authors[0] if authors else ''}".strip(),
        "response_groups": "contributors,product_attrs,series"})
    return [{"title": p["title"], "subtitle": p.get("subtitle"),
             "authors": [a["name"] for a in p.get("authors") or [] if a.get("name")],
             "series": ({"name": p["series"][0].get("title"), "sequence": p["series"][0].get("sequence")}
                        if p.get("series") else None)}
            for p in data.get("products") or [] if p.get("title")]


HARDCOVER_QUERY = """query S($q: String!) {
  search(query: $q, query_type: "Book", per_page: 8, page: 1) { results } }"""


def hardcover_lookup(title, authors, conf):
    token = re.sub(r"(?i)^bearer\s+", "", conf.get("key", ""))
    data = ask("hardcover", 1.05, "POST", "https://api.hardcover.app/v1/graphql",      # 60 a minute
               headers={"Authorization": f"Bearer {token}"},
               json={"query": HARDCOVER_QUERY, "variables": {"q": f"{title} {authors[0] if authors else ''}".strip()}})
    if data.get("errors"):
        raise SourceProblem("the question or key was refused")
    results = ((data.get("data") or {}).get("search") or {}).get("results") or {}
    if isinstance(results, str):
        results = json.loads(results)
    cands = []
    for hit in results.get("hits", []) if isinstance(results, dict) else results:
        x = hit.get("document", hit)
        if not x.get("title"):
            continue
        fs = x.get("featured_series") or {}
        name = ((fs.get("series") or {}).get("name") or fs.get("name")) if isinstance(fs, dict) else str(fs)
        pos = x.get("featured_series_position")
        if pos is None and isinstance(fs, dict):
            pos = fs.get("position")
        if isinstance(pos, float) and pos.is_integer():
            pos = int(pos)
        cands.append({"title": x["title"], "subtitle": x.get("subtitle"), "authors": x.get("author_names") or [],
                      "series": {"name": name, "sequence": "" if pos is None else str(pos)} if name else None})
    return cands


def google_books_lookup(title, authors, conf):
    q = f'intitle:"{title}"' + (f' inauthor:"{authors[0]}"' if authors else "")
    params = {"q": q, "maxResults": 6}
    if conf.get("key"):
        params["key"] = conf["key"]
    data = ask("google", 0.25, "GET", "https://www.googleapis.com/books/v1/volumes", params=params)
    return [{"title": v["title"], "subtitle": v.get("subtitle"), "authors": v.get("authors") or [], "series": None}
            for v in (i.get("volumeInfo", {}) for i in data.get("items") or []) if v.get("title")]


def openlibrary_lookup(title, authors, conf):
    data = ask("openlibrary", 0.4, "GET", "https://openlibrary.org/search.json", params={
        "title": title, "limit": 6, "fields": "title,subtitle,author_name"})
    return [{"title": d["title"], "subtitle": d.get("subtitle"), "authors": d.get("author_name") or [], "series": None}
            for d in data.get("docs") or [] if d.get("title")]


# In the order they are asked. key: "none", "optional" or "required"
SOURCES = {
    "audible": {"name": "Audible", "fn": audible_lookup, "key": "none"},
    "hardcover": {"name": "Hardcover", "fn": hardcover_lookup, "key": "required"},
    "google": {"name": "Google Books", "fn": google_books_lookup, "key": "optional"},
    "openlibrary": {"name": "Open Library", "fn": openlibrary_lookup, "key": "none"},
}


def source_conf():
    saved = load_settings().get("sources") or {}
    return {k: {"on": True, "region": "us", "key": "", **(saved.get(k) or {})} for k in SOURCES}


def describe_sources():
    """For the page: everything except the keys themselves."""
    conf = source_conf()
    return [{"id": k, "name": s["name"], "needs": s["key"], "on": conf[k]["on"], "hasKey": bool(conf[k]["key"]),
             **({"region": conf[k]["region"], "regions": [[r, v[0]] for r, v in AUDIBLE_REGIONS.items()]}
                if k == "audible" else {})} for k, s in SOURCES.items()]


def active_sources():
    conf = source_conf()
    return [(k, s["name"], s["fn"], conf[k]) for k, s in SOURCES.items()
            if conf[k]["on"] and (s["key"] != "required" or conf[k]["key"])]


def verify_online(title, authors):
    """Returns (best_candidate, score) or (None, 0). Remembered until restart, so
    re-scans don't ask again, but only when every source that was asked answered."""
    key = (_norm(title), _norm(authors[0]) if authors else "")
    if key in VERIFY_CACHE:
        return VERIFY_CACHE[key]
    best, best_score, complete = None, 0.0, True
    for sid, name, fn, conf in active_sources():
        if SOURCE_OFF.get(sid, (0, ""))[0] > time.time():
            complete = False
            continue
        try:
            for cand in fn(title, authors, conf):
                sc = _score_candidate(cand, title, authors)
                if sc > best_score:
                    best, best_score = {**cand, "source": name}, sc
        except Exception as e:      # a source being down should not stop the scan
            complete = False
            SOURCE_OFF[sid] = (time.time() + (20 if str(e) == "no answer" else 600),
                               str(e) if isinstance(e, SourceProblem) else "an unexpected answer")
        if best_score >= 0.95:
            complete = True
            break
    if complete:
        VERIFY_CACHE[key] = (best, best_score)
    return best, best_score


# ---------------------------------------------------------------------------
# Proposal engine
# ---------------------------------------------------------------------------

def build_proposal(item, do_verify, split_subtitle=True):
    md = item.get("media", {}).get("metadata", {})

    if item.get("mediaType") == "podcast":
        cur = {"title": md.get("title") or "", "subtitle": "",
               "authors": [], "series": []}
        return {"id": item["id"], "band": "clean", "source": "skipped (podcast)",
                "confidence": None, "changes": [],
                "current": cur, "proposed": cur}

    cur_title = md.get("title") or ""
    cur_subtitle = md.get("subtitle") or ""
    cur_authors = [a.get("name", "") for a in md.get("authors", []) if a.get("name")]
    if not cur_authors and md.get("authorName"):
        cur_authors = [md["authorName"]]
    cur_series = [{"name": s.get("name"), "sequence": s.get("sequence")}
                  for s in md.get("series", []) if s.get("name")]

    # Pass 1: deterministic cleanup
    new_title, extracted_sub, series_name, series_seq = clean_title(cur_title, split_subtitle)
    new_subtitle = cur_subtitle or extracted_sub or ""
    new_authors = clean_authors(cur_authors) or cur_authors
    new_series = list(cur_series)
    if series_name and not any(_norm(s["name"]) == _norm(series_name) for s in new_series):
        new_series.append({"name": series_name, "sequence": series_seq})

    source, confidence = "rules", None

    # Pass 2: online verification
    if do_verify and new_title:
        cand, score = verify_online(new_title, new_authors)
        if cand and score >= 0.75:
            confidence = round(score, 2)
            source = cand["source"]
            if score >= 0.86:
                new_title = cand["title"]
                if cand.get("subtitle"):
                    new_subtitle = cand["subtitle"]
                if cand.get("authors"):
                    new_authors = clean_authors(cand["authors"])
                if cand.get("series") and cand["series"].get("name"):
                    cs = cand["series"]
                    if not any(_norm(s["name"]) == _norm(cs["name"]) for s in new_series):
                        new_series.append({"name": cs["name"],
                                           "sequence": str(cs.get("sequence") or "")})

    changes = {}
    if _collapse_ws(new_title) != _collapse_ws(cur_title):
        changes["title"] = True
    if _collapse_ws(new_subtitle) != _collapse_ws(cur_subtitle):
        changes["subtitle"] = True
    if new_authors != cur_authors:
        changes["authors"] = True
    if len(new_series) != len(cur_series):
        changes["series"] = True

    band = "clean"
    if changes:
        if source == "rules":
            band = "rules"
        elif confidence and confidence >= 0.86:
            band = "high"
        else:
            band = "review"

    return {
        "id": item["id"],
        "band": band,
        "source": source,
        "confidence": confidence,
        "changes": list(changes.keys()),
        "current": {"title": cur_title, "subtitle": cur_subtitle,
                    "authors": cur_authors, "series": cur_series},
        "proposed": {"title": new_title, "subtitle": new_subtitle,
                     "authors": new_authors, "series": new_series},
    }


# ---------------------------------------------------------------------------
# Audiobookshelf client helpers
# ---------------------------------------------------------------------------

def abs_get(base, token, path, params=None):
    r = SESSION.get(f"{base.rstrip('/')}{path}",
                     headers={"Authorization": f"Bearer {token}"},
                     params=params or {}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()


def abs_patch(base, token, path, payload):
    r = SESSION.patch(f"{base.rstrip('/')}{path}",
                       headers={"Authorization": f"Bearer {token}"},
                       json=payload, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json() if r.text else {}


FIELDS = ("title", "subtitle", "authors", "series")


def read_item(base, token, item_id):
    md = abs_get(base, token, f"/api/items/{item_id}").get("media", {}).get("metadata", {})
    return {"title": md.get("title") or "", "subtitle": md.get("subtitle") or "",
            "authors": [a["name"] for a in md.get("authors") or [] if a.get("name")],
            "series": [{"name": s["name"], "sequence": s.get("sequence") or ""}
                       for s in md.get("series") or [] if s.get("name")]}


def write_item(base, token, item_id, values, fields):
    meta = {}
    if "title" in fields:
        meta["title"] = values["title"]
    if "subtitle" in fields:
        meta["subtitle"] = values["subtitle"] or None
    if "authors" in fields:
        meta["authors"] = [{"name": a} for a in values["authors"] if a]
    if "series" in fields:
        meta["series"] = [{"name": s["name"], "sequence": str(s["sequence"]) if s.get("sequence") else None}
                          for s in values["series"] if s.get("name")]
    abs_patch(base, token, f"/api/items/{item_id}/media", {"metadata": meta})


def same(field, a, b):
    """Audiobookshelf may list authors and series in another order; that is no change."""
    if field == "authors":
        return sorted(a) == sorted(b)
    if field == "series":
        return sorted((s["name"], str(s.get("sequence") or "")) for s in a) == \
               sorted((s["name"], str(s.get("sequence") or "")) for s in b)
    return (a or "") == (b or "")


def apply_one(base, token, batch_id, ch):
    """Write one approved item. The old values are stored before anything is sent."""
    item_id = ch["id"]
    want = {"title": ch["title"], "subtitle": ch.get("subtitle") or "",
            "authors": ch.get("authors") or [], "series": ch.get("series") or []}
    before = read_item(base, token, item_id)
    fields = [f for f in FIELDS if f in ch.get("fields", FIELDS) and not same(f, before[f], want[f])]
    if not fields:
        return {"id": item_id, "ok": True, "note": "already up to date"}
    with history() as db:
        change_id = db.execute(
            "INSERT INTO changes (batch_id, item_id, fields, before, after, state) VALUES (?,?,?,?,?,'pending')",
            (batch_id, item_id, json.dumps(fields), json.dumps(before), json.dumps(want))).lastrowid
    problem = None
    try:
        write_item(base, token, item_id, want, fields)
    except Exception as e:
        problem = explain(e)       # it may have arrived all the same, so look
    try:
        after = read_item(base, token, item_id)
    except Exception as e:
        return {"id": item_id, "ok": False, "error": f"Could not check the result: {explain(e)}"}
    kept = [f for f in fields if not same(f, after[f], want[f])]
    changed = any(not same(f, before[f], after[f]) for f in fields)
    with history() as db:
        db.execute("UPDATE changes SET after=?, state=? WHERE id=?",
                   (json.dumps(after), "applied" if changed else "failed", change_id))
    if not changed:
        return {"id": item_id, "ok": False, "error": problem or "Audiobookshelf kept the old " + " and ".join(kept)
                + (". It ignores changes of capitals alone in author names." if kept == ["authors"] else ".")}
    return {"id": item_id, "ok": True, "note": "Audiobookshelf kept the old " + " and ".join(kept) if kept else ""}


def undo_one(base, token, row):
    """Put one item back, but only if nobody has changed it since."""
    fields, before, after = (json.loads(row[k]) for k in ("fields", "before", "after"))
    now = read_item(base, token, row["item_id"])
    if not all(same(f, now[f], before[f]) for f in fields):
        if not all(same(f, now[f], after[f]) for f in fields):
            return {"ok": False, "skipped": True,
                    "error": "Changed again since then, so it was left alone. Undo the newer change first."}
        write_item(base, token, row["item_id"], before, fields)
        now = read_item(base, token, row["item_id"])
        if not all(same(f, now[f], before[f]) for f in fields):
            return {"ok": False, "error": "Audiobookshelf didn't take all of the old values back."}
    with history() as db:
        db.execute("UPDATE changes SET state='undone' WHERE id=?", (row["id"],))
    return {"ok": True}


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

@app.post("/api/status")
def api_status():
    saved = saved_connection()
    return jsonify({"ok": True, "saved": bool(saved), "url": saved.get("url", ""), "sources": describe_sources()})


@app.post("/api/connect")
def api_connect():
    d = request.get_json(force=True)
    base, token = connection(d)
    data = abs_get(base, token, "/api/libraries")
    libs = [{"id": l["id"], "name": l["name"], "mediaType": l.get("mediaType")}
            for l in data.get("libraries", [])]
    warning = ""
    if d.get("remember") and d.get("token"):
        try:
            save_settings(url=base, token=token)
        except UserError as e:
            warning = f"Connected, but not saved. {e}"
    return jsonify({"ok": True, "libraries": libs, "url": base, "warning": warning,
                    "saved": saved_connection() == {"url": base, "token": token}})


@app.post("/api/forget")
def api_forget():
    save_settings(url=None, token=None)       # the online sources stay
    return jsonify({"ok": True})


@app.post("/api/sources")
def api_sources():
    """Save the online sources. An empty key keeps the saved one; removeKey deletes it."""
    conf = source_conf()
    for sid, new in (request.get_json(force=True).get("sources") or {}).items():
        if sid not in SOURCES:
            continue
        conf[sid]["on"] = bool(new.get("on"))
        if new.get("region") in AUDIBLE_REGIONS:
            conf[sid]["region"] = new["region"]
        if new.get("removeKey"):
            conf[sid]["key"] = ""
        elif (new.get("key") or "").strip():
            conf[sid]["key"] = new["key"].strip()
    save_settings(sources=conf)
    VERIFY_CACHE.clear()
    SOURCE_OFF.clear()
    return jsonify({"ok": True, "sources": describe_sources()})


@app.post("/api/sources/test")
def api_sources_test():
    """Ask one saved source about a book everybody has."""
    sid = request.get_json(force=True).get("id")
    if sid not in SOURCES:
        raise UserError("Unknown source.")
    conf, src = source_conf()[sid], SOURCES[sid]
    if src["key"] == "required" and not conf["key"]:
        return jsonify({"ok": True, "good": False, "message": "Needs a key first"})
    title, author = "The Hobbit", "J. R. R. Tolkien"
    try:
        cands = src["fn"](title, [author], conf)
    except SourceProblem as e:
        return jsonify({"ok": True, "good": False, "message": f"Not working: {e}"})
    best = max(cands, key=lambda c: _score_candidate(c, title, [author]), default=None)
    good = bool(best) and _score_candidate(best, title, [author]) >= 0.86
    SOURCE_OFF.pop(sid, None)
    return jsonify({"ok": True, "good": good, "message":
                    f"Working: found {best['title']}" if good else "It answered, but didn't find the test book"})


@app.post("/api/items")
def api_items():
    d = request.get_json(force=True)
    base, token = connection(d)
    ids, page = [], 0
    while True:
        data = abs_get(base, token, f"/api/libraries/{d['libraryId']}/items",
                       {"limit": 200, "page": page, "sort": "media.metadata.title"})
        results = data.get("results", [])
        ids += [it["id"] for it in results]
        if len(results) < 200:
            break
        page += 1
        if d.get("limit") and len(ids) >= int(d["limit"]):
            break
    if d.get("limit"):
        ids = ids[: int(d["limit"])]
    return jsonify({"ok": True, "ids": ids})


@app.post("/api/propose")
def api_propose():
    d = request.get_json(force=True)
    base, token = connection(d)
    verify = bool(d.get("verify", True))
    split_sub = bool(d.get("splitSubtitles", True))

    def work(item_id):
        try:
            item = abs_get(base, token, f"/api/items/{item_id}")
            return build_proposal(item, verify, split_sub)
        except Exception as e:
            return {"id": item_id, "band": "error", "error": explain(e)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        proposals = list(pool.map(work, d.get("ids", [])))
    problems = [f"{SOURCES[k]['name']}: {why}" for k, (until, why) in SOURCE_OFF.items() if until > time.time()]
    return jsonify({"ok": True, "proposals": proposals, "sourceProblems": problems if verify else []})


@app.post("/api/apply")
def api_apply():
    """The page sends the approved items in small groups; batchId ties them together for undo."""
    d = request.get_json(force=True)
    base, token = connection(d)
    batch_id = d.get("batchId")
    if not batch_id:
        with history() as db:
            batch_id = db.execute("INSERT INTO batches (created, server) VALUES (?,?)", (
                datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), base)).lastrowid
    results = []
    for ch in d.get("changes", []):
        with WRITE_LOCK:
            try:
                results.append(apply_one(base, token, batch_id, ch))
            except Exception as e:
                results.append({"id": ch.get("id"), "ok": False, "error": explain(e)})
    return jsonify({"ok": True, "batchId": batch_id, "results": results})


@app.post("/api/history")
def api_history():
    """Without batchId: the list of batches. With it: that batch's items."""
    batch_id = request.get_json(force=True).get("batchId")
    with history() as db:
        if batch_id:
            rows = db.execute("SELECT * FROM changes WHERE batch_id=? AND state<>'failed' ORDER BY id", (batch_id,))
            return jsonify({"ok": True, "changes": [
                {"id": r["id"], "itemId": r["item_id"], "state": r["state"], "fields": json.loads(r["fields"]),
                 "before": json.loads(r["before"]), "after": json.loads(r["after"])} for r in rows]})
        rows = db.execute("""SELECT b.id, b.created, b.server, COUNT(c.id) AS total,
                SUM(c.state='undone') AS undone FROM batches b JOIN changes c ON c.batch_id=b.id
                WHERE c.state<>'failed' GROUP BY b.id ORDER BY b.id DESC LIMIT 200""")
        return jsonify({"ok": True, "batches": [dict(r) for r in rows]})


@app.post("/api/undo")
def api_undo():
    d = request.get_json(force=True)
    base, token = connection(d)
    results = []
    for change_id in d.get("changeIds", []):
        with WRITE_LOCK:
            try:
                with history() as db:
                    row = db.execute("SELECT * FROM changes WHERE id=? AND state IN ('applied','pending')",
                                     (change_id,)).fetchone()
                result = undo_one(base, token, row) if row else {"ok": False, "error": "Already undone."}
            except Exception as e:
                result = {"ok": False, "error": explain(e)}
        results.append({"id": change_id, **result})
    return jsonify({"ok": True, "results": results})


@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shelf Auditor v__VERSION__</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA1MTIgNTEyIiB3aWR0aD0iNTEyIiBoZWlnaHQ9IjUxMiIgcm9sZT0iaW1nIiBhcmlhLWxhYmVsPSJTaGVsZiBBdWRpdG9yIj48dGl0bGU+U2hlbGYgQXVkaXRvcjwvdGl0bGU+PHJlY3Qgd2lkdGg9IjUxMiIgaGVpZ2h0PSI1MTIiIHJ4PSIxMTIiIGZpbGw9IiMxOTIzMUYiLz48cmVjdCB4PSI3NiIgeT0iMTIyIiB3aWR0aD0iNTYiIGhlaWdodD0iMjcwIiByeD0iNiIgZmlsbD0iI0VFRjFFRCIvPjxyZWN0IHg9IjE0MCIgeT0iMTg2IiB3aWR0aD0iNTAiIGhlaWdodD0iMjA2IiByeD0iNiIgZmlsbD0iI0M0NTI0QSIvPjxwYXRoIGQ9Ik0yMjQgMjMwIEwyOTIgMzUwIEw0MDggMTA2IiBmaWxsPSJub25lIiBzdHJva2U9IiMzNUJGQTkiIHN0cm9rZS13aWR0aD0iNjIiIHN0cm9rZS1saW5lam9pbj0ibWl0ZXIiLz48cmVjdCB4PSI1NiIgeT0iMzg2IiB3aWR0aD0iNDAwIiBoZWlnaHQ9IjI4IiByeD0iNiIgZmlsbD0iI0VFRjFFRCIvPjwvc3ZnPg==">
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@75..100,400..800&family=Spline+Sans+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
  :root{
    /* The Colors button overrides these and remembers your choice. */
    --bar:#19231F; --bartext:#fff; --field:#fff; --accenttext:#fff;
    --paper:#EEF1ED; --card:#FBFCFA; --ink:#19231F; --muted:#5C6862;
    --line:#CBD3CD; --teal:#0E6E63; --teal-soft:#DDEBE8;
    --oxblood:#93312B; --ox-soft:#F3E2E0;
    --amber:#A96A00; --amber-soft:#F5EAD5;
    --mono:'Spline Sans Mono',ui-monospace,monospace;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--paper);color:var(--ink);
       font:15px/1.5 'Archivo',system-ui,sans-serif}
  .wrap{max-width:1080px;margin:0 auto;padding:28px 20px 80px}

  header{display:flex;align-items:center;gap:18px;border-bottom:3px solid var(--ink);
         padding-bottom:18px;margin-bottom:26px;flex-wrap:wrap}
  h1{margin:0;flex:1 1 320px;line-height:0}
  h1 svg{width:100%;max-width:440px;height:auto;display:block}
  header .side{display:flex;align-items:center;gap:8px}
  header .side button{font-size:13px;padding:6px 12px}
  header .ver{font-family:var(--mono);font-size:13px;color:var(--teal);margin-right:6px}

  #themePanel{display:none;position:absolute;top:92px;right:20px;z-index:60;width:340px;max-width:calc(100vw - 40px);
    background:var(--card);border:1px solid var(--ink);border-radius:10px;box-shadow:0 8px 28px rgba(0,0,0,.35);
    padding:14px 16px;font-size:13px}
  .wrap{position:relative}
  #themePanel h2{margin:0 0 8px;font-size:15px}
  #themePanel .presets{display:grid;grid-template-columns:repeat(2,1fr);gap:7px;margin-bottom:12px}
  #themePanel .preset{display:flex;align-items:center;gap:8px;padding:5px 8px;text-align:left;font-size:12px;
    background:transparent;color:var(--ink);border-color:var(--line)}
  #themePanel .preset.on{outline:2px solid var(--teal)}
  #themePanel .sw{display:flex;flex:none;width:34px;height:20px;border-radius:4px;overflow:hidden;border:1px solid rgba(128,128,128,.4)}
  #themePanel .sw i{flex:1}
  #themePanel .crow{display:flex;align-items:center;justify-content:space-between;margin:6px 0;font-size:13px;color:var(--ink)}
  #themePanel input[type=color]{width:46px;height:26px;padding:0;border:1px solid var(--line);background:none;border-radius:4px;cursor:pointer}
  #themePanel .warn{display:none;margin-top:8px;padding:6px 8px;border-radius:5px;background:var(--amber-soft);color:var(--ink)}
  #themePanel .acts{display:flex;gap:8px;justify-content:flex-end;margin-top:12px}
  #themePanel .acts button{font-size:13px;padding:6px 12px}

  .connected{display:none;align-items:center;gap:10px;flex-wrap:wrap}
  .connected b{overflow-wrap:anywhere}
  .linkish{background:none;border:none;padding:0;color:var(--teal);text-decoration:underline;font-size:13px;font-weight:400;white-space:nowrap}
  .notice{display:none;margin-top:12px;padding:8px 12px;border-radius:7px;background:var(--amber-soft);font-size:13px}

  #historyCard,#sourcesCard{display:none}
  .source{border-top:1px solid var(--line);padding:12px 0;display:grid;grid-template-columns:190px 1fr;gap:6px 16px;align-items:start}
  .source .name{display:flex;align-items:center;gap:8px;font-size:15px;font-weight:600;color:var(--ink);margin:0}
  .source .hint{margin:0 0 6px} .source a{color:var(--teal)}
  .source input[type=password]{width:100%;max-width:440px}
  .source .result{font-size:13px;min-height:20px;margin-top:4px}
  .path{font-weight:600;font-size:15px;margin-bottom:4px} .path .sep{color:var(--muted);font-weight:400;margin:0 5px}
  .batch{border-top:1px solid var(--line);padding:10px 0}
  .batch .head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .batch .head .when{flex:1;min-width:200px}
  .batch button{font-size:13px;padding:5px 12px}
  .batch .item{padding:10px 0 10px 12px;grid-template-columns:1fr auto}

  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:18px 20px;margin-bottom:18px}
  .card h2{margin:0 0 12px;font-size:13px;font-weight:700;text-transform:uppercase;
           letter-spacing:.08em;color:var(--muted)}
  .row{display:flex;gap:12px;flex-wrap:wrap;align-items:end}
  label{display:block;font-size:12px;color:var(--muted);margin-bottom:4px}
  input[type=text],input[type=password],input[type=number],select{
    font:inherit;padding:9px 11px;border:1px solid var(--line);border-radius:7px;
    background:var(--field);color:var(--ink);min-width:180px}
  input:focus,select:focus,button:focus-visible{outline:2px solid var(--teal);outline-offset:1px}
  .grow{flex:1;min-width:240px}
  button{font:inherit;font-weight:600;padding:9px 18px;border-radius:7px;cursor:pointer;
         border:1px solid var(--ink);background:var(--bar);color:var(--bartext)}
  button.ghost{background:transparent;color:var(--ink)}
  button:disabled{opacity:.45;cursor:default}
  .hint{font-size:12px;color:var(--muted);margin-top:8px}
  .toggle{display:flex;align-items:center;gap:7px;font-size:14px;padding-bottom:9px}

  #progressWrap{display:none;margin-top:14px}
  .bar{height:8px;background:var(--line);border-radius:4px;overflow:hidden}
  .bar>div{height:100%;width:0;background:var(--teal);transition:width .3s}
  #progressLabel{font-family:var(--mono);font-size:12px;color:var(--muted);margin-top:5px}

  /* summary tabs, styled like catalog-card index tabs */
  .tabs{display:flex;gap:8px;margin:22px 0 0;flex-wrap:wrap}
  .tab{border:1px solid var(--line);border-bottom:none;border-radius:8px 8px 0 0;
       background:var(--card);color:var(--ink);padding:8px 16px 10px;cursor:pointer;font-weight:600;font-size:13px}
  .tab .n{font-family:var(--mono);margin-left:6px}
  .tab.active{border-color:var(--ink);background:var(--field);transform:translateY(1px)}
  .tab.high .n{color:var(--teal)} .tab.review .n{color:var(--amber)}
  .tab.rules .n{color:var(--ink)} .tab.clean .n,.tab.error .n{color:var(--muted)}

  .results{border:1px solid var(--ink);border-radius:0 10px 10px 10px;background:var(--field);display:none}
  .toolbar{display:flex;gap:10px;align-items:center;padding:12px 16px;
           border-bottom:1px solid var(--line);flex-wrap:wrap}
  .toolbar .spacer{flex:1}
  .count-pill{font-family:var(--mono);font-size:12px;color:var(--muted)}

  .item{border-bottom:1px solid var(--line);padding:14px 16px;display:grid;
        grid-template-columns:26px 1fr auto;gap:12px}
  .item:last-child{border-bottom:none}
  .item .fields{min-width:0}
  .fieldrow{display:grid;grid-template-columns:74px 1fr;gap:10px;margin:2px 0;font-size:14px}
  .fieldrow .k{font-family:var(--mono);font-size:11px;color:var(--muted);
               text-transform:uppercase;padding-top:3px}
  del{color:var(--oxblood);background:var(--ox-soft);text-decoration-color:var(--oxblood);
      padding:0 3px;border-radius:3px}
  ins{color:var(--ink);background:var(--teal-soft);text-decoration:none;
      border-bottom:2px solid var(--teal);padding:0 3px;border-radius:3px 3px 0 0}
  .same{color:var(--muted)}
  .badges{text-align:right;font-size:11px;font-family:var(--mono);color:var(--muted);
          display:flex;flex-direction:column;gap:5px;align-items:end}
  .badge{border:1px solid var(--line);border-radius:20px;padding:2px 9px;white-space:nowrap}
  .badge.high{border-color:var(--teal);color:var(--teal)}
  .badge.review{border-color:var(--amber);color:var(--amber)}
  .badge.error{border-color:var(--oxblood);color:var(--oxblood)}
  .applied{color:var(--teal);font-weight:700}
  .failed{color:var(--oxblood);font-weight:700}

  .applybar{position:sticky;bottom:0;background:var(--bar);color:var(--bartext);border:1px solid var(--ink);border-radius:10px;
            padding:12px 18px;display:none;align-items:center;gap:14px;margin-top:18px}
  .applybar button{background:var(--teal);border-color:var(--teal);color:var(--accenttext)}
  .applybar .msg{flex:1}
  @media (max-width:640px){
    .source{grid-template-columns:1fr}
    .batch .item{grid-template-columns:1fr}
    .item{grid-template-columns:26px 1fr}.badges{grid-column:2;flex-direction:row}
    .fieldrow{grid-template-columns:1fr}
  }
  @media (prefers-reduced-motion: reduce){*{transition:none!important}}
</style>
<script>
/* Color themes, the same way Shelfwright does them: five colors drive everything,
   the other shades are worked out from them. Saved in this browser only. */
(function(){
  const DEF={head:"#19231F",bg:"#EEF1ED",panel:"#FBFCFA",text:"#19231F",accent:"#0E6E63"};
  const PRESETS=[
    {n:"Shelf Auditor",...DEF},
    {n:"Midnight",head:"#2A4152",bg:"#131B25",panel:"#1B2632",text:"#DCE3EA",accent:"#35BFA9"},
    {n:"Graphite",head:"#2D2F33",bg:"#F1F2F4",panel:"#FFFFFF",text:"#25282C",accent:"#3F6A99"},
    {n:"Forest",head:"#1F3A2C",bg:"#EFF3EA",panel:"#FFFFFF",text:"#25332A",accent:"#4C7A2B"},
    {n:"Ocean",head:"#12354D",bg:"#EAF2F7",panel:"#FFFFFF",text:"#20303D",accent:"#1B7890"},
    {n:"Plum",head:"#47213D",bg:"#F6EEF3",panel:"#FFFFFF",text:"#34232E",accent:"#A93C63"},
    {n:"Sunset",head:"#3B2A24",bg:"#FBF2E8",panel:"#FFFFFF",text:"#3A2E28",accent:"#B4530F"},
    {n:"High contrast",head:"#000000",bg:"#000000",panel:"#0A0A0A",text:"#FFFFFF",accent:"#FFD400"}
  ];
  const KEYS=["head","bg","panel","text","accent"], STORE="shelf_auditor_theme";
  const ok=c=>typeof c==="string"&&/^#[0-9a-fA-F]{6}$/.test(c);
  const rgb=c=>[1,3,5].map(i=>parseInt(c.slice(i,i+2),16));
  const hx=a=>"#"+a.map(v=>Math.round(Math.max(0,Math.min(255,v))).toString(16).padStart(2,"0")).join("");
  const mix=(a,b,t)=>{const x=rgb(a),y=rgb(b);return hx(x.map((v,i)=>v*(1-t)+y[i]*t));};
  const lum=c=>{const [r,g,b]=rgb(c).map(v=>{v/=255;return v<=.03928?v/12.92:Math.pow((v+.055)/1.055,2.4)});return .2126*r+.7152*g+.0722*b;};
  const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
  const on=c=>ratio(c,"#FFFFFF")>=ratio(c,"#111111")?"#FFFFFF":"#111111";
  const same=(a,b)=>KEYS.every(k=>String(a[k]).toLowerCase()===String(b[k]).toLowerCase());
  function derive(t){
    const dark=lum(t.panel)<.35;
    return {"--bar":t.head,"--bartext":on(t.head),"--field":t.panel,"--accenttext":on(t.accent),
      "--paper":t.bg,"--card":t.panel,"--ink":t.text,"--muted":mix(t.text,t.panel,.3),"--line":mix(t.panel,t.text,.22),
      "--teal":t.accent,"--teal-soft":mix(t.panel,t.accent,.16),
      "--oxblood":dark?"#FF9A8F":"#93312B","--ox-soft":mix(t.panel,"#D64545",dark?.25:.14),
      "--amber":dark?"#F0B44C":"#A96A00","--amber-soft":mix(t.panel,"#E69A28",dark?.28:.18)};
  }
  function apply(t){
    const st=document.documentElement.style;
    Object.keys(derive(DEF)).forEach(k=>st.removeProperty(k)); st.removeProperty("color-scheme");
    if(same(t,DEF)) return;
    const v=derive(t); Object.keys(v).forEach(k=>st.setProperty(k,v[k]));
    st.setProperty("color-scheme",lum(t.panel)<.35?"dark":"light");
  }
  function load(){
    try{const j=JSON.parse(localStorage.getItem(STORE)||"null");
        if(j&&KEYS.every(k=>ok(j[k]))) return Object.fromEntries(KEYS.map(k=>[k,j[k]]));}catch(e){}
    return {...DEF};
  }
  function save(t){try{ if(same(t,DEF)) localStorage.removeItem(STORE); else localStorage.setItem(STORE,JSON.stringify(t)); }catch(e){}}
  window.Theme={DEF,PRESETS,KEYS,apply,load,save,ratio};
  apply(load());                       // before first paint: no flash of the wrong colors
})();
</script>
</head>
<body>
<div class="wrap">
  <header>
    <h1><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1227 256" role="img" aria-label="Shelf Auditor"><title>Shelf Auditor</title><svg x="0" y="0" width="256" height="256" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" fill="#19231F"/><rect x="76" y="122" width="56" height="270" rx="6" fill="#EEF1ED"/><rect x="140" y="186" width="50" height="206" rx="6" fill="#C4524A"/><path d="M224 230 L292 350 L408 106" fill="none" stroke="#35BFA9" stroke-width="56" stroke-linejoin="miter"/><path d="M76 158h56M76 176h56M140 346h50" stroke="#19231F" stroke-width="8"/><path d="M365.6 127.2 L418.4 152.2 M357.6 144.1 L410.4 169.1" stroke="#19231F" stroke-width="8"/><rect x="56" y="386" width="400" height="28" rx="6" fill="#EEF1ED"/></svg><path d="M337.4 171.5Q330.6 171.5 324.6 170.2Q318.6 168.9 314.1 165.8Q309.5 162.7 307 157.3Q304.4 151.9 304.4 143.7Q304.4 143.3 304.4 142.6Q304.4 141.9 304.5 141.4H324.8Q324.8 141.9 324.8 142.5Q324.7 143.2 324.7 143.7Q324.7 147.8 326.2 150.2Q327.6 152.5 330.2 153.5Q332.9 154.5 336.5 154.5Q338.6 154.5 340.3 154.2Q342 153.9 343.4 153.2Q344.8 152.6 345.8 151.5Q346.7 150.5 347.2 149.1Q347.7 147.6 347.7 145.8Q347.7 142.8 345.9 140.9Q344.2 138.9 341.2 137.5Q338.2 136.1 334.5 134.9Q330.7 133.7 326.7 132.3Q322.7 130.9 319 129Q315.3 127 312.3 124.1Q309.3 121.3 307.5 117.1Q305.8 112.8 305.8 106.9Q305.8 99.8 308.3 94.8Q310.7 89.8 315.1 86.6Q319.5 83.4 325.1 81.9Q330.7 80.4 337 80.4Q343.3 80.4 348.8 81.9Q354.3 83.3 358.4 86.3Q362.6 89.3 364.9 94.1Q367.2 98.9 367.3 105.8V108.2H347.2V106.9Q347.2 103.9 346.2 101.8Q345.1 99.6 343 98.5Q340.8 97.3 337.3 97.3Q334.1 97.3 331.8 98.1Q329.6 99 328.4 100.7Q327.3 102.3 327.3 104.7Q327.3 107.7 329 109.7Q330.8 111.8 333.8 113.1Q336.8 114.5 340.5 115.7Q344.3 116.9 348.2 118.3Q352.2 119.6 355.9 121.5Q359.7 123.4 362.7 126.2Q365.7 129 367.4 133.1Q369.2 137.2 369.2 143Q369.2 153 365.2 159.3Q361.2 165.6 354 168.6Q346.9 171.5 337.4 171.5ZM381.9 170V82H403.1V116.4H427.3V82H448.4V170H427.3V134.2H403.1V170ZM465.2 170V82H525.2V99.4H486.3V116.7H519.9V133.9H486.3V152.6H525.9V170ZM539.4 170V82H560.6V152.2H595.4V170ZM606.5 170V82H661.4V99.4H627.6V119.4H656.5V136.6H627.6V170ZM687.1 170 712.5 82H739.6L765.1 170H742.7L738.6 154.2H712.7L708.7 170ZM716.6 137.5H734.8L729.7 116.3Q729.4 115.1 728.9 113.3Q728.5 111.4 728 109.2Q727.5 106.9 727.1 104.7Q726.6 102.5 726.2 100.7H725.2Q724.8 102.9 724.2 105.8Q723.5 108.7 722.9 111.5Q722.3 114.3 721.7 116.3ZM807.5 171.5Q797.1 171.5 789.7 168.2Q782.2 164.9 778.2 157.6Q774.2 150.3 774.2 138.7V82H795.4V139.2Q795.4 146.4 798.3 150.3Q801.1 154.3 807.4 154.3Q813.7 154.3 816.7 150.3Q819.6 146.4 819.6 139.2V82H840.8V138.7Q840.8 150.3 836.8 157.6Q832.8 164.9 825.4 168.2Q817.9 171.5 807.5 171.5ZM857.1 170V82H888.6Q900.9 82 908.8 86.7Q916.7 91.4 920.5 101Q924.3 110.7 924.3 125.9Q924.3 140.9 920.4 150.7Q916.5 160.5 908.6 165.2Q900.7 170 888.4 170ZM878.2 152.6H887.5Q891.4 152.6 894.3 151.4Q897.2 150.2 899.1 147.6Q900.9 145 901.8 140.9Q902.7 136.8 902.7 131.1V121.9Q902.7 116.1 901.8 111.9Q900.9 107.7 899.1 104.9Q897.2 102.1 894.3 100.8Q891.4 99.4 887.5 99.4H878.2ZM938.2 170V82H959.3V170ZM993.7 170V99.8H970.8V82H1037.7V99.8H1014.9V170ZM1084.6 171.5Q1072.3 171.5 1063.9 166.7Q1055.4 161.8 1051 151.7Q1046.6 141.6 1046.6 126Q1046.6 110.4 1051 100.3Q1055.4 90.2 1063.9 85.4Q1072.3 80.5 1084.6 80.5Q1096.9 80.5 1105.4 85.4Q1113.8 90.2 1118.2 100.3Q1122.6 110.4 1122.6 126Q1122.6 141.6 1118.2 151.7Q1113.8 161.8 1105.4 166.7Q1096.9 171.5 1084.6 171.5ZM1084.6 154.2Q1088.9 154.2 1092 152.7Q1095.1 151.2 1097.1 148.2Q1099.1 145.3 1100 141Q1101 136.7 1101 131.3V120.8Q1101 115.3 1100 111Q1099.1 106.8 1097.1 103.8Q1095.1 100.9 1092 99.3Q1088.9 97.8 1084.6 97.8Q1080.3 97.8 1077.2 99.3Q1074.1 100.9 1072.1 103.8Q1070.1 106.8 1069.2 111Q1068.2 115.3 1068.2 120.8V131.3Q1068.2 136.7 1069.2 141Q1070.1 145.3 1072.1 148.2Q1074.1 151.2 1077.2 152.7Q1080.3 154.2 1084.6 154.2ZM1136.5 170V82H1176.2Q1186 82 1191.9 85.6Q1197.8 89.2 1200.5 95.3Q1203.2 101.4 1203.2 109Q1203.2 117 1200.4 123.4Q1197.5 129.8 1191.7 133.6L1206.1 170H1183.3L1172 138.9H1157.6V170ZM1157.6 122.5H1172.7Q1177.4 122.5 1179.6 119.1Q1181.8 115.7 1181.8 110.2Q1181.8 106.7 1180.8 104.1Q1179.9 101.6 1177.8 100.2Q1175.8 98.8 1172.5 98.8H1157.6Z" fill="var(--ink)"/><path d="M303.1 226 309.9 202.5H317.2L324 226H318L316.9 221.8H310L308.9 226ZM311 217.3H315.9L314.5 211.7Q314.4 211.3 314.3 210.8Q314.2 210.3 314.1 209.7Q313.9 209.1 313.8 208.6Q313.7 208 313.6 207.5H313.3Q313.2 208.1 313 208.9Q312.9 209.6 312.7 210.4Q312.5 211.1 312.4 211.7ZM330.8 226.4Q328.3 226.4 327.2 225Q326 223.6 326 220.9V208H331.1V219.7Q331.1 220.3 331.2 220.7Q331.3 221.1 331.5 221.4Q331.8 221.7 332.1 221.9Q332.5 222 332.9 222Q333.7 222 334.2 221.6Q334.8 221.1 335.1 220.3Q335.3 219.5 335.3 218.4V208H340.4V226H336.1L335.8 223.7H335.6Q335.1 224.5 334.4 225.2Q333.7 225.8 332.8 226.1Q331.8 226.4 330.8 226.4ZM349.3 226.4Q347.4 226.4 346.1 225.4Q344.8 224.3 344.1 222.2Q343.5 220.1 343.5 216.9Q343.5 213.6 344.1 211.6Q344.7 209.5 346 208.5Q347.3 207.6 349.1 207.6Q350.1 207.6 350.9 207.8Q351.7 208.1 352.3 208.6Q352.9 209.2 353.3 209.9H353.5V201.2H358.6V226H354.4L354 223.7H353.8Q353.2 225 352.1 225.7Q350.9 226.4 349.3 226.4ZM351.1 222.2Q352 222.2 352.5 221.7Q353 221.2 353.3 220.3Q353.5 219.3 353.5 218V216.2Q353.5 215.1 353.4 214.4Q353.2 213.6 352.9 213Q352.6 212.5 352.2 212.2Q351.7 212 351.1 212Q350.2 212 349.7 212.4Q349.1 212.8 348.9 213.8Q348.7 214.7 348.7 216.1V218.1Q348.7 219.5 348.9 220.4Q349.1 221.3 349.7 221.7Q350.2 222.2 351.1 222.2ZM362.3 205.5V201.2H367.3V205.5ZM362.3 226V208H367.3V226ZM378.3 226.4Q375.7 226.4 374 225.4Q372.2 224.4 371.3 222.3Q370.4 220.2 370.4 217Q370.4 213.7 371.3 211.6Q372.2 209.6 374 208.6Q375.7 207.6 378.3 207.6Q380.8 207.6 382.6 208.6Q384.3 209.6 385.2 211.6Q386.1 213.7 386.1 217Q386.1 220.2 385.2 222.3Q384.3 224.4 382.6 225.4Q380.8 226.4 378.3 226.4ZM378.3 222.5Q379.2 222.5 379.8 222Q380.4 221.6 380.7 220.6Q380.9 219.7 380.9 218.1V215.9Q380.9 214.3 380.7 213.3Q380.4 212.4 379.8 211.9Q379.2 211.5 378.3 211.5Q377.3 211.5 376.7 211.9Q376.1 212.4 375.8 213.3Q375.6 214.3 375.6 215.9V218.1Q375.6 219.7 375.8 220.6Q376.1 221.6 376.7 222Q377.3 222.5 378.3 222.5ZM398.4 226.4Q396.8 226.4 395.7 225.7Q394.6 225 393.9 223.7H393.7L393.4 226H389.2V201.2H394.3V209.9H394.5Q394.9 209.2 395.4 208.7Q396 208.1 396.8 207.8Q397.6 207.6 398.6 207.6Q400.5 207.6 401.7 208.5Q403 209.5 403.6 211.6Q404.3 213.6 404.3 216.9Q404.3 220.1 403.6 222.2Q403 224.3 401.7 225.4Q400.4 226.4 398.4 226.4ZM396.7 222.2Q397.6 222.2 398.1 221.7Q398.6 221.3 398.9 220.4Q399.1 219.5 399.1 218.1V216.1Q399.1 214.7 398.9 213.8Q398.6 212.8 398.1 212.4Q397.6 212 396.7 212Q396 212 395.6 212.2Q395.1 212.5 394.8 213Q394.5 213.6 394.4 214.4Q394.2 215.1 394.2 216.2V218Q394.2 219.3 394.5 220.3Q394.7 221.2 395.2 221.7Q395.8 222.2 396.7 222.2ZM414.5 226.4Q412 226.4 410.2 225.4Q408.5 224.4 407.6 222.3Q406.7 220.2 406.7 217Q406.7 213.7 407.6 211.6Q408.5 209.6 410.2 208.6Q412 207.6 414.5 207.6Q417.1 207.6 418.8 208.6Q420.6 209.6 421.5 211.6Q422.4 213.7 422.4 217Q422.4 220.2 421.5 222.3Q420.6 224.4 418.8 225.4Q417.1 226.4 414.5 226.4ZM414.5 222.5Q415.5 222.5 416.1 222Q416.7 221.6 416.9 220.6Q417.2 219.7 417.2 218.1V215.9Q417.2 214.3 416.9 213.3Q416.7 212.4 416.1 211.9Q415.5 211.5 414.5 211.5Q413.6 211.5 413 211.9Q412.4 212.4 412.1 213.3Q411.9 214.3 411.9 215.9V218.1Q411.9 219.7 412.1 220.6Q412.4 221.6 413 222Q413.6 222.5 414.5 222.5ZM432.6 226.4Q430.1 226.4 428.3 225.4Q426.6 224.4 425.7 222.3Q424.8 220.2 424.8 217Q424.8 213.7 425.7 211.6Q426.6 209.6 428.3 208.6Q430.1 207.6 432.6 207.6Q435.2 207.6 437 208.6Q438.7 209.6 439.6 211.6Q440.5 213.7 440.5 217Q440.5 220.2 439.6 222.3Q438.7 224.4 437 225.4Q435.2 226.4 432.6 226.4ZM432.6 222.5Q433.6 222.5 434.2 222Q434.8 221.6 435.1 220.6Q435.3 219.7 435.3 218.1V215.9Q435.3 214.3 435.1 213.3Q434.8 212.4 434.2 211.9Q433.6 211.5 432.6 211.5Q431.7 211.5 431.1 211.9Q430.5 212.4 430.2 213.3Q430 214.3 430 215.9V218.1Q430 219.7 430.2 220.6Q430.5 221.6 431.1 222Q431.7 222.5 432.6 222.5ZM443.6 226V201.2H448.6V214.7L453.4 208H459L453.8 215L459.2 226H453.6L450.4 219.3L448.6 221.3V226ZM472.1 226.4Q470.2 226.4 468.9 225.4Q467.5 224.3 466.9 222.2Q466.2 220.1 466.2 216.9Q466.2 213.6 466.9 211.6Q467.5 209.5 468.8 208.5Q470.1 207.6 471.9 207.6Q472.9 207.6 473.7 207.8Q474.5 208.1 475.1 208.6Q475.7 209.2 476.1 209.9H476.3V201.2H481.3V226H477.2L476.8 223.7H476.6Q476 225 474.9 225.7Q473.7 226.4 472.1 226.4ZM473.9 222.2Q474.7 222.2 475.3 221.7Q475.8 221.2 476 220.3Q476.3 219.3 476.3 218V216.2Q476.3 215.1 476.2 214.4Q476 213.6 475.7 213Q475.4 212.5 475 212.2Q474.5 212 473.8 212Q473 212 472.4 212.4Q471.9 212.8 471.7 213.8Q471.4 214.7 471.4 216.1V218.1Q471.4 219.5 471.7 220.4Q471.9 221.3 472.4 221.7Q473 222.2 473.9 222.2ZM492.3 226.4Q489.6 226.4 487.9 225.4Q486.1 224.5 485.3 222.4Q484.4 220.3 484.4 217Q484.4 213.6 485.3 211.6Q486.2 209.5 488 208.5Q489.7 207.6 492.3 207.6Q494.8 207.6 496.5 208.5Q498.1 209.4 499 211.4Q499.8 213.4 499.8 216.8V217.9H489.6Q489.6 219.5 489.8 220.6Q490.1 221.6 490.7 222.2Q491.3 222.7 492.3 222.7Q492.9 222.7 493.4 222.5Q493.8 222.3 494.1 221.9Q494.4 221.5 494.6 220.9Q494.7 220.4 494.7 219.6H499.7Q499.7 221.3 499.3 222.6Q498.8 223.9 497.8 224.7Q496.9 225.6 495.5 226Q494.1 226.4 492.3 226.4ZM489.6 215.2H494.6Q494.6 214.1 494.4 213.4Q494.3 212.7 494 212.2Q493.8 211.7 493.3 211.5Q492.9 211.3 492.3 211.3Q491.4 211.3 490.8 211.7Q490.2 212.2 490 213Q489.7 213.9 489.6 215.2ZM507.9 226.4Q506.5 226.4 505.5 225.9Q504.5 225.4 504 224.5Q503.6 223.5 503.6 222.1V211.9H501.7V208H503.7L504.7 202.6H508.6V208H511.3V211.9H508.6V220.8Q508.6 221.6 508.9 222Q509.2 222.4 509.9 222.4H511.3V225.9Q510.8 226 510.2 226.1Q509.6 226.3 509 226.3Q508.4 226.4 507.9 226.4ZM518.4 226.4Q517.3 226.4 516.4 226.1Q515.5 225.9 514.8 225.3Q514.1 224.7 513.7 223.7Q513.3 222.7 513.3 221.4Q513.3 219.7 514 218.5Q514.6 217.3 515.8 216.6Q517 215.8 518.8 215.5Q520.6 215.1 523 215.1V213.5Q523 212.8 522.8 212.4Q522.5 211.9 522.1 211.6Q521.7 211.4 521 211.4Q520.2 211.4 519.8 211.6Q519.3 211.9 519.1 212.3Q518.9 212.7 518.9 213.2V213.5H514Q514 213.4 514 213.2Q514 213.1 514 212.9Q514 211.2 514.8 210Q515.7 208.8 517.3 208.2Q518.9 207.6 521.1 207.6Q523.1 207.6 524.7 208.1Q526.2 208.6 527.1 209.9Q528 211.1 528 213.3V221.3Q528 221.8 528.3 222.2Q528.6 222.5 529.1 222.5H530V225.8Q529.5 226 528.7 226.2Q527.9 226.4 527 226.4Q526 226.4 525.3 226.1Q524.5 225.8 524.1 225.3Q523.6 224.8 523.5 224.1H523.3Q522.8 224.8 522.1 225.3Q521.4 225.8 520.5 226.1Q519.6 226.4 518.4 226.4ZM520.4 222.6Q520.9 222.6 521.4 222.3Q521.9 222.1 522.2 221.7Q522.6 221.3 522.8 220.7Q523 220.2 523 219.5V218Q521.4 218 520.4 218.3Q519.4 218.6 519 219.2Q518.5 219.8 518.5 220.6Q518.5 221.3 518.7 221.7Q519 222.1 519.4 222.4Q519.8 222.6 520.4 222.6ZM532.1 205.5V201.2H537.1V205.5ZM532.1 226V208H537.1V226ZM540.8 226V201.2H545.9V226ZM555.9 226.4Q554.2 226.4 552.8 226Q551.5 225.7 550.7 224.9Q549.8 224.2 549.3 223.2Q548.9 222.2 548.9 221Q548.9 220.8 548.9 220.6Q548.9 220.4 548.9 220.2H553.6Q553.6 220.4 553.6 220.5Q553.6 220.7 553.6 220.8Q553.6 221.5 553.9 221.9Q554.1 222.4 554.7 222.6Q555.2 222.8 555.9 222.8Q556.5 222.8 557 222.7Q557.5 222.5 557.8 222.1Q558.1 221.8 558.1 221.1Q558.1 220.4 557.6 219.9Q557.1 219.5 556.2 219.2Q555.4 218.9 554.4 218.6Q553.4 218.4 552.5 218Q551.6 217.6 550.8 217Q550.1 216.4 549.6 215.5Q549.2 214.5 549.2 213.1Q549.2 211.6 549.7 210.6Q550.2 209.5 551.2 208.8Q552.2 208.2 553.4 207.9Q554.7 207.6 556.1 207.6Q557.4 207.6 558.6 207.9Q559.8 208.2 560.7 208.8Q561.6 209.4 562.1 210.3Q562.6 211.2 562.6 212.4Q562.6 212.6 562.6 212.9Q562.6 213.1 562.6 213.3H558V212.8Q558 212.2 557.7 211.9Q557.5 211.5 557 211.3Q556.6 211.1 556 211.1Q555.6 211.1 555.2 211.2Q554.8 211.3 554.6 211.5Q554.3 211.7 554.1 211.9Q554 212.2 554 212.6Q554 213.2 554.4 213.6Q554.8 214 555.6 214.2Q556.3 214.5 557.1 214.7Q558.1 215 559.2 215.4Q560.2 215.7 561.1 216.3Q562 216.8 562.6 217.8Q563.1 218.8 563.1 220.3Q563.1 222 562.6 223.1Q562 224.3 561 225Q560.1 225.7 558.7 226.1Q557.4 226.4 555.9 226.4ZM566.3 232.1V229.7Q567 229.6 567.5 229.1Q568 228.6 568.4 227.8Q568.7 226.9 568.7 226H566.4V220.5H571.4V225.4Q571.4 227.6 570.7 229Q569.9 230.4 568.8 231.2Q567.6 231.9 566.3 232.1ZM587.8 226.4Q585.3 226.4 583.6 225.4Q581.9 224.4 581 222.3Q580.2 220.2 580.2 217Q580.2 213.7 581 211.6Q581.9 209.5 583.6 208.5Q585.3 207.5 587.8 207.5Q589.5 207.5 590.9 208Q592.3 208.4 593.2 209.3Q594.2 210.2 594.7 211.6Q595.2 213 595.2 215H590.2Q590.2 213.8 589.9 213Q589.7 212.2 589.2 211.8Q588.7 211.5 587.8 211.5Q587 211.5 586.4 211.9Q585.9 212.4 585.6 213.3Q585.3 214.3 585.3 215.9V218.2Q585.3 219.5 585.6 220.5Q585.8 221.5 586.4 222Q587 222.5 587.9 222.5Q588.8 222.5 589.3 222.1Q589.8 221.8 590.1 221Q590.3 220.2 590.3 218.9H595.2Q595.2 220.8 594.7 222.2Q594.2 223.6 593.3 224.5Q592.3 225.5 590.9 225.9Q589.6 226.4 587.8 226.4ZM598.3 226V201.2H603.4V209.8H603.6Q604 209.1 604.7 208.6Q605.4 208.1 606.2 207.8Q607 207.6 608 207.6Q609.6 207.6 610.6 208.2Q611.7 208.8 612.2 210Q612.7 211.2 612.7 213.1V226H607.6V214.2Q607.6 213.7 607.5 213.3Q607.4 212.8 607.2 212.5Q606.9 212.3 606.6 212.1Q606.2 212 605.8 212Q605 212 604.5 212.4Q603.9 212.9 603.7 213.6Q603.4 214.4 603.4 215.5V226ZM623.5 226.4Q620.9 226.4 619.1 225.4Q617.4 224.5 616.5 222.4Q615.7 220.3 615.7 217Q615.7 213.6 616.6 211.6Q617.5 209.5 619.2 208.5Q621 207.6 623.5 207.6Q626 207.6 627.7 208.5Q629.4 209.4 630.2 211.4Q631 213.4 631 216.8V217.9H620.8Q620.8 219.5 621.1 220.6Q621.3 221.6 621.9 222.2Q622.5 222.7 623.5 222.7Q624.1 222.7 624.6 222.5Q625.1 222.3 625.4 221.9Q625.7 221.5 625.8 220.9Q626 220.4 626 219.6H631Q631 221.3 630.5 222.6Q630 223.9 629.1 224.7Q628.1 225.6 626.7 226Q625.3 226.4 623.5 226.4ZM620.9 215.2H625.8Q625.8 214.1 625.7 213.4Q625.6 212.7 625.3 212.2Q625 211.7 624.6 211.5Q624.1 211.3 623.5 211.3Q622.6 211.3 622 211.7Q621.5 212.2 621.2 213Q620.9 213.9 620.9 215.2ZM641.1 226.4Q638.5 226.4 636.8 225.4Q635.1 224.4 634.3 222.3Q633.4 220.2 633.4 217Q633.4 213.7 634.3 211.6Q635.2 209.5 636.9 208.5Q638.6 207.5 641.1 207.5Q642.8 207.5 644.2 208Q645.5 208.4 646.5 209.3Q647.5 210.2 647.9 211.6Q648.4 213 648.4 215H643.4Q643.4 213.8 643.2 213Q643 212.2 642.5 211.8Q642 211.5 641.1 211.5Q640.2 211.5 639.7 211.9Q639.1 212.4 638.9 213.3Q638.6 214.3 638.6 215.9V218.2Q638.6 219.5 638.9 220.5Q639.1 221.5 639.7 222Q640.2 222.5 641.2 222.5Q642 222.5 642.6 222.1Q643.1 221.8 643.3 221Q643.6 220.2 643.6 218.9H648.4Q648.4 220.8 648 222.2Q647.5 223.6 646.5 224.5Q645.6 225.5 644.2 225.9Q642.8 226.4 641.1 226.4ZM651.5 226V201.2H656.6V214.7L661.4 208H667L661.8 215L667.2 226H661.6L658.4 219.3L656.6 221.3V226ZM676.6 226.4Q674 226.4 672.3 225.4Q670.5 224.5 669.6 222.4Q668.8 220.3 668.8 217Q668.8 213.6 669.7 211.6Q670.6 209.5 672.3 208.5Q674.1 207.6 676.6 207.6Q679.2 207.6 680.8 208.5Q682.5 209.4 683.3 211.4Q684.2 213.4 684.2 216.8V217.9H674Q674 219.5 674.2 220.6Q674.5 221.6 675.1 222.2Q675.6 222.7 676.6 222.7Q677.3 222.7 677.7 222.5Q678.2 222.3 678.5 221.9Q678.8 221.5 679 220.9Q679.1 220.4 679.1 219.6H684.1Q684.1 221.3 683.6 222.6Q683.1 223.9 682.2 224.7Q681.2 225.6 679.8 226Q678.4 226.4 676.6 226.4ZM674 215.2H678.9Q678.9 214.1 678.8 213.4Q678.7 212.7 678.4 212.2Q678.1 211.7 677.7 211.5Q677.3 211.3 676.6 211.3Q675.7 211.3 675.2 211.7Q674.6 212.2 674.3 213Q674.1 213.9 674 215.2ZM692.4 226.4Q690.5 226.4 689.2 225.4Q687.9 224.3 687.2 222.2Q686.6 220.1 686.6 216.9Q686.6 213.6 687.2 211.6Q687.8 209.5 689.1 208.5Q690.4 207.6 692.2 207.6Q693.2 207.6 694 207.8Q694.8 208.1 695.4 208.6Q696 209.2 696.4 209.9H696.6V201.2H701.7V226H697.5L697.1 223.7H696.9Q696.3 225 695.2 225.7Q694 226.4 692.4 226.4ZM694.2 222.2Q695.1 222.2 695.6 221.7Q696.1 221.2 696.4 220.3Q696.6 219.3 696.6 218V216.2Q696.6 215.1 696.5 214.4Q696.3 213.6 696 213Q695.7 212.5 695.3 212.2Q694.8 212 694.1 212Q693.3 212 692.7 212.4Q692.2 212.8 692 213.8Q691.7 214.7 691.7 216.1V218.1Q691.7 219.5 692 220.4Q692.2 221.3 692.7 221.7Q693.3 222.2 694.2 222.2ZM720.1 226.4Q718.5 226.4 717.3 225.7Q716.2 225 715.6 223.7H715.3L715 226H710.8V201.2H715.9V209.9H716.1Q716.5 209.2 717.1 208.7Q717.7 208.1 718.5 207.8Q719.3 207.6 720.3 207.6Q722.1 207.6 723.4 208.5Q724.6 209.5 725.3 211.6Q725.9 213.6 725.9 216.9Q725.9 220.1 725.3 222.2Q724.6 224.3 723.3 225.4Q722 226.4 720.1 226.4ZM718.3 222.2Q719.2 222.2 719.7 221.7Q720.3 221.3 720.5 220.4Q720.7 219.5 720.7 218.1V216.1Q720.7 214.7 720.5 213.8Q720.3 212.8 719.7 212.4Q719.2 212 718.3 212Q717.7 212 717.2 212.2Q716.7 212.5 716.4 213Q716.2 213.6 716 214.4Q715.9 215.1 715.9 216.2V218Q715.9 219.3 716.1 220.3Q716.4 221.2 716.9 221.7Q717.4 222.2 718.3 222.2ZM736.2 226.4Q733.6 226.4 731.8 225.4Q730.1 224.5 729.2 222.4Q728.3 220.3 728.3 217Q728.3 213.6 729.2 211.6Q730.1 209.5 731.9 208.5Q733.6 207.6 736.2 207.6Q738.7 207.6 740.4 208.5Q742 209.4 742.9 211.4Q743.7 213.4 743.7 216.8V217.9H733.5Q733.5 219.5 733.8 220.6Q734 221.6 734.6 222.2Q735.2 222.7 736.2 222.7Q736.8 222.7 737.3 222.5Q737.7 222.3 738 221.9Q738.4 221.5 738.5 220.9Q738.6 220.4 738.7 219.6H743.7Q743.7 221.3 743.2 222.6Q742.7 223.9 741.7 224.7Q740.8 225.6 739.4 226Q738 226.4 736.2 226.4ZM733.5 215.2H738.5Q738.5 214.1 738.4 213.4Q738.2 212.7 737.9 212.2Q737.7 211.7 737.2 211.5Q736.8 211.3 736.2 211.3Q735.3 211.3 734.7 211.7Q734.1 212.2 733.9 213Q733.6 213.9 733.5 215.2ZM747.5 226V211.9H745.4V208H747.5V206Q747.5 204.1 748 203Q748.6 201.8 749.7 201.3Q750.8 200.9 752.3 200.9Q752.7 200.9 753.2 200.9Q753.8 201 754.3 201.1Q754.9 201.2 755.2 201.4V204.8H753.8Q753.1 204.8 752.8 205.1Q752.6 205.5 752.6 206.1V208H755.2V211.9H752.6V226ZM764.7 226.4Q762.1 226.4 760.4 225.4Q758.6 224.4 757.7 222.3Q756.8 220.2 756.8 217Q756.8 213.7 757.7 211.6Q758.6 209.6 760.4 208.6Q762.1 207.6 764.7 207.6Q767.2 207.6 769 208.6Q770.7 209.6 771.7 211.6Q772.6 213.7 772.6 217Q772.6 220.2 771.7 222.3Q770.7 224.4 769 225.4Q767.2 226.4 764.7 226.4ZM764.7 222.5Q765.7 222.5 766.2 222Q766.8 221.6 767.1 220.6Q767.4 219.7 767.4 218.1V215.9Q767.4 214.3 767.1 213.3Q766.8 212.4 766.2 211.9Q765.7 211.5 764.7 211.5Q763.7 211.5 763.1 211.9Q762.5 212.4 762.3 213.3Q762 214.3 762 215.9V218.1Q762 219.7 762.3 220.6Q762.5 221.6 763.1 222Q763.7 222.5 764.7 222.5ZM775.6 226V208H779.8L780.2 210.6H780.4Q780.7 209.6 781.2 209Q781.7 208.3 782.4 207.9Q783.1 207.5 783.9 207.5Q784.3 207.5 784.7 207.6Q785.1 207.7 785.4 207.8V212.7H783.7Q782.9 212.7 782.3 213Q781.7 213.3 781.4 213.9Q781 214.4 780.8 215.3Q780.7 216.1 780.7 217.3V226ZM794.6 226.4Q792 226.4 790.3 225.4Q788.5 224.5 787.6 222.4Q786.8 220.3 786.8 217Q786.8 213.6 787.7 211.6Q788.6 209.5 790.3 208.5Q792.1 207.6 794.6 207.6Q797.1 207.6 798.8 208.5Q800.5 209.4 801.3 211.4Q802.2 213.4 802.2 216.8V217.9H792Q792 219.5 792.2 220.6Q792.5 221.6 793 222.2Q793.6 222.7 794.6 222.7Q795.3 222.7 795.7 222.5Q796.2 222.3 796.5 221.9Q796.8 221.5 797 220.9Q797.1 220.4 797.1 219.6H802.1Q802.1 221.3 801.6 222.6Q801.1 223.9 800.2 224.7Q799.2 225.6 797.8 226Q796.4 226.4 794.6 226.4ZM792 215.2H796.9Q796.9 214.1 796.8 213.4Q796.7 212.7 796.4 212.2Q796.1 211.7 795.7 211.5Q795.2 211.3 794.6 211.3Q793.7 211.3 793.2 211.7Q792.6 212.2 792.3 213Q792 213.9 792 215.2ZM815.8 226.4Q814.3 226.4 813.3 225.9Q812.3 225.4 811.9 224.5Q811.4 223.5 811.4 222.1V211.9H809.5V208H811.5L812.5 202.6H816.5V208H819.2V211.9H816.5V220.8Q816.5 221.6 816.7 222Q817 222.4 817.7 222.4H819.2V225.9Q818.6 226 818 226.1Q817.4 226.3 816.9 226.3Q816.3 226.4 815.8 226.4ZM821.9 226V201.2H827V209.8H827.2Q827.7 209.1 828.3 208.6Q829 208.1 829.8 207.8Q830.7 207.6 831.6 207.6Q833.3 207.6 834.3 208.2Q835.3 208.8 835.9 210Q836.4 211.2 836.4 213.1V226H831.3V214.2Q831.3 213.7 831.2 213.3Q831.1 212.8 830.8 212.5Q830.6 212.3 830.2 212.1Q829.9 212 829.4 212Q828.7 212 828.1 212.4Q827.6 212.9 827.3 213.6Q827 214.4 827 215.5V226ZM847.2 226.4Q844.5 226.4 842.8 225.4Q841 224.5 840.2 222.4Q839.3 220.3 839.3 217Q839.3 213.6 840.2 211.6Q841.1 209.5 842.9 208.5Q844.6 207.6 847.2 207.6Q849.7 207.6 851.4 208.5Q853 209.4 853.9 211.4Q854.7 213.4 854.7 216.8V217.9H844.5Q844.5 219.5 844.7 220.6Q845 221.6 845.6 222.2Q846.2 222.7 847.2 222.7Q847.8 222.7 848.3 222.5Q848.7 222.3 849 221.9Q849.3 221.5 849.5 220.9Q849.6 220.4 849.6 219.6H854.7Q854.6 221.3 854.2 222.6Q853.7 223.9 852.7 224.7Q851.8 225.6 850.4 226Q849 226.4 847.2 226.4ZM844.5 215.2H849.5Q849.5 214.1 849.3 213.4Q849.2 212.7 848.9 212.2Q848.7 211.7 848.2 211.5Q847.8 211.3 847.2 211.3Q846.3 211.3 845.7 211.7Q845.1 212.2 844.9 213Q844.6 213.9 844.5 215.2ZM860.5 232.9Q859.4 232.9 858.6 232.7Q857.7 232.5 857.3 232.3V228.9H859.2Q860 228.9 860.5 228.5Q861 228.1 861.2 227.5Q861.5 226.8 861.7 226L856.2 208H861.6L863.5 216.4Q863.6 216.9 863.7 217.6Q863.9 218.4 864 219.1Q864.2 219.8 864.3 220.4H864.5Q864.6 220 864.7 219.4Q864.8 218.9 864.9 218.3Q865.1 217.7 865.2 217.1Q865.3 216.6 865.4 216.1L867 208H872.1L867.1 225.9Q866.7 227.5 866.1 228.8Q865.6 230 864.8 231Q864.1 231.9 863 232.4Q862 232.9 860.5 232.9ZM886.6 226.4Q884 226.4 882.3 225.4Q880.6 224.4 879.8 222.3Q878.9 220.2 878.9 217Q878.9 213.7 879.8 211.6Q880.7 209.5 882.4 208.5Q884.1 207.5 886.6 207.5Q888.3 207.5 889.7 208Q891 208.4 892 209.3Q892.9 210.2 893.4 211.6Q893.9 213 893.9 215H888.9Q888.9 213.8 888.7 213Q888.5 212.2 888 211.8Q887.4 211.5 886.6 211.5Q885.7 211.5 885.2 211.9Q884.6 212.4 884.4 213.3Q884.1 214.3 884.1 215.9V218.2Q884.1 219.5 884.3 220.5Q884.6 221.5 885.2 222Q885.7 222.5 886.7 222.5Q887.5 222.5 888 222.1Q888.6 221.8 888.8 221Q889.1 220.2 889.1 218.9H893.9Q893.9 220.8 893.4 222.2Q893 223.6 892 224.5Q891.1 225.5 889.7 225.9Q888.3 226.4 886.6 226.4ZM897 226V201.2H902.1V209.8H902.3Q902.8 209.1 903.4 208.6Q904.1 208.1 904.9 207.8Q905.8 207.6 906.7 207.6Q908.3 207.6 909.4 208.2Q910.4 208.8 911 210Q911.5 211.2 911.5 213.1V226H906.4V214.2Q906.4 213.7 906.3 213.3Q906.2 212.8 905.9 212.5Q905.7 212.3 905.3 212.1Q905 212 904.5 212Q903.8 212 903.2 212.4Q902.7 212.9 902.4 213.6Q902.1 214.4 902.1 215.5V226ZM919.3 226.4Q918.3 226.4 917.4 226.1Q916.4 225.9 915.7 225.3Q915.1 224.7 914.7 223.7Q914.3 222.7 914.3 221.4Q914.3 219.7 914.9 218.5Q915.5 217.3 916.7 216.6Q918 215.8 919.8 215.5Q921.6 215.1 923.9 215.1V213.5Q923.9 212.8 923.7 212.4Q923.5 211.9 923.1 211.6Q922.6 211.4 921.9 211.4Q921.2 211.4 920.7 211.6Q920.3 211.9 920 212.3Q919.8 212.7 919.8 213.2V213.5H915Q914.9 213.4 914.9 213.2Q914.9 213.1 914.9 212.9Q914.9 211.2 915.8 210Q916.6 208.8 918.2 208.2Q919.8 207.6 922.1 207.6Q924 207.6 925.6 208.1Q927.2 208.6 928.1 209.9Q929 211.1 929 213.3V221.3Q929 221.8 929.3 222.2Q929.5 222.5 930 222.5H930.9V225.8Q930.4 226 929.6 226.2Q928.9 226.4 927.9 226.4Q927 226.4 926.2 226.1Q925.5 225.8 925 225.3Q924.6 224.8 924.4 224.1H924.2Q923.7 224.8 923.1 225.3Q922.4 225.8 921.5 226.1Q920.5 226.4 919.3 226.4ZM921.3 222.6Q921.9 222.6 922.4 222.3Q922.8 222.1 923.2 221.7Q923.5 221.3 923.7 220.7Q923.9 220.2 923.9 219.5V218Q922.3 218 921.3 218.3Q920.4 218.6 919.9 219.2Q919.5 219.8 919.5 220.6Q919.5 221.3 919.7 221.7Q919.9 222.1 920.3 222.4Q920.7 222.6 921.3 222.6ZM933 226V208H937.3L937.6 210.3H937.8Q938.4 209.4 939.1 208.8Q939.8 208.2 940.7 207.9Q941.6 207.6 942.6 207.6Q944.3 207.6 945.3 208.2Q946.4 208.8 946.9 210Q947.4 211.2 947.4 213.1V226H942.3V214.2Q942.3 213.7 942.2 213.3Q942.1 212.8 941.9 212.5Q941.7 212.3 941.3 212.1Q941 212 940.5 212Q939.7 212 939.2 212.4Q938.6 212.9 938.4 213.6Q938.1 214.4 938.1 215.5V226ZM954.1 232.9Q952.8 232.9 951.7 232.3Q950.7 231.7 950.1 230.7Q949.5 229.7 949.5 228.4Q949.5 227 950.2 226Q951 225 952.1 224.5Q951.3 224 950.8 223.2Q950.3 222.4 950.3 221.5Q950.3 220.3 951.1 219.4Q951.9 218.4 953.3 218.1Q952.1 217.2 951.5 216.1Q950.8 214.9 950.8 213.5Q950.8 211.5 951.7 210.2Q952.6 208.9 954.2 208.2Q955.8 207.6 957.9 207.6Q958.7 207.6 959.4 207.7Q960.1 207.7 960.6 207.9Q961.5 207.3 962 206.4Q962.4 205.6 962.5 204.7H966.6Q966.6 206.2 966.2 207.1Q965.8 208 965 208.5Q964.3 209.1 963.3 209.4Q964.1 210.2 964.6 211.2Q965 212.2 965 213.5Q965 215.3 964.2 216.6Q963.4 217.9 962 218.7Q960.6 219.4 958.7 219.4H956.7Q955.9 219.4 955.4 219.7Q955 219.9 955 220.5Q955 221.1 955.4 221.4Q955.8 221.7 956.7 221.7H961.6Q964.1 221.7 965.4 223.2Q966.6 224.7 966.6 226.9Q966.6 228.6 965.9 229.9Q965.1 231.3 963.7 232.1Q962.3 232.9 960.4 232.9ZM956.2 229.5H959.7Q960.3 229.5 960.7 229.3Q961.2 229 961.4 228.6Q961.7 228.2 961.7 227.6Q961.7 226.7 961.1 226.2Q960.6 225.7 959.8 225.7H956.2Q955.4 225.7 954.9 226.2Q954.3 226.7 954.3 227.6Q954.3 228.4 954.9 229Q955.4 229.5 956.2 229.5ZM957.9 216.2Q959 216.2 959.5 215.6Q960.1 214.9 960.1 213.5Q960.1 212.1 959.5 211.4Q959 210.7 957.9 210.7Q956.9 210.7 956.3 211.4Q955.8 212.1 955.8 213.5Q955.8 214.4 956 215Q956.3 215.6 956.7 215.9Q957.2 216.2 957.9 216.2ZM975.9 226.4Q973.3 226.4 971.6 225.4Q969.8 224.5 968.9 222.4Q968.1 220.3 968.1 217Q968.1 213.6 969 211.6Q969.9 209.5 971.6 208.5Q973.4 207.6 975.9 207.6Q978.5 207.6 980.1 208.5Q981.8 209.4 982.6 211.4Q983.5 213.4 983.5 216.8V217.9H973.3Q973.3 219.5 973.5 220.6Q973.8 221.6 974.4 222.2Q974.9 222.7 975.9 222.7Q976.6 222.7 977 222.5Q977.5 222.3 977.8 221.9Q978.1 221.5 978.3 220.9Q978.4 220.4 978.4 219.6H983.4Q983.4 221.3 982.9 222.6Q982.4 223.9 981.5 224.7Q980.5 225.6 979.1 226Q977.7 226.4 975.9 226.4ZM973.3 215.2H978.2Q978.2 214.1 978.1 213.4Q978 212.7 977.7 212.2Q977.4 211.7 977 211.5Q976.6 211.3 975.9 211.3Q975 211.3 974.5 211.7Q973.9 212.2 973.6 213Q973.4 213.9 973.3 215.2Z" fill="var(--muted)"/></svg></h1>
    <div class="side"><span class="ver">v__VERSION__</span>
      <button class="ghost" id="btnHistory" style="display:none">History &amp; undo</button>
      <button class="ghost" id="btnSources">Online sources</button>
      <button class="ghost" id="btnTheme" title="Change the app colors">&#127912; Colors</button></div>
  </header>

  <div id="themePanel" role="dialog" aria-label="Colors">
    <h2>Colors</h2>
    <div class="presets" id="themePresets"></div>
    <label class="crow">Buttons and bars<input type="color" id="th_head"></label>
    <label class="crow">Page background<input type="color" id="th_bg"></label>
    <label class="crow">Panels<input type="color" id="th_panel"></label>
    <label class="crow">Text<input type="color" id="th_text"></label>
    <label class="crow">Accent<input type="color" id="th_accent"></label>
    <div class="warn" id="themeWarn">These text and background colors are close together and may be hard to read.</div>
    <div class="hint">Remembered in this browser.</div>
    <div class="acts"><button class="ghost" id="themeReset">Reset to default</button><button id="themeClose">Done</button></div>
  </div>

  <section class="card" id="sourcesCard">
    <h2>Online sources</h2>
    <p class="hint" style="margin-top:0">Where titles, authors and series are checked, in this order. Audible and Open Library work without a key. Keys are free, saved where Shelf Auditor runs, and never shown again.</p>
    <div id="sourceList"></div>
    <div class="row" style="margin-top:14px"><button id="btnSaveSources">Save and test</button>
      <button class="ghost" id="btnCloseSources">Close</button></div>
  </section>

  <section class="card" id="historyCard">
    <h2>History &amp; undo</h2>
    <p class="hint" style="margin-top:0">Every change you applied, newest first. Undo puts the old values back in Audiobookshelf. An item that has been changed again since then is left alone.</p>
    <div id="historyList"></div>
  </section>

  <section class="card" id="connectCard">
    <h2>1 &middot; Connect to your server</h2>
    <div class="connected" id="connectedRow">
      <span>Connected to <b id="connectedUrl"></b> <span class="same" id="connectedSaved"></span></span>
      <button class="ghost" id="btnChange">Change server or key</button>
      <button class="ghost" id="btnForget">Forget saved key</button>
    </div>
    <div id="connectForm">
    <div class="row">
      <div class="grow"><label for="absUrl">Server URL</label>
        <input type="text" id="absUrl" placeholder="http://192.168.x.x:13378" style="width:100%"></div>
      <div class="grow"><label for="absToken">API key or token</label>
        <input type="password" id="absToken" placeholder="paste your API key or token" style="width:100%"></div>
      <div><label for="dashKey">Dashboard password <span style="font-weight:400">(only if set)</span></label>
        <input type="password" id="dashKey" placeholder="optional" style="min-width:140px"></div>
      <button id="btnConnect">Connect</button>
    </div>
    <div class="toggle" style="padding:12px 0 0"><input type="checkbox" id="remember" checked>
      <label for="remember" style="margin:0">Remember this connection, so I don't have to enter it again</label></div>
    <p class="hint">Find your key in Audiobookshelf: Settings &rarr; API Keys on newer versions, or Settings &rarr; Users &rarr; your account &rarr; API Token on older ones. It is saved where Shelf Auditor runs, not in this browser. Anyone who can open this page can then use the connection, so set a dashboard password if others share your network.</p>
    </div>
    <div class="notice" id="notice"></div>
  </section>

  <section class="card" id="scanCard" style="display:none">
    <h2>2 &middot; Scan a library</h2>
    <div class="row">
      <div><label for="libSelect">Library</label><select id="libSelect"></select></div>
      <div><label for="limit">Max items (0 = all)</label>
        <input type="number" id="limit" value="0" min="0" style="min-width:110px"></div>
      <div class="toggle"><input type="checkbox" id="verifyOnline" checked>
        <label for="verifyOnline" style="margin:0">Check online (<span id="onlineNames"></span>)</label> <button type="button" class="linkish" id="btnSources2">set up</button></div>
      <div class="toggle"><input type="checkbox" id="splitSubs" checked>
        <label for="splitSubs" style="margin:0">Split "Title: Subtitle" into the subtitle field</label></div>
      <button id="btnScan">Scan library</button>
      <button class="ghost" id="btnStop" style="display:none">Stop scan</button>
    </div>
    <div class="notice" id="sourceNotice"></div>
    <div id="progressWrap">
      <div class="bar"><div id="barFill"></div></div>
      <div id="progressLabel"></div>
    </div>
  </section>

  <nav class="tabs" id="tabs" style="display:none"></nav>
  <section class="results" id="results">
    <div class="toolbar">
      <button class="ghost" id="btnSelectBand">Select all in this tab</button>
      <button class="ghost" id="btnClear">Clear selection</button>
      <input type="text" id="filterBox" placeholder="filter by title or author..."
             style="min-width:200px;flex:1;max-width:320px">
      <button class="ghost" id="btnCsv">Export CSV report</button>
      <span class="spacer"></span>
      <span class="count-pill" id="countPill"></span>
    </div>
    <div id="itemList"></div>
  </section>

  <div class="applybar" id="doneBar">
    <span id="doneText" class="msg"></span>
    <button id="btnUndoLast">Undo these changes</button>
    <button class="ghost" id="btnDoneClose" style="background:transparent;color:inherit;border-color:currentColor">Close</button>
  </div>
  <div class="applybar" id="applyBar">
    <span id="applyCount" class="msg"></span>
    <button id="btnApply">Apply selected changes</button>
  </div>
</div>

<script>
const S = {url:'', token:'', proposals:[], band:'high', selected:new Set(), done:{}};
const $ = id => document.getElementById(id);
const esc = s => String(s??'').replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

async function post(path, body){
  const r = await fetch(path,{method:'POST',
    headers:{'Content-Type':'application/json','X-Shelf-Auditor':'1','X-Dash-Key':S.key||''},
    body:JSON.stringify(body)});
  const j = await r.json();
  if(!j.ok){ const e = new Error(j.error||'request failed'); e.needPassword = j.needPassword; throw e; }
  return j;
}

async function connect(quiet){
  $('btnConnect').disabled = true; $('btnConnect').textContent = 'Connecting...'; notice('');
  try{
    const j = await post('/api/connect',{url:S.url,token:S.token,remember:$('remember').checked});
    S.url = j.url; if(j.saved) S.token = '';        // from here on the saved key is used
    $('absToken').value = '';
    $('libSelect').innerHTML = j.libraries
      .map(l=>`<option value="${esc(l.id)}" ${l.mediaType==='podcast'?'disabled':''}>`+
              `${esc(l.name)}${l.mediaType==='podcast'?' (podcast - not supported)':''}</option>`).join('');
    $('connectedUrl').textContent = j.url;
    $('connectedSaved').textContent = j.saved ? '(remembered)' : '(not saved)';
    $('btnForget').style.display = j.saved ? '' : 'none';
    showForm(false); notice(j.warning);
    $('scanCard').style.display = 'block'; $('btnHistory').style.display = '';
  }catch(e){
    showForm(true); notice((quiet?'The saved connection did not work. ':'Could not connect. ')+e.message);
  }
  $('btnConnect').disabled = false; $('btnConnect').textContent = 'Connect';
}
function showForm(on){
  $('connectForm').style.display = on?'block':'none';
  $('connectedRow').style.display = on?'none':'flex';
}
function notice(text){ $('notice').textContent = text||''; $('notice').style.display = text?'block':'none'; }

$('btnConnect').onclick = () => {
  S.url = $('absUrl').value.trim(); S.token = $('absToken').value.trim(); S.key = $('dashKey').value;
  if(!S.token && !S.hasSaved && !S.locked) return notice('Enter both the server address and an API key.');
  if(S.locked){ S.locked = false; return start(); }
  connect(false);
};
$('btnChange').onclick = () => { $('absUrl').value = S.url; showForm(true); $('absToken').focus(); };
$('btnForget').onclick = async () => {
  if(!confirm('Forget the saved server address and API key? You will need to enter them next time.')) return;
  try{ await post('/api/forget',{}); }catch(e){ return notice(e.message); }
  location.reload();
};
async function start(){                                 // reuse the saved connection, if there is one
  try{
    const j = await post('/api/status',{});
    S.hasSaved = j.saved; showSources(j.sources);
    if(j.saved){ $('absUrl').value = S.url = j.url; S.token = ''; $('absToken').placeholder = 'saved - leave empty to use it'; connect(true); }
    else if($('absUrl').value.trim() && $('absToken').value.trim()){ S.url=$('absUrl').value.trim(); S.token=$('absToken').value.trim(); connect(false); }
  }catch(e){
    if(e.needPassword){ S.locked = true; $('dashKey').focus();
      notice(S.key ? e.message : 'Enter the dashboard password and press Connect.'); }
    else notice(e.message);
  }
}

$('btnScan').onclick = async () => {
  $('btnScan').disabled = true;
  $('btnStop').style.display = 'inline-block'; S.cancelScan = false;
  $('progressWrap').style.display = 'block';
  setProgress(0,'Listing library items...');
  S.proposals = []; S.selected.clear(); S.done = {}; $('doneBar').style.display = 'none'; $('sourceNotice').style.display = 'none';
  try{
    const lim = parseInt($('limit').value)||0;
    const j = await post('/api/items',{url:S.url,token:S.token,
      libraryId:$('libSelect').value, limit: lim||null});
    const ids = j.ids, verify = $('verifyOnline').checked,
          splitSubtitles = $('splitSubs').checked, BATCH = 12;
    for(let i=0;i<ids.length;i+=BATCH){
      if(S.cancelScan){ setProgress(i/ids.length, `Stopped at ${i} of ${ids.length} items`); break; }
      const chunk = ids.slice(i,i+BATCH);
      const res = await post('/api/propose',{url:S.url,token:S.token,ids:chunk,verify,splitSubtitles});
      S.proposals.push(...res.proposals);
      if(res.sourceProblems.length){ $('sourceNotice').style.display = 'block';
        $('sourceNotice').textContent = `Not checked everywhere. ${res.sourceProblems.join('. ')}. See Online sources.`; }
      setProgress(Math.min(1,(i+chunk.length)/ids.length),
        `Checked ${Math.min(i+chunk.length,ids.length)} of ${ids.length} items`);
      renderTabs();
    }
    if(!S.cancelScan) setProgress(1,`Done - ${ids.length} items checked`);
    renderTabs(); pickBand(defaultBand()); render();
  }catch(e){ alert('Scan failed: '+e.message); if(S.proposals.length){ pickBand(defaultBand()); render(); } }
  $('btnScan').disabled = false;
  $('btnStop').style.display = 'none';
};
$('btnStop').onclick = ()=>{ S.cancelScan = true; $('btnStop').disabled = true;
  setTimeout(()=>$('btnStop').disabled=false, 500); };

function setProgress(f,label){ $('barFill').style.width=(f*100)+'%'; $('progressLabel').textContent=label; }
const BANDS = [
  ['high','Verified fixes'],['review','Needs review'],['rules','Rule cleanups'],
  ['clean','Already clean'],['error','Errors']];
const byBand = b => S.proposals.filter(p=>p.band===b);
function defaultBand(){ for(const [b] of BANDS) if(byBand(b).length) return b; return 'high'; }

function renderTabs(){
  $('tabs').style.display='flex';
  $('tabs').innerHTML = BANDS.map(([b,label])=>
    `<button class="tab ${b} ${S.band===b?'active':''}" data-band="${b}">
       ${label}<span class="n">${byBand(b).length}</span></button>`).join('');
  [...$('tabs').children].forEach(t=>t.onclick=()=>{pickBand(t.dataset.band);render();});
}
function pickBand(b){ S.band=b; }

function diffField(k, cur, prop, changed){
  const c = Array.isArray(cur)? cur.join(', ') : cur;
  const p = Array.isArray(prop)? prop.join(', ') : prop;
  if(!changed) return `<div class="fieldrow"><span class="k">${k}</span><span class="same">${esc(p||c||'-')}</span></div>`;
  return `<div class="fieldrow"><span class="k">${k}</span>
    <span>${c?`<del>${esc(c)}</del> `:''}<ins>${esc(p||'(removed)')}</ins></span></div>`;
}
// Author / Series / Title, the order used everywhere on this page
function pathLine(v){
  return '<div class="path">'+[v.authors.join(', ')||'(no author)', seriesStr(v.series.slice(0,1)), v.title||'(no title)']
    .filter(Boolean).map(esc).join('<span class="sep">/</span>')+'</div>';
}
const ORDER = ['authors','series','title','subtitle'];
const seriesStr = arr => (arr||[]).map(s=>s.sequence?`${s.name} #${s.sequence}`:s.name).join('; ');

function render(){
  renderTabs();
  let list = byBand(S.band);
  const f = ($('filterBox').value||'').toLowerCase().trim();
  if(f) list = list.filter(p=>p.band==='error' ? p.id.includes(f) :
    (p.current.title+' '+p.proposed.title+' '+p.current.authors.join(' ')+' '
     +p.proposed.authors.join(' ')).toLowerCase().includes(f));
  $('results').style.display='block';
  $('countPill').textContent = `${list.length} item(s) - ${S.selected.size} selected`;
  $('itemList').innerHTML = list.map(p=>{
    if(p.band==='error') return `<div class="item"><span></span>
      <div class="fields"><div class="fieldrow"><span class="k">item</span>
      <span>${esc(p.id)}</span></div></div>
      <div class="badges"><span class="badge error">${esc(p.error||'error')}</span></div></div>`;
    const ch = new Set(p.changes||[]);
    const selectable = p.band!=='clean';
    return `<div class="item">
      <span>${selectable?`<input type="checkbox" data-id="${p.id}" ${S.selected.has(p.id)?'checked':''} aria-label="select item">`:''}</span>
      <div class="fields">
        ${pathLine(p.proposed)}
        ${diffField('author', p.current.authors, p.proposed.authors, ch.has('authors'))}
        ${(p.current.series.length||p.proposed.series.length)?diffField('series', seriesStr(p.current.series), seriesStr(p.proposed.series), ch.has('series')):''}
        ${diffField('title', p.current.title, p.proposed.title, ch.has('title'))}
        ${(p.current.subtitle||p.proposed.subtitle)?diffField('subtitle', p.current.subtitle, p.proposed.subtitle, ch.has('subtitle')):''}
      </div>
      <div class="badges">
        <span class="badge ${p.band}">${p.source==='rules'?'rule-based':esc(p.source)}</span>
        ${p.confidence?`<span class="badge ${p.band}">match ${(p.confidence*100).toFixed(0)}%</span>`:''}
        <span class="apply-state" data-state="${p.id}">${S.done[p.id]||''}</span>
      </div></div>`;
  }).join('') || `<div class="item"><span></span><div class="fields same">Nothing in this tab.</div></div>`;
  $('itemList').querySelectorAll('input[type=checkbox]').forEach(cb=>{
    cb.onchange = ()=>{ cb.checked?S.selected.add(cb.dataset.id):S.selected.delete(cb.dataset.id); syncApply(); };
  });
  syncApply();
}

function syncApply(){
  $('countPill').textContent = `${byBand(S.band).length} item(s) - ${S.selected.size} selected`;
  $('applyBar').style.display = S.selected.size? 'flex':'none';
  $('applyCount').textContent = `${S.selected.size} change(s) ready to write to your server`;
}

$('btnSelectBand').onclick = ()=>{ byBand(S.band).forEach(p=>{ if(p.band!=='clean'&&p.band!=='error') S.selected.add(p.id); }); render(); };
$('btnClear').onclick = ()=>{ S.selected.clear(); render(); };
$('filterBox').oninput = ()=> render();

$('btnCsv').onclick = ()=>{
  const rows = [['band','source','confidence','item_id','current_author','current_series','current_title','current_subtitle',
                 'proposed_author','proposed_series','proposed_title','proposed_subtitle','changed_fields']];
  S.proposals.forEach(p=>{
    if(p.band==='error'){ rows.push(['error','','',p.id,'','','','','','','','',p.error||'']); return; }
    rows.push([p.band,p.source,p.confidence??'',p.id,...[p.current,p.proposed].flatMap(v=>
      [v.authors.join('; '),seriesStr(v.series),v.title,v.subtitle]),(p.changes||[]).join('|')]);
  });
  const csv = rows.map(r=>r.map(v=>`"${String(v).replace(/"/g,'""')}"`).join(',')).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv],{type:'text/csv'}));
  a.download = 'shelf-auditor-report.csv'; a.click();
  URL.revokeObjectURL(a.href);
};

$('btnApply').onclick = async ()=>{
  const sel = S.proposals.filter(p=>S.selected.has(p.id));
  const tally = {authors:0,series:0,title:0,subtitle:0};
  sel.forEach(p=>(p.changes||[]).forEach(c=>tally[c]!==undefined&&tally[c]++));
  const lines = Object.entries(tally).filter(([,n])=>n)
    .map(([k,n])=>`  - ${n} ${k==='authors'?'author':k} fix(es)`).join('\n');
  if(!confirm(`About to write ${sel.length} item(s) to your Audiobookshelf server:\n\n${lines}\n\nYour audiobook files are not moved or renamed. You can undo this under History & undo.\nProceed?`)) return;
  $('btnApply').disabled = true; $('doneBar').style.display = 'none';
  let batchId = null, good = 0; const bad = [];
  try{
    for(let i=0;i<sel.length;i+=10){
      $('applyCount').textContent = `Writing ${i+1} of ${sel.length}...`;
      const changes = sel.slice(i,i+10).map(p=>({id:p.id, fields:p.changes, title:p.proposed.title,
        subtitle:p.proposed.subtitle, authors:p.proposed.authors, series:p.proposed.series}));
      const j = await post('/api/apply',{url:S.url,token:S.token,batchId,changes});
      batchId = j.batchId;
      for(const r of j.results){
        S.done[r.id] = r.ok ? `<span class="applied">applied &#10003;</span>${r.note?`<br>${esc(r.note)}`:''}`
                            : `<span class="failed">failed &#10007;</span><br>${esc(r.error)}`;
        if(r.ok){ good++; S.selected.delete(r.id); } else bad.push(r);
      }
    }
  }catch(e){ alert('Stopped: '+e.message+(good?`\n\n${good} item(s) were already written. You can undo them under History & undo.`:'')); }
  S.lastBatch = batchId; render();
  if(good||bad.length) showDone(`${good} item(s) applied${bad.length?`, ${bad.length} failed (see the rows)`:''}.`, good>0);
  $('btnApply').disabled = false;
  if($('historyCard').style.display==='block') loadHistory();
};
function showDone(text, undo){
  $('doneText').textContent = text; $('btnUndoLast').style.display = undo?'':'none'; $('doneBar').style.display = 'flex';
}
$('btnDoneClose').onclick = () => { $('doneBar').style.display = 'none'; };

// ---- history and undo ----
$('btnHistory').onclick = () => {
  const on = $('historyCard').style.display !== 'block';
  $('historyCard').style.display = on?'block':'none'; if(on) loadHistory();
};
async function loadHistory(){
  try{
    const j = await post('/api/history',{});
    $('historyList').innerHTML = j.batches.map(b=>`<div class="batch" data-b="${b.id}"><div class="head">
      <span class="when"><b>${esc(new Date(b.created).toLocaleString())}</b> &middot; ${b.total} item(s)${b.undone?`, ${b.undone} undone`:''}
        <br><span class="hint">${esc(b.server)}</span></span>
      <button class="ghost" data-act="show">Show items</button>
      <button data-act="undo" ${b.undone>=b.total?'disabled':''}>Undo all</button></div><div class="list"></div></div>`).join('')
      || '<div class="same">Nothing applied yet.</div>';
  }catch(e){ $('historyList').textContent = e.message; }
}
const items = async id => (await post('/api/history',{batchId:id})).changes;
async function showItems(box, id){
  const list = await items(id);
  box.innerHTML = list.map(c=>`<div class="item"><div class="fields">
    ${pathLine(c.state==='undone'?c.before:c.after)}
    ${ORDER.filter(f=>c.fields.includes(f)).map(f=>f==='series'?diffField(f,seriesStr(c.before[f]),seriesStr(c.after[f]),true):diffField(f==='authors'?'author':f,c.before[f],c.after[f],true)).join('')}
    </div><div class="badges" data-c="${c.id}">${c.state==='undone'?'<span class="same">undone</span>'
      :`<button class="ghost" data-undo="${c.id}">Undo</button>`}</div></div>`).join('');
}
async function undo(ids, progress){
  let good = 0; const bad = [];
  for(let i=0;i<ids.length;i+=10){
    progress(`Undoing ${i+1} of ${ids.length}...`);
    const j = await post('/api/undo',{url:S.url,token:S.token,changeIds:ids.slice(i,i+10)});
    j.results.forEach(r=>r.ok?good++:bad.push(r));
  }
  return {good, bad};
}
async function undoBatch(id){
  const list = (await items(id)).filter(c=>c.state!=='undone');
  if(!list.length) return showDone('Everything in this group is already undone.', false);
  if(!confirm(`Put the old values of ${list.length} item(s) back in Audiobookshelf?`)) return;
  const r = await undo(list.map(c=>c.id).reverse(), t=>showDone(t,false));
  const why = [...new Set(r.bad.map(b=>b.error))].join(' ');
  const failed = new Set(r.bad.map(b=>b.id));
  list.forEach(c=>{ if(!failed.has(c.id)) S.done[c.itemId] = '<span class="same">undone</span>'; });
  if(S.proposals.length) render();
  showDone(`${r.good} item(s) put back.${r.bad.length?` ${r.bad.length} not undone: ${why}`:''}`, false);
  if($('historyCard').style.display==='block') await loadHistory();
}
const guarded = fn => async (...a) => { try{ await fn(...a); }catch(e){ showDone('Undo stopped: '+e.message, false); } };
$('btnUndoLast').onclick = guarded(()=>undoBatch(S.lastBatch));
$('historyList').onclick = guarded(async ev => {
  const b = ev.target.closest('button'); if(!b) return;
  const batch = b.closest('.batch'), id = +batch.dataset.b, box = batch.querySelector('.list');
  if(b.dataset.act==='undo') return undoBatch(id);
  if(b.dataset.act==='show'){
    if(box.innerHTML){ box.innerHTML = ''; b.textContent = 'Show items'; return; }
    await showItems(box, id); b.textContent = 'Hide items'; return;
  }
  b.disabled = true;
  const r = await undo([+b.dataset.undo], ()=>{});
  if(r.good) await showItems(box, id);
  else { b.disabled = false; b.insertAdjacentHTML('afterend', `<span class="failed">${esc(r.bad[0].error)}</span>`); }
});

// ---- online sources ----
const SOURCE_HELP = {
  audible: 'Best for audiobooks, with series and numbers. No key needed.',
  hardcover: 'Good for series and reading order. Needs a free token: sign in at <a href="https://hardcover.app/account/api" target="_blank" rel="noopener">hardcover.app/account/api</a> and copy the token.',
  google: 'Works without a key, but Google then allows very few questions a day. Free key: <a href="https://console.cloud.google.com/apis/library/books.googleapis.com" target="_blank" rel="noopener">enable the Books API</a>, then Credentials &gt; Create credentials &gt; API key.',
  openlibrary: 'Free and open. No key needed. No series.'};
function showSources(list){
  S.sources = list;
  $('onlineNames').textContent = list.filter(s=>s.on&&(s.needs!=='required'||s.hasKey)).map(s=>s.name).join(', ')||'no source is on';
  $('sourceList').innerHTML = list.map(s=>`<div class="source" data-s="${s.id}">
    <label class="name"><input type="checkbox" class="on" ${s.on?'checked':''}> ${esc(s.name)}</label>
    <div><p class="hint">${SOURCE_HELP[s.id]}</p>
      ${s.regions?`<select class="region" aria-label="Audible store">${s.regions.map(([k,n])=>`<option value="${k}" ${k===s.region?'selected':''}>${esc(n)}</option>`).join('')}</select>`:''}
      ${s.needs!=='none'?`<input type="password" class="key" autocomplete="off" aria-label="${esc(s.name)} key" placeholder="${s.hasKey?'saved - leave empty to keep it':s.needs==='required'?'paste your token':'paste your key (optional)'}">
        ${s.hasKey?'<button type="button" class="linkish remove">remove key</button>':''}`:''}
      <div class="result"></div></div></div>`).join('');
}
async function saveSources(removeKey){
  const sources = {};
  document.querySelectorAll('.source').forEach(el=>{ const id = el.dataset.s;
    sources[id] = {on:el.querySelector('.on').checked, region:el.querySelector('.region')?.value,
                   key:el.querySelector('.key')?.value||'', removeKey:removeKey===id}; });
  showSources((await post('/api/sources',{sources})).sources);
}
function toggleSources(on){
  $('sourcesCard').style.display = on?'block':'none';
  if(on) $('sourcesCard').scrollIntoView({block:'nearest'});
}
$('btnSources').onclick = () => toggleSources($('sourcesCard').style.display!=='block');
$('btnSources2').onclick = () => toggleSources(true);
$('btnCloseSources').onclick = () => toggleSources(false);
$('btnSaveSources').onclick = async () => {
  const b = $('btnSaveSources'); b.disabled = true;
  try{
    await saveSources();
    await Promise.all(S.sources.map(async s=>{
      const out = document.querySelector(`.source[data-s="${s.id}"] .result`);
      if(!s.on){ out.textContent = 'Off'; return; }
      out.textContent = 'Testing...';
      const r = await post('/api/sources/test',{id:s.id});
      out.innerHTML = `<span class="${r.good?'applied':'failed'}">${esc(r.message)}</span>`;
    }));
  }catch(e){ alert(e.message); }
  b.disabled = false;
};
$('sourceList').onclick = async ev => {
  if(!ev.target.classList.contains('remove')) return;
  try{ await saveSources(ev.target.closest('.source').dataset.s); }catch(e){ alert(e.message); }
};

// ---- color panel ----
(function(){
  const T = window.Theme, panel = $('themePanel'), box = $('themePresets'); let cur = T.load();
  T.PRESETS.forEach(p=>{
    const b = document.createElement('button'); b.className = 'preset'; b.type = 'button';
    b.innerHTML = `<span class="sw"><i style="background:${p.head}"></i><i style="background:${p.bg}"></i><i style="background:${p.accent}"></i></span><span>${esc(p.n)}</span>`;
    b.onclick = ()=>{ cur = Object.fromEntries(T.KEYS.map(k=>[k,p[k]])); commit(); };
    box.appendChild(b);
  });
  function sync(){
    T.KEYS.forEach(k=>{ $('th_'+k).value = cur[k].toLowerCase(); });
    [...box.children].forEach((b,i)=>b.classList.toggle('on',T.KEYS.every(k=>T.PRESETS[i][k].toLowerCase()===cur[k].toLowerCase())));
    $('themeWarn').style.display = Math.min(T.ratio(cur.text,cur.panel),T.ratio(cur.text,cur.bg),T.ratio(cur.accent,cur.panel))<3?'block':'none';
  }
  function commit(){ T.apply(cur); T.save(cur); sync(); }
  T.KEYS.forEach(k=>$('th_'+k).addEventListener('input',e=>{ cur[k] = e.target.value; commit(); }));
  $('themeReset').onclick = ()=>{ cur = {...T.DEF}; commit(); };
  const close = ()=>{ panel.style.display = 'none'; };
  $('themeClose').onclick = close;
  $('btnTheme').onclick = e=>{ e.stopPropagation(); if(panel.style.display==='block') return close(); sync(); panel.style.display = 'block'; };
  document.addEventListener('click',e=>{ if(!panel.contains(e.target)) close(); });
  document.addEventListener('keydown',e=>{ if(e.key==='Escape') close(); });
})();

start();
</script>
</body>
</html>
""".replace("__VERSION__", __version__)


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8710"))
    local = f"http://localhost:{port}" if host in ("127.0.0.1", "0.0.0.0") else f"http://{host}:{port}"
    print(f"\n  Shelf Auditor v{__version__} - open  {local}\n", flush=True)
    LOOPBACK_ONLY = host == "127.0.0.1"
    from waitress import serve
    serve(app, host=host, port=port, threads=8)
