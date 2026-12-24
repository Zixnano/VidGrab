"""Failure labels shown in the download rows (v14)."""
import pytest

from failures import LABELS, failure_code, failure_label


@pytest.mark.parametrize("msg,code", [
    ("Sign in to confirm you're not a bot", "bot_check"),
    ("YouTube flagged this connection (bot check). YouTube jobs are held", "bot_check"),
    ("HTTP 403", "login"),
    ("Video unavailable. This video is private", "login"),
    ("Video unavailable. Not available in your country", "region"),
    ("HTTP 404", "gone"),
    ("HTTP Error 429: Too Many Requests", "rate_limit"),
    ("[Errno 28] No space left on device", "disk_full"),
    ("ERROR: Unsupported URL: https://example.com/404", "unsupported"),
    ("size mismatch: 4040/9000", "damaged"),
    ("HTTP 503 (server unavailable, gave up after 3 retries)", "server"),
    ("HTTP Error 503: Service Unavailable", "server"),
    ("The read operation timed out", "network"),
    ("server returned an HTML page instead of the file (likely a hotlink / login page)", "login"),
    ("ffmpeg exited with code 1", ""),
    ("", ""),
])
def test_failure_code(msg, code):
    assert failure_code(msg) == code
    assert code == "" or code in LABELS


def test_label_only_for_failed_jobs():
    assert failure_label({"status": "done", "error": "HTTP 404"}) == ""
    assert failure_label({"status": "error", "error": "HTTP 404"}) == LABELS["gone"]


def test_label_after_restart_uses_stored_code_or_kind():
    assert failure_label({"status": "error", "fail_code": "gone"}) == LABELS["gone"]
    assert failure_label({"status": "error", "error_kind": "network"}) == LABELS["network"]
    assert failure_label({"status": "error"}) == ""


def test_live_error_beats_stale_stored_code():
    job = {"status": "error", "error": "something odd", "fail_code": "gone"}
    assert failure_label(job) == ""
