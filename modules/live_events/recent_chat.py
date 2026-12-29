"""Bounded, session-local facts for recent live-room danmaku."""

from __future__ import annotations

import math
import re
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable

from ...core.contracts_public import public_text
from .recent_chat_relevance import build_relevance_scorer

_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_CJK_SPACE_RE = re.compile(r"(?<=[\u3040-\u30ff\u3400-\u9fff]) +(?=[\u3040-\u30ff\u3400-\u9fff])")
_SENSITIVE_EVENT_ID_MARKERS = (
    "authorization",
    "cookie",
    "odin_tt",
    "sessionid",
    "signature",
    "token",
    "ttwid",
    "webcast_sign",
)


@dataclass(slots=True)
class RecentChatRecord:
    seq: int
    uid: str
    nickname: str
    text: str
    observed_at: float
    repeat_key: str
    selected: bool = False
    ambient_used: bool = False


class RecentChatBuffer:
    """Keep exact public danmaku facts without adding them to every prompt."""

    def __init__(
        self,
        *,
        now: Callable[[], float],
        max_entries: int = 12,
        window_seconds: float = 30.0,
        retention_seconds: float = 120.0,
        session_tail_entries: int = 3,
        dedupe_entries: int = 64,
    ) -> None:
        self._now = now
        self._window_seconds = max(1.0, float(window_seconds))
        self._retention_seconds = max(
            self._window_seconds, float(retention_seconds)
        )
        capacity = max(1, int(max_entries))
        self._records: deque[RecentChatRecord] = deque(maxlen=capacity)
        self._session_tail: deque[RecentChatRecord] = deque(
            maxlen=min(capacity, max(1, int(session_tail_entries)))
        )
        self._seen_provider_event_ids: OrderedDict[str, None] = OrderedDict()
        self._dedupe_entries = max(capacity, int(dedupe_entries))
        self._next_seq = 0
        self._pending_seq = 0
        self._pending_key = ""
        self._last_now = 0.0

    @property
    def last_seq(self) -> int:
        return self._next_seq

    @property
    def pending_seq(self) -> int:
        return self._pending_seq

    @pending_seq.setter
    def pending_seq(self, seq: int) -> None:
        if seq == self._pending_seq:
            return
        self._pending_seq = seq
        # A burst may evict the winner before dispatch. Retain only its key.
        self._pending_key = next(
            (row.repeat_key for row in reversed(self._records) if row.seq == seq), ""
        )

    def reset(self) -> None:
        self._records.clear()
        self._session_tail.clear()
        self._seen_provider_event_ids.clear()
        self._next_seq = 0
        self.pending_seq = 0
        self._last_now = 0.0

    def remember(
        self,
        *,
        uid: str,
        nickname: str,
        text: str,
        observed_at: float | None = None,
        provider_event_id: str = "",
    ) -> int:
        clean_text = _clean_text(text, max_length=512)
        if not clean_text:
            return 0
        clean_event_id = _clean_event_id(provider_event_id)
        if clean_event_id and clean_event_id in self._seen_provider_event_ids:
            return 0
        now = self._clock_now()
        timestamp = _finite_float(observed_at, default=now)
        if timestamp < 0.0 or timestamp > now:
            timestamp = now
        self._prune(now)
        self._next_seq += 1
        record = RecentChatRecord(
            seq=self._next_seq,
            uid=_clean_text(uid, max_length=128),
            nickname=_clean_text(nickname, max_length=64),
            text=clean_text,
            observed_at=timestamp,
            repeat_key=_repeat_key(clean_text),
        )
        self._records.append(record)
        self._session_tail.append(record)
        if clean_event_id:
            self._seen_provider_event_ids[clean_event_id] = None
            self._seen_provider_event_ids.move_to_end(clean_event_id)
            while len(self._seen_provider_event_ids) > self._dedupe_entries:
                self._seen_provider_event_ids.popitem(last=False)
        return self._next_seq

    def mark_selected(self, seq: int) -> bool:
        if seq <= 0:
            return False
        for record in reversed(self._all_records()):
            if record.seq == seq:
                if record.selected:
                    return False
                record.selected = True
                self._consume_repeats(record.repeat_key)
                return True
        if seq == self.pending_seq and self._pending_key:
            key, self._pending_key = self._pending_key, ""
            return self._consume_repeats(key)
        return False

    def preceding_viewer_texts(
        self, *, seq: int, uid: str, text: str, for_reply: bool = False,
    ) -> tuple[str, ...]:
        """Freeze up to two earlier utterances from this exact viewer/turn.

        Selected and unselected messages both supply context. Later arrivals,
        other viewers and stale session-tail records never do.
        """
        now = self._clock_now()
        self._prune(now)
        if not uid or uid == "0":
            return ()
        current = next((row for row in self._records if row.seq == seq), None)
        if (
            current is None
            or current.uid != uid
            or current.text != _clean_text(text, max_length=512)
            or now - current.observed_at > self._window_seconds
        ):
            return ()
        previous = self._preceding_records(current)
        if for_reply:
            for row in previous:
                if not row.ambient_used:
                    self._consume_repeats(row.repeat_key, through=seq)
        return tuple(public_text(row.text, max_len=96) for row in previous)

    def _preceding_records(self, current: RecentChatRecord) -> list[RecentChatRecord]:
        return [
            row for row in self._records
            if row.uid == current.uid and row.seq < current.seq
            and 0 <= current.observed_at - row.observed_at <= self._window_seconds
        ][-2:]

    def mark_ambient_used(self, seq: int) -> bool:
        if seq <= 0:
            return False
        target: RecentChatRecord | None = None
        for record in reversed(self._all_records()):
            if record.seq == seq:
                target = record
                break
        if target is None or target.ambient_used:
            return False
        return self._consume_repeats(target.repeat_key)

    def _consume_repeats(self, key: str, *, through: int | None = None) -> bool:
        # Replies spend the current chorus. Quoted context ends at the original turn.
        changed = False
        for record in self._records:
            if through is not None and record.seq > through:
                break
            if record.repeat_key == key and not record.ambient_used:
                record.ambient_used = True
                changed = True
        return changed

    def snapshot(
        self,
        *,
        limit: int = 1,
        max_age_seconds: float | None = None,
        selected: bool | None = None,
        for_hook: bool = False,
    ) -> list[dict[str, object]]:
        now = self._clock_now()
        self._prune(now)
        cap = _clean_limit(limit)
        max_age = self._clean_max_age(max_age_seconds)
        records = [
            record
            for record in self._records
            if now - record.observed_at <= max_age
            and (selected is None or record.selected is selected)
        ][-cap:]
        rows = [self._project(record, now=now) for record in reversed(records)]
        if for_hook:
            # Keep the original positions and flood counts, even for lookup-only rows.
            blocked = self._blocked_keys(now, max_age)
            for record, row in zip(reversed(records), rows):
                row["lookup_only"] = (record.uid.casefold(), record.repeat_key) in blocked
        return rows

    def ambient_snapshot(
        self,
        *,
        limit: int = 3,
        max_age_seconds: float | None = None,
    ) -> list[dict[str, object]]:
        now = self._clock_now()
        self._prune(now)
        records = self._ambient_records(
            now=now,
            max_age=self._clean_max_age(max_age_seconds),
        )[: _clean_limit(limit)]
        return [self._project(record, now=now) for record in records]

    def session_tail_snapshot(
        self,
        *,
        limit: int = 1,
        selected: bool | None = None,
    ) -> list[dict[str, object]]:
        """Return the newest session facts without turning old rows into ambient context."""

        now = self._clock_now()
        self._prune(now)
        cap = min(_clean_limit(limit), int(self._session_tail.maxlen or 0))
        records = [
            record
            for record in self._session_tail
            if selected is None or record.selected is selected
        ][-cap:]
        return [
            {
                **self._project(record, now=now),
                "within_fresh_window": (
                    now - record.observed_at <= self._window_seconds
                ),
            }
            for record in reversed(records)
        ]

    def relevant_snapshot(
        self,
        *,
        query: object,
        limit: int = 1,
        max_age_seconds: float | None = None,
    ) -> list[dict[str, object]]:
        now = self._clock_now()
        self._prune(now)
        scorer = build_relevance_scorer(query)
        if scorer is None:
            return []
        scored = [
            (scorer(record.text), record.observed_at, record)
            for record in self._ambient_records(
                now=now,
                max_age=self._clean_max_age(max_age_seconds),
            )
        ]
        scored = [item for item in scored if item[0] > 0]
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [
            self._project(record, now=now)
            for _, _, record in scored[: _clean_limit(limit)]
        ]

    def count(
        self,
        *,
        max_age_seconds: float | None = None,
        selected: bool | None = None,
    ) -> int:
        now = self._clock_now()
        self._prune(now)
        max_age = self._clean_max_age(max_age_seconds)
        return sum(
            1
            for record in self._records
            if now - record.observed_at <= max_age
            and (selected is None or record.selected is selected)
        )

    def status(self) -> dict[str, int | float]:
        self._prune(self._clock_now())
        return {
            "recent_chat_count": self.count(),
            "recent_chat_capacity": int(self._records.maxlen or 0),
            "recent_chat_window_seconds": self._window_seconds,
            "recent_chat_retained_count": len(self._records),
            "recent_chat_retention_seconds": self._retention_seconds,
            "recent_chat_session_tail_count": len(self._session_tail),
            "recent_chat_session_tail_capacity": int(
                self._session_tail.maxlen or 0
            ),
            "recent_chat_delivery_id_count": len(
                self._seen_provider_event_ids
            ),
            "recent_chat_unselected_count": self.count(
                max_age_seconds=self._retention_seconds,
                selected=False,
            ),
        }

    def _prune(self, now: float) -> None:
        cutoff = now - self._retention_seconds
        while self._records and self._records[0].observed_at < cutoff:
            self._records.popleft()

    def _blocked_keys(self, now: float, max_age: float) -> set[tuple[str, str]]:
        # Reserve the same inputs the winner would consume. Replacing or
        # clearing the winner releases the reservation without changing facts.
        prior: set[str] = set()
        if self.pending_seq:
            pending = next((row for row in self._records if row.seq == self.pending_seq), None)
            if pending is not None and now - pending.observed_at <= self._window_seconds:
                prior = {
                    row.repeat_key for row in self._preceding_records(pending) if not row.ambient_used
                }
        return {
            (record.uid.casefold(), record.repeat_key)
            for record in self._records
            if now - record.observed_at <= max_age
            and (
                record.selected or record.ambient_used or record.repeat_key == self._pending_key
                or (record.seq < self.pending_seq and record.repeat_key in prior)
            )
        }

    def _ambient_records(
        self,
        *,
        now: float,
        max_age: float,
    ) -> list[RecentChatRecord]:
        records: list[RecentChatRecord] = []
        seen: set[tuple[str, str]] = set()
        blocked = self._blocked_keys(now, max_age)
        for record in reversed(self._records):
            if now - record.observed_at > max_age:
                continue
            key = (record.uid.casefold(), record.repeat_key)
            if key in blocked or key in seen:
                continue
            seen.add(key)
            records.append(record)
        return records

    def _all_records(self) -> list[RecentChatRecord]:
        records: dict[int, RecentChatRecord] = {
            record.seq: record for record in self._records
        }
        records.update({record.seq: record for record in self._session_tail})
        return list(records.values())

    def _clean_max_age(self, value: float | None) -> float:
        if value is None:
            return self._window_seconds
        return min(
            self._retention_seconds,
            max(1.0, _finite_float(value, default=self._window_seconds)),
        )

    def _clock_now(self) -> float:
        try:
            value = _finite_float(self._now(), default=self._last_now)
        except Exception:
            value = self._last_now
        if value < self._last_now:
            value = self._last_now
        self._last_now = value
        return value

    @staticmethod
    def _project(record: RecentChatRecord, *, now: float) -> dict[str, object]:
        return {
            "seq": record.seq,
            "uid": record.uid,
            "nickname": record.nickname,
            "text": record.text,
            "seconds_ago": round(max(0.0, now - record.observed_at), 1),
            "selected": record.selected,
        }


def _repeat_key(text: str) -> str:
    # Preserve word boundaries, question intent, decimals and symbols such as C++.
    folded = _CJK_SPACE_RE.sub("", text.casefold()).replace("？", "?").replace(" ?", "?")
    return folded.rstrip(" .。!！,，~～…") or folded


def _clean_text(value: object, *, max_length: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[: max(0, int(max_length))]


def _clean_event_id(value: object) -> str:
    if not isinstance(value, str):
        return ""
    token = value.strip()
    lowered = token.casefold()
    if not _EVENT_ID_RE.fullmatch(token) or any(
        marker in lowered for marker in _SENSITIVE_EVENT_ID_MARKERS
    ):
        return ""
    return token


def _finite_float(value: object, *, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _clean_limit(value: object) -> int:
    if isinstance(value, bool):
        return 1
    try:
        return min(5, max(1, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 1
