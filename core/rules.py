"""게임 규칙과 상태 (05 게임 규칙과 상태). 담당: 에이전트 C.

게임 상태는 apply(state, command, now) 하나로만 바뀐다. 이 함수는 시간이나 난수를 직접
읽지 않으므로 같은 Command 순서를 넣으면 로컬이든 호스트든 같은 판이 나온다.

지금은 계약 단계의 stub이다. GameState와 함수 시그니처만 고정한다.
Command와 Event 데이터클래스는 core/protocol.py에 있다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.protocol import Command, Event
from core.types import TankState

# 수치 (05 · 수치, 모두 추측 값이라 C가 조정할 수 있다)
MAX_HP = 100
FUEL_PER_TURN = 15.0        # 턴당 이동 연료 (m)
MOVE_SPEED = 5.0            # m/s
TURN_SPEED = 60.0           # 도/s
MAX_SLOPE_DEG = 35.0        # 이보다 가파른 곳은 못 올라감
TURN_TIME_LIMIT = 60.0      # 턴 제한 시간 (초)
DIRECT_DAMAGE = 40          # 직격 피해
SPLASH_RADIUS = 5.0         # 범위 피해 반경 (m)
SPLASH_MAX = 30             # 범위 피해 최대치: round(30 * (1 - d / 5))
MAX_DRIVE_DT = 0.1          # drive 한 번의 dt 상한 (초)
FLIGHT_GRACE = 2.0          # 착탄 시각 + 이 시간이 지나면 flight_done을 기다리지 않고 넘김

Phase = Literal["lobby", "aim", "flying", "over"]


@dataclass(frozen=True)
class GameState:
    """한 판의 전체 상태. 지형은 seed로 다시 만들 수 있으므로 넣지 않는다."""

    seed: int
    level_id: int
    tanks: tuple[TankState, ...]
    turn_player: int             # 지금 차례인 탱크 id
    turn_no: int                 # 1부터 증가
    phase: Phase
    winner: int | None = None


def new_match(seed: int, level_id: int, names: list[str]) -> tuple[GameState, list[Event]]:
    """새 판을 만든다. 탱크 시작 위치는 seed로 정하고 지형에 붙인다. phase는 lobby.

    stub: 에이전트 C가 구현한다.
    """
    raise NotImplementedError("에이전트 C가 구현할 예정")


def apply(state: GameState, cmd: Command, now: float) -> tuple[GameState, list[Event]]:
    """Command 하나를 적용해 (새 상태, 발생한 Event 목록)을 돌려준다.

    now는 제한 시간 판정에만 쓰고 호출하는 쪽(LocalSession, 호스트)이 넣어 준다.
    stub: 에이전트 C가 구현한다.
    """
    raise NotImplementedError("에이전트 C가 구현할 예정")
