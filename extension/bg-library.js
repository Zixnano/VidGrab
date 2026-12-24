// bg-library.js (v4.5.1, M1): remembers sniffed media across tabs and sessions.
// Loaded by background.js after bg-features.js. Stores {host: [{url, filename, title,
// size, contentType, firstSeen, lastSeen}]} under vgSniffedLibrary, pruned at 30 days
// and capped at 200 entries (VGCORE.libraryMerge). Only video, audio and stream items
// are kept; images, documents and segments are not.
(function () {
  "use strict";
  const B = self.VGBG, C = self.VGCORE, L = self.VGLOG;
  if (!B || !C || !L || !B.store) return;
  const KEY = "vgSniffedLibrary", KEPT = { video: 1, audio: 1, stream: 1 };
  let pending = new Map(), timer = null;

  // Writes are debounced: a page that sniffs a burst of items causes one write.
  // All writes (flush and forget) use the per-key lock, so a prune can never
  // interleave with a Forget.
  async function flush() {
    timer = null;
    const batch = Array.from(pending.values()); pending = new Map();
    if (!batch.length) return;
    try {
      // v4.5.2: bounded, so a stalled storage write can't hang the worker.
      await Promise.race([
        B.store.update(KEY, {}, (lib) => C.libraryMerge(lib, batch, Date.now())),
        new Promise((_, rej) => setTimeout(() => rej(new Error("library write timed out")), 5000)),
      ]);
    }
    catch (e) { L.warn("library", "write failed", e); }
  }
  B.flushLibrary = flush;

  B.listen("item", async ({ tabId, item }) => {
    try {
      if (!item || !item.url || !/^https?:/i.test(item.url)) return;
      if (!KEPT[C.kindOf(item)]) return;
      if (/^(ts|m4s|m2ts|mts)$/.test(C.extOf(item.url))) return;
      const t = await B.tabInfo(tabId);
      pending.set(item.url, { url: item.url, filename: B.decodeName(item.url), title: t.title || "", size: item.size || 0, contentType: item.contentType || "" });
      if (!timer) timer = setTimeout(flush, 500);
    } catch (e) { L.warn("library", "item handler failed", e); }
  });

  B.on("LIB_FORGET", async (msg) => {
    const spec = { url: msg.url ? String(msg.url) : "", host: msg.host ? String(msg.host).toLowerCase() : "" };
    if (!spec.url && !spec.host) return { ok: false, error: "Nothing to forget." };
    // A pending (not yet written) copy of the forgotten entry must not come back.
    for (const [u, e] of Array.from(pending)) if (u === spec.url || (spec.host && C.hostOf(e.url) === spec.host)) pending.delete(u);
    let removed = 0;
    await B.store.update(KEY, {}, (lib) => { const before = Object.values(lib || {}).flat().length; const out = C.libraryForget(lib, spec); removed = before - Object.values(out).flat().length; return out; });
    return { ok: true, removed };
  });
  L.info("library", "bg-library ready");
})();
// companion-anim.js: the same frame sequencing the desktop app uses (backend/companion/animation.py).
// Timing comes from the manifest ("animation"), so both sides stay in step. Pure, no DOM.
(function (root) {
  "use strict";
  const DEFAULTS = {
    fps: { idle: 4, content: 4, happy: 4, curious: 3, sleeping: 2, sad: 2, excited: 6, celebrating: 6, wobble: 5, cracked: 4 },
    bob: { idle: [900, 1], content: [900, 1], happy: [500, 1], curious: [700, 1], sleeping: [1600, 1], sad: [0, 0],
           excited: [350, 2], celebrating: [300, 3], wobble: [0, 0], cracked: [500, 1] },
    blink_period_ms: 4700,
    blink_hold_ms: 150,
  };

  function mergeCfg(animation) {
    const out = { fps: { ...DEFAULTS.fps }, bob: { ...DEFAULTS.bob },
                  blink_period_ms: DEFAULTS.blink_period_ms, blink_hold_ms: DEFAULTS.blink_hold_ms };
    if (animation) {
      if (animation.fps) Object.assign(out.fps, animation.fps);
      if (animation.bob) Object.assign(out.bob, animation.bob);
      if (animation.blink_period_ms) out.blink_period_ms = animation.blink_period_ms;
      if (animation.blink_hold_ms) out.blink_hold_ms = animation.blink_hold_ms;
    }
    return out;
  }

  function Animator(entry, animation) {
    this.entry = entry || {};
    this.cfg = mergeCfg(animation);
  }
  Animator.prototype.framesFor = function (pose) {
    const frames = this.entry.frames || {};
    const seq = frames[pose] || frames.idle || [0];
    return seq.map((n) => Number(n) | 0);
  };
  Animator.prototype.blinkActive = function (t) {
    const period = Math.max(1000, Number(this.cfg.blink_period_ms) | 0);
    const hold = Math.max(50, Number(this.cfg.blink_hold_ms) | 0);
    return ((t * 1000) % period) >= period - hold;
  };
  // returns { index, dy }: frame number in the sheet and the vertical bob in sprite pixels
  Animator.prototype.frame = function (pose, t) {
    const seq = this.framesFor(pose);
    const fps = Number(this.cfg.fps[pose]) || 4;
    let index = seq[Math.floor(t * fps) % seq.length];
    const blink = this.entry.blink;
    if (blink !== null && blink !== undefined && (pose === "idle" || pose === "content") && this.blinkActive(t)) index = Number(blink) | 0;
    const bob = this.cfg.bob[pose] || [0, 0];
    let dy = 0;
    if (bob[0] && bob[1]) dy = Math.floor((t * 1000) / bob[0]) % 2 ? (bob[1] | 0) : 0;
    return { index, dy };
  };
  function sheetCell(index, columns, size) {
    const cols = Math.max(1, columns | 0), s = size || 64;
    return { x: (index % cols) * s, y: Math.floor(index / cols) * s };
  }

  const api = { Animator, sheetCell };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.VGCAnim = api;
})(typeof self !== "undefined" ? self : this);
// companion-panel.js: adds a "Pal" tab to the popup and side panel. Load it after panel.js and
// companion-anim.js. It does not edit panel.js: it adds its own nav button and pane to the same
// containers and hides itself when any other tab is chosen. Every value from the app goes in with
// textContent, never innerHTML. All data comes from the background worker (COMPANION_* messages);
// when the app is off or unreachable the tab says so and never invents progress.
(function () {
  "use strict";
  const C = window.VGCORE, X = window.VGCHROME, A = window.VGCAnim;
  if (!C || !X || !A) return;
  const $ = (id) => document.getElementById(id);
  const nav = $("vgnav"), mount = $("vgviews");
  if (!nav || !mount) return;                              // panel.js has not built the shell

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const k of Object.keys(attrs || {})) {
      const v = attrs[k];
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (v === true) el.setAttribute(k, "");
      else el.setAttribute(k, String(v));
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return el;
  }
  const send = (msg) => X.send(msg);

  // ----------------------------------------------------------------- styles --
  const style = document.createElement("style");
  style.textContent = [
    ".vgc-stage{display:flex;flex-direction:column;align-items:center;padding:10px 6px 4px;border:1px solid var(--bd);background:var(--panel);border-radius:var(--r);margin-bottom:8px}",
    ".vgc-sprite{width:128px;height:134px;position:relative;overflow:hidden}",
    ".vgc-sprite i{position:absolute;left:0;top:3px;width:128px;height:128px;background-repeat:no-repeat;image-rendering:pixelated}",
    ".vgc-name{font-size:14px;font-weight:700;margin:2px 0 0}",
    ".vgc-sub{font-size:11px;color:var(--mu);margin:2px 0 6px;text-align:center}",
    ".vgc-say{font-size:12px;padding:6px 10px;border:1px solid var(--bd-hi,var(--bd));border-radius:12px;background:var(--elev);margin:4px 0 2px;max-width:100%;text-align:center}",
    ".vgc-need{display:grid;grid-template-columns:70px 1fr 28px;gap:6px;align-items:center;font-size:11px;color:var(--mu);margin:3px 0}",
    ".vgc-need b{font-weight:400;text-align:right}",
    ".vgc-acts{display:flex;gap:5px;margin:8px 0}",
    ".vgc-acts button{flex:1}",
    ".vgc-note{font-size:11px;color:var(--mu);margin-top:6px}",
  ].join("\n");
  document.head.append(style);

  // ------------------------------------------------------------- nav + pane --
  const btn = h("button", { id: "nav-pal", role: "tab", "aria-selected": "false", "aria-controls": "pane-pal", tabindex: "0", text: "Pal", onclick: open });
  nav.append(btn);
  const pane = h("section", { id: "pane-pal", class: "pview", role: "tabpanel", "aria-labelledby": "nav-pal" });
  mount.append(pane);

  let animTimer = null, pollTimer = null, t0 = performance.now();
  let manifest = null, snap = null, sprite = { name: "", url: "", entry: null }, animator = null, animKey = "";
  let spriteEl = null, toastText = "", lastSig = null;

  function open() {
    for (const b of nav.querySelectorAll("button")) { const on = b === btn; b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1; }
    if ($("mainView")) $("mainView").style.display = "none";
    if ($("settingsView")) $("settingsView").style.display = "none";
    for (const p of mount.querySelectorAll(".pview")) p.classList.toggle("on", p === pane);
    start();
  }
  function stop() {
    clearInterval(animTimer); clearInterval(pollTimer); animTimer = pollTimer = null;
    pane.classList.remove("on");
    btn.setAttribute("aria-selected", "false");
  }
  // Another tab (or the settings cog) was chosen: panel.js shows its own pane, we step aside.
  nav.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b && b !== btn) stop(); }, true);
  nav.addEventListener("keydown", (e) => { if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && pane.classList.contains("on")) stop(); }, true);
  const cog = $("btnCog");
  if (cog) cog.addEventListener("click", stop);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { clearInterval(animTimer); clearInterval(pollTimer); animTimer = pollTimer = null; }
    else if (pane.classList.contains("on")) start();
  });

  function start() {
    t0 = performance.now();
    refresh(true);
    clearInterval(pollTimer);
    pollTimer = setInterval(() => refresh(false), 5000);
  }
  function startAnim() {
    clearInterval(animTimer);
    if (snap && snap.enabled && snap.animations !== false) animTimer = setInterval(paint, 100);
  }

  // ---------------------------------------------------------------- loading --
  async function refresh(force) {
    const [s, m] = await Promise.all([send({ type: "COMPANION_STATE" }), manifest ? Promise.resolve({ ok: true, data: manifest }) : send({ type: "COMPANION_MANIFEST" })]);
    if (!s || !s.ok) { lastSig = null; render({ error: (s && s.error) || "Could not reach the app.", offline: !!(s && s.offline) }); return; }
    if (m && m.ok) manifest = m.data;
    snap = s.data;
    const sig = JSON.stringify(snap) + "|" + (manifest ? 1 : 0) + "|" + (sprite.url ? 1 : 0);
    if (!force && !toastText && sig === lastSig) return;     // nothing changed: do not rebuild the pane
    lastSig = sig;
    if (snap.enabled && manifest) await ensureSprite();
    render();
  }

  async function ensureSprite() {
    const stage = snap.stage;
    const entry = stage === "egg" ? manifest.egg : (manifest.species || []).find((x) => x.id === snap.species) || (manifest.species || [])[0];
    if (!entry) return;
    if (sprite.name !== entry.sheet || !sprite.url) {
      const r = await send({ type: "COMPANION_SPRITE", name: entry.sheet });
      if (r && r.ok) sprite = { name: entry.sheet, url: r.data.dataUrl, entry };
    }
    sprite.entry = entry;
    const key = snap.species + "|" + stage;
    if (key !== animKey) { animator = new A.Animator(entry, manifest.animation); animKey = key; }
  }

  // --------------------------------------------------------------- rendering --
  function need(label, value) {
    return h("div", { class: "vgc-need" }, h("span", { text: label }), h("div", { class: "bar" }, h("i", { style: "width:" + Math.max(0, Math.min(100, value)) + "%" })), h("b", { text: String(value) }));
  }

  function render(problem) {
    pane.textContent = "";
    spriteEl = null;
    clearInterval(animTimer); animTimer = null;
    if (problem) {
      toastText = "";
      pane.append(h("div", { class: "pmsg warn", text: problem.offline ? "The Video Grabber app is not running, so your pal is asleep." : problem.error }));
      return;
    }
    if (!snap.enabled) {
      pane.append(h("div", { class: "vgc-stage" },
        h("div", { class: "vgc-name", text: "Your companion is off" }),
        h("div", { class: "vgc-sub", text: "Turn it on to hatch an egg, earn XP from downloads, and play mini-games on the handheld." }),
        h("button", { class: "pbtn pri", text: "Turn on companion", onclick: () => act("enable") })));
      return;
    }
    spriteEl = h("i", {});
    const nxt = snap.next_stage;
    pane.append(
      h("div", { class: "vgc-stage" },
        h("div", { class: "vgc-sprite" }, spriteEl),
        h("div", { class: "vgc-name", text: snap.name + " the " + snap.stage[0].toUpperCase() + snap.stage.slice(1) }),
        h("div", { class: "vgc-sub", text: "Level " + snap.level + "  \u2022  " + snap.coins + " treats  \u2022  " + snap.streak + "-day streak" + (nxt ? "  \u2022  " + (snap.stage === "egg" ? "hatches" : "grows up") + " at level " + nxt.level : "") }),
        (toastText || snap.bubbles) ? h("div", { class: "vgc-say", text: toastText || snap.speech }) : null,
        h("div", { class: "bar", style: "width:90%" }, h("i", { style: "width:" + Math.round(100 * snap.xp / Math.max(1, snap.xp_needed)) + "%" })),
        h("div", { class: "vgc-sub", text: snap.xp + " / " + snap.xp_needed + " XP" })),
      need("Hunger", snap.hunger), need("Energy", snap.energy), need("Affection", snap.affection),
      h("div", { class: "vgc-acts" },
        h("button", { class: "pbtn", text: "Feed", onclick: () => act("feed") }),
        h("button", { class: "pbtn", text: "Play", onclick: () => act("play") }),
        h("button", { class: "pbtn", text: "Pet", onclick: () => act("pet") }),
        h("button", { class: "pbtn", text: "Nap", onclick: () => act("nap") })),
      h("div", { class: "vgc-note", text: "Finish downloads in the app to earn XP. Play mini-games from the Companion menu: they use the handheld's D-pad." }));
    if (!manifest || !sprite.url) pane.append(h("div", { class: "pmsg warn", text: "Artwork is not available right now. Your pal's stats still update." }));
    toastText = "";
    paint();
    startAnim();
  }

  function paint() {
    if (!spriteEl || !snap || !animator || !sprite.url || !manifest) return;
    const fs = manifest.frame_size || 64, sc = 2, entry = sprite.entry;
    const animate = snap.animations !== false;
    const f = animator.frame(snap.pose, animate ? (performance.now() - t0) / 1000 : 0);
    const cell = A.sheetCell(f.index, entry.columns, fs);
    spriteEl.style.backgroundImage = "url(" + sprite.url + ")";
    spriteEl.style.backgroundSize = (entry.columns * fs * sc) + "px " + (entry.rows * fs * sc) + "px";
    spriteEl.style.backgroundPosition = (-cell.x * sc) + "px " + (-cell.y * sc) + "px";
    spriteEl.style.transform = "translateY(" + (animate ? -f.dy * sc : 0) + "px)";
  }

  async function act(action) {
    const r = await send({ type: "COMPANION_ACTION", action });
    if (!r || !r.ok) toastText = (r && (r.error || (r.data && r.data.error))) || "Not now.";
    await refresh();
  }
})();
