# Song Request

In Live Interaction → Song Request, enable requests and choose how to handle them. Viewers can send `点歌 冷太阳` or `能不能点歌《冷太阳》`.

- **Built-in queue** is the default. The host can move requests to the front, skip the first request, or open its matched Bilibili video. A failed search or browser handoff keeps the first request available for retry.
- **Open Bilibili video** searches and hands the result to the browser automatically. A successful handoff blocks the same query for 90 seconds, even if another viewer requests it. The panel reports the handoff as opened. Audio and autoplay depend on the browser.

Both modes use the plugin's existing live event pipeline. Disable a legacy external opener if it is still running so the same request is handled once.

## Matching and feedback

- Song requests are off by default. Only ordinary chat can trigger the feature. Text in gifts, Super Chats, guard purchases and presence events keeps its own route.
- The default triggers are `点歌 / 我想听 / 来一首 / 来首 / 放一首 / 放首 / 求歌`. Triggers can appear inside a sentence. Longer triggers win at the same position, and common negations and question particles are ignored. A quoted title can follow a leading bracketed label. Closing punctuation, including full-width parentheses, ends the query, and the title is capped at 40 characters.
- Permissions are `anyone`, `fans` (Bilibili fan medal or captain tier) and `guard` (captain tier). The configurable per-viewer cooldown defaults to 30 seconds.
- The event goes through the existing permission, moderation and safety checks. The plugin sends a short reply about the result through the normal Dispatcher. Dry run skips queue writes, search and browser handoff.
- Search uses the host's existing Bilibili client anonymously. In returned order, it prefers the first valid BV result up to ten minutes long. When none qualifies, it uses the first valid BV result from the same response. An empty match is shown in the panel. Lookup errors, throttling and a browser refusing the handoff do not report playback.

## Runtime and panel

The song request module keeps up to 20 queued items, the last opened item and 50 recent results. Requests carry bounded display names and song titles in memory. It consumes live events already in memory and never needs the diagnostic file or stored Bilibili account credentials. Starting or ending a live session clears its queue, request history and viewer cooldowns.

Search runs only for a direct request or a host opening the queue head. Both paths share one in-flight lookup, a 1.5-second minimum interval and a ten-second lookup deadline. HTTP 503 can retry up to two times within that deadline. HTTP 412, HTTP 429 and platform rate-limit responses end the lookup and pause new searches for 60 seconds. The panel uses its existing dashboard refresh to show the queue and outcomes. Automatic handoff rechecks session, mode, permissions and safety before asking the browser to open a video.

- `song_request_status` reads the queue, the last opened item and recent request results.
- `song_request_jump(request_id)` moves a pending item to the front.
- `song_request_advance(request_id, skip=False)` opens or skips the displayed queue head. A concurrent operation or a stale request ID cannot advance a different item.

## Verification

Run `tests/test_song_request.py`, `tests/test_song_request_pipeline.py` and `tests/test_song_request_ui_contracts.py`, the plugin manifest check, and the hosted panel checker. These cover recognition, permissions after EventBus selection, throttling, stale sessions, queue controls, and mocked browser handoff. Listening in a real stream and hearing browser audio are separate acceptance checks.
