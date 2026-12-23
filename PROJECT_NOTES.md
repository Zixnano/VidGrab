# Video Grabber: project overview

## How to use this file (read first, AI assistants)
- This is the hand-off overview for a personal project. The owner pastes it at the start of a new chat so you are up to speed.
- Do not ask for "all the code". The file map at the bottom lists every file with a one-line purpose and what it imports. Ask the owner for only the files a task needs, or for `_ai/OUTLINE.md` (every class and function with line numbers).
- Files arrive in bundles with markers like `##### FILE: backend/engines.py | 1362 lines #####`. The path in the marker is the real path in the repo.
- The "Status" section after this file lists open items and recent decisions (hand-kept). Everything under "Auto-generated from the code" is rebuilt from the repo and git, so it is current: versions, engines, HTTP routes, CI, unpushed or uncommitted work, recent commits, and a check for notes that point at files that no longer exist.
- At the end of a session, tell the owner which open items to add or close. They run `make_overview.bat todo "text"` and `make_overview.bat done "text"`.
- This notes file only holds slow-changing things (what the app is, architecture, rules, preferences). If something in it is wrong, say so and give the corrected line.

## What it is
A personal, Windows-only replacement for Internet Download Manager. Three parts that run locally:
1. A browser extension (Manifest V3, loaded unpacked in Vivaldi/Chrome from `extension/`). It shows a floating pill over media, sniffs network requests for media URLs, and sends them to the app.
2. A Python Flask backend on `127.0.0.1:5757` (`backend/`), protected by an API token the extension gets by pairing.
3. A PySide6 (Qt) desktop GUI in the same process (Flask runs in a thread, Qt on the main thread). The look is a Game Boy Advance SP style shell with themes.

Python 3.14. yt-dlp is the main engine. Packaged as a PyInstaller build by GitHub Actions.

## Architecture in one paragraph
Extension `content.js` scans `<video>` tags and `background.js` sniffs web requests. Clicking the pill POSTs the URL (plus cookies, referer, user agent as headers) to `/download`. `api.py` creates a Job (`jobs.py` holds the state machine, one `transition()` function). `engines.route_for(url)` picks the engine: yt-dlp (YouTube, most sites, HLS/DASH), Streamlink (live streams such as Twitch, optional), or the built-in generic downloader in `downloader.py` (direct files, parallel Range segments). `downloader.py` runs the dispatcher loop that starts queued jobs, reports progress to the GUI, and afterwards may merge DASH, repair recordings, convert to mp4, extract archives. Settings live in `settings.py` (`STATE`, `settings.json`).

## Install layout and updates
- Installed app is a split layout: a thin supervisor `VideoGrabber.exe` (`launcher.py`), the app host (`app_host.py`), `app\` (plain .py files), `runtime\` (site-packages, ffmpeg, ffprobe, deno), plus `recovery.exe` (`recovery_ui.py`) if the app crashes repeatedly. `vg_state.py` is the shared state module. `crash_dump.py` writes crash reports.
- App updates: push to `main` -> GitHub Actions `build-exe.yml` builds and publishes release tag `v<run_number>`. The app's Update button (`updater.py`, `updater.bat`, `updater_ui.py`) downloads the app-only zip and swaps files. The displayed version in the status bar is the build number (for example v110); `APP_VERSION` in `settings.py` is a separate semver string.
- yt-dlp updates itself without a new release (`ytdlp_update.py`): staged, applied on next launch. ffmpeg and deno update through `component_updater.py`, also applied on next launch.
- CI only runs on pushes touching `backend/**` or the workflow file. Extension-only changes do not build anything. Jobs: build -> integration (supervisor tests) -> publish (marks the release as latest). The Update button only sees a release after publish finishes.
- CI downloads ffmpeg from BtbN GitHub releases with retries (gyan.dev timed out on the runner).

## Running from source
- `cd backend`, then `.venv\Scripts\activate.bat`, then `python -u server.py`.
- Extension: load the `extension\` folder unpacked, click reload on the extensions page after changing it.
- Logs, settings and job history live in `%USERPROFILE%\Downloads\VideoGrabber\` (log: `logs\videograbber.log`).

## Engine and download rules (important behavior)
- A download uses only `route_for(url)[0]`. There is no fall-through once a job starts. Probing (`/probe-formats`) does fall through the list.
- Streamlink is optional. `engines.find_streamlink()` looks in runtime folders, PATH, the Python Scripts folder, Program Files, and `python -m streamlink`. If it is missing, `route_for()` leaves it out of the default pool and ignores per-site rules that point to it.
- The generic segmented downloader splits big direct files into parallel Range requests. If a server answers 200, or (after the latest fix) 403 or 416, on a segment it falls back to a single stream. HTTP 429 and 503 on a segment are retried with backoff.
- Cookies reach yt-dlp as request headers sent by the extension.

## Do NOT reintroduce (each of these broke things)
- `cookiesfrombrowser` or `cookiefile` in the normal flow (DPAPI crashes). Pass cookies as headers.
- `http_chunk_size` or `concurrent_fragment_downloads` in yt-dlp options.
- `merge_output_format` "mkv" unless the user asks for mkv (default format is `bv*+ba/b`).
- A hardcoded `extractor_args.youtube.player_client`. It must come from the `ytdlp_player_clients` setting.
- Startup code that runs pip through `sys.executable` in the frozen exe (it fork-bombed).

## Known quirks (from earlier notes, verify before relying on them)
- HLS/DASH `.m3u8` sometimes shows as a tiny low-resolution download or falls back to MediaRecorder.
- yt-dlp sometimes ignores the filename template on HLS, which can break "Open Folder".
- Some CDNs block Python's TLS fingerprint; yt-dlp `impersonate` "chrome" helps.
- YouTube "Sign in to confirm you're not a bot" is mitigated by the bgutil PO token provider (Deno), and can still happen on a flagged home IP.

## How the owner likes to work
- Full patched files, never diffs or snippets to merge by hand.
- Everything worked on in one zip each time, with the zip name updated a little (version or phase suffix).
- Short answers. No em dashes in writing. Few questions: if there is a better fix, do it and report it afterwards.
- Test each fix separately before moving on to the next.
- Patch existing code, do not rewrite wholesale. Preserve existing log messages and comments. If an interface changes, update every call site in the same response.
