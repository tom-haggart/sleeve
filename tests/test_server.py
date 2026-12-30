"""The HTTP API end to end: a real server on a spare port, backed by a fake Deezer."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deezer  # noqa: E402
import server  # noqa: E402
from tests.test_client import FakeDeezer  # noqa: E402

deezer.log = lambda msg: None


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.STATE = os.path.join(cls.tmp.name, "state.json")
        server.DATA = cls.tmp.name
        cls.fake = FakeDeezer(n=30)
        server.dz = deezer.Deezer(os.path.join(cls.tmp.name, "cache.sqlite"), fetch=cls.fake)
        server.Handler.log_message = lambda *a: None
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.tmp.cleanup()

    def req(self, path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), json.loads(e.read() or b"null")

    def test_artist_and_release_are_cacheable_and_timed(self):
        code, headers, body = self.req("/api/artist/7")
        self.assertEqual(code, 200)
        self.assertEqual(len(body["releases"]), 30)
        self.assertIn("max-age", headers["Cache-Control"])
        self.assertIn("app;dur=", headers["Server-Timing"])
        code, _, body = self.req("/api/release/1001")
        self.assertEqual((code, body["tracks"][0]["t"]), (200, "Song"))

    def test_genre_endpoint(self):
        self.assertEqual(self.req("/api/artist/7/genre")[2], {"genre": "Rock"})

    def test_bad_ids_and_unknown_paths_are_rejected(self):
        self.assertEqual(self.req("/api/artist/abc")[0], 404)
        self.assertEqual(self.req("/api/nothing")[0], 404)
        self.assertEqual(self.req("/api/search?q=&type=artist")[2], [])

    def test_state_round_trip_and_never_cached(self):
        self.assertEqual(self.req("/api/state", "PUT", {"v": 3, "log": {"1001": {"l": 1, "r": 8}}})[0], 200)
        code, headers, body = self.req("/api/state")
        self.assertEqual(body["log"]["1001"]["r"], 8)
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_static_files_cannot_escape_the_static_folder(self):
        r = urllib.request.Request(self.base + "/../server.py")
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(r)


if __name__ == "__main__":
    unittest.main()
