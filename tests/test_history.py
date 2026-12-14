import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.history import InputTooLong, count, prepare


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
