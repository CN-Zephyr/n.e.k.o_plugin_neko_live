from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_repeat_bili_connect_reuses_verified_listening_session(runtime, monkeypatch):
    runtime.config.live_room_id = 123
    runtime.bili_credential = object()
    runtime.bili_login_status = AsyncMock(return_value={"logged_in": True})
    initial = await runtime.connect_live_room(123)
    assert initial["listening"]
    monkeypatch.setattr(runtime.bili_live_ingest, "listener_state", lambda: {
        "state": "connected", "requested_room_id": 123, "room_id": 987654,
    })
    generation = runtime._live_session_generation
    runtime.bili_login_status = AsyncMock(return_value={"auth_state": "unverified"})

    current = await runtime.connect_live_room(123)

    runtime.bili_login_status.assert_not_awaited()
    assert current == initial
    assert runtime._live_session_generation == generation
    assert runtime.bili_live_ingest.started == [123]
    assert runtime.bili_live_ingest.stopped == 0


@pytest.mark.asyncio
async def test_bili_connect_uses_listener_target_while_config_is_changing(runtime):
    runtime.config.live_room_id = 123
    runtime.bili_credential = object()
    runtime.bili_login_status = AsyncMock(return_value={"logged_in": True})
    await runtime.connect_live_room(123)
    runtime.config.live_room_id = 456
    runtime.config.live_room_ref = "456"

    await runtime.connect_live_room(456)

    assert runtime.bili_login_status.await_count == 2
    assert runtime.bili_live_ingest.room_id == 456
    assert runtime.bili_live_ingest.started == [123, 456]


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnecting", [False, True])
async def test_unverified_bili_switch_preserves_active_room(runtime, monkeypatch, reconnecting):
    runtime.config.live_room_id = 123
    runtime.bili_credential = object()
    runtime.bili_login_status = AsyncMock(return_value={"logged_in": True})
    await runtime.connect_live_room(123)
    runtime.bili_login_status = AsyncMock(return_value={"logged_in": False, "auth_state": "unverified"})
    if reconnecting:
        monkeypatch.setattr(runtime.bili_live_ingest, "is_listening", lambda: False)
        monkeypatch.setattr(runtime.bili_live_ingest, "listener_state", lambda: {"state": "reconnecting"})

    with pytest.raises(ValueError, match="please retry"):
        await runtime.connect_live_room(456)

    assert runtime.live_connection_snapshot()["state"] == ("reconnecting" if reconnecting else "connected")
    assert runtime.config.live_enabled
    assert runtime.live_connection_auth_mode == "authenticated"
    assert runtime.bili_live_ingest.room_id == 123
    assert runtime.bili_live_ingest.started == [123]
    assert runtime.bili_live_ingest.stopped == 0


@pytest.mark.asyncio
async def test_config_reconnect_records_transient_bili_verification_failure(runtime):
    runtime.config.live_room_id = 123
    runtime.config.live_enabled = True
    await runtime.bili_live_ingest.start_listening(123)
    runtime.bili_login_status = AsyncMock(return_value={"logged_in": False, "auth_state": "unverified"})

    await runtime.update_config({"live_room_id": 456})

    assert runtime.bili_live_ingest.started == [123]
    assert runtime.bili_live_ingest.stopped == 1
    assert runtime.live_connection_snapshot()["state"] == "disconnected"
    assert any(entry["op"] == "live_reconnect_auth_unverified" for entry in runtime.audit.recent())
