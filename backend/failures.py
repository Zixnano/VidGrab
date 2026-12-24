"""Plain-language reasons for failed downloads.

Pure helpers (no Qt, no I/O). The raw error text is never written to the
database (it can carry signed URLs), so jobs.py stores only the short code
from failure_code() and the GUI turns that back into a label after a restart.
The patterns mirror the list in extension/popup.js.
"""

import re

LABELS = {
    "bot_check": "YouTube bot check",
    "login": "Needs login/new link",
    "region": "Blocked in region",
    "gone": "Link expired/removed",
    "rate_limit": "Rate limited",
    "disk_full": "Disk is full",
    "unsupported": "Site not supported",
    "damaged": "Damaged download",
    "server": "Server problem",
    "network": "Network problem",
}

# First match wins. Region comes before "gone" because yt-dlp words a geo
# block as "Video unavailable ... in your country". Status numbers are whole
# words so a byte count such as 4040 is not read as a 404.
_PATTERNS = (
    ("bot_check", r"not a bot|\(bot check\)"),
    ("region", r"\bgeo\b|geo.?restrict|geo.?block|your country|your region|who has blocked it"),
    ("login", r"sign in|log ?in|\b401\b|\b403\b|forbidden|private|members.only|confirm your age|age.restricted"),
    ("gone", r"\b404\b|\b410\b|expired|not found|unavailable|has been removed"),
    ("rate_limit", r"\b429\b|rate.?limit|too many requests"),
    ("disk_full", r"no space left|disk (is )?full|errno 28|not enough space"),
    ("unsupported", r"unsupported url"),
    ("damaged", r"size mismatch|corrupt|merge failed"),
    ("server", r"\b5\d\d\b"),
    ("network", r"timed? ?out|connection|network|resolve|reset|getaddrinfo|broken response|eof occurred|ssl:|too slow"),
)

# error_kind values (engines.classify_ytdlp_error) that already name a reason.
_KIND_CODES = ("bot_check", "rate_limit", "network")

_URL_RE = re.compile(r"https?://\S+", re.I)


def failure_code(message, kind=None):
    """Short code for an error message, or '' when nothing matches."""
    # URLs are dropped first: their ids and query strings match by accident.
    text = _URL_RE.sub(" ", str(message or "")).lower()
    # "503 Service Unavailable" is the server, not a removed file.
    text = text.replace("service unavailable", "service error").replace(
        "server unavailable", "server error")
    for code, pattern in _PATTERNS:
        if re.search(pattern, text):
            return code
    return kind if kind in _KIND_CODES else ""


def failure_label(job):
    """Label for a failed job dict, or '' (not failed, or reason unknown).

    A live error message wins over the stored code, which may be all that is
    left after a restart.
    """
    if job.get("status") != "error":
        return ""
    if job.get("error"):
        code = failure_code(job["error"], job.get("error_kind"))
    else:
        code = job.get("fail_code") or failure_code("", job.get("error_kind"))
    return LABELS.get(code, "")


# Reasons where visiting the site can fix it.
_SITE_CODES = ("login", "bot_check", "gone")


def source_action(job):
    """(button text, url) for a failed job the source site can fix, else
    None. The URL is the page the link came from, or the site's front page:
    opening the file link itself would just download it in the browser."""
    label = failure_label(job)
    codes = [c for c, text in LABELS.items() if text == label]
    if not codes or codes[0] not in _SITE_CODES:
        return None
    page = str(job.get("referer") or "")
    if not page.lower().startswith(("http://", "https://")):
        m = re.match(r"(https?://[^/?#]+)", str(job.get("url") or ""), re.I)
        if not m:
            return None
        page = m.group(1) + "/"
    return ("Open source page" if codes[0] == "gone" else "Sign in on site", page)
