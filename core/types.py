"""공용 데이터 타입 계약.

모든 에이전트가 이 파일의 시그니처에만 의존한다 (02 아키텍처 · 공용 타입 계약).
이 파일을 바꾸려면 계약 에이전트의 검토가 필요하다.

규칙:
- 모든 클래스는 frozen dataclass라서 만든 뒤에 값을 바꿀 수 없다.
  상태를 바꿀 때는 dataclasses.replace로 새 객체를 만든다.
- core/는 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

# 월드 좌표 (x, y, z). y가 위쪽이다 (Ursina와 같음).
Vec3 = tuple[float, float, float]

# 수식 성분 이름
Component = Literal["x", "y", "z"]


@dataclass(frozen=True)
class LevelSpec:
    """레벨 하나의 수식 권한과 비용 한도 (03 수식 시스템 · 레벨 해금)."""

    id: int
    name: str
    funcs: frozenset[str]        # 허용 함수 이름: {"sin", "cos", ...}
    allow_pow: bool              # ** 연산 허용 여부
    allow_piecewise: bool        # a if t < 2 else b 허용 여부
    allow_z: bool                # False면 z(t)는 0으로 고정
    max_degree: int | None       # t에 대한 다항식 최고 차수 제한, None이면 제한 없음
    cost_cap: int                # 한 발의 비용 한도 (x, y, z 합)


@dataclass(frozen=True)
class FormulaError:
    """수식 검사에서 나온 오류 하나. 네트워크로도 그대로 보낸다."""

    component: Component
    code: str                    # 03장 오류 코드 표 참고 (too_long, syntax, cost_over ...)
    message: str                 # 플레이어에게 보여 줄 한국어 안내 문구
    col: int | None = None       # 입력 문자열의 위치 (알 수 있을 때만)


@dataclass(frozen=True)
class ShotSpec:
    """플레이어가 입력한 수식 그대로. 네트워크로 보내는 것도 이것뿐이다."""

    x: str
    y: str
    z: str = "0"


@dataclass(frozen=True)
class CompiledShot:
    """검사를 통과한 수식을 평가 함수로 만든 결과.

    함수 객체를 담고 있으므로 네트워크로 보내지 않는다.
    받는 쪽은 ShotSpec으로 다시 compile_shot을 부른다.
    """

    fx: Callable[[float], float]
    fy: Callable[[float], float]
    fz: Callable[[float], float]
    cost: int                    # 정규화 후 비용 합
    canonical: tuple[str, str, str]   # 정규화된 식 (HUD 표시용)


@dataclass(frozen=True)
class TankState:
    """탱크 한 대의 상태."""

    id: int
    name: str
    pos: Vec3                    # 차체 바닥 중심, 월드 좌표
    yaw: float                   # 도(degree), 0 = 월드 +x 방향, 반시계 증가
    hp: int
    fuel: float                  # 이번 턴에 남은 이동 거리 (m)
    turret: float = 0.0          # 포탑 방향 (도). 차체 정면 기준, 반시계(왼쪽) +. -180 ~ 180 (S-041)
    elev: float = 0.0            # 포신 높낮이 (도). 위 +. ELEV_MIN ~ ELEV_MAX (S-041)


# 포탄 비행이 끝난 이유 (04 궤적 시뮬레이션과 충돌 · 종료 종류)
# "obstacle"은 공중 장애물(17)에 닿음. 사용자 확인 뒤 추가 (2026-12-01, S-050)
ImpactKind = Literal["tank", "terrain", "out", "timeout", "broken", "fizzle", "obstacle"]


@dataclass(frozen=True)
class Impact:
    """포탄이 멈춘 시각과 위치."""

    kind: ImpactKind
    t: float
    pos: Vec3
    tank_id: int | None = None   # kind가 "tank"일 때 맞은 탱크 id


@dataclass(frozen=True)
class ShotResult:
    """simulate_shot의 결과. samples는 클라이언트 재생용이라 네트워크로 보내지 않는다."""

    samples: list[tuple[float, Vec3]]   # 재생용 (t, 위치)
    impact: Impact
