#!/usr/bin/env python3
"""
AllSocialDL — PythonAnywhere WSGI entry point.

Reuses all logic from server.py (yt-dlp extraction, platform allowlist,
rate limiting, MP4 merge, MP3 conversion). Only the HTTP layer differs:
WSGI `application(environ, start_response)` instead of BaseHTTPRequestHandler.

Endpoints (same as server.py):
  GET /  and  GET /health            -> {"ok": true, "yt_dlp": true/false}
  GET /api/info?url=<link>           -> title/thumbnail/duration/formats JSON
  GET /api/download?url=&format_id=  -> MP4 file (audio merged)
  GET /api/mp3?url=<link>            -> MP3 file (192 kbps)
CORS: Access-Control-Allow-Origin: * on every response (+ OPTIONS 204).

PythonAnywhere setup:
  1. Upload server.py + wsgi_app.py to ~/allsocialdl/ (Files tab or unzip).
  2. Bash console:  pip3.10 install --user "yt-dlp>=2025.11.12"
     (match the Python version chosen for the web app; check `which ffmpeg`
      — /api/mp3 and audio merging need ffmpeg on PATH.)
  3. Web tab -> Add a new web app -> Manual configuration -> Python 3.10.
  4. Edit the WSGI configuration file (link on the Web tab) to:

         import sys
         sys.path.insert(0, '/home/<username>/allsocialdl')
         from wsgi_app import application

  5. Reload the web app, then open https://<username>.pythonanywhere.com/health

Note: PythonAnywhere *free* accounts can only make outbound requests to
whitelisted domains, so Instagram/YouTube extraction may be blocked there;
a paid account removes that restriction. The app itself is unchanged.
"""
import json
import os
import urllib.parse

import server as core  # server.py in the same directory

CORS_HEADERS = [
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "GET, OPTIONS"),
    ("Access-Control-Allow-Headers", "*"),
    ("Access-Control-Expose-Headers",
     "Content-Length, Content-Disposition, Content-Type"),
]

STATUS_TEXT = {
    200: "200 OK",
    204: "204 No Content",
    400: "400 Bad Request",
    404: "404 Not Found",
    429: "429 Too Many Requests",
    502: "502 Bad Gateway",
}


class _ListBody:
    """One-chunk body with close(), as WSGI servers/validators expect."""

    def __init__(self, body):
        self._body = body

    def __iter__(self):
        yield self._body

    def close(self):
        pass


def _json(start_response, code, obj):
    body = json.dumps(obj).encode()
    start_response(STATUS_TEXT[code], CORS_HEADERS + [
        ("Content-Type", "application/json"),
        ("Content-Length", str(len(body))),
    ])
    return _ListBody(body)


class _FileBody:
    """Stream a temp file in chunks; delete it (and its dir) when done."""

    def __init__(self, path, extra_cleanup=()):
        self._fh = open(path, "rb")
        self._paths = (path,) + tuple(extra_cleanup)

    def __iter__(self):
        return self

    def __next__(self):
        chunk = self._fh.read(65536)
        if not chunk:
            self.close()
            raise StopIteration
        return chunk

    def close(self):
        try:
            self._fh.close()
        finally:
            for p in self._paths:
                core.cleanup(p)


def _file(start_response, path, content_type, filename, extra_cleanup=()):
    size = os.path.getsize(path)
    start_response(STATUS_TEXT[200], CORS_HEADERS + [
        ("Content-Type", content_type),
        ("Content-Length", str(size)),
        ("Content-Disposition", f'attachment; filename="{filename}"'),
    ])
    return _FileBody(path, extra_cleanup)


def _client_ip(environ):
    forwarded = environ.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return environ.get("REMOTE_ADDR", "unknown")


def application(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "/") or "/"
    qs = urllib.parse.parse_qs(environ.get("QUERY_STRING", ""))
    url = (qs.get("url") or [""])[0]

    if method == "OPTIONS":
        start_response(STATUS_TEXT[204],
                       CORS_HEADERS + [("Content-Length", "0")])
        return _ListBody(b"")

    try:
        if path in ("/", "/health"):
            return _json(start_response, 200,
                         {"ok": True, "yt_dlp": core.yt_dlp is not None})
        if core.rate_limited(_client_ip(environ)):
            return _json(start_response, 429,
                         {"error": "too many requests, wait 1 minute"})
        if path not in ("/api/info", "/api/download", "/api/mp3"):
            return _json(start_response, 404, {"error": "not found"})
        if not core.valid_ig_url(url):
            return _json(start_response, 400,
                         {"error": "only public social-media links allowed"})

        if path == "/api/info":
            info = core.extract_info(url)
            return _json(start_response, 200, {
                "title": info.get("title"),
                "thumbnail": info.get("thumbnail"),
                "duration": info.get("duration"),
                "webpage_url": info.get("webpage_url"),
                "formats": core.format_list(info),
                "is_long": bool(info.get("duration")
                                and info["duration"] > 1800),
            })

        if path == "/api/download":
            fid = (qs.get("format_id") or ["best"])[0]
            if not core.FORMAT_ID_RE.match(fid):
                return _json(start_response, 400, {"error": "bad format_id"})
            file_path = core.download_to_temp(url, fid)
            return _file(start_response, file_path, "video/mp4",
                         "allsocialdl_video.mp4")

        # /api/mp3
        file_path = core.download_to_temp(url, "best")
        try:
            mp3_path = core.make_mp3(file_path)
        except Exception:
            core.cleanup(file_path)
            raise
        return _file(start_response, mp3_path, "audio/mpeg",
                     "allsocialdl_audio.mp3", extra_cleanup=(file_path,))

    except Exception as e:  # platform block / login wall lands here
        hint = ("The platform blocked or login-walled this request. "
                "Try a public link, or use the AllSocialDL Android app.")
        return _json(start_response, 502,
                     {"error": str(e)[:500], "hint": hint})
