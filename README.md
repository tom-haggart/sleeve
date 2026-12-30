# Sleeve

A music logging app. Search any artist, browse their real discography with cover art, log what
you've heard, rate and review it, and work towards completing each artist's catalogue.

## Run it

Needs Python 3.9 or newer, nothing else to install.

```sh
python3 server.py
```

Then open http://127.0.0.1:8000. Stop it with Ctrl+C.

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
- **Profile** with Rotation (three top artists above three top songs, picked by hand for now),
  discography progress, favourites and reviews.

Your data is saved to `data/state.json`; Deezer responses are cached in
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

- Accounts, following people and verified artists (the Following page explains what's planned).
- Syncing Rotation from Spotify's top artists and songs.
- Song previews.

## How it fits together

| File | What it does |
| --- | --- |
| `server.py` | Serves the app and the JSON API, saves your data. Standard library only. |
| `deezer.py` | Deezer client: gentle rate limiting, SQLite cache, and functions that filter and shape responses. |
| `static/` | The app: `index.html`, `app.css`, `app.js` (plain JavaScript, no build step). |
| `tests/` | Shaping, caching and HTTP API tests against a fake Deezer: `python3 -m unittest discover -s tests -t .` |
| `prototype/` | The original single-file design prototype. |
