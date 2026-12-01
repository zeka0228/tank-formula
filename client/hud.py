"""상단 HUD, 연료와 위치 패널 (06 렌더링과 UI, UI 목업 v2의 1번과 3번). 담당: 에이전트 D.

- 상단: 왼쪽 탱크 HP, 가운데 `턴 7 · A의 차례` + 남은 초, 레벨 이름과 비용 한도, 오른쪽 탱크 HP.
  4인 개인전과 2대2 팀전은 양쪽에 HP 카드가 두 장씩 (2대2는 왼쪽 A팀, 오른쪽 B팀, S-038)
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
    ("방향키", "포신 좌우·위아래"),
    ("우클릭", "시점 회전 (누른 채 이동)"),
    ("휠", "카메라 거리"),
    ("Tab", "예시 채우기·다음 칸"),
    ("P", "미리보기"),
    ("M", "소리 켜기·끄기"),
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


def turn_callout_text(name: str, mine: bool) -> str:
    """차례가 바뀔 때 화면 가운데에 잠깐 크게 띄우는 글 (Q-029). 내 차례면 "내 차례!"."""
    return "내 차례!" if mine else f"{name}의 차례"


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


def fuel_line(fuel: float, max_fuel: float, pos: Vec3, yaw: float,
              turret: float | None = None, elev: float | None = None) -> str:
    """연료 패널 글: `9.5 / 15 m · 위치 (-18, 4, 22)` 다음 줄에 `방향 32° · 포신 왼쪽 30° 위 12°`."""
    x, y, z = (round(v) for v in pos)
    line = f"{fuel:.1f} / {max_fuel:g} m · 위치 ({x}, {y}, {z})\n방향 {round(yaw) % 360}°"
    if turret is not None and elev is not None:
        line += " · " + barrel_text(turret, elev)
    return line


def barrel_text(turret: float, elev: float) -> str:
    """포신 방향 글 (S-041): 포탑 각은 왼쪽 +, 높낮이는 위 +. 예: `포신 왼쪽 30° 위 12°`, `포신 정면 수평`."""
    t, e = round(turret), round(elev)
    side = "정면" if t == 0 else (f"왼쪽 {t}°" if t > 0 else f"오른쪽 {-t}°")
    tilt = "수평" if e == 0 else (f"위 {e}°" if e > 0 else f"아래 {-e}°")
    return f"포신 {side} {tilt}"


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


def color_index(tank_id: int, teams=()) -> int:
    """탱크 색 번호 (theme.TANK_MAIN, HP_COLORS의 칸). 팀전은 팀 번호라 같은 팀은 같은 색 (S-038)."""
    if teams and tank_id < len(teams):
        return teams[tank_id]
    return tank_id


def card_sides(ids, teams=()) -> tuple[list[int], list[int]]:
    """상단 HP 카드를 (왼쪽, 오른쪽)으로 나눈다.

    팀전이면 0번 팀(A팀)이 왼쪽, 나머지 팀이 오른쪽. 개인전은 앞의 절반이 왼쪽 (1대1은 예전처럼 한 장씩).
    """
    ids = list(ids)
    if teams:
        left = [i for i in ids if i < len(teams) and teams[i] == 0]
        return left, [i for i in ids if i not in left]
    half = (len(ids) + 1) // 2
    return ids[:half], ids[half:]


def card_name(name: str, mine: bool, alive: bool, team_tag: str = "") -> str:
    """HP 카드 이름 줄: `A · cat (나)`, 격파되면 `(격파)`를 붙인다."""
    text = f"{team_tag} · {name}" if team_tag else name
    if mine:
        text += " (나)"
    if not alive:
        text += " (격파)"
    return text


# ---------------------------------------------------------------------------
# Ursina 화면 요소
# ---------------------------------------------------------------------------

from ursina import Entity, Mesh, Text, camera, color, time, window  # noqa: E402
from ursina.models.procedural.quad import Quad  # noqa: E402

from client import textfit, theme  # noqa: E402

BADGE_COLORS = {"orange": theme.WARN, "red": theme.DANGER}


def ui_left() -> float:
    """UI 좌표의 화면 왼쪽 끝 x."""
    return -window.aspect_ratio / 2


class Bar(Entity):
    """배경과 채움 두 겹으로 된 둥근 가로 막대. ratio로 채움 비율을 바꾼다."""

    def __init__(self, width: float, height: float, fill_color, **kwargs):
        super().__init__(parent=kwargs.pop("parent", camera.ui), **kwargs)
        self.width = width
        self.height = height
        Entity(parent=self, model=Quad(radius=0.5, aspect=width / height), origin=(-0.5, 0),
               scale=(width, height), color=theme.BAR_BG)
        self.fill = Entity(parent=self, model="quad", origin=(-0.5, 0), scale=(width, height),
                           color=fill_color, z=-0.01)
        # 채움 위쪽 절반에 밝은 띠를 겹쳐 반짝이는 느낌을 준다
        self.shine = Entity(parent=self, model="quad", origin=(-0.5, -0.5), scale=(width, height * 0.35),
                            color=color.rgba32(255, 255, 255, 70), z=-0.02, y=height * 0.05)

    def set_ratio(self, ratio: float, fill_color=None) -> None:
        """채움 비율(0~1)과 색을 바꾼다."""
        w = max(0.0001, self.width * max(0.0, min(1.0, ratio)))
        self.fill.scale_x = w
        self.shine.scale_x = w
        if fill_color is not None:
            self.fill.color = fill_color


class TopHud(Entity):
    """상단 HUD (목업 1번). 흰 둥근 패널: 양쪽에 탱크 HP 카드, 가운데 차례.

    1대1은 양쪽에 한 장씩 (폭 340 px), 3~4명이면 양쪽에 두 장씩 (폭 250 px)이라 가운데 패널과 겹치지 않는다.
    카드는 탱크 구성이 바뀔 때(판 시작)만 다시 만든다. 지금 차례인 탱크 카드는 크림색 바탕.
    """

    GAP = 8          # 카드 사이 px

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        PX = theme.PX
        top = 0.5 - 12 * PX
        self.top = top
        h = 64 * PX
        theme.panel(self, (0, top), (520 * PX, h), origin=(0, 0.5), accent=False)
        self.cards: dict[int, dict] = {}       # 탱크 id → 카드 요소
        self._roster = None                    # 지금 카드를 만든 (ids, teams)
        self.turn_text = Text("", parent=self, position=(-20 * PX, top - 22 * PX, -0.01), origin=(0, 0), scale=1.1,
                              color=theme.TEXT)
        self.badge = Entity(parent=self, model=Quad(radius=0.5, aspect=64 / 28), position=(0, top - 22 * PX, -0.01),
                            scale=(64 * PX, 28 * PX), color=BADGE_COLORS["orange"])
        self.badge_text = Text("", parent=self, position=(0, top - 22 * PX, -0.02), origin=(0, 0), scale=0.95,
                               color=theme.TEXT_ON_ACCENT)
        self.level_text = Text("", parent=self, position=(0, top - 48 * PX, -0.01), origin=(0, 0), scale=0.62,
                               color=theme.TEXT_SUB)
        # 차례 화살표 (Q-029): 지금 차례인 탱크 카드 바로 아래에서 카드를 가리키며 튄다
        self.turn_arrow = Entity(parent=self, enabled=False)
        tri = [(-0.5, -0.5, 0), (0.5, -0.5, 0), (0, 0.5, 0)]
        Entity(parent=self.turn_arrow, model=Mesh(vertices=tri, mode="triangle"), double_sided=True,
               scale=(28 * PX, 18 * PX), color=theme.OUTLINE)
        Entity(parent=self.turn_arrow, model=Mesh(vertices=tri, mode="triangle"), double_sided=True,
               scale=(20 * PX, 12 * PX), position=(0, -1.5 * PX, -0.001), color=theme.ACCENT)
        self._arrow_base = 0.0      # 튀지 않을 때 화살표 y (카드 아래)
        self._clock = 0.0

    def _build_cards(self, ids, teams) -> None:
        """탱크 HP 카드를 다시 만든다."""
        from ursina import destroy
        for card in self.cards.values():
            destroy(card["root"])
        self.cards = {}
        PX = theme.PX
        top = self.top
        half_w = window.aspect_ratio / 2
        left, right = card_sides(ids, teams)
        wide = max(len(left), len(right)) <= 1
        w = (340 if wide else 250) * PX
        h = 64 * PX
        bar_w = w - 40 * PX
        step = w + self.GAP * PX
        slots = [(i, -half_w + 16 * PX + j * step) for j, i in enumerate(left)]
        # 오른쪽은 화면 오른쪽 끝에 맞춰 왼쪽에서 오른쪽 순서로 놓는다
        slots += [(i, half_w - 16 * PX - (len(right) - j) * step + self.GAP * PX) for j, i in enumerate(right)]
        for tid, x in slots:
            ci = color_index(tid, teams) % len(theme.HP_COLORS)
            col = theme.HP_COLORS[ci]
            root = theme.panel(self, (x, top), (w, h), accent=False)
            # 위쪽 강조선을 탱크(팀) 색으로 그어 누구 카드인지 한눈에 보이게 한다
            Entity(parent=root, model=Quad(radius=0.5, aspect=12), origin=(-0.5, 0.5),
                   position=(14 * PX, -5 * PX, -0.002), scale=(36 * PX, 3 * PX), color=col)
            lx = 20 * PX
            name = Text("", parent=root, position=(lx, -14 * PX, -0.01), origin=(-0.5, 0.5),
                        scale=0.8 if wide else 0.7, color=theme.TEXT)
            hp = Text("", parent=root, position=(lx + bar_w, -14 * PX, -0.01), origin=(0.5, 0.5),
                      scale=0.8 if wide else 0.7, color=col)
            bar = Bar(bar_w, 12 * PX, col, parent=root, position=(lx, -46 * PX, -0.01))
            # 이름이 HP 숫자(오른쪽 끝, 세 자리 약 40 px)와 겹치지 않을 너비 (B-021)
            self.cards[tid] = {"root": root, "name": name, "hp": hp, "bar": bar, "name_w": bar_w - 52 * PX,
                               "cx": x + w / 2}
        self._roster = (tuple(ids), tuple(teams))

    def update(self) -> None:
        """차례 화살표를 위아래로 튀게 한다."""
        if self.turn_arrow.enabled:
            self._clock += time.dt
            self.turn_arrow.y = self._arrow_base - 4 * theme.PX * abs(math.sin(self._clock * 4))

    def set_values(self, tanks, max_hp: int, center_text: str, remaining: float | None,
                   level_text: str, my_id: int | None = None, teams=(), turn_id: int | None = None) -> None:
        """표시할 값을 한꺼번에 반영한다. tanks는 (id, name, hp) 목록.

        center_text는 center_line()으로 만든 가운데 줄이다. teams가 있으면 팀전 배치 (S-038).
        turn_id는 지금 차례인 탱크 (카드 바탕을 크림색으로).
        """
        PX = theme.PX
        ids = [t[0] for t in tanks]
        teams = tuple(teams or ())
        if self._roster != (tuple(ids), teams):
            self._build_cards(ids, teams)
        for tid, name, hp in tanks:
            card = self.cards[tid]
            tag = "AB"[teams[tid]] if teams and teams[tid] < 2 else ""
            mine = my_id is not None and tid == my_id
            text = card_name(name, mine, hp > 0, tag)
            if getattr(card["name"], "fit_full_text", None) != text:   # 글이 바뀔 때만 다시 맞춘다 (매 프레임 부름)
                textfit.fit_text(card["name"], card["name_w"], min_ratio=0.8, text=text)
            card["name"].color = theme.TEXT if hp > 0 else theme.TEXT_SUB
            card["hp"].text = str(hp)
            card["bar"].set_ratio(hp_ratio(hp, max_hp))
            card["root"].body.color = theme.TURN_CARD if tid == turn_id else theme.PANEL
        arrow_card = self.cards.get(turn_id) if turn_id is not None else None
        self.turn_arrow.enabled = arrow_card is not None
        if arrow_card is not None:
            self.turn_arrow.x = arrow_card["cx"]
            # 끝이 카드 아래 테두리에 살짝 걸치게 (카드 바로 아래는 연료·미니맵 패널이라 깊이 내려가지 않는다)
            self._arrow_base = self.top - 64 * PX - 6 * PX
        if getattr(self.turn_text, "fit_full_text", None) != center_text:
            # 가운데 패널(520 px) 안에 남은 초 배지(64 px)와 함께 들어가게 (긴 닉네임의 '…의 차례', B-021)
            textfit.fit_text(self.turn_text, 380 * PX, min_ratio=0.8, text=center_text)
        # 배지는 가운데 글 오른쪽 끝에 붙인다
        self.turn_text.x = -36 * PX
        self.badge.x = self.turn_text.x + textfit.ui_width(self.turn_text) / 2 + 44 * PX   # 줄인 크기까지 반영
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
        PX = theme.PX
        x0 = ui_left() + 16 * PX
        y0 = 0.5 - 90 * PX
        w, h = 250 * PX, 296 * PX
        theme.panel(self, (x0, y0), (w, h))
        Text("연료", parent=self, position=(x0 + 16 * PX, y0 - 16 * PX, -0.01), origin=(-0.5, 0.5), scale=0.7,
             color=theme.TEXT)
        self.bar = Bar(218 * PX, 10 * PX, theme.FUEL, parent=self, position=(x0 + 16 * PX, y0 - 46 * PX, -0.01))
        self.info = Text("", parent=self, position=(x0 + 16 * PX, y0 - 58 * PX, -0.01), origin=(-0.5, 0.5),
                         scale=0.6, color=theme.TEXT_SUB)
        y = y0 - 108 * PX
        for keys, desc in CONTROLS_HINT:
            # 키 이름은 하늘색 작은 알약 모양, 설명은 남색 글자
            key = Text(keys, parent=self, position=(x0 + 22 * PX, y, -0.02), origin=(-0.5, 0.5), scale=0.55,
                       color=theme.TEXT_ON_ACCENT)
            kw = key.width + 12 * PX
            Entity(parent=self, model=Quad(radius=0.4, aspect=kw / (18 * PX)), origin=(-0.5, 0.5),
                   position=(x0 + 16 * PX, y + 2 * PX, -0.01), scale=(kw, 18 * PX), color=theme.ACCENT)
            Text(desc, parent=self, position=(x0 + 24 * PX + kw, y, -0.01), origin=(-0.5, 0.5), scale=0.6,
                 color=theme.TEXT)
            y -= 23 * PX

    def set_values(self, fuel: float, max_fuel: float, pos: Vec3, yaw: float,
                   turret: float | None = None, elev: float | None = None) -> None:
        """연료 막대와 위치, 포신 방향 글을 갱신한다."""
        self.bar.set_ratio(fuel / max_fuel if max_fuel > 0 else 0.0)
        self.info.text = fuel_line(fuel, max_fuel, pos, yaw, turret, elev)


class TurnCallout(Entity):
    """차례가 바뀔 때 화면 가운데 위쪽에 잠깐 크게 뜨는 글 (Q-029). "내 차례!" 또는 "A의 차례".

    처음에 1.4배로 커졌다가 제 크기로 돌아오고, LIFE초 뒤 사라진다. 그림자 글자를 한 겹 깔아 지형 위에서도 읽힌다.
    """

    LIFE = 1.6

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        self.shadow = Text("", parent=self, origin=(0, 0), scale=3.0, position=(0.004, -0.004, 0.01),
                           color=color.rgba(0.2, 0.17, 0.3, 0.7))
        self.text = Text("", parent=self, origin=(0, 0), scale=3.0, color=theme.ACCENT_DARK)
        self.age = self.LIFE
        self.enabled = False

    def show(self, message: str, mine: bool = False) -> None:
        """글을 띄운다. 내 차례면 분홍(눈에 띄게), 남의 차례면 진한 하늘색."""
        self.text.text = self.shadow.text = message
        self.base = theme.PINK if mine else theme.ACCENT_DARK
        self.age = 0.0
        self.enabled = True

    def update(self) -> None:
        self.age += time.dt
        if self.age >= self.LIFE:
            self.enabled = False
            return
        pop = 1.0 + 0.4 * max(0.0, 1 - self.age / 0.2)          # 처음 0.2초 동안 1.4배에서 1배로
        self.scale = pop
        fade = min(1.0, (self.LIFE - self.age) / 0.4)           # 마지막 0.4초 동안 흐려진다
        c = self.base
        self.text.color = color.rgba(c.r, c.g, c.b, fade)
        self.shadow.color = color.rgba(0.2, 0.17, 0.3, 0.7 * fade)


class Banner(Entity):
    """화면 가운데 큰 안내 (로비 준비, 판 종료 등). 흰 둥근 판에 하늘색 띠."""

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        self.bg = Entity(parent=self, model=Quad(radius=0.25, aspect=5), scale=(1.0, 0.16), color=theme.PANEL)
        self.stripe = Entity(parent=self, model="quad", scale=(1.0, 0.012), y=-0.07, z=-0.005, color=theme.ACCENT)
        self.text = Text("", parent=self, origin=(0, 0), scale=1.4, z=-0.01, color=theme.TEXT)
        self.enabled = False

    def show(self, message: str | None) -> None:
        """글을 보여 준다. None이면 숨긴다."""
        if not message:
            self.enabled = False
            return
        self.enabled = True
        if message == self.text.text:
            return   # 매 프레임 같은 글이면 모양을 다시 만들지 않는다
        self.text.text = message
        w = max(0.6, self.text.width + 0.16)
        h = max(0.12, self.text.height + 0.08)
        self.bg.model = Quad(radius=0.25, aspect=w / h)
        self.bg.scale = (w, h)
        self.stripe.scale_x = w * 0.5
        self.stripe.y = -h / 2 + 0.012
