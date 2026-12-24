"""Screenshot the extension, then zip those with the app snapshots
(press Ctrl+Shift+P in the app on each screen first)."""
import os, time, zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
out = Path(os.environ["USERPROFILE"]) / "Downloads" / "VideoGrabber" / "snapshots"
out.mkdir(parents=True, exist_ok=True)
# Stand-in for the chrome API, so pages render outside the browser.
STUB = """const f=()=>{const p=new Proxy(function(){},{get:(t,k)=>k==='then'?undefined:
k==='getManifest'?()=>({version:'dev'}):k==='addListener'?()=>{}:f(),
apply:(t,s,a)=>{const c=a[a.length-1];if(typeof c==='function')c({});return Promise.resolve({})}});return p};
window.chrome=f();"""
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    page = browser.new_page(viewport={"width": 400, "height": 640})
    page.add_init_script(STUB)
    for html in sorted((root / "extension").glob("*.html")):
        page.goto(html.as_uri()); page.wait_for_timeout(1000)
        page.screenshot(path=out / f"ext_{html.stem}.png", full_page=True)
        for i, tab in enumerate(page.locator("[role=tab]:visible, #btnCog:visible").all()[:8]):
            try:
                tab.click(timeout=1000); page.wait_for_timeout(400)
                page.screenshot(path=out / f"ext_{html.stem}_{i}.png", full_page=True)
            except Exception:
                pass
    browser.close()
z = out.parent / f"ui-snapshots-{time.strftime('%m%d-%H%M')}.zip"
with zipfile.ZipFile(z, "w") as zf:
    for f in out.glob("*.png"):
        zf.write(f, f.name)
print("Made", z)
