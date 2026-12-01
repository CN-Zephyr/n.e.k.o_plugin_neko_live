"""Control-panel and live-room actions for the runtime."""

from __future__ import annotations

import asyncio
from typing import Any

from .contracts import LiveConfig
from .runtime_live_listener import (
    begin_live_listener_operation,
    bili_listener_auth_state,
    is_current_live_listener_operation,
    refresh_live_room_context,
)
from .runtime_live_target import release_live_target_if_scene_restored

_CONNECT_ROOM_CONTEXT_TIMEOUT_SECONDS = 4.0
_DISCONNECT_MEMORY_FLUSH_TIMEOUT_SECONDS = 2.0


async def _flush_live_memory(runtime: Any) -> None:
    """Submit the last partial viewer-memory batch of a room session.

    Only runtime shutdown closes the bridge, so a room-only disconnect would
    otherwise leave fewer-than-a-batch lines pending until the next session.
    The wait is bounded so a slow memory server never blocks disconnect; the
    shielded submission keeps running in the background instead of being
    cancelled, and an unsaved batch is re-queued by the bridge itself.
    """
    flush = getattr(getattr(runtime, "live_memory", None), "flush", None)
    if not callable(flush):
        return
    try:
        await asyncio.wait_for(asyncio.shield(flush()), timeout=_DISCONNECT_MEMORY_FLUSH_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        runtime.audit.record("live_memory_flush_timeout", "viewer memory flush timed out on disconnect", level="warning")
    except Exception as exc:
        runtime.audit.record(
            "live_memory_flush_failed",
            "viewer memory flush failed on disconnect",
            level="warning",
            detail={"error": type(exc).__name__},
        )


def _flush_runtime_log(runtime: Any, reason: str) -> None:
    """Emit one session-boundary summary. Never let diagnostics break connect
    or disconnect — a missing log line is recoverable, a failed disconnect is
    not."""
    runtime_log = getattr(runtime, "runtime_log", None)
    if runtime_log is None:
        return
    try:
        runtime_log.flush(runtime, reason)
    except Exception:
        pass


def _reset_runtime_log(runtime: Any) -> None:
    runtime_log = getattr(runtime, "runtime_log", None)
    if runtime_log is None:
        return
    try:
        runtime_log.reset()
    except Exception:
        pass


def pause(runtime: Any) -> None:
    runtime.safety_guard.pause("manual pause from control panel")


def resume(runtime: Any) -> None:
    _clear_pending(runtime)
    runtime.safety_guard.resume()
    if not bool(getattr(runtime.config, "live_enabled", False)):
        return
    if not bool(getattr(runtime, "_accepting_live_events", False)):
        return
    schedule_refresh = getattr(
        getattr(runtime, "live_events", None),
        "schedule_session_context_refresh",
        None,
    )
    if callable(schedule_refresh):
        # Reuse the existing one-second debounce and stable read coalesce key.
        # An unchanged snapshot is suppressed by LiveEventsModule itself.
        schedule_refresh()


def clear_queue(runtime: Any) -> None:
    _clear_pending(runtime)
    runtime.safety_guard.clear_queue()
    runtime.audit.record("queue_clear", "queue cleared")


def _clear_pending(runtime: Any) -> None:
    for name in ("live_events", "live_support_events", "live_presence"):
        clear_pending = getattr(getattr(runtime, name, None), "clear_pending", None)
        if callable(clear_pending):
            clear_pending()


async def clear_viewer_profiles(runtime: Any) -> dict[str, Any]:
    result = await runtime.viewer_store.clear_profiles()
    if not result.get("applied"):
        runtime.audit.record(
            "viewer_profiles_clear_failed",
            "viewer profiles could not be cleared",
            level="warning",
            detail=result,
        )
        raise OSError("viewer profile store could not be cleared")
    bridge = getattr(runtime, "live_memory", None)
    if bridge is not None:
        bridge.discard()
    runtime.pipeline.clear_dry_run_session_state()
    runtime.audit.record("viewer_profiles_clear", "viewer profiles cleared", detail=result)
    return result


async def search_viewer_profiles(runtime: Any, query: str) -> list[dict[str, Any]]:
    return await runtime.viewer_store.search_profiles(query)


async def delete_viewer_profile(runtime: Any, uid: str) -> dict[str, Any]:
    result = await runtime.viewer_store.delete_profile(uid)
    if not result.get("applied"):
        raise OSError("viewer profile store could not be updated")
    if not result.get("deleted"):
        raise ValueError("viewer profile was not found")
    clear_uid = getattr(getattr(runtime.pipeline, "session", None), "clear_uid", None)
    if callable(clear_uid):
        clear_uid(str(result.get("uid") or ""))
    bridge = getattr(runtime, "live_memory", None)
    if bridge is not None:
        bridge.discard(str(result.get("uid") or ""))
    runtime.audit.record("viewer_profile_delete", "viewer profile deleted", detail=result)
    return result


async def forget_viewer_memory(runtime: Any, uid: str, platform: str, target: str) -> dict[str, Any]:
    from ..adapters.live_memory_bridge import LiveMemoryBridge
    from ..adapters.live_memory_forget import forget_viewer

    bridge = getattr(runtime, "live_memory", None)
    if bridge is None:
        bridge = runtime.live_memory = LiveMemoryBridge(runtime)
    return await forget_viewer(bridge, uid=uid, platform=platform, target=target)


async def reset_viewer_impression(runtime: Any, uid: str) -> dict[str, Any]:
    result = await runtime.viewer_store.reset_profile_impression(uid)
    if not result.get("found"):
        raise ValueError("viewer profile was not found")
    if not result.get("applied"):
        raise OSError("viewer profile store could not be updated")
    bridge = getattr(runtime, "live_memory", None)
    if bridge is not None:
        bridge.discard(str(uid).strip())
    runtime.audit.record("viewer_profile_impression_reset", "viewer profile impression reset", detail=result)
    return result


def live_connection_snapshot(runtime: Any) -> dict[str, Any]:
    platform = runtime.live_provider.platform
    room_ref = runtime.live_provider.configured_room_ref()
    room_id = runtime.live_provider.configured_room_id()
    listener_state = runtime.live_provider.listener_state()
    state = _public_listener_state(listener_state.get("state"), getattr(runtime, "live_connection_state", ""))
    viewer_count = _public_viewer_count(listener_state.get("viewer_count"))
    connected = state in ("receiving", "connected")
    snapshot = {
        "platform": platform,
        "room_ref": room_ref,
        "room_id": room_id,
        "state": state,
        "connected": connected,
        "listening": connected and runtime.config.live_enabled,
        "viewer_count": viewer_count,
        "auth_mode": _public_auth_mode(
            getattr(runtime, "live_connection_auth_mode", "unknown")
        ),
    }
    room_context = getattr(runtime, "live_room_context", {})
    if isinstance(room_context, dict):
        for key in ("title", "anchor_name", "live_status"):
            value = _public_optional_text(room_context.get(key))
            if value:
                snapshot[key] = value
    last_error = _public_optional_text(listener_state.get("last_error"))
    if last_error:
        snapshot["last_error"] = last_error
    for key in ("connection_plan", "reconnect"):
        value = listener_state.get(key)
        if isinstance(value, dict) and value:
            snapshot[key] = value
    return snapshot


def _public_listener_state(primary: Any, fallback: Any = "") -> str:
    allowed = {
        "disconnected",
        "connecting",
        "authenticating",
        "connected",
        "receiving",
        "reconnecting",
        "auth_required",
        "unsupported",
        "unknown",
    }
    fallback_text = fallback.strip().lower() if isinstance(fallback, str) else ""
    if fallback_text == "auth_required":
        return fallback_text
    for value in (primary, fallback):
        if isinstance(value, str):
            text = value.strip().lower()
            if text in allowed:
                return text
    return "disconnected"


def _public_viewer_count(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    if isinstance(value, str):
        text = value.strip()
        return int(text) if text.isdigit() else 0
    return 0


def _public_auth_mode(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"authenticated", "provider_managed"}:
            return text
    return "unknown"


def _public_optional_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()[:200]


async def set_live_room(runtime: Any, room_id: Any, *, operation_id: int | None = None) -> LiveConfig:
    normalized = runtime.live_provider.normalize_room_ref(room_id)
    if not normalized.get("ok"):
        raise ValueError(str(normalized.get("message") or "room_ref must be configured"))
    update = {"live_room_ref": str(normalized.get("room_ref") or "")}
    if normalized.get("platform") == "bilibili":
        update["live_room_id"] = int(normalized.get("room_id") or 0)
    old_room_ref = runtime.live_provider.configured_room_ref()
    config = await runtime.update_config(update, operation_id=operation_id)
    if old_room_ref != str(normalized.get("room_ref") or "") and not runtime.live_provider.is_listening():
        runtime.live_connection_state = "disconnected"
        runtime.live_connection_auth_mode = "unknown"
        runtime.safety_guard.set_connected(False)
    runtime.audit.record(
        "live_room_set",
        "live room updated",
        detail={
            "platform": normalized.get("platform"),
            "room_ref": normalized.get("room_ref"),
            "room_id": normalized.get("room_id"),
        },
    )
    return config


def _is_listening_to_room(runtime: Any, platform: str, room_ref: str) -> bool:
    provider = runtime.live_provider
    if provider.configured_room_ref() != room_ref or not provider.is_listening():
        return False
    if platform == "bilibili":
        # Config can already reference a new room while its old listener is retiring.
        # The requested ID also works for short room numbers resolved by Bilibili.
        state = provider.listener_state()
        return str(state.get("requested_room_id") or state.get("room_id") or "") == room_ref
    return True


async def connect_live_room(
    runtime: Any,
    room_id: Any = 0,
    *,
    target_lanlan: str = "",
) -> dict[str, Any]:
    normalized = runtime.live_provider.normalize_room_ref(room_id)
    if not normalized.get("ok"):
        configured = runtime.live_provider.configured_room_ref()
        if configured:
            normalized = runtime.live_provider.normalize_room_ref(configured)
    if not normalized.get("ok"):
        raise ValueError(str(normalized.get("message") or "room_ref must be configured before connecting"))
    target_room_ref = str(normalized.get("room_ref") or "")
    platform = str(normalized.get("platform") or runtime.live_provider.platform)
    if (
        platform == "bilibili"
        and runtime.config.live_enabled
        and runtime._accepting_live_events
        and runtime.live_connection_auth_mode == "authenticated"
        and runtime.bili_credential is not None
        and _is_listening_to_room(runtime, platform, target_room_ref)
    ):
        return runtime.live_connection_snapshot()
    operation_id = begin_live_listener_operation(runtime)
    auth_mode = await _resolve_connection_auth_mode(
        runtime,
        platform=platform,
        operation_id=operation_id,
    )
    previous_auth_mode = getattr(runtime, "live_connection_auth_mode", "unknown")
    if not is_current_live_listener_operation(runtime, operation_id) or getattr(runtime, "_stopping", False):
        return runtime.live_connection_snapshot()
    runtime.live_connection_auth_mode = auth_mode
    if target_room_ref != runtime.live_provider.configured_room_ref():
        try:
            await runtime.set_live_room(target_room_ref, operation_id=operation_id)
        except Exception:
            if is_current_live_listener_operation(runtime, operation_id):
                runtime.live_connection_auth_mode = previous_auth_mode
            raise
        if not is_current_live_listener_operation(runtime, operation_id):
            return runtime.live_connection_snapshot()
        runtime.live_connection_auth_mode = auth_mode
    if _is_listening_to_room(runtime, platform, target_room_ref):
        return runtime.live_connection_snapshot()
    await _refresh_connect_room_context(runtime, target_room_ref)
    if not is_current_live_listener_operation(runtime, operation_id) or getattr(runtime, "_stopping", False):
        return runtime.live_connection_snapshot()
    runtime.config.live_enabled = True
    started = await runtime._start_live_listener(
        target_room_ref, operation_id=operation_id, target_lanlan=target_lanlan,
    )
    if not is_current_live_listener_operation(runtime, operation_id):
        return runtime.live_connection_snapshot()
    if not started:
        runtime.live_connection_auth_mode = "unknown"
    # Preserve the preceding window in the boundary summary, then start a fresh
    # counter window for the newly connected listener.
    _flush_runtime_log(runtime, "connect" if started else "connect_failed")
    _reset_runtime_log(runtime)
    await runtime.sync_live_instructions()
    if not started:
        release_live_target_if_scene_restored(runtime)
    runtime.audit.record(
        "live_connected" if started else "live_connect_failed",
        "danmaku listener started" if started else "failed to start danmaku listener",
        level="info" if started else "warning",
        detail={
            "platform": normalized.get("platform"),
            "room_ref": target_room_ref,
            "room_id": normalized.get("room_id"),
            "auth_mode": auth_mode,
        },
    )
    return runtime.live_connection_snapshot()


async def _refresh_connect_room_context(runtime: Any, room_ref: str) -> None:
    # A configured room can start broadcasting between setup and listener startup.
    # Let the provider apply its freshness policy to every new session.
    try:
        await asyncio.wait_for(
            refresh_live_room_context(runtime, room_ref),
            timeout=_CONNECT_ROOM_CONTEXT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        runtime.audit.record(
            "live_room_context_lookup_timeout",
            "room context lookup exceeded connect budget; starting listener anyway",
            level="warning",
            detail={"room_ref": str(room_ref or "")[:120]},
        )


async def _resolve_connection_auth_mode(
    runtime: Any,
    *,
    platform: str,
    operation_id: int | None = None,
) -> str:
    if platform == "twitch":
        try:
            candidate = await runtime.twitch_credential_validate()
            status = candidate if isinstance(candidate, dict) else {}
        except Exception as exc:
            status = {
                "logged_in": False,
                "message": f"twitch account status could not be verified: {type(exc).__name__}",
            }
        if operation_id is not None and not is_current_live_listener_operation(runtime, operation_id):
            return "unknown"
        if status.get("logged_in") is True:
            return "authenticated"
        owns_state, stop_error = await _stop_listener_for_auth_failure(runtime, operation_id)
        if not owns_state:
            return "unknown"
        runtime.config.live_enabled = False
        runtime.live_connection_state = "auth_required"
        runtime.live_connection_auth_mode = "unknown"
        runtime.safety_guard.set_connected(False)
        runtime.audit.record(
            "live_connection_auth_required",
            "Twitch authorization required before connecting",
            level="warning",
            detail={"platform": "twitch", "listener_stop_error": stop_error},
        )
        raise ValueError("Twitch authorization is required; authorize the account and try again")
    if platform != "bilibili":
        return "provider_managed"

    auth_state = await bili_listener_auth_state(runtime)
    if operation_id is not None and not is_current_live_listener_operation(runtime, operation_id):
        return "unknown"
    if auth_state == "authenticated":
        return "authenticated"
    if auth_state == "unverified":
        if not runtime._accepting_live_events and not runtime.live_provider.is_listening():
            runtime.live_connection_state = "disconnected"
            runtime.live_connection_auth_mode = "unknown"
            runtime.config.live_enabled = False
            runtime.safety_guard.set_connected(False)
        runtime.audit.record(
            "live_connection_auth_unverified",
            "Bilibili account verification temporarily unavailable; retry connection",
            level="warning",
            detail={"platform": "bilibili"},
        )
        raise ValueError("Bilibili account verification temporarily unavailable; please retry")

    owns_state, stop_error = await _stop_listener_for_auth_failure(runtime, operation_id)
    if not owns_state:
        return "unknown"
    runtime.config.live_enabled = False
    runtime.live_connection_state = "auth_required"
    runtime.live_connection_auth_mode = "unknown"
    runtime.safety_guard.set_connected(False)
    runtime.audit.record(
        "live_connection_auth_required",
        "Bilibili login required before connecting",
        level="warning",
        detail={
            "platform": "bilibili",
            "listener_stop_error": stop_error,
        },
    )
    raise ValueError("Bilibili login is required; sign in and try again")


async def _stop_listener_for_auth_failure(runtime: Any, operation_id: int | None) -> tuple[bool, str]:
    if not runtime.live_provider.is_listening():
        return True, ""
    expected_stop_operation = operation_id + 1 if operation_id is not None else None
    error = ""
    try:
        await runtime._stop_live_listener(mark_disabled=True)
    except Exception as exc:
        error = type(exc).__name__
    owns_state = expected_stop_operation is None or is_current_live_listener_operation(runtime, expected_stop_operation)
    if owns_state and error:
        runtime._accepting_live_events = False
    return owns_state, error


async def disconnect_live_room(runtime: Any) -> dict[str, Any]:
    try:
        await runtime._stop_live_listener(mark_disabled=True)
    finally:
        runtime.live_connection_auth_mode = "unknown"
    # Session-boundary summary. A disconnect line reporting zero records is
    # itself the diagnosis: it separates "the room was quiet" from "events
    # arrived but were silently dropped", which a log bundle could not
    # distinguish before.
    _flush_runtime_log(runtime, "disconnect")
    await _flush_live_memory(runtime)
    runtime.audit.record(
        "live_disconnected",
        "live ingest marked disconnected",
        detail={
            "platform": runtime.live_provider.platform,
            "room_ref": runtime.live_provider.configured_room_ref(),
            "room_id": runtime.live_provider.configured_room_id(),
        },
    )
    return runtime.live_connection_snapshot()
