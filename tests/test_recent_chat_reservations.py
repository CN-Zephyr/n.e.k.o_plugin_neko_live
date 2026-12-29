"""Recent chat reservations must never alter the searchable facts."""

import pytest
from plugin.plugins.neko_live.modules.live_events.recent_chat import RecentChatBuffer

_TEXT = "今天的键盘声好像下雨了"


def _add(chat, uid, text=_TEXT):
    return chat.remember(uid=uid, nickname="viewer", text=text)


@pytest.mark.parametrize("finish", ["dispatch", "cancel", "replace", "reset"])
def test_pending_winner_survives_eviction_without_extending_fact_storage(finish):
    chat = RecentChatBuffer(now=lambda: 100)
    winner = _add(chat, "1")
    chat.pending_seq = winner
    for index in range(11):
        other = _add(chat, "3", f"别的话题{index}")
    echo = _add(chat, "2")
    assert chat.count() == 12
    assert chat.snapshot()[0]["seq"] == echo
    assert chat.snapshot(for_hook=True)[0]["lookup_only"]
    assert not chat.relevant_snapshot(query="键盘")
    if finish == "dispatch":
        assert chat.mark_selected(winner)
        chat.pending_seq = 0
        assert chat.snapshot(for_hook=True)[0]["lookup_only"]
        assert chat.snapshot()[0]["selected"] is False
        assert not chat.relevant_snapshot(query="键盘")
        echo = _add(chat, "4")
    elif finish == "reset":
        chat.reset()
        echo = _add(chat, "2")
    else:
        chat.pending_seq = other if finish == "replace" else 0
    assert chat.ambient_snapshot()[0]["seq"] == echo
    assert not chat.snapshot(for_hook=True)[0]["lookup_only"]


@pytest.mark.parametrize("variant", [_TEXT + "！", _TEXT + " ～", _TEXT + "。", "今天的键盘声 好像下雨了"])
def test_weak_variations_share_a_reservation_but_keep_the_original_text(variant):
    chat = RecentChatBuffer(now=lambda: 100)
    winner = _add(chat, "1")
    echo = _add(chat, "1", variant)
    assert [row["seq"] for row in chat.ambient_snapshot()] == [echo]
    _add(chat, "2", variant)
    chat.pending_seq = winner
    assert not chat.ambient_snapshot()
    assert all(row["lookup_only"] for row in chat.snapshot(limit=3, for_hook=True))
    chat.pending_seq = 0
    assert chat.mark_ambient_used(winner)
    assert not chat.ambient_snapshot()
    assert [row["text"] for row in chat.snapshot(limit=3)] == [variant, variant, _TEXT]


@pytest.mark.parametrize("first, second", [
    ("C", "C++"), ("C#", "C++"), ("开播了", "开播了？"), ("ice cream", "icecream"), ("1.5", "15"),
])
def test_reservation_preserves_meaningful_distinctions(first, second):
    chat = RecentChatBuffer(now=lambda: 100)
    chat.pending_seq = _add(chat, "1", first)
    fresh = _add(chat, "1", second)
    assert [row["seq"] for row in chat.ambient_snapshot()] == [fresh]


def test_question_spacing_does_not_split_the_same_question():
    chat = RecentChatBuffer(now=lambda: 100)
    question = _add(chat, "1", "今晚开播吗？")
    _add(chat, "2", "今晚开播吗 ?")
    assert chat.mark_selected(question)
    assert not chat.ambient_snapshot()


@pytest.mark.parametrize("spent", [True, False])
def test_follow_up_does_not_spend_later_viewers_via_prior_context(spent):
    chat = RecentChatBuffer(now=lambda: 100)
    prior = _add(chat, "1")
    if spent:
        assert chat.mark_selected(prior)
        fresh = _add(chat, "2")
    current = _add(chat, "1", "这是什么轴")
    chat.pending_seq = current
    if not spent:
        fresh = _add(chat, "2")
    assert [row["seq"] for row in chat.ambient_snapshot()] == [fresh]
    assert chat.mark_selected(current)
    chat.pending_seq = 0
    assert chat.preceding_viewer_texts(seq=current, uid="1", text="这是什么轴", for_reply=True) == (_TEXT,)
    assert [row["seq"] for row in chat.ambient_snapshot()] == [fresh]
    hooks = chat.snapshot(limit=3, for_hook=True)
    assert [row["seq"] for row in hooks if not row["lookup_only"]] == [fresh]


def test_replaying_a_spent_ambient_selection_does_not_consume_later_viewers():
    chat = RecentChatBuffer(now=lambda: 100)
    seq = _add(chat, "1")
    assert chat.mark_ambient_used(seq)
    fresh = _add(chat, "2")
    assert not chat.mark_ambient_used(seq)
    assert [row["seq"] for row in chat.ambient_snapshot()] == [fresh]
