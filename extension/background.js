// background.js — Universal Video Grabber
// Responsibilities:
//   1. Sniff network traffic for direct video URLs (mp4/HLS/DASH/etc).
//   2. Keep a per-tab list of detected candidates (used by the popup).
//   3. Relay "download this" requests from the in-page overlay (content.js)
//      to the local desktop app, attaching cookies/referer/UA so yt-dlp
//      can authenticate the same way the browser did.

const BACKEND_BASE = "http://127.0.0.1:5757";

// Batch 1: shared modules. Loaded first so every later line can log and use the
// pure helpers. vglog.js = ring-buffer logger, vgchrome.js = API reliability +
// capability detection, vgcore.js = pure helpers (names, inspector, schedules).
importScripts("notify-guard.js", "vglog.js", "vgchrome.js", "vgcore.js");
VGLOG.setContext("sw");
VGLOG.hydrate();

// --- CIRCUIT BREAKER: Prevent browser lockups if the desktop app is dead ---
const originalFetch = self.fetch.bind(self);
self.fetch = function (input, init) {
  let urlStr = "";
  try { urlStr = typeof input === "string" ? input : ((input && input.url) || String(input)); } catch (e) {}
  // Anything that isn't the local app passes through untouched.
  if (!/^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/i.test(urlStr)) {
    return originalFetch(input, init);
  }
  // Health/ping checks fail fast (a dead app must never stall the browser).
  // Real requests (/download, /show-add-dialog, /probe-formats) get longer:
  // the old flat 2 s limit aborted them while the app was still working, and
  // the click then looked dead.
  const quick = /\/(health|ping)(\?|$)/.test(urlStr);
  // /probe-formats runs yt-dlp's extractor, which routinely takes 20 to 40 s
  // on a cold start; the flat 20 s cap reported those as "timeout" even though
  // the app was fine. It now gets 75 s, everything else keeps 20 s.
  const slow = /\/(probe-formats|probe|probe-head)(\?|$)/.test(urlStr);
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), quick ? 2000 : (slow ? 75000 : 20000));
  const opts = { ...(init || {}) };
  if (init && init.signal) {
    if (init.signal.aborted) controller.abort();
    else init.signal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  opts.signal = controller.signal;
  return originalFetch(input, opts).finally(() => clearTimeout(timeoutId));
};
// ---------------------------------------------------------------------------

// v4.3: extension settings (popup cog). vgsettings.js holds the defaults and
// vgNormalize(). VGCFG is kept current by storage.onChanged; until the first
// read lands it holds the defaults, so nothing is dropped on a cold wake.
importScripts("vgsettings.js");
let VGCFG = vgNormalize({});
// B10 (v4.5.1): vgcfgSynced flips once the first read has landed (or failed, in
// which case the defaults are the truth). Until then snifferAllows() is
// deliberately permissive: a request dropped on a cold wake is lost for good,
// while one let through too early only adds a list entry the user can ignore.
let vgcfgSynced = false;
const vgcfgReady = chrome.storage.local.get(VG_SETTINGS_KEY).then(
  (st) => { VGCFG = vgNormalize(st[VG_SETTINGS_KEY]); vgcfgSynced = true; },
  () => { vgcfgSynced = true; }
);
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes[VG_SETTINGS_KEY]) {
    VGCFG = vgNormalize(changes[VG_SETTINGS_KEY].newValue);
  }
});

// v4.3: which tab is active in each window, for the "Active tab only" sniffer
// mode. Empty until the first query lands, and snifferAllows() treats empty as
// "allow", so a cold wake never drops a request.
const ACTIVE_TABS = new Map();   // windowId -> active tabId
try {
  chrome.tabs.query({ active: true }).then((tabs) => {
    for (const t of tabs) ACTIVE_TABS.set(t.windowId, t.id);
  }, () => {});
  chrome.tabs.onActivated.addListener((info) => { ACTIVE_TABS.set(info.windowId, info.tabId); });
  chrome.windows.onRemoved.addListener((windowId) => { ACTIVE_TABS.delete(windowId); });
} catch (e) { /* tracking unavailable: sniffer stays on all tabs */ }

function snifferAllows(tabId) {
  if (!vgcfgSynced) return true;   // B10: permissive until the settings read has landed (see vgcfgSynced)
  if (VGCFG.snifferMode !== "active") return true;
  if (!ACTIVE_TABS.size) return true;
  for (const id of ACTIVE_TABS.values()) if (id === tabId) return true;
  return false;
}

const MEDIA_EXT_REGEX = /\.(mp4|m4v|mov|webm|mkv|avi|divx|flv|wmv|mpg|mpeg|ts|m2ts|mts|vob|ogv|rm|rmvb|asf|mxf|3gp|3g2|m3u8|mpd|mp3|m4a|aac|wav|flac|opus|ogg|wma|aiff|aif|alac|ape|m4b|mid|midi|amr|jpe?g|png|gif|webp|avif|heic|heif|bmp|svg|ico|tif|tiff|jxl|psd|raw|dng|cr2|nef|xcf|pdf|epub|mobi|azw3|docx?|xlsx?|pptx?|txt|md|rtf|odt|ods|odp|csv|tsv|json|xml|yaml|yml|zip|rar|7z|tar|gz|tgz|bz2|xz|lz|lzma|zst|cab|iso|img|exe|msi|dmg|deb|rpm|apk|appimage|appx|bat|cmd|sh|ps1|jar|ttf|otf|woff2?|eot)(\?|#|$)/i;
const MEDIA_CT_REGEX = /^(video\/|audio\/|image\/|application\/(vnd\.apple\.mpegurl|x-mpegurl|dash\+xml|pdf|zip|x-7z-compressed|x-rar-compressed|x-tar|x-gzip|x-msdownload|x-msi|vnd\.openxmlformats-officedocument|vnd\.ms-excel|vnd\.ms-powerpoint|msword|epub\+zip)|application\/octet-stream)/i;

// tabId -> Map(dedupKey -> item). The key is the URL minus chunk-range
// query params (see dedupKey); item.url / item.originalUrl keep the URL as it
// was first detected.
const videoMap = new Map();

// 6.4: a chunked stream (e.g. googlevideo) is requested as many URLs that
// differ only in these params. They must not each become a list entry.
const CHUNK_PARAMS = new Set(["range", "rn", "rbum"]);
const MAX_ITEMS_PER_TAB = 200;

function dedupKey(url) {
  try {
    const u = new URL(url);
    const kept = [];
    for (const [k, v] of u.searchParams) {
      if (!CHUNK_PARAMS.has(k.toLowerCase())) kept.push([k, v]);
    }
    const q = new URLSearchParams(kept).toString();
    return u.origin + u.pathname + (q ? "?" + q : "");
  } catch (e) {
    return url;
  }
}

// v4.2: short-window de-dup for the network sniffer. Ad iframes and polled
// playlists can report the same URL many times a second. Same tab + same
// dedup key inside SNIFF_DEDUP_MS is ignored, unless the repeat carries
// information the stored entry lacks (size / content-type from the response
// headers arrives after the request event for the same URL).
const SNIFF_DEDUP_MS = 5000;
const RECENT_SNIFF = new Map();   // "tabId|dedupKey" -> timestamp

function clearRecentFor(tabId) {
  const prefix = tabId + "|";
  for (const k of RECENT_SNIFF.keys()) {
    if (k.startsWith(prefix)) RECENT_SNIFF.delete(k);
  }
}

// 6.2: the service worker is torn down after ~30 s idle and the in-memory Map
// goes with it, so the per-tab list is mirrored into chrome.storage.session
// (cleared when the browser closes) and hydrated again on startup.
const VIDEO_MAP_KEY = "videoMapState";
let _persistTimer = null;

function writeVideoMap() {
  try {
    const out = {};
    for (const [tabId, m] of videoMap) {
      if (m.size) out[tabId] = Array.from(m.values());
    }
    return chrome.storage.session.set({ [VIDEO_MAP_KEY]: out }).catch(() => {});
  } catch (e) {
    return Promise.resolve();
  }
}

// Debounced: webRequest can fire hundreds of times a second on a busy page.
function persistVideoMap(immediate) {
  if (immediate) {
    clearTimeout(_persistTimer);
    _persistTimer = null;
    return writeVideoMap();
  }
  if (_persistTimer) return;
  _persistTimer = setTimeout(() => { _persistTimer = null; writeVideoMap(); }, 300);
}

// Resolves once the saved list has been merged in. Message handlers that
// read the list wait on it so a popup opened right after a worker restart
// doesn't see an empty list.
const videoMapReady = (async () => {
  try {
    const st = await chrome.storage.session.get(VIDEO_MAP_KEY);
    const saved = st[VIDEO_MAP_KEY] || {};
    let openTabs = null;
    try { openTabs = new Set((await chrome.tabs.query({})).map((t) => t.id)); } catch (e) {}
    for (const [tabKey, items] of Object.entries(saved)) {
      const tabId = Number(tabKey);
      if (openTabs && !openTabs.has(tabId)) continue;   // tab closed meanwhile
      if (!videoMap.has(tabId)) videoMap.set(tabId, new Map());
      const m = videoMap.get(tabId);
      for (const it of items || []) {
        if (!it || !it.url) continue;
        const key = dedupKey(it.url);
        if (!m.has(key)) m.set(key, it);   // never clobber what was sniffed since startup
      }
      while (m.size > MAX_ITEMS_PER_TAB) m.delete(m.keys().next().value);
    }
  } catch (e) { /* session storage unavailable: start empty */ }
})();

// ---- HLS/DASH: keep only the top-level manifest per stream ----------------
// A player fetches master.m3u8, then one variant playlist per rendition
// (index-f2-v1-a1.m3u8, chunklist_720p.m3u8, ...) plus hundreds of .ts/.m4s
// segments. Only the top-level manifest is useful: yt-dlp/ffmpeg resolve the
// variants themselves. A variant is skipped when a master from the same or a
// parent folder is already listed, and a late master replaces its variants.
const MANIFEST_RE = /\.(m3u8|mpd)(\?|#|$)/i;
const SEGMENT_RE = /\.(ts|m4s|m2ts|mts)(\?|#|$)/i;
const VARIANT_NAME_RE = /(-f\d+|-v\d+|-a\d+|chunklist|media[_-]?\d|[_-]\d{3,4}p|^\d{3,4}p?\.|variant|rendition|segment|frag|audio[_-]|video[_-]|^video\.|^audio\.)/i;

function manifestInfo(url) {
  try {
    const u = new URL(url);
    if (!MANIFEST_RE.test(u.pathname + u.search)) return null;
    const cut = u.pathname.lastIndexOf("/");
    const dir = u.origin + u.pathname.slice(0, cut + 1);
    const base = u.pathname.slice(cut + 1);
    const isDash = /\.mpd$/i.test(u.pathname);
    // .mpd files are always top-level; only m3u8 has the master/variant split.
    return { dir, isVariant: !isDash && VARIANT_NAME_RE.test(base) };
  } catch (e) {
    return null;
  }
}

function tabHasManifest(tabId) {
  const m = videoMap.get(tabId);
  if (!m) return false;
  for (const it of m.values()) if (manifestInfo(it.url)) return true;
  return false;
}

// True when this manifest should NOT be listed (a variant of a known master,
// or a second variant in a folder that already has one). Also drops variants
// that a newly arriving master supersedes.
function manifestSuperseded(m, url, tabId) {
  const info = manifestInfo(url);
  if (!info) return false;
  const others = [];
  for (const [k, it] of m) {
    const oi = manifestInfo(it.url);
    if (oi) others.push([k, it, oi]);
  }
  if (info.isVariant) {
    for (const [, , oi] of others) {
      if (!oi.isVariant && info.dir.startsWith(oi.dir)) return true;   // master known
      if (oi.isVariant && oi.dir === info.dir) return true;             // keep first only
    }
    return false;
  }
  for (const [k, it, oi] of others) {
    if (oi.isVariant && oi.dir.startsWith(info.dir)) {
      // B1 (v4.5.1): deliberate choice. The variant is dropped silently from the
      // list, but anything that reacted to it (a discovery notification, a
      // watchlist match) must be able to undo that, so a "removed" event fires.
      // bg-features.js clears the variant's notification on it.
      VGLOG.debug("sniff", "superseded variant removed", { url: it.url });
      m.delete(k);                                                       // master wins
      if (typeof VGBG !== "undefined") VGBG.emit("removed", { tabId, item: it, reason: "superseded" });
    }
  }
  return false;
}

function addItem(tabId, item) {
  if (tabId === undefined || tabId < 0) return;
  if (!videoMap.has(tabId)) videoMap.set(tabId, new Map());
  const m = videoMap.get(tabId);
  const key = dedupKey(item.url);
  if (item.source !== "overlay") {
    const rk = tabId + "|" + key;
    const nowTs = Date.now();
    const last = RECENT_SNIFF.get(rk);
    if (last !== undefined && nowTs - last < SNIFF_DEDUP_MS) {
      const ex = m.get(key);
      const adds = ex && ((item.size && !ex.size) || (item.contentType && !ex.contentType));
      if (ex && !adds) return;
    }
    RECENT_SNIFF.set(rk, nowTs);
    if (RECENT_SNIFF.size > 1000) {
      for (const [k, ts] of RECENT_SNIFF) {
        if (nowTs - ts >= SNIFF_DEDUP_MS) RECENT_SNIFF.delete(k);
      }
    }
  }
  if (!m.has(key) && manifestSuperseded(m, item.url, tabId)) return;
  if (m.has(key)) {
    // Don't overwrite real data with empty data: keep the existing size /
    // content-type when the new entry lacks them.
    const ex = m.get(key);
    if (!item.size && ex.size) item.size = ex.size;
    if (!item.contentType && ex.contentType) item.contentType = ex.contentType;
    item.timestamp = ex.timestamp;
    // The first-detected URL stays the item's URL (and the original).
    item.url = ex.url;
    item.originalUrl = ex.originalUrl || ex.url;
  } else {
    item.timestamp = Date.now();
    item.originalUrl = item.url;
  }
  const isNew = !m.has(key);
  m.set(key, item);
  if (isNew && typeof VGBG !== "undefined") VGBG.emit("item", { tabId, item });
  // Cap the per-tab list: Map keeps insertion order, so the oldest go first.
  while (m.size > MAX_ITEMS_PER_TAB) m.delete(m.keys().next().value);
  setBadge(tabId, String(m.size));
  chrome.action.setBadgeBackgroundColor({ tabId, color: "#2e7d32" }).catch(() => {});
  persistVideoMap();
}

// Chrome reports tabId -1 for requests and navigations that have no tab (prerender,
// some extension and service-worker requests). setBadgeText throws SYNCHRONOUSLY on a
// negative tabId, so a .catch() never runs; check the id and wrap the call instead.
function setBadge(tabId, text) {
  if (typeof tabId !== "number" || tabId < 0) return;
  try {
    chrome.action.setBadgeText({ tabId, text }).catch(() => {});
  } catch (e) {
    // Tab closed or id invalid: nothing to badge.
  }
}

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (!snifferAllows(details.tabId)) return;
    // HLS/DASH segments are noise once the tab has a manifest to download.
    if (SEGMENT_RE.test(details.url) && tabHasManifest(details.tabId)) return;
    if (MEDIA_EXT_REGEX.test(details.url)) {
      addItem(details.tabId, { url: details.url, source: "url-pattern", contentType: null });
    }
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "image", "font"] }
);

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (!snifferAllows(details.tabId)) return;
    const headers = details.responseHeaders || [];
    const ct = headers.find((h) => h.name.toLowerCase() === "content-type");
    const cl = headers.find((h) => h.name.toLowerCase() === "content-length");
    const size = cl ? parseInt(cl.value, 10) || 0 : 0;
    if (SEGMENT_RE.test(details.url) && tabHasManifest(details.tabId)) return;
    if (ct && MEDIA_CT_REGEX.test(ct.value)) {
      addItem(details.tabId, { url: details.url, source: "content-type",
        contentType: ct.value, size });
    } else if (size > 0 && MEDIA_EXT_REGEX.test(details.url)) {
      addItem(details.tabId, { url: details.url, source: "url-pattern",
        contentType: null, size });
    }
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"] },
  ["responseHeaders", "extraHeaders"]
);

// Per-tab identity of the "page" the sniffer list belongs to. A hard
// navigation always resets the page, so onBeforeNavigate clears
// unconditionally. A soft (SPA) navigation only clears when the page
// identity actually changed: X/Twitter fires history events for photo
// modals and in-app tab switches that keep the same tweet on screen,
// and wiping the list there forces a re-sniff of a video that never
// left. For X the identity is the tweet (status id); /photo/1 and
// /video/1 suffixes on the same tweet are the same page.
const tabNavIdentity = new Map();   // tabId -> identity string

function navIdentity(url) {
  try {
    const u = new URL(url);
    if (/(^|\.)(x|twitter)\.com$/i.test(u.hostname)) {
      const m = /^\/[^/?#]+\/status\/(\d+)/.exec(u.pathname);
      if (m) return "x-status:" + m[1];
      return "x-path:" + u.pathname.toLowerCase();
    }
    return u.origin + u.pathname;
  } catch (e) {
    return url || "";
  }
}

function clearTabVideos(tabId) {
  videoMap.delete(tabId);
  clearRecentFor(tabId);
  setBadge(tabId, "");
  persistVideoMap(true);
}

chrome.webNavigation.onBeforeNavigate.addListener((details) => {
  if (details.frameId === 0) {
    // B3 (v4.5.1): sites open about:blank in the top frame (popups, print
    // views, pre-render) without leaving the page; that must not wipe the list.
    if (/^about:blank/i.test(details.url)) return;
    tabNavIdentity.set(details.tabId, navIdentity(details.url));
    clearTabVideos(details.tabId);
  }
});

// 6.3: single-page apps change the URL with pushState/replaceState and never
// fire onBeforeNavigate, so the previous "page"'s media piled up in the list.
// Clear only when the new URL is a different page. A tab with no stored
// identity (service worker restarted, list hydrated from session storage)
// adopts the current page without clearing: the hydrated list belongs to
// the page the user is already on.
chrome.webNavigation.onHistoryStateUpdated.addListener((details) => {
  if (details.frameId !== 0) return;
  const ident = navIdentity(details.url);
  const prev = tabNavIdentity.get(details.tabId);
  if (prev === undefined) {
    tabNavIdentity.set(details.tabId, ident);
    return;
  }
  if (prev === ident) return;
  tabNavIdentity.set(details.tabId, ident);
  clearTabVideos(details.tabId);
});

chrome.tabs.onRemoved.addListener((tabId) => {
  // v4.5.2: drop any window entry that named this tab, so ACTIVE_TABS never holds a closed id.
  for (const [wid, active] of ACTIVE_TABS) if (active === tabId) ACTIVE_TABS.delete(wid);
  videoMap.delete(tabId);
  clearRecentFor(tabId);
  tabNavIdentity.delete(tabId);
  persistVideoMap();
});

async function cookieHeaderFor(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch (e) {
    return "";
  }
}

// Same-host check used to decide whether page cookies may accompany an item.
function sameHost(a, b) {
  try {
    return new URL(a).hostname.toLowerCase() === new URL(b).hostname.toLowerCase();
  } catch (e) {
    return false;
  }
}

// Cookies for an item: always the item's own URL first. The page's cookies
// are only a fallback when the item lives on the page's own host, so session
// cookies never travel to a third-party CDN.
// v4.5.4: a file on a sub-domain of the page's site (page pawchive.pw, file
// n2.pawchive.pw) is the same site, so the page's cookies belong with it. The
// old exact-hostname test sent no cookies there, and such files returned 403.
// Only the same host or a parent/child host matches; unrelated sites never do.
function sameSiteFamily(fileUrl, pageUrl) {
  try {
    const f = new URL(fileUrl).hostname.toLowerCase();
    const p = new URL(pageUrl).hostname.toLowerCase();
    return f === p || f.endsWith("." + p) || p.endsWith("." + f);
  } catch (e) {
    return false;
  }
}

async function cookieHeaderForItem(url, pageUrl) {
  const own = await cookieHeaderFor(url).catch(() => "");
  if (own) return own;
  if (pageUrl && sameSiteFamily(url, pageUrl)) {
    return await cookieHeaderFor(pageUrl).catch(() => "");
  }
  return "";
}

// Last /health outcome. A success younger than HEALTH_CACHE_MS lets the
// blob-hook state query (VG_STATE) answer without touching /health, so a busy
// backend can't flip the hook to "not armed" in the middle of a click.
const HEALTH_CACHE_MS = 30000;
let lastHealthCheck = 0;   // timestamp of the last successful /health, 0 = none / last one failed

// v4.4: one /health probe at a time. Many tabs and frames (the blob-hook state
// query, popups, sends) can ask at once, most of all right after browser start
// when the app may not be up yet; they now share one request, and a failure is
// remembered for a few seconds so a dead app is not hammered by every frame.
let _healthInFlight = null;
let lastHealthFail = 0;   // timestamp of the last failed /health, 0 = none / last one passed
const HEALTH_FAIL_CACHE_MS = 5000;

function checkBackend() {
  if (_healthInFlight) return _healthInFlight;
  const p = (async () => {
    try {
      const res = await fetch(`${BACKEND_BASE}/health`, { method: "GET" });
      lastHealthCheck = res.ok ? Date.now() : 0;
      lastHealthFail = res.ok ? 0 : Date.now();
      return res.ok;
    } catch (e) {
      lastHealthCheck = 0;
      lastHealthFail = Date.now();
      return false;
    }
  })();
  _healthInFlight = p;
  const clear = () => { if (_healthInFlight === p) _healthInFlight = null; };
  p.then(clear, clear);
  return p;
}

// Same as checkBackend, but trusts a successful check made < 30 s ago, and a
// failed one made < 5 s ago (state queries only; real sends call checkBackend).
async function checkBackendCached() {
  if (lastHealthCheck && Date.now() - lastHealthCheck < HEALTH_CACHE_MS) return true;
  if (lastHealthFail && Date.now() - lastHealthFail < HEALTH_FAIL_CACHE_MS) return false;
  return checkBackend();
}

async function getApiToken() {
  const { apiToken } = await chrome.storage.local.get("apiToken");
  return apiToken || "";
}

async function authedFetch(path, options = {}) {
  let token = await getApiToken();
  const go = (t) => fetch(`${BACKEND_BASE}${path}`, { ...options, headers: { ...(options.headers || {}), "X-API-Token": t } });
  let res = await go(token);
  if (res.status === 401) {
    // The app issues a new token after a reinstall or a reset, which left the
    // stored one stale until the user pasted a fresh one by hand. Try one
    // silent re-pair. The old token is only replaced when /pair answers with a
    // different one, so a refused /pair changes nothing.
    try {
      const pr = await fetch(`${BACKEND_BASE}/pair`, { method: "POST" });
      if (pr.ok) {
        const d = await pr.json().catch(() => ({}));
        if (d.token && d.token !== token) {
          token = d.token;
          await chrome.storage.local.set({ apiToken: token });
          VGLOG.info("pair", "token was stale, re-paired automatically");
          res = await go(token);
        }
      }
    } catch (e) { VGLOG.debug("pair", "re-pair attempt failed", e); }
  }
  return { res, unpaired: res.status === 401 };
}

let _pairInFlight = null; // module-level guard: concurrent wakes share one pair attempt
async function pairIfNeeded() {
  // Auto-pairing: if no token is stored, ask the desktop app for one.
  // The app only answers on localhost and only once per session.
  const { apiToken } = await chrome.storage.local.get("apiToken");
  if (apiToken) return;
  if (!_pairInFlight) {
    _pairInFlight = (async () => {
      try {
        const res = await fetch(`${BACKEND_BASE}/pair`, { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          if (data.token) {
            await chrome.storage.local.set({ apiToken: data.token });
            console.debug("Video Grabber: paired automatically");
          }
        } else {
          console.debug("Video Grabber: pair request rejected (", res.status, ")");
        }
      } catch (e) {
        console.debug("Video Grabber: auto-pair failed (app not running?)", e);
      }
    })();
    // Let the next wake retry if this attempt failed.
    _pairInFlight = _pairInFlight.then(() => { _pairInFlight = null; },
                                       () => { _pairInFlight = null; });
  }
  return _pairInFlight;
}

chrome.runtime.onInstalled.addListener(() => {
  pairIfNeeded();
});

// Service-worker module scope runs on every wake-up — covers the case where
// the app started after the extension was installed.
pairIfNeeded();

// ---- v5.2: copy the app's theme into storage so the pill follows it.
async function refreshTheme() {
  try {
    const { res, unpaired } = await authedFetch("/theme");
    if (unpaired || !res.ok) return;
    await chrome.storage.local.set({ theme: await res.json() });
  } catch (e) { /* app not running: keep the last saved theme */ }
}
refreshTheme();

// ---- v5: site favicon, sent once per domain so the app can show a source icon.
const _faviconTried = new Set();
async function noteFavicon(pageUrl) {
  try {
    const host = new URL(pageUrl).hostname.replace(/^www\./, "").toLowerCase();
    if (!host || _faviconTried.has(host) || /^[\d.:]+$/.test(host)) return;
    _faviconTried.add(host);
    const { faviconSent = {} } = await chrome.storage.local.get("faviconSent");
    if (faviconSent[host]) return;
    const u = new URL(chrome.runtime.getURL("/_favicon/"));
    u.searchParams.set("pageUrl", pageUrl);
    u.searchParams.set("size", "32");
    const r = await fetch(u.toString());
    if (!r.ok) { _faviconTried.delete(host); return; }
    const blob = await r.blob();
    if (blob.type !== "image/png" || blob.size > 60000) return;
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(fr.result);
      fr.onerror = () => reject(fr.error);
      fr.readAsDataURL(blob);
    });
    const { res } = await authedFetch("/favicon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domain: host, data_url: dataUrl }),
    });
    if (res.ok) {
      faviconSent[host] = Date.now();
      await chrome.storage.local.set({ faviconSent });
    } else {
      _faviconTried.delete(host);
    }
  } catch (e) {
    console.debug("Video Grabber: favicon skipped", e);
  }
}

// Pill / context menu -> the app's Add dialog (or auto-queue if the user
// ticked "don't show again" in the app).
async function showAddDialogFor(msg) {
  const alive = await checkBackend();
  if (!alive) {
    return { ok: false, error: "Video Grabber app isn't running." };
  }
  const cookie = await cookieHeaderForItem(msg.url, msg.pageUrl);
  try {
    const { res, unpaired } = await authedFetch("/show-add-dialog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: msg.url,
        filename: msg.filename || null,
        referer: msg.pageUrl,
        page_url: msg.pageUrl,
        cookie: cookie,
        user_agent: navigator.userAgent,
        format_id: msg.format_id || null,
        target_format: msg.target_format || null,
        download_playlist: msg.download_playlist || false,
        pick_playlist: msg.pick_playlist || false,
      }),
    });
    if (unpaired) {
      return { ok: false, error: "Not paired yet." };
    }
    const data = await res.json().catch(() => ({}));
    if (res.ok) { noteFavicon(msg.pageUrl || msg.url); VGBG.emit("sent", { items: [{ url: msg.url, filename: msg.filename, format_id: msg.format_id }], pageUrl: msg.pageUrl, job_ids: data.job_id ? [data.job_id] : [], viaDialog: true }); }
    return { ok: res.ok, job_id: data.job_id, auto_queued: data.auto_queued,
             duplicate_of: data.duplicate_of || null, error: data.error };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

// ---- v5: right-click "Download with Video Grabber"
// Menus used to be created only in onInstalled, so a disable/enable cycle or a
// profile restore could leave the browser without them until the next update.
// Now created on install, on browser start and on every worker start, with one
// build in flight at a time so overlapping calls can't hit "duplicate id".
let _menusBuilding = null;
function buildContextMenus() {
  if (_menusBuilding) return _menusBuilding;
  _menusBuilding = new Promise((resolve) => {
    try {
      chrome.contextMenus.removeAll(() => {
        void chrome.runtime.lastError;
        const defs = (self.VG_MENU_DEFS || []);
        for (const d of defs) {
          chrome.contextMenus.create(d, () => { void chrome.runtime.lastError; });
        }
        resolve(true);
      });
    } catch (e) { VGLOG.warn("menus", "build failed", e); resolve(false); }
  }).finally(() => { _menusBuilding = null; });
  return _menusBuilding;
}
self.VG_MENU_DEFS = [
  { id: "vg-link", title: "Download with Video Grabber", contexts: ["link", "video", "audio", "image"] },
  { id: "vg-page", title: "Send this page to Video Grabber", contexts: ["page"] },
];
chrome.runtime.onInstalled.addListener(() => buildContextMenus());
chrome.runtime.onStartup.addListener(() => buildContextMenus());

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  // Menu ids added by bg-features.js are handled there.
  if (info.menuItemId !== "vg-link" && info.menuItemId !== "vg-page") return;
  markGesture();   // v4.4: a menu click is user input
  // v4.2: right-clicking an image skips the DOM and the Add dialog: srcUrl
  // goes straight to the queue. Links, video and audio keep the old path.
  if (info.mediaType === "image" && info.srcUrl) {
    if (/^(blob|data):/i.test(info.srcUrl)) {
      commandNotify("Can't send this image, the page built it in memory.");
      return;
    }
    const imgResp = await sendToBackend({
      url: info.srcUrl,
      pageUrl: (tab && tab.url) || info.pageUrl || info.srcUrl,
    });
    commandNotify(imgResp.ok
      ? (imgResp.duplicate_of ? "Image already in your list" : "Image sent to queue!")
      : (imgResp.error || "Couldn't send that to the app."));
    return;
  }
  const url = info.linkUrl || info.srcUrl || info.pageUrl;
  if (!url || /^(blob|data):/i.test(url)) return;
  const resp = await showAddDialogFor({
    url, pageUrl: (tab && tab.url) || info.pageUrl || url,
  });
  if (!resp.ok && VGCFG.notifyActions) {
    try {
      chrome.notifications.create("", {
        type: "basic",
        iconUrl: chrome.runtime.getURL("icons/icon128.png"),
        title: "Video Grabber",
        message: resp.error || "Couldn't send that to the app.",
      });
    } catch (e) {}
  }
});

// ---- E6: keyboard shortcuts (manifest "commands") --------------------------
// download-media (Ctrl+Shift+D): send the active tab's largest detected media
// through the same path as RELAY_DOWNLOAD. open-add-dialog (Ctrl+Shift+A):
// open the app's Add dialog for the tab's page, same path as SHOW_ADD_DIALOG.
// Both read the per-tab list directly: a service worker can't message itself,
// and this is the same data GET_VIDEOS returns.
function commandNotify(message) {
  if (!VGCFG.notifyActions) return;   // v4.3: Settings > Notifications
  try {
    chrome.notifications.create("", {
      type: "basic",
      iconUrl: chrome.runtime.getURL("icons/icon128.png"),
      title: "Video Grabber",
      message: String(message || ""),
    });
  } catch (e) {}
}

const MEDIA_ITEM_REGEX = /\.(mp4|m4v|mov|webm|mkv|avi|m3u8|mpd|mp3|m4a|aac|wav|flac|opus|ogg)(\?|#|$)/i;

// Largest item wins (unknown sizes count as 0), newest breaks ties. Pictures,
// fonts and documents only compete when the tab has no audio/video at all.
function pickLargestItem(items) {
  const isMedia = (it) => MEDIA_ITEM_REGEX.test(it.url)
    || /^(video|audio)\//i.test(it.contentType || "")
    || /mpegurl|dash\+xml/i.test(it.contentType || "");
  const media = items.filter(isMedia);
  const pool = media.length ? media : items;
  let best = null;
  for (const it of pool) {
    if (!best
        || (it.size || 0) > (best.size || 0)
        || ((it.size || 0) === (best.size || 0) && (it.timestamp || 0) >= (best.timestamp || 0))) {
      best = it;
    }
  }
  return best;
}

chrome.commands.onCommand.addListener(async (command, tab) => {
  // Commands added by bg-features.js are handled there.
  if (command !== "download-media" && command !== "open-add-dialog" && command !== "toggle-intercept") return;
  markGesture();   // v4.4: a shortcut is user input
  try {
    if (command === "toggle-intercept") {   // v4.4: works on any tab, even a non-http one
      await toggleIntercept();
      return;
    }
    let t = tab;
    if (!t || !t.id || !t.url) {
      [t] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    }
    if (!t || !/^https?:/i.test(t.url || "")) {
      commandNotify("Open a web page first.");
      return;
    }
    if (command === "download-media") {
      await videoMapReady;
      const m = videoMap.get(t.id);
      const best = pickLargestItem(m ? Array.from(m.values()) : []);
      if (!best) {
        commandNotify("No media detected on this page yet. Play it first.");
        return;
      }
      const resp = await sendToBackend({ url: best.url, pageUrl: t.url });
      commandNotify(resp.ok ? "Sent to Video Grabber \u2713" : (resp.error || "Couldn't send that to the app."));
    } else if (command === "open-add-dialog") {
      const resp = await showAddDialogFor({ url: t.url, pageUrl: t.url });
      if (!resp.ok) commandNotify(resp.error || "Couldn't open the app's Add dialog.");
    }
  } catch (e) {
    commandNotify("Shortcut failed: " + String(e));
  }
});

async function sendToBackend({ url, pageUrl, filename, format_id, target_format, download_playlist }) {
  const alive = await checkBackend();
  if (!alive) {
    return { ok: false, error: "Video Grabber app isn't running. Launch the desktop app, then try again." };
  }
  const cookie = await cookieHeaderForItem(url, pageUrl);
  try {
    const { res, unpaired } = await authedFetch("/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        referer: pageUrl,
        page_url: pageUrl,
        cookie: cookie,
        user_agent: navigator.userAgent,
        filename: filename || null,
        format_id: format_id || null,
        target_format: target_format || null,
        download_playlist: download_playlist || false,
      }),
    });
    if (unpaired) {
      return { ok: false, error: "Not paired yet — open the extension's Options page and paste in the pairing token from the desktop app." };
    }
    const data = await res.json().catch(() => ({}));
    if (res.ok) { noteFavicon(pageUrl || url); VGBG.emit("sent", { items: [{ url, filename, format_id }], pageUrl, job_ids: data.job_id ? [data.job_id] : [] }); }
    return { ok: res.ok, job_id: data.job_id,
             duplicate_of: data.duplicate_of || null, error: data.error };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

// Mirror of the intercept setting so the downloads listener never has to
// await storage before it can cancel. Loaded once per service-worker start
// and kept current by storage.onChanged.
//
// Batch 3: the setting itself now lives in vgSettings (vgsettings.js) — the
// single source of truth that the popup's Downloads toggle and the options
// page toggle both edit. The old standalone "interceptDownloads" storage
// key is read ONCE here as a migration fallback: when vgSettings has never
// carried the switch, a legacy value is adopted and written into vgSettings
// so both toggles show the truth; from then on the legacy key is ignored.
let interceptDownloads = false;
let interceptLoaded = false;
const interceptReady = (async () => {
  try {
    const st = await chrome.storage.local.get([VG_SETTINGS_KEY, "interceptDownloads"]);
    const raw = st[VG_SETTINGS_KEY];
    if (raw && typeof raw === "object" && typeof raw.interceptDownloads === "boolean") {
      interceptDownloads = raw.interceptDownloads;
    } else if (typeof st.interceptDownloads === "boolean") {
      interceptDownloads = st.interceptDownloads;
      try {
        await chrome.storage.local.set({
          [VG_SETTINGS_KEY]: vgNormalize({ ...(raw || {}), interceptDownloads }),
        });
      } catch (e) { /* the mirror above already holds the value */ }
    }
  } catch (e) { /* defaults: interception stays off */ }
  interceptLoaded = true;
})();
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes[VG_SETTINGS_KEY]) {
    interceptDownloads = !!vgNormalize(changes[VG_SETTINGS_KEY].newValue).interceptDownloads;
    interceptLoaded = true;
  }
});

// ---- v4.4: download-interceptor gate ---------------------------------------
// The interceptor used to cancel and forward EVERY download the browser
// created, including ones nobody asked for: resumed or restored items, and
// files that restored tabs (X, Claude, DeepSeek...) trigger while they load.
// That flooded the app's queue at browser start. A download is now handed
// over only when ALL of these hold:
//   - it was created by the browser, not by an extension (no loops with other
//     download managers, none with our own re-issue);
//   - it started in THIS browser session (any state: a tiny or failed download
//     can already be complete or interrupted when the event arrives);
//   - it is not on the user's ignore list (Settings > Downloads);
//   - a real user action (trusted click, key press, right-click, shortcut or
//     menu pick) happened in the last 60 s, unless the user turned that
//     requirement off. content.js reports the actions; page scripts can't
//     fake them (isTrusted);
//   - it is not a repeat of one handed over in the last 10 s, and the burst
//     cap (25 per 30 s) hasn't been hit.
// Everything else is left to the browser, untouched. One exception (v4.5.9):
// a download that only fails the user-action check is still mirrored to the
// app (see mirrorSlipThrough), because a slow server can answer after the window.
const SESSION_START_KEY = "vgSessionStart";
const GESTURE_KEY = "vgLastGesture";
// v4.5.9: 60 s (was 30). Chrome only creates the download item once the server
// has answered, so a slow server can outlast a short window.
const GESTURE_WINDOW_MS = 60000;
// v4.5.9: on a cold service-worker wake the VG_GESTURE message and onCreated can
// arrive in either order; wait this long for the message before giving up.
const GESTURE_GRACE_MS = 600;
// v4.5.9: limits for mirroring downloads that failed the user-action check.
const MIRROR_MAX = 3;
const MIRROR_MS = 30000;
const MIRROR_QUIET_START_MS = 60000;   // browser start-up: restored tabs fire downloads
const INTERCEPT_DEDUP_MS = 10000;
const BURST_MAX = 25;
const BURST_MS = 30000;
let sessionStartMs = 0;
let lastGestureAt = 0;
let _gesturePersistAt = 0;
let burstTimes = [];
let mirrorTimes = [];
const RECENT_INTERCEPT = new Map();   // url -> time it was handed over

// storage.session survives service-worker restarts but not a browser restart,
// so it is the right place for "when did this browser session begin".
const sessionReady = (async () => {
  try {
    const st = await chrome.storage.session.get([SESSION_START_KEY, GESTURE_KEY]);
    sessionStartMs = Number(st[SESSION_START_KEY]) || 0;
    if (!sessionStartMs) {
      sessionStartMs = Date.now();
      await chrome.storage.session.set({ [SESSION_START_KEY]: sessionStartMs });
    }
    lastGestureAt = Math.max(lastGestureAt, Number(st[GESTURE_KEY]) || 0);
  } catch (e) {
    if (!sessionStartMs) sessionStartMs = Date.now();
  }
})();
chrome.runtime.onStartup.addListener(() => {
  sessionStartMs = Date.now();
  try { chrome.storage.session.set({ [SESSION_START_KEY]: sessionStartMs }).catch(() => {}); } catch (e) {}
});

function markGesture() {
  const now = Date.now();
  lastGestureAt = now;
  if (now - _gesturePersistAt > 2000) {   // persisted for cold service-worker wakes
    _gesturePersistAt = now;
    try { chrome.storage.session.set({ [GESTURE_KEY]: now }).catch(() => {}); } catch (e) {}
  }
}

async function hasRecentGesture() {
  if (Date.now() - lastGestureAt < GESTURE_WINDOW_MS) return true;
  try {
    const st = await chrome.storage.session.get(GESTURE_KEY);
    const t = Number(st[GESTURE_KEY]) || 0;
    if (t > lastGestureAt) lastGestureAt = t;
  } catch (e) {}
  return Date.now() - lastGestureAt < GESTURE_WINDOW_MS;
}

async function hasRecentGestureWithGrace() {
  if (await hasRecentGesture()) return true;
  const end = Date.now() + GESTURE_GRACE_MS;
  while (Date.now() < end) {
    await new Promise((r) => setTimeout(r, 100));
    if (Date.now() - lastGestureAt < GESTURE_WINDOW_MS) return true;
  }
  return false;
}

let _ignoreSrc = null, _ignoreHosts = [], _ignoreExts = [];
// v4.5.9: bare words (no dot) that are file extensions, so "exe" or "iso" typed
// without the dot still works as an extension instead of as a host name.
const IGNORE_BARE_EXTS = new Set(("zip rar 7z tar gz exe msi iso dmg apk pdf mp4 mkv webm mov avi " +
  "mp3 flac m4a wav torrent").split(" "));
function hostOf(u) {
  try { return new URL(u).hostname.toLowerCase(); } catch (e) { return ""; }
}
function isIgnoredDownload(item) {
  const src = VGCFG.interceptIgnore || "";
  if (src !== _ignoreSrc) {
    _ignoreSrc = src;
    _ignoreHosts = [];
    _ignoreExts = [];
    for (const tok of src.toLowerCase().split(/[\s,;]+/)) {
      if (!tok) continue;
      if (tok[0] === ".") _ignoreExts.push(tok.slice(1));
      else if (IGNORE_BARE_EXTS.has(tok)) _ignoreExts.push(tok);
      else _ignoreHosts.push(tok.replace(/^https?:\/\//, "").replace(/^\*\./, "").replace(/\/.*$/, ""));
    }
  }
  if (!_ignoreHosts.length && !_ignoreExts.length) return false;
  const hosts = [hostOf(item.url), hostOf(item.finalUrl || ""), hostOf(item.referrer || "")];
  for (const h of _ignoreHosts) {
    if (!h) continue;
    // v4.5.9: a one-word entry ("com", "intranet") matches that exact host only,
    // never as a suffix, so "com" can't swallow every .com site.
    const dotted = h.indexOf(".") !== -1;
    for (const x of hosts) if (x && (x === h || (dotted && x.endsWith("." + h)))) return true;
  }
  if (_ignoreExts.length) {
    let path = "";
    try { path = new URL(item.url).pathname.toLowerCase(); } catch (e) {}
    const name = (item.filename || "").toLowerCase();
    for (const ext of _ignoreExts) {
      if (ext && (path.endsWith("." + ext) || name.endsWith("." + ext))) return true;
    }
  }
  return false;
}

// Shortcut: flip the interceptor from the keyboard (no default key; bind one
// at chrome://extensions/shortcuts or vivaldi://extensions/shortcuts).
async function toggleIntercept() {
  try {
    const st = await chrome.storage.local.get(VG_SETTINGS_KEY);
    const cur = vgNormalize(st[VG_SETTINGS_KEY]);
    const next = { ...cur, interceptDownloads: !cur.interceptDownloads };
    await chrome.storage.local.set({ [VG_SETTINGS_KEY]: next });
    chrome.notifications.create("", {
      type: "basic",
      iconUrl: chrome.runtime.getURL("icons/icon128.png"),
      title: "Video Grabber",
      message: next.interceptDownloads
        ? "Download interception is ON."
        : "Download interception is OFF. Browser downloads stay in the browser.",
    });
  } catch (e) { /* storage or notifications unavailable: nothing to do */ }
}

// v4.5.9: fallback for a download that failed the user-action check. The browser
// keeps its copy (nothing is cancelled or erased), but the URL is still offered
// to the app so a slow-server or cold-wake miss doesn't leave it only in the
// browser. Quiet during browser start-up, capped, and deduplicated.
async function mirrorSlipThrough(item) {
  try {
    const now = Date.now();
    if (now - sessionStartMs < MIRROR_QUIET_START_MS) return;
    const prevAt = RECENT_INTERCEPT.get(item.url);
    if (prevAt && now - prevAt < INTERCEPT_DEDUP_MS) return;
    mirrorTimes = mirrorTimes.filter((t) => now - t < MIRROR_MS);
    if (mirrorTimes.length >= MIRROR_MAX) return;
    mirrorTimes.push(now);
    RECENT_INTERCEPT.set(item.url, now);
    const fileUrl = item.finalUrl || item.url;
    let pageRef = item.referrer || "";
    if (!pageRef) {
      try {
        const [act] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (act && act.url && sameSiteFamily(fileUrl, act.url)) pageRef = act.url;
      } catch (e) {}
    }
    const [filename, cookie] = await Promise.all([
      (async () => {
        try {
          const [full] = await chrome.downloads.search({ id: item.id });
          if (full && full.filename) return full.filename.split(/[\\/]/).pop();
        } catch (e) {}
        return null;
      })(),
      cookieHeaderForItem(fileUrl, pageRef).catch(() => ""),
    ]);
    let ok = false;
    try {
      const { res } = await authedFetch("/show-add-dialog", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: fileUrl, referer: pageRef, page_url: pageRef, cookie: cookie,
          user_agent: navigator.userAgent, filename: filename,
        }),
      });
      ok = res.ok;
    } catch (e) { ok = false; }
    console.debug("[VG] mirrored a download that had no recent user action, ok=" + ok);
    if (ok) {
      VGBG.emit("sent", { items: [{ url: item.url, filename }], pageUrl: item.referrer || "", job_ids: [], viaIntercept: true, mirrored: true });
    } else {
      RECENT_INTERCEPT.delete(item.url);
    }
  } catch (e) {
    console.debug("[VG] mirror failed", e);
  }
}

chrome.downloads.onCreated.addListener(async (item) => {
  console.debug("[VG] onCreated fired:", (item.url || "").slice(0, 120),
                "byExtensionId:", item.byExtensionId, "state:", item.state);
  const t0 = Date.now();
  // Only true on the very first event after a cold service-worker wake,
  // before the startup reads above have landed. Normally skipped (no await).
  if (!interceptLoaded) await interceptReady;
  if (!interceptDownloads) return;

  if (!item.url) return;
  if (item.url.startsWith("blob:") || item.url.startsWith("data:")) return;
  // v4.4: any extension's download, not just ours. Those are programmatic
  // (another download manager, a re-issue) and must never be pulled back in.
  if (item.byExtensionId) return;

  // Every intercepted download opens the app's Add dialog; the app decides
  // what to do with it. Only the backend's own traffic (localhost / raw IP)
  // and the extension's own downloads (guarded above) are skipped. Users
  // who don't want the dialog use skip_add_dialog in the app.
  const isLocalhost = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])/i.test(item.url);
  const isIpAddress = /^https?:\/\/\d{1,3}(\.\d{1,3}){3}/.test(item.url);
  if (isLocalhost || isIpAddress) return;

  // v4.4 gate (see the block comment above).
  // v4.5.9: no item.state check any more. Chrome / Vivaldi can report a fresh
  // download as interrupted, or already complete when the file is tiny. Old
  // items are still filtered by the session-start check below. A complete item
  // can't be cancelled; the handoff below then just mirrors it to the app.
  await Promise.all([sessionReady, vgcfgReady]);
  const started = item.startTime ? Date.parse(item.startTime) : NaN;
  if (Number.isFinite(started) && started < sessionStartMs - 3000) {
    console.debug("[VG] intercept skipped: started before this browser session");
    return;
  }
  if (isIgnoredDownload(item)) {
    console.debug("[VG] intercept skipped: on the ignore list");
    return;
  }
  if (VGCFG.interceptNeedsGesture && !(await hasRecentGestureWithGrace())) {
    console.debug("[VG] intercept skipped: no user action in the last",
                  GESTURE_WINDOW_MS / 1000, "s (browser-initiated download)");
    await mirrorSlipThrough(item);
    return;
  }
  const now = Date.now();
  const prevAt = RECENT_INTERCEPT.get(item.url);
  if (prevAt && now - prevAt < INTERCEPT_DEDUP_MS) {
    // Already handed over a moment ago: drop the browser's duplicate copy.
    try { await chrome.downloads.cancel(item.id); } catch (e) {}
    try { await chrome.downloads.erase({ id: item.id }); } catch (e) {}
    return;
  }
  burstTimes = burstTimes.filter((t) => now - t < BURST_MS);
  if (burstTimes.length >= BURST_MAX) {
    console.warn("[VG] intercept burst cap hit; leaving this download to the browser");
    return;
  }
  burstTimes.push(now);
  RECENT_INTERCEPT.set(item.url, now);
  // B2 (v4.5.1): the sweep below only drops entries older than the dedup window,
  // so a burst of fresh entries could grow the map. Map order is insertion
  // order, so the first key is the oldest: evict it first.
  if (RECENT_INTERCEPT.size > 200) RECENT_INTERCEPT.delete(RECENT_INTERCEPT.keys().next().value);
  if (RECENT_INTERCEPT.size > 200) {
    for (const [u, ts] of RECENT_INTERCEPT) {
      if (now - ts >= INTERCEPT_DEDUP_MS) RECENT_INTERCEPT.delete(u);
    }
  }

  // Cancel first, everything else after: the browser keeps writing until
  // this runs. Note Chrome only creates the download item once the server
  // has answered, so a slow server delays this event no matter what we do;
  // browserLag below shows how much of any delay happened before we ran.
  // The cancel is the first await. If it fails the download has already
  // finished (the browser won the race), so it must never be re-issued below.
  let cancelled = false;
  try {
    await chrome.downloads.cancel(item.id);
    cancelled = true;
  } catch (e) {
    cancelled = false;
  }
  const browserLag = item.startTime ? t0 - Date.parse(item.startTime) : -1;

  // v4.5.5: Chrome often leaves item.referrer empty for a click on a file link,
  // and the download event does not say which tab it came from. Fall back to the
  // active tab's page, but only when that page is on the same site as the file,
  // so the Referer and cookies never go to a different site.
  // v4.5.8: send the address Chrome actually downloaded from (finalUrl), not the
  // first link. A link that redirects can hand the app a URL that needs the
  // browser's own redirect handling, which is where the 403 came from.
  const fileUrl = item.finalUrl || item.url;
  let pageRef = item.referrer || "";
  if (!pageRef) {
    try {
      const [act] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      if (act && act.url && sameSiteFamily(fileUrl, act.url)) pageRef = act.url;
    } catch (e) {}
  }

  // Filename lookup and cookie fetch are independent: run them together.
  const [filename, cookie] = await Promise.all([
    (async () => {
      try {
        const [full] = await chrome.downloads.search({ id: item.id });
        if (full && full.filename) return full.filename.split(/[\\/]/).pop();
      } catch (e) {}
      return null;
    })(),
    cookieHeaderForItem(fileUrl, pageRef).catch(() => ""),
  ]);

  let handedOff = false;
  try {
    const { res } = await authedFetch("/show-add-dialog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: fileUrl,
        referer: pageRef,
        page_url: pageRef,
        cookie: cookie,
        user_agent: navigator.userAgent,
        filename: filename,
      }),
    });
    handedOff = res.ok;
  } catch (e) {
    handedOff = false;
  }
  console.debug(`[VG] intercept: browser lag ${browserLag}ms, handoff ${Date.now() - t0}ms, ok=${handedOff} cancelled=${cancelled}`);
  if (handedOff) {
    noteFavicon(item.referrer || item.url);
    VGBG.emit("sent", { items: [{ url: item.url, filename }], pageUrl: item.referrer || "", job_ids: [], viaIntercept: true });
    // v4.4: tidy the browser's downloads list. Only when the cancel worked;
    // a finished download's entry (cancel failed) stays, it is a real file.
    if (cancelled) { try { await chrome.downloads.erase({ id: item.id }); } catch (e) {} }
  } else {
    RECENT_INTERCEPT.delete(item.url);
    if (cancelled) {
      // The browser download was already cancelled: give it back if the app
      // rejected the handoff so the user's click never just vanishes. When the
      // cancel failed the browser's copy is complete, so re-issuing would only
      // create a duplicate.
      commandNotify("Video Grabber couldn't take that download. Saving it with the browser instead.");
      try {
        chrome.downloads.download({ url: item.url, filename: filename || undefined });
      } catch (_) {}
    }
  }
});

// Never hang on session-storage hydration: after 3 s answer with what we have.
function mapReadyOrTimeout() {
  return Promise.race([
    videoMapReady.catch(() => {}),
    new Promise((r) => setTimeout(r, 3000)),
  ]);
}

// ============================================================================
// Message dispatcher (Batch 1). One registry, one listener. A handler is
//   (msg, sender, respond) => true | void
// and returns true when it will call respond() later. Feature files
// (bg-features.js) add their own handlers through VGBG.on(), so this file
// keeps the sniffer, the app client and the interceptor, and nothing else.
// Unknown message types are ignored (not answered): other listeners in the
// extension may own them.
// ============================================================================
const HANDLERS = Object.create(null);
function on(type, fn) {
  if (HANDLERS[type]) VGLOG.warn("dispatch", "handler replaced: " + type);
  HANDLERS[type] = fn;
}

on("RELAY_DOWNLOAD", (msg, sender, respond) => {
  // From content.js overlay OR popup.js / side panel
  const tabId = sender.tab ? sender.tab.id : msg.tabId;
  // v4.5.2: the app can't fetch blob:/data: URLs; refuse them instead of queueing a dead job.
  if (/^(blob|data):/i.test(String(msg.url || ""))) {
    respond({ ok: false, error: "That video is only in the page (blob:). Pick the stream from the list or use Record.", code: "blob" });
    return true;
  }
  // A bookkeeping failure here must never block the download itself.
  try {
    if (!msg.skipList) addItem(tabId, { url: msg.url, source: "overlay", contentType: null });
  } catch (e) { VGLOG.warn("relay", "addItem failed (ignored)", e); }
  sendToBackend({
    url: msg.url,
    pageUrl: msg.pageUrl || msg.url,
    filename: msg.filename,
    format_id: msg.format_id,
    target_format: msg.target_format,
    download_playlist: msg.download_playlist || false,
  }).then(respond).catch((e) => respond({ ok: false, error: String(e) }));
  return true;
});

on("RELAY_BATCH", (msg, sender, respond) => {
  // items: [{url, filename}], from the popup's "Grab all media on this page"
  // and media-checklist send buttons. VERIFIED LIVE (popup.js x2 senders).
  const items = msg.items || [];
  // Playlist support: a top-level flag applies to items without their own.
  if (msg.download_playlist) {
    for (const it of items) {
      if (it.download_playlist === undefined) it.download_playlist = true;
    }
  }
  (async () => {
    const alive = await checkBackend();
    if (!alive) {
      respond({ ok: false, error: "Video Grabber app isn't running." });
      return;
    }
    // Page cookies go in the top-level field only when every item is on the
    // page's own host. Otherwise the top-level cookie is empty and each
    // item carries cookies fetched for its own URL, so nothing reaches a
    // third-party host.
    const allSameHost = items.every((it) => it && it.url && sameHost(it.url, msg.pageUrl));
    let cookie = "";
    let sendItems = items;
    if (allSameHost) {
      cookie = await cookieHeaderFor(msg.pageUrl).catch(() => "");
    } else {
      sendItems = await Promise.all(items.map(async (it) => ({
        ...it,
        cookie: it && it.url ? await cookieHeaderFor(it.url).catch(() => "") : "",
      })));
    }
    try {
      const { res, unpaired } = await authedFetch("/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: sendItems,
          referer: msg.pageUrl,
          page_url: msg.pageUrl,
          cookie,
          user_agent: navigator.userAgent,
          download_playlist: msg.download_playlist || false,
        }),
      });
      if (unpaired) {
        respond({ ok: false, error: "Not paired yet — open the extension's Options page and paste in the pairing token from the desktop app." });
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        noteFavicon(msg.pageUrl);
        VGBG.emit("sent", { items: sendItems, pageUrl: msg.pageUrl, job_ids: data.job_ids });
      }
      respond({ ok: res.ok, job_ids: data.job_ids, error: data.error });
    } catch (e) {
      respond({ ok: false, error: String(e) });
    }
  })();
  return true;
});

on("GET_VIDEOS", (msg, sender, respond) => {
  // Waits for the session-storage hydration (see videoMapReady).
  mapReadyOrTimeout().then(() => {
    const m = videoMap.get(msg.tabId);
    respond({ videos: m ? Array.from(m.values()) : [] });
  });
  return true;
});

on("CLEAR_VIDEOS", (msg, sender, respond) => {
  mapReadyOrTimeout().then(() => {
    videoMap.delete(msg.tabId);
    setBadge(msg.tabId, "");
    persistVideoMap(true);
    respond({ ok: true });
  });
  return true;
});

on("GET_ALL_VIDEOS", (msg, sender, respond) => {
  // Every tab with detected media: [{id, url, title, items}]. Tabs that
  // have been closed since detection are skipped.
  (async () => {
    await mapReadyOrTimeout();
    const out = [];
    for (const [tabId, m] of videoMap) {
      if (!m.size) continue;
      try {
        const tab = await chrome.tabs.get(tabId);
        out.push({ id: tabId, url: tab.url, title: tab.title,
                   items: Array.from(m.values()) });
      } catch (e) { /* tab closed */ }
    }
    respond({ tabs: out });
  })();
  return true;
});

on("PROBE_FORMATS", (msg, sender, respond) => {
  // Format-picker probe from the hover pill. Content scripts can't read
  // chrome.storage.local, so the token gets attached here.
  (async () => {
    const alive = await checkBackend();
    if (!alive) {
      respond({ ok: false, error: "Video Grabber app isn't running." });
      return;
    }
    // Forward the site's own cookies (url's origin first, page as
    // fallback only when the url is on the page's own host), plus
    // referer and UA, so restricted tweets probe the same way they download.
    const cookie = await cookieHeaderForItem(msg.url, msg.pageUrl);
    try {
      const { res, unpaired } = await authedFetch("/probe-formats", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: msg.url,
          referer: msg.pageUrl || msg.url,
          cookie: cookie,
          user_agent: navigator.userAgent,
        }),
      });
      const data = await res.json().catch(() => ({}));
      respond({ ok: res.ok && !unpaired, formats: data.formats || [],
                error: unpaired ? "not paired" : data.error });
    } catch (e) {
      respond({ ok: false, formats: [], error: String(e) });
    }
  })();
  return true;
});

on("SHOW_ADD_DIALOG", (msg, sender, respond) => {
  // Pill -> pre-download confirmation dialog in the desktop app.
  showAddDialogFor(msg).then(respond)
    .catch((e) => respond({ ok: false, error: String(e) }));
  return true;
});

on("VG_GESTURE", (msg, sender, respond) => {
  // v4.4: content.js saw a trusted click / key press / right-click. Feeds the
  // download interceptor's gate (see markGesture).
  markGesture();
  respond({ ok: true });
});

on("VG_STATE", (msg, sender, respond) => {
  // Armed-state query for the blob-download hook (content.js). "intercept"
  // is the mirrored interceptDownloads flag; awaiting interceptReady keeps
  // a cold service-worker wake from reporting false before the read lands.
  (async () => {
    try {
      // v4.5.2: bounded. A stalled chrome.storage read used to leave this reply
      // unsent until the page's 25 s timeout fired.
      const deadline = new Promise((r) => setTimeout(() => r(null), 5000));
      const got = await Promise.race([
        Promise.all([checkBackendCached(), getApiToken(), interceptReady]),
        deadline,
      ]);
      if (!got) { respond({ alive: false, paired: false, intercept: !!interceptDownloads, timedOut: true }); return; }
      const [alive, token] = got;
      respond({ alive: !!alive, paired: !!token, intercept: !!interceptDownloads });
    } catch (e) {
      respond({ alive: false, paired: false, intercept: false });
    }
  })();
  return true;
});

on("GET_UPLOAD_NONCE", (msg, sender, respond) => {
  // One-time nonce for a direct content-script -> backend upload. The
  // recording itself no longer crosses chrome.runtime.sendMessage (32MB
  // cap truncated long takes and produced corrupt files); only this
  // tiny nonce does.
  (async () => {
    try {
      const { res, unpaired } = await authedFetch("/upload-token", { method: "POST" });
      if (unpaired) {
        respond({ ok: false, error: "not paired" });
        return;
      }
      const data = await res.json();
      respond({ ok: res.ok, nonce: data.nonce, error: data.error });
    } catch (e) {
      respond({ ok: false, error: String(e) });
    }
  })();
  return true;
});

on("START_QUEUE", (msg, sender, respond) => {
  // v4.3: pill menu "Start Queue". The app's /queue-running route is the one
  // deliberate writer of queue_running; token and fetch live here.
  (async () => {
    respond(await setQueueRunning(true));
  })();
  return true;
});

on("SHOW_NOTIFICATION", (msg, sender, respond) => {
  // v4.0.2 Q1: recorder notifications via chrome.notifications — content
  // scripts can't call it directly, so recNotify() routes through here.
  // The "notifications" permission is declared in manifest.json.
  if (!VGCFG.notifyRecording) {   // v4.3: Settings > Notifications
    respond({ ok: true, muted: true });
    return;
  }
  try {
    chrome.notifications.create("", {
      type: "basic",
      iconUrl: chrome.runtime.getURL("icons/icon128.png"),
      title: String(msg.title || "Video Grabber"),
      message: String(msg.message || ""),
    });
  } catch (e) { VGLOG.debug("notify", "create failed", e); }
  respond({ ok: true });
});

// ---- Batch 1: queue switch used by START_QUEUE and the Batch 2 queue view.
async function setQueueRunning(running) {
  const alive = await checkBackend();
  if (!alive) return { ok: false, error: "Video Grabber app isn't running." };
  try {
    const { res, unpaired } = await authedFetch("/queue-running", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ running: !!running }),
    });
    if (unpaired) return { ok: false, error: "Not paired yet." };
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok && data.ok !== false, queue_running: data.queue_running, error: data.error };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

// ---- Batch 1: desktop application detection + capability detection ---------
// /health is open and carries an identity payload, so a different service on
// port 5757 is not mistaken for the app. Route support is probed once per
// app version (an OPTIONS-free check: a 404 means the route is missing, any
// other status, including 401, means it exists) and cached for the session.
const DESKTOP_ROUTES = ["/jobs", "/queue-status", "/queue-running", "/probe-formats", "/probe-head",
  "/redownload/x", "/clear-failed", "/reorder/x", "/dup-check", "/open-folder", "/diskspace", "/stats"];
let _desktopCache = null;   // {at, info}
async function desktopInfo(force) {
  if (!force && _desktopCache && Date.now() - _desktopCache.at < 60000) return _desktopCache.info;
  const info = { ok: true, alive: false, identity: false, version: "", paired: false, routes: {}, caps: {} };
  try {
    const res = await fetch(`${BACKEND_BASE}/health`, { method: "GET" });
    if (res.ok) {
      const j = await res.json().catch(() => ({}));
      info.alive = true;
      info.identity = j.app === "videograbber";
      info.version = String(j.version || "");
    }
  } catch (e) { /* app not running */ }
  info.paired = !!(await getApiToken());
  if (info.alive && info.identity) {
    const cacheKey = "vgRoutes:" + info.version;
    let routes = null;
    try { routes = (await chrome.storage.session.get(cacheKey))[cacheKey]; } catch (e) {}
    let cacheable = true;
    if (!routes) {
      routes = {};
      // OPTIONS only: the server answers it for a route that exists and 404s
      // for one that doesn't, and it never runs the route itself, so probing
      // /clear-failed or /queue-running cannot change anything.
      await Promise.all(DESKTOP_ROUTES.map(async (r) => {
        try {
          const res = await fetch(`${BACKEND_BASE}${r}`, { method: "OPTIONS" });
          routes[r] = res.status !== 404;
        } catch (e) { routes[r] = false; }
      }));
      // Sweep (v4.5.1): never cache an all-404 answer (app still starting) or a
      // probe made against an app that reported no version: both stay stale.
      cacheable = !!info.version && Object.values(routes).some(Boolean);
      if (cacheable) { try { await chrome.storage.session.set({ [cacheKey]: routes }); } catch (e) {} }
    }
    info.routes = routes;
    info.caps = {
      jobs: !!routes["/jobs"], queue: !!routes["/queue-status"] && !!routes["/queue-running"],
      formats: !!routes["/probe-formats"], head: !!routes["/probe-head"], retry: !!routes["/redownload/x"],
      clearFailed: !!routes["/clear-failed"], reorder: !!routes["/reorder/x"], dupCheck: !!routes["/dup-check"],
      openFolder: !!routes["/open-folder"],
    };
  }
  _desktopCache = { at: Date.now(), info };
  return info;
}
on("VG_DESKTOP_INFO", (msg, sender, respond) => {
  desktopInfo(!!msg.force).then(respond).catch((e) => respond({ ok: false, alive: false, error: String(e) }));
  return true;
});

// ---- Batch 1: standalone operation -----------------------------------------
// With the app off, a plain direct file can still be saved by the browser.
// Playlists, blob URLs and anything the app must merge are refused with a
// clear reason instead of saving a useless file.
async function standaloneDownload(msg) {
  const url = String(msg.url || "");
  if (!/^https?:/i.test(url)) return { ok: false, error: "Only http(s) links can be saved without the app." };
  if (/\.(m3u8|mpd)(\?|#|$)/i.test(url)) return { ok: false, error: "Streams need the desktop app to merge them. Start the app and retry." };
  if (!chrome.downloads || !chrome.downloads.download) return { ok: false, error: "This browser can't save downloads from an extension." };
  const filename = VGCORE.sanitizeName(msg.filename || "") || undefined;
  try {
    markGesture();
    const id = await chrome.downloads.download({ url, filename, conflictAction: "uniquify", saveAs: false });
    VGLOG.info("standalone", "browser download started", { id, host: VGCORE.hostOf(url) });
    return { ok: true, downloadId: id, standalone: true };
  } catch (e) {
    return { ok: false, error: String(e && e.message ? e.message : e) };
  }
}
on("VG_STANDALONE_DOWNLOAD", (msg, sender, respond) => {
  standaloneDownload(msg).then(respond);
  return true;
});

// ---- Batch 1: diagnostics --------------------------------------------------
on("VG_DIAG", (msg, sender, respond) => {
  (async () => {
    await VGLOG.hydrate();
    let storeBytes = null;
    try { storeBytes = await chrome.storage.local.getBytesInUse(null); } catch (e) {}
    respond({
      ok: true,
      version: chrome.runtime.getManifest().version,
      caps: VGCHROME.caps(true),
      desktop: await desktopInfo(false).catch(() => null),
      tabsTracked: videoMap.size,
      itemsTracked: Array.from(videoMap.values()).reduce((n, m) => n + m.size, 0),
      interceptDownloads: !!interceptDownloads,
      storageBytes: storeBytes,
      log: VGLOG.dump(msg.level ? { level: msg.level } : undefined),
    });
  })();
  return true;
});
on("VG_DIAG_CLEAR", (msg, sender, respond) => { VGLOG.clear(); respond({ ok: true }); });
on("VG_PING", (msg, sender, respond) => { respond({ ok: true, t: Date.now() }); });


// ---- single guarded listener ------------------------------------------------
chrome.runtime.onMessage.addListener((msg, sender, rawSendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  const handler = HANDLERS[msg.type];
  if (!handler) return false;
  if (msg.type !== "VG_GESTURE" && msg.type !== "VG_PING") {
    VGLOG.debug("dispatch", msg.type, { from: sender && sender.tab ? "tab " + sender.tab.id : "extension page" });
  }
  // Single, guarded responder: one reply at most, and a closed port (the tab
  // navigated away) is logged instead of throwing.
  let responded = false;
  const respond = (payload) => {
    if (responded) return;
    responded = true;
    try {
      rawSendResponse(payload);
    } catch (e) {
      VGLOG.warn("dispatch", "sendResponse failed for " + msg.type, e);
    }
    if (chrome.runtime.lastError) {
      VGLOG.warn("dispatch", "lastError after reply to " + msg.type + ": " + chrome.runtime.lastError.message);
    }
  };
  try {
    const r = handler(msg, sender, respond);
    // A handler that returned a promise is treated as async and answered with
    // its value; a throw or rejection becomes a normal error reply.
    if (r && typeof r.then === "function") {
      r.then((v) => respond(v === undefined ? { ok: true } : v),
             (e) => { VGLOG.error("dispatch", msg.type + " rejected", e); respond({ ok: false, error: "Background error: " + String(e && e.message ? e.message : e) }); });
      return true;
    }
    return r === true;
  } catch (e) {
    VGLOG.error("dispatch", msg.type + " threw", e);
    respond({ ok: false, error: "Background error: " + String(e && e.message ? e.message : e) });
    return false;
  }
});

// ---- public surface for feature files ---------------------------------------
const _listeners = Object.create(null);
const VGBG = {
  on, handlers: HANDLERS,
  emit(evt, payload) { for (const fn of _listeners[evt] || []) { try { fn(payload); } catch (e) { VGLOG.error("emit", evt, e); } } },
  listen(evt, fn) { (_listeners[evt] = _listeners[evt] || []).push(fn); },
  get cfg() { return VGCFG; },
  videoMap, videoMapReady, mapReadyOrTimeout, addItem, setBadge,
  checkBackend, authedFetch, getApiToken, sendToBackend, showAddDialogFor, cookieHeaderForItem,
  cookieHeaderFor, sameHost, setQueueRunning, desktopInfo, standaloneDownload, noteFavicon,
  commandNotify, markGesture, pickLargestItem, hostOf,
};
self.VGBG = VGBG;
try { importScripts("bg-features.js"); } catch (e) { VGLOG.error("boot", "bg-features.js failed to load", e); }
try { importScripts("bg-library.js"); } catch (e) { VGLOG.error("boot", "bg-library.js failed to load", e); }
VGLOG.info("boot", "service worker ready v" + chrome.runtime.getManifest().version);
// bg-companion.js: companion pet messages for the panel. Loaded by background.js after bg-library.js:
//   try { importScripts("bg-companion.js"); } catch (e) { VGLOG.error("boot", "bg-companion.js failed to load", e); }
// The token never leaves the background worker. The panel only sends the four message types below.
(function () {
  "use strict";
  const B = self.VGBG, C = self.VGCORE, L = self.VGLOG;
  if (!B || !C || !L) {
    try { console.warn("bg-companion.js: VGBG/VGCORE/VGLOG are not ready, companion messages are disabled. It must load after bg-library.js."); } catch (e) { /* ignore */ }
    return;
  }

  const ACTIONS = new Set(["pet", "feed", "play", "nap", "enable", "disable"]);
  const SPRITE_NAME = /^[a-z0-9_-]+\.png$/i;
  const spriteCache = new Map();          // sheet name -> data URL (sheets are small and never change)
  let manifest = null, manifestAt = 0;

  async function app(path, opts) {
    opts = opts || {};
    if (!(await B.checkBackend())) return { ok: false, offline: true, error: "Video Grabber app isn't running." };
    try {
      const { res, unpaired } = await B.authedFetch(path, {
        method: opts.method || "GET",
        headers: opts.body ? { "Content-Type": "application/json" } : {},
        body: opts.body ? JSON.stringify(opts.body) : undefined,
      });
      if (unpaired) return { ok: false, error: "Not paired yet.", code: "not_paired" };
      const data = await res.json().catch(() => ({}));
      if (!res.ok) return { ok: false, status: res.status, data, error: (data && data.error) || ("HTTP " + res.status) };
      return { ok: true, status: res.status, data };
    } catch (e) {
      const c = C.classifyError(e);
      return { ok: false, error: c.message, code: c.code };
    }
  }

  B.on("COMPANION_STATE", async () => app("/companion"));

  B.on("COMPANION_MANIFEST", async () => {
    if (manifest && Date.now() - manifestAt < 300000) return { ok: true, data: manifest };
    const r = await app("/companion/manifest");
    if (r.ok) { manifest = r.data; manifestAt = Date.now(); }
    return r;
  });

  B.on("COMPANION_ACTION", async (msg) => {
    const action = String((msg && msg.action) || "");
    if (!ACTIONS.has(action)) return { ok: false, error: "Unknown action." };
    return app("/companion/action", { method: "POST", body: { action } });
  });

  B.on("COMPANION_SPRITE", async (msg) => {
    const name = String((msg && msg.name) || "");
    if (!SPRITE_NAME.test(name)) return { ok: false, error: "Bad sprite name." };
    if (spriteCache.has(name)) return { ok: true, data: { dataUrl: spriteCache.get(name) } };
    if (!(await B.checkBackend())) return { ok: false, offline: true, error: "Video Grabber app isn't running." };
    try {
      const { res, unpaired } = await B.authedFetch("/companion/sprite/" + encodeURIComponent(name));
      if (unpaired) return { ok: false, error: "Not paired yet.", code: "not_paired" };
      if (!res.ok) return { ok: false, error: "HTTP " + res.status };
      const bytes = new Uint8Array(await res.arrayBuffer());
      let bin = "";
      for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      const dataUrl = "data:image/png;base64," + btoa(bin);
      spriteCache.set(name, dataUrl);
      return { ok: true, data: { dataUrl } };
    } catch (e) {
      const c = C.classifyError(e);
      return { ok: false, error: c.message, code: c.code };
    }
  });
})();
