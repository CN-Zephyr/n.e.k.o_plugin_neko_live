from __future__ import annotations

import pytest
from plugin.plugins.neko_live.core.active_topic_live_thread_source import live_thread_topic_candidates
from plugin.plugins.neko_live.core.runtime import LiveRuntime


@pytest.mark.parametrize(
    "left,right",
    [
        ("我喜欢吃榴莲", "我喜欢玩星际争霸"),
        ("我今天改了个键盘", "我今天在看三体"),
        ("我的猫今天又拆家了", "我的键盘已经用了八年了"),
        ("今天我的猫拆家了", "今天我的键盘坏了"),
        ("今天我在画速写", "今天我在等外卖"),
        ("最近看了一部电影", "昨天看了一本小说"),
        ("我也是刚下班", "我也是奶茶党"),
        ("我刚买了个键盘", "昨天买了杯奶茶"),
        ("我还在等外卖", "我还在画画"),
        ("我觉得榴莲很好吃", "我觉得新歌很好听"),
        ("I like durian", "I like chess"),
        ("买牛奶，茶叶不够了", "这杯奶茶太甜了"),
        ("看到猫在玩", "这只猫VTuber在唱歌"),
    ],
)
def test_shared_grammar_and_disconnected_characters_do_not_form_threads(left, right):
    assert live_thread_topic_candidates([("1", left, 1), ("2", right, 2)]) == []


@pytest.mark.parametrize(
    "left,right,term",
    [
        ("我喜欢奶茶加珍珠", "我喜欢奶茶少冰", "奶茶"),
        ("我的键盘用了八年", "我的键盘刚刚换轴", "键盘"),
        ("我刚买了个键盘", "昨天买了新键盘", "键盘"),
        ("I like chess", "chess is fun", "chess"),
    ],
)
def test_shared_subject_keeps_only_matching_evidence(left, right, term):
    topic, = live_thread_topic_candidates([("1", left, 1), ("2", right, 2), ("3", "我喜欢滑雪", 3)])
    assert topic["keywords"] == [term]
    assert topic["_ambient_seqs"] == [1, 2]


async def _empty_topics(limit: int = 6) -> dict:
    return {"videos": []}


@pytest.fixture
def solo(runtime: LiveRuntime) -> LiveRuntime:
    runtime._active_engagement_topic_fetcher = _empty_topics
    runtime.config.live_mode = "solo_stream"
    runtime.config.live_enabled = True
    runtime.live_events.ctx = runtime
    runtime.safety_guard.set_connected(True)
    return runtime


@pytest.mark.asyncio
async def test_unrelated_remarks_remain_individually_available(solo: LiveRuntime):
    chat = solo.live_events._recent_chat
    chat.remember(uid="1", nickname="A", text="我喜欢吃榴莲")
    chat.remember(uid="2", nickname="B", text="我喜欢玩星际争霸")
    topic = await solo._select_active_engagement_topic()
    assert topic["source"] == "recent_danmaku"
    remaining, = chat.ambient_snapshot()
    assert {topic["title"], remaining["text"]} == {"我喜欢吃榴莲", "我喜欢玩星际争霸"}
