"""지형 메시, 탱크, 포탄, 폭발, 미리보기 점선, 유령 궤적, 좌표축 화살표 (06 렌더링과 UI). 담당: 에이전트 D.

이 파일은 두 부분으로 나뉜다.
1. 위쪽 "순수 계산" 함수: ursina 객체를 만들지 않으므로 pytest로 바로 검증한다.
2. 아래쪽 Ursina 엔티티: 계산 결과를 화면에 그린다.

좌표 약속 (04 궤적 시뮬레이션과 충돌 · 좌표계, 02 아키텍처 · TankState)
- 월드 좌표는 Ursina와 같다. y가 위, x는 동쪽, z는 북쪽(미니맵 위쪽).
- TankState.yaw는 도(degree). 0이면 월드 +x를 보고, 위에서 볼 때 반시계(+x → +z)로 커진다.
  → 정면 벡터 = (cos yaw, 0, sin yaw)
- 수식 좌표는 쏘는 탱크 기준: x(t) 정면, y(t) 위, z(t) 오른쪽.
  Ursina는 왼손 좌표계라 정면이 +x일 때 오른쪽은 -z다.
  → 오른쪽 벡터 = (sin yaw, 0, -cos yaw)
  이 회전(R_yaw)은 core.trajectory.basis를 그대로 써서 포탄 계산(에이전트 B)과 항상 같다.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from core import trajectory
from core.types import Vec3

# ---------------------------------------------------------------------------
# 1. 순수 계산 (ursina 없이 테스트 가능)
# ---------------------------------------------------------------------------

# 탱크 모형 치수 (m). 충돌 구(반지름 1.6, 중심 높이 1.0)와 비슷한 크기로 맞춘다.
HULL_SIZE = (2.2, 0.8, 3.2)        # 폭, 높이, 길이 (모형의 앞은 로컬 +z)
TURRET_HEIGHT = 1.45               # 포탑 중심 높이
BARREL_LENGTH = 2.0                # 포신 길이 (그림용)
# 포신 끝(포탄 출발점)은 core.trajectory.muzzle_position과 같은 자리: 바닥 + 1.8 m, 정면 2.4 m.
# 포신은 이 점을 끝으로 두고 조준 방향의 반대쪽으로 뻗게 그려서, 포탄이 항상 포신 끝에서 나가 보이게 한다.
MUZZLE_LOCAL = (0.0, trajectory.MUZZLE_HEIGHT, trajectory.BARREL_LENGTH)

# 차례 표시 화살표 (Q-029): 끝이 이름표(3.6 m, 높이 약 1.5 m) 바로 위에 오도록, 그 위아래로 튀는 폭
MARKER_Y = 4.7
MARKER_BOUNCE = 0.35


def marker_height(clock: float) -> float:
    """차례 화살표 끝의 높이 (m). 위로만 튀어서 이름표를 덮지 않는다."""
    return MARKER_Y + MARKER_BOUNCE * abs(math.sin(clock * 3.2))


# 지형 색: 낮은 곳(진한 초록) → 높은 곳(밝은 황록)
LOW_COLOR = (0.59, 0.87, 0.675)     # 낮은 곳 풀색 (파스텔)
HIGH_COLOR = (0.886, 0.965, 0.72)    # 높은 곳 연두
CONTOUR_STEP = 1.5                 # 이 높이(m)마다 옅은 흰 등고선 띠
CEL_STEPS = ((0.80, 1.0), (0.45, 0.88), (-1.0, 0.74))   # (빛 세기 문턱, 밝기): 셀 셰이딩 3단계
# 지형 음영에 쓰는 햇빛 방향 (위쪽 북서에서 비춤, 정규화 전)
SUN_DIR = (-0.4, 1.0, 0.5)


def forward_vec(yaw_deg: float) -> Vec3:
    """탱크 yaw로 정면 단위 벡터 (수식의 x 방향). core.trajectory.basis와 같은 값."""
    return trajectory.basis(yaw_deg)[0]


def right_vec(yaw_deg: float) -> Vec3:
    """탱크 yaw로 오른쪽 단위 벡터 (수식의 z 방향). core.trajectory.basis와 같은 값."""
    return trajectory.basis(yaw_deg)[1]


def formula_to_world(muzzle: Vec3, yaw_deg: float, local: Vec3) -> Vec3:
    """수식 좌표 (정면, 위, 오른쪽) 변위를 월드 좌표로 옮긴다. P = M + R_yaw · local."""
    f = forward_vec(yaw_deg)
    r = right_vec(yaw_deg)
    lx, ly, lz = local
    return (
        muzzle[0] + f[0] * lx + r[0] * lz,
        muzzle[1] + ly,
        muzzle[2] + f[2] * lx + r[2] * lz,
    )


def yaw_to_rotation_y(yaw_deg: float) -> float:
    """게임 yaw를 Ursina Entity.rotation_y로 바꾼다.

    Ursina에서 rotation_y = θ이면 정면이 (sin θ, 0, cos θ)이다 (위에서 볼 때 시계 방향).
    (cos yaw, sin yaw) = (sin θ, cos θ)가 되려면 θ = 90 - yaw.
    """
    return 90.0 - yaw_deg


def tangent_at_zero(fx, fy, fz, h: float = 1e-4) -> Vec3 | None:
    """수식의 t = 0 접선 방향 (정면, 위, 오른쪽)을 수치 미분으로 구한다. 단위 벡터, 실패하면 None.

    포신이 이 방향을 가리키도록 한다 (06 · 화면 구성). 미분값이 거의 0이면
    조금 뒤의 변위로 방향을 잡는다 (예: x = t**2처럼 출발 속도가 0인 식).
    """
    for step in (h, 0.05, 0.2):
        try:
            d = (fx(step) - fx(0.0), fy(step) - fy(0.0), fz(step) - fz(0.0))
        except Exception:
            return None
        if not all(math.isfinite(v) for v in d):
            return None
        n = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
        if n > 1e-9:
            return (d[0] / n, d[1] / n, d[2] / n)
    return None


def aim_angles(local_dir: Vec3) -> tuple[float, float]:
    """수식 좌표 방향 (정면, 위, 오른쪽)을 (포탑 회전각, 포신 앙각)으로 바꾼다. 단위: 도.

    포탑 회전각은 오른쪽으로 돌수록 +, 앙각은 위로 들수록 +.
    """
    fwd, up, right = local_dir
    turret = math.degrees(math.atan2(right, fwd))
    pitch = math.degrees(math.atan2(up, math.hypot(fwd, right)))
    return turret, pitch


def terrain_mesh_data(grid: Sequence[Sequence[float]], size: float):
    """높이표로 지형 메시 자료 (정점, 삼각형, 정점 색)를 만든다.

    grid[i][j]는 x 방향 i번째, z 방향 j번째 격자 점의 높이 (core.terrain.Terrain.grid와 같은 약속).
    지도는 x, z ∈ [-size/2, size/2]. 칸 하나를 삼각형 두 개로 나누고, 대각선은
    (i, j) → (i+1, j+1)로 통일한다. Terrain.height의 보간과 같은 분할이어야 탱크가 뜨지 않는다.
    색은 높이에 따른 그라데이션에 햇빛 음영(법선·햇빛)을 곱해 미리 구워 둔다.
    셰이더 조명을 쓰지 않으므로 그래픽 카드가 약해도 같은 모습이 나온다.
    """
    n = len(grid)
    if n < 2:
        raise ValueError("격자는 한 변에 점이 2개 이상이어야 합니다")
    step = size / (n - 1)
    half = size / 2
    flat = [h for row in grid for h in row]
    hmin, hmax = min(flat), max(flat)
    span = hmax - hmin if hmax > hmin else 1.0
    sl = math.sqrt(sum(c * c for c in SUN_DIR))
    sun = tuple(c / sl for c in SUN_DIR)

    vertices: list[tuple[float, float, float]] = []
    colors: list[tuple[float, float, float, float]] = []
    for i in range(n):
        for j in range(n):
            h = grid[i][j]
            vertices.append((-half + i * step, h, -half + j * step))
            # 중앙 차분으로 법선을 구한다 (가장자리는 한쪽 차분)
            hx = (grid[min(i + 1, n - 1)][j] - grid[max(i - 1, 0)][j]) / (step * (min(i + 1, n - 1) - max(i - 1, 0)))
            hz = (grid[i][min(j + 1, n - 1)] - grid[i][max(j - 1, 0)]) / (step * (min(j + 1, n - 1) - max(j - 1, 0)))
            nx, ny, nz = -hx, 1.0, -hz
            nl = math.sqrt(nx * nx + ny * ny + nz * nz)
            light = max(0.0, (nx * sun[0] + ny * sun[1] + nz * sun[2]) / nl)
            # 셀 셰이딩: 부드러운 명암 대신 밝기를 3단계로만 나눈다 (만화풍)
            shade = next(level for limit, level in CEL_STEPS if light >= limit)
            # 평지에서도 단조롭지 않게 칸마다 아주 약한 체크 무늬를 넣는다
            check = 0.02 if (i // 5 + j // 5) % 2 else 0.0
            k = (h - hmin) / span
            rgb = [(LOW_COLOR[c] + (HIGH_COLOR[c] - LOW_COLOR[c]) * k + check) * shade for c in range(3)]
            # 일정 높이마다 흰 등고선 띠를 섞어 지형의 높낮이를 읽기 쉽게 한다
            if h > 0.3 and (h % CONTOUR_STEP) < 0.18:
                rgb = [v + (1.0 - v) * 0.35 for v in rgb]
            rgb = [min(1.0, v) for v in rgb]
            colors.append((rgb[0], rgb[1], rgb[2], 1.0))

    triangles: list[tuple[int, int, int]] = []
    for i in range(n - 1):
        for j in range(n - 1):
            a = i * n + j            # (i, j)
            b = (i + 1) * n + j      # (i+1, j)
            c = (i + 1) * n + j + 1  # (i+1, j+1)
            d = i * n + j + 1        # (i, j+1)
            # 위(+y)에서 볼 때 앞면이 보이도록 감는 방향을 맞춘다 (Ursina는 시계 방향이 앞면)
            triangles.append((a, d, c))
            triangles.append((a, c, b))
    return vertices, triangles, colors


def dash_segments(points: Sequence[Vec3], dash: int = 2, gap: int = 1) -> list[Vec3]:
    """점 목록을 점선용 선분 정점 목록으로 바꾼다 (line 모드 메시는 정점 2개가 선분 하나).

    dash개 선분을 그리고 gap개를 건너뛰는 식으로 반복한다.
    """
    out: list[Vec3] = []
    period = dash + gap
    for k in range(len(points) - 1):
        if k % period < dash:
            out.append(points[k])
            out.append(points[k + 1])
    return out


def resample_path(points: Sequence[Vec3], spacing: float) -> list[Vec3]:
    """경로를 같은 간격(spacing m)의 점들로 다시 나눈다. 점선 간격을 일정하게 하려고 쓴다."""
    if len(points) < 2:
        return list(points)
    out = [points[0]]
    carry = 0.0
    for a, b in zip(points, points[1:]):
        seg = math.dist(a, b)
        if seg <= 1e-12:
            continue
        pos = spacing - carry
        while pos <= seg:
            k = pos / seg
            out.append(tuple(a[c] + (b[c] - a[c]) * k for c in range(3)))
            pos += spacing
        carry = seg - (pos - spacing)
    if out[-1] != points[-1]:
        out.append(points[-1])
    return out


def sample_at(samples: Sequence[tuple[float, Vec3]], t: float) -> Vec3:
    """재생용 샘플 [(t, 위치)]에서 시각 t의 위치를 선형 보간으로 구한다. 범위 밖이면 양 끝 값."""
    if not samples:
        raise ValueError("샘플이 비어 있습니다")
    if t <= samples[0][0]:
        return samples[0][1]
    if t >= samples[-1][0]:
        return samples[-1][1]
    # 샘플 수가 수백 개라 이분 탐색으로 구간을 찾는다
    lo, hi = 0, len(samples) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if samples[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    t0, p0 = samples[lo]
    t1, p1 = samples[hi]
    k = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
    return tuple(p0[c] + (p1[c] - p0[c]) * k for c in range(3))


def straight_samples(start: Vec3, end: Vec3, t_end: float, count: int = 30) -> list[tuple[float, Vec3]]:
    """simulate_shot을 쓸 수 없을 때 쓰는 대체 재생 샘플: 출발점에서 착탄점까지 직선."""
    t_end = max(t_end, 1e-3)
    return [
        (t_end * k / count, tuple(start[c] + (end[c] - start[c]) * k / count for c in range(3)))
        for k in range(count + 1)
    ]


def clip_samples(samples: Sequence[tuple[float, Vec3]], t_end: float) -> list[tuple[float, Vec3]]:
    """t_end(착탄 시각)까지의 샘플만 남기고, 마지막 점을 t_end 위치로 맞춘다."""
    kept = [s for s in samples if s[0] < t_end]
    if samples:
        kept.append((t_end, sample_at(samples, t_end)))
    return kept


# ---------------------------------------------------------------------------
# 2. Ursina 엔티티
# ---------------------------------------------------------------------------

from ursina import Entity, Mesh, Text, Vec3 as UVec3, color, destroy, time  # noqa: E402
from ursina.models.procedural.cone import Cone  # noqa: E402

from panda3d.core import CullFaceAttrib  # noqa: E402

from client import theme  # noqa: E402

# 색 규칙 (UI 목업 v2): 내 탱크 하늘색, 상대 산호색, 미리보기 주황, 유령 회청색
PREVIEW_COLOR = theme.PREVIEW
GHOST_COLOR = theme.GHOST
AXIS_COLORS = theme.AXIS
OUTLINE_WIDTH = 0.07   # 만화풍 외곽선 두께 (m)


def toon_part(parent, model, col, position=(0, 0, 0), scale=(1, 1, 1), rotation=(0, 0, 0),
              outline: float = OUTLINE_WIDTH) -> Entity:
    """만화풍 부품 하나: 단색 몸체 + 뒤집힌 껍데기 외곽선.

    외곽선은 같은 모형을 조금 크게 만들고 앞면 대신 뒷면만 그려서(CullFace 반전) 테두리만 보이게 한다.
    """
    part = Entity(parent=parent, model=model, color=col, position=position, scale=scale, rotation=rotation,
                  unlit=True)
    if outline > 0:
        sx, sy, sz = scale if isinstance(scale, (tuple, list)) else (scale, scale, scale)
        shell = Entity(parent=parent, model=model, color=theme.OUTLINE, position=position, rotation=rotation,
                       scale=(sx + 2 * outline, sy + 2 * outline, sz + 2 * outline), unlit=True)
        shell.setAttrib(CullFaceAttrib.makeReverse())
    return part


def to_u(v: Vec3) -> UVec3:
    """튜플 좌표를 Ursina Vec3로 바꾼다."""
    return UVec3(v[0], v[1], v[2])


class TerrainView(Entity):
    """지형 메시. 판 시작 때 한 번만 만든다 (06 · 성능 목표)."""

    def __init__(self, grid, size: float, **kwargs):
        vertices, triangles, colors = terrain_mesh_data(grid, size)
        mesh = Mesh(vertices=vertices, triangles=triangles, colors=[color.rgba(*c) for c in colors], static=True)
        super().__init__(model=mesh, unlit=True, double_sided=True, **kwargs)
        # 지도 경계를 알아보기 쉽게 가장자리에 낮은 벽선을 둘러 준다
        half = size / 2
        corners = [(-half, 0.05, -half), (half, 0.05, -half), (half, 0.05, half), (-half, 0.05, half), (-half, 0.05, -half)]
        border = []
        for a, b in zip(corners, corners[1:]):
            border += [a, b]
        Entity(parent=self, model=Mesh(vertices=border, mode="line", thickness=3), color=color.rgba32(255, 255, 255, 90), unlit=True)


class AxisArrows(Entity):
    """수식 좌표축 화살표 (목업 11번): x 포신 방향 빨강, y 위 초록, z 오른쪽 파랑 (S-041).

    포신 회전축(barrel_pivot)에 붙여 포신과 같이 돈다. x 화살표는 포신과 완전히 겹치고 포구보다 길게 튀어나온다.
    탱크 몸 안을 지나가도 보이도록 항상 위에 그린다 (QA Q-017, 예전에는 탱크 왼쪽 3.6 m 옆에 따로 떠 있었다).
    """

    # 축마다 화살표 길이 (m). x는 포신 끝(trajectory.BARREL_LENGTH 2.4 m)보다 1.4 m 더 튀어나온다
    LENGTHS = {"x": trajectory.BARREL_LENGTH + 1.4, "y": 3.0, "z": 3.0}
    THICK = 0.09                      # 화살대 굵기

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # 로컬 좌표 (모형 기준): 정면 = +z, 오른쪽 = +x, 위 = +y
        specs = [
            ("x", "x 포신", (0, 0, 1), (90, 0, 0)),
            ("y", "y 위", (0, 1, 0), (0, 0, 0)),
            ("z", "z 오른쪽", (1, 0, 0), (0, 0, -90)),
        ]
        for key, label, direction, rot in specs:
            d = UVec3(*direction)
            col = AXIS_COLORS[key]
            length = self.LENGTHS[key]
            # 화살대: 원점에서 방향으로 늘인 가는 상자. 포신·몸에 가려지지 않게 항상 위에 그린다
            Entity(parent=self, model="cube", color=col, unlit=True, always_on_top=True,
                   position=d * length / 2,
                   scale=UVec3(self.THICK, self.THICK, self.THICK) + UVec3(abs(d.x), abs(d.y), abs(d.z)) * (length - self.THICK))
            # 화살촉: 원뿔 (기본 원뿔은 +y를 향하므로 rot으로 돌린다)
            Entity(parent=self, model=Cone(8, radius=0.2, height=0.5), color=col, unlit=True, always_on_top=True,
                   position=d * length, rotation=rot)
            # 글자를 직접 billboard로 만들면 뒤집혀 보이므로, billboard 뿌리 아래에 글자를 붙인다
            # 지형에 가려 글자 아래쪽이 잘리지 않도록 항상 위에 그린다
            holder = Entity(parent=self, position=d * (length + 0.6) + UVec3(0, 0.25, 0), billboard=True)
            Text(label, parent=holder, scale=15, color=col, origin=(0, 0), always_on_top=True)


# 부서질 수 있는 부위 이름 (S-039). 전투 규칙 쪽 이름이 조금 달라도 받도록 PART_ALIASES로 맞춘다
PARTS = ("track_l", "track_r", "barrel", "turret")
PART_ALIASES = {
    "left_track": "track_l", "track_left": "track_l", "ltrack": "track_l",
    "right_track": "track_r", "track_right": "track_r", "rtrack": "track_r",
    "gun": "barrel", "cannon": "barrel", "head": "turret",
}
PART_LABELS = {"track_l": "왼쪽 궤도", "track_r": "오른쪽 궤도", "tracks": "궤도", "barrel": "포신", "turret": "포탑"}


def part_name(part: str) -> str:
    """부위 이름을 이 모듈의 이름(PARTS)으로 맞춘다. 모르는 이름은 그대로 돌려준다."""
    key = str(part).lower()
    return PART_ALIASES.get(key, key)


def part_label(part: str) -> str:
    """부위의 한글 이름. 모르는 부위면 받은 이름 그대로."""
    return PART_LABELS.get(part_name(part), str(part))


class TankView(Entity):
    """탱크 한 대. 고양이를 닮은 둥글둥글한 2등신 모형이다.

    빵처럼 둥근 차체, 큰 돔 포탑(머리)에 귀와 얼굴, 짧고 통통한 포신, 큼직한 바퀴, 뒤에서 살랑거리는 꼬리.
    내 탱크는 주로 뒤에서 보게 되므로 귀와 꼬리처럼 뒤에서도 보이는 부분으로 표정을 낸다.
    모양만 바뀐 것이고 충돌 크기(core.trajectory.TANK_RADIUS)와 포신 끝 위치는 그대로다.

    도탄, 부위 파손, 치명타가 눈으로 읽히도록 부위를 색과 모양으로 갈랐다 (S-039).
      - 장갑 (은빛, 반짝이는 줄, 리벳): 거의 누운 앞 장갑판, 이마 가리개와 포신 방패(포탑 앞), 궤도 위 옆 치마,
        머리 양옆의 귀마개 장갑. 여기는 튕기거나 덜 아프다. 위치와 기울기는 core/armor.py의 판정 상자에 맞췄다
      - 약점 (살구색, 말랑한 모양): 뒤쪽 엔진 그릴, 머리 꼭대기 해치. 여기는 치명타
      - 부위 (PARTS): 왼쪽·오른쪽 궤도, 포신, 포탑. set_broken으로 부서진 모습(회색 + 반창고 + 연기)을 켠다
    (내 탱크면) 좌표축, (상대면) 머리 위 이름표도 여기서 맡는다.
    """

    def __init__(self, tank_id: int, name: str, index: int, **kwargs):
        super().__init__(**kwargs)
        self.tank_id = tank_id
        k = index % len(theme.TANK_MAIN)
        main = theme.rgb(*theme.TANK_MAIN[k])
        light = theme.rgb(*theme.TANK_LIGHT[k])
        dark = theme.rgb(*theme.TANK_DARK[k])
        white = theme.rgb(255, 255, 255)
        w, h, l = HULL_SIZE
        # 숨 쉬듯 살짝 부풀었다 줄어드는 부분은 body 아래에 모은다 (포신, 이름표, 좌표축은 따로)
        self.body = Entity(parent=self)
        body = self.body

        bow = theme.rgb(*theme.TANK_BOW[k])
        # 부위별 엔티티 (부서지면 색을 바꾸려고 모아 둔다)와 부서진 표시
        self._part_ents: dict[str, list[Entity]] = {p: [] for p in PARTS}
        self._part_marks: dict[str, Entity] = {}
        self._broken: set[str] = set()
        self._smoke_clock = 0.0
        # 궤도: 양옆의 짧고 둥근 덩어리 + 큼직한 흰 바퀴 세 개씩 (가운데는 몸 색 점)
        for side in (-1, 1):
            track_name = "track_l" if side < 0 else "track_r"
            track = toon_part(body, "sphere", dark, position=(side * (w / 2 + 0.02), 0.5, 0),
                              scale=(0.8, 1.0, l + 0.1), outline=0.05)
            self._part_ents[track_name].append(track)
            for zz in (-0.9, 0.0, 0.9):
                Entity(parent=body, model="sphere", color=white, unlit=True,
                       position=(side * (w / 2 + 0.36), 0.5, zz), scale=(0.16, 0.66, 0.66))
                hub = Entity(parent=body, model="sphere", color=main, unlit=True,
                             position=(side * (w / 2 + 0.43), 0.5, zz), scale=(0.1, 0.24, 0.24))
                self._part_ents[track_name].append(hub)
            self._part_marks[track_name] = self._bandage(body, (side * (w / 2 + 0.47), 0.62, 0.45), (0, 90, 0), 0.7)
        # 차체: 찹쌀떡처럼 둥글고 짧은 몸통, 배 쪽은 밝은 색으로 한 겹 더
        toon_part(body, "sphere", main, position=(0, 0.85, -0.05), scale=(w + 0.2, 1.3, l - 0.05), outline=0.05)
        Entity(parent=body, model="sphere", color=light, unlit=True, position=(0, 0.62, 0.3), scale=(w - 0.15, 0.9, l - 0.5))
        # 장갑 1: 앞 장갑판. 판정(core/armor.py)에서 차체 앞면은 수직에서 75도 뒤로 누운 경사면이라,
        # 그림도 낮게 깔려 거의 눕다시피 한 판으로 그린다 (앞에서 쏘면 미끄러져 튕기는 면).
        # 판의 법선이 (앞, 위) = (cos 75°, sin 75°)가 되도록 x축으로 -75도 돌린다
        glacis = Entity(parent=body, position=(0, 1.08, l / 2 - 0.5), rotation=(-75, 0, 0))
        toon_part(glacis, "cube", theme.ARMOR, scale=(w - 0.7, 0.95, 0.12), outline=0.045)
        Entity(parent=glacis, model="cube", color=theme.ARMOR_SHINE, unlit=True, position=(-0.25, 0.1, 0.065),
               scale=(0.5, 0.07, 0.02), rotation=(0, 0, 20))
        Entity(parent=glacis, model="cube", color=theme.ARMOR_SHINE, unlit=True, position=(-0.08, -0.02, 0.065),
               scale=(0.26, 0.05, 0.02), rotation=(0, 0, 20))
        for rx in (-0.6, 0.6):
            for ry in (-0.2, 0.2):
                Entity(parent=glacis, model="sphere", color=theme.ARMOR_RIVET, unlit=True,
                       position=(rx, ry, 0.065), scale=0.09)
        # 장갑 2: 궤도 위를 덮는 옆 치마. 아래가 바깥으로 벌어져 비스듬하다 (옆에서 쏘면 튕기는 면)
        for side in (-1, 1):
            skirt = Entity(parent=body, position=(side * (w / 2 + 0.34), 1.0, -0.05), rotation=(0, 0, side * 24))
            toon_part(skirt, "cube", theme.ARMOR, scale=(0.1, 0.34, l - 0.9), outline=0.04)
            Entity(parent=skirt, model="cube", color=theme.ARMOR_SHINE, unlit=True, position=(side * 0.055, 0.05, 0.3),
                   scale=(0.02, 0.05, 0.7))
            for zz in (-0.9, 0.9):
                Entity(parent=skirt, model="sphere", color=theme.ARMOR_RIVET, unlit=True,
                       position=(side * 0.06, -0.06, zz), scale=0.08)
        # 약점 1: 뒤쪽 엔진 그릴. 살구색 둥근 판에 틈 세 줄 (뒤에서 맞으면 아프다)
        toon_part(body, "sphere", theme.WEAK, position=(0, 0.72, -l / 2 + 0.2), scale=(1.5, 0.74, 0.5), outline=0.04)
        for gy in (-0.16, 0.0, 0.16):
            Entity(parent=body, model="cube", color=theme.WEAK_DARK, unlit=True,
                   position=(0, 0.72 + gy, -l / 2 - 0.04), scale=(1.0 - abs(gy) * 1.6, 0.06, 0.04))

        # 머리(포탑): 몸보다 큰 돔 (2등신)과 밝은 정수리
        head_y, head_z = TURRET_HEIGHT + 0.35, 0.05
        hx, hy, hz = 1.2, 1.0, 1.15          # 머리 타원체의 반지름 (얼굴 부품을 표면에 붙일 때 쓴다)
        head = toon_part(body, "sphere", main, position=(0, head_y, head_z), scale=(2 * hx, 2 * hy, 2 * hz),
                         outline=0.05)
        self._part_ents["turret"].append(head)
        self._part_marks["turret"] = self._bandage(body, (0.62, head_y + 0.62, head_z + 0.72), (-38, 25, 12), 0.75)
        # 장갑 3: 머리 양옆의 귀마개 장갑 (포탑 옆면). 둥근 은빛 판에 반짝이는 줄
        for side in (-1, 1):
            toon_part(body, "sphere", theme.ARMOR, position=(side * (hx - 0.02), head_y - 0.2, head_z - 0.42),
                      scale=(0.2, 0.62, 0.68), outline=0.04)
            Entity(parent=body, model="sphere", color=theme.ARMOR_SHINE, unlit=True,
                   position=(side * (hx + 0.07), head_y - 0.08, head_z - 0.34), scale=(0.05, 0.1, 0.26))
            Entity(parent=body, model="sphere", color=theme.ARMOR_RIVET, unlit=True,
                   position=(side * (hx + 0.07), head_y - 0.36, head_z - 0.46), scale=0.08)
        # 약점 2: 머리 꼭대기 해치. 살구색 둥근 뚜껑과 손잡이 (위에서 떨어지는 포탄에 아프다)
        toon_part(body, "sphere", theme.WEAK, position=(0, head_y + hy - 0.05, head_z - 0.2), scale=(0.66, 0.16, 0.66),
                  outline=0.035)
        Entity(parent=body, model="sphere", color=theme.WEAK_DARK, unlit=True,
               position=(0, head_y + hy + 0.04, head_z - 0.2), scale=(0.24, 0.08, 0.1))
        Entity(parent=body, model="sphere", color=light, unlit=True, position=(0, head_y + 0.62, head_z - 0.1),
               scale=(1.5, 0.74, 1.45))

        def on_head(x: float, y: float, lift: float = 0.0) -> tuple[float, float, float]:
            """머리 앞면 위의 점: 가로 x, 세로 y(머리 중심 기준)에서 타원체 표면까지 나간 위치."""
            inside = max(0.0, 1 - (x / hx) ** 2 - (y / hy) ** 2)
            return (x, head_y + y, head_z + hz * math.sqrt(inside) + lift)

        # 장갑 4: 포탑 앞면 (판정에서 가장 두꺼운 곳, 피해 0.5배). 눈 위의 이마 가리개와 포신 뿌리의 둥근 방패로
        # 얼굴은 가리지 않으면서 앞이 단단해 보이게 한다
        toon_part(body, "sphere", theme.ARMOR, position=on_head(0, 0.66, -0.06), scale=(1.5, 0.3, 0.42), outline=0.04)
        Entity(parent=body, model="sphere", color=theme.ARMOR_SHINE, unlit=True, position=on_head(-0.3, 0.7, 0.13),
               scale=(0.42, 0.06, 0.06))
        for rx in (-0.62, 0.62):
            Entity(parent=body, model="sphere", color=theme.ARMOR_RIVET, unlit=True, position=on_head(rx, 0.62, 0.1),
                   scale=0.09)
        toon_part(body, "sphere", theme.ARMOR, position=on_head(0, -0.3, -0.02), scale=(0.95, 0.62, 0.3), outline=0.04)
        for rx in (-0.34, 0.34):
            Entity(parent=body, model="sphere", color=theme.ARMOR_RIVET, unlit=True, position=on_head(rx, -0.3, 0.12),
                   scale=0.08)
        # 귀: 세모난 큰 귀. 뒤는 몸 색, 앞은 분홍 속귀. 살짝 바깥으로 기울인다
        # 외곽선은 toon_part와 같은 방식 (조금 큰 원뿔의 뒷면만 그림). 원뿔 메시는 엔티티마다 따로 만든다
        for side in (-1, 1):
            ear = Entity(parent=body, position=(side * 0.8, head_y + 0.6, head_z - 0.05), rotation=(0, 0, side * 24))
            shell = Entity(parent=ear, model=Cone(12, radius=0.6, height=1.2), color=theme.OUTLINE, unlit=True,
                           scale=(1.0, 1.0, 0.6), position=(0, -0.04, 0))
            shell.setAttrib(CullFaceAttrib.makeReverse())
            Entity(parent=ear, model=Cone(12, radius=0.53, height=1.08), color=main, unlit=True, scale=(1.0, 1.0, 0.5))
            Entity(parent=ear, model=Cone(12, radius=0.35, height=0.74), color=theme.rgb(255, 196, 212), unlit=True,
                   scale=(1.0, 1.0, 0.4), position=(0, 0.06, 0.13))
        # 리본: 왼쪽 귀 아래에 매단 나비 모양 (동그란 날개 둘 + 매듭)
        bx, by, bz = -0.95, head_y + 0.52, head_z + 0.42
        for dx in (-0.2, 0.2):
            toon_part(body, "sphere", bow, position=(bx + dx, by, bz), scale=(0.36, 0.3, 0.2), outline=0.04)
        Entity(parent=body, model="sphere", color=white, unlit=True, position=(bx, by, bz + 0.06), scale=(0.16, 0.16, 0.16))
        # 얼굴 (앞쪽): 큼직한 눈에 눈빛 두 개, 넓은 볼 터치. 포신이 코 자리에서 나온다
        for side in (-1, 1):
            Entity(parent=body, model="sphere", color=theme.TANK_EYE, unlit=True,
                   position=on_head(side * 0.56, 0.12, -0.03), scale=(0.4, 0.54, 0.2))
            Entity(parent=body, model="sphere", color=white, unlit=True,
                   position=on_head(side * 0.56 + 0.07, 0.25, 0.05), scale=(0.16, 0.19, 0.08))
            Entity(parent=body, model="sphere", color=white, unlit=True,
                   position=on_head(side * 0.56 - 0.07, 0.0, 0.06), scale=(0.08, 0.09, 0.05))
            Entity(parent=body, model="sphere", color=theme.BLUSH, unlit=True,
                   position=on_head(side * 0.86, -0.24, -0.04), scale=(0.36, 0.2, 0.14))
        # 꼬리: 뒤에서 위로 말려 올라가는 구슬 줄, 끝은 흰색. update에서 좌우로 살랑거린다
        self.tail = Entity(parent=body, position=(0, 0.95, -l / 2 + 0.2))
        tail_points = [((0, 0.0, -0.12), 0.46), ((0, 0.26, -0.36), 0.42), ((0, 0.6, -0.5), 0.4), ((0, 0.96, -0.5), 0.38)]
        for pos, size in tail_points:
            toon_part(self.tail, "sphere", main, position=pos, scale=(size, size, size), outline=0.04)
        toon_part(self.tail, "sphere", white, position=(0, 1.3, -0.4), scale=(0.46, 0.46, 0.46), outline=0.04)

        # 차례 표시 (Q-029): 이름표 위에서 아래를 가리키며 통통 튀는 큰 화살표.
        # 예전 작은 마름모(지름 0.76 m)는 멀리서 잘 안 보여서, 외곽선 있는 굵은 화살표로 바꾸고 이름표(3.6 m) 위에 띄운다.
        # 화살표 모양은 marker 원점이 끝(아래 뾰족한 곳)이고 위로 몸통이 뻗는다.
        self.marker = Entity(parent=self, y=MARKER_Y, enabled=False)
        # 화살촉: Mesh는 엔티티 하나에만 붙으므로(reparent) 몸체와 외곽선 원뿔을 따로 만든다
        Entity(parent=self.marker, model=Cone(16, radius=0.75, height=1.0), color=theme.ACCENT, unlit=True,
               position=(0, 1.0, 0), rotation=(180, 0, 0))
        tip_shell = Entity(parent=self.marker, model=Cone(16, radius=0.86, height=1.16), color=theme.OUTLINE,
                           unlit=True, position=(0, 1.04, 0), rotation=(180, 0, 0))
        tip_shell.setAttrib(CullFaceAttrib.makeReverse())
        toon_part(self.marker, "cube", theme.ACCENT, position=(0, 1.75, 0), scale=(0.6, 1.5, 0.6), outline=0.08)
        # 몸통의 흰 띠: 어느 쪽에서 봐도 화살표가 하늘·지형 색에 묻히지 않게
        Entity(parent=self.marker, model="cube", color=theme.rgb(255, 255, 255), unlit=True,
               position=(0, 2.0, 0), scale=(0.62, 0.2, 0.62))
        self._clock = tank_id * 1.3     # 탱크마다 움직임이 어긋나게 시작 시각을 다르게 둔다
        # 포신 (S-041): 포탑 회전 중심(바닥 위 MUZZLE_HEIGHT)에서 turret.rotation_y로 좌우, pivot.rotation_x로
        # 높낮이를 정한다 (Ursina는 rotation_x가 +면 앞이 아래로 숙는다). barrel은 포신 끝 자리이고, 포신 모양은
        # 그 자리에서 뒤로 뻗는다. 포신 끝 = core.trajectory.muzzle_position과 같은 점.
        self.turret = Entity(parent=self, position=(0.0, trajectory.MUZZLE_HEIGHT, 0.0))
        self.barrel_pivot = Entity(parent=self.turret)
        self.barrel = Entity(parent=self.barrel_pivot, z=trajectory.BARREL_LENGTH)
        # 짧고 통통한 흰 포신 + 나팔처럼 벌어진 포구 (몸 색 띠)
        tube = toon_part(self.barrel, "sphere", theme.rgb(250, 252, 255), position=(0, 0, -BARREL_LENGTH / 2 - 0.1),
                         scale=(0.42, 0.42, BARREL_LENGTH + 0.3), outline=0.045)
        self._part_ents["barrel"].append(tube)
        self._part_marks["barrel"] = self._bandage(self.barrel, (0, 0.2, -BARREL_LENGTH / 2), (90, 0, 0), 0.6)
        toon_part(self.barrel, "sphere", main, position=(0, 0, -0.18), scale=(0.56, 0.56, 0.42), outline=0.045)
        Entity(parent=self.barrel, model="sphere", color=theme.TANK_EYE, unlit=True, position=(0, 0, 0.0),
               scale=(0.34, 0.34, 0.16))
        self.axes: AxisArrows | None = None
        self.set_aim(0.0, 0.0)   # 포탑 정면, 포신 수평 (S-041: 실제 각은 매 프레임 TankState로)
        self.label: Entity | None = None
        self._label_text: Text | None = None
        self._label_hp_bar: Entity | None = None

    @staticmethod
    def _bandage(parent, position, rotation, size: float) -> Entity:
        """부서진 부위에 붙는 X자 반창고. 처음에는 숨겨 둔다."""
        mark = Entity(parent=parent, position=position, rotation=rotation, enabled=False)
        for tilt in (45, -45):
            Entity(parent=mark, model="cube", color=theme.OUTLINE, unlit=True, rotation=(0, 0, tilt),
                   scale=(size + 0.08, size * 0.3 + 0.08, 0.03))
            Entity(parent=mark, model="cube", color=theme.BANDAGE, unlit=True, rotation=(0, 0, tilt),
                   scale=(size, size * 0.3, 0.05))
        return mark

    def set_broken(self, part: str, broken: bool = True) -> None:
        """부위 하나를 부서진 모습으로 바꾸거나 되돌린다. 모르는 부위 이름은 무시한다.

        부서지면 그 부위가 회색이 되고 X자 반창고가 붙으며, update에서 그 자리에 검은 연기가 난다.
        """
        part = part_name(part)
        if part == "tracks":
            # 규칙 쪽은 궤도를 한 부위("tracks")로 본다. 어느 쪽인지 모르면 양쪽 다 바꾼다
            self.set_broken("track_l", broken)
            self.set_broken("track_r", broken)
            return
        if part not in self._part_ents or (part in self._broken) == broken:
            return
        for ent in self._part_ents[part]:
            if broken:
                ent.original_color = ent.color
                ent.color = theme.BROKEN
            else:
                ent.color = getattr(ent, "original_color", ent.color)
        self._part_marks[part].enabled = broken
        (self._broken.add if broken else self._broken.discard)(part)

    def broken_parts(self) -> set[str]:
        """지금 부서진 모습인 부위들."""
        return set(self._broken)

    def set_pose(self, pos: Vec3, yaw_deg: float) -> None:
        """월드 위치와 게임 yaw를 반영한다."""
        self.position = to_u(pos)
        self.rotation_y = yaw_to_rotation_y(yaw_deg)

    def recoil(self) -> None:
        """발사 반동: 포신이 뒤로 0.35 m 밀렸다가 돌아온다."""
        self.barrel.z = trajectory.BARREL_LENGTH - 0.35
        self.barrel.animate_z(trajectory.BARREL_LENGTH, duration=0.35)

    def set_marker(self, visible: bool) -> None:
        """차례 표시 화살표를 켜고 끈다."""
        self.marker.enabled = visible

    def update(self) -> None:
        """숨 쉬듯 몸을 살짝 부풀리고 꼬리를 흔든다. 차례 표시 마름모는 돌리며 위아래로 띄운다."""
        self._clock += time.dt
        breath = math.sin(self._clock * 3.2)
        # 위로 늘어날 때 옆으로는 조금 줄어들게 해서 말랑한 느낌을 낸다
        self.body.scale = (1 - 0.012 * breath, 1 + 0.025 * breath, 1 - 0.012 * breath)
        self.tail.rotation_y = 18 * math.sin(self._clock * 2.4)
        self.tail.rotation_x = 6 * math.sin(self._clock * 1.7)
        if self._broken:
            # 부서진 부위에서 0.45초마다 검은 연기 한 덩이
            self._smoke_clock += time.dt
            if self._smoke_clock >= 0.45:
                self._smoke_clock = 0.0
                from client import effects
                for part in self._broken:
                    wp = self._part_marks[part].world_position
                    effects.Puff((wp.x, wp.y, wp.z), size=0.35, grow=2.4, life=1.0, rise=1.6,
                                 col=(0.35, 0.33, 0.42, 0.7))
        if self.marker.enabled:
            # 천천히 돌면서 위아래로 튄다 (움직임이 있어야 눈에 띈다)
            self.marker.rotation_y = self._clock * 90
            self.marker.y = marker_height(self._clock)

    def set_aim(self, turret_deg: float, pitch_deg: float) -> None:
        """포탑 회전각(오른쪽 +)과 포신 앙각(위 +)을 반영한다. 좌표축 화살표는 barrel_pivot에 붙어 있어 저절로 같이 돈다."""
        self.turret.rotation_y = turret_deg
        self.barrel_pivot.rotation_x = -pitch_deg

    def show_axes(self, visible: bool) -> None:
        """수식 좌표축 화살표를 켜고 끈다. 차례인 탱크에만 보인다."""
        if visible and self.axes is None:
            # 포신 회전축(포탑 회전 중심)에 붙인다: x 화살표가 포신과 겹치고, 포신을 돌리면 같이 돈다 (Q-017)
            self.axes = AxisArrows(parent=self.barrel_pivot)
        if self.axes is not None:
            self.axes.enabled = visible

    def set_label(self, text: str | None, hp_ratio: float = 1.0, bar_color=None) -> None:
        """머리 위 이름표 (상대 탱크용: 이름 · 거리, 아래에 HP 막대). None이면 숨긴다.

        bar_color를 주면 HP 막대 색을 바꾼다 (2대2에서 아군은 민트, S-038).
        """
        if text is None:
            if self.label:
                self.label.enabled = False
            return
        if self.label is None:
            # 항상 카메라를 보는 이름표 뿌리. 글과 HP 막대를 따로 붙여 크기를 m 단위로 맞춘다
            self.label = Entity(parent=self, position=(0, 3.6, 0), billboard=True)
            from ursina.models.procedural.quad import Quad
            Entity(parent=self.label, model=Quad(radius=0.3, aspect=4.2 / 1.5), scale=(4.2, 1.5), y=-0.15, z=0.02,
                   color=theme.PANEL)
            self._label_text = Text(text, parent=self.label, scale=28, origin=(0, 0), y=0.15, color=theme.TEXT)
            Entity(parent=self.label, model="quad", origin=(-0.5, 0), position=(-1.8, -0.5, 0.01),
                   scale=(3.6, 0.22), color=theme.BAR_BG)
            self._label_hp_bar = Entity(parent=self.label, model="quad", origin=(-0.5, 0), position=(-1.8, -0.5, 0),
                                        scale=(3.6, 0.22), color=theme.DANGER)
        self.label.enabled = True
        self._label_text.text = text
        self._label_hp_bar.scale_x = max(0.001, 3.6 * max(0.0, min(1.0, hp_ratio)))
        self._label_hp_bar.color = bar_color if bar_color is not None else theme.DANGER


class PathLine(Entity):
    """점선 궤적 (미리보기는 주황, 유령 궤적은 흰색). 앞 일부만 진하게 보여 줄 수 있다."""

    def __init__(self, line_color, spacing: float = 1.0, thickness: float = 5, **kwargs):
        super().__init__(**kwargs)
        self.line_color = line_color
        self.spacing = spacing
        self.thickness = thickness
        self.bright = Entity(parent=self, unlit=True)
        self.faint = Entity(parent=self, unlit=True)
        self.end_marker = Entity(parent=self, model="sphere", scale=0.5, color=line_color, unlit=True, enabled=False)

    def set_points(self, points: Sequence[Vec3], bright_ratio: float = 1.0, mark_end: bool = False) -> None:
        """궤적 점들로 점선을 다시 만든다. bright_ratio 뒤쪽은 흐리게 (0이면 전부 흐림)."""
        pts = resample_path(list(points), self.spacing)
        cut = max(0, min(len(pts), int(round(len(pts) * bright_ratio))))
        self._fill(self.bright, pts[:cut], self.line_color)
        faint = color.rgba(self.line_color.r, self.line_color.g, self.line_color.b, 0.18)
        self._fill(self.faint, pts[max(0, cut - 1):] if bright_ratio < 1.0 else [], faint)
        self.end_marker.enabled = bool(mark_end and pts)
        if pts:
            self.end_marker.position = to_u(pts[-1])

    def _fill(self, ent: Entity, pts: list[Vec3], col) -> None:
        """한 엔티티에 점선 메시를 채운다. 점이 모자라면 숨긴다."""
        segs = dash_segments(pts, dash=1, gap=1)
        if len(segs) < 2:
            ent.enabled = False
            return
        ent.model = Mesh(vertices=segs, mode="line", thickness=self.thickness, static=False)
        ent.color = col
        ent.enabled = True

    def clear(self) -> None:
        """점선을 지운다."""
        self.bright.enabled = False
        self.faint.enabled = False
        self.end_marker.enabled = False


def make_points(samples: Iterable[tuple[float, Vec3]]) -> list[Vec3]:
    """재생 샘플에서 위치만 뽑는다."""
    return [p for _, p in samples]


# ---------------------------------------------------------------------------
# 하늘, 구름, 바다, 안개 (배경)
# ---------------------------------------------------------------------------


def sky_gradient_rows(height: int = 256) -> list[tuple[int, int, int]]:
    """하늘 그라데이션의 줄별 색 (위 → 아래). 꼭대기 진한 하늘색, 지평선 근처 거의 흰색.

    지평선 아래(맨 아래 1/4)는 지평선 색을 그대로 둔다.
    """
    rows = []
    for r in range(height):
        k = r / (height - 1)            # 0 = 꼭대기, 1 = 맨 아래
        if k < 0.45:
            a, b, t = theme.SKY_TOP, theme.SKY_MID, k / 0.45
        elif k < 0.75:
            a, b, t = theme.SKY_MID, theme.SKY_HORIZON, (k - 0.45) / 0.30
        else:
            a, b, t = theme.SKY_HORIZON, theme.SKY_HORIZON, 0.0
        rows.append(tuple(round(a[c] + (b[c] - a[c]) * t) for c in range(3)))
    return rows


def cloud_layout(seed: int, count: int = 14) -> list[tuple[float, float, float, float]]:
    """구름 덩어리 배치 (x, y, z, 크기). 지도 바깥 둘레 하늘에 고르게 흩어 놓는다. seed가 같으면 같은 하늘."""
    import random
    rng = random.Random(seed * 7919 + 17)
    out = []
    for k in range(count):
        ang = 2 * math.pi * (k + rng.random() * 0.6) / count
        dist = rng.uniform(110, 190)
        out.append((math.cos(ang) * dist, rng.uniform(32, 60), math.sin(ang) * dist, rng.uniform(9, 18)))
    return out


class Backdrop(Entity):
    """하늘 돔, 해, 구름, 지도 밖 호수, 안개. 판 시작 때 한 번 만든다."""

    def __init__(self, seed: int, size: float, **kwargs):
        super().__init__(**kwargs)
        from PIL import Image
        from ursina import Texture, scene

        # 하늘 돔: 세로 그라데이션 그림을 안쪽에서 보이게 붙인다
        rows = sky_gradient_rows()
        img = Image.new("RGB", (4, len(rows)))
        for r, rgb in enumerate(rows):
            for c in range(4):
                img.putpixel((c, r), rgb)
        self.sky = Entity(parent=self, model="sky_dome", texture=Texture(img), scale=800, double_sided=True,
                          unlit=True)
        # 해: 밝은 원 두 겹 (빛번짐)
        sun_pos = UVec3(-260, 230, 340)
        Entity(parent=self, model="sphere", position=sun_pos, scale=60, color=theme.rgb(255, 252, 235), unlit=True)
        Entity(parent=self, model="sphere", position=sun_pos, scale=110, color=theme.rgb(255, 250, 225, 70),
               unlit=True)
        # 구름: 납작한 구 여러 개를 뭉쳐 몽실몽실하게, 아랫면은 살짝 푸른 그늘
        for x, y, z, s in cloud_layout(seed):
            root = Entity(parent=self, position=(x, y, z), billboard=False)
            for dx, dy, ds in ((0, 0, 1.0), (-0.8, -0.15, 0.7), (0.85, -0.1, 0.75), (0.3, 0.35, 0.65), (-0.35, 0.3, 0.6)):
                Entity(parent=root, model="sphere", position=(dx * s, dy * s, 0), scale=(ds * s * 1.4, ds * s * 0.8, ds * s),
                       color=theme.CLOUD, unlit=True)
            Entity(parent=root, model="sphere", position=(0, -0.3 * s, 0), scale=(s * 2.4, s * 0.35, s * 1.1),
                   color=theme.CLOUD_SHADE, unlit=True)
        # 지도 밖 바닥: 넓은 호수 판 (지형 가장자리 아래로 살짝 내려 둔다)
        Entity(parent=self, model="plane", scale=size * 8, y=-0.6, color=theme.SEA, unlit=True)
        # 안개: 먼 곳을 하늘색으로 흐리게
        scene.fog_color = theme.FOG
        scene.fog_density = (90, 320)
