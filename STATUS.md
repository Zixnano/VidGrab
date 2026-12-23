# Status (hand-kept: use the todo / done commands or edit directly)

## Open
- Companion cleanup (pixel pet in its own window, mini games, sticker board, achievements, under `backend/companion/`): the owner finds it disconnected from the app. Leaning: remove the mini games, sticker board and separate window, replace with a "Trainer Card" stats page (total downloaded, top sites, streak, fastest speed, milestone badges) with the small puppy sprite reacting to real download events. Not started. (added 2026-12-12)
- Verify the segmented-download fallback on HTTP 416/403 with the book site that failed ("segment 6 got HTTP 416, expected 206") once it is pushed. (added 2026-12-12)

## Done (latest 20)
- Streamlink made optional: finder, routing skips it when missing, clearer engine-versions dialog (done 2026-12-12)
- CI ffmpeg download moved from gyan.dev to BtbN GitHub releases with retries (done 2026-12-12)
