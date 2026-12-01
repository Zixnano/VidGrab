// suno.js: Suno support for Universal Video Grabber (extension 4.6.0).
//
// Runs on suno.com only. It adds:
//   1. a small download button (default action + a menu caret) on every song
//      row / thumbnail,
//   2. a floating button for the song that is playing right now (or the song
//      page you are on), with "download all songs on this page",
//   3. FLAC and FLAC + Enhance choices. "Enhance" is done by the desktop app
//      (enhance.py); the extension only sends target_format "flac+clean" etc.
//
// Suno's CDN only serves SIGNED links now (a plain cdn1.suno.ai/<id>.mp3 gets
// a CloudFront "MissingKey" 403), so the extension uses the exact link Suno's
// own player uses. It finds it, in order, from: the <audio> element that is
// playing, the extension's network sniffer, and song data the page loaded
// (captured by suno-hook.js). The download goes through the normal
// RELAY_DOWNLOAD message, so no background change is needed. Only download
// songs you made or have the rights to.
//
// Every page-specific guess lives in CFG so a Suno layout change is a
// one-line fix.
(() => {
  "use strict";
  if (window.__vgSuno) return;
  window.__vgSuno = true;

  const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
  const CFG = {
    songHref: new RegExp("/song/(" + UUID + ")", "i"),
    audioSrc: new RegExp("suno\\.(?:ai|com)/(?:[\\w-]+/)?(" + UUID + ")\\.(?:mp3|m4a)", "i"),
    hostOk: /(^|\.)suno\.(ai|com)$/i,
    prefsKey: "vgSunoPrefs",
    scanDelayMs: 250,
    maxRowClimb: 8,
    confirmOver: 5,
    staggerMs: 150,
  };

  const ACTIONS = [
    { id: "mp3", label: "MP3 (original)", fmt: null },
    { id: "flac", label: "FLAC (converted)", fmt: "flac" },
    { id: "flac+clean", label: "FLAC + Enhance: Clean", fmt: "flac+clean" },
    { id: "flac+bright", label: "FLAC + Enhance: Bright", fmt: "flac+bright" },
    { id: "flac+warm", label: "FLAC + Enhance: Warm", fmt: "flac+warm" },
    { id: "flac+loud", label: "FLAC + Enhance: Loud", fmt: "flac+loud" },
    { id: "flac+wide", label: "FLAC + Enhance: Wide", fmt: "flac+wide" },
  ];

  const prefs = { defaultAction: "mp3", hideRows: false, fabLeft: 210, fabBottom: 12 };

  // ---- small helpers -------------------------------------------------------

  const el = (tag, props, ...kids) => {
    const n = document.createElement(tag);
    Object.assign(n, props || {});
    for (const k of kids) n.append(k);
    return n;
  };

  function alive() {
    try { return !!(chrome.runtime && chrome.runtime.id); } catch (e) { return false; }
  }

  function loadPrefs() {
    return new Promise((resolve) => {
      try {
        chrome.storage.local.get(CFG.prefsKey, (r) => {
          const p = (r && r[CFG.prefsKey]) || {};
          if (ACTIONS.some((a) => a.id === p.defaultAction)) prefs.defaultAction = p.defaultAction;
          prefs.hideRows = !!p.hideRows;
          if (Number.isFinite(p.fabLeft)) prefs.fabLeft = p.fabLeft;
          if (Number.isFinite(p.fabBottom)) prefs.fabBottom = p.fabBottom;
          resolve();
        });
      } catch (e) { resolve(); }
    });
  }

  function savePrefs() {
    try { chrome.storage.local.set({ [CFG.prefsKey]: { defaultAction: prefs.defaultAction, hideRows: prefs.hideRows, fabLeft: prefs.fabLeft, fabBottom: prefs.fabBottom } }); }
    catch (e) { /* storage unavailable: keep in memory only */ }
  }

  const actionById = (id) => ACTIONS.find((a) => a.id === id) || ACTIONS[0];

  function cleanName(s) {
    return String(s || "")
      .replace(/\s*\|\s*Suno\s*$/i, "")
      .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 120);
  }

  function pageTitle() {
    const m = /^(.*)\s+by\s+[^|]*?\|\s*Suno\s*$/i.exec(document.title || "");
    return cleanName(m ? m[1] : document.title);
  }

  // Elements inside a fixed or sticky bar (the player) are handled by the
  // floating button, not by row buttons.
  function inPinnedBar(node) {
    for (let n = node; n && n.nodeType === 1; n = n.parentElement) {
      const p = getComputedStyle(n).position;
      if (p === "fixed" || p === "sticky") return true;
    }
    return false;
  }

  const idOfHref = (href) => { const m = CFG.songHref.exec(href || ""); return m ? m[1].toLowerCase() : null; };
  const idOfAnchor = (a) => idOfHref(a.getAttribute("href") || a.href);

  // ---- finding titles and rows --------------------------------------------

  const DURATION = /^\d{1,2}:\d{2}(?::\d{2})?$/;

  // Climb from a song anchor to the smallest element that holds a text link
  // for the same song, stopping before the container holds other songs.
  function rowFor(a, id) {
    let node = a;
    let best = a.parentElement || a;
    for (let i = 0; i < CFG.maxRowClimb && node && node.parentElement; i++) {
      node = node.parentElement;
      const links = node.querySelectorAll('a[href*="/song/"]');
      let other = false;
      for (const l of links) { if (idOfAnchor(l) !== id) { other = true; break; } }
      if (other) break;
      best = node;
    }
    return best;
  }

  function titleInRow(row, id) {
    for (const l of row.querySelectorAll('a[href*="/song/"]')) {
      if (idOfAnchor(l) !== id) continue;
      const t = (l.textContent || "").trim();
      if (t && !DURATION.test(t)) return t;
    }
    const img = row.querySelector("img[alt]");
    if (img && img.alt && !/^(cover|image|thumbnail)$/i.test(img.alt.trim())) return img.alt.trim();
    return "";
  }

  // ---- shared UI layer (toast + menu), one shadow root -------------------

  const CSS = `
    :host { all: initial; }
    * { box-sizing: border-box; font-family: system-ui, "Segoe UI", sans-serif; }
    .toast { position: fixed; left: 50%; bottom: 96px; transform: translateX(-50%); z-index: 2147483647;
      background: rgba(18,18,22,.95); color: #fff; border: 1px solid rgba(255,255,255,.2); border-radius: 10px;
      padding: 8px 14px; font-size: 13px; max-width: 80vw; display: none; }
    .toast.err { border-color: #ff6b6b; }
    .toast.show { display: block; }
    .menu { position: fixed; z-index: 2147483647; min-width: 250px; max-height: 80vh; overflow: auto;
      background: rgba(18,18,22,.98); color: #f2f2f2; border: 1px solid rgba(255,255,255,.2); border-radius: 12px;
      padding: 6px; font-size: 13px; display: none; box-shadow: 0 8px 28px rgba(0,0,0,.5); }
    .menu.show { display: block; }
    .hd { padding: 6px 10px; color: #aaa; font-size: 12px; max-width: 300px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .it { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 8px; cursor: pointer; user-select: none; }
    .it:hover { background: rgba(255,255,255,.1); }
    .it .lbl { flex: 1; }
    .it .star { opacity: .55; padding: 0 4px; }
    .it .star:hover { opacity: 1; }
    .it.on .star { opacity: 1; color: #ffd45e; }
    .sep { height: 1px; background: rgba(255,255,255,.14); margin: 5px 4px; }
    .fab { position: fixed; left: 210px; bottom: 12px; z-index: 2147483646; width: 34px; height: 34px; border-radius: 50%;
      border: 1px solid rgba(255,255,255,.3); background: rgba(18,18,22,.92); color: #fff; font-size: 16px; cursor: grab; touch-action: none; }
    .fab:hover { background: rgba(40,40,48,.98); }
  `;

  let layer = null;       // { root, menu, toast, fab }
  let toastTimer = null;
  let menuCtx = null;     // { getTarget, anchorRect }

  function ensureLayer() {
    if (layer) return layer;
    const host = el("div");
    host.id = "vg-suno-layer";
    host.style.cssText = "all:initial;position:static;";
    const root = host.attachShadow({ mode: "open" });
    const style = el("style", { textContent: CSS });
    const menu = el("div", { className: "menu" });
    const toast = el("div", { className: "toast" });
    const fab = el("button", { className: "fab", title: "Video Grabber: this Suno song (drag to move)", textContent: "\u2B07" });
    root.append(style, menu, toast, fab);
    (document.documentElement || document.body).append(host);
    // Click opens the menu; dragging moves the button (position is remembered).
    let drag = null;
    const place = () => {
      const l = Math.min(Math.max(4, prefs.fabLeft), Math.max(4, window.innerWidth - 40));
      const b = Math.min(Math.max(4, prefs.fabBottom), Math.max(4, window.innerHeight - 40));
      fab.style.left = l + "px";
      fab.style.bottom = b + "px";
    };
    place();
    window.addEventListener("resize", place);
    fab.addEventListener("pointerdown", (e) => {
      e.stopPropagation();
      drag = { x: e.clientX, y: e.clientY, l: prefs.fabLeft, b: prefs.fabBottom, moved: false };
      try { fab.setPointerCapture(e.pointerId); } catch (err) { /* older engines */ }
    });
    fab.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 5) return;
      drag.moved = true;
      closeMenu();
      prefs.fabLeft = drag.l + dx;
      prefs.fabBottom = drag.b - dy;
      place();
    });
    fab.addEventListener("pointerup", (e) => {
      const d = drag; drag = null;
      try { fab.releasePointerCapture(e.pointerId); } catch (err) { /* not captured */ }
      if (d && d.moved) { savePrefs(); return; }
      openMenu({ getTarget: nowPlayingTarget, rect: fab.getBoundingClientRect(), fromFab: true });
    });
    fab.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); });
    document.addEventListener("mousedown", (e) => {
      if (layer && layer.menu.classList.contains("show") && !e.composedPath().includes(layer.root.host)) closeMenu();
    }, true);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); }, true);
    window.addEventListener("scroll", () => closeMenu(), true);
    layer = { host, root, menu, toast, fab };
    return layer;
  }

  function toast(msg, isErr) {
    const L = ensureLayer();
    L.toast.textContent = msg;
    L.toast.classList.toggle("err", !!isErr);
    L.toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => L.toast.classList.remove("show"), isErr ? 6000 : 3200);
  }

  function closeMenu() {
    if (layer) layer.menu.classList.remove("show");
    menuCtx = null;
  }

  function addItem(menu, label, onClick, opts) {
    const o = opts || {};
    const it = el("div", { className: "it" + (o.on ? " on" : "") });
    it.append(el("span", { className: "lbl", textContent: label }));
    if (o.star) {
      const star = el("span", { className: "star", title: "Make this the one-click action", textContent: o.on ? "\u2605" : "\u2606" });
      star.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); o.star(); });
      it.append(star);
    }
    it.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); onClick(it); });
    menu.append(it);
    return it;
  }

  function openMenu(ctx) {
    const L = ensureLayer();
    menuCtx = ctx;
    const menu = L.menu;
    menu.textContent = "";
    const target = ctx.getTarget();
    menu.append(el("div", { className: "hd", textContent: target && target.title ? target.title : (target ? "Song " + target.id.slice(0, 8) : "No song found") }));
    for (const a of ACTIONS) {
      addItem(menu, a.label, () => {
        closeMenu();
        runAction(ctx.getTarget(), a.id);
      }, { on: a.id === prefs.defaultAction, star: () => { prefs.defaultAction = a.id; savePrefs(); openMenu(ctx); toast("One-click action: " + a.label); } });
    }
    menu.append(el("div", { className: "sep" }));
    const all = collectVisible();
    let armed = false, armTimer = null;
    const allItem = addItem(menu, "Download all songs on this page (" + all.length + ")", () => {
      if (!all.length) { toast("No songs found on this page", true); closeMenu(); return; }
      if (all.length > CFG.confirmOver && !armed) {
        armed = true;
        allItem.querySelector(".lbl").textContent = "Click again to send " + all.length + " songs";
        armTimer = setTimeout(() => { armed = false; allItem.querySelector(".lbl").textContent = "Download all songs on this page (" + all.length + ")"; }, 4000);
        return;
      }
      clearTimeout(armTimer);
      closeMenu();
      runMany(all, prefs.defaultAction);
    });
    addItem(menu, prefs.hideRows ? "Show buttons on song rows" : "Hide buttons on song rows", () => {
      prefs.hideRows = !prefs.hideRows; savePrefs(); applyHideRows(); closeMenu();
    });
    // Position: above the anchor for the floating button, below for rows.
    menu.classList.add("show");
    const r = ctx.rect;
    const mh = menu.offsetHeight || 300, mw = menu.offsetWidth || 260;
    let left = Math.min(Math.max(8, r.left), window.innerWidth - mw - 8);
    let top = ctx.fromFab ? r.top - mh - 8 : r.bottom + 6;
    if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
    if (top < 8) top = 8;
    menu.style.left = left + "px";
    menu.style.top = top + "px";
  }

  // ---- finding the real (signed) audio link --------------------------------

  const known = new Map();   // song id -> { url, title } from the page's own API data

  function suno(u) {
    try { const x = new URL(u); return x.protocol === "https:" && CFG.hostOk.test(x.hostname); } catch (e) { return false; }
  }

  window.addEventListener("message", (e) => {
    const d = e.data;
    if (e.source !== window || !d || d.source !== "vg-suno-hook" || !Array.isArray(d.clips)) return;
    for (const c of d.clips.slice(0, 1000)) {
      if (!c || typeof c.id !== "string" || !suno(c.url)) continue;
      known.set(c.id.toLowerCase(), { url: c.url, title: typeof c.title === "string" ? c.title : "" });
    }
  });

  function liveAudioUrl(id) {
    for (const a of document.querySelectorAll("audio")) {
      const src = a.currentSrc || a.src || "";
      if (/^https?:/i.test(src) && src.toLowerCase().includes(id)) return src;
    }
    return "";
  }

  function sniffedUrl(id) {
    return new Promise((resolve) => {
      if (!alive()) { resolve(""); return; }
      try {
        chrome.runtime.sendMessage({ type: "GET_ALL_VIDEOS" }, (resp) => {
          if (chrome.runtime.lastError || !resp) { resolve(""); return; }
          let best = null;
          for (const t of resp.tabs || []) {
            let same = false;
            try { same = new URL(t.url).origin === location.origin; } catch (e) { /* skip */ }
            if (!same) continue;
            for (const it of t.items || []) {
              if (!it || !it.url || !it.url.toLowerCase().includes(id) || !/^https?:/i.test(it.url)) continue;
              if (!best || (it.timestamp || 0) > (best.timestamp || 0)) best = it;
            }
          }
          resolve(best ? best.url : "");
        });
      } catch (e) { resolve(""); }
    });
  }

  async function resolveStream(id) {
    const live = liveAudioUrl(id);
    if (live) return { url: live, via: "player" };
    const sn = await sniffedUrl(id);
    if (sn) return { url: sn, via: "sniffer" };
    const k = known.get(id);
    if (k && k.url) return { url: k.url, via: "page data" };
    return null;
  }

  function extOf(url) {
    try { const m = /\.(mp3|m4a|opus|wav|ogg|aac)$/i.exec(new URL(url).pathname); return m ? m[1].toLowerCase() : "mp3"; }
    catch (e) { return "mp3"; }
  }

  const NEEDS_PLAY = "Play this song for a second first so Suno hands over its link, then click again.";

  // ---- sending -------------------------------------------------------------

  async function relay(song, actionId) {
    if (!alive()) return { ok: false, error: "Extension was updated. Reload this tab." };
    const stream = await resolveStream(song.id);
    if (!stream) return { ok: false, needsPlay: true, error: NEEDS_PLAY };
    const a = actionById(actionId);
    const title = song.title || (known.get(song.id) || {}).title || "";
    const base = cleanName(title) || ("Suno " + song.id.slice(0, 8));
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({
          type: "RELAY_DOWNLOAD",
          url: stream.url,
          pageUrl: location.href,
          filename: base + "." + extOf(stream.url),
          target_format: a.fmt,
          skipList: true,
        }, (resp) => {
          const le = chrome.runtime.lastError;
          if (le) { resolve({ ok: false, error: le.message || "No reply from the extension" }); return; }
          resolve(resp || { ok: false, error: "No reply from the extension" });
        });
      } catch (e) { resolve({ ok: false, error: String(e && e.message ? e.message : e) }); }
    });
  }

  function describe(resp, song) {
    if (resp && resp.ok) {
      return { ok: true, msg: (resp.duplicate_of ? "Sent again (downloaded before): " : "Sent to Video Grabber: ") + (song.title || song.id.slice(0, 8)) };
    }
    return { ok: false, msg: (resp && resp.error) || "Could not send to Video Grabber" };
  }

  async function runAction(song, actionId, onState) {
    if (!song) { toast("Could not work out which song this is", true); if (onState) onState("err"); return; }
    if (onState) onState("busy");
    const r = describe(await relay(song, actionId), song);
    toast(r.msg + (r.ok && actionId.includes("+") ? " (enhanced copy is made after download)" : ""), !r.ok);
    if (onState) onState(r.ok ? "ok" : "err");
  }

  async function runMany(songs, actionId) {
    let ok = 0, dup = 0, fail = 0, needPlay = 0, firstErr = "";
    for (const s of songs) {
      const resp = await relay(s, actionId);
      if (resp && resp.ok) { if (resp.duplicate_of) dup++; else ok++; }
      else if (resp && resp.needsPlay) { needPlay++; continue; }
      else { fail++; if (!firstErr) firstErr = (resp && resp.error) || ""; if (/not running|paired|reload/i.test(firstErr)) break; }
      await new Promise((r) => setTimeout(r, CFG.staggerMs));
    }
    const bits = [];
    if (ok) bits.push(ok + " sent");
    if (dup) bits.push(dup + " sent again");
    if (needPlay) bits.push(needPlay + " need playing once first");
    if (fail) bits.push(fail + " failed" + (firstErr ? " (" + firstErr + ")" : ""));
    toast(bits.join(", ") || "Nothing sent", (!!fail || !!needPlay) && !ok);
  }

  // ---- what song is this? --------------------------------------------------

  function collectVisible() {
    const seen = new Map();
    for (const a of document.querySelectorAll('a[href*="/song/"]')) {
      const id = idOfAnchor(a);
      if (!id || seen.has(id)) continue;
      seen.set(id, { id, title: titleInRow(rowFor(a, id), id) });
    }
    return [...seen.values()];
  }

  function pageSongId() {
    const m = CFG.songHref.exec(location.pathname);
    return m ? m[1].toLowerCase() : null;
  }

  function playingAudioId() {
    for (const a of document.querySelectorAll("audio")) {
      const src = a.currentSrc || a.src || "";
      const m = CFG.audioSrc.exec(src);
      if (m && (!a.paused || a.currentTime > 0)) return m[1].toLowerCase();
    }
    for (const a of document.querySelectorAll("audio")) {
      const m = CFG.audioSrc.exec(a.currentSrc || a.src || "");
      if (m) return m[1].toLowerCase();
    }
    return null;
  }

  function footerAnchor() {
    const h = window.innerHeight;
    let best = null;
    for (const a of document.querySelectorAll('a[href*="/song/"]')) {
      const r = a.getBoundingClientRect();
      if (r.height > 0 && r.top > h * 0.8 && (a.textContent || "").trim()) best = a;
    }
    return best;
  }

  function mediaTitle() {
    try {
      const t = navigator.mediaSession && navigator.mediaSession.metadata && navigator.mediaSession.metadata.title;
      return t ? String(t) : "";
    } catch (e) { return ""; }
  }

  function nowPlayingTarget() {
    const fa = footerAnchor();
    const id = playingAudioId() || (fa && idOfAnchor(fa)) || pageSongId();
    if (!id) return null;
    let title = "";
    if (fa && idOfAnchor(fa) === id) title = (fa.textContent || "").trim();
    if (!title) title = mediaTitle();
    if (!title && pageSongId() === id) title = pageTitle();
    if (!title) title = titleInRow(document.body, id);
    return { id, title };
  }

  // ---- row buttons ---------------------------------------------------------

  const ROW_CSS = `
    :host { all: initial; }
    .w { display: inline-flex; align-items: stretch; border-radius: 12px; overflow: hidden; line-height: 1;
      background: rgba(18,18,22,.86); color: #fff; border: 1px solid rgba(255,255,255,.28);
      font: 12px system-ui, "Segoe UI", sans-serif; cursor: pointer; user-select: none; }
    .w:hover { background: rgba(40,40,48,.96); }
    .m { padding: 4px 7px; }
    .c { padding: 4px 6px; border-left: 1px solid rgba(255,255,255,.22); font-size: 10px; }
    .w.busy .m { opacity: .6; }
    .w.ok { border-color: #4ade80; }
    .w.err { border-color: #ff6b6b; }
  `;

  function stop(e) { e.preventDefault(); e.stopPropagation(); }

  function makeRowButton(row, overlay) {
    const host = el("span");
    host.setAttribute("data-vg-suno-btn", "1");
    host.style.cssText = overlay
      ? "all:initial;position:absolute;top:4px;left:4px;z-index:5;"
      : "all:initial;display:inline-block;margin-left:8px;vertical-align:middle;";
    const root = host.attachShadow({ mode: "open" });
    const w = el("span", { className: "w" });
    const main = el("span", { className: "m", textContent: "\u2B07", title: "Video Grabber: " + actionById(prefs.defaultAction).label });
    const caret = el("span", { className: "c", textContent: "\u25BE", title: "More download options" });
    w.append(main, caret);
    root.append(el("style", { textContent: ROW_CSS }), w);
    const resolve = () => {
      const a = row.querySelector('a[href*="/song/"]');
      const id = a && idOfAnchor(a);
      if (!id) return null;
      return { id, title: titleInRow(row, id) };
    };
    for (const type of ["mousedown", "mouseup", "pointerdown", "pointerup", "dblclick", "contextmenu"]) host.addEventListener(type, stop);
    main.addEventListener("click", (e) => {
      stop(e);
      runAction(resolve(), prefs.defaultAction, (state) => {
        w.classList.remove("busy", "ok", "err");
        if (state !== "idle") w.classList.add(state);
        if (state === "ok" || state === "err") setTimeout(() => w.classList.remove("ok", "err"), 2500);
        main.textContent = state === "ok" ? "\u2713" : state === "err" ? "!" : "\u2B07";
        if (state === "ok" || state === "err") setTimeout(() => { main.textContent = "\u2B07"; }, 2500);
      });
    });
    caret.addEventListener("click", (e) => {
      stop(e);
      openMenu({ getTarget: resolve, rect: w.getBoundingClientRect(), fromFab: false });
    });
    host.__vgSync = () => { main.title = "Video Grabber: " + actionById(prefs.defaultAction).label; };
    return host;
  }

  function wireRows() {
    ensureLayer();
    const anchors = [...document.querySelectorAll('a[href*="/song/"]')];
    // Thumbnail anchors first so the button lands on the picture when there is one.
    anchors.sort((x, y) => (y.querySelector("img") ? 1 : 0) - (x.querySelector("img") ? 1 : 0));
    for (const a of anchors) {
      const id = idOfAnchor(a);
      if (!id || inPinnedBar(a)) continue;
      const row = rowFor(a, id);
      // Already has a button (inside this row, or inside an ancestor row that was wired first).
      const outer = row.closest("[data-vg-suno-row]");
      if (row.querySelector("[data-vg-suno-btn]") || (outer && outer.querySelector("[data-vg-suno-btn]"))) continue;
      const r = a.getBoundingClientRect();
      const isThumb = !!a.querySelector("img") && r.width >= 32 && r.height >= 32;
      const isText = !!(a.textContent || "").trim() && !DURATION.test((a.textContent || "").trim());
      if (!isThumb && !isText) continue;
      row.setAttribute("data-vg-suno-row", "1");
      if (isThumb) {
        if (getComputedStyle(a).position === "static") a.style.position = "relative";
        a.append(makeRowButton(row, true));
      } else {
        a.insertAdjacentElement("afterend", makeRowButton(row, false));
      }
    }
    applyHideRows();
  }

  function applyHideRows() {
    for (const b of document.querySelectorAll("[data-vg-suno-btn]")) {
      b.style.display = prefs.hideRows ? "none" : "";
      if (b.__vgSync) b.__vgSync();
    }
  }

  // ---- boot ----------------------------------------------------------------

  let scanTimer = null;
  function scheduleScan() {
    if (scanTimer) return;
    scanTimer = setTimeout(() => { scanTimer = null; try { wireRows(); } catch (e) { console.warn("[VG Suno] scan failed:", e); } }, CFG.scanDelayMs);
  }

  loadPrefs().then(() => {
    ensureLayer();
    wireRows();
    new MutationObserver(scheduleScan).observe(document.documentElement, { childList: true, subtree: true });
  });

  // Test hook (read-only helpers); harmless on the real page.
  window.__vgSunoDebug = { CFG, ACTIONS, collectVisible, nowPlayingTarget, wireRows, prefs, known, resolveStream };
})();
