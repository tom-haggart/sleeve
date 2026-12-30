"""MusicBrainz client and the functions that turn its responses into Sleeve's shapes.

MusicBrainz asks for at most one request per second and a descriptive User-Agent
(https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting). Every response is
cached in SQLite so repeat visits are instant and don't hit the API again.
"""
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://musicbrainz.org/ws/2/"
CONTACT = os.environ.get("SLEEVE_CONTACT", "local development prototype")
USER_AGENT = f"Sleeve/0.1 ( {CONTACT} )"
CACHE_DAYS = 7

# Secondary types that aren't part of an artist's real discography.
SKIP_SECONDARY = {"Live", "Remix", "Interview", "Demo", "DJ-mix", "Audiobook",
                  "Spokenword", "Audio drama", "Field recording"}
GROUP_ORDER = ["Albums", "EPs", "Singles", "Other"]


class MusicBrainz:
    def __init__(self, cache_path):
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        self._db = sqlite3.connect(cache_path, check_same_thread=False)
        self._db.execute("create table if not exists cache (url text primary key, body text, ts real)")
        self._db_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._last = 0.0

    def get(self, path, **params):
        params["fmt"] = "json"
        url = API + path + "?" + urllib.parse.urlencode(params, safe="|")
        with self._db_lock:
            row = self._db.execute("select body, ts from cache where url = ?", (url,)).fetchone()
        if row and time.time() - row[1] < CACHE_DAYS * 86400:
            return json.loads(row[0])
        body = self._fetch(url)
        with self._db_lock:
            self._db.execute("insert or replace into cache values (?, ?, ?)", (url, body, time.time()))
            self._db.commit()
        return json.loads(body)

    def _slot(self):
        """Reserve the next request slot, at least 1.1s after the last one.

        Only the reservation is locked, so one slow response never holds up others.
        """
        with self._rate_lock:
            start = max(time.time(), self._last + 1.1)
            self._last = start
        time.sleep(max(0.0, start - time.time()))

    def _fetch(self, url, tries=4):
        for attempt in range(tries):
            self._slot()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503) or attempt == tries - 1:
                    raise
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == tries - 1:  # slow or dropped connection: retry
                    raise
            time.sleep(1.5 * (attempt + 1))  # MusicBrainz busy: back off and retry
        raise RuntimeError("unreachable")

    # ---- endpoints Sleeve uses ----
    def search(self, q, kind):
        if kind == "artist":
            return shape_artist_search(self.get("artist", query=q, limit=8))
        if kind == "album":
            return shape_rg_search(self.get("release-group", query=q, limit=12))
        if kind == "song":
            return shape_recording_search(self.get("recording", query=q, limit=15))
        raise ValueError(kind)

    def artist(self, mbid):
        info = self.get("artist/" + mbid, inc="tags")
        groups, offset = [], 0
        while True:  # browse pages of 100 until we have them all
            page = self.get("release-group", artist=mbid, type="album|ep|single",
                            **{"release-group-status": "website-default"}, limit=100, offset=offset)
            groups += page.get("release-groups", [])
            offset += 100
            if offset >= page.get("release-group-count", 0) or offset >= 500:
                break
        return {**shape_artist(info), "releases": shape_release_groups(groups)}

    def release_group(self, mbid):
        rg = self.get("release-group/" + mbid, inc="releases+artist-credits")
        rel = pick_release(rg.get("releases", []))
        tracks = []
        if rel:
            tracks = shape_tracks(self.get("release/" + rel["id"], inc="recordings"))
        return {**shape_rg(rg), "tracks": tracks}


# ---- pure shaping functions (tested in tests/test_mb.py) ----

def year_of(date):
    return int(date[:4]) if date and date[:4].isdigit() else None


def kind_of(primary, secondary):
    secondary = secondary or []
    if "Compilation" in secondary:
        return "Compilation"
    if "Mixtape/Street" in secondary:
        return "Mixtape"
    if "Soundtrack" in secondary:
        return "Soundtrack"
    return primary or "Other"


def group_of(kind):
    return {"Album": "Albums", "EP": "EPs", "Single": "Singles"}.get(kind, "Other")


def credit_name(credits):
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in credits or [])


def credit_id(credits):
    return (credits or [{}])[0].get("artist", {}).get("id")


def shape_artist(a):
    tags = sorted(a.get("tags", []), key=lambda t: -t.get("count", 0))
    span = a.get("life-span", {})
    return {
        "id": a["id"], "name": a["name"], "type": a.get("type"),
        "area": (a.get("area") or {}).get("name"), "since": year_of(span.get("begin")),
        "disambiguation": a.get("disambiguation", ""),
        "genre": tags[0]["name"].capitalize() if tags else "",
    }


def shape_artist_search(d):
    return [{"id": a["id"], "name": a["name"], "type": a.get("type"), "area": (a.get("area") or {}).get("name"),
             "disambiguation": a.get("disambiguation", "")}
            for a in d.get("artists", []) if a.get("score", 0) >= 60]


def shape_release_groups(groups):
    out = []
    for g in groups:
        sec = g.get("secondary-types") or []
        if SKIP_SECONDARY.intersection(sec):
            continue
        kind = kind_of(g.get("primary-type"), sec)
        out.append({"id": g["id"], "t": g["title"], "y": year_of(g.get("first-release-date")),
                    "d": g.get("first-release-date", ""), "k": kind, "g": group_of(kind)})
    out.sort(key=lambda r: (GROUP_ORDER.index(r["g"]), r["d"] or "9999", r["t"].lower()))
    return out


def shape_rg(rg):
    sec = rg.get("secondary-types") or []
    kind = kind_of(rg.get("primary-type"), sec)
    credits = rg.get("artist-credit", [])
    return {"id": rg["id"], "t": rg["title"], "y": year_of(rg.get("first-release-date")), "k": kind, "g": group_of(kind),
            "an": credit_name(credits), "aid": credit_id(credits)}


def shape_rg_search(d):
    out = []
    for g in d.get("release-groups", []):
        if g.get("score", 0) < 60:
            continue
        sec = g.get("secondary-types") or []
        if SKIP_SECONDARY.intersection(sec):
            continue
        kind = kind_of(g.get("primary-type"), sec)
        out.append({"id": g["id"], "t": g["title"], "y": year_of(g.get("first-release-date")), "k": kind,
                    "an": credit_name(g.get("artist-credit")), "aid": credit_id(g.get("artist-credit")),
                    "_rank": (-(g.get("score", 0) // 10), -g.get("count", 1))})
    # Equal text matches: the group with more releases (pressings, reissues) is the better-known one.
    out.sort(key=lambda r: r["_rank"])
    for r in out:
        del r["_rank"]
    return out


def shape_recording_search(d):
    out, seen = [], set()
    for rec in d.get("recordings", []):
        if rec.get("score", 0) < 60:
            continue
        # Prefer the recording's appearance on an official studio album, then EP, then single.
        best = None
        for rel in rec.get("releases", []):
            rg = rel.get("release-group", {})
            if rel.get("status", "Official") != "Official" or SKIP_SECONDARY.intersection(rg.get("secondary-types") or []):
                continue
            rank = {"Album": 0, "EP": 1, "Single": 2}.get(rg.get("primary-type"), 3)
            if best is None or rank < best[0] or (rank == best[0] and (rel.get("date") or "9999") < (best[1].get("date") or "9999")):
                best = (rank, rel)
        if not best:
            continue
        rel = best[1]
        key = (rec["title"].lower(), credit_name(rec.get("artist-credit")).lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({"rid": rec["id"], "t": rec["title"], "an": credit_name(rec.get("artist-credit")),
                    "aid": credit_id(rec.get("artist-credit")), "rg": rel["release-group"]["id"],
                    "rgt": rel["release-group"].get("title") or rel.get("title"), "y": year_of(rel.get("date")),
                    "_rank": (-(rec.get("score", 0) // 10), -len(rec.get("releases", [])))})
    # Equal text matches: the recording on more releases is usually the original, not a cover.
    out.sort(key=lambda r: r["_rank"])
    for r in out:
        del r["_rank"]
    return out


def pick_release(releases):
    """The release whose tracklist represents a release group: the earliest official one."""
    if not releases:
        return None
    official = [r for r in releases if r.get("status") == "Official"] or releases
    return min(official, key=lambda r: (r.get("date") or "9999", 0 if r.get("country") in ("XW", "GB", "US") else 1))


def shape_tracks(release):
    tracks = []
    media = release.get("media", [])
    for m in media:
        for t in m.get("tracks", []):
            rec = t.get("recording", {})
            tracks.append({"rid": rec.get("id") or t.get("id"), "t": t.get("title") or rec.get("title", ""),
                           "len": t.get("length") or rec.get("length"), "disc": m.get("position", 1) if len(media) > 1 else None})
    return tracks
