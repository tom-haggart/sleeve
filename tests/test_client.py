"""Caching and request behaviour of the Deezer client, using a fake Deezer (no network)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deezer  # noqa: E402

deezer.log = lambda msg: None  # keep test output quiet


class FakeDeezer:
    """Answers like Deezer for one artist with `n` releases, and records every URL asked for."""

    def __init__(self, n=250, delay=0.0):
        self.n, self.delay, self.calls = n, delay, []
        self.lock = threading.Lock()

    def __call__(self, url):
        with self.lock:
            self.calls.append(url)
        time.sleep(self.delay)
        u = urlparse(url)
        path, q = u.path.strip("/"), {k: v[0] for k, v in parse_qs(u.query).items()}
        if path == "artist/7":
            return json.dumps({"id": 7, "name": "Test Artist", "picture_xl": "pic", "nb_fan": 10})
        if path == "artist/7/albums":
            i = int(q.get("index", 0))
            data = [{"id": 1000 + k, "title": f"Album {k}", "record_type": "album", "release_date": f"{1990 + k % 30}-01-01",
                     "cover_medium": "c"} for k in range(i, min(i + 100, self.n))]
            page = {"data": data, "total": self.n}
            if i + 100 < self.n:
                page["next"] = "more"
            return json.dumps(page)
        if path.startswith("album/") and path.endswith("/tracks"):
            return json.dumps({"data": [{"id": 1, "title": "Song", "duration": 200, "disk_number": 1}]})
        if path.startswith("album/"):
            return json.dumps({"id": int(path.split("/")[1]), "title": "Album", "record_type": "album", "release_date": "2000-01-01",
                               "artist": {"id": 7, "name": "Test Artist"}, "genres": {"data": [{"name": "Rock"}]}})
        if path == "track/55":
            exp = int(time.time()) + 900
            return json.dumps({"id": 55, "title": "Song", "preview": f"https://cdnt-preview.dzcdn.net/x.mp3?hdnea=exp={exp}~hmac=abc"})
        if path == "track/56":
            return json.dumps({"id": 56, "title": "No preview", "preview": ""})
        if path == "track/57":
            return json.dumps({"id": 57, "title": "Odd", "preview": "https://evil.example.com/x.mp3"})
        return json.dumps({"error": {"code": 800, "message": "no data"}})


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeDeezer()
        self.dz = deezer.Deezer(os.path.join(self.tmp.name, "cache.sqlite"), fetch=self.fake)

    def tearDown(self):
        self.tmp.cleanup()

    def test_artist_needs_only_info_and_discography_pages(self):
        a = self.dz.artist("7")
        self.assertEqual(a["name"], "Test Artist")
        self.assertEqual(len(a["releases"]), 250)
        # info + 3 pages of 100; no genre lookup on the critical path
        self.assertEqual(len(self.fake.calls), 4)
        self.assertFalse(any("/album/" in u for u in self.fake.calls))

    def test_discography_pages_are_fetched_in_parallel(self):
        self.fake.delay = 0.3
        started = time.time()
        self.dz.artist("7")
        # sequential would be 4 x 0.3 = 1.2s; parallel is first page, then the rest together (~0.6s)
        self.assertLess(time.time() - started, 0.9)

    def test_second_visit_is_served_from_cache_without_network(self):
        self.dz.artist("7")
        before = len(self.fake.calls)
        self.dz.artist("7")
        self.dz.release("1001")
        self.dz.release("1001")
        self.assertEqual(len(self.fake.calls), before + 2)  # only the first release fetch hit the network

    def test_genre_reuses_cached_discography(self):
        self.dz.artist("7")
        before = len(self.fake.calls)
        self.assertEqual(self.dz.genre("7"), {"genre": "Rock"})
        self.assertEqual(len(self.fake.calls), before + 1)  # just the one album lookup

    def test_simultaneous_requests_for_same_url_share_one_fetch(self):
        self.fake.delay = 0.2
        threads = [threading.Thread(target=self.dz.get, args=("artist/7",)) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.fake.calls.count(deezer.API + "artist/7"), 1)

    def test_stale_cache_is_served_immediately_then_refreshed(self):
        self.dz.get("artist/7")
        with self.dz._db_lock:  # age the cached entry past the limit
            self.dz._db.execute("update cache set ts = ts - ?", (deezer.CACHE_HOURS * 3600 + 1,))
            self.dz._db.commit()
        self.fake.delay = 0.3
        started = time.time()
        self.assertEqual(self.dz.get("artist/7")["name"], "Test Artist")
        self.assertLess(time.time() - started, 0.1)  # didn't wait for the network
        self.dz.pool.shutdown(wait=True)
        self.assertEqual(self.fake.calls.count(deezer.API + "artist/7"), 2)  # refreshed in the background

    def test_deezer_errors_are_raised_and_not_cached(self):
        with self.assertRaises(deezer.ApiError):
            self.dz.get("artist/999999")
        with self.assertRaises(deezer.ApiError):
            self.dz.get("artist/999999")
        self.assertEqual(self.fake.calls.count(deezer.API + "artist/999999"), 2)



class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeDeezer()
        self.dz = deezer.Deezer(os.path.join(self.tmp.name, "cache.sqlite"), fetch=self.fake)

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_link_is_fetched_fresh_then_reused_until_it_expires(self):
        url = self.dz.preview("55")
        self.assertTrue(url.startswith("https://cdnt-preview.dzcdn.net/"))
        self.assertEqual(self.dz.preview("55"), url)
        self.assertEqual(sum("track/55" in c for c in self.fake.calls), 1)
        self.dz._previews["55"] = (time.time() - 1, url)  # pretend it's about to expire
        self.dz.preview("55")
        self.assertEqual(sum("track/55" in c for c in self.fake.calls), 2)

    def test_tracks_without_a_preview_or_with_a_strange_link_give_none(self):
        self.assertIsNone(self.dz.preview("56"))
        self.assertIsNone(self.dz.preview("57"))


if __name__ == "__main__":
    unittest.main()
