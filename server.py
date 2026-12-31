"""Sleeve's server: serves the app, a JSON API, accounts and sign-in.

    python3 server.py            # then open http://127.0.0.1:8000

Settings come from environment variables or a `.env` file next to this one (see README):
SLEEVE_URL, SMTP_*, MAIL_FROM, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, SLEEVE_DATA, PORT.

Security, request by request:
- Only requests addressed to Sleeve's own host are answered (blocks DNS rebinding).
- Every response carries a strict Content-Security-Policy and other protective headers.
- Sessions live in an HttpOnly, SameSite=Lax cookie (Secure over HTTPS) that scripts can't read.
- Anything that changes data must send JSON, come from Sleeve's own origin, and, once signed in,
  carry the session's CSRF token in an X-CSRF-Token header.
- Sign-in, sign-up and email-sending endpoints are rate limited per IP address and per email,
  and give the same answer whether or not an account exists.
- Catalogue and saved data are only available to signed-in users.
- Errors never expose internals; details go to the server log.

Uses only the Python standard library.
"""
import hmac
import json
import mimetypes
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    """Read KEY=VALUE lines from a .env file without overriding real environment variables."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env(os.path.join(ROOT, ".env"))

from auth import (RESET_HOURS, SESSION_DAYS, Accounts, Mailer, RateLimiter, email_html,  # noqa: E402
                  normalize_email, password_problem, valid_email, verify_password)
from deezer import ApiError, Deezer  # noqa: E402
from google_oauth import Google, GoogleError  # noqa: E402
from listenbrainz import ListenBrainz, ListenBrainzError, NotFound, clean_username  # noqa: E402

PORT = int(os.environ.get("PORT", "8000"))
BASE_URL = (os.environ.get("SLEEVE_URL") or f"http://localhost:{PORT}").rstrip("/")
HTTPS = BASE_URL.startswith("https://")
STATIC = os.path.join(ROOT, "static")
DATA = os.environ.get("SLEEVE_DATA") or os.path.join(ROOT, "data")  # override to keep test data separate
LEGACY_STATE = os.path.join(DATA, "state.json")  # single-user data from before accounts
ID = re.compile(r"^[0-9]{1,15}$")
MAX_STATE = 2 * 1024 * 1024
MAX_FORM = 16 * 1024
SESSION_COOKIE = "sleeve_session"
OAUTH_COOKIE = "sleeve_oauth"

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data: https://*.dzcdn.net; media-src https://*.dzcdn.net; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")


def allowed_hosts(base_url, port):
    return {urllib.parse.urlparse(base_url).netloc, f"127.0.0.1:{port}", f"localhost:{port}"}


dz = Deezer(os.path.join(DATA, "deezer-cache.sqlite"))
accounts = Accounts(os.path.join(DATA, "sleeve.sqlite"))
mailer = Mailer(os.path.join(DATA, "outbox"))
google = Google(BASE_URL)
listenbrainz = ListenBrainz()
HOSTS = allowed_hosts(BASE_URL, PORT)

limits = {
    "ip_auth": RateLimiter(30, 15 * 60),      # sign-in / sign-up / reset attempts per IP
    "email_login": RateLimiter(8, 15 * 60),   # sign-in attempts per email
    "email_send": RateLimiter(4, 60 * 60),    # emails sent to one address per hour
    "ip_api": RateLimiter(600, 60),           # general API use per IP
}


class Handler(BaseHTTPRequestHandler):
    server_version = "Sleeve"
    sys_version = ""

    # ---------- plumbing ----------
    def log_message(self, fmt, *args):
        ms = (time.time() - getattr(self, "_started", time.time())) * 1000
        line = re.sub(r"(token|code|state)=[^&\s]+", r"\1=…", fmt % args)  # never log secrets
        sys.stderr.write(f"  {line}  {ms:.0f}ms\n")

    def ip(self):
        return self.client_address[0]

    def security_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if HTTPS:
            self.send_header("Strict-Transport-Security", "max-age=31536000")

    def cookie(self, name):
        try:
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return c[name].value if name in c else None
        except Exception:
            return None

    def set_cookie(self, name, value, max_age, path="/"):
        """max_age=None makes a cookie that lasts until the browser is closed."""
        parts = [f"{name}={value}", f"Path={path}"] + ([] if max_age is None else [f"Max-Age={max_age}"]) + ["HttpOnly", "SameSite=Lax"]
        if HTTPS:
            parts.append("Secure")
        self._cookies.append("; ".join(parts))

    def send_json(self, obj, code=200, cache=False):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # Catalogue data can be reused by the browser for a few minutes; anything personal never is.
        self.send_header("Cache-Control", "private, max-age=600" if cache and code == 200 else "no-store")
        self.send_header("Server-Timing", f"app;dur={(time.time() - self._started) * 1000:.0f}")
        for c in self._cookies:
            self.send_header("Set-Cookie", c)
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        for c in self._cookies:
            self.send_header("Set-Cookie", c)
        self.security_headers()
        self.end_headers()

    def fail(self, code, msg, **extra):
        return self.send_json({"error": msg, **extra}, code)

    def read_json(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > limit:
            raise ValueError("size")
        data = json.loads(self.rfile.read(n))
        if not isinstance(data, dict):
            raise ValueError("shape")
        return data

    def current(self):
        """(user, csrf, token) for the request's session cookie."""
        token = self.cookie(SESSION_COOKIE)
        user, csrf = accounts.session(token)
        if user and not getattr(self, "_renewed", False) and accounts.renew_session(token):
            self._renewed = True
            self.set_cookie(SESSION_COOKIE, token, SESSION_DAYS * 86400)
        return user, csrf, token

    def start_session(self, user_id, remember=False):
        token = accounts.create_session(user_id, remember)
        self.set_cookie(SESSION_COOKIE, token, SESSION_DAYS * 86400 if remember else None)
        import_legacy_state(user_id)
        return token

    def handle_one(self, method):
        self._started, self._cookies, self._renewed = time.time(), [], False
        if self.headers.get("Host", "") not in HOSTS:
            self.send_error(400, "Unknown host")
            return
        if not limits["ip_api"].allow(self.ip()):
            return self.fail(429, "Too many requests. Slow down a moment.")
        try:
            url = urllib.parse.urlparse(self.path)
            if method == "GET":
                return self.route_get(url)
            # Changes must be JSON from our own origin: browsers won't send that cross-site without permission.
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).netloc not in HOSTS:
                return self.fail(403, "Cross-site request refused")
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self.fail(415, "Send JSON")
            return self.route_change(method, url.path)
        except Exception:
            traceback.print_exc()
            try:
                return self.fail(500, "Something went wrong on the server.")
            except Exception:
                pass

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")

    def do_PUT(self):
        self.handle_one("PUT")

    # ---------- GET ----------
    def route_get(self, url):
        parts = [p for p in url.path.split("/") if p]
        if parts == ["auth", "google", "start"]:
            return self.google_start()
        if parts == ["auth", "google", "callback"]:
            return self.google_callback(urllib.parse.parse_qs(url.query))
        if parts[:1] != ["api"]:
            return self.serve_static(url.path)
        user, csrf, _ = self.current()
        if parts == ["api", "me"]:
            return self.send_json({"user": public_user(user) if user else None, "csrf": csrf,
                                   "google": google.enabled, "mail": mailer.configured})
        if not user:
            return self.fail(401, "Please sign in")
        try:
            if parts == ["api", "search"]:
                qs = urllib.parse.parse_qs(url.query)
                q = (qs.get("q") or [""])[0].strip()[:100]
                kind = (qs.get("type") or ["artist"])[0]
                if not q or kind not in ("artist", "album", "song"):
                    return self.send_json([])
                return self.send_json(dz.search(q, kind), cache=True)
            if len(parts) == 3 and parts[1] in ("artist", "release") and ID.match(parts[2]):
                fn = dz.artist if parts[1] == "artist" else dz.release
                return self.send_json(fn(parts[2]), cache=True)
            if len(parts) == 4 and parts[1] == "artist" and parts[3] == "genre" and ID.match(parts[2]):
                return self.send_json(dz.genre(parts[2]), cache=True)
            if parts == ["api", "state"]:
                return self.send_json(accounts.get_state(user["id"]))
            if len(parts) == 3 and parts[1] == "preview" and ID.match(parts[2]):
                return self.send_json({"url": dz.preview(parts[2])})
            if parts == ["api", "rotation"]:
                return self.rotation(user, "refresh=1" in url.query)
            return self.fail(404, "Not found")
        except ApiError:
            return self.fail(404, "Deezer couldn't find that")
        except (urllib.error.URLError, TimeoutError, OSError):
            return self.fail(503, "Couldn't reach Deezer. Check your internet connection.")

    # ---------- POST / PUT ----------
    def route_change(self, method, path):
        try:
            body = self.read_json(MAX_STATE if path == "/api/state" else MAX_FORM)
        except (ValueError, json.JSONDecodeError):
            return self.fail(400, "Bad request")
        user, csrf, token = self.current()
        public = {"/api/auth/signup", "/api/auth/login", "/api/auth/verify", "/api/auth/resend",
                  "/api/auth/forgot", "/api/auth/reset"}
        if method == "POST" and path in public:
            if not limits["ip_auth"].allow(self.ip()):
                return self.fail(429, "Too many attempts. Wait a few minutes and try again.")
            return getattr(self, "auth_" + path.rsplit("/", 1)[1])(body)
        if not user:
            return self.fail(401, "Please sign in")
        sent = self.headers.get("X-CSRF-Token", "")
        if not csrf or not sent or not hmac.compare_digest(sent.encode(), csrf.encode()):
            return self.fail(403, "Your session expired. Reload the page.")
        if method == "PUT" and path == "/api/state":
            accounts.put_state(user["id"], body)
            return self.send_json({"ok": True})
        if method == "POST" and path == "/api/auth/logout":
            accounts.end_session(token)
            self.set_cookie(SESSION_COOKIE, "", 0)
            return self.send_json({"ok": True})
        if method == "POST" and path == "/api/auth/logout-all":
            accounts.end_all_sessions(user["id"])
            accounts.end_session(token)
            self.set_cookie(SESSION_COOKIE, "", 0)
            return self.send_json({"ok": True})
        if method == "POST" and path == "/api/listenbrainz/connect":
            return self.listenbrainz_connect(user, body)
        if method == "POST" and path == "/api/listenbrainz/disconnect":
            link = accounts.get_listenbrainz(user["id"])
            if link:
                listenbrainz.forget(link["username"])
            accounts.clear_listenbrainz(user["id"])
            return self.send_json({"ok": True})
        if method == "POST" and path == "/api/auth/password":
            return self.change_password(user, token, body)
        if method == "POST" and path == "/api/auth/delete":
            return self.delete_account(user, body)
        return self.fail(404, "Not found")

    # ---------- account actions ----------
    def auth_signup(self, body):
        email, password = normalize_email(body.get("email")), body.get("password")
        if not valid_email(email):
            return self.fail(400, "Enter a valid email address.")
        problem = password_problem(password, email)
        if problem:
            return self.fail(400, problem)
        if not accounts.user_by_email(email):
            send_verification(email, password=password)
        elif limits["email_send"].allow(email):
            link = f"{BASE_URL}/#forgot"
            mailer.send(email, "Someone tried to create a Sleeve account with your email",
                        f"You already have a Sleeve account with this email. Sign in at {BASE_URL}/#signin "
                        f"or reset your password at {link}\n\nIf this wasn't you, you can ignore this email.",
                        email_html("You already have an account", "Someone tried to sign up with this email. "
                                   "If it was you, sign in or reset your password.", "Reset password", link))
        # Same answer whether or not the email was already registered.
        return self.send_json({"ok": True})

    def auth_verify(self, body):
        result, uid = accounts.confirm_pending(body.get("token"), body.get("password"))
        if result == "mismatch":
            return self.fail(400, "That isn't the password you chose when you signed up with this link. "
                                  "Try again, or sign up again for a new link.")
        if result == "exists":
            return self.fail(400, "This email is already confirmed. Sign in instead.")
        if result != "ok":
            return self.fail(400, "This link has expired or has already been used. Sign up again for a new one.")
        self.start_session(uid, remember=body.get("remember") is True)
        return self.send_json({"ok": True})

    def auth_login(self, body):
        email, password = normalize_email(body.get("email")), body.get("password")
        if not isinstance(password, str) or not email or len(password) > 256:
            return self.fail(400, "Enter your email and password.")
        if not limits["email_login"].allow(email):
            return self.fail(429, "Too many attempts for this account. Wait 15 minutes or reset your password.")
        user = accounts.check_login(email, password)
        if not user:
            pending = accounts.pending_matching(email, password)
            if pending:
                send_verification(email, pw_hash=pending["pw_hash"])
                return self.fail(403, "Confirm your email first. We've sent you a new link.", unverified=True)
            return self.fail(401, "Email or password is incorrect.")
        self.start_session(user["id"], remember=body.get("remember") is True)
        return self.send_json({"ok": True})

    def auth_resend(self, body):
        email = normalize_email(body.get("email"))
        pending = accounts.latest_pending(email) if valid_email(email) and not accounts.user_by_email(email) else None
        if pending:
            send_verification(email, pw_hash=pending["pw_hash"])
        return self.send_json({"ok": True})

    def auth_forgot(self, body):
        email = normalize_email(body.get("email"))
        user = accounts.user_by_email(email) if valid_email(email) else None
        if user and limits["email_send"].allow(email):
            token = accounts.create_token(user["id"], "reset", RESET_HOURS)
            link = f"{BASE_URL}/#reset/{token}"
            mailer.send(email, "Reset your Sleeve password",
                        f"Reset your password with this link (it works once, for 1 hour):\n\n{link}\n\n"
                        "If you didn't ask for this, ignore this email.",
                        email_html("Reset your password", "This link works once and expires in 1 hour.",
                                   "Choose a new password", link))
        return self.send_json({"ok": True})

    def auth_reset(self, body):
        password = body.get("password")
        problem = password_problem(password)  # check before using up the link, so a typo doesn't waste it
        if problem:
            return self.fail(400, problem)
        uid = accounts.use_token(body.get("token"), "reset")
        user = accounts.user_by_id(uid) if uid else None
        if not user:
            return self.fail(400, "This reset link has expired or has already been used. Ask for a new one.")
        problem = password_problem(password, user["email"])
        if problem:
            return self.fail(400, problem)
        accounts.set_password(uid, password)
        accounts.mark_verified(uid)  # they proved they own the email
        accounts.end_all_sessions(uid)
        self.start_session(uid)
        return self.send_json({"ok": True})

    def change_password(self, user, token, body):
        current, new = body.get("current"), body.get("password")
        if user["pw_hash"] and not verify_password(current or "", user["pw_hash"]):
            return self.fail(400, "Your current password is incorrect.")
        problem = password_problem(new, user["email"])
        if problem:
            return self.fail(400, problem)
        accounts.set_password(user["id"], new)
        accounts.end_all_sessions(user["id"], except_token=token)
        return self.send_json({"ok": True})

    def delete_account(self, user, body):
        if user["pw_hash"]:
            ok = verify_password(body.get("password") or "", user["pw_hash"])
        else:
            ok = normalize_email(body.get("email")) == user["email"]
        if not ok:
            return self.fail(400, "That doesn't match. Nothing was deleted.")
        accounts.delete_user(user["id"])  # sessions, tokens and saved data go with it
        self.set_cookie(SESSION_COOKIE, "", 0)
        return self.send_json({"ok": True})

    # ---------- Google ----------
    def google_start(self):
        if not google.enabled:
            return self.redirect("/#signin/google-off")
        url, cookie = google.start()
        self.set_cookie(OAUTH_COOKIE, cookie, 600, path="/auth/google")
        return self.redirect(url)

    def google_callback(self, qs):
        cookie = self.cookie(OAUTH_COOKIE)
        self.set_cookie(OAUTH_COOKIE, "", 0, path="/auth/google")
        if not google.enabled or "error" in qs:
            return self.redirect("/#signin/google-cancelled")
        try:
            sub, email = google.finish((qs.get("code") or [""])[0], (qs.get("state") or [""])[0], cookie)
        except GoogleError as e:
            sys.stderr.write(f"  Google sign-in failed: {e}\n")
            return self.redirect("/#signin/google-error")
        user = accounts.user_by_google(sub)
        if user:
            uid = user["id"]
        else:
            user = accounts.user_by_email(email)
            if user and user["google_sub"] and user["google_sub"] != sub:
                return self.redirect("/#signin/google-error")
            if user:
                accounts.link_google(user["id"], sub)
                uid = user["id"]
            else:
                uid = accounts.create_user(email, None, verified=True, google_sub=sub)
        self.start_session(uid, remember=True)  # Google sign-in has no checkbox; it keeps you signed in
        return self.redirect("/#home")

    # ---------- ListenBrainz ----------
    def listenbrainz_connect(self, user, body):
        name = clean_username(body.get("username"))
        if not name:
            return self.fail(400, "Enter your ListenBrainz username.")
        try:
            listenbrainz.check_user(name)
        except NotFound:
            return self.fail(400, "There's no ListenBrainz user with that name. Check the spelling.")
        except ListenBrainzError as e:
            return self.fail(503, f"{e}. Please try again.")
        accounts.set_listenbrainz(user["id"], name)
        listenbrainz.forget(name)
        return self.send_json({"ok": True, "username": name})

    def rotation(self, user, refresh):
        link = accounts.get_listenbrainz(user["id"])
        if not link:
            return self.send_json({"connected": False})
        try:
            data = listenbrainz.rotation(link["username"], enrich, force=refresh)
        except ListenBrainzError as e:
            return self.fail(503, f"Couldn't get your week from ListenBrainz: {e}")
        return self.send_json({"connected": True, **data})

    # ---------- files ----------
    def serve_static(self, path):
        rel = "index.html" if path in ("", "/") else urllib.parse.unquote(path).lstrip("/")
        full = os.path.realpath(os.path.join(STATIC, rel))
        if not full.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(full):
            return self.fail(404, "Not found")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(full)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.security_headers()
        self.end_headers()
        self.wfile.write(body)


def enrich(kind, item):
    """Match a ListenBrainz artist or song to Deezer, for a photo, cover and a page to link to."""
    try:
        if kind == "artist":
            hits = dz.search(item["name"], "artist")
            hit = next((h for h in hits if h["name"].lower() == item["name"].lower()), hits[0] if hits else None)
            if hit:
                item.update(id=hit["id"], pic=(hit.get("pic") or "").replace("/56x56-", "/500x500-"))
        else:
            hits = dz.search(f'{item["an"]} {item["t"]}', "song")
            hit = next((h for h in hits if h["an"].lower() == item["an"].lower()), hits[0] if hits else None)
            if hit:
                item.update(rid=hit["rid"], rg=hit["rg"], rgt=hit["rgt"], c=hit.get("c"), aid=hit.get("aid"))
    except Exception:
        pass  # still show the name and play count without a picture
    return item


def public_user(user):
    link = accounts.get_listenbrainz(user["id"])
    return {"email": user["email"], "verified": bool(user["verified"]),
            "google": bool(user["google_sub"]), "password": bool(user["pw_hash"]),
            "listenbrainz": link["username"] if link else None}


def send_verification(email, password=None, pw_hash=None):
    if not limits["email_send"].allow(email):
        return
    token = accounts.create_pending(email, password, pw_hash)
    link = f"{BASE_URL}/#verify/{token}"
    mailer.send(email, "Confirm your email for Sleeve",
                f"Welcome to Sleeve. Confirm your email with this link (it works once, for 24 hours). "
                f"You'll be asked for the password you chose:\n\n{link}\n\n"
                "If you didn't sign up, ignore this email and no account will be created.",
                email_html("Confirm your email", "Welcome to Sleeve. Confirm your email to start logging.",
                           "Confirm email", link))


def import_legacy_state(uid):
    """Logs saved before accounts existed belong to whoever creates the first account."""
    if os.path.exists(LEGACY_STATE) and accounts.count_users() == 1 and accounts.get_state(uid) is None:
        try:
            with open(LEGACY_STATE, encoding="utf-8") as f:
                accounts.put_state(uid, json.load(f))
            os.replace(LEGACY_STATE, LEGACY_STATE.replace(".json", ".imported.json"))
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    accounts.purge_expired()
    print(f"Sleeve running at {BASE_URL}  (Ctrl+C to stop)")
    print(f"  email: {'sending via ' + mailer.host if mailer.configured else 'not set up yet: emails are saved to data/outbox and their links printed here'}")
    print(f"  Google sign-in: {'on' if google.enabled else 'off (set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)'}")
    print("  Rotation: from ListenBrainz (no key needed)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
