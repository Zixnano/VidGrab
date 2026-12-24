"""One-time tidy of the repo root. Shows the plan, backs up, then moves.
Run from the repo root (tidy.bat does that)."""
import re, shutil, sys, time, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ["push.bat", "update_bundle.bat", "make_overview.bat", "make_overview.py", "snapshot.bat", "snapshot.py"]
OLD = ["move_docs.bat", "remove_companion.bat"]                  # one-time jobs, already done
DOCS = {"STATUS.md": "STATUS.md", "PROJECT_NOTES.md": "PROJECT_NOTES.md", "README (2).md": "README_old.md"}
MENU = [("Push to GitHub", "push.bat"), ("Update the code bundle", "update_bundle.bat"),
        ("Make project overview", "make_overview.bat"), ("Screenshot the app and extension", "snapshot.bat")]
PY_ROOTS = [(r"Path\(__file__\)\.resolve\(\)\.parent\b", "Path(__file__).resolve().parents[1]"),
            (r"Path\(__file__\)\.parent\b", "Path(__file__).resolve().parents[1]"),
            (r"os\.path\.dirname\(os\.path\.abspath\(__file__\)\)", "os.path.dirname(os.path.dirname(os.path.abspath(__file__)))")]
OUTPUT = "everything_bundle.txt"

def rewrite(name, text):
    """Point a script that now lives in tools/ back at the repo root. None = not sure, leave it."""
    moved_docs = [d for d in DOCS if d != "README (2).md"]
    if name.endswith(".py"):
        for pattern, new in PY_ROOTS:
            text = re.sub(pattern, new, text)
        if len(re.findall(r"__file__", text)) != len(re.findall(r"parents\[1\]|dirname\(os\.path\.dirname", text)):
            return None
        for d in moved_docs:
            text = re.sub(rf"(['\"]){re.escape(d)}\1", rf"\1docs/{d}\1", text)
        return re.sub(rf"(['\"]){re.escape(OUTPUT)}\1", rf"\1_ai/{OUTPUT}\1", text)
    for t in TOOLS:                       # %~dp0script.py first, then every other %~dp0
        text = text.replace("%~dp0" + t, "%~dp0..\\tools\\" + t)
    text = re.sub(r"%~dp0(?!\.\.)", lambda _: "%~dp0..\\", text)
    for t in TOOLS:
        text = re.sub(rf"(?<![\\/\w]){re.escape(t)}", lambda _, t=t: "tools\\" + t, text)
    for d in moved_docs:
        text = re.sub(rf"(?<![\\/\w]){re.escape(d)}", lambda _, d=d: "docs\\" + d, text)
    text = re.sub(rf"(?<![\\/\w]){re.escape(OUTPUT)}", lambda _: "_ai\\" + OUTPUT, text)
    # A script without its own "cd" must still run from the repo root.
    if not re.search(r"(?im)^\s*(cd|pushd)\b", text):
        nl = "\r\n" if "\r\n" in text else "\n"
        text = re.sub(r"(?i)\A(@echo off\r?\n)?", lambda m: (m[1] or "") + 'cd /d "%~dp0..\\"' + nl, text, count=1)
    return text

def plan():
    moves, edits, kept = [], {}, []
    for name in TOOLS:
        src = ROOT / name
        if not src.is_file():
            continue
        new = rewrite(name, src.read_bytes().decode("utf-8", "surrogateescape"))
        if new is None:
            kept.append(name)
        else:
            moves.append((name, f"tools/{name}")); edits[f"tools/{name}"] = new
    # Keep a .bat next to the .py it runs.
    for name in kept[:]:
        partner = name[:-3] + ".bat"
        if (partner, f"tools/{partner}") in moves:
            moves.remove((partner, f"tools/{partner}")); edits.pop(f"tools/{partner}"); kept.append(partner)
    moves += [(n, f"tools/old/{n}") for n in OLD if (ROOT / n).is_file()]
    moves += [(n, f"docs/{v}") for n, v in DOCS.items() if (ROOT / n).is_file()]
    if (ROOT / OUTPUT).is_file():
        moves.append((OUTPUT, f"_ai/{OUTPUT}"))
    clash = [dst for _, dst in moves if (ROOT / dst).exists() and not dst.startswith("_ai/")]
    moves = [(s, d) for s, d in moves if d not in clash]
    return moves, edits, kept, clash

def main():
    if not (ROOT / "backend").is_dir():
        sys.exit("Put tidy.py in the repo root (the folder with backend and extension).")
    moves, edits, kept, clash = plan()
    if not moves:
        print("Already tidy."); return
    print("Plan:"); [print(f"  {s}  ->  {d}") for s, d in moves]
    for name in kept:
        print(f"  staying put (could not safely adjust its paths): {name}")
    for dst in clash:
        print(f"  skipped, already exists: {dst}")
    if "--yes" not in sys.argv and input("Go ahead? (y/n) ").strip().lower() != "y":
        return
    backup = ROOT.parent / f"{ROOT.name}_before_tidy_{time.strftime('%m%d_%H%M%S')}.zip"
    with zipfile.ZipFile(backup, "w") as z:
        for s, _ in moves:
            z.write(ROOT / s, s)
    for s, d in moves:
        target = ROOT / d
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(ROOT / s), str(target))
        if d in edits:
            target.write_bytes(edits[d].encode("utf-8", "surrogateescape"))
    lines = ["@echo off", 'cd /d "%~dp0"', ":menu", "cls", "echo Video Grabber", "echo."]
    items = [(label, f) for label, f in MENU if (ROOT / "tools" / f).is_file() or (ROOT / f).is_file()]
    lines += [f"echo   {i}. {label}" for i, (label, _) in enumerate(items, 1)] + ["echo   0. Close", "echo.",
              'set "n="', 'set /p n=Pick a number: ', 'if "%n%"=="0" exit /b']
    for i, (_, f) in enumerate(items, 1):
        path = f"tools\\{f}" if (ROOT / "tools" / f).is_file() else f
        lines.append(f'if "%n%"=="{i}" cmd /c "{path}"')
    lines += ['cd /d "%~dp0"', "goto menu"]
    (ROOT / "vg.bat").write_bytes(("\r\n".join(lines) + "\r\n").encode())
    ignore = ROOT / ".gitignore"
    text = ignore.read_text("utf-8") if ignore.exists() else ""
    if OUTPUT not in text:
        ignore.write_text(text.rstrip("\n") + f"\n{OUTPUT}\n", "utf-8")
    print(f"\nDone. Double-click vg.bat from now on.\nBackup: {backup}")

if __name__ == "__main__":
    main()
