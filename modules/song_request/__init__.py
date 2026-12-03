"""Handle live song requests through a playlist or a desktop Bilibili video."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
import webbrowser
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from ...core.contracts_public import public_text
from ...core.runtime_live_session import is_current_live_session_event
from .._base import BaseModule
from .bilibili_video import SEARCH_MIN_GAP, SearchRateLimited, search_video
from .queue import SongQueue
from .settings import (
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_TRIGGER_TEXT,
    MAX_COOLDOWN_SECONDS,
    normalize_match_text,
    normalize_permission,
    trigger_tuple,
)

_CHAT_TYPES = {"", "danmaku", "danmu", "chat"}
_QUERY_SEPARATORS = " :：,，、.。!?！？-"
_QUERY_OPENERS = "《【［[「『（(｛{“‘\" "
_QUERY_CLOSER = re.compile(r'[》】］\]」』）)｝}”’"]')
_QUOTED_TITLE = re.compile(r"^(?:(?:【[^】]*】|\[[^\]]*\]|［[^］]*］)\s*)*《([^《》]+)》")
_NEGATED_REQUEST = re.compile(r"(?:别(?:再|给我)?|不要(?:再|给我)?|不用(?:再|给我)?|不想|(?<!能)不能)\s*$")
_REQUEST_PARTICLES = {"吗", "么", "嘛", "呀", "啊", "呢", "吧", "了"}
_MAX_QUERY_LENGTH = 40
_MAX_RECENT = 50
_MAX_COOLDOWN_ENTRIES = 1024
_SEARCH_LIMIT_COOLDOWN = 60.0
_SAME_SONG_COOLDOWN = 90.0


@dataclass(frozen=True)
class SongRequestOutcome:
    """Result of one song request; consumed by the pipeline reply builder."""

    status: str
    query: str
    title: str = ""
    artist: str = ""
    playlist_total: int = 0
    cooldown_remaining: int = 0
    request_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SongRequestModule(BaseModule):
    id = "song_request"
    title = "Song request"
    domain = "interaction"

    def __init__(self) -> None:
        super().__init__()
        self._clock = time.monotonic
        self._cooldowns: dict[str, float] = {}
        self._recent: deque[dict[str, Any]] = deque(maxlen=_MAX_RECENT)
        self.queue = SongQueue()
        self._generation = 0
        self._opening_item = ""
        self._video_busy = False
        self._next_video_search = 0.0
        self._opened_videos: deque[tuple[str, float]] = deque(maxlen=64)

    def match(self, text: str, *, event_type: str = "danmaku", config: Any = None) -> str | None:
        """Return the song query ("" when only the trigger was sent), or None when not a request."""
        config = config if config is not None else getattr(self.ctx, "config", None)
        if not self.enabled or getattr(config, "song_request_enabled", False) is not True:
            return None
        if str(event_type or "").strip().lower() not in _CHAT_TYPES:
            return None
        normalized = normalize_match_text(text or "")
        triggers = trigger_tuple(getattr(config, "song_request_triggers", DEFAULT_TRIGGER_TEXT))
        for match in re.finditer("|".join(map(re.escape, triggers)), normalized):
            if _NEGATED_REQUEST.search(normalized, 0, match.start()):
                continue
            tail = normalized[match.end():].strip(_QUERY_SEPARATORS)
            quoted = _QUOTED_TITLE.match(tail)
            if quoted:
                return quoted[1].strip()[:_MAX_QUERY_LENGTH]
            query = _QUERY_CLOSER.split(tail.lstrip(_QUERY_OPENERS), maxsplit=1)[0].strip(_QUERY_SEPARATORS)
            if query not in _REQUEST_PARTICLES:
                return query[:_MAX_QUERY_LENGTH]
        return None

    async def handle(self, ctx: Any, event: Any, query: str) -> SongRequestOutcome:
        """Apply cooldown, permission and queueing; never raises."""
        config = getattr(ctx, "config", None)
        uid = str(getattr(event, "uid", "") or "").strip()
        queue = self._session_queue(ctx)
        if not self.enabled or not config.song_request_enabled or not is_current_live_session_event(ctx, event):
            return SongRequestOutcome(status="cooldown", query=query)
        remaining = self._cooldown_remaining(uid, config)
        if remaining > 0:
            return SongRequestOutcome(status="cooldown", query=query, cooldown_remaining=remaining)
        # 每次得到回复的点歌（含没权限、没写歌名）都开始冷却，防止刷屏刷出连续回复。
        self._start_cooldown(uid, config)

        query = public_text(query, max_len=_MAX_QUERY_LENGTH)
        permission = normalize_permission(getattr(config, "song_request_permission", "anyone"))
        if not self._permitted(event, permission, getattr(config, "live_platform", "bilibili")):
            outcome = SongRequestOutcome(status="denied", query=query)
        elif not query:
            outcome = SongRequestOutcome(status="empty_query", query=query)
        elif getattr(config, "song_request_backend", "playlist") == "bilibili_video":
            outcome = await self._open_video(ctx, event, query)
        else:
            outcome = self._queue_song(ctx, event, query)
        if (
            outcome.status != "cooldown"
            and queue is self._session_queue(ctx)
            and is_current_live_session_event(ctx, event)
        ):
            self._record(event, outcome)
        return outcome

    def status(self) -> dict[str, Any]:
        config = getattr(self.ctx, "config", None)
        return {
            "enabled": self.enabled,
            "active": bool(getattr(config, "song_request_enabled", False)),
            "recent_count": len(self._recent),
        }

    def _session_queue(self, ctx: Any) -> SongQueue:
        generation = getattr(ctx, "_live_session_generation", 0)
        if generation != self._generation:
            self.queue = SongQueue()
            self._recent.clear()
            self._cooldowns.clear()
            self._opened_videos.clear()
            self._generation = generation
        return self.queue

    def playlist_state(self, ctx: Any) -> dict[str, Any]:
        return self._session_queue(ctx).snapshot()

    def panel_state(self, ctx: Any) -> dict[str, Any]:
        return {**self.playlist_state(ctx), "requests": self.recent_requests(ctx)}

    def recent_requests(self, ctx: Any = None) -> list[dict[str, Any]]:
        ctx = ctx if ctx is not None else self.ctx
        queue = self._session_queue(ctx) if ctx is not None else self.queue
        ids = {item["id"] for item in queue.items}
        return [{**row, "can_jump": row["request_id"] in ids} for row in reversed(self._recent)]

    def _playlist_enabled(self, ctx: Any) -> bool:
        config = ctx.config
        return (self.enabled and config.song_request_enabled and not config.dry_run
                and config.song_request_backend == "playlist" and not getattr(ctx, "_stopping", False))

    async def jump(self, ctx: Any, request_id: str, *, session_generation: int | None = None) -> dict[str, Any]:
        queue = self._session_queue(ctx)
        if (not self._playlist_enabled(ctx) or self._opening_item
                or session_generation is not None and session_generation != self._generation
                or not queue.move_next(request_id)):
            return {"ok": False, "reason": "request_not_queued"}
        for row in self._recent:
            if row["request_id"] == request_id:
                row["jumped"] = True
                break
        return {"ok": True, "new_index": 0}

    async def advance(self, ctx: Any, request_id: str, *, skip: bool = False) -> dict[str, Any]:
        queue = self._session_queue(ctx)

        def current() -> bool:
            return (self._playlist_enabled(ctx) and queue is self._session_queue(ctx)
                    and bool(queue.items) and queue.items[0]["id"] == request_id)

        if self._opening_item or not current():
            return {"ok": False, "status": "skipped"}
        item = queue.items[0]
        if skip:
            queue.items.pop(0)
            self._record_queue_result(item, "skipped")
            return {"ok": True, "status": "skipped"}
        if not self._start_video_search(ctx):
            return {"ok": False, "status": "cooldown"}
        self._opening_item = request_id
        try:
            video = await self._lookup_video(item["song"])
            if not current() or not self._output_allowed(ctx):
                return {"ok": False, "status": "skipped"}
            status = "video_not_found"
            if video:
                opened = await asyncio.to_thread(webbrowser.open_new_tab, video[0])
                status = "opened" if opened else "error"
        except SearchRateLimited:
            status = "search_limited"
        except Exception:
            status = "error"
        finally:
            self._opening_item = ""
            self._finish_video_search()
        if not current():
            return {"ok": False, "status": "skipped"}
        if status == "opened":
            queue.advance()
            self._record_queue_result(item, status, title=video[1])
        else:
            self._record_queue_result(item, status)
        return {"ok": status == "opened", "status": status}

    def _record_queue_result(self, item: dict[str, str], status: str, *, title: str = "") -> None:
        for row in self._recent:
            if row["request_id"] == item["id"]:
                row.update(status=status, title=title)
                break

    def config_schema(self) -> list[dict[str, Any]]:
        prefix = "panel.interaction.module.songRequest"
        return [
            {"name": "song_request_enabled", "type": "boolean", "label": f"{prefix}.title", "default": False},
            {"name": "song_request_backend", "type": "select", "label": f"{prefix}.backend",
             "default": "playlist", "options": [
                 {"value": key, "label": f"{prefix}.backend.{key}"} for key in ("playlist", "bilibili_video")
             ]},
            {"name": "song_request_triggers", "type": "text", "label": f"{prefix}.triggers", "default": DEFAULT_TRIGGER_TEXT},
            {
                "name": "song_request_permission",
                "type": "select",
                "label": f"{prefix}.permission",
                "default": "anyone",
                "options": [
                    {"value": value, "label": f"{prefix}.permission.{value}"}
                    for value in ("anyone", "fans", "guard")
                ],
            },
            {
                "name": "song_request_cooldown_seconds",
                "type": "string",
                "label": f"{prefix}.cooldown",
                "default": str(DEFAULT_COOLDOWN_SECONDS),
            },
        ]

    @staticmethod
    def _output_allowed(ctx: Any, event: Any = None) -> bool:
        check_output = getattr(getattr(ctx, "safety_guard", None), "before_output", None)
        return not callable(check_output) or check_output(event, consume_cooldown=False).allowed

    def _start_video_search(self, ctx: Any, event: Any = None) -> bool:
        now = self._clock()
        if self._video_busy or now < self._next_video_search or not self._output_allowed(ctx, event):
            return False
        self._video_busy = True
        return True

    async def _lookup_video(self, query: str) -> tuple[str, str] | None:
        try:
            return await search_video(query)
        except SearchRateLimited:
            self._next_video_search = self._clock() + _SEARCH_LIMIT_COOLDOWN
            raise

    def _finish_video_search(self) -> None:
        self._video_busy = False
        self._next_video_search = max(self._next_video_search, self._clock() + SEARCH_MIN_GAP)

    async def _open_video(self, ctx: Any, event: Any, query: str) -> SongRequestOutcome:
        if ctx.config.dry_run:
            return SongRequestOutcome("dry_run", query)
        key = query.casefold()
        now = self._clock()
        if any(song == key and now - opened < _SAME_SONG_COOLDOWN for song, opened in self._opened_videos):
            return SongRequestOutcome("cooldown", query)
        if not self._start_video_search(ctx, event):
            return SongRequestOutcome("cooldown", query)
        generation = self._generation
        try:
            video = await self._lookup_video(query)
            if not video:
                return SongRequestOutcome("video_not_found", query)
            if ctx.config.dry_run:
                return SongRequestOutcome("dry_run", query)
            if (
                not self.enabled
                or not ctx.config.song_request_enabled
                or getattr(ctx, "_stopping", False)
                or ctx.config.song_request_backend != "bilibili_video"
                or not is_current_live_session_event(ctx, event)
                or self._generation != generation
                or not self._output_allowed(ctx, event)
            ):
                return SongRequestOutcome("cooldown", query)
            if not self._permitted(event, ctx.config.song_request_permission, ctx.config.live_platform):
                return SongRequestOutcome("denied", query)
            url, title = video
            if not await asyncio.to_thread(webbrowser.open_new_tab, url):
                return SongRequestOutcome("error", query)
            self._session_queue(ctx)
            if self._generation == generation:
                self._opened_videos.append((key, self._clock()))
            return SongRequestOutcome("opened", query, title=title)
        except SearchRateLimited:
            return SongRequestOutcome("search_limited", query)
        except Exception:
            return SongRequestOutcome("error", query)
        finally:
            self._finish_video_search()

    def _queue_song(self, ctx: Any, event: Any, query: str) -> SongRequestOutcome:
        if ctx.config.dry_run:
            return SongRequestOutcome("dry_run", query)
        if not self._playlist_enabled(ctx) or not is_current_live_session_event(ctx, event):
            return SongRequestOutcome("cooldown", query)
        queue = self._session_queue(ctx)
        item = queue.add(public_text(event.nickname, max_len=80), query)
        if item is None:
            return SongRequestOutcome("queue_full", query)
        return SongRequestOutcome("queued", query, title=query, playlist_total=len(queue.items), request_id=item["id"])

    def _cooldown_remaining(self, uid: str, config: Any) -> int:
        seconds = _cooldown_seconds(config)
        if not uid or seconds <= 0:
            return 0
        last = self._cooldowns.get(uid)
        if last is None:
            return 0
        remaining = seconds - (self._clock() - last)
        return max(0, int(remaining + 0.999))

    def _start_cooldown(self, uid: str, config: Any) -> None:
        seconds = _cooldown_seconds(config)
        if not uid or seconds <= 0:
            return
        now = self._clock()
        if len(self._cooldowns) >= _MAX_COOLDOWN_ENTRIES:
            self._cooldowns = {key: ts for key, ts in self._cooldowns.items() if now - ts < seconds}
            if len(self._cooldowns) >= _MAX_COOLDOWN_ENTRIES:
                self._cooldowns.pop(next(iter(self._cooldowns)))
        self._cooldowns[uid] = now

    @staticmethod
    def _permitted(event: Any, permission: str, platform: Any) -> bool:
        """fans = any Bilibili fan medal, guard = any captain tier; other platforms only allow "anyone"."""
        if permission == "anyone":
            return True
        if str(platform or "bilibili") != "bilibili":
            return False
        raw = getattr(event, "raw", None)
        raw = raw if isinstance(raw, dict) else {}
        guard = _positive_int(raw.get("guard_level"))
        if permission == "guard":
            return guard > 0
        return guard > 0 or _positive_int(raw.get("medal_level")) > 0

    def _record(self, event: Any, outcome: SongRequestOutcome) -> None:
        self._recent.append(
            {
                "request_id": outcome.request_id or f"sr_{uuid.uuid4().hex[:12]}",
                "nickname": public_text(getattr(event, "nickname", ""), max_len=80),
                "query": public_text(outcome.query, max_len=_MAX_QUERY_LENGTH),
                "title": outcome.title,
                "artist": outcome.artist,
                "status": outcome.status,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "jumped": False,
            }
        )


def _cooldown_seconds(config: Any) -> int:
    value = getattr(config, "song_request_cooldown_seconds", DEFAULT_COOLDOWN_SECONDS)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_COOLDOWN_SECONDS
    return max(0, min(MAX_COOLDOWN_SECONDS, value))


def _positive_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


__all__ = ["SongRequestModule", "SongRequestOutcome"]
