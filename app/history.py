from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately

MAX_TURNS = 10


class InputTooLong(Exception):
    pass


class SessionBusy(Exception):
    pass


class AtCapacity(Exception):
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


class Sessions:
    """Store complete turns and reserve sessions on a single event loop."""

    def __init__(self, budget: int, capacity: int = 100) -> None:
        self._budget = budget
        self._capacity = capacity
        self._histories: OrderedDict[str, list[BaseMessage]] = OrderedDict()
        self._busy: set[str] = set()

    @contextmanager
    def open(self, session_id: str) -> Iterator[list[BaseMessage]]:
        if session_id in self._busy:
            raise SessionBusy
        if session_id not in self._histories:
            if len(self._histories) >= self._capacity:
                oldest_idle = next(
                    (key for key in self._histories if key not in self._busy), None
                )
                if oldest_idle is None:
                    raise AtCapacity
                del self._histories[oldest_idle]
            self._histories[session_id] = []

        self._busy.add(session_id)
        try:
            yield self._histories[session_id].copy()
        finally:
            self._histories.move_to_end(session_id)
            self._busy.remove(session_id)

    def save(self, session_id: str, user: HumanMessage, answer: AIMessage) -> None:
        history = [*self._histories[session_id], user, answer]
        self._histories[session_id] = _recent_history(history, self._budget)
