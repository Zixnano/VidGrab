// suno-hook.js: runs in the page's own world on suno.com (document_start).
//
// Suno's CDN now wants signed links, so a link guessed from the song id is
// refused (CloudFront "MissingKey"). The page itself learns the working link
// for each song from its API responses. This script only LISTENS: it reads
// copies of JSON responses, picks out songs ({id, title, audio url}) and hands
// them to suno.js with window.postMessage. It never changes a request or a
// response.
(() => {
  "use strict";
  if (window.__vgSunoHook) return;
  window.__vgSunoHook = true;

  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const SUNO_HOST = /(^|\.)suno\.(ai|com)$/i;
  const MAX_DEPTH = 8;
  const MAX_CLIPS = 500;

  function goodUrl(u) {
    if (typeof u !== "string" || !/^https:\/\//i.test(u)) return "";
    try { return SUNO_HOST.test(new URL(u).hostname) ? u : ""; } catch (e) { return ""; }
  }

  function pickUrl(o) {
    let url = goodUrl(o.audio_url);
    const media = o.media_urls || o.mediaUrls;
    if (Array.isArray(media)) {
      for (const m of media) {
        if (m && /mp3/i.test(String(m.type || m.format || m.url || "")) && goodUrl(m.url)) { url = m.url; break; }
      }
    }
    return url;
  }

  function harvest(node, out, depth) {
    if (!node || depth > MAX_DEPTH || out.length >= MAX_CLIPS) return;
    if (Array.isArray(node)) { for (const x of node) harvest(x, out, depth + 1); return; }
    if (typeof node !== "object") return;
    if (typeof node.id === "string" && UUID.test(node.id)) {
      const url = pickUrl(node);
      if (url) out.push({ id: node.id.toLowerCase(), url, title: typeof node.title === "string" ? node.title : "" });
    }
    for (const k of Object.keys(node)) {
      const v = node[k];
      if (v && typeof v === "object") harvest(v, out, depth + 1);
    }
  }

  function post(json) {
    try {
      const clips = [];
      harvest(json, clips, 0);
      if (clips.length) window.postMessage({ source: "vg-suno-hook", clips }, "*");
    } catch (e) { /* never disturb the page */ }
  }

  // fetch: look at a clone of JSON answers from suno hosts.
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === "function") {
      window.fetch = function (...args) {
        const p = origFetch.apply(this, args);
        try {
          p.then((res) => {
            try {
              if (!res || !res.ok || !SUNO_HOST.test(new URL(res.url).hostname)) return;
              if (!/json/i.test(res.headers.get("content-type") || "")) return;
              res.clone().json().then(post).catch(() => {});
            } catch (e) { /* ignore */ }
          }).catch(() => {});
        } catch (e) { /* ignore */ }
        return p;
      };
    }
  } catch (e) { /* ignore */ }

  // XMLHttpRequest: same idea on load.
  try {
    const proto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (proto && proto.send) {
      const origSend = proto.send;
      proto.send = function (...args) {
        try {
          this.addEventListener("load", function () {
            try {
              if (!SUNO_HOST.test(new URL(this.responseURL).hostname)) return;
              if (this.responseType && this.responseType !== "text" && this.responseType !== "json") return;
              if (!/json/i.test(this.getResponseHeader("content-type") || "")) return;
              post(this.responseType === "json" ? this.response : JSON.parse(this.responseText));
            } catch (e) { /* ignore */ }
          });
        } catch (e) { /* ignore */ }
        return origSend.apply(this, args);
      };
    }
  } catch (e) { /* ignore */ }
})();
