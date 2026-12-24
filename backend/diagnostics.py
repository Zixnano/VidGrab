"""Text for Tools > App > Copy diagnostics. No Qt; safe to paste in a chat."""

import platform
import re
import sys
from collections import Counter
from pathlib import Path

from failures import failure_label

# Only these settings are copied: nothing that can hold a secret or a path.
_SAFE_SETTINGS = (
    "max_concurrent", "speed_limit_kbps", "min_speed_kbps", "max_retries",
    "connection_timeout", "queue_running", "auto_mp4", "auto_extract",
    "clipboard_monitor", "lan_access", "portable", "preferred_engines",
    "engines_disabled", "ytdlp_player_clients", "ytdlp_auto_update",
    "proxy_scope",
)

_URL_RE = re.compile(r"(https?://)(?:[^/\s@\"']*@)?([^/\s?#\"']+)[^\s\"']*", re.I)
_HEADER_RE = re.compile(r"((?:set-)?cookie|authorization)([\"']?\s*[:=]\s*).+", re.I)
_SECRET_RE = re.compile(
    r"((?:api[_-]?token|x-api-token|token|password|sig|signature|key)[\"']?\s*[:=]\s*[\"']?)"
    r"[A-Za-z0-9_\-\.]{6,}", re.I)


def redact(text):
    """Links keep only the host; cookies, tokens and the user folder go."""
    out = _URL_RE.sub(r"\1\2/...", str(text))
    out = _HEADER_RE.sub(r"\1\2***", out)
    out = _SECRET_RE.sub(r"\1***", out)
    home = str(Path.home())
    if len(home) > 3:
        out = out.replace(home, "~").replace(home.replace("\\", "/"), "~")
    return out


def build_report(version, ytdlp_version, settings, jobs, log_lines):
    counts = Counter(j.get("status") for j in jobs)
    lines = [
        "Video Grabber diagnostics",
        f"app: {version}",
        f"yt-dlp: {ytdlp_version or 'unknown'}",
        f"python: {sys.version.split()[0]}",
        f"os: {platform.platform()}",
        "",
        "--- settings ---",
    ]
    lines += [f"{k}: {settings.get(k)}" for k in _SAFE_SETTINGS if k in settings]
    lines += ["", "--- jobs in the list ---",
              ", ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=str)) or "none",
              "", "--- recent failures ---"]
    failed = [j for j in jobs if j.get("status") == "error"]
    failed.sort(key=lambda j: j.get("failed_ts") or 0, reverse=True)
    for j in failed[:10]:
        lines.append(f"job {j.get('id')}: {failure_label(j) or 'unclassified'} | "
                     f"{j.get('url', '')} | {str(j.get('error') or '')[:300]}")
    lines += ["", "--- log (last 150 lines) ---"]
    lines += [str(x) for x in list(log_lines)[-150:]]
    return redact("\n".join(lines)) + "\n"
