# Sleeve

A music logging app. Search any artist, browse their real discography with cover art, log what
you've heard, rate and review it, and work towards completing each artist's catalogue.

## Run it

Needs Python 3.9 or newer, nothing else to install.

```sh
python3 server.py
```

Then open http://127.0.0.1:8000. Stop it with Ctrl+C.

MusicBrainz asks apps to identify themselves with a contact address. Set yours before starting:

```sh
SLEEVE_CONTACT="you@example.com" python3 server.py
```

## What works

- **Search** artists, albums and EPs, and songs (live from MusicBrainz).
- **Artist pages** with the full official discography, split into Albums, EPs, Singles and Other,
  with cover art from the Cover Art Archive.
- **Completion**: a percentage and block bar per artist. Counts albums and EPs by default, with an
  option to include singles and other releases.
- **Album pages**: real tracklists, mark the whole release or single tracks as heard, half-star
  ratings shown as a score out of 10, reviews, date listened, add to lists.
- **Favourites** (artists, releases, songs), **lists** you can copy to share, a **diary**, and a
  home page **trail** of your latest logs.
- **Profile** with Rotation (three top artists above three top songs, picked by hand for now),
  discography progress, favourites and reviews.

Your data is saved to `data/state.json`; MusicBrainz responses are cached in
`data/mb-cache.sqlite` for a week. The `data/` folder is not committed.

## Not built yet

- Accounts, following people and verified artists (the Following page explains what's planned).
- Syncing Rotation from Spotify's top artists and songs.
- Song previews.

## How it fits together

| File | What it does |
| --- | --- |
| `server.py` | Serves the app and the JSON API, saves your data. Standard library only. |
| `mb.py` | MusicBrainz client: 1 request per second, retries when busy, SQLite cache, and functions that shape responses. |
| `static/` | The app: `index.html`, `app.css`, `app.js` (plain JavaScript, no build step). |
| `tests/` | Unit tests for the response shaping: `python3 -m unittest discover -s tests` |
| `prototype/` | The original single-file design prototype. |

MusicBrainz can be slow at busy times. A first visit to an artist may take a while, and after
that it's cached and instant.
