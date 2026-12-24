// Sweep (v4.5.1): a rejected storage read used to abort this whole async block at
// the first await, leaving Save and Test dead. Reads now fall back to {} (and
// blobHookEnabled undefined means ON, matching content.js).
async function safeGet(keys) {
  try { return (await chrome.storage.local.get(keys)) || {}; } catch (e) { return {}; }
}
(async () => {
  const tokenInput = document.getElementById("token");
  const statusEl = document.getElementById("status");
  const interceptCheckbox = document.getElementById("interceptDownloads");
  const gestureCheckbox = document.getElementById("interceptNeedsGesture");
  const ignoreInput = document.getElementById("interceptIgnore");

  // B9 (v4.5.1): the change listener is registered BEFORE the first await so no
  // change can slip past it. If vgSettings changes while the initial read is
  // still in flight, that read holds an older snapshot: changedSinceLoad makes
  // the initial reads below skip their checkbox updates and their migration write.
  let changedSinceLoad = false;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes[VG_SETTINGS_KEY]) {
      changedSinceLoad = true;
      const nv = vgNormalize(changes[VG_SETTINGS_KEY].newValue);
      interceptCheckbox.checked = !!nv.interceptDownloads;
      gestureCheckbox.checked = nv.interceptNeedsGesture;
      if (document.activeElement !== ignoreInput) ignoreInput.value = nv.interceptIgnore;
    }
  });

  const { apiToken } = await safeGet("apiToken");
  if (apiToken) tokenInput.value = apiToken;
  // Batch 3: the switch lives in vgSettings (vgsettings.js) — the same value
  // the popup's Downloads toggle edits, and the one background.js reads.
  // The old standalone "interceptDownloads" key is only a migration
  // fallback: if vgSettings has never carried the switch, adopt the legacy
  // value once (mirrors the migration in background.js).
  {
    const stored = await safeGet([VG_SETTINGS_KEY, "interceptDownloads"]);
    const rawVg = stored[VG_SETTINGS_KEY];
    if (changedSinceLoad) {
      // B9: a newer value already reached the checkbox through the listener.
    } else if (!(rawVg && typeof rawVg.interceptDownloads === "boolean")
        && typeof stored.interceptDownloads === "boolean") {
      const adopted = vgNormalize({ ...(rawVg || {}), interceptDownloads: stored.interceptDownloads });
      try { await chrome.storage.local.set({ [VG_SETTINGS_KEY]: adopted }); } catch (e) {}
      interceptCheckbox.checked = adopted.interceptDownloads;
    } else {
      interceptCheckbox.checked = !!vgNormalize(rawVg).interceptDownloads;
    }
  }
  interceptCheckbox.addEventListener("change", async () => {
    const cur = vgNormalize((await chrome.storage.local.get(VG_SETTINGS_KEY))[VG_SETTINGS_KEY]);
    await chrome.storage.local.set({
      [VG_SETTINGS_KEY]: { ...cur, interceptDownloads: interceptCheckbox.checked },
    });
  });
  // v4.4: the click-required switch and the ignore list live in vgSettings too.
  {
    const cur = vgNormalize((await safeGet(VG_SETTINGS_KEY))[VG_SETTINGS_KEY]);
    if (!changedSinceLoad) {   // B9: never paint a stale snapshot over a newer value
      gestureCheckbox.checked = cur.interceptNeedsGesture;
      ignoreInput.value = cur.interceptIgnore;
    }
  }
  async function saveVg(patch) {
    // Write path: a failed read must throw, not fall back to defaults and overwrite every setting.
    const cur = vgNormalize((await chrome.storage.local.get(VG_SETTINGS_KEY))[VG_SETTINGS_KEY]);
    await chrome.storage.local.set({ [VG_SETTINGS_KEY]: vgNormalize({ ...cur, ...patch }) });
  }
  gestureCheckbox.addEventListener("change", () => saveVg({ interceptNeedsGesture: gestureCheckbox.checked }));
  ignoreInput.addEventListener("change", () => saveVg({ interceptIgnore: ignoreInput.value }));
  // Keeping this page honest when the popup toggle flips a switch meanwhile is
  // the onChanged listener registered at the top of this file (B9).

  const blobHookCheckbox = document.getElementById("blobHookEnabled");
  const { blobHookEnabled } = await safeGet("blobHookEnabled");
  blobHookCheckbox.checked = blobHookEnabled !== false;
  blobHookCheckbox.addEventListener("change", async () => {
    await chrome.storage.local.set({ blobHookEnabled: blobHookCheckbox.checked });
  });

  // Connection check. The token you actually have is tried first; pairing is
  // only requested when it does not work.
  const BASE = "http://127.0.0.1:5757";
  const say = (text, cls) => { statusEl.textContent = text; statusEl.className = cls; };
  const accepted = async (token) =>
    !!token && (await fetch(`${BASE}/diskspace`, { headers: { "X-API-Token": token } })).ok;

  async function check(mayPair) {
    try {
      const token = tokenInput.value.trim();
      if (await accepted(token)) {
        if (mayPair) await chrome.storage.local.set({ apiToken: token });
        return say("Connected ✓", "ok");
      }
      if (!mayPair) {
        const ping = await fetch(`${BASE}/ping`);
        if (!ping.ok) throw new Error("no response");
        return say(token ? "App running, but it rejects this token. Press Test connection."
                         : "App running, not paired yet. Press Test connection.", "bad");
      }
      const res = await fetch(`${BASE}/pair`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.token) {
        tokenInput.value = data.token;
        await chrome.storage.local.set({ apiToken: data.token });
        return say("Paired ✓", "ok");
      }
      say((token ? "Token rejected. Copy it again from the app's Tools menu."
                 : "Pairing refused. Copy the token from the app's Tools menu.")
          + ` (${data.error || res.status})`, "bad");
    } catch (e) {
      say("App not running. Launch Video Grabber, then press Test connection.", "bad");
    }
  }

  const testBtn = document.getElementById("test");
  testBtn.addEventListener("click", async () => {
    testBtn.disabled = true;
    say("Contacting app…", "");
    await check(true);
    testBtn.disabled = false;
  });
  check(false);

  document.getElementById("save").addEventListener("click", async () => {
    const value = tokenInput.value.trim();
    if (!value) {
      statusEl.textContent = "Paste a token first.";
      statusEl.className = "bad";
      return;
    }
    await chrome.storage.local.set({ apiToken: value });
    statusEl.textContent = "Saved ✓ — try downloading something.";
    statusEl.className = "ok";
  });
})();
