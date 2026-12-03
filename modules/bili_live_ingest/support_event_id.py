"""Select Bilibili's public delivery identifier for a support event."""

from collections.abc import Callable

from ..live_events.provider_event import event_provider_event_id


def support_event_id(field: Callable[[str], object]) -> str:
    has_explicit_field = False
    for key in ("provider_event_id", "msg_id", "tid", "id"):
        value = field(key)
        if value is not None:
            has_explicit_field = True
            delivery_id = event_provider_event_id({"provider_event_id": value})
            if delivery_id:
                return delivery_id
    # Only legacy rnd-only events use rnd as a fallback. A V2 tid may be empty.
    if has_explicit_field:
        return ""
    return event_provider_event_id({"provider_event_id": field("rnd")})
