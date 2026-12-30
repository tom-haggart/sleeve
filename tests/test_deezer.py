import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deezer  # noqa: E402


def alb(i, title, kind, date):
    return {"id": i, "title": title, "record_type": kind, "release_date": date, "cover_medium": f"c{i}"}


class ShapeTests(unittest.TestCase):
    def test_discography_filters_live_remix_and_marks_reissues(self):
        albums = [
            alb(1, "Hail to the Thief (Live Recordings 2003-2009)", "album", "2025-08-13"),
            alb(2, "KID A MNESIA", "album", "2021-11-05"),
            alb(3, "TKOL RMX 1234567", "album", "2011-10-10"),
            alb(4, "Kid A", "album", "2000-10-02"),
            alb(5, "OK Computer OKNOTOK 1997 2017", "album", "2017-06-23"),
            alb(6, "OK Computer", "album", "1997-06-17"),
            alb(7, "In Rainbows (Disk 2)", "ep", "2016-10-14"),
            alb(8, "My Iron Lung", "ep", "1994-09-26"),
            alb(9, "Creep", "single", "1992-09-21"),
            alb(10, "Talk Show Host (Nellee Hooper Mix)", "single", "1996-10-29"),
        ]
        out = deezer.shape_releases(albums)
        self.assertEqual([(r["t"], r["g"]) for r in out], [
            ("OK Computer", "Albums"), ("Kid A", "Albums"), ("My Iron Lung", "EPs"), ("Creep", "Singles"),
            ("OK Computer OKNOTOK 1997 2017", "Other"), ("KID A MNESIA", "Other")])
        self.assertEqual(out[-1]["k"], "Reissue")
        self.assertEqual(out[0]["id"], "6")
        self.assertEqual(out[0]["y"], 1997)

    def test_duplicate_editions_keep_the_original(self):
        out = deezer.shape_releases([alb(1, "Blonde (Deluxe Edition)", "album", "2018-01-01"), alb(2, "Blonde", "album", "2016-08-20")])
        self.assertEqual([r["id"] for r in out], ["2"])

    def test_titles_containing_the_word_live_are_kept(self):
        out = deezer.shape_releases([alb(1, "Live Forever", "single", "1994-08-08"), alb(2, "Alive", "album", "2001")])
        self.assertEqual(len(out), 2)

    def test_tracks_convert_seconds_and_mark_discs_only_when_several(self):
        one = [{"id": 1, "title": "Airbag", "duration": 284, "disk_number": 1, "preview": "p"}]
        self.assertEqual(deezer.shape_tracks(one), [{"rid": "1", "t": "Airbag", "len": 284000, "disc": None, "prev": "p"}])
        two = [{"id": 1, "title": "A", "disk_number": 1}, {"id": 2, "title": "B", "disk_number": 2}]
        self.assertEqual([t["disc"] for t in deezer.shape_tracks(two)], [1, 2])

    def test_track_search_dedupes_same_song_by_same_artist(self):
        d = {"data": [
            {"id": 1, "title": "Reckoner", "artist": {"id": 399, "name": "Radiohead"}, "album": {"id": 10, "title": "In Rainbows", "cover_medium": "c"}},
            {"id": 2, "title": "Reckoner", "artist": {"id": 399, "name": "Radiohead"}, "album": {"id": 11, "title": "Reckoner", "cover_medium": "d"}},
        ]}
        out = deezer.shape_track_search(d)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["rg"], "10")


if __name__ == "__main__":
    unittest.main()
