#!/usr/bin/env python3
"""
Smoke test for Shelf Auditor. Plain asserts-style checks, no pytest, no internet.

Guards the things that must not break:
  1. The Windows and Docker editions drifting apart, or versions disagreeing.
  2. A cleanup "fix" changing titles or names that were right.
  3. A weak online match supplying values.
  4. A scan writing anything, or an undo not putting back exactly what was there.
  5. A saved key reaching the browser, or another address.

Run:  python tests/test_smoke.py
Exits non-zero (and prints what failed) on any problem.
"""
import filecmp
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "docker"))
sys.dont_write_bytecode = True
DATA = os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-auditor-test-")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

failures = []


def check(label, got, want=True):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        print(f"          got  {got!r}\n          want {want!r}")
        failures.append(label)


def section(title):
    print(f"\n== {title} ==")


def read(*rel):
    with open(os.path.join(ROOT, *rel), encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------
section("Editions and versions")
# ---------------------------------------------------------------------------
check("shelf_auditor.py identical in docker/ and windows/",
      filecmp.cmp(os.path.join(ROOT, "docker", "shelf_auditor.py"),
                  os.path.join(ROOT, "windows", "shelf_auditor.py"), shallow=False))
try:
    compile(read("windows", "ShelfAuditor.pyw"), "ShelfAuditor.pyw", "exec")
    check("Windows launcher compiles", True)
except SyntaxError as e:
    check(f"Windows launcher compiles ({e})", False)

import shelf_auditor as sa  # noqa: E402

check("version is X.Y.Z", bool(re.fullmatch(r"\d+\.\d+\.\d+", sa.__version__)))
check("README badge shows the version", re.findall(r"badge/version-([^-]+)-", read("README.md")), [sa.__version__])
check("CHANGELOG has a section for the version", f"## [{sa.__version__}] - " in read("CHANGELOG.md"))
leftovers = [p for p in ("shelf_auditor.py", "Dockerfile", "docker-compose.yml", "Start Shelf Auditor.bat",
                         ".github/workflows/docker.yml") if os.path.exists(os.path.join(ROOT, *p.split("/")))]
check("no files left over from the layout before docker/ and windows/ (delete them)", leftovers, [])


# ---------------------------------------------------------------------------
section("Titles: (title, subtitle, series, number)")
# ---------------------------------------------------------------------------
for raw, want in {
    "Dresden Files 03 - Grave Peril": ("Grave Peril", None, "Dresden Files", "3"),
    "Mistborn #2: The Well of Ascension": ("The Well of Ascension", None, "Mistborn", "2"),
    "Dune (Dune #1)": ("Dune", None, "Dune", "1"),
    "Mistborn: The Final Empire (Mistborn, Book 1) (Unabridged)": ("Mistborn", "The Final Empire", "Mistborn", "1"),
    "Project Hail Mary [Audiobook] (2021)": ("Project Hail Mary", None, None, None),
    "THE HOBBIT [Audiobook]": ("The Hobbit", None, None, None),
    # numbers that belong to the title must stay there
    "Fahrenheit 451: A Novel": ("Fahrenheit 451: A Novel", None, None, None),
    "Catch-22: A Novel": ("Catch-22: A Novel", None, None, None),
    "Apollo 13: The Lost Moon": ("Apollo 13", "The Lost Moon", None, None),
    "1984": ("1984", None, None, None),
}.items():
    check(raw, sa.clean_title(raw), want)
check("subtitle split can be switched off",
      sa.clean_title("Mistborn: The Final Empire", split_subtitle=False)[:2], ("Mistborn: The Final Empire", None))


# ---------------------------------------------------------------------------
section("Authors")
# ---------------------------------------------------------------------------
for raw, want in [
    (["Sanderson, Brandon"], ["Brandon Sanderson"]),
    (["J.K. Rowling", "J K Rowling"], ["J. K. Rowling"]),
    (["Tolkien, J.R.R."], ["J. R. R. Tolkien"]),
    (["JAMES S.A. COREY"], ["James S. A. Corey"]),
    (["Owen King and Stephen King (Narrator: Marin Ireland)"], ["Owen King", "Stephen King"]),
    # must NOT change or merge
    (["Malcolm X"], ["Malcolm X"]),
    (["Robert Jordan", "Robert Jordan Jr."], ["Robert Jordan", "Robert Jordan Jr."]),
    (["Stephen King", "Owen King"], ["Stephen King", "Owen King"]),
]:
    check(" + ".join(raw), sa.clean_authors(raw), want)


# ---------------------------------------------------------------------------
section("Scan and apply against a stand-in Audiobookshelf")
# ---------------------------------------------------------------------------
BOOKS = {
    "a": ("Dresden Files 03 - Grave Peril (Unabridged)", ["Butcher, Jim"]),
    "b": ("Harry Potter and the Goblet of Fire", ["J.K. Rowling"]),
    "c": ("Fahrenheit 451", ["Ray Bradbury"]),
    "d": ("Foundation (Unabridged)", ["Isaac Asimov"]),
    "e": ("Carrie", ["STEPHEN KING"]),
}
ORIGINAL = {k: {"title": t, "subtitle": None, "series": [], "authors": [{"id": n, "name": n} for n in a]}
            for k, (t, a) in BOOKS.items()}
DB = json.loads(json.dumps(ORIGINAL))
WRITES = {}


class FakeABS(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer good":
            return self.reply(401, {})
        path = self.path.split("?")[0]
        if path == "/api/libraries":
            return self.reply(200, {"libraries": [{"id": "L", "name": "Audiobooks", "mediaType": "book"}]})
        if path == "/api/libraries/L/items":
            return self.reply(200, {"results": [{"id": k} for k in BOOKS]})
        key = path.rsplit("/", 1)[1]
        self.reply(200, {"id": key, "mediaType": "book", "media": {"metadata": DB[key]}})

    def do_PATCH(self):
        meta = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["metadata"]
        WRITES[self.path] = json.loads(json.dumps(meta))
        book = DB[self.path.split("/")[3]]
        # like the real one: a change of capitals alone in author names is ignored
        if "authors" in meta and sorted(a["name"].lower() for a in meta["authors"]) == \
                sorted(a["name"].lower() for a in book["authors"]):
            del meta["authors"]
        book.update(meta)
        self.reply(200, {"updated": True})


server = ThreadingHTTPServer(("127.0.0.1", 0), FakeABS)
threading.Thread(target=server.serve_forever, daemon=True).start()
who = {"url": f"http://127.0.0.1:{server.server_port}", "token": "good"}
sa.SESSION.trust_env = False      # a proxy setting must not get in the way
web = sa.app.test_client()


HEAD = {"X-Shelf-Auditor": "1"}


def post(path, **extra):
    return web.post(path, json={**who, **extra}, headers=HEAD)


def propose(ids, verify):
    return {p["id"]: p for p in post("/api/propose", ids=ids, verify=verify).get_json()["proposals"]}


def online(title, authors):
    sa.VERIFY_CACHE.clear()
    sa.active_sources = lambda: [("audible", "Audible", lambda t, a, conf: [
        {"title": title, "subtitle": None, "authors": authors, "series": None}], {})]


page = web.get("/").get_data(as_text=True)
check("page title carries the version", f"<title>Shelf Auditor v{sa.__version__}</title>" in page)
check("connect lists the libraries", post("/api/connect").get_json()["libraries"][0]["name"], "Audiobooks")
check("a wrong token is refused", post("/api/connect", token="bad").status_code, 400)
ids = post("/api/items", libraryId="L").get_json()["ids"]
found = propose(ids, verify=False)
check("results land in the right tabs", {k: p["band"] for k, p in found.items()},
      {"a": "rules", "b": "rules", "c": "clean", "d": "rules", "e": "rules"})

online("Harry Potter and the Goblet of Fire", ["J.K. Rowling"])
p = propose(["b"], verify=True)["b"]
check("a strong match is a verified fix, initials in house style",
      (p["band"], p["proposed"]["authors"]), ("high", ["J. K. Rowling"]))
online("Foundation and Empire", ["Isaac Asimov"])
p = propose(["d"], verify=True)["d"]
check("a middling match (the sequel) goes to review and must NOT supply its title",
      (p["band"], p["proposed"]["title"]), ("review", "Foundation"))
online("Foundation Repair for Homeowners", ["Somebody Else"])
p = propose(["d"], verify=True)["d"]
check("a different book must NOT match", (p["band"], p["proposed"]["title"]), ("rules", "Foundation"))
check("scanning wrote nothing", WRITES, {})

first = post("/api/apply", changes=[{"id": "a", "fields": found["a"]["changes"], **found["a"]["proposed"]}]).get_json()
check("apply writes the approved item and no other", WRITES, {"/api/items/a/media": {
    "title": "Grave Peril", "authors": [{"name": "Jim Butcher"}],
    "series": [{"name": "Dresden Files", "sequence": "3"}]}})
r = post("/api/apply", changes=[{"id": "e", "fields": ["authors"], **found["e"]["proposed"]}]).get_json()["results"][0]
check("a change Audiobookshelf ignores is NOT reported as applied", r["ok"], False)


# ---------------------------------------------------------------------------
section("Undo")
# ---------------------------------------------------------------------------
def in_batch(batch_id):
    return post("/api/history", batchId=batch_id).get_json()["changes"]


def undo(changes):
    return post("/api/undo", changeIds=[c["id"] for c in changes]).get_json()["results"]


second = post("/api/apply", changes=[{"id": "a", "fields": ["title"], **found["a"]["proposed"], "title": "Newer"}]).get_json()
check("history lists both groups, newest first",
      [b["id"] for b in post("/api/history").get_json()["batches"]], [second["batchId"], first["batchId"]])
check("an item changed again since must NOT be undone",
      (undo(in_batch(first["batchId"]))[0].get("skipped"), DB["a"]["title"]), (True, "Newer"))
undo(in_batch(second["batchId"]))
check("undoing the newer change works", DB["a"]["title"], "Grave Peril")
check("then the older one can be undone", undo(in_batch(first["batchId"]))[0]["ok"])
check("everything is back exactly as it was",
      [(d["title"], d["subtitle"], [a["name"] for a in d["authors"]], d["series"]) for d in DB.values()],
      [(d["title"], d["subtitle"], [a["name"] for a in d["authors"]], d["series"]) for d in ORIGINAL.values()])
check("undoing twice does nothing", undo(in_batch(first["batchId"]))[0]["ok"], False)


# ---------------------------------------------------------------------------
section("Saved connection and online sources")
# ---------------------------------------------------------------------------
check("not saved unless asked", (post("/api/connect").get_json()["saved"], sa.saved_connection()), (False, {}))
r = post("/api/connect", remember=True)
check("saved when asked", (r.get_json()["saved"], sa.saved_connection()), (True, who))
check("the key is not sent back", "good" not in r.get_data(as_text=True))
check("the saved connection works without typing it", web.post("/api/connect", json={}, headers=HEAD).status_code, 200)
check("the saved key must NOT go to another address",
      web.post("/api/connect", json={"url": "http://127.0.0.1:1"}, headers=HEAD).get_json()["error"][:26],
      "That isn't the saved address"[:26])
r = post("/api/sources", sources={"hardcover": {"on": True, "key": "secret-1"}, "google": {"on": False},
                                  "audible": {"on": True, "region": "uk"}, "openlibrary": {"on": True}})
check("source keys are saved but never sent back",
      ("secret-1" in r.get_data(as_text=True), sa.source_conf()["hardcover"]["key"]), (False, "secret-1"))
post("/api/sources", sources={"hardcover": {"on": True, "key": ""}})
check("an empty key box keeps the saved key", sa.source_conf()["hardcover"]["key"], "secret-1")
check("region and off switch are remembered",
      (sa.source_conf()["audible"]["region"], sa.source_conf()["google"]["on"]), ("uk", False))
web.post("/api/forget", json={}, headers=HEAD)
check("forgetting the connection keeps the sources",
      (sa.saved_connection(), sa.source_conf()["hardcover"]["key"]), ({}, "secret-1"))
post("/api/sources", sources={"hardcover": {"on": True, "removeKey": True}})
check("a key can be removed", sa.source_conf()["hardcover"]["key"], "")
sa.ask = lambda *a, **k: {"data": {"search": {"results": {"hits": [{"document": {
    "title": "Leviathan Wakes", "author_names": ["James S.A. Corey"],
    "featured_series": {"series": {"name": "The Expanse"}}, "featured_series_position": 1.0}}]}}}}
check("Hardcover answers are read, series number included", sa.hardcover_lookup("x", [], {"key": "k"})[0]["series"],
      {"name": "The Expanse", "sequence": "1"})


# ---------------------------------------------------------------------------
section("Who may ask")
# ---------------------------------------------------------------------------
check("requests without the page's own header are refused", web.post("/api/connect", json=who).status_code, 403)
sa.LOOPBACK_ONLY = True
check("on Windows, other host names are refused",
      web.post("/api/status", json={}, headers={**HEAD, "Host": "elsewhere.test:8710"}).status_code, 403)
sa.LOOPBACK_ONLY = False

sa.DASH_KEY = "pw"
check("dashboard password is required when set", post("/api/connect").status_code, 401)
check("dashboard password is accepted",
      web.post("/api/connect", json=who, headers={**HEAD, "X-Dash-Key": "pw"}).status_code, 200)


server.shutdown()
shutil.rmtree(DATA, ignore_errors=True)


# ---------------------------------------------------------------------------
if failures:
    print(f"\n{len(failures)} check(s) FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("\nAll smoke checks passed.")
