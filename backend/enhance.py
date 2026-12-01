"""enhance.py: ffmpeg-only audio enhancement for Video Grabber (Tier 1).

What it does (and does not do)
------------------------------
It cleans up and re-balances a finished audio download, then writes the
result NEXT TO the original as "<name> (enhanced).<ext>". The original file
is never modified or deleted. It cannot restore detail that lossy
compression already threw away; it evens out loudness, trims rumble and
harshness, optionally adds a little top-end harmonic "air", and saves a
lossless FLAC (or WAV / 320k MP3) so later edits do not lose more quality.

Presets: clean, bright, warm, loud, wide (see PRESETS).

How a download asks for it
--------------------------
The extension sends target_format "flac+clean" (format + "+" + preset).
routes_jobs.download() splits that with split_target_format(), stores the
plain format in target_format and the preset in job["enhance"].
downloader.maybe_convert_target() then calls maybe_enhance_audio() after the
normal conversion step.

Command line (no app needed):
    python enhance.py song.mp3 [more files] [--preset clean] [--format flac]
"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import sys
import threading

try:
    from logging_setup import log
except Exception:            # standalone / command-line use
    def log(msg):
        print(msg)

_CREATE_NO_WINDOW = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     if sys.platform == "win32" else 0)

# One enhancement at a time: ffmpeg filters are CPU heavy and several
# parallel downloads finishing together should not thrash a small CPU.
_ENHANCE_LOCK = threading.Semaphore(1)

SUFFIX = " (enhanced)"
OUT_FORMATS = {"flac", "wav", "mp3"}
AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".opus", ".ogg", ".wma", ".aiff", ".aif"}

# Each preset: label, description, target loudness (LUFS), true-peak ceiling
# (dBTP) and an ordered list of (ffmpeg filter, args) steps that run before
# the shared loudness / limiter / resample stage.
PRESETS = {
    "clean": {
        "label": "Clean",
        "desc": "Rumble filter, light de-ess, a little top-end air, even loudness.",
        "lufs": -14.0, "tp": -1.0,
        "steps": [
            ("highpass", "f=25"),
            ("deesser", "i=0.2:m=0.5:f=0.5"),
            ("aexciter", "amount=1.0:drive=8.5:blend=0:freq=9000:ceil=20000"),
        ],
    },
    "bright": {
        "label": "Bright",
        "desc": "Clean plus less low-mid mud and a lifted top end.",
        "lufs": -14.0, "tp": -1.0,
        "steps": [
            ("highpass", "f=25"),
            ("equalizer", "f=250:t=q:w=1:g=-1.0"),
            ("deesser", "i=0.25:m=0.5:f=0.5"),
            ("highshelf", "f=8000:t=q:w=0.7:g=2.5"),
            ("aexciter", "amount=1.6:drive=8.5:blend=0:freq=9000:ceil=20000"),
        ],
    },
    "warm": {
        "label": "Warm",
        "desc": "Fuller low end and a softer top, good for harsh or thin songs.",
        "lufs": -14.0, "tp": -1.0,
        "steps": [
            ("highpass", "f=25"),
            ("lowshelf", "f=140:t=q:w=0.7:g=2.0"),
            ("deesser", "i=0.3:m=0.6:f=0.5"),
            ("highshelf", "f=9000:t=q:w=0.7:g=-1.5"),
            ("aexciter", "amount=0.5:drive=8.5:blend=0:freq=9000:ceil=20000"),
        ],
    },
    "loud": {
        "label": "Loud",
        "desc": "Gentle compression and a hotter master (-11 LUFS).",
        "lufs": -11.0, "tp": -1.0,
        "steps": [
            ("highpass", "f=25"),
            ("deesser", "i=0.2:m=0.5:f=0.5"),
            ("acompressor", "threshold=-18dB:ratio=2.5:attack=20:release=200:makeup=2"),
            ("aexciter", "amount=1.0:drive=8.5:blend=0:freq=9000:ceil=20000"),
        ],
    },
    "wide": {
        "label": "Wide",
        "desc": "Clean plus a little extra stereo width (check it in mono).",
        "lufs": -14.0, "tp": -1.0,
        "steps": [
            ("highpass", "f=25"),
            ("deesser", "i=0.2:m=0.5:f=0.5"),
            ("extrastereo", "m=1.25"),
            ("aexciter", "amount=1.0:drive=8.5:blend=0:freq=9000:ceil=20000"),
        ],
    },
}
DEFAULT_PRESET = "clean"


def preset_names():
    return list(PRESETS)


def split_target_format(value):
    """'flac+clean' -> ('flac', 'clean'). Anything without a known preset
    after the '+' comes back as (format, None); non-strings are returned
    unchanged with no preset."""
    if not isinstance(value, str) or "+" not in value:
        return value, None
    base, _, preset = value.partition("+")
    base = base.strip().lower() or None
    preset = preset.strip().lower()
    return base, (preset if preset in PRESETS else None)


# ---- tools ----------------------------------------------------------------

def _tool(name):
    exe = name + (".exe" if sys.platform == "win32" else "")
    try:
        from engines import find_ffmpeg_dir
        d = find_ffmpeg_dir()
        if d:
            p = Path(d) / exe
            if p.exists():
                return str(p)
    except Exception:
        pass
    return shutil.which(name) or name


_FILTER_CACHE = {}


def _available_filters(ffmpeg):
    """Names of the audio filters this ffmpeg build has (cached per binary)."""
    if ffmpeg in _FILTER_CACHE:
        return _FILTER_CACHE[ffmpeg]
    names = set()
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                           timeout=30, creationflags=_CREATE_NO_WINDOW)
        for line in r.stdout.decode(errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 3 and re.fullmatch(r"[A-Z.]{3}", parts[0]):
                names.add(parts[1])
    except Exception as e:
        log(f"enhance: could not list ffmpeg filters: {e}")
    if names:
        _FILTER_CACHE[ffmpeg] = names
    return names


def _probe(path):
    """ffprobe stream/format info as a dict, or None."""
    try:
        r = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format",
                            "-of", "json", str(path)], capture_output=True, timeout=60,
                           creationflags=_CREATE_NO_WINDOW)
        if r.returncode != 0:
            return None
        return json.loads(r.stdout.decode(errors="replace") or "{}")
    except Exception:
        return None


def _audio_info(info):
    """(has_audio, has_real_video, sample_rate, duration) from a probe dict."""
    streams = (info or {}).get("streams", [])
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    real_video = [s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")]
    rate = 0
    if audio:
        try:
            rate = int(audio[0].get("sample_rate") or 0)
        except (TypeError, ValueError):
            rate = 0
    try:
        dur = float(((info or {}).get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    return bool(audio), bool(real_video), rate, dur


def _has_cover(info):
    return any(s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")
               for s in (info or {}).get("streams", []))


# ---- filter chain ---------------------------------------------------------

def _pre_chain(preset, ffmpeg):
    """Preset steps this ffmpeg build actually has (missing ones are skipped)."""
    have = _available_filters(ffmpeg)
    out = []
    for name, args in PRESETS[preset]["steps"]:
        if have and name not in have:
            log(f"enhance: ffmpeg has no '{name}' filter, skipping that step")
            continue
        out.append(f"{name}={args}" if args else name)
    return out


def _tail_chain(preset, rate, out_fmt, measured, ffmpeg):
    p = PRESETS[preset]
    have = _available_filters(ffmpeg)
    out = []
    if not have or "loudnorm" in have:
        ln = f"loudnorm=I={p['lufs']}:TP={p['tp']}:LRA=11"
        if measured:
            ln += (f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
                   f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
                   f":offset={measured['target_offset']}:linear=true")
        out.append(ln)
    if not have or "alimiter" in have:
        # 0.891 is -1 dBFS; auto-level off so the limiter only catches peaks.
        out.append("alimiter=limit=0.891:level=0")
    # loudnorm works at 192 kHz internally, so always bring the rate back.
    if out_fmt == "mp3":
        out.append(f"aresample={rate}")
    else:
        out.append(f"aresample={rate}:osf=s16:dither_method=triangular")
    return out


def _measure(ffmpeg, src, pre, preset):
    """First loudnorm pass: returns the measured values or None."""
    p = PRESETS[preset]
    have = _available_filters(ffmpeg)
    if have and "loudnorm" not in have:
        return None
    chain = pre + [f"loudnorm=I={p['lufs']}:TP={p['tp']}:LRA=11:print_format=json"]
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", str(src),
                            "-map", "0:a:0", "-vn", "-af", ",".join(chain), "-f", "null", "-"],
                           capture_output=True, timeout=900, creationflags=_CREATE_NO_WINDOW)
        text = r.stderr.decode(errors="replace")
        m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", text, re.S)
        if r.returncode != 0 or not m:
            return None
        data = json.loads(m.group(0))
        need = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        if not all(k in data for k in need):
            return None
        # "-inf" means silence: nothing sensible to normalise.
        if any(str(data[k]).strip().lower() in ("-inf", "inf", "nan") for k in need):
            return None
        return {k: float(data[k]) for k in need}
    except Exception as e:
        log(f"enhance: loudness measure failed: {e}")
        return None


# ---- main entry points ----------------------------------------------------

def _unique(path):
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem} {i}{path.suffix}")
        if not cand.exists():
            return cand
    return path


def enhance_file(src, preset=DEFAULT_PRESET, out_format=None):
    """Write an enhanced copy of src next to it. Returns the new Path, or
    None when nothing was produced (the original is always left alone)."""
    src = Path(src)
    preset = (preset or DEFAULT_PRESET).lower()
    if preset not in PRESETS:
        log(f"enhance: unknown preset {preset!r}")
        return None
    if not src.is_file() or src.stat().st_size == 0:
        log(f"enhance: {src} is missing or empty")
        return None
    if SUFFIX.strip() in src.stem:
        log(f"enhance: {src.name} is already an enhanced copy, skipping")
        return None

    info = _probe(src)
    has_audio, has_video, rate, dur = _audio_info(info)
    if not has_audio or has_video:
        log(f"enhance: {src.name} is not an audio-only file, skipping")
        return None
    rate = rate or 44100

    # FLAC unless a format was asked for: re-encoding an MP3 as MP3 would
    # lose a little more quality on top of the filtering.
    fmt = (out_format or "").lower().lstrip(".")
    if fmt not in OUT_FORMATS:
        fmt = "flac"
    ext = "." + fmt
    final = _unique(src.with_name(src.stem + SUFFIX + ext))
    partial = final.with_name(final.stem + ".partial" + ext)

    ffmpeg = _tool("ffmpeg")
    codec = {"flac": ["-c:a", "flac", "-compression_level", "8"],
             "wav": ["-c:a", "pcm_s16le"],
             "mp3": ["-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3"]}[fmt]

    with _ENHANCE_LOCK:
        pre = _pre_chain(preset, ffmpeg)
        measured = _measure(ffmpeg, src, pre, preset)
        chain = ",".join(pre + _tail_chain(preset, rate, fmt, measured, ffmpeg))
        log(f"enhance: {src.name} -> {final.name} ({preset}, {'2-pass' if measured else '1-pass'} loudness)")
        cover_options = ([True, False] if (_has_cover(info) and fmt in ("flac", "mp3")) else [False])
        ok = False
        for with_cover in cover_options:
            cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(src),
                   "-map", "0:a:0", "-map_metadata", "0"]
            if with_cover:
                cmd += ["-map", "0:v:0?", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
            else:
                cmd += ["-vn"]
            cmd += ["-af", chain] + codec + [str(partial)]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=900,
                                   creationflags=_CREATE_NO_WINDOW)
            except Exception as e:
                log(f"enhance: ffmpeg could not run: {e}")
                break
            if r.returncode == 0 and partial.exists() and partial.stat().st_size > 0:
                ok = True
                break
            tail = (r.stderr or b"")[-400:].decode(errors="replace")
            log(f"enhance: ffmpeg rc={r.returncode} (cover={with_cover}): {tail}")
            try:
                partial.unlink()
            except OSError:
                pass
        if not ok:
            return None

    # Sanity check: same length (a little slack for decoder delay).
    out_info = _probe(partial)
    o_audio, _v, _r, out_dur = _audio_info(out_info)
    if not o_audio or (dur and out_dur and abs(out_dur - dur) > max(1.5, 0.03 * dur)):
        log(f"enhance: output failed the length check ({out_dur:.1f}s vs {dur:.1f}s), discarding")
        try:
            partial.unlink()
        except OSError:
            pass
        return None
    try:
        partial.replace(final)
    except OSError as e:
        log(f"enhance: could not move result into place: {e}")
        try:
            partial.unlink()
        except OSError:
            pass
        return None
    log(f"enhance: done {final.name}")
    return final


def maybe_enhance_audio(job, dest):
    """Post-download hook. Always returns dest (the original); the enhanced
    copy sits beside it and its name is recorded in job['enhanced_file']."""
    preset = str(job.get("enhance") or "").strip().lower()
    if not preset:
        return dest
    dest = Path(dest)
    if preset not in PRESETS:
        log(f"enhance: unknown preset {preset!r} on job, skipping")
        return dest
    if dest.suffix.lower() not in AUDIO_SUFFIXES:
        log(f"enhance: {dest.name} is not an audio file, skipping")
        return dest
    prev_speed = job.get("speed", "")
    job["speed"] = "Enhancing..."
    want = str(job.get("target_format") or "").strip().lower().lstrip(".")
    try:
        out = enhance_file(dest, preset, want if want in OUT_FORMATS else None)
    finally:
        job["speed"] = prev_speed
    if out:
        job["enhanced_file"] = out.name
    return dest


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Enhance audio files with ffmpeg.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--preset", default=DEFAULT_PRESET, choices=preset_names())
    ap.add_argument("--format", default=None, choices=sorted(OUT_FORMATS))
    args = ap.parse_args(argv)
    rc = 0
    for f in args.files:
        out = enhance_file(f, args.preset, args.format)
        print(f"{f} -> {out if out else 'FAILED'}")
        if not out:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
