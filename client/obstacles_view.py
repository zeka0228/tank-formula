"""공중 장애물과 링의 모습 (17 공중 장애물과 궤적 보상 · 화면).

이 파일도 items_view.py처럼 두 부분이다.
1. 위쪽 순수 계산 (색, 링 메시, 방패 시각, 미니맵 점): ursina 없이 pytest로 검증한다.
2. 아래쪽 Ursina 엔티티: 장애물 하나(ObstacleView), 링 하나(RingView), 전체를 관리하는 ObstaclesLayer.

모습 (파스텔 톤, 06 그래픽 스타일):
- 떠 있는 벽: 회청색 판, 아래에 옅은 그림자 기둥이 없어 "떠 있다"는 것이 보이게 테두리만 진하게.
- 천장 판: 반투명 하늘빛 유리판. 카메라가 위에서 봐도 아래 탱크가 가려지지 않게 반투명이다.
- 기둥: 모래빛 돌기둥.
- 움직이는 방패: 살구색 판에 흰 줄무늬. 비행 중에는 포탄 시각 t에 맞춰, 평소에는 시계로 왕복한다.
- 공중 기뢰: 짙은 보라 구에 가시, 꼭대기 빨간 불이 깜빡인다.
- 링: 금빛 고리. 포탄이 지나가면 번쩍인다.
"""

from __future__ import annotations

import math
from typing import Sequence

from core import obstacles
from core.obstacles import Layout, Obstacle, Ring
from core.types import Vec3

# ---------------------------------------------------------------------------
# 1. 순수 계산
# ---------------------------------------------------------------------------

# 종류별 색 (0~1 RGB, 알파)
OBSTACLE_RGBA: dict[str, tuple[float, float, float, float]] = {
    "wall": (0.62, 0.68, 0.86, 1.0),      # 회청색
    "ceiling": (0.70, 0.86, 1.0, 0.45),   # 반투명 하늘빛 유리
    "pillar": (0.88, 0.82, 0.68, 1.0),    # 모래빛 돌
    "shield": (1.0, 0.72, 0.52, 1.0),     # 살구색
    "mine": (0.42, 0.34, 0.56, 1.0),      # 짙은 보라
}
RING_RGB = (1.0, 0.84, 0.36)              # 금빛
RING_TUBE = 0.16                          # 링 고리 굵기 (반지름, m)
MAP_RGB = {"ring": RING_RGB, "mine": (0.85, 0.3, 0.45)}   # 미니맵 점 색 (나머지 장애물은 회색)
MAP_ID_BASE = 100_000                     # 미니맵 점 id: 아이템 id와 겹치지 않게 큰 수부터
MINE_BLINK_HZ = 1.2                       # 기뢰 불 깜빡임 (초당)


def obstacle_rgba(kind: str) -> tuple[float, float, float, float]:
    """종류별 색. 모르는 종류는 흰색."""
    return OBSTACLE_RGBA.get(kind, (1.0, 1.0, 1.0, 1.0))


def ursina_rotation_y(yaw_deg: float) -> float:
    """장애물 yaw → Ursina rotation_y. Ursina는 위에서 봐서 시계 방향이라 부호를 뒤집는다 (탱크와 같음).

    rotation_y = -yaw이면 모형의 지역 +x가 월드 (cos yaw, 0, sin yaw) = 장애물 a축이 된다.
    """
    return -yaw_deg


def idle_time(clock: float, ob: Obstacle) -> float:
    """비행이 없을 때 방패를 움직일 시각. 주기로 나눈 나머지라 시계가 커져도 정밀도가 떨어지지 않는다."""
    return clock % ob.period if ob.period > 0 else 0.0


def torus_mesh_data(radius: float, tube: float, segments: int = 32, sides: int = 8):
    """지역 yz 평면에 놓인 고리(법선 = 지역 +x). (정점, 삼각형).

    링 면의 법선이 장애물 a축과 같은 방향이 되도록 x를 법선으로 둔다 (rotation_y = -yaw로 돌린다).
    """
    verts: list[Vec3] = []
    tris: list[tuple[int, int, int]] = []
    for i in range(segments):
        u = 2 * math.pi * i / segments
        for j in range(sides):
            v = 2 * math.pi * j / sides
            r = radius + tube * math.cos(v)
            verts.append((tube * math.sin(v), r * math.cos(u), r * math.sin(u)))
    for i in range(segments):
        for j in range(sides):
            a = i * sides + j
            b = ((i + 1) % segments) * sides + j
            c = ((i + 1) % segments) * sides + (j + 1) % sides
            d = i * sides + (j + 1) % sides
            tris.append((a, b, c))
            tris.append((a, c, d))
    return verts, tris


def map_dots(layout: Layout) -> list[tuple[int, tuple[float, float, float], float, float]]:
    """미니맵 점 목록 (id, rgb, x, z). 장애물은 회색, 기뢰는 붉은색, 링은 금색."""
    dots = []
    for ob in layout.obstacles:
        rgb = MAP_RGB.get(ob.kind, (0.55, 0.55, 0.62))
        dots.append((MAP_ID_BASE + ob.id, rgb, ob.center[0], ob.center[2]))
    for ring in layout.rings:
        dots.append((MAP_ID_BASE + 1000 + ring.id, MAP_RGB["ring"], ring.center[0], ring.center[2]))
    return dots


def crossed_rings(layout: Layout, a: Vec3, b: Vec3) -> list[int]:
    """포탄이 a → b로 움직이는 동안 지나간 링 id들 (재생 중 번쩍임용)."""
    return [r.id for r in layout.rings if obstacles.ring_crossed(r, a, b)]


# ---------------------------------------------------------------------------
# 2. Ursina 엔티티
# ---------------------------------------------------------------------------

from ursina import Entity, Mesh, color, destroy  # noqa: E402
from ursina import Vec3 as UVec3  # noqa: E402

from client import effects, scene  # noqa: E402


class ObstacleView(Entity):
    """장애물 하나. 방패는 set_time으로 위치를 옮긴다."""

    def __init__(self, ob: Obstacle):
        super().__init__(position=UVec3(*ob.center), rotation_y=ursina_rotation_y(ob.yaw))
        self.ob = ob
        self.blink = None
        r, g, b, a = obstacle_rgba(ob.kind)
        col = color.rgba(r, g, b, a)
        ha, hb, hc = ob.half
        if ob.kind == "mine":
            rad = ha
            scene.toon_part(self, "sphere", col, scale=(rad * 1.6,) * 3)
            # 가시 6개 (위아래, 앞뒤, 좌우)
            for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                scene.toon_part(self, "cube", col, position=tuple(c * rad * 0.95 for c in d),
                                scale=tuple(rad * (0.7 if c else 0.22) for c in d), outline=0.04)
            self.blink = Entity(parent=self, model="sphere", y=rad * 0.95, scale=rad * 0.35,
                                color=color.rgba(1.0, 0.3, 0.35, 1.0), unlit=True)
        elif ob.kind == "ceiling":
            # 유리판: 외곽선 없이 반투명, 가장자리만 흰 테
            Entity(parent=self, model="cube", scale=(2 * ha, 2 * hb, 2 * hc), color=col, unlit=True,
                   double_sided=True)
            for sx, sz, w, d in ((ha, 0, 0.2, 2 * hc), (-ha, 0, 0.2, 2 * hc), (0, hc, 2 * ha, 0.2), (0, -hc, 2 * ha, 0.2)):
                Entity(parent=self, model="cube", position=(sx, 0, sz), scale=(w, 2 * hb + 0.1, d),
                       color=color.rgba(1, 1, 1, 0.9), unlit=True)
        else:
            scene.toon_part(self, "cube", col, scale=(2 * ha, 2 * hb, 2 * hc))
            if ob.kind == "shield":
                # 흰 줄무늬 세 줄 (움직이는 것이라는 표시)
                for k in (-1, 0, 1):
                    Entity(parent=self, model="cube", position=(0, k * hb * 0.5, 0),
                           scale=(2 * ha + 0.04, 0.35, 2 * hc + 0.02), color=color.rgba(1, 1, 1, 0.95), unlit=True)
            elif ob.kind == "wall":
                # 위아래 밝은 띠: 판이 공중에 떠 있다는 것을 잘 보이게
                for k in (-1, 1):
                    Entity(parent=self, model="cube", position=(0, k * (hb - 0.15), 0),
                           scale=(2 * ha + 0.04, 0.3, 2 * hc + 0.02), color=color.rgba(1, 1, 1, 0.9), unlit=True)

    def set_time(self, t: float, clock: float) -> None:
        """방패 위치를 포탄 시각 t에 맞춘다. 기뢰 불은 시계로 깜빡인다."""
        if self.ob.kind == "shield":
            self.position = UVec3(*obstacles.center_at(self.ob, t))
        if self.blink is not None:
            self.blink.enabled = math.sin(2 * math.pi * MINE_BLINK_HZ * clock) > 0


class RingView(Entity):
    """링 하나. 지나가면 flash()로 번쩍인다."""

    def __init__(self, ring: Ring):
        super().__init__(position=UVec3(*ring.center), rotation_y=ursina_rotation_y(ring.yaw))
        self.ring = ring
        verts, tris = torus_mesh_data(ring.radius, RING_TUBE)
        self.body = Entity(parent=self, model=Mesh(vertices=verts, triangles=tris), color=color.rgba(*RING_RGB, 1),
                           unlit=True, double_sided=True)
        self.glow = 0.0

    def flash(self) -> None:
        """포탄이 지나갔다: 흰 번쩍임과 반짝이."""
        self.glow = 1.0
        effects.Flash(self.ring.center, self.ring.radius * 2.2, life=0.35, col=(*RING_RGB, 0.8))

    def tick(self, dt: float) -> None:
        """번쩍임이 줄어들며 금빛으로 돌아온다."""
        if self.glow > 0.0:
            self.glow = max(0.0, self.glow - dt * 1.5)
            k = self.glow
            r, g, b = RING_RGB
            self.body.color = color.rgba(r + (1 - r) * k, g + (1 - g) * k, b + (1 - b) * k, 1)


class ObstaclesLayer(Entity):
    """한 판의 장애물과 링 전체. 판이 바뀌면 build로 다시 만든다."""

    def __init__(self):
        super().__init__()
        self.layout: Layout = obstacles.EMPTY
        self.views: list[ObstacleView] = []
        self.rings: dict[int, RingView] = {}
        self.clock = 0.0

    def build(self, layout: Layout) -> None:
        """배치대로 엔티티를 만든다 (판 시작 때 한 번)."""
        self.clear()
        self.layout = layout
        self.views = [ObstacleView(ob) for ob in layout.obstacles]
        self.rings = {r.id: RingView(r) for r in layout.rings}

    def tick(self, dt: float, flight_t: float | None) -> None:
        """매 프레임: 방패 위치(비행 중이면 포탄 시각, 아니면 시계)와 기뢰 불, 링 번쩍임."""
        self.clock += dt
        for view in self.views:
            t = flight_t if flight_t is not None else idle_time(self.clock, view.ob)
            view.set_time(t, self.clock)
        for ring in self.rings.values():
            ring.tick(dt)

    def shell_moved(self, a: Vec3, b: Vec3) -> int:
        """포탄이 a → b로 움직였다. 지나간 링을 번쩍이고 그 수를 돌려준다."""
        ids = crossed_rings(self.layout, a, b)
        for rid in ids:
            self.rings[rid].flash()
        return len(ids)

    def clear(self) -> None:
        for view in self.views:
            destroy(view)
        for ring in self.rings.values():
            destroy(ring)
        self.views, self.rings = [], {}
        self.layout = obstacles.EMPTY
