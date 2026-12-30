"""Sign in with Google (OpenID Connect, authorization-code flow with PKCE).

Enabled when GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set. Protections:
- `state` (random, kept in a short-lived HttpOnly cookie) stops cross-site request forgery.
- PKCE (`code_verifier`) means an intercepted authorization code is useless on its own.
- `nonce` ties the returned ID token to this sign-in attempt.
- The ID token comes straight from Google's token endpoint over TLS, authenticated with our
  client secret, so per OpenID Connect Core 3.1.3.7 its claims are checked (issuer, audience,
  expiry, nonce, verified email) rather than its signature.
"""
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import urllib.request

from auth import b64, unb64

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


class GoogleError(Exception):
    pass


class Google:
    def __init__(self, base_url, env=os.environ, post=None):
        self.client_id = env.get("GOOGLE_CLIENT_ID", "")
        self.secret = env.get("GOOGLE_CLIENT_SECRET", "")
        self.redirect_uri = base_url.rstrip("/") + "/auth/google/callback"
        self._post = post or _post_form  # injectable for tests

    @property
    def enabled(self):
        return bool(self.client_id and self.secret)

    def start(self):
        """(url to send the browser to, value for the short-lived oauth cookie)."""
        state, verifier, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(48), secrets.token_urlsafe(24)
        challenge = b64(hashlib.sha256(verifier.encode()).digest())
        url = AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "redirect_uri": self.redirect_uri, "response_type": "code",
            "scope": "openid email", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})
        return url, f"{state}.{verifier}.{nonce}"

    def finish(self, code, state, cookie):
        """Verified (google_sub, email) for a callback, or raises GoogleError."""
        try:
            want_state, verifier, nonce = (cookie or "").split(".")
        except ValueError:
            raise GoogleError("Sign-in expired, please try again")
        if not code or not state or not secrets.compare_digest(state, want_state):
            raise GoogleError("Sign-in couldn't be verified, please try again")
        tokens = self._post(TOKEN_URL, {
            "code": code, "client_id": self.client_id, "client_secret": self.secret,
            "redirect_uri": self.redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier})
        try:
            claims = json.loads(unb64(tokens["id_token"].split(".")[1]))
        except (KeyError, IndexError, ValueError):
            raise GoogleError("Google didn't return an identity")
        if claims.get("iss") not in ISSUERS or claims.get("aud") != self.client_id:
            raise GoogleError("Identity wasn't issued for Sleeve")
        if float(claims.get("exp", 0)) < time.time():
            raise GoogleError("Identity expired, please try again")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise GoogleError("Sign-in couldn't be verified, please try again")
        if not claims.get("email") or claims.get("email_verified") not in (True, "true"):
            raise GoogleError("Your Google account's email isn't verified")
        return str(claims["sub"]), claims["email"]


def _post_form(url, fields):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except Exception:
        raise GoogleError("Couldn't complete sign-in with Google")
