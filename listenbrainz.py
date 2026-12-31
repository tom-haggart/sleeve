"""ListenBrainz: read a user's top artists and songs for the last 7 days.

ListenBrainz (https://listenbrainz.org) is a free, open-source listening tracker run by the
non-profit MetaBrainz. Users connect Spotify to it in their ListenBrainz settings and it
records what they play. Listening history is public, so Sleeve needs no API key: the user
just tells Sleeve their ListenBrainz username.

The Rotation is worked out here from the user's listens over a rolling 7 days, rather than
from ListenBrainz's own weekly stats, which are only recalculated about once a day.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

API = "https://api.listenbrainz.org/1/"
ROTATION_MINUTES = 15
EMPTY_SECONDS = 60
WEEK = 7 * 24 * 3600
PAGE = 1000      # the most listens ListenBrainz returns per request
MAX_PAGES = 5    # up to 5,000 listens a week is plenty


class ListenBrainzError(Exception):
    pass


class NotFound(ListenBrainzError):
    pass


def clean_username(name):
    """A ListenBrainz username as typed, trimmed (also accepts a pasted profile link)."""
    name = (name or "").strip()
    for prefix in ("https://listenbrainz.org/user/", "http://listenbrainz.org/user/", "listenbrainz.org/user/"):
        if name.lower().startswith(prefix):
            name = urllib.parse.unquote(name[len(prefix):].split("/")[0])
    if not name or len(name) > 64 or any(c in name for c in "/?#\\") or not name.isprintable():
        return None
    return name


class ListenBrainz:
    def __init__(self, fetch=None, clock=time.time):
        self._fetch = fetch or _get_json
        self._clock = clock
        self._cache, self._lock = {}, threading.Lock()

    def _user_url(self, username, path, **params):
        url = API + "user/" + urllib.parse.quote(username, safe="") + "/" + path
        return url + ("?" + urllib.parse.urlencode(params) if params else "")

    def check_user(self, username):
        """Raises NotFound if there's no ListenBrainz user with this name."""
        self._fetch(self._user_url(username, "listen-count"))

    def rotation(self, username, enrich, force=False):
        """Top 3 artists and top 3 songs of the last 7 days, cached for a few minutes."""
        now = self._clock()
        with self._lock:
            hit = self._cache.get(username.lower())
        # an empty week is only kept for a minute: right after someone connects Spotify,
        # ListenBrainz may still be importing their plays
        ttl = ROTATION_MINUTES * 60 if hit and hit[1]["listens"] else EMPTY_SECONDS
        if hit and not force and now - hit[0] < ttl:
            return hit[1]

        cutoff, listens, max_ts = now - WEEK, [], None
        for _ in range(MAX_PAGES):
            # newest first, walking back in time until we pass the 7-day mark
            params = {"count": PAGE, **({"max_ts": max_ts} if max_ts else {})}
            batch = ((self._fetch(self._user_url(username, "listens", **params)) or {})
                     .get("payload", {}).get("listens", []))
            recent = [l for l in batch if (l.get("listened_at") or 0) >= cutoff]
            listens += recent
            if len(batch) < PAGE or len(recent) < len(batch):
                break
            max_ts = min(l["listened_at"] for l in batch)

        artists, songs, names = Counter(), Counter(), {}
        for l in listens:
            md = l.get("track_metadata") or {}
            artist, track = (md.get("artist_name") or "").strip(), (md.get("track_name") or "").strip()
            if not artist:
                continue
            a = artist.lower()
            artists[a] += 1
            names.setdefault(a, artist)
            if track:
                s = (track.lower(), a)
                songs[s] += 1
                names.setdefault(s, (track, artist))

        result = {
            "user": username,
            "artists": [enrich("artist", {"name": names[a], "plays": n}) for a, n in artists.most_common(3)],
            "songs": [enrich("song", {"t": names[s][0], "an": names[s][1], "plays": n}) for s, n in songs.most_common(3)],
            "listens": len(listens),
            "at": int(now),
        }
        with self._lock:
            self._cache[username.lower()] = (now, result)
        return result

    def forget(self, username):
        with self._lock:
            self._cache.pop((username or "").lower(), None)


def _get_json(url, tries=2):
    """GET a ListenBrainz URL as JSON, retrying once if it's slow or the connection drops."""
    for attempt in range(tries):
        try:
            return _get_once(url)
        except _Retry:
            if attempt == tries - 1:
                raise ListenBrainzError("Couldn't reach ListenBrainz")
            time.sleep(0.5)


class _Retry(Exception):
    pass


def _get_once(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Sleeve/0.1", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound("There's no ListenBrainz user with that name")
        if e.code == 429:
            raise ListenBrainzError("ListenBrainz is busy, try again in a moment")
        if e.code >= 500:
            raise _Retry()
        raise ListenBrainzError("ListenBrainz had a problem")
    except ValueError:
        raise ListenBrainzError("ListenBrainz sent something unexpected")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise _Retry()
