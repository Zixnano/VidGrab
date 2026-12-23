"""Shell colors and download thumbnails, so the extension can mirror the app."""
import subprocess
from pathlib import Path
from flask import Blueprint, jsonify, send_file, abort
from settings import STATE, HOME

skin_bp = Blueprint("skin", __name__)
_VIDEO = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv"}
_IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

def shell_colors():
    try:
        from gui_shell import SHELLS
        colors = dict(SHELLS.get(STATE.get("shell_color", "cream"), SHELLS["cream"]))
        colors.update({k: v for k, v in (STATE.get("shell_colors") or {}).items() if v})
        return colors
    except Exception:
        return {}

@skin_bp.route("/thumb/<job_id>", methods=["GET"])
def thumb(job_id):
    from jobs import JOBS
    from gui_common import _path_for
    from engines import find_ffmpeg_dir
    job = JOBS.get(job_id)
    if not job or job.get("status") != "done":
        abort(404)
    src = Path(str(_path_for(job) or ""))
    ext = src.suffix.lower()
    if ext not in _VIDEO | _IMAGE or not src.is_file():
        abort(404)
    out = Path(HOME) / "thumbs" / f"ext_{job_id}.jpg"
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        out.parent.mkdir(parents=True, exist_ok=True)
        folder = find_ffmpeg_dir()
        exe = str(Path(folder) / "ffmpeg") if folder else "ffmpeg"
        for seek in ("1", "0"):
            try:
                subprocess.run([exe, "-y", "-ss", seek, "-i", str(src), "-frames:v", "1",
                                "-vf", "scale=160:-2", str(out)], capture_output=True,
                               timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                break
            if out.exists() and out.stat().st_size:
                break
    if not out.exists():
        abort(404)
    return send_file(out, mimetype="image/jpeg")
