"""장갑 판정: 도탄, 치명타, 부위 파손 (14 도탄과 부위 파손).

왜 있는가: 예전에는 탱크 충돌 구에 닿기만 하면 같은 피해가 들어가서, 레벨이 올라도
직선 한 줄로 이길 수 있었다. 이 모듈은 착탄 순간 포탄의 진행 방향(= 수식의 접선)과
장갑 면이 이루는 각도, 맞은 부위로 결과를 바꿔서 복잡한 곡선을 쓸 이유를 만든다.

맞았는지는 여전히 trajectory의 충돌 구가 정한다. 여기서는 구에 닿은 뒤
"어느 부위의 어느 면에 몇 도로" 맞았는지만 정한다. 고양이 모형은 둥글어서 면이 애매하므로
판정용으로 단순한 상자 다섯 개(ARMOR_BOXES)를 따로 둔다. 그래픽도 이 상자에 맞춰 장갑 면을 칠한다.

좌표: 탱크 기준 (f, u, r) = (정면, 위, 오른쪽), 차체 바닥 중심이 원점.
수식 좌표 (x = 정면, y = 위, z = 오른쪽)와 같은 방향이다.

결정성: 난수를 쓰지 않는다. 같은 입력이면 호스트, 클라이언트, 로컬 어디서나 같은 결과다.
core/ 규칙대로 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from core.types import TankState, Vec3

# ---------------------------------------------------------------------------
# 수치 (14 · 추측 값, 플레이 테스트로 조정)
# ---------------------------------------------------------------------------

ARMOR_MIN_LEVEL = 3          # 이 레벨부터 장갑 판정을 켠다 (레벨 1, 2는 예전 판정)
RICOCHET_DEG = 70.0          # 입사각이 이보다 크면 도탄
RICOCHET_MULTIPLIER = 0.2    # 도탄 피해 배율 (50 × 0.2 = 10). 0이면 허탈해서 줄이기만 한다 (S-044)
ARMOR_HIT_DAMAGE = 50        # 직접 맞은 탱크의 기본 피해 (배율을 곱한다)
GLACIS_SLOPE_DEG = 75.0      # 차체 정면 경사 장갑: 수직에서 뒤로 눕힌 각도
BARREL_CAP_RATIO = 0.75      # 포신 파손: 다음 턴 비용 한도 배율 (내림). 22 → 16, 소수 한 자리 포물선까지만
REPAIR_KITS = 1              # 판 시작 때 수리 키트 수 (R). 더 쓰려면 맵에 떨어지는 수리 아이템을 주워야 한다
REPAIR_MAX = 2               # 수리 키트를 이보다 많이 들 수 없다 (가득이면 수리 아이템을 줍지 않음)
REPAIR_FUEL = 5.0            # 수리하는 턴에 쓰는 연료 (m). 턴 연료 15 중 일부만 쓴다
AUTO_REPAIR_TURNS = 2        # 부서진 부위가 이만큼의 자기 턴 동안 발목을 잡은 뒤 저절로 고쳐진다
BACKTRACK = 1.5              # 착탄점에서 광선을 쏘기 전에 뒤로 물러나는 거리 (m)
RAY_LENGTH = 6.0             # 광선 길이 (m). 충돌 구 지름(3.2)보다 넉넉히

# 면 이름: 축 번호(0 = f, 1 = u, 2 = r)와 부호
FACE_NAMES: dict[tuple[int, int], str] = {
    (0, 1): "front", (0, -1): "rear",
    (1, 1): "top", (1, -1): "bottom",
    (2, 1): "right", (2, -1): "left",
}

# 부위별 면 배율. 없는 면은 1.0
FACE_MULTIPLIER: dict[str, dict[str, float]] = {
    "turret": {"front": 0.5, "rear": 1.5, "top": 1.5},
    "hull": {"front": 0.75, "rear": 1.5, "top": 1.5},
}
PART_MULTIPLIER: dict[str, float] = {"tracks": 0.75, "barrel": 0.5}   # 면과 상관없는 배율

# 치명타가 되는 (부위, 면): 장갑이 얇은 뒷면과 윗면
CRIT_FACES = frozenset({("turret", "rear"), ("turret", "top"), ("hull", "rear"), ("hull", "top")})

# 부위 → 다음 턴 효과 이름. 차체는 효과 없음
PART_MODULE: dict[str, str] = {"tracks": "tracks", "barrel": "barrel", "turret": "turret"}

# 효과를 보여 줄 순서
MODULE_ORDER = ("tracks", "barrel", "turret")

PART_LABEL = {"hull": "차체", "turret": "포탑", "barrel": "포신", "tracks": "궤도"}
FACE_LABEL = {"front": "정면", "rear": "뒷면", "left": "옆면", "right": "옆면", "top": "윗면", "bottom": "밑면"}
MODULE_LABEL = {"tracks": "궤도 파손", "barrel": "포신 파손", "turret": "조준경 파손"}


@dataclass(frozen=True)
class ArmorBox:
    """판정용 상자 하나. lo, hi는 탱크 기준 (f, u, r) 좌표의 최소, 최대 모서리."""

    part: str
    lo: Vec3
    hi: Vec3


# 판정 상자 (14 · 3절 표). 같은 거리에서 동시에 닿으면 이 순서가 먼저다.
ARMOR_BOXES: tuple[ArmorBox, ...] = (
    ArmorBox("barrel", (1.0, 1.55, -0.25), (2.6, 2.05, 0.25)),
    ArmorBox("turret", (-1.0, 1.3, -1.05), (1.1, 2.7, 1.05)),
    ArmorBox("tracks", (-1.6, 0.0, -1.5), (1.6, 0.95, -0.95)),
    ArmorBox("tracks", (-1.6, 0.0, 0.95), (1.6, 0.95, 1.5)),
    ArmorBox("hull", (-1.5, 0.3, -0.95), (1.5, 1.3, 0.95)),
)


@dataclass(frozen=True)
class ArmorHit:
    """장갑 판정 결과 하나. ShotFired.armor로 네트워크에 실린다."""

    part: str              # "hull" | "turret" | "barrel" | "tracks"
    face: str              # "front" | "rear" | "left" | "right" | "top" | "bottom"
    angle: float           # 입사각 (도). 0이면 면에 수직으로 꽂힘
    ricochet: bool         # 도탄 (피해, 폭발, 부위 파손 없음)
    crit: bool             # 치명타 (뒷면, 윗면)
    module: str            # 다음 턴 효과: "" | "tracks" | "barrel" | "turret"
    multiplier: float      # 피해 배율 (도탄이면 0)
    point: Vec3            # 장갑 착탄점, 월드 좌표 (불꽃 위치)
    normal: Vec3           # 면 법선, 월드 좌표 (튕겨 나가는 방향 계산용)


# ---------------------------------------------------------------------------
# 좌표 변환
# ---------------------------------------------------------------------------


def _axes(yaw_deg: float) -> tuple[Vec3, Vec3]:
    """탱크의 (정면, 오른쪽) 월드 단위 벡터. trajectory.basis와 같은 방향 (위는 (0, 1, 0))."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return (c, 0.0, s), (s, 0.0, -c)


def to_local(tank: TankState, p: Vec3) -> Vec3:
    """월드 점 → 탱크 기준 (f, u, r)."""
    fw, rg = _axes(tank.yaw)
    d = (p[0] - tank.pos[0], p[1] - tank.pos[1], p[2] - tank.pos[2])
    return (d[0] * fw[0] + d[2] * fw[2], d[1], d[0] * rg[0] + d[2] * rg[2])


def dir_to_local(tank: TankState, v: Vec3) -> Vec3:
    """월드 방향 → 탱크 기준 방향 (평행 이동 없음)."""
    fw, rg = _axes(tank.yaw)
    return (v[0] * fw[0] + v[2] * fw[2], v[1], v[0] * rg[0] + v[2] * rg[2])


def to_world(tank: TankState, p: Vec3) -> Vec3:
    """탱크 기준 (f, u, r) 점 → 월드 점."""
    fw, rg = _axes(tank.yaw)
    f, u, r = p
    return (tank.pos[0] + f * fw[0] + r * rg[0], tank.pos[1] + u, tank.pos[2] + f * fw[2] + r * rg[2])


def dir_to_world(tank: TankState, v: Vec3) -> Vec3:
    """탱크 기준 방향 → 월드 방향."""
    fw, rg = _axes(tank.yaw)
    f, u, r = v
    return (f * fw[0] + r * rg[0], u, f * fw[2] + r * rg[2])


def _unit(v: Vec3) -> Vec3 | None:
    """단위 벡터. 길이가 0에 가깝거나 실수가 아니면 None."""
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if not math.isfinite(n) or n < 1e-12:
        return None
    return (v[0] / n, v[1] / n, v[2] / n)


# ---------------------------------------------------------------------------
# 판정
# ---------------------------------------------------------------------------


def enabled(level_id: int) -> bool:
    """이 레벨에서 장갑 판정을 쓰는지."""
    return level_id >= ARMOR_MIN_LEVEL


def face_normal(part: str, face: str) -> Vec3:
    """탱크 기준 면 법선. 차체 정면만 경사 장갑이라 위로 눕은 법선이다."""
    if part == "hull" and face == "front":
        a = math.radians(GLACIS_SLOPE_DEG)
        return (math.cos(a), math.sin(a), 0.0)
    for (axis, sign), name in FACE_NAMES.items():
        if name == face:
            n = [0.0, 0.0, 0.0]
            n[axis] = float(sign)
            return (n[0], n[1], n[2])
    raise ValueError(f"모르는 면: {face}")


def _ray_box(o: Vec3, d: Vec3, box: ArmorBox) -> tuple[float, int, int] | None:
    """광선 o + s·d (s ≥ 0)가 상자에 들어가는 거리 s와 들어간 면 (축, 부호). 안 닿으면 None.

    슬랩 판정: 축마다 두 평면 사이에 있는 s 구간을 구해 겹치는 구간의 시작이 들어가는 거리다.
    시작점이 이미 상자 안이면(들어가는 면이 없음) None으로 본다.
    """
    s_in, s_out = -math.inf, math.inf
    enter_axis, enter_sign = -1, 0
    for k in range(3):
        if abs(d[k]) < 1e-12:
            # 이 축과 평행: 두 평면 사이에 있어야 한다
            if o[k] < box.lo[k] or o[k] > box.hi[k]:
                return None
            continue
        a = (box.lo[k] - o[k]) / d[k]
        b = (box.hi[k] - o[k]) / d[k]
        # d가 +면 lo 평면(-면)으로 들어가고, -면 hi 평면(+면)으로 들어간다
        near, sign = (a, -1) if d[k] > 0 else (b, 1)
        far = b if d[k] > 0 else a
        if near > s_in:
            s_in, enter_axis, enter_sign = near, k, sign
        s_out = min(s_out, far)
    if s_in > s_out or s_out < 0 or s_in < 0 or enter_axis < 0:
        return None
    return s_in, enter_axis, enter_sign


def resolve(tank: TankState, impact_pos: Vec3, direction: Vec3) -> ArmorHit:
    """구에 닿은 포탄이 어느 부위의 어느 면에 몇 도로 맞았는지 정한다 (14 · 3~6절).

    direction: 착탄 순간 포탄의 진행 방향 (월드, 길이 상관없음). 수식의 접선이다.
    어느 상자에도 안 닿으면 구 가장자리를 스친 것으로 보고 도탄 처리한다.
    """
    v = _unit(direction)
    if v is None:
        v = (0.0, -1.0, 0.0)    # 방향을 모르면 위에서 떨어진 것으로 (수치 실패 대비)
    d = dir_to_local(tank, v)
    p = to_local(tank, impact_pos)
    origin = (p[0] - d[0] * BACKTRACK, p[1] - d[1] * BACKTRACK, p[2] - d[2] * BACKTRACK)

    best: tuple[float, ArmorBox, int, int] | None = None
    for box in ARMOR_BOXES:
        hit = _ray_box(origin, d, box)
        if hit is None or hit[0] > RAY_LENGTH:
            continue
        if best is None or hit[0] < best[0]:
            best = (hit[0], box, hit[1], hit[2])

    if best is None:
        # 스침: 상자에 닿지 않았다. 착탄점과 가장 가까운 면 방향을 법선으로 삼아 도탄 처리
        n_world = _unit((impact_pos[0] - tank.pos[0], 0.0, impact_pos[2] - tank.pos[2])) or (0.0, 1.0, 0.0)
        return ArmorHit("hull", "left", 90.0, True, False, "", 0.0, impact_pos, n_world)

    s, box, axis, sign = best
    face = FACE_NAMES[(axis, sign)]
    point_local = (origin[0] + d[0] * s, origin[1] + d[1] * s, origin[2] + d[2] * s)
    n = face_normal(box.part, face)
    # 입사각: 포탄이 온 방향(-d)과 법선 사이. 0도 = 수직
    cos_t = -(d[0] * n[0] + d[1] * n[1] + d[2] * n[2])
    angle = math.degrees(math.acos(max(-1.0, min(1.0, cos_t))))
    ricochet = box.part != "barrel" and angle > RICOCHET_DEG
    if ricochet:
        mult, crit, module = RICOCHET_MULTIPLIER, False, ""
    else:
        mult = PART_MULTIPLIER.get(box.part, FACE_MULTIPLIER.get(box.part, {}).get(face, 1.0))
        crit = (box.part, face) in CRIT_FACES
        module = PART_MODULE.get(box.part, "")
    return ArmorHit(
        part=box.part, face=face, angle=round(angle, 2), ricochet=ricochet, crit=crit, module=module,
        multiplier=mult, point=to_world(tank, point_local), normal=dir_to_world(tank, n),
    )


def hit_damage(hit: ArmorHit) -> int:
    """직접 맞은 탱크의 피해. 도탄이면 배율 0.2라 크게 줄어든다 (S-044)."""
    return round(ARMOR_HIT_DAMAGE * hit.multiplier)


def damaged_cost_cap(cap: int) -> int:
    """포신 파손 때의 비용 한도 (내림, 최소 1)."""
    return max(1, math.floor(cap * BARREL_CAP_RATIO))


def ricochet_direction(direction: Vec3, normal: Vec3) -> Vec3:
    """도탄된 포탄이 튕겨 나가는 방향 (연출용). 거울 반사 r = d - 2(d·n)n."""
    d = _unit(direction) or (0.0, -1.0, 0.0)
    n = _unit(normal) or (0.0, 1.0, 0.0)
    k = 2.0 * (d[0] * n[0] + d[1] * n[1] + d[2] * n[2])
    return (d[0] - k * n[0], d[1] - k * n[1], d[2] - k * n[2])


def sorted_modules(mods) -> tuple[str, ...]:
    """효과 이름을 정해진 순서로 (중복 없이)."""
    s = set(mods)
    return tuple(m for m in MODULE_ORDER if m in s)


# ---------------------------------------------------------------------------
# 안내 문구 (HUD)
# ---------------------------------------------------------------------------


def hit_message(hit: ArmorHit, name: str | None = None) -> str:
    """착탄 안내 한 줄. 예: "치명타! 고양이 포탑 윗면 ×1.5", "도탄! 입사각 76°"."""
    who = f"{name} " if name else ""
    if hit.ricochet:
        return f"도탄! {who}{PART_LABEL.get(hit.part, hit.part)} {FACE_LABEL.get(hit.face, hit.face)} · 입사각 {hit.angle:.0f}° ×{hit.multiplier:g}"
    where = PART_LABEL.get(hit.part, hit.part)
    if hit.part not in PART_MULTIPLIER:
        where += " " + FACE_LABEL.get(hit.face, hit.face)
    head = "치명타! " if hit.crit else "명중! "
    text = f"{head}{who}{where} ×{hit.multiplier:g}"
    if hit.module:
        text += " · " + MODULE_LABEL[hit.module]
    return text


MODULE_DEBUFF = {"tracks": "이동 불가", "barrel": "비용 한도 ↓", "turret": "미리보기 없음"}


def effects_message(effects, cost_cap: int | None = None, kits: int | None = None) -> str:
    """내 턴 시작 때의 부위 파손 안내. 효과가 없으면 빈 문자열. kits를 주면 수리 키 안내를 붙인다."""
    parts = []
    for m in sorted_modules(effects):
        if m == "tracks":
            parts.append("궤도 파손: 이동 불가")
        elif m == "barrel":
            cap = f" {damaged_cost_cap(cost_cap)}" if cost_cap else ""
            parts.append(f"포신 파손: 비용 한도{cap}")
        elif m == "turret":
            parts.append("조준경 파손: 미리보기 없음")
    if parts and kits is not None:
        parts.append(f"R 수리 (키트 {kits})" if kits > 0 else "수리 키트 없음")
    return " · ".join(parts)


def status_line(modules, kits: int) -> str:
    """HUD에 계속 띄울 내 탱크 상태 한 줄. 예: "파손: 궤도(이동 불가) · 수리 키트 2"."""
    mods = sorted_modules(modules)
    if not mods:
        return ""
    names = ", ".join(f"{MODULE_LABEL[m][:-3]}({MODULE_DEBUFF[m]})" for m in mods)
    return f"파손: {names} · R 수리 키트 {kits}"


def repair_message(repaired, reason: str, name: str | None = None) -> str:
    """수리 안내. reason은 "repair"(R 키트) 또는 "auto"(시간이 지나 저절로)."""
    labels = ", ".join(MODULE_LABEL[m][:-3] for m in sorted_modules(repaired))
    who = f"{name} " if name else ""
    how = "수리 키트로" if reason == "repair" else "응급 수리로"
    return f"{who}{labels} {how} 고쳤습니다"
