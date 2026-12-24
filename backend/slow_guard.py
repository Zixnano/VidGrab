"""The "Abort if slower than" setting (min_speed_kbps).

Pure helper (no Qt, no I/O): a download feeds it its running byte count and
it says when the average rate stayed under the floor for a whole grace
window.
"""

import time


class SlowGuard:
    def __init__(self, min_kbps, grace_sec=30, clock=time.monotonic):
        self.min_kbps = max(0, int(min_kbps or 0))
        self.grace_sec = max(5, int(grace_sec or 30))
        self._clock = clock
        self.reset()

    def reset(self):
        """Forget the current window (start, pause, resume)."""
        self._start = None
        self._bytes = 0

    def too_slow(self, done_bytes):
        if not self.min_kbps:
            return False
        now = self._clock()
        # A smaller count means a new file (yt-dlp: video, then audio).
        if self._start is None or done_bytes < self._bytes:
            self._start, self._bytes = now, done_bytes
            return False
        elapsed = now - self._start
        if elapsed < self.grace_sec:
            return False
        rate = (done_bytes - self._bytes) / elapsed / 1024
        self._start, self._bytes = now, done_bytes
        return rate < self.min_kbps

    def message(self):
        return (f"Too slow: under {self.min_kbps} KB/s for {self.grace_sec}s "
                f"(Settings, \"Abort if slower than\")")


def guard_for(state, speed_limit_kbps=0):
    """SlowGuard from settings. It is off when the user's own speed limit,
    shared across the parallel jobs, could put a job under the floor."""
    floor = int(state.get("min_speed_kbps") or 0)
    limit = int(speed_limit_kbps or 0)
    jobs = max(1, int(state.get("max_concurrent") or 1))
    if limit > 0 and limit / jobs <= floor:
        floor = 0
    return SlowGuard(floor, state.get("min_speed_grace_sec", 30))
