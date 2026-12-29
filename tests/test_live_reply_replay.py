"""Deterministic synthetic broadcasts, from intake through SDK handoff."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from plugin.plugins.neko_live.core.contracts import ViewerIdentity
from plugin.plugins.neko_live.core.runtime_developer_tools import handle_manual_event
from plugin.plugins.neko_live.core.runtime_live_input import handle_live_payload
from plugin.plugins.neko_live.modules.bili_live_ingest import BiliLiveIngestModule
from plugin.plugins.neko_live.modules.song_request import SongRequestModule
from plugin.plugins.neko_live.tests.test_live_events import _danmaku, _drain
from plugin.plugins.neko_live.tests.test_runtime_active_engagement_controls import _record_result_at
from plugin.plugins.neko_live.tests.test_viewer_continuation import _prepare_runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["scheduled", "direct", "manual"])
async def test_warmup_waits_for_first_viewer_and_recovers_after_cancellation(runtime, monkeypatch, route):
    runtime.config.live_room_id = 123
    runtime.config.live_enabled = True
    runtime.config.dry_run = True
    runtime.config.live_mode = "solo_stream"
    runtime.config.developer_tools_enabled = True
    await runtime.bili_live_ingest.start_listening(123)
    runtime.safety_guard.set_connected(True)
    hub = runtime.live_events
    hub.ctx = runtime
    ingest = BiliLiveIngestModule()
    ingest.ctx = runtime
    runtime.bili_live_ingest.normalize = ingest.normalize
    started = asyncio.Event()
    original = runtime.pipeline.handle_event

    async def delayed(event):
        if event.uid == "42":
            started.set()
            await asyncio.Event().wait()
        return await original(event)

    monkeypatch.setattr(runtime.pipeline, "handle_event", delayed)
    data = {"uid": "42", "nickname": "V", "danmaku_text": "What are we playing today?"}
    task = None
    if route == "scheduled":
        hub.submit(_danmaku("42", text=data["danmaku_text"], room_id=123))
    elif route == "direct":
        task = asyncio.create_task(handle_live_payload(runtime, {**data, "event_type": "danmaku"}))
    else:
        task = asyncio.create_task(handle_manual_event(runtime, **data))
    try:
        if route == "scheduled":
            assert await runtime.maybe_trigger_warmup_hosting() is None
        await asyncio.wait_for(started.wait(), timeout=2)
        assert await runtime.maybe_trigger_warmup_hosting() is None
        assert runtime._live_events_danmaku_pending()
    finally:
        pending = [task] if task else list(hub._tasks)
        for worker in pending:
            worker.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    assert not runtime._live_events_danmaku_pending()


@pytest.mark.asyncio
async def test_room_switch_during_selection_does_not_record_old_skip(runtime):
    runtime.config.live_room_id = 123
    runtime.config.live_enabled = True
    runtime.config.live_mode = "solo_stream"
    runtime.config.activity_level = "active"
    await runtime.bili_live_ingest.start_listening(123)
    runtime.safety_guard.set_connected(True)
    _record_result_at(runtime, age_seconds=70)

    async def fetch(limit=6):
        runtime._live_session_generation += 1
        runtime.recent_results.clear()
        return {"videos": []}

    runtime._active_engagement_topic_fetcher = fetch
    result = await runtime.maybe_trigger_active_engagement()
    assert result and result.reason == "active_engagement.not_candidate"
    assert not runtime.recent_results


@pytest.mark.asyncio
@pytest.mark.parametrize("noise", [False, True], ids=["before-worker", "noise-during-fetch"])
async def test_cached_hosting_yields_to_real_replies_only(runtime, noise):
    runtime.config.live_room_id = 123
    runtime.config.live_enabled = True
    runtime.config.dry_run = False
    runtime.config.live_mode = "solo_stream"
    runtime.config.activity_level = "active"
    runtime.config.avatar_roast_enabled = False
    runtime.live_room_context = {"platform": "bilibili", "room_ref": "123", "live_status": "live"}
    await runtime.bili_live_ingest.start_listening(123)
    runtime.safety_guard.set_connected(True)
    _record_result_at(runtime, age_seconds=70)
    hub = runtime.live_events
    hub.ctx = runtime
    ingest = BiliLiveIngestModule()
    ingest.ctx = runtime
    runtime.bili_live_ingest.normalize = ingest.normalize
    runtime.bili_identity.resolve = AsyncMock(return_value=ViewerIdentity(uid="45", nickname="V"))
    question = "为什么有些机械键盘打字这么响？"

    async def fetch(limit=6):
        if noise:
            hub.submit(_danmaku("45", text="666", room_id=123))
        return {"videos": []}

    runtime._active_engagement_topic_fetcher = fetch
    if not noise:
        runtime._active_engagement_topic_cache_at = time.monotonic()
        hub.submit(_danmaku("45", text=question, room_id=123))
    result = await runtime.maybe_trigger_active_engagement()
    await _drain(hub)
    replies = [m["parts"][0]["text"] for m in runtime.plugin.pushed_messages if m["ai_behavior"] == "respond"]
    assert len(replies) == 1
    if noise:
        assert result and result.status == "pushed"
        assert "666" not in replies[0]
    else:
        assert result is None
        assert question in replies[0]
        assert runtime.recent_results[-1]["event"]["source"] == "live_danmaku"
    assert not runtime._live_events_danmaku_pending()


@pytest.mark.asyncio
@pytest.mark.parametrize("song", [False, True])
async def test_split_question_survives_synchronous_burst_but_song_does_not_claim_it(runtime, monkeypatch, song):
    _prepare_runtime(runtime, monkeypatch)
    runtime.safety_guard.set_connected(True)
    hub = runtime.live_events
    runtime.config.song_request_enabled = True
    runtime.song_request = SongRequestModule()
    first = "我家的猫叫奶茶"
    hub.observe_danmaku(_danmaku("42", text=first))
    hub.submit(_danmaku("42", text="点歌 晴天" if song else "你觉得它的名字好听吗？"))
    if not song:
        for uid in range(100, 115):
            hub.observe_danmaku(_danmaku(str(uid), text="路过看一眼"))
    await _drain(hub)
    event = runtime.pipeline.handle_event.call_args.args[0]
    assert event.prior_danmaku == (() if song else (first,))
    if song:
        assert [row["text"] for row in hub.ambient_chat_snapshot()] == [first]
