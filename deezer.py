"""Deezer catalogue client and the functions that turn its responses into Sleeve's shapes.

Deezer's public API needs no key and answers in well under a second. It allows about
50 requests per 5 seconds per IP, so requests are spaced slightly, and every response is
cached in SQLite for a day.
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.deezer.com/"
CACHE_HOURS = 24
GROUP_ORDER = ["Albums", "EPs", "Singles", "Other"]
KINDS = {"album": "Album", "ep": "EP", "single": "Single", "compile": "Compilation"}

# Titles that mark a live recording, remix, demo or alternate cut rather than a real release.
SKIP_TITLE = re.compile(
    r"\blive (at|in|from|recordings|session|sessions)\b|[(\[]live\b|\blive[)\]]|\(live\)|"
    r"\brmx\b|\bremix(es|ed)?\b|\bmix\)|\bextended (version|mix)\b|\bdemos?\b|\b(dis[ck]|cd) ?\d\b",
    re.I)
# Edition words stripped when spotting duplicates and reissues.
EDITION = re.compile(r"\s*[(\[][^)\]]*(deluxe|remaster|edition|version|anniversary|expanded|bonus)[^)\]]*[)\]]", re.I)


class ApiError(Exception):
    pass


class Deezer:
    def __init__(self, cache_path):
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        self._db = sqlite3.connect(cache_path, check_same_thread=False)
        self._db.execute("create table if not exists cache (url text primary key, body text, ts real)")
        self._db_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._last = 0.0

    def get(self, path, **params):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        with self._db_lock:
            row = self._db.execute("select body, ts from cache where url = ?", (url,)).fetchone()
        if row and time.time() - row[1] < CACHE_HOURS * 3600:
            return json.loads(row[0])
        body = self._fetch(url)
        data = json.loads(body)
        if isinstance(data, dict) and "error" in data:
            # Deezer reports errors inside a 200 response; code 4 means slow down.
            if data["error"].get("code") == 4:
                time.sleep(2)
                return self.get(path, **params)
            raise ApiError(data["error"].get("message", "Deezer error"))
        with self._db_lock:
            self._db.execute("insert or replace into cache values (?, ?, ?)", (url, body, time.time()))
            self._db.commit()
        return data

    def _fetch(self, url, tries=3):
        for attempt in range(tries):
            with self._rate_lock:  # reserve a slot; the request itself runs unlocked
                start = max(time.time(), self._last + 0.12)
                self._last = start
            time.sleep(max(0.0, start - time.time()))
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Sleeve/0.2", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.read().decode("utf-8")
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == tries - 1:
                    raise
                time.sleep(attempt + 1)
        raise RuntimeError("unreachable")

    # ---- endpoints Sleeve uses ----
    def search(self, q, kind):
        if kind == "artist":
            return shape_artist_search(self.get("search/artist", q=q, limit=10))
        if kind == "album":
            return shape_album_search(self.get("search/album", q=q, limit=20))
        if kind == "song":
            return shape_track_search(self.get("search/track", q=q, limit=20))
        raise ValueError(kind)

    def artist(self, aid):
        info = self.get(f"artist/{aid}")
        albums, index = [], 0
        while index < 400:  # pages of 100
            page = self.get(f"artist/{aid}/albums", limit=100, index=index)
            albums += page.get("data", [])
            if "next" not in page:
                break
            index += 100
        releases = shape_releases(albums)
        genre = ""
        studio = [r for r in releases if r["g"] == "Albums"]
        if studio:  # Deezer keeps genres on albums, not artists: use the latest album's
            try:
                genre = (self.get(f"album/{studio[-1]['id']}").get("genres", {}).get("data") or [{}])[0].get("name", "")
            except (ApiError, OSError):
                pass
        years = [r["y"] for r in releases if r["y"]]
        return {"id": str(info["id"]), "name": info["name"], "pic": info.get("picture_xl") or "",
                "fans": info.get("nb_fan", 0), "genre": genre, "first": min(years) if years else None,
                "releases": releases}

    def release(self, rid):
        a = self.get(f"album/{rid}")
        tracks = self.get(f"album/{rid}/tracks", limit=300).get("data", [])
        kind = KINDS.get(a.get("record_type"), "Other")
        return {"id": str(a["id"]), "t": a["title"], "y": year_of(a.get("release_date")), "k": kind, "g": group_of(kind),
                "an": a.get("artist", {}).get("name", ""), "aid": str(a.get("artist", {}).get("id", "")),
                "c": a.get("cover_medium") or "", "label": a.get("label", ""),
                "genre": ((a.get("genres") or {}).get("data") or [{}])[0].get("name", ""),
                "tracks": shape_tracks(tracks)}


# ---- pure shaping functions (tested in tests/test_deezer.py) ----

def year_of(date):
    return int(date[:4]) if date and date[:4].isdigit() and date[:4] != "0000" else None


def group_of(kind):
    return {"Album": "Albums", "EP": "EPs", "Single": "Singles"}.get(kind, "Other")


def base_title(title):
    return re.sub(r"[^a-z0-9 ]", "", EDITION.sub("", title).lower()).strip()


def shape_releases(albums):
    """Filter and sort an artist's Deezer albums into Sleeve's discography."""
    kept = {}
    for a in albums:
        title = a.get("title", "")
        if SKIP_TITLE.search(title):
            continue
        kind = KINDS.get(a.get("record_type"), "Other")
        rel = {"id": str(a["id"]), "t": title, "y": year_of(a.get("release_date")), "d": a.get("release_date", ""),
               "k": kind, "g": group_of(kind), "c": a.get("cover_medium") or ""}
        key = (rel["g"], base_title(title))
        if key not in kept or (rel["d"] or "9999") < (kept[key]["d"] or "9999"):
            kept[key] = rel  # duplicate editions: keep the original release
    out = list(kept.values())
    # A later album whose title starts with an earlier album's title is a reissue (OKNOTOK, KID A MNESIA).
    albums_by_date = sorted((r for r in out if r["g"] == "Albums"), key=lambda r: r["d"] or "9999")
    for i, r in enumerate(albums_by_date):
        b = base_title(r["t"])
        for earlier in albums_by_date[:i]:
            e = base_title(earlier["t"])
            if e and b != e and b.startswith(e + " "):
                r["k"], r["g"] = "Reissue", "Other"
                break
    out.sort(key=lambda r: (GROUP_ORDER.index(r["g"]), r["d"] or "9999", r["t"].lower()))
    return out


def shape_artist_search(d):
    return [{"id": str(a["id"]), "name": a["name"], "pic": a.get("picture_medium") or "", "fans": a.get("nb_fan", 0)}
            for a in d.get("data", [])]


def shape_album_search(d):
    out = []
    for a in d.get("data", []):
        kind = KINDS.get(a.get("record_type"), "Other")
        out.append({"id": str(a["id"]), "t": a["title"], "k": kind, "c": a.get("cover_medium") or "",
                    "an": a.get("artist", {}).get("name", ""), "aid": str(a.get("artist", {}).get("id", ""))})
    return out


def shape_track_search(d):
    out, seen = [], set()
    for t in d.get("data", []):
        artist, album = t.get("artist", {}), t.get("album", {})
        key = (t.get("title", "").lower(), artist.get("name", "").lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({"rid": str(t["id"]), "t": t.get("title", ""), "an": artist.get("name", ""), "aid": str(artist.get("id", "")),
                    "rg": str(album.get("id", "")), "rgt": album.get("title", ""), "c": album.get("cover_medium") or ""})
    return out


def shape_tracks(tracks):
    discs = {t.get("disk_number", 1) for t in tracks}
    return [{"rid": str(t["id"]), "t": t.get("title", ""), "len": (t.get("duration") or 0) * 1000,
             "disc": t.get("disk_number", 1) if len(discs) > 1 else None, "prev": t.get("preview") or ""}
            for t in tracks]
