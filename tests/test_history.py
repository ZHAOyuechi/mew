from asyncio import CancelledError

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.history import AtCapacity, InputTooLong, SessionBusy, Sessions, count, prepare


@pytest.fixture
def system():
    return SystemMessage("你是电商客服。")


@pytest.fixture
def user():
    return HumanMessage("订单号是多少？")


@pytest.fixture
def pair():
    return [HumanMessage("我的订单号是 A00123。"), AIMessage("已了解。")]


def test_whole_turn(system, user, pair):
    limit = count([system, *pair, user])
    assert prepare(system, user, pair, limit) == [system, *pair, user]
    assert prepare(system, user, pair, limit - 1) == [system, user]
    minimum = count([system, user])
    assert prepare(system, user, [], minimum) == [system, user]
    with pytest.raises(InputTooLong):
        prepare(system, user, [], minimum - 1)


def test_count_budget_includes_chinese_text_and_message_overhead():
    content = "请提供电商售后服务。"
    assert count([HumanMessage(content)]) >= len(content) + 3


def test_prepare_limits_turns_independent_of_budget(system, user):
    history = [m for i in range(12) for m in (HumanMessage(str(i)), AIMessage("好"))]
    assert prepare(system, user, history, 4096)[1:-1] == history[4:]


def test_prepare_keeps_only_contiguous_recent_turns(system, user, pair):
    older = [HumanMessage("你好。"), AIMessage("您好。")]
    budget = count([system, *pair, user])
    assert prepare(system, user, [*older, *pair], budget) == [system, *pair, user]

    oversized = [HumanMessage("咨询。" * budget), AIMessage("请问您需要什么？")]
    assert prepare(system, user, [*older, *oversized], budget) == [system, user]


def test_session_histories_are_isolated(user):
    sessions = Sessions(budget=4096)
    answer = AIMessage("订单号是 A00123。")
    with sessions.open("first") as history:
        assert history == []
        sessions.save("first", user, answer)
        with sessions.open("second") as other_history:
            assert other_history == []

    with sessions.open("first") as history:
        assert history == [user, answer]


def test_save_keeps_the_latest_ten_turns():
    sessions = Sessions(budget=4096)
    turns = [(HumanMessage(f"问题 {i}"), AIMessage(f"回答 {i}")) for i in range(11)]
    for question, answer in turns:
        with sessions.open("customer"):
            sessions.save("customer", question, answer)

    with sessions.open("customer") as history:
        assert history == [message for turn in turns[1:] for message in turn]


def test_save_keeps_only_whole_recent_turns_within_budget(user):
    answer = AIMessage("订单号是 A00123。")
    sessions = Sessions(budget=count([user, answer]))
    with sessions.open("customer"):
        sessions.save("customer", HumanMessage("你好。"), AIMessage("您好。"))
        sessions.save("customer", user, answer)

    with sessions.open("customer") as history:
        assert history == [user, answer]
        sessions.save("customer", user, AIMessage("请问您需要什么？" * 100))

    with sessions.open("customer") as history:
        assert history == []


def test_session_rejects_nested_open_and_releases_on_cancellation():
    sessions = Sessions(budget=4096)
    with pytest.raises(CancelledError):
        with sessions.open("customer"):
            with pytest.raises(SessionBusy):
                with sessions.open("customer"):
                    pass
            raise CancelledError

    with sessions.open("customer") as history:
        assert history == []


def test_capacity_rejects_new_session_if_all_are_busy():
    sessions = Sessions(budget=4096, capacity=2)
    with sessions.open("first"), sessions.open("second"):
        with pytest.raises(AtCapacity):
            with sessions.open("third"):
                pass

    with sessions.open("third") as history:
        assert history == []


def test_capacity_evicts_least_recently_used_idle_session(pair):
    sessions = Sessions(budget=4096, capacity=2)
    for session_id in ("first", "second"):
        with sessions.open(session_id):
            sessions.save(session_id, *pair)
    with sessions.open("first"):
        pass

    with sessions.open("third") as history:
        assert history == []
    with sessions.open("first") as history:
        assert history == pair
    with sessions.open("second") as history:
        assert history == []


def test_capacity_skips_busy_session_when_evicting(pair):
    sessions = Sessions(budget=4096, capacity=2)
    with sessions.open("first"):
        sessions.save("first", *pair)
        with sessions.open("second"):
            sessions.save("second", *pair)
        with sessions.open("third"):
            pass

    with sessions.open("first") as history:
        assert history == pair
    with sessions.open("second") as history:
        assert history == []
