"""공중 장애물과 링 (17 공중 장애물과 궤적 보상, 09 게임성 제안 1절).

왜 있는가: 곡선 보너스(16)와 장갑 판정(14)은 "복잡하게 쏘면 이득"이라는 유도(보상)다.
보상만 있으면 직선이 여전히 가장 쉬운 정답이라 무시될 수 있다. 그래서 두 탱크 사이 공중에
장애물을 놓아 "곡선이 필요한 상황"을 만든다 (강제). 링은 반대로 지나가면 보상을 주는 표적이다.

장애물 종류 (해금 레벨은 09 제안표 그대로):

    wall     떠 있는 벽 (레벨 2~)    두 탱크 사이 공중의 판. 직선을 막는다
    ceiling  천장 판 (레벨 3~)       일정 높이 위의 수평 판. 높은 포물선을 막는다
    pillar   굵은 기둥 (레벨 4~)     땅에서 높이 솟은 기둥. 수직 평면 안의 모든 곡선을 막는다 → z로 돌아가야 함
    shield   움직이는 방패 (레벨 5~) 좌우로 왕복하는 판. 위치가 포탄 시각 t의 함수라 결정적이다
    mine     공중 기뢰 (레벨 3~)     닿으면 그 자리에서 크게 터져 반경 안 탱크에 범위 피해

모든 배치는 (seed, 레벨)만으로 정해진다. 호스트와 클라이언트가 따로 계산해도 같다 (지형과 같은 방식).
그래서 배치를 네트워크로 보내지 않는다. 기뢰는 터져도 사라지지 않는다 (상태를 늘리지 않으려고, S-050).

좌표: 상자는 yaw(도)만큼 돌린 직육면체다. 지역 축은 trajectory.basis와 같다.
    a축 = (cos yaw, 0, sin yaw)   판의 두께 방향 (벽의 법선)
    b축 = (0, 1, 0)               위
    c축 = (sin yaw, 0, -cos yaw)  판의 가로 방향 (방패가 왕복하는 방향)
half = (a, b, c 방향 반 크기). 기뢰는 구라서 half[0]이 반지름이다.

결정성: math, random.Random(seed 정수 조합)만 쓴다. core/ 규칙대로 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, Sequence

from core.terrain import Terrain
from core.types import Vec3

ObstacleKind = Literal["wall", "ceiling", "pillar", "shield", "mine"]

# ---------------------------------------------------------------------------
# 수치 (17 · 플레이 테스트 전 값)
# ---------------------------------------------------------------------------

WALL_SIZE = (0.6, 6.0, 10.0)       # 떠 있는 벽 (두께, 높이, 가로) m
WALL_LIFT = 1.0                    # 벽 바닥이 발밑 지면(가장 높은 곳)보다 이만큼 위에 뜬다
CEILING_SIZE = (14.0, 0.6, 14.0)   # 천장 판 (가로, 두께, 세로)
CEILING_LIFT = 11.0                # 천장 아랫면 높이 (발밑 가장 높은 지면 위)
PILLAR_SIZE = (4.0, 24.0, 4.0)     # 굵은 기둥 (가로, 높이, 세로). 바닥은 땅속 0.5 m부터
SHIELD_SIZE = (0.6, 7.0, 7.0)      # 움직이는 방패 (두께, 높이, 가로)
SHIELD_LIFT = 0.8
SHIELD_SWING = 6.0                 # 방패가 가운데에서 좌우로 가는 폭 (m)
SHIELD_PERIOD = 4.0                # 한 번 왕복하는 데 걸리는 시간 (포탄 시각 t 기준, 초)
MINE_RADIUS = 0.9                  # 기뢰 충돌 구 반지름 (m)
MINE_LIFT = (4.0, 9.0)             # 기뢰가 떠 있는 높이 범위 (지면 위)
MINE_BLAST_RADIUS = 7.0            # 기뢰 폭발 반경 (포탄 5 m보다 크다)
MINE_BLAST_MAX = 35                # 기뢰 폭발 최대 피해: round(35 * (1 - d / 7))

RING_RADIUS = 1.6                  # 링 안쪽 반지름 (m). 포탄은 점이라 이 원 안을 지나면 통과
RING_OVER = 0.4                    # 가운데 벽 위 링: 링 아래 가장자리가 벽 윗면보다 이만큼 위.
                                   # 레벨 3은 벽 윗면(지면+7)과 천장(지면+11) 사이 4 m 틈 한가운데에 링이 온다
RING_SIDE = (7.0, 10.0)            # 옆 링: 축에서 옆으로 벗어난 거리 범위 (z로 휘거나, 탱크를 옮겨 비스듬히 쏴야 닿음)
RING_LIFT = (3.0, 6.0)             # 옆 링 높이 범위 (지면 위)
RING_ALONG = 9.0                   # 세 번째 링부터 축을 따라 앞뒤로 미는 거리 (m)
RING_CLEAR = 1.5                   # 링 가장자리와 장애물 표면 사이 최소 거리. 지나가자마자 부딪히는 링을 막는다

CENTER_JITTER = 3.0                # 가운데 장애물이 지도 중심에서 흔들리는 범위 (m)
SCATTER_R = (7.0, 17.0)            # 흩어 놓는 장애물의 중심 거리 범위. 시작 위치(22 m~)보다 안쪽
SCATTER_GAP = 8.0                  # 장애물끼리 최소 수평 거리 (m)
SECTORS = 6                        # 원을 이만큼 나눠 절반에만 흩어 놓는다 (장애물 구역 + 열린 구역)
TRIES = 60                         # 자리 하나를 찾는 최대 시도

DRIVE_CLEARANCE = 3.0              # 바닥이 지면에서 이보다 낮은 장애물 밑으로는 탱크가 못 지나간다 (탱크 키 약 2.5 m)

# 레벨별 배치 계획: (가운데 장애물들, 흩어 놓는 장애물들, 링 수). 09 제안표의 해금 레벨을 따른다.
LEVEL_PLAN: dict[int, tuple[tuple[str, ...], tuple[str, ...], int]] = {
    1: ((), (), 0),                                         # 직선만 배우는 레벨이라 비워 둔다
    2: (("wall",), ("wall",), 2),                           # 벽 → 포물선으로 넘긴다
    3: (("wall", "ceiling"), ("wall", "mine", "mine"), 2),  # 벽과 천장 사이 틈 → 위아래로 휘는 곡선
    4: (("pillar",), ("wall", "ceiling", "mine", "mine"), 3),       # 기둥 → z로 돌아간다
    5: (("shield",), ("pillar", "wall", "mine", "mine"), 3),        # 방패 → 구간 함수로 기다렸다 지나간다
}


@dataclass(frozen=True)
class Obstacle:
    """공중 장애물 하나. 상자(wall, ceiling, pillar, shield)이거나 구(mine)."""

    id: int
    kind: ObstacleKind
    center: Vec3          # 월드 좌표 중심. 방패는 t = 0일 때(가운데) 위치
    half: Vec3            # 지역 축 (a, b, c) 방향 반 크기. 기뢰는 (r, r, r)
    yaw: float = 0.0      # 도. 지역 a축이 가리키는 수평 방향
    swing: float = 0.0    # 방패: c축 방향 왕복 폭 (m)
    period: float = 0.0   # 방패: 왕복 주기 (초)


@dataclass(frozen=True)
class Ring:
    """맵에 떠 있는 링. 포탄이 안쪽 원판을 지나가면 통과 (충돌은 없다)."""

    id: int
    center: Vec3
    yaw: float            # 링 면의 법선 수평 방향 (도). 이 방향으로 날아가는 포탄이 통과하기 쉽다
    radius: float = RING_RADIUS


@dataclass(frozen=True)
class Layout:
    """한 판의 장애물과 링."""

    obstacles: tuple[Obstacle, ...] = ()
    rings: tuple[Ring, ...] = ()


EMPTY = Layout()


# ---------------------------------------------------------------------------
# 좌표 보조
# ---------------------------------------------------------------------------


def axes(yaw_deg: float) -> tuple[Vec3, Vec3]:
    """yaw에 대한 지역 a축(두께 방향)과 c축(가로 방향) 단위 벡터. b축은 늘 위 (0, 1, 0)."""
    r = math.radians(yaw_deg)
    c, s = math.cos(r), math.sin(r)
    return (c, 0.0, s), (s, 0.0, -c)


def center_at(ob: Obstacle, t: float) -> Vec3:
    """포탄 시각 t에서 장애물 중심. 방패만 c축으로 사인 왕복하고 나머지는 그대로다.

    t는 "포탄이 출발한 뒤 지난 시간"이다. 그래서 같은 수식이면 언제 쏴도 같은 결과가 나오고,
    플레이어는 "출발 뒤 몇 초에 방패가 비키는지"를 계산해 구간 함수로 기다렸다 지나갈 수 있다.
    """
    if ob.kind != "shield" or ob.period <= 0.0 or ob.swing == 0.0:
        return ob.center
    k = ob.swing * math.sin(2.0 * math.pi * t / ob.period)
    _, (cx, _, cz) = axes(ob.yaw)
    return (ob.center[0] + cx * k, ob.center[1], ob.center[2] + cz * k)


def _local(ob: Obstacle, p: Vec3, center: Vec3) -> Vec3:
    """월드 점 p를 장애물 지역 좌표 (a, b, c)로 바꾼다."""
    (ax, _, az), (cx, _, cz) = axes(ob.yaw)
    dx, dy, dz = p[0] - center[0], p[1] - center[1], p[2] - center[2]
    return (dx * ax + dz * az, dy, dx * cx + dz * cz)


def bottom_y(ob: Obstacle) -> float:
    """장애물 아랫면 높이 (월드 y)."""
    return ob.center[1] - ob.half[1]


def top_y(ob: Obstacle) -> float:
    """장애물 윗면 높이 (월드 y)."""
    return ob.center[1] + ob.half[1]


# ---------------------------------------------------------------------------
# 충돌 판정 (04 · 충돌 판정과 같은 "선분 위 비율 s" 방식)
# ---------------------------------------------------------------------------


def _seg_box(p: Vec3, q: Vec3, half: Vec3) -> float | None:
    """지역 좌표의 선분 p→q가 원점 중심 상자(반 크기 half)에 처음 들어가는 비율 s (0~1).

    슬랩(slab) 방법: 축마다 선분이 [-h, h] 안에 있는 s 구간을 구해 겹치는 부분의 시작을 쓴다.
    p가 이미 상자 안이면 0. 닿지 않으면 None.
    """
    s_in, s_out = 0.0, 1.0
    for k in range(3):
        a, d, h = p[k], q[k] - p[k], half[k]
        if abs(d) < 1e-12:
            # 이 축으로는 움직이지 않는다: 처음부터 범위 밖이면 절대 안 닿는다
            if a < -h or a > h:
                return None
            continue
        s1, s2 = (-h - a) / d, (h - a) / d
        if s1 > s2:
            s1, s2 = s2, s1
        s_in, s_out = max(s_in, s1), min(s_out, s2)
        if s_in > s_out:
            return None
    return s_in


def _seg_sphere(p: Vec3, q: Vec3, c: Vec3, r: float) -> float | None:
    """선분 p→q가 중심 c, 반지름 r인 구에 처음 닿는 비율 s (0~1). 닿지 않으면 None."""
    dx, dy, dz = q[0] - p[0], q[1] - p[1], q[2] - p[2]
    mx, my, mz = p[0] - c[0], p[1] - c[1], p[2] - c[2]
    a = dx * dx + dy * dy + dz * dz
    cc = mx * mx + my * my + mz * mz - r * r
    if cc <= 0.0:
        return 0.0          # 시작점이 이미 구 안
    if a == 0.0:
        return None
    b = 2.0 * (mx * dx + my * dy + mz * dz)
    disc = b * b - 4.0 * a * cc
    if disc < 0.0:
        return None
    s = (-b - math.sqrt(disc)) / (2.0 * a)
    return s if 0.0 <= s <= 1.0 else None


def segment_hit(ob: Obstacle, p: Vec3, q: Vec3, t0: float, t1: float) -> float | None:
    """선분 p→q(시각 t0 → t1)가 장애물에 처음 닿는 비율 s (0~1). 닿지 않으면 None.

    움직이는 방패는 양 끝 시각의 중심으로 각각 지역 좌표를 구한다 (방패 기준 상대 운동).
    한 스텝이 0.05초 이하라 그 사이 방패 운동을 직선으로 봐도 오차가 작다.
    """
    if ob.kind == "mine":
        return _seg_sphere(p, q, ob.center, ob.half[0])
    lp = _local(ob, p, center_at(ob, t0))
    lq = _local(ob, q, center_at(ob, t1))
    return _seg_box(lp, lq, ob.half)


def distance(ob: Obstacle, p: Vec3, t: float) -> float:
    """점 p와 장애물 표면 사이 거리 (m, 시각 t 기준). 안쪽이면 0."""
    if ob.kind == "mine":
        return max(0.0, math.dist(p, ob.center) - ob.half[0])
    lp = _local(ob, p, center_at(ob, t))
    out = [max(0.0, abs(lp[k]) - ob.half[k]) for k in range(3)]
    return math.sqrt(out[0] ** 2 + out[1] ** 2 + out[2] ** 2)


def obstacle_at(layout: Layout, pos: Vec3, t: float, tol: float = 0.05) -> Obstacle | None:
    """착탄점 pos(시각 t)에 닿아 있는 장애물. 기뢰 폭발처럼 어느 장애물인지 알아야 할 때 쓴다.

    착탄점은 표면 위에 있으므로 거리가 tol 안인 것 중 가장 가까운 것 (같으면 id 작은 것).
    """
    best: tuple[float, int, Obstacle] | None = None
    for ob in layout.obstacles:
        d = distance(ob, pos, t)
        if d <= tol and (best is None or (d, ob.id) < best[:2]):
            best = (d, ob.id, ob)
    return best[2] if best else None


# ---------------------------------------------------------------------------
# 궤적 보상용 측정 (17 · 2절)
# ---------------------------------------------------------------------------


def closest_gap(layout: Layout, samples: Sequence[tuple[float, Vec3]]) -> float | None:
    """궤적이 장애물 표면에 가장 가까이 다가간 거리 (m). 장애물이 없으면 None.

    재생 샘플(0.25 m 또는 1/60초마다 기록)로 잰다. 샘플 사이를 보간하지 않으니 오차는 0.25 m 정도다.
    마지막 샘플(착탄점)은 빼고 잰다: 장애물 옆 탱크를 맞혔을 때 "폭발 위치"가 가까운 것은 스친 것이 아니다.
    """
    if not layout.obstacles:
        return None
    best = math.inf
    for t, p in samples[:-1]:
        for ob in layout.obstacles:
            d = distance(ob, p, t)
            if d < best:
                best = d
    return best if math.isfinite(best) else None


def ring_crossed(ring: Ring, p: Vec3, q: Vec3) -> bool:
    """선분 p→q가 링 안쪽 원판을 지나가면 True.

    링 면의 법선(수평 yaw 방향)으로 잰 두 끝의 부호가 바뀌면 면을 건넌 것이고,
    건넌 점이 링 중심에서 반지름 안이면 통과다. 어느 쪽에서 지나가든 센다.
    """
    (nx, _, nz), _ = axes(ring.yaw)
    sp = (p[0] - ring.center[0]) * nx + (p[2] - ring.center[2]) * nz
    sq = (q[0] - ring.center[0]) * nx + (q[2] - ring.center[2]) * nz
    if sp == sq or (sp > 0.0 and sq > 0.0) or (sp < 0.0 and sq < 0.0):
        return False
    s = sp / (sp - sq)
    x = (p[0] + (q[0] - p[0]) * s, p[1] + (q[1] - p[1]) * s, p[2] + (q[2] - p[2]) * s)
    return math.dist(x, ring.center) <= ring.radius


def rings_passed(layout: Layout, samples: Sequence[tuple[float, Vec3]]) -> tuple[int, ...]:
    """궤적이 통과한 링 id들 (같은 링은 한 번만, id 순)."""
    hit: set[int] = set()
    pts = [p for _, p in samples]
    for ring in layout.rings:
        if any(ring_crossed(ring, a, b) for a, b in zip(pts, pts[1:])):
            hit.add(ring.id)
    return tuple(sorted(hit))


# ---------------------------------------------------------------------------
# 이동과 아이템 자리
# ---------------------------------------------------------------------------


def blocks_ground(layout: Layout, x: float, z: float, ground_y: float, radius: float) -> bool:
    """(x, z)에 반지름 radius인 탱크(아이템)가 있으면 아래가 낮은 장애물과 겹치는지.

    기둥처럼 땅에 닿거나 바닥이 지면 + DRIVE_CLEARANCE보다 낮은 상자만 본다. 높이 뜬 벽, 천장,
    기뢰 밑으로는 지나갈 수 있다. 방패는 왕복하는 범위 전체를 막힌 것으로 본다.
    """
    for ob in layout.obstacles:
        if ob.kind == "mine" or bottom_y(ob) > ground_y + DRIVE_CLEARANCE:
            continue
        lx, _, lz = _local(ob, (x, ground_y, z), ob.center)
        ha = ob.half[0] + radius
        hc = ob.half[2] + abs(ob.swing) + radius
        if abs(lx) <= ha and abs(lz) <= hc:
            return True
    return False


# ---------------------------------------------------------------------------
# 배치 (seed와 레벨로 결정)
# ---------------------------------------------------------------------------


def spawn_axis(seed: int) -> float:
    """시작 위치의 기준 각도 (도). rules._spawn_positions가 random.Random(seed)에서 처음 뽑는 값과 같다.

    1대1이면 두 탱크가 이 각도와 반대쪽에 서므로, 가운데 장애물을 이 축에 수직으로 세운다.
    rules를 import하면 순환이 생겨서 같은 계산을 여기 한 번 더 쓴다 (test_obstacles가 일치를 검사한다).
    """
    return random.Random(seed).uniform(0.0, 360.0)


def _rng(seed: int, level_id: int) -> random.Random:
    """배치용 난수기. 정수만 섞으므로 실행마다 같다 (아이템 드롭 _rng와 다른 상수)."""
    return random.Random(seed * 2_654_435 + level_id * 40_503 + 97)


def _ground_range(terrain: Terrain, cx: float, cz: float, yaw: float, ha: float, hc: float) -> tuple[float, float]:
    """회전된 직사각형 발자국 (반 크기 ha × hc) 안 지면 높이의 (최저, 최고). 1 m 간격으로 본다."""
    (ax, _, az), (bx, _, bz) = axes(yaw)
    na, nc = max(1, int(ha)), max(1, int(hc))
    hs = []
    for i in range(-na, na + 1):
        for j in range(-nc, nc + 1):
            u, v = ha * i / na, hc * j / nc
            hs.append(terrain.height(cx + ax * u + bx * v, cz + az * u + bz * v))
    return min(hs), max(hs)


def _make(kind: str, oid: int, x: float, z: float, yaw: float, terrain: Terrain, rng: random.Random) -> Obstacle:
    """종류별 크기와 높이 규칙으로 장애물 하나를 만든다. 높이는 발밑 지형에 맞춘다."""
    if kind == "mine":
        lift = rng.uniform(*MINE_LIFT)
        y = terrain.height(x, z) + lift
        return Obstacle(oid, "mine", (x, y, z), (MINE_RADIUS,) * 3, yaw)
    size = {"wall": WALL_SIZE, "ceiling": CEILING_SIZE, "pillar": PILLAR_SIZE, "shield": SHIELD_SIZE}[kind]
    half = (size[0] / 2, size[1] / 2, size[2] / 2)
    swing = SHIELD_SWING if kind == "shield" else 0.0
    lo, hi = _ground_range(terrain, x, z, yaw, half[0], half[2] + swing)
    if kind == "wall":
        bottom = hi + WALL_LIFT
    elif kind == "ceiling":
        bottom = hi + CEILING_LIFT
    elif kind == "shield":
        bottom = hi + SHIELD_LIFT
    else:  # pillar: 땅속 0.5 m부터 솟아 있어 아래로 지나갈 수 없다
        bottom = lo - 0.5
    return Obstacle(oid, kind, (x, bottom + half[1], z), half, yaw,
                    swing=swing, period=SHIELD_PERIOD if kind == "shield" else 0.0)


def without(lay: Layout, gone: frozenset[int] | set[int]) -> Layout:
    """gone에 든 id의 장애물을 뺀 배치. 한 번 터진 기뢰를 판에서 지울 때 쓴다 (S-070).

    layout()은 캐시된 원본을 돌려주므로 고치지 않고 새 Layout을 만든다. 링은 그대로 둔다.
    """
    if not gone:
        return lay
    return Layout(tuple(ob for ob in lay.obstacles if ob.id not in gone), lay.rings)


def _far_enough(x: float, z: float, placed: Sequence[Obstacle], gap: float) -> bool:
    """이미 놓은 장애물 중심들과 수평 거리 gap 이상이면 True."""
    return all(math.hypot(o.center[0] - x, o.center[2] - z) >= gap for o in placed)


@lru_cache(maxsize=16)
def layout(seed: int, level_id: int) -> Layout:
    """(seed, 레벨)의 장애물과 링 배치. 같은 값이면 언제나 같은 결과다 (캐시).

    1. 가운데 장애물: 지도 중심 근처(±CENTER_JITTER)에 시작 축(spawn_axis)에 수직으로 세운다.
       1대1에서 두 탱크를 잇는 직선을 가운데에서 가로막는다.
    2. 흩어 놓는 장애물: 원을 SECTORS개로 나눠 절반의 구역에만 놓는다. 나머지는 열린 구역이라,
       탱크가 연료를 써서 옆으로 옮기면 단순한 식으로도 쏠 수 있다 (09 · 장애물 구역과 열린 구역).
    3. 링: 레벨 2~3의 첫 링은 가운데 벽 위(포물선 정점이 지나는 자리), 나머지는 축 옆(z로 휘거나 비스듬히 쏴야
       닿는 자리). 장애물 속이나 바로 옆에 걸리는 링은 다시 뽑고, 끝내 자리가 없으면 그 링은 빠진다.
    """
    centers, scattered, n_rings = LEVEL_PLAN.get(level_id, ((), (), 0))
    if not centers and not scattered and not n_rings:
        return EMPTY
    terrain = Terrain.for_level(seed, level_id)
    rng = _rng(seed, level_id)
    axis = spawn_axis(seed)
    obs: list[Obstacle] = []

    # 1) 가운데
    cx, cz = rng.uniform(-CENTER_JITTER, CENTER_JITTER), rng.uniform(-CENTER_JITTER, CENTER_JITTER)
    for kind in centers:
        obs.append(_make(kind, len(obs), cx, cz, axis, terrain, rng))

    # 2) 흩어 놓기: 장애물 구역(섹터)을 고른다
    sectors = list(range(SECTORS))
    rng.shuffle(sectors)
    busy = sorted(sectors[:SECTORS // 2])
    width = 360.0 / SECTORS
    for kind in scattered:
        for _ in range(TRIES):
            sec = busy[rng.randrange(len(busy))]
            ang = math.radians(axis + width * (sec + rng.uniform(0.15, 0.85)))
            r = math.sqrt(rng.uniform(SCATTER_R[0] ** 2, SCATTER_R[1] ** 2))
            x, z = r * math.cos(ang), r * math.sin(ang)
            gap = SCATTER_GAP + (CEILING_SIZE[0] / 2 if kind == "ceiling" else 0.0)
            if _far_enough(x, z, obs, gap):
                # 흩어진 판은 지도 중심을 향하는 선을 가로막도록 반지름 방향에 수직으로 세운다
                yaw = math.degrees(ang) + rng.uniform(-25.0, 25.0)
                obs.append(_make(kind, len(obs), x, z, yaw, terrain, rng))
                break

    # 3) 링
    rings: list[Ring] = []
    (fx, _, fz), (sx, _, sz) = axes(axis)       # 축 방향과 그에 수직인 옆 방향
    first = obs[0] if obs else None
    for k in range(n_rings):
        pos = None
        if level_id <= 3 and k == 0 and first is not None and first.kind == "wall":
            # 가운데 벽 바로 위: 벽을 넘기는 포물선의 정점을 정확히 맞춰야 지난다
            pos = (first.center[0], top_y(first) + RING_OVER + RING_RADIUS, first.center[2])
        else:
            # 옆 링: 좌우를 번갈아 두고, 세 번째부터는 축을 따라 앞뒤로 밀어 서로 겹치지 않게 한다.
            # 장애물 속이나 바로 옆(통과하면 반드시 부딪히는 자리)이면 다시 뽑는다
            along = 0.0 if k < 2 else (RING_ALONG if k % 2 == 0 else -RING_ALONG)
            for _ in range(TRIES):
                side = (1 if k % 2 == 0 else -1) * rng.uniform(*RING_SIDE)
                x = cx + sx * side + fx * along
                z = cz + sz * side + fz * along
                cand = (x, terrain.height(x, z) + rng.uniform(*RING_LIFT) + RING_RADIUS, z)
                clear = all(distance(o, cand, 0.0) > RING_RADIUS + RING_CLEAR for o in obs
                            if o.kind != "shield")
                apart = all(math.dist(cand, r.center) > 3 * RING_RADIUS for r in rings)
                if clear and apart:
                    pos = cand
                    break
        if pos is not None:
            rings.append(Ring(len(rings), pos, axis))
    return Layout(tuple(obs), tuple(rings))
