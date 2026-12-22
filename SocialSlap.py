#!/usr/bin/env python3
"""
SocialSlap Desktop v17.4 — portable / credential-free build
===========================================================

Nothing personal is compiled into this file. Every secret lives in
data/config.json, which is created on first run with blank placeholders
and is safe to keep out of git.

PATHS
-----
All paths resolve relative to the folder this script lives in, so a clone
works from any location:

    APP_DIR   = folder containing this file
    DATA_DIR  = APP_DIR / "data"          (override: SOCIALSLAP_DATA_DIR)
    OUTPUT_DIR= DATA_DIR / "output"       (override: SOCIALSLAP_OUTPUT_DIR)
    CONFIG    = DATA_DIR / "config.json"

SETUP
-----
1. python -m pip install -r requirements.txt
2. Install FFmpeg and put ffmpeg/ffprobe on PATH
   (or set FFMPEG_DIR to the folder holding them)
3. python socialslap.py
4. Fill in credentials on the Accounts tab and press Save
5. .gitignore should contain: data/  __pycache__/  *.mp4  *.log  .venv/

REQUIREMENTS.TXT
----------------
requests
Pillow
yt-dlp            (optional, better video downloads)
requests-oauthlib (optional, X media upload)
"""

import hashlib
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser
from datetime import date, datetime
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except Exception:  # pragma: no cover
    print("Tkinter is required.")
    raise

try:
    import requests
except Exception:  # pragma: no cover
    print("requests is required: python -m pip install requests")
    raise

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except Exception:  # pragma: no cover
    print("Pillow is required: python -m pip install Pillow")
    raise


# --------------------------------------------------------------------------
# Portable path setup
# --------------------------------------------------------------------------

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SOCIALSLAP_DATA_DIR") or (APP_DIR / "data")).expanduser().resolve()
OUTPUT_DIR = Path(os.environ.get("SOCIALSLAP_OUTPUT_DIR") or (DATA_DIR / "output")).expanduser().resolve()
CONFIG_PATH = DATA_DIR / "config.json"
ACCOUNTS_PATH = DATA_DIR / "saved_accounts.json"
USED_VIDEOS_PATH = DATA_DIR / "used_videos.json"
DAILY_STATE_PATH = DATA_DIR / "daily_state.json"
LOG_PATH = DATA_DIR / "socialslap.log"

FFMPEG_DIR = os.environ.get("FFMPEG_DIR", "").strip()


def _tool(name: str) -> str:
    """Locate a bundled/absolute tool first, then fall back to PATH."""
    if FFMPEG_DIR:
        cand = Path(FFMPEG_DIR) / (name + (".exe" if os.name == "nt" else ""))
        if cand.exists():
            return str(cand)
    return shutil.which(name) or name


FFMPEG = _tool("ffmpeg")
FFPROBE = _tool("ffprobe")
FFPLAY = _tool("ffplay")

APP_NAME = "SocialSlap Desktop"
APP_VERSION = "17.4"
BSKY_MAX_SECONDS = 179.0
TRANSCRIPT_MAX_CHARS = 4000

PLATFORMS = ["facebook", "bluesky", "mastodon", "linkedin", "x", "threads", "telegram"]

PLATFORM_LIMITS = {
    "facebook": 63206,
    "bluesky": 300,
    "mastodon": 500,
    "linkedin": 3000,
    "x": 280,
    "threads": 500,
    "telegram": 4096,
}

SOUND_FILES = {
    "linux": [
        "/usr/share/sounds/freedesktop/stereo/complete.oga",
        "/usr/share/sounds/freedesktop/stereo/bell.oga",
        "/usr/share/sounds/gnome/default/alerts/glass.ogg",
        "/usr/share/sounds/sound-icons/glass-water-1.wav",
    ],
    "darwin": [
        "/System/Library/Sounds/Glass.aiff",
        "/System/Library/Sounds/Blow.aiff",
        "/System/Library/Sounds/Ping.aiff",
    ],
}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def now_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def clamp(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def run(cmd, timeout=300, capture=True):
    """Run a subprocess, never raise."""
    try:
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
            timeout=timeout,
        )
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        return None
    except Exception:
        return None


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def default_config() -> dict:
    """Blank template. Every secret is empty until the user fills it in."""
    return {
        "_note": "Secrets live here. This file is created on first run. Keep it out of git.",
        "accounts": {
            "email": "",
            "password": "",
            "facebook": {"page_id": "", "page_token": ""},
            "bluesky": {"handle": "", "app_password": "", "pds": "https://bsky.social"},
            "mastodon": {"instance": "", "token": ""},
            "linkedin": {"author_urn": "", "token": ""},
            "x": {"api_key": "", "api_secret": "", "access_token": "", "access_secret": ""},
            "threads": {"user_id": "", "token": ""},
            "telegram": {"bot_token": "", "chat_id": ""},
        },
        "ai": {
            "provider": "ollama",
            "model": "",
            "base_url": "http://127.0.0.1:11434",
            "api_key": "",
            "temperature": 0.7,
            "system_prompt": (
                "You write short, punchy social captions. Ground every claim in the "
                "supplied video metadata. Never invent facts."
            ),
        },
        "behaviour": {
            "enabled_platforms": ["bluesky"],
            "use_topic": True,
            "use_heading": True,
            "burn_overlay": False,
            "play_ding": True,
            "mute_ding": False,
            "per_platform_daily_cap": 12,
            "delay_between_posts": 45,
            "download_dir": "downloads",
            "output_dir": "output",
            "platforms": {p: {} for p in PLATFORMS},
        },
        "topic": "",
        "heading": "",
    }


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, val in (over or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = val
    return out


class Config:
    def __init__(self, path: Path):
        self.path = path
        self.data = default_config()

    def load(self):
        if self.path.exists():
            try:
                self.data = deep_merge(self.data, json.loads(self.path.read_text("utf-8")))
            except Exception:
                pass
        else:
            self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), "utf-8")

    def get(self, *keys, default=""):
        node = self.data
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def set(self, value, *keys):
        node = self.data
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = value


class DailyState:
    """Per-platform daily counters, persisted and reset on date rollover."""

    def __init__(self, path: Path):
        self.path = path
        self.today = date.today().isoformat()
        self.counts = {p: 0 for p in PLATFORMS}
        self.load()

    def load(self):
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            if raw.get("date") == self.today:
                for p in PLATFORMS:
                    self.counts[p] = int(raw.get("counts", {}).get(p, 0))
        except Exception:
            pass

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"date": self.today, "counts": self.counts}, indent=2), "utf-8"
            )
        except Exception:
            pass

    def bump(self, platform: str):
        if date.today().isoformat() != self.today:
            self.today = date.today().isoformat()
            self.counts = {p: 0 for p in PLATFORMS}
        self.counts[platform] = self.counts.get(platform, 0) + 1
        self.save()

    def left(self, platform: str, cap: int) -> int:
        if date.today().isoformat() != self.today:
            return cap
        return max(0, cap - self.counts.get(platform, 0))


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------

def play_ding(ui_bell=None, mute=False):
    """Success chime with layered fallbacks. Runs off the UI thread."""
    if mute:
        return

    def worker():
        if os.name == "nt":
            try:
                import winsound
                for freq in (1180, 1480):
                    winsound.Beep(freq, 110)
                return
            except Exception:
                pass

        system = "darwin" if sys.platform == "darwin" else "linux"
        for f in SOUND_FILES.get(system, []):
            if not Path(f).exists():
                continue
            player = "afplay" if system == "darwin" else (
                shutil.which("paplay") or shutil.which("pw-play") or shutil.which("aplay")
            )
            if not player:
                continue
            if run([player, f], timeout=8) is not None:
                return

        if shutil.which("ffplay"):
            run(
                [FFPLAY, "-nodisp", "-autoexit", "-loglevel", "quiet",
                 "-f", "lavfi", "-i", "sine=frequency=1180:duration=0.18"],
                timeout=10,
            )
            return

        try:
            print("\a", end="", flush=True)
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()
    if ui_bell:
        try:
            ui_bell()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Video inspection
# --------------------------------------------------------------------------

def _ffprobe_ok(path: Path):
    res = run([FFPROBE, "-v", "quiet", "-print_format", "json",
               "-show_format", "-show_streams", str(path)], timeout=60)
    if not res or res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def _video_decodes(path: Path) -> bool:
    res = run([FFMPEG, "-v", "error", "-i", str(path), "-f", "null", "-"], timeout=180)
    return bool(res) and res.returncode == 0 and not res.stderr.strip()


def _is_uploadable(path: Path) -> bool:
    if not path.exists() or path.suffix.lower() != ".mp4":
        return False
    probe = _ffprobe_ok(path)
    if not probe:
        return False
    duration = float(probe.get("format", {}).get("duration") or 0)
    if duration <= 0 or duration > BSKY_MAX_SECONDS:
        return False
    video = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    if not video or video[0].get("codec_name") != "h264":
        return False
    if video[0].get("pix_fmt") not in ("yuv420p", "yuvj420p"):
        return False
    if video[0].get("width", 1) % 2 or video[0].get("height", 1) % 2:
        return False
    with open(path, "rb") as fh:
        head = fh.read(2_000_000)
    moov, mdat = head.find(b"moov"), head.find(b"mdat")
    if moov == -1 or (mdat != -1 and moov > mdat):
        return False
    return _video_decodes(path)


def _ensure_uploadable_mp4(src: Path, force=False) -> Path:
    """Return a probe-safe MP4, transcoding when needed. Retries once."""
    if not force and _is_uploadable(src):
        return src

    def build(target: Path) -> bool:
        res = run([
            FFMPEG, "-y", "-i", str(src),
            "-t", str(BSKY_MAX_SECONDS),
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart", str(target),
        ], timeout=900)
        return bool(res) and res.returncode == 0 and _is_uploadable(target)

    target = OUTPUT_DIR / (src.stem + "_upload.mp4")
    if build(target):
        return target
    target.unlink(missing_ok=True)
    if build(target):
        return target
    raise RuntimeError("Could not produce an uploadable MP4 for " + src.name)


def _cached_render(src: Path, opts: dict) -> Path:
    """Hash-keyed render cache, revalidated before reuse."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    key = sha1_of(src) + json.dumps(opts, sort_keys=True)
    target = OUTPUT_DIR / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".mp4")
    if target.exists() and _is_uploadable(target):
        return target
    return _ensure_uploadable_mp4(src, force=True)


# --------------------------------------------------------------------------
# Video metadata / transcript grounding
# --------------------------------------------------------------------------

def _bind_video_source(url_map: dict, path: Path, url: str):
    if path and url:
        url_map[str(Path(path).resolve())] = url


def _resolve_video_url(url_map: dict, path: Path):
    return url_map.get(str(Path(path).resolve())) if path else None


def _video_meta(url: str, video_id: str = "") -> dict:
    """Best-effort metadata: title, author, description, duration, transcript."""
    meta = {"id": video_id, "url": url, "title": "", "author": "",
            "description": "", "duration": 0, "transcript": ""}
    if not url:
        return meta
    vid = video_id or extract_video_id(url)
    meta["id"] = vid or ""

    if vid:
        try:
            res = requests.get(
                "https://www.youtube.com/oembed",
                params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                timeout=15,
            )
            if res.ok:
                j = res.json()
                meta["title"] = j.get("title", "")
                meta["author"] = j.get("author_name", "")
        except Exception:
            pass

    try:
        res = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        if res.ok:
            html = res.text
            def grab(prop):
                m = re.search(
                    r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(prop),
                    html,
                )
                return m.group(1) if m else ""
            meta["title"] = meta["title"] or grab("og:title")
            meta["description"] = grab("og:description") or grab("description")
            dur = re.search(r'"lengthSeconds":"(\d+)"', html)
            if dur:
                meta["duration"] = int(dur.group(1))
            else:
                t = re.search(r'itemprop="duration" content="PT(\d+)M?(\d+)?S?"', html)
                if t:
                    meta["duration"] = int(t.group(1)) * 60 + int(t.group(2) or 0)
    except Exception:
        pass

    meta["transcript"] = _fetch_video_transcript(vid) if vid else ""
    return meta


def _fetch_video_transcript(video_id: str) -> str:
    """Pull caption-track text for AI grounding. Empty string on failure."""
    if not video_id:
        return ""
    try:
        res = requests.get(
            "https://www.youtube.com/api/timedtext",
            params={"lang": "en", "v": video_id, "kind": "asr", "fmt": "json3"},
            timeout=20,
        )
        if res.ok and res.text.strip():
            raw = res.json()
            chunks = []
            for ev in raw.get("events", []):
                for seg in ev.get("segs", []) or []:
                    t = (seg.get("utf8") or "").strip()
                    if t and t != "\n":
                        chunks.append(t)
            text = " ".join(chunks).strip()
            if text:
                return text[:TRANSCRIPT_MAX_CHARS]
    except Exception:
        pass
    return ""


def _context_block(meta: dict) -> str:
    lines = []
    if meta.get("title"):
        lines.append("Title: " + meta["title"])
    if meta.get("author"):
        lines.append("Channel: " + meta["author"])
    if meta.get("duration"):
        lines.append(f"Duration: {meta['duration']}s")
    if meta.get("description"):
        lines.append("Description: " + meta["description"][:800])
    if meta.get("transcript"):
        lines.append("Transcript excerpt: " + meta["transcript"][:TRANSCRIPT_MAX_CHARS])
    return "\n".join(lines).strip()


def _matches_video(caption: str, meta: dict) -> bool:
    """Reject captions that share no meaningful term with the video."""
    if not caption or not meta:
        return True
    words = {w for w in re.findall(r"[a-z]{4,}", (meta.get("title", "") + " " +
                                                   meta.get("description", "")).lower())}
    if not words:
        return True
    return bool(words & set(re.findall(r"[a-z]{4,}", caption.lower())))


def extract_video_id(url: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    if "youtu.be" in parsed.netloc:
        return parsed.path.strip("/").split("/")[0]
    q = urllib.parse.parse_qs(parsed.query)
    if "v" in q:
        return q["v"][0]
    m = re.search(r"/(?:shorts|embed|v)/([\w-]{6,})", parsed.path)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------
# Download chain
# --------------------------------------------------------------------------

def download_video(url: str, dest_dir: Path, video_id: str = "") -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    vid = video_id or extract_video_id(url)
    target = dest_dir / f"{vid or int(time.time())}.mp4"

    if vid:
        for host in ("https://inv.nadeko.net", "https://yewtu.be", "https://pipedapi.kavin.rocks"):
            try:
                if "pipedapi" in host:
                    api = f"{host}/streams/{vid}"
                    j = requests.get(api, timeout=20).json()
                    cand = [s for s in j.get("videoStreams", []) if s.get("videoOnly") is False]
                    cand.sort(key=lambda s: s.get("bitrate", 0))
                    if cand:
                        stream = cand[0]["url"]
                    else:
                        continue
                else:
                    stream = f"{host}/latest_version?id={vid}&itag=18"
                with requests.get(stream, stream=True, timeout=60) as res:
                    if res.ok and "video" in res.headers.get("Content-Type", ""):
                        with open(target, "wb") as fh:
                            for chunk in res.iter_content(1 << 16):
                                fh.write(chunk)
                        if target.stat().st_size > 20000:
                            return target
            except Exception:
                continue

    if shutil.which("yt-dlp"):
        res = run([shutil.which("yt-dlp"), "-f", "mp4/best", "-o", str(target), url], timeout=900)
        if res and res.returncode == 0 and target.exists():
            return target

    raise RuntimeError("All download methods failed for " + url)


# --------------------------------------------------------------------------
# AI captioning
# --------------------------------------------------------------------------

def ask_ai(cfg: Config, prompt: str) -> str:
    provider = cfg.get("ai", "provider", default="ollama")
    model = cfg.get("ai", "model")
    system = cfg.get("ai", "system_prompt")
    temp = float(cfg.get("ai", "temperature", default=0.7) or 0.7)

    if provider == "ollama":
        base = cfg.get("ai", "base_url", default="http://127.0.0.1:11434").rstrip("/")
        res = requests.post(
            f"{base}/api/chat",
            json={"model": model, "stream": False, "options": {"temperature": temp},
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": prompt}]},
            timeout=180,
        )
        res.raise_for_status()
        return (res.json().get("message", {}) or {}).get("content", "").strip()

    key = cfg.get("ai", "api_key")
    if provider == "openai":
        res = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": temp,
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": prompt}]},
            timeout=180,
        )
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"].strip()

    if provider == "anthropic":
        res = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            json={"model": model, "max_tokens": 1024, "temperature": temp, "system": system,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=180,
        )
        res.raise_for_status()
        return "".join(b.get("text", "") for b in res.json().get("content", [])).strip()

    if provider == "gemini":
        res = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": key},
            json={"systemInstruction": {"parts": [{"text": system}]},
                  "contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": temp}},
            timeout=180,
        )
        res.raise_for_status()
        return "".join(
            p.get("text", "")
            for c in res.json().get("candidates", [])
            for p in c.get("content", {}).get("parts", [])
        ).strip()

    raise RuntimeError("Unknown AI provider: " + provider)


def build_prompt(cfg: Config, meta: dict, platform: str) -> str:
    parts = [f"Write one {platform} caption."]
    if cfg.get("behaviour", "use_topic") and cfg.get("topic"):
        parts.append("Topic: " + cfg.get("topic"))
    if cfg.get("behaviour", "use_heading") and cfg.get("heading"):
        parts.append("Required heading: " + cfg.get("heading"))
    block = _context_block(meta)
    if block:
        parts.append("Video metadata:\n" + block)
    parts.append(f"Hard limit: {PLATFORM_LIMITS.get(platform, 280)} characters.")
    return "\n\n".join(parts)


# --------------------------------------------------------------------------
# Platform posters
# --------------------------------------------------------------------------

class PosterError(RuntimeError):
    pass


def post_facebook(cfg, text, video: Path = None):
    page_id = cfg.get("accounts", "facebook", "page_id")
    token = cfg.get("accounts", "facebook", "page_token")
    if not (page_id and token):
        raise PosterError("Facebook page id / token missing")
    if video:
        url = f"https://graph.facebook.com/v20.0/{page_id}/videos"
        with open(video, "rb") as fh:
            res = requests.post(url, data={"description": text, "access_token": token},
                                files={"source": fh}, timeout=900)
    else:
        res = requests.post(f"https://graph.facebook.com/v20.0/{page_id}/feed",
                            data={"message": text, "access_token": token}, timeout=120)
    if not res.ok:
        raise PosterError("Facebook: " + res.text[:300])
    return res.json().get("id", "ok")


def bsky_session(cfg):
    pds = (cfg.get("accounts", "bluesky", "pds") or "https://bsky.social").rstrip("/")
    handle = cfg.get("accounts", "bluesky", "handle")
    pw = cfg.get("accounts", "bluesky", "app_password")
    if not (handle and pw):
        raise PosterError("Bluesky handle / app password missing")
    res = requests.post(f"{pds}/xrpc/com.atproto.server.createSession",
                        json={"identifier": handle, "password": pw}, timeout=60)
    if not res.ok:
        raise PosterError("Bluesky login: " + res.text[:300])
    return pds, res.json()


def post_bluesky(cfg, text, video: Path = None):
    pds, sess = bsky_session(cfg)
    did = sess["did"]
    headers = {"Authorization": f"Bearer {sess['accessJwt']}"}

    embed = None
    if video:
        video = _ensure_uploadable_mp4(video)

        limits = requests.get(f"{pds}/xrpc/app.bsky.video.getUploadLimits",
                              headers=headers, timeout=30)
        if limits.ok:
            j = limits.json()
            if not j.get("canUpload", True):
                raise PosterError("Bluesky upload limit reached")

        auth = requests.get(f"{pds}/xrpc/com.atproto.server.getServiceAuth",
                            params={"aud": "did:web:bsky.social", "lxm": "com.atproto.repo.uploadBlob"},
                            headers=headers, timeout=30)
        if not auth.ok:
            raise PosterError("Bluesky service auth: " + auth.text[:300])
        token = auth.json().get("token")

        with open(video, "rb") as fh:
            up = requests.post(
                f"{pds}/xrpc/app.bsky.video.uploadVideo",
                params={"did": did, "name": video.name},
                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"},
                data=fh, timeout=1800,
            )
        if not up.ok:
            raise PosterError("Bluesky video upload: " + up.text[:300])

        job = up.json()
        job_id = job.get("jobId")
        blob = job.get("blob")
        waited = 0
        while job_id and waited < 900:
            st = requests.get(f"{pds}/xrpc/app.bsky.video.getJobStatus",
                              params={"jobId": job_id}, headers=headers, timeout=60)
            if st.ok:
                info = st.json().get("jobStatus", {})
                state = info.get("state")
                if state == "JOB_STATE_COMPLETED":
                    blob = info.get("blob")
                    break
                if state == "JOB_STATE_FAILED":
                    raise PosterError("Bluesky transcode failed: " + str(info.get("message", ""))[:200])
            time.sleep(3)
            waited += 3
        if not blob:
            raise PosterError("Bluesky never returned a video blob")

        probe = _ffprobe_ok(video) or {}
        dims = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
        w = dims[0].get("width", 720) if dims else 720
        h = dims[0].get("height", 1280) if dims else 1280
        embed = {"$type": "app.bsky.embed.video", "video": blob,
                 "aspectRatio": {"width": w, "height": h}}

    record = {"$type": "app.bsky.feed.post", "text": clamp(text, 300),
              "createdAt": datetime.utcnow().isoformat(timespec="seconds") + "Z"}
    if embed:
        record["embed"] = embed

    res = requests.post(f"{pds}/xrpc/com.atproto.repo.createRecord",
                        headers=headers,
                        json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
                        timeout=120)
    if not res.ok:
        raise PosterError("Bluesky post: " + res.text[:300])
    return res.json().get("uri", "ok")


def post_mastodon(cfg, text, video: Path = None):
    inst = (cfg.get("accounts", "mastodon", "instance") or "").rstrip("/")
    token = cfg.get("accounts", "mastodon", "token")
    if not (inst and token):
        raise PosterError("Mastodon instance / token missing")
    headers = {"Authorization": f"Bearer {token}"}
    ids = []
    if video:
        with open(video, "rb") as fh:
            up = requests.post(f"{inst}/api/v2/media", headers=headers,
                               files={"file": fh}, data={"description": clamp(text, 400)}, timeout=1800)
        if not up.ok:
            raise PosterError("Mastodon upload: " + up.text[:300])
        ids.append(up.json()["id"])
    data = {"status": clamp(text, 500)}
    if ids:
        data["media_ids[]"] = ids
    res = requests.post(f"{inst}/api/v1/statuses", headers=headers, data=data, timeout=120)
    if not res.ok:
        raise PosterError("Mastodon post: " + res.text[:300])
    return res.json().get("url", "ok")


def post_linkedin(cfg, text, video: Path = None):
    token = cfg.get("accounts", "linkedin", "token")
    author = cfg.get("accounts", "linkedin", "author_urn")
    if not (token and author):
        raise PosterError("LinkedIn token / author urn missing")
    headers = {"Authorization": f"Bearer {token}", "X-Restli-Protocol-Version": "2.0.0"}
    body = {
        "author": author,
        "lifecycleState": "PUBLISHED",
        "specificContent": {"com.linkedin.ugc.ShareContent": {
            "shareCommentary": {"text": clamp(text, 3000)},
            "shareMediaCategory": "NONE",
        }},
        "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
    }
    if video:
        reg = requests.post("https://api.linkedin.com/v2/assets?action=registerUpload",
                            headers=headers,
                            json={"registerUploadRequest": {
                                "recipes": ["urn:li:digitalmediaRecipe:feedshare-video"],
                                "owner": author,
                                "serviceRelationships": [{"relationshipType": "OWNER",
                                                          "identifier": "urn:li:userGeneratedContent"}]}},
                            timeout=120)
        if not reg.ok:
            raise PosterError("LinkedIn register: " + reg.text[:300])
        val = reg.json()["value"]
        upload_url = val["uploadMechanism"][
            "com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest"]["uploadUrl"]
        with open(video, "rb") as fh:
            up = requests.put(upload_url, headers={"Authorization": f"Bearer {token}"},
                              data=fh, timeout=1800)
        if not up.ok:
            raise PosterError("LinkedIn upload: " + up.text[:300])
        sc = body["specificContent"]["com.linkedin.ugc.ShareContent"]
        sc["shareMediaCategory"] = "VIDEO"
        sc["media"] = [{"status": "READY", "media": val["asset"],
                        "title": {"text": clamp(text.split("\n")[0], 120)}}]
    res = requests.post("https://api.linkedin.com/v2/ugcPosts", headers=headers,
                        json=body, timeout=180)
    if not res.ok:
        raise PosterError("LinkedIn post: " + res.text[:300])
    return res.headers.get("x-restli-id", "ok")


def post_x(cfg, text, video: Path = None):
    try:
        from requests_oauthlib import OAuth1Session
    except Exception:
        raise PosterError("requests-oauthlib not installed for X")
    sess = OAuth1Session(
        cfg.get("accounts", "x", "api_key"),
        cfg.get("accounts", "x", "api_secret"),
        cfg.get("accounts", "x", "access_token"),
        cfg.get("accounts", "x", "access_secret"),
    )
    media_ids = []
    if video:
        with open(video, "rb") as fh:
            up = sess.post("https://upload.twitter.com/1.1/media/upload.json",
                           files={"media": fh}, timeout=1800)
        if not up.ok:
            raise PosterError("X upload: " + up.text[:300])
        media_ids.append(str(up.json()["media_id_string"]))
    payload = {"text": clamp(text, 280)}
    if media_ids:
        payload["media"] = {"media_ids": media_ids}
    res = sess.post("https://api.twitter.com/2/tweets", json=payload, timeout=120)
    if not res.ok:
        raise PosterError("X post: " + res.text[:300])
    return res.json().get("data", {}).get("id", "ok")


def post_threads(cfg, text, video: Path = None):
    uid = cfg.get("accounts", "threads", "user_id")
    token = cfg.get("accounts", "threads", "token")
    if not (uid and token):
        raise PosterError("Threads user id / token missing")
    base = f"https://graph.threads.net/v1.0/{uid}"
    if video:
        create = requests.post(f"{base}/threads", data={
            "media_type": "VIDEO", "video_url": video if str(video).startswith("http") else "",
            "text": clamp(text, 500), "access_token": token}, timeout=120)
        if not create.ok or not str(video).startswith("http"):
            return post_threads(cfg, clamp(text, 500), None)
        cid = create.json()["id"]
        for _ in range(60):
            st = requests.get(f"https://graph.threads.net/v1.0/{cid}",
                              params={"fields": "status", "access_token": token}, timeout=60)
            if st.ok and st.json().get("status") == "FINISHED":
                break
            time.sleep(5)
        res = requests.post(f"{base}/threads_publish",
                            data={"creation_id": cid, "access_token": token}, timeout=120)
    else:
        create = requests.post(f"{base}/threads", data={
            "media_type": "TEXT", "text": clamp(text, 500), "access_token": token}, timeout=120)
        if not create.ok:
            raise PosterError("Threads create: " + create.text[:300])
        res = requests.post(f"{base}/threads_publish",
                            data={"creation_id": create.json()["id"], "access_token": token},
                            timeout=120)
    if not res.ok:
        raise PosterError("Threads publish: " + res.text[:300])
    return res.json().get("id", "ok")


def post_telegram(cfg, text, video: Path = None):
    token = cfg.get("accounts", "telegram", "bot_token")
    chat = cfg.get("accounts", "telegram", "chat_id")
    if not (token and chat):
        raise PosterError("Telegram bot token / chat id missing")
    api = f"https://api.telegram.org/bot{token}"
    if video:
        with open(video, "rb") as fh:
            res = requests.post(f"{api}/sendVideo",
                                data={"chat_id": chat, "caption": clamp(text, 1024)},
                                files={"video": fh}, timeout=1800)
    else:
        res = requests.post(f"{api}/sendMessage",
                            data={"chat_id": chat, "text": clamp(text, 4096)}, timeout=120)
    if not res.ok:
        raise PosterError("Telegram: " + res.text[:300])
    return "ok"


POSTERS = {
    "facebook": post_facebook,
    "bluesky": post_bluesky,
    "mastodon": post_mastodon,
    "linkedin": post_linkedin,
    "x": post_x,
    "threads": post_threads,
    "telegram": post_telegram,
}


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------

class SocialSlapApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("1080x760")
        self.minsize(940, 640)

        self.cfg = Config(CONFIG_PATH)
        self.cfg.load()
        self.state = DailyState(DAILY_STATE_PATH)

        for d in (DATA_DIR, OUTPUT_DIR, self.download_dir, self.render_dir):
            d.mkdir(parents=True, exist_ok=True)

        seeds = (
            (ACCOUNTS_PATH, {}),
            (USED_VIDEOS_PATH, {}),
            (DAILY_STATE_PATH, {"date": self.state.today, "counts": self.state.counts}),
            (LOG_PATH, ""),
        )
        for path, payload in seeds:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    payload if isinstance(payload, str) else json.dumps(payload, indent=2),
                    "utf-8",
                )

        self.queue_files: list[Path] = []
        self.url_map: dict[str, str] = {}
        self.used_videos = self._load_json(USED_VIDEOS_PATH, {})
        self.log_queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.stop_flag = threading.Event()

        self._build_ui()
        self._load_config_into_ui()
        self._pump_log()

    # ---- paths ----

    @property
    def download_dir(self) -> Path:
        raw = self.cfg.get("behaviour", "download_dir", default="downloads")
        p = Path(raw)
        return p if p.is_absolute() else (DATA_DIR / p)

    @property
    def render_dir(self) -> Path:
        raw = self.cfg.get("behaviour", "output_dir", default="output")
        p = Path(raw)
        return p if p.is_absolute() else (DATA_DIR / p)

    # ---- json helpers ----

    @staticmethod
    def _load_json(path: Path, default):
        try:
            return json.loads(path.read_text("utf-8"))
        except Exception:
            return default

    def _save_json(self, path: Path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), "utf-8")

    # ---- logging ----

    def log(self, msg: str):
        line = f"[{now_stamp()}] {msg}"
        self.log_queue.put(line)
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    def _pump_log(self):
        try:
            while True:
                line = self.log_queue.get_nowait()
                self.txt_log.configure(state="normal")
                self.txt_log.insert("end", line + "\n")
                self.txt_log.see("end")
                self.txt_log.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(150, self._pump_log)

    def _ui_bell(self):
        try:
            self.bell()
        except Exception:
            pass

    def _post_ding(self):
        if not self.cfg.get("behaviour", "play_ding", default=True):
            return
        play_ding(self._ui_bell, mute=bool(self.cfg.get("behaviour", "mute_ding", default=False)))

    # ---- UI ----

    def _build_ui(self):
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=8, pady=8)

        self.tab_accounts = ttk.Frame(nb)
        self.tab_ai = ttk.Frame(nb)
        self.tab_video = ttk.Frame(nb)
        self.tab_queue = ttk.Frame(nb)
        self.tab_log = ttk.Frame(nb)
        nb.add(self.tab_accounts, text="Accounts")
        nb.add(self.tab_ai, text="AI")
        nb.add(self.tab_video, text="Video")
        nb.add(self.tab_queue, text="Queue")
        nb.add(self.tab_log, text="Log")

        self._build_accounts()
        self._build_ai()
        self._build_video()
        self._build_queue()
        self._build_log()

    def _entry(self, parent, label, var, row, col=0, show=None, width=42):
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w", padx=6, pady=4)
        e = ttk.Entry(parent, textvariable=var, width=width, show=show)
        e.grid(row=row, column=col + 1, sticky="we", padx=6, pady=4)
        return e

    def _build_accounts(self):
        f = self.tab_accounts
        f.columnconfigure(1, weight=1)

        self.v_email = tk.StringVar()
        self.v_password = tk.StringVar()
        self._entry(f, "Login email", self.v_email, 0)
        self._entry(f, "Login password", self.v_password, 1, show="*")

        ttk.Separator(f, orient="horizontal").grid(row=2, column=0, columnspan=3, sticky="we", pady=8)

        self.v_fb_page = tk.StringVar()
        self.v_fb_token = tk.StringVar()
        self.v_bsky_handle = tk.StringVar()
        self.v_bsky_pw = tk.StringVar()
        self.v_bsky_pds = tk.StringVar()
        self.v_mast_instance = tk.StringVar()
        self.v_mast_token = tk.StringVar()
        self.v_li_author = tk.StringVar()
        self.v_li_token = tk.StringVar()
        self.v_x_key = tk.StringVar()
        self.v_x_secret = tk.StringVar()
        self.v_x_at = tk.StringVar()
        self.v_x_as = tk.StringVar()
        self.v_th_user = tk.StringVar()
        self.v_th_token = tk.StringVar()
        self.v_tg_bot = tk.StringVar()
        self.v_tg_chat = tk.StringVar()

        row = 3
        specs = [
            ("Facebook page id", self.v_fb_page, None),
            ("Facebook page token", self.v_fb_token, "*"),
            ("Bluesky handle", self.v_bsky_handle, None),
            ("Bluesky app password", self.v_bsky_pw, "*"),
            ("Bluesky PDS", self.v_bsky_pds, None),
            ("Mastodon instance", self.v_mast_instance, None),
            ("Mastodon token", self.v_mast_token, "*"),
            ("LinkedIn author urn", self.v_li_author, None),
            ("LinkedIn token", self.v_li_token, "*"),
            ("X api key", self.v_x_key, "*"),
            ("X api secret", self.v_x_secret, "*"),
            ("X access token", self.v_x_at, "*"),
            ("X access secret", self.v_x_as, "*"),
            ("Threads user id", self.v_th_user, None),
            ("Threads token", self.v_th_token, "*"),
            ("Telegram bot token", self.v_tg_bot, "*"),
            ("Telegram chat id", self.v_tg_chat, None),
        ]
        for label, var, show in specs:
            self._entry(f, label, var, row, show=show)
            row += 1

        ttk.Button(f, text="Save credentials", command=self.save_credentials).grid(
            row=row, column=0, columnspan=2, pady=12)

    def _build_ai(self):
        f = self.tab_ai
        f.columnconfigure(1, weight=1)

        self.v_provider = tk.StringVar(value="ollama")
        self.v_model = tk.StringVar()
        self.v_base = tk.StringVar()
        self.v_ai_key = tk.StringVar()
        self.v_temp = tk.DoubleVar(value=0.7)
        self.v_topic = tk.StringVar()
        self.v_heading = tk.StringVar()

        ttk.Label(f, text="Provider").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        ttk.Combobox(f, textvariable=self.v_provider, state="readonly",
                     values=["ollama", "openai", "anthropic", "gemini"]).grid(
            row=0, column=1, sticky="we", padx=6, pady=4)
        self._entry(f, "Model", self.v_model, 1)
        self._entry(f, "Base URL (ollama)", self.v_base, 2)
        self._entry(f, "API key", self.v_ai_key, 3, show="*")

        ttk.Label(f, text="Temperature").grid(row=4, column=0, sticky="w", padx=6, pady=4)
        ttk.Scale(f, from_=0.0, to=1.5, variable=self.v_temp,
                  orient="horizontal").grid(row=4, column=1, sticky="we", padx=6, pady=4)

        self._entry(f, "Topic", self.v_topic, 5)
        self._entry(f, "Heading", self.v_heading, 6)

        self.v_use_topic = tk.BooleanVar(value=True)
        self.v_use_heading = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Use topic in prompt", variable=self.v_use_topic).grid(
            row=7, column=1, sticky="w", padx=6)
        ttk.Checkbutton(f, text="Use heading in prompt", variable=self.v_use_heading).grid(
            row=8, column=1, sticky="w", padx=6)

        ttk.Button(f, text="Save AI settings", command=self.save_ai).grid(
            row=9, column=0, columnspan=2, pady=12)

    def _build_video(self):
        f = self.tab_video
        f.columnconfigure(1, weight=1)

        self.v_source = tk.StringVar()
        self._entry(f, "Video URL", self.v_source, 0, width=56)

        ttk.Button(f, text="Add URL to queue", command=self.add_url).grid(
            row=1, column=1, sticky="w", padx=6, pady=4)
        ttk.Button(f, text="Add local files", command=self.add_files).grid(
            row=2, column=1, sticky="w", padx=6, pady=4)

        self.v_overlay = tk.BooleanVar(value=False)
        self.chk_overlay = ttk.Checkbutton(f, text="Text on video",
                                           variable=self.v_overlay)
        self.chk_overlay.grid(row=3, column=1, sticky="w", padx=6, pady=6)

        self.v_ding = tk.BooleanVar(value=True)
        self.v_mute = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Success ding", variable=self.v_ding).grid(
            row=4, column=1, sticky="w", padx=6)
        ttk.Checkbutton(f, text="Mute", variable=self.v_mute).grid(
            row=5, column=1, sticky="w", padx=6)
        ttk.Button(f, text="Test ding", command=self._post_ding).grid(
            row=6, column=1, sticky="w", padx=6, pady=6)

        ttk.Label(f, text="Platforms").grid(row=7, column=0, sticky="nw", padx=6, pady=8)
        self.platform_vars = {}
        pf = ttk.Frame(f)
        pf.grid(row=7, column=1, sticky="w", padx=6)
        for i, p in enumerate(PLATFORMS):
            var = tk.BooleanVar(value=p == "bluesky")
            self.platform_vars[p] = var
            ttk.Checkbutton(pf, text=p.title(), variable=var).grid(
                row=i // 3, column=i % 3, sticky="w", padx=8, pady=2)

        ttk.Button(f, text="Start posting", command=self.start_posting).grid(
            row=8, column=1, sticky="w", padx=6, pady=12)
        ttk.Button(f, text="Stop", command=self.stop_posting).grid(
            row=9, column=1, sticky="w", padx=6, pady=4)
        ttk.Button(f, text="Test real post", command=self._test_real_post_click).grid(
            row=10, column=1, sticky="w", padx=6, pady=4)

    def _build_queue(self):
        f = self.tab_queue
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        self.lst_queue = tk.Listbox(f, height=20)
        self.lst_queue.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        btns = ttk.Frame(f)
        btns.grid(row=1, column=0, sticky="w", padx=6, pady=6)
        ttk.Button(btns, text="Remove selected", command=self.remove_selected).pack(side="left")
        ttk.Button(btns, text="Clear queue", command=self.clear_queue).pack(side="left", padx=6)

    def _build_log(self):
        f = self.tab_log
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        self.txt_log = tk.Text(f, height=24, state="disabled", wrap="word")
        self.txt_log.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)

    # ---- config <-> UI ----

    def _load_config_into_ui(self):
        c = self.cfg
        self.v_email.set(c.get("accounts", "email"))
        self.v_password.set(c.get("accounts", "password"))
        self.v_fb_page.set(c.get("accounts", "facebook", "page_id"))
        self.v_fb_token.set(c.get("accounts", "facebook", "page_token"))
        self.v_bsky_handle.set(c.get("accounts", "bluesky", "handle"))
        self.v_bsky_pw.set(c.get("accounts", "bluesky", "app_password"))
        self.v_bsky_pds.set(c.get("accounts", "bluesky", "pds", default="https://bsky.social"))
        self.v_mast_instance.set(c.get("accounts", "mastodon", "instance"))
        self.v_mast_token.set(c.get("accounts", "mastodon", "token"))
        self.v_li_author.set(c.get("accounts", "linkedin", "author_urn"))
        self.v_li_token.set(c.get("accounts", "linkedin", "token"))
        self.v_x_key.set(c.get("accounts", "x", "api_key"))
        self.v_x_secret.set(c.get("accounts", "x", "api_secret"))
        self.v_x_at.set(c.get("accounts", "x", "access_token"))
        self.v_x_as.set(c.get("accounts", "x", "access_secret"))
        self.v_th_user.set(c.get("accounts", "threads", "user_id"))
        self.v_th_token.set(c.get("accounts", "threads", "token"))
        self.v_tg_bot.set(c.get("accounts", "telegram", "bot_token"))
        self.v_tg_chat.set(c.get("accounts", "telegram", "chat_id"))

        self.v_provider.set(c.get("ai", "provider", default="ollama"))
        self.v_model.set(c.get("ai", "model"))
        self.v_base.set(c.get("ai", "base_url"))
        self.v_ai_key.set(c.get("ai", "api_key"))
        self.v_temp.set(float(c.get("ai", "temperature", default=0.7) or 0.7))
        self.v_topic.set(c.get("topic"))
        self.v_heading.set(c.get("heading"))
        self.v_use_topic.set(bool(c.get("behaviour", "use_topic", default=True)))
        self.v_use_heading.set(bool(c.get("behaviour", "use_heading", default=True)))
        self.v_overlay.set(bool(c.get("behaviour", "burn_overlay", default=False)))
        self.v_ding.set(bool(c.get("behaviour", "play_ding", default=True)))
        self.v_mute.set(bool(c.get("behaviour", "mute_ding", default=False)))
        enabled = c.get("behaviour", "enabled_platforms", default=["bluesky"])
        for p, var in self.platform_vars.items():
            var.set(p in enabled)

    def save_credentials(self):
        c = self.cfg
        c.set(self.v_email.get().strip(), "accounts", "email")
        c.set(self.v_password.get(), "accounts", "password")
        c.set(self.v_fb_page.get().strip(), "accounts", "facebook", "page_id")
        c.set(self.v_fb_token.get().strip(), "accounts", "facebook", "page_token")
        c.set(self.v_bsky_handle.get().strip(), "accounts", "bluesky", "handle")
        c.set(self.v_bsky_pw.get().strip(), "accounts", "bluesky", "app_password")
        c.set(self.v_bsky_pds.get().strip() or "https://bsky.social", "accounts", "bluesky", "pds")
        c.set(self.v_mast_instance.get().strip(), "accounts", "mastodon", "instance")
        c.set(self.v_mast_token.get().strip(), "accounts", "mastodon", "token")
        c.set(self.v_li_author.get().strip(), "accounts", "linkedin", "author_urn")
        c.set(self.v_li_token.get().strip(), "accounts", "linkedin", "token")
        c.set(self.v_x_key.get().strip(), "accounts", "x", "api_key")
        c.set(self.v_x_secret.get().strip(), "accounts", "x", "api_secret")
        c.set(self.v_x_at.get().strip(), "accounts", "x", "access_token")
        c.set(self.v_x_as.get().strip(), "accounts", "x", "access_secret")
        c.set(self.v_th_user.get().strip(), "accounts", "threads", "user_id")
        c.set(self.v_th_token.get().strip(), "accounts", "threads", "token")
        c.set(self.v_tg_bot.get().strip(), "accounts", "telegram", "bot_token")
        c.set(self.v_tg_chat.get().strip(), "accounts", "telegram", "chat_id")
        c.save()
        self.log("Credentials saved to " + str(CONFIG_PATH))

    def save_ai(self):
        c = self.cfg
        c.set(self.v_provider.get(), "ai", "provider")
        c.set(self.v_model.get().strip(), "ai", "model")
        c.set(self.v_base.get().strip(), "ai", "base_url")
        c.set(self.v_ai_key.get().strip(), "ai", "api_key")
        c.set(float(self.v_temp.get()), "ai", "temperature")
        c.set(self.v_topic.get().strip(), "topic")
        c.set(self.v_heading.get().strip(), "heading")
        c.set(bool(self.v_use_topic.get()), "behaviour", "use_topic")
        c.set(bool(self.v_use_heading.get()), "behaviour", "use_heading")
        c.set(bool(self.v_overlay.get()), "behaviour", "burn_overlay")
        c.set(bool(self.v_ding.get()), "behaviour", "play_ding")
        c.set(bool(self.v_mute.get()), "behaviour", "mute_ding")
        c.set([p for p, v in self.platform_vars.items() if v.get()],
              "behaviour", "enabled_platforms")
        c.save()
        self.log("AI and behaviour settings saved.")

    # ---- queue ----

    def _refresh_queue(self):
        self.lst_queue.delete(0, "end")
        for p in self.queue_files:
            self.lst_queue.insert("end", p.name)

    def add_url(self):
        url = self.v_source.get().strip()
        if not url:
            return
        self.queue_files.append(Path("url:" + url))
        self._refresh_queue()
        self.log("Queued URL " + url)
        self.v_source.set("")

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Add videos",
            filetypes=[("Video", "*.mp4 *.mov *.mkv *.webm *.avi"), ("All", "*.*")],
        )
        for p in paths:
            path = Path(p).resolve()
            self.queue_files.append(path)
            self.log("Queued file " + path.name)
        self._refresh_queue()

    def remove_selected(self):
        for idx in reversed(self.lst_queue.curselection()):
            self.log("Removed " + self.queue_files[idx].name)
            del self.queue_files[idx]
        self._refresh_queue()

    def clear_queue(self):
        self.queue_files.clear()
        self._refresh_queue()

    # ---- overlay ----

    def burn_overlay(self, video: Path, text: str) -> Path:
        probe = _ffprobe_ok(video) or {}
        streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
        w = streams[0].get("width", 720) if streams else 720
        h = streams[0].get("height", 1280) if streams else 1280
        fontsize = max(20, int(w / 22))
        tmp = Path(tempfile.gettempdir()) / ("slap_" + video.stem + ".png")
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", fontsize)
        except Exception:
            font = ImageFont.load_default()
        words, lines, cur = text.split(), [], ""
        for word in words:
            trial = (cur + " " + word).strip()
            if draw.textlength(trial, font=font) > w * 0.86:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
        lines = lines[:4]
        y = h - (len(lines) * (fontsize + 8)) - int(h * 0.09)
        for line in lines:
            tw = draw.textlength(line, font=font)
            draw.text(((w - tw) / 2 + 2, y + 2), line, font=font, fill=(0, 0, 0, 200))
            draw.text(((w - tw) / 2, y), line, font=font, fill=(255, 255, 255, 255))
            y += fontsize + 8
        img.save(tmp)

        out = OUTPUT_DIR / (video.stem + "_overlay.mp4")
        res = run([
            FFMPEG, "-y", "-i", str(video), "-i", str(tmp),
            "-filter_complex", "[0:v][1:v]overlay=0:0",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "copy",
            "-movflags", "+faststart", str(out),
        ], timeout=900)
        tmp.unlink(missing_ok=True)
        if res and res.returncode == 0:
            return out
        self.log("Overlay failed, using source video.")
        return video

    # ---- posting engine ----

    def _selected_platforms(self):
        return [p for p, v in self.platform_vars.items() if v.get()]

    def start_posting(self):
        if self.worker and self.worker.is_alive():
            self.log("Already running.")
            return
        if not self.queue_files:
            messagebox.showinfo(APP_NAME, "Queue is empty.")
            return
        platforms = self._selected_platforms()
        if not platforms:
            messagebox.showinfo(APP_NAME, "Select at least one platform.")
            return
        self.save_ai()
        self.stop_flag.clear()
        self.worker = threading.Thread(target=self._run_queue, daemon=True)
        self.worker.start()

    def stop_posting(self):
        self.stop_flag.set()
        self.log("Stop requested.")

    def _test_real_post_click(self):
        platforms = self._selected_platforms()
        if not platforms:
            messagebox.showinfo(APP_NAME, "Select a platform first.")
            return
        threading.Thread(target=self._do_post_attempt, args=(None, platforms[0], True),
                         daemon=True).start()

    def _run_queue(self):
        cap = int(self.cfg.get("behaviour", "per_platform_daily_cap", default=12) or 12)
        delay = int(self.cfg.get("behaviour", "delay_between_posts", default=45) or 45)
        platforms = self._selected_platforms()

        for item in list(self.queue_files):
            if self.stop_flag.is_set():
                break
            self.log("=== Processing " + item.name)
            video = self._materialise(item)
            if not video:
                continue

            url = _resolve_video_url(self.url_map, video) or self.v_source.get().strip()
            meta = _video_meta(url) if url else {}

            if str(video.resolve()) in self.used_videos:
                self.log("Already posted, skipping.")
                continue

            for platform in platforms:
                if self.stop_flag.is_set():
                    break
                if self.state.left(platform, cap) <= 0:
                    self.log(f"{platform}: daily cap reached.")
                    continue
                self._do_post_attempt(video, platform, False, meta, url)
                time.sleep(max(2, delay // max(1, len(platforms))))

            self.used_videos[str(video.resolve())] = now_stamp()
            self._save_json(USED_VIDEOS_PATH, self.used_videos)

        self.log("=== Queue finished.")

    def _materialise(self, item: Path):
        """Turn a queue entry into a local file path."""
        if str(item).startswith("url:"):
            url = str(item)[4:]
            vid = extract_video_id(url)
            try:
                path = download_video(url, self.download_dir, vid)
                _bind_video_source(self.url_map, path, url)
                return path
            except Exception as exc:
                self.log("Download failed: " + str(exc))
                return None
        return Path(str(item))

    def _do_post_attempt(self, video, platform, test=False, meta=None, url=""):
        try:
            meta = meta if meta is not None else {}
            text = ""
            if not test:
                try:
                    prompt = build_prompt(self.cfg, meta, platform)
                    text = ask_ai(self.cfg, prompt)
                    if not _matches_video(text, meta):
                        self.log("Caption looked off-topic, retrying once.")
                        text = ask_ai(self.cfg, prompt + "\n\nStay strictly on topic.")
                except Exception as exc:
                    self.log("AI failed: " + str(exc))
                    text = (self.cfg.get("heading") or meta.get("title") or "New video").strip()
            else:
                text = "Test post from " + APP_NAME

            limit = PLATFORM_LIMITS.get(platform, 280)
            text = clamp(text, limit)

            prepared = None
            if video:
                prepared = Path(video)
                if platform == "bluesky":
                    prepared = _ensure_uploadable_mp4(prepared)
                if self.cfg.get("behaviour", "burn_overlay", default=False) and text:
                    prepared = self.burn_overlay(prepared, text)
                    prepared = _cached_render(prepared, {"overlay": True})

            poster = POSTERS.get(platform)
            if not poster:
                raise PosterError("No poster for " + platform)

            result = poster(self.cfg, text, prepared)
            self.state.bump(platform)
            self.log(f"{platform}: OK ({result})")
            self._post_ding()
            return True

        except Exception as exc:
            self.log(f"{platform}: FAILED - {exc}")
            self.log(traceback.format_exc(limit=2))
            return False


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    for d in (DATA_DIR, OUTPUT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if not shutil.which(FFMPEG) and not Path(FFMPEG).exists():
        print("Warning: ffmpeg not found on PATH. Set FFMPEG_DIR or install it.")
    app = SocialSlapApp()
    app.mainloop()


if __name__ == "__main__":
    main()
