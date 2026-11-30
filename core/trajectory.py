"""포탄 궤적 시뮬레이션과 충돌 (04 궤적 시뮬레이션과 충돌). 담당: 에이전트 B.

지금은 계약 단계의 stub이다. 상수 값은 명세의 (추측) 값이고 B가 조정할 수 있다.
"""

from __future__ import annotations

from core.terrain import Terrain
from core.types import CompiledShot, ShotResult, TankState, Vec3

# 적응형 스텝 상수 (04 · 적응형 스텝 알고리즘)
MAX_SEG = 0.5        # 한 선분의 최대 길이 (m)
DT_INIT = 0.01       # 첫 스텝
DT_MIN = 1e-5        # 이보다 줄여도 선분이 길면 궤적이 끊긴 것으로 본다
DT_MAX = 0.05        # 스텝 상한
T_MAX = 10.0         # 최대 비행 시간
ARM_TIME = 0.3       # 이 시간 전에는 자기 탱크와 충돌하지 않음
TANK_RADIUS = 1.6    # 탱크 충돌 구 반지름 (m)
TANK_CENTER_Y = 1.0  # 충돌 구 중심 = 차체 바닥 + 1.0 m


def simulate_shot(shot: CompiledShot, muzzle: Vec3, yaw_deg: float,
                  terrain: Terrain, tanks: list[TankState], shooter_id: int) -> ShotResult:
    """포탄을 포신 끝에서 쏘아 착탄까지 시뮬레이션한다.

    stub: 에이전트 B가 구현한다.
    """
    raise NotImplementedError("에이전트 B가 구현할 예정")


def muzzle_position(tank: TankState) -> Vec3:
    """탱크의 포신 끝 월드 좌표.

    stub: 에이전트 B가 구현한다.
    """
    raise NotImplementedError("에이전트 B가 구현할 예정")
