"""Rules (per-site naming, post-download actions) and channel subscriptions."""
import json, re, shutil, threading, time
from pathlib import Path
from urllib.parse import urlparse
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QInputDialog, QMessageBox
import settings
from gui_common import _path_for
from jobs import JOBS, save_jobs_snapshot
from logging_setup import log

def _load(name, default):
    try:
        return json.loads((Path(settings.HOME) / name).read_text("utf-8"))
    except (OSError, ValueError):
        return default

def _save(name, data):
    try:
        (Path(settings.HOME) / name).write_text(json.dumps(data, indent=1), "utf-8")
    except OSError as e:
        log(f"{name}: {e}")

def site_of(job):
    host = urlparse(job.get("page_url") or job.get("referer") or job.get("url") or "").netloc.lower()
    return host.removeprefix("www.")

class Auto:
    def __init__(self, win):
        self.win, self.found, self.busy = win, [], False
        self.rules = _load("rules_extra.json", {})          # site -> {"name":..., "move":...}
        self.subs = _load("subscriptions.json", {})         # url -> {"seen": [...], "last": 0}
        seen = _load("rules_done.json", None)
        # Files finished before this feature existed are never touched.
        self.done = set(seen) if seen is not None else {i for i, j in list(JOBS.items()) if j.get("status") == "done"}
        _save("rules_done.json", sorted(self.done))
        self.timer = QTimer(win); self.timer.timeout.connect(self.tick); self.timer.start(15000)

    def tick(self):
        fresh = [(i, j) for i, j in list(JOBS.items()) if j.get("status") == "done" and i not in self.done]
        for jid, job in fresh:
            self.done.add(jid)
            try:
                self.apply(job)
            except OSError as e:
                log(f"rule failed for {jid}: {e}")
        if fresh:
            _save("rules_done.json", sorted(self.done))
        while self.found:
            url = self.found.pop(0)
            try:
                self.win.api.add(url)
            except Exception as e:
                log(f"subscription add failed: {e}")
        due = [u for u, s in self.subs.items() if time.time() - s.get("last", 0) > 6 * 3600]
        if due and not self.busy:
            self.busy = True
            threading.Thread(target=self.check, args=(due,), daemon=True).start()

    def apply(self, job):
        rule = self.rules.get(site_of(job))
        src = Path(str(_path_for(job) or ""))
        if not rule or not src.is_file():
            return
        stem = (rule.get("name") or "{name}").replace("{name}", src.stem).replace("{site}", site_of(job)) \
            .replace("{date}", time.strftime("%Y-%m-%d"))
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(". ")[:180] or src.stem
        folder = Path(rule["move"]) if rule.get("move") else src.parent
        folder.mkdir(parents=True, exist_ok=True)
        dest, n = folder / (stem + src.suffix), 1
        while dest.exists() and dest != src:
            dest, n = folder / f"{stem} ({n}){src.suffix}", n + 1
        if dest != src:
            shutil.move(str(src), str(dest))
            job["dest"], job["filename"] = str(dest), dest.name
            save_jobs_snapshot()

    def check(self, urls):
        try:
            import yt_dlp
            for url in urls:
                try:
                    with yt_dlp.YoutubeDL({"extract_flat": True, "playlistend": 5, "quiet": True}) as y:
                        entries = y.extract_info(url, download=False).get("entries") or []
                    links = [e.get("url") or e.get("webpage_url") for e in entries if e]
                    links = [x for x in links if x]
                    sub = self.subs.get(url)
                    if sub is None:
                        continue
                    if sub["last"]:       # the first check only remembers what is already there
                        self.found += [x for x in links if x not in sub["seen"]]
                    sub["seen"] = (links + [x for x in sub["seen"] if x not in links])[:200]
                    sub["last"] = time.time()
                except Exception as e:
                    log(f"subscription check failed for {url}: {e}")
                    if url in self.subs:
                        self.subs[url]["last"] = time.time() - 5 * 3600   # retry in an hour
            _save("subscriptions.json", self.subs)
        finally:
            self.busy = False

    def ask(self, title, label, text=""):
        value, ok = QInputDialog.getText(self.win, title, label, text=text)
        return value.strip() if ok else None

    def edit_rule(self):
        site = self.ask("Site rule", "Site (like youtube.com). Current: " + (", ".join(self.rules) or "none"))
        if not site:
            return
        old = self.rules.get(site, {})
        name = self.ask("Site rule", "File name. Use {name} {site} {date}. Blank keeps it:", old.get("name", ""))
        if name is None:
            return
        move = self.ask("Site rule", "Move finished files to folder (blank = stay):", old.get("move", ""))
        if move is None:
            return
        if name or move:
            self.rules[site] = {"name": name, "move": move}
        else:
            self.rules.pop(site, None)
        _save("rules_extra.json", self.rules)

    def edit_subs(self):
        url = self.ask("Subscriptions", "Channel or playlist URL. Enter one again to remove it.\n"
                       + ("\n".join(self.subs) or "No subscriptions yet."))
        if not url:
            return
        if self.subs.pop(url, None) is None:
            self.subs[url] = {"seen": [], "last": 0}
            QMessageBox.information(self.win, "Subscribed", "Videos posted from now on will download. Checked every 6 hours.")
        _save("subscriptions.json", self.subs)
