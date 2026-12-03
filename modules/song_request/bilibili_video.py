"""Resolve Bilibili videos for desktop song requests."""

from __future__ import annotations

import asyncio
import html
import re

from ...core.contracts_public import public_text

SEARCH_MIN_GAP = 1.5
_SEARCH_TIMEOUT = 10.0
_MAX_SEARCH_ATTEMPTS = 3
_SHORT_VIDEO_SECONDS = 600


class SearchRateLimited(Exception):
    """The provider has rejected or limited video searches."""


async def search_video(query: str) -> tuple[str, str] | None:
    async with asyncio.timeout(_SEARCH_TIMEOUT):
        result = await _fetch_video_results(query)
    if result is None:
        return None
    rows = result.get("result")
    if rows is None:
        return None
    if not isinstance(rows, list):
        raise ValueError("Invalid video search results")
    selected = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        bvid = row.get("bvid")
        if not isinstance(bvid, str) or not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
            continue
        duration = _duration_seconds(row.get("duration"))
        if duration is not None and 0 < duration <= _SHORT_VIDEO_SECONDS:
            selected = row
            break
        if selected is None:
            selected = row
    if selected is None:
        return None
    title = html.unescape(re.sub(r"<[^>]*>", "", str(selected.get("title") or "")))
    return f"https://www.bilibili.com/video/{selected['bvid']}", public_text(title, max_len=120)


def _duration_seconds(value: object) -> int | None:
    match = re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,3}):([0-5]?\d)", str(value or ""))
    if match is None:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    if hours and minutes >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


async def _fetch_video_results(query: str) -> dict | None:
    from bilibili_api import NetworkException, ResponseCodeException, search

    for attempt in range(1, _MAX_SEARCH_ATTEMPTS + 1):
        try:
            return await search.search_by_type(query, search.SearchObjectType.VIDEO, page_size=20)
        except NetworkException as exc:
            if exc.status in {412, 429}:
                raise SearchRateLimited() from None
            if exc.status != 503 or attempt == _MAX_SEARCH_ATTEMPTS:
                raise
        except ResponseCodeException as exc:
            if exc.code in {-412, -352}:
                raise SearchRateLimited() from None
            raise
        await asyncio.sleep(SEARCH_MIN_GAP * attempt)
    raise AssertionError("The final search attempt must return or raise")
