"""Pluggable download engines (Session 7).

Engine protocol + FormatInfo + YtDlpEngine. Pure refactor of the yt-dlp
logic that lived in downloader.run_ytdlp and api.probe_formats — behavior
must be identical. StreamlinkEngine arrives in Session 8.
"""
import glob
import hashlib
import os
import json
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
import time
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from typing import Callable, Optional, Protocol

from logging_setup import log


# ---------------------------------------------------------------------------
# Twitter/X direct-media resolver.
#
# yt-dlp's Twitter extractor goes through X's GraphQL API, which X blocks or
# rate-limits for automated clients (symptom: JSONDecodeError / "Unable to
# download JSON metadata"). The public Syndication endpoint used by embedded
# tweets still serves the media list without a login, so for twitter.com /
# x.com URLs we resolve the highest-bitrate progressive .mp4 ourselves and
# hand THAT to yt-dlp (it downloads plain files fine). Tiers, in order:
#   1. cdn.syndication.twimg.com  (first-party, no login)
#   2. api.fxtwitter.com          (third-party mirror; sees only the public
#                                  tweet id; disable with STATE
#                                  "twitter_third_party_fallback": false)
#   3. the normal yt-dlp extractor on the original URL (always the last
#      resort; see YtDlpEngine.download).
# stdlib urllib only: the frozen Host excludes `requests`.
# ---------------------------------------------------------------------------
_TW_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _twitter_status_id(url):
    """Tweet id from /user/status/ID, /i/status/ID, /i/web/status/ID and
    /i/videos/ID style URLs, else None."""
    try:
        path = urlparse(url or "").path
    except Exception:
        return None
    m = re.search(r"/(?:status(?:es)?|videos)/(\d{5,25})", path)
    return m.group(1) if m else None


def _http_get_json(url, proxy=None, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": _TW_UA,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    with opener.open(req, timeout=timeout) as r:
        raw = r.read(4_000_000)
    return json.loads(raw.decode("utf-8", "replace"))


def _pick_mp4_variant(variants, prefer_kbps=None):
    """Best progressive mp4 from a variants list (syndication: content_type/
    url/bitrate; legacy: type/src). Highest bitrate wins, then resolution.
    prefer_kbps (from a yt-dlp 'http-<kbps>' format id) selects that exact
    variant when present. HLS playlists are never returned."""
    cands = []
    for v in variants or []:
        if not isinstance(v, dict):
            continue
        u = v.get("url") or v.get("src")
        if not isinstance(u, str) or not u.startswith("http"):
            continue
        path = urlparse(u).path.lower()
        ctype = str(v.get("content_type") or v.get("type") or "").lower()
        if "m3u8" in path or "mpegurl" in ctype:
            continue
        if not (ctype == "video/mp4" or path.endswith(".mp4")):
            continue
        br = v.get("bitrate")
        br = int(br) if isinstance(br, (int, float)) else 0
        m = re.search(r"/(\d{2,5})x(\d{2,5})/", path)
        area = int(m.group(1)) * int(m.group(2)) if m else 0
        cands.append((br, area, u))
    if not cands:
        return None
    if prefer_kbps:
        near = min(cands, key=lambda c: (abs(c[0] // 1000 - prefer_kbps), -c[0]))
        if abs(near[0] // 1000 - prefer_kbps) <= 1:
            return near[2]
    return max(cands, key=lambda c: (c[0], c[1]))[2]


def _tw_title(screen_name, text, tid):
    text = re.sub(r"https?://t\.co/\S+", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r'[\x00-\x1f\\/:*?"<>|]', " ", text)[:80].strip(" .")
    who = re.sub(r"[^\w.\-]", "", screen_name or "") or "x"
    return f"{who} - {text} [{tid}]" if text else f"{who} [{tid}]"


def _twitter_syndication_info(url, proxy=None, prefer_kbps=None):
    """{'url', 'title', 'id', 'source'} from the Syndication API, or None."""
    tid = _twitter_status_id(url)
    if not tid:
        return None
    tokens = ["4"]
    try:
        # Same token the embed widget computes; "4" is the long-standing
        # fallback that works while X doesn't validate it.
        from yt_dlp.utils import js_number_to_string
        t = js_number_to_string((int(tid) / 1e15) * math.pi, 36)
        t = str(t).replace("0", "").replace(".", "")
        if t and t not in tokens:
            tokens.insert(0, t)
    except Exception as e:
        log(f"twitter token fallback failed: {e}")
    for token in tokens:
        api = (f"https://cdn.syndication.twimg.com/tweet-result"
               f"?id={tid}&lang=en&token={token}")
        try:
            data = _http_get_json(api, proxy)
        except Exception as e:
            log(f"twitter syndication token={token} failed: {str(e)[:160]}")
            continue
        if not isinstance(data, dict):
            continue
        direct = None
        for m in data.get("mediaDetails") or []:
            if isinstance(m, dict) and m.get("type") in ("video", "animated_gif"):
                direct = _pick_mp4_variant(
                    (m.get("video_info") or {}).get("variants"), prefer_kbps)
                if direct:
                    break
        if not direct and isinstance(data.get("video"), dict):
            direct = _pick_mp4_variant(data["video"].get("variants"), prefer_kbps)
        if direct:
            return {"url": direct, "id": tid, "source": "syndication",
                    "title": _tw_title((data.get("user") or {}).get("screen_name"),
                                       data.get("text"), tid)}
    return None


def _twitter_syndication_url(url, proxy=None, prefer_kbps=None):
    """Highest-bitrate .mp4 URL for a tweet via the public Syndication API,
    or None (no video, protected/sensitive tweet, blocked, network error)."""
    info = _twitter_syndication_info(url, proxy, prefer_kbps)
    return info["url"] if info else None


def _twitter_fxtwitter_info(url, proxy=None, prefer_kbps=None):
    tid = _twitter_status_id(url)
    if not tid:
        return None
    try:
        data = _http_get_json(f"https://api.fxtwitter.com/status/{tid}", proxy)
    except Exception as e:
        log(f"twitter fxtwitter failed: {str(e)[:160]}")
        return None
    tw = (data or {}).get("tweet") or {}
    media = tw.get("media") or {}
    items = list(media.get("videos") or [])
    if not items:
        items = [m for m in (media.get("all") or [])
                 if isinstance(m, dict) and m.get("type") in ("video", "gif")]
    for m in items:
        if not isinstance(m, dict):
            continue
        direct = _pick_mp4_variant(m.get("variants"), prefer_kbps)
        if not direct and isinstance(m.get("url"), str) \
                and urlparse(m["url"]).path.lower().endswith(".mp4"):
            direct = m["url"]
        if direct:
            return {"url": direct, "id": tid, "source": "fxtwitter",
                    "title": _tw_title((tw.get("author") or {}).get("screen_name"),
                                       tw.get("text"), tid)}
    return None


def _twitter_direct_info(url, format_id=None, proxy=None):
    """Tier 1 then tier 2. Never raises."""
    prefer = None
    m = re.fullmatch(r"http-(\d+)", str(format_id or ""))
    if m:
        prefer = int(m.group(1))
    try:
        info = _twitter_syndication_info(url, proxy, prefer)
        if info:
            return info
    except Exception as e:
        log(f"twitter syndication error: {e}")
    try:
        if STATE.get("twitter_third_party_fallback", True):
            return _twitter_fxtwitter_info(url, proxy, prefer)
    except Exception as e:
        log(f"twitter fxtwitter error: {e}")
    return None



# ---------------------------------------------------------------------------
# yt-dlp extension-guard workaround.
#
# yt-dlp refuses to download a resolved media URL whose filename ends in a
# script extension (".php", ".asp", ...), on the theory that such a URL is
# not really media. That check lives in
# yt_dlp.utils._utils._UnsafeExtensionError.sanitize_extension(), which
# consults the class-level ALLOWED_EXTENSIONS frozenset. Some sites serve
# real media from those endpoints (e.g. camstreams.tv returns video/mp4
# from a .php URL — the extension is the handler name, not the payload
# type). For those, yt-dlp errors out with "The extracted extension
# ('php') is unusual and will be skipped for safety reasons" and the
# download can't proceed.
#
# Extend ALLOWED_EXTENSIONS with the script extensions we want to allow.
# sanitize_extension reads cls.ALLOWED_EXTENSIONS at call time, so
# rebinding the class attribute takes effect immediately for all callers.
# Every other extension still goes through the original check unchanged.
#
# Installed at import time so it's active before any YoutubeDL instance is
# constructed (YoutubeDL is imported lazily inside download()/probe()).
# Wrapped in try/except so a future yt-dlp internal rename can't break the
# backend — worst case the whitelist isn't applied and behavior is
# unchanged.
try:
    from yt_dlp.utils._utils import _UnsafeExtensionError as _VG_UnsafeExt
    _VG_SCRIPT_EXTS = frozenset({"php", "asp", "aspx", "jsp", "cgi"})
    if not _VG_SCRIPT_EXTS.issubset(_VG_UnsafeExt.ALLOWED_EXTENSIONS):
        _VG_UnsafeExt.ALLOWED_EXTENSIONS = (
            _VG_UnsafeExt.ALLOWED_EXTENSIONS | _VG_SCRIPT_EXTS)
except Exception:
    # If this ever fails (yt-dlp refactor, missing module), leave the
    # original allowlist in place. Downloads from .php endpoints will fail
    # as before; everything else is unaffected.
    pass
# ---------------------------------------------------------------------------


# Initialized at module level: find_js_runtime() reads this global BEFORE
# first assignment — without the init the first call raises NameError.
_YTDLP_JS_RUNTIME_CACHE = None

# Cache for ffmpeg-location resolution: same reasoning (avoids re-stat-ing
# on every download). Sentinel "_unresolved" means "not yet resolved".
_FFMPEG_DIR_CACHE = "_unresolved"


class DownloadCancelled(Exception):
    """Raised inside yt-dlp progress hooks when the user pauses/stops."""


@dataclass
class FormatInfo:
    format_id: str
    ext: str
    resolution: str
    fps: int
    vcodec: str
    acodec: str
    filesize: int
    note: str

    def to_dict(self):
        return asdict(self)


# url -> {format_id: has_audio}, filled by YtDlpEngine.probe so a later
# download of the same URL knows whether the picked format needs bestaudio
# paired with it. Small and bounded; a miss just means "pair it, as before".
_FORMAT_AUDIO = {}
_FORMAT_AUDIO_MAX = 100


_IMPERSONATE_CACHE = ["_unresolved"]


def _impersonate_target():
    """ImpersonateTarget('chrome') when curl_cffi is installed, else None.
    yt-dlp's Python API wants an ImpersonateTarget object, not a string, and
    raises when the requested target has no handler, so this only returns a
    target that can actually be served. Install: pip install "yt-dlp[curl-cffi]"."""
    if _IMPERSONATE_CACHE[0] != "_unresolved":
        return _IMPERSONATE_CACHE[0]
    tgt = None
    try:
        import curl_cffi  # noqa: F401
        from yt_dlp.networking.impersonate import ImpersonateTarget
        tgt = ImpersonateTarget.from_str("chrome")
    except Exception as e:
        log(f"yt-dlp impersonate unavailable ({e}); continuing without it")
    _IMPERSONATE_CACHE[0] = tgt
    return tgt


def _remember_format_audio(url, formats):
    try:
        _FORMAT_AUDIO.pop(url, None)
        _FORMAT_AUDIO[url] = {
            fi.format_id: bool(fi.acodec) and fi.acodec != "none" for fi in formats}
        while len(_FORMAT_AUDIO) > _FORMAT_AUDIO_MAX:
            _FORMAT_AUDIO.pop(next(iter(_FORMAT_AUDIO)))
    except Exception as e:
        log(f"format audio cache update failed: {e}")


def _format_has_audio(url, format_id):
    """True only when a probe of this URL said the format has an audio track."""
    return bool(_FORMAT_AUDIO.get(url, {}).get(str(format_id)))


def _binary_search_dirs():
    """Folders searched for bundled helper binaries (ffmpeg, deno, node), in
    priority order. One list so find_ffmpeg_dir() and find_js_runtime() can
    never drift apart again (the JS search used to miss bin/).

      0. Split layout (restructure): runtime/ via VG_RUNTIME, exe-parent,
         or app-sibling fallback. The launcher exports VG_RUNTIME pointing
         at the runtime folder before app code imports; the exe-parent and
         app-sibling entries are fallbacks for frozen/source runs where that export is
         missing.
      1. _MEIPASS (PyInstaller --onedir's _internal/ folder) and next to
         sys.executable (frozen), or
      2. <repo>/bin/, backend/ and backend/bin/ (source runs)
    """
    dirs = []
    vg_runtime = os.environ.get("VG_RUNTIME")
    if vg_runtime:
        dirs.append(Path(vg_runtime))
    dirs.append(Path(sys.executable).parent / "runtime")
    dirs.append(Path(__file__).resolve().parent.parent / "runtime")
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
        dirs.append(Path(sys.executable).parent)
    else:
        # engines.py lives in backend/; repo root is one up.
        here = Path(__file__).resolve().parent
        dirs.append(here.parent / "bin")
        dirs.append(here)
        dirs.append(here / "bin")
    return dirs


def find_ffmpeg_dir():
    """Return the directory containing ffmpeg(.exe), or None if not found.

    yt-dlp needs an external ffmpeg to merge the separate best-video and
    best-audio streams that YouTube serves over DASH. Without it, `bv*+ba/b`
    silently produces video-only files (no audio). Frozen builds bundle
    ffmpeg next to the exe; source runs need it dropped into backend/bin/
    or on PATH. Resolved once and cached.

    Search order:
      0. Split layout (restructure): runtime/ via VG_RUNTIME, exe-parent,
         or app-sibling fallback
      1. _MEIPASS  (PyInstaller --onedir's _internal/ folder, frozen)
      2. Next to sys.executable (frozen)
      3. <repo>/bin/  (source runs — drop ffmpeg.exe there)
      4. backend/  (source runs, sibling of this file)
      5. backend/bin/  (source runs)
      6. System PATH via shutil.which
    """
    global _FFMPEG_DIR_CACHE
    if _FFMPEG_DIR_CACHE != "_unresolved":
        return _FFMPEG_DIR_CACHE

    # Candidate folders come from _binary_search_dirs(), shared with
    # find_js_runtime(), so both tools are looked up in the same places
    # (including bin/).
    for d in _binary_search_dirs():
        try:
            if (d / "ffmpeg.exe").is_file() or (d / "ffmpeg").is_file():
                _FFMPEG_DIR_CACHE = str(d)
                log(f"ffmpeg_location resolved: {d}")
                return _FFMPEG_DIR_CACHE
        except OSError:
            continue

    which = shutil.which("ffmpeg")
    if which:
        _FFMPEG_DIR_CACHE = str(Path(which).parent)
        log(f"ffmpeg_location resolved via PATH: {_FFMPEG_DIR_CACHE}")
        return _FFMPEG_DIR_CACHE

    _FFMPEG_DIR_CACHE = None
    log("ffmpeg not found — audio/video merge will fail. Install ffmpeg "
        "on PATH or drop ffmpeg.exe into backend/bin/ (source) or the "
        "app folder (frozen).")
    return None


def find_js_runtime():
    """Return {'deno': path} or {'node': path} for yt-dlp, or {}.

    yt-dlp needs an external JavaScript runtime to solve YouTube's
    signature challenges since v2026.07.04. Deno is preferred (single
    binary); Node 22+ works if Deno is absent.

    Search order:
      0. Split layout (restructure): runtime/ via VG_RUNTIME, exe-parent,
         or app-sibling fallback
      1. Next to the exe (frozen) or the project dir (dev) — a bundled copy
      2. _MEIPASS (PyInstaller --onedir's _internal/ folder), if frozen
      3. System PATH
    """
    global _YTDLP_JS_RUNTIME_CACHE
    if _YTDLP_JS_RUNTIME_CACHE is not None:
        return _YTDLP_JS_RUNTIME_CACHE

    # Candidate folders come from _binary_search_dirs(), shared with
    # find_ffmpeg_dir(): deno.exe/node.exe are found in runtime\, next to
    # the exe, in bin/ and in the backend folder alike.
    candidates = []
    for base in _binary_search_dirs():
        candidates += [
            (base / "deno.exe", "deno"),
            (base / "deno", "deno"),
            (base / "node.exe", "node"),
            (base / "node", "node"),
        ]

    for name, key in (("deno", "deno"), ("node", "node")):
        which = shutil.which(name)
        if which:
            candidates.append((Path(which), key))

    for path, key in candidates:
        try:
            if path.exists() and path.is_file():
                _YTDLP_JS_RUNTIME_CACHE = {key: {"path": str(path)}}
                log(f"yt-dlp JS runtime: {key} at {path}")
                return _YTDLP_JS_RUNTIME_CACHE
        except OSError:
            continue

    log("yt-dlp JS runtime: none found — YouTube formats will be limited. "
        "Install Deno (https://deno.land) or Node 22+ and restart.")
    _YTDLP_JS_RUNTIME_CACHE = {}
    return _YTDLP_JS_RUNTIME_CACHE


def _ytdlp_version_check():
    """Log a warning if yt-dlp is more than 30 days old. YouTube extraction
    breaks regularly; stale versions fail silently."""
    try:
        import ytdlp_update
        v = ytdlp_update.active_version()
        if not v:
            log("yt-dlp version unknown — skipping version check")
            return
        try:
            from datetime import date
            parts = v.split(".")
            if len(parts) >= 3 and parts[0].isdigit():
                release = date(int(parts[0]), int(parts[1]), int(parts[2]))
                age = (date.today() - release).days
                if age > 30:
                    log(f"yt-dlp {v} is {age} days old — consider updating "
                        f"(pip install -U yt-dlp) for YouTube support.")
        except (ValueError, IndexError):
            pass
    except Exception as e:
        log(f"yt-dlp version check failed: {e}")


# ---------------------------------------------------------------------------
# YouTube pacing. yt-dlp's own sleep_interval only spaces videos inside ONE
# YoutubeDL instance, and every per-item playlist job is its own instance,
# so it cannot pace across jobs. This gate does: each YouTube job start
# reserves the next slot, a random lo..hi seconds after the previous one.
# The first job after an idle period starts immediately.
# ---------------------------------------------------------------------------
_PACE_LOCK = threading.Lock()
_PACE_NEXT_OK = 0.0


def _is_youtube_url(url):
    try:
        return _is_youtube_host(urlparse(url).hostname)
    except Exception:
        return False


def _pace_range():
    """(lo, hi) seconds from settings, sanitized. hi == 0 means disabled."""
    def _num(key, default):
        try:
            return max(0, int(STATE.get(key, default) or 0))
        except (TypeError, ValueError):
            return default
    lo = _num("ytdlp_sleep_interval", 5)
    hi = _num("ytdlp_max_sleep_interval", 15)
    return lo, max(lo, hi)


def pace_before_start(url, cancel_check=None):
    """Block until this YouTube job's reserved start slot arrives.

    cancel_check, if given, is called about twice a second while waiting
    and may raise (DownloadCancelled) to abort the wait. Non-YouTube URLs
    return immediately.
    """
    global _PACE_NEXT_OK
    if not _is_youtube_url(url):
        return
    lo, hi = _pace_range()
    if hi <= 0:
        return
    with _PACE_LOCK:
        now = time.time()
        prev_next_ok = _PACE_NEXT_OK
        start_at = max(now, _PACE_NEXT_OK)
        reserved = start_at + random.uniform(lo, hi)
        _PACE_NEXT_OK = reserved
    wait = start_at - time.time()
    if wait > 0.5:
        log(f"pacing: waiting {wait:.0f}s before this YouTube request")
    while True:
        remaining = start_at - time.time()
        if remaining <= 0:
            return
        if cancel_check:
            try:
                cancel_check()
            except Exception:
                # Cancelled while waiting: give the slot back, or every later
                # YouTube job is pushed back for a download that never ran.
                # Only roll back when nobody has reserved a slot after ours.
                with _PACE_LOCK:
                    if _PACE_NEXT_OK == reserved:
                        _PACE_NEXT_OK = prev_next_ok
                raise
        time.sleep(min(0.5, remaining))


# ---------------------------------------------------------------------------
# Error classification + YouTube cooldown (v5). Pure helpers: the retry
# policy itself lives in downloader.run_ytdlp.
#   bot_check  -> never auto-retried; YouTube jobs are held (cooldown)
#   rate_limit -> auto-retry with long backoff, YouTube held meanwhile
#   network    -> auto-retry with short backoff
#   fatal/other-> fail as before (private, removed, unsupported, unknown)
# ---------------------------------------------------------------------------
_FATAL_MARKERS = (
    "private video", "video unavailable", "this video is not available",
    "has been removed", "unsupported url", "members-only", "members only",
    "confirm your age", "age-restricted", "not available in your country",
    "who has blocked it", "copyright", "this video is private",
    "requires payment", "premieres in", "live event will begin",
)
_RATE_MARKERS = ("http error 429", "too many requests", "rate-limited",
                 "rate limited", "rate limit")
_NETWORK_MARKERS = (
    "timed out", "timeout", "connection reset", "connection aborted",
    "connection refused", "remote end closed", "incompleteread",
    "temporary failure in name resolution", "getaddrinfo failed",
    "network is unreachable", "name or service not known",
    "http error 500", "http error 502", "http error 503", "http error 504",
    "unable to connect", "ssl: ", "eof occurred", "read error",
)


def classify_ytdlp_error(msg):
    """Return 'bot_check', 'rate_limit', 'network', 'fatal' or 'other'."""
    m = (msg or "").lower()
    # "Sign in to confirm your age" is an age gate, not a bot check, so
    # match the bot wording specifically.
    if "not a bot" in m:
        return "bot_check"
    if any(k in m for k in _RATE_MARKERS):
        return "rate_limit"
    if any(k in m for k in _FATAL_MARKERS):
        return "fatal"
    if any(k in m for k in _NETWORK_MARKERS):
        return "network"
    return "other"


_YT_HOLD_LOCK = threading.Lock()
_YT_HOLD_UNTIL = 0.0


def set_youtube_cooldown(seconds, reason=""):
    """Hold queued YouTube jobs for `seconds` (never shortens an
    existing hold). Non-YouTube jobs are unaffected."""
    global _YT_HOLD_UNTIL
    until = time.time() + max(0, seconds)
    with _YT_HOLD_LOCK:
        if until > _YT_HOLD_UNTIL:
            _YT_HOLD_UNTIL = until
    log(f"YouTube jobs held for {int(seconds)}s ({reason or 'cooldown'})")


def youtube_cooldown_remaining():
    with _YT_HOLD_LOCK:
        return max(0.0, _YT_HOLD_UNTIL - time.time())


def clear_youtube_cooldown():
    global _YT_HOLD_UNTIL
    with _YT_HOLD_LOCK:
        was = _YT_HOLD_UNTIL > time.time()
        _YT_HOLD_UNTIL = 0.0
    if was:
        log("YouTube hold cleared (manual retry)")


class Engine(Protocol):
    name: str

    def probe(self, url: str, opts: dict) -> Optional[list]:
        ...

    def download(self, url: str, format_id: str, dest: Path,
                 opts: dict, progress_cb: Callable) -> Path:
        ...


def _is_twitter_url(url):
    """True for twitter.com / x.com and their subdomains. Matches the host,
    not a substring: "x.com" in the URL would also hit dropbox.com, box.com..."""
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        return False
    return any(host == d or host.endswith("." + d) for d in ("twitter.com", "x.com"))


def _is_cookie_read_error(exc):
    """yt-dlp could not read the browser's cookie store (locked database,
    DPAPI/app-bound decryption failure, browser not installed)."""
    m = str(exc).lower()
    return "cookie" in m and any(k in m for k in (
        "could not copy", "failed to decrypt", "could not find", "database",
        "dpapi", "decrypt", "permission"))


class YtDlpEngine:
    name = "yt-dlp"

    # --- probe (moved from api.probe_formats) ---
    def probe(self, url, opts=None):
        opts = opts or {}
        ydl_opts = {
            "quiet": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": 20,
        }
        # Cookie/Referer/User-Agent forwarded by the extension so restricted
        # tweets probe the same way they download.
        hdrs = opts.get("headers")
        if hdrs:
            ydl_opts["http_headers"] = dict(hdrs)
        js_rt = find_js_runtime()
        if js_rt:
            ydl_opts["js_runtimes"] = js_rt
        _px = proxy_for(url)
        if _px:
            ydl_opts["proxy"] = _px
        from yt_dlp import YoutubeDL  # lazy: keeps ~100 MB out of idle RAM
        _imp = _impersonate_target()
        if _imp is not None:
            ydl_opts["impersonate"] = _imp
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        formats = []
        for f in (info.get("formats") or []):
            # Storyboards/mhtml thumbnail "formats" aren't real downloadable
            # streams — skip those. Everything else is kept, INCLUDING
            # audio-only and video-only streams: video-only entries are
            # valuable for high resolutions (yt-dlp merges them with an
            # audio-only stream on download), and audio-only entries are
            # what formatLabel() on the extension side is designed to show
            # as "audio only".
            if f.get("ext") == "mhtml" or (f.get("vcodec") == "none" and f.get("acodec") == "none"):
                continue
            note = (f.get("format_note") or "").strip()
            formats.append(FormatInfo(
                format_id=str(f.get("format_id") or ""),
                ext=f.get("ext") or "",
                resolution=f.get("resolution") or "",
                fps=int(f.get("fps") or 0),
                vcodec=(f.get("vcodec") or "").split(".")[0],
                acodec=(f.get("acodec") or "").split(".")[0],
                filesize=int(f.get("filesize") or f.get("filesize_approx") or 0),
                note=note,
            ))

        def _sort_key(fi):
            m = re.match(r"(\d+)x(\d+)", fi.resolution or "")
            height = int(m.group(2)) if m else 0
            # yt-dlp says vcodec "none" for real audio-only streams. An
            # unknown vcodec (e.g. silent/progressive Twitter MP4s) with a
            # WxH resolution is still video.
            is_audio_only = fi.vcodec == "none" or (not fi.vcodec and not m)
            has_audio = bool(fi.acodec) and fi.acodec != "none"
            muxed = (not is_audio_only) and has_audio
            prefer_mp4_h264 = 0 if (fi.ext == "mp4" and fi.vcodec.startswith("avc1")) else 1
            # video formats first (by descending resolution, muxed before
            # video-only, mp4/h264 preferred), audio-only formats last.
            return (1 if is_audio_only else 0, -height, 0 if muxed else 1, prefer_mp4_h264)

        formats.sort(key=_sort_key)
        _remember_format_audio(url, formats)
        return formats

    # --- download (core of downloader.run_ytdlp, moved verbatim) ---
    def download(self, url, format_id, dest: Path, opts, progress_cb):
        opts = opts or {}
        # Twitter/X: resolve the direct .mp4 first (see the resolver above),
        # BEFORE pace_before_start / any yt-dlp extraction. If the direct
        # download fails for any reason other than a user cancel, fall back
        # to the stock yt-dlp path on the original URL.
        if _is_twitter_url(url) and not opts.get("download_playlist"):
            info = None
            try:
                info = _twitter_direct_info(url, format_id, proxy_for(url))
            except Exception as e:
                log(f"twitter resolver crashed (ignored): {e}")
            if info:
                d_dest = dest
                d_opts = dict(opts)
                if opts.get("use_title"):
                    safe = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", info["title"]).strip(" .")
                    d_dest = dest.parent / (safe[:150] + ".mp4")
                    d_opts["use_title"] = False
                # twimg needs no login: never send the user's X cookies or
                # tokens to video.twimg.com.
                keep = ("user-agent", "accept-language")
                d_opts["headers"] = {k: v for k, v in (opts.get("headers") or {}).items()
                                     if str(k).lower() in keep}
                d_opts["headers"]["Referer"] = "https://x.com/"
                log(f"job {opts.get('job_id') or dest.name}: twitter direct "
                    f"via {info['source']}: {info['url'][:120]}")
                try:
                    return self._download_impl(info["url"], None, d_dest, d_opts, progress_cb)
                except DownloadCancelled:
                    raise
                except Exception as e:
                    cc = opts.get("cancel_check")
                    try:
                        cancelled = bool(cc and cc())
                    except Exception:
                        cancelled = False
                    if cancelled:
                        raise
                    log(f"job {opts.get('job_id') or dest.name}: twitter direct "
                        f"download failed ({str(e)[:200]}); falling back to yt-dlp")
                    # Don't let the fallback resume a half-written file that
                    # came from a different source.
                    try:
                        stem = glob.escape(d_dest.stem)
                        for pat in (stem + "*.part", stem + "*.ytdl"):
                            for f in d_dest.parent.glob(pat):
                                f.unlink(missing_ok=True)
                    except Exception as exc:
                        log(f"could not clear stale .part/.ytdl files: {exc}")
            else:
                log(f"job {opts.get('job_id') or dest.name}: no direct twitter "
                    f"media found; using yt-dlp extractor")
        return self._download_impl(url, format_id, dest, opts, progress_cb)

    def _download_impl(self, url, format_id, dest: Path, opts, progress_cb):
        opts = opts or {}
        headers = opts.get("headers") or {}
        is_playlist = bool(opts.get("download_playlist"))

        # Space out YouTube requests across jobs (see pace_before_start).
        pace_before_start(url, opts.get("cancel_check"))

        # FIX: playlist mode needs a per-item template, otherwise every
        # playlist entry overwrites the same "watch (N).mp4" file. Use the
        # playlist index + video title so each item lands in its own file.
        # %(playlist_index)03d zero-pads to 3 digits so files sort correctly
        # in Explorer (1, 2, ..., 10 instead of 1, 10, 2, ...).
        # yt-dlp treats "%" in outtmpl as a format spec, so a literal "%" in
        # the folder or file stem ("100% Real") must be doubled. Applies to
        # dest.parent too: per-item playlist jobs put the playlist title in
        # the folder name. The post-download glob below keeps the raw stem.
        parent_t = str(dest.parent).replace("%", "%%")
        if is_playlist:
            # Each playlist gets its own subfolder named after the playlist
            # (falls back to "Playlist" when yt-dlp has no title for it).
            outtmpl = (parent_t + os.sep + "%(playlist_title|Playlist)s"
                       + os.sep + "%(playlist_index)03d - %(title)s.%(ext)s")
        elif opts.get("use_title"):
            # v5: the job's name was a placeholder (junk/generated), so let
            # yt-dlp name the file after the real video title. The final
            # path is captured by post_hooks below.
            outtmpl = parent_t + os.sep + "%(title).150s.%(ext)s"
        else:
            outtmpl = parent_t + os.sep + dest.stem.replace("%", "%%") + ".%(ext)s"

        final_paths = []
        seen = {}
        started_ts = time.time()
        _touched = []   # every path yt-dlp reported, newest last

        def _hook(d):
            info = d.get("info_dict") or {}
            if info.get("id"):
                seen["id"] = info["id"]
                seen["ek"] = str(info.get("extractor_key") or "")
            if d.get("status") == "finished" and d.get("filename"):
                _touched.append(d["filename"])
            progress_cb(d)

        def _pp_hook(d):
            # Merger / FFmpegExtractAudio / convertors report the file they
            # produced; the last one is the real final name even when the
            # template was ignored (HLS using page title or format id).
            if d.get("status") == "finished":
                fp = (d.get("info_dict") or {}).get("filepath")
                if fp:
                    _touched.append(fp)

        ydl_opts = {
            "outtmpl": outtmpl,
            "http_headers": headers,
            "progress_hooks": [_hook],
            "post_hooks": [final_paths.append],
            "postprocessor_hooks": [_pp_hook],
            "quiet": True, "no_warnings": True,
            "continuedl": True,
            "noplaylist": not is_playlist,
            "retries": 10,
            "fragment_retries": 10,
            # Subtitles are disabled on purpose: yt-dlp fetches them after
            # the video completes, and YouTube's timedtext endpoint returns
            # HTTP 429 aggressively even at low volume. A 429 there aborts
            # the whole job (and the whole playlist) even though the video
            # itself downloaded fine. We don't use subtitles, so skip the
            # fetch entirely.
            "writesubtitles": False,
            "writeautomaticsub": False,
            "socket_timeout": 30,
        }

        # FIX: playlist mode gets per-item progress output so you can watch
        # "Downloading item 7 of 50" in the CMD. Single-video stays silent.
        if is_playlist:
            ydl_opts["quiet"] = False
            ydl_opts["no_warnings"] = False
            ydl_opts["noprogress"] = False

        js_rt = find_js_runtime()
        if js_rt:
            ydl_opts["js_runtimes"] = js_rt

        # ffmpeg_location: required for the bv*+ba merge on every platform.
        # Before this was only set when frozen — source runs got silent,
        # audio-less mp4s because the merge silently failed.
        ffdir = find_ffmpeg_dir()
        if ffdir:
            ydl_opts["ffmpeg_location"] = ffdir

        if format_id:
            # If the user picked a specific video-only format (e.g. YouTube
            # 137 = 1080p video, no audio), pair it with the best audio so
            # the download actually has sound. When the format_id already
            # specifies audio (or is an audio-only pick), leave it alone.
            fid = str(format_id)
            if "+" in fid or fid.startswith("audio:"):
                ydl_opts["format"] = fid
            elif _format_has_audio(url, fid):
                # The probe saw an audio track in this format (muxed, or an
                # audio-only pick): pairing bestaudio would add a second
                # audio stream or force a needless merge.
                ydl_opts["format"] = fid
            else:
                # "137+bestaudio" — yt-dlp merges the two, needs ffmpeg.
                # "/137" fallback: if audio pairing fails, still give the
                # user their video rather than erroring out.
                ydl_opts["format"] = f"{fid}+bestaudio/{fid}"
        else:
            # Playlist mode gets a generic per-item selector; single-video
            # mode keeps the lean best-video+best-audio default.
            if is_playlist:
                ydl_opts["format"] = "bestvideo+bestaudio/best"
            else:
                ydl_opts["format"] = "bv*+ba/b"
        tf = (opts.get("target_format") or "").lower()
        if tf in ("mp3", "flac", "opus", "m4a"):
            ydl_opts["format"] = "bestaudio/best"
            pp = {"key": "FFmpegExtractAudio", "preferredcodec": tf}
            ydl_opts["postprocessors"] = [pp]
            pp_args = []
            if tf == "mp3":
                pp_args = ["-q:a", "0"]
            elif tf == "opus":
                pp_args = ["-b:a", "192k"]
            elif tf == "m4a":
                pp_args = ["-b:a", "256k"]
            if pp_args:
                ydl_opts.setdefault("postprocessor_args", {})
                ydl_opts["postprocessor_args"]["ExtractAudio"] = pp_args
        elif tf == "webm":
            ydl_opts["merge_output_format"] = "webm"
            if not format_id:
                ydl_opts["format"] = ("bestvideo[vcodec^=vp9]+bestaudio[acodec=opus]/"
                                      "bestvideo[ext=webm]+bestaudio[ext=webm]/best")
        elif tf == "mp4":
            ydl_opts["merge_output_format"] = "mp4"
        # Session D (O1): per-item playlist jobs queued by the picker rank
        # formats the same way whole-playlist downloads did.
        if (is_playlist or opts.get("playlist_item")) and not format_id and tf not in ("mp3", "flac", "opus", "m4a", "webm"):
            # Playlist polish: keep the format string as-is, but rank ties
            # toward avc1/m4a (resolution still wins) and always merge to
            # mp4 so playlist output plays everywhere. Playlist mode only;
            # single-video selection is untouched.
            ydl_opts["format_sort"] = ["res", "vcodec:avc1", "acodec:m4a"]
            ydl_opts["merge_output_format"] = "mp4"
        lim = opts.get("speed_limit_kbps")
        if lim and lim > 0:
            ydl_opts["ratelimit"] = lim * 1024

        _px = proxy_for(url)
        if _px:
            ydl_opts["proxy"] = _px
        # Optional YouTube player-client override. Empty by default
        # (yt-dlp picks). Set to ["mweb", "tv", "web_safari"] to force
        # the bgutil PO token provider to fire — see issue #253 in
        # Brainicism/bgutil-ytdlp-pot-provider. YouTube only, so other
        # sites are unaffected.
        if _is_youtube_url(url):
            _clients = STATE.get("ytdlp_player_clients") or []
            if _clients and isinstance(_clients, list):
                ydl_opts["extractor_args"] = {
                    "youtube": {"player_client": [str(c) for c in _clients]},
                }
        # Legacy whole-playlist jobs skip videos already in the archive.
        # Redownload bypasses it (job["no_archive"]); per-item picker jobs
        # never use it, they are recorded for the picker's "already
        # downloaded" flag instead (see archive_add below).
        if (is_playlist and STATE.get("ytdlp_use_archive", True)
                and not opts.get("no_archive")):
            ydl_opts["download_archive"] = str(archive_path())

        # YouTube-only request pacing. Not applied to other sites: a
        # 1 s sleep per request would crawl through long HLS/DASH
        # fragment lists on hosts that don't rate-limit.
        if _is_youtube_url(url):
            lo, hi = _pace_range()
            if hi > 0:
                try:
                    req_s = max(0, int(STATE.get("ytdlp_sleep_interval_requests", 1) or 0))
                    sub_s = max(0, int(STATE.get("ytdlp_sleep_interval_subtitles", 1) or 0))
                except (TypeError, ValueError):
                    req_s, sub_s = 1, 1
                if req_s:
                    ydl_opts["sleep_interval_requests"] = req_s
                if sub_s:
                    ydl_opts["sleep_interval_subtitles"] = sub_s
                # Legacy whole-playlist jobs run many videos inside this one
                # YoutubeDL instance, so yt-dlp's own inter-video sleep is
                # what paces them (per-item jobs are paced by the gate).
                if is_playlist:
                    ydl_opts["sleep_interval"] = lo
                    ydl_opts["max_sleep_interval"] = hi

        # v4.0.5 diagnostics: freeze the environment + full traceback so a
        # [WinError 2] reports exactly which line/subprocess raised it.
        # Some CDNs block Python's TLS/HTTP fingerprint; present as Chrome.
        _imp = _impersonate_target()
        if _imp is not None:
            ydl_opts["impersonate"] = _imp

        # Twitter/X: the extension now passes cookies directly in http_headers.
        # We removed the forced cookiesfrombrowser read because Windows DPAPI
        # blocks yt-dlp from decrypting Chrome's cookie database, which caused
        # the "Failed to decrypt with DPAPI" error.
        
        diag_opts = dict(ydl_opts)
        try:
            hdrs = dict(diag_opts.get("http_headers") or {})
            if hdrs.get("Cookie"):
                hdrs["Cookie"] = "<redacted>"
            diag_opts["http_headers"] = hdrs
        except Exception:
            pass
        try:
            diag_opts.pop("progress_hooks", None)
            diag_opts.pop("post_hooks", None)
            if diag_opts.get("proxy"):
                # Never write proxy credentials (user:pass@host) to the log.
                diag_opts["proxy"] = re.sub(r"//[^/@]*@", "//<redacted>@",
                                            str(diag_opts["proxy"]))
        except Exception:
            pass
        log(f"yt-dlp diagnostics: _MEIPASS={getattr(sys, '_MEIPASS', None)} "
            f"executable={sys.executable} "
            f"PATH={os.environ.get('PATH', '')[:500]} "
            f"opts={json.dumps(diag_opts, default=str)[:1500]}")
        from yt_dlp import YoutubeDL  # lazy: keeps ~100 MB out of idle RAM
        try:
            try:
                with YoutubeDL(ydl_opts) as ydl:
                    ydl.download([url])
            except Exception as _ce:
                # Chrome locks its cookie DB / uses app-bound encryption, so
                # reading it can fail. Public tweets still download without
                # cookies, so retry once without them instead of failing.
                # (This catches cases where some other part of the code adds
                # cookiesfrombrowser, preventing a hard crash.)
                if "cookiesfrombrowser" in ydl_opts and _is_cookie_read_error(_ce):
                    log(f"job {opts.get('job_id') or dest.name}: couldn't read "
                        f"browser cookies ({str(_ce)[:200]}); retrying without them")
                    ydl_opts.pop("cookiesfrombrowser", None)
                    with YoutubeDL(ydl_opts) as ydl:
                        ydl.download([url])
                else:
                    raise
        except Exception:
            log(f"job {opts.get('job_id') or dest.name}: FULL TRACEBACK:\n"
                f"{traceback.format_exc()}")
            raise

        if not is_playlist and seen.get("id"):
            archive_add(seen.get("ek") or "youtube", seen["id"])

        # v5: title-named jobs report the real final path from post_hooks.
        # Now used for every non-playlist job: the glob below can pick up an
        # unrelated bigger file that happens to share the stem. The glob is
        # only the fallback when yt-dlp reported no path or the file is gone.
        if final_paths and not is_playlist:
            _reported = Path(final_paths[-1])
            if _reported.is_file():
                return _reported
        # post_hooks gave nothing usable: try the postprocessor / progress
        # hook paths (newest first), then the newest file written by this
        # run in the target folder. Beats the stem glob when yt-dlp ignored
        # the template and named the file after the page title or format id.
        if not is_playlist:
            for _p in reversed(_touched):
                _pp = Path(_p)
                if _pp.is_file() and not _pp.name.endswith(".part"):
                    return _pp
            try:
                _fresh = [m for m in dest.parent.iterdir()
                          if m.is_file() and not m.name.endswith((".part", ".ytdl"))
                          and m.stat().st_mtime >= started_ts - 2]
                if _fresh:
                    return max(_fresh, key=lambda p: p.stat().st_mtime)
            except OSError as e:
                log(f"could not reconcile the output file in {dest.parent}: {e}")

        # Playlist mode: yt-dlp already wrote one file per item using the
        # %(playlist_index)s-%(title)s template; dest.stem glob won't match
        # anything useful here. Return dest unchanged — the caller uses this
        # only as a sanity path; the actual files are on disk already.
        if is_playlist:
            return Path(dest)

        # glob.escape(): "[" / "]" are legal in Windows filenames but wildcards
        # to glob() — titles like "Song [Official Video]" would never match.
        matches = [m for m in dest.parent.glob(glob.escape(dest.stem) + ".*")
                   if m.is_file() and not m.name.endswith(".part")]
        real = max(matches, key=lambda p: p.stat().st_size) if matches else dest
        return Path(real)


# ---------------------------------------------------------------------------
# Playlist probe (Session D). Module-level, NOT on the Engine Protocol: the
# Protocol returns format lists and Streamlink has no playlist notion.
# Headers are forwarded through http_headers only; nothing is written to
# disk for authentication.
# ---------------------------------------------------------------------------
class PlaylistProbeError(Exception):
    """probe_playlist failure carrying the HTTP status and code /probe returns."""

    def __init__(self, message, status=500, code="extractor_error"):
        super().__init__(message)
        self.status = status
        self.code = code


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_UNAVAILABLE_TITLES = ("[private video]", "[deleted video]")
_AUTH_HINTS = ("private video", "private playlist", "this playlist is private",
               "sign in", "log in", "login required", "requires authentication",
               "members-only", "members only")
_MISSING_HINTS = ("does not exist", "not found", "unavailable", "404",
                  "has been removed", "no longer available")


def _classify_probe_error(msg):
    """Best-effort (status, code) from a yt-dlp error message."""
    low = (msg or "").lower()
    if "timed out" in low or "timeout" in low:
        return 504, "timeout"
    if any(h in low for h in _AUTH_HINTS):
        return 403, "auth_required"
    if any(h in low for h in _MISSING_HINTS):
        return 404, "playlist_unavailable"
    return 500, "extractor_error"


def _is_youtube_host(host):
    host = (host or "").lower()
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def _canonical_probe_url(url):
    """YouTube URLs carrying list= become playlist?list=<id> so a
    watch?v=X&list=Y URL probes as the playlist. Mix playlists (RD...) are
    generated per video and only resolve through their watch URL, so those
    keep the original URL."""
    try:
        u = urlparse(url)
        if _is_youtube_host(u.hostname) and u.hostname != "youtu.be":
            lid = (parse_qs(u.query).get("list") or [""])[0]
            if lid and not lid.startswith("RD"):
                return "https://www.youtube.com/playlist?list=" + lid
    except Exception as e:
        log(f"playlist url normalisation failed: {e}")
    return url


def _as_int_or_none(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    return None


def probe_playlist(url, headers=None, start=0, limit=200):
    """List the items of a playlist (or the single item of a video URL)
    without downloading anything. Flat extraction: one request per ~100
    entries instead of one extractor run per entry. Returns the /probe
    response dict; raises PlaylistProbeError on failure."""
    start = max(0, int(start))
    limit = max(1, min(1000, int(limit)))
    probe_url = _canonical_probe_url(url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 20,
        # Ask for one entry past the page: seeing it is how we know the
        # list was truncated, without walking the whole playlist.
        "playlist_items": f"{start + 1}:{start + limit + 1}",
    }
    if headers:
        ydl_opts["http_headers"] = dict(headers)
    js_rt = find_js_runtime()
    if js_rt:
        ydl_opts["js_runtimes"] = js_rt
    _px = proxy_for(probe_url)
    if _px:
        ydl_opts["proxy"] = _px
    from yt_dlp import YoutubeDL  # lazy: keeps ~100 MB out of idle RAM
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(probe_url, download=False)
            raw = None
            if info and (info.get("_type") == "playlist" or "entries" in info):
                # list() inside the try: entries can be lazy and raise here.
                raw = list(info.get("entries") or [])
    except Exception as e:
        msg = _ANSI_RE.sub("", str(e)).strip() or e.__class__.__name__
        status, code = _classify_probe_error(msg)
        raise PlaylistProbeError(msg, status, code) from e
    if not info:
        raise PlaylistProbeError("no information returned", 500, "extractor_error")

    page_host = urlparse(probe_url).hostname
    is_yt = _is_youtube_host(page_host)

    if raw is None:
        # Single video: one item, no playlist object.
        return {
            "is_playlist": False,
            "playlist": None,
            "start": start,
            "limit": limit,
            "truncated": False,
            "items": [{
                "index": 1,
                "id": info.get("id"),
                "url": info.get("webpage_url") or url,
                "title": info.get("title") or "untitled",
                "duration": _as_int_or_none(info.get("duration")),
                "uploader": info.get("uploader") or None,
                "available": True,
                "archived": ("youtube " + str(info.get("id"))) in archive_ids(),
            }],
        }

    truncated = len(raw) > limit
    items = []
    for pos, e in enumerate(raw[:limit]):
        if not e:
            continue  # position still counted: a gap must not shift later numbers
        idx = e.get("playlist_index")
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 1:
            idx = start + pos + 1
        vid = e.get("id") if isinstance(e.get("id"), str) else None
        title = e.get("title") or "untitled"
        if is_yt and vid and re.fullmatch(r"[\w-]{11}", vid):
            item_url = "https://www.youtube.com/watch?v=" + vid
        else:
            raw_url = e.get("url") or e.get("webpage_url") or ""
            item_url = urljoin(probe_url, raw_url) if raw_url else ""
        available = bool(item_url)
        if str(title).strip().lower() in _UNAVAILABLE_TITLES:
            available = False
        if e.get("availability") == "private":
            available = False
        items.append({
            "index": idx,
            "id": vid,
            "url": item_url,
            "title": title,
            "duration": _as_int_or_none(e.get("duration")),
            "uploader": e.get("uploader") or e.get("channel") or None,
            "available": available,
        })

    if is_yt:
        _arch = archive_ids()
        for _it in items:
            _it["archived"] = bool(_it["id"]) and ("youtube " + _it["id"]) in _arch
    ext = str(info.get("extractor") or "").split(":")[0].lower()
    src_id = info.get("id")
    if ext and src_id:
        pid = f"{ext}:{src_id}"
    else:
        pid = "url:" + hashlib.sha1(probe_url.encode("utf-8")).hexdigest()[:12]
    return {
        "is_playlist": True,
        "playlist": {
            "id": pid,
            "title": info.get("title") or "Playlist",
            "url": probe_url,
            "uploader": info.get("uploader") or info.get("channel") or None,
            "total": _as_int_or_none(info.get("playlist_count")),
        },
        "start": start,
        "limit": limit,
        "truncated": truncated,
        "items": items,
    }


# ---------------------------------------------------------------- streamlink
_STREAMLINK_CMD_CACHE = None
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_streamlink():
    """Command prefix that runs Streamlink, as a list, or None when it is not
    installed. A found command is cached; a miss is re-checked every call so
    installing Streamlink while the app is open starts working immediately.

    Search order:
      0. runtime/ folders (streamlink.exe, streamlink/bin/streamlink.exe,
         streamlink/streamlink.exe), the same places ffmpeg and deno live
      1. System PATH via shutil.which
      2. Scripts/ next to the running Python (a venv that was not activated)
      3. The Windows installer's folders under Program Files
      4. `python -m streamlink` when the package is importable (source runs
         only; a frozen exe cannot run -m)
    """
    global _STREAMLINK_CMD_CACHE
    if _STREAMLINK_CMD_CACHE:
        return list(_STREAMLINK_CMD_CACHE)

    def _found(cmd, how):
        global _STREAMLINK_CMD_CACHE
        _STREAMLINK_CMD_CACHE = list(cmd)
        log(f"streamlink resolved {how}: {cmd[0]}")
        return list(cmd)

    for d in _binary_search_dirs():
        for rel in ("streamlink.exe", "streamlink/bin/streamlink.exe",
                    "streamlink/streamlink.exe"):
            try:
                c = d / rel
                if c.is_file():
                    return _found([str(c)], "in runtime")
            except OSError:
                continue

    which = shutil.which("streamlink")
    if which:
        return _found([which], "via PATH")

    py = Path(sys.executable).parent
    for c in (py / "Scripts" / "streamlink.exe", py / "streamlink.exe",
              Path(sys.prefix) / "Scripts" / "streamlink.exe"):
        try:
            if c.is_file():
                return _found([str(c)], "next to python")
        except OSError:
            continue

    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if not base:
            continue
        for rel in ("Streamlink/bin/streamlink.exe",
                    "Programs/Streamlink/bin/streamlink.exe"):
            try:
                c = Path(base) / rel
                if c.is_file():
                    return _found([str(c)], "in install folder")
            except OSError:
                continue

    if not getattr(sys, "frozen", False):
        try:
            import importlib.util
            if importlib.util.find_spec("streamlink") is not None:
                return _found([sys.executable, "-m", "streamlink"], "as python module")
        except Exception:
            pass
    return None


def streamlink_available():
    return find_streamlink() is not None


class StreamlinkEngine:
    """Streamlink CLI wrapper — live/MSE streams (Twitch et al.), Session 8."""
    name = "streamlink"

    def probe(self, url, opts=None):
        """`streamlink --json <url>` -> FormatInfo list. None on failure
        (the router falls through to the next engine)."""
        sl = find_streamlink()
        if sl is None:
            log("streamlink probe skipped: streamlink is not installed")
            return None
        try:
            r = subprocess.run(sl + ["--json", url],
                               capture_output=True, timeout=30,
                               creationflags=_NO_WINDOW)
            if r.returncode != 0:
                return None
            data = json.loads(r.stdout.decode("utf-8", "replace"))
        except Exception as e:
            log(f"streamlink probe failed: {e}")
            return None
        streams = (data or {}).get("streams") or {}
        out = []
        for qname in sorted(streams.keys()):
            meta = streams[qname] or {}
            out.append(FormatInfo(
                format_id=qname,
                ext="mp4",
                resolution=(meta.get("resolution") or ""),
                fps=0, vcodec="", acodec="",
                filesize=0, note=qname,
            ))
        return out or None

    def download(self, url, format_id, dest: Path, opts, progress_cb):
        quality = format_id or "best"
        sl = find_streamlink()
        if sl is None:
            raise RuntimeError("streamlink is not installed. Install Streamlink "
                               "(streamlink.github.io) or switch this site to yt-dlp "
                               "in Settings > Engines.")
        cmd = sl + ["--force", "--output", str(dest), url, quality]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=_NO_WINDOW)
        try:
            # Poll real file growth for progress; the wrapper's progress_cb
            # raises DownloadCancelled on stop.
            while proc.poll() is None:
                time.sleep(0.5)
                try:
                    size = dest.stat().st_size if dest.exists() else 0
                except OSError:
                    size = 0
                progress_cb({"status": "downloading",
                             "downloaded_bytes": size,
                             "total_bytes": 0, "speed": 0})
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            raise
        if proc.returncode != 0:
            raise RuntimeError(f"streamlink exited with code {proc.returncode}")
        return Path(dest)


TWITCH_LIKE_HOSTS = [
    re.compile(r"(^|\.)twitch\.tv$"),
]


from settings import STATE, proxy_for, archive_path, archive_ids, archive_add  # late binding is fine; settings has no engine imports

_ENGINE_POOL = {"yt-dlp": YtDlpEngine, "streamlink": StreamlinkEngine}


def route_for(url: str) -> list:
    """Engines in priority order for a URL, honoring settings:

    per_site_engine   domain (exact or subdomain) -> engine name; wins outright
    preferred_engines priority order for the default list
    engines_disabled  names excluded from routing

    Probe falls through the returned list; download does NOT — once a job
    starts on an engine it stays there."""
    disabled = set(STATE.get("engines_disabled") or [])
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        host = ""
    # 1. per-site override
    for dom, name in (STATE.get("per_site_engine") or {}).items():
        cls = _ENGINE_POOL.get(name)
        if cls and name not in disabled and host and \
                (host == dom or host.endswith("." + dom)):
            if name == "streamlink" and not streamlink_available():
                # Downloads never fall through once started, so a rule that
                # points at a missing Streamlink would fail every job on that
                # site. Use the normal pool instead.
                log(f"route: rule for {dom} wants streamlink but it is not "
                    f"installed; using the default engines")
                continue
            return [cls()]
    # 2. priority-ordered default pool (twitch-like hosts lead with streamlink)
    names = [n for n in (STATE.get("preferred_engines") or [])
             if n in _ENGINE_POOL and n not in disabled]
    for n in _ENGINE_POOL:
        if n not in names and n not in disabled:
            names.append(n)
    # A missing Streamlink would only cost a failed probe on every URL, so it
    # leaves the default pool until it is installed. A per-site rule (above)
    # still forces it, and then fails with a clear message.
    if "streamlink" in names and not streamlink_available():
        names = [n for n in names if n != "streamlink"]
    if host and any(rx.search(host) for rx in TWITCH_LIKE_HOSTS):
        names = sorted(names, key=lambda n: 0 if n == "streamlink" else 1)
    return [ _ENGINE_POOL[n]() for n in names ] or [YtDlpEngine()]
