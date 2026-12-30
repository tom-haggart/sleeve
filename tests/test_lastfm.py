"""Last.fm: connecting safely, request signing, and turning the last 7 days into a Rotation."""
import hashlib
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lastfm import Lastfm, LastfmError  # noqa: E402

ENV = {"LASTFM_API_KEY": "key123", "LASTFM_SHARED_SECRET": "shh"}


class FakeLastfm:
    def __init__(self):
        self.calls = []

    def __call__(self, url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        self.calls.append(q)
        m = q["method"]
        if m == "auth.getSession":
            if q["token"] == "bad":
                return {"error": 4, "message": "Invalid token"}
            return {"session": {"name": "tomlistens", "key": "sk-1"}}
        if m == "user.getTopArtists":
            return {"topartists": {"artist": [{"name": f"Artist {i}", "playcount": str(10 - i)} for i in range(5)]}}
        if m == "user.getTopTracks":
            return {"toptracks": {"track": [{"name": f"Song {i}", "playcount": "4", "artist": {"name": "Artist 0"}} for i in range(5)]}}
        raise AssertionError(m)


class LastfmTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLastfm()
        self.lf = Lastfm("http://localhost:8000", env=ENV, fetch=self.fake)

    def test_disabled_without_keys(self):
        self.assertFalse(Lastfm("http://localhost:8000", env={}).enabled)
        self.assertTrue(self.lf.enabled)

    def test_start_sends_the_user_to_lastfm_with_a_state_in_the_callback(self):
        url, state = self.lf.start()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        self.assertTrue(url.startswith("https://www.last.fm/api/auth/"))
        self.assertEqual(q["api_key"], "key123")
        self.assertEqual(q["cb"], f"http://localhost:8000/auth/lastfm/callback?state={state}")

    def test_signature_follows_lastfm_rules(self):
        # sorted name+value pairs, then the secret, md5; format is never signed
        self.assertEqual(self.lf.sign({"method": "auth.getSession", "api_key": "key123", "token": "t"}),
                         hashlib.md5(b"api_keykey123methodauth.getSessiontokentshh").hexdigest())
        self.lf.finish("t", "s", "s")
        sent = self.fake.calls[-1]
        self.assertEqual(sent["api_sig"], self.lf.sign({k: v for k, v in sent.items() if k not in ("api_sig", "format")}))

    def test_finish_checks_state_and_token(self):
        self.assertEqual(self.lf.finish("t", "s", "s"), ("tomlistens", "sk-1"))
        for token, state, cookie in [("t", "s", "other"), ("t", "s", None), ("", "s", "s"), ("t" * 200, "s", "s")]:
            with self.assertRaises(LastfmError):
                self.lf.finish(token, state, cookie)
        with self.assertRaises(LastfmError):
            self.lf.finish("bad", "s", "s")

    def test_rotation_is_top_three_of_the_last_7_days_and_cached(self):
        rot = self.lf.rotation("tomlistens", lambda kind, item: item)
        self.assertEqual([a["name"] for a in rot["artists"]], ["Artist 0", "Artist 1", "Artist 2"])
        self.assertEqual([s["t"] for s in rot["songs"]], ["Song 0", "Song 1", "Song 2"])
        self.assertEqual(rot["artists"][0]["plays"], 10)
        self.assertTrue(all(c["period"] == "7day" for c in self.fake.calls))
        n = len(self.fake.calls)
        self.lf.rotation("TomListens", lambda kind, item: item)
        self.assertEqual(len(self.fake.calls), n)  # cached
        self.lf.rotation("tomlistens", lambda kind, item: item, force=True)
        self.assertEqual(len(self.fake.calls), n + 2)


if __name__ == "__main__":
    unittest.main()
