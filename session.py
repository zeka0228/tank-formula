"""클라이언트가 게임과 이야기하는 창구 (02 아키텍처).

client/는 GameState를 읽기만 하고, 모든 변경은 session.send(Command)로 한다.
- LocalSession: 같은 PC에서 rules.apply를 직접 부른다 (핫시트). 담당: 에이전트 C.
- RemoteSession: net/client로 호스트와 주고받는다. 담당: 에이전트 E.

LocalSession은 구현됨 (에이전트 C). RemoteSession은 아직 골격이다.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Callable

from core import rules
from core.protocol import Command, Event, FlightDone, Ready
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

    한 PC에서 두 사람이 번갈아 조작한다. send(cmd)는 rules.apply를 바로 부르고,
    나온 Event를 등록된 콜백에 직렬화 없이 그대로 넘긴다.

    - 시간: now를 넣지 않으면 time.monotonic()을 쓴다. 테스트는 clock을 바꿔 끼운다.
    - 핫시트에는 화면이 하나뿐이라 flight_done을 한 번만 받아도 모든 플레이어 몫으로 처리한다.
    - start(now)는 모든 플레이어의 ready를 대신 보낸다 (로비 화면이 없을 때 편의용).
    """

    def __init__(self, seed: int, level_id: int, names: list[str],
                 clock: Callable[[], float] | None = None):
        super().__init__()
        self.seed = seed
        self.level_id = level_id
        self.names = names
        # 시간 공급자. 기본은 단조 증가 시계 (시스템 시간이 바뀌어도 뒤로 가지 않음)
        self._clock = clock or time.monotonic
        self._state, events = rules.new_match(seed, level_id, names)
        self._emit(events)

    @property
    def state(self) -> GameState | None:
        """지금 게임 상태. LocalSession은 만들 때부터 상태가 있으므로 None이 되지 않는다."""
        return self._state

    def _apply(self, cmd: Command, now: float) -> None:
        """rules.apply로 상태를 바꾸고 Event를 구독자에게 넘긴다.

        상태를 먼저 바꾼 뒤 Event를 보내므로, 콜백 안에서 state를 읽으면 새 상태가 보인다.
        """
        self._state, events = rules.apply(self._state, cmd, now)
        self._emit(events)

    def send(self, cmd: Command, now: float | None = None) -> None:
        """Command를 적용한다. 결과는 on_event 콜백으로 돌아온다."""
        if now is None:
            now = self._clock()
        if isinstance(cmd, FlightDone):
            # 핫시트: 같은 화면을 보고 있으므로 모든 플레이어의 flight_done으로 본다
            for tank in self._state.tanks:
                self._apply(FlightDone(tank.id, cmd.turn_no), now)
            return
        self._apply(cmd, now)

    def start(self, now: float | None = None) -> None:
        """모든 플레이어의 ready를 보내 판을 시작한다."""
        if now is None:
            now = self._clock()
        for tank in self._state.tanks:
            self._apply(Ready(tank.id), now)

    def tick(self, now: float | None = None) -> None:
        """매 프레임 부른다. 턴 제한 시간과 비행 대기 시간을 처리한다."""
        if now is None:
            now = self._clock()
        self._state, events = rules.advance_time(self._state, now)
        self._emit(events)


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
