# Video Grabber roadmap

Status as of 2026-12-23, from a code search (not a live run).
[x] done, [~] partly, [ ] not started.

**You are here: v13 is done, v14 is in progress.**

## v13: The Database (done)
- [x] Migrate jobs.json to SQLite (WAL)
- [x] Remove the 2,000-job MAX_HISTORY cap
- [x] Move download_stats into SQLite
- [x] `archived` flag instead of the old-errors time filter
- [x] Paged loading, 100 rows at a time
- [x] FTS5 search over filenames, URLs and metadata

## v14: The Truth (current)
- [~] Structured error taxonomy with buttons (errors are classified; popup has Retry; no Sign In action)
- [~] Friendly failure reason in the row (popup shows plain labels; the app window does not yet)
- [~] "Other" category: magic-byte sniffing (fixes extensions on finished files)
- [ ] Multi-selection panel: total size, status breakdown, batch actions
- [~] Dead settings: `prefer_source_quality` is saved but nothing reads it; `double_click` is wired; the other four not rechecked
- [~] "Copy Diagnostics" (exists in Recovery only, not the main app)

## v15: The Library
- [ ] Date and Site filters
- [ ] Grid view with thumbnails (extension has row thumbnails only)
- [ ] Delete to Recycle Bin
- [ ] Rules UI: per-site naming and post-download actions
- [~] Scheduler (extension can schedule sends; the app does not hold jobs for off-peak)
- [~] Subscriptions (extension has a watch list; no channel auto-download)

## v16: The Vault (not started)
- [ ] Provenance: SHA-256, source URL, uploader, title, thumbnail, date
- [ ] Optional .vgmeta.json sidecar
- [ ] User notes and tags
- [ ] Archive health: hashing, relink, missing files, source gone
- [ ] Linked edits
- [ ] Self-healing: re-fetch, quality upgrades, duplicates
- [ ] Semantic layer: Whisper, scene detection, smart collections
- [ ] Full vault export/import

## v17+: Distribution and future
- [~] Accessibility pass (some labels and keyboard support in the extension)
- [ ] Native messaging instead of HTTP/pairing
- [ ] Code signing
- [ ] Installer and winget
- [ ] First-run wizard
- [ ] Chrome/Edge store listing
- [ ] Firefox, Edge, Safari
