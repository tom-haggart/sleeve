# Sleeve

A music logging app. Search any artist, browse their real discography with cover art, log what
you've heard, rate and review it, and work towards completing each artist's catalogue.

## Run it

Needs Python 3.9 or newer, nothing else to install.

```sh
python3 server.py
```

Then open http://localhost:8000 and create an account. Stop it with Ctrl+C.

Until email is set up, the confirmation link is printed in the Terminal (and saved in
`data/outbox`). Open it to confirm your email and sign in. The first account created also
gets any logs saved before accounts existed.

## Accounts and security

- Sign up with email and password, then confirm your email from a one-time link by entering the
  password you chose. No account exists until then, so nobody can claim your email first.
  Forgotten passwords are reset by email. You can change your password, sign out everywhere
  or delete your account from your profile.
- **Passwords** are hashed with PBKDF2-SHA256 (600,000 iterations, random salt per password)
  and never stored or logged. Session tokens and email links are stored only as SHA-256
  hashes. Email links work once and expire (24 hours to confirm, 1 hour to reset).
- **Sessions** are HttpOnly, SameSite cookies that page scripts can't read. Every change needs
  a per-session CSRF token and must come from Sleeve's own address as JSON.
- **Brute force and probing**: sign-in is limited to 8 tries per account and 30 per address
  every 15 minutes, emails to 4 per address per hour. Sign-up, sign-in and reset give the
  same answer whether or not an account exists, and take the same time.
- **Headers**: a strict Content-Security-Policy (no inline or third-party scripts), no
  framing, no MIME sniffing. Requests for any other host name are refused.
- Accounts live in `data/sleeve.sqlite`, readable only by your Mac user.

### Turn on real emails

1. Copy `.env.example` to `.env` (it's never committed).
2. With Gmail: turn on 2-Step Verification, then create an app password at
   https://myaccount.google.com/apppasswords.
3. In `.env`, uncomment the `SMTP_` lines and fill in your address and the app password.
   Restart the server; it prints `email: sending via smtp.gmail.com`.

Any SMTP provider works (Resend, Brevo, Mailgun); a dedicated one delivers better once
other people use it.

### Turn on Sign in with Google

1. At https://console.cloud.google.com create a project, then **APIs & Services → OAuth
   consent screen** (External, add yourself as a test user).
2. **Credentials → Create credentials → OAuth client ID → Web application**, with the
   authorised redirect URI `http://localhost:8000/auth/google/callback`.
3. Put the client ID and secret in `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`,
   keep `SLEEVE_URL=http://localhost:8000`, restart, and open http://localhost:8000.

### Rotation from ListenBrainz

Rotation shows your top 3 artists and top 3 songs from the last 7 days, using
[ListenBrainz](https://listenbrainz.org): free, open source, run by the non-profit MetaBrainz,
with no API key and no user limit. (Last.fm was the first choice, but since 1 December 2026 its
API needs a paid Pro subscription.)

Nothing to set up on the server. Each user:
1. Creates a free account at https://listenbrainz.org.
2. In ListenBrainz's settings, under **Connect services**, connects Spotify so plays are recorded.
3. In Sleeve, types their ListenBrainz username into the Rotation card on their profile.

Sleeve counts the user's listens over a rolling 7 days itself (ListenBrainz's own weekly stats
only update about once a day), and caches the result for 15 minutes; **Refresh** fetches it again.
Listening history on ListenBrainz is public, so connecting needs only a username, and Sleeve
stores nothing but that name.

### Before putting it on the internet

The server only listens on your own computer. To host it for others: serve it over HTTPS
and set `SLEEVE_URL=https://your-domain` (cookies then become Secure and HSTS is sent),
change the Google redirect URI to match, and if it sits behind a proxy, rate limits need
the visitor's real IP address passed through.

## What works

- **Search** artists, albums and EPs, and songs (live from Deezer, no account or key needed).
- **Artist pages** with a banner of the artist's photo and the full discography, split into Albums,
  EPs, Singles and Other (compilations and anniversary reissues), with cover art. Live recordings,
  remixes and duplicate editions are filtered out.
- **Completion**: a percentage and block bar per artist. Counts albums and EPs by default, with an
  option to include singles and other releases.
- **Album pages**: real tracklists, mark the whole release or single tracks as heard, half-star
  ratings shown as a score out of 10, reviews, date listened, add to lists.
- **Favourites** (artists, releases, songs), **lists** you can copy to share, a **diary**, and a
  home page **trail** of your latest logs.
- **30-second previews** from Deezer: a play button on every track, on song search results and a
  Preview button on each release. Deezer's preview links expire after about 15 minutes, so a fresh
  one is fetched when you press play; previews stop when you leave the page.
- **Profile** with Rotation (your top three artists above your top three songs of the last 7 days,
  from ListenBrainz, or picked by hand),
  discography progress, favourites and reviews.

Each account's data is saved in `data/sleeve.sqlite`; Deezer responses are cached in
`data/deezer-cache.sqlite`. To keep test data apart from your own, start a second copy with
`SLEEVE_DATA=/some/other/folder PORT=8001 python3 server.py`.

## Speed

Measured with an empty cache (Deezer answers each request in roughly 250-600 ms):

| Action | Before | Now | Cached |
| --- | --- | --- | --- |
| Open Radiohead (45 releases) | 0.83 s | 0.52 s | ~2 ms |
| Open Taylor Swift (121 releases) | 1.25 s | 0.87 s | ~2 ms |
| Open an album | 0.48 s | ~0.5 s | ~2 ms |
| Search | 0.27 s | 0.27 s | ~1 ms |

How: artist info and discography pages load in parallel, the genre loads after the page,
stale cache is served instantly and refreshed in the background, and simultaneous requests
share one fetch. In the app, pointing at a link starts loading that page, and the top search
result is fetched as results appear, so most pages are ready before you click. The server
logs every Deezer call with its time, and API responses carry a `Server-Timing` header. The `data/` folder is not committed.

## Not built yet

- Following people and verified artists (the Following page explains what's planned).
- Song previews.

## How it fits together

| File | What it does |
| --- | --- |
| `server.py` | Serves the app, the JSON API and sign-in, with the request-level security checks. Standard library only. |
| `auth.py` | Accounts: password hashing, sessions, one-time email links, rate limits, sending email. |
| `listenbrainz.py` | Reads your ListenBrainz listens and works out your top artists and songs for the last 7 days. |
| `google_oauth.py` | Sign in with Google (OpenID Connect with state, nonce and PKCE). |
| `deezer.py` | Deezer client: gentle rate limiting, SQLite cache, and functions that filter and shape responses. |
| `static/` | The app: `index.html`, `app.css`, `app.js` (plain JavaScript, no build step). |
| `tests/` | Shaping, caching, accounts, security and HTTP API tests: `python3 -m unittest discover -s tests -t .` |
| `prototype/` | The original single-file design prototype. |
