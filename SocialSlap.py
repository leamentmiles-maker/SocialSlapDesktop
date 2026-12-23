#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SocialSlap v18.5 — Full Auto-Poster + Growth + Text + Images + AI Topics
=======================================================================

A single-file Tkinter app that posts video, images/memes or pure AI text to
Bluesky, Mastodon, X, Threads, Facebook Pages, LinkedIn and Telegram, runs a
growth engine that likes back and thanks people by DM, and asks for donations
in a way that sounds good.

NO PERSISTENT MODE. Nothing is installed into your boot sequence, no systemd
unit, no autostart entry, no scheduled task. You start it when you want it and
close it when you don't. Settings survive between runs; the process does not.

WHERE YOUR STUFF LIVES (created on first run, override with SOCIALSLAP_HOME)
    Linux    ~/.local/share/SocialSlap        (or $XDG_DATA_HOME/SocialSlap)
    macOS    ~/Library/Application Support/SocialSlap
    Windows  %APPDATA%\\SocialSlap

REQUIREMENTS
    Python 3.9+ with Tk, and:
        pip install pillow requests requests-oauthlib
    Optional but needed for video: ffmpeg and yt-dlp on your PATH
        Linux    sudo apt install ffmpeg && pip install yt-dlp
        macOS    brew install ffmpeg && pip install yt-dlp
        Windows  winget install Gyan.FFmpeg && pip install yt-dlp

RUN
    python socialslap.py

Licence: do what you want with it. No warranty.
"""

import base64, hashlib, html, json, mimetypes, os, random, re, shutil
import subprocess, sys, textwrap, threading, time, traceback, webbrowser
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

try:
    import requests
except Exception:
    requests = None

try:
    from requests_oauthlib import OAuth1
    HAS_OAUTH1 = True
except Exception:
    OAuth1 = None
    HAS_OAUTH1 = False

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except Exception:
    Image = None
    ImageDraw = None
    ImageFont = None
    HAS_PIL = False

VERSION = "18.5"
APP_NAME = "SocialSlap"

# ===========================================================================
# CROSS-PLATFORM PATHS
# ===========================================================================
def _default_app_dir():
    override = os.environ.get("SOCIALSLAP_HOME")
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        return base / APP_NAME
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    base = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return base / APP_NAME


def _make_app_dir():
    for candidate in (_default_app_dir(), Path.home() / APP_NAME):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except Exception:
            continue
    return Path.cwd()


APP_DIR = _make_app_dir()
LIBRARY_DIR = APP_DIR / "library"
OUTPUT_DIR = APP_DIR / "rendered"
DOWNLOAD_DIR = APP_DIR / "downloads"
TMP_DIR = APP_DIR / "tmp"
CONFIG_FILE = APP_DIR / "config.json"
USED_IMAGES_FILE = APP_DIR / "used_images.json"
IMAGE_META_FILE = APP_DIR / "image_meta.json"
GROWTH_STATE_FILE = APP_DIR / "growth_state.json"
DAILY_STATE_FILE = APP_DIR / "daily_state.json"
LOG_FILE = APP_DIR / "socialslap.log"

for _d in (LIBRARY_DIR, OUTPUT_DIR, DOWNLOAD_DIR, TMP_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

# External binaries, wherever they happen to be installed.
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
YTDLP = shutil.which("yt-dlp") or "yt-dlp"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# ===========================================================================
# TUNABLES
# ===========================================================================
FB_API_VERSION = "v20.0"

IMAGE_FORMATS_OK = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
LIBRARY_FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff"}

PLATFORM_LIMITS = {
    "Bluesky":       {"chars": 300,  "bytes": 100 * 1024 * 1024},
    "Mastodon":      {"chars": 5000, "bytes": 99 * 1024 * 1024},
    "X / Twitter":   {"chars": 280,  "bytes": 512 * 1024 * 1024},
    "Threads":       {"chars": 500,  "bytes": 100 * 1024 * 1024},
    "Facebook Page": {"chars": 63206, "bytes": 100 * 1024 * 1024},
    "LinkedIn":      {"chars": 3000, "bytes": 200 * 1024 * 1024},
    "Telegram":      {"chars": 4096, "bytes": 50 * 1024 * 1024},
}

PLATFORMS = list(PLATFORM_LIMITS.keys())

THUMB_HOSTS = ("encrypted-tbn0.gstatic.com", "encrypted-tbn1.gstatic.com",
               "encrypted-tbn2.gstatic.com", "encrypted-tbn3.gstatic.com",
               "gstatic.com/images", "googleusercontent.com")

GOOGLE_JUNK_HOSTS = ("gstatic.com/og", "google.com/images/branding",
                     "google.com/logos", "schema.org", "w3.org")

IMG_URL_RE = re.compile(
    r'https?://[^\s"\'<>\\]+?\.(?:jpe?g|png|gif|webp)(?:\?[^\s"\'<>\\]*)?'
    r'|https?://encrypted-tbn\d?\.gstatic\.com/images\?[^\s"\'<>\\]+',
    re.I)

AUTO_IMAGE_BATCH = 6
MAX_IMAGE_BYTES = 12 * 1024 * 1024

BSKY_MAX_SECONDS = 179.0
TRANSCRIPT_MAX_CHARS = 1500

DONATION_STYLES = ["Warm", "Witty", "Hype", "Direct"]
DEFAULT_DONATION_STYLE = "Warm"

DONATION_TEMPLATES = {
    "Warm": [
        "If this made your day a little better, you can keep the lights on here: {url}",
        "This runs on coffee and kind people. If you'd like to be one: {url}",
        "No pressure at all, but every tip keeps this going: {url}",
    ],
    "Witty": [
        "My landlord doesn't accept 'exposure'. Tips live here: {url}",
        "This post is free. The electricity isn't: {url}",
        "Buy me a coffee and I'll pretend it was your idea: {url}",
    ],
    "Hype": [
        "THIS ONLY EXISTS BECAUSE PEOPLE LIKE YOU BACK IT: {url}",
        "Be part of the thing. Fuel the next one: {url}",
        "Big energy costs big coffee. Send some: {url}",
    ],
    "Direct": [
        "Support the work: {url}",
        "Donate here: {url}",
        "Tip jar: {url}",
    ],
}

CATEGORY_QUERIES = [
    "sunset landscape photography", "street photography city night",
    "coffee flat lay", "mountain hiking view", "vintage car photo",
    "neon signs", "ocean waves aerial", "forest fog morning",
    "desk setup workspace", "abstract gradient art", "cat portrait",
    "dog running field", "space nebula wallpaper", "minimal architecture",
    "food close up", "skateboarding trick", "concert crowd lights",
    "rainy window bokeh", "autumn leaves macro", "skyscraper looking up",
]

HEADERS_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

FONT_CANDIDATES = ["Segoe UI", "SF Pro Text", "Helvetica Neue", "Helvetica",
                   "DejaVu Sans", "Liberation Sans", "Noto Sans", "Arial",
                   "TkDefaultFont"]

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
]

# ===========================================================================
# SMALL HELPERS
# ===========================================================================
def clip_text(text, limit):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    return text if len(text) <= limit else text[:max(0, limit - 1)].rstrip() + "…"


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    tmp = str(path) + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def norm_base(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/v1"):
        return url[:-3]
    return url


def extract_youtube_id(url):
    if not url:
        return ""
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else ""


def youtube_id_from_path(path):
    if not path:
        return ""
    m = re.search(r"\[([A-Za-z0-9_-]{11})\]", os.path.basename(path))
    return m.group(1) if m else ""


def image_keywords(path):
    stem = Path(path).stem if path else ""
    stem = re.sub(r"[_\-\.]+", " ", stem)
    stem = re.sub(r"\b\d{3,}\b", " ", stem)
    return clip_text(stem, 120)


def image_title_from_keywords(keywords):
    words = [w for w in (keywords or "").split() if len(w) > 2][:7]
    if not words:
        return ""
    return " ".join(words).title()


def _pick_random_category_query():
    return random.choice(CATEGORY_QUERIES)


def humanize_seconds(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60}s"
    return f"{sec // 3600}h {(sec % 3600) // 60}m"


def open_in_file_manager(path):
    try:
        if os.name == "nt":
            os.startfile(str(path))  # noqa: F821
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        webbrowser.open(Path(path).as_uri())


def load_font(size, bold=True):
    for candidate in FONT_PATHS:
        if os.path.isfile(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


# ===========================================================================
# I18N
# ===========================================================================
LANGS = ["English", "Español", "Français", "Deutsch", "Português"]

EN = {
    "msg_busy": "A cycle is already running.",
    "msg_no_video": "No video selected.",
    "chk_text_only": "Text only (no media)",
    "chk_send_image": "Image / meme mode",
    "chk_donation": "Ask for donations in posts",
    "lbl_donation_style": "Ask style",
    "btn_post_now": "POST NOW",
    "btn_post_all": "POST TO ALL",
    "btn_start": "START AUTO",
    "btn_stop": "STOP",
}
T = {
    "English": {},
    "Español": {"msg_busy": "Ya hay un ciclo en marcha.",
                "msg_no_video": "No hay vídeo seleccionado.",
                "btn_post_now": "PUBLICAR AHORA",
                "btn_post_all": "PUBLICAR EN TODOS",
                "btn_start": "INICIAR AUTO", "btn_stop": "PARAR"},
    "Français": {"msg_busy": "Un cycle est déjà en cours.",
                 "msg_no_video": "Aucune vidéo sélectionnée.",
                 "btn_post_now": "PUBLIER",
                 "btn_post_all": "PUBLIER PARTOUT",
                 "btn_start": "DÉMARRER", "btn_stop": "ARRÊTER"},
    "Deutsch": {"msg_busy": "Ein Zyklus läuft bereits.",
                "msg_no_video": "Kein Video ausgewählt.",
                "btn_post_now": "JETZT POSTEN",
                "btn_post_all": "ÜBERALL POSTEN",
                "btn_start": "START", "btn_stop": "STOPP"},
    "Português": {"msg_busy": "Já existe um ciclo em execução.",
                  "msg_no_video": "Nenhum vídeo selecionado.",
                  "btn_post_now": "PUBLICAR AGORA",
                  "btn_post_all": "PUBLICAR EM TODOS",
                  "btn_start": "INICIAR", "btn_stop": "PARAR"},
}

# ===========================================================================
# THEME
# ===========================================================================
COLORS = {
    "bg": "#0e1116", "panel": "#161b22", "panel2": "#1c2330",
    "line": "#2b3444", "text": "#e6edf3", "muted": "#8b98a8",
    "accent": "#f0a020", "accent2": "#3fb950", "danger": "#f85149",
}


class Card(tk.Frame):
    def __init__(self, parent, title, subtitle=""):
        super().__init__(parent, bg=COLORS["panel"],
                         highlightthickness=1,
                         highlightbackground=COLORS["line"])
        head = tk.Frame(self, bg=COLORS["panel"])
        head.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(head, text=title, bg=COLORS["panel"], fg=COLORS["accent"],
                 font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
        if subtitle:
            tk.Label(head, text=subtitle, bg=COLORS["panel"], fg=COLORS["muted"],
                     font=("TkDefaultFont", 8), wraplength=520,
                     justify="left").pack(anchor="w", pady=(2, 0))
        self.body = tk.Frame(self, bg=COLORS["panel"])
        self.body.pack(fill="both", expand=True, padx=12, pady=10)


class ScrollPane(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=COLORS["bg"])
        self.canvas = tk.Canvas(self, bg=COLORS["bg"], highlightthickness=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=COLORS["bg"])
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.canvas.bind_all(seq, self._wheel, add="+")

    def _on_inner(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self.win, width=event.width)

    def _wheel(self, event):
        try:
            if getattr(event, "num", None) == 4:
                self.canvas.yview_scroll(-2, "units")
            elif getattr(event, "num", None) == 5:
                self.canvas.yview_scroll(2, "units")
            elif getattr(event, "delta", 0):
                self.canvas.yview_scroll(-2 if event.delta > 0 else 2, "units")
        except Exception:
            pass


# ===========================================================================
# MAIN APP
# ===========================================================================
class SocialSlapApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"SocialSlap v{VERSION} — Auto + Growth + Text + Images + AI Topics")
        self.geometry("1460x940")
        self.minsize(1120, 720)
        self.configure(bg=COLORS["bg"])

        self.cfg_vars = {}
        self.used_images = set(load_json(USED_IMAGES_FILE, []))
        self.image_meta = load_json(IMAGE_META_FILE, {})
        self.growth_state = load_json(GROWTH_STATE_FILE, {"seen": [], "thanked": []})
        self.daily_state = load_json(DAILY_STATE_FILE, {"date": "", "count": 0})

        self.images = []
        self.video_meta = {}
        self.current_video_id = ""
        self.session_stats = {"posts": 0, "errors": 0, "images_skipped": 0,
                              "likes": 0, "thanks": 0}
        self.started_at = time.time()
        self.next_run = 0.0

        self._image_lock = threading.Lock()
        self._cycle_busy = threading.Event()
        self._media_busy = threading.Event()
        self._imgsearch_busy = threading.Event()
        self._growth_busy = threading.Event()
        self._auto_on = False

        self.font_family = self._best_font()
        self._build_style()
        self._build_vars()
        self._build_ui()
        self._load_cfg_into_vars()
        self.scan_images()
        self._refresh_image_list()
        self._tick_clock()
        self.after(400, self._dependency_check)

    def _best_font(self):
        try:
            available = set(tkfont.families(self))
        except Exception:
            available = set()
        for name in FONT_CANDIDATES:
            if name in available:
                return name
        return "TkDefaultFont"

    def _dependency_check(self):
        missing = []
        if requests is None:
            missing.append("requests")
        if not HAS_PIL:
            missing.append("pillow")
        if shutil.which("ffmpeg") is None:
            missing.append("ffmpeg (video only)")
        if missing:
            self._log("⚠️ Missing: " + ", ".join(missing))
            messagebox.showwarning(
                "Missing dependencies",
                "Some features need these:\n\n  " + "\n  ".join(missing) +
                "\n\nInstall the Python ones with:\n\n"
                "  pip install pillow requests requests-oauthlib\n\n"
                "Images and text still work without them.")

    # -----------------------------------------------------------------------
    # STYLE + VARS
    # -----------------------------------------------------------------------
    def _build_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure("TButton", background=COLORS["panel2"], foreground=COLORS["text"],
                     borderwidth=0, focusthickness=0, padding=6)
        st.map("TButton", background=[("active", COLORS["line"])])
        st.configure("TCheckbutton", background=COLORS["panel"], foreground=COLORS["text"])
        st.map("TCheckbutton", background=[("active", COLORS["panel"])])
        st.configure("TCombobox", fieldbackground=COLORS["panel2"],
                     background=COLORS["panel2"], foreground=COLORS["text"])
        st.configure("TEntry", fieldbackground=COLORS["panel2"],
                     foreground=COLORS["text"], insertcolor=COLORS["text"])
        st.configure("Vertical.TScrollbar", background=COLORS["panel2"],
                     troughcolor=COLORS["bg"], borderwidth=0)

    def _v(self, name, var):
        self.cfg_vars[name] = var
        try:
            var.trace_add("write", lambda *_: self._snapshot_cfg())
        except Exception:
            pass
        return var

    def _build_vars(self):
        d = lambda name, val: self._v(name, tk.StringVar(value=val))
        b = lambda name, val: self._v(name, tk.BooleanVar(value=val))
        i = lambda name, val: self._v(name, tk.IntVar(value=val))

        self.topic = d("topic", "")
        self.image_query = d("image_query", "")
        b("use_topic", True)
        b("use_heading", True)
        b("match_video_text", True)
        b("text_only", False)
        b("send_image", False)
        b("image_topic_in_caption", True)
        b("image_topic_hashtags", True)
        b("include_video_url", False)
        b("include_news_url", False)
        self.news_article_url = d("news_article_url", "")
        i("hashtag_count", 5)
        self.active_platform = d("active_platform", "Bluesky")
        self.image_choice = d("image_choice", "")
        self.video_url = d("video_url", "")
        self.video_path = d("video_path", "")
        self.video_heading = d("video_heading", "")
        self.video_meta_title = d("video_meta_title", "")

        self.ai_provider = d("ai_provider", "Ollama (native)")
        self.ai_base_url = d("ai_base_url", "http://127.0.0.1:11434")
        self.ai_api_key = d("ai_api_key", "")
        self.ai_model = d("ai_model", "llama3.1")
        self.lang = d("lang", "English")
        b("ai_vision", True)

        b("donation_in_post", False)
        self.donation_url = d("donation_url", "")
        self.donation_style = d("donation_style", DEFAULT_DONATION_STYLE)

        b("growth_enabled", False)
        b("growth_like_back", True)
        b("growth_thankyou", True)
        i("growth_interval", 15)

        i("interval_minutes", 90)
        i("max_per_day", 12)
        b("daily_window", False)
        self.window_start = d("window_start", "08:00")
        self.window_end = d("window_end", "23:00")

        self.bluesky_handle = d("bluesky_handle", "")
        self.bluesky_app_password = d("bluesky_app_password", "")
        self.mastodon_instance = d("mastodon_instance", "")
        self.mastodon_token = d("mastodon_token", "")
        self.fb_page_id = d("fb_page_id", "")
        self.fb_page_token = d("fb_page_token", "")
        self.x_api_key = d("x_api_key", "")
        self.x_api_secret = d("x_api_secret", "")
        self.x_token = d("x_token", "")
        self.x_token_secret = d("x_token_secret", "")
        self.threads_user_id = d("threads_user_id", "")
        self.threads_token = d("threads_token", "")
        self.linkedin_token = d("linkedin_token", "")
        self.linkedin_urn = d("linkedin_urn", "")
        self.telegram_token = d("telegram_token", "")
        self.telegram_chat_id = d("telegram_chat_id", "")

    # -----------------------------------------------------------------------
    # CONFIG
    # -----------------------------------------------------------------------
    def _snapshot_cfg(self):
        cfg = {k: v.get() for k, v in self.cfg_vars.items()}
        save_json(CONFIG_FILE, cfg)
        return cfg

    def _load_cfg_into_vars(self):
        cfg = load_json(CONFIG_FILE, {})
        for key, var in self.cfg_vars.items():
            if key in cfg:
                try:
                    var.set(cfg[key])
                except Exception:
                    pass

    def _get_cfg(self):
        return {k: v.get() for k, v in self.cfg_vars.items()}

    def _t(self, key):
        lang = self.lang.get() if hasattr(self, "lang") else "English"
        return T.get(lang, {}).get(key) or EN.get(key) or key

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------
    def _build_ui(self):
        top = tk.Frame(self, bg=COLORS["panel"])
        top.pack(fill="x")
        tk.Label(top, text=f"👑 SocialSlap v{VERSION}", bg=COLORS["panel"],
                 fg=COLORS["accent"], font=(self.font_family, 15, "bold")
                 ).pack(side="left", padx=14, pady=8)
        self.activity = tk.Label(top, text="Idle", bg=COLORS["panel"],
                                 fg=COLORS["muted"], font=(self.font_family, 9))
        self.activity.pack(side="left", padx=10)
        self.clock_lbl = tk.Label(top, text="", bg=COLORS["panel"],
                                  fg=COLORS["muted"], font=(self.font_family, 9))
        self.clock_lbl.pack(side="right", padx=14)
        self.stats_lbl = tk.Label(top, text="", bg=COLORS["panel"],
                                  fg=COLORS["accent2"], font=(self.font_family, 9))
        self.stats_lbl.pack(side="right", padx=10)

        body = tk.Frame(self, bg=COLORS["bg"])
        body.pack(fill="both", expand=True)

        side = tk.Frame(body, bg=COLORS["panel"], width=190)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        self.panes = {}
        self.pane_host = tk.Frame(body, bg=COLORS["bg"])
        self.pane_host.pack(side="right", fill="both", expand=True)

        for key, label in [("run", "🚀 Run"), ("content", "✍️ Content"),
                           ("images", "🖼️ Images"), ("platforms", "🌐 Platforms"),
                           ("growth", "📈 Growth"), ("donate", "💛 Donations"),
                           ("ai", "🧠 AI"), ("sched", "⏱️ Scheduler"),
                           ("log", "📜 Log")]:
            tk.Button(side, text=label, bg=COLORS["panel"], fg=COLORS["text"],
                      activebackground=COLORS["panel2"], relief="flat", bd=0,
                      anchor="w", padx=14, pady=9, font=(self.font_family, 9),
                      command=lambda k=key: self._show_pane(k)
                      ).pack(fill="x")
        tk.Label(side, text=f"v{VERSION}", bg=COLORS["panel"],
                 fg=COLORS["line"], font=(self.font_family, 8)
                 ).pack(side="bottom", pady=8)

        self._build_run_pane()
        self._build_content_pane()
        self._build_images_pane()
        self._build_platforms_pane()
        self._build_growth_pane()
        self._build_donate_pane()
        self._build_ai_pane()
        self._build_sched_pane()
        self._build_log_pane()
        self._show_pane("run")

    def _show_pane(self, key):
        for frame in self.panes.values():
            frame.pack_forget()
        frame = self.panes.get(key)
        if frame:
            frame.pack(fill="both", expand=True)

    def _pane(self, key):
        sp = ScrollPane(self.pane_host)
        self.panes[key] = sp
        return sp.inner

    def _row(self, parent, label, var, width=52, show=None):
        row = tk.Frame(parent, bg=COLORS["panel"])
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, bg=COLORS["panel"], fg=COLORS["muted"],
                 font=(self.font_family, 8), width=24, anchor="w").pack(side="left")
        ent = tk.Entry(row, textvariable=var, width=width, bg=COLORS["panel2"],
                       fg=COLORS["text"], insertbackground=COLORS["text"],
                       relief="flat", show=show or "")
        ent.pack(side="left", padx=4)
        return ent

    def _build_run_pane(self):
        host = self._pane("run")
        card = Card(host, "Control room",
                    "Post once, post everywhere, or let the scheduler drive. "
                    "Nothing starts by itself.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body

        self.auto_btn = tk.Button(b, text=self._t("btn_start"), bg=COLORS["accent2"],
                                  fg="#08110a", relief="flat", bd=0, pady=9,
                                  font=(self.font_family, 10, "bold"),
                                  command=self._toggle_auto)
        self.auto_btn.pack(fill="x", pady=3)
        tk.Button(b, text=self._t("btn_post_now"), bg=COLORS["accent"], fg="#1a1205",
                  relief="flat", bd=0, pady=9, font=(self.font_family, 10, "bold"),
                  command=self._post_now).pack(fill="x", pady=3)
        tk.Button(b, text=self._t("btn_post_all"), bg=COLORS["panel2"], fg=COLORS["text"],
                  relief="flat", bd=0, pady=9, font=(self.font_family, 10, "bold"),
                  command=self._post_all).pack(fill="x", pady=3)

        modes = tk.Frame(b, bg=COLORS["panel"])
        modes.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(modes, text=self._t("chk_text_only"),
                        variable=self.cfg_vars["text_only"],
                        command=self._mode_changed).pack(anchor="w")
        ttk.Checkbutton(modes, text=self._t("chk_send_image"),
                        variable=self.cfg_vars["send_image"],
                        command=self._mode_changed).pack(anchor="w")

        tk.Label(b, text="Active platform", bg=COLORS["panel"], fg=COLORS["muted"],
                 font=(self.font_family, 8)).pack(anchor="w", pady=(10, 2))
        ttk.Combobox(b, textvariable=self.active_platform, values=PLATFORMS,
                     state="readonly").pack(fill="x")

        self.next_lbl = tk.Label(host, text="", bg=COLORS["bg"], fg=COLORS["muted"],
                                 font=(self.font_family, 9))
        self.next_lbl.pack(pady=10)

        help_card = Card(host, "Install & folders",
                         "Needs Python 3.9+, Pillow, requests and — for video — "
                         "ffmpeg plus yt-dlp on your PATH.")
        help_card.pack(fill="x", padx=14, pady=8)
        hb = help_card.body
        tk.Label(hb, text=f"Data folder: {APP_DIR}", bg=COLORS["panel"],
                 fg=COLORS["muted"], font=(self.font_family, 8),
                 wraplength=560, justify="left").pack(anchor="w")
        tk.Button(hb, text="📂 Open data folder", bg=COLORS["panel2"],
                  fg=COLORS["text"], relief="flat",
                  command=lambda: open_in_file_manager(APP_DIR)
                  ).pack(anchor="w", pady=6)
        tk.Label(hb, text="pip install pillow requests requests-oauthlib",
                 bg=COLORS["panel"], fg=COLORS["accent2"],
                 font=("Courier", 8)).pack(anchor="w")

    def _mode_changed(self):
        if self.cfg_vars["text_only"].get() and self.cfg_vars["send_image"].get():
            self.cfg_vars["send_image"].set(False)
        self._snapshot_cfg()

    def _build_content_pane(self):
        host = self._pane("content")
        card = Card(host, "Topic & copy",
                    "Topic steers the AI for videos and text. Images get their "
                    "own AI topic automatically.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        tk.Label(b, text="Topic", bg=COLORS["panel"], fg=COLORS["muted"],
                 font=(self.font_family, 8)).pack(anchor="w")
        tk.Entry(b, textvariable=self.topic, bg=COLORS["panel2"], fg=COLORS["text"],
                 insertbackground=COLORS["text"], relief="flat"
                 ).pack(fill="x", pady=3)
        ttk.Checkbutton(b, text="Use the topic", variable=self.cfg_vars["use_topic"]
                        ).pack(anchor="w")
        ttk.Checkbutton(b, text="Add a heading line",
                        variable=self.cfg_vars["use_heading"]).pack(anchor="w")
        ttk.Checkbutton(b, text="Match copy to the video",
                        variable=self.cfg_vars["match_video_text"]).pack(anchor="w")

        img = Card(host, "Image text",
                   "The AI writes a topic, title and caption per picture. These "
                   "travel with the image.")
        img.pack(fill="x", padx=14, pady=8)
        ttk.Checkbutton(img.body, text="Use the image topic as the caption lead-in",
                        variable=self.cfg_vars["image_topic_in_caption"]
                        ).pack(anchor="w")
        ttk.Checkbutton(img.body, text="Seed hashtags from the image topic",
                        variable=self.cfg_vars["image_topic_hashtags"]
                        ).pack(anchor="w")

        links = Card(host, "Links & hashtags")
        links.pack(fill="x", padx=14, pady=8)
        ttk.Checkbutton(links.body, text="Append the video URL",
                        variable=self.cfg_vars["include_video_url"]).pack(anchor="w")
        ttk.Checkbutton(links.body, text="Append a news URL",
                        variable=self.cfg_vars["include_news_url"]).pack(anchor="w")
        self._row(links.body, "News URL", self.news_article_url)
        self._row(links.body, "Hashtags per post", self.cfg_vars["hashtag_count"], 8)

        vid = Card(host, "Video source")
        vid.pack(fill="x", padx=14, pady=8)
        self._row(vid.body, "YouTube URL", self.video_url)
        vrow = tk.Frame(vid.body, bg=COLORS["panel"])
        vrow.pack(anchor="w", pady=4)
        tk.Button(vrow, text="Pick a local file", bg=COLORS["panel2"],
                  fg=COLORS["text"], relief="flat",
                  command=self._pick_video).pack(side="left")
        tk.Button(vrow, text="⬇️ Download the URL", bg=COLORS["panel2"],
                  fg=COLORS["text"], relief="flat",
                  command=self._download_video).pack(side="left", padx=6)
        self._row(vid.body, "Heading override", self.video_heading)

    def _build_images_pane(self):
        host = self._pane("images")
        card = Card(host, "Image search",
                    "Google Images is the source; Reddit, DuckDuckGo and "
                    "Wikimedia are backstops.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        self._row(b, "Search for", self.image_query)
        row = tk.Frame(b, bg=COLORS["panel"])
        row.pack(fill="x", pady=6)
        tk.Button(row, text="🔍 Fetch a batch", bg=COLORS["accent"], fg="#1a1205",
                  relief="flat", command=self._fetch_images_clicked).pack(side="left")
        tk.Button(row, text="➕ Add files", bg=COLORS["panel2"], fg=COLORS["text"],
                  relief="flat", command=self._add_images).pack(side="left", padx=6)
        tk.Button(row, text="🗑 Clear used list", bg=COLORS["panel2"],
                  fg=COLORS["text"], relief="flat",
                  command=self._clear_used).pack(side="left")

        lib = Card(host, "Library", "Never the same picture twice.")
        lib.pack(fill="both", expand=True, padx=14, pady=8)
        self.image_list = tk.Listbox(lib.body, bg=COLORS["panel2"], fg=COLORS["text"],
                                     relief="flat", height=14,
                                     selectbackground=COLORS["accent"],
                                     selectforeground="#1a1205")
        self.image_list.pack(fill="both", expand=True)
        self.image_list.bind("<<ListboxSelect>>", self._image_selected)
        self.img_count_lbl = tk.Label(lib.body, text="", bg=COLORS["panel"],
                                      fg=COLORS["muted"], font=(self.font_family, 8))
        self.img_count_lbl.pack(anchor="w", pady=4)

    def _build_platforms_pane(self):
        host = self._pane("platforms")
        for name, fields in [
            ("Bluesky", [("Handle", "bluesky_handle"), ("App password", "bluesky_app_password")]),
            ("Mastodon", [("Instance URL", "mastodon_instance"), ("Access token", "mastodon_token")]),
            ("Facebook Page", [("Page ID", "fb_page_id"), ("Page token", "fb_page_token")]),
            ("X / Twitter", [("API key", "x_api_key"), ("API secret", "x_api_secret"),
                             ("Access token", "x_token"), ("Access secret", "x_token_secret")]),
            ("Threads", [("User ID", "threads_user_id"), ("Access token", "threads_token")]),
            ("LinkedIn", [("Access token", "linkedin_token"), ("Author URN", "linkedin_urn")]),
            ("Telegram", [("Bot token", "telegram_token"), ("Chat ID", "telegram_chat_id")]),
        ]:
            card = Card(host, name)
            card.pack(fill="x", padx=14, pady=6)
            for label, key in fields:
                self._row(card.body, label, self.cfg_vars[key])

    def _build_growth_pane(self):
        host = self._pane("growth")
        card = Card(host, "Growth engine",
                    "Likes back everyone who likes you, then thanks them by DM "
                    "with your donation link. Bluesky and Mastodon.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        ttk.Checkbutton(b, text="Growth engine on",
                        variable=self.cfg_vars["growth_enabled"]).pack(anchor="w")
        ttk.Checkbutton(b, text="Like back",
                        variable=self.cfg_vars["growth_like_back"]).pack(anchor="w")
        ttk.Checkbutton(b, text="Send an AI thank-you DM",
                        variable=self.cfg_vars["growth_thankyou"]).pack(anchor="w")
        self._row(b, "Minutes between passes", self.cfg_vars["growth_interval"], 8)
        tk.Button(b, text="Run a growth pass now", bg=COLORS["panel2"],
                  fg=COLORS["text"], relief="flat",
                  command=lambda: threading.Thread(
                      target=self._growth_cycle, daemon=True).start()
                  ).pack(anchor="w", pady=6)
        self.growth_lbl = tk.Label(b, text="", bg=COLORS["panel"], fg=COLORS["muted"],
                                   font=(self.font_family, 8))
        self.growth_lbl.pack(anchor="w")

    def _build_donate_pane(self):
        host = self._pane("donate")
        card = Card(host, "Donation ask",
                    "One short line at the end of a post, written to sound good.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        ttk.Checkbutton(b, text=self._t("chk_donation"),
                        variable=self.cfg_vars["donation_in_post"]).pack(anchor="w")
        self._row(b, "Donation URL", self.donation_url)
        row = tk.Frame(b, bg=COLORS["panel"])
        row.pack(fill="x", pady=4)
        tk.Label(row, text=self._t("lbl_donation_style"), bg=COLORS["panel"],
                 fg=COLORS["muted"], font=(self.font_family, 8)).pack(side="left")
        ttk.Combobox(row, textvariable=self.donation_style, values=DONATION_STYLES,
                     state="readonly", width=10).pack(side="left", padx=6)
        tk.Button(b, text="Preview a line", bg=COLORS["panel2"], fg=COLORS["text"],
                  relief="flat", command=self._preview_donation).pack(anchor="w", pady=6)

    def _build_ai_pane(self):
        host = self._pane("ai")
        card = Card(host, "AI provider",
                    "Ollama natively, or any OpenAI-compatible endpoint.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        row = tk.Frame(b, bg=COLORS["panel"])
        row.pack(fill="x", pady=3)
        ttk.Combobox(row, textvariable=self.ai_provider, state="readonly", width=26,
                     values=["Ollama (native)", "OpenAI compatible"]
                     ).pack(side="left")
        self._row(b, "Base URL", self.ai_base_url)
        self._row(b, "API key", self.ai_api_key, show="•")
        self._row(b, "Model", self.ai_model)
        tk.Button(b, text="🔍 List models", bg=COLORS["panel2"], fg=COLORS["text"],
                  relief="flat", command=self._list_models).pack(anchor="w", pady=4)
        ttk.Checkbutton(b, text="Read the picture with vision (if supported)",
                        variable=self.cfg_vars["ai_vision"]).pack(anchor="w")
        self._row(b, "Output language", self.lang, 20)

    def _build_sched_pane(self):
        host = self._pane("sched")
        card = Card(host, "Scheduler",
                    "Only runs while the app is open. Nothing is installed to "
                    "your boot sequence.")
        card.pack(fill="x", padx=14, pady=14)
        b = card.body
        self._row(b, "Minutes between cycles", self.cfg_vars["interval_minutes"], 8)
        self._row(b, "Max posts per day", self.cfg_vars["max_per_day"], 8)
        ttk.Checkbutton(b, text="Only inside a daily window",
                        variable=self.cfg_vars["daily_window"]).pack(anchor="w")
        self._row(b, "Window start (HH:MM)", self.window_start, 8)
        self._row(b, "Window end (HH:MM)", self.window_end, 8)

    def _build_log_pane(self):
        host = self._pane("log")
        card = Card(host, "Log")
        card.pack(fill="both", expand=True, padx=14, pady=14)
        self.log_box = tk.Text(card.body, bg="#0b0f14", fg=COLORS["text"],
                               relief="flat", wrap="word", height=30,
                               insertbackground=COLORS["text"])
        self.log_box.pack(fill="both", expand=True)
        self.log_box.configure(state="disabled")

    # -----------------------------------------------------------------------
    # LOGGING / UI STATE
    # -----------------------------------------------------------------------
    def _log(self, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

        def apply():
            try:
                self.log_box.configure(state="normal")
                self.log_box.insert("end", line + "\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _set_activity(self, text):
        try:
            self.after(0, lambda: self.activity.configure(text=text))
        except Exception:
            pass

    def _update_stats_ui(self):
        s = self.session_stats
        txt = (f"posts {s['posts']} · err {s['errors']} · "
               f"likes {s['likes']} · thanks {s['thanks']}")
        try:
            self.after(0, lambda: self.stats_lbl.configure(text=txt))
        except Exception:
            pass

    def _note_duplicate_skip(self, name):
        self.session_stats["images_skipped"] += 1
        self._log(f"♻️ Already posted: {name}")

    def _tick_clock(self):
        try:
            now = datetime.now().strftime("%H:%M:%S")
            self.clock_lbl.configure(text=now)
            if self._auto_on and self.next_run:
                left = humanize_seconds(self.next_run - time.time())
                self.next_lbl.configure(text=f"Next cycle in {left}")
            else:
                self.next_lbl.configure(text="")
        except Exception:
            pass
        self.after(1000, self._tick_clock)

    # -----------------------------------------------------------------------
    # AI CALLS
    # -----------------------------------------------------------------------
    def _call_ai_raw(self, prompt, cfg, max_tokens=400):
        if not requests:
            return ""
        prov = cfg.get("ai_provider", "Ollama (native)")
        base = norm_base(cfg.get("ai_base_url", ""))
        key = cfg.get("ai_api_key", "")
        model = cfg.get("ai_model", "")

        if prov.startswith("Ollama"):
            try:
                r = requests.post(
                    f"{base}/api/chat",
                    json={"model": model,
                          "messages": [{"role": "user", "content": prompt}],
                          "stream": False,
                          "options": {"num_predict": max_tokens}},
                    timeout=(4, 90))
                r.raise_for_status()
                msg = (r.json().get("message") or {}).get("content")
                if msg:
                    return msg.strip()
            except Exception as exc:
                self._log(f"🧠 Ollama chat error: {exc}")
            try:
                r = requests.post(
                    f"{base}/api/generate",
                    json={"model": model, "prompt": prompt, "stream": False,
                          "options": {"num_predict": max_tokens}},
                    timeout=(4, 90))
                r.raise_for_status()
                return (r.json().get("response") or "").strip()
            except Exception as exc:
                self._log(f"🧠 Ollama generate error: {exc}")
            return ""

        hdr = {"Content-Type": "application/json"}
        if key:
            hdr["Authorization"] = f"Bearer {key}"
        try:
            r = requests.post(
                f"{base}/chat/completions",
                headers=hdr,
                json={"model": model, "max_tokens": max_tokens,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=(4, 90))
            r.raise_for_status()
            return (r.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            self._log(f"🧠 API chat error: {exc}")
            return ""

    def _call_ai_vision(self, path, prompt, cfg, max_tokens=220):
        if not requests or not cfg.get("ai_vision", True):
            return ""
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except Exception:
            return ""
        b64 = base64.b64encode(raw).decode("ascii")
        mime = mimetypes.guess_type(path)[0] or "image/jpeg"
        prov = cfg.get("ai_provider", "Ollama (native)")
        base = norm_base(cfg.get("ai_base_url", ""))
        model = cfg.get("ai_model", "")

        if prov.startswith("Ollama"):
            try:
                r = requests.post(
                    f"{base}/api/generate",
                    json={"model": model, "prompt": prompt, "images": [b64],
                          "stream": False, "options": {"num_predict": max_tokens}},
                    timeout=(6, 120))
                r.raise_for_status()
                return (r.json().get("response") or "").strip()
            except Exception as exc:
                self._log(f"👁 Vision error: {exc}")
            return ""

        key = cfg.get("ai_api_key", "")
        hdr = {"Content-Type": "application/json"}
        if key:
            hdr["Authorization"] = f"Bearer {key}"
        try:
            r = requests.post(
                f"{base}/chat/completions",
                headers=hdr,
                json={"model": model, "max_tokens": max_tokens,
                      "messages": [{"role": "user", "content": [
                          {"type": "text", "text": prompt},
                          {"type": "image_url",
                           "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]},
                timeout=(6, 120))
            r.raise_for_status()
            return (r.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            self._log(f"👁 Vision error: {exc}")
            return ""

    def _clean_title(self, text):
        text = re.sub(r"[#*_`\"']", "", text or "")
        return clip_text(text, 90)

    def _list_models(self):
        if not requests:
            return
        cfg = self._get_cfg()
        base = norm_base(cfg.get("ai_base_url", ""))
        key = cfg.get("ai_api_key", "")
        try:
            if cfg.get("ai_provider", "").startswith("Ollama"):
                r = requests.get(f"{base}/api/tags", timeout=(3, 12))
                r.raise_for_status()
                names = [m.get("name") for m in r.json().get("models", [])
                         if m.get("name")]
            else:
                hdr = {"Authorization": f"Bearer {key}"} if key else {}
                r = requests.get(f"{base}/models", headers=hdr, timeout=(3, 12))
                r.raise_for_status()
                names = [m["id"] for m in r.json().get("data", []) if m.get("id")]
        except Exception as exc:
            self._log(f"🔍 List models failed: {exc}")
            return
        names = list(dict.fromkeys(names))
        if not names:
            self._log("🔍 No models returned.")
            return
        self._log(f"🔍 {len(names)} model(s) found.")
        self.ai_model.set(names[0])

    # -----------------------------------------------------------------------
    # IMAGE META CACHE
    # -----------------------------------------------------------------------
    def _image_fingerprint(self, path):
        try:
            h = hashlib.md5()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()
        except Exception:
            return ""

    def _meta_key(self, path):
        fp = self._image_fingerprint(path)
        return fp or os.path.basename(path)

    def _cached_image_meta(self, path):
        return self.image_meta.get(self._meta_key(path))

    def _store_image_meta(self, path, data):
        key = self._meta_key(path)
        cur = self.image_meta.get(key, {})
        cur.update(data)
        cur["name"] = Path(path).name
        self.image_meta[key] = cur
        save_json(IMAGE_META_FILE, self.image_meta)

    def _cached_image_text(self, path):
        meta = self._cached_image_meta(path) or {}
        if meta.get("title") and meta.get("caption"):
            return meta
        return None

    # -----------------------------------------------------------------------
    # IMAGE DESCRIPTION / TOPIC / TEXT
    # -----------------------------------------------------------------------
    def _describe_image(self, path, cfg, force=False):
        meta = self._cached_image_meta(path) or {}
        if meta.get("description") and not force:
            return meta["description"]

        desc = ""
        if cfg.get("ai_vision", True):
            prompt = ("Describe this image in one plain sentence. Say what is "
                      "actually visible, no guesses.")
            desc = clip_text(self._call_ai_vision(path, prompt, cfg), 300)
        if not desc:
            desc = image_keywords(path) or Path(path).stem
        if desc:
            self._store_image_meta(path, {"description": desc})
        return desc

    def _ai_image_topic(self, cfg, description, keywords, query=""):
        """A short concrete topic that sticks to this picture."""
        lang = cfg.get("lang", "English")
        prompt = (
            "You are labelling a photo for a social post. Reply with ONE line "
            "and nothing else, in the form:\n"
            "TOPIC: a concrete 3-8 word subject for this exact picture\n"
            f"Picture: {description or keywords}\n"
            f"Search context: {query or keywords}\n"
            f"Language: {lang}. No hashtags, no quotes, no emoji."
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=60) or ""
        topic = ""
        for line in raw.splitlines():
            s = line.strip()
            if s.upper().startswith("TOPIC:"):
                topic = s[6:].strip().strip('"').strip("'")
                break
        if not topic:
            topic = raw.splitlines()[0].strip() if raw.strip() else ""
        topic = self._clean_title(topic)
        if not topic:
            topic = (query or keywords or description or "").strip()
            topic = clip_text(topic, 70) or "Fresh drop"
        return topic

    def _ai_generate_image_text(self, cfg, description, keywords, topic=""):
        lang = cfg.get("lang", "English")
        prompt = (
            "Write social copy for a picture post. Reply with exactly two lines "
            "and nothing else:\n"
            "TITLE: a punchy title, max 8 words, no hashtags, no quotes\n"
            "CAPTION: 1-3 short sentences that fit the image and reference what "
            "is actually in it\n"
            f"Picture: {description or keywords}\n"
            f"Topic: {topic or keywords}\n"
            f"Language: {lang}. No emoji spam, no URLs."
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=220) or ""
        title, caption = "", ""
        for line in raw.splitlines():
            s = line.strip()
            if s.upper().startswith("TITLE:"):
                title = s[6:].strip().strip('"').strip("'")
            elif s.upper().startswith("CAPTION:"):
                caption = s[8:].strip().strip('"').strip("'")
        if not title:
            title = image_title_from_keywords(keywords or topic) or \
                self._clean_title(description)[:70]
        if not caption:
            caption = (description or "").strip() or (topic or "")
            if not caption:
                caption = f"{title}." if title else "Fresh drop."
        return clip_text(title, 90), clip_text(caption, 400)

    def _image_text_for(self, path, cfg, force=False):
        """
        Guarantee a full (topic, title, caption, alt) set for this picture.
        Cached per fingerprint so the text always travels with the same image.
        """
        if not path or not os.path.isfile(path):
            return {"topic": "", "title": "", "caption": "", "alt": ""}

        if not force:
            cached = self._cached_image_text(path)
            if cached and cached.get("topic"):
                return {"topic": cached.get("topic", ""),
                        "title": cached.get("title", ""),
                        "caption": cached.get("caption", ""),
                        "alt": cached.get("description") or cached.get("topic", "")}

        self._set_activity("🧭 Naming the picture…")
        query = (self.image_query.get() or "").strip()
        desc = self._describe_image(path, cfg, force=force)
        keywords = image_keywords(path)
        topic = self._ai_image_topic(cfg, desc, keywords, query)
        title, caption = self._ai_generate_image_text(cfg, desc, keywords, topic)
        if not title:
            title = image_title_from_keywords(keywords) or "Fresh Drop"
        if not caption:
            caption = desc or f"{title}."

        alt = desc or topic or title
        self._store_image_meta(path, {"topic": topic, "title": title,
                                      "caption": caption,
                                      "description": desc or alt})
        self._log(f"🧭 Topic locked to image: {clip_text(topic, 60)}")
        self._log(f"✍️ Title + caption ready: {clip_text(title, 60)}")
        return {"topic": topic, "title": title, "caption": caption, "alt": alt}

    def _prepare_image_content(self, cfg, image_path, meta=None):
        """Topic, title, caption and alt that belong to the chosen picture."""
        self._set_activity("🖼️ Reading the image…")
        bundle = self._image_text_for(image_path, cfg)
        topic = bundle.get("topic", "")
        title = bundle.get("title", "") or \
            image_title_from_keywords(image_keywords(image_path)) or "Fresh Drop"
        caption = bundle.get("caption", "") or bundle.get("alt", "") or f"{title}."
        alt = bundle.get("alt", "") or topic or title

        if topic and cfg.get("image_topic_in_caption", True):
            lead = topic if topic.endswith((".", "!", "?")) else topic + "."
            caption = f"{lead} {caption}".strip()

        heading = title if cfg.get("use_heading", True) else ""
        self._log(f"🧭 Posting topic: {clip_text(topic or title, 70)}")
        return caption, heading, title, alt, topic

    # -----------------------------------------------------------------------
    # IMAGE LIBRARY
    # -----------------------------------------------------------------------
    def scan_images(self):
        found = []
        try:
            for p in sorted(LIBRARY_DIR.iterdir()):
                if p.is_file() and p.suffix.lower() in LIBRARY_FORMATS:
                    found.append(str(p))
        except Exception:
            pass
        self.images = found

    def _is_image_used(self, path):
        if not path:
            return False
        digest = self._image_fingerprint(path)
        with self._image_lock:
            if path in self.used_images:
                return True
            if digest and f"md5:{digest}" in self.used_images:
                return True
            name = Path(path).name
            if name in {Path(p).name for p in self.used_images
                        if not p.startswith("md5:")}:
                return True
        return False

    def _mark_image_used(self, path):
        if not path:
            return
        digest = self._image_fingerprint(path)
        with self._image_lock:
            self.used_images.add(path)
            if digest:
                self.used_images.add(f"md5:{digest}")
            save_json(USED_IMAGES_FILE, sorted(self.used_images))
        self.session_stats["images_skipped"] = 0
        self._update_stats_ui()
        self._refresh_image_list()

    def _unused_images(self):
        return [p for p in self.images if not self._is_image_used(p)]

    def _pick_image(self, cfg=None):
        cfg = cfg or self._get_cfg()
        chosen = (cfg.get("image_choice") or "").strip()
        if chosen and os.path.isfile(chosen):
            return chosen
        pool = self._unused_images()
        if pool:
            return random.choice(pool)
        if self.images:
            self._log("   ♻️ Every image has been used — starting a new lap.")
            return random.choice(self.images)
        return ""

    def _refresh_image_list(self):
        def apply():
            try:
                self.image_list.delete(0, "end")
                self.image_list.insert("end", "🎲 Auto (next unused)")
                for path in self.images:
                    mark = "✔ " if self._is_image_used(path) else "• "
                    self.image_list.insert("end", f"{mark}{Path(path).name}")
                self.img_count_lbl.configure(
                    text=f"{len(self.images)} image(s) · "
                         f"{len(self._unused_images())} unused")
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _image_selected(self, _e=None):
        try:
            sel = self.image_list.curselection()
            if not sel:
                return
            idx = sel[0]
            if idx == 0:
                self.image_choice.set("")
            else:
                self.image_choice.set(self.images[idx - 1])
            self._snapshot_cfg()
        except Exception:
            pass

    def _add_images(self):
        paths = filedialog.askopenfilenames(
            title="Add images",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp *.gif *.bmp *.tiff")])
        added = 0
        for src in paths:
            try:
                dst = LIBRARY_DIR / Path(src).name
                shutil.copy2(src, dst)
                added += 1
            except Exception as exc:
                self._log(f"⚠️ Copy failed: {exc}")
        if added:
            self.scan_images()
            self._refresh_image_list()
            self._log(f"➕ Added {added} image(s).")

    def _clear_used(self):
        with self._image_lock:
            self.used_images.clear()
            save_json(USED_IMAGES_FILE, [])
        self._refresh_image_list()
        self._log("🗑 Used list cleared — every picture is available again.")

    # -----------------------------------------------------------------------
    # IMAGE SEARCH + DOWNLOAD
    # -----------------------------------------------------------------------
    def _google_headers(self):
        return {"User-Agent": HEADERS_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml"}

    def _google_result_urls(self, query, page=0):
        if not requests:
            return []
        urls = []
        start = page * 100
        variants = [
            ("https://www.google.com/search", {"q": query, "tbm": "isch", "start": start}),
            ("https://images.google.com/search", {"q": query, "tbm": "isch", "start": start}),
            ("https://www.google.com/search", {"q": query, "udm": "2", "start": start}),
        ]
        for base, params in variants:
            try:
                r = requests.get(base, params=params, headers=self._google_headers(),
                                 timeout=(5, 25))
                if r.status_code != 200:
                    continue
                for raw in IMG_URL_RE.findall(r.text):
                    u = html.unescape(raw)
                    if any(j in u for j in GOOGLE_JUNK_HOSTS):
                        continue
                    urls.append(u)
            except Exception:
                continue
        try:
            r = requests.get("https://www.google.com/search",
                             params={"q": query, "tbm": "isch",
                                     "async": "_id:rg_s,_pms:s,_fmt:pc"},
                             headers=self._google_headers(), timeout=(5, 25))
            if r.status_code == 200:
                for raw in IMG_URL_RE.findall(r.text):
                    u = html.unescape(raw)
                    if not any(j in u for j in GOOGLE_JUNK_HOSTS):
                        urls.append(u)
        except Exception:
            pass
        return urls

    def _reddit_image_urls(self, query):
        if not requests:
            return []
        out = []
        try:
            r = requests.get("https://www.reddit.com/search.json",
                             params={"q": query, "limit": 40, "type": "link"},
                             headers={"User-Agent": HEADERS_UA}, timeout=(5, 20))
            r.raise_for_status()
            for child in r.json().get("data", {}).get("children", []):
                d = child.get("data", {})
                u = d.get("url_overridden_by_dest") or d.get("url") or ""
                if re.search(r"\.(jpe?g|png|gif|webp)$", u, re.I):
                    out.append(u)
                for img in ((d.get("preview") or {}).get("images") or []):
                    src = ((img.get("source") or {}).get("url") or "")
                    if src:
                        out.append(html.unescape(src))
        except Exception:
            pass
        return out

    def _ddg_image_urls(self, query):
        if not requests:
            return []
        out = []
        try:
            r = requests.get("https://duckduckgo.com/", params={"q": query},
                             headers={"User-Agent": HEADERS_UA}, timeout=(5, 20))
            m = re.search(r"vqd=[\"']?([\d-]+)", r.text)
            if not m:
                return out
            r2 = requests.get("https://duckduckgo.com/i.js",
                              params={"q": query, "o": "json", "vqd": m.group(1)},
                              headers={"User-Agent": HEADERS_UA,
                                       "Referer": "https://duckduckgo.com/"},
                              timeout=(5, 20))
            r2.raise_for_status()
            for item in r2.json().get("results", []):
                if item.get("image"):
                    out.append(item["image"])
        except Exception:
            pass
        return out

    def _wikimedia_image_urls(self, query):
        if not requests:
            return []
        out = []
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php",
                             params={"action": "query", "generator": "search",
                                     "gsrsearch": query, "gsrlimit": 20,
                                     "gsrnamespace": 6, "prop": "imageinfo",
                                     "iiprop": "url", "format": "json"},
                             headers={"User-Agent": HEADERS_UA}, timeout=(5, 20))
            r.raise_for_status()
            for page in (r.json().get("query", {}).get("pages", {}) or {}).values():
                for ii in page.get("imageinfo", []) or []:
                    if ii.get("url"):
                        out.append(ii["url"])
        except Exception:
            pass
        return out

    def _find_image_urls(self, query):
        """Aggregate candidates, full-size originals before thumbnails."""
        candidates = []
        for page in range(2):
            candidates.extend(self._google_result_urls(query, page))
        if len(candidates) < 4:
            candidates.extend(self._reddit_image_urls(query))
            candidates.extend(self._ddg_image_urls(query))
            candidates.extend(self._wikimedia_image_urls(query))

        seen, clean, thumbs = set(), [], []
        for u in candidates:
            if not u or u in seen:
                continue
            seen.add(u)
            if any(t in u for t in THUMB_HOSTS) and not re.search(
                    r"\.(jpe?g|png|gif|webp)(\?|$)", u, re.I):
                thumbs.append(u)
            else:
                clean.append(u)
        random.shuffle(clean)
        random.shuffle(thumbs)
        return clean + thumbs

    def _download_one_image(self, url):
        if not requests:
            return ""
        try:
            r = requests.get(url, headers={"User-Agent": HEADERS_UA,
                                           "Referer": "https://www.google.com/"},
                             timeout=(6, 30), stream=True)
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "image" not in ctype and not re.search(
                    r"\.(jpe?g|png|gif|webp)", url, re.I):
                return ""
            data = b""
            for chunk in r.iter_content(32768):
                data += chunk
                if len(data) > MAX_IMAGE_BYTES:
                    break
            if len(data) < 2048:
                return ""
            ext = mimetypes.guess_extension(ctype.split(";")[0]) or ".jpg"
            if ext == ".jpe":
                ext = ".jpg"
            path = LIBRARY_DIR / f"img_{int(time.time() * 1000)}_{random.randint(100, 999)}{ext}"
            with open(path, "wb") as f:
                f.write(data)
            return self._ensure_image_format(str(path)) or ""
        except Exception:
            return ""

    def _ensure_image_format(self, path):
        if not path or not os.path.isfile(path):
            return ""
        if Path(path).suffix.lower() in IMAGE_FORMATS_OK:
            return path
        if not HAS_PIL:
            return ""
        try:
            with Image.open(path) as im:
                out = str(Path(path).with_suffix(".jpg"))
                im.convert("RGB").save(out, "JPEG", quality=92)
            os.remove(path)
            return out
        except Exception:
            return ""

    def _prepare_image_for_upload(self, path):
        path = self._ensure_image_format(path)
        if not path or not os.path.isfile(path):
            return ""
        if os.path.getsize(path) <= MAX_IMAGE_BYTES or not HAS_PIL:
            return path
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((1920, 1920))
                out = str(Path(path).with_suffix(".jpg"))
                im.save(out, "JPEG", quality=85)
            return out
        except Exception:
            return path

    def _fetch_images_sync(self, query, count=AUTO_IMAGE_BATCH):
        if self._imgsearch_busy.is_set():
            return 0
        self._imgsearch_busy.set()
        saved = 0
        try:
            self._set_activity(f"🖼️ Searching: {query}")
            self._log(f"🖼️ Searching images for: {query}")
            urls = self._find_image_urls(query)
            self._log(f"🖼️ {len(urls)} candidate URL(s).")
            for url in urls:
                if saved >= count:
                    break
                got = self._download_one_image(url)
                if not got:
                    continue
                if self._is_image_used(got):
                    try:
                        os.remove(got)
                    except Exception:
                        pass
                    continue
                saved += 1
                self._log(f"⬇️ Saved {Path(got).name}")
            if not saved:
                self._log("⚠️ No usable image from the sources.")
            self.scan_images()
            self._refresh_image_list()
            for p in self._unused_images()[:3]:
                self._image_text_for(p, self._get_cfg())
            return saved
        finally:
            self._imgsearch_busy.clear()

    def _image_query_for(self, cfg):
        q = (cfg.get("image_query") or "").strip()
        if q:
            return q
        q = (cfg.get("topic") or "").strip()
        if q:
            return q
        q = (cfg.get("video_heading") or "").strip()
        if q:
            return q
        meta_title = self._clean_title((self.video_meta or {}).get("title") or "")
        if meta_title:
            return meta_title
        q = _pick_random_category_query()
        try:
            self.after(0, lambda: self.image_query.set(q))
        except Exception:
            pass
        return q

    def _ensure_images_available(self, cfg, want=AUTO_IMAGE_BATCH):
        if self._unused_images():
            return len(self._unused_images())
        if self._imgsearch_busy.is_set():
            for _ in range(60):
                time.sleep(0.5)
                if self._unused_images():
                    return len(self._unused_images())
                if not self._imgsearch_busy.is_set():
                    break
        if self._unused_images():
            return len(self._unused_images())
        self._fetch_images_sync(self._image_query_for(cfg), want)
        return len(self._unused_images())

    def _fetch_images_clicked(self):
        cfg = self._get_cfg()
        threading.Thread(target=self._fetch_images_sync,
                         args=(self._image_query_for(cfg), AUTO_IMAGE_BATCH),
                         daemon=True).start()

    def _make_placeholder_image(self, text):
        if not HAS_PIL:
            return ""
        try:
            w, h = 1080, 1080
            img = Image.new("RGB", (w, h), (18, 22, 30))
            draw = ImageDraw.Draw(img)
            for y in range(h):
                t = y / h
                draw.line([(0, y), (w, y)],
                          fill=(int(20 + 40 * t), int(28 + 60 * t), int(45 + 90 * t)))
            font = load_font(62)
            lines = textwrap.wrap((text or "Fresh drop").upper(), 22)[:5]
            y = (h - len(lines) * 78) // 2
            for line in lines:
                tw = draw.textlength(line, font=font) if font else 0
                draw.text(((w - tw) / 2, y), line, font=font,
                          fill=(240, 200, 130))
                y += 78
            out = LIBRARY_DIR / f"placeholder_{int(time.time())}.jpg"
            img.save(out, "JPEG", quality=92)
            self.scan_images()
            self._refresh_image_list()
            return str(out)
        except Exception as exc:
            self._log(f"⚠️ Placeholder failed: {exc}")
            return ""

    # -----------------------------------------------------------------------
    # VIDEO
    # -----------------------------------------------------------------------
    def _pick_video(self):
        path = filedialog.askopenfilename(
            title="Pick a video", filetypes=[("Video", "*.mp4 *.mov *.mkv *.webm")])
        if path:
            self.video_path.set(path)
            self._snapshot_cfg()

    def _download_video(self):
        url = (self.video_url.get() or "").strip()
        if not url:
            self._log("⬇️ Paste a YouTube URL first.")
            return

        def work():
            self._set_activity("⬇️ Downloading the video…")
            out_tpl = str(DOWNLOAD_DIR / "%(title).80s [%(id)s].%(ext)s")
            try:
                proc = subprocess.run(
                    [YTDLP, "-f", "bv*[height<=1080]+ba/b", "--no-playlist",
                     "-o", out_tpl, url],
                    capture_output=True, text=True, timeout=1800,
                    creationflags=CREATE_NO_WINDOW)
                if proc.returncode != 0:
                    self._log(f"⚠️ yt-dlp: {(proc.stderr or '')[-200:]}")
                    return
            except FileNotFoundError:
                self._log("⚠️ yt-dlp not found. pip install yt-dlp")
                return
            except Exception as exc:
                self._log(f"⚠️ Download failed: {exc}")
                return
            files = sorted(DOWNLOAD_DIR.iterdir(),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            if files:
                self.video_path.set(str(files[0]))
                self._snapshot_cfg()
                self._log(f"⬇️ Downloaded {files[0].name}")
            self._set_activity("Idle")

        threading.Thread(target=work, daemon=True).start()

    def _resolve_video_url(self, src):
        url = (self.video_url.get() or "").strip()
        if url:
            return url
        vid = youtube_id_from_path(src or "")
        return f"https://youtu.be/{vid}" if vid else ""

    def _video_meta(self, src, vid=""):
        if self.video_meta.get("path") == src:
            return self.video_meta
        meta = {"path": src, "title": self.video_heading.get() or
                (Path(src).stem if src else "")}
        self.video_meta = meta
        return meta

    def _extract_video_cue(self, src):
        stem = Path(src).stem if src else ""
        stem = re.sub(r"\[[A-Za-z0-9_-]{11}\]", "", stem)
        return clip_text(re.sub(r"[_\-\.]+", " ", stem), 120)

    def _normalise_for_upload(self, src, cfg, max_bytes=None):
        if not src or not os.path.isfile(src):
            return ""
        if shutil.which("ffmpeg") is None:
            return src
        max_bytes = max_bytes or PLATFORM_LIMITS["Bluesky"]["bytes"]
        out = OUTPUT_DIR / f"norm_{int(time.time())}.mp4"
        cmd = [FFMPEG, "-y", "-i", src, "-t", str(BSKY_MAX_SECONDS),
               "-vf", "scale='min(1280,iw)':-2", "-c:v", "libx264",
               "-preset", "veryfast", "-crf", "26", "-c:a", "aac",
               "-b:a", "128k", "-movflags", "+faststart", str(out)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=1800,
                           creationflags=CREATE_NO_WINDOW)
        except Exception as exc:
            self._log(f"🎞 ffmpeg failed: {exc}")
            return ""
        if not out.exists() or out.stat().st_size == 0:
            return ""
        if out.stat().st_size > max_bytes:
            self._log("📉 Still over the byte cap after encoding.")
        return str(out)

    def _overlay_text(self, src):
        return (self.video_heading.get() or "").strip()

    def _recreate_video_to_reel(self, cfg, src, overlay, force=False):
        return self._normalise_for_upload(src, cfg)

    def _prepare_upload_video(self, platform, cfg, src):
        max_bytes = PLATFORM_LIMITS.get(platform, {}).get("bytes", 100 * 1024 * 1024)
        rendered = self._recreate_video_to_reel(cfg, src, self._overlay_text(src))
        if rendered and os.path.isfile(rendered):
            if os.path.getsize(rendered) <= max_bytes:
                return rendered
            capped = self._normalise_for_upload(rendered, cfg, max_bytes=max_bytes)
            if capped:
                return capped
        return self._normalise_for_upload(src, cfg, max_bytes=max_bytes)

    # -----------------------------------------------------------------------
    # HASHTAGS + CAPTION FINALISATION
    # -----------------------------------------------------------------------
    def _extract_hashtags(self, text):
        return re.findall(r"#\w+", text or "")

    def _strip_hashtags(self, text):
        return re.sub(r"#\w+", "", text or "")

    def _strip_url_lines(self, text):
        keep = []
        for line in (text or "").splitlines():
            s = line.strip()
            if s.startswith(("🎥 Video:", "📰 More Info:", "📰 News:")):
                continue
            keep.append(line)
        return "\n".join(keep).strip()

    def _hashtags_for(self, heading, topic, cfg):
        count = max(1, min(12, int(cfg.get("hashtag_count", 5))))
        seed = " ".join([heading or "", topic or "", cfg.get("topic") or ""])
        tags = []
        for tok in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", seed):
            tag = "#" + tok
            if len(tok) > 2 and tok.lower() not in [t.lower() for t in tags]:
                tags.append(tag)
            if len(tags) >= count:
                break
        return tags

    def _insert_hashtags(self, text, tags):
        block = " ".join(tags)
        if not block:
            return text
        lines = (text or "").splitlines()
        idx = None
        for i, ln in enumerate(lines):
            if ln.strip().startswith(("🎥 Video:", "📰 More Info:", "📰 News:")) \
                    or "http" in ln:
                idx = i
                break
        if idx is None:
            return (text.rstrip() + "\n\n" + block).strip()
        before = "\n".join(lines[:idx]).rstrip()
        after = "\n".join(lines[idx:]).strip()
        return (before + "\n\n" + block + "\n\n" + after).strip()

    def _donation_line(self, cfg):
        url = (cfg.get("donation_url") or "").strip()
        if not url:
            return ""
        pool = DONATION_TEMPLATES.get(cfg.get("donation_style") or
                                      DEFAULT_DONATION_STYLE) or DONATION_TEMPLATES["Warm"]
        return random.choice(pool).format(url=url)

    def _preview_donation(self):
        line = self._donation_line(self._get_cfg())
        messagebox.showinfo("Donation preview", line or "Set a donation URL first.")

    def _finalize_caption(self, base_caption, cfg, platform, heading, topic, meta=None):
        limit = PLATFORM_LIMITS.get(platform, {}).get("chars", 1000)
        text = self._strip_url_lines(base_caption or "")

        if cfg.get("image_topic_hashtags", True):
            tags = self._hashtags_for(heading, topic, cfg)
        else:
            tags = self._hashtags_for(heading, "", cfg)

        donation_line = self._donation_line(cfg) if cfg.get("donation_in_post") else ""

        url_block = []
        if cfg.get("include_video_url") and cfg.get("video_source_url"):
            url_block.append(f"🎥 Video: {cfg['video_source_url']}")
        if cfg.get("include_news_url") and cfg.get("news_article_url"):
            url_block.append(f"📰 More Info: {cfg['news_article_url']}")

        reserved = len(donation_line) + len("\n".join(url_block)) + \
            len(" ".join(tags)) + 8
        body = text
        if len(body) + reserved > limit:
            body = body[:max(40, limit - reserved)].rstrip()

        parts = []
        if heading:
            parts.append(heading)
        if body:
            parts.append(body)
        if donation_line:
            parts.append(donation_line)
        if url_block:
            parts.append("\n".join(url_block))
        out = "\n\n".join(p for p in parts if p).strip()
        if tags:
            out = self._insert_hashtags(out, tags)
        return out[:limit].strip()

    # -----------------------------------------------------------------------
    # POSTERS
    # -----------------------------------------------------------------------
    def _bsky_login(self, cfg):
        handle = cfg.get("bluesky_handle", "").strip().lstrip("@")
        pw = cfg.get("bluesky_app_password", "").strip()
        if not handle or not pw:
            raise RuntimeError("Missing Bluesky credentials.")
        r = requests.post(
            "https://bsky.social/xrpc/com.atproto.server.createSession",
            json={"identifier": handle, "password": pw}, timeout=20)
        if r.status_code != 200:
            raise RuntimeError(f"Bluesky login failed ({r.status_code}): {r.text[:300]}")
        sess = r.json()
        if not sess.get("accessJwt") or not sess.get("did"):
            raise RuntimeError("Bluesky login returned an incomplete session.")
        return sess

    def _bluesky_upload_image(self, sess, path, alt=""):
        with open(path, "rb") as f:
            data = f.read()
        mime = mimetypes.guess_type(path)[0] or "image/jpeg"
        r = requests.post(
            "https://bsky.social/xrpc/com.atproto.repo.uploadBlob",
            headers={"Authorization": f"Bearer {sess['accessJwt']}",
                     "Content-Type": mime}, data=data, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"Bluesky image upload failed ({r.status_code})")
        return r.json().get("blob")

    def _bluesky_upload_video(self, sess, path, cfg):
        with open(path, "rb") as f:
            data = f.read()
        r = requests.post(
            "https://bsky.social/xrpc/com.atproto.repo.uploadBlob",
            headers={"Authorization": f"Bearer {sess['accessJwt']}",
                     "Content-Type": "video/mp4"}, data=data, timeout=900)
        r.raise_for_status()
        return r.json().get("blob")

    def _post_bluesky(self, text, video_path, cfg, image_path=None, image_alt=""):
        sess = self._bsky_login(cfg)
        embed = None
        if image_path and os.path.isfile(image_path):
            blob = self._bluesky_upload_image(sess, image_path, image_alt)
            embed = {"$type": "app.bsky.embed.images",
                     "images": [{"image": blob,
                                 "alt": clip_text(image_alt or text, 300)}]}
        elif video_path and os.path.isfile(video_path):
            blob = self._bluesky_upload_video(sess, video_path, cfg)
            if blob:
                embed = {"$type": "app.bsky.embed.video", "video": blob}

        post = {"$type": "app.bsky.feed.post", "text": text[:300],
                "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        if embed:
            post["embed"] = embed
        rp = requests.post(
            "https://bsky.social/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {sess['accessJwt']}"},
            json={"repo": sess["did"], "collection": "app.bsky.feed.post",
                  "record": post}, timeout=60)
        if rp.status_code != 200:
            raise RuntimeError(f"Bluesky post failed ({rp.status_code}): {rp.text[:300]}")
        return rp.json()

    def _post_mastodon(self, text, video_path, cfg, image_path=None, image_alt=""):
        inst = cfg.get("mastodon_instance", "").strip().rstrip("/")
        tok = cfg.get("mastodon_token", "").strip()
        if not inst or not tok:
            raise RuntimeError("Missing Mastodon credentials.")
        hdr = {"Authorization": f"Bearer {tok}"}
        media_id = None
        if image_path and os.path.isfile(image_path):
            with open(image_path, "rb") as f:
                rm = requests.post(f"{inst}/api/v2/media", headers=hdr,
                                   files={"file": f},
                                   data={"description": clip_text(image_alt, 400)},
                                   timeout=300)
                rm.raise_for_status()
                media_id = rm.json().get("id")
        elif video_path and os.path.isfile(video_path):
            with open(video_path, "rb") as f:
                rm = requests.post(f"{inst}/api/v2/media", headers=hdr,
                                   files={"file": f}, timeout=900)
                rm.raise_for_status()
                media_id = rm.json().get("id")
        data = {"status": text[:5000]}
        if media_id:
            data["media_ids[]"] = media_id
        r = requests.post(f"{inst}/api/v1/statuses", headers=hdr, data=data, timeout=60)
        r.raise_for_status()
        return r.json()

    def _x_auth(self, cfg):
        if not HAS_OAUTH1:
            raise RuntimeError("requests_oauthlib is required for X.")
        return OAuth1(cfg.get("x_api_key", ""), cfg.get("x_api_secret", ""),
                      cfg.get("x_token", ""), cfg.get("x_token_secret", ""))

    def _post_x(self, text, video_path, cfg, image_path=None, image_alt=""):
        auth = self._x_auth(cfg)
        media_ids = []
        if image_path and os.path.isfile(image_path):
            with open(image_path, "rb") as f:
                r = requests.post("https://upload.twitter.com/1.1/media/upload.json",
                                  auth=auth, files={"media": f}, timeout=300)
                r.raise_for_status()
                media_ids.append(str(r.json()["media_id_string"]))
        data = {"status": text[:280]}
        if media_ids:
            data["media_ids"] = ",".join(media_ids)
        r = requests.post("https://api.twitter.com/1.1/statuses/update.json",
                          auth=auth, data=data, timeout=60)
        r.raise_for_status()
        return r.json()

    def _catbox_upload(self, path):
        with open(path, "rb") as f:
            r = requests.post("https://catbox.moe/user/api.php",
                              data={"reqtype": "fileupload"},
                              files={"fileToUpload": f}, timeout=180)
        r.raise_for_status()
        return r.text.strip()

    def _post_threads(self, text, video_path, cfg, image_path=None, image_alt=""):
        uid = cfg.get("threads_user_id", "").strip()
        tok = cfg.get("threads_token", "").strip()
        if not uid or not tok:
            raise RuntimeError("Missing Threads credentials.")
        params = {"media_type": "TEXT", "text": text[:500], "access_token": tok}
        if image_path and os.path.isfile(image_path):
            params.update({"media_type": "IMAGE",
                           "image_url": self._catbox_upload(image_path)})
        r = requests.post(f"https://graph.threads.net/v1.0/{uid}/threads",
                          data=params, timeout=120)
        r.raise_for_status()
        cid = r.json().get("id")
        r2 = requests.post(f"https://graph.threads.net/v1.0/{uid}/threads_publish",
                           data={"creation_id": cid, "access_token": tok}, timeout=120)
        r2.raise_for_status()
        return r2.json()

    def _post_facebook(self, text, video_path, cfg, image_path=None, image_alt=""):
        pid = cfg.get("fb_page_id", "").strip()
        tok = cfg.get("fb_page_token", "").strip()
        if not pid or not tok:
            raise RuntimeError("Missing Facebook Page credentials.")
        if image_path and os.path.isfile(image_path):
            with open(image_path, "rb") as f:
                r = requests.post(
                    f"https://graph.facebook.com/{FB_API_VERSION}/{pid}/photos",
                    data={"message": text, "access_token": tok},
                    files={"source": f}, timeout=300)
                r.raise_for_status()
            return r.json()
        if video_path and os.path.isfile(video_path):
            with open(video_path, "rb") as f:
                r = requests.post(
                    f"https://graph-video.facebook.com/{FB_API_VERSION}/{pid}/videos",
                    data={"description": text, "access_token": tok},
                    files={"source": f}, timeout=900)
                r.raise_for_status()
            return r.json()
        r = requests.post(f"https://graph.facebook.com/{FB_API_VERSION}/{pid}/feed",
                          data={"message": text, "access_token": tok}, timeout=60)
        r.raise_for_status()
        return r.json()

    def _post_linkedin(self, text, video_path, cfg, image_path=None, image_alt=""):
        tok = cfg.get("linkedin_token", "").strip()
        urn = cfg.get("linkedin_urn", "").strip()
        if not tok or not urn:
            raise RuntimeError("Missing LinkedIn credentials.")
        hdr = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
               "X-Restli-Protocol-Version": "2.0.0"}
        asset = None
        if image_path and os.path.isfile(image_path):
            reg = requests.post("https://api.linkedin.com/v2/assets?action=registerUpload",
                                headers=hdr,
                                json={"registerUploadRequest": {
                                    "recipes": ["urn:li:digitalmediaRecipe:feedshare-image"],
                                    "owner": urn,
                                    "serviceRelationships": [{
                                        "relationshipType": "OWNER",
                                        "identifier": "urn:li:userGeneratedContent"}]}},
                                timeout=60)
            reg.raise_for_status()
            val = reg.json()["value"]
            upload_url = val["uploadMechanism"][
                "com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest"]["uploadUrl"]
            asset = val["asset"]
            with open(image_path, "rb") as f:
                requests.put(upload_url, headers={"Authorization": f"Bearer {tok}"},
                             data=f, timeout=300)
        body = {"author": urn, "lifecycleState": "PUBLISHED",
                "specificContent": {"com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": text[:3000]},
                    "shareMediaCategory": "IMAGE" if asset else "NONE"}}}
        if asset:
            body["specificContent"]["com.linkedin.ugc.ShareContent"]["media"] = [
                {"status": "READY", "media": asset}]
        r = requests.post("https://api.linkedin.com/v2/ugcPosts", headers=hdr,
                          json=body, timeout=60)
        r.raise_for_status()
        return r.json()

    def _post_telegram(self, text, video_path, cfg, image_path=None, image_alt=""):
        tok = cfg.get("telegram_token", "").strip()
        cid = cfg.get("telegram_chat_id", "").strip()
        if not tok or not cid:
            raise RuntimeError("Missing Telegram credentials.")
        base = f"https://api.telegram.org/bot{tok}"
        if image_path and os.path.isfile(image_path):
            with open(image_path, "rb") as f:
                r = requests.post(f"{base}/sendPhoto",
                                  data={"chat_id": cid, "caption": text[:1024]},
                                  files={"photo": f}, timeout=300)
                r.raise_for_status()
            return r.json()
        if video_path and os.path.isfile(video_path):
            with open(video_path, "rb") as f:
                r = requests.post(f"{base}/sendVideo",
                                  data={"chat_id": cid, "caption": text[:1024]},
                                  files={"video": f}, timeout=900)
                r.raise_for_status()
            return r.json()
        r = requests.post(f"{base}/sendMessage",
                          data={"chat_id": cid, "text": text[:4000]}, timeout=60)
        r.raise_for_status()
        return r.json()

    PLATFORM_POSTERS = {
        "Facebook Page": "_post_facebook", "Bluesky": "_post_bluesky",
        "Mastodon": "_post_mastodon", "LinkedIn": "_post_linkedin",
        "X / Twitter": "_post_x", "Threads": "_post_threads",
        "Telegram": "_post_telegram",
    }

    def _post_to_platform(self, platform, text, video_path, cfg,
                          image_path=None, image_alt=""):
        fn_name = self.PLATFORM_POSTERS.get(platform)
        if not fn_name:
            raise RuntimeError(f"No poster for {platform}")
        return getattr(self, fn_name)(text, video_path, cfg,
                                      image_path=image_path, image_alt=image_alt)

    def _verify_post(self, platform, resp):
        return bool(resp) if resp is not None else False

    # -----------------------------------------------------------------------
    # TEXT-ONLY CONTENT
    # -----------------------------------------------------------------------
    def _prepare_text_content(self, cfg):
        topic = (cfg.get("topic") or "").strip() if cfg.get("use_topic", True) else ""
        if not topic:
            topic = self._extract_video_cue(self.video_path.get()) or \
                _pick_random_category_query()
        prompt = (f"Write one social post about: {topic}. Max 2 short sentences, "
                  f"no hashtags, no URLs. Language: {cfg.get('lang', 'English')}.")
        body = clip_text(self._call_ai_raw(prompt, cfg, max_tokens=160)
                         or topic, 500)
        heading = topic if cfg.get("use_heading", True) else ""
        return body, heading, topic

    # -----------------------------------------------------------------------
    # POST FLOW
    # -----------------------------------------------------------------------
    def _needs_media(self):
        return not self.text_only.get() and not self.send_image.get()

    def _do_post_attempt(self, platform, cfg):
        if self._media_busy.is_set():
            return None

        text_only = bool(cfg.get("text_only"))
        want_image = bool(cfg.get("send_image")) and not text_only
        image_path = ""
        src = self.video_path.get()

        if want_image:
            if not self._unused_images():
                self._ensure_images_available(cfg)
            image_path = self._pick_image(cfg)
            if not image_path:
                self._log("🖼️ No image available — drawing a placeholder card.")
                image_path = self._make_placeholder_image(
                    cfg.get("topic") or cfg.get("video_heading") or "Fresh drop")
            if not image_path:
                if src and os.path.isfile(src):
                    self._log("↩️ Falling back to the video for this post.")
                    want_image = False
                elif not text_only:
                    text_only = True
                    self._log("↩️ Falling back to a text post.")

        if not want_image and not text_only and (not src or not os.path.isfile(src)):
            self._log(self._t("msg_no_video"))
            return False

        try:
            match = bool(cfg.get("match_video_text", True))
            vid = self.current_video_id or youtube_id_from_path(src) \
                or extract_youtube_id(self.video_url.get())
            meta = self._video_meta(src, vid=vid) if (match and not want_image) else {}

            eff = dict(cfg)
            eff["video_source_url"] = self._resolve_video_url(src)

            image_upload = None
            image_alt = ""
            rendered = None
            heading = ""
            topic = ""

            if text_only:
                self._set_activity("✍️ Writing the post…")
                caption_base, heading, topic = self._prepare_text_content(eff)
            elif want_image:
                self._set_activity("🖼️ Building the image post…")
                image_upload = self._prepare_image_for_upload(image_path)
                if not image_upload:
                    self._log("❌ Image could not be prepared for upload.")
                    return False
                caption_base, heading, _title, image_alt, topic = \
                    self._prepare_image_content(eff, image_upload)
            else:
                self._set_activity("🎬 Preparing the video…")
                rendered = self._prepare_upload_video(platform, eff, src)
                if not rendered:
                    self._log("❌ Unable to prepare the video. Is FFmpeg installed?")
                    return False
                caption_base, heading, topic = self._prepare_post_content(eff, rendered, meta)

            caption_final = self._finalize_caption(caption_base, eff, platform,
                                                   heading, topic, meta)
            self._set_activity(f"📤 Posting to {platform}…")
            self._log(f"📤 {platform}: {clip_text(caption_final, 90)}")

            resp = self._post_to_platform(platform, caption_final,
                                          rendered if not want_image else None,
                                          eff, image_path=image_upload,
                                          image_alt=image_alt)
            if not self._verify_post(platform, resp):
                self._log(f"⚠️ {platform} did not confirm the post.")
                self.session_stats["errors"] += 1
                self._update_stats_ui()
                return False

            if want_image and image_upload:
                self._mark_image_used(image_upload)
            self.session_stats["posts"] += 1
            self._bump_daily()
            self._update_stats_ui()
            self._log(f"✅ Posted to {platform}.")
            self._set_activity("Idle")
            return True
        except Exception as exc:
            self.session_stats["errors"] += 1
            self._update_stats_ui()
            self._log(f"❌ {platform} failed: {exc}")
            self._set_activity("Idle")
            return False

    def _prepare_post_content(self, cfg, video_path, meta=None):
        use_topic = bool(cfg.get("use_topic", True))
        use_heading = bool(cfg.get("use_heading", True))
        cue = self._extract_video_cue(video_path) if video_path else ""
        meta = meta or {}
        meta_title = meta.get("title") or ""

        topic = (cfg.get("topic") or "").strip() if use_topic else ""
        if use_topic and not topic:
            topic = meta_title or cue
        prompt = (f"Write a social caption for a video about: {topic}. "
                  f"Max 2 short sentences, no hashtags, no URLs. "
                  f"Language: {cfg.get('lang', 'English')}.")
        caption = clip_text(self._call_ai_raw(prompt, cfg, max_tokens=180)
                            or topic or cue, 500)
        heading = ""
        if use_heading:
            heading = clip_text(self.video_heading.get() or meta_title
                                or self._heading_from_caption(caption), 90)
        return caption, heading, topic

    def _heading_from_caption(self, caption):
        first = (caption or "").split(".")[0].strip()
        return clip_text(first, 80) or "Fresh drop"

    def _bump_daily(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self.daily_state.get("date") != today:
            self.daily_state = {"date": today, "count": 0}
        self.daily_state["count"] = int(self.daily_state.get("count", 0)) + 1
        save_json(DAILY_STATE_FILE, self.daily_state)

    # -----------------------------------------------------------------------
    # RUN CONTROL
    # -----------------------------------------------------------------------
    def _post_now(self):
        if self._cycle_busy.is_set():
            self._log(self._t("msg_busy"))
            return
        threading.Thread(target=self._run_cycle,
                         args=([self.active_platform.get()],), daemon=True).start()

    def _post_all(self):
        if self._cycle_busy.is_set():
            self._log(self._t("msg_busy"))
            return
        threading.Thread(target=self._run_cycle, args=(PLATFORMS,), daemon=True).start()

    def _run_cycle(self, platforms):
        self._cycle_busy.set()
        cfg = self._get_cfg()
        try:
            if not cfg.get("text_only") and not cfg.get("send_image"):
                src = self.video_path.get()
                if not src or not os.path.isfile(src):
                    self._log(self._t("msg_no_video"))
                    return
            for platform in platforms:
                if not self._cycle_busy.is_set():
                    break
                self._do_post_attempt(platform, cfg)
                time.sleep(2)
            if cfg.get("growth_enabled"):
                self._growth_cycle()
        finally:
            self._cycle_busy.clear()
            self._set_activity("Idle")

    def _toggle_auto(self):
        if self._auto_on:
            self._auto_on = False
            self.auto_btn.configure(text=self._t("btn_start"), bg=COLORS["accent2"])
            self._log("⏹ Auto-poster stopped.")
            return
        self._auto_on = True
        self.auto_btn.configure(text=self._t("btn_stop"), bg=COLORS["danger"])
        self._log("▶️ Auto-poster started.")
        threading.Thread(target=self._auto_loop, daemon=True).start()

    def _in_window(self):
        if not self.cfg_vars["daily_window"].get():
            return True
        try:
            now = datetime.now().strftime("%H:%M")
            return self.window_start.get() <= now <= self.window_end.get()
        except Exception:
            return True

    def _auto_loop(self):
        while self._auto_on:
            interval = max(1, int(self.cfg_vars["interval_minutes"].get())) * 60
            self.next_run = time.time() + interval
            waited = 0
            while waited < interval and self._auto_on:
                time.sleep(5)
                waited += 5
            if not self._auto_on:
                break

            max_day = max(1, int(self.cfg_vars["max_per_day"].get()))
            today = datetime.now().strftime("%Y-%m-%d")
            count = self.daily_state.get("count", 0) if \
                self.daily_state.get("date") == today else 0
            if count >= max_day:
                self._log(f"🛑 Daily cap reached ({max_day}).")
                continue
            if not self._in_window():
                self._log("🕗 Outside the daily window — skipping.")
                continue
            if self._cycle_busy.is_set():
                continue
            self._run_cycle(PLATFORMS)

    # -----------------------------------------------------------------------
    # GROWTH ENGINE
    # -----------------------------------------------------------------------
    def _bsky_convo_id(self, sess, did):
        hdr = {"Authorization": f"Bearer {sess['accessJwt']}"}
        try:
            r = requests.get("https://bsky.social/xrpc/chat.bsky.convo.getConvoForMembers",
                             headers=hdr, params={"members": did}, timeout=20)
            if r.status_code == 200:
                convo = r.json().get("convo") or {}
                if convo.get("id"):
                    return convo["id"]
        except Exception:
            pass
        try:
            r = requests.get("https://bsky.social/xrpc/chat.bsky.convo.listConvos",
                             headers=hdr, params={"limit": 50}, timeout=20)
            if r.status_code != 200:
                return ""
            for convo in r.json().get("convos", []):
                for member in convo.get("members", []):
                    if member.get("did") == did:
                        return convo.get("id", "")
        except Exception:
            pass
        return ""

    def _ai_generate_thankyou(self, cfg, handle):
        url = (cfg.get("donation_url") or "").strip()
        prompt = (f"Write a warm one-sentence thank-you DM to {handle} for liking "
                  f"a post. Friendly, not salesy. "
                  f"Language: {cfg.get('lang', 'English')}.")
        line = self._call_ai_raw(prompt, cfg, max_tokens=90) or \
            f"Thanks for the like, {handle} — it genuinely helps."
        if url:
            line = f"{line} {url}"
        return clip_text(line, 400)

    def _growth_cycle(self):
        if self._growth_busy.is_set():
            return
        self._growth_busy.set()
        cfg = self._get_cfg()
        try:
            seen = set(self.growth_state.get("seen", []))
            thanked = set(self.growth_state.get("thanked", []))
            if cfg.get("growth_like_back"):
                self._growth_bluesky(cfg, seen, thanked)
            self.growth_state["seen"] = list(seen)[-2000:]
            self.growth_state["thanked"] = list(thanked)[-2000:]
            save_json(GROWTH_STATE_FILE, self.growth_state)
        except Exception as exc:
            self._log(f"📈 Growth error: {exc}")
        finally:
            self._growth_busy.clear()

    def _growth_bluesky(self, cfg, seen, thanked):
        if not cfg.get("bluesky_handle", "").strip():
            return
        try:
            sess = self._bsky_login(cfg)
        except Exception as exc:
            self._log(f"📈 Bluesky growth skipped: {exc}")
            return
        hdr = {"Authorization": f"Bearer {sess['accessJwt']}"}
        try:
            r = requests.get("https://bsky.social/xrpc/app.bsky.notification.listNotifications",
                             headers=hdr, params={"limit": 50}, timeout=30)
            r.raise_for_status()
            items = r.json().get("notifications", [])
        except Exception as exc:
            self._log(f"📈 Notification fetch failed: {exc}")
            return

        for note in items:
            if note.get("reason") != "like":
                continue
            uri = note.get("uri") or ""
            did = note.get("author", {}).get("did") or ""
            who = note.get("author", {}).get("handle") or did
            if not uri or not did or uri in seen:
                continue
            seen.add(uri)
            try:
                requests.post("https://bsky.social/xrpc/com.atproto.repo.createRecord",
                              headers=hdr,
                              json={"repo": sess["did"],
                                    "collection": "app.bsky.feed.like",
                                    "record": {"$type": "app.bsky.feed.like",
                                               "subject": {"uri": uri, "cid": note.get("cid")},
                                               "createdAt": datetime.now(timezone.utc)
                                               .isoformat().replace("+00:00", "Z")}},
                              timeout=30)
                self.session_stats["likes"] += 1
                self._update_stats_ui()
                self._log(f"❤️ Liked back {who}")
            except Exception as exc:
                self._log(f"⚠️ Like back failed for {who}: {exc}")
                continue

            if not cfg.get("growth_thankyou") or did in thanked:
                continue
            convo = self._bsky_convo_id(sess, did)
            if not convo:
                self._log(f"   ✉️ No convo with {who} yet — skipped quietly.")
                continue
            try:
                requests.post("https://bsky.social/xrpc/chat.bsky.convo.sendMessage",
                              headers=hdr,
                              json={"convoId": convo,
                                    "message": {"text": self._ai_generate_thankyou(cfg, who)}},
                              timeout=30)
                thanked.add(did)
                self.session_stats["thanks"] += 1
                self._update_stats_ui()
                self._log(f"💌 Thanked {who}")
            except Exception as exc:
                self._log(f"⚠️ Thank-you failed for {who}: {exc}")

    # -----------------------------------------------------------------------
    # BOOT
    # -----------------------------------------------------------------------
    def run(self):
        self._log(f"👑 SocialSlap v{VERSION} ready — no autostart, you drive it.")
        self._log(f"📁 Data folder: {APP_DIR}")
        self.mainloop()


def main():
    if sys.version_info < (3, 9):
        print("Python 3.9 or newer is required.")
        sys.exit(1)
    try:
        SocialSlapApp().run()
    except Exception:
        traceback.print_exc()
        try:
            messagebox.showerror("SocialSlap crashed", traceback.format_exc()[-1500:])
        except Exception:
            pass


if __name__ == "__main__":
    main()
