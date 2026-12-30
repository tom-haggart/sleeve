import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mb  # noqa: E402


class ShapeTests(unittest.TestCase):
    def test_live_and_remix_groups_are_left_out_and_rest_grouped(self):
        groups = [
            {"id": "1", "title": "Kid A", "primary-type": "Album", "secondary-types": [], "first-release-date": "2000-10-02"},
            {"id": "2", "title": "I Might Be Live", "primary-type": "Album", "secondary-types": ["Live"], "first-release-date": "2001"},
            {"id": "3", "title": "Creep", "primary-type": "Single", "secondary-types": [], "first-release-date": "1992-09-21"},
            {"id": "4", "title": "Pablo Honey", "primary-type": "Album", "secondary-types": [], "first-release-date": "1993-02-22"},
            {"id": "5", "title": "Best Of", "primary-type": "Album", "secondary-types": ["Compilation"], "first-release-date": "2008"},
            {"id": "6", "title": "Drill", "primary-type": "EP", "secondary-types": [], "first-release-date": "1992-05-05"},
        ]
        out = mb.shape_release_groups(groups)
        self.assertEqual([r["t"] for r in out], ["Pablo Honey", "Kid A", "Drill", "Creep", "Best Of"])
        self.assertEqual([r["g"] for r in out], ["Albums", "Albums", "EPs", "Singles", "Other"])
        self.assertEqual(out[-1]["k"], "Compilation")
        self.assertEqual(out[0]["y"], 1993)

    def test_pick_release_prefers_earliest_official(self):
        releases = [
            {"id": "a", "status": "Official", "date": "2009-03-24", "country": "US"},
            {"id": "b", "status": "Bootleg", "date": "1997-01-01"},
            {"id": "c", "status": "Official", "date": "1997-05-21", "country": "GB"},
            {"id": "d", "status": "Official", "date": ""},
        ]
        self.assertEqual(mb.pick_release(releases)["id"], "c")
        self.assertIsNone(mb.pick_release([]))

    def test_tracks_flatten_media_and_mark_discs_only_when_several(self):
        one = {"media": [{"position": 1, "tracks": [{"title": "Airbag", "length": 284000, "recording": {"id": "r1"}}]}]}
        self.assertEqual(mb.shape_tracks(one), [{"rid": "r1", "t": "Airbag", "len": 284000, "disc": None}])
        two = {"media": [{"position": 1, "tracks": [{"title": "A", "recording": {"id": "x"}}]},
                         {"position": 2, "tracks": [{"title": "B", "recording": {"id": "y"}}]}]}
        self.assertEqual([t["disc"] for t in mb.shape_tracks(two)], [1, 2])

    def test_recording_search_picks_album_appearance_and_dedupes(self):
        d = {"recordings": [
            {"id": "r1", "title": "Reckoner", "score": 100, "artist-credit": [{"name": "Radiohead", "artist": {"id": "rh"}}],
             "releases": [
                 {"status": "Official", "date": "2008-01-01", "title": "Reckoner", "release-group": {"id": "sg", "primary-type": "Single", "title": "Reckoner"}},
                 {"status": "Official", "date": "2007-12-28", "title": "In Rainbows", "release-group": {"id": "ir", "primary-type": "Album", "title": "In Rainbows"}},
             ]},
            {"id": "r2", "title": "Reckoner", "score": 95, "artist-credit": [{"name": "Radiohead", "artist": {"id": "rh"}}],
             "releases": [{"status": "Official", "date": "2008", "release-group": {"id": "ir", "primary-type": "Album", "title": "In Rainbows"}}]},
        ]}
        out = mb.shape_recording_search(d)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["rg"], "ir")
        self.assertEqual(out[0]["an"], "Radiohead")

    def test_artist_credit_joins_collaborators(self):
        credits = [{"name": "Kendrick Lamar", "joinphrase": " & ", "artist": {"id": "k"}}, {"name": "SZA", "artist": {"id": "s"}}]
        self.assertEqual(mb.credit_name(credits), "Kendrick Lamar & SZA")
        self.assertEqual(mb.credit_id(credits), "k")


if __name__ == "__main__":
    unittest.main()
