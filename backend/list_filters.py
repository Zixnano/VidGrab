"""Date and Site filters for the download list (v15). No Qt."""

import time

DATE_CHOICES = (("Any time", None), ("Today", 0), ("Last 7 days", 7), ("Last 30 days", 30))


def since_timestamp(days, now=None):
    """Earliest timestamp to show. 0 = since local midnight, None = no limit."""
    if days is None:
        return 0
    now = time.time() if now is None else now
    if days == 0:
        t = time.localtime(now)
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    return now - days * 86400


def filter_rows(rows, site="", days=None, now=None):
    since = since_timestamp(days, now)
    return [j for j in rows
            if (not site or j.get("source_site") == site)
            and (not since or (j.get("completed_ts") or j.get("created_ts") or 0) >= since)]
