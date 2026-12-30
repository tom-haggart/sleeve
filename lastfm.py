"""Last.fm: connect an account and read the user's top artists and songs for the last 7 days.

Enabled when LASTFM_API_KEY and LASTFM_SHARED_SECRET are set (free, from
https://www.last.fm/api/account/create).

Connecting uses Last.fm's web authentication: we send the user to Last.fm, they sign in (or
create an account) there and approve Sleeve, and Last.fm sends them back with a one-time token
that we exchange for a session key. A random `state`, kept in a short-lived HttpOnly cookie,
makes sure the callback belongs to the sign-in we started. Sleeve never sees their Last.fm
password.
"""
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://ws.audioscrobbler.com/2.0/"
AUTH = "https://www.last.fm/api/auth/"
ROTATION_MINUTES = 15


class LastfmError(Exception):
    pass


class Lastfm:
    def __init__(self, base_url, env=os.environ, fetch=None):
        self.key = env.get("LASTFM_API_KEY", "")
        self.secret = env.get("LASTFM_SHARED_SECRET", "")
        self.callback = base_url.rstrip("/") + "/auth/lastfm/callback"
        self._fetch = fetch or _get_json
        self._cache, self._lock = {}, threading.Lock()

    @property
    def enabled(self):
        return bool(self.key and self.secret)

    # ---------- connecting ----------
    def start(self):
        """(url to send the browser to, state to keep in a cookie)."""
        state = secrets.token_urlsafe(24)
        cb = self.callback + "?" + urllib.parse.urlencode({"state": state})
        return AUTH + "?" + urllib.parse.urlencode({"api_key": self.key, "cb": cb}), state

    def finish(self, token, state, cookie_state):
        """(username, session_key) for a callback, or raises LastfmError."""
        if not token or not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
            raise LastfmError("Connection couldn't be verified, please try again")
        if len(token) > 100:
            raise LastfmError("Bad token")
        data = self.call("auth.getSession", {"token": token}, signed=True)
        try:
            return data["session"]["name"], data["session"]["key"]
        except (KeyError, TypeError):
            raise LastfmError("Last.fm didn't confirm the connection")

    def sign(self, params):
        raw = "".join(k + str(params[k]) for k in sorted(params)) + self.secret
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def call(self, method, params, signed=False):
        p = {"method": method, "api_key": self.key, **params}
        if signed:
            p["api_sig"] = self.sign(p)
        data = self._fetch(API + "?" + urllib.parse.urlencode({**p, "format": "json"}))
        if isinstance(data, dict) and "error" in data:
            raise LastfmError(data.get("message") or "Last.fm error")
        return data

    # ---------- rotation ----------
    def rotation(self, username, enrich, force=False):
        """Top 3 artists and top 3 songs of the last 7 days, cached for a few minutes."""
        now = time.time()
        with self._lock:
            hit = self._cache.get(username.lower())
        if hit and not force and now - hit[0] < ROTATION_MINUTES * 60:
            return hit[1]
        q = {"user": username, "period": "7day", "limit": 3}
        artists = self.call("user.getTopArtists", q).get("topartists", {}).get("artist", [])
        tracks = self.call("user.getTopTracks", q).get("toptracks", {}).get("track", [])
        result = {
            "user": username,
            "artists": [enrich("artist", {"name": a.get("name", ""), "plays": int(a.get("playcount") or 0)}) for a in artists[:3]],
            "songs": [enrich("song", {"t": t.get("name", ""), "an": (t.get("artist") or {}).get("name", ""),
                                      "plays": int(t.get("playcount") or 0)}) for t in tracks[:3]],
            "at": int(now),
        }
        with self._lock:
            self._cache[username.lower()] = (now, result)
        return result

    def forget(self, username):
        with self._lock:
            self._cache.pop((username or "").lower(), None)


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Sleeve/0.1", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            raise LastfmError("Couldn't reach Last.fm")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise LastfmError("Couldn't reach Last.fm")

