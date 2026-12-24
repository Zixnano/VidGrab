"""v15: Date and Site filters."""
import time

from list_filters import filter_rows, since_timestamp


def test_filters_by_site_and_date():
    now = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))
    rows = [{"id": 1, "source_site": "a.test", "created_ts": now - 3600},
            {"id": 2, "source_site": "b.test", "created_ts": now - 3 * 86400},
            {"id": 3, "source_site": "a.test", "created_ts": now - 90 * 86400,
             "completed_ts": now - 20 * 86400}]
    ids = lambda **kw: [j["id"] for j in filter_rows(rows, now=now, **kw)]
    assert ids() == [1, 2, 3]
    assert ids(site="a.test") == [1, 3]
    assert ids(days=0) == [1]
    assert ids(days=7) == [1, 2]
    assert ids(days=30, site="a.test") == [1, 3]
    assert since_timestamp(None) == 0
