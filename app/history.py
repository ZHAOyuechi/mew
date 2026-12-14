from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately

MAX_TURNS = 10


class InputTooLong(Exception):
    pass


class SessionBusy(Exception):
    pass


def count(messages: list[BaseMessage]) -> int:
    return count_tokens_approximately(messages, chars_per_token=1.0)


def _recent_history(history: list[BaseMessage], budget: int) -> list[BaseMessage]:
    start = len(history)
    turns = 0
    for turn_start in range(start - 1, -1, -1):
        if not isinstance(history[turn_start], HumanMessage):
            continue
        turn = history[turn_start:start]
        if turns >= MAX_TURNS or not isinstance(turn[-1], AIMessage):
            break
        budget -= count(turn)
        if budget < 0:
            break
        start = turn_start
        turns += 1
    return history[start:]


def prepare(
    system: SystemMessage,
    user: HumanMessage,
    history: list[BaseMessage],
    budget: int,
) -> list[BaseMessage]:
    remaining = budget - count([system, user])
    if remaining < 0:
        raise InputTooLong
    return [system, *_recent_history(history, remaining), user]
