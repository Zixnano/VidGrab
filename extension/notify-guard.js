// notify-guard.js: the same notification is shown at most once per 10 minutes,
// so a closed desktop app can't flood the screen.
(() => {
  const api = chrome.notifications;
  if (!api?.create || api.__vgGuarded) return;
  const real = api.create.bind(api);
  const QUIET = 10 * 60 * 1000, KEY = "vgNotified";
  let queue = Promise.resolve();   // one at a time, so a burst can't slip through
  api.create = (...args) => {
    const cb = typeof args[args.length - 1] === "function" ? args.pop() : null;
    const opts = args[args.length - 1] || {};
    const id = typeof args[0] === "string" ? args[0] : "";
    const text = `${opts.title}|${opts.message}`;
    const key = /(isn't|not) running|unreachable/i.test(text) ? "app-down" : text;
    const result = queue.then(async () => {
      const seen = (await chrome.storage.session.get(KEY).catch(() => ({})))[KEY] || {};
      const now = Date.now();
      if (now - (seen[key] || 0) < QUIET) return id;
      for (const k of Object.keys(seen)) if (now - seen[k] >= QUIET) delete seen[k];
      seen[key] = now;
      await chrome.storage.session.set({ [KEY]: seen }).catch(() => {});
      return new Promise((done) => real(...args, done));
    });
    queue = result.catch(() => {});
    if (cb) result.then(cb);
    return result;
  };
  api.__vgGuarded = true;
})();
