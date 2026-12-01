from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from bilibili_api.login_v2 import QrCodeLoginEvents
from plugin.plugins.neko_live.adapters.bili_auth_service import BiliAuthService


def qr_session():
    return SimpleNamespace(
        generate_qrcode=AsyncMock(),
        check_state=AsyncMock(return_value=QrCodeLoginEvents.SCAN),
        get_qrcode_picture=Mock(return_value=SimpleNamespace(content=b"synthetic png")),
        get_qrcode_terminal=Mock(return_value="synthetic QR"),
    )


def auth_service(*sessions):
    service = BiliAuthService(
        credential_provider=AsyncMock(return_value=None),
        credential_saver=AsyncMock(return_value=True),
        credential_reloader=AsyncMock(),
    )
    factory = Mock(side_effect=sessions)
    service._require_login_sdk = lambda: (factory, QrCodeLoginEvents)
    return service


@pytest.mark.asyncio
async def test_qr_progress_tracks_sdk_state():
    session = qr_session()
    session.check_state.side_effect = [
        QrCodeLoginEvents.SCAN,
        QrCodeLoginEvents.CONF,
        QrCodeLoginEvents.TIMEOUT,
    ]
    service = auth_service(session)
    assert (await service.login())["status"] == "qrcode_ready"

    waiting = await service.login_check()
    assert waiting["status"] == "waiting"
    assert "等待扫码" in waiting["message"]
    scanned = await service.login_check()
    assert scanned["status"] == "scanning"
    assert "等待用户在手机上确认" in scanned["message"]
    assert (await service.login_check())["status"] == "timeout"
    assert (await service.login_check())["status"] == "no_session"
    service._credential_saver.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_step", ["generate_qrcode", "get_qrcode_picture", "get_qrcode_terminal"])
async def test_qr_generation_failure_has_no_pollable_session_and_allows_retry(failed_step):
    failed, retry = qr_session(), qr_session()
    getattr(failed, failed_step).side_effect = OSError("synthetic failure")
    service = auth_service(failed, retry)

    with pytest.raises(OSError, match="synthetic failure"):
        await service.login()
    assert (await service.login_check())["status"] == "no_session"
    failed.check_state.assert_not_awaited()
    assert (await service.login())["status"] == "qrcode_ready"
    assert (await service.login_check())["status"] == "waiting"
    retry.check_state.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("late_failure", [False, True])
async def test_overlapping_generation_only_publishes_latest_rendered_qr(late_failure):
    first, second = qr_session(), qr_session()
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_generation():
        entered.set()
        await release.wait()
        if late_failure:
            raise OSError("late first failure")

    first.generate_qrcode.side_effect = delayed_generation
    service = auth_service(first, second)
    older = asyncio.create_task(service.login())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert (await service.login_check())["status"] == "no_session"
        assert (await service.login())["status"] == "qrcode_ready"
    finally:
        release.set()
        stale_result = await older
    assert stale_result["status"] == "no_session"
    assert (await service.login_check())["status"] == "waiting"
    first.check_state.assert_not_awaited()
    second.check_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_logout_during_generation_does_not_publish_qr_after_logout():
    session = qr_session()
    entered, release = asyncio.Event(), asyncio.Event()

    async def generate():
        entered.set()
        await release.wait()

    session.generate_qrcode.side_effect = generate
    service = auth_service(session)
    pending = asyncio.create_task(service.login())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await service.delete_credential(AsyncMock(return_value=[]))
    finally:
        release.set()
        stale_result = await pending
    assert stale_result["status"] == "no_session"
    assert (await service.login_check())["status"] == "no_session"
    session.check_state.assert_not_awaited()
