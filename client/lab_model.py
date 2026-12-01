"""슬라이더 연습장 계산 (09 게임성 제안 · 함수 도감과 연습장, S-047). 담당: 클라이언트.

Ursina 없이 돌아가는 순수 계산만 둔다 (테스트하기 쉽게).

- 레벨마다 계수가 a, b, c, d로 비어 있는 식 틀(LabSpec)이 하나씩 있다.
- 슬라이더 값을 식 문자열에 숫자로 넣고(fill) 대전과 같은 compile_shot, simulate_shot으로 궤적을 구한다.
  새 코어 코드는 없다. 대전과 같은 검사기를 쓰므로 연습장에서 통과한 식은 대전에서도 같은 모양으로 날아간다.
- 비용 한도는 끄고 계산한다 (연습장은 비용 제한 없이 쏴 본다). 대신 대전 한도를 넘는지 알려 준다.
- 평평한 땅에 내 탱크와 과녁 탱크 한 대를 세워 착탄 위치와 명중 여부를 알려 준다.
- 스케일 체험: 고른 계수 하나를 0.5배, 2배 한 궤적을 함께 구해 겹쳐 그린다.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from core import formula, trajectory
from core.levels import get_level
from core.terrain import Terrain
from core.types import ShotSpec, TankState

# 연습장 땅: 언덕 없는 평지 (hill_scale 0이면 높이가 모두 0)
FIELD_SIZE = 240.0                    # 지도 한 변 (m). 2배 궤적도 멀리까지 보이게 대전 지도(120)보다 넓다
SHOOTER_X = -FIELD_SIZE / 2 + 20.0    # 내 탱크 x (지도 왼쪽 끝에서 20 m 안쪽, 정면 +x)
TARGET_MIN, TARGET_MAX, TARGET_STEP = 20, 120, 5   # 과녁까지 거리 범위 (m)
TARGET_DEFAULT = 50
SCALES = (0.5, 2.0)                   # 겹쳐 보기 배율 (1배는 지금 궤적)
NO_CAP = 10 ** 6                      # 비용 한도를 사실상 끄는 값


@dataclass(frozen=True)
class Param:
    """슬라이더 하나: 계수 이름, 범위, 눈금, 처음 값, 설명."""

    key: str          # 식 틀 안의 이름 ({a} 자리)
    lo: float
    hi: float
    step: float
    default: float
    desc: str         # 슬라이더 옆 설명 ("앞으로 빠르기")


@dataclass(frozen=True)
class LabSpec:
    """레벨 하나의 연습 식 틀. comps의 {a}, {b} 자리에 슬라이더 값이 들어간다."""

    level: int
    comps: dict[str, str]          # 성분 → 식 틀 (z가 없으면 0)
    params: tuple[Param, ...]
    focus: str                     # 겹쳐 보기 처음에 고를 계수
    tip: str                       # 무엇을 해 보면 좋은지 한 줄


# 레벨마다 그 레벨에서 새로 열리는 것을 만져 보게 한다. 모든 식 틀은 그 레벨 검사를 통과한다 (테스트로 확인)
LABS: tuple[LabSpec, ...] = (
    LabSpec(1, {"x": "{a}*t", "y": "{b}*t"},
            (Param("a", 5, 60, 1, 40, "앞으로 빠르기"),
             Param("b", -4, 10, 0.5, -1, "위로 빠르기 (기울기)")),
            "b", "b를 줄여 포탄을 과녁 높이로 눕혀 보세요. 직선은 기울기가 곧 각도입니다."),
    LabSpec(2, {"x": "{a}*t", "y": "{b}*t - {c}*t**2"},
            (Param("a", 5, 40, 1, 20, "앞으로 빠르기"),
             Param("b", 0, 30, 0.5, 15, "처음 위로 빠르기"),
             Param("c", 0, 10, 0.5, 5, "떨어지는 힘 (중력)")),
            "c", "c를 2배로 하면 꼭대기가 반으로 낮아지고 더 일찍 떨어집니다."),
    LabSpec(3, {"x": "{a}*t", "y": "{b}*sin({c}*t)"},
            (Param("a", 5, 40, 1, 15, "앞으로 빠르기"),
             Param("b", 0, 20, 0.5, 10, "출렁임 크기 (진폭)"),
             Param("c", 0.1, 3, 0.1, 1, "출렁임 빠르기 (진동수)")),
            "c", "c를 2배로 하면 물결이 두 배 빨리 돌아와 절반 거리에서 떨어집니다. b는 물결 높이입니다."),
    LabSpec(4, {"x": "{a}*t", "y": "{b}*t - 5*t**2", "z": "{c}*sin({d}*t)"},
            (Param("a", 5, 40, 1, 18, "앞으로 빠르기"),
             Param("b", 0, 30, 0.5, 14, "처음 위로 빠르기"),
             Param("c", -15, 15, 0.5, 6, "옆으로 휘는 폭"),
             Param("d", 0, 3, 0.1, 0.8, "옆으로 휘는 빠르기")),
            "c", "위에서 본 그림을 보세요. c가 음수면 왼쪽, 양수면 오른쪽으로 휩니다."),
    LabSpec(5, {"x": "{a}*t", "y": "{b}*t if t < {c} else {b}*{c} - {d}*(t - {c})"},
            (Param("a", 5, 40, 1, 18, "앞으로 빠르기"),
             Param("b", 0, 20, 0.5, 8, "올라가는 빠르기"),
             Param("c", 0.5, 5, 0.5, 2, "꺾는 순간 (초)"),
             Param("d", 0, 40, 1, 20, "꺾은 뒤 내리꽂는 빠르기")),
            "c", "c초까지 올라가다가 그 순간 꺾어 내리꽂습니다. 언덕 뒤 상대를 노릴 때 씁니다."),
)
assert [lab.level for lab in LABS] == [1, 2, 3, 4, 5]


def lab_for(level: int) -> LabSpec:
    """레벨 번호 → 연습 식 틀. 범위 밖이면 가까운 레벨."""
    return LABS[max(1, min(len(LABS), int(level))) - 1]


def defaults(lab: LabSpec) -> dict[str, float]:
    """슬라이더 처음 값."""
    return {p.key: p.default for p in lab.params}


def snap(p: Param, v: float) -> float:
    """슬라이더 값을 범위 안 눈금에 맞춘다 (눈금이 0.1이면 소수 한 자리)."""
    v = max(p.lo, min(p.hi, float(v)))
    k = round((v - p.lo) / p.step)
    out = p.lo + k * p.step
    return round(min(p.hi, out), 6)


def num(v: float) -> str:
    """식에 넣을 숫자 글자. 정수면 '20', 아니면 '12.5'. 음수는 괄호로 감싸 'b - (-3)'처럼 안전하게."""
    v = round(float(v), 3)
    s = str(int(v)) if v == int(v) else f"{v:g}"
    return f"({s})" if v < 0 else s


def fill(lab: LabSpec, values: dict[str, float]) -> ShotSpec:
    """식 틀에 값을 넣은 ShotSpec. 빠진 값은 처음 값."""
    vals = {**defaults(lab), **values}
    text = {k: num(v) for k, v in vals.items()}
    comps = {c: s.format(**text) for c, s in lab.comps.items()}
    return ShotSpec(comps.get("x", "0"), comps.get("y", "0"), comps.get("z", "0"))


def template_lines(lab: LabSpec) -> list[str]:
    """화면에 보여 줄 식 틀 ('y = b*t - c*t**2')."""
    return [f"{c} = {s.format(**{p.key: p.key for p in lab.params})}" for c, s in lab.comps.items()]


def scaled(values: dict[str, float], key: str, factor: float) -> dict[str, float]:
    """계수 하나만 factor배 한 값 (슬라이더 범위를 넘어도 그대로 둔다)."""
    return {**values, key: values[key] * factor}


@dataclass(frozen=True)
class LabShot:
    """연습 한 발의 결과."""

    spec: ShotSpec
    ok: bool                                  # 식이 검사를 통과했는가
    error: str                                # 통과 못 했을 때 첫 오류 문구
    cost: int                                 # 비용 합 (통과했을 때)
    cap: int                                  # 이 레벨의 대전 비용 한도
    points: list[tuple[float, float, float]]  # (앞으로 거리, 높이, 옆으로) m. 내 포신 끝 아래 땅이 (0, 0, 0)
    impact: str                               # 착탄 종류 (core.types.ImpactKind)
    hit: bool                                 # 과녁을 맞혔는가
    land: tuple[float, float, float] | None   # 멈춘 지점 (points와 같은 좌표)


def _field() -> Terrain:
    """평평한 연습장 땅 (한 번 만들어 재사용)."""
    global _FIELD
    if _FIELD is None:
        _FIELD = Terrain(0, size=FIELD_SIZE, resolution=61, hill_scale=0.0)
    return _FIELD


_FIELD: Terrain | None = None


def tanks_for(target_dist: float) -> list[TankState]:
    """내 탱크(0번, +x를 바라봄)와 target_dist m 앞의 과녁 탱크(1번)."""
    me = TankState(id=0, name="나", pos=(SHOOTER_X, 0.0, 0.0), yaw=0.0, hp=100, fuel=0.0)
    target = TankState(id=1, name="과녁", pos=(SHOOTER_X + float(target_dist), 0.0, 0.0), yaw=180.0, hp=100, fuel=0.0)
    return [me, target]


def shoot(level: int, spec: ShotSpec, target_dist: float = TARGET_DEFAULT) -> LabShot:
    """대전과 같은 검사기와 시뮬로 한 발을 쏜다. 비용 한도만 끈다."""
    real = get_level(level)
    free = dataclasses.replace(real, cost_cap=NO_CAP)
    compiled = formula.compile_shot(spec, free)
    if isinstance(compiled, list):
        first = compiled[0] if compiled else None
        msg = f"{first.component}: {first.message}" if first is not None else "식을 쓸 수 없습니다"
        return LabShot(spec, False, msg, 0, real.cost_cap, [], "fizzle", False, None)
    tanks = tanks_for(target_dist)
    me = tanks[0]
    muzzle = trajectory.muzzle_position(me)
    res = trajectory.simulate_shot(compiled, muzzle, trajectory.aim_yaw(me), _field(), tanks, me.id)
    # 월드 좌표 → (앞으로, 높이, 옆으로). 내 탱크는 +x를 보므로 앞 = x, 오른쪽 = z (trajectory.basis 참고)
    # 수식 z의 + 방향(오른쪽)은 trajectory.basis의 오른쪽 벡터라서 +x를 볼 때 월드 -z 쪽이다
    ox, oz = me.pos[0], me.pos[2]
    _, (rx, _, rz) = trajectory.basis(me.yaw)

    def local(p) -> tuple[float, float, float]:
        return (p[0] - ox, p[1], (p[0] - ox) * rx + (p[2] - oz) * rz)

    pts = [local(p) for _, p in res.samples]
    imp = res.impact
    land = local(imp.pos)
    hit = imp.kind == "tank" and imp.tank_id == 1
    return LabShot(spec, True, "", compiled.cost, real.cost_cap, pts, imp.kind, hit, land)


IMPACT_TEXT = {
    "terrain": "땅에 떨어짐", "out": "지도 밖으로 나감", "timeout": "10초 동안 아무것도 안 맞음 (공중 폭발)",
    "broken": "궤적이 끊김 (구간 함수가 갑자기 뜀)", "fizzle": "계산할 수 없는 식", "tank": "탱크에 맞음",
}


def result_line(shot: LabShot, target_dist: float) -> str:
    """착탄 안내 한 줄."""
    if not shot.ok:
        return f"쏠 수 없음 · {shot.error}"
    if shot.hit:
        return f"과녁 명중! ({target_dist:g} m 앞)"
    what = IMPACT_TEXT.get(shot.impact, shot.impact)
    if shot.land is None or shot.impact in ("fizzle",):
        return what
    fwd, _, side = shot.land
    miss = fwd - target_dist
    where = f"과녁보다 {abs(miss):.1f} m {'뒤' if miss > 0 else '앞'}"
    if abs(side) >= 0.5:
        where += f", 옆으로 {abs(side):.1f} m {'오른쪽' if side > 0 else '왼쪽'}"
    return f"{what} · {where}"


def short_result(shot: LabShot, target_dist: float) -> str:
    """겹쳐 보기 범례용 짧은 착탄 안내 ('명중', '5.0 m 뒤, 오른쪽 2.2 m', '공중 폭발')."""
    if not shot.ok or shot.impact == "fizzle":
        return "쏠 수 없음"
    if shot.hit:
        return "명중"
    if shot.impact == "timeout":
        return "공중 폭발"
    if shot.impact == "tank":
        return "내 탱크에 맞음"
    fwd, _, side = shot.land
    miss = fwd - target_dist
    out = f"{abs(miss):.1f} m {'뒤' if miss > 0 else '앞'}"
    if abs(side) >= 0.5:
        out += f", {'오른쪽' if side > 0 else '왼쪽'} {abs(side):.1f} m"
    return out


def cost_line(shot: LabShot) -> str:
    """비용 안내 한 줄. 연습장은 한도 없이 쏘지만 대전에서 쓸 수 있는지 알려 준다."""
    if not shot.ok:
        return ""
    if shot.cost > shot.cap:
        return f"비용 {shot.cost} · 대전 한도 {shot.cap}을 넘음 (연습장에서는 그냥 쏩니다)"
    return f"비용 {shot.cost} / 대전 한도 {shot.cap} · 대전에서도 쓸 수 있는 식"


@dataclass(frozen=True)
class Bounds:
    """그래프 두 장의 축 범위 (m). 앞으로 거리 축은 둘이 같다."""

    fwd: tuple[float, float]
    up: tuple[float, float]
    side: float                 # 위에서 본 그림의 옆 축은 -side ~ +side


def bounds(shots: list[LabShot], target_dist: float) -> Bounds:
    """여러 궤적이 다 들어가는 축 범위. 너무 자주 흔들리지 않게 10 m 단위로 올린다."""
    pts = [p for s in shots for p in s.points]
    far = max([target_dist + 10] + [p[0] for p in pts])
    high = max([10.0] + [p[1] for p in pts])
    # 땅에 꽂힌 마지막 점은 땅보다 조금 아래라서 1 m까지는 무시한다
    low = min([0.0] + [p[1] for p in pts if p[1] < -1.0])
    wide = max([8.0] + [abs(p[2]) for p in pts])

    def up10(v: float) -> float:
        return float(-(-v // 10) * 10)

    return Bounds((0.0, min(FIELD_SIZE, up10(far))), (-up10(-low) if low < 0 else 0.0, up10(high * 1.1)),
                  up10(wide * 1.1))
