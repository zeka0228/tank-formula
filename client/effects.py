"""포탄, 궤적 꼬리, 포구 화염, 폭발, 파편, 연기 같은 시각 효과 (06 렌더링과 UI · 비행 연출). 담당: 에이전트 D.

위쪽 순수 계산 함수(입자 운동, 색 보간, 고리 메시)는 ursina 없이 테스트한다.
아래쪽 엔티티들은 스스로 update에서 움직이다가 수명이 끝나면 사라진다.
효과는 모두 화면 연출일 뿐이고 게임 결과(착탄 위치, 피해)는 호스트 Event를 따른다.
"""

from __future__ import annotations

import math
import random
from typing import Sequence

from core.types import Vec3

GRAVITY = 18.0   # 파편이 떨어지는 가속도 (m/s², 실제보다 크게 해서 경쾌하게)


def ballistic_step(pos: Vec3, vel: Vec3, dt: float, gravity: float = GRAVITY,
                   drag: float = 0.0) -> tuple[Vec3, Vec3]:
    """입자 하나를 dt초 진행한다 (중력 + 공기 저항). (새 위치, 새 속도)."""
    k = max(0.0, 1.0 - drag * dt)
    vx, vy, vz = vel[0] * k, (vel[1] - gravity * dt) * k, vel[2] * k
    return (pos[0] + vx * dt, pos[1] + vy * dt, pos[2] + vz * dt), (vx, vy, vz)


def life_fraction(age: float, life: float) -> float:
    """수명 중 얼마나 지났는지 (0~1)."""
    if life <= 0:
        return 1.0
    return max(0.0, min(1.0, age / life))


def ease_out(k: float) -> float:
    """빠르게 시작해 천천히 멈추는 보간 (폭발 크기용)."""
    return 1.0 - (1.0 - k) ** 3


def lerp_rgba(a: Sequence[float], b: Sequence[float], k: float) -> tuple[float, ...]:
    """두 RGBA 색 (0~1) 사이를 k로 보간한다."""
    return tuple(a[c] + (b[c] - a[c]) * k for c in range(4))


TRAIL_HOT_POINTS = 28   # 포탄 바로 뒤, 밝게 빛나는 구간의 점 수


def trail_colors(n: int, head=(1.0, 0.99, 0.88, 1.0), mid=(1.0, 0.70, 0.38, 0.9),
                 tail=(1.0, 0.80, 0.90, 0.30), hot: int = TRAIL_HOT_POINTS) -> list[tuple[float, ...]]:
    """꼬리 점 n개의 색. 0번이 가장 오래된 점(출발 쪽), 마지막이 포탄 쪽(밝은 흰 노랑).

    포탄 뒤 hot개 점은 머리(흰 노랑) → 가운데(주황) → 꼬리 색으로 식어 가고,
    그보다 오래된 점은 옅은 분홍 꼬리 색으로 남아 날아온 궤적 전체가 보인다. 출발점에서는 투명해진다.
    """
    if n <= 0:
        return []
    if n == 1:
        return [head]
    out = []
    for i in range(n):
        back = n - 1 - i                       # 포탄에서 몇 점 뒤인지
        if back < hot:
            k = back / hot
            c = lerp_rgba(head, mid, k / 0.4) if k < 0.4 else lerp_rgba(mid, tail, (k - 0.4) / 0.6)
        else:
            c = tail
        # 출발 쪽 끝 6개 점은 서서히 투명하게 (뚝 끊겨 보이지 않게)
        fade = min(1.0, i / 6)
        out.append((c[0], c[1], c[2], c[3] * fade))
    return out


def ribbon_mesh_data(points: Sequence[Vec3], eye: Vec3, width_head: float, width_tail: float):
    """점 목록을 카메라를 향하는 띠(리본) 메시로 바꾼다. (정점, 삼각형).

    선 굵기는 그래픽 카드마다 다르게 그려지므로 (굵은 선을 1 px로만 그리는 드라이버도 있다)
    꼬리는 선 대신 얇은 사각형 띠로 만든다. 각 점에서 진행 방향과 카메라 방향에 모두 수직인
    옆 방향을 구해 양쪽으로 벌린다. 0번 점이 꼬리 끝(width_tail), 마지막 점이 포탄 쪽(width_head).
    정점 순서는 점마다 (왼쪽, 오른쪽)이라 정점 색은 점 색을 두 번씩 쓰면 된다.
    """
    n = len(points)
    if n < 2:
        return [], []
    verts: list[Vec3] = []
    side_prev = (0.0, 1.0, 0.0)
    for i, p in enumerate(points):
        a, b = points[max(0, i - 1)], points[min(n - 1, i + 1)]
        t = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        e = (eye[0] - p[0], eye[1] - p[1], eye[2] - p[2])
        # 옆 방향 = 진행 방향 × 카메라 방향
        sx, sy, sz = t[1] * e[2] - t[2] * e[1], t[2] * e[0] - t[0] * e[2], t[0] * e[1] - t[1] * e[0]
        sl = math.sqrt(sx * sx + sy * sy + sz * sz)
        # 카메라가 진행 방향과 나란하면 옆 방향을 못 정하므로 바로 앞 점의 것을 그대로 쓴다
        side = (sx / sl, sy / sl, sz / sl) if sl > 1e-9 else side_prev
        side_prev = side
        k = i / (n - 1)
        w = (width_tail + (width_head - width_tail) * k) / 2
        verts.append((p[0] - side[0] * w, p[1] - side[1] * w, p[2] - side[2] * w))
        verts.append((p[0] + side[0] * w, p[1] + side[1] * w, p[2] + side[2] * w))
    tris = []
    for i in range(n - 1):
        l0, r0, l1, r1 = 2 * i, 2 * i + 1, 2 * i + 2, 2 * i + 3
        tris.append((l0, r0, r1))
        tris.append((l0, r1, l1))
    return verts, tris


def ring_mesh_data(inner: float, outer: float, segments: int = 32):
    """xz 평면의 납작한 고리 (충격파용). (정점, 삼각형). 위·아래 모두 보이게 쓴다."""
    verts = []
    tris = []
    for k in range(segments):
        a = 2 * math.pi * k / segments
        c, s = math.cos(a), math.sin(a)
        verts.append((c * inner, 0.0, s * inner))
        verts.append((c * outer, 0.0, s * outer))
    for k in range(segments):
        i0, o0 = 2 * k, 2 * k + 1
        i1, o1 = (2 * k + 2) % (2 * segments), (2 * k + 3) % (2 * segments)
        tris.append((i0, o0, o1))
        tris.append((i0, o1, i1))
    return verts, tris


def direction_rotation(d: Vec3) -> tuple[float, float]:
    """방향 벡터 d를 바라보는 Ursina 회전 (rotation_x, rotation_y). 모형의 앞은 +z.

    Ursina: rotation_y = θ이면 정면 (sin θ, 0, cos θ), rotation_x가 +면 아래를 본다.
    """
    horiz = math.hypot(d[0], d[2])
    ry = math.degrees(math.atan2(d[0], d[2])) if horiz > 1e-9 else 0.0
    rx = math.degrees(math.atan2(-d[1], horiz)) if (horiz > 1e-9 or abs(d[1]) > 1e-9) else 0.0
    return rx, ry


def debris_velocities(seed: int, count: int, speed: float) -> list[Vec3]:
    """폭발 파편의 처음 속도들. 위쪽 반구로 흩어진다. seed가 같으면 같은 모양."""
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        a = rng.uniform(0, 2 * math.pi)
        up = rng.uniform(0.45, 1.0)
        s = speed * rng.uniform(0.6, 1.1)
        h = math.sqrt(max(0.0, 1 - up * up))
        out.append((math.cos(a) * h * s, up * s, math.sin(a) * h * s))
    return out


# ---------------------------------------------------------------------------
# Ursina 엔티티
# ---------------------------------------------------------------------------

from ursina import Entity, Mesh, Text, Vec3 as UVec3, camera, color, destroy, time  # noqa: E402
from ursina.models.procedural.cone import Cone  # noqa: E402

from client import theme  # noqa: E402


def _u(v: Vec3) -> UVec3:
    """튜플 좌표를 Ursina Vec3로."""
    return UVec3(v[0], v[1], v[2])


class Puff(Entity):
    """부풀어 오르며 사라지는 연기 한 덩이."""

    def __init__(self, pos: Vec3, size: float = 0.6, grow: float = 2.5, life: float = 0.9,
                 rise: float = 1.2, col=(1.0, 1.0, 1.0, 0.75), drift: Vec3 = (0.0, 0.0, 0.0)):
        super().__init__(model="sphere", position=_u(pos), scale=size, unlit=True, color=color.rgba(*col))
        self.size, self.grow, self.life, self.rise = size, grow, life, rise
        self.base = col
        self.drift = drift
        self.age = 0.0

    def update(self) -> None:
        """커지고 떠오르며 투명해진다."""
        self.age += time.dt
        k = life_fraction(self.age, self.life)
        self.scale = self.size * (1 + (self.grow - 1) * ease_out(k))
        self.y += self.rise * time.dt
        self.x += self.drift[0] * time.dt
        self.z += self.drift[2] * time.dt
        r, g, b, a = self.base
        self.color = color.rgba(r, g, b, a * (1 - k))
        if k >= 1:
            destroy(self)


class Spark(Entity):
    """튀어 나가며 떨어지는 작은 파편 (만화풍 외곽선 없이 밝은 색 정육면체)."""

    def __init__(self, pos: Vec3, vel: Vec3, col, size: float = 0.25, life: float = 1.1):
        super().__init__(model="cube", position=_u(pos), scale=size, color=col, unlit=True,
                         rotation=(random.uniform(0, 360), random.uniform(0, 360), 0))
        self.pos, self.vel, self.life, self.size = pos, vel, life, size
        self.age = 0.0
        self.spin = random.uniform(200, 500)

    def update(self) -> None:
        """중력으로 떨어지며 돌고, 끝날 때 작아진다."""
        self.age += time.dt
        self.pos, self.vel = ballistic_step(self.pos, self.vel, time.dt, drag=0.6)
        self.position = _u(self.pos)
        self.rotation_x += self.spin * time.dt
        self.rotation_z += self.spin * 0.7 * time.dt
        k = life_fraction(self.age, self.life)
        self.scale = self.size * (1 - k * k)
        if k >= 1:
            destroy(self)


class TrailFade(Entity):
    """착탄 뒤에도 잠깐 남아 있다가 옅어지는 궤적 띠. 포탄이 사라질 때 꼬리를 넘겨받는다."""

    def __init__(self, parts: Sequence[Entity], life: float = 1.6):
        super().__init__()
        self.parts, self.life, self.age = list(parts), life, 0.0

    def update(self) -> None:
        """전체를 같은 비율로 투명하게 만들고, 다 사라지면 지운다."""
        self.age += time.dt
        k = life_fraction(self.age, self.life)
        for part in self.parts:
            part.color = color.rgba(1, 1, 1, 1 - k)   # 정점 색에 곱해진다
        if k >= 1:
            for part in self.parts:
                destroy(part)
            destroy(self)


class ShellView(Entity):
    """날아가는 포탄: 외곽선 있는 몸통, 뾰족한 머리, 꼬리 날개, 빛무리, 빛나는 궤적 띠, 땅 그림자."""

    TRAIL_MAX = 400       # 궤적 점 최대 개수 (10초 비행도 끝까지 남는다)
    TRAIL_STEP = 0.35     # 이만큼 움직일 때마다 궤적 점을 하나 더한다 (m)
    PUFF_EVERY = 0.12     # 작은 연기 덩이를 남기는 간격 (초)
    SCALE = 1.7           # 모형 확대 배율 (멀리서도 보이게 실제 포탄보다 크게 그린다)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        from panda3d.core import CullFaceAttrib
        # 몸체 (모형의 앞 = +z). 탱크와 같은 방식의 만화풍 외곽선: 조금 큰 껍데기의 뒷면만 그린다
        self.body = Entity(parent=self, scale=self.SCALE)
        shell_back = Entity(parent=self.body, model="sphere", color=theme.OUTLINE, scale=(0.44, 0.44, 0.92),
                            unlit=True)
        shell_back.setAttrib(CullFaceAttrib.makeReverse())
        Entity(parent=self.body, model="sphere", color=theme.rgb(255, 240, 150), scale=(0.34, 0.34, 0.8), unlit=True)
        # 몸통 가운데 흰 띠와 산호색 머리
        Entity(parent=self.body, model="sphere", color=theme.rgb(255, 255, 255), scale=(0.35, 0.35, 0.16),
               position=(0, 0, 0.05), unlit=True)
        Entity(parent=self.body, model=Cone(10, radius=0.17, height=0.34), color=theme.rgb(255, 112, 130),
               position=(0, 0, 0.33), rotation=(90, 0, 0), unlit=True)
        for k in range(4):
            fin = Entity(parent=self.body, rotation=(0, 0, 90 * k))
            Entity(parent=fin, model="cube", color=theme.ACCENT, position=(0, 0.2, -0.32), scale=(0.05, 0.22, 0.24),
                   unlit=True)
        # 빛무리: 반투명 구 두 겹
        Entity(parent=self, model="sphere", color=theme.rgb(255, 250, 215, 90), scale=1.5, unlit=True)
        Entity(parent=self, model="sphere", color=theme.rgb(255, 205, 130, 40), scale=2.6, unlit=True)
        self.trail_points: list[Vec3] = []
        self.trail = Entity(unlit=True, double_sided=True)
        self.trail_glow = Entity(unlit=True, double_sided=True)
        # 땅 그림자: 포탄 바로 아래 지형 위의 납작한 원. 포탄의 높이와 위치를 읽기 쉽게 한다
        self.shadow = Entity(model="sphere", color=theme.rgb(30, 50, 90, 90), scale=(1.1, 0.02, 1.1), unlit=True,
                             enabled=False)
        self._puff_clock = 0.0
        self._prev: Vec3 | None = None

    def move_to(self, pos: Vec3, ground_y: float | None = None) -> None:
        """포탄을 옮기고, 진행 방향을 보게 돌리고, 궤적 띠와 연기, 그림자를 갱신한다.

        ground_y는 포탄 바로 아래 지형 높이. 주면 그 자리에 그림자를 그린다.
        """
        if self._prev is not None and math.dist(self._prev, pos) > 1e-6:
            d = (pos[0] - self._prev[0], pos[1] - self._prev[1], pos[2] - self._prev[2])
            rx, ry = direction_rotation(d)
            self.rotation = (rx, ry, 0)
        self.body.rotation_z += 540 * time.dt   # 빙글빙글 돌며 날아간다
        self._prev = pos
        self.position = _u(pos)
        if not self.trail_points or math.dist(self.trail_points[-1], pos) > self.TRAIL_STEP:
            self.trail_points.append(pos)
            self.trail_points = self.trail_points[-self.TRAIL_MAX:]
        self._rebuild_trail(pos)
        if ground_y is not None and pos[1] > ground_y:
            self.shadow.enabled = True
            self.shadow.position = _u((pos[0], ground_y + 0.08, pos[2]))
            # 높이 뜰수록 그림자가 작고 옅어진다
            h = min(1.0, (pos[1] - ground_y) / 40.0)
            self.shadow.scale = (1.3 - 0.6 * h, 0.02, 1.3 - 0.6 * h)
        else:
            self.shadow.enabled = False
        self._puff_clock += time.dt
        if self._puff_clock >= self.PUFF_EVERY:
            self._puff_clock = 0.0
            Puff(pos, size=0.22, grow=2.2, life=0.55, rise=0.3, col=(1.0, 1.0, 1.0, 0.45))

    def _rebuild_trail(self, head: Vec3) -> None:
        """궤적 띠 메시를 지금 카메라 위치에 맞춰 다시 만든다 (카메라를 향해야 굵기가 일정해 보인다)."""
        pts = self.trail_points if self.trail_points[-1] == head else self.trail_points + [head]
        if len(pts) < 2:
            return
        cp = camera.world_position
        eye = (cp.x, cp.y, cp.z)
        cols = trail_colors(len(pts))
        twice = [color.rgba(*c) for c in cols for _ in (0, 1)]
        verts, tris = ribbon_mesh_data(pts, eye, 0.36, 0.14)
        self.trail.model = Mesh(vertices=verts, triangles=tris, colors=twice, static=False)
        # 넓고 옅은 띠를 한 겹 더 겹쳐 빛이 번지는 느낌을 낸다
        glow = [color.rgba(c[0], c[1], c[2], c[3] * 0.28) for c in cols for _ in (0, 1)]
        gverts, _ = ribbon_mesh_data(pts, eye, 0.95, 0.4)
        self.trail_glow.model = Mesh(vertices=gverts, triangles=tris, colors=glow, static=False)

    def remove(self) -> None:
        """포탄을 지운다. 궤적 띠는 잠깐 남아서 옅어지고, 연기 덩이는 스스로 사라진다."""
        TrailFade([self.trail, self.trail_glow])
        destroy(self.shadow)
        destroy(self)


class DamagePopup(Entity):
    """피해량 숫자: 맞은 탱크 위에서 떠오르며 사라진다."""

    LIFE = 1.4

    def __init__(self, pos: Vec3, amount: int):
        # 글자를 직접 billboard로 만들면 뒤집혀 보이므로 billboard 뿌리 아래에 붙인다 (scene.AxisArrows와 같음)
        super().__init__(position=_u((pos[0], pos[1] + 4.6, pos[2])), billboard=True)
        self.text = Text(f"-{amount}", parent=self, scale=46, origin=(0, 0), color=theme.DANGER, always_on_top=True)
        self.age = 0.0

    def update(self) -> None:
        """위로 떠오르며 마지막 절반 동안 투명해진다."""
        self.age += time.dt
        k = life_fraction(self.age, self.LIFE)
        self.y += 2.2 * (1 - k) * time.dt
        c = theme.DANGER
        self.text.color = color.rgba(c.r, c.g, c.b, min(1.0, 2 * (1 - k)))
        if k >= 1:
            destroy(self)


class Flash(Entity):
    """짧게 번쩍이는 빛 구."""

    def __init__(self, pos: Vec3, size: float, life: float = 0.18, col=(1.0, 0.97, 0.8, 1.0)):
        super().__init__(model="sphere", position=_u(pos), scale=size * 0.4, unlit=True, color=color.rgba(*col))
        self.size, self.life, self.base = size, life, col
        self.age = 0.0

    def update(self) -> None:
        """빠르게 커지고 사라진다."""
        self.age += time.dt
        k = life_fraction(self.age, self.life)
        self.scale = self.size * (0.4 + 0.6 * ease_out(k))
        r, g, b, a = self.base
        self.color = color.rgba(r, g, b, a * (1 - k))
        if k >= 1:
            destroy(self)


def muzzle_flash(pos: Vec3, direction: Vec3) -> None:
    """발사 순간 포구 화염: 번쩍임 + 앞으로 퍼지는 불꽃 + 연기 고리."""
    Flash(pos, 1.6, life=0.14)
    Flash(pos, 2.6, life=0.25, col=(1.0, 0.7, 0.35, 0.8))
    n = math.sqrt(sum(c * c for c in direction)) or 1.0
    d = tuple(c / n for c in direction)
    for k in range(5):
        a = 2 * math.pi * k / 5
        side = (math.cos(a) * 1.2, math.sin(a) * 0.8 + 0.4, math.sin(a) * 1.2)
        Puff((pos[0] + d[0] * 0.6, pos[1] + d[1] * 0.6, pos[2] + d[2] * 0.6), size=0.3, grow=2.4, life=0.55,
             rise=0.5, col=(0.95, 0.97, 1.0, 0.5),
             drift=(d[0] * 3 + side[0], 0.0, d[2] * 3 + side[2]))
    for v in debris_velocities(random.randrange(1 << 30), 6, 9.0):
        Spark(pos, (v[0] + d[0] * 8, v[1] * 0.4 + d[1] * 8, v[2] + d[2] * 8), theme.rgb(255, 214, 90), size=0.12,
              life=0.35)


class Shockwave(Entity):
    """땅 위로 퍼지는 흰 고리."""

    def __init__(self, pos: Vec3, radius: float, life: float = 0.6):
        verts, tris = ring_mesh_data(0.85, 1.0)
        super().__init__(model=Mesh(vertices=verts, triangles=tris), position=_u((pos[0], pos[1] + 0.15, pos[2])),
                         scale=0.5, color=color.rgba(1, 1, 1, 0.9), unlit=True, double_sided=True)
        self.radius, self.life, self.age = radius, life, 0.0

    def update(self) -> None:
        """커지면서 옅어진다."""
        self.age += time.dt
        k = life_fraction(self.age, self.life)
        self.scale = 0.5 + (self.radius - 0.5) * ease_out(k)
        self.color = color.rgba(1, 1, 1, 0.9 * (1 - k))
        if k >= 1:
            destroy(self)


class Explosion(Entity):
    """착탄 폭발: 번쩍임, 불덩이, 충격파 고리, 파편, 피어오르는 연기. 큰 폭발(직격)은 더 크게.

    이 엔티티 자체는 불덩이이고 나머지 효과는 각자 스스로 사라진다.
    """

    DURATION = 0.6

    def __init__(self, pos: Vec3, big: bool = False, **kwargs):
        super().__init__(model="sphere", position=_u(pos), color=color.rgba(1, 0.8, 0.4, 0.95), scale=0.5,
                         unlit=True, **kwargs)
        self.age = 0.0
        self.max_scale = 6.0 if big else 4.2
        Flash(pos, self.max_scale * 1.3, life=0.2)
        Shockwave(pos, self.max_scale * 1.8)
        seed = random.randrange(1 << 30)
        palette = [theme.rgb(255, 196, 70), theme.rgb(255, 120, 90), theme.rgb(255, 255, 255), theme.ACCENT]
        for k, v in enumerate(debris_velocities(seed, 16 if big else 10, 14.0 if big else 11.0)):
            Spark(pos, v, palette[k % len(palette)], size=0.3 if k % 3 else 0.45)
        rng = random.Random(seed)
        # 연기는 화면을 가리지 않게 작고 옅게, 몇 덩이만
        for _ in range(5 if big else 3):
            off = (rng.uniform(-1.2, 1.2), rng.uniform(0.2, 1.0), rng.uniform(-1.2, 1.2))
            Puff((pos[0] + off[0], pos[1] + off[1], pos[2] + off[2]), size=0.7, grow=2.4, life=1.1,
                 rise=2.0, col=(0.95, 0.97, 1.0, 0.5))

    def update(self) -> None:
        """불덩이가 커지며 노랑 → 산호색으로 바뀌고 사라진다."""
        self.age += time.dt
        k = life_fraction(self.age, self.DURATION)
        self.scale = 0.5 + (self.max_scale - 0.5) * ease_out(k)
        r, g, b, a = lerp_rgba((1.0, 0.92, 0.55, 0.95), (1.0, 0.45, 0.45, 0.0), k)
        self.color = color.rgba(r, g, b, a)
        if k >= 1:
            destroy(self)


def fizzle_puff(pos: Vec3) -> None:
    """폭발하지 않는 끝 (지도 밖, 불발): 작은 연기 한 줌."""
    for k in range(4):
        Puff(pos, size=0.6, grow=2.4, life=1.0, rise=1.0, col=(0.9, 0.92, 0.98, 0.6),
             drift=(math.cos(k * 1.57) * 0.8, 0.0, math.sin(k * 1.57) * 0.8))
