#!/usr/bin/env python3
"""make_overview.py: builds the AI hand-off files for Video Grabber.

Put this file (and PROJECT_NOTES.md) in the repo root, next to backend/ and
extension/. Double-click make_overview.bat, or run:

    py -3 make_overview.py                 build everything (default)
    py -3 make_overview.py pick engines downloader api.py
                                           bundle only the files you name
    py -3 make_overview.py extract _ai\\bundle.txt  out_folder
                                           split a bundle back into real files
    py -3 make_overview.py install-hook    rebuild _ai/ automatically after every
                                           git commit (run once)
    py -3 make_overview.py todo "text"     add an open item to STATUS.md
    py -3 make_overview.py done "text"     move a matching open item to Done

Output goes to _ai/ (added to .gitignore automatically):

    PROJECT.md   small overview to paste into any new chat: hand-written
                 PROJECT_NOTES.md + STATUS.md, then everything that can be read
                 from the code (versions, engines, API routes, CI, unpushed work,
                 recent commits, stale-note warnings) + the file map
    OUTLINE.md   every class / function with line numbers, per file
    bundle.txt   all source files, each between clear FILE markers
    pick_*.txt   a bundle of just the files you asked for (pick mode)

Nothing here touches your source files. Standard library only.
"""
import argparse
import ast
import fnmatch
import os
import re
import subprocess
import sys
import time
from pathlib import Path

OUT_DIR_NAME = "_ai"
NOTES_NAME = "docs/PROJECT_NOTES.md"
STATUS_NAME = "docs/STATUS.md"

# Folders that are never scanned (also anything starting with "dist" or "build").
EXCLUDE_DIRS = {
    ".git", ".venv", "venv", "env", "__pycache__", "node_modules", "site-packages",
    ".pytest_cache", ".mypy_cache", ".idea", ".vscode", "staging", "runtime",
    OUT_DIR_NAME,
}
# Only these file types are treated as source.
TEXT_EXT = {
    ".py", ".js", ".mjs", ".json", ".html", ".css", ".md", ".txt", ".bat", ".cmd",
    ".yml", ".yaml", ".spec", ".toml", ".cfg", ".ini",
}
SKIP_NAMES = {"jobs.json", "settings.json", "gui_state.json", "components-pending.json",
              "make_overview.py", "make_overview.bat", NOTES_NAME, STATUS_NAME}
MAX_FILE_BYTES = 400_000     # bigger files are listed but not bundled
MAX_JSON_BYTES = 60_000      # data-like json (themes etc.) stays out unless small
SECRET_RE = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}")
HEADER_RE = re.compile(r"^##### FILE: (.+?) \| (\d+) lines((?: \| (?:crlf|noeol))*) #####$")
END_PREFIX = "##### END FILE: "


# ------------------------------------------------------------------ scanning
def _pruned(dirname):
    low = dirname.lower()
    if dirname in EXCLUDE_DIRS or low in EXCLUDE_DIRS:
        return True
    if low.startswith("dist") or low.startswith("build"):
        return True
    return dirname.startswith(".") and dirname != ".github"


def collect(root):
    """-> list of dicts: rel, path, size, status ('ok' or a skip reason)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _pruned(d))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            ext = p.suffix.lower()
            if ext not in TEXT_EXT:
                continue
            if fn in SKIP_NAMES or fn.startswith("everything_bundle"):
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            status = "ok"
            if size > MAX_FILE_BYTES:
                status = "too large to bundle"
            elif ext == ".json" and size > MAX_JSON_BYTES and fn != "manifest.json":
                status = "data json, too large to bundle"
            out.append({"rel": rel, "path": p, "size": size, "status": status})
    return out


def read_source(path):
    """-> (text with LF newlines, crlf flag) or (None, False) if binary."""
    data = Path(path).read_bytes()
    if b"\x00" in data:
        return None, False
    crlf = b"\r\n" in data and data.count(b"\r\n") * 2 >= data.count(b"\n")
    text = data.decode("utf-8-sig", errors="replace")
    if crlf:
        text = text.replace("\r\n", "\n")
    return text, crlf


# ------------------------------------------------------------------ describing
def _clip(s, n=110):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 3] + "..."


def describe(rel, text):
    ext = Path(rel).suffix.lower()
    try:
        if ext == ".py":
            doc = ast.get_docstring(ast.parse(text)) or ""
            if doc:
                return _clip(doc.strip().splitlines()[0])
            for line in text.splitlines()[:8]:
                if line.startswith("#") and not line.startswith("#!"):
                    return _clip(line.lstrip("# "))
        elif ext in (".js", ".mjs"):
            for line in text.splitlines()[:12]:
                s = line.strip()
                if s.startswith("//"):
                    return _clip(s.lstrip("/ "))
                if s.startswith("/*"):
                    return _clip(s.lstrip("/* ").rstrip("*/ "))
        elif ext in (".bat", ".cmd"):
            for line in text.splitlines()[:10]:
                s = line.strip()
                if s.lower().startswith("rem ") or s.startswith("::"):
                    return _clip(s[3:] if s.lower().startswith("rem ") else s[2:])
        elif ext in (".yml", ".yaml"):
            m = re.search(r"^name:\s*(.+)$", text, re.M)
            if m:
                return _clip(m.group(1))
        elif ext == ".json" and rel.endswith("manifest.json"):
            return "browser extension manifest"
        elif ext == ".md":
            for line in text.splitlines()[:5]:
                if line.strip():
                    return _clip(line.lstrip("# "))
    except Exception:
        pass
    return ""


def py_analyse(text):
    """-> (imported module names, outline lines). Never raises."""
    try:
        tree = ast.parse(text)
    except Exception as e:
        return set(), [f"  (could not parse: {type(e).__name__})"]
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
    lines = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = _clip((ast.get_docstring(node) or "").strip().split("\n")[0], 70)
            lines.append(f"  def {node.name}  L{node.lineno}" + (f"  - {doc}" if doc else ""))
        elif isinstance(node, ast.ClassDef):
            doc = _clip((ast.get_docstring(node) or "").strip().split("\n")[0], 70)
            end = getattr(node, "end_lineno", node.lineno)
            lines.append(f"  class {node.name}  L{node.lineno}-{end}" + (f"  - {doc}" if doc else ""))
            meths = [n.name for n in node.body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if meths:
                lines.append("      methods: " + ", ".join(meths))
    return mods, lines


_JS_FUNCS = [
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
    re.compile(r"^\s*(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b"),
]


def js_outline(text):
    out = []
    for i, line in enumerate(text.split("\n"), 1):
        for rx in _JS_FUNCS:
            m = rx.match(line)
            if m:
                out.append(f"  function {m.group(1)}  L{i}")
                break
    return out


# ------------------------------------------------------------------ writers
def read_all(root, files):
    """Attach text/crlf/desc/outline to each ok file (in place)."""
    for f in files:
        f["text"], f["crlf"] = (None, False)
        f["desc"], f["mods"], f["outline"], f["lines"] = "", set(), [], 0
        if f["status"] != "ok":
            continue
        text, crlf = read_source(f["path"])
        if text is None:
            f["status"] = "binary"
            continue
        f["text"], f["crlf"] = text, crlf
        f["lines"] = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        f["desc"] = describe(f["rel"], text)
        ext = Path(f["rel"]).suffix.lower()
        if ext == ".py":
            f["mods"], f["outline"] = py_analyse(text)
        elif ext in (".js", ".mjs"):
            f["outline"] = js_outline(text)


def bundle_text(files, title):
    parts = [f"# {title}\n"
             "# Every file sits between '##### FILE:' and '##### END FILE:' markers.\n"
             "# Paths are relative to the repo root. Line counts in the header are exact.\n"]
    for f in files:
        text = f["text"]
        if text is None:
            continue
        noeol = not text.endswith("\n")
        body = text if noeol else text[:-1]
        n = (body.count("\n") + 1) if (body or not noeol) else 0
        flags = (" | crlf" if f["crlf"] else "") + (" | noeol" if noeol else "")
        parts.append(f"##### FILE: {f['rel']} | {n} lines{flags} #####\n")
        if n:
            parts.append(body + "\n")
        parts.append(f"{END_PREFIX}{f['rel']} #####\n")
    return "".join(parts)


def local_graph(files):
    stems = {Path(f["rel"]).stem: f["rel"] for f in files if f["rel"].endswith(".py")}
    uses, used_by = {}, {}
    for f in files:
        if not f["rel"].endswith(".py"):
            continue
        me = Path(f["rel"]).stem
        deps = sorted(m for m in f["mods"] if m in stems and m != me)
        uses[f["rel"]] = deps
        for d in deps:
            used_by.setdefault(stems[d], []).append(me)
    return uses, used_by


def file_map(files):
    uses, used_by = local_graph(files)
    lines, group = [], None
    for f in files:
        top = f["rel"].split("/")[0] if "/" in f["rel"] else "(root)"
        if top != group:
            group = top
            lines.append(f"\n### {top}")
        bits = [f"- `{f['rel']}`"]
        if f["status"] == "ok":
            bits.append(f"({f['lines']} lines)")
        else:
            bits.append(f"(not bundled: {f['status']}, {f['size'] // 1024} KB)")
        if f["desc"]:
            bits.append(f": {f['desc']}")
        extra = []
        if uses.get(f["rel"]):
            extra.append("imports " + ", ".join(uses[f["rel"]]))
        if used_by.get(f["rel"]):
            extra.append("used by " + ", ".join(sorted(set(used_by[f["rel"]]))))
        if extra:
            bits.append(" [" + "; ".join(extra) + "]")
        lines.append(" ".join(bits))
    return "\n".join(lines) + "\n"


def outline_text(files):
    out = ["# Code outline (auto-generated)\n",
           "Classes and functions per file, with line numbers. Use it to find where "
           "something lives, then ask for that file.\n"]
    for f in files:
        if f["status"] != "ok":
            continue
        out.append(f"\n## {f['rel']}  ({f['lines']} lines)")
        if f["desc"]:
            out.append(f["desc"])
        out.extend(f["outline"] or ["  (no top-level definitions)"])
    return "\n".join(out) + "\n"


def git_log(root, n=15):
    try:
        r = subprocess.run(["git", "-C", str(root), "log", f"-n{n}", "--date=short",
                            "--pretty=format:- %h %ad %s"],
                           capture_output=True, text=True, timeout=15)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


# ------------------------------------------------------------------ auto facts
def _git(root, *args, timeout=20):
    try:
        r = subprocess.run(["git", "-C", str(root), *args],
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def _find(files, suffix):
    for f in files:
        if f["rel"] == suffix or f["rel"].endswith("/" + suffix):
            return f
    return None


def _re1(text, pattern):
    m = re.search(pattern, text or "", re.M)
    return m.group(1) if m else ""


def ci_facts(text):
    """Workflow name, triggers and job names, read with plain regex (no yaml lib)."""
    name = _re1(text, r"^name:\s*(.+)$")
    paths = re.findall(r'^\s+-\s+"?([^"\n]+?)"?\s*$',
                       (re.search(r"^\s+paths:\s*\n((?:\s+-.*\n)+)", text, re.M) or [None, ""])[1],
                       re.M)
    jobs, in_jobs = [], False
    for line in text.split("\n"):
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                jobs.append(m.group(1))
            elif re.match(r"^\S", line):
                break
    return name, paths, jobs


def facts_block(root, files):
    out = []
    st = _find(files, "settings.py")
    if st and st["text"]:
        v = _re1(st["text"], r'^APP_VERSION\s*=\s*"([^"]+)"')
        port = _re1(st["text"], r'"VIDEOGRABBER_PORT",\s*"(\d+)"') or _re1(st["text"], r"^APP_PORT\s*=\s*(\d+)")
        out.append(f"- App version string (`settings.py` APP_VERSION): {v or 'unknown'}; "
                   f"local API port: {port or 'unknown'}")
    mf = _find(files, "manifest.json")
    if mf and mf["text"]:
        try:
            import json
            m = json.loads(mf["text"])
            out.append(f"- Extension: manifest v{m.get('manifest_version')}, version "
                       f"{m.get('version')}, permissions: {', '.join(m.get('permissions', [])) or 'none'}")
        except Exception:
            pass
    rq = _find(files, "requirements.txt")
    if rq and rq["text"]:
        deps = [re.split(r"[<>=\[ ;]", l.strip(), 1)[0] for l in rq["text"].splitlines()
                if l.strip() and not l.strip().startswith("#")]
        out.append("- Python dependencies (requirements.txt): " + ", ".join(deps))
    en = _find(files, "engines.py")
    if en and en["text"]:
        pool = _re1(en["text"], r"_ENGINE_POOL\s*=\s*\{([^}]*)\}")
        names = re.findall(r'"([^"]+)"\s*:', pool)
        if names:
            out.append("- Download engines registered in `engines.py`: " + ", ".join(names)
                       + " (plus the generic downloader in `downloader.py`)")
    for f in files:
        if f["rel"].startswith(".github/workflows/") and f["text"]:
            name, paths, jobs = ci_facts(f["text"])
            out.append(f"- CI `{f['rel']}` ({name}): builds on push to "
                       + (", ".join(f"`{p}`" for p in paths) if paths else "any path")
                       + "; jobs: " + " -> ".join(jobs))
    guis = sorted(Path(f["rel"]).stem for f in files
                  if re.match(r"(.*/)?gui_[^/]+\.py$", f["rel"]))
    if guis:
        out.append(f"- GUI modules ({len(guis)}): " + ", ".join(guis))
    return "\n".join(out) + "\n"


_ROUTE_RE = re.compile(r"@(\w+)\.route\(\s*[\"']([^\"']+)[\"'](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?")


def routes_block(files):
    out = []
    for f in files:
        if not (f["rel"].endswith(".py") and f["text"]):
            continue
        items = []
        for m in _ROUTE_RE.finditer(f["text"]):
            meth = re.sub(r"[\"' ]", "", m.group(3) or "GET").replace(",", "/")
            items.append(f"{m.group(2)} {meth}")
        if items:
            out.append(f"- `{f['rel']}`: " + ", ".join(items))
    return "\n".join(out) + "\n" if out else ""


def changes_block(root):
    """Recent commits from git, the last few with their full messages, plus
    unpushed commits and uncommitted files (work the repo does not know about yet)."""
    out = []
    raw = _git(root, "log", "-n30", "--date=short", "--pretty=format:%h\x1f%ad\x1f%s\x1f%b\x1e")
    commits = [c.strip("\n") for c in raw.split("\x1e") if c.strip()]
    if commits:
        out.append("Newest first. The last 5 show the full commit message.\n")
    for i, c in enumerate(commits):
        parts = c.split("\x1f")
        if len(parts) < 3:
            continue
        h, d, subj = parts[0].strip(), parts[1], parts[2]
        body = parts[3].strip() if len(parts) > 3 else ""
        out.append(f"- {h} {d} {subj}")
        if i < 5 and body:
            out.extend("    " + ln for ln in body.splitlines()[:14])
    unpushed = _git(root, "log", "--oneline", "@{u}..HEAD").strip()
    if unpushed:
        out.append(f"\n**Committed but not pushed ({len(unpushed.splitlines())}):**")
        out.extend("- " + ln for ln in unpushed.splitlines()[:10])
    dirty = [ln[3:] for ln in _git(root, "status", "--porcelain").splitlines()
             if ln[3:] and not ln[3:].startswith(OUT_DIR_NAME + "/")]
    if dirty:
        out.append(f"\n**Uncommitted changes in the working folder ({len(dirty)} files):** "
                   + ", ".join(dirty[:25]) + (" ..." if len(dirty) > 25 else ""))
    return "\n".join(out) + "\n" if out else ""


_TOKEN_RE = re.compile(r"`([A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*/?)`")


def stale_notes(notes_text, files):
    """Backticked paths in the hand-written notes that no longer exist."""
    rels = {f["rel"] for f in files}
    bases = {Path(r).name for r in rels}
    dirs = {r.rsplit("/", 1)[0] for r in rels if "/" in r}
    prefixes = {d for r in rels for d in (r.rsplit("/", i)[0] for i in range(1, r.count("/") + 1))}
    bad = []
    for m in _TOKEN_RE.finditer(notes_text):
        t = m.group(1)
        if not (re.search(r"\.(py|js|json|html|css|bat|yml|md|spec|txt)$", t) or t.endswith("/")):
            continue
        tt = t.rstrip("/")
        if tt in rels or tt in bases or tt in dirs or tt in prefixes or tt.startswith("_ai"):
            continue
        if tt in (".gitignore", "_ai"):
            continue
        # files the notes mention that live outside the scanned set (installed layout, user data)
        if tt in ("settings.json", "jobs.json", "gui_state.json", "videograbber.log",
                  "VideoGrabber.exe", "recovery.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe"):
            continue
        if tt not in bad:
            bad.append(tt)
    return bad


# ------------------------------------------------------------------ status file
STATUS_STUB = """# Status (hand-kept: use the todo / done commands or edit directly)

## Open
(nothing yet)

## Done (latest 20)
(nothing yet)
"""


def status_path(root):
    for base in (root, Path(__file__).resolve().parents[1]):
        if (base / STATUS_NAME).exists():
            return base / STATUS_NAME
    return root / STATUS_NAME


def _status_sections(text):
    m = re.search(r"^## Open\s*\n(.*?)^## Done[^\n]*\n(.*)\Z", text, re.S | re.M)
    if not m:
        return None
    head = text[: m.start()]
    open_items = [l for l in m.group(1).splitlines() if l.strip().startswith("- ")]
    done_items = [l for l in m.group(2).splitlines() if l.strip().startswith("- ")]
    return head, open_items, done_items


def _status_write(path, head, open_items, done_items):
    body = (head.rstrip() + "\n\n## Open\n" + ("\n".join(open_items) if open_items else "(nothing)")
            + "\n\n## Done (latest 20)\n" + ("\n".join(done_items[:20]) if done_items else "(nothing yet)") + "\n")
    path.write_text(body, encoding="utf-8", newline="\n")


def cmd_todo(root, args):
    path = status_path(root)
    text = path.read_text(encoding="utf-8") if path.exists() else STATUS_STUB
    parts = _status_sections(text) or _status_sections(STATUS_STUB)
    head, op, dn = parts
    op = [o for o in op if "nothing" not in o] + [f"- {args.text} (added {time.strftime('%Y-%m-%d')})"]
    _status_write(path, head, op, dn)
    print(f"added to {path.name}: {args.text}")
    return 0


def cmd_done(root, args):
    path = status_path(root)
    if not path.exists():
        print("no STATUS.md yet")
        return 1
    parts = _status_sections(path.read_text(encoding="utf-8"))
    if not parts:
        print("STATUS.md has no '## Open' / '## Done' sections")
        return 1
    head, op, dn = parts
    key = args.text.lower()
    hit = [o for o in op if key in o.lower()]
    if len(hit) != 1:
        print(("no open item matches: " if not hit else "more than one item matches: ") + args.text)
        return 1
    op.remove(hit[0])
    text = re.sub(r" \(added [0-9-]+\)$", "", hit[0][2:])
    dn.insert(0, f"- {text} (done {time.strftime('%Y-%m-%d')})")
    _status_write(path, head, op, dn)
    print(f"marked done: {text}")
    return 0


HOOK_TEXT = """#!/bin/sh
# installed by make_overview.py: refresh _ai/ after every commit
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 0
if [ -f make_overview.py ]; then
  (py -3 make_overview.py build -q || python make_overview.py build -q || python3 make_overview.py build -q) >/dev/null 2>&1
fi
exit 0
"""


def cmd_install_hook(root, _args):
    hooks = root / ".git" / "hooks"
    if not hooks.is_dir():
        print("no .git/hooks folder here; run this from the repo root")
        return 1
    hook = hooks / "post-commit"
    if hook.exists() and "make_overview.py" not in hook.read_text(encoding="utf-8", errors="replace"):
        print("a different post-commit hook already exists; not overwriting it")
        return 1
    hook.write_text(HOOK_TEXT, encoding="utf-8", newline="\n")
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    print("installed .git/hooks/post-commit: _ai/ now refreshes after every commit")
    return 0


def project_md(root, files):
    notes_path = Path(__file__).resolve().parents[1] / NOTES_NAME
    if not notes_path.exists():
        notes_path = root / NOTES_NAME
    notes = notes_path.read_text(encoding="utf-8", errors="replace") if notes_path.exists() \
        else f"# Video Grabber\n\n({NOTES_NAME} not found next to make_overview.py)\n"
    sp = status_path(root)
    status = sp.read_text(encoding="utf-8", errors="replace") if sp.exists() else ""
    stamp = time.strftime("%Y-%m-%d %H:%M")
    total_lines = sum(f["lines"] for f in files if f["status"] == "ok")
    parts = [notes.rstrip() + "\n"]
    if status:
        parts.append("\n---\n\n" + status.rstrip().replace("# Status", "## Status", 1) + "\n")
    parts.append(f"\n---\n\n# Auto-generated from the code (refreshed {stamp})\n")
    facts = facts_block(root, files)
    if facts.strip():
        parts.append("\n## Facts read from the code\n\n" + facts)
    routes = routes_block(files)
    if routes:
        parts.append("\n## HTTP routes (Flask)\n\n" + routes)
    changes = changes_block(root)
    if changes:
        parts.append("\n## Recent changes (git)\n\n" + changes)
    stale = stale_notes(notes + "\n" + status, files)
    if stale:
        parts.append("\n## Notes check\n\nThe hand-written notes mention these paths, which are not in the "
                     "repo any more. The notes may be out of date there: "
                     + ", ".join(f"`{t}`" for t in stale) + "\n")
    parts.append(f"\n## File map ({len(files)} files, {total_lines:,} lines)\n")
    parts.append(file_map(files))
    return "".join(parts)


def ensure_gitignored(root):
    gi = root / ".gitignore"
    line = OUT_DIR_NAME + "/"
    try:
        cur = gi.read_text(encoding="utf-8") if gi.exists() else ""
        if line not in [l.strip() for l in cur.splitlines()]:
            with open(gi, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(("" if cur.endswith("\n") or not cur else "\n") + line + "\n")
            print(f"added {line} to .gitignore")
    except OSError as e:
        print(f"could not update .gitignore ({e}); add '{line}' yourself")


def warn_secrets(files):
    for f in files:
        if f["text"] and SECRET_RE.search(f["text"]):
            print(f"WARNING: {f['rel']} looks like it contains a token or key. "
                  f"Check it before sharing the bundle.")


QUIET = False


def tokens(s):
    return len(s) // 4


def write(out_dir, name, text):
    p = out_dir / name
    p.write_text(text, encoding="utf-8", newline="\n")
    if QUIET:
        return p
    print(f"  {name:<14} {len(text) / 1024:>8.0f} KB  (~{tokens(text):,} tokens)")
    return p


# ------------------------------------------------------------------ commands
def cmd_build(root, args):
    quiet = getattr(args, "quiet", False)
    files = collect(root)
    read_all(root, files)
    ok = [f for f in files if f["status"] == "ok"]
    out_dir = root / OUT_DIR_NAME
    out_dir.mkdir(exist_ok=True)
    ensure_gitignored(root)
    if not quiet:
        print(f"scanned {len(files)} files ({len(ok)} bundled) in {root}")
    pm = project_md(root, files)
    if not quiet:
        m = re.search(r"## Notes check\n\n(.*?)\n", pm, re.S)
        if m:
            print("NOTE: " + m.group(1))
    write(out_dir, "PROJECT.md", pm)
    write(out_dir, "OUTLINE.md", outline_text(files))
    write(out_dir, "bundle.txt", bundle_text(ok, "Video Grabber full source bundle"))
    warn_secrets(ok)
    if quiet:
        return 0
    skipped = [f for f in files if f["status"] != "ok"]
    if skipped:
        print("not bundled: " + ", ".join(f"{f['rel']} ({f['status']})" for f in skipped))
    print("\nNew chat: paste PROJECT.md first. Attach bundle.txt only if the AI can take it;"
          "\notherwise run 'pick' for just the files a task needs.")


def cmd_pick(root, args):
    files = collect(root)
    pats = [p.lower().replace("\\", "/") for p in args.patterns]

    def hit(rel):
        r = rel.lower()
        return any(fnmatch.fnmatch(r, p) or p in r for p in pats)

    chosen = [f for f in files if hit(f["rel"])]
    if not chosen:
        print("no files matched: " + ", ".join(args.patterns))
        return 1
    read_all(root, chosen)
    ok = [f for f in chosen if f["status"] == "ok"]
    out_dir = root / OUT_DIR_NAME
    out_dir.mkdir(exist_ok=True)
    ensure_gitignored(root)
    name = "pick_" + re.sub(r"[^\w.-]+", "_", args.name or "files") + ".txt"
    print("matched:")
    for f in chosen:
        print(f"  {f['rel']}  ({f['lines']} lines)" if f["status"] == "ok"
              else f"  {f['rel']}  (skipped: {f['status']})")
    write(out_dir, name, bundle_text(ok, "Video Grabber selected files"))
    warn_secrets(ok)
    return 0


def cmd_extract(_root, args):
    src = Path(args.bundle)
    text = src.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    outdir = Path(args.outdir or (src.stem + "_extracted"))
    i, count = 0, 0
    while i < len(lines):
        m = HEADER_RE.match(lines[i])
        if not m:
            i += 1
            continue
        rel, n, flags = m.group(1), int(m.group(2)), m.group(3)
        body = lines[i + 1: i + 1 + n]
        end = lines[i + 1 + n] if i + 1 + n < len(lines) else ""
        if end != f"{END_PREFIX}{rel} #####":
            print(f"WARNING: {rel}: end marker not where expected, file skipped")
            i += 1
            continue
        content = "\n".join(body)
        if n and "noeol" not in flags:
            content += "\n"
        elif not n and "noeol" not in flags:
            content = ""
        if "crlf" in flags:
            content = content.replace("\n", "\r\n")
        dest = outdir / rel
        if outdir.resolve() not in dest.resolve().parents:
            print(f"WARNING: unsafe path {rel}, skipped")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content.encode("utf-8"))
            count += 1
        i += n + 2
    print(f"extracted {count} files to {outdir}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Video Grabber AI hand-off builder")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    sub = ap.add_subparsers(dest="cmd")
    bp = sub.add_parser("build", help="PROJECT.md, OUTLINE.md and bundle.txt (default)")
    bp.add_argument("-q", "--quiet", action="store_true")
    sub.add_parser("install-hook", help="refresh _ai/ after every git commit")
    for nm, hp in (("todo", "add an open item to STATUS.md"), ("done", "close an open item")):
        sp_ = sub.add_parser(nm, help=hp)
        sp_.add_argument("text")
    pk = sub.add_parser("pick", help="bundle only files matching these names/patterns")
    pk.add_argument("patterns", nargs="+")
    pk.add_argument("-n", "--name", default="")
    ex = sub.add_parser("extract", help="split a bundle back into files")
    ex.add_argument("bundle")
    ex.add_argument("outdir", nargs="?")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    global QUIET
    QUIET = bool(getattr(args, "quiet", False))
    fn = {"build": cmd_build, "pick": cmd_pick, "extract": cmd_extract,
          "install-hook": cmd_install_hook, "todo": cmd_todo, "done": cmd_done}[args.cmd or "build"]
    return fn(root, args) or 0


if __name__ == "__main__":
    sys.exit(main())
