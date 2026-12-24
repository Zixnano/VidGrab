"""Download engines (generic HTTP + yt-dlp), ffmpeg helpers, recording watcher."""
from pathlib import Path
import glob
import os
import re
import requests

# v5: must run before yt_dlp is imported so a staged/override yt-dlp wins.
import ytdlp_update
ytdlp_update.activate()

from yt_dlp import YoutubeDL
from engines import (route_for, DownloadCancelled,
                     _ytdlp_version_check, find_js_runtime,
                     classify_ytdlp_error, set_youtube_cooldown,
                     youtube_cooldown_remaining, _is_youtube_url,
                     find_ffmpeg_dir)
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

import settings
from settings import (STATE, load_settings, save_settings, safe_filename, _unique_path,
                      guess_ext_from_head, stat_for, _dest_for, category_for,
                      effective_speed_limit_kbps, LIMITER, get_shutdown_pending,
                      set_shutdown_pending, detect_type)
from jobs import (start_order_key, JOBS, new_job, save_jobs_snapshot, _fire_new_job_hooks,
                  transition, JobEvent, JobPhase, set_phase, resolve_playlist_dir,
                  repair_status)
from logging_setup import log, LOG_QUEUE
from slow_guard import guard_for
import vg_db


# Keep ffmpeg / Defender from flashing console windows when frozen on Windows.
_CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _try_transition(job, event):
    """transition() for worker threads: an illegal transition (e.g. the API
    already moved the job to stopped/paused while the worker was finishing)
    is logged and returns False instead of raising out of the thread and
    skipping the cleanup after it."""
    try:
        transition(job, event)
        return True
    except ValueError as e:
        log(f"job {job.get('id')}: {e} (ignored)")
        return False


class _RestartFromZero(Exception):
    """Raised inside _run_generic_single when the server answers 416 and the
    .part file is not the whole file: discard it and start over."""


# --- yt-dlp YouTube runtime helpers -----------------------------------------



def scan_file(path):
    if not STATE.get("defender_scan"):
        return
    defender = r"C:\Program Files\Windows Defender\MpCmdRun.exe"
    if not os.path.exists(defender):
        return
    try:
        r = subprocess.run([defender, "-Scan", "-ScanType", "3", "-File", str(path)],
                           capture_output=True, timeout=120,
                           creationflags=_CREATE_NO_WINDOW)
        if r.returncode != 0:
            log(f"Defender flagged {path.name} (rc={r.returncode})")
    except Exception as e:
        log(f"Defender scan failed: {e}")


def maybe_shutdown_if_idle():
    if not STATE.get("auto_shutdown"):
        return
    if any(j["status"] in ("downloading", "queued") for j in list(JOBS.values())):
        return
    if settings.get_shutdown_pending():
        return
    settings.set_shutdown_pending(True)
    log("Queue empty — shutting down in 60s (cancel with `shutdown /a`)")
    os.system("shutdown /s /t 60")


def maybe_extract_archive(job, dest):
    if not STATE.get("auto_extract"):
        return
    if dest.suffix.lower() != ".zip":
        return
    try:
        import zipfile
        out = dest.with_suffix("")
        out.mkdir(exist_ok=True)
        with zipfile.ZipFile(dest) as z:
            out_resolved = out.resolve()
            for member in z.infolist():
                target = (out / member.filename).resolve()
                # zip-slip guard: reject any member whose extracted path
                # would land outside `out` (e.g. "../../etc/passwd").
                if target != out_resolved and out_resolved not in target.parents:
                    log(f"auto-extract: skipped unsafe path in {dest.name}: "
                        f"{member.filename!r}")
                    continue
                z.extract(member, out)
        log(f"extracted {dest.name} → {out.name}/")
    except Exception as e:
        log(f"auto-extract failed for {dest.name}: {e}")


def _playlist_group_pending(job):
    """True while another job from the same playlist batch is still waiting
    or running. Open-folder and the completion sound fire once per batch (on
    the last item), not once per item. Jobs without a playlist_id are never
    grouped."""
    pid = job.get("playlist_id")
    if not pid:
        return False
    for other in list(JOBS.values()):
        if other is job:
            continue
        if (other.get("playlist_id") == pid
                and other.get("status") in ("queued", "downloading", "paused", "held")):
            return True
    return False


def maybe_open_folder(dest):
    if STATE.get("open_folder_on_complete") and dest.exists():
        try:
            os.startfile(str(dest.parent))
        except Exception as e:
            log(f"open folder after download failed: {e}")


def maybe_play_sound():
    if not STATE.get("play_sound_on_complete"):
        return
    try:
        # v5.5: play the selected bundled/custom file (sounds.py logs every
        # step and falls back to MessageBeep, then silence).
        import sounds
        sounds.play_completion_sound()
        return
    except Exception as e:
        log(f"sound: completion sound failed ({e}); trying MessageBeep")
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception as e:
        log(f"sound: MessageBeep failed too ({e}); staying silent")


def record_stat(nbytes):
    # v13: a row in the download_stats table (newest 3600 kept, same bound as
    # the old settings.json list) instead of a growing list inside STATE that
    # every save_settings() rewrote.
    try:
        vg_db.record_stat(time.time(), nbytes)
    except Exception as e:
        log(f"couldn't record download stat: {e}")


# --- unknown-extension repair (2026-11-25) --------------------------------
# yt-dlp's generic extractor names a file it cannot classify "<id>.UNKNOWN_VIDEO"
# (seen on Dropbox links whose URL path carries no file extension), and some
# hosts hand out extensionless names. Windows then shows "UNKNOWN_VIDEO File"
# and nothing opens it. The bytes are normally a perfectly good video, so the
# fix is to look at the CONTENT, name the file correctly, and only then let the
# auto-MP4 step run. It runs for every engine, before any conversion, and never
# touches a file whose extension already looks real. (Confirmed cause of the
# 2026-11-25 898 MB case: a Dropbox /zip_download_get/ folder link, i.e. a ZIP.)
_BAD_EXTS = {"", ".unknown_video", ".unknown", ".unknown_audio", ".unknown_file",
             ".bin", ".tmp", ".temp", ".download", ".crdownload", ".dat"}

_FFPROBE_EXT_MAP = {
    "mov": ".mp4", "matroska": ".mkv", "webm": ".webm", "avi": ".avi",
    "mpegts": ".ts", "flv": ".flv", "asf": ".wmv", "mpeg": ".mpg",
    "ogg": ".ogg", "mp3": ".mp3", "wav": ".wav", "flac": ".flac", "aac": ".aac",
}


def _ext_is_suspect(path):
    """True when the name has no believable extension (empty, a known
    placeholder like .UNKNOWN_VIDEO, or a 'suffix' that is really part of a
    title such as 'Show v1.2 final')."""
    suf = Path(path).suffix.lower()
    if suf in _BAD_EXTS:
        return True
    return re.fullmatch(r"\.[a-z0-9]{1,5}", suf) is None


def _sniff_ext(path):
    """Extension from the file's magic bytes, or '' when not a known media
    container. Reads only the first 64 KB."""
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
    except OSError:
        return ""
    if len(head) < 12:
        return ""
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return ".mov"
        if brand in (b"M4A ", b"M4B "):
            return ".m4a"
        if brand[:2] == b"3g":
            return ".3gp"
        if brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
            return ".heic"   # stills share the MP4 box layout: never ".mp4"
        if brand in (b"avif", b"avis"):
            return ".avif"
        return ".mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm" if b"webm" in head[:200] else ".mkv"
    if head[:4] == b"RIFF":
        if head[8:12] == b"AVI ":
            return ".avi"
        if head[8:12] == b"WAVE":
            return ".wav"
        if head[8:12] == b"WEBP":
            return ".webp"
        return ""
    if head[:3] == b"FLV":
        return ".flv"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[:8] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11":
        return ".wmv"
    if head[:4] == b"\x00\x00\x01\xba":
        return ".mpg"
    if len(head) > 376 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
        return ".ts"
    if head[:4] == b"fLaC":
        return ".flac"
    # Non-media files that land here the same way. Dropbox "download folder"
    # links (/zip_download_get/) are zip archives, not videos.
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        if head[30:38] == b"mimetype" and b"application/epub+zip" in head[:120]:
            return ".epub"
        return ".zip"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return ".7z"
    if head[:6] == b"Rar!\x1a\x07":
        return ".rar"
    if head[:2] == b"\x1f\x8b":
        return ".gz"
    if head[:3] == b"BZh":
        return ".bz2"
    if head[:6] == b"\xfd7zXZ\x00":
        return ".xz"
    if head[:4] == b"\x28\xb5\x2f\xfd":
        return ".zst"
    if head[257:262] == b"ustar":
        return ".tar"
    if head[32769:32774] == b"CD001":
        return ".iso"
    if head[:5] == b"%PDF-":
        return ".pdf"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    if head[:4] == b"wOFF":
        return ".woff"
    if head[:4] == b"wOF2":
        return ".woff2"
    if head[:4] == b"OTTO":
        return ".otf"
    if head[:4] == b"\x00\x01\x00\x00":
        return ".ttf"
    if head[:2] == b"MZ" and b"This program" in head[:256]:
        return ".exe"
    if head[:16] == b"SQLite format 3\x00":
        return ".sqlite"
    if head[:3] == b"ID3" or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
                              and (head[1] & 0x06) != 0):
        return ".mp3"
    return ""


def _sniff_text_ext(path):
    """For files with no binary signature: html / json / xml / txt when the
    first 8 KB is plain text (an HTML error page saved as a video is common)."""
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return ""
    if not head or b"\x00" in head:
        return ""
    try:
        txt = head.decode("utf-8")
    except UnicodeDecodeError:
        try:
            txt = head[:-3].decode("utf-8")      # cut mid-character at 8 KB
        except UnicodeDecodeError:
            return ""
    low = txt.lstrip("\ufeff \t\r\n").lower()
    if low.startswith(("<!doctype html", "<html", "<head", "<body")) or "<html" in low[:500]:
        return ".html"
    if low.startswith("<?xml"):
        return ".xml"
    if low[:1] in ("{", "["):
        return ".json"
    return ".txt"


def _ffprobe_ext_guess(path):
    """Fallback when the magic bytes are not recognised: ask ffprobe."""
    _ffdir = find_ffmpeg_dir()
    ffprobe = str(Path(_ffdir) / "ffprobe.exe") if _ffdir else "ffprobe"
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=format_name",
             "-of", "csv=p=0", str(path)],
            capture_output=True, timeout=30, text=True, errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        first = (r.stdout or "").strip().lower().split(",")[0].strip()
        return _FFPROBE_EXT_MAP.get(first, "")
    except Exception as e:
        log(f"fix-ext: ffprobe guess failed on {Path(path).name}: {e}")
        return ""


def fix_unknown_extension(job, dest):
    """Rename a finished download whose extension is missing or a placeholder
    (.UNKNOWN_VIDEO etc.) to the extension its content really has. Returns the
    (possibly new) path and keeps job['filename'] / job['dest'] in sync.
    Never raises, never deletes, and leaves the file alone if the content is
    not recognised."""
    try:
        dest = Path(dest)
        if not dest.is_file() or dest.stat().st_size == 0:
            return dest
        if not _ext_is_suspect(dest):
            return dest
        ext = _sniff_ext(dest) or _ffprobe_ext_guess(dest) or _sniff_text_ext(dest)
        if not ext and dest.suffix.lower().startswith(".unknown"):
            # Nothing recognised, but ".unknown_video" is a lie either way:
            # ".bin" is honest and never looks like a broken video.
            ext = ".bin"
        if not ext:
            log(f"fix-ext: {dest.name} has an unusual extension and the content "
                f"is not recognised, leaving as-is")
            return dest
        base = dest.stem if dest.suffix.lower() in _BAD_EXTS else dest.name
        target = dest.with_name(base + ext)
        if target.exists():
            target = _unique_path(target)
        dest.rename(target)
        log(f"fix-ext: {dest.name} -> {target.name} (detected {ext} from content)")
        job["filename"] = target.name
        job["dest"] = str(target)
        return target
    except Exception as e:
        log(f"fix-ext: could not repair extension for {dest}: {e}")
        return Path(dest)


AUDIO_ONLY_TARGETS = {"mp3", "flac", "opus", "m4a"}



# v5.6: optional audio enhancement (enhance.py). Guarded so a missing or
# broken module can never stop downloads.
try:
    from enhance import maybe_enhance_audio as _maybe_enhance_audio
except Exception as _enh_exc:
    _maybe_enhance_audio = None
    log(f"enhance module not loaded: {_enh_exc}")


def file_into_category(job, path):
    """A download filed under "Other" whose real type is now known moves to
    that category's folder. Leaves the file where it is if anything is off.
    Returns the (possibly new) path."""
    path = Path(path)
    if job.get("category") != "Other" or job.get("download_playlist"):
        return path
    cat = category_for(path.name)
    if cat == "Other" or not path.is_file():
        return path
    old_name = job.get("filename")
    try:
        job["filename"] = path.name
        # Only move files that sit where "Other" put them.
        if _dest_for(job).parent != path.parent:
            job["filename"] = old_name
            return path
        job["category"] = cat
        target = _dest_for(job)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target = _unique_path(target)
        shutil.move(str(path), str(target))
    except Exception as e:
        job["category"] = "Other"
        job["filename"] = old_name
        log(f"category: could not move {path.name} to {cat}: {e}")
        return path
    job["filename"] = target.name
    job["dest"] = str(target)
    log(f"category: {target.name} moved from Other to {cat}")
    return target


def maybe_convert_target(job, dest):
    """Convert (see _convert_target_only), then run the optional audio
    enhancement. The enhanced copy is written beside the original; dest is
    always the converted original. Enhancement problems never fail the job."""
    dest = _convert_target_only(job, dest)
    if _maybe_enhance_audio is not None and job.get("enhance"):
        try:
            _maybe_enhance_audio(job, dest)
        except Exception as e:
            log(f"enhance: skipped for {Path(dest).name}: {e}")
    return dest


def _convert_target_only(job, dest):
    """Convert a finished direct download to the job's requested target
    format; when no target was requested, fall back to the legacy
    auto-mp4 behavior. Audio-only targets strip the video track."""
    target = (job.get("target_format") or "").lower().lstrip(".")
    if not target:
        return maybe_convert_to_mp4(job, dest)
    if dest.suffix.lower().lstrip(".") == target:
        return dest
    try:
        target_path = dest.with_suffix("." + target)
    except ValueError:
        log(f"target-format convert: invalid target '{target}', skipping")
        return dest
    if target_path.exists():
        # ffmpeg runs with -y: don't overwrite an unrelated existing file.
        target_path = _unique_path(target_path)
    _ffdir = find_ffmpeg_dir()
    ffmpeg = str(Path(_ffdir) / "ffmpeg.exe") if _ffdir else "ffmpeg"
    cmd = [ffmpeg, "-y", "-i", str(dest)]
    if target in AUDIO_ONLY_TARGETS:
        cmd += ["-vn"]
        if target == "mp3":
            cmd += ["-q:a", "0"]
        elif target == "opus":
            cmd += ["-b:a", "192k"]
        elif target == "m4a":
            cmd += ["-b:a", "256k"]
    cmd += [str(target_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600,
                           creationflags=_CREATE_NO_WINDOW)
        if r.returncode == 0 and target_path.exists() and target_path.stat().st_size > 0:
            try:
                dest.unlink()
            except OSError as e:
                log(f"could not delete source {dest.name} after conversion: {e}")
            job["filename"] = target_path.name
            log(f"converted {dest.name} → {target_path.name}")
            return target_path
        err_tail = (r.stderr or b"")[-300:].decode(errors="replace")
        log(f"target-format convert failed for {dest.name} (rc={r.returncode}): {err_tail}")
    except Exception as e:
        log(f"target-format convert failed for {dest.name}: {e}")
    return dest


# Destinations reserved by jobs that have resolved one (lower-cased path ->
# job id). stat_for/_unique_path only see files on disk, so two queued jobs
# with the same name both resolved to the same path and wrote the same .part.
# A reservation is ignored once its job is done, failed or deleted (see
# _prune_reservations), so nothing needs to release it explicitly.
_INFLIGHT_DESTS = {}
_DEST_LOCK = threading.Lock()


def _prune_reservations():
    """Drop reservations whose job is gone or finished. Caller holds _DEST_LOCK."""
    for key, jid in list(_INFLIGHT_DESTS.items()):
        j = JOBS.get(jid)
        if j is None or j.get("status") in ("done", "error"):
            _INFLIGHT_DESTS.pop(key, None)


def _job_dest(job):
    """Registry filename -> on-disk destination, disambiguated against files
    that already exist (two jobs can queue with the same name — e.g. the
    multi-quality checklist's same-resolution double-check) and against
    destinations other in-flight jobs have reserved. Keeps
    job["filename"] in sync with the real file."""
    jid = job.get("id")
    failure = None
    with _DEST_LOCK:
        _prune_reservations()
        # Forget what this job reserved last time: resume/retry re-resolves.
        for key, owner in list(_INFLIGHT_DESTS.items()):
            if owner == jid:
                _INFLIGHT_DESTS.pop(key, None)
        try:
            dest = _unique_path(stat_for(job), set(_INFLIGHT_DESTS))
        except RuntimeError as e:
            failure = e
        else:
            if dest.name != job["filename"]:
                job["filename"] = dest.name
            _INFLIGHT_DESTS[str(dest).lower()] = jid
    if failure is not None:
        # _unique_path gave up (1000 name collisions): fail the job instead of
        # overwriting a file that already exists.
        job["error"] = str(failure)
        _try_transition(job, JobEvent.FAIL)
        log(f"job {jid}: FAILED — {failure}")
        save_jobs_snapshot()
        raise failure
    return dest


# Container names ffprobe reports for real video. PNGs, JPGs, GIFs, and
# other still images report a v:0 stream but their format_name is
# png_pipe / image2 / mjpeg / gif - those are not video and must not be
# converted. Only real video containers pass this list.
_VIDEO_CONTAINER_NAMES = ("mov,", "mp4,", "matroska", "webm", "avi",
                          "mpeg", "mpegts", "flv", "asf", "3gp")

# AVIF/HEIC stills live in an MP4-style container, so the container check
# alone can't tell them from video. Never convert these by extension.
_STILL_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif",
                     ".heic", ".heif", ".bmp", ".ico", ".svg", ".tif", ".tiff"}


def _ffprobe_video_stream(path):
    """True when ffprobe reports a video stream in a real video container.

    The container is checked FIRST on purpose. A PNG reports a v:0 stream
    (it is a single-frame video to ffprobe) but its format_name is
    png_pipe, so a stream-only check wrongly classifies still images as
    video and lets them be wrapped into MP4. This order fixes that.

    Non-media files (.py, .zip, .pdf, .json, .png, .jpg, ...) return
    False and are left untouched. Returns False on any error."""
    _ffdir = find_ffmpeg_dir()
    ffprobe = str(Path(_ffdir) / "ffprobe.exe") if _ffdir else "ffprobe"
    try:
        # Step 1: is this a real video container?
        r = subprocess.run(
            [ffprobe, "-v", "error",
             "-show_entries", "format=format_name", "-of", "csv=p=0",
             str(path)],
            capture_output=True, timeout=30, text=True, errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        fmt = (r.stdout or "").strip().lower()
        if not any(c in fmt for c in _VIDEO_CONTAINER_NAMES):
            return False
        # Step 2: does it actually have a video stream?
        r2 = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0",
             str(path)],
            capture_output=True, timeout=30, text=True, errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        return r2.returncode == 0 and "video" in (r2.stdout or "").lower()
    except Exception as e:
        log(f"auto-mp4: ffprobe failed on {path.name}: {e}")
        return False


def maybe_convert_to_mp4(job, dest):
    """Convert a finished download to MP4 when it is actually a video.

    Content-based decision: ffprobe is asked whether the file has a video
    stream. Extensions are trusted only for the trivial "already .mp4"
    short-circuit. Nothing else in this function depends on the filename,
    so a .py script, a .zip archive, or a .pdf document passes through
    untouched. Never deletes the source until the output is confirmed."""
    if not STATE.get("auto_mp4"):
        return dest
    if dest.suffix.lower() == ".mp4":
        return dest
    if dest.suffix.lower() in _STILL_IMAGE_EXTS:
        return dest
    if not dest.exists() or dest.stat().st_size == 0:
        return dest
    if not _ffprobe_video_stream(dest):
        log(f"auto-mp4: {dest.name} has no video stream, leaving as-is")
        return dest
    _ffdir = find_ffmpeg_dir()
    ffmpeg = str(Path(_ffdir) / "ffmpeg.exe") if _ffdir else "ffmpeg"
    log(f"auto-mp4: ffmpeg={ffmpeg} exists={os.path.exists(ffmpeg)} "
        f"input={dest.name}")
    target = dest.with_suffix(".mp4")
    if target.exists():
        # ffmpeg runs with -y: don't overwrite an unrelated existing .mp4.
        target = _unique_path(target)
    log(f"auto-mp4: output → {target}")
    for args in (
        ["-c", "copy", "-movflags", "+faststart"],
        ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-c:a", "aac"],
    ):
        try:
            r = subprocess.run(
                [ffmpeg, "-y", "-i", str(dest)] + args + [str(target)],
                capture_output=True, timeout=600,
                creationflags=_CREATE_NO_WINDOW,
            )
            # Only trust the conversion if the output exists and is non-zero —
            # a rc=0 run that wrote nothing must not cost us the source file.
            if r.returncode == 0 and target.exists() and target.stat().st_size > 0:
                try:
                    dest.unlink()
                except OSError as e:
                    log(f"could not delete source {dest.name} after conversion: {e}")
                log(f"converted {dest.name} → {target.name}")
                if Path(job["filename"]).suffix.lower() != ".mp4":
                    job["filename"] = target.name
                return target
            err_tail = (r.stderr or b"")[-500:].decode(errors="replace")
            log(f"auto-mp4: ffmpeg rc={r.returncode} for {dest.name} — stderr tail: {err_tail}")
        except Exception as e:
            log(f"ffmpeg pass failed for {dest.name}: {e}")
    # Both passes failed: leave the original file alone. Do NOT delete it.
    log(f"auto-mp4: all passes failed for {dest.name}, keeping original")
    return dest



try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
    _WATCHDOG_OK = True
except ImportError:
    _WATCHDOG_OK = False

    class FileSystemEventHandler:  # fallback base: _RecordingHandler below
        pass  # is defined unconditionally; without this the module
              # NameErrors at import time when watchdog is absent



class _RecordingHandler(FileSystemEventHandler):
    VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}

    def on_created(self, event):
        if event.is_directory:
            return
        p = Path(event.src_path)
        if p.suffix.lower() not in self.VIDEO_EXTS:
            return
        threading.Thread(target=self._import_after_delay,
                         args=(p,), daemon=True).start()

    def _import_after_delay(self, p):
        last = -1
        stable = 0
        for _ in range(60):
            time.sleep(1)
            if not p.exists():
                return
            try:
                size = p.stat().st_size
            except OSError:
                return
            if size == last and size > 0:
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            last = size
        try:
            dest_dir = Path(STATE["output_dir"]) / "Video"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / safe_filename(p.name)
            if dest.exists():
                return
            shutil.copy2(p, dest)
            log(f"auto-imported screen recording: {p.name}")

            # BUGS.md #1 fix: this used to only fire _fire_new_job_hooks
            # with a synthetic dict, so the recording was copied to disk
            # but never registered anywhere (/jobs, GUI table, jobs.json).
            # Mirrors the /upload route's pattern for a file that's
            # already fully written on disk.
            dest = _repair_recording(dest)
            jid = new_job(url=f"watch:///{dest.name}", filename=dest.name,
                          category="Video", job_type="generic", defer=True)
            job = JOBS[jid]
            ok, reason = _probe_recording(dest)
            if not ok:
                transition(job, JobEvent.FAIL)
                job["error"] = f"corrupt recording: {reason}"
                log(f"auto-imported recording is corrupt: {reason}")
                save_jobs_snapshot()
                _fire_new_job_hooks(job)
                return
            transition(job, JobEvent.COMPLETE)
            job["size_total"] = job["size_done"] = dest.stat().st_size
            dest = maybe_convert_to_mp4(job, dest)  # .webm → .mp4 when auto_mp4 is on
            job["completed_ts"] = time.time()
            save_jobs_snapshot()
            _fire_new_job_hooks(job)
        except Exception as e:
            log(f"couldn't import recording {p.name}: {e}")


def start_recording_watcher():
    if not _WATCHDOG_OK:
        log("watchdog not installed — screen-recording auto-import disabled")
        return
    if sys.platform != "win32":
        return
    if not STATE.get("watch_recording_folder", True):
        return
    custom = STATE.get("recording_watch_dirs")
    if custom:
        candidates = [Path(x) for x in custom]
    else:
        candidates = [
            Path.home() / "Videos" / "Captures",
            Path.home() / "Videos",
            Path.home() / "Videos" / "Screen Recordings",
        ]
    seen = set()
    observer = Observer()
    for folder in candidates:
        if folder.exists() and str(folder) not in seen:
            observer.schedule(_RecordingHandler(), str(folder), recursive=False)
            seen.add(str(folder))
            log(f"watching for screen recordings: {folder}")
    if seen:
        observer.daemon = True
        observer.start()


# ---------------------------------------------------------------- generic downloader ------


SEGMENT_THRESHOLD = 1 * 1024 * 1024
SEGMENT_COUNT = 8
_segment_lock = threading.Lock()


# --- pawchive.pw 403: headers across redirects (2026-11-10) ---------------
# Checked against the installed requests (2.31.0) and a local two-host
# redirect server before writing this. The earlier diagnosis that prompted
# this fix was wrong in three places, and the fix below corrects those:
#
# 1. requests does NOT drop Referer on a cross-host redirect. In
#    SessionRedirectMixin.resolve_redirects only Cookie is popped (and
#    Authorization, on a host change). Referer, User-Agent and Accept all
#    survive. Tested: Referer sent to 127.0.0.1:8765 arrived intact at
#    localhost:8766 after a 302.
# 2. The header requests DOES drop is Cookie -- and the proposed fix kept
#    the old cookie code byte-for-byte, so it could not fix a cookie-loss
#    403. The session jar only re-sends cookies to the SAME host, so a
#    redirect pawchive.pw -> n2.pawchive.pw -> a CDN host loses them.
#    _RedirectSafeSession below re-injects the job Cookie on every hop,
#    but only to a host in the same site family as the original file host
#    (same host, or a parent/child subdomain -- the same rule the
#    extension uses in sameSiteFamily). Cookies are never sent to an
#    unrelated third-party host.
# 3. Accept is NOT missing: requests already sends "Accept: */*".
#    Accept-Language is genuinely absent, and a Chrome-like Accept is
#    closer to a browser, so those two are added as session defaults.
#    Deliberately NOT added: Origin (Chrome does not send Origin on a
#    plain GET navigation/download -- inventing one, let alone falling
#    back to the target's own origin, is fabricated, not browser-like),
#    a hardcoded "Sec-Fetch-Site: same-origin" (pawchive.pw page ->
#    n2.pawchive.pw file is same-SITE but cross-ORIGIN, so that value
#    would be false -- it is computed from the Referer instead), and an
#    "Accept-Encoding: gzip, deflate, br" override (requests already
#    advertises br when brotli is installed, and hardcoding it on a
#    runtime without brotli would ask for a body it cannot decode).
# 4. The proposed fix only touched _generic_session, which is only used
#    by the single-stream path. Files >= 1 MB go through run_generic ->
#    _probe_ranges (plain requests.head) and run_generic_segmented ->
#    _open_segment (plain requests.get), neither of which used a session
#    at all. Both now go through _generic_session too.


def _same_site_family(a, b):
    """Same host, or one is a subdomain of the other (pawchive.pw and
    n2.pawchive.pw are one family; pawchive.pw and example.com are not).
    Mirrors the extension's sameSiteFamily()."""
    a = (a or "").lower()
    b = (b or "").lower()
    if not a or not b:
        return False
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def _origin_tuple(url):
    """(scheme, host, port) with the scheme default port filled in, so
    http://host and http://host:80 compare equal."""
    try:
        u = urlparse(url or "")
    except ValueError:
        return ("", "", None)
    port = u.port
    if port is None:
        port = {"http": 80, "https": 443}.get((u.scheme or "").lower())
    return ((u.scheme or "").lower(), (u.hostname or "").lower(), port)


def _sec_fetch_site(referer, url):
    """Chrome's Sec-Fetch-Site for a navigation started from `referer` to
    `url`: same-origin / same-site / cross-site, or "none" with no
    referer. Computed, never hardcoded."""
    if not referer:
        return "none"
    if _origin_tuple(referer) == _origin_tuple(url):
        return "same-origin"
    ru = urlparse(referer)
    tu = urlparse(url)
    if _same_site_family(ru.hostname, tu.hostname):
        return "same-site"
    return "cross-site"


def _merge_cookie_header(existing, stored):
    """Combine two Cookie headers: pairs already present (e.g. fresh
    Set-Cookie values from a redirect hop, via the jar) win on a name
    clash; pairs only in `stored` (the extension's job cookie) fill in."""
    merged = {}
    for header in (stored, existing):
        for pair in (header or "").split(";"):
            name, sep, value = pair.strip().partition("=")
            if sep and name and name not in merged:
                merged[name] = value
    # `existing` was parsed second, so re-apply it last to win clashes.
    for pair in (existing or "").split(";"):
        name, sep, value = pair.strip().partition("=")
        if sep and name:
            merged[name] = value
    return "; ".join(f"{k}={v}" for k, v in merged.items())


# Binary extensions whose payload must never be an HTML page. If the
# server answers one of these with Content-Type: text/html, that is a
# hotlink / login / error page (some protections return 200 with HTML),
# not the file -- fail the job instead of saving HTML as a .rar.
_BINARY_EXTS = {
    ".rar", ".zip", ".7z", ".tar", ".gz", ".bz2", ".xz", ".mp4", ".mkv",
    ".webm", ".mov", ".avi", ".mp3", ".flac", ".ogg", ".png", ".jpg",
    ".jpeg", ".gif", ".webp", ".pdf", ".exe", ".msi", ".bin", ".dmg",
    ".iso",
}


def _html_body_for_binary(content_type, suffix):
    return ("text/html" in (content_type or "").lower()
            and (suffix or "").lower() in _BINARY_EXTS)


class _RedirectSafeSession(requests.Session):
    """Session that re-applies the job's headers on every redirect hop.

    requests' own redirect handling keeps Referer/User-Agent/Accept but
    pops Cookie (see resolve_redirects). send() runs for the first
    request AND for every redirect hop, after that pop, so this is the
    one place the Cookie can be restored. It is restored only when the
    hop's host is in the same site family as the original file host.
    Non-secret headers (Referer, User-Agent, Accept, ...) are re-applied
    if a hop ever loses one. Range is per-request and is never stored
    here, so a resume Range is not leaked onto a redirect target."""

    def send(self, request, **kwargs):
        headers = getattr(self, "_vg_headers", None)
        if headers:
            for k, v in headers.items():
                if k not in request.headers:
                    request.headers[k] = v
        cookie = getattr(self, "_vg_cookie", "")
        origin_host = getattr(self, "_vg_origin_host", "")
        if cookie and origin_host:
            try:
                target_host = urlparse(request.url).hostname or ""
            except ValueError:
                target_host = ""
            if target_host and _same_site_family(target_host, origin_host):
                merged = _merge_cookie_header(
                    request.headers.get("Cookie"), cookie)
                if merged:
                    request.headers["Cookie"] = merged
        return super().send(request, **kwargs)


def _probe_ranges(url, headers):
    try:
        sess = _generic_session(url, headers)
        try:
            h = sess.head(url, allow_redirects=True,
                          timeout=STATE["connection_timeout"],
                          proxies=settings.proxies_for(url))
            size = int(h.headers.get("Content-Length", 0))
            ranges = "bytes" in h.headers.get("Accept-Ranges", "").lower()
            return size, ranges
        finally:
            sess.close()
    except Exception:
        return 0, False


class _SegAbort(Exception):
    """Segment fetch abandoned (stop/pause/sibling failure) while backing off."""


_SEG_RETRY_BACKOFF = (2, 5, 12)   # seconds before retry 1, 2, 3


def _open_segment(job, url, idx, h, cancel, sess=None):
    """GET one segment, treating HTTP 503 like 429: back off and retry up to
    3 times (honouring Retry-After, capped at 60s). Any other status is
    returned for the caller to judge. `sess` is the caller's
    _generic_session (so Referer/Cookie survive redirects); without one
    it falls back to a plain requests.get, as before."""
    attempt = 0
    while True:
        if sess is not None:
            r = sess.get(url, headers=h, stream=True,
                         timeout=STATE["connection_timeout"],
                         proxies=settings.proxies_for(url))
        else:
            r = requests.get(url, headers=h, stream=True,
                             timeout=STATE["connection_timeout"],
                             proxies=settings.proxies_for(url))
        if r.status_code not in (429, 503):
            return r
        retry_after = r.headers.get("Retry-After", "")
        code = r.status_code
        r.close()
        if attempt >= len(_SEG_RETRY_BACKOFF):
            raise RuntimeError(f"segment {idx} got HTTP {code} after "
                               f"{len(_SEG_RETRY_BACKOFF)} retries")
        delay = _SEG_RETRY_BACKOFF[attempt]
        if retry_after.isdigit():
            delay = max(delay, min(int(retry_after), 60))
        attempt += 1
        log(f"job {job.get('id')}: segment {idx} HTTP {code}, "
            f"retry {attempt}/{len(_SEG_RETRY_BACKOFF)} in {delay}s")
        end_at = time.time() + delay
        while time.time() < end_at:
            if ((cancel is not None and cancel.is_set())
                    or job["stop_evt"].is_set() or job["pause_evt"].is_set()):
                raise _SegAbort()
            time.sleep(0.25)


def _download_segment(job, url, idx, start, end, headers, part_path, cancel=None,
                      guard=None):
    h = dict(headers)
    h["Range"] = f"bytes={start}-{end}"
    # One session per segment thread (sessions are not shared across
    # threads): this is what carries Referer/Cookie across redirects here
    # -- the old plain requests.get dropped Cookie on every redirect hop.
    # Range stays per-request, so it is left out of the session headers.
    sess = _generic_session(
        url, {k: v for k, v in headers.items() if k.lower() != "range"})
    try:
        # `cancel` is shared by all segments of one job: the first failure
        # sets it so the others stop instead of downloading to the end.
        if cancel is not None and cancel.is_set():
            return
        with _open_segment(job, url, idx, h, cancel, sess) as r:
            if r.status_code == 200:
                # Server ignored the Range header and returned the whole
                # file. This happens on CDNs whose edge nodes disagree about
                # Range support — the same URL works via curl, but a
                # particular node here answers 200 instead of 206. Not a
                # failure: set a flag so run_generic_segmented can fall
                # back to single-stream, then abort this segment.
                job["_segments_range_fail"] = True
                if cancel is not None:
                    cancel.set()
                return
            if r.status_code in (403, 416):
                # 416: the size from the HEAD probe was larger than the real
                # file, so this segment starts past the end. 403: the host
                # refuses parallel/ranged connections (common on book and
                # file-locker sites). Neither means the file can't be had:
                # fall back to one plain stream, same as the 200 case above.
                log(f"job {job.get('id')}: segment {idx} got HTTP {r.status_code}, "
                    f"will retry as single-stream")
                job["_segments_range_fail"] = True
                if cancel is not None:
                    cancel.set()
                return
            if r.status_code != 206:
                _log_http_failure(job.get("id"), r, f"segment {idx} GET")
                raise RuntimeError(f"segment {idx} got HTTP {r.status_code}, expected 206")
            if _html_body_for_binary(
                    r.headers.get("Content-Type"),
                    Path(job.get("filename") or "").suffix):
                raise RuntimeError(
                    f"segment {idx} got an HTML page instead of the file "
                    f"(likely a hotlink / login page, Content-Type: "
                    f"{r.headers.get('Content-Type')})")
            # Byte counts are folded into job["size_done"] at most every
            # 250 ms per segment (and once more on exit) instead of per
            # 64 KB chunk: the lock and the shared dict were hit thousands of
            # times a second across segments, which stuttered the UI.
            pending = 0
            last_flush = time.monotonic()
            try:
                with open(part_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if cancel is not None and cancel.is_set():
                            return
                        if job["stop_evt"].is_set():
                            return
                        if job["pause_evt"].is_set():
                            return
                        if not chunk:
                            continue
                        f.write(chunk)
                        LIMITER.consume(len(chunk))
                        pending += len(chunk)
                        now = time.monotonic()
                        if now - last_flush >= 0.25:
                            with _segment_lock:
                                job["size_done"] += pending
                            pending = 0
                            last_flush = now
                            if guard is not None:
                                with _segment_lock:
                                    slow = guard.too_slow(job["size_done"])
                                if slow:
                                    job["error"] = guard.message()
                                    if cancel is not None:
                                        cancel.set()
                                    return
            finally:
                if pending:
                    with _segment_lock:
                        job["size_done"] += pending
    except _SegAbort:
        return
    except Exception as e:
        job["error"] = str(e)
        if cancel is not None:
            cancel.set()
        raise
    finally:
        sess.close()


def _generic_headers(job):
    headers = {}
    if job.get("referer"):
        headers["Referer"] = job["referer"]
    if job.get("cookie"):
        headers["Cookie"] = job["cookie"]
    if job.get("user_agent"):
        headers["User-Agent"] = job["user_agent"]
    return headers


def run_generic_segmented(job_id, probe=None):
    """`probe` is an optional (size, ranges_ok) tuple from a caller that has
    already HEADed the URL (run_generic), so it is not probed twice."""
    job = JOBS[job_id]
    dest = _job_dest(job)
    headers = _generic_headers(job)

    total, ranges_ok = probe if probe is not None else _probe_ranges(job["url"], headers)
    if not ranges_ok or total < SEGMENT_THRESHOLD:
        return _run_generic_single(job_id)

    seg_size = total // SEGMENT_COUNT
    parts = []
    threads = []
    cancel = threading.Event()
    job.pop("_segments_range_fail", None)
    job["size_total"] = total
    job["size_done"] = 0
    transition(job, JobEvent.START)
    guard = guard_for(STATE, effective_speed_limit_kbps())
    guard.too_slow(0)   # start the window before the first chunk
    for i in range(SEGMENT_COUNT):
        start = i * seg_size
        end = total - 1 if i == SEGMENT_COUNT - 1 else start + seg_size - 1
        part = dest.with_suffix(dest.suffix + f".part{i}")
        parts.append(part)
        t = threading.Thread(target=_download_segment,
                             args=(job, job["url"], i, start, end, headers, part, cancel, guard),
                             daemon=True)
        threads.append(t)
        t.start()
    for t in threads:
        t.join()
    if job["stop_evt"].is_set():
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        _try_transition(job, JobEvent.STOP)
        log(f"job {job_id}: stopped")
        save_jobs_snapshot()
        return
    # Server refused Range support mid-flight: fall back to single-stream.
    # Must be checked BEFORE the job["error"] branch below so the flag
    # case doesn't also trip the generic error path.
    if job.pop("_segments_range_fail", False):
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        log(f"job {job_id}: server ignored Range on a segment, "
            f"falling back to single-stream download")
        return _run_generic_single(job_id)
    if job.get("error"):
        _try_transition(job, JobEvent.FAIL)
        log(f"job {job_id}: FAILED (segmented) — {job['error']}")
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        return
    if job["pause_evt"].is_set():
        # Segments can't pause mid-flight without corrupting the merge —
        # drop the partial parts and let Resume restart the download cleanly.
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        _try_transition(job, JobEvent.PAUSE)
        job["size_done"] = 0
        log(f"job {job_id}: paused (segmented downloads restart on resume)")
        save_jobs_snapshot()
        return
    # Merge into a side file and swap it in: a crash or full disk mid-merge
    # used to leave a truncated file at the final name and no parts. The
    # parts are only deleted once the merged file is safely in place.
    merge_path = dest.with_suffix(dest.suffix + ".merge")
    try:
        with open(merge_path, "wb") as out:
            for p in parts:
                with open(p, "rb") as inp:
                    shutil.copyfileobj(inp, out)
        os.replace(merge_path, dest)
    except Exception as e:
        # Segments always restart from byte 0, so the parts are no use to a
        # retry: free their disk space along with the half-written merge.
        for p in [merge_path] + parts:
            try:
                p.unlink()
            except OSError as exc:
                log(f"job {job_id}: could not delete {p.name} after failed merge: {exc}")
        job["error"] = f"merge failed: {e}"
        _try_transition(job, JobEvent.FAIL)
        log(f"job {job_id}: FAILED (merge) — {e}")
        save_jobs_snapshot()
        return
    for p in parts:
        try:
            p.unlink()
        except OSError as e:
            log(f"job {job_id}: could not delete segment {p.name}: {e}")
    # Many CDNs misreport Content-Length — warn, don't fail.
    actual = dest.stat().st_size
    if total and actual < total - 1:
        log(f"job {job_id}: WARNING — size mismatch (got {actual}, expected {total})")
        job["error"] = f"size mismatch: {actual}/{total}"
    dest = maybe_convert_target(job, dest)
    job["dest"] = str(dest)
    if not _try_transition(job, JobEvent.COMPLETE):
        # Paused/stopped while merging or converting: the job is not done, so
        # skip the completion side effects (stats, open folder, sound, shutdown).
        save_jobs_snapshot()
        return
    job["completed_ts"] = time.time()
    job["speed"] = ""
    record_stat(job["size_done"])
    log(f"job {job_id}: complete ✓ ({dest.name}, {SEGMENT_COUNT}x)")
    scan_file(dest)
    maybe_extract_archive(job, dest)
    maybe_open_folder(dest)
    maybe_play_sound()
    maybe_shutdown_if_idle()
    save_jobs_snapshot()


def run_generic(job_id):
    job = JOBS[job_id]
    dest = _job_dest(job)
    part = dest.with_suffix(dest.suffix + ".part")
    existing = part.stat().st_size if part.exists() else 0
    # Multi-connection segmented download only makes sense from byte 0 —
    # a resumed .part file always continues single-stream with a Range header.
    if existing == 0:
        try:
            total, ok = _probe_ranges(job["url"], _generic_headers(job))
            if ok and total >= SEGMENT_THRESHOLD:
                return run_generic_segmented(job_id, probe=(total, ok))
        except Exception as e:
            log(f"job {job_id}: segmented probe failed, using single stream: {e}")
    return _run_generic_single(job_id)


def _finalize_single(job_id, job, part, dest):
    """Move the finished .part into place and run the completion steps.
    Shared by the normal path and the 416 "already complete" path."""
    try:
        os.replace(part, dest)
    except OSError:
        # Per-category overrides can point at a different drive,
        # where os.replace fails across filesystems.
        import shutil as _sh
        _sh.move(str(part), str(dest))
    # Many CDNs misreport Content-Length — warn, don't fail.
    actual = dest.stat().st_size
    if job["size_total"] and actual < job["size_total"] - 1:
        log(f"job {job_id}: WARNING — size mismatch (got {actual}, "
            f"expected {job['size_total']})")
        job["error"] = f"size mismatch: {actual}/{job['size_total']}"
    dest = fix_unknown_extension(job, dest)
    dest = maybe_convert_target(job, dest)
    dest = file_into_category(job, dest)
    if not _try_transition(job, JobEvent.COMPLETE):
        # Paused/stopped while converting: not done, so no completion side effects.
        return
    job["completed_ts"] = time.time()
    job["speed"] = ""
    record_stat(job["size_done"])
    log(f"job {job_id}: complete ✓ ({dest.name})")
    scan_file(dest)
    maybe_extract_archive(job, dest)
    maybe_open_folder(dest)
    maybe_play_sound()
    maybe_shutdown_if_idle()


# Single-stream GET: HTTP 503 is usually a host rate-limiting or warming up
# (pawchive.pw), so it gets a short fixed retry before the job is failed.
# (The segmented path has its own backoff in _open_segment.)
_SINGLE_503_RETRIES = 3     # retries after the first attempt
_SINGLE_503_WAIT_S = 5      # seconds between attempts


def _generic_session(url, headers):
    """_RedirectSafeSession carrying the job's Referer / User-Agent / Cookie.

    Browser-like defaults (Accept, Accept-Language, Sec-Fetch-*) are set
    on the session so they survive every redirect hop; the job's own
    headers (set below) win over these when both are present. No Origin
    is sent: Chrome does not send Origin on a plain GET download, and a
    fallback Origin of the target's own host would be fabricated.
    Accept-Encoding is left to requests (it already advertises br when
    brotli is installed).

    A raw Cookie header is the exception to "session headers survive":
    requests pops Cookie on any redirect, so the cookies go into the
    session's jar instead, scoped to the original host (same-host
    redirects keep them that way), AND are re-injected by
    _RedirectSafeSession.send() on cross-host hops to the same site
    family (e.g. pawchive.pw -> n2.pawchive.pw). They are never sent to
    an unrelated host. Range is per request, so it is left out here."""
    sess = _RedirectSafeSession()

    # Browser-like defaults; the job's own headers (set below) win over
    # these when both are present.
    sess.headers.update({
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                   "image/avif,image/webp,image/apng,*/*;q=0.8"),
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": _sec_fetch_site(headers.get("Referer", ""), url),
        "Sec-Fetch-User": "?1",
    })

    for k, v in headers.items():
        if k.lower() not in ("cookie", "range"):
            sess.headers[k] = v
    # Snapshot for _RedirectSafeSession.send(): re-apply any of these a
    # redirect hop loses. Cookie is handled separately (see below).
    sess._vg_headers = {k: v for k, v in sess.headers.items()
                        if k.lower() != "cookie"}

    cookie = headers.get("Cookie")
    sess._vg_cookie = cookie or ""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        host = ""
    sess._vg_origin_host = host
    if cookie:
        if host:
            for pair in cookie.split(";"):
                name, sep, value = pair.strip().partition("=")
                if sep and name:
                    sess.cookies.set(name, value, domain=host, path="/")
    return sess


def _open_generic_single(job_id, job, sess, url, range_headers):
    """GET `url` on `sess`, retrying HTTP 503 up to _SINGLE_503_RETRIES times
    with _SINGLE_503_WAIT_S seconds between attempts. Returns the open
    response (the caller closes it); after the last retry that is the 503
    itself, for the caller to fail the job. Returns None when Stop or Pause
    arrived during a wait (the job is already transitioned and logged)."""
    attempt = 0
    while True:
        r = sess.get(url, headers=range_headers, stream=True,
                     timeout=STATE["connection_timeout"],
                     proxies=settings.proxies_for(url))
        if r.status_code != 503 or attempt >= _SINGLE_503_RETRIES:
            return r
        r.close()
        attempt += 1
        log(f"job {job_id}: HTTP 503, retry {attempt}/{_SINGLE_503_RETRIES} "
            f"in {_SINGLE_503_WAIT_S}s")
        end_at = time.time() + _SINGLE_503_WAIT_S
        while time.time() < end_at:
            if job["stop_evt"].is_set():
                _try_transition(job, JobEvent.STOP)
                log(f"job {job_id}: stopped")
                return None
            if job["pause_evt"].is_set():
                _try_transition(job, JobEvent.PAUSE)
                log(f"job {job_id}: paused")
                return None
            time.sleep(0.25)


def _log_http_failure(job_id, r, what="request"):
    """Log why a download got a non-success answer (403, 5xx, HTML page, ...):
    redirect chain, the response headers that identify a CDN / bot wall, the
    first bytes of the body, and the request headers that were sent. Cookie
    VALUES are never logged, only their names. Never raises."""
    try:
        chain = " -> ".join(f"{h.status_code} {urlparse(h.url).hostname}"
                            for h in r.history) or "none"
        sent = r.request.headers
        cookie_names = sorted({p.split("=")[0].strip()
                               for p in (sent.get("Cookie") or "").split(";")
                               if p.strip()})
        sent_keep = ("Referer", "User-Agent", "Accept", "Accept-Language",
                     "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site",
                     "Sec-Fetch-User", "Range")
        sent_txt = {k: sent.get(k) for k in sent_keep if sent.get(k)}
        keep = ("Server", "CF-RAY", "CF-Mitigated", "Content-Type",
                "Content-Length", "Location", "Retry-After", "WWW-Authenticate",
                "X-Cache", "Via")
        got = {k: r.headers.get(k) for k in keep if r.headers.get(k)}
        raw_headers = getattr(r.raw, "headers", None)
        set_names = sorted({c.split("=")[0].strip()
                            for c in (raw_headers.getlist("Set-Cookie")
                                      if hasattr(raw_headers, "getlist") else [])})
        try:
            body = next(r.iter_content(300), b"")
            body = " ".join(body.decode("utf-8", "replace").split())[:200]
        except Exception:
            body = "(unreadable)"
        log(f"job {job_id}: {what} failed: HTTP {r.status_code} from "
            f"{urlparse(r.url).hostname} (redirects: {chain})")
        log(f"job {job_id}: sent {sent_txt} cookies={cookie_names}")
        log(f"job {job_id}: got {got} set-cookie={set_names} body={body!r}")
    except Exception as e:
        log(f"job {job_id}: could not describe the failure ({e})")


def _run_generic_single(job_id):
    job = JOBS[job_id]
    dest = _job_dest(job)
    part = dest.with_suffix(dest.suffix + ".part")
    headers = _generic_headers(job)

    existing = part.stat().st_size if part.exists() else 0
    if existing:
        headers["Range"] = f"bytes={existing}-"

    sess = _generic_session(job["url"], headers)
    range_headers = {"Range": headers["Range"]} if "Range" in headers else None
    try:
        r = _open_generic_single(job_id, job, sess, job["url"], range_headers)
        if r is None:
            return
        with r:
            if r.status_code == 416 and existing:
                # Range not satisfiable. "Content-Range: bytes */N" tells the
                # real size: when the .part already has N bytes the download
                # was finished, so complete it; otherwise it is stale or too
                # big, so throw it away and start from 0.
                m = re.match(r"\s*bytes\s+\*/(\d+)", r.headers.get("Content-Range") or "")
                if m and int(m.group(1)) == existing:
                    log(f"job {job_id}: HTTP 416, .part is already complete")
                    job["size_total"] = job["size_done"] = existing
                    _finalize_single(job_id, job, part, dest)
                    return
                log(f"job {job_id}: HTTP 416, discarding stale .part and restarting")
                raise _RestartFromZero()
            if r.status_code not in (200, 206):
                _try_transition(job, JobEvent.FAIL)
                job["error"] = f"HTTP {r.status_code}"
                if r.status_code == 503:
                    job["error"] += (f" (server unavailable, gave up after "
                                     f"{_SINGLE_503_RETRIES} retries)")
                log(f"job {job_id}: server returned {r.status_code}")
                _log_http_failure(job_id, r, "single-stream GET")
                return
            if _html_body_for_binary(r.headers.get("Content-Type"), dest.suffix):
                _try_transition(job, JobEvent.FAIL)
                job["error"] = (
                    "server returned an HTML page instead of the file "
                    "(likely a hotlink / login page, Content-Type: "
                    f"{r.headers.get('Content-Type')})")
                log(f"job {job_id}: server returned HTML for {dest.name}, "
                    f"not the file -- failing instead of saving it as "
                    f"{dest.suffix}")
                return
            if r.status_code == 200 and existing:
                log(f"job {job_id}: server ignored Range, restarting from 0")
                existing = 0
            total = int(r.headers.get("Content-Length", 0)) + existing
            job["size_total"] = total
            job["size_done"] = existing
            mode = "ab" if existing else "wb"
            last_report = time.time()
            last_bytes = existing
            guard = guard_for(STATE, effective_speed_limit_kbps())
            guard.too_slow(existing)   # start the window before the first chunk
            with open(part, mode) as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if job["stop_evt"].is_set():
                        _try_transition(job, JobEvent.STOP)
                        log(f"job {job_id}: stopped")
                        return
                    if job["pause_evt"].is_set():
                        _try_transition(job, JobEvent.PAUSE)
                        log(f"job {job_id}: paused")
                        return
                    if not chunk:
                        continue
                    f.write(chunk)
                    LIMITER.consume(len(chunk))
                    job["size_done"] += len(chunk)
                    now = time.time()
                    if now - last_report >= 1:
                        rate = (job["size_done"] - last_bytes) / (now - last_report)
                        job["speed"] = f"{rate/1024:.0f} KB/s"
                        last_report, last_bytes = now, job["size_done"]
                        if guard.too_slow(job["size_done"]):
                            raise RuntimeError(guard.message())
            # Short body: this size came from the SAME GET (not a HEAD probe), so
            # fewer bytes than Content-Length is a truncated download. Fail it
            # (the .part stays, so Resume continues) instead of marking it done.
            part_size = part.stat().st_size
            if (r.headers.get("Content-Length") is not None and job["size_total"]
                    and part_size < job["size_total"] - 1):
                job["size_done"] = part_size
                job["error"] = (f"size mismatch: {part_size}/{job['size_total']} "
                                f"(incomplete download)")
                _try_transition(job, JobEvent.FAIL)
                log(f"job {job_id}: FAILED — short download (got {part_size}, "
                    f"expected {job['size_total']})")
                return
            _finalize_single(job_id, job, part, dest)
    except _RestartFromZero:
        try:
            part.unlink()
        except OSError:
            pass
        return _run_generic_single(job_id)
    except Exception as e:
        _try_transition(job, JobEvent.FAIL)
        job["error"] = str(e)
        # Show what actually landed on disk instead of 0 B for a failed row.
        try:
            if part.exists():
                job["size_done"] = part.stat().st_size
        except OSError:
            pass
        log(f"job {job_id}: FAILED — {e}")
    finally:
        sess.close()
        save_jobs_snapshot()



def run_ytdlp(job_id):
    """Thin orchestrator: routes through the engine interface (Session 7)."""
    job = JOBS[job_id]
    headers = {}
    if job.get("referer"):
        headers["Referer"] = job["referer"]
    if job.get("cookie"):
        headers["Cookie"] = job["cookie"]
    if job.get("user_agent"):
        headers["User-Agent"] = job["user_agent"]
    dest = _job_dest(job)

    _last_ui = [0.0]
    guard = guard_for(STATE, effective_speed_limit_kbps())

    def progress_cb(d):
        while job["pause_evt"].is_set():
            transition(job, JobEvent.PAUSE)
            if job["stop_evt"].is_set():
                raise DownloadCancelled()
            guard.reset()   # paused time does not count as slow
            time.sleep(0.5)
        if job["stop_evt"].is_set():
            raise DownloadCancelled()
        if d["status"] == "downloading":
            # Throttle: yt-dlp fires this many times a second; the UI only
            # needs a fresh number every 250 ms. Pause/stop checks above
            # still run on every call.
            _now = time.monotonic()
            if _now - _last_ui[0] < 0.25:
                return
            _last_ui[0] = _now
            transition(job, JobEvent.START)
            job["size_total"] = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            job["size_done"] = d.get("downloaded_bytes", 0)
            job["speed"] = f"{(d.get('speed') or 0)/1024:.0f} KB/s"
            if guard.too_slow(job["size_done"]):
                raise RuntimeError(guard.message())
        elif d["status"] == "finished":
            job["speed"] = ""

    def cancel_check():
        # Lets a Stop/Delete abort the YouTube pacing wait.
        if job["stop_evt"].is_set():
            raise DownloadCancelled()

    from engines import route_for
    engine = route_for(job["url"])[0]
    opts = {"headers": headers,
            "job_id": job_id,
            "cancel_check": cancel_check,
            "use_title": bool(job.get("auto_name")) and not job.get("download_playlist"),
            "no_archive": bool(job.get("no_archive")),
            "download_playlist": job.get("download_playlist", False),
            "playlist_item": bool(job.get("playlist_id")),
            "target_format": (job.get("target_format") or "").lower(),
            "speed_limit_kbps": effective_speed_limit_kbps()}
    transition(job, JobEvent.START)
    try:
        real = engine.download(job["url"], job.get("format_id"), dest, opts, progress_cb)
    except DownloadCancelled:
        _try_transition(job, JobEvent.STOP)
        log(f"job {job_id}: stopped")
        save_jobs_snapshot()
        return
    except Exception as e:
        # Fall-through: if yt-dlp has no extractor for this URL, don't
        # fail the job — hand it to the generic HTTP engine instead.
        # Almost any URL that returns bytes can be fetched that way.
        raw = str(e)
        low = raw.lower()
        is_unsupported = (
            "unsupported url" in low
            or "no suitable extractor" in low
            or "extractor_error" in low
        )
        # Only fall through when the URL itself looks like a file fetch,
        # not when yt-dlp failed on a real media site (e.g. a private
        # YouTube video) — a generic retry would just 403 there.
        if is_unsupported and detect_type(job["url"]) == "generic":
            log(f"job {job_id}: yt-dlp has no extractor, falling through "
                f"to generic HTTP ({raw[:120]})")
            # A Stop that arrived while yt-dlp was failing must win: clearing
            # stop_evt below would silently throw it away.
            if job["stop_evt"].is_set():
                _try_transition(job, JobEvent.STOP)
                log(f"job {job_id}: stopped")
                save_jobs_snapshot()
                return
            # Reset state: engine.download may have touched counters.
            job["error_kind"] = None
            job["error"] = None
            transition(job, JobEvent.FAIL)  # move out of downloading cleanly
            try:
                transition(job, JobEvent.RESUME)  # -> queued
            except ValueError:
                # If FAIL->RESUME isn't legal from this state, force-requeue.
                repair_status(job, "queued")
            job["type"] = "generic"
            # run_generic expects a DOWNLOADING job (start_job_thread normally
            # does this). Without it the final COMPLETE transition is illegal
            # from queued and the file would be fetched again by the dispatcher.
            job["pause_evt"].clear()
            job["stop_evt"].clear()
            transition(job, JobEvent.START)
            # Generic single-shot downloader runs synchronously here.
            run_generic(job_id)
            return
        _handle_ytdlp_failure(job_id, job, e)
        return
    try:
        # Record where yt-dlp really put the file (post_hooks path) so Open
        # Folder / Open File point at it even when the name differs from the
        # registry filename.
        job["dest"] = str(real)
        job["filename"] = real.name
        # yt-dlp names unclassifiable files "<id>.UNKNOWN_VIDEO": give the file
        # its real extension (from its content) BEFORE any conversion.
        real = fix_unknown_extension(job, real)
        # maybe_convert_target falls back to auto-mp4 when the job has no
        # explicit target, and honors target_format even when auto_mp4 is off.
        real = maybe_convert_target(job, real)
        real = file_into_category(job, real)
        job["dest"] = str(real)
        job["filename"] = real.name
        job["size_total"] = job["size_done"] = real.stat().st_size
    except Exception as e:
        log(f"job {job_id}: post-download filename fixup failed: {e}")
    # Second chance: file downloaded fine but the fixup above threw
    # (bad path from the engine, transient stat failure, conversion glitch).
    # Re-stat from disk so the row doesn't display "0 B" and empty bar.
    # _dest_for (not stat_for): stat_for renames job["filename"] to
    # "name (2).ext" when the file exists and size_done is still 0.
    if not job.get("size_total"):
        try:
            _p = Path(real)
            if not _p.exists():
                _p = _dest_for(job)
            if _p.exists():
                job["filename"] = _p.name
                job["size_total"] = job["size_done"] = _p.stat().st_size
                log(f"job {job_id}: recovered size for {_p.name} "
                    f"({job['size_total']} bytes)")
            else:
                log(f"job {job_id}: could not find file on disk to stat "
                    f"(tried {real} and {_dest_for(job)})")
        except Exception as e:
            log(f"job {job_id}: size recovery failed: {e}")
    # Category was guessed from the URL before the real filename existed.
    # Recompute now that we know the final name.
    try:
        job["category"] = category_for(job["filename"])
    except Exception as e:
        log(f"job {job_id}: category recompute failed: {e}")
    if not _try_transition(job, JobEvent.COMPLETE):
        save_jobs_snapshot()
        return
    job["completed_ts"] = time.time()
    job["retry_count"] = 0
    job["retry_after"] = 0
    log(f"job {job_id}: complete ✓ ({job['filename']})")
    if job.get("download_playlist"):
        # Legacy whole-playlist job: remember which folder it wrote into
        # so the GUI's Open can find it.
        job["playlist_dir"] = resolve_playlist_dir(job)
    try:
        d = stat_for(job)
        if d.exists():
            record_stat(job["size_done"])
            scan_file(d)
            # D3: once per playlist batch, on the last item.
            if not _playlist_group_pending(job):
                maybe_open_folder(d)
                maybe_play_sound()
    except Exception as e:
        log(f"job {job_id}: post-complete steps failed: {e}")
    maybe_shutdown_if_idle()
    save_jobs_snapshot()


# Auto-retry schedule (seconds), indexed by attempt number. rate_limit waits
# long because the IP is being throttled; network blips retry quickly.
_RETRY_BACKOFF = {"rate_limit": (120, 300, 600), "network": (15, 45, 135)}


def _handle_ytdlp_failure(job_id, job, exc):
    """Classify a yt-dlp failure and either auto-retry, hold YouTube, or fail."""
    raw = str(exc)
    kind = classify_ytdlp_error(raw)
    # Twitter/X sometimes answers with an HTML/empty body, which yt-dlp
    # reports as a JSONDecodeError. It is transient, so treat it like a
    # network blip: auto-retry with the short backoff.
    low = raw.lower()
    json_broken = ("jsondecodeerror" in low or "failed to parse json" in low) \
        and kind not in ("bot_check", "fatal")
    if json_broken:
        kind = "network"
    shown = ("The site returned a broken response. Try again later or use a VPN."
             if json_broken else raw)
    job["error_kind"] = kind
    youtube = _is_youtube_url(job["url"])

    if kind == "bot_check":
        # Never auto-retry: retrying a bot check digs the hole deeper.
        mins = max(1, int(STATE.get("ytdlp_bot_cooldown_minutes", 30) or 30))
        if youtube:
            set_youtube_cooldown(mins * 60, "bot check")
        _try_transition(job, JobEvent.FAIL)
        job["error"] = (f"YouTube flagged this connection (bot check). YouTube jobs "
                        f"are held for {mins} min. Switch network/VPN, then press "
                        f"Resume to try again now. [{raw[:200]}]")
        log(f"job {job_id}: FAILED (bot check) — YouTube held {mins} min")
        return

    schedule = _RETRY_BACKOFF.get(kind)
    attempt = int(job.get("retry_count") or 0)
    max_retries = max(0, int(STATE.get("max_retries", 3) or 0))
    if (schedule and attempt < max_retries and not job["stop_evt"].is_set()):
        delay = schedule[min(attempt, len(schedule) - 1)]
        try:
            transition(job, JobEvent.RETRY)
        except ValueError:
            _try_transition(job, JobEvent.FAIL)
            job["error"] = shown
            log(f"job {job_id}: FAILED — {raw}")
            return
        job["retry_count"] = attempt + 1
        job["retry_after"] = time.time() + delay
        job["speed"] = ""
        job["error"] = None
        if kind == "rate_limit" and youtube:
            set_youtube_cooldown(delay, "rate limited (429)")
        log(f"job {job_id}: {kind} error, auto-retry {attempt + 1}/{max_retries} "
            f"in {delay}s — {raw[:160]}")
        return

    _try_transition(job, JobEvent.FAIL)
    job["error"] = shown   # friendly text for the row; the log keeps the raw error
    log(f"job {job_id}: FAILED ({kind}) — {raw}")


# job_id -> worker Thread. Private to this module and never serialized (job
# dicts go straight to JSON, so the Thread can't live on the job itself).
# api.py's resume route uses it to tell a paused job whose yt-dlp thread is
# still parked in progress_cb from one whose thread has already exited.
_WORKERS = {}


def start_job_thread(job_id):
    job = JOBS[job_id]
    job["pause_evt"].clear()
    job["stop_evt"].clear()
    job["error"] = None
    transition(job, JobEvent.START)
    target = run_generic if job["type"] == "generic" else run_ytdlp
    t = threading.Thread(target=target, args=(job_id,), daemon=True)
    _WORKERS[job_id] = t
    t.start()


_V5_SERVICES_STARTED = False
_DISK_STATE = {"checked": 0.0, "low": False, "free_mb": 0}


def _start_v5_services():
    """Background update scheduler; started once from the dispatcher thread."""
    global _V5_SERVICES_STARTED
    if _V5_SERVICES_STARTED:
        return
    _V5_SERVICES_STARTED = True
    try:
        import updater
        updater.start_update_scheduler()
    except Exception as e:
        log(f"update scheduler not started: {e}")


def low_disk():
    """True when free space on the output drive is below min_free_space_mb.
    Cached for 10 s so the 1 Hz dispatcher doesn't stat the disk each tick."""
    now = time.time()
    if now - _DISK_STATE["checked"] < 10:
        return _DISK_STATE["low"]
    _DISK_STATE["checked"] = now
    try:
        floor = int(STATE.get("min_free_space_mb", 500) or 0)
    except (TypeError, ValueError):
        floor = 0
    free_mb = settings.disk_usage_for()["free"] // (1024 * 1024)
    low = bool(floor) and free_mb < floor
    if low != _DISK_STATE["low"]:
        log(f"low disk space: {free_mb} MB free (limit {floor} MB), new downloads paused"
            if low else f"disk space recovered: {free_mb} MB free, downloads resume")
    _DISK_STATE.update(low=low, free_mb=free_mb)
    return low


def queue_status():
    """Summary for /queue-status (extension badge, future GUI indicators)."""
    jobs = list(JOBS.values())
    now = time.time()
    low_disk()  # refresh cache
    return {
        "active": sum(1 for j in jobs if j["status"] == "downloading"),
        "queued": sum(1 for j in jobs if j["status"] == "queued"),
        "retrying": sum(1 for j in jobs if j["status"] == "queued"
                        and (j.get("retry_after") or 0) > now),
        "youtube_hold_s": int(youtube_cooldown_remaining()),
        "low_disk": _DISK_STATE["low"],
        "free_mb": _DISK_STATE["free_mb"],
    }


def dispatcher_loop():
    _start_v5_services()
    while True:
        time.sleep(1)
        # An uncaught exception here used to end this thread silently and
        # the queue never started another job until the app was restarted
        # (e.g. a job deleted or stopped between the status check and
        # start_job_thread).
        try:
            # Only drop the entry if it is still the dead thread: a resume
            # may have registered a fresh worker for the same job meanwhile.
            for jid, t in list(_WORKERS.items()):
                if not t.is_alive() and _WORKERS.get(jid) is t:
                    _WORKERS.pop(jid, None)
            if not STATE["queue_running"]:
                continue
            if low_disk():
                continue  # don't start new jobs on a nearly full drive
            active = sum(1 for j in list(JOBS.values()) if j["status"] == "downloading")
            slots = STATE["max_concurrent"] - active
            if slots <= 0:
                continue
            started = 0
            yt_hold = youtube_cooldown_remaining() > 0
            for jid, j in sorted(list(JOBS.items()), key=lambda kv: start_order_key(kv[1])):
                if started >= slots:
                    break
                if j["status"] == "queued":
                    # v5: honor auto-retry delays and the YouTube hold.
                    # Skipped jobs stay queued and don't use up a slot.
                    if (j.get("retry_after") or 0) > time.time():
                        continue
                    if (yt_hold and j.get("type") != "generic"
                            and _is_youtube_url(j.get("url"))):
                        continue
                    try:
                        start_job_thread(jid)
                        started += 1
                    except Exception as e:
                        log(f"dispatcher: couldn't start job {jid}: {e}")
        except Exception as e:
            log(f"dispatcher loop error (continuing): {e}")




def _repair_recording(path):
    """MediaRecorder produces fragmented WebM that Windows Media Player
    rejects. Remux with ffmpeg, forcing it to synthesize missing timestamps.
    Returns the path to the repaired file (equals `path` on failure)."""
    _ffdir = find_ffmpeg_dir()
    ffmpeg = str(Path(_ffdir) / "ffmpeg.exe") if _ffdir else "ffmpeg"
    fixed = path.with_name(path.stem + ".fixed" + path.suffix)
    cmd = [ffmpeg, "-y", "-fflags", "+genpts", "-i", str(path),
           "-c", "copy", str(fixed)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120,
                           creationflags=_CREATE_NO_WINDOW)
        if r.returncode == 0 and fixed.exists() and fixed.stat().st_size > 0:
            os.replace(str(fixed), str(path))
            log(f"recording repaired: {path.name}")
            return path
        err = (r.stderr or b"")[-300:].decode(errors="replace")
        log(f"recording repair failed (rc={r.returncode}): {err}")
    except Exception as e:
        log(f"recording repair failed: {e}")
    if fixed.exists():
        try:
            fixed.unlink()
        except OSError:
            pass
    return path


def _probe_recording(path):
    """Run ffprobe on an uploaded recording. Returns (ok, reason)."""
    _ffdir = find_ffmpeg_dir()
    ffprobe = str(Path(_ffdir) / "ffprobe.exe") if _ffdir else "ffprobe"
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, timeout=30, text=True, errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if r.returncode != 0:
            return False, (r.stderr or "").strip()[:200] or "ffprobe failed"
        try:
            dur = float((r.stdout or "").strip())
            if dur <= 0:
                return False, "zero duration"
        except (TypeError, ValueError):
            return False, "unreadable duration"
        return True, ""
    except Exception as e:
        return False, str(e)
