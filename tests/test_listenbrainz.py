"""ListenBrainz: usernames, and turning the last 7 days of listens into a Rotation."""
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from listenbrainz import PAGE, WEEK, ListenBrainz, NotFound, clean_username  # noqa: E402

NOW = 1_800_000_000


def listen(ago, artist, track):
    return {"listened_at": NOW - ago, "track_metadata": {"artist_name": artist, "track_name": track}}


WEEK_OF_LISTENS = (
    [listen(60 * i, "Radiohead", "Reckoner") for i in range(1, 6)]
    + [listen(3600 + 60 * i, "Radiohead", "Nude") for i in range(3)]
    + [listen(7200 + 60 * i, "frank ocean", "Ivy") for i in range(4)]
    + [listen(9000 + 60 * i, "Frank Ocean", "Nights") for i in range(2)]
    + [listen(20000, "Phoebe Bridgers", "Kyoto"), listen(20100, "Phoebe Bridgers", "Motion Sickness")]
    + [listen(30000, "Mitski", "Nobody")]
    + [listen(WEEK + 100, "Old Band", "Last Month")] * 6  # older than a week: ignored
)


class FakeListenBrainz:
    """Serves ListenBrainz's /listens and /listen-count from a list of listens."""
    def __init__(self, listens=WEEK_OF_LISTENS, users=("tomlistens",)):
        self.listens, self.users, self.calls = sorted(listens, key=lambda l: -l["listened_at"]), set(users), []

    def __call__(self, url):
        self.calls.append(url)
        u = urllib.parse.urlparse(url)
        parts = u.path.split("/")
        user = urllib.parse.unquote(parts[3])
        if user.lower() not in {x.lower() for x in self.users}:
            raise NotFound("no such user")
        if parts[4] == "listen-count":
            return {"payload": {"count": len(self.listens)}}
        q = dict(urllib.parse.parse_qsl(u.query))
        rows = [l for l in self.listens if "max_ts" not in q or l["listened_at"] < int(q["max_ts"])]
        return {"payload": {"listens": rows[:int(q.get("count", 25))]}}


class ListenBrainzTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeListenBrainz()
        self.lb = ListenBrainz(fetch=self.fake, clock=lambda: NOW)

    def test_usernames(self):
        self.assertEqual(clean_username("  tomlistens "), "tomlistens")
        self.assertEqual(clean_username("https://listenbrainz.org/user/tom%20listens/"), "tom listens")
        for bad in ["", "   ", None, "a/b", "x" * 65, "tom?x=1", "to\nm"]:
            self.assertIsNone(clean_username(bad), bad)

    def test_unknown_user(self):
        with self.assertRaises(NotFound):
            self.lb.check_user("nobody")
        self.lb.check_user("TomListens")

    def test_rotation_is_top_three_of_the_last_7_days(self):
        rot = self.lb.rotation("tomlistens", lambda kind, item: item)
        self.assertEqual([(a["name"], a["plays"]) for a in rot["artists"]],
                         [("Radiohead", 8), ("frank ocean", 6), ("Phoebe Bridgers", 2)])
        self.assertEqual([(s["t"], s["an"], s["plays"]) for s in rot["songs"]][:2],
                         [("Reckoner", "Radiohead", 5), ("Ivy", "frank ocean", 4)])
        self.assertEqual(len(rot["songs"]), 3)
        self.assertEqual(rot["listens"], 17)

    def test_rotation_is_cached_until_refreshed(self):
        self.lb.rotation("tomlistens", lambda kind, item: item)
        n = len(self.fake.calls)
        self.lb.rotation("TomListens", lambda kind, item: item)
        self.assertEqual(len(self.fake.calls), n)
        self.lb.rotation("tomlistens", lambda kind, item: item, force=True)
        self.assertGreater(len(self.fake.calls), n)

    def test_heavy_listeners_are_paged_through(self):
        many = [listen(i * 60, "Band", f"Song {i % 7}") for i in range(PAGE * 2 + 10)]
        lb = ListenBrainz(fetch=FakeListenBrainz(many), clock=lambda: NOW)
        rot = lb.rotation("tomlistens", lambda kind, item: item)
        self.assertEqual(rot["listens"], PAGE * 2 + 10)
        self.assertEqual(rot["artists"][0]["plays"], PAGE * 2 + 10)

    def test_nothing_played_this_week(self):
        lb = ListenBrainz(fetch=FakeListenBrainz([listen(WEEK + 5, "Old", "Song")]), clock=lambda: NOW)
        rot = lb.rotation("tomlistens", lambda kind, item: item)
        self.assertEqual((rot["artists"], rot["songs"]), ([], []))

    def test_an_empty_week_is_checked_again_soon(self):
        # plays often arrive just after someone connects Spotify
        now = [NOW]
        fake = FakeListenBrainz([])
        lb = ListenBrainz(fetch=fake, clock=lambda: now[0])
        self.assertEqual(lb.rotation("tomlistens", lambda kind, item: item)["listens"], 0)
        fake.listens = [listen(60, "Radiohead", "Reckoner")]
        now[0] += 30
        self.assertEqual(lb.rotation("tomlistens", lambda kind, item: item)["listens"], 0)
        now[0] += 31
        self.assertEqual(lb.rotation("tomlistens", lambda kind, item: item)["artists"][0]["name"], "Radiohead")


if __name__ == "__main__":
    unittest.main()
