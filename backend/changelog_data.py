"""Every release, newest first. The welcome screen, What's New and the GitHub
release notes all read this file. Add entries with add_change.py (push.bat runs it)."""

ENTRIES = [
    {"version": "16.5", "date": "Dec 25, 2026", "changes": [
        "List, Grid and Cards views, with columns that fit the window",
        "Click a column header to sort, hide or choose columns",
        "All of your download history now loads, not only the newest 100",
        "Ctrl+K search, and 10 seconds to undo a remove or delete",
        "One Filter button for website and date",
        "The Filter menu is small now, with a searchable, scrolling site list",
        "Menus slide into place while you drag them",
        "Grid and Cards views can multi-select and drag files out; Cards still swipe",
        "Drag the top menus into any order; Look is now View",
        "Stickers bend over the shell, with 8 border styles set per sticker",
        "New welcome screen and a detailed changelog",
        "Buttons press in, dialogs and menus fade, stickers peel and slap down",
        "Fixed: browsing a big picture folder could crash the app (no more Windows file dialogs, pictures are read by ffmpeg)",
        "Theme Engine fills from your image at once, Save closes it, plus paste and delete",
        "Customize shell has its own screen",
        "A and B stay diagonal on every shell color, with a setting for other layouts",
        "Menus open instantly and Settings opens faster; one arrow on the Filter button",
        "Five new shell colors, some with their own A and B layout",
        "Backup and restore, startup options and a Help page in Settings",
        "Fixed: blank list columns, gap in Grid view, stretched Text size slider",
    ]},
]


def markdown(entries=None):
    out = []
    for e in (ENTRIES if entries is None else entries):
        out.append(f"### v{e['version']}, {e['date']}")
        out += [f"- {c}" for c in e["changes"]]
        out.append("")
    return "\n".join(out)
