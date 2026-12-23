// skin.js: handheld-shell look for the popup. Shell colors come from theme.js,
// download thumbnails from the app, page thumbnails from the page itself.
(() => {
  const BASE = "http://127.0.0.1:5757";
  document.body.classList.add("vgskin");
  const svg = (d) => `<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true"><path d="${d}"/></svg>`;
  const ICONS = { page: "M3 11 12 3l9 8v10h-6v-6H9v6H3z", library: "M3 4h8v16H3zm10 0h8v16h-8z",
    queue: "M4 5h3v3H4zm5 0h11v3H9zM4 11h3v3H4zm5 0h11v3H9zM4 17h3v3H4zm5 0h11v3H9z",
    archive: "M3 4h18v5H3zm1 7h16v9H4zm5 2v2h6v-2z", tools: "M21 7a5 5 0 0 1-7 5l-7 8-3-3 8-7a5 5 0 0 1 6-7l-3 3 3 3z" };
  for (const [id, d] of Object.entries(ICONS)) document.getElementById("nav-" + id)?.insertAdjacentHTML("afterbegin", svg(d));

  // Four simple chips that drive the existing type checkboxes.
  const panel = document.getElementById("filterPanel");
  if (panel) {
    const KINDS = { All: null, Video: ["mp4", "webm", "m3u8"], Audio: ["mp3"], Files: ["image", "doc", "archive", "programs", "other"] };
    const bar = document.createElement("div"); bar.className = "kinds";
    for (const [name, kinds] of Object.entries(KINDS)) {
      const b = document.createElement("button"); b.type = "button"; b.textContent = name;
      b.addEventListener("click", () => {
        panel.querySelectorAll("input[value]").forEach((c) => {
          const on = !kinds || kinds.includes(c.value);
          if (c.checked !== on) c.click();
        });
        bar.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      });
      bar.append(b);
    }
    panel.before(bar);
  }

  const cache = new Map();   // job id -> object URL, or "" when there is none
  async function jobThumb(row) {
    const id = row.dataset.job;
    if (!cache.has(id)) {
      cache.set(id, "");
      const { apiToken } = await chrome.storage.local.get("apiToken");
      const r = await fetch(`${BASE}/thumb/${encodeURIComponent(id)}`, { headers: { "X-API-Token": apiToken } }).catch(() => null);
      if (r && r.ok) cache.set(id, URL.createObjectURL(await r.blob()));
    }
    if (cache.get(id)) put(row, cache.get(id));
  }
  function put(row, src) {
    if (row.querySelector(".vgthumb")) return;
    const img = document.createElement("img"); img.className = "vgthumb"; img.alt = ""; img.src = src;
    img.onerror = () => img.remove();
    row.classList.add("has-thumb");
    row.prepend(img);
  }

  let poster = "";
  const decorate = () => {
    document.querySelectorAll(".rjob[data-job]:not(.has-thumb)").forEach(jobThumb);
    if (poster) document.querySelectorAll("#mediaList .mrow:not(.has-thumb)").forEach((r) => put(r, poster));
  };
  new MutationObserver(decorate).observe(document.body, { childList: true, subtree: true });
  chrome.tabs.query({ active: true, currentWindow: true })
    .then(([tab]) => chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () =>
      document.querySelector("video[poster]")?.poster || document.querySelector('meta[property="og:image"]')?.content || "" }))
    .then((res) => { poster = res?.[0]?.result || ""; decorate(); })
    .catch(() => {});
})();
