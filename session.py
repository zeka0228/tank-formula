"""클라이언트가 게임과 이야기하는 창구 (02 아키텍처).

client/는 GameState를 읽기만 하고, 모든 변경은 session.send(Command)로 한다.
- LocalSession: 같은 PC에서 rules.apply를 직접 부른다 (핫시트). 담당: 에이전트 C.
- RemoteSession: net/client로 호스트와 주고받는다. 담당: 에이전트 E.

지금은 계약 단계의 골격이다. Session 인터페이스만 고정한다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from core.protocol import Command, Event
from core.rules import GameState

# Event를 받을 콜백
EventHandler = Callable[[Event], None]


class Session(ABC):
    """LocalSession과 RemoteSession의 공통 인터페이스."""

    def __init__(self) -> None:
        self._handlers: list[EventHandler] = []

    def on_event(self, handler: EventHandler) -> None:
        """Event를 받을 콜백을 등록한다. 등록 순서대로 불린다."""
        self._handlers.append(handler)

    def _emit(self, events: list[Event]) -> None:
        """구현체가 Event를 구독자에게 나눠 줄 때 쓴다."""
        for ev in events:
            for handler in self._handlers:
                handler(ev)

    @property
    @abstractmethod
    def state(self) -> GameState | None:
        """지금 알고 있는 게임 상태. 판이 시작되기 전이면 None."""

    @abstractmethod
    def send(self, cmd: Command) -> None:
        """Command를 보낸다. 결과는 on_event 콜백으로 돌아온다."""

    @abstractmethod
    def tick(self, now: float) -> None:
        """매 프레임 부른다. 제한 시간 처리(로컬)나 수신 메시지 처리(원격)를 한다."""

    def close(self) -> None:
        """연결이나 자원을 정리한다. 기본은 아무것도 하지 않는다."""


class LocalSession(Session):
    """핫시트 로컬 대전. 담당: 에이전트 C.

    stub: 에이전트 C가 구현한다.
    """

    def __init__(self, seed: int, level_id: int, names: list[str]):
        super().__init__()
        self.seed = seed
        self.level_id = level_id
        self.names = names

    @property
    def state(self) -> GameState | None:
        raise NotImplementedError("에이전트 C가 구현할 예정")

    def send(self, cmd: Command) -> None:
        raise NotImplementedError("에이전트 C가 구현할 예정")

    def tick(self, now: float) -> None:
        raise NotImplementedError("에이전트 C가 구현할 예정")


class RemoteSession(Session):
    """호스트에 접속한 온라인 대전. 예측 보정과 보간 포함. 담당: 에이전트 E.

    stub: 에이전트 E가 구현한다.
    """

    def __init__(self, host: str, port: int, name: str):
        super().__init__()
        self.host = host
        self.port = port
        self.name = name

    @property
    def state(self) -> GameState | None:
        raise NotImplementedError("에이전트 E가 구현할 예정")

    def send(self, cmd: Command) -> None:
        raise NotImplementedError("에이전트 E가 구현할 예정")

    def tick(self, now: float) -> None:
        raise NotImplementedError("에이전트 E가 구현할 예정")
