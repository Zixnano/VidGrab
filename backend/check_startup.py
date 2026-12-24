"""Build check: import every app module, then open the real window and close it."""
import faulthandler
import importlib
import os
import pathlib
import sys
import tempfile
import traceback

here = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(here))
bad = []
for path in sorted(here.glob("gui_*.py")) + sorted(here.glob("sticker_*.py")):
    try:
        importlib.import_module(path.stem)
    except Exception:
        traceback.print_exc()
        bad.append(path.stem)

code = 1
if not bad:
    faulthandler.dump_traceback_later(90, exit=True)   # a hang fails the build
    try:
        import settings
        from gui_main import launch_gui
        home = pathlib.Path(tempfile.mkdtemp())
        settings.set_paths(home)
        os.environ["VG_SELFTEST"] = "1"
        code = launch_gui(home_dir=home)
    except Exception:
        traceback.print_exc()
print("startup check:", "ok" if code == 0 else "FAILED " + ", ".join(bad))
sys.stdout.flush()
os._exit(code)     # background threads must not keep the build waiting
