"""Which copied text counts as a downloadable link (clipboard_monitor)."""

from urllib.parse import urlparse

from settings import category_for

_MEDIA_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "dailymotion.com",
                "twitch.tv", "twitter.com", "x.com", "reddit.com", "v.redd.it",
                "tiktok.com", "instagram.com", "soundcloud.com", "suno.com",
                "streamable.com", "bandcamp.com")
_PAGE_EXTS = (".html", ".htm", ".php", ".asp", ".aspx", ".jsp")


def downloadable_link(text):
    """The URL when `text` is one link to a file or a known media page,
    else ''."""
    url = str(text or "").strip()
    if not url or len(url) > 4000 or any(c.isspace() for c in url):
        return ""
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not host:
        return ""
    path = p.path.lower()
    if path.endswith((".m3u8", ".mpd")):
        return url
    # A media site's front page is not a download.
    if any(host == h or host.endswith("." + h) for h in _MEDIA_HOSTS):
        return url if path.strip("/") else ""
    name = path.rsplit("/", 1)[-1]
    if "." in name and not name.endswith(_PAGE_EXTS) and category_for(name) != "Other":
        return url
    return ""
