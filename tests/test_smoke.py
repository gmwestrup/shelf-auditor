#!/usr/bin/env python3
"""
Smoke test for Shelf Auditor. Plain asserts-style checks, no pytest, no internet.

Guards the things that must not break:
  1. The Windows and Docker editions drifting apart, or versions disagreeing.
  2. A cleanup "fix" changing titles or names that were right.
  3. A weak online match supplying values.
  4. A scan writing anything.

Run:  python tests/test_smoke.py
Exits non-zero (and prints what failed) on any problem.
"""
import filecmp
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "docker"))
sys.dont_write_bytecode = True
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
}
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
        title, authors = BOOKS[key]
        self.reply(200, {"id": key, "mediaType": "book", "media": {"metadata": {
            "title": title, "subtitle": None, "series": [],
            "authors": [{"id": n, "name": n} for n in authors]}}})

    def do_PATCH(self):
        WRITES[self.path] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["metadata"]
        self.reply(200, {"updated": True})


server = ThreadingHTTPServer(("127.0.0.1", 0), FakeABS)
threading.Thread(target=server.serve_forever, daemon=True).start()
who = {"url": f"http://127.0.0.1:{server.server_port}", "token": "good"}
sa.SESSION.trust_env = False      # a proxy setting must not get in the way
web = sa.app.test_client()


def post(path, **extra):
    return web.post(path, json={**who, **extra})


def propose(ids, verify):
    return {p["id"]: p for p in post("/api/propose", ids=ids, verify=verify).get_json()["proposals"]}


def online(title, authors):
    sa.VERIFY_CACHE.clear()
    sa.SOURCES[:] = [lambda t, a: [{"title": title, "subtitle": None, "authors": authors,
                                    "series": None, "source": "Audible"}]]


page = web.get("/").get_data(as_text=True)
check("page title carries the version", f"<title>Shelf Auditor v{sa.__version__}</title>" in page)
check("connect lists the libraries", post("/api/connect").get_json()["libraries"][0]["name"], "Audiobooks")
check("a wrong token is refused", post("/api/connect", token="bad").status_code, 400)
ids = post("/api/items", libraryId="L").get_json()["ids"]
found = propose(ids, verify=False)
check("results land in the right tabs", {k: p["band"] for k, p in found.items()},
      {"a": "rules", "b": "rules", "c": "clean", "d": "rules"})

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

post("/api/apply", changes=[{"id": "a", **found["a"]["proposed"]}])
check("apply writes the approved item and no other", WRITES, {"/api/items/a/media": {
    "title": "Grave Peril", "subtitle": None, "authors": [{"name": "Jim Butcher"}],
    "series": [{"name": "Dresden Files", "sequence": "3"}]}})

sa.DASH_KEY = "pw"
check("dashboard password is required when set", post("/api/connect").status_code, 401)
check("dashboard password is accepted",
      web.post("/api/connect", json=who, headers={"X-Dash-Key": "pw"}).status_code, 200)


# ---------------------------------------------------------------------------
if failures:
    print(f"\n{len(failures)} check(s) FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("\nAll smoke checks passed.")
