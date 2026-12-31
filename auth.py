"""Accounts for Sleeve: users, password hashing, sessions, one-time email tokens, rate limits and email.

Security decisions, in one place:

- Passwords are hashed with PBKDF2-HMAC-SHA256, 600,000 iterations and a random 16-byte salt
  (OWASP's current recommendation for PBKDF2). The stored string names its algorithm and cost,
  so hashes can be upgraded later; older hashes are re-hashed automatically at the next sign-in.
- Session tokens, email-verification tokens and password-reset tokens are 32 random bytes from
  `secrets`. Only their SHA-256 hashes are stored, so a leaked database can't be used to sign in.
- Verification links last 24 hours, reset links 1 hour; each works once.
- Resetting or changing a password signs out every other session.
- Comparisons of secrets use `hmac.compare_digest` (constant time).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import threading
import time
from collections import defaultdict, deque
from email.message import EmailMessage

PBKDF2_ITERATIONS = 600_000
SESSION_DAYS = 30      # "Remember me": stays signed in, renewed while you keep using it
SHORT_SESSION_HOURS = 12  # without it: until the browser closes, and at most this long
VERIFY_HOURS = 24
RESET_HOURS = 1
MIN_PASSWORD = 10
MAX_PASSWORD = 256  # bounds hashing work per request
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

SCHEMA = """
create table if not exists users (
  id integer primary key,
  email text not null unique collate nocase,
  pw_hash text,
  verified integer not null default 0,
  google_sub text unique,
  created real not null
);
create table if not exists sessions (
  token_hash text primary key,
  user_id integer not null references users(id) on delete cascade,
  csrf text not null,
  created real not null,
  expires real not null
);
create table if not exists tokens (
  token_hash text primary key,
  user_id integer not null references users(id) on delete cascade,
  kind text not null,
  expires real not null
);
create table if not exists pending (
  token_hash text primary key,
  email text not null collate nocase,
  pw_hash text not null,
  expires real not null
);
drop table if exists lastfm;
create table if not exists listenbrainz (
  user_id integer primary key references users(id) on delete cascade,
  username text not null,
  linked real not null
);
create table if not exists user_state (
  user_id integer primary key references users(id) on delete cascade,
  body text not null,
  updated real not null
);
"""


# ---------- passwords ----------

def hash_password(password, iterations=PBKDF2_ITERATIONS):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${b64(salt)}${b64(dk)}"


def verify_password(password, stored):
    """True if the password matches. Never raises on bad input."""
    try:
        algo, iterations, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), unb64(salt), int(iterations))
        return hmac.compare_digest(dk, unb64(expected))
    except (ValueError, AttributeError, TypeError):
        return False


def needs_rehash(stored):
    try:
        return int(stored.split("$")[1]) < PBKDF2_ITERATIONS
    except (ValueError, IndexError, AttributeError):
        return True




def password_problem(password, email=""):
    """A sentence explaining what's wrong with a new password, or None if it's acceptable."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    if email and password.lower() == email.lower():
        return "Don't use your email address as your password."
    if len(set(password)) < 4:
        return "That password is too easy to guess."
    if password.lower() in COMMON_PASSWORDS:
        return "That's one of the most common passwords. Pick something less guessable."
    return None


COMMON_PASSWORDS = {
    "password123", "password1234", "1234567890", "12345678910", "qwertyuiop", "iloveyou123",
    "qwerty12345", "football123", "letmein1234", "welcome1234", "passw0rd123", "abcdefghij",
    "0987654321", "1q2w3e4r5t", "monkey12345", "dragon12345", "baseball123", "sunshine123",
}


def normalize_email(email):
    return email.strip().lower() if isinstance(email, str) else ""


def valid_email(email):
    return len(email) <= 254 and bool(EMAIL_RE.match(email))


# ---------- helpers ----------

def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sha256(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


# A dummy hash so a sign-in for an unknown email takes as long as one for a real account,
# which stops attackers telling the two apart by timing.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


# ---------- storage ----------

class Accounts:
    def __init__(self, db_path):
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("pragma foreign_keys = on")
            self.db.execute("pragma journal_mode = wal")
            self.db.executescript(SCHEMA)
        try:
            os.chmod(db_path, 0o600)  # only your user account can read the database file
        except OSError:
            pass

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.fetchone() if one else cur.fetchall()

    # users
    def user_by_email(self, email):
        return self.q("select * from users where email = ?", (normalize_email(email),), one=True)

    def user_by_id(self, uid):
        return self.q("select * from users where id = ?", (uid,), one=True)

    def user_by_google(self, sub):
        return self.q("select * from users where google_sub = ?", (sub,), one=True)

    def create_user(self, email, password=None, verified=False, google_sub=None):
        with self.lock:
            cur = self.db.execute(
                "insert into users (email, pw_hash, verified, google_sub, created) values (?, ?, ?, ?, ?)",
                (normalize_email(email), hash_password(password) if password else None, int(verified), google_sub, time.time()))
            self.db.commit()
            return cur.lastrowid

    def set_password(self, uid, password):
        self.q("update users set pw_hash = ? where id = ?", (hash_password(password) if password else None, uid))

    def mark_verified(self, uid):
        self.q("update users set verified = 1 where id = ?", (uid,))

    def link_google(self, uid, sub):
        self.q("update users set google_sub = ?, verified = 1 where id = ?", (sub, uid))

    def delete_user(self, uid):
        self.q("delete from users where id = ?", (uid,))

    def count_users(self):
        return self.q("select count(*) n from users", one=True)["n"]

    def check_login(self, email, password):
        """The user row if the email and password match a password account, else None. Constant-ish time."""
        user = self.user_by_email(email)
        if not user or not user["pw_hash"]:
            verify_password(password, _DUMMY_HASH)  # same work as a real check
            return None
        if not verify_password(password, user["pw_hash"]):
            return None
        if needs_rehash(user["pw_hash"]):
            self.set_password(user["id"], password)
        return user

    # sessions
    def create_session(self, uid, remember=False):
        token, now = new_token(), time.time()
        life = SESSION_DAYS * 86400 if remember else SHORT_SESSION_HOURS * 3600
        self.q("insert into sessions values (?, ?, ?, ?, ?)", (sha256(token), uid, new_token(), now, now + life))
        return token

    def renew_session(self, token):
        """Push a remembered session's expiry back to 30 days from now, at most once a day.
        True if it was renewed (so the cookie should be sent again)."""
        now = time.time()
        row = self.q("select created, expires from sessions where token_hash = ?", (sha256(token or ""),), one=True)
        if not row or row["expires"] - row["created"] <= SHORT_SESSION_HOURS * 3600 + 1:
            return False  # not a remembered session
        if row["expires"] - now > (SESSION_DAYS - 1) * 86400:
            return False  # renewed recently
        self.q("update sessions set expires = ? where token_hash = ?", (now + SESSION_DAYS * 86400, sha256(token)))
        return True

    def session(self, token):
        """(user, csrf) for a valid session token, else (None, None)."""
        if not token or len(token) > 100:
            return None, None
        row = self.q("select s.csrf, s.expires, u.* from sessions s join users u on u.id = s.user_id where s.token_hash = ?",
                     (sha256(token),), one=True)
        if not row:
            return None, None
        if row["expires"] < time.time():
            self.end_session(token)
            return None, None
        return row, row["csrf"]

    def end_session(self, token):
        self.q("delete from sessions where token_hash = ?", (sha256(token or ""),))

    def end_all_sessions(self, uid, except_token=None):
        self.q("delete from sessions where user_id = ? and token_hash != ?", (uid, sha256(except_token or "")))

    # one-time tokens (email verification, password reset)
    def create_token(self, uid, kind, hours):
        token = new_token()
        with self.lock:
            self.db.execute("delete from tokens where user_id = ? and kind = ?", (uid, kind))  # newest link only
            self.db.execute("insert into tokens values (?, ?, ?, ?)", (sha256(token), uid, kind, time.time() + hours * 3600))
            self.db.commit()
        return token

    def use_token(self, token, kind):
        """The user id the token belongs to, consuming it, or None if it's wrong, used or expired."""
        if not isinstance(token, str) or len(token) > 100:
            return None
        with self.lock:
            row = self.db.execute("select user_id, expires from tokens where token_hash = ? and kind = ?",
                                  (sha256(token), kind)).fetchone()
            if not row:
                return None
            self.db.execute("delete from tokens where token_hash = ?", (sha256(token),))
            self.db.commit()
        return row["user_id"] if row["expires"] >= time.time() else None

    # sign-ups waiting for their email to be confirmed: no account exists until then
    def create_pending(self, email, password=None, pw_hash=None):
        token = new_token()
        self.q("insert into pending values (?, ?, ?, ?)",
               (sha256(token), normalize_email(email), pw_hash or hash_password(password), time.time() + VERIFY_HOURS * 3600))
        return token

    def latest_pending(self, email):
        return self.q("select * from pending where email = ? and expires >= ? order by expires desc limit 1",
                      (normalize_email(email), time.time()), one=True)

    def pending_matching(self, email, password):
        rows = self.q("select * from pending where email = ? and expires >= ?", (normalize_email(email), time.time()))
        return next((r for r in rows if verify_password(password, r["pw_hash"])), None)

    def confirm_pending(self, token, password):
        """('ok', user_id) | ('mismatch', None) | ('bad', None) | ('exists', None).

        The password must be the one chosen at that sign-up, so a link from someone else's
        sign-up attempt with your email can never create an account with their password.
        """
        if not isinstance(token, str) or len(token) > 100 or not isinstance(password, str) or len(password) > MAX_PASSWORD:
            return "bad", None
        row = self.q("select * from pending where token_hash = ?", (sha256(token),), one=True)
        if not row or row["expires"] < time.time():
            verify_password(password or "", _DUMMY_HASH)
            return "bad", None
        if not verify_password(password, row["pw_hash"]):
            return "mismatch", None
        email = row["email"]
        with self.lock:
            self.db.execute("delete from pending where email = ?", (email,))
            self.db.commit()
        if self.user_by_email(email):
            return "exists", None
        with self.lock:
            cur = self.db.execute("insert into users (email, pw_hash, verified, created) values (?, ?, 1, ?)",
                                  (email, row["pw_hash"], time.time()))
            self.db.commit()
        return "ok", cur.lastrowid

    def purge_expired(self):
        now = time.time()
        self.q("delete from pending where expires < ?", (now,))
        self.q("delete from sessions where expires < ?", (now,))
        self.q("delete from tokens where expires < ?", (now,))

    # ListenBrainz connection
    def set_listenbrainz(self, uid, username):
        self.q("insert into listenbrainz values (?, ?, ?) on conflict(user_id) do update set username = excluded.username, "
               "linked = excluded.linked", (uid, username, time.time()))

    def get_listenbrainz(self, uid):
        return self.q("select username, linked from listenbrainz where user_id = ?", (uid,), one=True)

    def clear_listenbrainz(self, uid):
        self.q("delete from listenbrainz where user_id = ?", (uid,))

    # each user's saved data
    def get_state(self, uid):
        row = self.q("select body from user_state where user_id = ?", (uid,), one=True)
        return json.loads(row["body"]) if row else None

    def put_state(self, uid, state):
        self.q("insert into user_state values (?, ?, ?) on conflict(user_id) do update set body = excluded.body, updated = excluded.updated",
               (uid, json.dumps(state), time.time()))


# ---------- rate limiting ----------

class RateLimiter:
    """Allows `limit` events per `window` seconds for each key (an IP address or an email)."""

    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key):
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if len(self.hits) > 50_000:  # don't let a flood of keys use unbounded memory
                self.hits.clear()
            return True


# ---------- email ----------

class Mailer:
    """Sends through SMTP when configured; otherwise saves each email to data/outbox and prints its link.

    Configure with SMTP_HOST, SMTP_PORT (465 for SSL, 587 for STARTTLS), SMTP_USER, SMTP_PASSWORD, MAIL_FROM.
    """

    def __init__(self, outbox_dir, env=os.environ):
        self.outbox = outbox_dir
        self.host = env.get("SMTP_HOST", "")
        self.port = int(env.get("SMTP_PORT") or 587)
        self.user = env.get("SMTP_USER", "")
        self.password = env.get("SMTP_PASSWORD", "")
        self.sender = env.get("MAIL_FROM") or self.user
        self.sent = []  # (to, subject, text) for tests

    @property
    def configured(self):
        return bool(self.host and self.sender)

    def send(self, to, subject, text, html=None):
        """Send in the background so request timing never reveals whether an email went out."""
        self.sent.append((to, subject, text))
        threading.Thread(target=self._send, args=(to, subject, text, html), daemon=True).start()

    def _send(self, to, subject, text, html):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender or "Sleeve <no-reply@localhost>", to, subject
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
        try:
            if not self.configured:
                os.makedirs(self.outbox, exist_ok=True)
                path = os.path.join(self.outbox, f"{int(time.time() * 1000)}-{subject.split()[0].lower()}.eml")
                with open(path, "wb") as f:
                    f.write(bytes(msg))
                link = next((w for w in text.split() if w.startswith("http")), "")
                sys.stderr.write(f"\n  ✉  Email to {to}: {subject}\n     {link}\n     (saved to {path}; set SMTP_* to send real email)\n\n")
                return
            ctx = ssl.create_default_context()
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=20) as s:
                    s.login(self.user, self.password)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=20) as s:
                    s.starttls(context=ctx)
                    if self.user:
                        s.login(self.user, self.password)
                    s.send_message(msg)
        except Exception as e:  # never crash a request because email failed; log it for the owner
            sys.stderr.write(f"  !! Couldn't send email to {to}: {e.__class__.__name__}: {e}\n")


def email_html(heading, body, button, link):
    return f"""<div style="font-family:system-ui,sans-serif;max-width:480px;margin:auto;padding:24px;border:1.5px solid #111">
<p style="font-weight:800;font-size:22px;margin:0 0 16px">Sleeve</p><h1 style="font-size:20px">{heading}</h1>
<p style="font-size:16px;line-height:1.5">{body}</p>
<p><a href="{link}" style="display:inline-block;background:#111;color:#fff;padding:12px 20px;border-radius:999px;text-decoration:none;font-weight:600">{button}</a></p>
<p style="font-size:13px;color:#666">If you didn't ask for this, you can ignore this email.</p></div>"""
