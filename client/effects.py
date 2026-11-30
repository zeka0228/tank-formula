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


def trail_colors(n: int, head=(1.0, 0.98, 0.85, 1.0), mid=(1.0, 0.62, 0.30, 0.85),
                 tail=(1.0, 0.75, 0.85, 0.0)) -> list[tuple[float, ...]]:
    """꼬리 정점 n개의 색. 0번이 가장 오래된 점(꼬리 끝, 투명), 마지막이 포탄 쪽(밝은 노랑).

    꼬리 → 가운데(주황) → 머리(흰 노랑)로 두 구간 보간한다.
    """
    if n <= 0:
        return []
    if n == 1:
        return [head]
    out = []
    for i in range(n):
        k = i / (n - 1)
        out.append(lerp_rgba(tail, mid, k / 0.6) if k < 0.6 else lerp_rgba(mid, head, (k - 0.6) / 0.4))
    return out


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

from ursina import Entity, Mesh, Vec3 as UVec3, color, destroy, time  # noqa: E402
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


class ShellView(Entity):
    """날아가는 포탄: 둥근 몸통, 뾰족한 머리, 꼬리 날개, 빛무리, 그러데이션 꼬리, 연기 자국."""

    TRAIL_MAX = 90
    PUFF_EVERY = 0.045   # 연기 덩이를 남기는 간격 (초)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # 몸체 (모형의 앞 = +z)
        self.body = Entity(parent=self)
        Entity(parent=self.body, model="sphere", color=theme.rgb(255, 236, 140), scale=(0.34, 0.34, 0.8), unlit=True)
        Entity(parent=self.body, model=Cone(10, radius=0.17, height=0.32), color=theme.rgb(255, 120, 90),
               position=(0, 0, 0.35), rotation=(90, 0, 0), unlit=True)
        for k in range(4):
            fin = Entity(parent=self.body, rotation=(0, 0, 90 * k))
            Entity(parent=fin, model="cube", color=theme.ACCENT, position=(0, 0.2, -0.32), scale=(0.04, 0.2, 0.22),
                   unlit=True)
        # 빛무리: 반투명 큰 구 두 겹
        Entity(parent=self, model="sphere", color=theme.rgb(255, 245, 200, 110), scale=1.1, unlit=True)
        Entity(parent=self, model="sphere", color=theme.rgb(255, 200, 120, 50), scale=2.0, unlit=True)
        self.trail_points: list[Vec3] = []
        self.trail = Entity(unlit=True)
        self.trail_glow = Entity(unlit=True)
        self._puff_clock = 0.0
        self._prev: Vec3 | None = None

    def move_to(self, pos: Vec3) -> None:
        """포탄을 옮기고, 진행 방향을 보게 돌리고, 꼬리와 연기를 남긴다."""
        if self._prev is not None and math.dist(self._prev, pos) > 1e-6:
            d = (pos[0] - self._prev[0], pos[1] - self._prev[1], pos[2] - self._prev[2])
            rx, ry = direction_rotation(d)
            self.rotation = (rx, ry, 0)
        self.body.rotation_z += 720 * time.dt   # 회전하며 날아간다
        self._prev = pos
        self.position = _u(pos)
        if not self.trail_points or math.dist(self.trail_points[-1], pos) > 0.25:
            self.trail_points.append(pos)
            self.trail_points = self.trail_points[-self.TRAIL_MAX:]
        if len(self.trail_points) >= 2:
            cols = [color.rgba(*c) for c in trail_colors(len(self.trail_points))]
            self.trail.model = Mesh(vertices=self.trail_points, mode="line", thickness=6, colors=cols, static=False)
            glow = [color.rgba(c.r, c.g, c.b, c.a * 0.35) for c in cols]
            self.trail_glow.model = Mesh(vertices=self.trail_points, mode="line", thickness=16, colors=glow,
                                         static=False)
        self._puff_clock += time.dt
        if self._puff_clock >= self.PUFF_EVERY:
            self._puff_clock = 0.0
            Puff(pos, size=0.35, grow=2.6, life=0.8, rise=0.4, col=(1.0, 1.0, 1.0, 0.55))

    def remove(self) -> None:
        """포탄과 꼬리를 지운다. 연기 덩이는 스스로 사라진다."""
        destroy(self.trail)
        destroy(self.trail_glow)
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
    for k in range(8):
        a = 2 * math.pi * k / 8
        side = (math.cos(a) * 1.2, math.sin(a) * 0.8 + 0.4, math.sin(a) * 1.2)
        Puff((pos[0] + d[0] * 0.6, pos[1] + d[1] * 0.6, pos[2] + d[2] * 0.6), size=0.4, grow=3.0, life=0.7,
             rise=0.6, col=(0.95, 0.97, 1.0, 0.7),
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

    DURATION = 0.9

    def __init__(self, pos: Vec3, big: bool = False, **kwargs):
        super().__init__(model="sphere", position=_u(pos), color=color.rgba(1, 0.8, 0.4, 0.95), scale=0.5,
                         unlit=True, **kwargs)
        self.age = 0.0
        self.max_scale = 7.5 if big else 5.0
        Flash(pos, self.max_scale * 1.3, life=0.2)
        Shockwave(pos, self.max_scale * 1.8)
        seed = random.randrange(1 << 30)
        palette = [theme.rgb(255, 196, 70), theme.rgb(255, 120, 90), theme.rgb(255, 255, 255), theme.ACCENT]
        for k, v in enumerate(debris_velocities(seed, 16 if big else 10, 14.0 if big else 11.0)):
            Spark(pos, v, palette[k % len(palette)], size=0.3 if k % 3 else 0.45)
        rng = random.Random(seed)
        for _ in range(9 if big else 6):
            off = (rng.uniform(-1.5, 1.5), rng.uniform(0, 1.2), rng.uniform(-1.5, 1.5))
            Puff((pos[0] + off[0], pos[1] + off[1], pos[2] + off[2]), size=1.2, grow=3.2, life=1.6,
                 rise=2.2, col=(0.93, 0.95, 1.0, 0.8))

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
