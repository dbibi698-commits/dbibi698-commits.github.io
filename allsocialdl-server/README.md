---
title: AllSocialDL Server
emoji: ⬇️
colorFrom: purple
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: AllSocialDL public video info, MP4 and MP3 API (yt-dlp)
---

# AllSocialDL Server

Download-detection API for **AllSocialDL — All Social Media Unlimited
Downloader**. Finds all real quality options of a **public** social-media
video and can return MP4 (sound merged, no watermark added) or a real MP3
(ffmpeg, 192 kbps).

Public content only — no login, no cookies, no private bypass. Private,
age-restricted, members-only, DRM and most live content will fail. Platforms
sometimes block datacenter IPs (Hugging Face included); when that happens the
API returns an error and the AllSocialDL Android app's on-phone engine is the
fallback.

## API

Base URL after deploy: `https://<username>-<space-name>.hf.space`

- `GET /health` → `{"ok": true, "yt_dlp": true}`
- `GET /api/info?url=<public video url>` → title, thumbnail, duration,
  `formats[]` (every real MP4 quality, highest first, size if known),
  `is_long`
- `GET /api/download?url=<...>&format_id=<id from /api/info>` → MP4 file
- `GET /api/mp3?url=<...>` → MP3 file (192 kbps)

CORS is open (`Access-Control-Allow-Origin: *`, `OPTIONS` preflight handled),
so the AllSocialDL website can call this API directly from the browser:

```js
localStorage.setItem('allsocialdl-api', 'https://<username>-<space-name>.hf.space');
```

Accepted hosts (not an open proxy): Instagram, YouTube, Facebook, TikTok,
X/Twitter, Pinterest, Snapchat, Reddit, Threads, Dailymotion, Vimeo, Twitch,
LinkedIn, ShareChat, Moj, Josh, Likee, Telegram. Rate limit:
30 requests/minute/IP.

## Example calls

```bash
curl https://YOUR-SPACE.hf.space/health
curl "https://YOUR-SPACE.hf.space/api/info?url=https://www.instagram.com/share/Gk4mg5R0d"
curl -o video.mp4 "https://YOUR-SPACE.hf.space/api/download?url=<URL>&format_id=<ID-from-info>"
curl -o audio.mp3 "https://YOUR-SPACE.hf.space/api/mp3?url=<URL>"
```

## Deploy on Hugging Face Spaces

1. huggingface.co → New Space → SDK: **Docker** → blank template.
2. Upload these files to the Space repo root: `Dockerfile`, `server.py`,
   `requirements.txt`, `README.md` (this file — its YAML header sets
   `sdk: docker` and `app_port: 7860`).
3. Wait for the build, then open `https://<username>-<space-name>.hf.space/health`
   — it must show `{"ok": true, ...}`.
4. Put that base URL in the website (`localStorage allsocialdl-api`) and/or
   the app's Server URL field.

Free Spaces sleep when idle, so the first request after a pause can be slow.

## Run locally

```bash
pip install -r requirements.txt   # yt-dlp; ffmpeg must be installed
python3 server.py                 # http://localhost:7860/health
```

## Free hosting truth (checked 2026-12-26)

- **PythonAnywhere Beginner (free, no card):** web app stays loaded
  (always-on), monthly renew click. Outbound only to allowlisted sites:
  instagram.com / facebook.com / cdninstagram.com are allowlisted,
  **youtube.com is NOT** — so this host can serve Instagram/Facebook
  detection, not YouTube. Use `wsgi_app.py` (see PA-README in the
  PythonAnywhere zip).
- **Gregale Free ($0):** 1 app, 256 MB RAM, 30 s request timeout,
  10 GiB egress/month, parks after 1 min idle but wakes in ~0.5 s.
  Fits `/api/info` (detection + direct format URLs); long MP4/MP3 proxy
  downloads will hit the 30 s / egress limits. No ffmpeg guarantee.
- **Oracle Always Free VM:** truly always-on and big enough, but signup
  needs a Visa/Mastercard (credit, or debit that works like credit;
  RuPay/prepaid/virtual usually fail) for identity verification.
- **Render/Railway/Koyeb free:** sleep/scale-to-zero (15 min / 5-10 min /
  1 h) — rejected for this project.
- **Hugging Face Docker Space:** now paid for new Spaces.
- Even on a good host, YouTube/Instagram may bot-wall datacenter IPs
  ("sign in to confirm you're not a bot"); no login/cookies are used,
  so some videos will still fail server-side. The Android app's
  on-phone yt-dlp remains the strongest route.

`/api/info` formats now include the direct CDN `url` per quality, so the
website can download straight from the platform CDN and the server only
does detection (small egress, fits free tiers).

## Deploy on Render (free tier)

Docker runtime (ffmpeg included via Dockerfile). `render.yaml` in this repo
defines a free web service with health check `/health`; server binds
`0.0.0.0:$PORT` (Render injects `PORT`).

1. render.com → sign up / log in with GitHub.
2. New → Blueprint → select repo `dbibi698-commits/allsocialdl-server`
   (or New → Web Service → connect the repo, Runtime: Docker, Plan: Free).
3. Deploy; when live open `https://allsocialdl-server.onrender.com/health`
   (exact subdomain shown in Render dashboard) — must show `{"ok": true, ...}`.
4. Put that base URL in the website (`localStorage allsocialdl-api` /
   `ASD_API_DEFAULT`) and/or the app's Server URL field.

Free Render web services sleep after ~15 min idle; first request after a
pause can take ~1 minute to wake.
