"""상단 HUD, 연료와 위치 패널 (06 렌더링과 UI, UI 목업 v2의 1번과 3번). 담당: 에이전트 D.

- 상단: 왼쪽 탱크 HP, 가운데 `턴 7 · A의 차례` + 남은 초, 레벨 이름과 비용 한도, 오른쪽 탱크 HP
- 왼쪽 위: 남은 연료 막대, 위치 (x, y, z), 차체 방향, 조작 안내
문구 만드는 함수는 ursina 없이 테스트한다.
"""

from __future__ import annotations

import math

from core.types import Vec3

# UI 좌표 1 = 화면 높이. 목업이 1600 × 900 기준이므로 1 px = 1/900.
PX = 1 / 900

CONTROLS_HINT = [
    ("W S", "전진·후진"),
    ("A D", "차체 회전"),
    ("우클릭", "시점 회전 (누른 채 이동)"),
    ("휠", "카메라 거리"),
    ("Tab", "입력칸 이동"),
    ("P", "미리보기"),
]


def turn_line(turn_no: int, name: str) -> str:
    """가운데 큰 줄: `턴 7 · A의 차례`."""
    return f"턴 {turn_no} · {name}의 차례"


def center_line(phase: str, turn_no: int, turn_name: str, winner_name: str | None = None) -> str:
    """상단 가운데 큰 줄을 단계에 맞게 고른다 (B-004).

    - lobby: `준비 중`
    - over: `판 종료 · A 승리` 또는 `판 종료 · 무승부` (규칙은 over에서도 turn_player를 그대로 두므로
      차례 이름을 쓰면 끝난 판인데도 "A의 차례"로 보인다)
    - 그 밖(aim, flying): `턴 7 · A의 차례`
    """
    if phase == "lobby":
        return "준비 중"
    if phase == "over":
        return f"판 종료 · {winner_name} 승리" if winner_name else "판 종료 · 무승부"
    return turn_line(turn_no, turn_name)


def seconds_text(remaining: float | None) -> str:
    """남은 시간 배지: 올림한 초. 모르면 빈 문자열."""
    if remaining is None:
        return ""
    return f"{max(0, math.ceil(remaining))}초"


def level_line(level_id: int, level_name: str | None, cost_cap: int | None) -> str:
    """가운데 작은 줄: `레벨 3 · 삼각함수 · 비용 한도 22`. 레벨 정보를 모르면 아는 데까지만."""
    parts = [f"레벨 {level_id}"]
    if level_name:
        parts.append(level_name)
    if cost_cap is not None:
        parts.append(f"비용 한도 {cost_cap}")
    return " · ".join(parts)


def fuel_line(fuel: float, max_fuel: float, pos: Vec3, yaw: float) -> str:
    """연료 패널 글: `9.5 / 15 m · 위치 (-18, 4, 22) · 방향 32°`."""
    x, y, z = (round(v) for v in pos)
    return f"{fuel:.1f} / {max_fuel:g} m · 위치 ({x}, {y}, {z})\n방향 {round(yaw) % 360}°"


def hp_ratio(hp: int, max_hp: int) -> float:
    """HP 막대 비율 (0~1)."""
    if max_hp <= 0:
        return 0.0
    return max(0.0, min(1.0, hp / max_hp))


def timer_color_key(remaining: float | None) -> str:
    """남은 시간 배지 색 이름: 10초 이하면 경고(red), 아니면 기본(orange)."""
    if remaining is not None and remaining <= 10:
        return "red"
    return "orange"


# ---------------------------------------------------------------------------
# Ursina 화면 요소
# ---------------------------------------------------------------------------

from ursina import Entity, Text, camera, color, window  # noqa: E402

PANEL_COLOR = color.rgba32(20, 30, 45, 215)
BAR_BG = color.rgba32(255, 255, 255, 45)
HP_COLORS = [color.rgb32(70, 130, 220), color.rgb32(215, 85, 70)]
FUEL_COLOR = color.rgb32(230, 160, 60)
BADGE_COLORS = {"orange": color.rgb32(230, 150, 40), "red": color.rgb32(220, 60, 50)}


def ui_left() -> float:
    """UI 좌표의 화면 왼쪽 끝 x."""
    return -window.aspect_ratio / 2


class Bar(Entity):
    """배경과 채움 두 겹으로 된 가로 막대. ratio로 채움 비율을 바꾼다."""

    def __init__(self, width: float, height: float, fill_color, **kwargs):
        super().__init__(parent=kwargs.pop("parent", camera.ui), **kwargs)
        self.width = width
        Entity(parent=self, model="quad", origin=(-0.5, 0), scale=(width, height), color=BAR_BG)
        self.fill = Entity(parent=self, model="quad", origin=(-0.5, 0), scale=(width, height), color=fill_color, z=-0.01)

    def set_ratio(self, ratio: float, fill_color=None) -> None:
        """채움 비율(0~1)과 색을 바꾼다."""
        self.fill.scale_x = max(0.0001, self.width * max(0.0, min(1.0, ratio)))
        if fill_color is not None:
            self.fill.color = fill_color


class TopHud(Entity):
    """상단 HUD (목업 1번)."""

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        half_w = window.aspect_ratio / 2
        top = 0.5 - 12 * PX
        height = 60 * PX
        width = 2 * half_w - 32 * PX
        Entity(parent=self, model="quad", origin=(0, 0.5), position=(0, top), scale=(width, height), color=PANEL_COLOR)
        left_x = -half_w + 34 * PX
        right_x = half_w - 34 * PX
        bar_w = 300 * PX
        self.names = [
            Text("", parent=self, position=(left_x, top - 14 * PX), origin=(-0.5, 0.5), scale=0.75),
            Text("", parent=self, position=(right_x - bar_w, top - 14 * PX), origin=(-0.5, 0.5), scale=0.75),
        ]
        self.hp_texts = [
            Text("", parent=self, position=(left_x + bar_w, top - 14 * PX), origin=(0.5, 0.5), scale=0.75),
            Text("", parent=self, position=(right_x, top - 14 * PX), origin=(0.5, 0.5), scale=0.75),
        ]
        self.hp_bars = [
            Bar(bar_w, 10 * PX, HP_COLORS[0], parent=self, position=(left_x, top - 42 * PX)),
            Bar(bar_w, 10 * PX, HP_COLORS[1], parent=self, position=(right_x - bar_w, top - 42 * PX)),
        ]
        self.turn_text = Text("", parent=self, position=(-20 * PX, top - 20 * PX), origin=(0, 0), scale=1.05)
        self.badge = Entity(parent=self, model="quad", position=(0, top - 20 * PX), scale=(60 * PX, 26 * PX),
                            color=BADGE_COLORS["orange"])
        self.badge_text = Text("", parent=self, position=(0, top - 20 * PX, -0.02), origin=(0, 0), scale=0.95,
                               color=color.rgb32(30, 20, 10))
        self.level_text = Text("", parent=self, position=(0, top - 46 * PX), origin=(0, 0), scale=0.62,
                               color=color.rgb32(190, 200, 215))

    def set_values(self, tanks, max_hp: int, center_text: str, remaining: float | None,
                   level_text: str, my_id: int | None = None) -> None:
        """표시할 값을 한꺼번에 반영한다. tanks는 (id, name, hp) 목록 (앞의 두 대만 표시).

        center_text는 center_line()으로 만든 가운데 줄이다.
        """
        for k in range(2):
            if k < len(tanks):
                tid, name, hp = tanks[k]
                mine = " (나)" if my_id is not None and tid == my_id else ""
                self.names[k].text = f"{name}{mine}"
                self.hp_texts[k].text = str(hp)
                self.hp_bars[k].set_ratio(hp_ratio(hp, max_hp))
            else:
                self.names[k].text = ""
                self.hp_texts[k].text = ""
        self.turn_text.text = center_text
        # 배지는 가운데 글 오른쪽 끝에 붙인다
        self.turn_text.x = -36 * PX
        self.badge.x = self.turn_text.x + self.turn_text.width / 2 + 40 * PX
        self.badge_text.x = self.badge.x
        sec = seconds_text(remaining)
        self.badge.enabled = bool(sec)
        self.badge_text.text = sec
        self.badge.color = BADGE_COLORS[timer_color_key(remaining)]
        self.level_text.text = level_text


class FuelPanel(Entity):
    """왼쪽 위 연료와 조작 패널 (목업 3번)."""

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        x0 = ui_left() + 16 * PX
        y0 = 0.5 - 84 * PX
        w, h = 250 * PX, 246 * PX
        Entity(parent=self, model="quad", origin=(-0.5, 0.5), position=(x0, y0), scale=(w, h), color=PANEL_COLOR)
        Text("연료", parent=self, position=(x0 + 14 * PX, y0 - 12 * PX), origin=(-0.5, 0.5), scale=0.65)
        self.bar = Bar(220 * PX, 9 * PX, FUEL_COLOR, parent=self, position=(x0 + 14 * PX, y0 - 42 * PX))
        self.info = Text("", parent=self, position=(x0 + 14 * PX, y0 - 54 * PX), origin=(-0.5, 0.5), scale=0.6,
                         color=color.rgb32(210, 215, 225))
        y = y0 - 104 * PX
        for keys, desc in CONTROLS_HINT:
            Text(f"[{keys}]  {desc}", parent=self, position=(x0 + 14 * PX, y), origin=(-0.5, 0.5), scale=0.6,
                 color=color.rgb32(200, 205, 215))
            y -= 22 * PX

    def set_values(self, fuel: float, max_fuel: float, pos: Vec3, yaw: float) -> None:
        """연료 막대와 위치 글을 갱신한다."""
        self.bar.set_ratio(fuel / max_fuel if max_fuel > 0 else 0.0)
        self.info.text = fuel_line(fuel, max_fuel, pos, yaw)


class Banner(Entity):
    """화면 가운데 큰 안내 (로비 준비, 판 종료, 코어 미구현 안내 등)."""

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        self.bg = Entity(parent=self, model="quad", scale=(1.0, 0.16), color=color.rgba32(10, 15, 25, 220))
        self.text = Text("", parent=self, origin=(0, 0), scale=1.2, z=-0.01)
        self.enabled = False

    def show(self, message: str | None) -> None:
        """글을 보여 준다. None이면 숨긴다."""
        if not message:
            self.enabled = False
            return
        self.enabled = True
        self.text.text = message
        self.bg.scale_x = max(0.6, self.text.width + 0.12)
        self.bg.scale_y = max(0.12, self.text.height + 0.06)
