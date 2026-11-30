"""맵 위 아이템의 모습 (15 아이템 드롭 · 화면).

이 파일도 scene.py처럼 두 부분이다.
1. 위쪽 순수 계산 (색, 글자, 떠다니는 높이, 떨어지는 높이): ursina 없이 pytest로 검증한다.
2. 아래쪽 Ursina 엔티티: 아이템 상자(ItemView)와 그것들을 관리하는 ItemsLayer.

모습: 파스텔 상자 위에 종류 기호(+, 렌치, 화살표)가 얹혀 있고, 천천히 돌며 둥실 떠 있다.
멀리서도 보이게 같은 색의 옅은 빛기둥이 위로 솟는다. 새로 떨어질 때는 하늘에서 내려오고,
닿는 순간 흰 연기가 퍼진다. 주우면 같은 색 반짝이가 솟고 글자가 뜬다.
"""

from __future__ import annotations

import math
from typing import Sequence

from core.items import BOOST_MULT, HEAL_AMOUNT, ItemDrop
from core.types import Vec3

# ---------------------------------------------------------------------------
# 1. 순수 계산
# ---------------------------------------------------------------------------

# 종류별 색 (0~1 RGB). 회복 분홍, 수리 민트(수리 연출과 같은 색), 공격력 증가 주황
ITEM_RGB: dict[str, tuple[float, float, float]] = {
    "heal": (1.0, 0.55, 0.68),
    "repair": (0.47, 0.84, 0.70),
    "boost": (1.0, 0.66, 0.25),
}
# 상자 위에 띄우는 짧은 이름
ITEM_SHORT: dict[str, str] = {"heal": "회복", "repair": "수리", "boost": "공격↑"}

HOVER = 0.9            # 땅에서 상자 중심까지 높이 (m)
BOB_AMP = 0.18         # 둥실거리는 폭 (m)
BOB_HZ = 0.6           # 둥실거리는 빠르기 (초당 횟수)
SPIN_DEG = 70.0        # 초당 회전 (도)
DROP_FROM = 18.0       # 새로 떨어질 때 시작 높이 (지면 위 m)
DROP_TIME = 1.1        # 떨어지는 데 걸리는 시간 (초)


def item_rgb(kind: str) -> tuple[float, float, float]:
    """종류별 색. 모르는 종류는 흰색."""
    return ITEM_RGB.get(kind, (1.0, 1.0, 1.0))


def item_short(kind: str) -> str:
    """상자 위 글자."""
    return ITEM_SHORT.get(kind, kind)


def pickup_popup(kind: str) -> str:
    """주웠을 때 그 자리에 떠오르는 글자."""
    if kind == "heal":
        return f"+{HEAL_AMOUNT} HP"
    if kind == "boost":
        return f"공격력 ×{BOOST_MULT}"
    if kind == "repair":
        return "수리 키트 +1"
    return kind


def bob_height(age: float, item_id: int) -> float:
    """둥실거림. 아이템마다 위상을 달리해 여러 개가 똑같이 움직이지 않게 한다."""
    return HOVER + BOB_AMP * math.sin(2 * math.pi * BOB_HZ * age + item_id * 1.7)


def drop_height(age: float) -> float:
    """떨어지는 중의 지면 위 높이. 처음엔 천천히, 끝에서 빨라지는 가속 낙하 (age 0 → DROP_FROM, DROP_TIME → 0)."""
    k = min(1.0, max(0.0, age / DROP_TIME))
    return DROP_FROM * (1 - k * k)


def map_dots(items: Sequence[ItemDrop]) -> list[tuple[int, str, float, float]]:
    """미니맵에 찍을 점 목록 (id, 종류, x, z)."""
    return [(it.id, it.kind, it.pos[0], it.pos[2]) for it in items]


# ---------------------------------------------------------------------------
# 2. Ursina 엔티티
# ---------------------------------------------------------------------------

from ursina import Entity, Text, color, destroy, time  # noqa: E402
from ursina import Vec3 as UVec3  # noqa: E402

from client import effects, scene  # noqa: E402


def _rgba(kind: str, a: float = 1.0):
    r, g, b = item_rgb(kind)
    return color.rgba(r, g, b, a)


class ItemView(Entity):
    """아이템 상자 하나. 떨어지는 중이면 하늘에서 내려오고, 닿으면 둥실거린다."""

    def __init__(self, item: ItemDrop, falling: bool = False):
        super().__init__(position=UVec3(*item.pos))
        self.item = item
        self.age = 0.0
        self.fall_age = 0.0 if falling else DROP_TIME
        self.body = Entity(parent=self, y=HOVER)
        white = color.rgba(1, 1, 1, 1)
        # 상자: 종류 색 몸통 + 흰 띠 (선물 상자처럼)
        scene.toon_part(self.body, "cube", _rgba(item.kind), scale=(0.9, 0.9, 0.9))
        scene.toon_part(self.body, "cube", white, scale=(0.95, 0.95, 0.2), outline=0)
        scene.toon_part(self.body, "cube", white, scale=(0.2, 0.95, 0.95), outline=0)
        self._symbol(item.kind)
        # 빛기둥: 멀리서도 보이는 옅은 세로 막대
        self.beam = Entity(parent=self, model="cube", y=4.0, scale=(0.35, 8.0, 0.35), color=_rgba(item.kind, 0.28),
                           unlit=True)
        # 이름표 (billboard 뿌리 아래에 붙여야 글자가 뒤집히지 않음)
        tag_root = Entity(parent=self, y=HOVER + 1.25, billboard=True)
        Text(item_short(item.kind), parent=tag_root, scale=22, origin=(0, 0), color=_rgba(item.kind),
             always_on_top=False)
        self._place()

    def _symbol(self, kind: str) -> None:
        """상자 위 기호. 회복 = 십자, 수리 = 렌치(막대 + 고리), 공격력 증가 = 위 화살표."""
        top = Entity(parent=self.body, y=0.62)
        col = _rgba(kind)
        if kind == "heal":
            scene.toon_part(top, "cube", col, scale=(0.6, 0.18, 0.2))
            scene.toon_part(top, "cube", col, scale=(0.2, 0.18, 0.6))
        elif kind == "repair":
            scene.toon_part(top, "cube", col, scale=(0.16, 0.16, 0.6), rotation=(0, 45, 0))
            scene.toon_part(top, "sphere", col, position=(0.24, 0, 0.24), scale=(0.3, 0.16, 0.3))
        else:
            scene.toon_part(top, "cube", col, position=(0, 0, -0.1), scale=(0.16, 0.16, 0.4))
            scene.toon_part(top, "cube", col, position=(-0.1, 0, 0.12), scale=(0.16, 0.16, 0.3),
                            rotation=(0, 45, 0))
            scene.toon_part(top, "cube", col, position=(0.1, 0, 0.12), scale=(0.16, 0.16, 0.3),
                            rotation=(0, -45, 0))

    def _place(self) -> None:
        """나이에 맞춰 높이와 회전을 정한다."""
        if self.fall_age < DROP_TIME:
            self.body.y = HOVER + drop_height(self.fall_age)
            self.beam.enabled = False
        else:
            self.body.y = bob_height(self.age, self.item.id)
            self.beam.enabled = True
        self.body.rotation_y = self.age * SPIN_DEG

    def update(self) -> None:
        self.age += time.dt
        if self.fall_age < DROP_TIME:
            self.fall_age += time.dt
            if self.fall_age >= DROP_TIME:
                # 땅에 닿음: 흰 연기 한 번
                effects.Puff(self.item.pos, size=0.6, grow=3.0, life=0.6, rise=0.4)
        self._place()


class ItemsLayer(Entity):
    """맵 위 아이템 전체. 호스트가 보내 준 목록과 똑같이 맞춘다 (sync)."""

    def __init__(self):
        super().__init__()
        self.views: dict[int, ItemView] = {}

    def sync(self, items: Sequence[ItemDrop], dropped: Sequence[int] = ()) -> None:
        """목록에 없는 상자는 지우고, 새 상자는 만든다. dropped에 든 것은 하늘에서 떨어뜨린다."""
        keep = {it.id for it in items}
        for iid in [i for i in self.views if i not in keep]:
            destroy(self.views.pop(iid))
        for it in items:
            if it.id not in self.views:
                self.views[it.id] = ItemView(it, falling=it.id in dropped)

    def picked(self, kind: str, pos: Vec3) -> None:
        """주운 자리 연출: 같은 색 번쩍임과 위로 솟는 반짝이, 글자."""
        lift = (pos[0], pos[1] + HOVER, pos[2])
        rgb = item_rgb(kind)
        effects.Flash(lift, 2.4, life=0.3, col=(*rgb, 0.8))
        seed = int(pos[0] * 11 + pos[2] * 5 + 3) & 0xFFFF
        for i, v in enumerate(effects.cone_velocities(seed, (0.0, 1.0, 0.0), 10, 6.5, spread=0.6)):
            col = color.rgba(1, 1, 1, 1) if i % 3 == 0 else color.rgba(*rgb, 1)
            effects.Spark(lift, v, col, size=0.2, life=0.8)
        effects.TextPopup(pos, pickup_popup(kind), rgb, size=30, height=3.0)

    def clear(self) -> None:
        for view in self.views.values():
            destroy(view)
        self.views = {}
