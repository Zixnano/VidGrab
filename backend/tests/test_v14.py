"""v14: slow abort, clipboard links, diagnostics, source page, Other filing."""
from failures import failure_code, source_action
from link_watch import downloadable_link
from diagnostics import build_report, redact
from slow_guard import SlowGuard, guard_for


def test_slow_guard_trips_only_after_a_slow_window():
    now = [0.0]
    g = SlowGuard(50, 10, clock=lambda: now[0])
    assert not g.too_slow(0)
    now[0] = 9
    assert not g.too_slow(1000)          # inside the grace window
    now[0] = 10
    assert g.too_slow(1000)
    now[0] = 20
    assert not g.too_slow(10_000_000)    # fast
    assert not g.too_slow(5)             # new file restarts the window
    assert failure_code(g.message()) == "network"


def test_slow_guard_off_by_default_and_under_own_speed_limit():
    assert guard_for({"min_speed_kbps": 0}).min_kbps == 0
    assert guard_for({"min_speed_kbps": 100, "max_concurrent": 3}, 200).min_kbps == 0
    assert guard_for({"min_speed_kbps": 100, "max_concurrent": 3}, 900).min_kbps == 100


def test_downloadable_link():
    assert downloadable_link(" https://a.test/x/clip.mp4?t=1 ")
    assert downloadable_link("https://youtu.be/abc123")
    for text in ("https://youtube.com/", "https://a.test/page.html", "hello",
                 "https://a.test/a.mp4 and more", "file:///c/a.mp4", "https://a.test/about"):
        assert downloadable_link(text) == "", text


def test_source_action():
    job = {"status": "error", "error": "HTTP 403", "url": "https://h.test/f.zip?k=1"}
    assert source_action(job) == ("Sign in on site", "https://h.test/")
    job["referer"] = "https://h.test/page"
    assert source_action(job)[1] == "https://h.test/page"
    assert source_action({**job, "error": "HTTP 404"})[0] == "Open source page"
    assert source_action({**job, "error": "read timed out"}) is None
    assert source_action({**job, "status": "done"}) is None


def test_diagnostics_leak_nothing():
    jobs = [{"id": "1", "status": "error", "error": "HTTP 403",
             "url": "https://user:pw@h.test/private/f.zip?sig=SECRET1"}]
    text = build_report("v1", "2026.1.1",
                        {"api_token": "SECRET2", "proxy_url": "http://SECRET3@p", "max_retries": 3},
                        jobs, ["Cookie: a=SECRET4; b=SECRET5", "token=SECRET6abc"])
    assert "SECRET" not in text and "private" not in text and "pw@" not in text
    assert "h.test" in text and "max_retries: 3" in text
    assert redact("https://h.test/a/b?c=d") == "https://h.test/..."
