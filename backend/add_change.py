"""Changelog maker. push.bat runs it before committing.

  python add_change.py                  make sure this push has an entry
  python add_change.py --notes FILE     write the newest entry for the release page
"""
import datetime
import pprint
import subprocess
import sys
from pathlib import Path

import changelog_data

DATA = Path(__file__).with_name("changelog_data.py")


def git(*args):
    return subprocess.run(["git", "-C", str(DATA.parent), *args],
                          capture_output=True, text=True).stdout.strip()


def save(entries):
    text = DATA.read_text("utf-8")
    start, end = text.index("ENTRIES = ["), text.index("\n\ndef markdown")
    body = "ENTRIES = " + pprint.pformat(entries, width=96, sort_dicts=False) + "\n"
    DATA.write_text(text[:start] + body + text[end:], "utf-8")


def main():
    if "--notes" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--notes") + 1])
        out.write_text(changelog_data.markdown(changelog_data.ENTRIES[:1]), "utf-8")
        return 0
    changed = git("status", "--porcelain")
    if not changed:
        return 0                                    # nothing to commit
    if "changelog_data.py" in changed:
        print("Changelog entry for this push:\n")
        print(changelog_data.markdown(changelog_data.ENTRIES[:1]))
        return 0
    print("Changed files:\n" + changed + "\n")
    print("What changed for the person using the app? One line each, empty line to finish.")
    lines = []
    while True:
        line = input("- ").strip()
        if not line:
            break
        lines.append(line)
    if not lines:
        print("No changelog entry, so nothing was pushed.")
        return 1
    newest = changelog_data.ENTRIES[0]["version"]
    version = input(f"Version [{newest}]: ").strip() or newest
    today = f"{datetime.date.today():%b %d, %Y}"
    entries = [dict(e) for e in changelog_data.ENTRIES]
    if version == newest:
        entries[0] = {"version": version, "date": today,
                      "changes": lines + entries[0]["changes"]}
    else:
        entries.insert(0, {"version": version, "date": today, "changes": lines})
    save(entries)
    return 0


if __name__ == "__main__":
    sys.exit(main())
