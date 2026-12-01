"""슬라이더 연습장 화면 (09 게임성 제안 · 함수 도감과 연습장, S-047). 담당: 클라이언트.

메인 화면의 함수 도감에서 레벨마다 "슬라이더"를 누르면 열린다. 계산은 client/lab_model.py가 하고,
여기서는 슬라이더, 그래프 두 장(옆에서 본 궤적, 위에서 본 궤적), 안내 글만 그린다.

    왼쪽  레벨 탭, 식 틀, 지금 식, 계수 슬라이더, 과녁 거리, 0.5·2배 겹쳐 보기 스위치
    오른쪽 옆에서 본 그래프(앞으로 거리 · 높이), 위에서 본 그래프(앞으로 거리 · 옆으로), 착탄과 비용 안내

3D 장면 대신 2D 그래프 두 장으로 그린 이유: 메인 화면 배경이 이미 3D 장면이라 궤적을 그 위에 띄우면
거리와 높이를 읽기 어렵다. 옆과 위에서 본 두 장이면 x, y, z를 모두 숫자 눈금과 함께 읽을 수 있다 (S-047).
"""

from __future__ import annotations

from typing import Callable

from ursina import Button, Entity, Mesh, Text, destroy, mouse
from ursina.models.procedural.quad import Quad

from client import lab_model as lm, theme
from client.menu import PX, TOP, Switch, arrow_button, box, label, make_button, screen_w_px, ux, uy

RECALC_GAP = 0.06          # 슬라이더를 끄는 동안 다시 계산하는 최소 간격 (초). sympy 검사가 무거워서 묶는다
LINE_MAIN = theme.PREVIEW  # 지금 궤적 (대전 미리보기와 같은 주황)
LINE_HALF = theme.LAVENDER  # 0.5배
LINE_DOUBLE = theme.MINT    # 2배
GRID = theme.rgb(36, 54, 84, 22)
GROUND = theme.rgb(48, 160, 110)


class Slider(Entity):
    """계수 슬라이더 하나: 이름과 설명, 값, 막대(끌어서 바꿈), -/+ 버튼(눈금 하나씩).

    Ursina 기본 Slider는 7.0과 8.3에서 모양과 인자가 달라서 메인 화면 스타일로 직접 만든다.
    막대 위에서 왼쪽 버튼을 누르고 있으면 마우스 x를 따라 값이 바뀐다.
    """

    def __init__(self, parent, x_px: float, y_px: float, w_px: float, param: lm.Param, value: float,
                 on_change: Callable[[str, float], None]):
        super().__init__(parent=parent)
        self.param = param
        self.on_change = on_change
        self.x0 = ux(x_px)
        self.w = w_px * PX
        self.dragging = False
        label(self, f"{param.key}", x_px, y_px, scale=1.0, col=theme.ACCENT_DARK)
        label(self, param.desc, x_px + 30, y_px + 2, scale=0.66, col=theme.TEXT_SUB)
        self.value_text = label(self, "", x_px + w_px, y_px, scale=0.85, origin=(0.5, 0))
        ty = y_px + 34
        # 누르기 쉽게 보이는 막대보다 높은 투명 버튼을 깐다
        self.hit = Button(parent=self, model="quad", position=(ux(x_px + w_px / 2), uy(ty), -0.02),
                          scale=(self.w + 24 * PX, 34 * PX), color=theme.rgb(0, 0, 0, 0),
                          highlight_color=theme.rgb(0, 0, 0, 0), pressed_color=theme.rgb(0, 0, 0, 0))
        Entity(parent=self, model=Quad(radius=0.5, aspect=w_px / 10), position=(ux(x_px + w_px / 2), uy(ty), -0.025),
               scale=(self.w, 10 * PX), color=theme.BAR_BG)
        self.fill = Entity(parent=self, model="quad", origin=(-0.5, 0), position=(self.x0, uy(ty), -0.03),
                           scale=(0.0001, 10 * PX), color=theme.ACCENT)
        self.knob = Entity(parent=self, model=Quad(radius=0.5), position=(self.x0, uy(ty), -0.035),
                           scale=(26 * PX, 26 * PX), color=theme.ACCENT_DARK)
        arrow_button(self, x_px - 40, ty, -1, lambda: self.nudge(-1))
        arrow_button(self, x_px + w_px + 40, ty, +1, lambda: self.nudge(+1))
        self.value = None
        self.set(value, notify=False)

    def set(self, v: float, notify: bool = True) -> None:
        """값을 눈금에 맞춰 바꾸고 손잡이를 옮긴다. 값이 바뀌었을 때만 on_change를 부른다."""
        p = self.param
        v = lm.snap(p, v)
        if v == self.value:
            return
        self.value = v
        r = (v - p.lo) / (p.hi - p.lo) if p.hi > p.lo else 0.0
        self.knob.x = self.x0 + self.w * r
        self.fill.scale_x = max(0.0001, self.w * r)
        self.value_text.text = lm.num(v).strip("()")
        if notify:
            self.on_change(p.key, v)

    def nudge(self, d: int) -> None:
        self.set(self.value + d * self.param.step)

    def update(self) -> None:
        # 막대 위에서 누르기 시작하면 놓을 때까지 따라간다 (막대 밖으로 나가도 끝값에 붙는다)
        if not mouse.left:
            self.dragging = False
            return
        if not self.dragging and mouse.hovered_entity is self.hit:
            self.dragging = True
        if self.dragging and self.w > 0:
            r = (mouse.x - self.x0) / self.w
            p = self.param
            self.set(p.lo + max(0.0, min(1.0, r)) * (p.hi - p.lo))


class Graph:
    """왼쪽 위 기준 (x_px, y_px)에 w × h px 그래프. 가로는 앞으로 거리, 세로는 높이 또는 옆으로."""

    def __init__(self, parent, x_px: float, y_px: float, w_px: float, h_px: float, title: str):
        self.parent = parent
        self.x, self.y, self.w, self.h = x_px, y_px, w_px, h_px
        box(parent, x_px, y_px, w_px, h_px, col=theme.PANEL_SOFT)
        label(parent, title, x_px + 16, y_px + 22, scale=0.66, col=theme.TEXT_SUB)
        self.pad_l, self.pad_r, self.pad_t, self.pad_b = 46, 18, 40, 30
        self.layer = Entity(parent=parent)
        self.xr = (0.0, 1.0)
        self.yr = (0.0, 1.0)

    def to_ui(self, a: float, b: float) -> tuple[float, float, float]:
        """(앞으로 m, 세로 m) → UI 좌표. 범위 밖은 그래프 가장자리에 붙인다."""
        (x0, x1), (y0, y1) = self.xr, self.yr
        rx = 0.0 if x1 == x0 else max(0.0, min(1.0, (a - x0) / (x1 - x0)))
        ry = 0.0 if y1 == y0 else max(0.0, min(1.0, (b - y0) / (y1 - y0)))
        px = self.x + self.pad_l + rx * (self.w - self.pad_l - self.pad_r)
        py = self.y + self.h - self.pad_b - ry * (self.h - self.pad_t - self.pad_b)
        return (ux(px), uy(py), 0)

    def reset(self, xr: tuple[float, float], yr: tuple[float, float], grid_x: float, grid_y: float) -> None:
        """축 범위를 정하고 눈금과 숫자를 다시 그린다."""
        destroy(self.layer)
        self.layer = Entity(parent=self.parent, z=-0.03)
        self.xr, self.yr = xr, yr
        segs = []
        v = xr[0]
        while v <= xr[1] + 1e-6:
            segs += [self.to_ui(v, yr[0]), self.to_ui(v, yr[1])]
            self._tick(*self.to_ui(v, yr[0])[:2], f"{v:g}", below=True)
            v += grid_x
        v = yr[0]
        while v <= yr[1] + 1e-6:
            segs += [self.to_ui(xr[0], v), self.to_ui(xr[1], v)]
            self._tick(*self.to_ui(xr[0], v)[:2], f"{v:g}", below=False)
            v += grid_y
        # Mesh line은 Ursina에서 이어진 선(strip)으로 그려지므로 눈금선은 한 줄씩 따로 만든다
        for a, b in zip(segs[::2], segs[1::2]):
            self.lines([a, b], GRID, 1)

    def _tick(self, x: float, y: float, text: str, below: bool) -> None:
        if below:
            Text(text, parent=self.layer, position=(x, y - 14 * PX), origin=(0, 0), scale=0.5, color=theme.TEXT_SUB)
        else:
            Text(text, parent=self.layer, position=(x - 8 * PX, y), origin=(0.5, 0), scale=0.5, color=theme.TEXT_SUB)

    def lines(self, verts: list, col, thickness: int = 3) -> None:
        """이어진 점 목록을 선 하나로 그린다. 점을 (p0, p1, p1, p2, ...) 쌍으로 넣어
        Mesh line이 이어진 선(strip)이든 두 점씩 끊는 선분이든 같은 모양이 되게 한다 (minimap.py와 같은 방식)."""
        segs = []
        for a, b in zip(verts, verts[1:]):
            segs += [a, b]
        verts = segs
        if len(verts) >= 2:
            Entity(parent=self.layer, model=Mesh(vertices=verts, mode="line", thickness=thickness), color=col)

    def dot(self, a: float, b: float, size_px: float, col, text: str = "") -> None:
        x, y, _ = self.to_ui(a, b)
        Entity(parent=self.layer, model=Quad(radius=0.5), position=(x, y, -0.01), scale=(size_px * PX, size_px * PX),
               color=col)
        if text:
            Text(text, parent=self.layer, position=(x, y + (size_px / 2 + 12) * PX, -0.01), origin=(0, 0), scale=0.55,
                 color=col)


def _grid_step(span: float) -> float:
    """눈금 간격: 칸이 4~8개쯤 되게 5, 10, 20, 50 m 중에서."""
    for s in (5.0, 10.0, 20.0, 50.0):
        if span / s <= 8:
            return s
    return 100.0


class LabPage:
    """슬라이더 연습장 화면 하나. menu(MainMenu)의 page_root 아래에 그린다."""

    def __init__(self, menu, root, level: int):
        self.menu = menu
        self.root = root
        self.lab = lm.lab_for(level)
        self.values = lm.defaults(self.lab)
        self.focus = self.lab.focus
        self.target = lm.TARGET_DEFAULT
        self.overlay = True
        self.dirty = True
        self.since = 0.0
        self.shots: list[lm.LabShot] = []
        self._build()

    # 그리기 ------------------------------------------------------------------
    def _build(self) -> None:
        W = screen_w_px()
        root = self.root
        x = 48 + 40
        cfg = self.menu.cfg
        dev = self.menu.shell.dev
        # 레벨 탭: 해금된 레벨만 누를 수 있다 (도감과 같은 기준)
        for lv in range(1, len(lm.LABS) + 1):
            open_ = lv <= cfg.level or dev
            cur = lv == self.lab.level
            b = make_button(root, f"Lv{lv}", x + 50 + (lv - 1) * 112, TOP + 100, 100, 44,
                            on_click=(lambda v=lv: self.menu.open_lab(v)) if open_ and not cur else None,
                            primary=cur, text_scale=0.8)
            if not open_:
                b.color = theme.FIELD_LOCKED
                b.text_color = theme.TEXT_SUB
        label(root, "식 틀  " + "   ".join(lm.template_lines(self.lab)), x, TOP + 152, scale=0.78, col=theme.CANON)
        self.formula_text = label(root, "", x, TOP + 184, scale=0.64, col=theme.TEXT_SUB)
        label(root, self.lab.tip, x, TOP + 214, scale=0.6, col=theme.PURPLE_TEXT, wordwrap=58)

        sw = 440
        self.sliders: dict[str, Slider] = {}
        for i, p in enumerate(self.lab.params):
            self.sliders[p.key] = Slider(root, x + 60, TOP + 262 + i * 74, sw, p, self.values[p.key], self._changed)

        ry = TOP + 262 + 4 * 74 + 8
        label(root, "과녁까지", x, ry, scale=0.78)
        arrow_button(root, x + 160, ry, -1, lambda: self._move_target(-1))
        self.target_text = label(root, "", x + 230, ry, scale=0.85, origin=(0, 0))
        arrow_button(root, x + 300, ry, +1, lambda: self._move_target(+1))

        oy = ry + 62
        self.overlay_text = label(root, "", x, oy, scale=0.72)
        self.switch = Switch(root, x + 470, oy, on_click=self._toggle_overlay)
        self.switch.set(self.overlay)

        # 오른쪽 그래프 두 장
        gx = x + 640
        gw = W - 48 - 40 - gx
        self.side = Graph(root, gx, TOP + 80, gw, 330, "옆에서 본 궤적 · 가로 앞으로 거리 (m), 세로 높이 (m)")
        self.top = Graph(root, gx, TOP + 424, gw, 200, "위에서 본 궤적 · 가로 앞으로 거리 (m), 세로 옆으로 (m, 위가 오른쪽)")
        self.result_text = label(root, "", gx + 8, TOP + 652, scale=0.8)
        self.cost_text = label(root, "", gx + 8, TOP + 686, scale=0.66, col=theme.TEXT_SUB)
        self.legend_text = label(root, "", gx + 8, TOP + 716, scale=0.6, col=theme.TEXT_SUB)
        self._refresh_labels()

    def _refresh_labels(self) -> None:
        self.target_text.text = f"{self.target} m"
        self.overlay_text.text = f"0.5배 · 2배 겹쳐 보기 (계수 {self.focus})"
        self.formula_text.text = "지금 식  " + "  ·  ".join(
            f"{c} = {s}" for c, s in zip("xyz", (lambda sp: (sp.x, sp.y, sp.z))(lm.fill(self.lab, self.values)))
            if c in self.lab.comps)

    # 조작 ------------------------------------------------------------------
    def _changed(self, key: str, v: float) -> None:
        """슬라이더 값이 바뀜. 마지막으로 만진 계수가 겹쳐 보기 대상이 된다."""
        self.values[key] = v
        self.focus = key
        self.dirty = True
        self._refresh_labels()

    def _move_target(self, d: int) -> None:
        self.target = max(lm.TARGET_MIN, min(lm.TARGET_MAX, self.target + d * lm.TARGET_STEP))
        self.dirty = True
        self._refresh_labels()

    def _toggle_overlay(self) -> None:
        self.overlay = not self.overlay
        self.switch.set(self.overlay)
        self.menu.shell.audio.play("click")
        self.dirty = True

    def tick(self, dt: float) -> None:
        """메인 화면 update에서 매 프레임 부른다. 값이 바뀌었으면 묶어서 다시 계산한다."""
        self.since += dt
        if self.dirty and self.since >= RECALC_GAP:
            self.recalc()

    # 계산과 그래프 -------------------------------------------------------------
    def recalc(self) -> None:
        self.dirty = False
        self.since = 0.0
        main = lm.shoot(self.lab.level, lm.fill(self.lab, self.values), self.target)
        extra: list[tuple[float, lm.LabShot]] = []
        if self.overlay:
            for f in lm.SCALES:
                spec = lm.fill(self.lab, lm.scaled(self.values, self.focus, f))
                extra.append((f, lm.shoot(self.lab.level, spec, self.target)))
        self.shots = [main] + [s for _, s in extra]
        self._draw(main, extra)
        self.result_text.text = lm.result_line(main, self.target)
        self.result_text.color = theme.OK if main.hit else (theme.DANGER if not main.ok else theme.TEXT)
        self.cost_text.text = lm.cost_line(main)
        cost_over = main.ok and main.cost > main.cap
        self.cost_text.color = theme.PINK if cost_over else theme.TEXT_SUB
        if extra:
            self.legend_text.text = (f"주황 지금 궤적 · 보라 {self.focus}×0.5: {lm.short_result(extra[0][1], self.target)}"
                                     f" · 초록 {self.focus}×2: {lm.short_result(extra[1][1], self.target)}")
        else:
            self.legend_text.text = "주황 지금 궤적 · 동그라미 분홍 과녁, 파랑 내 탱크"

    def _draw(self, main: lm.LabShot, extra: list[tuple[float, lm.LabShot]]) -> None:
        b = lm.bounds([main] + [s for _, s in extra], self.target)
        gx = _grid_step(b.fwd[1] - b.fwd[0])
        self.side.reset(b.fwd, b.up, gx, _grid_step(b.up[1] - b.up[0]) if b.up[1] - b.up[0] > 20 else 5.0)
        self.top.reset(b.fwd, (-b.side, b.side), gx, b.side)
        # 땅 (높이 0)과 가운데 줄
        self.side.lines([self.side.to_ui(b.fwd[0], 0), self.side.to_ui(b.fwd[1], 0)], GROUND, 2)
        self.top.lines([self.top.to_ui(b.fwd[0], 0), self.top.to_ui(b.fwd[1], 0)], theme.rgb(36, 54, 84, 60), 1)
        # 0.5배, 2배를 먼저 그리고 지금 궤적을 맨 위에
        for (f, s), col in zip(extra, (LINE_HALF, LINE_DOUBLE)):
            self._trace(s, col, 2)
        self._trace(main, LINE_MAIN, 4)
        # 내 탱크와 과녁 (탱크 충돌 구 중심 높이)
        for g, (a, v) in ((self.side, (0.0, 1.0)), (self.top, (0.0, 0.0))):
            g.dot(a, v, 16, theme.ACCENT, "나")
        for g, (a, v) in ((self.side, (self.target, 1.0)), (self.top, (self.target, 0.0))):
            g.dot(a, v, 20, theme.PINK, "과녁")
        if main.land is not None and main.ok:
            self.side.dot(main.land[0], main.land[1], 10, theme.DANGER)
            self.top.dot(main.land[0], main.land[2], 10, theme.DANGER)

    def _trace(self, shot: lm.LabShot, col, thickness: int) -> None:
        if not shot.ok or len(shot.points) < 2:
            return
        pts = shot.points[:: max(1, len(shot.points) // 160)] + [shot.points[-1]]
        self.side.lines([self.side.to_ui(p[0], p[1]) for p in pts], col, thickness)
        self.top.lines([self.top.to_ui(p[0], p[2]) for p in pts], col, thickness)
