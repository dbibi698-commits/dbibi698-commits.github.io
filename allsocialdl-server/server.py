#!/usr/bin/env python3
"""
AllSocialDL download server (Hugging Face Docker Space ready).
Public social-media content only. No login, no cookies, no private bypass.
Endpoints:
  GET /health
  GET /api/info?url=<instagram url>
  GET /api/download?url=<instagram url>&format_id=<id>
  GET /api/mp3?url=<instagram url>
Run:  python3 server.py   (PORT env, default 7860 for Hugging Face Spaces)
CORS: Access-Control-Allow-Origin: * on every response (+ OPTIONS preflight).
Deps: yt-dlp (pip), ffmpeg on PATH.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

IG_RE = re.compile(
    r"^https?://(www\.)?instagram\.com/(reel|reels|p|tv|share)/[A-Za-z0-9_-]+",
    re.IGNORECASE)
YT_RE = re.compile(
    r"^https?://((www\.|m\.|music\.)?youtube\.com/(watch\?[^\s]*v=|shorts/|live/)[A-Za-z0-9_-]+"
    r"|youtu\.be/[A-Za-z0-9_-]+)",
    re.IGNORECASE)
FORMAT_ID_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
# AllSocialDL platforms (public links only; not an open proxy / no SSRF to
# arbitrary hosts). Subdomains of these registrable domains are allowed.
ALLOWED_DOMAINS = (
    "instagram.com", "youtube.com", "youtu.be", "facebook.com", "fb.watch",
    "tiktok.com", "x.com", "twitter.com", "pinterest.com", "pin.it",
    "snapchat.com", "reddit.com", "threads.net", "threads.com",
    "dailymotion.com", "dai.ly", "vimeo.com", "twitch.tv",
    "linkedin.com", "sharechat.com", "mojapp.in", "joshapp.in",
    "likee.video", "telegram.org", "t.me",
)

# Simple per-IP rate limit: 30 requests / minute.
_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def rate_limited(ip):
    now = time.time()
    with _hits_lock:
        q = _hits[ip]
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= 30:
            return True
        q.append(now)
        return False


def valid_ig_url(url):
    if not url:
        return False
    url = url.strip()
    if IG_RE.match(url) or YT_RE.match(url):
        return True
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)


def resolve_share(url):
    """Follow redirects for /share/<code> links; return final URL."""
    if "/share/" not in url:
        return url
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/126.0 Mobile Safari/537.36"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.geturl()
    except Exception:
        return url


def yt_opts(base, clients=None):
    opts = dict(base)
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    return opts


def extract_info(url):
    if yt_dlp is None:
        raise RuntimeError("yt-dlp not installed on server")
    url = resolve_share(url)
    base = {"quiet": True, "no_warnings": True, "skip_download": True,
            "noplaylist": True, "socket_timeout": 30, "retries": 2,
            "extractor_retries": 2}
    # YouTube intermittently bot-walls datacenter IPs per player client;
    # public/no-login only: try client variants before giving up.
    variants = [None]
    if "youtube.com" in url or "youtu.be" in url:
        variants = [None, ["android", "web"], ["ios", "web"],
                    ["tv", "web"], ["mweb", "web"]]
    last_err = None
    for clients in variants:
        try:
            with yt_dlp.YoutubeDL(yt_opts(base, clients)) as ydl:
                info = ydl.extract_info(url, download=False)
            if info and (info.get("formats") or info.get("url")):
                return info
            last_err = RuntimeError("no formats returned")
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("extract failed")


def format_list(info):
    duration = info.get("duration") or 0
    """ALL real video variants, highest first, deduped by resolution."""
    out = []
    seen = {}
    for f in info.get("formats") or []:
        if f.get("vcodec") in (None, "none"):
            continue
        if (f.get("ext") or "").lower() != "mp4":
            continue
        w, h = f.get("width") or 0, f.get("height") or 0
        entry = {
            "format_id": str(f.get("format_id")),
            "quality": f"{w}x{h}" if w and h else "original",
            "width": w, "height": h, "ext": "mp4",
            "filesize": f.get("filesize") or f.get("filesize_approx")
                        or (int(f["tbr"] * 1000 / 8 * duration)
                            if f.get("tbr") and duration else None),
            "tbr": f.get("tbr") or 0, "fps": f.get("fps"),
            "vcodec": f.get("vcodec"), "acodec": f.get("acodec"),
            "url": f.get("url"),
            "has_audio": f.get("acodec") not in (None, "none"),
        }
        key = (w, h)
        if key not in seen or entry["tbr"] > seen[key]["tbr"]:
            seen[key] = entry
    out = sorted(seen.values(),
                 key=lambda e: (e["width"] * e["height"], e["tbr"]),
                 reverse=True)
    if not out and info.get("url"):
        out = [{"format_id": "best", "quality": "original",
                "width": info.get("width") or 0,
                "height": info.get("height") or 0, "ext": "mp4",
                "filesize": info.get("filesize"), "tbr": 0, "url": info.get("url"),
                "has_audio": True}]
    return out


def download_to_temp(url, format_id):
    """Download chosen format (merged with audio if needed) to a temp mp4."""
    url = resolve_share(url)
    tmpdir = tempfile.mkdtemp(prefix="allsocialdl_")
    out_tmpl = os.path.join(tmpdir, "video.%(ext)s")
    if format_id and format_id != "best":
        fmt = f"{format_id}+bestaudio[ext=m4a]/{format_id}/best[ext=mp4]/best"
    else:
        fmt = "best[ext=mp4]/best"
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "format": fmt, "outtmpl": out_tmpl,
            "merge_output_format": "mp4", "socket_timeout": 60, "retries": 2,
            "extractor_retries": 2,
            "extractor_args": {"youtube": {"player_client": ["android", "ios", "tv", "web", "mweb"]}}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    for name in os.listdir(tmpdir):
        path = os.path.join(tmpdir, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
    raise RuntimeError("download produced no file")


def make_mp3(mp4_path):
    mp3_path = mp4_path.rsplit(".", 1)[0] + ".mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-i", mp4_path, "-vn", "-codec:a", "libmp3lame",
         "-b:a", "192k", mp3_path],
        check=True, capture_output=True, timeout=300)
    if not os.path.isfile(mp3_path) or os.path.getsize(mp3_path) == 0:
        raise RuntimeError("mp3 conversion produced no file")
    return mp3_path


class Handler(BaseHTTPRequestHandler):
    server_version = "AllSocialDL/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Expose-Headers",
                         "Content-Length, Content-Disposition, Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type, filename):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         f'attachment; filename="{filename}"')
        self.end_headers()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        url = (qs.get("url") or [""])[0]
        try:
            if parsed.path in ("/", "/health"):
                return self.send_json(200, {"ok": True,
                                            "yt_dlp": yt_dlp is not None})
            if rate_limited(self.client_address[0]):
                return self.send_json(429, {"error": "too many requests, wait 1 minute"})
            if parsed.path not in ("/api/info", "/api/download", "/api/mp3"):
                return self.send_json(404, {"error": "not found"})
            if not valid_ig_url(url):
                return self.send_json(400, {"error": "only public social-media links allowed"})
            if parsed.path == "/api/info":
                info = extract_info(url)
                return self.send_json(200, {
                    "title": info.get("title"),
                    "thumbnail": info.get("thumbnail"),
                    "duration": info.get("duration"),
                    "webpage_url": info.get("webpage_url"),
                    "formats": format_list(info),
                    "is_long": bool(info.get("duration") and info["duration"] > 1800),
                })
            if parsed.path == "/api/download":
                fid = (qs.get("format_id") or ["best"])[0]
                if not FORMAT_ID_RE.match(fid):
                    return self.send_json(400, {"error": "bad format_id"})
                path = download_to_temp(url, fid)
                try:
                    return self.send_file(path, "video/mp4", "allsocialdl_video.mp4")
                finally:
                    cleanup(path)
            if parsed.path == "/api/mp3":
                path = download_to_temp(url, "best")
                mp3 = None
                try:
                    mp3 = make_mp3(path)
                    return self.send_file(mp3, "audio/mpeg", "allsocialdl_audio.mp3")
                finally:
                    cleanup(path)
                    if mp3:
                        cleanup(mp3)
        except Exception as e:  # Instagram block / login wall lands here
            msg = str(e)
            hint = ("The platform blocked or login-walled this request. "
                    "Try a public link, or use the AllSocialDL Android app.")
            return self.send_json(502, {"error": msg[:500], "hint": hint})


def cleanup(path):
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    print(f"AllSocialDL server on port {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
