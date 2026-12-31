"""The HTTP API end to end: a real server on a spare port, a fake Deezer and a fake mailbox.

Covers sign-up, email verification, sign-in, sessions, CSRF, password reset and change,
account deletion, rate limiting, the security headers and the catalogue/state API.
"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import auth  # noqa: E402
import deezer  # noqa: E402
import server  # noqa: E402
from tests.test_client import FakeDeezer  # noqa: E402

deezer.log = lambda msg: None
PASSWORD = "correct horse battery"


class Inbox(auth.Mailer):
    """Keeps emails in memory instead of sending them."""

    def __init__(self):
        super().__init__("/nonexistent", env={})

    def send(self, to, subject, text, html=None):
        self.sent.append((to, subject, text))

    def link(self, to, kind):
        for addr, _, text in reversed(self.sent):
            m = re.search(rf"#{kind}/([\w-]+)", text)
            if addr == to and m:
                return m.group(1)
        return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # let tests see the 302 itself


OPENER = urllib.request.build_opener(NoRedirect)


class Client:
    """A browser stand-in: keeps cookies and the CSRF token, sends the right headers."""

    def __init__(self, base):
        self.base, self.cookies, self.csrf = base, {}, None

    def req(self, path, method="GET", body=None, headers=None, csrf=True):
        h = {"Content-Type": "application/json"}
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if csrf and self.csrf:
            h["X-CSRF-Token"] = self.csrf
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            resp = OPENER.open(r)
        except urllib.error.HTTPError as e:
            resp = e
        for c in resp.headers.get_all("Set-Cookie") or []:
            name, value = c.split(";")[0].split("=", 1)
            if "Max-Age=0" in c:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        raw = resp.read()
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw
        return resp.status, resp.headers, body

    def me(self):
        body = self.req("/api/me")[2]
        self.csrf = body["csrf"]
        return body


class ServerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.DATA = cls.tmp.name
        server.LEGACY_STATE = os.path.join(cls.tmp.name, "state.json")
        server.dz = deezer.Deezer(os.path.join(cls.tmp.name, "cache.sqlite"), fetch=FakeDeezer(n=30))
        server.Handler.log_message = lambda *a: None
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{port}"
        server.HOSTS = server.allowed_hosts(cls.base, port)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        server.accounts = auth.Accounts(os.path.join(self.tmp.name, f"{self.id()}.sqlite"))
        server.mailer = self.inbox = Inbox()
        server.limits = {k: auth.RateLimiter(v.limit, v.window) for k, v in server.limits.items()}

    def signed_in(self, email="me@example.com"):
        c = Client(self.base)
        c.req("/api/auth/signup", "POST", {"email": email, "password": PASSWORD})
        c.req("/api/auth/verify", "POST", {"token": self.inbox.link(email, "verify"), "password": PASSWORD})
        c.me()
        return c


class ServerTests(ServerBase):
    # ---------- sign-up and verification ----------
    def test_signup_sends_a_verification_link_and_stores_only_a_hash(self):
        c = Client(self.base)
        code, _, body = c.req("/api/auth/signup", "POST", {"email": "Me@Example.com ", "password": PASSWORD})
        self.assertEqual((code, body), (200, {"ok": True}))
        link = self.inbox.link("me@example.com", "verify")
        self.assertIsNotNone(link)
        self.assertIsNone(server.accounts.user_by_email("me@example.com"))  # no account until confirmed
        pending = server.accounts.q("select * from pending")[0]
        self.assertTrue(pending["pw_hash"].startswith("pbkdf2_sha256$600000$"))
        self.assertNotIn(PASSWORD, pending["pw_hash"])
        self.assertNotEqual(pending["token_hash"], link)

    def test_unverified_accounts_cannot_sign_in_until_the_link_is_used(self):
        c = Client(self.base)
        c.req("/api/auth/signup", "POST", {"email": "me@example.com", "password": PASSWORD})
        code, _, body = c.req("/api/auth/login", "POST", {"email": "me@example.com", "password": PASSWORD})
        self.assertEqual(code, 403)
        self.assertTrue(body["unverified"])
        self.assertNotIn("sleeve_session", c.cookies)
        self.assertEqual(c.req("/api/auth/verify", "POST", {"token": self.inbox.link("me@example.com", "verify"), "password": PASSWORD})[0], 200)
        self.assertEqual(c.me()["user"]["email"], "me@example.com")

    def test_someone_else_signing_up_with_your_email_cannot_take_over(self):
        attacker, you = Client(self.base), Client(self.base)
        attacker.req("/api/auth/signup", "POST", {"email": "me@example.com", "password": "attacker password 1"})
        attackers_link = self.inbox.link("me@example.com", "verify")
        you.req("/api/auth/signup", "POST", {"email": "me@example.com", "password": PASSWORD})
        # you click the attacker's email by mistake: your password doesn't match it, nothing happens
        self.assertEqual(you.req("/api/auth/verify", "POST", {"token": attackers_link, "password": PASSWORD})[0], 400)
        self.assertEqual(server.accounts.count_users(), 0)
        # your own link works, and the attacker's password is useless
        self.assertEqual(you.req("/api/auth/verify", "POST", {"token": self.inbox.link("me@example.com", "verify"), "password": PASSWORD})[0], 200)
        self.assertEqual(Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": "attacker password 1"})[0], 401)
        self.assertEqual(attacker.req("/api/auth/verify", "POST", {"token": attackers_link, "password": "attacker password 1"})[0], 400)

    def test_verification_links_work_once(self):
        c = Client(self.base)
        c.req("/api/auth/signup", "POST", {"email": "me@example.com", "password": PASSWORD})
        token = self.inbox.link("me@example.com", "verify")
        self.assertEqual(c.req("/api/auth/verify", "POST", {"token": token, "password": PASSWORD})[0], 200)
        self.assertEqual(Client(self.base).req("/api/auth/verify", "POST", {"token": token, "password": PASSWORD})[0], 400)
        self.assertEqual(c.req("/api/auth/verify", "POST", {"token": "made-up", "password": PASSWORD})[0], 400)

    def test_signup_does_not_reveal_whether_an_email_is_registered(self):
        self.signed_in()
        code, _, body = Client(self.base).req("/api/auth/signup", "POST", {"email": "me@example.com", "password": "another long one"})
        self.assertEqual((code, body), (200, {"ok": True}))
        self.assertIn("already have", self.inbox.sent[-1][2])
        self.assertEqual(Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": PASSWORD})[0], 200)

    def test_weak_passwords_and_bad_emails_are_refused(self):
        c = Client(self.base)
        for email, pw in [("me@example.com", "short"), ("me@example.com", "aaaaaaaaaaaa"), ("me@example.com", "password123"),
                          ("not-an-email", PASSWORD), ("me@example.com", "x" * 300)]:
            self.assertEqual(c.req("/api/auth/signup", "POST", {"email": email, "password": pw})[0], 400, (email, pw))
        self.assertEqual(server.accounts.count_users(), 0)

    # ---------- sign-in and sessions ----------
    def test_session_cookie_is_httponly_samesite_and_stored_hashed(self):
        c = Client(self.base)
        c.req("/api/auth/signup", "POST", {"email": "me@example.com", "password": PASSWORD})
        _, headers, _ = c.req("/api/auth/verify", "POST", {"token": self.inbox.link("me@example.com", "verify"), "password": PASSWORD})
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Lax", headers["Set-Cookie"])
        token = c.cookies["sleeve_session"]
        self.assertIsNone(server.accounts.q("select 1 from sessions where token_hash = ?", (token,), one=True))
        self.assertIsNotNone(server.accounts.q("select 1 from sessions where token_hash = ?", (auth.sha256(token),), one=True))

    def test_wrong_password_and_unknown_email_get_the_same_answer(self):
        self.signed_in()
        wrong = Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": "wrong password!"})
        nobody = Client(self.base).req("/api/auth/login", "POST", {"email": "nobody@example.com", "password": "wrong password!"})
        self.assertEqual((wrong[0], wrong[2]), (nobody[0], nobody[2]))
        self.assertEqual(wrong[0], 401)

    def test_sign_in_attempts_are_rate_limited_per_account(self):
        self.signed_in()
        codes = [Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": "wrong password!"})[0]
                 for _ in range(10)]
        self.assertEqual(codes, [401] * 8 + [429, 429])
        self.assertEqual(Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": PASSWORD})[0], 429)

    def test_sign_out_ends_the_session_on_the_server(self):
        c = self.signed_in()
        old_cookies = dict(c.cookies)
        self.assertEqual(c.req("/api/auth/logout", "POST", {})[0], 200)
        self.assertIsNone(c.me()["user"])
        stale = Client(self.base)
        stale.cookies = old_cookies
        self.assertIsNone(stale.me()["user"])

    # ---------- what needs signing in ----------
    def test_catalogue_and_state_need_a_session(self):
        anon = Client(self.base)
        self.assertEqual(anon.req("/api/artist/7")[0], 401)
        self.assertEqual(anon.req("/api/state")[0], 401)
        self.assertEqual(anon.req("/api/state", "PUT", {"v": 3})[0], 401)

    def test_changes_need_the_csrf_token(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/state", "PUT", {"v": 3}, csrf=False)[0], 403)
        self.assertEqual(c.req("/api/state", "PUT", {"v": 3}, headers={"X-CSRF-Token": "guess"})[0], 403)
        self.assertEqual(c.req("/api/state", "PUT", {"v": 3})[0], 200)

    def test_cross_site_and_non_json_requests_are_refused(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/state", "PUT", {"v": 3}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(c.req("/api/state", "PUT", {"v": 3}, headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(c.req("/api/auth/login", "POST", {"email": "a@b.co", "password": "x"},
                               headers={"Content-Type": "application/x-www-form-urlencoded"})[0], 415)

    def test_unknown_hosts_are_refused(self):
        r = urllib.request.Request(self.base + "/api/me", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r)
        self.assertEqual(e.exception.code, 400)

    def test_each_account_sees_only_its_own_data(self):
        a, b = self.signed_in("a@example.com"), self.signed_in("b@example.com")
        a.req("/api/state", "PUT", {"v": 3, "log": {"1001": {"l": 1, "r": 8}}})
        self.assertEqual(a.req("/api/state")[2]["log"]["1001"]["r"], 8)
        self.assertIsNone(b.req("/api/state")[2])

    # ---------- password reset, change, deletion ----------
    def test_password_reset_works_once_and_signs_out_other_devices(self):
        laptop = self.signed_in()
        phone = Client(self.base)
        self.assertEqual(phone.req("/api/auth/forgot", "POST", {"email": "me@example.com"})[0], 200)
        token = self.inbox.link("me@example.com", "reset")
        self.assertEqual(phone.req("/api/auth/reset", "POST", {"token": token, "password": "short"})[0], 400)
        self.assertEqual(phone.req("/api/auth/reset", "POST", {"token": token, "password": "a brand new password"})[0], 200)
        self.assertEqual(phone.me()["user"]["email"], "me@example.com")
        self.assertIsNone(laptop.me()["user"])
        self.assertEqual(Client(self.base).req("/api/auth/reset", "POST", {"token": token, "password": "yet another password"})[0], 400)
        self.assertEqual(Client(self.base).req("/api/auth/login", "POST", {"email": "me@example.com", "password": PASSWORD})[0], 401)

    def test_forgot_password_does_not_reveal_accounts(self):
        code, _, body = Client(self.base).req("/api/auth/forgot", "POST", {"email": "nobody@example.com"})
        self.assertEqual((code, body), (200, {"ok": True}))
        self.assertEqual(self.inbox.sent, [])

    def test_changing_password_needs_the_current_one(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/auth/password", "POST", {"current": "nope nope nope", "password": "a brand new password"})[0], 400)
        self.assertEqual(c.req("/api/auth/password", "POST", {"current": PASSWORD, "password": "a brand new password"})[0], 200)
        self.assertEqual(c.me()["user"]["email"], "me@example.com")

    def test_deleting_an_account_removes_everything(self):
        c = self.signed_in()
        c.req("/api/state", "PUT", {"v": 3})
        self.assertEqual(c.req("/api/auth/delete", "POST", {"password": "wrong password!"})[0], 400)
        self.assertEqual(c.req("/api/auth/delete", "POST", {"password": PASSWORD})[0], 200)
        for table in ("users", "user_state", "sessions", "tokens", "pending"):
            self.assertEqual(server.accounts.q(f"select count(*) n from {table}", one=True)["n"], 0, table)

    # ---------- headers and catalogue ----------
    def test_security_headers_on_every_response(self):
        for path in ["/", "/api/me", "/api/artist/7"]:
            _, h, _ = Client(self.base).req(path)
            self.assertIn("default-src 'self'", h["Content-Security-Policy"], path)
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")

    def test_catalogue_is_cacheable_and_personal_data_is_not(self):
        c = self.signed_in()
        code, h, body = c.req("/api/artist/7")
        self.assertEqual((code, len(body["releases"])), (200, 30))
        self.assertIn("max-age", h["Cache-Control"])
        self.assertIn("app;dur=", h["Server-Timing"])
        self.assertEqual(c.req("/api/release/1001")[2]["tracks"][0]["t"], "Song")
        self.assertEqual(c.req("/api/artist/7/genre")[2], {"genre": "Rock"})
        self.assertEqual(c.req("/api/state")[1]["Cache-Control"], "no-store")
        self.assertEqual(c.req("/api/me")[1]["Cache-Control"], "no-store")

    def test_bad_ids_and_paths_are_rejected(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/artist/abc")[0], 404)
        self.assertEqual(c.req("/api/nothing")[0], 404)
        self.assertEqual(c.req("/api/search?q=&type=artist")[2], [])
        for path in ["/../server.py", "/%2e%2e/server.py", "/..%2fdata/sleeve.sqlite"]:
            self.assertEqual(Client(self.base).req(path)[0], 404, path)

    def test_oversized_bodies_are_refused(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/auth/login", "POST", {"email": "a@b.co", "password": "x" * 20000})[0], 400)

    def test_logs_from_before_accounts_go_to_the_first_account(self):
        with open(server.LEGACY_STATE, "w") as f:
            json.dump({"v": 3, "log": {"5": {"l": 1}}}, f)
        try:
            c = self.signed_in()
            self.assertEqual(c.req("/api/state")[2]["log"], {"5": {"l": 1}})
            self.assertFalse(os.path.exists(server.LEGACY_STATE))
        finally:
            for p in (server.LEGACY_STATE, server.LEGACY_STATE.replace(".json", ".imported.json")):
                if os.path.exists(p):
                    os.remove(p)


class PreviewServerTests(ServerBase):
    def test_preview_needs_sign_in_and_returns_a_fresh_link(self):
        self.assertEqual(Client(self.base).req("/api/preview/55")[0], 401)
        c = self.signed_in()
        code, h, body = c.req("/api/preview/55")
        self.assertEqual(code, 200)
        self.assertIn("dzcdn.net", body["url"])
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertEqual(c.req("/api/preview/56")[2], {"url": None})
        self.assertEqual(c.req("/api/preview/abc")[0], 404)

    def test_csp_allows_deezer_audio_only(self):
        h = Client(self.base).req("/")[1]
        self.assertIn("media-src https://*.dzcdn.net", h["Content-Security-Policy"])


class RememberMeTests(ServerBase):
    def login(self, remember):
        c = self.signed_in()
        c.req("/api/auth/logout", "POST", {})
        c = Client(self.base)
        code, h, _ = c.req("/api/auth/login", "POST", {"email": "me@example.com", "password": PASSWORD, "remember": remember})
        self.assertEqual(code, 200)
        return c, [x for x in h.get_all("Set-Cookie") if x.startswith("sleeve_session=")][0]

    def session_row(self):
        return server.accounts.q("select created, expires from sessions order by created desc limit 1", one=True)

    def test_remember_me_keeps_you_signed_in_for_30_days(self):
        _, cookie = self.login(True)
        self.assertIn(f"Max-Age={30 * 86400}", cookie)
        row = self.session_row()
        self.assertGreater(row["expires"] - row["created"], 29 * 86400)

    def test_without_remember_me_the_session_ends_with_the_browser(self):
        _, cookie = self.login(False)
        self.assertNotIn("Max-Age", cookie)
        row = self.session_row()
        self.assertLessEqual(row["expires"] - row["created"], auth.SHORT_SESSION_HOURS * 3600 + 1)

    def test_only_a_real_true_counts_as_remember(self):
        _, cookie = self.login("yes")
        self.assertNotIn("Max-Age", cookie)

    def test_remembered_sessions_renew_while_you_use_them(self):
        c, _ = self.login(True)
        server.accounts.q("update sessions set created = created - ?, expires = expires - ?", (10 * 86400, 10 * 86400))
        before = self.session_row()["expires"]
        code, h, _ = c.req("/api/me")
        self.assertEqual(code, 200)
        self.assertTrue(any(x.startswith("sleeve_session=") and "Max-Age" in x for x in h.get_all("Set-Cookie") or []))
        self.assertGreater(self.session_row()["expires"], before + 9 * 86400)
        # a second request the same day doesn't renew again
        self.assertFalse(any(x.startswith("sleeve_session=") for x in c.req("/api/me")[1].get_all("Set-Cookie") or []))

    def test_short_sessions_are_not_renewed(self):
        c, _ = self.login(False)
        before = self.session_row()["expires"]
        c.req("/api/me")
        self.assertEqual(self.session_row()["expires"], before)


class ListenBrainzServerTests(ServerBase):
    """Connecting ListenBrainz through the real server, with ListenBrainz itself faked."""

    def setUp(self):
        super().setUp()
        import listenbrainz
        from tests.test_listenbrainz import NOW, FakeListenBrainz
        server.listenbrainz = listenbrainz.ListenBrainz(fetch=FakeListenBrainz(), clock=lambda: NOW)
        server.enrich = lambda kind, item: item

    def connect(self, c, name="tomlistens"):
        c.me()
        return c.req("/api/listenbrainz/connect", "POST", {"username": name})

    def test_rotation_before_and_after_connecting(self):
        c = self.signed_in()
        self.assertEqual(c.req("/api/rotation")[2], {"connected": False})
        code, _, body = self.connect(c, " https://listenbrainz.org/user/tomlistens/ ")
        self.assertEqual((code, body["username"]), (200, "tomlistens"))
        self.assertEqual(c.me()["user"]["listenbrainz"], "tomlistens")
        rot = c.req("/api/rotation")[2]
        self.assertTrue(rot["connected"])
        self.assertEqual(rot["artists"][0]["name"], "Radiohead")
        self.assertEqual(len(rot["songs"]), 3)

    def test_unknown_or_bad_usernames_are_refused(self):
        c = self.signed_in()
        self.assertEqual(self.connect(c, "nobody")[0], 400)
        self.assertEqual(self.connect(c, "")[0], 400)
        self.assertEqual(self.connect(c, "../../admin")[0], 400)
        self.assertIsNone(c.me()["user"]["listenbrainz"])

    def test_connecting_needs_sign_in_and_csrf(self):
        self.assertEqual(Client(self.base).req("/api/listenbrainz/connect", "POST", {"username": "tomlistens"})[0], 401)
        self.assertEqual(Client(self.base).req("/api/rotation")[0], 401)
        c = self.signed_in()
        c.me()
        self.assertEqual(c.req("/api/listenbrainz/connect", "POST", {"username": "tomlistens"}, csrf=False)[0], 403)

    def test_disconnect_needs_csrf_and_works(self):
        c = self.signed_in()
        self.connect(c)
        self.assertEqual(c.req("/api/listenbrainz/disconnect", "POST", {}, csrf=False)[0], 403)
        self.assertEqual(c.req("/api/listenbrainz/disconnect", "POST", {})[0], 200)
        self.assertIsNone(c.me()["user"]["listenbrainz"])

    def test_deleting_an_account_removes_the_link(self):
        c = self.signed_in()
        self.connect(c)
        c.req("/api/auth/delete", "POST", {"password": PASSWORD})
        self.assertEqual(server.accounts.q("select count(*) n from listenbrainz", one=True)["n"], 0)


class GoogleTests(unittest.TestCase):
    def make(self, claims):
        import base64
        import google_oauth
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        g = google_oauth.Google("http://127.0.0.1:8000", env={"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "s"},
                                post=lambda url, fields: {"id_token": f"h.{payload}.sig"})
        url, cookie = g.start()
        state, _, nonce = cookie.split(".")
        return g, url, cookie, state, nonce

    def good(self, n, **over):
        import time
        c = {"iss": "https://accounts.google.com", "aud": "cid", "exp": time.time() + 60, "nonce": n,
             "sub": "123", "email": "me@gmail.com", "email_verified": True}
        c.update(over)
        return c

    def test_valid_sign_in(self):
        import google_oauth
        g, url, cookie, state, nonce = self.make({})
        self.assertIn("code_challenge_method=S256", url)
        g._post = lambda u, f: {"id_token": "h." + auth.b64(json.dumps(self.good(nonce)).encode()) + ".s"}
        self.assertEqual(g.finish("code", state, cookie), ("123", "me@gmail.com"))
        with self.assertRaises(google_oauth.GoogleError):
            g.finish("code", "wrong-state", cookie)

    def test_bad_claims_are_rejected(self):
        import time
        import google_oauth
        g, _, cookie, state, nonce = self.make({})
        for over in [{"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": time.time() - 1},
                     {"nonce": "replayed"}, {"email_verified": False}]:
            g._post = lambda u, f, o=over: {"id_token": "h." + auth.b64(json.dumps(self.good(nonce, **o)).encode()) + ".s"}
            with self.assertRaises(google_oauth.GoogleError, msg=over):
                g.finish("code", state, cookie)


if __name__ == "__main__":
    unittest.main()
