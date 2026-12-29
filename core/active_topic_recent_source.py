"""Recent danmaku source for active engagement topics."""

from __future__ import annotations

from typing import Any

from .live_text_guards import looks_like_support_claim_text


def _filter_reason(selector: Any, text: str) -> str:
    if selector.is_viewer_to_viewer_mention_text(text):
        return "viewer_to_viewer_mention"
    if looks_like_support_claim_text(text) or not selector.is_meaningful_topic_text(text):
        return selector.topic_filter_reason(text) or "filtered_recent_danmaku"
    return ""


def _previous_skip_reason(selector: Any) -> str:
    """Keep historical diagnostics separate from the pool of eligible remarks."""
    for result in reversed(selector.recent_results):
        if not isinstance(result, dict):
            continue
        event = result.get("event")
        if not isinstance(event, dict) or event.get("source") != "live_danmaku":
            continue
        if str(result.get("status") or "") not in {"pushed", "dry_run"}:
            return "non_output_danmaku"
        if selector._runtime._route_from_result(result) == "avatar_roast":
            return "avatar_roast_context"
        age = selector._runtime._iso_age_sec(result.get("created_at"))
        if age is not None and age > selector._ACTIVE_ENGAGEMENT_RECENT_DANMAKU_TOPIC_MAX_AGE_SECONDS:
            return "stale_recent_danmaku"
        return _filter_reason(selector, str(event.get("danmaku_text") or "").strip())
    return ""


def ambient_topic_items(selector: Any) -> list[tuple[str, str, int]]:
    """Read the same unselected, unused snapshot for single and shared topics."""
    selector._active_engagement_recent_topic_skip_reason = ""
    if selector.has_streak(selector._active_engagement_recent_topic_sources, "recent_danmaku", 2):
        selector._active_engagement_recent_topic_skip_reason = "recent_danmaku_source_streak"
        return []
    live_events = getattr(selector._runtime, "live_events", None)
    snapshot = getattr(live_events, "ambient_chat_snapshot", None)
    try:
        rows = snapshot(limit=3) if callable(snapshot) else []
    except Exception:
        rows = []
    items: list[tuple[str, str, int]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("selected") or row.get("ambient_used"):
            continue
        seq = row.get("seq")
        if type(seq) is not int or seq <= 0:
            continue
        text = str(row.get("text") or "").strip()
        reason = _filter_reason(selector, text)
        if reason:
            selector._active_engagement_recent_topic_skip_reason = reason
            continue
        compact = selector._runtime._compact_context_text(text, limit=40)
        if compact:
            items.append((str(row.get("uid") or "").strip(), compact, seq))
    if len(items) >= 3 and len({uid for uid, _, _ in items}) == 1:
        selector._active_engagement_recent_topic_skip_reason = "single_viewer_flood"
        return []
    if items:
        selector._active_engagement_recent_topic_skip_reason = ""
    elif not selector._active_engagement_recent_topic_skip_reason:
        selector._active_engagement_recent_topic_skip_reason = _previous_skip_reason(selector)
    return items


def recent_danmaku_topic_candidates(
    selector: Any, items: list[tuple[str, str, int]] | None = None,
) -> list[dict[str, Any]]:
    if items is None:
        items = ambient_topic_items(selector)
    candidates: list[dict[str, Any]] = []
    for _uid, compact, seq in items:
        profile = selector.material_profile(compact) or {
            "preferred_shape": "light_stance",
            "fun_axis": "viewer_callback",
            "live_column": "NEKO room callback",
            "reply_affordance": "viewer can agree or add one short room remark",
        }
        hint = profile.get("hint") or (
            "Anchor this recent danmaku first, then make one small reply hook without pretending a new viewer spoke."
        )
        candidates.append({
            **profile,
            "source": "recent_danmaku",
            "privacy_classification": "viewer_derived",
            "key": f"ambient_danmaku:{seq}",
            "_ambient_seqs": [seq],
            "title": compact,
            "hint": (
                f"{hint} Treat this as a recent room remark you noticed peripherally. "
                "Respond naturally without claiming it just arrived or inventing who said it."
            ),
            "preserve_factual_hint": True,
        })
    return candidates
