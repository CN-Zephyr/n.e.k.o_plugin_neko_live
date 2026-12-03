"""SongRequestModule: matching, permission, cooldown, queueing and jump."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from plugin.plugins.neko_live.core.contracts import LiveConfig
from plugin.plugins.neko_live.core.contracts_safety import SafetyDecision
from plugin.plugins.neko_live.modules.song_request import SongRequestModule
from plugin.plugins.neko_live.modules.song_request.settings import (
    DEFAULT_TRIGGER_TEXT,
    normalize_cooldown,
    normalize_permission,
    normalize_triggers,
    trigger_tuple,
)


def _config(**overrides):
    values = {"song_request_enabled": True, "song_request_cooldown_seconds": 30}
    values.update(overrides)
    return LiveConfig.from_mapping(values)


def _ctx(**config):
    return SimpleNamespace(config=_config(**config))


def _event(uid="1001", nickname="观众A", **raw):
    return SimpleNamespace(uid=uid, nickname=nickname, raw=raw)


def _module(ctx):
    module = SongRequestModule()
    module.ctx = ctx
    return module


def test_settings_normalization():
    assert normalize_triggers(" 点歌 \n\n点歌\n来首") == "点歌\n来首"
    assert normalize_triggers(123) == DEFAULT_TRIGGER_TEXT
    assert trigger_tuple("来首\n来一首")[0] == "来一首"
    assert normalize_permission("GUARD") == "guard"
    assert normalize_permission("vip") == "anyone"
    assert normalize_cooldown("9999") == 3600
    assert normalize_cooldown("-5") == 0
    assert normalize_cooldown(True) == 30


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("点歌 晴天", "晴天"),
        ("点歌：晴天", "晴天"),
        ("来一首晴天", "晴天"),
        ("点歌", ""),
        ("今天想请你点歌 冷太阳", "冷太阳"),
        ("点歌（冷太阳）今天想听", "冷太阳"),
        ("点歌 冷太阳）接着还有无关内容》", "冷太阳"),
        ("点歌 " + "歌" * 45, "歌" * 40),
    ],
)
def test_match_extracts_query(text, query):
    module = _module(_ctx())
    assert module.match(text) == query


def test_match_ignores_other_text_and_disabled_config():
    assert _module(_ctx()).match("今天天气不错") is None
    assert _module(_ctx(song_request_enabled=False)).match("点歌 晴天") is None
    assert _module(_ctx()).match("点歌 晴天", event_type="gift") is None


def test_explicit_polite_requests_and_quoted_titles():
    module = _module(_ctx())
    assert module.match("能不能点歌【洛天依AI 英语】《Dream It Possible》（ACE Cover）") == "Dream It Possible"
    assert module.match("能不能点歌 冷太阳") == "冷太阳"
    assert module.match("点歌「冷太阳」今晚想听") == "冷太阳"
    assert module.match("今天别点歌了") is None
    assert module.match("主播不要给我点歌 冷太阳") is None
    assert module.match("这个直播间能不能点歌呀") is None


async def test_builtin_video_search_uses_first_valid_short_result(monkeypatch):
    from bilibili_api import search
    from plugin.plugins.neko_live.modules.song_request.bilibili_video import search_video

    rows = [
        {"bvid": "https://example.com", "duration": "2:01"},
        {"bvid": "BV1xt421K7F7", "duration": "10:01", "title": "First long result"},
        {"bvid": "BV1gs411P7oA", "duration": "unknown", "title": "Second result"},
    ]
    stub = AsyncMock(return_value={"result": rows})
    monkeypatch.setattr(search, "search_by_type", stub)
    assert await search_video("晴天") == ("https://www.bilibili.com/video/BV1xt421K7F7", "First long result")
    stub.assert_awaited_once_with("晴天", search.SearchObjectType.VIDEO, page_size=20)
    rows.extend([
        {"bvid": "BV1gs411P7oA", "duration": "0:10:00", "title": '<em class="keyword">A</em> &amp; B'},
        {"bvid": "BV1xt421K7F7", "duration": "9:7", "title": "Top results for alternate query"},
    ])
    assert await search_video("A & B") == ("https://www.bilibili.com/video/BV1gs411P7oA", "A & B")
    assert await search_video("alternate query") == ("https://www.bilibili.com/video/BV1gs411P7oA", "A & B")
    rows[:] = [{"bvid": "https://example.com", "duration": "2:01"}]
    assert await search_video("晴天") is None


@pytest.mark.parametrize("recovers", [True, False])
async def test_video_search_retries_503_at_most_twice(monkeypatch, recovers):
    from bilibili_api import NetworkException, search
    from plugin.plugins.neko_live.modules.song_request import bilibili_video

    unavailable = NetworkException(503, "Unavailable")
    stub = AsyncMock(side_effect=[unavailable, unavailable, {} if recovers else unavailable])
    sleep = AsyncMock()
    monkeypatch.setattr(search, "search_by_type", stub)
    monkeypatch.setattr(bilibili_video, "asyncio", SimpleNamespace(timeout=asyncio.timeout, sleep=sleep))
    if recovers:
        assert await bilibili_video.search_video("冷太阳") is None
    else:
        with pytest.raises(NetworkException):
            await bilibili_video.search_video("冷太阳")
    assert stub.await_count == 3
    assert [call.args for call in sleep.await_args_list] == [(1.5,), (3.0,)]


@pytest.mark.parametrize("provider_code", [412, 429, -352])
@pytest.mark.parametrize("mode", ["bilibili_video", "playlist"])
async def test_rate_limited_search_cools_down_both_entry_points(monkeypatch, provider_code, mode):
    from bilibili_api import NetworkException, ResponseCodeException, search

    limited = (NetworkException(provider_code, "Limited") if provider_code > 0
               else ResponseCodeException(provider_code, "Limited"))
    mock_search = AsyncMock(side_effect=[limited, {"result": []}])
    opener = Mock()
    monkeypatch.setattr(search, "search_by_type", mock_search)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    ctx = _ctx(song_request_backend=mode, song_request_cooldown_seconds=0)
    module = _module(ctx)
    now = 100.0
    module._clock = lambda: now

    async def request():
        if mode == "playlist":
            head = module.playlist_state(ctx)["queue"][0]
            return (await module.advance(ctx, head["id"]))["status"]
        return (await module.handle(ctx, _event(), "冷太阳")).status

    if mode == "playlist":
        assert (await module.handle(ctx, _event(), "冷太阳")).status == "queued"
    assert await request() == "search_limited"
    assert module.recent_requests()[0]["status"] == "search_limited"
    now += 59
    assert await request() == "cooldown"
    assert mock_search.await_count == 1
    now += 1
    assert await request() == "video_not_found"
    assert mock_search.await_count == 2
    opener.assert_not_called()


async def test_builtin_video_without_playlist_and_repeat(monkeypatch):
    ctx = _ctx(song_request_backend="bilibili_video", dry_run=False)
    module = _module(ctx)
    video = ("https://www.bilibili.com/video/BV1xt421K7F7", "晴天")
    search = AsyncMock(return_value=video)
    opener = Mock(return_value=True)
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", search)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    module._clock = lambda: 100
    assert (await module.handle(ctx, _event(), "晴天")).status == "opened"
    module._clock = lambda: 150
    assert (await module.handle(ctx, _event(uid="2002"), "晴天")).status == "cooldown"
    opener.assert_called_once_with(video[0])
    assert all(not row["can_jump"] for row in module.recent_requests())


@pytest.mark.parametrize(("mode", "expected"), [
    ("dry", "dry_run"), ("guard", "denied"), ("empty", "video_not_found"),
    ("error", "error"), ("browser_failure", "error"),
])
async def test_video_outcomes(monkeypatch, mode, expected):
    ctx = _ctx(song_request_backend="bilibili_video", dry_run=mode == "dry",
               song_request_permission="guard" if mode == "guard" else "anyone")
    search = AsyncMock(return_value=None if mode == "empty" else ("https://www.bilibili.com/video/BV1xt421K7F7", "A"))
    if mode == "error":
        search.side_effect = TimeoutError()
    opener = Mock(return_value=False)
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", search)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    assert (await _module(ctx).handle(ctx, _event(), "A")).status == expected
    assert search.await_count == int(mode not in {"dry", "guard"})
    assert opener.call_count == int(mode == "browser_failure")


async def test_inflight_video_request_loses_session(monkeypatch):
    ctx = _ctx(song_request_backend="bilibili_video", dry_run=False)
    ctx._live_session_generation = 1
    ctx._accepting_live_events = True
    module = _module(ctx)
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(_query):
        started.set()
        await release.wait()
        return ("https://www.bilibili.com/video/BV1xt421K7F7", "A")

    opener = Mock()
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", lookup)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    pending = asyncio.create_task(module.handle(ctx, _event(_live_session_generation=1), "A"))
    await started.wait()
    assert (await module.handle(ctx, _event(uid="2002"), "B")).status == "cooldown"
    ctx._live_session_generation = 2
    assert module.recent_requests() == []
    release.set()
    assert (await pending).status == "cooldown"
    opener.assert_not_called()
    assert module.recent_requests() == []


async def test_video_handoff_rechecks_safety_after_search(monkeypatch):
    ctx = _ctx(song_request_backend="bilibili_video", dry_run=False)
    ctx.safety_guard = SimpleNamespace(before_output=Mock(side_effect=[SafetyDecision(True), SafetyDecision(False)]))
    lookup = AsyncMock(return_value=("https://www.bilibili.com/video/BV1xt421K7F7", "冷太阳"))
    opener = Mock()
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", lookup)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    assert (await _module(ctx).handle(ctx, _event(), "冷太阳")).status == "cooldown"
    lookup.assert_awaited_once_with("冷太阳")
    opener.assert_not_called()


async def test_queue_song_success_records_jumpable_row():
    ctx = _ctx()
    module = _module(ctx)
    outcome = await module.handle(ctx, _event(), "晴天")
    assert outcome.status == "queued"
    assert (outcome.title, outcome.artist, outcome.playlist_total) == ("晴天", "", 1)
    [row] = module.recent_requests()
    assert row["request_id"] == outcome.request_id
    assert row["can_jump"] is True
    assert set(row) >= {"nickname", "query", "title", "artist", "status", "created_at", "jumped"}


async def test_empty_query_does_not_queue():
    ctx = _ctx()
    outcome = await _module(ctx).handle(ctx, _event(), "")
    assert outcome.status == "empty_query"
    assert not outcome.request_id


async def test_cooldown_per_viewer():
    ctx = _ctx()
    module = _module(ctx)
    now = [100.0]
    module._clock = lambda: now[0]
    assert (await module.handle(ctx, _event(), "晴天")).status == "queued"
    second = await module.handle(ctx, _event(), "晴天")
    assert second.status == "cooldown"
    assert second.cooldown_remaining == 30
    assert (await module.handle(ctx, _event(uid="2002"), "晴天")).status == "queued"
    now[0] += 30
    assert (await module.handle(ctx, _event(), "晴天")).status == "queued"
    assert len(module.recent_requests()) == 3  # cooldown hits are not recorded


@pytest.mark.parametrize(
    ("permission", "raw", "allowed"),
    [
        ("fans", {}, False),
        ("fans", {"medal_level": 3}, True),
        ("fans", {"guard_level": 3}, True),
        ("guard", {"medal_level": 20}, False),
        ("guard", {"guard_level": 1}, True),
        ("guard", {"guard_level": True}, False),
    ],
)
async def test_permission(permission, raw, allowed):
    ctx = _ctx(song_request_permission=permission)
    outcome = await _module(ctx).handle(ctx, _event(**raw), "晴天")
    assert outcome.status == ("queued" if allowed else "denied")


@pytest.mark.parametrize("permission, guard, medal, allowed", [
    ("anyone", 0, 0, True),
    ("fans", 0, 10, True),
    ("guard", 3, 0, True),
    ("guard", 0, 10, False),
    ("fans", 0, 0, False),
])
async def test_song_permission_survives_real_event_bus_selection(permission, guard, medal, allowed):
    from plugin.plugins.neko_live.modules.bili_live_ingest import BiliLiveIngestModule
    from plugin.plugins.neko_live.modules.bili_live_ingest.livedanmaku import LiveDanmaku
    from plugin.plugins.neko_live.tests.test_live_events import _drain, _FakeCtx, _make_hub

    ctx = _FakeCtx(rate_limit=0)
    ctx.config.song_request_enabled = True
    ctx.config.song_request_permission = permission
    ctx.song_request = _module(ctx)
    hub = await _make_hub(ctx)
    ingest = BiliLiveIngestModule()
    raw = LiveDanmaku(uid=42, nickname="viewer", text="点歌 晴天", room_id=1,
                      guard_level=guard, fans_medal_level=medal)
    try:
        ctx.event_bus.publish("danmaku", ingest._to_live_event("DANMU_MSG", raw))
        await _drain(hub)
        [payload] = ctx.payloads
        event = ingest.normalize(payload)
        outcome = await ctx.song_request.handle(ctx, event, "晴天")
        assert outcome.status == ("queued" if allowed else "denied")
        assert len(ctx.song_request.queue.items) == int(allowed)
    finally:
        await hub.teardown()


async def test_restricted_permission_denied_off_bilibili():
    ctx = _ctx(song_request_permission="fans", live_platform="twitch")
    assert (await _module(ctx).handle(ctx, _event(medal_level=5), "晴天")).status == "denied"


async def test_jump_and_open_next_without_any_music_plugin(monkeypatch):
    ctx = _ctx(song_request_cooldown_seconds=0)
    module = _module(ctx)
    a, b, c = [await module.handle(ctx, _event(), name) for name in ("A", "B", "C")]
    assert (await module.jump(ctx, c.request_id, session_generation=91))["ok"] is False
    assert (await module.jump(ctx, c.request_id, session_generation=0))["ok"]
    assert (await module.advance(ctx, a.request_id))["status"] == "skipped"
    url = "https://www.bilibili.com/video/BV1xt421K7F7"
    lookup = AsyncMock(return_value=(url, "C · Official"))
    opener = Mock(return_value=True)
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", lookup)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    assert (await module.advance(ctx, c.request_id)) == {"ok": True, "status": "opened"}
    lookup.assert_awaited_once_with("C")
    opener.assert_called_once_with(url)
    opened = next(row for row in module.recent_requests() if row["request_id"] == c.request_id)
    assert (opened["status"], opened["title"], opened["can_jump"]) == ("opened", "C · Official", False)
    assert module.playlist_state(ctx)["current"]["song"] == "C"
    assert [row["id"] for row in module.playlist_state(ctx)["queue"]] == [a.request_id, b.request_id]
    assert not (await module.advance(ctx, c.request_id))["ok"]
    assert not (await module.jump(ctx, c.request_id))["ok"]
    assert (await module.advance(ctx, a.request_id, skip=True))["ok"]
    assert len(module.playlist_state(ctx)["queue"]) == 1
    skipped = next(row for row in module.recent_requests() if row["request_id"] == a.request_id)
    assert (skipped["status"], skipped["can_jump"]) == ("skipped", False)


async def test_bounds_duplicates_and_dry_run():
    ctx = _ctx(dry_run=True, song_request_cooldown_seconds=0)
    module = _module(ctx)
    assert (await module.handle(ctx, _event(), "A")).status == "dry_run"
    assert not module.playlist_state(ctx)["queue"]
    ctx.config.dry_run = False
    for _ in range(module.queue.LIMIT):
        assert (await module.handle(ctx, _event(), "A")).status == "queued"
    assert (await module.handle(ctx, _event(), "B")).status == "queue_full"
    assert len({row["id"] for row in module.queue.items}) == module.queue.LIMIT
    ctx._live_session_generation = 1
    assert module.playlist_state(ctx) == {"queue": [], "current": None}


@pytest.mark.parametrize("mode", ["not_found", "browser_failed", "offline", "disabled", "dry_run", "new_session"])
async def test_play_next_rechecks_and_preserves_retryable_head(monkeypatch, mode):
    ctx = _ctx(song_request_cooldown_seconds=0)
    module = _module(ctx)
    item = await module.handle(ctx, _event(), "冷太阳")
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(query):
        started.set()
        await release.wait()
        if mode == "offline":
            raise TimeoutError()
        return None if mode == "not_found" else ("https://www.bilibili.com/video/BV1xt421K7F7", query)

    opener = Mock(return_value=False)
    monkeypatch.setattr("plugin.plugins.neko_live.modules.song_request.search_video", lookup)
    monkeypatch.setattr("webbrowser.open_new_tab", opener)
    task = asyncio.create_task(module.advance(ctx, item.request_id))
    await started.wait()
    assert not (await module.advance(ctx, item.request_id))["ok"]
    assert not (await module.jump(ctx, item.request_id))["ok"]
    if mode == "disabled":
        ctx.config.song_request_enabled = False
    if mode == "dry_run":
        ctx.config.dry_run = True
    if mode == "new_session":
        ctx._live_session_generation = 7
    release.set()
    assert not (await task)["ok"]
    assert opener.call_count == int(mode == "browser_failed")
    assert bool(module.playlist_state(ctx)["queue"]) == (mode != "new_session")
    if mode in {"not_found", "browser_failed", "offline"}:
        [row] = module.recent_requests()
        assert row["status"] == ("video_not_found" if mode == "not_found" else "error")
        assert row["can_jump"]
