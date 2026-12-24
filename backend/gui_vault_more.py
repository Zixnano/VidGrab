"""Vault extras: linked edits, transcripts, scenes, quality upgrades, media export."""
import json, re, shutil, subprocess, threading, zipfile
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QInputDialog, QMessageBox, QFileDialog

FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

def extra(c):
    c.execute("CREATE TABLE IF NOT EXISTS extra (id TEXT PRIMARY KEY, parent TEXT DEFAULT '', "
              "scenes TEXT DEFAULT '', transcript TEXT DEFAULT '')")
    return c

def put(c, jid, key, value):
    extra(c).execute("INSERT OR IGNORE INTO extra (id) VALUES (?)", (jid,))
    c.execute(f"UPDATE extra SET {key}=? WHERE id=?", (value, jid)); c.commit()

def get(c, jid):
    row = extra(c).execute("SELECT parent, scenes, transcript FROM extra WHERE id=?", (jid,)).fetchone()
    return row or ("", "", "")

def tool(name):
    from engines import find_ffmpeg_dir
    folder = find_ffmpeg_dir()
    return str(Path(folder) / name) if folder else name

def background(dialog, work, done):
    """Run slow work off the UI thread, then hand (result, error) to done()."""
    box = []
    title = dialog.windowTitle()
    dialog.setWindowTitle("Vault · working…")
    def run():
        try:
            box.append((work(), None))
        except Exception as e:
            box.append((None, e))
    threading.Thread(target=run, daemon=True).start()
    timer = QTimer(dialog)
    def poll():
        if box:
            timer.stop(); dialog.setWindowTitle(title); done(*box[0])
    timer.timeout.connect(poll); timer.start(300)

def scenes(path):
    out = subprocess.run([tool("ffmpeg"), "-hide_banner", "-i", path, "-vf", "select='gt(scene,0.4)',showinfo",
                          "-an", "-f", "null", "-"], capture_output=True, text=True, errors="ignore",
                         timeout=900, creationflags=FLAGS)
    if out.returncode:
        raise RuntimeError("ffmpeg could not read this video")
    times = [int(float(t)) for t in re.findall(r"pts_time:([\d.]+)", out.stderr)]
    return "\n".join(f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" for t in times) or "No scene changes found."

def transcribe(path):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        exe = shutil.which("whisper")
        if not exe:
            raise RuntimeError("Transcription needs Whisper. Install with: pip install faster-whisper\n"
                               "(run the app from source, a packaged build will not see it)")
        target = Path(path).parent
        subprocess.run([exe, path, "--model", "base", "--output_format", "txt", "--output_dir", str(target)],
                       check=True, capture_output=True, timeout=3600, creationflags=FLAGS)
        return (target / f"{Path(path).stem}.txt").read_text("utf-8")
    segments, _ = WhisperModel("base", compute_type="int8").transcribe(path)
    return "\n".join(s.text.strip() for s in segments)

def heights(row):
    """(height of the local file, best height the source offers)"""
    local = subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=height", "-of", "csv=p=0", row["path"]], capture_output=True, text=True,
                           timeout=30, creationflags=FLAGS).stdout.strip()
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True}) as y:
        info = y.extract_info(row["page"] or row["url"], download=False)
    best = max([f.get("height") or 0 for f in info.get("formats") or [info]] or [0])
    return int(local.split()[0].rstrip(",")) if local else 0, best

def buttons(win, d, c, current, shown, refresh):
    def note(title, text):
        box = QMessageBox(QMessageBox.Information, title, text[:600], parent=d)
        if len(text) > 600:
            box.setDetailedText(text)
        box.exec()

    def slow(key, title, fn):
        r = current()
        if not r:
            return
        saved = get(c, r["id"])[{"scenes": 1, "transcript": 2}[key]]
        if saved:
            return note(title, saved)
        def done(result, error):
            if error:
                return note(title, str(error))
            put(c, r["id"], key, result); note(title, result or "Nothing found."); refresh()
        background(d, lambda: fn(r["path"]), done)

    def link():
        r = current()
        if not r:
            return
        others = [x for x in c.execute("SELECT id, title FROM files ORDER BY title") if x[0] != r["id"]]
        parent = get(c, r["id"])[0]
        now = next((t for i, t in others if i == parent), "none")
        names = ["(no original)"] + [f"{t}  [{i}]" for i, t in others]
        pick, ok = QInputDialog.getItem(d, "Linked edit", f"Original now: {now}\nThis file is an edit of:", names, 0, False)
        if ok:
            index = names.index(pick)
            put(c, r["id"], "parent", others[index - 1][0] if index else "")

    def upgrade():
        r = current()
        if not r or not (r["page"] or r["url"]):
            return
        def done(result, error):
            if error:
                return note("Quality", f"Could not check: {error}")
            have, best = result
            if not have or best <= have:
                return note("Quality", f"No better version found (you have {have or '?'}p, source {best or '?'}p).")
            if QMessageBox.question(d, "Quality", f"Source has {best}p, you have {have}p. Download it?") == QMessageBox.Yes:
                win.api.add(r["page"] or r["url"], filename=f"{Path(r['path']).stem} ({best}p)")
        background(d, lambda: heights(r), done)

    def bundle():
        path, _ = QFileDialog.getSaveFileName(d, "Export media", "vault-media.zip", "Zip (*.zip)")
        if not path:
            return
        rows = list(shown)    # what the current view and search show
        notes = {r["id"]: get(c, r["id"]) for r in rows}
        def work():
            count, manifest = 0, []
            with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for r in rows:
                    f = Path(r["path"])
                    name = f"media/{r['id']}_{f.name}"
                    if f.is_file():
                        z.write(f, name); count += 1
                    parent, sc, text = notes[r["id"]]
                    manifest.append(dict(r, file=name, parent=parent, scenes=sc, transcript=text))
                z.writestr("vault.json", json.dumps(manifest, indent=1))
            return count
        background(d, work, lambda n, e: note("Export", str(e) if e else f"Exported {n} of {len(rows)} files."))

    def import_media():
        archive, _ = QFileDialog.getOpenFileName(d, "Import media export", "", "Zip (*.zip)")
        folder = archive and QFileDialog.getExistingDirectory(d, "Restore files into")
        if not folder:
            return
        def done(records, error):
            if error:
                return note("Import", str(error))
            cols = [x[1] for x in c.execute("PRAGMA table_info(files)")]
            restore(c, records, cols); refresh()
            note("Import", f"Restored {sum(bool(r['path']) for r in records)} of {len(records)} files.")
        background(d, lambda: unpack(archive, folder), done)

    def all_sources():
        rows = list(shown)
        background(d, lambda: check_sources(rows), lambda text, e: note("Sources", str(e) if e else text))

    return (("Import media…", import_media), ("Check all sources", all_sources), ("Link edit…", link), ("Scenes", lambda: slow("scenes", "Scenes", scenes)),
            ("Transcript", lambda: slow("transcript", "Transcript", transcribe)),
            ("Better quality?", upgrade), ("Export media…", bundle))

def record(c, row):
    parent, sc, text = get(c, row["id"])
    return dict(row, parent=parent, scenes=sc, transcript=text)

def restore(c, records, cols):
    """Insert exported records, including edit links, scenes and transcripts."""
    for r in records:
        values = [str(r.get(k, "")) for k in cols]
        c.execute("INSERT OR IGNORE INTO files VALUES (%s)" % ",".join("?" * len(cols)), values)
        if r.get("path") and Path(r["path"]).is_file():     # repoint a record whose file was missing
            old = c.execute("SELECT path FROM files WHERE id=?", (r["id"],)).fetchone()
            if old and not Path(old[0]).is_file():
                c.execute("UPDATE files SET path=? WHERE id=?", (r["path"], r["id"]))
        for key in ("parent", "scenes", "transcript"):
            if r.get(key) and not get(c, r["id"])[("parent", "scenes", "transcript").index(key)]:
                put(c, r["id"], key, str(r[key]))
    c.commit()

def unpack(archive, folder):
    """Extract a media export. Only plain file names are used, and nothing is overwritten."""
    with zipfile.ZipFile(archive) as z:
        records = json.loads(z.read("vault.json"))
        inside = set(z.namelist())
        for r in records:
            member = str(r.get("file", ""))
            name = Path(member.replace("\\", "/")).name
            r["path"] = ""
            if member not in inside or not name:
                continue
            dest = Path(folder) / name
            if not dest.exists():
                with z.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
            r["path"] = str(dest)
    return records

def check_sources(rows):
    import urllib.error, urllib.request
    gone, unsure = [], 0
    for r in rows:
        link = r["page"] or r["url"]
        if not link.lower().startswith(("http://", "https://")):
            continue
        try:
            req = urllib.request.Request(link, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            urllib.request.urlopen(req, timeout=8).close()
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                gone.append(r["title"])
            else:
                unsure += 1
        except (OSError, ValueError):
            unsure += 1
    return f"{len(gone)} gone, {unsure} could not be checked.\n" + "\n".join(gone)
