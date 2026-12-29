"""Recent live-thread source for active engagement topics."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

_MIN_SHARED_MENTIONS = 2
_STOP_UNITS = frozenset(
    "neko live chat room stream today tonight viewer the and for are was were with "
    "you your this that have has just really very like love think want can how what".split()
)
# Split before building n-grams. Dropping just the exact stop word leaves
# overlapping fragments such as 我今天 or 欢奶 when two viewers say 喜欢奶茶.
_CJK_BREAK = re.compile(
    r"观众|直播间?|弹幕|猫猫|今天|今晚|昨天|明天|最近|现在|在看|在玩|"
    r"这个|那个|什么|一下|真的|感觉|觉得|喜欢|很好|可以|想要|正在|刚刚|还是|是不是|"
    r"也是|还在|(?:看|买|听|吃|喝|玩|读|试|换|点|选)了(?:一?[部本场个杯])?"
)
_CJK_PREFIX = re.compile(r"^(?:[我你他她]们?|大家)的?")


def live_thread_topic_candidates(remarks: list[tuple[str, str, int]]) -> list[dict[str, Any]]:
    items = [
        {"uid": uid, "text": text, "units": "\n".join(sorted(_topic_units(text)))}
        for uid, text, _seq in remarks
    ]
    if len(items) < _MIN_SHARED_MENTIONS:
        return []
    thread = _best_thread(items)
    if thread is None:
        return []
    term, examples, speaker_count = thread
    representative = examples[0]
    title = f"多人在聊「{term}」：{representative}"
    return [
        {
            "source": "live_thread",
            "privacy_classification": "viewer_derived",
            "key": f"thread:{term}:{_compact_key(representative)}",
            "title": title,
            "preferred_shape": "light_stance",
            "fun_axis": "viewer_callback",
            "live_column": "NEKO thread pickup",
            "reply_affordance": "viewer can add one small stance or example",
            "interest": title,
            "keywords": [term],
            "relevance": min(100, 65 + len(examples) * 8 + speaker_count * 4),
            "risk": 20,
            "evidence": examples[:3],
            "_ambient_seqs": [seq for _uid, text, seq in remarks if text in examples[:3]],
            "hint": (
                "Carry forward this recent live-room thread. Start from the shared "
                "viewer focus, add one small NEKO stance, and leave one easy reply handle."
            ),
        }
    ]


def _best_thread(items: list[dict[str, str]]) -> tuple[str, list[str], int] | None:
    counts: Counter[str] = Counter()
    speakers: dict[str, set[str]] = defaultdict(set)
    examples: dict[str, list[str]] = defaultdict(list)
    for item in items:
        uid = item.get("uid")
        if not uid or uid == "0":
            continue
        text = item.get("text") or ""
        for unit in (item.get("units") or "").splitlines():
            if unit in _STOP_UNITS:
                continue
            counts[unit] += 1
            speakers[unit].add(uid)
            if text and text not in examples[unit]:
                examples[unit].append(text)
    if not counts:
        return None
    ranked = sorted(
        counts,
        key=lambda unit: (
            counts[unit],
            len(speakers[unit]),
            len(unit),
        ),
        reverse=True,
    )
    for unit in ranked:
        if counts[unit] < _MIN_SHARED_MENTIONS:
            continue
        if len(speakers[unit]) < 2:
            continue
        return unit, examples[unit], len(speakers[unit])
    return None


def _topic_units(text: str) -> set[str]:
    text = str(text or "").casefold()
    units = set(re.findall(r"[a-z0-9]{3,}", text))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        for part in _CJK_BREAK.split(run):
            part = _CJK_PREFIX.sub("", part)
            for size in (2, 3):
                units.update(part[i : i + size] for i in range(len(part) - size + 1))
    return units


def _compact_key(value: str) -> str:
    return "".join(
        ch
        for ch in str(value or "").casefold()
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"
    )[:24]


__all__ = ["live_thread_topic_candidates"]
