"""Rules, subscriptions, off-peak and vault logic."""
import json, sys, types
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("PySide6")
import gui_auto, gui_vault, gui_v15, jobs, settings

def test_channel_links_point_at_videos():
    assert gui_auto.videos_url("https://www.youtube.com/@name") == "https://www.youtube.com/@name/videos"
    assert gui_auto.videos_url("https://www.youtube.com/playlist?list=x") == "https://www.youtube.com/playlist?list=x"

def test_failed_first_check_downloads_no_back_catalogue(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    calls = []
    class Fake:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download):
            calls.append(url)
            if len(calls) == 1:
                raise OSError("offline")
            return {"entries": [{"url": f"https://v/{len(calls)}"}, {"url": "https://v/old"}]}
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=Fake))
    a = gui_auto.Auto.__new__(gui_auto.Auto)
    a.subs, a.found, a.busy = {"u": {"seen": [], "last": 0}}, [], True
    a.check(["u"]); a.check(["u"])
    assert a.found == []
    a.check(["u"])
    assert a.found == ["https://v/3"]

def test_offpeak_forgets_deleted_and_hand_resumed_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "JOBS", {"p": {"status": "paused"}, "d": {"status": "done"}})
    o = gui_v15.OffPeak.__new__(gui_v15.OffPeak)
    o.data, o.file = {"held": ["p", "d", "gone"]}, tmp_path / "o.json"
    o.prune()
    assert o.data["held"] == ["p"]

def test_vault_follows_a_moved_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    first, second = tmp_path / "a.bin", tmp_path / "b.bin"
    first.write_bytes(b"x")
    job = {"status": "done", "dest": str(first), "filename": "a.bin", "url": "https://x/a", "category": "Other"}
    monkeypatch.setattr(jobs, "JOBS", {"1": job})
    monkeypatch.setattr(gui_vault, "JOBS", jobs.JOBS)
    monkeypatch.setattr(gui_vault, "_path_for", lambda j: Path(j["dest"]))
    gui_vault.index_new()
    first.rename(second); job["dest"] = str(second)
    gui_vault.index_new()
    c = gui_vault.db()
    assert c.execute("SELECT path FROM files").fetchall() == [(str(second),)]
    c.close()

def test_sticker_effects_change_the_shape_and_shade():
    pytest.importorskip("numpy")
    from PIL import Image
    from sticker_art import render
    cut = Image.new("RGBA", (120, 120), (200, 80, 80, 255))
    plain = render(cut, outline=10, seed=3)
    ripped = render(cut, outline=10, tear=14, seed=3)
    creased = render(cut, outline=10, crinkle=80, seed=3)
    assert plain.getpixel((plain.width // 2, plain.height // 2))[:3] == (200, 80, 80)
    assert ripped.size != plain.size
    assert creased.convert("RGB").tobytes() != plain.convert("RGB").tobytes()
