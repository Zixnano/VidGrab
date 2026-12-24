"""Panel under the table when several rows are selected (v14)."""

from collections import Counter

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from failures import failure_label
from gui_common import fmt_bytes

_ORDER = ("downloading", "queued", "paused", "stopped", "error", "done", "skipped")
# Which statuses each batch action applies to.
ACTIONS = {
    "resume": ("paused", "stopped", "error"),
    "pause": ("downloading",),
    "stop": ("downloading", "paused", "queued"),
}


def selection_summary(rows):
    """Plain dict for the panel (no widgets, so it can be tested)."""
    counts = Counter(str(j.get("status")) for j in rows)
    total = sum(j.get("size_total") or 0 for j in rows)
    done = sum(j.get("size_done") or 0 for j in rows)
    unknown = sum(1 for j in rows if not j.get("size_total"))
    reasons = Counter(x for x in (failure_label(j) for j in rows) if x)
    keys = [k for k in _ORDER if k in counts] + sorted(set(counts) - set(_ORDER))
    return {
        "title": f"{len(rows)} downloads selected",
        "size": (f"Total size: {fmt_bytes(total) if total else 'unknown'}"
                 f"  |  Downloaded: {fmt_bytes(done) if done else '0 B'}"
                 + (f"  |  {unknown} with unknown size" if unknown and total else "")),
        "status": ",  ".join(f"{counts[k]} {k}" for k in keys),
        "reasons": ",  ".join(f"{n} x {r}" for r, n in reasons.most_common()),
        "counts": {a: sum(counts[s] for s in st) for a, st in ACTIONS.items()},
    }


class SelectionPane(QFrame):
    action_clicked = Signal(str)     # "resume" | "pause" | "stop"
    copy_clicked = Signal()
    remove_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DetailPane")
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 10)
        root.setSpacing(6)
        self.title = QLabel("")
        self.title.setObjectName("DetailTitle")
        root.addWidget(self.title)
        self.lines = []
        for _ in range(3):
            lab = QLabel("")
            lab.setObjectName("DetailSub")
            lab.setWordWrap(True)
            root.addWidget(lab)
            self.lines.append(lab)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.buttons = {}
        for key, text in (("resume", "Resume / Retry"), ("pause", "Pause"), ("stop", "Stop")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, k=key: self.action_clicked.emit(k))
            row.addWidget(b)
            self.buttons[key] = (b, text)
        for text, sig in (("Copy links", self.copy_clicked), ("Remove", self.remove_clicked)):
            b = QPushButton(text)
            b.clicked.connect(sig)
            row.addWidget(b)
        row.addStretch(1)
        root.addLayout(row)
        root.addStretch(1)

    def set_rows(self, rows):
        info = selection_summary(rows)
        self.title.setText(info["title"])
        for lab, key in zip(self.lines, ("size", "status", "reasons")):
            lab.setText(info[key])
            lab.setVisible(bool(info[key]))
        for key, (b, text) in self.buttons.items():
            n = info["counts"][key]
            b.setText(f"{text} ({n})" if n else text)
            b.setEnabled(bool(n))
