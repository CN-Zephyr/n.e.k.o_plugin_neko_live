"""Output cooldown helpers for the live safety guard."""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any

from .contracts import SafetyDecision, ViewerEvent

THROTTLED_SUPPORT_EVENT_TYPES = {"gift"}
UNTHROTTLED_SUPPORT_EVENT_TYPES = {"super_chat", "guard"}
SUPPORT_EVENT_COOLDOWN_SECONDS = 1.5
GIFT_BURST_IDLE_SECONDS = 10.0
MAX_GIFT_SENDERS = 4096
GiftSenderKey = tuple[str, str, str, str]


class GiftThanksWindow:
    """Allow one acknowledgement per sender until their output attempts go quiet."""

    def __init__(self) -> None:
        self._recent: OrderedDict[GiftSenderKey, float] = OrderedDict()

    def clear(self) -> None:
        self._recent.clear()

    def allows(self, key: GiftSenderKey, now: float, *, room_ready: bool) -> bool:
        while self._recent and next(iter(self._recent.values())) <= now - GIFT_BURST_IDLE_SECONDS:
            self._recent.popitem(last=False)
        if key in self._recent:
            self._recent[key] = now
            self._recent.move_to_end(key)
            return False
        if not room_ready:
            return False
        self._recent[key] = now
        if len(self._recent) > MAX_GIFT_SENDERS:
            self._recent.popitem(last=False)
        return True


def _support_event_type(event: ViewerEvent | None) -> str:
    if event is None or not isinstance(event.raw, dict):
        return ""
    value = event.raw.get("event_type")
    if not isinstance(value, str):
        return ""
    normalized = value.strip().lower()
    return "super_chat" if normalized == "sc" else normalized


def before_output_cooldown(
    guard: Any, event: ViewerEvent | None = None
) -> SafetyDecision | None:
    if event is not None and event.source == "developer_sandbox":
        return None
    now = time.monotonic()
    support_type = _support_event_type(event)
    if support_type in THROTTLED_SUPPORT_EVENT_TYPES:
        last_support = float(getattr(guard, "_last_support_output_at", 0.0) or 0.0)
        room_ready = (
            guard.config.rate_limit_seconds <= 0
            or not last_support
            or now - last_support >= SUPPORT_EVENT_COOLDOWN_SECONDS
        )
        allowed = room_ready
        # The scheduler has already grouped independent gifts in this round.
        if event.uid and "gift_burst_items" not in event.raw:
            room = str(
                event.raw.get("room_ref") or event.raw.get("room_id")
                or guard.config.live_room_ref or guard.config.live_room_id
            )
            key = (guard.config.live_platform, room, str(event.raw.get("_live_session_generation") or 0), event.uid)
            allowed = guard._gift_thanks.allows(key, now, room_ready=room_ready)
        if not allowed:
            return SafetyDecision(False, guard.status(), "support event rate limited")
        guard._last_support_output_at = now
        return None
    if guard.config.rate_limit_seconds <= 0 or support_type in UNTHROTTLED_SUPPORT_EVENT_TYPES:
        return None
    if (now - guard._last_output_at) < guard.config.rate_limit_seconds:
        return SafetyDecision(False, guard.status(), "rate limited")
    guard._last_output_at = now
    return None


def output_cooldown_remaining(guard: Any, now: float | None = None) -> float:
    if guard.config.rate_limit_seconds <= 0:
        return 0.0
    current = time.monotonic() if now is None else now
    remaining = guard.config.rate_limit_seconds - (current - guard._last_output_at)
    return remaining if remaining > 0 else 0.0
