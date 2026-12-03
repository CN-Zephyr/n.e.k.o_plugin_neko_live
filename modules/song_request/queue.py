"""Bounded song queue scoped to the current session."""

from uuid import uuid4


class SongQueue:
    LIMIT = 20

    def __init__(self):
        self.items: list[dict[str, str]] = []
        self.current: dict[str, str] | None = None

    def add(self, viewer: str, song: str) -> dict[str, str] | None:
        if len(self.items) >= self.LIMIT:
            return None
        item = {"id": f"sr_{uuid4().hex}", "viewer": viewer, "song": song}
        self.items.append(item)
        return item

    def move_next(self, item_id: str) -> bool:
        for index, item in enumerate(self.items):
            if item["id"] == item_id:
                self.items.insert(0, self.items.pop(index))
                return True
        return False

    def advance(self):
        self.current = self.items.pop(0) if self.items else None
        return self.current

    def snapshot(self):
        return {"queue": [row.copy() for row in self.items],
                "current": self.current.copy() if self.current else None}
