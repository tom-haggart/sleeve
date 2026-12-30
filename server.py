"""Sleeve's local server: serves the app from static/ and a small JSON API.

    python3 server.py            # then open http://127.0.0.1:8000

API
    GET /api/search?q=...&type=artist|album|song
    GET /api/artist/<mbid>       artist details and discography
    GET /api/release/<mbid>      a release group with its tracklist
    GET /api/state               your saved logs, ratings, lists...
    PUT /api/state               save them (JSON body)

Uses only the Python standard library.
"""
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mb import MusicBrainz

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "static")
DATA = os.path.join(ROOT, "data")
STATE = os.path.join(DATA, "state.json")
MBID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_STATE = 5 * 1024 * 1024

mbz = MusicBrainz(os.path.join(DATA, "mb-cache.sqlite"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if parts[:1] != ["api"]:
            return self.serve_static(url.path)
        try:
            if parts == ["api", "search"]:
                qs = urllib.parse.parse_qs(url.query)
                q = (qs.get("q") or [""])[0].strip()[:100]
                kind = (qs.get("type") or ["artist"])[0]
                if not q or kind not in ("artist", "album", "song"):
                    return self.send_json([])
                return self.send_json(mbz.search(q, kind))
            if len(parts) == 3 and parts[1] in ("artist", "release") and MBID.match(parts[2]):
                fn = mbz.artist if parts[1] == "artist" else mbz.release_group
                return self.send_json(fn(parts[2]))
            if parts == ["api", "state"]:
                if not os.path.exists(STATE):
                    return self.send_json(None)
                with open(STATE, encoding="utf-8") as f:
                    return self.send_json(json.load(f))
            return self.send_json({"error": "Not found"}, 404)
        except urllib.error.HTTPError as e:
            msg = "Not found on MusicBrainz" if e.code == 404 else "MusicBrainz is busy, try again in a moment"
            return self.send_json({"error": msg}, 404 if e.code == 404 else 503)
        except (urllib.error.URLError, TimeoutError, OSError):
            return self.send_json({"error": "Couldn't reach MusicBrainz. Check your internet connection."}, 503)

    def do_PUT(self):
        if self.path != "/api/state":
            return self.send_json({"error": "Not found"}, 404)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_STATE:
            return self.send_json({"error": "Bad size"}, 400)
        try:
            state = json.loads(self.rfile.read(n))
        except ValueError:
            return self.send_json({"error": "Bad JSON"}, 400)
        os.makedirs(DATA, exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, STATE)  # atomic, so a crash never leaves half a file
        return self.send_json({"ok": True})

    def serve_static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.realpath(os.path.join(STATIC, rel))
        if not full.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(full):
            self.send_error(404)
            return
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(full)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Sleeve running at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
