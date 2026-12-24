"""Checks the clean-up rules, then the whole path against a stand-in Audiobookshelf. No internet needed."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import shelf_auditor as sa

BAD = []
def eq(name, got, want):
    if got != want:
        BAD.append(name)
        print(f"FAIL {name}\n  got  {got!r}\n  want {want!r}")

for raw, want in {
    "Dresden Files 03 - Grave Peril": ("Grave Peril", None, "Dresden Files", "3"),
    "Mistborn #2: The Well of Ascension": ("The Well of Ascension", None, "Mistborn", "2"),
    "Dune (Dune #1)": ("Dune", None, "Dune", "1"),
    "Mistborn: The Final Empire (Mistborn, Book 1) (Unabridged)": ("Mistborn", "The Final Empire", "Mistborn", "1"),
    "Fahrenheit 451: A Novel": ("Fahrenheit 451: A Novel", None, None, None),
    "Catch-22: A Novel": ("Catch-22: A Novel", None, None, None),
    "Apollo 13: The Lost Moon": ("Apollo 13", "The Lost Moon", None, None),
    "1984": ("1984", None, None, None),
    "Project Hail Mary [Audiobook] (2021)": ("Project Hail Mary", None, None, None),
}.items():
    eq(raw, sa.clean_title(raw), want)

for raw, want in [
    (["Sanderson, Brandon"], ["Brandon Sanderson"]),
    (["J.K. Rowling", "J K Rowling"], ["J. K. Rowling"]),
    (["Tolkien, J.R.R."], ["J. R. R. Tolkien"]),
    (["JAMES S.A. COREY"], ["James S. A. Corey"]),
    (["Owen King and Stephen King (Narrator: Marin Ireland)"], ["Owen King", "Stephen King"]),
    (["Malcolm X"], ["Malcolm X"]),
]:
    eq(raw, sa.clean_authors(raw), want)

BOOKS = {
    "a": ("Dresden Files 03 - Grave Peril (Unabridged)", ["Butcher, Jim"]),
    "b": ("Harry Potter and the Goblet of Fire", ["J.K. Rowling"]),
    "c": ("Fahrenheit 451", ["Ray Bradbury"]),
}
WRITES = {}

class FakeABS(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer good":
            return self.send(401, {})
        path = self.path.split("?")[0]
        if path == "/api/libraries":
            return self.send(200, {"libraries": [{"id": "L", "name": "Audiobooks", "mediaType": "book"}]})
        if path == "/api/libraries/L/items":
            return self.send(200, {"results": [{"id": k} for k in BOOKS]})
        k = path.rsplit("/", 1)[1]
        t, au = BOOKS[k]
        self.send(200, {"id": k, "mediaType": "book", "media": {"metadata": {
            "title": t, "subtitle": None, "authors": [{"id": n, "name": n} for n in au], "series": []}}})
    def do_PATCH(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        WRITES[self.path] = body["metadata"]
        self.send(200, {"updated": True})

srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeABS)
threading.Thread(target=srv.serve_forever, daemon=True).start()
who = {"url": f"http://127.0.0.1:{srv.server_port}", "token": "good"}
c = sa.app.test_client()

page = c.get("/").get_data(as_text=True)
eq("version in title", f"<title>Shelf Auditor v{sa.__version__}</title>" in page and "__VERSION__" not in page, True)
eq("connect", c.post("/api/connect", json=who).json["libraries"][0]["name"], "Audiobooks")
eq("wrong token", c.post("/api/connect", json={**who, "token": "bad"}).status_code, 400)
ids = c.post("/api/items", json={**who, "libraryId": "L"}).json["ids"]
props = {p["id"]: p for p in c.post("/api/propose", json={**who, "ids": ids, "verify": False}).json["proposals"]}
eq("bands", {k: p["band"] for k, p in props.items()}, {"a": "rules", "b": "rules", "c": "clean"})
eq("nothing written by a scan", WRITES, {})
c.post("/api/apply", json={**who, "changes": [{"id": "a", **props["a"]["proposed"]}]})
eq("written", WRITES, {"/api/items/a/media": {"title": "Grave Peril", "subtitle": None,
   "authors": [{"name": "Jim Butcher"}], "series": [{"name": "Dresden Files", "sequence": "3"}]}})

sa.SOURCES[:] = [lambda t, a: [{"title": t, "subtitle": None, "authors": ["J.K. Rowling"], "series": None, "source": "Audible"}]]
p = c.post("/api/propose", json={**who, "ids": ["b"], "verify": True}).json["proposals"][0]
eq("online match keeps the initials rule", (p["band"], p["proposed"]["authors"]), ("high", ["J. K. Rowling"]))

sa.DASH_KEY = "pw"
eq("password needed", c.post("/api/connect", json=who).status_code, 401)
eq("password accepted", c.post("/api/connect", json=who, headers={"X-Dash-Key": "pw"}).status_code, 200)

print(f"{len(BAD)} failed" if BAD else "All checks passed")
sys.exit(bool(BAD))
