# Spots

Paste a link. The server watches the video or reads the article, summarizes it,
and saves the places it mentions.

## Run it

You need Python 3.10 or newer and a [Gemini API key](https://aistudio.google.com/apikey).

```
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then put your key in .env
uvicorn app:app
```

Open http://localhost:8000.

## What it handles

| Link | What gets read |
|---|---|
| TikTok, Instagram, Facebook video | The downloaded video and its caption |
| TikTok that won't download, or a photo post | The caption only (the page says so) |
| YouTube (public) | Gemini opens the link itself |
| Anything else | The article text |

Places are looked up in OpenStreetMap for free. It is weak on restaurants and
small businesses. Set `GOOGLE_PLACES_API_KEY` in `.env` (with "Places API (New)"
enabled) for better matches. Google limits how long you may store its place
details, so read its terms before you use that for more than yourself.

## Use it from your phone

1. Set `APP_TOKEN` in `.env` to a long random string and restart.
2. Put the computer and phone on [Tailscale](https://tailscale.com), run
   `tailscale serve 8000`, and open the address it prints.

Don't put this on the open internet without `APP_TOKEN`: anyone could spend your
Gemini quota. `/?url=<link>` opens the page with the link filled in.

## When something breaks

- **TikTok or Instagram downloads fail:** `pip install -U "yt-dlp[default,curl-cffi]"`.
  These sites change often. Instagram frequently wants a login, which this doesn't do.
- **A Facebook or Instagram clip won't download:** install `ffmpeg`, which joins
  separate sound and picture.
- **"Gemini returned an error" about the model:** set `GEMINI_MODEL` in `.env`.

## Files

- `pipeline.py`: fetch, extract, look up. The prompt is near the top.
- `app.py`: web server and database (`spots.db`, created on first run)
- `index.html`: the page
