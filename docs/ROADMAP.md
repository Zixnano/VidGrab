# Video Grabber roadmap

Status as of 2026-12-23, from a code search (not a live run).
[x] done, [~] partly, [ ] not started.

**You are here: v14 is done, v15 is in progress.**

## v13: The Database (done)
- [x] Migrate jobs.json to SQLite (WAL)
- [x] Remove the 2,000-job MAX_HISTORY cap
- [x] Move download_stats into SQLite
- [x] `archived` flag instead of the old-errors time filter
- [x] Paged loading, 100 rows at a time
- [x] FTS5 search over filenames, URLs and metadata

## v14: The Truth (done)
- [x] Structured error taxonomy with buttons (Retry, Sign in on site, Open source page)
- [x] Friendly failure reason in the row (popup and app window)
- [x] "Other" category: magic-byte sniffing, then the file moves to its real category
- [x] Multi-selection panel: total size, status breakdown, batch actions
- [x] Dead settings: clipboard monitor and minimum speed work; unused quality and subtitle controls removed
- [x] "Copy Diagnostics" (Tools > App, and Recovery)

## v15: The Library
- [x] Date and Site filters
- [x] Grid view with thumbnails (app, Ctrl+G; covers loaded rows)
- [x] Delete to Recycle Bin
- [x] Rules: per-site naming and move-to-folder (app, Rules button)
- [x] Scheduler: hold jobs until off-peak hours (app must be running)
- [x] Subscriptions: new videos from a channel or playlist (app must be running)

## v16: The Vault (built, needs a live test)
- [x] Provenance: SHA-256, source URL, title, uploader, date, video thumbnail
- [x] Optional .vgmeta.json sidecar
- [x] User notes and tags
- [x] Archive health: hashing, missing files, relink by hash (source-gone check on demand)
- [x] Linked edits: mark a file as an edit of an original
- [x] Self-healing: re-download, duplicates, quality upgrades
- [x] Semantic layer: smart collections, scene list, transcripts (needs Whisper installed)
- [x] Vault export/import (records and media, both directions)

## v17+: Distribution and future
- [~] Accessibility pass (some labels and keyboard support in the extension)
- [ ] Native messaging instead of HTTP/pairing
- [ ] Code signing
- [ ] Installer and winget
- [ ] First-run wizard
- [ ] Chrome/Edge store listing
- [ ] Firefox, Edge, Safari
