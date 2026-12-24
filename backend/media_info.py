"""Resolution and duration, read with ffprobe off the UI thread and cached."""
import json
import os
import queue
import subprocess
import threading
from pathlib import Path

from engines import find_ffmpeg_dir
from logging_setup import log

VIDEO = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".flv"}
AUDIO = {".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".aac"}
cache, _todo, _worker = {}, queue.Queue(), None


def info(path):
    """(resolution, seconds); ("", 0) until it has been read."""
    global _worker
    if not path or Path(path).suffix.lower() not in VIDEO | AUDIO:
        return "", 0
    if path not in cache:
        cache[path] = ("", 0)
        _todo.put(path)
        if _worker is None:
            _worker = threading.Thread(target=_work, daemon=True)
            _worker.start()
    return cache[path]


def _work():
    while True:
        path = _todo.get()
        try:
            folder = find_ffmpeg_dir()
            probe = str(Path(folder) / "ffprobe.exe") if folder else "ffprobe"
            r = subprocess.run(
                [probe, "-v", "error", "-show_entries", "format=duration:stream=width,height",
                 "-of", "json", path],
                capture_output=True, timeout=30,
                creationflags=0x08000000 if os.name == "nt" else 0)   # no console window
            data = json.loads(r.stdout or b"{}")
            size = next((s for s in data.get("streams", []) if s.get("height")), None)
            seconds = float((data.get("format") or {}).get("duration") or 0)
            res = f"{size['width']}x{size['height']}" if size and Path(path).suffix.lower() in VIDEO else ""
            cache[path] = (res, seconds)
        except Exception as e:
            log(f"media info {path}: {e}")
