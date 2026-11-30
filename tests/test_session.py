"""session 테스트. 담당: 에이전트 C.

테스트 항목은 08 테스트와 일정 · 테스트 계획을 따른다.
LocalSession이 rules.apply를 부르고 Event를 구독자에게 순서대로 넘기는지 본다.
수식과 궤적은 test_rules의 가짜 구현을 같이 쓴다.
"""

from __future__ import annotations

import pytest

from core import rules
from core.protocol import Fire, FlightDone, MatchOver, MatchStart, Ready, ShotFired, Turn
from core.types import ShotSpec
from session import LocalSession, Session
from tests.test_rules import fake_core  # noqa: F401  (autouse 픽스처를 이 파일에도 적용)


class FakeClock:
    """테스트가 직접 움직이는 시계."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def session(clock):
    """이벤트를 모으는 LocalSession."""
    s = LocalSession(seed=42, level_id=1, names=["A", "B"], clock=clock)
    s.events = []
    s.on_event(s.events.append)
    return s


def test_is_session(session):
    assert isinstance(session, Session)
    assert session.state.phase == "lobby"


def test_start_emits_match_start_and_turn(session):
    session.start()
    assert [type(e) for e in session.events] == [MatchStart, Turn]
    assert session.state.phase == "aim"


def test_ready_one_by_one(session):
    session.send(Ready(0))
    assert session.events == []
    session.send(Ready(1))
    assert isinstance(session.events[0], MatchStart)


def test_handlers_called_in_order_and_see_new_state(session):
    seen = []
    session.on_event(lambda e: seen.append((e.type, session.state.phase)))
    session.start()
    # 콜백이 불릴 때는 이미 새 상태가 들어가 있다
    assert seen == [("match_start", "aim"), ("turn", "aim")]


def test_single_flight_done_counts_for_everyone(session, clock):
    session.start()
    session.send(Fire(0, ShotSpec("out", "0"), 1))
    assert isinstance(session.events[-1], ShotFired) and session.state.phase == "flying"
    clock.now = 4
    session.send(FlightDone(0, 1))     # 핫시트는 한 번이면 충분
    assert session.state.phase == "aim" and session.state.turn_player == 1
    assert session.events[-1] == Turn(1, 2, rules.TURN_TIME_LIMIT)


def test_tick_handles_turn_timeout(session, clock):
    session.start()
    clock.now = rules.TURN_TIME_LIMIT - 1
    session.tick()
    assert session.state.turn_player == 0
    clock.now = rules.TURN_TIME_LIMIT
    session.tick()
    assert session.state.turn_player == 1 and isinstance(session.events[-1], Turn)


def test_explicit_now_overrides_clock(session, clock):
    clock.now = 1000.0
    session.start(now=0)
    session.tick(now=rules.TURN_TIME_LIMIT)
    assert session.state.turn_player == 1


def test_hotseat_match_through_session(session, clock):
    session.start()
    for turn_no in (1, 3):
        assert session.state.turn_player == 0
        clock.now += 1
        session.send(Fire(0, ShotSpec("hit:1", "0"), turn_no))
        clock.now += 3
        session.send(FlightDone(0, turn_no))
        if session.state.phase == "over":
            break
        # B는 지도 밖으로 빗나감
        clock.now += 1
        session.send(Fire(1, ShotSpec("out", "0"), turn_no + 1))
        clock.now += 4
        session.send(FlightDone(1, turn_no + 1))
    assert session.state.phase == "over" and session.state.winner == 0
    assert session.events[-1] == MatchOver(0, 0, (1, 2))   # S-032
