#!/usr/bin/env python3
"""
Shelf Auditor
=============
A web dashboard that scans your Audiobookshelf library, checks every title and
author against Audible, Google Books and Open Library, tidies them up, and
shows you each proposed change. Nothing is written to your server until you
review and click Apply. Files on disk are never touched.

    pip install -r requirements.txt
    python shelf_auditor.py --open        ->  http://localhost:8710

Settings (environment): HOST, PORT, DASHBOARD_PASSWORD
"""

import os
import re
import sys
import threading
import time
import webbrowser
import difflib
import concurrent.futures
from urllib.parse import quote

import requests
from flask import Flask, request, jsonify, Response

__version__ = "1.2.0"

app = Flask(__name__)
HTTP_TIMEOUT = 12

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": f"ShelfAuditor/{__version__}"})
DASH_KEY = os.environ.get("DASHBOARD_PASSWORD", "")
VERIFY_CACHE = {}


@app.before_request
def _gate():
    """Optional protection for shared networks: set DASHBOARD_PASSWORD in the
    environment and the API will require it from the Connect panel."""
    if DASH_KEY and request.path.startswith("/api/"):
        if request.headers.get("X-Dash-Key", "") != DASH_KEY:
            return jsonify({"ok": False,
                            "error": "Dashboard password required or incorrect"}), 401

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


def audible_lookup(title, authors):
    q = quote(f"{title} {authors[0] if authors else ''}".strip())
    url = (f"https://api.audible.com/1.0/catalog/products?num_results=6"
           f"&products_sort_by=Relevance&keywords={q}"
           f"&response_groups=contributors,product_attrs,series")
    r = SESSION.get(url, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    cands = []
    for p in r.json().get("products", []):
        if not p.get("title"):
            continue
        cands.append({
            "title": p["title"],
            "subtitle": p.get("subtitle"),
            "authors": [a["name"] for a in p.get("authors", []) if a.get("name")],
            "series": ({"name": p["series"][0].get("title"),
                        "sequence": p["series"][0].get("sequence")}
                       if p.get("series") else None),
            "source": "Audible",
        })
    return cands


def google_books_lookup(title, authors):
    q = f'intitle:"{title}"'
    if authors:
        q += f' inauthor:"{authors[0]}"'
    url = f"https://www.googleapis.com/books/v1/volumes?q={quote(q)}&maxResults=6"
    r = SESSION.get(url, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    cands = []
    for item in r.json().get("items", []) or []:
        v = item.get("volumeInfo", {})
        if not v.get("title"):
            continue
        cands.append({
            "title": v["title"],
            "subtitle": v.get("subtitle"),
            "authors": v.get("authors", []),
            "series": None,
            "source": "Google Books",
        })
    return cands


def openlibrary_lookup(title, authors):
    q = quote(title)
    url = f"https://openlibrary.org/search.json?title={q}&limit=6"
    r = SESSION.get(url, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    cands = []
    for d in r.json().get("docs", []):
        if not d.get("title"):
            continue
        cands.append({
            "title": d["title"],
            "subtitle": d.get("subtitle"),
            "authors": d.get("author_name", []),
            "series": None,
            "source": "OpenLibrary",
        })
    return cands


SOURCES = [audible_lookup, google_books_lookup, openlibrary_lookup]


def verify_online(title, authors):
    """Returns (best_candidate, score) or (None, 0). Results are cached for
    the lifetime of the process so re-scans don't re-query the internet."""
    key = (_norm(title), _norm(authors[0]) if authors else "")
    if key in VERIFY_CACHE:
        return VERIFY_CACHE[key]
    best, best_score = None, 0.0
    for fn in SOURCES:
        try:
            time.sleep(0.1)  # be polite to public APIs
            for cand in fn(title, authors):
                sc = _score_candidate(cand, title, authors)
                if sc > best_score:
                    best, best_score = cand, sc
        except Exception:
            continue  # a source being down should not kill the scan
        if best_score >= 0.95:
            break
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


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

@app.post("/api/connect")
def api_connect():
    d = request.get_json(force=True)
    try:
        data = abs_get(d["url"], d["token"], "/api/libraries")
        libs = [{"id": l["id"], "name": l["name"], "mediaType": l.get("mediaType")}
                for l in data.get("libraries", [])]
        return jsonify({"ok": True, "libraries": libs})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/items")
def api_items():
    d = request.get_json(force=True)
    try:
        ids, page = [], 0
        while True:
            data = abs_get(d["url"], d["token"],
                           f"/api/libraries/{d['libraryId']}/items",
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
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/propose")
def api_propose():
    d = request.get_json(force=True)
    base, token = d["url"], d["token"]
    verify = bool(d.get("verify", True))
    split_sub = bool(d.get("splitSubtitles", True))

    def work(item_id):
        try:
            item = abs_get(base, token, f"/api/items/{item_id}")
            return build_proposal(item, verify, split_sub)
        except Exception as e:
            return {"id": item_id, "band": "error", "error": str(e)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        proposals = list(pool.map(work, d.get("ids", [])))
    return jsonify({"ok": True, "proposals": proposals})


@app.post("/api/apply")
def api_apply():
    d = request.get_json(force=True)
    results = []
    for ch in d.get("changes", []):
        meta = {"title": ch["title"],
                "subtitle": ch.get("subtitle") or None,
                "authors": [{"name": a} for a in ch.get("authors", []) if a],
                "series": [{"name": s["name"],
                            "sequence": str(s["sequence"]) if s.get("sequence") else None}
                           for s in ch.get("series", []) if s.get("name")]}
        try:
            abs_patch(d["url"], d["token"], f"/api/items/{ch['id']}/media",
                      {"metadata": meta})
            results.append({"id": ch["id"], "ok": True})
        except Exception as e:
            results.append({"id": ch["id"], "ok": False, "error": str(e)})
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

  header{display:flex;align-items:center;gap:14px;border-bottom:3px solid var(--ink);
         padding-bottom:14px;margin-bottom:26px;flex-wrap:wrap}
  h1{font-size:26px;font-weight:800;font-stretch:80%;letter-spacing:.01em;margin:0;
     text-transform:uppercase}
  header .mark{width:52px;height:52px;flex:none}
  h1{line-height:1.15}
  h1 .ver{font-family:var(--mono);font-size:13px;font-weight:500;font-stretch:100%;letter-spacing:0;
          text-transform:none;color:var(--teal);margin-left:6px}
  header .sub{color:var(--muted);font-size:13px;display:block}

  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:18px 20px;margin-bottom:18px}
  .card h2{margin:0 0 12px;font-size:13px;font-weight:700;text-transform:uppercase;
           letter-spacing:.08em;color:var(--muted)}
  .row{display:flex;gap:12px;flex-wrap:wrap;align-items:end}
  label{display:block;font-size:12px;color:var(--muted);margin-bottom:4px}
  input[type=text],input[type=password],input[type=number],select{
    font:inherit;padding:9px 11px;border:1px solid var(--line);border-radius:7px;
    background:#fff;min-width:180px}
  input:focus,select:focus,button:focus-visible{outline:2px solid var(--teal);outline-offset:1px}
  .grow{flex:1;min-width:240px}
  button{font:inherit;font-weight:600;padding:9px 18px;border-radius:7px;cursor:pointer;
         border:1px solid var(--ink);background:var(--ink);color:#fff}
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
  .tab.active{border-color:var(--ink);background:#fff;transform:translateY(1px)}
  .tab.high .n{color:var(--teal)} .tab.review .n{color:var(--amber)}
  .tab.rules .n{color:var(--ink)} .tab.clean .n,.tab.error .n{color:var(--muted)}

  .results{border:1px solid var(--ink);border-radius:0 10px 10px 10px;background:#fff;display:none}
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

  .applybar{position:sticky;bottom:0;background:var(--ink);color:#fff;border-radius:10px;
            padding:12px 18px;display:none;align-items:center;gap:14px;margin-top:18px}
  .applybar button{background:var(--teal);border-color:var(--teal)}
  @media (max-width:640px){
    .item{grid-template-columns:26px 1fr}.badges{grid-column:2;flex-direction:row}
    .fieldrow{grid-template-columns:1fr}
  }
  @media (prefers-reduced-motion: reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" class="mark" aria-hidden="true"><rect width="512" height="512" rx="112" fill="#19231F"/><rect x="76" y="122" width="56" height="270" rx="6" fill="#EEF1ED"/><rect x="140" y="186" width="50" height="206" rx="6" fill="#C4524A"/><path d="M224 230 L292 350 L408 106" fill="none" stroke="#35BFA9" stroke-width="56" stroke-linejoin="miter"/><path d="M76 158h56M76 176h56M140 346h50" stroke="#19231F" stroke-width="8"/><path d="M365.6 127.2 L418.4 152.2 M357.6 144.1 L410.4 169.1" stroke="#19231F" stroke-width="8"/><rect x="56" y="386" width="400" height="28" rx="6" fill="#EEF1ED"/></svg>
    <div><h1>Shelf Auditor <span class="ver">v__VERSION__</span></h1>
    <span class="sub">verify &amp; clean Audiobookshelf metadata &middot; dry-run first, nothing changes until you apply</span></div>
  </header>

  <section class="card" id="connectCard">
    <h2>1 &middot; Connect to your server</h2>
    <div class="row">
      <div class="grow"><label for="absUrl">Server URL</label>
        <input type="text" id="absUrl" placeholder="http://192.168.1.50:13378" style="width:100%"></div>
      <div class="grow"><label for="absToken">API token</label>
        <input type="password" id="absToken" placeholder="paste your API token" style="width:100%"></div>
      <div><label for="dashKey">Dashboard password <span style="font-weight:400">(only if set)</span></label>
        <input type="password" id="dashKey" placeholder="optional" style="min-width:140px"></div>
      <button id="btnConnect">Connect</button>
    </div>
    <p class="hint">Find your token in Audiobookshelf: Settings &rarr; API Keys on newer versions, or Settings &rarr; Users &rarr; your account &rarr; API Token on older ones. The token is used only to reach your own server and is never saved.</p>
  </section>

  <section class="card" id="scanCard" style="display:none">
    <h2>2 &middot; Scan a library</h2>
    <div class="row">
      <div><label for="libSelect">Library</label><select id="libSelect"></select></div>
      <div><label for="limit">Max items (0 = all)</label>
        <input type="number" id="limit" value="0" min="0" style="min-width:110px"></div>
      <div class="toggle"><input type="checkbox" id="verifyOnline" checked>
        <label for="verifyOnline" style="margin:0">Verify against Audible / Google Books / OpenLibrary</label></div>
      <div class="toggle"><input type="checkbox" id="splitSubs" checked>
        <label for="splitSubs" style="margin:0">Split "Title: Subtitle" into the subtitle field</label></div>
      <button id="btnScan">Scan library</button>
      <button class="ghost" id="btnStop" style="display:none">Stop scan</button>
    </div>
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

  <div class="applybar" id="applyBar">
    <span id="applyCount"></span>
    <span class="spacer" style="flex:1"></span>
    <button id="btnApply">Apply selected changes</button>
  </div>
</div>

<script>
const S = {url:'', token:'', proposals:[], band:'high', selected:new Set()};
const $ = id => document.getElementById(id);
const esc = s => String(s??'').replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

async function post(path, body){
  const r = await fetch(path,{method:'POST',
    headers:{'Content-Type':'application/json','X-Dash-Key':S.key||''},
    body:JSON.stringify(body)});
  const j = await r.json();
  if(!j.ok) throw new Error(j.error||'request failed');
  return j;
}

$('btnConnect').onclick = async () => {
  S.url = $('absUrl').value.trim(); S.token = $('absToken').value.trim();
  S.key = $('dashKey').value;
  if(!S.url || !S.token) return alert('Enter both the server URL and an API token.');
  $('btnConnect').disabled = true; $('btnConnect').textContent = 'Connecting...';
  try{
    const j = await post('/api/connect',{url:S.url,token:S.token});
    $('libSelect').innerHTML = j.libraries
      .map(l=>`<option value="${l.id}" ${l.mediaType==='podcast'?'disabled':''}>`+
              `${esc(l.name)}${l.mediaType==='podcast'?' (podcast - not supported)':''}</option>`).join('');
    $('scanCard').style.display = 'block';
    $('btnConnect').textContent = 'Connected';
  }catch(e){
    alert('Could not connect: '+e.message);
    $('btnConnect').disabled = false; $('btnConnect').textContent = 'Connect';
  }
};

$('btnScan').onclick = async () => {
  $('btnScan').disabled = true;
  $('btnStop').style.display = 'inline-block'; S.cancelScan = false;
  $('progressWrap').style.display = 'block';
  setProgress(0,'Listing library items...');
  S.proposals = []; S.selected.clear();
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
      setProgress(Math.min(1,(i+chunk.length)/ids.length),
        `Checked ${Math.min(i+chunk.length,ids.length)} of ${ids.length} items`);
      renderTabs();
    }
    if(!S.cancelScan) setProgress(1,`Done - ${ids.length} items checked`);
    renderTabs(); pickBand(defaultBand()); render();
  }catch(e){ alert('Scan failed: '+e.message); }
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
        ${diffField('title', p.current.title, p.proposed.title, ch.has('title'))}
        ${(p.current.subtitle||p.proposed.subtitle)?diffField('subtitle', p.current.subtitle, p.proposed.subtitle, ch.has('subtitle')):''}
        ${diffField('authors', p.current.authors, p.proposed.authors, ch.has('authors'))}
        ${(p.current.series.length||p.proposed.series.length)?diffField('series', seriesStr(p.current.series), seriesStr(p.proposed.series), ch.has('series')):''}
      </div>
      <div class="badges">
        <span class="badge ${p.band}">${p.source==='rules'?'rule-based':esc(p.source)}</span>
        ${p.confidence?`<span class="badge ${p.band}">match ${(p.confidence*100).toFixed(0)}%</span>`:''}
        <span class="apply-state" data-state="${p.id}"></span>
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
  const rows = [['band','source','confidence','item_id','current_title','proposed_title',
                 'current_authors','proposed_authors','current_series','proposed_series','changed_fields']];
  S.proposals.forEach(p=>{
    if(p.band==='error'){ rows.push(['error','','',p.id,'','','','','','',p.error||'']); return; }
    rows.push([p.band,p.source,p.confidence??'',p.id,p.current.title,p.proposed.title,
      p.current.authors.join('; '),p.proposed.authors.join('; '),
      seriesStr(p.current.series),seriesStr(p.proposed.series),(p.changes||[]).join('|')]);
  });
  const csv = rows.map(r=>r.map(v=>`"${String(v).replace(/"/g,'""')}"`).join(',')).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv],{type:'text/csv'}));
  a.download = 'shelf-auditor-report.csv'; a.click();
  URL.revokeObjectURL(a.href);
};

$('btnApply').onclick = async ()=>{
  const sel = S.proposals.filter(p=>S.selected.has(p.id));
  const tally = {title:0,subtitle:0,authors:0,series:0};
  sel.forEach(p=>(p.changes||[]).forEach(c=>tally[c]!==undefined&&tally[c]++));
  const lines = Object.entries(tally).filter(([,n])=>n)
    .map(([k,n])=>`  - ${n} ${k} fix(es)`).join('\n');
  if(!confirm(`About to write ${sel.length} item(s) to your Audiobookshelf server:\n\n${lines}\n\nFiles on disk are NOT moved or renamed - only library metadata changes.\nProceed?`)) return;
  $('btnApply').disabled = true;
  const changes = sel.map(p=>({
    id:p.id, title:p.proposed.title, subtitle:p.proposed.subtitle,
    authors:p.proposed.authors, series:p.proposed.series}));
  try{
    const j = await post('/api/apply',{url:S.url,token:S.token,changes});
    for(const r of j.results){
      const el = document.querySelector(`[data-state="${r.id}"]`);
      if(el) el.innerHTML = r.ok? '<span class="applied">applied &#10003;</span>'
                               : `<span class="failed" title="${esc(r.error)}">failed &#10007;</span>`;
      if(r.ok) S.selected.delete(r.id);
    }
    syncApply();
  }catch(e){ alert('Apply failed: '+e.message); }
  $('btnApply').disabled = false;
};
</script>
</body>
</html>
""".replace("__VERSION__", __version__)


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8710"))
    local = f"http://localhost:{port}" if host in ("127.0.0.1", "0.0.0.0") else f"http://{host}:{port}"
    print(f"\n  Shelf Auditor v{__version__} - open  {local}\n")
    if "--open" in sys.argv:
        threading.Timer(1.5, webbrowser.open, [local]).start()
    app.run(host=host, port=port, debug=False)
