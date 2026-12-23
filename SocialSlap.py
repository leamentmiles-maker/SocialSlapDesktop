#!/usr/bin/env python3
"""
SocialSlap Desktop v18.3 – Auto-Poster + Growth + Text Posts + Google Images
Everything from 18.2 / 18.1 / 18.0 / 17.4 / 17.3 is kept:
- Bluesky two-token service auth with correct audiences (aud=did:web:video.bsky.app
  + lxm=app.bsky.video.*, and aud=did:web:<pds_host> + lxm=com.atproto.repo.uploadBlob)
- No method-less tokens (BadExpiration fix)
- Non-blocking quota preflight, any format transcoded to MP4/H.264/yuv420p
- Random cross-category launch queries, 15-min refresher on a random category
- Hardened probe-safe MP4 pass, real decode validation, one forced re-encode retry
  on a Bluesky 500 "failed to probe video", explicit Content-Length
- Match-text grounding, use-topic / use-heading toggles, no-overlay clean reels
- Caption URL pinned to the clip actually posted, heading cross-checked to caption
- Video context fetched on demand, audible ding on every successful post
- MONEY & GROWTH: donation URL, ask styles, AI ask appended to posts, auto
  like-back, AI thank-you DMs with your link, permanent ledger, daily cap, dry run
- TEXT-ONLY POSTS: checkbox, full AI copy, no video, no image, no downloads
- IMAGE / MEME POSTS: checkbox, picker, MD5+path dedupe so an image is never reused
- Vision-based description, title + caption written for the picture
- Google Images as the picture source, with backstops behind it
- Video URL in caption defaults to OFF

NEW in 18.3 – IMAGE MODE NOW ACTUALLY WORKS:
- ROOT FIX: image mode skipped the video download but never downloaded images,
  so every cycle died with "library is empty". Image mode now auto-fetches a
  batch from Google Images before posting, on both POST NOW and the scheduler.
- ROOT FIX: Google's thumbnails are extension-less (encrypted-tbn*.gstatic.com/
  images?q=tbn:…), so the URL filter rejected them and Google yielded nothing.
  Thumbnail hosts are now accepted alongside full-size originals, full-size
  still sorted first.
- Google scraping hardened: several result URLs and parameter shapes are tried
  in turn (tbm=isch, udm=2, images.google.com, the async chunk endpoint), and
  the search falls through to the backstops instead of returning empty.
- A blank search box no longer errors — the query is derived from your topic,
  heading, or the selected clip, then from the category pool.
- If every source fails, a locally drawn placeholder card is generated so an
  image post still goes out, and video/text is used only if even that fails.
- Fixed Bluesky thank-you DMs: a missing conversation (400) is now resolved by
  scanning existing convos instead of being treated as a hard failure.
"""

import base64
import hashlib
import html as htmllib
import io
import json, math, mimetypes, os, random, re, shutil, subprocess, sys
import textwrap, threading, time, traceback, webbrowser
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
    HAS_OAUTH1 = False

try:
    from PIL import Image, ImageDraw, ImageFont, ImageSequence
    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:
    import winsound
    HAS_WINSOUND = True
except Exception:
    HAS_WINSOUND = False

APP_DIR = Path(__file__).resolve().parent
CFG_FILE = APP_DIR / "config.json"
ACCOUNTS_FILE = APP_DIR / "saved_accounts.json"
USED_FILE = APP_DIR / "used_videos.json"
USED_IMAGES_FILE = APP_DIR / "used_images.json"
IMAGE_META_FILE = APP_DIR / "image_meta.json"
GROWTH_STATE_FILE = APP_DIR / "growth_state.json"
DAILY_STATE_FILE = APP_DIR / "daily_state.json"
VIDEO_OUT_DIR = APP_DIR / "output"
CACHE_DIR = APP_DIR / "cache"
LIB_DIR = APP_DIR / "library"
IMG_DIR = APP_DIR / "images"
for d in (VIDEO_OUT_DIR, CACHE_DIR, LIB_DIR, IMG_DIR):
    d.mkdir(parents=True, exist_ok=True)

VERSION = "18.3"
FB_API_VERSION = "v19.0"
USER_AGENT = f"SocialSlap/{VERSION}"

BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

IMG_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff")

# Formats every target platform will actually accept. Anything else is converted.
IMAGE_FORMATS_OK = {
    "Facebook Page": {"jpg", "jpeg", "png", "gif", "webp"},
    "Bluesky": {"jpg", "jpeg", "png", "webp"},
    "Mastodon": {"jpg", "jpeg", "png", "webp", "gif"},
    "LinkedIn": {"jpg", "jpeg", "png", "gif"},
    "X / Twitter": {"jpg", "jpeg", "png", "gif", "webp"},
    "Threads": {"jpg", "jpeg", "png", "webp"},
    "Telegram": {"jpg", "jpeg", "png", "webp"},
}
# Formats the library itself is allowed to hold (Mastodon-safe superset).
LIBRARY_FORMATS = {"jpg", "jpeg", "png", "webp", "gif"}

PLATFORMS = ["Facebook Page", "Bluesky", "Mastodon", "LinkedIn", "X / Twitter",
             "Threads", "Telegram"]

PLATFORM_CREDS = {
    "Facebook Page": [("fb_page_id", "Page ID"), ("fb_page_token", "Page Access Token")],
    "Bluesky": [("bluesky_handle", "Handle / Email"), ("bluesky_app_password", "App Password")],
    "Mastodon": [("mastodon_instance", "Instance URL"), ("mastodon_token", "Access Token")],
    "LinkedIn": [("linkedin_person_urn", "Person URN"), ("linkedin_token", "Access Token")],
    "X / Twitter": [("x_api_key", "API Key"), ("x_api_secret", "API Secret"),
                    ("x_access_token", "Access Token"), ("x_access_secret", "Access Secret")],
    "Threads": [("threads_user_id", "Threads User ID"), ("threads_token", "Access Token")],
    "Telegram": [("telegram_bot_token", "Bot Token"), ("telegram_chat_id", "Chat ID")],
}

ALL_CRED_KEYS = [k for _f in PLATFORM_CREDS.values() for k, _ in _f]

# Platforms where the growth engine (like-back + AI thank-you) is implemented.
GROWTH_PLATFORMS = ("Bluesky", "Mastodon")

PLATFORM_LIMITS = {
    "Facebook Page": {"chars": 5000, "bytes": 1024 ** 3},
    "Bluesky":       {"chars": 300,  "bytes": 100 * 1024 * 1024},
    "Mastodon":      {"chars": 5000, "bytes": 38 * 1024 * 1024},
    "LinkedIn":      {"chars": 3000, "bytes": 100 * 1024 * 1024},
    "X / Twitter":   {"chars": 280,  "bytes": 500 * 1024 * 1024},
    "Threads":       {"chars": 500,  "bytes": 100 * 1024 * 1024},
    "Telegram":      {"chars": 4000, "bytes": 45 * 1024 * 1024},
}

# Per-platform image size ceilings, kept conservative.
IMAGE_MAX_BYTES = {
    "Facebook Page": 10 * 1024 * 1024,
    "Bluesky": 1 * 1024 * 1024,
    "Mastodon": 8 * 1024 * 1024,
    "LinkedIn": 8 * 1024 * 1024,
    "X / Twitter": 5 * 1024 * 1024,
    "Threads": 8 * 1024 * 1024,
    "Telegram": 10 * 1024 * 1024,
}

DAILY_LIMITS_DEFAULT = {
    "Facebook Page": 25, "Bluesky": 100, "Mastodon": 100,
    "LinkedIn": 10, "X / Twitter": 50, "Threads": 25, "Telegram": 30,
}

TARGET_LENGTHS = ["Auto", "10", "15", "20", "30", "45", "60", "75", "90",
                  "105", "120", "150", "180", "240", "300"]
DEFAULT_TARGET = "90"

ORIENTATIONS = ["9:16 Reel (1080x1920)", "9:16 Reel (720x1280)", "1:1 Square (1080x1080)"]

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv",
              ".m4v", ".ts", ".3gp", ".wmv", ".mpeg", ".mpg")

# Bluesky hard ceiling for the video service (3 minutes); keep one second of headroom.
BSKY_MAX_SECONDS = 179.0

# How much transcript text is kept as AI context.
TRANSCRIPT_MAX_CHARS = 1500

# How many images to pull automatically when the library runs dry.
AUTO_IMAGE_BATCH = 6

# Ask styles for the donation pitch.
DONATION_STYLES = ["Warm", "Witty", "Hype", "Direct"]
DEFAULT_DONATION_STYLE = "Warm"

# Offline fallbacks so a donation line never comes out empty.
DONATION_TEMPLATES = {
    "Warm": [
        "If this made your day a little better, you can buy me a coffee ☕ {url}",
        "This is free to enjoy — if you'd like to say thanks, there's a tip jar here 💛 {url}",
    ],
    "Witty": [
        "Liked this? My landlord likes it too. Tips welcome 💸 {url}",
        "Made you smile? That's free. Making the next one isn't 😅 {url}",
    ],
    "Hype": [
        "🔥 Want more of this? Fuel the next one → {url}",
        "This took hours. Your tip takes seconds ⚡ {url}",
    ],
    "Direct": [
        "Support the channel → {url}",
        "Tip jar → {url}",
    ],
}

# Meme-heavy subreddits used as a backstop source.
MEME_SUBS = ["memes", "dankmemes", "me_irl", "wholesomememes", "funny"]

# Hosts that never carry usable picture content in Google results.
GOOGLE_JUNK_HOSTS = (
    "gstatic.com/images/branding", "google.com/images/branding",
    "gstatic.com/ui/", "favicon", "logo", "sprite", "1x1", "pixel", "blank",
)
# Google image CDNs whose URLs legitimately carry no file extension.
THUMB_HOSTS = ("encrypted-tbn", "gstatic.com/images", "googleusercontent.com")

IMG_URL_RE = re.compile(r"\.(jpe?g|png|gif|webp)(\?|$)", re.I)

# Words that carry no topical meaning when judging caption/tag relevance.
STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that", "you", "your", "his",
    "her", "its", "our", "their", "are", "was", "were", "have", "has", "had",
    "will", "would", "can", "could", "should", "about", "into", "over", "under",
    "then", "than", "them", "they", "there", "here", "what", "when", "where",
    "which", "while", "just", "like", "make", "made", "very", "much", "more",
    "most", "some", "any", "all", "out", "off", "own", "too", "also", "been",
    "being", "does", "did", "doing", "how", "why", "who", "new", "now", "one",
    "two", "get", "got", "watch", "video", "official", "full", "best", "top",
    "going", "gonna", "yeah", "okay", "well", "right", "know", "think", "want",
    "look", "come", "here", "say", "said", "says", "really", "actually",
}

# Description lines that are housekeeping, not content.
DESC_NOISE_PREFIXES = (
    "subscribe", "follow", "buy", "stream", "download", "listen", "pre-order",
    "preorder", "available now", "out now", "credits", "credit", "shot by",
    "edited by", "produced by", "directed by", "mixed by", "mastered by",
    "join", "support", "patreon", "merch", "tour", "tickets", "spotify",
    "apple music", "instagram", "tiktok", "facebook", "twitter", "website",
)

# System alert sounds tried in order for the post ding.
SOUND_FILES = (
    "/usr/share/sounds/freedesktop/stereo/complete.oga",
    "/usr/share/sounds/freedesktop/stereo/bell.oga",
    "/usr/share/sounds/freedesktop/stereo/message.oga",
    "/usr/share/sounds/gnome/default/alerts/glass.ogg",
    "/usr/share/sounds/sound-icons/prompt.wav",
    "/usr/share/sounds/alsa/Front_Center.wav",
    "/System/Library/Sounds/Glass.aiff",
    "/System/Library/Sounds/Ping.aiff",
    "/System/Library/Sounds/Tink.aiff",
)

# ---- EXPANDED QUERY POOLS (12 categories) --------------------------------
TRENDING_TOPIC_POOLS = [
    ["viral shorts compilation", "trending reels 2026", "must watch viral clip",
     "satisfying video compilation", "unexpected moment caught on camera",
     "tiktok trend compilation", "fails caught on camera", "amazing talent showcase",
     "best viral moments this week", "shocking caught on tape"],
    ["AI technology demo", "new gadget review", "future tech showcase",
     "robot demonstration", "smartphone camera test", "PC build timelapse",
     "coding timelapse", "VR gameplay", "drone tech review", "smart home setup"],
    ["amazing nature 4k", "drone footage 4k", "extreme weather footage",
     "wildlife encounter", "hidden travel destination", "underwater footage",
     "timelapse nature", "national park aerial", "mountain sunrise timelapse",
     "desert landscape aerial"],
    ["insane sports play", "last second winner", "extreme sports compilation",
     "gym transformation", "martial arts knockout", "basketball trick shot",
     "football skills", "olympic moment", "skateboarding trick", "surfing big wave"],
    ["street food sizzle", "cooking hacks compilation", "giant food challenge",
     "dessert decoration", "restaurant kitchen tour", "spicy food challenge",
     "food art compilation", "bbq timelapse", "pasta making", "sushi master"],
    ["dance challenge viral", "street performance amazing", "music cover live",
     "drum solo", "piano cover popular", "choir performance", "beatbox battle",
     "orchestra flash mob", "guitar solo", "violin cover"],
    ["game trailer reaction", "speedrun world record", "funny gaming moments",
     "boss fight no damage", "minecraft build timelapse", "esports clutch",
     "retro game glitch", "indie game trailer", "game glitch speedrun",
     "multiplayer funny moments"],
    ["satisfying restoration", "DIY life hack compilation", "oddly satisfying video",
     "power washing satisfying", "hydraulic press video", "kinetic sand cutting",
     "soap cutting asmr", "glass blowing", "woodworking timelapse", "pottery making"],
    ["space discovery 2026", "physics experiment", "chemistry reaction",
     "microscope footage", "deep sea creature", "volcano eruption footage",
     "aurora timelapse", "rocket launch", "satellite footage", "solar eclipse"],
    ["funny pet compilation", "dog reaction funny", "cat jumpscare",
     "animal rescue story", "baby animal cute", "parrot talking",
     "funny animal moment", "pet caught being smart", "puppy training",
     "cat vs cucumber"],
    ["car review 2026", "electric car test drive", "supercar sound",
     "offroad adventure", "motorcycle ride", "car restoration timelapse",
     "race car launch", "classic car rebuild"],
    ["fashion haul 2026", "outfit transformation", "makeup tutorial",
     "street style lookbook", "sneaker unboxing", "hair transformation",
     "cosplay reveal", "runway walk"],
]

ALL_QUERY_POOL = [q for pool in TRENDING_TOPIC_POOLS for q in pool]

DEFAULT_QUERIES = ALL_QUERY_POOL[:20]

FALLBACK_VIDEOS = [
    ("aqz-KE-bpKQ", "Big Buck Bunny"), ("LXb3EKWsInQ", "Costa Rica in 4K"),
    ("ScMzIvxBSi4", "Sintel Trailer"), ("1La4QzGeaaQ", "Tears of Steel"),
    ("R6MlUcmOul8", "Elephants Dream"), ("WhWc3b3KhnY", "Spring"),
    ("Y-rmzh0PI3c", "Coffee Run"),
]

PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks", "https://pipedapi.adminforge.de",
    "https://api.piped.yt", "https://pipedapi.drgns.space",
    "https://pipedapi.leptons.xyz",
]

INVIDIOUS_INSTANCES = [
    "https://inv.nadeko.net", "https://yewtu.be",
    "https://invidious.nerdvpn.de", "https://iv.melmac.space",
    "https://invidious.privacyredirect.com", "https://vid.puffyan.us",
    "https://invidious.lunar.icu",
]

LANG_NAMES = {"English": "en", "Español": "es", "Français": "fr",
              "Deutsch": "de", "Português": "pt", "日本語": "ja"}
LANG_ORDER = ["English", "Español", "Français", "Deutsch", "Português", "日本語"]

LANG_STRINGS = {
    "en": {
        "app_title": "👑 SOCIALSLAP v18.3 – AUTO + GROWTH + TEXT + IMAGES",
        "donate": "☕ Donate",
        "panel_platform": "🌐 PLATFORM & CREDENTIALS",
        "panel_ai": "🧠 AI ENGINE",
        "panel_campaign": "♻️ CAMPAIGN & REEL SETTINGS",
        "panel_search": "🔍 AI SEARCH QUERIES",
        "panel_activity": "📡 AUTO-POSTER CONTROL",
        "panel_money": "💰 MONEY & GROWTH",
        "tab_composer": "🎞️ Composer", "tab_library": "📚 Library",
        "tab_autoposter": "📡 Auto-Poster", "tab_log": "📜 Log",
        "tab_accounts": "👤 Accounts", "tab_themes": "🎨 Themes",
        "tab_daily": "⏱️ Daily Limits", "tab_money": "💰 Money",
        "lbl_provider": "Provider:", "lbl_base_url": "Base URL:",
        "lbl_api_key": "API Key:", "lbl_model": "Model:",
        "lbl_list_models": "🔍 Models",
        "lbl_topic": "Topic (blank → from video / AI):",
        "lbl_heading": "Heading (blank → from video / AI):",
        "lbl_hashtags": "Tags:", "lbl_target": "Length (sec):",
        "lbl_orientation": "Format:", "lbl_interval": "Posts / hr:",
        "lbl_news_url": "News URL:", "lbl_video_url": "Video URL:",
        "lbl_manual_query": "Manual query:",
        "lbl_account_name": "Account name:",
        "lbl_instructions": "Extra AI instructions:",
        "lbl_post_text": "Caption (blank → AI writes one):",
        "lbl_queries": "One query per line:",
        "lbl_images": "Images / memes (never reused):",
        "lbl_image_query": "Google Images search:",
        "lbl_donation_url": "Donation URL:",
        "lbl_donation_style": "Ask style:",
        "lbl_growth_interval": "Check every (min):",
        "lbl_growth_cap": "Max DMs / day:",
        "chk_match_video": "🎬 Match text to video",
        "chk_overlay": "🅰️ Text on video",
        "chk_use_topic": "🎯 Use topic",
        "chk_use_heading": "📝 Use heading",
        "chk_video_url": "🎥 Video URL in caption",
        "chk_news_url": "📰 News URL in caption",
        "chk_auto_hashtags": "🏷️ AI hashtags",
        "chk_recreate": "♻️ Recreate reel",
        "chk_verify": "✅ Verify posts",
        "chk_retry": "🔁 Retry on fail",
        "chk_force": "⚡ Force re-render",
        "chk_rotate": "🔀 Rotate queries",
        "chk_auto_queries": "🧠 Auto-refresh queries",
        "chk_multipost_accounts": "👥 Post to ALL saved accounts",
        "chk_send_image": "📷 Post image / meme",
        "chk_text_only": "✍️ Text only (no media)",
        "chk_donation_in_post": "💸 Add donation ask to posts",
        "chk_auto_likeback": "❤️ Like back everyone who liked me",
        "chk_ai_thanks": "✉️ AI thank-you DM with donation link",
        "btn_post_now": "🚀 POST NOW", "btn_post_all": "🚀 POST TO ALL",
        "btn_start": "▶ START AUTO-POSTER", "btn_stop": "⏹ STOP",
        "btn_fetch": "🔥 Fetch trending", "btn_render": "♻️ Render reel",
        "btn_search": "🔍 Search", "btn_test_post": "🧪 Test real post",
        "btn_add_lib": "➕ Add", "btn_pick_video": "📂 Pick",
        "btn_clear_lib": "🗑️ Clear", "btn_clear_log": "🧹 Clear",
        "btn_copy_log": "📋 Copy", "btn_save_account": "💾 Save",
        "btn_delete_account": "🗑️ Delete", "btn_load_account": "📥 Load",
        "btn_test": "🧪 Test", "btn_add_hashtags": "🏷️ Tags",
        "btn_ai_caption": "✍️ Caption", "btn_polish": "💎 Polish",
        "btn_clear_caption": "🧹 Clear", "btn_fetch_news": "📰 Fetch",
        "btn_open_out": "📂 Output", "btn_clear_used": "🧹 Reset used",
        "btn_save_queries": "💾 Save", "btn_ai_queries": "🧠 AI queries",
        "btn_clear_queries": "🧹 Clear", "btn_ai_topic": "🎯 AI topic",
        "btn_reset_daily": "🔄 Reset All Daily Counts",
        "btn_add_images": "➕ Add images", "btn_clear_images": "🗑️ Clear images",
        "btn_reset_used_images": "🧹 Reset used images",
        "btn_find_images": "🔍 Find",
        "btn_growth_start": "▶ Start growth engine",
        "btn_growth_stop": "⏹ Stop",
        "btn_growth_scan": "🔍 Scan likers now",
        "btn_growth_dry": "🧪 Dry run",
        "status_ready": "Ready — hit POST NOW or START AUTO-POSTER",
        "msg_no_creds": "Missing credentials:", "msg_no_video": "No video available.",
        "msg_busy": "A cycle is already running.", "msg_render_reuse": "Reusing render.",
        "msg_failed": "{plat} failed: {err}", "msg_posted": "Posted to {plat}.",
        "msg_safe": "Safe upload ({w}x{h}, 30fps).", "msg_used_reset": "Used list cleared.",
        "help_text": (
            "Auto-Poster flow:\n"
            "1. Click POST NOW or START AUTO-POSTER.\n"
            "2. Blank topic/heading/caption → AI writes them for you.\n"
            "3. The clip's title, description and caption track feed the AI.\n"
            "4. Tick 'Video URL in caption' / 'News URL in caption' to append URLs.\n"
            "5. The video URL always follows the clip that is actually posted.\n"
            "6. Reel defaults to 1:30 — change Length dropdown or Custom sec field.\n"
            "7. Untick 'Text on video' to post clips with no burned-in overlay.\n"
            "8. Tick 'Post to ALL saved accounts' to fan out to every saved account.\n"
            "9. Every video is de-duplicated by path + content MD5 + YouTube ID.\n"
            "10. Daily Limits tab shows live countdown per platform until usable again.\n"
            "11. Manual query field lets you search directly; AI kicks in if no results.\n"
            "12. 'Test real post' sends an actual text post to verify connectivity.\n"
            "13. Any video format works — auto-transcoded to MP4/H.264 for upload.\n"
            "14. Untick 'Use topic' / 'Use heading' to leave that field out entirely.\n"
            "15. 'Match text to video' keeps caption and hashtags on the clip's topic.\n"
            "16. A ding plays every time a post goes out successfully.\n"
            "17. 'Post image / meme' swaps the video for a picture the AI writes for.\n"
            "18. Images are fingerprinted — the same picture is never sent twice.\n"
            "19. The growth engine likes back and thanks new likers with your link.\n"
            "20. 'Text only' posts pure AI copy — no video, no image, no download.\n"
            "21. 'Find' pulls pictures from Google Images into the images/ folder.\n"
            "22. Image mode auto-fetches a batch when the library runs dry.\n"
            "23. Every found picture gets its own AI title and caption automatically."
        ),
    },
}
for _k in LANG_ORDER:
    _code = LANG_NAMES[_k]
    if _code not in LANG_STRINGS:
        LANG_STRINGS[_code] = LANG_STRINGS["en"]

BADASS_THEMES = {
    "👑 Royal Gold & Obsidian": {
        "bg": "#000000", "panel": "#080808", "card": "#12100a",
        "accent": "#ffd700", "accent2": "#c9a227",
        "fg": "#ffd700", "muted": "#a89050",
        "input_bg": "#000000", "input_fg": "#ffd700", "select": "#ffd700",
        "btn_bg": "#d4af37", "btn_fg": "#000000",
        "btn2_bg": "#8e44ad", "btn2_fg": "#ffffff",
        "success": "#ffd700", "success_fg": "#000000",
        "danger": "#e63946", "danger_fg": "#ffffff", "border": "#ffd700",
    },
    "⚡ Electric Plasma": {
        "bg": "#000000", "panel": "#04101f", "card": "#0a2148",
        "accent": "#00d4ff", "accent2": "#39ff14",
        "fg": "#e8f7ff", "muted": "#7fb4ff",
        "input_bg": "#000000", "input_fg": "#00d4ff", "select": "#00d4ff",
        "btn_bg": "#00d4ff", "btn_fg": "#001018",
        "btn2_bg": "#39ff14", "btn2_fg": "#001a05",
        "success": "#39ff14", "success_fg": "#001a05",
        "danger": "#ff3860", "danger_fg": "#ffffff", "border": "#00d4ff",
    },
    "🔥 Inferno": {
        "bg": "#000000", "panel": "#140600", "card": "#2a0d00",
        "accent": "#ff6b00", "accent2": "#ffd000",
        "fg": "#ffe8d1", "muted": "#c98a55",
        "input_bg": "#000000", "input_fg": "#ffb000", "select": "#ff6b00",
        "btn_bg": "#ff6b00", "btn_fg": "#1a0800",
        "btn2_bg": "#ffd000", "btn2_fg": "#1a0800",
        "success": "#ffd000", "success_fg": "#1a0800",
        "danger": "#dc143c", "danger_fg": "#ffffff", "border": "#ff4500",
    },
    "🌊 Deep Abyss": {
        "bg": "#000000", "panel": "#021018", "card": "#04202e",
        "accent": "#12c2e9", "accent2": "#c471ed",
        "fg": "#d8f4ff", "muted": "#5fa8c4",
        "input_bg": "#000000", "input_fg": "#12c2e9", "select": "#12c2e9",
        "btn_bg": "#12c2e9", "btn_fg": "#001018",
        "btn2_bg": "#c471ed", "btn2_fg": "#100018",
        "success": "#2ee6a8", "success_fg": "#001a10",
        "danger": "#f6465d", "danger_fg": "#ffffff", "border": "#12c2e9",
    },
    "🌸 Sakura Night": {
        "bg": "#000000", "panel": "#150510", "card": "#2a0d1e",
        "accent": "#ff4d94", "accent2": "#c471ed",
        "fg": "#ffe3ef", "muted": "#c98aa8",
        "input_bg": "#000000", "input_fg": "#ff8ab8", "select": "#ff4d94",
        "btn_bg": "#ff4d94", "btn_fg": "#1a0010",
        "btn2_bg": "#c471ed", "btn2_fg": "#100018",
        "success": "#2ee6a8", "success_fg": "#001a10",
        "danger": "#f6465d", "danger_fg": "#ffffff", "border": "#ff4d94",
    },
    "🌙 Neon Violet": {
        "bg": "#000000", "panel": "#0d0518", "card": "#1d0a33",
        "accent": "#a04df5", "accent2": "#ff2a85",
        "fg": "#efe0ff", "muted": "#a17fc4",
        "input_bg": "#000000", "input_fg": "#c48aff", "select": "#a04df5",
        "btn_bg": "#a04df5", "btn_fg": "#0a0014",
        "btn2_bg": "#ff2a85", "btn2_fg": "#ffffff",
        "success": "#00f5d4", "success_fg": "#001a16",
        "danger": "#ff4d6d", "danger_fg": "#ffffff", "border": "#a04df5",
    },
}
DEFAULT_THEME = "👑 Royal Gold & Obsidian"

AI_PROVIDERS = ["Ollama (native)", "OpenAI", "Groq", "OpenRouter",
                "Anthropic", "Google Gemini", "Custom OpenAI-compatible"]
AI_DEFAULT_BASE = {
    "Ollama (native)": "http://127.0.0.1:11434",
    "OpenAI": "https://api.openai.com/v1",
    "Groq": "https://api.groq.com/openai/v1",
    "OpenRouter": "https://openrouter.ai/api/v1",
    "Anthropic": "https://api.anthropic.com/v1",
    "Google Gemini": "https://generativelanguage.googleapis.com",
    "Custom OpenAI-compatible": "http://127.0.0.1:8000/v1",
}
AI_MODELS = {
    "Ollama (native)": ["llama3.1", "llama3.2", "llama3.2:3b", "llama3.2:1b",
                        "mistral", "qwen2.5", "phi3"],
    "OpenAI": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
    "Groq": ["llama-3.1-70b-versatile", "mixtral-8x7b-32768"],
    "OpenRouter": ["meta-llama/llama-3.1-70b-instruct"],
    "Anthropic": ["claude-3-5-sonnet-latest", "claude-3-5-haiku-latest"],
    "Google Gemini": ["gemini-1.5-pro", "gemini-1.5-flash"],
    "Custom OpenAI-compatible": ["default"],
}

DONATE_URL = "https://buy.stripe.com/9B64gz2sAffF1w2dyO4ko02"

# Bluesky chat proxy header for convo calls.
BSKY_CHAT_PROXY = "did:web:api.bsky.chat#bsky_chat"


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------
def hex_mix(a, b, t):
    t = max(0.0, min(1.0, t))
    try:
        a = a.lstrip("#"); b = b.lstrip("#")
        ca = tuple(int(a[i:i + 2], 16) for i in (0, 2, 4))
        cb = tuple(int(b[i:i + 2], 16) for i in (0, 2, 4))
        return "#%02x%02x%02x" % tuple(int(ca[i] + (cb[i] - ca[i]) * t) for i in range(3))
    except Exception:
        return a


def file_md5(path, chunk=1 << 20):
    h = hashlib.md5()
    try:
        with open(path, "rb") as fh:
            while True:
                block = fh.read(chunk)
                if not block:
                    break
                h.update(block)
        return h.hexdigest()
    except Exception:
        return "0"


def bytes_md5(data):
    try:
        return hashlib.md5(data).hexdigest()
    except Exception:
        return "0"


def file_sig(path):
    try:
        st = os.stat(path)
        return f"{st.st_size}_{int(st.st_mtime)}"
    except Exception:
        return "0_0"


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def save_json(path, data, private=False):
    tmp = str(path) + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        if private:
            os.chmod(path, 0o600)
    except Exception:
        pass


def norm_base(url):
    return (url or "").strip().rstrip("/")


def clip_text(text, limit):
    text = (text or "").strip()
    return text if len(text) <= limit else text[:max(0, limit - 1)].rstrip() + "…"


def pick_js_runtime():
    for rt in ("deno", "node", "bun"):
        path = shutil.which(rt)
        if path:
            return rt, path
    return None, None


def extract_youtube_id(url):
    if not url:
        return None
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([\w-]{6,20})", url)
    return m.group(1) if m else None


def youtube_id_from_path(path):
    if not path:
        return None
    m = re.search(r"(?:^|[/\\])src_([\w-]{6,20})\.", str(path))
    return m.group(1) if m else None


def looks_like_video_id(value):
    return bool(value and re.fullmatch(r"[\w-]{6,20}", str(value)))


def fmt_countdown(secs):
    secs = max(0, int(secs))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h >= 1:
        return f"{h}h {m:02d}m {s:02d}s"
    if m >= 1:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def _today_key():
    return datetime.now().strftime("%Y-%m-%d")


def _next_reset_seconds():
    now = datetime.now()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(0.0, (tomorrow - now).total_seconds())


def _next_reset_time():
    now = datetime.now()
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _pick_fresh_queries(n=6):
    """
    Pick n random queries ACROSS ALL CATEGORIES — different every call.
    Guarantees at least one query from n randomly chosen categories,
    then fills the rest from the full pool.
    """
    out = []
    seen = set()

    cats = random.sample(TRENDING_TOPIC_POOLS, k=min(n, len(TRENDING_TOPIC_POOLS)))
    for cat in cats:
        for q in random.sample(cat, k=len(cat)):
            key = q.lower()
            if key not in seen:
                seen.add(key)
                out.append(q)
                break

    remaining = [q for q in ALL_QUERY_POOL if q.lower() not in seen]
    random.shuffle(remaining)
    for q in remaining:
        if len(out) >= n:
            break
        out.append(q)
        seen.add(q.lower())

    random.shuffle(out)
    return out[:n]


def _pick_random_category_query():
    cat = random.choice(TRENDING_TOPIC_POOLS)
    return random.choice(cat)


def strip_html(text):
    return re.sub(r"(?s)<[^>]+>", " ", text or "")


def image_keywords(path):
    """Filename → readable keywords, used when vision is unavailable."""
    stem = Path(path).stem
    stem = re.sub(r"[_\-\.]+", " ", stem)
    stem = re.sub(r"\b(\d{2,}|img|image|photo|pic|dsc|screenshot|final|copy|"
                  r"tumblr|reddit|download|large|small|google|gimg|placeholder)\b",
                  " ", stem, flags=re.I)
    stem = re.sub(r"[^\w\s]", " ", stem)
    words = [w for w in stem.split() if len(w) > 1]
    return " ".join(words).strip()


def image_title_from_keywords(kw):
    kw = (kw or "").strip()
    if not kw:
        return "Fresh Drop"
    return " ".join(w.capitalize() for w in kw.split()[:7])


def safe_filename(url, fallback="image"):
    """Derive a clean, extension-bearing filename from a URL."""
    try:
        base = os.path.basename(urlparse(url).path)
    except Exception:
        base = ""
    base = re.sub(r"[^\w\.\-]", "_", base).strip("._")
    if not base or "." not in base:
        base = f"{fallback}_{int(time.time())}_{random.randint(1000, 9999)}.jpg"
    return base[:80]


def decode_google_url(raw):
    """Undo Google's JSON/HTML escaping on a scraped URL."""
    u = (raw or "")
    u = u.replace("\\/", "/")
    u = u.replace("\\u003d", "=").replace("\\u0026", "&")
    u = u.replace("\\u0025", "%").replace("\\u003f", "?")
    u = htmllib.unescape(u)
    return u.strip().strip('",')


# ---------------------------------------------------------------------------
# DAILY STATE TRACKER
# ---------------------------------------------------------------------------
class DailyState:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = load_json(DAILY_STATE_FILE,
                              {"date": _today_key(), "counts": {}, "limits": {}})
        self._rollover_if_needed()

    def _rollover_if_needed(self):
        today = _today_key()
        if self.data.get("date") != today:
            self.data["date"] = today
            self.data["counts"] = {}
            self._save_locked()
            return True
        return False

    def _save_locked(self):
        save_json(DAILY_STATE_FILE, self.data)

    def get_limit(self, platform):
        with self.lock:
            lim = self.data.get("limits", {}).get(platform)
            if lim is None:
                lim = DAILY_LIMITS_DEFAULT.get(platform, 50)
            return int(lim)

    def set_limit(self, platform, limit):
        with self.lock:
            self.data.setdefault("limits", {})[platform] = max(1, int(limit))
            self._save_locked()

    def get_count(self, platform):
        with self.lock:
            self._rollover_if_needed()
            return int(self.data.get("counts", {}).get(platform, 0))

    def record_post(self, platform):
        with self.lock:
            self._rollover_if_needed()
            cur = int(self.data.get("counts", {}).get(platform, 0))
            self.data.setdefault("counts", {})[platform] = cur + 1
            self._save_locked()

    def can_post(self, platform):
        with self.lock:
            self._rollover_if_needed()
            count = int(self.data.get("counts", {}).get(platform, 0))
            limit = int(self.data.get("limits", {}).get(
                platform, DAILY_LIMITS_DEFAULT.get(platform, 50)))
            if count < limit:
                return True, 0.0, count, limit
            return False, _next_reset_seconds(), count, limit

    def force_rollover_check(self):
        with self.lock:
            return self._rollover_if_needed()

    def reset_all_counts(self):
        with self.lock:
            self.data["counts"] = {}
            self.data["date"] = _today_key()
            self._save_locked()


# ---------------------------------------------------------------------------
# GROWTH STATE (who we already liked / thanked)
# ---------------------------------------------------------------------------
class GrowthState:
    """
    Permanent ledger so a liker is liked back and thanked exactly once.
    Entries older than 120 days are pruned.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.data = load_json(GROWTH_STATE_FILE,
                              {"liked": {}, "dmed": {}, "dm_date": _today_key(),
                               "dm_today": 0})
        self._prune()

    def _prune(self):
        cutoff = time.time() - 120 * 86400
        with self.lock:
            for bucket in ("liked", "dmed"):
                store = self.data.get(bucket) or {}
                self.data[bucket] = {k: v for k, v in store.items()
                                     if isinstance(v, (int, float)) and v > cutoff}

    def _save_locked(self):
        save_json(GROWTH_STATE_FILE, self.data)

    def _roll_dm_day(self):
        today = _today_key()
        if self.data.get("dm_date") != today:
            self.data["dm_date"] = today
            self.data["dm_today"] = 0

    def already_liked(self, key):
        with self.lock:
            return key in (self.data.get("liked") or {})

    def mark_liked(self, key):
        with self.lock:
            self.data.setdefault("liked", {})[key] = time.time()
            self._save_locked()

    def already_dmed(self, key):
        with self.lock:
            return key in (self.data.get("dmed") or {})

    def mark_dmed(self, key):
        with self.lock:
            self.data.setdefault("dmed", {})[key] = time.time()
            self._roll_dm_day()
            self.data["dm_today"] = int(self.data.get("dm_today", 0)) + 1
            self._save_locked()

    def dm_budget_left(self, cap):
        with self.lock:
            self._roll_dm_day()
            return max(0, int(cap) - int(self.data.get("dm_today", 0)))

    def stats(self):
        with self.lock:
            return len(self.data.get("liked") or {}), len(self.data.get("dmed") or {})

    def reset(self):
        with self.lock:
            self.data = {"liked": {}, "dmed": {}, "dm_date": _today_key(),
                         "dm_today": 0}
            self._save_locked()


# ---------------------------------------------------------------------------
# FFMPEG COMPATIBILITY
# ---------------------------------------------------------------------------
_FFMPEG_SYNC_ARGS = None


def ffmpeg_sync_args():
    global _FFMPEG_SYNC_ARGS
    if _FFMPEG_SYNC_ARGS is not None:
        return _FFMPEG_SYNC_ARGS
    major = 99
    try:
        p = subprocess.run(["ffmpeg", "-version"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        txt = (p.stdout or b"").decode(errors="ignore")
        m = re.search(r"ffmpeg version n?(\d+)\.", txt)
        if m:
            major = int(m.group(1))
    except Exception:
        pass
    _FFMPEG_SYNC_ARGS = ["-fps_mode", "cfr"] if major >= 5 else ["-vsync", "cfr"]
    return _FFMPEG_SYNC_ARGS


# ---------------------------------------------------------------------------
# POST DING
# ---------------------------------------------------------------------------
def play_ding(freq=1180, dur=170):
    """
    Audible confirmation for a successful post. Tries, in order:
    winsound (Windows), system sound players with a known alert file,
    ffplay with a synthesised tone, then the terminal bell.
    """
    if HAS_WINSOUND:
        try:
            winsound.Beep(freq, dur)
            return
        except Exception:
            pass
        try:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return
        except Exception:
            pass

    devnull = subprocess.DEVNULL
    players = (("paplay", ()), ("pw-play", ()), ("aplay", ()), ("afplay", ()))
    for name, extra in players:
        exe = shutil.which(name)
        if not exe:
            continue
        for snd in SOUND_FILES:
            if not os.path.isfile(snd):
                continue
            try:
                subprocess.run([exe, *extra, snd], stdout=devnull,
                               stderr=devnull, timeout=5)
                return
            except Exception:
                continue

    ffplay = shutil.which("ffplay")
    if ffplay:
        try:
            subprocess.run(
                [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet",
                 "-f", "lavfi", "-i",
                 f"sine=frequency={freq}:duration={dur / 1000.0}"],
                stdout=devnull, stderr=devnull, timeout=6)
            return
        except Exception:
            pass

    try:
        sys.stdout.write("\a")
        sys.stdout.flush()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# ANIMATED BACKGROUND
# ---------------------------------------------------------------------------
class AnimatedBackground(tk.Canvas):
    def __init__(self, parent, app):
        super().__init__(parent, highlightthickness=0, bd=0)
        self.app = app
        self.parts = []
        self._running = True
        self._scan_y = 0
        self._scan_id = self.create_line(0, 0, 0, 0)
        self.bind("<Configure>", self._rebuild)
        self.after(400, self._animate)

    def _rebuild(self, _evt=None):
        if not self._running:
            return
        try:
            c = self.app.theme()
            self.configure(bg=c["bg"])
            self.delete("dot")
            self.parts.clear()
            w = max(1, self.winfo_width())
            h = max(1, self.winfo_height())
            for _ in range(22):
                r = random.randint(1, 3)
                x, y = random.uniform(0, w), random.uniform(0, h)
                pid = self.create_oval(x - r, y - r, x + r, y + r,
                                       outline=c["accent"], fill=c["accent"], tags="dot")
                self.parts.append({"id": pid, "x": x, "y": y,
                                   "dx": random.uniform(-0.5, 0.5),
                                   "dy": random.uniform(-0.5, 0.5),
                                   "r": r, "hue": random.random()})
        except Exception:
            pass

    def _animate(self):
        if not self._running:
            return
        try:
            c = self.app.theme()
            w = max(1, self.winfo_width())
            h = max(1, self.winfo_height())
            t = time.time()
            for p in self.parts:
                p["x"] += p["dx"]
                p["y"] += p["dy"]
                if p["x"] < 0 or p["x"] > w:
                    p["dx"] = -p["dx"]
                if p["y"] < 0 or p["y"] > h:
                    p["dy"] = -p["dy"]
                r = p["r"]
                self.coords(p["id"], p["x"] - r, p["y"] - r, p["x"] + r, p["y"] + r)
                pulse = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(t * 1.8 + p["hue"] * 6.28))
                col = hex_mix(c["bg"], c["accent"], pulse * 0.9)
                self.itemconfigure(p["id"], fill=col, outline=col)
            self._scan_y = (self._scan_y + 2.5) % max(1, h)
            self.coords(self._scan_id, 0, self._scan_y, w, self._scan_y)
            self.itemconfigure(self._scan_id, fill=hex_mix(c["bg"], c["accent"], 0.35))
        except Exception:
            pass
        self.after(33, self._animate)

    def stop(self):
        self._running = False


# ---------------------------------------------------------------------------
# SCROLLABLE FRAME / NEON PANEL
# ---------------------------------------------------------------------------
class ScrollableFrame(tk.Frame):
    def __init__(self, parent, app, **kwargs):
        super().__init__(parent, **kwargs)
        self.app = app
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_inner(self, _e=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except Exception:
            pass

    def _on_canvas(self, event):
        try:
            self.canvas.itemconfigure(self._win, width=event.width)
        except Exception:
            pass

    def _bind_wheel(self, _e=None):
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", self._on_wheel)
        self.canvas.bind_all("<Button-5>", self._on_wheel)

    def _unbind_wheel(self, _e=None):
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event):
        try:
            if getattr(event, "num", None) == 4:
                self.canvas.yview_scroll(-2, "units")
            elif getattr(event, "num", None) == 5:
                self.canvas.yview_scroll(2, "units")
            else:
                delta = -1 if event.delta > 0 else 1
                self.canvas.yview_scroll(delta * 2, "units")
        except Exception:
            pass


class NeonPanel(tk.Frame):
    def __init__(self, parent, key, app, **kwargs):
        super().__init__(parent, **kwargs)
        self.app = app
        self.i18n_key = key
        self.configure(highlightthickness=1)
        self.header = tk.Label(self, text=app._t(key), anchor="w",
                               font=(app.font_family, 9, "bold"), padx=8, pady=3)
        self.header.pack(fill="x", side="top")
        self.body = tk.Frame(self)
        self.body.pack(fill="both", expand=True, padx=6, pady=4)

    def apply_theme(self, c):
        self.configure(bg=c["panel"], highlightbackground=c["border"],
                       highlightcolor=c["border"])
        self.header.configure(bg=c["accent"], fg=c["bg"])
        self.body.configure(bg=c["panel"])


# ===========================================================================
# MAIN APP
# ===========================================================================
class SocialSlapApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"👑 SocialSlap v{VERSION} – Auto + Growth + Text + Images")
        self.geometry("1480x940")
        self.minsize(1180, 780)

        self.font_family = "Helvetica"
        self._detect_font()

        self.cfg = load_json(CFG_FILE, {})
        self.accounts = load_json(ACCOUNTS_FILE, {})
        self.used = set(load_json(USED_FILE, []))
        self.used_images = set(load_json(USED_IMAGES_FILE, []))
        self.image_meta = load_json(IMAGE_META_FILE, {}) or {}
        self.library = []
        self.images = []
        self._scan_library()
        self._scan_images()

        self.current_theme = self.cfg.get("current_theme", DEFAULT_THEME)
        if self.current_theme not in BADASS_THEMES:
            self.current_theme = DEFAULT_THEME

        self.daily_state = DailyState()
        self.growth_state = GrowthState()
        self.session_stats = {"used_skipped": 0, "posted": 0, "failed": 0,
                              "videos_seen": 0, "images_skipped": 0,
                              "images_found": 0}

        self._closing = False
        self._cfg_lock = threading.Lock()
        self._rotation_lock = threading.Lock()
        self._image_lock = threading.Lock()
        self._imgmeta_lock = threading.Lock()
        self._internet_lock = threading.Lock()
        self._render_lock = threading.Lock()
        self._in_flight_lock = threading.Lock()
        self._meta_lock = threading.Lock()
        self._in_flight = set()
        self._media_busy = threading.Event()
        self._cycle_busy = threading.Event()
        self._growth_busy = threading.Event()
        self._imgsearch_busy = threading.Event()
        self._donation_lock = threading.Lock()
        self._donation_cache = {}
        self.stop_event = threading.Event()
        self.scheduler_thread = None
        self.scheduler_running = False
        self.growth_thread = None
        self.growth_running = False
        self.growth_stop = threading.Event()
        self._preview_job = None
        self._title_pulse = 0.0
        self._snapshot_job = None
        self._daily_timer_job = None
        self._i18n = []
        self._i18n_tabs = []
        self._provider_prev = None
        self._working_invidious = None
        self._working_piped = None
        self._query_refresh_thread = None
        self.video_meta = {}
        self._growth_actions = 0

        self._build_vars()
        self._configure_ttk_base()
        self._build_ui()
        self._on_provider_change(force_defaults=True)
        self._on_platform_change()
        self.apply_badass_theme(self.current_theme)
        self._update_rate_label()
        self._refresh_accounts()
        self._start_title_pulse()
        self._schedule_snapshot()
        self._start_daily_timer()
        self._update_stats_ui()
        self._update_growth_stats()
        self.status_var.set(self._t("status_ready"))
        self._log("👑 SocialSlap v18.3 ready — image auto-fetch repaired.")
        self._check_tooling()
        self._start_query_refresher()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_queries_on_launch()
        self._sync_topic_heading_state()
        self._bind_video_source(self.video_path.get(), self.video_url.get())

    # -----------------------------------------------------------------------
    # TOOLING / FONT / THEME / I18N
    # -----------------------------------------------------------------------
    def _check_tooling(self):
        if not self._has_ffmpeg():
            self._log("❌ FFmpeg/ffprobe not found — sudo apt install ffmpeg")
        else:
            self._log(f"🔧 ffmpeg sync flag: {' '.join(ffmpeg_sync_args())}")
        if not HAS_PIL:
            self._log("❌ Pillow missing — pip install pillow (image work disabled)")
        if not requests:
            self._log("❌ requests missing — pip install requests")
        if not shutil.which("yt-dlp"):
            self._log("⚠️ yt-dlp not found (direct Invidious/Piped still works)")
        else:
            try:
                p = subprocess.run(["yt-dlp", "--version"], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=10)
                ver = (p.stdout or b"").decode(errors="ignore").strip()
                self._log(f"🔧 yt-dlp {ver}")
            except Exception:
                pass
        rt, _ = pick_js_runtime()
        if rt:
            self._log(f"🔧 JS runtime: {rt}")
        self._log(f"🔔 Post ding: {'winsound' if HAS_WINSOUND else 'system player'}")
        self._log(f"🖼️ Image library: {len(self.images)} file(s) in {IMG_DIR.name}/")

    def _detect_font(self):
        for f in ("Segoe UI", "DejaVu Sans", "Helvetica Neue", "Arial"):
            try:
                tkfont.Font(family=f, size=9)
                self.font_family = f
                return
            except Exception:
                pass

    def theme(self):
        return BADASS_THEMES.get(self.current_theme, BADASS_THEMES[DEFAULT_THEME])

    def _t(self, key, **kw):
        lang = LANG_NAMES.get(self.language.get() if hasattr(self, "language")
                              else "English", "en")
        table = LANG_STRINGS.get(lang) or LANG_STRINGS["en"]
        s = table.get(key) or LANG_STRINGS["en"].get(key) or key
        if kw:
            try:
                s = s.format(**kw)
            except Exception:
                pass
        return s

    def _has_ffmpeg(self):
        return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

    def _reg(self, widget, key):
        self._i18n.append((widget, key))

    def _retranslate(self):
        for widget, key in self._i18n:
            try:
                widget.configure(text=self._t(key))
            except Exception:
                pass
        for nb, tab, key in self._i18n_tabs:
            try:
                nb.tab(nb.index(tab), text=self._t(key))
            except Exception:
                pass
        for p in getattr(self, "_themed_panels", []):
            try:
                p.header.configure(text=self._t(p.i18n_key))
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # VARS
    # -----------------------------------------------------------------------
    def _build_vars(self):
        c = self.cfg
        self.language = tk.StringVar(value=c.get("language", "English"))
        self.ai_mode_badge = tk.StringVar(value="🧠 AI")
        self.status_var = tk.StringVar(value="")
        self.activity_var = tk.StringVar(value="Idle")
        self.active_platform = tk.StringVar(value=c.get("active_platform", "Bluesky"))

        default_prov = c.get("ai_provider", "Ollama (native)")
        self.provider = tk.StringVar(value=default_prov)
        self.base_url = tk.StringVar(value=c.get(
            "ai_base_url", AI_DEFAULT_BASE.get(default_prov, "http://127.0.0.1:11434")))
        self.api_key = tk.StringVar(value=c.get("ai_api_key", ""))
        self.ai_model = tk.StringVar(value=c.get("ai_model", "llama3.1"))

        self.topic = tk.StringVar(value=c.get("topic", ""))
        self.video_heading = tk.StringVar(value=c.get("video_heading", ""))
        self.use_topic = tk.BooleanVar(value=bool(c.get("use_topic", True)))
        self.use_heading = tk.BooleanVar(value=bool(c.get("use_heading", True)))
        self.match_video_text = tk.BooleanVar(
            value=bool(c.get("match_video_text", True)))
        self.burn_overlay = tk.BooleanVar(value=bool(c.get("overlay_text", True)))
        self.hashtag_count = tk.IntVar(value=int(c.get("hashtag_count", 5)))
        self.video_target = tk.StringVar(value=c.get("video_target", DEFAULT_TARGET))
        self.custom_target = tk.StringVar(value=c.get("custom_target", ""))
        self.orientation = tk.StringVar(value=c.get("video_orientation", ORIENTATIONS[0]))
        self.posts_per_hour = tk.IntVar(value=int(c.get("posts_per_hour", 4)))
        self.news_url = tk.StringVar(value=c.get("news_article_url", ""))
        self.video_url = tk.StringVar(value=c.get("video_source_url", ""))
        self.video_path = tk.StringVar(value=c.get("video_path", ""))
        self.manual_query = tk.StringVar(value="")
        self.account_name = tk.StringVar(value="Last Session")
        self.sched_text = tk.StringVar(value="")
        self.used_label = tk.StringVar(value="")
        self.stats_var = tk.StringVar(value="")
        self.growth_stats_var = tk.StringVar(value="")

        self.current_video_id = None
        self.url_video_path = None

        # Image / meme posting
        self.send_image = tk.BooleanVar(value=bool(c.get("send_image", False)))
        self.image_choice = tk.StringVar(value="")
        self.image_query = tk.StringVar(value=c.get("image_query", ""))
        self.image_find_count = tk.IntVar(value=int(c.get("image_find_count", 8)))

        # Text-only mode
        self.text_only = tk.BooleanVar(value=bool(c.get("text_only", False)))

        # Money / growth
        self.donation_url = tk.StringVar(value=c.get("donation_url", ""))
        self.donation_style = tk.StringVar(
            value=c.get("donation_style", DEFAULT_DONATION_STYLE))
        self.donation_in_post = tk.BooleanVar(
            value=bool(c.get("donation_in_post", False)))
        self.auto_likeback = tk.BooleanVar(value=bool(c.get("auto_likeback", True)))
        self.ai_thanks = tk.BooleanVar(value=bool(c.get("ai_thanks", True)))
        self.growth_interval = tk.IntVar(value=int(c.get("growth_interval", 20)))
        self.growth_cap = tk.IntVar(value=int(c.get("growth_dm_cap", 25)))

        self.inc_video_url = tk.BooleanVar(value=c.get("include_video_url", False))
        self.inc_news_url = tk.BooleanVar(value=c.get("include_news_url", False))
        self.auto_hashtags = tk.BooleanVar(value=c.get("auto_ai_hashtags", True))
        self.auto_recreate = tk.BooleanVar(value=c.get("auto_recreate_fetched", True))
        self.verify_posts = tk.BooleanVar(value=c.get("verify_posts", True))
        self.retry_fail = tk.BooleanVar(value=c.get("retry_on_fail", True))
        self.rotate_queries = tk.BooleanVar(value=c.get("auto_rotate_queries", True))
        self.force_render = tk.BooleanVar(value=False)
        self.auto_refresh_queries = tk.BooleanVar(
            value=bool(c.get("auto_refresh_queries", True)))
        self.multipost_accounts = tk.BooleanVar(
            value=bool(c.get("multipost_accounts", False)))

        self.cred_vars = {}
        for plat, fields in PLATFORM_CREDS.items():
            self.cred_vars[plat] = {k: tk.StringVar(value=c.get(k, "")) for k, _ in fields}

        self.daily_limit_vars = {}
        for plat in PLATFORMS:
            self.daily_limit_vars[plat] = tk.StringVar(
                value=str(self.daily_state.get_limit(plat)))

        self._update_used_count_ui()

    def _resolve_target(self):
        try:
            custom = self.custom_target.get().strip()
            if custom:
                v = int(custom)
                if 5 <= v <= 600:
                    return str(v)
        except Exception:
            pass
        try:
            t = self.video_target.get().strip()
            if t == "Auto":
                return "Auto"
            if t:
                return t
        except Exception:
            pass
        return DEFAULT_TARGET

    def _get_cfg(self):
        with self._cfg_lock:
            cfg = dict(self.cfg)
            cfg.update({
                "language": self.language.get(),
                "ai_provider": self.provider.get(),
                "ai_base_url": norm_base(self.base_url.get()),
                "ai_api_key": self.api_key.get().strip(),
                "ai_model": self.ai_model.get().strip(),
                "topic": self.topic.get().strip(),
                "video_heading": self.video_heading.get().strip(),
                "use_topic": bool(self.use_topic.get()),
                "use_heading": bool(self.use_heading.get()),
                "match_video_text": bool(self.match_video_text.get()),
                "overlay_text": bool(self.burn_overlay.get()),
                "hashtag_count": int(self.hashtag_count.get()),
                "video_target": self._resolve_target(),
                "custom_target": self.custom_target.get().strip(),
                "video_orientation": self.orientation.get(),
                "posts_per_hour": max(1, int(self.posts_per_hour.get())),
                "news_article_url": self.news_url.get().strip(),
                "video_source_url": self.video_url.get().strip(),
                "video_path": self.video_path.get(),
                "active_platform": self.active_platform.get(),
                "send_image": bool(self.send_image.get()),
                "image_choice": self.image_choice.get(),
                "image_query": self.image_query.get().strip(),
                "image_find_count": max(1, int(self.image_find_count.get())),
                "text_only": bool(self.text_only.get()),
                "donation_url": self.donation_url.get().strip(),
                "donation_style": self.donation_style.get(),
                "donation_in_post": bool(self.donation_in_post.get()),
                "auto_likeback": bool(self.auto_likeback.get()),
                "ai_thanks": bool(self.ai_thanks.get()),
                "growth_interval": max(3, int(self.growth_interval.get())),
                "growth_dm_cap": max(1, int(self.growth_cap.get())),
                "include_video_url": bool(self.inc_video_url.get()),
                "include_news_url": bool(self.inc_news_url.get()),
                "auto_ai_hashtags": bool(self.auto_hashtags.get()),
                "auto_recreate_fetched": bool(self.auto_recreate.get()),
                "verify_posts": bool(self.verify_posts.get()),
                "retry_on_fail": bool(self.retry_fail.get()),
                "auto_rotate_queries": bool(self.rotate_queries.get()),
                "force_render": bool(self.force_render.get()),
                "auto_refresh_queries": bool(self.auto_refresh_queries.get()),
                "multipost_accounts": bool(self.multipost_accounts.get()),
                "current_theme": self.current_theme,
            })
            for plat, store in self.cred_vars.items():
                for k, v in store.items():
                    cfg[k] = v.get().strip()
            try:
                cfg["search_queries"] = self._queries()
            except Exception:
                pass
            return cfg

    def _apply_cfg_to_ui(self, data):
        if not isinstance(data, dict):
            return
        self.language.set(data.get("language", "English"))
        self.active_platform.set(data.get("active_platform", "Bluesky"))
        prov = data.get("ai_provider", "Ollama (native)")
        self.provider.set(prov)
        self.base_url.set(data.get("ai_base_url", AI_DEFAULT_BASE.get(prov, "")))
        self.api_key.set(data.get("ai_api_key", ""))
        self.ai_model.set(data.get("ai_model", "llama3.1"))
        self.topic.set(data.get("topic", ""))
        self.video_heading.set(data.get("video_heading", ""))
        self.use_topic.set(bool(data.get("use_topic", True)))
        self.use_heading.set(bool(data.get("use_heading", True)))
        self.match_video_text.set(bool(data.get("match_video_text", True)))
        self.burn_overlay.set(bool(data.get("overlay_text", True)))
        self.hashtag_count.set(int(data.get("hashtag_count", 5)))
        self.video_target.set(data.get("video_target", DEFAULT_TARGET))
        self.custom_target.set(data.get("custom_target", ""))
        self.orientation.set(data.get("video_orientation", ORIENTATIONS[0]))
        self.posts_per_hour.set(max(1, int(data.get("posts_per_hour", 4))))
        self.news_url.set(data.get("news_article_url", ""))
        self.video_path.set(data.get("video_path", ""))
        self.video_url.set(data.get("video_source_url", ""))

        self.send_image.set(bool(data.get("send_image", False)))
        self.image_choice.set(data.get("image_choice", ""))
        self.image_query.set(data.get("image_query", ""))
        self.image_find_count.set(max(1, int(data.get("image_find_count", 8))))
        self.text_only.set(bool(data.get("text_only", False)))

        self.donation_url.set(data.get("donation_url", ""))
        self.donation_style.set(data.get("donation_style", DEFAULT_DONATION_STYLE))
        self.donation_in_post.set(bool(data.get("donation_in_post", False)))
        self.auto_likeback.set(bool(data.get("auto_likeback", True)))
        self.ai_thanks.set(bool(data.get("ai_thanks", True)))
        self.growth_interval.set(max(3, int(data.get("growth_interval", 20))))
        self.growth_cap.set(max(1, int(data.get("growth_dm_cap", 25))))

        self.inc_video_url.set(bool(data.get("include_video_url", False)))
        self.inc_news_url.set(bool(data.get("include_news_url", False)))
        self.auto_hashtags.set(bool(data.get("auto_ai_hashtags", True)))
        self.auto_recreate.set(bool(data.get("auto_recreate_fetched", True)))
        self.verify_posts.set(bool(data.get("verify_posts", True)))
        self.retry_fail.set(bool(data.get("retry_on_fail", True)))
        self.rotate_queries.set(bool(data.get("auto_rotate_queries", True)))
        self.force_render.set(bool(data.get("force_render", False)))
        self.auto_refresh_queries.set(bool(data.get("auto_refresh_queries", True)))
        self.multipost_accounts.set(bool(data.get("multipost_accounts", False)))

        for plat, fields in PLATFORM_CREDS.items():
            for key, _ in fields:
                val = data.get(key, "")
                if key in self.cred_vars[plat]:
                    self.cred_vars[plat][key].set(val)

        qs = data.get("search_queries") or _pick_fresh_queries(6)
        try:
            self.queries_text.delete("1.0", "end")
            self.queries_text.insert("1.0", "\n".join(qs))
        except Exception:
            pass

        models = AI_MODELS.get(prov, ["default"])
        try:
            self.model_box.configure(values=models)
        except Exception:
            pass
        self._provider_prev = prov
        self._on_provider_change(force_defaults=False)
        self._on_platform_change()
        self._update_rate_label()
        self._sync_topic_heading_state()
        self._bind_video_source(self.video_path.get(), self.video_url.get())
        theme = data.get("current_theme", DEFAULT_THEME)
        if theme in BADASS_THEMES:
            self.apply_badass_theme(theme)

    def _queries(self):
        try:
            raw = self.queries_text.get("1.0", "end").strip()
            qs = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            return qs or _pick_fresh_queries(6)
        except Exception:
            return _pick_fresh_queries(6)

    def _snapshot_cfg(self):
        self.cfg = self._get_cfg()
        save_json(CFG_FILE, self.cfg)

    def _schedule_snapshot(self):
        if self._closing:
            return
        self._snapshot_job = self.after(5000, self._schedule_snapshot)
        try:
            self._snapshot_cfg()
        except Exception:
            pass

    def _configure_ttk_base(self):
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

    def apply_badass_theme(self, name):
        c = BADASS_THEMES.get(name, BADASS_THEMES[DEFAULT_THEME])
        self.current_theme = name
        self.configure(bg=c["bg"])

        for w in ("TCombobox", "TEntry", "TSpinbox"):
            self.style.configure(w, fieldbackground=c["input_bg"],
                                 background=c["input_bg"], foreground=c["input_fg"],
                                 insertcolor=c["accent"], arrowcolor=c["accent"],
                                 bordercolor=c["border"], selectbackground=c["select"],
                                 selectforeground=c["bg"], padding=2)
            self.style.map(w,
                           fieldbackground=[("disabled", c["panel"]),
                                            ("readonly", c["input_bg"]),
                                            ("!disabled", c["input_bg"])],
                           foreground=[("disabled", c["muted"]),
                                       ("!disabled", c["input_fg"])])
        self.style.configure("TNotebook", background=c["bg"], borderwidth=0)
        self.style.configure("TNotebook.Tab", background=c["card"], foreground=c["muted"],
                             padding=(10, 5), borderwidth=0)
        self.style.map("TNotebook.Tab",
                       background=[("selected", c["panel"])],
                       foreground=[("selected", c["accent"])])
        self.style.configure("TFrame", background=c["bg"])
        self.style.configure("TLabel", background=c["panel"], foreground=c["fg"])
        self.style.configure("TCheckbutton", background=c["panel"], foreground=c["fg"])
        self.style.map("TCheckbutton",
                       background=[("active", c["panel"])],
                       foreground=[("active", c["accent"])])
        self.style.configure("TProgressbar", background=c["accent"], troughcolor=c["bg"])
        self.style.configure("Vertical.TScrollbar", background=c["card"],
                             troughcolor=c["bg"], arrowcolor=c["accent"])

        for p in getattr(self, "_themed_panels", []):
            p.apply_theme(c)
        for w, kind in getattr(self, "_themed_tk", []):
            try:
                if kind == "text":
                    w.configure(bg=c["input_bg"], fg=c["input_fg"],
                                insertbackground=c["accent"],
                                selectbackground=c["select"], selectforeground=c["bg"],
                                highlightbackground=c["border"], highlightcolor=c["accent"])
                elif kind == "label":
                    w.configure(bg=c["panel"], fg=c["fg"])
                elif kind == "muted":
                    w.configure(bg=c["panel"], fg=c["muted"])
                elif kind == "logo":
                    w.configure(bg=c["bg"], fg=c["accent"])
                elif kind == "frame":
                    w.configure(bg=c["panel"])
                elif kind == "bgframe":
                    w.configure(bg=c["bg"])
                elif kind == "canvas":
                    w.configure(bg=c["bg"])
                elif kind == "button":
                    w.configure(bg=c["card"], fg=c["fg"], activebackground=c["accent"],
                                activeforeground=c["bg"], highlightbackground=c["border"])
            except Exception:
                pass
        for name_, btn in getattr(self, "theme_buttons", {}).items():
            pal = BADASS_THEMES[name_]
            try:
                btn.configure(bg=pal["panel"], fg=pal["accent"],
                              highlightbackground=pal["border"])
            except Exception:
                pass
        try:
            self.bg_canvas._rebuild()
        except Exception:
            pass
        self._snapshot_cfg()

    # -----------------------------------------------------------------------
    # LOGGING / STATUS / STATS
    # -----------------------------------------------------------------------
    def _log(self, msg):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}\n"

        def write():
            if self._closing:
                return
            try:
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line)
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
            except Exception:
                pass
        try:
            self.after(0, write)
        except Exception:
            pass

    def _set_activity(self, text):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {text}\n"

        def apply():
            if self._closing:
                return
            try:
                self.activity_var.set(text)
            except Exception:
                pass
            try:
                self.feed_text.configure(state="normal")
                self.feed_text.insert("end", line)
                self.feed_text.see("end")
                self.feed_text.configure(state="disabled")
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _set_status(self, text):
        try:
            self.after(0, lambda: self.status_var.set(text))
        except Exception:
            pass

    def _start_title_pulse(self):
        if self._closing:
            return
        c = self.theme()
        self._title_pulse = (self._title_pulse + 0.06) % (math.pi * 2)
        col = hex_mix(c["accent"], c["accent2"],
                      0.5 + 0.5 * math.sin(self._title_pulse))
        try:
            self.title_label.configure(fg=col)
        except Exception:
            pass
        self.after(90, self._start_title_pulse)

    def _update_rate_label(self, _value=None):
        try:
            n = max(1, int(self.posts_per_hour.get()))
            self.rate_label.configure(text=f"⏱️ ~{3600 / n / 60:.1f}m apart")
        except Exception:
            pass

    def _update_used_count_ui(self):
        def apply():
            try:
                self.used_label.set(f"{len(self.used)} used")
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _update_stats_ui(self):
        try:
            vid_count = sum(1 for u in self.used if str(u).startswith("vid:"))
            path_count = sum(1 for u in self.used
                             if not str(u).startswith(("md5:", "vid:")))
            text = (f"📊 Used videos: {vid_count} YouTube IDs · {path_count} files · "
                    f"⏭️ Skipped duplicates: {self.session_stats['used_skipped']} · "
                    f"✅ Posted: {self.session_stats['posted']} · "
                    f"❌ Failed: {self.session_stats['failed']} · "
                    f"🖼️ Images used: {len(self.used_images)}/{len(self.images)}")
            self.stats_var.set(text)
            try:
                self.stats_label.configure(text=text)
            except Exception:
                pass
        except Exception:
            pass

    def _update_growth_stats(self):
        try:
            liked, dmed = self.growth_state.stats()
            left = self.growth_state.dm_budget_left(self.growth_cap.get())
            text = (f"❤️ Liked back: {liked} · ✉️ Thanked: {dmed} · "
                    f"📨 Left today: {left} · "
                    f"state: {'▶ running' if self.growth_running else 'idle'}")
            self.growth_stats_var.set(text)
            try:
                self.growth_stats_label.configure(text=text)
            except Exception:
                pass
        except Exception:
            pass

    def _note_duplicate_skip(self, what=""):
        self.session_stats["used_skipped"] += 1
        self._update_stats_ui()
        if what:
            self._log(f"   ⏭️ Duplicate skipped: {what}")

    def _set_sched_progress(self, pct, text):
        def apply():
            try:
                self.sched_progress["value"] = pct
                self.sched_text.set(text)
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # POST DING
    # -----------------------------------------------------------------------
    def _post_ding(self):
        """Ring on the UI thread and play an audible alert off-thread."""
        try:
            self.after(0, self._ui_bell)
        except Exception:
            pass
        try:
            threading.Thread(target=play_ding, daemon=True).start()
        except Exception:
            play_ding()

    def _ui_bell(self):
        try:
            self.bell()
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # IMAGE LIBRARY (never reused)
    # -----------------------------------------------------------------------
    def _scan_images(self):
        try:
            self.images = sorted(
                str(p) for p in IMG_DIR.iterdir()
                if p.is_file() and p.suffix.lower().lstrip(".") in LIBRARY_FORMATS)
        except Exception:
            self.images = []

    def _image_fingerprint(self, path):
        return file_md5(path) if path and os.path.isfile(path) else ""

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
        self._update_stats_ui()
        self._refresh_image_list()

    def _unused_images(self):
        return [p for p in self.images if not self._is_image_used(p)]

    def _pick_image(self, cfg=None):
        """
        Resolve which image to send. An explicit selection wins (even if it was
        used before, because the operator asked for it); otherwise walk the
        never-used pool. Falls back to the least-recently-used file.
        """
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
                    self.image_list.insert("end", mark + Path(path).name)
                self._update_image_label()
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _update_image_label(self):
        try:
            unused = len(self._unused_images())
            self.image_count_label.configure(
                text=f"{len(self.images)} image(s) · {unused} never used")
        except Exception:
            pass

    def _on_image_select(self, _evt=None):
        sel = self.image_list.curselection()
        if not sel:
            return
        idx = sel[0]
        if idx == 0:
            self.image_choice.set("")
        else:
            pos = idx - 1
            if 0 <= pos < len(self.images):
                self.image_choice.set(self.images[pos])
                self._preview_image_text(self.images[pos])
        self._snapshot_cfg()

    def _preview_image_text(self, path):
        """Show the stored title/caption for the picked image in the composer."""
        cached = self._cached_image_text(path)
        if cached:
            title, caption = cached
            if title:
                self.video_heading.set(title)
            if caption:
                self._set_caption(caption)
            return

        def worker():
            self._set_activity("🖼️ Reading the image…")
            title, caption, _alt = self._image_text_for(path, self._get_cfg())
            if title:
                self.after(0, lambda: self.video_heading.set(title))
            if caption:
                self._set_caption(caption)
        threading.Thread(target=worker, daemon=True).start()

    def _add_images(self):
        paths = filedialog.askopenfilenames(
            filetypes=[("Images", " ".join("*" + e for e in IMG_EXTS)),
                       ("All", "*.*")])
        if not paths:
            return
        added = 0
        for src in paths:
            try:
                out = self._ensure_image_format(src, None, tag="local")
                if not out:
                    continue
                dest = IMG_DIR / Path(out).name
                if Path(out).resolve() != dest.resolve():
                    shutil.copy2(out, dest)
                added += 1
            except Exception as exc:
                self._log(f"Image add failed ({Path(src).name}): {exc}")
        self._scan_images()
        self._refresh_image_list()
        self._log(f"🖼️ Added {added} image(s) — {len(self.images)} total.")

    def _clear_images(self):
        removed = 0
        for p in list(self.images):
            try:
                os.remove(p)
                removed += 1
            except Exception:
                pass
        with self._image_lock:
            self.used_images = {u for u in self.used_images if u.startswith("md5:")}
            save_json(USED_IMAGES_FILE, sorted(self.used_images))
        self.image_choice.set("")
        self._scan_images()
        self._refresh_image_list()
        self._update_stats_ui()
        self._log(f"🗑️ Removed {removed} image(s).")

    def _reset_used_images(self):
        with self._image_lock:
            self.used_images.clear()
            save_json(USED_IMAGES_FILE, [])
        self._refresh_image_list()
        self._update_stats_ui()
        self._log("🧹 Image ledger reset — every picture is available again.")

    # -----------------------------------------------------------------------
    # IMAGE FORMAT NORMALISATION (always lands on a postable format)
    # -----------------------------------------------------------------------
    def _ensure_image_format(self, source, platform=None, tag="conv"):
        """
        Convert any picture to a format the target platform accepts.
        Allowed outputs: JPEG, PNG, WebP, GIF. Animated GIFs stay animated.
        Returns a path inside cache/, or None when the file is unusable.
        """
        if not source or not os.path.isfile(source):
            return None
        ext = Path(source).suffix.lower().lstrip(".")
        allowed = set(IMAGE_FORMATS_OK.get(platform, LIBRARY_FORMATS)) \
            if platform else set(LIBRARY_FORMATS)
        limit = IMAGE_MAX_BYTES.get(platform, 8 * 1024 * 1024) if platform \
            else 8 * 1024 * 1024

        try:
            size = os.path.getsize(source)
        except Exception:
            return None

        # Already a supported format and comfortably sized → pass straight through.
        if ext in allowed and size <= limit:
            return source

        if not HAS_PIL:
            return source if ext in allowed else None

        try:
            digest = file_md5(source)[:10]
            with Image.open(source) as probe:
                frames = getattr(probe, "n_frames", 1) or 1
                animated = ext == "gif" and frames > 1
                has_alpha = probe.mode in ("RGBA", "LA", "P") and (
                    "transparency" in probe.info or probe.mode in ("RGBA", "LA"))

            # Keep animation when the platform can carry it.
            if animated and "gif" in allowed:
                out = CACHE_DIR / f"img_{tag}_{digest}.gif"
                if not out.exists() or out.stat().st_size > limit:
                    shutil.copy2(source, out)
                return str(out) if out.stat().st_size <= limit else None

            # Pick an output: PNG for transparency, otherwise JPEG.
            if has_alpha and "png" in allowed:
                out_ext = "png"
            elif "jpg" in allowed or "jpeg" in allowed:
                out_ext = "jpg"
            elif "png" in allowed:
                out_ext = "png"
            elif "webp" in allowed:
                out_ext = "webp"
            else:
                out_ext = "jpg"

            out = CACHE_DIR / f"img_{tag}_{digest}.{out_ext}"
            if out.exists() and out.stat().st_size <= limit:
                return str(out)

            img = Image.open(source)
            if out_ext == "jpg":
                img = img.convert("RGB")
            elif out_ext == "png" and img.mode not in ("RGBA", "LA"):
                img = img.convert("RGBA")

            max_side = 1600 if platform in ("Bluesky", "X / Twitter") else 2048
            if max(img.size) > max_side:
                ratio = max_side / max(img.size)
                img = img.resize((max(1, int(img.width * ratio)),
                                  max(1, int(img.height * ratio))), Image.LANCZOS)

            if out_ext == "jpg":
                quality = 88
                while quality >= 40:
                    img.save(out, "JPEG", quality=quality, optimize=True)
                    if out.stat().st_size <= limit:
                        return str(out)
                    quality -= 12
                return str(out) if out.stat().st_size <= limit else None
            img.save(out, out_ext.upper() if out_ext != "jpg" else "JPEG",
                     optimize=True)
            return str(out) if out.stat().st_size <= limit else None
        except Exception as exc:
            self._log(f"   ⚠️ Format conversion failed ({Path(source).name}): {exc}")
            return source if ext in allowed else None

    def _prepare_image_for_upload(self, image_path, platform):
        """Guarantee a postable file for this platform, or give up cleanly."""
        return self._ensure_image_format(image_path, platform, tag=platform[:6] or "up")

    def _make_placeholder_image(self, text=""):
        """
        Locally drawn card so an image post can still go out when every
        online source has failed.
        """
        if not HAS_PIL:
            return ""
        try:
            W, H = 1080, 1080
            img = Image.new("RGB", (W, H), (10, 10, 14))
            draw = ImageDraw.Draw(img)
            for y in range(H):
                t = y / H
                draw.line([(0, y), (W, y)],
                          fill=(int(12 + 60 * t), int(8 + 40 * t), int(24 + 90 * t)))
            for i in range(0, W, 60):
                draw.line([(i, 0), (i, H)], fill=(24, 20, 40))
            try:
                font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 62)
            except Exception:
                font = ImageFont.load_default()
            words = textwrap.wrap((text or "Fresh drop").strip()[:200], width=22)
            y = H // 2 - (len(words[:5]) * 40)
            for line in words[:5]:
                draw.text((60, y), line, font=font, fill=(255, 215, 0))
                y += 80
            out = IMG_DIR / f"placeholder_{int(time.time())}.jpg"
            img.save(out, "JPEG", quality=88)
            return str(out)
        except Exception as exc:
            self._log(f"   ⚠️ Placeholder image failed: {exc}")
            return ""

    # -----------------------------------------------------------------------
    # IMAGE FINDING — GOOGLE IMAGES FIRST, other engines as backstops
    # -----------------------------------------------------------------------
    def _google_headers(self, referer="https://www.google.com/"):
        return {
            "User-Agent": BROWSER_UA,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer,
            "Cookie": "CONSENT=YES+cb; SOCS=CAESEwgDEgk2NzM1NDU2NDUaAmVuIAEaBgiA_LyaBg",
        }

    def _google_result_urls(self, query, page=0):
        """
        Pull image URLs out of one Google Images results page.
        Full-size originals are preferred; Google's extension-less thumbnails
        are accepted too, because they always download.
        """
        if not requests:
            return []
        urls = []
        seen = set()

        def add(raw, allow_thumb=False):
            u = decode_google_url(raw)
            if not u.startswith("http"):
                return
            low = u.lower()
            has_ext = bool(IMG_URL_RE.search(low))
            is_thumb = any(h in low for h in THUMB_HOSTS)
            if not has_ext and not (allow_thumb and is_thumb):
                return
            if any(j in low for j in GOOGLE_JUNK_HOSTS):
                return
            if len(u) > 1500 or u in seen:
                return
            seen.add(u)
            urls.append(u)

        variants = (
            {"q": query, "tbm": "isch", "hl": "en", "gl": "us"},
            {"q": query, "udm": "2", "hl": "en", "gl": "us"},
        )
        hosts = ("https://www.google.com/search", "https://images.google.com/search")

        for host in hosts:
            for params in variants:
                if urls:
                    break
                p = dict(params)
                if page:
                    p["ijn"] = str(page)
                try:
                    r = requests.get(host, params=p,
                                     headers=self._google_headers(), timeout=(6, 20))
                    if r.status_code >= 300:
                        continue
                    body = r.text
                    for m in re.findall(r'"ou":"(https?://[^"]+)"', body):
                        add(m)
                    for m in re.findall(r'data-src="(https?://[^"]+)"', body):
                        add(m, allow_thumb=True)
                    for m in re.findall(r'"(https?://[^"]+?\.(?:jpe?g|png|gif|webp))"',
                                        body):
                        add(m)
                    for m in re.findall(r'<img[^>]+src="(https?://[^"]+)"', body):
                        add(m, allow_thumb=True)
                    for m in re.findall(
                            r"(https?://[^\"'\\\s<>]+?\.(?:jpe?g|png|gif|webp))", body):
                        add(m)
                except Exception as exc:
                    self._log(f"   ℹ️ Google ({host.split('//')[-1]}) p{page}: {exc}")
                if len(urls) >= 20:
                    break
            if urls:
                break

        if not urls:
            try:
                p = {"q": query, "tbm": "isch", "hl": "en", "gl": "us",
                     "async": "_id:rg_s,_pms:s,_fmt:pc"}
                if page:
                    p["ijn"] = str(page)
                r = requests.get("https://www.google.com/search", params=p,
                                 headers=self._google_headers(), timeout=(6, 20))
                if r.status_code < 300:
                    for m in re.findall(r'data-src="(https?://[^"]+)"', r.text):
                        add(m, allow_thumb=True)
                    for m in re.findall(r'src="(https?://[^"]+)"', r.text):
                        add(m, allow_thumb=True)
            except Exception:
                pass
        return urls

    def _reddit_image_urls(self, query):
        urls = []
        if not requests:
            return urls
        try:
            memeish = any(w in query.lower() for w in
                          ("meme", "funny", "cat", "dog", "joke", "relatable"))
            if memeish:
                sub = random.choice(MEME_SUBS)
                r = requests.get(f"https://www.reddit.com/r/{sub}/hot.json",
                                 params={"limit": 60},
                                 headers={"User-Agent": USER_AGENT}, timeout=(5, 15))
                if r.status_code == 200:
                    for child in (r.json().get("data") or {}).get("children") or []:
                        d = child.get("data") or {}
                        u = d.get("url_overridden_by_dest") or d.get("url") or ""
                        if re.search(r"\.(jpe?g|png|gif)$", u, re.I):
                            urls.append(u)
            r = requests.get("https://www.reddit.com/search.json",
                             params={"q": query, "limit": 60, "type": "link",
                                     "sort": "relevance"},
                             headers={"User-Agent": USER_AGENT}, timeout=(5, 15))
            if r.status_code == 200:
                for child in (r.json().get("data") or {}).get("children") or []:
                    d = child.get("data") or {}
                    u = d.get("url_overridden_by_dest") or d.get("url") or ""
                    if re.search(r"\.(jpe?g|png|gif)$", u, re.I):
                        urls.append(u)
        except Exception as exc:
            self._log(f"   ℹ️ Reddit backstop: {exc}")
        return urls

    def _ddg_image_urls(self, query):
        urls = []
        if not requests:
            return urls
        try:
            r = requests.get("https://duckduckgo.com/", params={"q": query},
                             headers={"User-Agent": BROWSER_UA}, timeout=(5, 12))
            m = re.search(r"vqd=[\"']([\d-]+)[\"']", r.text) or \
                re.search(r"vqd=([\d-]+)&", r.text)
            if not m:
                return urls
            r2 = requests.get("https://duckduckgo.com/i.js",
                              params={"l": "us-en", "o": "json", "q": query,
                                      "vqd": m.group(1), "f": ",,,,,"},
                              headers={"User-Agent": BROWSER_UA,
                                       "Referer": "https://duckduckgo.com/"},
                              timeout=(5, 15))
            if r2.status_code == 200:
                for it in (r2.json().get("results") or [])[:40]:
                    if it.get("image"):
                        urls.append(it["image"])
        except Exception as exc:
            self._log(f"   ℹ️ DuckDuckGo backstop: {exc}")
        return urls

    def _wikimedia_image_urls(self, query):
        urls = []
        if not requests:
            return urls
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php",
                             params={"action": "query", "generator": "search",
                                     "gsrsearch": query, "gsrlimit": 25,
                                     "gsrnamespace": 6, "prop": "imageinfo",
                                     "iiprop": "url", "iiurlwidth": 1400,
                                     "format": "json"},
                             headers={"User-Agent": USER_AGENT}, timeout=(5, 15))
            if r.status_code == 200:
                pages = ((r.json().get("query") or {}).get("pages") or {})
                for page in pages.values():
                    info = (page.get("imageinfo") or [{}])[0]
                    u = info.get("thumburl") or info.get("url")
                    if u:
                        urls.append(u)
        except Exception as exc:
            self._log(f"   ℹ️ Wikimedia backstop: {exc}")
        return urls

    def _find_image_urls(self, query, want=8):
        """
        Google Images first (several URL shapes, two pages), then Reddit,
        DuckDuckGo and Wikimedia as backstops, then a photo fallback.
        """
        q = (query or "meme").strip()
        urls = []
        seen = set()

        def merge(batch):
            for u in batch:
                if u and u not in seen:
                    seen.add(u)
                    urls.append(u)

        self._set_activity(f"🔍 Google Images: {q}")
        merge(self._google_result_urls(q, page=0))
        if len(urls) < want:
            merge(self._google_result_urls(q, page=1))
        if len(urls) < want:
            self._set_activity(f"🔍 More sources: {q}")
            merge(self._reddit_image_urls(q))
        if len(urls) < want:
            merge(self._ddg_image_urls(q))
        if len(urls) < want:
            merge(self._wikimedia_image_urls(q))
        if len(urls) < 2:
            for _ in range(4):
                urls.append(f"https://picsum.photos/1200/1200?r={random.randint(1, 999999)}")

        # Full-size originals first, thumbnails kept as a tail.
        urls.sort(key=lambda u: 0 if IMG_URL_RE.search(u.lower()) else 1)
        self._log(f"   🔗 {len(urls)} image candidate(s) for '{q}'")
        return urls[:max(want * 3, want)]

    def _download_one_image(self, url):
        """Download a single image, normalise it, save it into images/."""
        if not requests:
            return None
        try:
            r = requests.get(url, headers=self._google_headers(
                referer="https://www.google.com/"), timeout=(6, 25), stream=True)
            if r.status_code >= 300:
                return None
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "image" not in ctype and not IMG_URL_RE.search(url):
                return None
            raw = b""
            for chunk in r.iter_content(64 * 1024):
                raw += chunk
                if len(raw) > 15 * 1024 * 1024:
                    break
            if len(raw) < 3000:
                return None

            digest = bytes_md5(raw)
            with self._image_lock:
                if f"md5:{digest}" in self.used_images:
                    return None

            tmp = CACHE_DIR / f"dl_{digest}.bin"
            tmp.write_bytes(raw)

            if not HAS_PIL:
                return None
            try:
                with Image.open(tmp) as probe:
                    probe.verify()
            except Exception:
                try:
                    tmp.unlink()
                except Exception:
                    pass
                return None

            converted = self._ensure_image_format(str(tmp), "Mastodon", tag="dl")
            if not converted:
                return None

            name = safe_filename(url, fallback=f"gimg_{digest[:8]}")
            stem = Path(name).stem[:50] or f"gimg_{digest[:8]}"
            dest = IMG_DIR / f"{stem}{Path(converted).suffix.lower()}"
            if dest.exists():
                dest = IMG_DIR / f"{stem}_{digest[:6]}{Path(converted).suffix.lower()}"
            shutil.copy2(converted, dest)
            try:
                tmp.unlink()
            except Exception:
                pass
            return str(dest)
        except Exception:
            return None

    def _image_query_for(self, cfg):
        """Pick the best available search term for image fetching."""
        for cand in (cfg.get("image_query", ""), cfg.get("topic", ""),
                     cfg.get("video_heading", "")):
            c = (cand or "").strip()
            if c:
                return c[:80]
        meta = self.video_meta or {}
        t = self._clean_title(meta.get("title") or "")
        if t:
            return t[:80]
        return _pick_random_category_query()

    def _fetch_images_sync(self, query, want, cfg):
        """Search and download images. Caller owns the busy flag."""
        urls = self._find_image_urls(query, want)
        if not urls:
            return 0
        saved = 0
        for url in urls:
            if self._closing or saved >= want:
                break
            path = self._download_one_image(url)
            if not path:
                continue
            saved += 1
            self.session_stats["images_found"] += 1
            self._log(f"   ⬇ {Path(path).name}")
            self._scan_images()
            self._refresh_image_list()
            # Give it a title and caption straight away so it is post-ready.
            self._image_text_for(path, cfg)
        return saved

    def _ensure_images_available(self, cfg, want=AUTO_IMAGE_BATCH):
        """
        Make sure at least one unused picture exists before an image post.
        Waits for a search already in flight, otherwise fetches a batch.
        Returns how many unused pictures are available afterwards.
        """
        if self._unused_images():
            return len(self._unused_images())

        if self._imgsearch_busy.is_set():
            for _ in range(30):
                time.sleep(0.5)
                if self._unused_images():
                    return len(self._unused_images())
                if not self._imgsearch_busy.is_set():
                    break

        if not requests or not HAS_PIL:
            return len(self._unused_images())

        query = self._image_query_for(cfg)
        self._log(f"🖼️ Library empty — auto-fetching {want} image(s) for '{query}'")
        self._set_activity(f"🖼️ Auto-fetching images: {query}")
        self._imgsearch_busy.set()
        try:
            saved = self._fetch_images_sync(query, want, cfg)
            if saved:
                self._log(f"✅ Auto-fetched {saved} image(s).")
            else:
                self._log("⚠️ Auto-fetch returned nothing.")
        except Exception as exc:
            self._log(f"⚠️ Auto-fetch error: {exc}")
        finally:
            self._imgsearch_busy.clear()
        return len(self._unused_images())

    def _find_images_click(self):
        cfg = self._get_cfg()
        query = (self.image_query.get() or "").strip() or self._image_query_for(cfg)
        if not query:
            self._log("⚠️ Enter what to look for first.")
            self._set_activity("⚠️ Enter an image search")
            return
        if self._imgsearch_busy.is_set():
            self._log("⏳ Already searching for images.")
            return
        try:
            self.image_query.set(query)
        except Exception:
            pass
        self._snapshot_cfg()
        want = max(1, min(20, int(self.image_find_count.get())))
        threading.Thread(target=self._find_images_worker,
                         args=(query, want, cfg), daemon=True).start()

    def _find_images_worker(self, query, want, cfg):
        if self._imgsearch_busy.is_set():
            return
        self._imgsearch_busy.set()
        self.after(0, self.progress.start, 12)
        try:
            self._log(f"🔍 Google Images search: {query}")
            self._set_activity(f"🔍 Searching Google Images: {query}")
            saved = self._fetch_images_sync(query, want, cfg)
            self._scan_images()
            self._refresh_image_list()
            if saved:
                self._log(f"✅ {saved} image(s) downloaded, converted and titled.")
                self._set_activity(f"✅ {saved} image(s) ready")
                if not self.send_image.get():
                    self.after(0, lambda: self.send_image.set(True))
                    self.after(0, lambda: self.text_only.set(False))
                    self._snapshot_cfg()
            else:
                self._log("❌ Downloads failed or were all duplicates.")
                self._set_activity("❌ No new images")
        finally:
            self._imgsearch_busy.clear()
            self.after(0, self.progress.stop)

    # -----------------------------------------------------------------------
    # VIDEO SELECTION / URL BINDING
    # -----------------------------------------------------------------------
    def _bind_video_source(self, path, url=None):
        """Bind the URL record to this specific file. Stale URLs are dropped."""
        path = path or ""
        vid = extract_youtube_id(url or "") or youtube_id_from_path(path)
        self.current_video_id = vid
        self.url_video_path = path if path else None
        if not path:
            return
        if vid:
            canonical = f"https://www.youtube.com/watch?v={vid}"
            if self.video_url.get().strip() != canonical:
                self.video_url.set(canonical)
        elif url:
            self.video_url.set(url)
        else:
            self.video_url.set("")

    def _set_current_video(self, path, url=None):
        self.video_path.set(path or "")
        self._bind_video_source(path, url)
        self._snapshot_cfg()

    def _apply_video_selection(self, path, url=None):
        def apply():
            if self._closing:
                return
            self._set_current_video(path, url)
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _resolve_video_url(self, path):
        """The URL of the clip actually being posted."""
        vid = self.current_video_id or youtube_id_from_path(path)
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
        if path and self.url_video_path == path:
            return self.video_url.get().strip()
        return ""

    # -----------------------------------------------------------------------
    # TOPIC / HEADING GATING
    # -----------------------------------------------------------------------
    def _sync_topic_heading_state(self):
        pairs = ((getattr(self, "topic_entry", None), self.use_topic.get()),
                 (getattr(self, "heading_entry", None), self.use_heading.get()))
        for widget, enabled in pairs:
            if widget is None:
                continue
            try:
                widget.configure(state="normal" if enabled else "disabled")
            except Exception:
                pass
        try:
            self.bg_topic_btn.configure(
                state="normal" if self.use_topic.get() else "disabled")
        except Exception:
            pass

    def _on_use_toggle(self):
        self._sync_topic_heading_state()
        self._snapshot_cfg()

    def _overlay_text(self, path=None):
        """Text burned into the reel band. Empty string means no overlay."""
        if not self.burn_overlay.get():
            return ""
        if self.use_heading.get():
            h = self.video_heading.get().strip()
            if h:
                return h
        if self.use_topic.get():
            t = self.topic.get().strip()
            if t:
                return t
        if self.match_video_text.get():
            meta = self._video_meta(path) if path else (self.video_meta or {})
            t = self._clean_title(meta.get("title") or "")
            if t:
                return clip_text(t, 80)
        return "Viral Reel"

    # -----------------------------------------------------------------------
    # VIDEO CONTENT  (title / description / transcript grounding)
    # -----------------------------------------------------------------------
    def _clean_title(self, text):
        t = text or ""
        t = re.sub(r"\((?:[^()]*)\)", " ", t)
        t = re.sub(r"\[[^\]]*\]", " ", t)
        t = re.sub(r"[#@][\w-]+", " ", t)
        t = re.sub(r"https?://\S+", " ", t)
        for junk in ("official music video", "official video", "official audio",
                     "lyric video", "lyrics", "full video", "full hd", "hd", "4k",
                     "8k", "official", "video", "audio", "m/v", "mv"):
            t = re.sub(rf"\b{re.escape(junk)}\b", " ", t, flags=re.I)
        t = re.sub(r"[^\w\s'&:,\-\.]", " ", t)
        t = re.sub(r"\s+", " ", t).strip(" -–|·.,")
        return t[:120]

    def _clean_description(self, text, limit=320):
        t = re.sub(r"https?://\S+", " ", text or "")
        t = re.sub(r"[#@][\w-]+", " ", t)
        t = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        keep = []
        for sentence in re.split(r"(?<=[\.\!\?])\s+", t):
            s = sentence.strip()
            if len(s) < 25:
                continue
            low = s.lower()
            if any(low.startswith(p) for p in DESC_NOISE_PREFIXES):
                continue
            keep.append(s)
            if len(" ".join(keep)) >= limit:
                break
        out = " ".join(keep).strip() or t
        return clip_text(out, limit)

    def _clean_transcript(self, raw, limit=TRANSCRIPT_MAX_CHARS):
        """Strip VTT/SRT framing and rolling-caption duplicates."""
        lines, seen, total = [], set(), 0
        for line in (raw or "").splitlines():
            s = line.strip()
            if not s:
                continue
            upper = s.upper()
            if upper.startswith(("WEBVTT", "KIND:", "LANGUAGE:", "NOTE", "STYLE")):
                continue
            if "-->" in s or re.fullmatch(r"\d+", s):
                continue
            s = re.sub(r"<[^>]+>", "", s)
            s = re.sub(r"\{[^}]*\}", "", s)
            s = re.sub(r"\[[^\]]*\]", "", s)
            s = re.sub(r"&[a-z]+;", " ", s)
            s = re.sub(r"\s+", " ", s).strip()
            if len(s) < 3:
                continue
            key = s.lower()
            if key in seen:
                continue
            seen.add(key)
            lines.append(s)
            total += len(s) + 1
            if total >= limit:
                break
        return clip_text(" ".join(lines), limit)

    def _meta_key_for(self, path, vid=None):
        if vid:
            return vid
        if path:
            got = youtube_id_from_path(path)
            if got:
                return got
        if self.video_url.get():
            got = extract_youtube_id(self.video_url.get())
            if got:
                return got
        return path or ""

    def _meta_cache_path(self, key):
        safe = re.sub(r"[^\w-]", "_", key)[:60]
        return CACHE_DIR / f"meta_{safe}.json"

    def _load_meta_cache(self, key):
        data = load_json(self._meta_cache_path(key), None)
        return data if isinstance(data, dict) else None

    def _save_meta_cache(self, key, data):
        save_json(self._meta_cache_path(key), data)

    def _meta_from_html(self, html_text):
        """Pull title/description/keywords out of meta tags, whichever order."""
        out = {}
        for tag in re.findall(r"<meta\b[^>]*>", html_text or "", re.I):
            attrs = {}
            for k, v in re.findall(r"([\w:-]+)\s*=\s*[\"']([^\"']*)[\"']", tag):
                attrs[k.lower()] = v
            name = (attrs.get("property") or attrs.get("name") or "").lower()
            content = attrs.get("content") or ""
            if not content:
                continue
            if name in ("og:title", "twitter:title", "title") and "title" not in out:
                out["title"] = htmllib.unescape(content)
            elif name in ("og:description", "twitter:description",
                          "description") and "description" not in out:
                out["description"] = htmllib.unescape(content)
            elif name in ("keywords", "video:tag") and "keywords" not in out:
                out["keywords"] = htmllib.unescape(content)
        return out

    def _fetch_video_page_meta(self, vid):
        """oEmbed + watch page. Works without any API instance."""
        out = {}
        if not requests:
            return out
        watch = f"https://www.youtube.com/watch?v={vid}"
        ua = BROWSER_UA

        try:
            r = requests.get("https://www.youtube.com/oembed",
                             params={"url": watch, "format": "json"},
                             headers={"User-Agent": ua}, timeout=(5, 10))
            if r.status_code == 200:
                d = r.json()
                if d.get("title"):
                    out["title"] = d["title"]
                if d.get("author_name"):
                    out["channel"] = d["author_name"]
        except Exception:
            pass

        try:
            r = requests.get(watch, headers={"User-Agent": ua,
                                             "Accept-Language": "en-US,en;q=0.9"},
                             timeout=(6, 15))
            if r.status_code == 200:
                page = r.text[:600000]
                scraped = self._meta_from_html(page)
                if scraped.get("title") and not out.get("title"):
                    out["title"] = scraped["title"]
                if scraped.get("description") and not out.get("description"):
                    out["description"] = scraped["description"]
                if scraped.get("keywords"):
                    out["tags"] = [t.strip() for t in scraped["keywords"].split(",")
                                   if t.strip()][:20]
                if not out.get("description"):
                    m = re.search(r'"shortDescription":"(.*?)","isCrawlable"', page)
                    if m:
                        try:
                            out["description"] = json.loads(f'"{m.group(1)}"')
                        except Exception:
                            pass
                if not out.get("title"):
                    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
                    if m:
                        out["title"] = htmllib.unescape(
                            re.sub(r"\s*-\s*YouTube\s*$", "", m.group(1).strip()))
        except Exception:
            pass
        return out

    def _fetch_video_transcript(self, vid):
        """Caption track via Invidious, then yt-dlp auto-subs."""
        if requests:
            bases = ([self._working_invidious] if self._working_invidious else []) \
                + INVIDIOUS_INSTANCES
            for base in bases:
                try:
                    r = requests.get(f"{base}/api/v1/captions/{vid}", timeout=(5, 10))
                    if r.status_code >= 300:
                        continue
                    tracks = (r.json() or {}).get("captions") or []
                    if not tracks:
                        continue
                    track = next((t for t in tracks
                                  if str(t.get("language_code", "")).lower()
                                  .startswith("en")), tracks[0])
                    url = track.get("url") or ""
                    if not url:
                        continue
                    if url.startswith("/"):
                        url = base + url
                    r2 = requests.get(url, timeout=(5, 15))
                    if r2.status_code >= 300:
                        continue
                    text = self._clean_transcript(r2.text)
                    if text:
                        self._working_invidious = base
                        return text
                except Exception:
                    continue

        if shutil.which("yt-dlp"):
            try:
                tpl = str(CACHE_DIR / f"cap_{vid}.%(ext)s")
                for old in CACHE_DIR.glob(f"cap_{vid}*"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
                cmd = ["yt-dlp", "--no-warnings", "--skip-download",
                       "--write-auto-subs", "--write-subs",
                       "--sub-langs", "en.*,en,en-US", "--sub-format", "vtt",
                       "--socket-timeout", "8", "-o", tpl,
                       f"https://www.youtube.com/watch?v={vid}"]
                subprocess.run(cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=45)
                files = sorted(CACHE_DIR.glob(f"cap_{vid}*.vtt"))
                if files:
                    text = self._clean_transcript(
                        files[0].read_text(errors="ignore"))
                    for f in files:
                        try:
                            f.unlink()
                        except Exception:
                            pass
                    if text:
                        return text
            except Exception:
                pass
        return ""

    def _fetch_video_meta(self, vid):
        meta = {}
        if requests:
            bases = ([self._working_invidious] if self._working_invidious else []) \
                + INVIDIOUS_INSTANCES
            for base in bases:
                try:
                    r = requests.get(f"{base}/api/v1/videos/{vid}", timeout=(5, 10))
                    if r.status_code >= 300:
                        continue
                    d = r.json()
                    if not isinstance(d, dict):
                        continue
                    meta = {
                        "title": d.get("title") or "",
                        "description": d.get("description") or "",
                        "channel": d.get("author") or "",
                        "category": d.get("genre") or "",
                        "tags": [t for t in (d.get("keywords") or []) if t][:20],
                    }
                    if meta["title"]:
                        break
                except Exception:
                    continue

            if not meta.get("title"):
                bases = ([self._working_piped] if self._working_piped else []) \
                    + PIPED_INSTANCES
                for base in bases:
                    try:
                        r = requests.get(f"{base}/streams/{vid}", timeout=(5, 10))
                        if r.status_code >= 300:
                            continue
                        d = r.json()
                        if not isinstance(d, dict):
                            continue
                        meta = {
                            "title": d.get("title") or "",
                            "description": strip_html(d.get("description") or ""),
                            "channel": d.get("uploader") or "",
                            "category": d.get("category") or "",
                            "tags": [t for t in (d.get("tags") or []) if t][:20],
                        }
                        if meta["title"]:
                            break
                    except Exception:
                        continue

        if not meta.get("title"):
            page = self._fetch_video_page_meta(vid)
            if page:
                meta = {
                    "title": page.get("title") or "",
                    "description": page.get("description") or "",
                    "channel": page.get("channel") or "",
                    "category": "",
                    "tags": page.get("tags") or [],
                }

        if not meta.get("title") and shutil.which("yt-dlp"):
            try:
                cmd = ["yt-dlp", "--no-warnings", "--no-playlist", "--skip-download",
                       "--socket-timeout", "8", "--dump-single-json",
                       f"https://www.youtube.com/watch?v={vid}"]
                p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=30)
                if p.returncode == 0:
                    d = json.loads((p.stdout or b"{}").decode(errors="ignore") or "{}")
                    meta = {
                        "title": d.get("title") or "",
                        "description": d.get("description") or "",
                        "channel": d.get("uploader") or "",
                        "category": (d.get("categories") or [""])[0],
                        "tags": [t for t in (d.get("tags") or []) if t][:20],
                    }
            except Exception:
                pass

        if meta.get("title") or meta.get("description"):
            transcript = self._fetch_video_transcript(vid)
            if transcript:
                meta["transcript"] = transcript
        return meta

    def _video_meta(self, path=None, vid=None, force=False):
        """
        Resolve context for this clip. Derives the id itself and fetches when
        the cache is empty, so callers can pass a path alone.
        """
        key = self._meta_key_for(path, vid)
        if not key:
            return {}
        vid = vid or (key if looks_like_video_id(key) else None)

        with self._meta_lock:
            if not force and self.video_meta.get("_key") == key:
                return self.video_meta

        data = {} if force else dict(self._load_meta_cache(key) or {})

        if vid and (force or not data.get("title")):
            self._set_activity("🏷 Reading what the video is about…")
            fetched = self._fetch_video_meta(vid)
            for k, v in fetched.items():
                if v and not data.get(k):
                    data[k] = v
            if data.get("title") or data.get("description") or data.get("transcript"):
                self._save_meta_cache(key, data)
                self._log(f"🏷 Video context: "
                          f"{clip_text(self._clean_title(data.get('title')), 70)}"
                          f"{' + transcript' if data.get('transcript') else ''}")

        if vid and not data.get("transcript") and data.get("title"):
            tr = self._fetch_video_transcript(vid)
            if tr:
                data["transcript"] = tr
                self._save_meta_cache(key, data)
                self._log("🏷 Transcript added.")

        data["_key"] = key
        data["title"] = self._clean_title(data.get("title") or "")
        data["description"] = self._clean_description(data.get("description") or "")
        if data.get("transcript"):
            data["transcript"] = self._clean_transcript(data["transcript"])
        with self._meta_lock:
            self.video_meta = data

        if not data["title"] and not data["description"] and not data.get("transcript"):
            self._log("   ⚠️ No readable video context — caption will be generic.")
        return data

    def _prefetch_meta(self, vid, path):
        def worker():
            try:
                key = self._meta_key_for(path, vid)
                cached = self._load_meta_cache(key)
                if cached and cached.get("title"):
                    with self._meta_lock:
                        self.video_meta = dict(cached, _key=key)
                    return
                self._video_meta(path, vid)
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _topic_from_meta(self, meta):
        title = self._clean_title(meta.get("title") or "")
        if title:
            return " ".join(title.split()[:12])
        transcript = meta.get("transcript") or ""
        if transcript:
            words = [w for w in re.findall(r"[A-Za-z]{4,}", transcript)
                     if w.lower() not in STOPWORDS]
            if words:
                return " ".join(words[:8])
        return ""

    def _caption_from_meta(self, meta, cue="", heading=""):
        title = self._clean_title(meta.get("title") or "") or cue
        desc = self._clean_description(meta.get("description") or "")
        if not desc and meta.get("transcript"):
            desc = clip_text(self._clean_transcript(meta["transcript"], 220), 220)
        parts = []
        if title and title.lower() != (heading or "").lower():
            parts.append(title.rstrip(".") + ".")
        if desc:
            parts.append(desc)
        if not parts and title:
            parts.append(title.rstrip(".") + ".")
        return " ".join(p for p in parts if p).strip()

    def _tags_from_meta(self, meta, count):
        out, seen = [], set()

        def add(raw):
            tag = re.sub(r"[^\w]", "", (raw or "").lower())
            if len(tag) < 3 or len(tag) > 24 or tag in seen or tag in STOPWORDS:
                return
            seen.add(tag)
            out.append("#" + tag)

        for t in meta.get("tags") or []:
            add(t)
            if len(out) >= count:
                return out[:count]
        add(meta.get("category") or "")
        for word in re.findall(r"[A-Za-z]{5,}", meta.get("title") or ""):
            add(word)
            if len(out) >= count:
                break
        if len(out) < count and meta.get("transcript"):
            for word in re.findall(r"[A-Za-z]{6,}", meta["transcript"]):
                add(word)
                if len(out) >= count:
                    break
        return out[:count]

    def _meta_haystack(self, meta):
        return " ".join([
            meta.get("title") or "", meta.get("description") or "",
            meta.get("category") or "", " ".join(meta.get("tags") or []),
            meta.get("transcript") or "",
            self.topic.get(), self.video_heading.get(),
        ]).lower()

    def _context_depth(self, meta):
        depth = 0
        if meta.get("title"):
            depth += 1
        if meta.get("description"):
            depth += 1
        if meta.get("transcript"):
            depth += 1
        return depth

    def _matches_video(self, text, meta, need=2):
        if not text or not meta:
            return True
        hay = self._meta_haystack(meta)
        if not hay.strip():
            return True
        need = max(1, min(need, self._context_depth(meta)))
        words = {w for w in re.findall(r"[a-z]{4,}", text.lower())
                 if w not in STOPWORDS}
        return sum(1 for w in words if w in hay) >= need

    def _heading_from_caption(self, caption, meta, cue="", cfg=None):
        title = self._clean_title(meta.get("title") or "")
        if title:
            return title
        first = re.split(r"(?<=[\.\!\?])\s+", (caption or "").strip())
        first = self._clean_title(first[0]) if first else ""
        if first:
            return " ".join(first.split()[:8])
        if cfg:
            return self._ai_generate_heading(cfg, "", cue, meta)
        return cue or "Viral Reel"

    def _ensure_caption_matches_heading(self, caption, heading):
        if not caption or not heading:
            return caption
        hw = {w for w in re.findall(r"[a-z]{4,}", heading.lower())
              if w not in STOPWORDS}
        if not hw:
            return caption
        cw = {w for w in re.findall(r"[a-z]{4,}", caption.lower())}
        if hw & cw:
            return caption
        return f"{heading.rstrip('.')}. {caption}"

    def _context_block(self, meta, desc_limit=300, transcript_limit=900):
        ctx = []
        if meta.get("title"):
            ctx.append(f"Video title: {meta['title']}")
        if meta.get("channel"):
            ctx.append(f"Channel: {meta['channel']}")
        if meta.get("category"):
            ctx.append(f"Category: {meta['category']}")
        if meta.get("tags"):
            ctx.append("Video tags: " + ", ".join(meta["tags"][:12]))
        if meta.get("description"):
            ctx.append(f"Video description: {clip_text(meta['description'], desc_limit)}")
        if meta.get("transcript"):
            ctx.append(f"Transcript excerpt: "
                       f"{clip_text(meta['transcript'], transcript_limit)}")
        return "\n".join(ctx)

    # -----------------------------------------------------------------------
    # IMAGE COMPREHENSION (what is actually in the picture)
    # -----------------------------------------------------------------------
    def _image_meta_key(self, path):
        digest = self._image_fingerprint(path)
        return digest or path

    def _cached_image_meta(self, path):
        key = self._image_meta_key(path)
        with self._imgmeta_lock:
            hit = self.image_meta.get(key)
        return hit if isinstance(hit, dict) else None

    def _store_image_meta(self, path, data):
        key = self._image_meta_key(path)
        if not key:
            return
        with self._imgmeta_lock:
            existing = self.image_meta.get(key) or {}
            existing.update(data)
            self.image_meta[key] = existing
            save_json(IMAGE_META_FILE, self.image_meta)

    def _cached_image_text(self, path):
        """Stored (title, caption) for this exact picture, if any."""
        meta = self._cached_image_meta(path) or {}
        title = (meta.get("title") or "").strip()
        caption = (meta.get("caption") or "").strip()
        if title and caption:
            return title, caption
        return None

    def _store_image_text(self, path, title, caption):
        if not title and not caption:
            return
        self._store_image_meta(path, {"title": title, "caption": caption,
                                      "text_at": time.time()})

    def _image_first_frame_b64(self, path, max_side=1024):
        """Encode the first frame (GIF-safe) as base64 JPEG for vision calls."""
        try:
            if HAS_PIL:
                with Image.open(path) as im:
                    try:
                        im.seek(0)
                    except Exception:
                        pass
                    frame = im.convert("RGB")
                    if max(frame.size) > max_side:
                        ratio = max_side / max(frame.size)
                        frame = frame.resize((max(1, int(frame.width * ratio)),
                                              max(1, int(frame.height * ratio))),
                                             Image.LANCZOS)
                    buf = io.BytesIO()
                    frame.save(buf, "JPEG", quality=85)
                    return base64.b64encode(buf.getvalue()).decode()
            raw = Path(path).read_bytes()
            if len(raw) > 5 * 1024 * 1024:
                return ""
            return base64.b64encode(raw).decode()
        except Exception:
            return ""

    def _describe_image(self, path, cfg, force=False):
        """
        Learn what the picture actually contains: subject, objects, burned-in
        text, the joke, the mood. Cached by fingerprint; keywords as fallback.
        """
        if not path or not os.path.isfile(path):
            return ""
        cached = self._cached_image_meta(path)
        if cached and cached.get("description") and not force:
            return cached["description"]

        keywords = image_keywords(path)
        desc = ""
        if requests and cfg:
            b64 = self._image_first_frame_b64(path)
            if b64:
                prov = cfg.get("ai_provider", "")
                base = norm_base(cfg.get("ai_base_url", ""))
                key = cfg.get("ai_api_key", "")
                model = cfg.get("ai_model", "")
                prompt = (
                    "Look at this image and describe it precisely for a social "
                    "media writer. Cover: the main subject, notable objects, any "
                    "text or caption written on the image (transcribe it exactly), "
                    "what the joke or point is, and the mood. "
                    "Two or three plain sentences, no preamble, no bullet points."
                )
                try:
                    if prov.startswith("Ollama"):
                        r = requests.post(
                            f"{base}/api/generate",
                            json={"model": model, "prompt": prompt, "stream": False,
                                  "images": [b64],
                                  "options": {"num_predict": 200}},
                            timeout=(4, 120))
                        r.raise_for_status()
                        desc = (r.json().get("response") or "").strip()
                    elif prov == "Google Gemini":
                        if key:
                            r = requests.post(
                                f"{base}/v1beta/models/{model}:generateContent",
                                params={"key": key},
                                json={"contents": [{"parts": [
                                    {"text": prompt},
                                    {"inline_data": {"mime_type": "image/jpeg",
                                                     "data": b64}}]}],
                                    "generationConfig": {"maxOutputTokens": 220}},
                                timeout=(4, 120))
                            r.raise_for_status()
                            for cand in r.json().get("candidates") or []:
                                for part in (cand.get("content") or {}).get("parts") or []:
                                    if part.get("text"):
                                        desc = part["text"].strip()
                                        break
                                if desc:
                                    break
                    elif prov == "Anthropic":
                        if key:
                            r = requests.post(
                                f"{base}/messages",
                                headers={"x-api-key": key,
                                         "anthropic-version": "2023-06-01",
                                         "content-type": "application/json"},
                                json={"model": model, "max_tokens": 240,
                                      "messages": [{"role": "user", "content": [
                                          {"type": "image", "source": {
                                              "type": "base64",
                                              "media_type": "image/jpeg",
                                              "data": b64}},
                                          {"type": "text", "text": prompt}]}]},
                                timeout=(4, 120))
                            r.raise_for_status()
                            for part in r.json().get("content") or []:
                                if part.get("type") == "text" and part.get("text"):
                                    desc = part["text"].strip()
                                    break
                    else:
                        if key or prov == "Custom OpenAI-compatible":
                            hdr = {"Authorization": f"Bearer {key}"} if key else {}
                            r = requests.post(
                                f"{base}/chat/completions", headers=hdr,
                                json={"model": model, "max_tokens": 240,
                                      "messages": [{"role": "user", "content": [
                                          {"type": "text", "text": prompt},
                                          {"type": "image_url", "image_url": {
                                              "url": f"data:image/jpeg;base64,{b64}"}}]}]},
                                timeout=(4, 120))
                            r.raise_for_status()
                            choices = r.json().get("choices") or []
                            if choices:
                                desc = ((choices[0].get("message") or {})
                                        .get("content") or "").strip()
                except Exception as exc:
                    self._log(f"   ℹ️ Vision describe unavailable ({exc}).")

        if not desc:
            desc = keywords
        desc = re.sub(r"\s+", " ", desc or "").strip()
        if desc:
            self._store_image_meta(path, {"description": desc,
                                          "keywords": keywords,
                                          "at": time.time()})
            self._log(f"🖼️ Image understood: {clip_text(desc, 90)}")
        return desc

    def _ai_generate_image_text(self, cfg, description, keywords):
        """Return (title, caption) written to match the picture."""
        lang = cfg.get("language", "English")
        block = ""
        if description:
            block += f"What the image shows: {description}\n"
        if keywords:
            block += f"Image keywords: {keywords}\n"
        prompt = (
            "You are writing a social post for the photo/meme below.\n"
            f"{block}"
            "Write exactly two lines and nothing else:\n"
            "TITLE: a punchy title, max 8 words, no hashtags, no quotes\n"
            "CAPTION: 1-3 short sentences that fit the image and reference what is "
            "actually in it\n"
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
            title = image_title_from_keywords(keywords) or self._clean_title(
                description)[:70]
        if not caption:
            caption = (description or "").strip()
            if not caption:
                caption = f"{title}." if title else "Fresh drop."
        return clip_text(title, 90), clip_text(caption, 400)

    def _image_text_for(self, path, cfg, force=False):
        """
        Guarantee a (title, caption, alt) triple for this picture.
        Cached per fingerprint; generated fresh on a cold cache or on force.
        """
        if not path or not os.path.isfile(path):
            return "", "", ""
        if not force:
            cached = self._cached_image_text(path)
            if cached:
                title, caption = cached
                alt = (self._cached_image_meta(path) or {}).get("description") or title
                return title, caption, alt

        desc = self._describe_image(path, cfg, force=force)
        keywords = image_keywords(path)
        title, caption = self._ai_generate_image_text(cfg, desc, keywords)
        if not title:
            title = image_title_from_keywords(keywords) or "Fresh Drop"
        if not caption:
            caption = desc or f"{title}."
        self._store_image_text(path, title, caption)
        self._log(f"✍️ Title + caption ready: {clip_text(title, 60)}")
        return title, caption, (desc or keywords or title)

    def _prepare_image_content(self, cfg, image_path, meta=None):
        """Title + caption + alt text that belong to the chosen image."""
        self._set_activity("🖼️ Reading the image…")
        title, caption, alt = self._image_text_for(image_path, cfg)
        if not title:
            title = image_title_from_keywords(image_keywords(image_path)) or "Fresh Drop"
        if not caption:
            caption = alt or f"{title}."
        return caption, title, title, alt

    # -----------------------------------------------------------------------
    # TEXT-ONLY CONTENT
    # -----------------------------------------------------------------------
    def _prepare_text_content(self, cfg):
        """Pure AI copy. No video, no image, no download."""
        use_topic = bool(cfg.get("use_topic", True))
        use_heading = bool(cfg.get("use_heading", True))
        src = self.video_path.get()

        meta = {}
        if src and os.path.isfile(src) and cfg.get("match_video_text", True):
            meta = self._video_meta(src)

        topic = cfg.get("topic", "").strip() if use_topic else ""
        if use_topic and not topic:
            topic = self._topic_from_meta(meta)
        if not topic:
            topic = self._ai_generate_topic_sync(cfg)
        if topic:
            self._log(f"✍️ Text post topic: {clip_text(topic, 70)}")

        cue = self._extract_video_cue(src) if src else ""
        caption = self._get_caption()
        if not caption:
            caption = self._ai_generate_caption(cfg, topic, "", cue, meta)
            if meta:
                local = self._caption_from_meta(meta, cue, "")
                if local and not self._matches_video(caption, meta, need=2):
                    caption = local

        heading = ""
        if use_heading:
            heading = cfg.get("video_heading", "").strip()
            if not heading:
                heading = self._ai_generate_heading(cfg, topic, cue, meta)
            heading = clip_text(heading, 90)
            caption = self._ensure_caption_matches_heading(caption, heading)
        return caption, heading, topic

    # -----------------------------------------------------------------------
    # DONATION ASK
    # -----------------------------------------------------------------------
    def _donation_line(self, cfg):
        """A short, good-sounding ask with the operator's own link."""
        url = (cfg.get("donation_url") or "").strip()
        if not url:
            return ""
        style = cfg.get("donation_style", DEFAULT_DONATION_STYLE)
        cache_key = f"{style}|{url}"
        with self._donation_lock:
            hit = self._donation_cache.get(cache_key)
        if hit:
            return hit

        raw = self._call_ai_raw(
            f"Write ONE short social-media line (max 18 words) asking readers to "
            f"support the creator with a donation. Style: {style}. Warm and "
            f"confident, never begging. End with the link {url}. "
            "Return only the line, no quotes.", cfg, max_tokens=70) or ""
        line = raw.strip().strip('"').strip("'").splitlines()[0] if raw.strip() else ""
        if not line or url not in line:
            tmpl = random.choice(DONATION_TEMPLATES.get(style)
                                 or DONATION_TEMPLATES[DEFAULT_DONATION_STYLE])
            line = tmpl.format(url=url)
        with self._donation_lock:
            self._donation_cache[cache_key] = line
        return line

    def _ai_generate_thankyou(self, cfg, who, liked_text=""):
        """Personalised thank-you DM carrying the donation link."""
        url = (cfg.get("donation_url") or "").strip()
        style = cfg.get("donation_style", DEFAULT_DONATION_STYLE)
        prompt = (
            f"Write a short, warm direct message (max 45 words) thanking "
            f"{who or 'someone'} for liking a post. Style: {style}. Sound human, "
            "not corporate, no emoji spam. "
            + (f"End by inviting them to support the work here: {url}. " if url else "")
            + "Return only the message."
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=110) or ""
        msg = raw.strip().strip('"').strip("'")
        if not msg:
            msg = "Thanks so much for the like — it genuinely helps. "
            if not url:
                msg = "Thanks so much for the like — it genuinely helps!"
            else:
                msg += f"If you'd like to support more of this: {url}"
        if url and url not in msg:
            msg = f"{msg.rstrip()} {url}"
        return clip_text(msg, 280)

    # -----------------------------------------------------------------------
    # DYNAMIC QUERIES
    # -----------------------------------------------------------------------
    def _refresh_queries_on_launch(self):
        try:
            qs = _pick_fresh_queries(6)
            if getattr(self, "queries_text", None):
                self.queries_text.delete("1.0", "end")
                self.queries_text.insert("1.0", "\n".join(qs))
                self._snapshot_cfg()
                self._log(f"🎲 Launch queries (fresh): {' | '.join(qs)}")
        except Exception as exc:
            self._log(f"Launch query refresh failed: {exc}")

    def _refresh_queries_on_failure(self):
        try:
            qs = _pick_fresh_queries(6)
            if getattr(self, "queries_text", None):
                self.queries_text.delete("1.0", "end")
                self.queries_text.insert("1.0", "\n".join(qs))
                self._snapshot_cfg()
                self._log(f"🔄 Failure → new queries: {' | '.join(qs)}")
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # DAILY TIMER
    # -----------------------------------------------------------------------
    def _start_daily_timer(self):
        if self._closing:
            return
        self._daily_timer_job = self.after(1000, self._daily_tick)

    def _daily_tick(self):
        if self._closing:
            return
        try:
            self._update_daily_ui()
            self._update_growth_stats()
        except Exception:
            pass
        self._daily_timer_job = self.after(1000, self._daily_tick)

    def _update_daily_ui(self):
        rows = getattr(self, "daily_rows", None)
        if not rows:
            return
        reset_secs = _next_reset_seconds()
        c = self.theme()
        for plat, widgets in rows.items():
            try:
                allowed, until, count, limit = self.daily_state.can_post(plat)
                widgets["count"].configure(text=f"{count} / {limit}")
                if allowed:
                    status = f"✅ Ready ({limit - count} left)"
                    timer = f"↻ resets in {fmt_countdown(reset_secs)}"
                    widgets["status"].configure(fg=c["success"])
                    widgets["timer"].configure(fg=c["muted"])
                else:
                    status = "⏸ Blocked"
                    timer = f"⏳ available in {fmt_countdown(until)}"
                    widgets["status"].configure(fg=c["danger"])
                    widgets["timer"].configure(fg=c["danger"])
                widgets["status"].configure(text=status)
                widgets["timer"].configure(text=timer)
                try:
                    cur = int(self.daily_limit_vars[plat].get())
                    if cur != limit:
                        self.daily_state.set_limit(plat, cur)
                except Exception:
                    pass
            except Exception:
                pass
        try:
            blocked = [p for p in PLATFORMS if not self.daily_state.can_post(p)[0]]
            if blocked and not self.scheduler_running:
                self.status_var.set(
                    f"⏸ {len(blocked)} platform(s) at daily limit — "
                    f"auto-resume in {fmt_countdown(reset_secs)}")
        except Exception:
            pass

    def _reset_daily_click(self):
        self.daily_state.reset_all_counts()
        self._update_daily_ui()
        self._log("🔄 Daily counters reset for all platforms.")
        self._set_activity("🔄 Daily counters reset")

    def _daily_limit_changed(self, platform):
        try:
            val = int(self.daily_limit_vars[platform].get())
            val = max(1, min(1000, val))
            self.daily_state.set_limit(platform, val)
            self.daily_limit_vars[platform].set(str(val))
            self._log(f"📊 {platform} daily limit set to {val}")
        except Exception:
            try:
                self.daily_limit_vars[platform].set(
                    str(self.daily_state.get_limit(platform)))
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # PLATFORM IN-FLIGHT GUARD
    # -----------------------------------------------------------------------
    def _acquire_platform(self, platform):
        with self._in_flight_lock:
            if platform in self._in_flight:
                return False
            self._in_flight.add(platform)
            return True

    def _release_platform(self, platform):
        with self._in_flight_lock:
            self._in_flight.discard(platform)

    # -----------------------------------------------------------------------
    # WIDGET FACTORIES
    # -----------------------------------------------------------------------
    def _mk_label(self, parent, key, kind="muted", **kw):
        w = tk.Label(parent, text=self._t(key), anchor="w", **kw)
        self._themed_tk.append((w, kind))
        self._reg(w, key)
        return w

    def _mk_text(self, parent, height=4, **kw):
        w = tk.Text(parent, height=height, wrap="word", relief="flat", borderwidth=1,
                    highlightthickness=1, font=(self.font_family, 9), **kw)
        self._themed_tk.append((w, "text"))
        return w

    def _mk_button(self, parent, key, command, style="normal", **kw):
        c = self.theme()
        bg = {"primary": c["btn_bg"], "success": c["success"],
              "danger": c["danger"], "normal": c["card"]}.get(style, c["card"])
        fg = {"primary": c["btn_fg"], "success": c["success_fg"],
              "danger": c["danger_fg"], "normal": c["fg"]}.get(style, c["fg"])
        btn = tk.Button(parent, text=self._t(key), command=command, bg=bg, fg=fg,
                        activebackground=c["accent2"], activeforeground=c["bg"],
                        relief="flat", highlightthickness=1,
                        highlightbackground=c["border"],
                        font=(self.font_family, 8, "bold"), cursor="hand2",
                        padx=6, pady=2, **kw)
        self._themed_tk.append((btn, "button"))
        self._reg(btn, key)
        return btn

    # -----------------------------------------------------------------------
    # UI BUILD
    # -----------------------------------------------------------------------
    def _build_ui(self):
        self._themed_panels = []
        self._themed_tk = []
        self.theme_buttons = {}
        self.daily_rows = {}

        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=1)
        self.grid_rowconfigure(3, weight=0)
        self.grid_columnconfigure(0, weight=1)

        self.bg_canvas = AnimatedBackground(self, self)
        self.bg_canvas.place(x=0, y=0, relwidth=1, relheight=1)

        top = tk.Frame(self, padx=10, pady=6)
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(1, weight=1)
        self._themed_tk.append((top, "bgframe"))

        self.title_label = tk.Label(top, text=self._t("app_title"),
                                    font=(self.font_family, 15, "bold"))
        self.title_label.grid(row=0, column=0, sticky="w")
        self._themed_tk.append((self.title_label, "logo"))

        self.badge_label = tk.Label(top, textvariable=self.ai_mode_badge,
                                    font=(self.font_family, 9, "bold"), padx=8, pady=2)
        self.badge_label.grid(row=0, column=2, padx=6)
        self._themed_tk.append((self.badge_label, "label"))

        self.lang_box = ttk.Combobox(top, textvariable=self.language, values=LANG_ORDER,
                                     width=10, state="readonly")
        self.lang_box.grid(row=0, column=3, padx=4)
        self.lang_box.bind("<<ComboboxSelected>>", lambda e: self._on_language_change())

        donate = tk.Button(top, text=self._t("donate"),
                           command=lambda: webbrowser.open(DONATE_URL),
                           relief="flat", font=(self.font_family, 8, "bold"))
        donate.grid(row=0, column=4, padx=4)
        self._themed_tk.append((donate, "button"))
        self._reg(donate, "donate")

        act = tk.Frame(self, padx=10, pady=2)
        act.grid(row=1, column=0, sticky="ew")
        self._themed_tk.append((act, "bgframe"))
        tk.Label(act, text="📡", font=(self.font_family, 9),
                 bg=self.theme()["bg"], fg=self.theme()["accent"]).pack(side="left")
        self.activity_label = tk.Label(act, textvariable=self.activity_var,
                                       anchor="w", font=(self.font_family, 9, "bold"))
        self.activity_label.pack(side="left", padx=6, fill="x", expand=True)
        self._themed_tk.append((self.activity_label, "muted"))

        main = tk.Frame(self, padx=8, pady=4)
        main.grid(row=2, column=0, sticky="nsew")
        main.grid_columnconfigure(0, weight=4)
        main.grid_columnconfigure(1, weight=5)
        main.grid_rowconfigure(0, weight=1)
        self._themed_tk.append((main, "bgframe"))

        self.left_scroll = ScrollableFrame(main, self)
        self.left_scroll.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._themed_tk.append((self.left_scroll, "bgframe"))
        self._themed_tk.append((self.left_scroll.canvas, "canvas"))
        self._themed_tk.append((self.left_scroll.inner, "bgframe"))
        left = self.left_scroll.inner

        self._build_platform_creds_panel(left)
        self._build_ai_panel(left)
        self._build_money_panel(left)
        self._build_campaign_panel(left)
        self._build_search_panel(left)

        right = tk.Frame(main)
        right.grid(row=0, column=1, sticky="nsew")
        self._themed_tk.append((right, "bgframe"))

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)
        self.notebook = nb

        self._build_composer_tab(nb)
        self._build_autoposter_tab(nb)
        self._build_money_tab(nb)
        self._build_library_tab(nb)
        self._build_log_tab(nb)
        self._build_accounts_tab(nb)
        self._build_daily_limits_tab(nb)
        self._build_themes_tab(nb)

        bottom = tk.Frame(self, padx=10, pady=4)
        bottom.grid(row=3, column=0, sticky="ew")
        self._themed_tk.append((bottom, "bgframe"))
        self.status_label = tk.Label(bottom, textvariable=self.status_var, anchor="w",
                                     font=(self.font_family, 9, "bold"))
        self.status_label.pack(side="left", fill="x", expand=True)
        self._themed_tk.append((self.status_label, "muted"))
        self.progress = ttk.Progressbar(bottom, mode="indeterminate", length=150)
        self.progress.pack(side="right", padx=4)

    def _tab(self, nb, key):
        tab = tk.Frame(nb)
        nb.add(tab, text=self._t(key))
        self._themed_tk.append((tab, "bgframe"))
        self._i18n_tabs.append((nb, tab, key))
        return tab

    def _panel(self, parent, key):
        p = NeonPanel(parent, key, self)
        p.pack(fill="x", pady=3, padx=2)
        self._themed_panels.append(p)
        return p

    def _build_platform_creds_panel(self, parent):
        p = self._panel(parent, "panel_platform")
        top_row = tk.Frame(p.body)
        top_row.pack(fill="x", pady=(0, 4))
        self._themed_tk.append((top_row, "frame"))
        box = ttk.Combobox(top_row, textvariable=self.active_platform, values=PLATFORMS,
                           state="readonly", width=16)
        box.pack(side="left", fill="x", expand=True)
        box.bind("<<ComboboxSelected>>", lambda e: self._on_platform_change())
        self._mk_button(top_row, "btn_test", self._test_active_platform).pack(
            side="left", padx=(4, 0))
        self._mk_button(top_row, "btn_test_post", self._test_real_post_click).pack(
            side="left", padx=(4, 0))

        self.creds_panel = p
        self.creds_holder = tk.Frame(p.body)
        self.creds_holder.pack(fill="x")
        self._themed_tk.append((self.creds_holder, "frame"))
        self.creds_widgets = {}

        for plat, fields in PLATFORM_CREDS.items():
            holder = tk.Frame(self.creds_holder)
            self._themed_tk.append((holder, "frame"))
            holder.grid_columnconfigure(0, weight=1)
            holder.grid_columnconfigure(1, weight=1)
            for idx, (key, label) in enumerate(fields):
                cell = tk.Frame(holder)
                cell.grid(row=idx // 2, column=idx % 2, sticky="ew",
                          padx=(0, 4) if idx % 2 == 0 else 0, pady=1)
                self._themed_tk.append((cell, "frame"))
                lab = tk.Label(cell, text=label, anchor="w", font=(self.font_family, 8))
                lab.pack(fill="x")
                self._themed_tk.append((lab, "muted"))
                secret = ("token" in key) or ("secret" in key) or ("password" in key)
                ttk.Entry(cell, textvariable=self.cred_vars[plat][key],
                          show="*" if secret else "").pack(fill="x")
            self.creds_widgets[plat] = holder

    def _on_platform_change(self):
        plat = self.active_platform.get()
        for name, holder in self.creds_widgets.items():
            if name == plat:
                holder.pack(fill="x")
            else:
                holder.pack_forget()
        self._snapshot_cfg()

    def _build_ai_panel(self, parent):
        p = self._panel(parent, "panel_ai")
        row1 = tk.Frame(p.body)
        row1.pack(fill="x", pady=(0, 3))
        self._themed_tk.append((row1, "frame"))
        row1.grid_columnconfigure(0, weight=1)
        row1.grid_columnconfigure(1, weight=2)

        c0 = tk.Frame(row1)
        c0.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._themed_tk.append((c0, "frame"))
        self._mk_label(c0, "lbl_provider", "muted", font=(self.font_family, 8)).pack(fill="x")
        prov = ttk.Combobox(c0, textvariable=self.provider, values=AI_PROVIDERS,
                            state="readonly")
        prov.pack(fill="x")
        prov.bind("<<ComboboxSelected>>", lambda e: self._on_provider_change())

        c1 = tk.Frame(row1)
        c1.grid(row=0, column=1, sticky="ew")
        self._themed_tk.append((c1, "frame"))
        self._mk_label(c1, "lbl_model", "muted", font=(self.font_family, 8)).pack(fill="x")
        mrow = tk.Frame(c1)
        mrow.pack(fill="x")
        self._themed_tk.append((mrow, "frame"))
        self.model_box = ttk.Combobox(mrow, textvariable=self.ai_model,
                                      values=AI_MODELS.get(self.provider.get(), ["default"]))
        self.model_box.pack(side="left", fill="x", expand=True)
        self._mk_button(mrow, "lbl_list_models", self._list_models_click).pack(
            side="left", padx=(3, 0))

        row2 = tk.Frame(p.body)
        row2.pack(fill="x", pady=(0, 2))
        self._themed_tk.append((row2, "frame"))
        row2.grid_columnconfigure(0, weight=1)
        row2.grid_columnconfigure(1, weight=1)

        b0 = tk.Frame(row2)
        b0.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._themed_tk.append((b0, "frame"))
        self._mk_label(b0, "lbl_base_url", "muted", font=(self.font_family, 8)).pack(fill="x")
        ttk.Entry(b0, textvariable=self.base_url).pack(fill="x")

        b1 = tk.Frame(row2)
        b1.grid(row=0, column=1, sticky="ew")
        self._themed_tk.append((b1, "frame"))
        self._mk_label(b1, "lbl_api_key", "muted", font=(self.font_family, 8)).pack(fill="x")
        ttk.Entry(b1, textvariable=self.api_key, show="*").pack(fill="x")

    def _build_money_panel(self, parent):
        p = self._panel(parent, "panel_money")
        self._mk_label(p.body, "lbl_donation_url", "muted",
                       font=(self.font_family, 8)).pack(fill="x")
        ttk.Entry(p.body, textvariable=self.donation_url).pack(fill="x", pady=(0, 3))

        srow = tk.Frame(p.body)
        srow.pack(fill="x", pady=(0, 3))
        self._themed_tk.append((srow, "frame"))
        self._mk_label(srow, "lbl_donation_style", "muted",
                       font=(self.font_family, 8)).pack(side="left")
        st = ttk.Combobox(srow, textvariable=self.donation_style,
                          values=DONATION_STYLES, state="readonly", width=10)
        st.pack(side="left", padx=4)
        st.bind("<<ComboboxSelected>>", lambda e: self._snapshot_cfg())

        cb = ttk.Checkbutton(p.body, text=self._t("chk_donation_in_post"),
                             variable=self.donation_in_post,
                             command=self._snapshot_cfg)
        cb.pack(anchor="w")
        self._reg(cb, "chk_donation_in_post")

        cb2 = ttk.Checkbutton(p.body, text=self._t("chk_auto_likeback"),
                              variable=self.auto_likeback,
                              command=self._snapshot_cfg)
        cb2.pack(anchor="w")
        self._reg(cb2, "chk_auto_likeback")

        cb3 = ttk.Checkbutton(p.body, text=self._t("chk_ai_thanks"),
                              variable=self.ai_thanks,
                              command=self._snapshot_cfg)
        cb3.pack(anchor="w")
        self._reg(cb3, "chk_ai_thanks")

        grow = tk.Frame(p.body)
        grow.pack(fill="x", pady=(3, 0))
        self._themed_tk.append((grow, "frame"))
        self._mk_label(grow, "lbl_growth_interval", "muted",
                       font=(self.font_family, 8)).pack(side="left")
        ttk.Spinbox(grow, from_=3, to=240, width=5,
                    textvariable=self.growth_interval,
                    command=self._snapshot_cfg).pack(side="left", padx=(2, 8))
        self._mk_label(grow, "lbl_growth_cap", "muted",
                       font=(self.font_family, 8)).pack(side="left")
        ttk.Spinbox(grow, from_=1, to=500, width=5,
                    textvariable=self.growth_cap,
                    command=self._snapshot_cfg).pack(side="left", padx=2)

    def _build_campaign_panel(self, parent):
        p = self._panel(parent, "panel_campaign")

        head_row = tk.Frame(p.body)
        head_row.pack(fill="x", pady=(0, 3))
        self._themed_tk.append((head_row, "frame"))
        cm = ttk.Checkbutton(head_row, text=self._t("chk_match_video"),
                             variable=self.match_video_text,
                             command=self._snapshot_cfg)
        cm.pack(side="left", padx=(0, 12))
        self._reg(cm, "chk_match_video")
        co = ttk.Checkbutton(head_row, text=self._t("chk_overlay"),
                             variable=self.burn_overlay,
                             command=self._snapshot_cfg)
        co.pack(side="left", padx=(0, 12))
        self._reg(co, "chk_overlay")
        ct = ttk.Checkbutton(head_row, text=self._t("chk_use_topic"),
                             variable=self.use_topic, command=self._on_use_toggle)
        ct.pack(side="left", padx=(0, 12))
        self._reg(ct, "chk_use_topic")
        ch = ttk.Checkbutton(head_row, text=self._t("chk_use_heading"),
                             variable=self.use_heading, command=self._on_use_toggle)
        ch.pack(side="left")
        self._reg(ch, "chk_use_heading")

        self._mk_label(p.body, "lbl_topic", "muted", font=(self.font_family, 8)).pack(fill="x")
        trow = tk.Frame(p.body)
        trow.pack(fill="x", pady=(0, 3))
        self._themed_tk.append((trow, "frame"))
        self.topic_entry = ttk.Entry(trow, textvariable=self.topic)
        self.topic_entry.pack(side="left", fill="x", expand=True)
        self.bg_topic_btn = self._mk_button(trow, "btn_ai_topic", self._ai_pick_topic_click)
        self.bg_topic_btn.pack(side="left", padx=(3, 0))

        self._mk_label(p.body, "lbl_heading", "muted", font=(self.font_family, 8)).pack(fill="x")
        self.heading_entry = ttk.Entry(p.body, textvariable=self.video_heading)
        self.heading_entry.pack(fill="x", pady=(0, 4))

        grid = tk.Frame(p.body)
        grid.pack(fill="x", pady=(0, 4))
        self._themed_tk.append((grid, "frame"))
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=2)
        grid.grid_columnconfigure(2, weight=2)

        g0 = tk.Frame(grid)
        g0.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._themed_tk.append((g0, "frame"))
        self._mk_label(g0, "lbl_hashtags", "muted", font=(self.font_family, 8)).pack(fill="x")
        ttk.Spinbox(g0, from_=1, to=12, textvariable=self.hashtag_count,
                    width=5, command=self._snapshot_cfg).pack(fill="x")

        g1 = tk.Frame(grid)
        g1.grid(row=0, column=1, sticky="ew", padx=(0, 4))
        self._themed_tk.append((g1, "frame"))
        self._mk_label(g1, "lbl_target", "muted", font=(self.font_family, 8)).pack(fill="x")
        trow1 = tk.Frame(g1)
        trow1.pack(fill="x")
        self._themed_tk.append((trow1, "frame"))
        tgt = ttk.Combobox(trow1, textvariable=self.video_target, values=TARGET_LENGTHS,
                           state="readonly", width=8)
        tgt.pack(side="left", fill="x", expand=True)
        tgt.bind("<<ComboboxSelected>>", lambda e: self._snapshot_cfg())
        cst = ttk.Entry(trow1, textvariable=self.custom_target, width=6)
        cst.pack(side="left", padx=(2, 0))
        cst.bind("<FocusOut>", lambda e: self._snapshot_cfg())
        cst.bind("<Return>", lambda e: self._snapshot_cfg())

        g2 = tk.Frame(grid)
        g2.grid(row=0, column=2, sticky="ew")
        self._themed_tk.append((g2, "frame"))
        self._mk_label(g2, "lbl_orientation", "muted", font=(self.font_family, 8)).pack(fill="x")
        ob = ttk.Combobox(g2, textvariable=self.orientation, values=ORIENTATIONS,
                          state="readonly")
        ob.pack(fill="x")
        ob.bind("<<ComboboxSelected>>", lambda e: self._snapshot_cfg())

        cb_grid = tk.Frame(p.body)
        cb_grid.pack(fill="x", pady=2)
        self._themed_tk.append((cb_grid, "frame"))
        cb_grid.grid_columnconfigure(0, weight=1)
        cb_grid.grid_columnconfigure(1, weight=1)

        checks = [
            ("chk_auto_hashtags", self.auto_hashtags),
            ("chk_recreate", self.auto_recreate),
            ("chk_verify", self.verify_posts),
            ("chk_retry", self.retry_fail),
            ("chk_rotate", self.rotate_queries),
            ("chk_force", self.force_render),
            ("chk_auto_queries", self.auto_refresh_queries),
        ]
        for idx, (key, var) in enumerate(checks):
            cb = ttk.Checkbutton(cb_grid, text=self._t(key), variable=var,
                                 command=self._snapshot_cfg)
            cb.grid(row=idx // 2, column=idx % 2, sticky="w", padx=2, pady=1)
            self._reg(cb, key)

    def _build_search_panel(self, parent):
        p = self._panel(parent, "panel_search")
        self._mk_label(p.body, "lbl_queries", "muted", font=(self.font_family, 8)).pack(fill="x")
        self.queries_text = self._mk_text(p.body, height=4)
        self.queries_text.pack(fill="x", pady=(1, 3))
        self.queries_text.insert("1.0", "\n".join(self.cfg.get("search_queries")
                                                  or _pick_fresh_queries(6)))
        row = tk.Frame(p.body)
        row.pack(fill="x")
        self._themed_tk.append((row, "frame"))
        self._mk_button(row, "btn_save_queries", self._snapshot_cfg).pack(
            side="left", fill="x", expand=True, padx=(0, 2))
        self._mk_button(row, "btn_ai_queries", self._ai_generate_queries_click).pack(
            side="left", fill="x", expand=True, padx=(0, 2))
        self._mk_button(row, "btn_clear_queries", self._clear_queries_click, "danger").pack(
            side="left", fill="x", expand=True)

    def _clear_queries_click(self):
        try:
            self.queries_text.delete("1.0", "end")
            self._snapshot_cfg()
            self._log("🧹 Search queries cleared (defaults will be used as fallback).")
            self._set_activity("🧹 Queries cleared")
        except Exception as exc:
            self._log(f"Clear queries failed: {exc}")

    def _build_composer_tab(self, nb):
        tab = self._tab(nb, "tab_composer")
        wrap = tk.Frame(tab)
        wrap.pack(fill="both", expand=True, padx=6, pady=6)
        self._themed_tk.append((wrap, "bgframe"))

        row = tk.Frame(wrap)
        row.pack(fill="x", pady=(0, 4))
        self._themed_tk.append((row, "bgframe"))
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)

        c0 = tk.Frame(row)
        c0.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._themed_tk.append((c0, "bgframe"))
        self._mk_label(c0, "lbl_video_url", "muted", font=(self.font_family, 8)).pack(fill="x")
        self.video_url_entry = ttk.Entry(c0, textvariable=self.video_url)
        self.video_url_entry.pack(fill="x")
        self.video_url_entry.bind("<FocusOut>", lambda e: self._on_url_edited())
        self.video_url_entry.bind("<Return>", lambda e: self._on_url_edited())

        c1 = tk.Frame(row)
        c1.grid(row=0, column=1, sticky="ew")
        self._themed_tk.append((c1, "bgframe"))
        self._mk_label(c1, "lbl_news_url", "muted", font=(self.font_family, 8)).pack(fill="x")
        nrow = tk.Frame(c1)
        nrow.pack(fill="x")
        self._themed_tk.append((nrow, "bgframe"))
        ttk.Entry(nrow, textvariable=self.news_url).pack(side="left", fill="x", expand=True)
        self._mk_button(nrow, "btn_fetch_news", self._fetch_news_article).pack(
            side="left", padx=(3, 0))

        qrow = tk.Frame(wrap)
        qrow.pack(fill="x", pady=(2, 4))
        self._themed_tk.append((qrow, "bgframe"))
        self._mk_label(qrow, "lbl_manual_query", "muted",
                       font=(self.font_family, 8)).pack(side="left", padx=(0, 4))
        self.manual_query_entry = ttk.Entry(qrow, textvariable=self.manual_query)
        self.manual_query_entry.pack(side="left", fill="x", expand=True)
        self.manual_query_entry.bind("<Return>", lambda e: self._manual_search_click())
        self._mk_button(qrow, "btn_search", self._manual_search_click, "primary").pack(
            side="left", padx=(3, 0))

        opts = tk.Frame(wrap)
        opts.pack(fill="x", pady=3)
        self._themed_tk.append((opts, "bgframe"))
        cb1 = ttk.Checkbutton(opts, text=self._t("chk_video_url"),
                              variable=self.inc_video_url,
                              command=self._snapshot_cfg)
        cb1.pack(side="left", padx=(0, 12))
        self._reg(cb1, "chk_video_url")
        cb2 = ttk.Checkbutton(opts, text=self._t("chk_news_url"),
                              variable=self.inc_news_url,
                              command=self._snapshot_cfg)
        cb2.pack(side="left", padx=(0, 12))
        self._reg(cb2, "chk_news_url")

        imgchk = ttk.Checkbutton(opts, text=self._t("chk_send_image"),
                                 variable=self.send_image,
                                 command=self._on_send_image_toggle)
        imgchk.pack(side="left", padx=(0, 12))
        self._reg(imgchk, "chk_send_image")

        txtchk = ttk.Checkbutton(opts, text=self._t("chk_text_only"),
                                 variable=self.text_only,
                                 command=self._on_text_only_toggle)
        txtchk.pack(side="left")
        self._reg(txtchk, "chk_text_only")

        mrow = tk.Frame(wrap)
        mrow.pack(fill="x", pady=2)
        self._themed_tk.append((mrow, "bgframe"))
        mp = ttk.Checkbutton(mrow, text=self._t("chk_multipost_accounts"),
                             variable=self.multipost_accounts,
                             command=self._snapshot_cfg)
        mp.pack(side="left")
        self._reg(mp, "chk_multipost_accounts")

        # Image / meme picker with Google Images search
        img_box = tk.Frame(wrap)
        img_box.pack(fill="x", pady=(2, 4))
        self._themed_tk.append((img_box, "bgframe"))
        self._mk_label(img_box, "lbl_images", "muted",
                       font=(self.font_family, 8)).pack(fill="x")

        find_row = tk.Frame(img_box)
        find_row.pack(fill="x", pady=(0, 2))
        self._themed_tk.append((find_row, "bgframe"))
        self._mk_label(find_row, "lbl_image_query", "muted",
                       font=(self.font_family, 8)).pack(side="left", padx=(0, 4))
        self.image_query_entry = ttk.Entry(find_row, textvariable=self.image_query)
        self.image_query_entry.pack(side="left", fill="x", expand=True)
        self.image_query_entry.bind("<Return>", lambda e: self._find_images_click())
        self._mk_button(find_row, "btn_find_images", self._find_images_click,
                        "primary").pack(side="left", padx=(3, 0))
        ttk.Spinbox(find_row, from_=1, to=20, width=4,
                    textvariable=self.image_find_count).pack(side="left", padx=(3, 0))

        list_row = tk.Frame(img_box)
        list_row.pack(fill="x")
        self._themed_tk.append((list_row, "bgframe"))
        self.image_list = tk.Listbox(list_row, height=4, exportselection=False)
        self.image_list.pack(side="left", fill="x", expand=True)
        self._themed_tk.append((self.image_list, "text"))
        self.image_list.bind("<<ListboxSelect>>", self._on_image_select)
        img_btns = tk.Frame(list_row)
        img_btns.pack(side="left", padx=(4, 0), fill="y")
        self._themed_tk.append((img_btns, "bgframe"))
        self._mk_button(img_btns, "btn_add_images", self._add_images).pack(fill="x", pady=1)
        self._mk_button(img_btns, "btn_clear_images", self._clear_images,
                        "danger").pack(fill="x", pady=1)
        self._mk_button(img_btns, "btn_reset_used_images", self._reset_used_images
                        ).pack(fill="x", pady=1)

        self.image_count_label = tk.Label(img_box, text="0 image(s)")
        self.image_count_label.pack(fill="x")
        self._themed_tk.append((self.image_count_label, "muted"))

        self._mk_label(wrap, "lbl_post_text", "muted", font=(self.font_family, 8)).pack(fill="x")
        self.post_text = self._mk_text(wrap, height=7)
        self.post_text.pack(fill="both", expand=True, pady=4)
        self.post_text.bind("<<Modified>>", self._on_caption_modified)

        self._mk_label(wrap, "lbl_instructions", "muted",
                       font=(self.font_family, 8)).pack(fill="x")
        self.instructions_text = self._mk_text(wrap, height=2)
        self.instructions_text.pack(fill="x", pady=(0, 4))

        tools = tk.Frame(wrap)
        tools.pack(fill="x", pady=2)
        self._themed_tk.append((tools, "bgframe"))
        for key, fn in (("btn_ai_caption", self._tool_ai_caption),
                        ("btn_polish", self._tool_polish),
                        ("btn_add_hashtags", self._tool_hashtags),
                        ("btn_clear_caption", self._tool_clear_caption)):
            self._mk_button(tools, key, fn).pack(side="left", padx=2)

        act = tk.Frame(wrap)
        act.pack(fill="x", pady=6)
        self._themed_tk.append((act, "bgframe"))
        self._mk_button(act, "btn_post_now", lambda: self._post_now(), "primary").pack(
            side="left", fill="x", expand=True, padx=(0, 4))
        self._mk_button(act, "btn_fetch", self._fetch_fresh_click).pack(side="left", padx=2)
        self._mk_button(act, "btn_render", self._render_click).pack(side="left", padx=2)

        self.char_label = tk.Label(wrap, text="0", anchor="e")
        self.char_label.pack(fill="x")
        self._themed_tk.append((self.char_label, "muted"))

        self._refresh_image_list()

    def _on_send_image_toggle(self):
        if self.send_image.get():
            self.text_only.set(False)
            unused = len(self._unused_images())
            self._log(f"📷 Image mode on — {unused} unused image(s) available.")
            self._set_activity("📷 Image mode armed")
            if unused == 0:
                self._log("🖼️ Library empty — the next post will auto-fetch images.")
        else:
            self._set_activity("🎬 Video mode")
        self._snapshot_cfg()

    def _on_text_only_toggle(self):
        if self.text_only.get():
            self.send_image.set(False)
            self._log("✍️ Text-only mode on — AI writes the whole post.")
            self._set_activity("✍️ Text-only mode")
        else:
            self._set_activity("🎬 Video mode")
        self._snapshot_cfg()

    def _build_autoposter_tab(self, nb):
        tab = self._tab(nb, "tab_autoposter")
        p = self._panel(tab, "panel_activity")
        row = tk.Frame(p.body)
        row.pack(fill="x", pady=2)
        self._themed_tk.append((row, "frame"))
        self._mk_label(row, "lbl_interval", "muted", font=(self.font_family, 8)).pack(side="left")
        spin = ttk.Spinbox(row, from_=1, to=48, textvariable=self.posts_per_hour,
                           width=5, command=self._on_rate_change)
        spin.pack(side="left", padx=4)
        spin.bind("<FocusOut>", lambda e: self._on_rate_change())
        self.rate_label = tk.Label(row, text="", anchor="w")
        self.rate_label.pack(side="left", padx=6)
        self._themed_tk.append((self.rate_label, "muted"))

        btns = tk.Frame(p.body)
        btns.pack(fill="x", pady=4)
        self._themed_tk.append((btns, "frame"))
        self.start_btn = self._mk_button(btns, "btn_start", self._start_scheduler, "success")
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.stop_btn = self._mk_button(btns, "btn_stop", self._stop_scheduler, "danger")
        self.stop_btn.pack(side="left", fill="x", expand=True)
        self.stop_btn.configure(state="disabled")

        self.sched_progress = ttk.Progressbar(p.body, mode="determinate", maximum=100)
        self.sched_progress.pack(fill="x", pady=3)
        sched_lbl = tk.Label(p.body, textvariable=self.sched_text, anchor="w")
        sched_lbl.pack(fill="x")
        self._themed_tk.append((sched_lbl, "muted"))

        p2 = self._panel(tab, "panel_activity")
        self.feed_text = self._mk_text(p2.body, height=12)
        self.feed_text.pack(fill="both", expand=True)
        self.feed_text.configure(state="disabled")

    def _build_money_tab(self, nb):
        tab = self._tab(nb, "tab_money")

        info = tk.Label(
            tab, anchor="w", justify="left", wraplength=520,
            font=(self.font_family, 9),
            text=("How this earns:\n"
                  "1. Put your own donation link above.\n"
                  "2. The engine reads everyone who liked your recent posts.\n"
                  "3. It likes that person's newest post back, so they see you.\n"
                  "4. It sends them a warm, AI-written thank-you carrying your link.\n"
                  "5. Nobody is liked or thanked twice — the ledger is permanent.\n"
                  "Bluesky and Mastodon are fully wired. Other platforms log a note."))
        info.pack(fill="x", padx=8, pady=(8, 6))
        self._themed_tk.append((info, "muted"))

        row = tk.Frame(tab)
        row.pack(fill="x", padx=8, pady=2)
        self._themed_tk.append((row, "bgframe"))
        self.growth_start_btn = self._mk_button(
            row, "btn_growth_start", self._start_growth, "success")
        self.growth_start_btn.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self.growth_stop_btn = self._mk_button(
            row, "btn_growth_stop", self._stop_growth, "danger")
        self.growth_stop_btn.pack(side="left", fill="x", expand=True)
        self.growth_stop_btn.configure(state="disabled")

        row2 = tk.Frame(tab)
        row2.pack(fill="x", padx=8, pady=2)
        self._themed_tk.append((row2, "bgframe"))
        self._mk_button(row2, "btn_growth_scan", self._growth_scan_click,
                        "primary").pack(side="left", fill="x", expand=True, padx=(0, 3))
        self._mk_button(row2, "btn_growth_dry", self._growth_dry_click
                        ).pack(side="left", fill="x", expand=True)

        self.growth_stats_label = tk.Label(tab, textvariable=self.growth_stats_var,
                                           anchor="w", justify="left",
                                           font=(self.font_family, 9, "bold"))
        self.growth_stats_label.pack(fill="x", padx=8, pady=(6, 2))
        self._themed_tk.append((self.growth_stats_label, "label"))

        self.growth_log = self._mk_text(tab, height=14)
        self.growth_log.pack(fill="both", expand=True, padx=8, pady=6)
        self.growth_log.configure(state="disabled")

        self._update_growth_stats()

    def _build_daily_limits_tab(self, nb):
        tab = self._tab(nb, "tab_daily")
        info = tk.Label(
            tab, anchor="w", justify="left", font=(self.font_family, 9),
            text=("Per-platform daily posting thresholds. When a platform hits its "
                  "limit, posts to it are skipped until local midnight (reset time). "
                  "The scheduler resumes automatically when the timer hits 0. "
                  "Each row shows a live countdown to when that platform is usable again."))
        info.pack(fill="x", padx=8, pady=(8, 4))
        self._themed_tk.append((info, "muted"))

        header = tk.Frame(tab)
        header.pack(fill="x", padx=8, pady=(4, 2))
        self._themed_tk.append((header, "bgframe"))
        for idx, wgt in enumerate((2, 1, 2, 2, 3)):
            header.grid_columnconfigure(idx, weight=wgt)
        for idx, txt in enumerate(("Platform", "Limit", "Today", "Status", "Timer")):
            lbl = tk.Label(header, text=txt, anchor="w",
                           font=(self.font_family, 9, "bold"))
            lbl.grid(row=0, column=idx, sticky="ew", padx=4)
            self._themed_tk.append((lbl, "muted"))

        ttk.Separator(tab, orient="horizontal").pack(fill="x", padx=8, pady=2)

        scroll_wrap = tk.Frame(tab)
        scroll_wrap.pack(fill="both", expand=True, padx=4, pady=2)
        self._themed_tk.append((scroll_wrap, "bgframe"))
        self.daily_rows_canvas = tk.Canvas(scroll_wrap, highlightthickness=0, bd=0)
        self.daily_rows_canvas.pack(side="left", fill="both", expand=True)
        self._themed_tk.append((self.daily_rows_canvas, "canvas"))
        scrollbar = ttk.Scrollbar(scroll_wrap, orient="vertical",
                                  command=self.daily_rows_canvas.yview)
        scrollbar.pack(side="right", fill="y")
        self.daily_rows_inner = tk.Frame(self.daily_rows_canvas)
        self._themed_tk.append((self.daily_rows_inner, "bgframe"))
        self._daily_rows_win = self.daily_rows_canvas.create_window(
            (0, 0), window=self.daily_rows_inner, anchor="nw")
        self.daily_rows_canvas.configure(yscrollcommand=scrollbar.set)

        def _inner_cfg(_e=None):
            try:
                self.daily_rows_canvas.configure(
                    scrollregion=self.daily_rows_canvas.bbox("all"))
            except Exception:
                pass
        self.daily_rows_inner.bind("<Configure>", _inner_cfg)

        def _canvas_cfg(e):
            try:
                self.daily_rows_canvas.itemconfigure(self._daily_rows_win, width=e.width)
            except Exception:
                pass
        self.daily_rows_canvas.bind("<Configure>", _canvas_cfg)

        for plat in PLATFORMS:
            row = tk.Frame(self.daily_rows_inner)
            row.pack(fill="x", pady=1)
            self._themed_tk.append((row, "bgframe"))
            for idx, wgt in enumerate((2, 1, 2, 2, 3)):
                row.grid_columnconfigure(idx, weight=wgt)
            name_lbl = tk.Label(row, text=plat, anchor="w",
                                font=(self.font_family, 9, "bold"))
            name_lbl.grid(row=0, column=0, sticky="ew", padx=4, pady=2)
            self._themed_tk.append((name_lbl, "label"))

            spin = ttk.Spinbox(row, from_=1, to=1000,
                               textvariable=self.daily_limit_vars[plat], width=6)
            spin.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
            spin.bind("<FocusOut>", lambda e, p=plat: self._daily_limit_changed(p))
            spin.bind("<Return>", lambda e, p=plat: self._daily_limit_changed(p))

            count_lbl = tk.Label(row, text="0 / 0", anchor="w",
                                 font=(self.font_family, 9))
            count_lbl.grid(row=0, column=2, sticky="ew", padx=4, pady=2)
            self._themed_tk.append((count_lbl, "label"))

            status_lbl = tk.Label(row, text="✅ Ready", anchor="w",
                                  font=(self.font_family, 9, "bold"))
            status_lbl.grid(row=0, column=3, sticky="ew", padx=4, pady=2)
            self._themed_tk.append((status_lbl, "label"))

            timer_lbl = tk.Label(row, text="↻ resets in —", anchor="w",
                                 font=(self.font_family, 10, "bold"))
            timer_lbl.grid(row=0, column=4, sticky="ew", padx=4, pady=2)
            self._themed_tk.append((timer_lbl, "label"))

            self.daily_rows[plat] = {
                "count": count_lbl, "status": status_lbl, "timer": timer_lbl,
                "spin": spin,
            }

        footer = tk.Frame(tab)
        footer.pack(fill="x", padx=8, pady=6)
        self._themed_tk.append((footer, "bgframe"))
        self._mk_button(footer, "btn_reset_daily", self._reset_daily_click,
                        "danger").pack(side="left")
        self._update_daily_ui()

    def _build_library_tab(self, nb):
        tab = self._tab(nb, "tab_library")
        bar = tk.Frame(tab)
        bar.pack(fill="x", padx=6, pady=6)
        self._themed_tk.append((bar, "bgframe"))
        self._mk_button(bar, "btn_add_lib", self._add_to_library).pack(side="left")
        self._mk_button(bar, "btn_pick_video", self._pick_local_video).pack(side="left", padx=3)
        self._mk_button(bar, "btn_clear_lib", self._clear_library).pack(side="left", padx=3)
        self._mk_button(bar, "btn_open_out",
                        lambda: webbrowser.open(str(VIDEO_OUT_DIR))).pack(side="left")
        self._mk_button(bar, "btn_clear_used", self._clear_used).pack(side="left", padx=3)
        used = tk.Label(tab, textvariable=self.used_label, anchor="w")
        used.pack(fill="x", padx=6)
        self._themed_tk.append((used, "muted"))

        stats_lbl = tk.Label(tab, textvariable=self.stats_var, anchor="w",
                             justify="left", font=(self.font_family, 9, "bold"))
        stats_lbl.pack(fill="x", padx=6, pady=(2, 4))
        self.stats_label = stats_lbl
        self._themed_tk.append((stats_lbl, "label"))

        self.lib_list = tk.Listbox(tab, height=12)
        self.lib_list.pack(fill="both", expand=True, padx=6, pady=4)
        self._themed_tk.append((self.lib_list, "text"))
        self.lib_list.bind("<<ListboxSelect>>", self._on_library_select)
        self._refresh_library()

    def _build_log_tab(self, nb):
        tab = self._tab(nb, "tab_log")
        bar = tk.Frame(tab)
        bar.pack(fill="x", padx=6, pady=4)
        self._themed_tk.append((bar, "bgframe"))
        self._mk_button(bar, "btn_clear_log", self._clear_log).pack(side="left")
        self._mk_button(bar, "btn_copy_log", self._copy_log).pack(side="left", padx=3)
        self.log_text = self._mk_text(tab, height=18)
        self.log_text.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.log_text.configure(state="disabled")

    def _build_accounts_tab(self, nb):
        tab = self._tab(nb, "tab_accounts")
        self._mk_label(tab, "lbl_account_name", "muted",
                       font=(self.font_family, 8)).pack(fill="x", padx=6, pady=(4, 0))
        ttk.Entry(tab, textvariable=self.account_name).pack(fill="x", padx=6)
        bar = tk.Frame(tab)
        bar.pack(fill="x", padx=6, pady=4)
        self._themed_tk.append((bar, "bgframe"))
        self._mk_button(bar, "btn_save_account", self._save_current_account, "primary"
                        ).pack(side="left")
        self._mk_button(bar, "btn_load_account", self._load_selected_account
                        ).pack(side="left", padx=3)
        self._mk_button(bar, "btn_delete_account", self._delete_selected_account, "danger"
                        ).pack(side="left")
        self._mk_button(bar, "btn_post_all", self._post_all_accounts, "success"
                        ).pack(side="left", padx=3)
        self.acct_list = tk.Listbox(tab, height=10)
        self.acct_list.pack(fill="both", expand=True, padx=6, pady=4)
        self._themed_tk.append((self.acct_list, "text"))
        help_lbl = tk.Label(tab, text=self._t("help_text"), anchor="w", justify="left",
                            wraplength=460, font=(self.font_family, 8))
        help_lbl.pack(fill="x", padx=6, pady=4)
        self._themed_tk.append((help_lbl, "muted"))

    def _build_themes_tab(self, nb):
        tab = self._tab(nb, "tab_themes")
        grid = tk.Frame(tab)
        grid.pack(fill="both", expand=True, padx=6, pady=6)
        self._themed_tk.append((grid, "bgframe"))
        for i, (name, pal) in enumerate(BADASS_THEMES.items()):
            btn = tk.Button(grid, text=name, font=(self.font_family, 8, "bold"),
                            bg=pal["panel"], fg=pal["accent"], relief="flat",
                            highlightthickness=2, highlightbackground=pal["border"],
                            command=lambda n=name: self.apply_badass_theme(n))
            btn.grid(row=i // 2, column=i % 2, sticky="ew", padx=4, pady=4, ipady=8)
            grid.grid_columnconfigure(i % 2, weight=1)
            self.theme_buttons[name] = btn

    def _on_rate_change(self):
        self._update_rate_label()
        self._snapshot_cfg()

    def _on_language_change(self):
        self._retranslate()
        self._snapshot_cfg()

    def _on_url_edited(self):
        self._bind_video_source(self.video_path.get(), self.video_url.get())
        self._snapshot_cfg()

    # -----------------------------------------------------------------------
    # QUERY REFRESHER
    # -----------------------------------------------------------------------
    def _start_query_refresher(self):
        if self._query_refresh_thread and self._query_refresh_thread.is_alive():
            return
        self._query_refresh_thread = threading.Thread(
            target=self._query_refresher_loop, daemon=True)
        self._query_refresh_thread.start()

    def _query_refresher_loop(self):
        first = True
        while not self._closing and not self.stop_event.is_set():
            delay = 900 if first else 3600
            first = False
            if self.stop_event.wait(delay):
                break
            if self._closing or self.stop_event.is_set():
                break
            try:
                if not self.auto_refresh_queries.get():
                    continue
                cfg = self._get_cfg()
                if not cfg.get("auto_refresh_queries", True):
                    continue

                random_cat_query = _pick_random_category_query()
                prompt = (
                    f"Generate 5 diverse YouTube search queries related to: "
                    f"{random_cat_query}\n"
                    "Each query 2-5 words. Return ONLY the queries, one per line, "
                    "no numbering, no quotes, no explanation."
                )
                raw = self._call_ai_raw(prompt, cfg, max_tokens=200)
                lines = []
                if raw:
                    for ln in raw.splitlines():
                        ln = re.sub(r"^[\d\.\)\-\*\s]+", "", ln.strip()).strip('"').strip("'")
                        if 2 <= len(ln) <= 80:
                            lines.append(ln)
                if lines:
                    queries = lines[:6]

                    def apply(q=queries):
                        try:
                            self.queries_text.delete("1.0", "end")
                            self.queries_text.insert("1.0", "\n".join(q))
                            self._snapshot_cfg()
                        except Exception:
                            pass
                    self.after(0, apply)
                    self._log(f"🔄 Refreshed queries (topic: {random_cat_query}): "
                              f"{' | '.join(queries)}")
                else:
                    qs = _pick_fresh_queries(6)

                    def apply2(q=qs):
                        try:
                            self.queries_text.delete("1.0", "end")
                            self.queries_text.insert("1.0", "\n".join(q))
                            self._snapshot_cfg()
                        except Exception:
                            pass
                    self.after(0, apply2)
                    self._log(f"🔄 Pool-refreshed queries: {' | '.join(qs)}")
            except Exception as exc:
                self._log(f"🔄 Query refresh error: {exc}")

    # -----------------------------------------------------------------------
    # LIBRARY / USED
    # -----------------------------------------------------------------------
    def _scan_library(self):
        self.library = sorted(str(p) for p in LIB_DIR.glob("*")
                              if p.suffix.lower() in VIDEO_EXTS)
        vp = self.cfg.get("video_path", "")
        if vp and os.path.isfile(vp) and vp not in self.library:
            self.library.append(vp)

    def _refresh_library(self):
        def apply():
            try:
                self.lib_list.delete(0, "end")
                for path in self.library:
                    mark = "✔ " if self._is_video_used(path) else "• "
                    self.lib_list.insert("end", mark + Path(path).name)
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _on_library_select(self, _evt=None):
        sel = self.lib_list.curselection()
        if not sel or sel[0] >= len(self.library):
            return
        self._set_current_video(self.library[sel[0]])

    def _pick_local_video(self):
        path = filedialog.askopenfilename(
            filetypes=[("Video", " ".join("*" + e for e in VIDEO_EXTS)),
                       ("All", "*.*")])
        if path:
            self._set_current_video(path)

    def _add_to_library(self):
        path = filedialog.askopenfilename(
            filetypes=[("Video", " ".join("*" + e for e in VIDEO_EXTS)),
                       ("All", "*.*")])
        if not path:
            return
        dest = LIB_DIR / Path(path).name
        try:
            if Path(path).resolve() != dest.resolve():
                shutil.copy2(path, dest)
            self._set_current_video(str(dest))
            self._scan_library()
            self._refresh_library()
            self._log(f"➕ Library: {dest.name}")
        except Exception as exc:
            self._log(f"Library add failed: {exc}")

    def _clear_library(self):
        removed = 0
        try:
            for p in LIB_DIR.glob("*"):
                if p.is_file():
                    try:
                        p.unlink()
                        removed += 1
                    except Exception:
                        pass
        except Exception as exc:
            self._log(f"Clear library failed: {exc}")
        self.library = []
        vp = self.video_path.get()
        if vp and str(LIB_DIR) in vp:
            self._set_current_video("")
        with self._rotation_lock:
            self.used = {p for p in self.used if str(LIB_DIR) not in p}
            save_json(USED_FILE, sorted(self.used))
        self._update_used_count_ui()
        self._refresh_library()
        self._log(f"🗑️ Library cleared ({removed} file(s)).")

    def _mark_path_used(self, path, vid=None):
        digest = file_md5(path) if path and os.path.isfile(path) else ""
        with self._rotation_lock:
            if path:
                self.used.add(path)
            if digest:
                self.used.add(f"md5:{digest}")
            if vid:
                self.used.add(f"vid:{vid}")
            save_json(USED_FILE, sorted(self.used))
        self._update_used_count_ui()
        self._update_stats_ui()
        self._refresh_library()

    def _is_vid_used(self, vid):
        with self._rotation_lock:
            return f"vid:{vid}" in self.used

    def _is_video_used(self, path):
        if not path:
            return False
        digest = file_md5(path) if os.path.isfile(path) else ""
        with self._rotation_lock:
            if path in self.used:
                return True
            if digest and f"md5:{digest}" in self.used:
                return True
            if Path(path).name in {Path(p).name for p in self.used if not p.startswith(
                    ("md5:", "vid:"))}:
                return True
        return False

    def _clear_used(self):
        with self._rotation_lock:
            self.used.clear()
            save_json(USED_FILE, [])
        self.session_stats = {"used_skipped": 0, "posted": 0, "failed": 0,
                              "videos_seen": 0, "images_skipped": 0,
                              "images_found": 0}
        self._update_used_count_ui()
        self._update_stats_ui()
        self._refresh_library()
        self._log(self._t("msg_used_reset"))

    # =======================================================================
    # TRENDING / SEARCH / DOWNLOAD
    # =======================================================================
    def _fetch_trending_ids(self):
        if requests:
            ordered = []
            if self._working_invidious:
                ordered.append(self._working_invidious)
            for b in INVIDIOUS_INSTANCES:
                if b not in ordered:
                    ordered.append(b)
            for base in ordered:
                if self.stop_event.is_set():
                    return []
                try:
                    r = requests.get(f"{base}/api/v1/trending", timeout=(5, 10))
                    if r.status_code >= 300:
                        continue
                    data = r.json()
                    if not isinstance(data, list):
                        continue
                    ids = []
                    for it in data[:30]:
                        vid = it.get("videoId")
                        length = it.get("lengthSeconds", 0) or 0
                        if not vid or length < 15 or length > 3600:
                            continue
                        if it.get("liveNow"):
                            continue
                        if self._is_vid_used(vid):
                            continue
                        ids.append(vid)
                    if ids:
                        self._working_invidious = base
                        self._log(f"   ✓ Trending (Invidious) → {len(ids)} candidate(s)")
                        return ids
                except Exception:
                    continue

            ordered = []
            if self._working_piped:
                ordered.append(self._working_piped)
            for b in PIPED_INSTANCES:
                if b not in ordered:
                    ordered.append(b)
            for base in ordered:
                if self.stop_event.is_set():
                    return []
                try:
                    r = requests.get(f"{base}/trending", params={"region": "US"},
                                     timeout=(5, 10))
                    if r.status_code >= 300:
                        continue
                    items = r.json().get("items") or []
                    ids = []
                    for it in items[:30]:
                        url = it.get("url") or ""
                        vid = url.rsplit("=", 1)[-1] if "=" in url else url.rsplit("/", 1)[-1]
                        if re.fullmatch(r"[\w-]{6,20}", vid or ""):
                            if self._is_vid_used(vid):
                                continue
                            ids.append(vid)
                    if ids:
                        self._working_piped = base
                        self._log(f"   ✓ Trending (Piped) → {len(ids)} candidate(s)")
                        return ids
                except Exception:
                    continue

        ids = self._ytdlp_trending_ids()
        if ids:
            self._log(f"   ✓ Trending (yt-dlp) → {len(ids)} candidate(s)")
            return ids
        return []

    def _ytdlp_trending_ids(self):
        if not shutil.which("yt-dlp"):
            return []
        try:
            self._set_activity("🔥 yt-dlp trending feed…")
            cmd = [
                "yt-dlp", "--no-warnings", "--flat-playlist",
                "--socket-timeout", "8", "--print", "%(id)s",
                "https://www.youtube.com/feed/trending",
            ]
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=25)
            if p.returncode == 0:
                ids = []
                for line in p.stdout.decode(errors="ignore").splitlines():
                    line = line.strip()
                    if re.fullmatch(r"[\w-]{6,20}", line) and not self._is_vid_used(line):
                        ids.append(line)
                return ids
        except Exception as exc:
            self._log(f"   yt-dlp trending error: {exc}")
        return []

    def _search_popular_ids(self, query="viral"):
        if not requests:
            return []
        ordered = []
        if self._working_invidious:
            ordered.append(self._working_invidious)
        for b in INVIDIOUS_INSTANCES:
            if b not in ordered:
                ordered.append(b)
        for base in ordered:
            if self.stop_event.is_set():
                return []
            try:
                r = requests.get(
                    f"{base}/api/v1/search",
                    params={"q": query, "type": "video",
                            "sort_by": "view_count", "date": "week"},
                    timeout=(5, 10))
                if r.status_code >= 300:
                    continue
                data = r.json()
                if not isinstance(data, list):
                    continue
                ids = []
                for it in data[:30]:
                    vid = it.get("videoId")
                    length = it.get("lengthSeconds", 0) or 0
                    if not vid or length < 15 or length > 3600:
                        continue
                    if it.get("liveNow"):
                        continue
                    if self._is_vid_used(vid):
                        continue
                    ids.append(vid)
                if ids:
                    self._working_invidious = base
                    self._log(f"   ✓ Popular search ({query}) → {len(ids)} candidate(s)")
                    return ids
            except Exception:
                continue
        return []

    def _fetch_fresh_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        threading.Thread(
            target=lambda: self._fetch_next_fresh_video_sync(cfg), daemon=True).start()

    def _media_ok(self, path):
        try:
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            return p.returncode == 0 and b"video" in (p.stdout or b"")
        except Exception:
            return False

    def _search_ids(self, query):
        self._set_activity(f"🔍 Searching: {query}")
        self._log(f"🔍 Search: {query}")
        if requests:
            inv_ordered = []
            if self._working_invidious:
                inv_ordered.append(self._working_invidious)
            for b in INVIDIOUS_INSTANCES:
                if b not in inv_ordered:
                    inv_ordered.append(b)
            for base in inv_ordered:
                if self.stop_event.is_set():
                    return []
                try:
                    host = base.split("//")[-1][:24]
                    self._set_activity(f"🔍 Invidious ({host})…")
                    r = requests.get(f"{base}/api/v1/search",
                                     params={"q": query, "type": "video"},
                                     timeout=(5, 9))
                    if r.status_code >= 300:
                        continue
                    data = r.json()
                    if not isinstance(data, list):
                        continue
                    ids = []
                    for it in data[:20]:
                        vid = it.get("videoId")
                        length = it.get("lengthSeconds", 0) or 0
                        if not vid or length < 15:
                            continue
                        if it.get("liveNow"):
                            continue
                        if self._is_vid_used(vid):
                            continue
                        ids.append(vid)
                    if ids:
                        self._working_invidious = base
                        self._log(f"   ✓ Invidious → {len(ids)} candidate(s)")
                        return ids
                except Exception:
                    continue

            piped_ordered = []
            if self._working_piped:
                piped_ordered.append(self._working_piped)
            for b in PIPED_INSTANCES:
                if b not in piped_ordered:
                    piped_ordered.append(b)
            for base in piped_ordered:
                if self.stop_event.is_set():
                    return []
                try:
                    host = base.split("//")[-1][:24]
                    self._set_activity(f"🔍 Piped ({host})…")
                    r = requests.get(f"{base}/search",
                                     params={"q": query, "filter": "videos"},
                                     timeout=(5, 9))
                    if r.status_code >= 300:
                        continue
                    items = r.json().get("items") or []
                    ids = []
                    for it in items[:20]:
                        url = it.get("url") or ""
                        vid = url.rsplit("=", 1)[-1] if "=" in url else url.rsplit("/", 1)[-1]
                        if re.fullmatch(r"[\w-]{6,20}", vid or ""):
                            if self._is_vid_used(vid):
                                continue
                            ids.append(vid)
                    if ids:
                        self._working_piped = base
                        self._log(f"   ✓ Piped → {len(ids)} candidate(s)")
                        return ids
                except Exception:
                    continue

        if shutil.which("yt-dlp"):
            self._set_activity("🔍 yt-dlp search…")
            cmd = ["yt-dlp", "--no-warnings", "--no-playlist",
                   "--socket-timeout", "8", "--flat-playlist",
                   "--print", "%(id)s", f"ytsearch12:{query}"]
            try:
                p = subprocess.run(cmd, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=25)
                if p.returncode == 0:
                    ids = []
                    for line in p.stdout.decode(errors="ignore").splitlines():
                        line = line.strip()
                        if re.fullmatch(r"[\w-]{6,20}", line) and not self._is_vid_used(line):
                            ids.append(line)
                    if ids:
                        self._log(f"   ✓ yt-dlp → {len(ids)} candidate(s)")
                        return ids
            except subprocess.TimeoutExpired:
                self._log("   yt-dlp search timed out.")
            except Exception as exc:
                self._log(f"   yt-dlp search error: {exc}")

        self._log("   ❌ No candidates from any source.")
        return []

    def _stream_download(self, url, dest, headers=None, timeout=(8, 15),
                         max_bytes=300 * 1024 * 1024):
        if not requests:
            return False
        hdr = {"User-Agent": BROWSER_UA}
        if headers:
            hdr.update(headers)
        t0 = time.time()
        try:
            with requests.get(url, headers=hdr, stream=True, timeout=timeout) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                with open(dest, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=256 * 1024):
                        if self.stop_event.is_set():
                            return False
                        if time.time() - t0 > 75:
                            self._log("   ⏱ Download stalled (>75s) — aborting.")
                            return False
                        if not chunk:
                            continue
                        fh.write(chunk)
                        got += len(chunk)
                        if got > max_bytes:
                            self._log("   ⚠ File too large — aborting.")
                            return False
                        if total > 0 and (got % (2 * 1024 * 1024) < 256 * 1024):
                            pct = int(got * 100 / total)
                            self._set_activity(f"⬇ Downloading {pct}% ({got // 1024} KB)")
            return os.path.isfile(dest) and os.path.getsize(dest) > 40_000
        except Exception as exc:
            self._log(f"   stream error: {exc}")
            return False

    def _download_via_invidious(self, vid):
        if not requests:
            return None
        dest = CACHE_DIR / f"src_{vid}.mp4"
        ordered = []
        if self._working_invidious:
            ordered.append(self._working_invidious)
        for b in INVIDIOUS_INSTANCES:
            if b not in ordered:
                ordered.append(b)
        for base in ordered:
            if self.stop_event.is_set():
                return None
            try:
                host = base.split("//")[-1][:24]
                self._set_activity(f"⬇ Invidious stream ({host})…")
                r = requests.get(f"{base}/api/v1/videos/{vid}", timeout=(5, 10))
                if r.status_code >= 300:
                    continue
                data = r.json()
                streams = data.get("formatStreams") or []
                mp4s = [s for s in streams
                        if "mp4" in (s.get("container") or "").lower()
                        or "mp4" in (s.get("encoding") or "").lower()]
                candidates = mp4s or streams
                if not candidates:
                    continue

                def res_num(s):
                    res = str(s.get("resolution") or "720p")
                    m = re.search(r"(\d+)", res)
                    return int(m.group(1)) if m else 720

                candidates.sort(key=lambda s: abs(res_num(s) - 720))
                stream_url = candidates[0].get("url")
                if not stream_url:
                    continue
                if self._stream_download(stream_url, dest) and self._media_ok(str(dest)):
                    self._working_invidious = base
                    return str(dest)
                prox = stream_url + ("&local=true" if "?" in stream_url else "?local=true")
                if self._stream_download(prox, dest) and self._media_ok(str(dest)):
                    self._working_invidious = base
                    return str(dest)
            except Exception:
                continue
        return None

    def _download_via_piped(self, vid):
        if not requests:
            return None
        dest = CACHE_DIR / f"src_{vid}.mp4"
        ordered = []
        if self._working_piped:
            ordered.append(self._working_piped)
        for b in PIPED_INSTANCES:
            if b not in ordered:
                ordered.append(b)
        for base in ordered:
            if self.stop_event.is_set():
                return None
            try:
                host = base.split("//")[-1][:24]
                self._set_activity(f"⬇ Piped stream ({host})…")
                r = requests.get(f"{base}/streams/{vid}", timeout=(5, 10))
                if r.status_code >= 300:
                    continue
                data = r.json()
                streams = data.get("videoStreams") or []
                muxed = [s for s in streams if not s.get("videoOnly", False)
                         and ("mp4" in (s.get("mimeType") or "").lower()
                              or (s.get("format") or "").upper() == "MPEG_4")]
                if not muxed:
                    muxed = [s for s in streams if not s.get("videoOnly", False)]
                if not muxed:
                    continue
                muxed.sort(key=lambda s: abs((s.get("height") or 720) - 720))
                stream_url = muxed[0].get("url")
                if not stream_url:
                    continue
                if self._stream_download(stream_url, dest) and self._media_ok(str(dest)):
                    self._working_piped = base
                    return str(dest)
            except Exception:
                continue
        return None

    def _download_via_ytdlp_fast(self, vid):
        if not shutil.which("yt-dlp"):
            return None
        url = f"https://www.youtube.com/watch?v={vid}"
        tpl = str(CACHE_DIR / f"src_{vid}.%(ext)s")
        for old in CACHE_DIR.glob(f"src_{vid}.*"):
            try:
                old.unlink()
            except Exception:
                pass
        attempts = [
            ("default", "18/22/b[ext=mp4]/best"),
            ("tv", "18/22/b[ext=mp4]/best"),
            ("ios", "18/b[ext=mp4]/best"),
        ]
        rt, rt_path = pick_js_runtime()
        for client, fmt in attempts:
            if self.stop_event.is_set():
                return None
            self._set_activity(f"⬇ yt-dlp {vid[:11]} [{client}]…")
            cmd = [
                "yt-dlp", "--no-warnings", "--no-playlist", "--no-part",
                "--socket-timeout", "8", "--retries", "1", "--fragment-retries", "1",
                "--extractor-args", f"youtube:player_client={client}",
                "-f", fmt, "-o", tpl, url,
            ]
            if rt and rt_path:
                try:
                    chk = subprocess.run(["yt-dlp", "--help"], stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, timeout=8)
                    if b"--js-runtimes" in (chk.stdout or b""):
                        cmd += ["--js-runtimes", f"{rt}:{rt_path}"]
                except Exception:
                    pass
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                t0 = time.time()
                while proc.poll() is None:
                    if self.stop_event.is_set() or (time.time() - t0) > 45:
                        proc.kill()
                        self._log(f"   ⏱ yt-dlp [{client}] timed out/killed.")
                        break
                    time.sleep(0.4)
                try:
                    proc.communicate(timeout=3)
                except Exception:
                    pass
            except Exception as exc:
                self._log(f"   yt-dlp error: {exc}")
                continue

            found = sorted(
                (f for f in CACHE_DIR.glob(f"src_{vid}.*")
                 if f.suffix.lower() in VIDEO_EXTS),
                key=lambda f: f.stat().st_size, reverse=True,
            )
            if found and found[0].stat().st_size > 40_000 and self._media_ok(str(found[0])):
                return str(found[0])
            for f in found:
                try:
                    f.unlink()
                except Exception:
                    pass
        return None

    def _download_video_by_id(self, vid):
        path = self._download_via_ytdlp_fast(vid)
        if path:
            self._log(f"   ✓ yt-dlp MP4: {Path(path).name}")
            self._prefetch_meta(vid, path)
            return path
        path = self._download_via_invidious(vid)
        if path:
            self._log(f"   ✓ Direct Invidious MP4: {Path(path).name}")
            self._prefetch_meta(vid, path)
            return path
        path = self._download_via_piped(vid)
        if path:
            self._log(f"   ✓ Direct Piped MP4: {Path(path).name}")
            self._prefetch_meta(vid, path)
            return path
        raise RuntimeError(f"all download methods failed for {vid}")

    def _generate_local_fallback_video(self, reason="Fallback Reel"):
        if not self._has_ffmpeg():
            return None
        out = CACHE_DIR / f"local_fallback_{int(time.time())}.mp4"
        orient = self.orientation.get()
        W, H = (720, 1280) if "720x1280" in orient else (
            (1080, 1080) if "1:1" in orient else (720, 1280))
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=30:duration=8",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(out)
        ]
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            if p.returncode == 0 and out.exists() and out.stat().st_size > 20_000:
                self._log(f"✅ Generated local fallback video ({reason}).")
                return str(out)
        except Exception as exc:
            self._log(f"Local fallback video failed: {exc}")
        return None

    def _fetch_next_fresh_video_sync(self, cfg):
        if self._media_busy.is_set():
            self._log("⏳ Media busy — fetch skipped.")
            return None
        self._media_busy.set()
        self.after(0, self.progress.start, 12)
        try:
            with self._internet_lock:
                seen_vids = set()

                manual_vid = extract_youtube_id(cfg.get("video_source_url", ""))
                if manual_vid and not self._is_vid_used(manual_vid):
                    try:
                        self._set_activity(f"⬇ Downloading URL video {manual_vid}…")
                        path = self._download_video_by_id(manual_vid)
                        self._log(f"✅ Downloaded {Path(path).name}")
                        self._apply_video_selection(
                            path, f"https://www.youtube.com/watch?v={manual_vid}")
                        return path
                    except Exception as exc:
                        self._log(f"   manual URL failed: {exc}")

                self._set_activity("🔥 Finding trending videos…")
                self._log("🔥 Fetching trending videos…")
                trending_ids = self._fetch_trending_ids()
                trending_ids = [v for v in trending_ids if v not in seen_vids]
                seen_vids.update(trending_ids)
                if trending_ids:
                    random.shuffle(trending_ids)
                    for vid in trending_ids[:5]:
                        if self.stop_event.is_set():
                            return None
                        try:
                            path = self._download_video_by_id(vid)
                        except Exception as exc:
                            self._log(f"   ❌ {vid}: {exc}")
                            continue
                        if self._is_video_used(path):
                            self._note_duplicate_skip(f"{vid} (file)")
                            continue
                        if self._is_vid_used(vid):
                            self._note_duplicate_skip(vid)
                            continue
                        self._log(f"✅ Trending downloaded: {Path(path).name}")
                        self._apply_video_selection(
                            path, f"https://www.youtube.com/watch?v={vid}")
                        self._set_activity(f"✅ Trending: {vid}")
                        return path

                self._set_activity("📈 Popular videos…")
                popular_ids = self._search_popular_ids("viral")
                popular_ids = [v for v in popular_ids if v not in seen_vids]
                seen_vids.update(popular_ids)
                if popular_ids:
                    random.shuffle(popular_ids)
                    for vid in popular_ids[:4]:
                        if self.stop_event.is_set():
                            return None
                        try:
                            path = self._download_video_by_id(vid)
                        except Exception as exc:
                            self._log(f"   ❌ {vid}: {exc}")
                            continue
                        if self._is_video_used(path):
                            self._note_duplicate_skip(f"{vid} (file)")
                            continue
                        if self._is_vid_used(vid):
                            self._note_duplicate_skip(vid)
                            continue
                        self._log(f"✅ Popular: {Path(path).name}")
                        self._apply_video_selection(
                            path, f"https://www.youtube.com/watch?v={vid}")
                        return path

                queries = list(cfg.get("search_queries") or [])
                if not queries:
                    queries = _pick_fresh_queries(6)
                if not cfg.get("auto_rotate_queries", True):
                    queries = queries[:1]
                random.shuffle(queries)
                for q in queries[:4]:
                    if self.stop_event.is_set():
                        return None
                    ids = [i for i in self._search_ids(q) if i not in seen_vids]
                    seen_vids.update(ids)
                    if not ids:
                        continue
                    random.shuffle(ids)
                    for vid in ids[:4]:
                        if self.stop_event.is_set():
                            return None
                        try:
                            path = self._download_video_by_id(vid)
                        except Exception as exc:
                            self._log(f"   ❌ {vid}: {exc}")
                            continue
                        if self._is_video_used(path):
                            self._note_duplicate_skip(f"{vid} (file)")
                            continue
                        if self._is_vid_used(vid):
                            self._note_duplicate_skip(vid)
                            continue
                        self._log(f"✅ Downloaded {Path(path).name}")
                        self._apply_video_selection(
                            path, f"https://www.youtube.com/watch?v={vid}")
                        self._set_activity(f"✅ Ready: {vid}")
                        return path

                self._log("⚠️ Trying fallback video pool…")
                pool = list(FALLBACK_VIDEOS)
                random.shuffle(pool)
                for vid, title in pool:
                    if self.stop_event.is_set():
                        return None
                    if self._is_vid_used(vid):
                        self._note_duplicate_skip(f"{vid} (fallback)")
                        continue
                    try:
                        self._set_activity(f"⬇ Fallback: {title}…")
                        path = self._download_video_by_id(vid)
                    except Exception as exc:
                        self._log(f"   fallback {vid}: {exc}")
                        continue
                    if self._is_video_used(path):
                        self._note_duplicate_skip(f"{title} (file)")
                        continue
                    self._apply_video_selection(
                        path, f"https://www.youtube.com/watch?v={vid}")
                    self._log(f"✅ Fallback: {title}")
                    return path

                self._log("⚠️ All online sources failed — generating local fallback reel.")
                local_fb = self._generate_local_fallback_video("offline fallback")
                if local_fb:
                    self._apply_video_selection(local_fb)
                    return local_fb
                self._log("❌ No fresh video found.")
                self._set_activity("❌ No video found")
                return None
        finally:
            self._media_busy.clear()
            self.after(0, self.progress.stop)

    def _fetch_news_article(self):
        url = self.news_url.get().strip()
        if not url or not requests:
            return

        def worker():
            try:
                r = requests.get(url, timeout=(5, 20),
                                 headers={"User-Agent": "Mozilla/5.0 SocialSlap"})
                r.raise_for_status()
                html = re.sub(r"(?is)<(script|style|nav|footer).*?</\1>", " ", r.text)
                blocks = re.findall(r"(?is)<p[^>]*>(.*?)</p>", html)
                text = " ".join(re.sub(r"(?s)<[^>]+>", " ", b) for b in blocks)
                text = re.sub(r"\s+", " ", text).strip()
                if text:
                    self._log(f"📰 Article loaded ({len(text)} chars).")
                    self.after(0, lambda: self.topic.set(text[:300]))
            except Exception as exc:
                self._log(f"📰 Article error: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    # -----------------------------------------------------------------------
    # MANUAL QUERY SEARCH
    # -----------------------------------------------------------------------
    def _manual_search_click(self):
        q = self.manual_query.get().strip()
        if not q:
            self._log("⚠️ Enter a manual query first.")
            self._set_activity("⚠️ Enter a manual query")
            return
        if self._media_busy.is_set():
            self._log("⏳ Media busy — try again in a moment.")
            return
        self._snapshot_cfg()
        cfg = self._get_cfg()
        threading.Thread(target=self._manual_search_worker,
                         args=(q, cfg), daemon=True).start()

    def _manual_search_worker(self, query, cfg):
        if self._media_busy.is_set():
            return
        self._media_busy.set()
        self.after(0, self.progress.start, 12)
        try:
            self._set_activity(f"🔍 Manual search: {query}")
            self._log(f"🔍 Manual query: {query}")

            ids = self._search_ids(query)
            used_ai_fallback = False

            if not ids:
                self._log(f"   ℹ️ No unused results for '{query}' — asking AI for a query…")
                self._set_activity("🧠 AI generating fallback query…")
                ai_query = ""
                try:
                    ai_query = self._ai_generate_topic_sync(cfg)
                except Exception as exc:
                    self._log(f"   ⚠️ AI query generation failed: {exc}")
                if ai_query:
                    self._log(f"🧠 AI query: {ai_query}")
                    try:
                        self.after(0, lambda q=ai_query: self.manual_query.set(q))
                    except Exception:
                        pass
                    ids = self._search_ids(ai_query)
                    used_ai_fallback = True

            if not ids:
                self._log("❌ No usable results even after AI fallback.")
                self._set_activity("❌ No results")
                return

            for vid in ids[:5]:
                if self.stop_event.is_set():
                    return
                try:
                    self._set_activity(f"⬇ Downloading {vid[:11]}…")
                    path = self._download_video_by_id(vid)
                    if not path:
                        continue
                    if self._is_video_used(path) or self._is_vid_used(vid):
                        self._note_duplicate_skip(vid)
                        continue
                    self._apply_video_selection(
                        path, f"https://www.youtube.com/watch?v={vid}")
                    src_note = " (via AI fallback)" if used_ai_fallback else ""
                    self._log(f"✅ Downloaded {Path(path).name}{src_note}")
                    self._set_activity(f"✅ Ready: {vid}")
                    return
                except Exception as exc:
                    self._log(f"   ❌ {vid}: {exc}")
                    continue

            self._log("❌ Could not download any video from results.")
            self._set_activity("❌ Download failed")
        finally:
            self._media_busy.clear()
            self.after(0, self.progress.stop)

    # -----------------------------------------------------------------------
    # AI
    # -----------------------------------------------------------------------
    def _on_provider_change(self, _evt=None, force_defaults=False):
        prov = self.provider.get()
        if force_defaults:
            self._provider_prev = prov
            models = AI_MODELS.get(prov, ["default"])
            try:
                self.model_box.configure(values=models)
            except Exception:
                pass
        elif self._provider_prev != prov:
            self.base_url.set(AI_DEFAULT_BASE.get(prov, ""))
            models = AI_MODELS.get(prov, ["default"])
            try:
                self.model_box.configure(values=models)
            except Exception:
                pass
            if self.ai_model.get() not in models:
                self.ai_model.set(models[0])
            self._provider_prev = prov
        self.ai_mode_badge.set(
            "🧠 LOCAL" if prov.startswith("Ollama") else f"☁️ {prov.upper()}")
        self._snapshot_cfg()

    def _list_models_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        threading.Thread(target=self._list_models_worker, args=(cfg,), daemon=True).start()

    def _list_models_worker(self, cfg):
        if not requests:
            return
        prov = cfg.get("ai_provider", "Ollama (native)")
        base = norm_base(cfg.get("ai_base_url", ""))
        key = cfg.get("ai_api_key", "")
        names = []
        try:
            if prov.startswith("Ollama"):
                r = requests.get(f"{base}/api/tags", timeout=(3, 12))
                r.raise_for_status()
                names = [m.get("name") for m in r.json().get("models", []) if m.get("name")]
            elif prov == "Anthropic":
                r = requests.get(f"{base}/models",
                                 headers={"x-api-key": key,
                                          "anthropic-version": "2023-06-01"},
                                 timeout=(3, 12))
                r.raise_for_status()
                names = [m["id"] for m in r.json().get("data", []) if m.get("id")]
            elif prov == "Google Gemini":
                r = requests.get(f"{base}/v1beta/models", params={"key": key},
                                 timeout=(3, 12))
                r.raise_for_status()
                names = [m["name"].replace("models/", "") for m in r.json().get("models", [])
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

        def apply():
            try:
                self.model_box.configure(values=names)
                if self.ai_model.get() not in names:
                    self.ai_model.set(names[0])
                self._snapshot_cfg()
            except Exception:
                pass
        self.after(0, apply)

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
            except Exception:
                return ""

        if prov == "Anthropic":
            if not key:
                return ""
            try:
                r = requests.post(
                    f"{base}/messages",
                    headers={"x-api-key": key,
                             "anthropic-version": "2023-06-01",
                             "content-type": "application/json"},
                    json={"model": model, "max_tokens": max_tokens,
                          "messages": [{"role": "user", "content": prompt}]},
                    timeout=(4, 90))
                r.raise_for_status()
                for p in r.json().get("content") or []:
                    if p.get("type") == "text" and p.get("text"):
                        return p["text"].strip()
                return ""
            except Exception as exc:
                self._log(f"🧠 Anthropic error: {exc}")
                return ""

        if prov == "Google Gemini":
            if not key:
                return ""
            try:
                url = f"{base}/v1beta/models/{model}:generateContent"
                r = requests.post(
                    url, params={"key": key},
                    json={"contents": [{"parts": [{"text": prompt}]}],
                          "generationConfig": {"maxOutputTokens": max_tokens}},
                    timeout=(4, 90))
                r.raise_for_status()
                cands = r.json().get("candidates") or []
                if cands:
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    for p in parts:
                        if p.get("text"):
                            return p["text"].strip()
                return ""
            except Exception as exc:
                self._log(f"🧠 Gemini error: {exc}")
                return ""

        if not key and prov != "Custom OpenAI-compatible":
            return ""
        try:
            hdr = {"Authorization": f"Bearer {key}"} if key else {}
            r = requests.post(
                f"{base}/chat/completions", headers=hdr,
                json={"model": model, "max_tokens": max_tokens,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=(4, 90))
            r.raise_for_status()
            choices = r.json().get("choices") or []
            if choices:
                return ((choices[0].get("message") or {}).get("content") or "").strip()
            return ""
        except Exception as exc:
            self._log(f"🧠 AI error ({prov}): {exc}")
            return ""

    def _ai_pick_topic_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        path = self.video_path.get()

        def worker():
            self._set_activity("🧠 Reading the video…")
            meta = self._video_meta(path) if cfg.get("match_video_text", True) else {}
            topic = self._topic_from_meta(meta) if meta else ""
            if topic:
                self.after(0, lambda: self.topic.set(topic))
                self._log(f"🎯 Topic from video: {topic}")
                self._set_activity(f"🎯 Topic: {topic}")
                self._snapshot_cfg()
                return
            block = self._context_block(meta, desc_limit=200, transcript_limit=600)
            prompt = (
                f"{block}\n"
                "Suggest ONE short topic phrase (3-8 words) for this video. "
                "Return ONLY the phrase, no quotes, no explanation."
                if block else
                "Suggest ONE viral, trending social-media video topic right now. "
                "Return ONLY the topic as a short phrase (3-8 words), no quotes."
            )
            raw = self._call_ai_raw(prompt, cfg, max_tokens=40) or ""
            topic = raw.strip().strip('"').strip("'").splitlines()[0][:80] if raw else ""
            if not topic:
                topic = _pick_random_category_query()
            self.after(0, lambda: self.topic.set(topic))
            self._log(f"🎯 Topic: {topic}")
            self._set_activity(f"🎯 Topic: {topic}")
            self._snapshot_cfg()
        threading.Thread(target=worker, daemon=True).start()

    def _ai_generate_queries_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()

        def worker():
            self._set_activity("🧠 AI generating search queries…")
            topic = cfg.get("topic", "") if cfg.get("use_topic", True) else ""
            if not topic and cfg.get("match_video_text", True):
                topic = self._topic_from_meta(self._video_meta(self.video_path.get()))
            if not topic:
                topic = _pick_random_category_query()
            prompt = (
                f"Generate 5 diverse YouTube search queries about: {topic}\n"
                "Each query 2-5 words. Return ONLY the queries, one per line, "
                "no numbering, no quotes, no explanation."
            )
            raw = self._call_ai_raw(prompt, cfg, max_tokens=200)
            lines = []
            if raw:
                for ln in raw.splitlines():
                    ln = re.sub(r"^[\d\.\)\-\*\s]+", "", ln.strip()).strip('"').strip("'")
                    if 2 <= len(ln) <= 80:
                        lines.append(ln)
            if not lines:
                lines = _pick_fresh_queries(6)
            queries = lines[:6]

            def apply():
                self.queries_text.delete("1.0", "end")
                self.queries_text.insert("1.0", "\n".join(queries))
                self._snapshot_cfg()
            self.after(0, apply)
            self._log(f"🧠 Queries: {' | '.join(queries)}")
            self._set_activity(f"🧠 {len(queries)} queries set")
        threading.Thread(target=worker, daemon=True).start()

    def _ai_generate_topic_sync(self, cfg):
        path = self.video_path.get()
        if cfg.get("match_video_text", True) and path:
            topic = self._topic_from_meta(self._video_meta(path))
            if topic:
                return topic
        prompt = (
            "Suggest ONE viral, trending social-media video topic right now. "
            "Return ONLY the topic as a short phrase (3-8 words), no quotes, no explanation."
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=40) or ""
        topic = raw.strip().strip('"').strip("'").splitlines()[0][:80] if raw else ""
        return topic or _pick_random_category_query()

    def _ai_generate_heading(self, cfg, topic, cue, meta=None):
        meta = meta or {}
        block = self._context_block(meta, desc_limit=200, transcript_limit=500)
        subject = topic or self._clean_title(meta.get("title") or "") or cue
        prompt = (
            (f"{block}\n" if block else "")
            + f"Write a short punchy social-media HEADING (max 8 words) about: "
              f"{subject}. Base it on the video. No hashtags, no quotes, no emoji. "
              "Just the heading."
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=40) or ""
        heading = raw.strip().strip('"').strip("'").splitlines()[0][:90] if raw else ""
        if heading and meta and not self._matches_video(heading, meta, need=1):
            heading = ""
        return heading or self._clean_title(meta.get("title") or "") or subject or "Viral Spotlight"

    def _ai_generate_caption(self, cfg, topic, heading, cue, meta=None):
        meta = meta or {}
        extra = ""
        try:
            extra = self.instructions_text.get("1.0", "end").strip()
        except Exception:
            pass

        block = self._context_block(meta, desc_limit=400, transcript_limit=1200)
        subject = topic or heading or self._clean_title(meta.get("title") or "") or cue \
            or "a viral clip"

        if block:
            prompt = (
                "You are writing a caption for this specific video. Here is what "
                "the video actually contains:\n"
                f"{block}\n\n"
                f"Subject: {subject}\n"
                f"Heading: {heading}\n"
                "Rules: describe the concrete content above — what happens, what is "
                "said, what is shown. Stay on the same subject as the heading. "
                "2-3 short sentences. No hashtags. No URLs. No quotes. "
                "No generic filler like 'amazing moment'.\n"
                f"Language: {cfg.get('language', 'English')}. {extra}"
            )
        else:
            prompt = (
                f"Write a punchy social media caption about: {subject}.\n"
                f"Heading: {heading}\n"
                "Rules: 2-3 short sentences. No hashtags. No URLs. No quotes. "
                f"Language: {cfg.get('language', 'English')}. {extra}"
            )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=200) or ""
        body = raw.strip().strip('"').strip("'") if raw else ""
        if body and meta and not self._matches_video(body, meta, need=2):
            self._log("   ℹ️ AI caption drifted off-topic — using the video's own text.")
            body = ""
        return body or self._caption_from_meta(meta, cue, heading) \
            or f"Watch this amazing moment: {subject}!"

    def _ai_tool_enhance(self, mode):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        body = self._get_caption()
        if not body and mode != "caption":
            return

        def worker():
            if mode == "caption":
                if cfg.get("send_image"):
                    img = (cfg.get("image_choice") or "").strip()
                    if not img or not os.path.isfile(img):
                        self._ensure_images_available(cfg, 3)
                        img = self._pick_image(cfg)
                    if img:
                        title, text, _alt = self._image_text_for(img, cfg, force=True)
                        if title:
                            self.after(0, lambda t=title: self.video_heading.set(t))
                        if text:
                            self._set_caption(text)
                            self._log("✍️ Fresh AI title and caption written for the image.")
                        return
                use_topic = bool(cfg.get("use_topic", True))
                use_heading = bool(cfg.get("use_heading", True))
                path = self.video_path.get()
                meta = self._video_meta(path) if cfg.get("match_video_text", True) else {}
                topic = cfg.get("topic", "") if use_topic else ""
                if use_topic and not topic:
                    topic = self._topic_from_meta(meta)
                heading = cfg.get("video_heading", "") if use_heading else ""
                if use_heading and not heading:
                    heading = self._clean_title(meta.get("title") or "")
                cue = self._extract_video_cue(path) if path else ""
                text = self._ai_generate_caption(cfg, topic, heading, cue, meta)
                if text and use_heading:
                    text = self._ensure_caption_matches_heading(text, heading)
                if text:
                    self._set_caption(text)
                    self._log("✍️ AI caption written.")
                return
            if mode == "polish":
                meta = self._video_meta(self.video_path.get()) \
                    if cfg.get("match_video_text", True) else {}
                ctx = ""
                if meta.get("title"):
                    ctx = f"\nStay on this video: {meta['title']}."
                heading = self.video_heading.get().strip() \
                    if cfg.get("use_heading", True) else ""
                if heading:
                    ctx += f"\nKeep it consistent with the heading: {heading}."
                text = self._call_ai_raw(
                    f"Rewrite this caption tighter and punchier. Keep the meaning and "
                    f"stay faithful to the video:\n\n{body}{ctx}", cfg, 200)
                if text and not text.startswith("⚠️"):
                    if heading:
                        text = self._ensure_caption_matches_heading(text, heading)
                    self._set_caption(text)
                    self._log("💎 Caption polished.")
                return
            if mode == "hashtags":
                count = max(1, min(12, int(cfg.get("hashtag_count", 5))))
                match = bool(cfg.get("match_video_text", True))
                meta = self._video_meta(self.video_path.get()) if match else {}
                clean = self._strip_hashtags(body)
                topic = cfg.get("topic", "") if cfg.get("use_topic", True) else ""
                heading = cfg.get("video_heading", "") \
                    if cfg.get("use_heading", True) else ""
                tags = []
                if match:
                    tags += self._tags_from_meta(meta, count)
                tags += self._ai_generate_hashtags(cfg, heading, clean, topic,
                                                   self._guess_stance(clean), count, meta)
                if len(tags) < count:
                    tags += self._default_hashtags(topic or heading or meta.get("title"))
                tags = list(dict.fromkeys(tags))[:count]
                self._set_caption(self._insert_hashtags(clean, tags))
                self._log(f"🏷️ {len(tags)} hashtags added.")
        threading.Thread(target=worker, daemon=True).start()

    def _extract_hashtags(self, text):
        return re.findall(r"#[\w]{2,30}", text or "")

    def _strip_hashtags(self, text):
        out = []
        for line in (text or "").splitlines():
            cleaned = re.sub(r"(?<!\S)#[\w]{2,30}(?!\S)", "", line)
            cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
            out.append(cleaned)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()

    def _strip_url_lines(self, text):
        keep = []
        for line in (text or "").splitlines():
            s = line.strip()
            if s.startswith(("🎥 Video:", "📰 More Info:", "📰 News:", "🔗")):
                continue
            keep.append(line)
        return "\n".join(keep).strip()

    def _default_hashtags(self, topic, stance="neutral"):
        base = ["#viral", "#trending", "#reels", "#fyp", "#shorts", "#explore"]
        words = re.findall(r"[A-Za-z]{5,}", (topic or "").lower())[:4]
        tags = ["#" + w for w in words] + base
        if stance == "hype":
            tags = ["#mustwatch"] + tags
        if stance == "howto":
            tags = ["#howto"] + tags
        seen, out = set(), []
        for t in tags:
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out

    def _guess_stance(self, text):
        t = (text or "").lower()
        if any(w in t for w in ("wow", "insane", "huge", "breaking", "shock", "unbelievable")):
            return "hype"
        if any(w in t for w in ("how to", "guide", "tips", "tutorial")):
            return "howto"
        return "neutral"

    def _ai_generate_hashtags(self, cfg, heading, text, topic, stance, count, meta=None):
        meta = meta or {}
        block = self._context_block(meta, desc_limit=220, transcript_limit=500)
        prompt = (
            f"Return exactly {count} lowercase hashtags for this post. "
            "Space separated, each starting with #, no prose, no punctuation. "
            "Every hashtag must come from the actual subject matter.\n"
            f"{block}\n"
            f"Stance: {stance}\nHeading: {heading}\nTopic: {topic}\nBody: {text[:400]}"
        )
        raw = self._call_ai_raw(prompt, cfg, max_tokens=110)
        if not raw:
            return []
        tags = []
        for tok in raw.split():
            tok = re.sub(r"[^\w#]", "", tok.strip())
            if not tok.startswith("#"):
                tok = "#" + tok.lstrip("#")
            if len(tok) > 2 and tok.lower() not in [t.lower() for t in tags]:
                tags.append(tok)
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
            if ln.strip().startswith(("🎥 Video:", "📰 More Info:", "📰 News:", "🔗")) \
                    or "http" in ln:
                idx = i
                break
        if idx is None:
            return (text.rstrip() + "\n\n" + block).strip()
        before = "\n".join(lines[:idx]).rstrip()
        after = "\n".join(lines[idx:]).strip()
        return (before + "\n\n" + block + "\n\n" + after).strip()

    # -----------------------------------------------------------------------
    # CAPTION FINALISATION
    # -----------------------------------------------------------------------
    def _finalize_caption(self, base_caption, cfg, platform, heading, topic, meta=None):
        meta = meta or {}
        match = bool(cfg.get("match_video_text", True))
        limit = PLATFORM_LIMITS.get(platform, {}).get("chars", 1000)
        count = max(1, min(12, int(cfg.get("hashtag_count", 5))))
        existing_tags = self._extract_hashtags(base_caption)
        text = self._strip_hashtags(base_caption or "")
        text = self._strip_url_lines(text)

        url_block = []
        inc_video = bool(cfg.get("include_video_url", False))
        inc_news = bool(cfg.get("include_news_url", False))
        video_url_val = cfg.get("video_source_url", "").strip()
        news_url_val = cfg.get("news_article_url", "").strip()
        if inc_video and video_url_val:
            url_block.append(f"🎥 Video: {video_url_val}")
        if inc_news and news_url_val:
            url_block.append(f"📰 More Info: {news_url_val}")

        donation_line = ""
        if cfg.get("donation_in_post"):
            donation_line = self._donation_line(cfg)

        if url_block:
            url_chars = len("\n".join(url_block))
            if url_chars + 20 >= limit:
                self._log(f"⚠️ URL block too long for {platform} — skipping URLs in caption.")
                url_block = []

        tags = list(existing_tags)
        auto_tags = bool(cfg.get("auto_ai_hashtags", True))
        if auto_tags and len(tags) < count:
            need = count - len(tags)
            meta_tags = self._tags_from_meta(meta, need * 3) if match else []
            candidates = list(meta_tags)
            candidates += self._ai_generate_hashtags(
                cfg, heading, text, topic,
                self._guess_stance(f"{heading} {topic} {text}"), need * 2, meta)
            candidates += self._default_hashtags(topic or heading or meta.get("title"))

            hay = self._meta_haystack(meta) if match else ""
            seen = {t.lower() for t in tags}

            for t in candidates:
                if len(tags) >= count:
                    break
                core = t.lstrip("#").lower()
                if not core or t.lower() in seen:
                    continue
                if match and hay and core not in hay:
                    continue
                seen.add(t.lower())
                tags.append(t)

            for t in candidates:
                if len(tags) >= count:
                    break
                if t.lower() in seen:
                    continue
                seen.add(t.lower())
                tags.append(t)

        hashtag_line = " ".join(tags) if tags else ""
        url_reserve = len("\n".join(url_block)) + 2 if url_block else 0
        hashtag_reserve = len(hashtag_line) + 2 if hashtag_line else 0
        donate_reserve = len(donation_line) + 2 if donation_line else 0
        body_limit = max(20, limit - url_reserve - hashtag_reserve - donate_reserve)
        body = text if len(text) <= body_limit else clip_text(text, body_limit)

        parts = [body.rstrip()]
        if donation_line:
            parts.append(donation_line)
        if hashtag_line:
            parts.append(hashtag_line)
        if url_block:
            parts.append("\n".join(url_block))
        return clip_text("\n\n".join(p for p in parts if p), limit)

    def _extract_video_cue(self, path):
        return Path(path).stem.replace("_", " ").replace("-", " ")[:60]

    def _get_caption(self):
        try:
            return self.post_text.get("1.0", "end").strip()
        except Exception:
            return ""

    def _set_caption(self, text):
        def apply():
            try:
                self.post_text.delete("1.0", "end")
                self.post_text.insert("1.0", text)
            except Exception:
                pass
        self.after(0, apply)

    def _on_caption_modified(self, _evt=None):
        try:
            self.post_text.edit_modified(False)
        except Exception:
            pass
        if self._preview_job:
            try:
                self.after_cancel(self._preview_job)
            except Exception:
                pass

        def update():
            try:
                self.char_label.configure(text=str(len(self._get_caption())))
            except Exception:
                pass
        self._preview_job = self.after(400, update)

    def _tool_ai_caption(self):
        self._ai_tool_enhance("caption")

    def _tool_polish(self):
        self._ai_tool_enhance("polish")

    def _tool_hashtags(self):
        self._ai_tool_enhance("hashtags")

    def _tool_clear_caption(self):
        self._set_caption("")

    # -----------------------------------------------------------------------
    # RENDER / CACHE / NORMALISE
    # -----------------------------------------------------------------------
    def _render_signature(self, cfg, source, overlay):
        raw = "|".join([
            source, file_sig(source), str(cfg.get("video_target")),
            str(cfg.get("video_orientation")), overlay,
            f"{int(bool(cfg.get('include_video_url')))}:"
            f"{int(bool(cfg.get('include_news_url')))}",
            "ov1" if overlay else "ov0",
        ])
        sig_hash = hashlib.md5(raw.encode()).hexdigest()[:12]
        return file_md5(source)[:10] + "_" + sig_hash

    def _cached_render(self, sig):
        path = CACHE_DIR / f"reel_{sig}.mp4"
        if (path.exists() and path.stat().st_size > 40000
                and self._ffprobe_ok(str(path))):
            return str(path)
        return None

    def _ffprobe_ok(self, path):
        try:
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=codec_name,width,height,pix_fmt",
                 "-of", "default=nw=1", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            out = p.stdout.decode(errors="ignore")
            if p.returncode != 0:
                return False
            if "codec_name=h264" not in out or "pix_fmt=yuv420p" not in out:
                return False
            for line in out.splitlines():
                if line.startswith("width=") and int(line.split("=")[1]) % 2:
                    return False
                if line.startswith("height=") and int(line.split("=")[1]) % 2:
                    return False
            return True
        except Exception:
            return False

    def _video_decodes(self, path, seconds=20):
        if not path or not os.path.isfile(path):
            return False
        try:
            p = subprocess.run(
                ["ffmpeg", "-v", "error", "-xerror", "-i", path,
                 "-t", str(seconds), "-f", "null", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
            err = (p.stderr or b"").decode(errors="ignore").strip()
            return p.returncode == 0 and not err
        except Exception:
            return False

    def _probe_media(self, path):
        dur, has_audio = 0.0, False
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                "format=duration", "-of", "default=nw=1:nk=1", path],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            if r.returncode == 0:
                try:
                    dur = float(r.stdout.decode(errors="ignore").strip().splitlines()[0])
                except Exception:
                    dur = 0.0
            r2 = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                                 "-show_entries", "stream=codec_type",
                                 "-of", "csv=p=0", path],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            if r2.returncode == 0 and "audio" in r2.stdout.decode(errors="ignore").lower():
                has_audio = True
        except Exception:
            pass
        if dur <= 0 or dur > 14400:
            dur = 30.0
        return max(0.5, dur), has_audio

    def _probe_dimensions(self, path):
        try:
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            parts = p.stdout.decode(errors="ignore").strip().split(",")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                return int(parts[0]), int(parts[1])
        except Exception:
            pass
        return 720, 1280

    def _is_uploadable(self, path, max_bytes):
        if not path or not os.path.isfile(path):
            return False
        if Path(path).suffix.lower() != ".mp4":
            return False
        if os.path.getsize(path) > max_bytes:
            return False
        if not self._ffprobe_ok(path):
            return False
        dur, has_audio = self._probe_media(path)
        if not has_audio:
            return False
        if dur < 1.0 or dur > BSKY_MAX_SECONDS + 6:
            return False
        return self._video_decodes(path)

    def _ensure_uploadable_mp4(self, source, cfg, max_bytes, force=False, tag="bsky"):
        if not source or not os.path.isfile(source):
            return None
        if not self._has_ffmpeg():
            self._log("❌ FFmpeg missing — cannot prepare upload.")
            return None

        if not force and self._is_uploadable(source, max_bytes):
            return source

        stamp_src = file_md5(source) + str(os.path.getmtime(source)) + tag
        if force:
            stamp_src += str(int(time.time()))
        stamp = hashlib.md5(stamp_src.encode()).hexdigest()[:12]
        out = CACHE_DIR / f"up_{tag}_{stamp}.mp4"

        orient = cfg.get("video_orientation", ORIENTATIONS[0])
        W, H = (720, 1280) if "720x1280" in orient else (
            (1080, 1080) if "1:1" in orient else (1080, 1920))
        W -= W % 2
        H -= H % 2

        dur, has_audio = self._probe_media(source)
        dur = max(1.0, min(dur, BSKY_MAX_SECONDS))

        vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,"
              f"setsar=1,fps=30,format=yuv420p")

        self._log(f"🎬 Preparing probe-safe MP4 ({W}x{H}, {dur:.0f}s, "
                  f"audio={'yes' if has_audio else 'injected'})…")
        self._set_activity("🎬 Preparing upload-safe video…")

        ok = False
        for attempt, (crf, preset) in enumerate(((23, "veryfast"), (26, "ultrafast")), 1):
            try:
                if out.exists():
                    out.unlink()
            except Exception:
                pass

            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                   "-i", source]
            if not has_audio:
                cmd += ["-f", "lavfi", "-i",
                        "anullsrc=channel_layout=stereo:sample_rate=44100"]
            cmd += ["-t", f"{dur:.2f}", "-vf", vf, "-map", "0:v:0"]
            if has_audio:
                cmd += ["-map", "0:a:0"]
            else:
                cmd += ["-map", "1:a:0"]
            cmd += ["-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
                    "-c:v", "libx264", "-profile:v", "main", "-level", "4.0",
                    "-preset", preset, "-crf", str(crf),
                    "-maxrate", "4M", "-bufsize", "8M",
                    "-pix_fmt", "yuv420p", "-r", "30",
                    "-g", "60", "-keyint_min", "30", "-sc_threshold", "0",
                    "-avoid_negative_ts", "make_zero",
                    *ffmpeg_sync_args(), "-map_metadata", "-1",
                    "-movflags", "+faststart", str(out)]
            if not has_audio:
                cmd.insert(cmd.index("-t"), "-shortest")

            try:
                proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, timeout=900)
            except Exception as exc:
                self._log(f"   encode error (attempt {attempt}): {exc}")
                continue

            if (proc.returncode == 0 and out.exists()
                    and out.stat().st_size > 40000
                    and self._ffprobe_ok(str(out))
                    and self._video_decodes(str(out))):
                ok = True
                break
            err = (proc.stderr or b"").decode(errors="ignore").strip().splitlines()[-3:]
            self._log(f"   encode attempt {attempt} failed: {' | '.join(err)}")

        if not ok:
            return None

        if out.stat().st_size > max_bytes:
            self._log(f"📉 {out.stat().st_size // (1024*1024)}MB > "
                      f"{max_bytes // (1024*1024)}MB — recompressing…")
            target_mb = (max_bytes / (1024 * 1024)) * 0.92
            d, _ = self._probe_media(str(out))
            kbps = max(400, int((target_mb * 8192) / max(5.0, d)))
            capped = out.with_suffix(".cap.mp4")
            cmd2 = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(out),
                    "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k",
                    "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                    "-avoid_negative_ts", "make_zero",
                    *ffmpeg_sync_args(), "-movflags", "+faststart", str(capped)]
            try:
                p3 = subprocess.run(cmd2, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=900)
                if (p3.returncode == 0 and capped.exists()
                        and capped.stat().st_size <= max_bytes
                        and self._ffprobe_ok(str(capped))
                        and self._video_decodes(str(capped))):
                    os.replace(capped, out)
            except Exception:
                pass

        self._log(f"✅ Upload-safe MP4 ready "
                  f"({os.path.getsize(out) // 1024} KB)")
        return str(out)

    def _normalise_for_upload(self, source, cfg, max_bytes=None):
        if not source or not os.path.isfile(source):
            return None
        if not self._has_ffmpeg():
            self._log("❌ FFmpeg missing — cannot normalise video.")
            return None
        sig = "norm_" + file_md5(source)[:10]
        if max_bytes:
            sig += f"_{max_bytes // (1024 * 1024)}m"
        out = CACHE_DIR / f"{sig}.mp4"
        if out.exists() and out.stat().st_size > 40000 and self._ffprobe_ok(str(out)):
            return str(out)

        src_ext = Path(source).suffix.lower()
        if src_ext not in VIDEO_EXTS:
            self._log(f"⚠️ Unusual source format '{src_ext}' — will transcode anyway.")
        self._log(f"🎬 Normalising {src_ext or 'video'} → MP4/H.264…")
        self._set_activity(f"🎬 Normalising {src_ext} → MP4…")
        orient = cfg.get("video_orientation", ORIENTATIONS[0])
        W, H = (720, 1280) if "720x1280" in orient else (
            (1080, 1080) if "1:1" in orient else (1080, 1920))
        W -= W % 2
        H -= H % 2
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p")
        _, has_audio = self._probe_media(source)

        def _run(crf, preset, audio_br):
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", source,
                   "-vf", vf, "-map", "0:v:0"]
            if has_audio:
                cmd += ["-map", "0:a:0", "-c:a", "aac", "-ar", "44100", "-ac", "2",
                        "-b:a", audio_br]
            cmd += ["-c:v", "libx264", "-profile:v", "main", "-level", "4.1",
                    "-preset", preset, "-crf", str(crf),
                    "-maxrate", "4M", "-bufsize", "8M",
                    "-pix_fmt", "yuv420p", "-r", "30", *ffmpeg_sync_args(),
                    "-map_metadata", "-1", "-movflags", "+faststart", str(out)]
            return subprocess.run(cmd, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=600)

        try:
            proc = _run(23, "veryfast", "128k")
        except Exception as exc:
            self._log(f"Normalise error: {exc}")
            return None
        if proc.returncode != 0 or not self._ffprobe_ok(str(out)):
            err = (proc.stderr or b"").decode(errors="ignore").strip().splitlines()[-2:]
            self._log(f"First normalise pass failed: {' | '.join(err)}")
            self._log("🎬 Retrying normalise (faster preset)…")
            try:
                proc2 = _run(28, "veryfast", "96k")
            except Exception as exc:
                self._log(f"Normalise retry error: {exc}")
                return None
            if proc2.returncode != 0 or not self._ffprobe_ok(str(out)):
                err2 = (proc2.stderr or b"").decode(errors="ignore").strip().splitlines()[-2:]
                self._log(f"Normalise retry failed: {' | '.join(err2)}")
                return None

        if max_bytes and out.stat().st_size > max_bytes:
            self._log(f"📉 Video {out.stat().st_size // (1024*1024)}MB > "
                      f"{max_bytes // (1024*1024)}MB — recompressing…")
            target_mb = (max_bytes / (1024 * 1024)) * 0.95
            dur, _ = self._probe_media(source)
            bitrate_kbps = max(500, int((target_mb * 8192) / max(10, dur)))
            capped = out.with_suffix(".capped.mp4")
            cmd2 = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(out),
                    "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{bitrate_kbps}k",
                    "-maxrate", f"{bitrate_kbps}k", "-bufsize", f"{bitrate_kbps * 2}k",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                    *ffmpeg_sync_args(), "-movflags", "+faststart", str(capped)]
            try:
                p3 = subprocess.run(cmd2, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=600)
                if p3.returncode == 0 and capped.exists():
                    os.replace(capped, out)
            except Exception:
                pass

        self._log(self._t("msg_safe", w=W, h=H))
        return str(out)

    def _recreate_video_to_reel(self, cfg, source, overlay, force=False):
        if not source or not os.path.isfile(source):
            return None
        if not self._has_ffmpeg():
            return None
        overlay = (overlay or "").strip()
        if overlay and not HAS_PIL:
            return None

        sig = self._render_signature(cfg, source, overlay)
        hit = self._cached_render(sig)
        if hit and not force:
            self._log(self._t("msg_render_reuse"))
            return hit

        with self._render_lock:
            hit = self._cached_render(sig)
            if hit and not force:
                self._log(self._t("msg_render_reuse"))
                return hit
            orient = cfg.get("video_orientation", ORIENTATIONS[0])
            W, H = (720, 1280) if "720x1280" in orient else (
                (1080, 1080) if "1:1" in orient else (1080, 1920))
            W -= W % 2
            H -= H % 2
            duration, has_audio = self._probe_media(source)

            target = str(cfg.get("video_target") or DEFAULT_TARGET)
            if target == "Auto":
                want = duration
            else:
                try:
                    want = float(target)
                except Exception:
                    want = 90.0
            want = max(5.0, min(want, duration, 600.0))

            start = 0.0
            if duration > want + 1:
                start = round(random.uniform(0, max(0.0, duration - want - 0.5)), 2)

            out = CACHE_DIR / f"reel_{sig}.mp4"
            png = None
            y_off = 0
            if overlay:
                band_h = int(H * 0.26)
                band_h -= band_h % 2
                if band_h < 2:
                    band_h = 2
                y_off = H - band_h
                y_off -= y_off % 2
                png = CACHE_DIR / f"ov_{sig}.png"
                try:
                    img = Image.new("RGBA", (W, band_h), (0, 0, 0, 170))
                    draw = ImageDraw.Draw(img)
                    try:
                        font = ImageFont.truetype(
                            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                            max(20, int(W * 0.038)))
                    except Exception:
                        font = ImageFont.load_default()
                    wrap_at = max(16, int(W / max(8, W * 0.021)))
                    lines = textwrap.wrap(overlay[:600], width=wrap_at)
                    y = 18
                    for line in lines[:8]:
                        if y + 24 > band_h:
                            break
                        draw.text((24, y), line, font=font, fill=(255, 215, 0, 255))
                        y += int(W * 0.048)
                    img.save(png)
                except Exception as exc:
                    self._log(f"Overlay build failed: {exc}")
                    return None

            base_cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-ss", f"{start:.2f}", "-t", f"{want:.2f}", "-i", source]
            if overlay:
                vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H},setsar=1,fps=30[bg];"
                      f"[bg][1:v]overlay=0:{y_off},format=yuv420p[out]")
                cmd = base_cmd + ["-i", str(png), "-filter_complex", vf, "-map", "[out]"]
            else:
                vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H},setsar=1,fps=30,format=yuv420p[out]")
                cmd = base_cmd + ["-filter_complex", vf, "-map", "[out]"]
            if has_audio:
                cmd += ["-map", "0:a?", "-c:a", "aac", "-ar", "44100", "-ac", "2",
                        "-b:a", "128k"]
            cmd += ["-c:v", "libx264", "-profile:v", "main", "-level", "4.1",
                    "-preset", "veryfast", "-crf", "23", "-maxrate", "4M",
                    "-bufsize", "8M", "-pix_fmt", "yuv420p", "-r", "30",
                    "-avoid_negative_ts", "make_zero",
                    *ffmpeg_sync_args(), "-map_metadata", "-1",
                    "-movflags", "+faststart", str(out)]

            label = "with overlay" if overlay else "clean"
            self._log(f"♻️ Rendering {want:.0f}s reel ({label})…")
            self._set_activity(f"♻️ Rendering {want:.0f}s reel…")
            try:
                proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, timeout=600)
            except Exception as exc:
                self._log(f"FFmpeg error: {exc}")
                return None
            if proc.returncode != 0 or not out.exists():
                err = (proc.stderr or b"").decode(errors="ignore").strip().splitlines()[-3:]
                self._log(f"❌ Render FFmpeg failed: {' | '.join(err)}")
                return None
            if not self._ffprobe_ok(str(out)) or not self._video_decodes(str(out)):
                self._log("⚠️ Render failed validation — falling back to normalise.")
                return self._normalise_for_upload(source, cfg)
            self._log(f"✅ Reel ready ({want:.0f}s, {os.path.getsize(out)//1024} KB)")
            return str(out)

    def _render_click(self):
        if self._cycle_busy.is_set():
            self._log("⏳ Busy — render skipped.")
            return
        self._snapshot_cfg()
        cfg = self._get_cfg()

        def worker():
            src = self.video_path.get()
            if not src or not os.path.isfile(src):
                src = self._fetch_next_fresh_video_sync(cfg)
            if not src:
                self._log("❌ No source video for render.")
                return
            overlay = self._overlay_text(src)
            out = self._recreate_video_to_reel(cfg, src, overlay,
                                               force=self.force_render.get())
            if out:
                self._set_activity(f"✅ Reel ready: {Path(out).name}")
        threading.Thread(target=worker, daemon=True).start()

    # =======================================================================
    # DAILY-LIMIT GATE + PREFLIGHT + POSTING
    # =======================================================================
    def _daily_gate(self, platform):
        rolled = self.daily_state.force_rollover_check()
        if rolled:
            self._log("🌅 Daily counters rolled over (new day).")
            self._update_daily_ui()
        allowed, until, count, limit = self.daily_state.can_post(platform)
        if allowed:
            return True
        self._log(f"⏸ {platform} daily limit reached ({count}/{limit}) — "
                  f"auto-resume in {fmt_countdown(until)} at "
                  f"{_next_reset_time().strftime('%H:%M:%S')}")
        self._set_activity(f"⏸ {platform} blocked ({count}/{limit}) — "
                           f"resumes in {fmt_countdown(until)}")
        return False

    def _preflight_platform(self, platform, cfg):
        if platform == "Bluesky":
            handle = cfg.get("bluesky_handle", "").strip().lstrip("@")
            pw = cfg.get("bluesky_app_password", "").strip()
            if not handle or not pw:
                return False, "Missing Bluesky credentials."
            try:
                r = requests.post(
                    "https://bsky.social/xrpc/com.atproto.server.createSession",
                    json={"identifier": handle, "password": pw}, timeout=20)
                if r.status_code != 200:
                    return False, f"Bluesky login failed ({r.status_code}): {r.text[:200]}"
                sess = r.json()
                if not sess.get("accessJwt"):
                    return False, "Bluesky login returned no accessJwt."
                pds_host = self._bsky_resolve_pds_host(sess)
                try:
                    tok = self._bsky_video_quota_token(sess, pds_host)
                    rr = requests.get(
                        "https://video.bsky.app/xrpc/app.bsky.video.getUploadLimits",
                        headers={"Authorization": f"Bearer {tok}"}, timeout=15)
                    if rr.status_code == 200:
                        lim = rr.json()
                        remaining = lim.get("remainingDailyVideos")
                        if remaining is not None and remaining <= 0:
                            return False, "Bluesky daily video upload quota exhausted."
                        self._log(f"   ✅ Bluesky preflight OK "
                                  f"({remaining} videos left today)")
                    else:
                        self._log(f"   ⚠️ Bluesky quota preflight returned "
                                  f"{rr.status_code} (non-blocking — upload will "
                                  f"still be attempted)")
                except Exception as exc:
                    self._log(f"   ⚠️ Bluesky quota preflight error: {exc} "
                              f"(non-blocking)")
                return True, "ok"
            except Exception as exc:
                return False, f"Bluesky preflight error: {exc}"

        for key, _ in PLATFORM_CREDS.get(platform, []):
            if not cfg.get(key, "").strip():
                return False, f"Missing {key}"
        return True, "ok"

    def _record_success(self, platform):
        self.daily_state.record_post(platform)
        _, _, count, limit = self.daily_state.can_post(platform)
        self._log(f"📊 {platform}: {count}/{limit} today")
        self.session_stats["posted"] += 1
        self._update_stats_ui()
        try:
            self._update_daily_ui()
        except Exception:
            pass

    # =======================================================================
    # BLUESKY
    # =======================================================================
    def _bsky_get_service_token(self, sess, pds_host, aud, lxm, expire_seconds):
        endpoint = f"https://{pds_host}/xrpc/com.atproto.server.getServiceAuth"
        params = {"aud": aud, "exp": int(time.time()) + expire_seconds,
                  "lxm": lxm}
        r = requests.get(endpoint,
                         headers={"Authorization": f"Bearer {sess['accessJwt']}"},
                         params=params, timeout=20)
        if r.status_code != 200:
            raise RuntimeError(
                f"getServiceAuth failed ({r.status_code}): {r.text[:400]}")
        token = r.json().get("token")
        if not token:
            raise RuntimeError("getServiceAuth returned no token")
        return token

    def _bsky_video_quota_token(self, sess, pds_host):
        return self._bsky_get_service_token(
            sess, pds_host, "did:web:video.bsky.app",
            "app.bsky.video.getUploadLimits", 1800)

    def _bsky_video_job_token(self, sess, pds_host):
        return self._bsky_get_service_token(
            sess, pds_host, "did:web:video.bsky.app",
            "app.bsky.video.getJobStatus", 1800)

    def _bsky_upload_token(self, sess, pds_host):
        return self._bsky_get_service_token(
            sess, pds_host, f"did:web:{pds_host}",
            "com.atproto.repo.uploadBlob", 1800)

    def _bsky_resolve_pds_host(self, sess):
        did = sess.get("did", "")
        did_doc = sess.get("didDoc")
        if isinstance(did_doc, dict):
            for s in did_doc.get("service") or []:
                if str(s.get("id", "")).endswith("#atproto_pds"):
                    ep = s.get("serviceEndpoint", "")
                    if ep:
                        return ep.replace("https://", "").replace("http://", "").rstrip("/")
        try:
            r = requests.get(f"https://plc.directory/{did}", timeout=15)
            if r.status_code == 200:
                doc = r.json()
                for s in doc.get("service") or []:
                    if str(s.get("id", "")).endswith("#atproto_pds"):
                        ep = s.get("serviceEndpoint", "")
                        if ep:
                            return ep.replace("https://", "").replace("http://", "").rstrip("/")
        except Exception as exc:
            self._log(f"   ⚠️ PDS resolution failed: {exc}")
        return "bsky.social"

    def _bluesky_upload_video(self, sess, video_path, cfg=None):
        cfg = cfg or {}
        video_service = "https://video.bsky.app"
        max_bytes = 100 * 1024 * 1024

        if not sess.get("did"):
            raise RuntimeError("Bluesky session has no DID.")
        if not sess.get("accessJwt"):
            raise RuntimeError("Bluesky session has no access token.")

        pds_host = self._bsky_resolve_pds_host(sess)

        prepared = self._ensure_uploadable_mp4(video_path, cfg, max_bytes, tag="bsky")
        if not prepared:
            raise RuntimeError("Could not produce a valid MP4 for Bluesky upload.")
        video_path = prepared
        file_size = os.path.getsize(video_path)
        if file_size > max_bytes:
            raise RuntimeError(f"Video too large for Bluesky: "
                               f"{file_size // (1024*1024)}MB > 100MB")

        try:
            quota_token = self._bsky_video_quota_token(sess, pds_host)
            r_lim = requests.get(
                f"{video_service}/xrpc/app.bsky.video.getUploadLimits",
                headers={"Authorization": f"Bearer {quota_token}"}, timeout=15)
            if r_lim.status_code == 200:
                limits = r_lim.json()
                remaining = limits.get("remainingDailyVideos")
                remaining_bytes = limits.get("remainingDailyBytes")
                if remaining is not None and remaining <= 0:
                    raise RuntimeError("Bluesky daily video upload quota exhausted")
                if remaining_bytes is not None and file_size > remaining_bytes:
                    raise RuntimeError(
                        f"Video exceeds Bluesky daily byte quota "
                        f"({file_size} > {remaining_bytes})")
                self._log(f"   📊 Bluesky quota: "
                          f"{remaining if remaining is not None else '?'} videos left")
            else:
                self._log(f"   ⚠️ Quota preflight returned {r_lim.status_code} "
                          f"(non-blocking) — proceeding to upload.")
        except RuntimeError:
            raise
        except Exception as exc:
            self._log(f"   ⚠️ Quota preflight error: {exc} (non-blocking)")

        upload_token = self._bsky_upload_token(sess, pds_host)
        self._set_activity("⬆ Uploading video to Bluesky…")

        r = None
        for attempt in (1, 2):
            with open(video_path, "rb") as fh:
                video_bytes = fh.read()
            r = requests.post(
                f"{video_service}/xrpc/app.bsky.video.uploadVideo",
                headers={
                    "Authorization": f"Bearer {upload_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(video_bytes)),
                },
                params={"did": sess["did"], "name": Path(video_path).name},
                data=video_bytes, timeout=300)

            if r.status_code in (200, 202):
                break
            if (r.status_code >= 500 and "probe" in r.text.lower() and attempt == 1):
                self._log("   🔁 Bluesky could not probe the video — "
                          "re-encoding from scratch and retrying…")
                retry_path = self._ensure_uploadable_mp4(
                    video_path, cfg, max_bytes, force=True, tag="bsky")
                if not retry_path:
                    self._log("   ⚠️ Re-encode failed — reporting original error.")
                    break
                video_path = retry_path
                continue
            break

        if r is None:
            raise RuntimeError("Bluesky upload produced no response.")

        if r.status_code == 409:
            self._log("   ℹ️ Bluesky reports video already exists — continuing.")
        elif r.status_code == 429:
            raise RuntimeError(f"Bluesky quota exceeded: {r.text[:300]}")
        elif r.status_code not in (200, 202):
            raise RuntimeError(f"Bluesky uploadVideo failed ({r.status_code}): "
                               f"{r.text[:400]}")

        resp_json = r.json() if r.content else {}
        job_status = resp_json.get("jobStatus") or resp_json
        job_id = job_status.get("jobId")
        blob = job_status.get("blob")

        if blob:
            return blob

        if not job_id:
            self._log("   ⚠️ No jobId — trying direct uploadBlob fallback…")
            with open(video_path, "rb") as f:
                r2 = requests.post(
                    f"https://{pds_host}/xrpc/com.atproto.repo.uploadBlob",
                    headers={"Authorization": f"Bearer {sess['accessJwt']}"},
                    files={"file": (Path(video_path).name, f, "video/mp4")},
                    timeout=300)
            if r2.status_code == 200:
                return r2.json().get("blob")
            raise RuntimeError(f"Bluesky uploadBlob fallback failed "
                               f"({r2.status_code}): {r2.text[:300]}")

        self._set_activity("⏳ Bluesky processing video…")
        try:
            status_token = self._bsky_video_job_token(sess, pds_host)
        except Exception:
            status_token = None

        for _ in range(90):
            time.sleep(2)
            if status_token is None:
                try:
                    status_token = self._bsky_video_job_token(sess, pds_host)
                except Exception:
                    continue
            try:
                sr = requests.get(
                    f"{video_service}/xrpc/app.bsky.video.getJobStatus",
                    headers={"Authorization": f"Bearer {status_token}"},
                    params={"jobId": job_id}, timeout=20)
                if sr.status_code == 401:
                    try:
                        status_token = self._bsky_video_job_token(sess, pds_host)
                    except Exception:
                        status_token = None
                    continue
                if sr.status_code != 200:
                    continue
                st = sr.json().get("jobStatus", {})
                if st.get("blob"):
                    return st["blob"]
                state = st.get("state")
                if state == "JOB_STATE_COMPLETED" and st.get("blob"):
                    return st["blob"]
                if state == "JOB_STATE_FAILED":
                    err_msg = st.get("message") or st.get("error") or "unknown"
                    if "unconfirmed_email" in str(err_msg).lower():
                        raise RuntimeError(
                            "Bluesky upload refused: email not confirmed. "
                            "Verify your email on bsky.social and try again.")
                    raise RuntimeError(f"Bluesky video processing failed: {err_msg}")
            except requests.RequestException:
                continue
        raise RuntimeError("Bluesky video processing timed out")

    def _bluesky_upload_image(self, sess, image_path, alt=""):
        if not sess.get("did") or not sess.get("accessJwt"):
            raise RuntimeError("Bluesky session incomplete.")
        pds_host = self._bsky_resolve_pds_host(sess)
        mime = mimetypes.guess_type(image_path)[0] or "image/jpeg"
        with open(image_path, "rb") as fh:
            data = fh.read()
        r = requests.post(
            f"https://{pds_host}/xrpc/com.atproto.repo.uploadBlob",
            headers={"Authorization": f"Bearer {sess['accessJwt']}",
                     "Content-Type": mime,
                     "Content-Length": str(len(data))},
            data=data, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"Bluesky image upload failed ({r.status_code}): "
                               f"{r.text[:300]}")
        blob = r.json().get("blob")
        if not blob:
            raise RuntimeError("Bluesky image upload returned no blob.")
        return blob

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

        post = {
            "$type": "app.bsky.feed.post",
            "text": text[:300],
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if embed:
            post["embed"] = embed

        hdr = {"Authorization": f"Bearer {sess['accessJwt']}"}
        rp = requests.post(
            "https://bsky.social/xrpc/com.atproto.repo.createRecord",
            headers=hdr,
            json={"repo": sess["did"],
                  "collection": "app.bsky.feed.post",
                  "record": post},
            timeout=20)
        if rp.status_code != 200:
            raise RuntimeError(f"Bluesky createRecord failed ({rp.status_code}): "
                               f"{rp.text[:300]}")
        return rp.json()

    # =======================================================================
    # OTHER POSTERS
    # =======================================================================
    def _post_facebook(self, text, video_path, cfg, image_path=None, image_alt=""):
        pid = cfg.get("fb_page_id", "").strip()
        tok = cfg.get("fb_page_token", "").strip()
        if not pid or not tok:
            raise RuntimeError("Missing Facebook Page credentials.")
        if image_path and os.path.isfile(image_path):
            with open(image_path, "rb") as f:
                r = requests.post(
                    f"https://graph.facebook.com/{FB_API_VERSION}/{pid}/photos",
                    data={"message": text, "access_token": tok}, files={"source": f},
                    timeout=300)
                r.raise_for_status()
            return r.json()
        if video_path and os.path.isfile(video_path):
            with open(video_path, "rb") as f:
                r = requests.post(
                    f"https://graph-video.facebook.com/{FB_API_VERSION}/{pid}/videos",
                    data={"description": text, "access_token": tok},
                    files={"source": f}, timeout=300)
                r.raise_for_status()
            return r.json()
        r = requests.post(
            f"https://graph.facebook.com/{FB_API_VERSION}/{pid}/feed",
            data={"message": text, "access_token": tok}, timeout=60)
        r.raise_for_status()
        return r.json()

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
                                   files={"file": f}, timeout=300)
                rm.raise_for_status()
                media_id = rm.json().get("id")
        data = {"status": text[:5000]}
        if media_id:
            data["media_ids[]"] = media_id
        r = requests.post(f"{inst}/api/v1/statuses", headers=hdr,
                          data=data, timeout=60)
        r.raise_for_status()
        return r.json()

    def _post_linkedin(self, text, video_path, cfg, image_path=None, image_alt=""):
        urn = cfg.get("linkedin_person_urn", "").strip()
        tok = cfg.get("linkedin_token", "").strip()
        if not urn or not tok:
            raise RuntimeError("Missing LinkedIn credentials.")
        hdr = {"Authorization": f"Bearer {tok}",
               "Content-Type": "application/json",
               "X-Restli-Protocol-Version": "2.0.0"}

        media = []
        if image_path and os.path.isfile(image_path):
            try:
                reg = requests.post(
                    "https://api.linkedin.com/v2/assets?action=registerUpload",
                    headers=hdr,
                    json={"registerUploadRequest": {
                        "recipes": ["urn:li:digitalmediaRecipe:feedshare-image"],
                        "owner": urn,
                        "serviceRelationships": [{
                            "relationshipType": "OWNER",
                            "identifier": "urn:li:userGeneratedContent"}]}},
                    timeout=60)
                reg.raise_for_status()
                val = (reg.json().get("value") or {})
                upload_url = (((val.get("uploadMechanism") or {}).get(
                    "com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest")
                    or {}).get("uploadUrl"))
                asset = val.get("asset")
                if upload_url and asset:
                    with open(image_path, "rb") as f:
                        up = requests.put(upload_url,
                                          headers={"Authorization": f"Bearer {tok}"},
                                          data=f, timeout=300)
                        up.raise_for_status()
                    media = [{
                        "status": "READY",
                        "description": {"text": clip_text(image_alt, 200)},
                        "media": asset,
                        "title": {"text": clip_text(image_alt or "Image", 100)}}]
            except Exception as exc:
                self._log(f"   ⚠️ LinkedIn image upload failed ({exc}) — text only.")

        payload = {
            "author": urn,
            "lifecycleState": "PUBLISHED",
            "specificContent": {
                "com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": text[:3000]},
                    "shareMediaCategory": "IMAGE" if media else "NONE",
                }
            },
            "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"}
        }
        if media:
            payload["specificContent"]["com.linkedin.ugc.ShareContent"]["media"] = media
        r = requests.post("https://api.linkedin.com/v2/ugcPosts",
                          headers=hdr, json=payload, timeout=60)
        r.raise_for_status()
        return r.json() if r.content else {}

    def _post_x(self, text, video_path, cfg, image_path=None, image_alt=""):
        if not HAS_OAUTH1:
            raise RuntimeError("requests_oauthlib not installed for X OAuth1.")
        ck = cfg.get("x_api_key", "").strip()
        cs = cfg.get("x_api_secret", "").strip()
        at = cfg.get("x_access_token", "").strip()
        asec = cfg.get("x_access_secret", "").strip()
        if not all((ck, cs, at, asec)):
            raise RuntimeError("Missing X / Twitter credentials.")
        auth = OAuth1(ck, cs, at, asec)

        media_ids = []
        if image_path and os.path.isfile(image_path):
            try:
                with open(image_path, "rb") as f:
                    up = requests.post("https://upload.twitter.com/1.1/media/upload.json",
                                       auth=auth, files={"media": f}, timeout=180)
                up.raise_for_status()
                mid = up.json().get("media_id_string")
                if mid:
                    media_ids.append(mid)
            except Exception as exc:
                self._log(f"   ⚠️ X media upload failed ({exc}) — text only.")

        body = {"text": text[:280]}
        if media_ids:
            body["media"] = {"media_ids": media_ids}
        r = requests.post("https://api.twitter.com/2/tweets",
                          auth=auth, json=body, timeout=60)
        r.raise_for_status()
        return r.json()

    def _post_threads(self, text, video_path, cfg, image_path=None, image_alt=""):
        uid = cfg.get("threads_user_id", "").strip()
        tok = cfg.get("threads_token", "").strip()
        if not uid or not tok:
            raise RuntimeError("Missing Threads credentials.")
        if image_path and os.path.isfile(image_path):
            self._log("   ℹ️ Threads needs a public image URL — posting text only.")
        r = requests.post(
            f"https://graph.threads.net/v1.0/{uid}/threads",
            data={"media_type": "TEXT", "text": text[:500], "access_token": tok},
            timeout=60)
        r.raise_for_status()
        cid = r.json().get("id")
        r2 = requests.post(
            f"https://graph.threads.net/v1.0/{uid}/threads_publish",
            data={"creation_id": cid, "access_token": tok}, timeout=60)
        r2.raise_for_status()
        return r2.json()

    def _post_telegram(self, text, video_path, cfg, image_path=None, image_alt=""):
        tok = cfg.get("telegram_bot_token", "").strip()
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
                                  files={"video": f}, timeout=300)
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

    # ---------- post flow ----------
    def _prepare_post_content(self, cfg, video_path, meta=None):
        use_topic = bool(cfg.get("use_topic", True))
        use_heading = bool(cfg.get("use_heading", True))
        match = bool(cfg.get("match_video_text", True))
        cue = self._extract_video_cue(video_path) if video_path else ""
        if meta is None:
            meta = self._video_meta(video_path) if match else {}

        topic = cfg.get("topic", "").strip() if use_topic else ""
        if use_topic and not topic:
            topic = self._topic_from_meta(meta) or cue
        if use_topic and not topic:
            topic = self._ai_generate_topic_sync(cfg)

        user_heading = cfg.get("video_heading", "").strip() if use_heading else ""

        caption = self._get_caption()
        if not caption:
            caption = self._ai_generate_caption(cfg, topic, user_heading, cue, meta)
            if meta:
                local = self._caption_from_meta(meta, cue, user_heading)
                if local and not self._matches_video(caption, meta, need=2):
                    caption = local

        if use_heading:
            heading = user_heading or self._heading_from_caption(caption, meta, cue, cfg)
            heading = clip_text(heading, 90)
            caption = self._ensure_caption_matches_heading(caption, heading)
        else:
            heading = ""
        return caption, heading, topic

    def _prepare_upload_video(self, platform, cfg, src):
        max_bytes = PLATFORM_LIMITS.get(platform, {}).get("bytes", 100 * 1024 * 1024)
        overlay = self._overlay_text(src)
        rendered = self._recreate_video_to_reel(cfg, src, overlay, force=False)
        if rendered and os.path.isfile(rendered):
            if os.path.getsize(rendered) <= max_bytes:
                return rendered
            self._log(f"📉 Rendered reel exceeds {platform} byte limit — capping…")
            capped = self._normalise_for_upload(rendered, cfg, max_bytes=max_bytes)
            if capped:
                return capped
        return self._normalise_for_upload(src, cfg, max_bytes=max_bytes)

    def _do_post_attempt(self, platform, cfg):
        if self._media_busy.is_set():
            return None

        text_only = bool(cfg.get("text_only"))
        want_image = bool(cfg.get("send_image")) and not text_only
        image_path = ""
        src = self.video_path.get()

        if want_image:
            # Ensure the library has something, then pick it.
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
            title = ""

            if text_only:
                self._set_activity("✍️ Writing the post…")
                caption_base, heading, topic = self._prepare_text_content(eff)
            elif want_image:
                image_upload = self._prepare_image_for_upload(image_path, platform)
                if not image_upload:
                    self._log("❌ Could not convert the image to a postable format.")
                    return False
                caption_base, heading, topic, image_alt = self._prepare_image_content(
                    eff, image_path)
                title = heading or image_title_from_keywords(
                    image_keywords(image_path)) or "Fresh Drop"
                if eff.get("use_heading", True):
                    caption_base = self._ensure_caption_matches_heading(
                        caption_base, title)
                else:
                    heading = ""
                    if title and title.lower() not in (caption_base or "").lower():
                        caption_base = f"{title}. {caption_base}".strip()
                if not caption_base:
                    caption_base = image_alt or title or "Fresh drop."
            else:
                rendered = self._prepare_upload_video(platform, eff, src)
                if not rendered:
                    self._log("❌ Unable to prepare video for upload "
                              "(any format). Check that FFmpeg is installed.")
                    return False
                caption_base, heading, topic = self._prepare_post_content(
                    eff, rendered, meta)

            caption_final = self._finalize_caption(caption_base, eff, platform,
                                                   heading, topic, meta)

            self._set_activity(f"🚀 Posting to {platform}…")
            resp = self._post_to_platform(
                platform, caption_final, rendered, eff,
                image_path=image_upload, image_alt=image_alt)
            if self.verify_posts.get():
                self._verify_post(platform, resp)

            self._record_success(platform)
            if want_image:
                self._mark_image_used(image_path)
                self._log(f"🖼️ Posted image with title: {clip_text(title, 60)}")
            elif text_only:
                self._log("✍️ Text-only post sent.")
            else:
                self._mark_path_used(src, extract_youtube_id(eff["video_source_url"]))
            self._log(self._t("msg_posted", plat=platform))
            self._set_activity(f"✅ Posted to {platform}")
            self._post_ding()
            return True
        except Exception as exc:
            self._log(self._t("msg_failed", plat=platform, err=exc))
            self._set_activity(f"❌ {platform} failed: {exc}")
            self.session_stats["failed"] += 1
            self._update_stats_ui()
            return False

    def _post_one(self, platform, cfg, skip_gate=False, _retry=0):
        if not skip_gate and not self._daily_gate(platform):
            return None

        ok, reason = self._preflight_platform(platform, cfg)
        if not ok:
            self._log(f"❌ {platform} preflight failed: {reason}")
            self._set_activity(f"❌ {platform} preflight: {reason}")
            self.session_stats["failed"] += 1
            self._update_stats_ui()
            return False

        if not self._acquire_platform(platform):
            return None

        try:
            result = self._do_post_attempt(platform, cfg)
            if (result is False
                    and _retry < 1
                    and not self._media_busy.is_set()
                    and self.retry_fail.get()):
                self._log(f"🔁 Retrying {platform} once (retry {_retry + 1})…")
                time.sleep(2)
                result = self._do_post_attempt(platform, cfg)
            return result
        finally:
            self._release_platform(platform)

    def _get_target_platforms(self):
        if self.multipost_accounts.get() and self.accounts:
            platforms = []
            for name, adata in self.accounts.items():
                plat = adata.get("active_platform", "Bluesky")
                if plat not in platforms:
                    platforms.append(plat)
            return platforms
        return [self.active_platform.get()]

    def _needs_media(self):
        return not self.text_only.get() and not self.send_image.get()

    def _post_now(self):
        if self._cycle_busy.is_set():
            self._log(self._t("msg_busy"))
            return
        self._snapshot_cfg()
        cfg = self._get_cfg()

        def worker():
            self._cycle_busy.set()
            try:
                if self.send_image.get() and not self._unused_images():
                    self._ensure_images_available(cfg)
                if self._needs_media():
                    src = self.video_path.get()
                    if not src or not os.path.isfile(src) or self._is_video_used(src):
                        src = self._fetch_next_fresh_video_sync(cfg)
                    if not src:
                        self._log("❌ No source video.")
                        return
                if self.multipost_accounts.get() and self.accounts:
                    for name, adata in self.accounts.items():
                        if self.stop_event.is_set():
                            break
                        plat = adata.get("active_platform", "Bluesky")
                        self._log(f"👥 {name} → {plat}")
                        r = self._post_one(plat, adata)
                        if r is False:
                            self._refresh_queries_on_failure()
                else:
                    r = self._post_one(self.active_platform.get(), cfg)
                    if r is False:
                        self._refresh_queries_on_failure()
            finally:
                self._cycle_busy.clear()
        threading.Thread(target=worker, daemon=True).start()

    def _post_all_accounts(self):
        if self._cycle_busy.is_set():
            self._log(self._t("msg_busy"))
            return
        if not self.accounts:
            self._log("No saved accounts to post to.")
            return
        self._snapshot_cfg()
        cfg = self._get_cfg()

        def worker():
            self._cycle_busy.set()
            try:
                if self.send_image.get() and not self._unused_images():
                    self._ensure_images_available(cfg)
                if self._needs_media():
                    src = self.video_path.get()
                    if not src or not os.path.isfile(src) or self._is_video_used(src):
                        src = self._fetch_next_fresh_video_sync(cfg)
                    if not src:
                        self._log("❌ No source video.")
                        return
                for name, adata in self.accounts.items():
                    if self.stop_event.is_set():
                        break
                    plat = adata.get("active_platform", "Bluesky")
                    self._log(f"👥 Posting saved account: {name} → {plat}")
                    r = self._post_one(plat, adata)
                    if r is False:
                        self._refresh_queries_on_failure()
            finally:
                self._cycle_busy.clear()
        threading.Thread(target=worker, daemon=True).start()

    # =======================================================================
    # SCHEDULER
    # =======================================================================
    def _start_scheduler(self):
        if self.scheduler_running:
            return
        self.scheduler_running = True
        self.stop_event.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.scheduler_thread = threading.Thread(
            target=self._scheduler_loop, daemon=True)
        self.scheduler_thread.start()
        self._log("▶ Auto-poster started.")
        self._set_activity("▶ Auto-poster running")

    def _stop_scheduler(self):
        if not self.scheduler_running:
            return
        self.scheduler_running = False
        self.stop_event.set()
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self._log("⏹ Auto-poster stopped.")
        self._set_activity("⏹ Auto-poster stopped")

    def _scheduler_loop(self):
        while self.scheduler_running and not self.stop_event.is_set():
            try:
                self._snapshot_cfg()
                cfg = self._get_cfg()
                targets = self._get_target_platforms()

                can_any = False
                earliest_reset = 0.0
                blocked_names = []
                for p in targets:
                    allowed, until, count, limit = self.daily_state.can_post(p)
                    if allowed:
                        can_any = True
                    else:
                        blocked_names.append(f"{p} ({count}/{limit})")
                        if earliest_reset == 0.0 or until < earliest_reset:
                            earliest_reset = until

                if not can_any:
                    wait = max(5.0, earliest_reset + 5.0)
                    self._log(f"⏸ All platforms at daily limit: "
                              f"{', '.join(blocked_names)} — "
                              f"sleeping {fmt_countdown(wait)} until midnight reset.")
                    self._set_activity(f"⏸ Daily limit — auto-resume in {fmt_countdown(wait)}")
                    self._sleep_with_progress(wait, prefix="⏸ Resumes in ")
                    continue

                self._run_autopost_cycle(cfg)

                n = max(1, int(cfg.get("posts_per_hour", 4)))
                interval = 3600.0 / n
                self._sleep_with_progress(interval, prefix="⏳ Next post in ")
            except Exception as exc:
                self._log(f"❌ Scheduler error: {exc}")
                traceback.print_exc()
                time.sleep(5)

        self.scheduler_running = False
        try:
            self.after(0, lambda: self.start_btn.configure(state="normal"))
            self.after(0, lambda: self.stop_btn.configure(state="disabled"))
        except Exception:
            pass

    def _sleep_with_progress(self, total, prefix=""):
        end = time.time() + max(0.0, total)
        while time.time() < end and not self.stop_event.is_set():
            remaining = end - time.time()
            pct = 100.0 * (1.0 - remaining / total) if total > 0 else 100.0
            self._set_sched_progress(pct, f"{prefix}{fmt_countdown(remaining)}")
            time.sleep(1)
        self._set_sched_progress(100, "Ready")

    def _run_autopost_cycle(self, cfg):
        if self._cycle_busy.is_set():
            return
        self._cycle_busy.set()
        try:
            if cfg.get("send_image") and not cfg.get("text_only") \
                    and not self._unused_images():
                self._ensure_images_available(cfg)

            if not cfg.get("text_only") and not cfg.get("send_image"):
                src = self.video_path.get()
                if not src or not os.path.isfile(src) or self._is_video_used(src):
                    src = self._fetch_next_fresh_video_sync(cfg)
                    if not src:
                        self._log("❌ No source video.")
                        return

            if self.multipost_accounts.get() and self.accounts:
                for name, adata in self.accounts.items():
                    if self.stop_event.is_set():
                        break
                    plat = adata.get("active_platform", "Bluesky")
                    if not self.daily_state.can_post(plat)[0]:
                        continue
                    r = self._post_one(plat, adata)
                    if r is False:
                        self._refresh_queries_on_failure()
            else:
                plat = self.active_platform.get()
                if self.daily_state.can_post(plat)[0]:
                    r = self._post_one(plat, cfg)
                    if r is False:
                        self._refresh_queries_on_failure()
        finally:
            self._cycle_busy.clear()

    # =======================================================================
    # GROWTH ENGINE (like-back + AI thank-you with the donation link)
    # =======================================================================
    def _growth_log(self, msg):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}\n"

        def apply():
            try:
                self.growth_log.configure(state="normal")
                self.growth_log.insert("end", line)
                self.growth_log.see("end")
                self.growth_log.configure(state="disabled")
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass
        self._log(msg)

    def _growth_scan_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        threading.Thread(target=self._growth_pass, args=(cfg, False),
                         daemon=True).start()

    def _growth_dry_click(self):
        self._snapshot_cfg()
        cfg = self._get_cfg()
        threading.Thread(target=self._growth_pass, args=(cfg, True),
                         daemon=True).start()

    def _start_growth(self):
        if self.growth_running:
            return
        if not self.donation_url.get().strip():
            self._log("💸 No donation URL set — thank-yous will go out without a link.")
        self.growth_running = True
        self.growth_stop.clear()
        self.growth_start_btn.configure(state="disabled")
        self.growth_stop_btn.configure(state="normal")
        self.growth_thread = threading.Thread(target=self._growth_loop, daemon=True)
        self.growth_thread.start()
        self._growth_log("▶ Growth engine started.")
        self._update_growth_stats()

    def _stop_growth(self):
        if not self.growth_running:
            return
        self.growth_running = False
        self.growth_stop.set()
        self.growth_start_btn.configure(state="normal")
        self.growth_stop_btn.configure(state="disabled")
        self._growth_log("⏹ Growth engine stopped.")
        self._update_growth_stats()

    def _growth_loop(self):
        while self.growth_running and not self.growth_stop.is_set():
            try:
                self._snapshot_cfg()
                cfg = self._get_cfg()
                self._growth_pass(cfg, False)
            except Exception as exc:
                self._growth_log(f"❌ Growth pass error: {exc}")
                traceback.print_exc()
            interval = max(3, int(self.growth_interval.get())) * 60
            end = time.time() + interval
            while time.time() < end and not self.growth_stop.is_set():
                time.sleep(2)
        self.growth_running = False
        try:
            self.after(0, lambda: self.growth_start_btn.configure(state="normal"))
            self.after(0, lambda: self.growth_stop_btn.configure(state="disabled"))
        except Exception:
            pass
        self._update_growth_stats()

    def _growth_pass(self, cfg, dry=False):
        """One sweep across every configured growth platform."""
        if self._growth_busy.is_set():
            self._growth_log("⏳ Growth pass already running.")
            return
        self._growth_busy.set()
        self._growth_actions = 0
        tag = "🧪 dry" if dry else "▶ live"
        try:
            self._growth_log(f"🔍 Scanning likers ({tag})…")
            for plat in GROWTH_PLATFORMS:
                if self.growth_stop.is_set():
                    break
                if plat == "Bluesky":
                    creds_ok = bool(cfg.get("bluesky_handle") and
                                    cfg.get("bluesky_app_password"))
                    if not creds_ok:
                        continue
                    try:
                        self._growth_bluesky(cfg, dry)
                    except Exception as exc:
                        self._growth_log(f"❌ Bluesky growth error: {exc}")
                elif plat == "Mastodon":
                    if not (cfg.get("mastodon_instance") and cfg.get("mastodon_token")):
                        continue
                    try:
                        self._growth_mastodon(cfg, dry)
                    except Exception as exc:
                        self._growth_log(f"❌ Mastodon growth error: {exc}")
            if not any((cfg.get("bluesky_handle"), cfg.get("mastodon_instance"))):
                self._growth_log("ℹ️ No Bluesky or Mastodon credentials set.")
            else:
                self._growth_log(f"✅ Pass finished — {self._growth_actions} action(s).")
        finally:
            self._growth_busy.clear()
            self._update_growth_stats()

    def _growth_budget_ok(self, cfg, dry):
        if dry:
            return True
        return self.growth_state.dm_budget_left(
            int(cfg.get("growth_dm_cap", 25))) > 0

    def _growth_bluesky(self, cfg, dry):
        sess = self._bsky_login(cfg)
        own_did = sess["did"]
        hdr = {"Authorization": f"Bearer {sess['accessJwt']}"}
        chat_hdr = dict(hdr)
        chat_hdr["atproto-proxy"] = BSKY_CHAT_PROXY
        base = "https://bsky.social"

        feed = requests.get(f"{base}/xrpc/app.bsky.feed.getAuthorFeed",
                            headers=hdr,
                            params={"actor": own_did, "limit": 15},
                            timeout=30)
        if feed.status_code != 200:
            raise RuntimeError(f"getAuthorFeed {feed.status_code}")
        items = feed.json().get("feed") or []
        if not items:
            self._growth_log("   ℹ️ Bluesky: no posts to read likes from.")
            return

        for item in items:
            if self.growth_stop.is_set():
                return
            post = item.get("post") or {}
            uri = post.get("uri")
            if not uri:
                continue
            try:
                likes = requests.get(f"{base}/xrpc/app.bsky.feed.getLikes",
                                     headers=hdr,
                                     params={"uri": uri, "limit": 50},
                                     timeout=30)
                if likes.status_code != 200:
                    continue
                for like in (likes.json().get("likes") or []):
                    if self.growth_stop.is_set():
                        return
                    actor = like.get("actor") or {}
                    did = actor.get("did")
                    who = actor.get("handle") or did or "someone"
                    if not did or did == own_did:
                        continue

                    like_key = f"{did}|{uri}"
                    if (self.auto_likeback.get()
                            and not self.growth_state.already_liked(like_key)):
                        self._growth_like_back_bluesky(
                            sess, did, who, like_key, dry, base, hdr)

                    dm_key = f"dm|{did}|{uri}"
                    if (self.ai_thanks.get()
                            and not self.growth_state.already_dmed(dm_key)
                            and self._growth_budget_ok(cfg, dry)):
                        self._growth_dm_bluesky(
                            cfg, sess, did, who, dm_key, dry, base, chat_hdr)
            except Exception as exc:
                self._growth_log(f"   ⚠️ {uri}: {exc}")

    def _growth_like_back_bluesky(self, sess, did, who, like_key, dry,
                                  base, hdr):
        try:
            feed = requests.get(f"{base}/xrpc/app.bsky.feed.getAuthorFeed",
                                headers=hdr,
                                params={"actor": did, "limit": 5},
                                timeout=30)
            if feed.status_code != 200:
                return
            target = None
            for it in feed.json().get("feed") or []:
                p = it.get("post") or {}
                if p.get("uri") and p.get("cid"):
                    target = p
                    break
            if not target:
                return
            if dry:
                self._growth_log(f"   🧪 would like a post by @{who}")
                self._growth_actions += 1
                return
            r = requests.post(
                f"{base}/xrpc/com.atproto.repo.createRecord",
                headers=hdr,
                json={"repo": sess["did"],
                      "collection": "app.bsky.feed.like",
                      "record": {"$type": "app.bsky.feed.like",
                                 "subject": {"uri": target["uri"],
                                             "cid": target["cid"]},
                                 "createdAt": datetime.now(timezone.utc)
                                 .isoformat().replace("+00:00", "Z")}},
                timeout=30)
            if r.status_code == 200:
                self.growth_state.mark_liked(like_key)
                self._growth_actions += 1
                self._growth_log(f"   ❤️ Liked a post by @{who}")
            else:
                self._growth_log(f"   ⚠️ Like failed for @{who}: {r.status_code}")
            time.sleep(0.6)
        except Exception as exc:
            self._growth_log(f"   ⚠️ Like-back error for @{who}: {exc}")

    def _bsky_convo_id(self, sess, did, chat_hdr):
        """
        Resolve an existing conversation with a DID.
        getConvoForMembers can answer 400 when no convo exists yet, so fall
        back to scanning the convo list before giving up.
        """
        base = "https://bsky.social"
        try:
            r = requests.get(f"{base}/xrpc/chat.bsky.convo.getConvoForMembers",
                             headers=chat_hdr,
                             params={"members": did}, timeout=30)
            if r.status_code == 200:
                cid = (r.json().get("convo") or {}).get("id")
                if cid:
                    return cid
        except Exception:
            pass
        try:
            r = requests.get(f"{base}/xrpc/chat.bsky.convo.listConvos",
                             headers=chat_hdr,
                             params={"limit": 100}, timeout=30)
            if r.status_code == 200:
                for convo in (r.json().get("convos") or []):
                    for member in (convo.get("members") or []):
                        if member.get("did") == did:
                            return convo.get("id")
        except Exception:
            pass
        return ""

    def _growth_dm_bluesky(self, cfg, sess, did, who, dm_key, dry,
                           base, chat_hdr):
        try:
            msg = self._ai_generate_thankyou(cfg, f"@{who}")
            if dry:
                self._growth_log(f"   🧪 would message @{who}: {clip_text(msg, 70)}")
                self._growth_actions += 1
                return
            convo_id = self._bsky_convo_id(sess, did, chat_hdr)
            if not convo_id:
                self._growth_log(f"   ⚠️ No conversation with @{who} — skipped.")
                return
            r = requests.post(f"{base}/xrpc/chat.bsky.convo.sendMessage",
                              headers=chat_hdr,
                              json={"convoId": convo_id,
                                    "message": {"text": msg[:1000]}},
                              timeout=30)
            if r.status_code == 200:
                self.growth_state.mark_dmed(dm_key)
                self._growth_actions += 1
                self._growth_log(f"   ✉️ Thanked @{who}")
            else:
                self._growth_log(f"   ⚠️ DM failed for @{who}: {r.status_code}")
            time.sleep(0.8)
        except Exception as exc:
            self._growth_log(f"   ⚠️ DM error for @{who}: {exc}")

    def _growth_mastodon(self, cfg, dry):
        inst = cfg.get("mastodon_instance", "").strip().rstrip("/")
        tok = cfg.get("mastodon_token", "").strip()
        hdr = {"Authorization": f"Bearer {tok}"}
        r = requests.get(f"{inst}/api/v1/notifications", headers=hdr,
                         params={"types[]": "favourite", "limit": 40},
                         timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"notifications {r.status_code}")
        notes = r.json() or []
        if not notes:
            self._growth_log("   ℹ️ Mastodon: no new favourites.")
            return

        for note in notes:
            if self.growth_stop.is_set():
                return
            acct_obj = note.get("account") or {}
            acct = acct_obj.get("acct") or "someone"
            status_id = (note.get("status") or {}).get("id") or note.get("id")
            if not status_id:
                continue

            like_key = f"{acct}|{status_id}"
            if self.auto_likeback.get() and not self.growth_state.already_liked(like_key):
                self._growth_like_back_mastodon(inst, hdr, acct, like_key, dry)

            dm_key = f"dm|{acct}|{status_id}"
            if (self.ai_thanks.get()
                    and not self.growth_state.already_dmed(dm_key)
                    and self._growth_budget_ok(cfg, dry)):
                self._growth_dm_mastodon(cfg, inst, hdr, acct, dm_key, dry)

    def _growth_like_back_mastodon(self, inst, hdr, acct, like_key, dry):
        try:
            lookup = requests.get(f"{inst}/api/v1/accounts/lookup", headers=hdr,
                                  params={"acct": acct}, timeout=20)
            if lookup.status_code != 200:
                return
            aid = lookup.json().get("id")
            if not aid:
                return
            sts = requests.get(f"{inst}/api/v1/accounts/{aid}/statuses",
                               headers=hdr, params={"limit": 1}, timeout=20)
            if sts.status_code != 200:
                return
            arr = sts.json() or []
            if not arr:
                return
            sid = arr[0].get("id")
            if dry:
                self._growth_log(f"   🧪 would favourite @{acct}'s newest post")
                self._growth_actions += 1
                return
            r = requests.post(f"{inst}/api/v1/statuses/{sid}/favourite",
                              headers=hdr, timeout=20)
            if r.status_code in (200, 202):
                self.growth_state.mark_liked(like_key)
                self._growth_actions += 1
                self._growth_log(f"   ❤️ Favourited @{acct}'s newest post")
            time.sleep(0.5)
        except Exception as exc:
            self._growth_log(f"   ⚠️ Favourite error for @{acct}: {exc}")

    def _growth_dm_mastodon(self, cfg, inst, hdr, acct, dm_key, dry):
        try:
            msg = self._ai_generate_thankyou(cfg, f"@{acct}")
            if dry:
                self._growth_log(f"   🧪 would message @{acct}: {clip_text(msg, 70)}")
                self._growth_actions += 1
                return
            r = requests.post(f"{inst}/api/v1/statuses", headers=hdr,
                              data={"status": f"@{acct} {msg}"[:5000],
                                    "visibility": "direct"}, timeout=30)
            if r.status_code in (200, 202):
                self.growth_state.mark_dmed(dm_key)
                self._growth_actions += 1
                self._growth_log(f"   ✉️ Thanked @{acct}")
            time.sleep(0.5)
        except Exception as exc:
            self._growth_log(f"   ⚠️ DM error for @{acct}: {exc}")

    # =======================================================================
    # ACCOUNTS
    # =======================================================================
    def _refresh_accounts(self):
        def apply():
            try:
                self.acct_list.delete(0, "end")
                for name in sorted(self.accounts.keys()):
                    self.acct_list.insert("end", name)
            except Exception:
                pass
        try:
            self.after(0, apply)
        except Exception:
            pass

    def _save_current_account(self):
        name = self.account_name.get().strip()
        if not name:
            messagebox.showwarning("Save account", "Enter an account name.")
            return
        self._snapshot_cfg()
        self.accounts[name] = self._get_cfg()
        save_json(ACCOUNTS_FILE, self.accounts)
        self._refresh_accounts()
        self._log(f"💾 Saved account: {name}")

    def _load_selected_account(self):
        sel = self.acct_list.curselection()
        if not sel:
            self._log("⚠️ Select an account first.")
            return
        name = self.acct_list.get(sel[0])
        data = self.accounts.get(name)
        if not data:
            return
        self._apply_cfg_to_ui(data)
        self.account_name.set(name)
        self._log(f"📥 Loaded account: {name}")

    def _delete_selected_account(self):
        sel = self.acct_list.curselection()
        if not sel:
            self._log("⚠️ Select an account first.")
            return
        name = self.acct_list.get(sel[0])
        if not messagebox.askyesno("Delete", f"Delete account '{name}'?"):
            return
        self.accounts.pop(name, None)
        save_json(ACCOUNTS_FILE, self.accounts)
        self._refresh_accounts()
        self._log(f"🗑️ Deleted account: {name}")

    # =======================================================================
    # TEST / LOG / CLOSE
    # =======================================================================
    def _test_active_platform(self):
        plat = self.active_platform.get()
        self._log(f"🧪 Testing credentials for {plat}…")

        def worker():
            try:
                creds = {k: v.get().strip() for k, v in self.cred_vars[plat].items()}
                if any(not v for v in creds.values()):
                    missing = [k for k, v in creds.items() if not v]
                    self._log(f"❌ {plat} missing: {', '.join(missing)}")
                    return

                if plat == "Bluesky":
                    handle = creds["bluesky_handle"].lstrip("@")
                    r = requests.post(
                        "https://bsky.social/xrpc/com.atproto.server.createSession",
                        json={"identifier": handle,
                              "password": creds["bluesky_app_password"]},
                        timeout=15)
                    r.raise_for_status()
                    sess = r.json()
                    self._log("✅ Bluesky login OK")
                    pds_host = self._bsky_resolve_pds_host(sess)
                    try:
                        tok = self._bsky_video_quota_token(sess, pds_host)
                        self._log("   🔑 Video quota token OK "
                                  "(aud=did:web:video.bsky.app, lxm=getUploadLimits)")
                        lim = requests.get(
                            "https://video.bsky.app/xrpc/app.bsky.video.getUploadLimits",
                            headers={"Authorization": f"Bearer {tok}"}, timeout=15)
                        if lim.status_code == 200:
                            data = lim.json()
                            self._log(
                                f"✅ Bluesky video quota OK — "
                                f"{data.get('remainingDailyVideos', '?')} videos left, "
                                f"{data.get('remainingDailyBytes', '?')} bytes left")
                        else:
                            self._log(
                                f"⚠️ Quota check returned {lim.status_code} "
                                f"(non-blocking — upload will still work)")
                    except Exception as exc:
                        self._log(f"⚠️ Quota check failed: {exc} (non-blocking)")
                elif plat == "Mastodon":
                    inst = creds["mastodon_instance"].rstrip("/")
                    r = requests.get(f"{inst}/api/v1/account/verify_credentials",
                                     headers={"Authorization":
                                              f"Bearer {creds['mastodon_token']}"},
                                     timeout=15)
                    r.raise_for_status()
                    self._log(f"✅ {plat} credentials valid.")
                elif plat == "Telegram":
                    r = requests.get(
                        f"https://api.telegram.org/bot{creds['telegram_bot_token']}/getMe",
                        timeout=15)
                    r.raise_for_status()
                    self._log(f"✅ {plat} credentials valid.")
                elif plat == "Facebook Page":
                    r = requests.get(
                        f"https://graph.facebook.com/{FB_API_VERSION}/{creds['fb_page_id']}",
                        params={"access_token": creds["fb_page_token"]}, timeout=15)
                    r.raise_for_status()
                    self._log(f"✅ {plat} credentials valid.")
                else:
                    self._log(f"ℹ️ Basic check only for {plat}.")
            except Exception as exc:
                self._log(f"❌ {plat} test failed: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def _test_real_post_click(self):
        plat = self.active_platform.get()
        self._log(f"🧪 Sending REAL test post to {plat}…")

        def worker():
            try:
                creds = {k: v.get().strip() for k, v in self.cred_vars[plat].items()}
                if any(not v for v in creds.values()):
                    missing = [k for k, v in creds.items() if not v]
                    self._log(f"❌ {plat} missing: {', '.join(missing)}")
                    return
                cfg = dict(self.cfg)
                cfg.update(creds)
                cfg["active_platform"] = plat
                text = ("SocialSlap test post — connection OK ✅ "
                        f"({datetime.now().strftime('%H:%M:%S')})")
                resp = self._post_to_platform(plat, text, None, cfg)
                self._log(f"✅ REAL test post to {plat} succeeded.")
                self._set_activity(f"✅ Test post OK ({plat})")
                self._post_ding()
            except Exception as exc:
                self._log(f"❌ REAL test post to {plat} failed: {exc}")
                self._set_activity(f"❌ Test post failed: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def _clear_log(self):
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        except Exception:
            pass

    def _copy_log(self):
        try:
            content = self.log_text.get("1.0", "end")
            self.clipboard_clear()
            self.clipboard_append(content)
            self._log("📋 Log copied to clipboard.")
        except Exception:
            pass

    def _on_close(self):
        self._closing = True
        try:
            self.stop_event.set()
            self.growth_stop.set()
        except Exception:
            pass
        try:
            if self._snapshot_job:
                self.after_cancel(self._snapshot_job)
        except Exception:
            pass
        try:
            if self._daily_timer_job:
                self.after_cancel(self._daily_timer_job)
        except Exception:
            pass
        try:
            self._snapshot_cfg()
        except Exception:
            pass
        try:
            self.bg_canvas.stop()
        except Exception:
            pass
        self.destroy()


# ---------------------------------------------------------------------------
def main():
    app = SocialSlapApp()
    app.mainloop()


if __name__ == "__main__":
    main()
