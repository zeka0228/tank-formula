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
DEFAULT_BARREL_PITCH = 10.0        # 수식이 없을 때 포신 기본 앙각 (도)

# 지형 색: 낮은 곳(진한 초록) → 높은 곳(밝은 황록)
LOW_COLOR = (0.30, 0.45, 0.25)
HIGH_COLOR = (0.62, 0.68, 0.40)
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
            shade = 0.55 + 0.45 * light
            # 평지에서도 단조롭지 않게 칸마다 아주 약한 체크 무늬를 넣는다
            check = 0.03 if (i // 5 + j // 5) % 2 else 0.0
            k = (h - hmin) / span
            rgb = [(LOW_COLOR[c] + (HIGH_COLOR[c] - LOW_COLOR[c]) * k + check) * shade for c in range(3)]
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

# 색 규칙 (UI 목업 v2): 내 탱크 파랑, 상대 빨강, 미리보기 주황, 유령 흰색
TANK_COLORS = [color.rgb32(70, 120, 210), color.rgb32(200, 70, 60)]
PREVIEW_COLOR = color.rgb32(255, 140, 50)
GHOST_COLOR = color.rgba32(255, 255, 255, 150)
AXIS_COLORS = {"x": color.rgb32(240, 90, 90), "y": color.rgb32(110, 220, 120), "z": color.rgb32(90, 160, 255)}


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
    """수식 좌표축 화살표 (목업 11번): x 정면 빨강, y 위 초록, z 오른쪽 파랑. 탱크와 같이 돈다."""

    LENGTH = 2.2

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # 로컬 좌표 (모형 기준): 정면 = +z, 오른쪽 = +x, 위 = +y
        specs = [
            ("x", "x 정면", (0, 0, 1), (90, 0, 0)),
            ("y", "y 위", (0, 1, 0), (0, 0, 0)),
            ("z", "z 오른쪽", (1, 0, 0), (0, 0, -90)),
        ]
        for key, label, direction, rot in specs:
            d = UVec3(*direction)
            col = AXIS_COLORS[key]
            # 화살대: 원점에서 방향으로 늘인 가는 상자
            shaft = Entity(parent=self, model="cube", color=col, unlit=True,
                           position=d * self.LENGTH / 2,
                           scale=UVec3(0.06, 0.06, 0.06) + UVec3(abs(d.x), abs(d.y), abs(d.z)) * (self.LENGTH - 0.06))
            shaft.always_on_top = False
            # 화살촉: 원뿔 (기본 원뿔은 +y를 향하므로 rot으로 돌린다)
            Entity(parent=self, model=Cone(8, radius=0.18, height=0.45), color=col, unlit=True,
                   position=d * self.LENGTH, rotation=rot)
            # 글자를 직접 billboard로 만들면 뒤집혀 보이므로, billboard 뿌리 아래에 글자를 붙인다
            # 지형에 가려 글자 아래쪽이 잘리지 않도록 항상 위에 그린다
            holder = Entity(parent=self, position=d * (self.LENGTH + 0.6) + UVec3(0, 0.25, 0), billboard=True)
            Text(label, parent=holder, scale=22, color=col, origin=(0, 0), always_on_top=True)


class TankView(Entity):
    """탱크 한 대: 차체, 포탑, 포신, (내 탱크면) 좌표축, (상대면) 머리 위 이름표."""

    def __init__(self, tank_id: int, name: str, index: int, **kwargs):
        super().__init__(**kwargs)
        self.tank_id = tank_id
        body_color = TANK_COLORS[index % len(TANK_COLORS)]
        dark = body_color.tint(-0.35)
        w, h, l = HULL_SIZE
        # 차체와 궤도
        Entity(parent=self, model="cube", color=body_color, position=(0, 0.25 + h / 2, 0), scale=(w, h, l))
        for side in (-1, 1):
            Entity(parent=self, model="cube", color=dark, position=(side * (w / 2 + 0.05), 0.35, 0), scale=(0.35, 0.7, l + 0.2))
        # 포탑 돔
        Entity(parent=self, model="sphere", color=body_color.tint(0.08), position=(0, TURRET_HEIGHT, 0.2),
               scale=(1.5, 0.9, 1.7))
        # 포신: 포신 끝(MUZZLE_LOCAL)을 회전 중심으로 두고 뒤로 뻗는다.
        # turret.rotation_y로 좌우, barrel.rotation_x로 앙각 (Ursina는 rotation_x가 +면 앞이 아래로 숙는다)
        self.turret = Entity(parent=self, position=MUZZLE_LOCAL)
        self.barrel = Entity(parent=self.turret)
        Entity(parent=self.barrel, model="cube", color=dark, position=(0, 0, -BARREL_LENGTH / 2),
               scale=(0.2, 0.2, BARREL_LENGTH))
        self.set_aim(0.0, DEFAULT_BARREL_PITCH)
        self.axes: AxisArrows | None = None
        self.label: Entity | None = None
        self._label_text: Text | None = None
        self._label_hp_bar: Entity | None = None

    def set_pose(self, pos: Vec3, yaw_deg: float) -> None:
        """월드 위치와 게임 yaw를 반영한다."""
        self.position = to_u(pos)
        self.rotation_y = yaw_to_rotation_y(yaw_deg)

    def set_aim(self, turret_deg: float, pitch_deg: float) -> None:
        """포탑 회전각(오른쪽 +)과 포신 앙각(위 +)을 반영한다."""
        self.turret.rotation_y = turret_deg
        self.barrel.rotation_x = -pitch_deg

    def show_axes(self, visible: bool) -> None:
        """수식 좌표축 화살표를 켜고 끈다. 차례인 탱크에만 보인다."""
        if visible and self.axes is None:
            # 탱크 왼쪽 앞에 둔다 (카메라가 뒤 왼쪽 위라 잘 보이는 자리)
            self.axes = AxisArrows(parent=self, position=(-3.6, 1.0, 0.0))
        if self.axes is not None:
            self.axes.enabled = visible

    def set_label(self, text: str | None, hp_ratio: float = 1.0) -> None:
        """머리 위 이름표 (상대 탱크용: 이름 · 거리, 아래에 HP 막대). None이면 숨긴다."""
        if text is None:
            if self.label:
                self.label.enabled = False
            return
        if self.label is None:
            # 항상 카메라를 보는 이름표 뿌리. 글과 HP 막대를 따로 붙여 크기를 m 단위로 맞춘다
            self.label = Entity(parent=self, position=(0, 3.6, 0), billboard=True)
            Entity(parent=self.label, model="quad", scale=(4.2, 1.5), y=-0.15, z=0.02,
                   color=color.rgba32(20, 30, 45, 200))
            self._label_text = Text(text, parent=self.label, scale=28, origin=(0, 0), y=0.15)
            Entity(parent=self.label, model="quad", origin=(-0.5, 0), position=(-1.8, -0.5, 0.01),
                   scale=(3.6, 0.22), color=color.rgba32(255, 255, 255, 60))
            self._label_hp_bar = Entity(parent=self.label, model="quad", origin=(-0.5, 0), position=(-1.8, -0.5, 0),
                                        scale=(3.6, 0.22), color=color.rgb32(220, 80, 70))
        self.label.enabled = True
        self._label_text.text = text
        self._label_hp_bar.scale_x = max(0.001, 3.6 * max(0.0, min(1.0, hp_ratio)))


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


class ShellView(Entity):
    """날아가는 포탄과 꼬리 궤적."""

    TRAIL_MAX = 120

    def __init__(self, **kwargs):
        super().__init__(model="sphere", color=color.rgb32(255, 220, 120), scale=0.45, unlit=True, **kwargs)
        self.trail_points: list[Vec3] = []
        self.trail = Entity(unlit=True, color=color.rgba32(255, 200, 120, 170))

    def move_to(self, pos: Vec3) -> None:
        """포탄을 옮기고 꼬리에 점을 더한다."""
        self.position = to_u(pos)
        if not self.trail_points or math.dist(self.trail_points[-1], pos) > 0.3:
            self.trail_points.append(pos)
            self.trail_points = self.trail_points[-self.TRAIL_MAX:]
        if len(self.trail_points) >= 2:
            self.trail.model = Mesh(vertices=self.trail_points, mode="line", thickness=3, static=False)

    def remove(self) -> None:
        """포탄과 꼬리를 지운다."""
        destroy(self.trail)
        destroy(self)


class Explosion(Entity):
    """착탄 폭발: 커지면서 투명해지는 구. 0.8초 뒤 스스로 사라진다."""

    DURATION = 0.8

    def __init__(self, pos: Vec3, big: bool = False, **kwargs):
        super().__init__(model="sphere", position=to_u(pos), color=color.rgba32(255, 170, 60, 230),
                         scale=0.5, unlit=True, **kwargs)
        self.age = 0.0
        self.max_scale = 7.0 if big else 4.5

    def update(self) -> None:
        """매 프레임 크기와 투명도를 바꾼다."""
        self.age += time.dt
        k = min(1.0, self.age / self.DURATION)
        self.scale = 0.5 + (self.max_scale - 0.5) * (1 - (1 - k) ** 3)
        self.color = color.rgba(1.0, 0.65 - 0.4 * k, 0.25, 0.9 * (1 - k))
        if k >= 1.0:
            destroy(self)


def make_points(samples: Iterable[tuple[float, Vec3]]) -> list[Vec3]:
    """재생 샘플에서 위치만 뽑는다."""
    return [p for _, p in samples]
