"""메인 화면과 화면 전환 (06 렌더링과 UI · 메인 화면, S-028, S-029). 담당: 클라이언트.

창 하나 안에서 메인 화면 ↔ 게임 화면을 오간다. Ursina 창은 한 프로세스에 하나만 만들 수 있으므로
게임 화면으로 갈 때는 scene.clear()로 지난 화면의 Entity를 모두 지우고 새로 만든다.
화면 전환을 맡는 Shell은 eternal Entity라서 지워지지 않는다.

메인 화면은 여러 화면(page)을 오가는 구조다. 홈에서 버튼을 누르면 그 화면으로 들어가고,
화면 왼쪽 위 "뒤로"나 Esc로 홈에 돌아온다.

    홈 ─┬─ 매칭 시작 (온라인)        ─ 대기 → 게임 화면
        ├─ 로컬 대전                  ─ 레벨 고르기 → 게임 화면
        ├─ 프로필                     ─ 전적, 승률, 명중률, 자주 쓴 함수, 해금 → 프로필 편집 / 대전 기록
        ├─ 대전 기록                  ─ 최근 판 (상대, 결과, 경험치, 명중)
        ├─ 함수 도감 · 연습
        ├─ 프로필 편집                ─ 닉네임, 호스트 주소
        └─ 설정                       ─ 소리, 음량, FPS

프로필과 대전 기록은 호스트 DB에서 온다. 매칭 대기열에 들어가지 않는 조회 전용 연결
(history_request)을 별도 스레드에서 보내고, 받은 값은 Shell.history에 둔다.
색은 모두 client/theme.py의 이름으로만 쓴다 (그래픽 작업이 색을 바꾸면 그대로 따라간다).
"""

from __future__ import annotations

import asyncio
import math
import random
import threading
import time as _time
from typing import Callable

from ursina import (Button, Entity, InputField, Text, Ursina, application, camera, color, destroy,
                    scene as u_scene, time, window)
from ursina.models.procedural.quad import Quad

from core import progression, rules
from core.levels import get_level
from core.terrain import Terrain
from client import audio, menu_model as mm, scene, theme, winime
from client.camera import look_rotation
from client.fonts import setup_korean_font

PX = theme.PX
MENU_SEED = 20261130      # 메인 화면 배경 지형 시드 (늘 같은 풍경)
CONNECT_TIMEOUT = 10.0    # 온라인 접속을 기다리는 최대 시간 (초)
TOP = 130                 # 제목 줄 아래, 화면 본문이 시작하는 높이 (px)
HISTORY_ROWS = 10         # 대전 기록 화면에 보이는 줄 수
HOME_ROWS = 5             # 홈 화면 '최근 대전'에 보이는 줄 수
TONE = {"win": "OK", "loss": "PINK", "draw": "WARN"}   # 결과별 theme 색 이름


def ux(px: float) -> float:
    """1600 × 900 기준 왼쪽에서 px 떨어진 UI x 좌표."""
    return -window.aspect_ratio / 2 + px * PX


def uy(px: float) -> float:
    """위에서 px 떨어진 UI y 좌표."""
    return 0.5 - px * PX


def screen_w_px() -> float:
    """화면 너비 (목업 px 단위)."""
    return window.aspect_ratio * 900


def tone_color(tone: str):
    """결과 이름 → theme 색."""
    return getattr(theme, TONE.get(tone, "TEXT_SUB"))


def make_button(parent, text: str, x_px: float, y_px: float, w_px: float, h_px: float,
                on_click: Callable[[], None] | None = None, primary: bool = True, text_scale: float = 0.9,
                col=None) -> Button:
    """둥근 버튼. x_px, y_px는 버튼 가운데. primary면 하늘색 바탕에 흰 글자, 아니면 옅은 바탕에 남색 글자."""
    b = Button(text=text, parent=parent, position=(ux(x_px), uy(y_px), -0.02), scale=(w_px * PX, h_px * PX),
               color=col if col is not None else (theme.ACCENT if primary else theme.BUTTON_SOFT),
               model=Quad(radius=min(0.5, 18 / h_px), aspect=w_px / h_px))
    if b.text_entity is not None:     # 글자 없는 버튼은 text_entity가 없다 (Ursina 7은 text_color도 못 바꾼다)
        b.text_color = theme.TEXT_ON_ACCENT if primary else theme.ACCENT_DARK
        b.text_entity.scale *= text_scale
    if on_click is not None:
        b.on_click = on_click
    return b


def label(parent, text: str, x_px: float, y_px: float, scale: float = 0.8, col=None, origin=(-0.5, 0),
          wordwrap: int = 0) -> Text:
    """글 한 줄 (기본 왼쪽 기준). wordwrap은 줄바꿈 글자 수 (0이면 안 함)."""
    if wordwrap:
        text = mm.wrap(text, wordwrap)
    return Text(text, parent=parent, position=(ux(x_px), uy(y_px), -0.02), origin=origin, scale=scale,
                color=col if col is not None else theme.TEXT, use_tags=False)


def box(parent, x_px: float, y_px: float, w_px: float, h_px: float, col=None, accent: bool = False,
        shadow: bool = False) -> Entity:
    """왼쪽 위 기준 둥근 판."""
    return theme.panel(parent, (ux(x_px), uy(y_px)), (w_px * PX, h_px * PX), col=col, accent=accent, shadow=shadow)


class XpBarView(Entity):
    """경험치 막대: 둥근 회색 판 위에 하늘색 채움."""

    def __init__(self, parent, x_px: float, y_px: float, w_px: float, h_px: float = 14):
        super().__init__(parent=parent)
        self.w = w_px * PX
        Entity(parent=self, model=Quad(radius=0.5, aspect=w_px / h_px), origin=(-0.5, 0),
               position=(ux(x_px), uy(y_px), -0.015), scale=(self.w, h_px * PX), color=theme.BAR_BG)
        self.fill = Entity(parent=self, model="quad", origin=(-0.5, 0), position=(ux(x_px), uy(y_px), -0.02),
                           scale=(0.0001, h_px * PX), color=theme.ACCENT)

    def set_ratio(self, ratio: float, col=None) -> None:
        self.fill.scale_x = max(0.0001, self.w * min(1.0, max(0.0, ratio)))
        if col is not None:
            self.fill.color = col


def tile(parent, x_px: float, y_px: float, w_px: float, h_px: float, title: str, sub: str,
         on_click: Callable[[], None], accent=None, tint=None) -> Button:
    """홈 화면의 큰 메뉴 칸: 옅은 파스텔 둥근 판 + 왼쪽 색 띠 + 제목과 설명. 칸 전체가 버튼이다."""
    b = Button(parent=parent, position=(ux(x_px + w_px / 2), uy(y_px + h_px / 2), -0.01),
               scale=(w_px * PX, h_px * PX), color=tint if tint is not None else theme.PANEL,
               highlight_color=theme.PANEL,
               pressed_color=theme.FIELD_ACTIVE, model=Quad(radius=min(0.5, 16 / h_px), aspect=w_px / h_px))
    b.on_click = on_click
    # 세로로 긴 Quad(radius)는 모서리가 X자로 꼬이므로 둥글리지 않은 띠를 쓴다
    Entity(parent=parent, model="quad", origin=(-0.5, 0.5),
           position=(ux(x_px + 16), uy(y_px + 22), -0.02), scale=(6 * PX, (h_px - 44) * PX),
           color=accent if accent is not None else theme.ACCENT)
    label(parent, title, x_px + 36, y_px + h_px / 2 - 16, scale=1.15)
    label(parent, sub, x_px + 36, y_px + h_px / 2 + 20, scale=0.68, col=theme.TEXT_SUB)
    return b


# ---------------------------------------------------------------------------
# 메인 화면
# ---------------------------------------------------------------------------


class MainMenu(Entity):
    """메인 화면. 화면(page) 하나를 그리고, 홈 ↔ 각 화면을 오간다. 버튼은 shell(Shell)의 메서드를 부른다."""

    TITLES = {"home": "", "match": "매칭 시작", "local": "로컬 대전", "profile": "프로필", "history": "대전 기록",
              "dex": "함수 도감 · 연습", "edit": "프로필 편집", "settings": "설정"}

    def __init__(self, shell: "Shell", start_page: str = "home", notice: str | None = None):
        super().__init__()
        self.shell = shell
        self.cfg = shell.cfg
        self.page = ""
        self.page_root: Entity | None = None
        self.online_session = None          # 매칭 중인 RemoteSession
        self.online_events: list = []       # 판 시작 전에 받은 Event (게임 화면에 다시 넘긴다)
        self.online_started = 0.0
        self.local_choice = self.cfg.local_level
        self.nick_field = self.host_field = None
        self._orbit = 0.0
        self._seen_version = shell.history_version
        self.notice_text = notice

        self._build_world()
        self.ui = Entity(parent=camera.ui)
        self._build_header()
        self.open(start_page, sound=False)
        if self.cfg.nickname:
            shell.refresh_history()

    # 배경 ---------------------------------------------------------------------
    def _build_world(self) -> None:
        """배경 지형과 탱크 두 대. 게임과 같은 그리기 코드를 쓴다."""
        terrain = Terrain.for_level(MENU_SEED, 1)
        self.world = Entity()
        scene.Backdrop(MENU_SEED, terrain.size, parent=self.world)
        scene.TerrainView(terrain.grid(), terrain.size, parent=self.world)
        state, _ = rules.new_match(MENU_SEED, 1, ["1P", "2P"])
        for k, t in enumerate(state.tanks):
            view = scene.TankView(t.id, t.name, k, parent=self.world)
            view.set_pose(t.pos, t.yaw)
            view.set_label(None)
        a, b = state.tanks[0].pos, state.tanks[1].pos
        self.center = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
        self.radius = max(60.0, terrain.size * 0.75)
        camera.fov = 60

    def update(self) -> None:
        """카메라를 천천히 돌리고, 매칭 중이면 접속 상태를, 기록을 새로 받았으면 화면을 다시 그린다."""
        self._orbit += time.dt * 4.0      # 초당 4도
        ang = math.radians(self._orbit)
        cx, cy, cz = self.center
        pos = (cx + math.sin(ang) * self.radius, cy + self.radius * 0.45, cz + math.cos(ang) * self.radius)
        camera.world_position = scene_point(pos)
        # 게임 카메라와 같은 계산으로 기울기 없이 가운데를 바라본다 (Ursina look_at은 위아래가 뒤집힐 수 있음)
        rx, ry = look_rotation(pos, self.center)
        camera.world_rotation = scene_point((rx, ry, 0))
        if self.online_session is not None:
            self._poll_online()
        # 입력칸: 글을 쓰는 중인 칸은 옅은 하늘색 (Ursina 기본은 검게 바뀐다)
        for f in self._fields():
            f.color = theme.FIELD_ACTIVE if f.active else theme.FIELD
            f.text_field.text_entity.color = theme.TEXT
        if self._seen_version != self.shell.history_version:
            self._seen_version = self.shell.history_version
            self._refresh_header()
            if self.page in ("home", "profile", "history"):
                self.open(self.page, sound=False)

    # 머리 줄 (모든 화면 공통) ----------------------------------------------------------
    def _build_header(self) -> None:
        """왼쪽 위 제목, 오른쪽 위 내 닉네임·레벨·경험치 칩 (누르면 프로필)."""
        ui = self.ui
        W = screen_w_px()
        self.title_big = label(ui, "수식 탱크 대전", 52, 62, scale=2.2, col=theme.PURPLE_TEXT)
        self.title_sub = label(ui, "x(t), y(t), z(t)를 직접 써서 쏘는 3D 턴제 탱크 대전", 56, 104, scale=0.72,
                               col=theme.TEXT_SUB)
        cw = 380
        chip = Button(parent=ui, position=(ux(W - 48 - cw / 2), uy(70), -0.01), scale=(cw * PX, 76 * PX),
                      color=theme.PANEL, highlight_color=theme.PANEL_SOFT, model=Quad(radius=0.3, aspect=cw / 76))
        chip.on_click = lambda: self.open("profile")
        self.chip_name = label(ui, "", W - 48 - cw + 20, 52, scale=0.8)
        self.chip_xp = label(ui, "", W - 68, 52, scale=0.66, col=theme.ACCENT_DARK, origin=(0.5, 0))
        self.chip_bar = XpBarView(ui, W - 48 - cw + 20, 84, cw - 40, 10)
        self._refresh_header()

    def _refresh_header(self) -> None:
        cfg = self.cfg
        bar = progression.xp_bar(cfg.xp)
        name = cfg.nickname or "닉네임 없음"
        self.chip_name.text = f"{name} · {mm.level_title(bar.level)}"
        self.chip_xp.text = mm.xp_text(cfg.xp)
        self.chip_bar.set_ratio(bar.ratio)

    # 화면 전환 ------------------------------------------------------------------
    def open(self, key: str, sound: bool = True) -> None:
        """화면 하나를 연다. 지난 화면의 요소는 지운다. 종료는 바로 끝낸다."""
        if key == "quit":
            self.shell.quit()
            return
        if self.online_session is not None and key != "match":
            self.cancel_online()
        if sound:
            self.shell.audio.play("click")
        if self.page_root is not None:
            destroy(self.page_root)
        self.nick_field = self.host_field = None
        self.page = key if key in self.TITLES else "home"
        root = Entity(parent=self.ui)
        self.page_root = root
        builder = getattr(self, f"_page_{self.page}")
        if self.page != "home":
            self._frame(root, self.TITLES[self.page])
        builder(root)

    def back(self) -> None:
        """한 단계 위로: 프로필 편집 → 프로필, 나머지 → 홈."""
        self.open("profile" if self.page == "edit" else "home")

    def input(self, key: str) -> None:
        typing = any(f.active for f in self._fields())
        if key == "escape" and not typing and self.page != "home":
            self.back()

    def _fields(self) -> list:
        return [f for f in (self.nick_field, self.host_field) if f is not None]

    def _frame(self, root, title: str) -> None:
        """홈이 아닌 화면의 큰 흰 판, 뒤로 버튼, 제목."""
        W = screen_w_px()
        box(root, 48, TOP, W - 96, 900 - TOP - 40, accent=True, shadow=True)
        make_button(root, "뒤로 (Esc)", 48 + 24 + 75, TOP + 44, 150, 46, on_click=self.back, primary=False,
                    text_scale=0.8)
        label(root, title, 48 + 200, TOP + 44, scale=1.5)

    # 홈 ------------------------------------------------------------------------
    def _page_home(self, root) -> None:
        """홈: 왼쪽에 내 정보와 큰 '매칭 시작', 오른쪽에 메뉴 칸 6개, 아래에 최근 대전 3판."""
        W = screen_w_px()
        cfg = self.cfg
        bar = progression.xp_bar(cfg.xp)

        # 내 정보 카드 (누르면 프로필)
        cx, cy, cw, ch = 48, TOP + 10, 520, 250
        card = Button(parent=root, position=(ux(cx + cw / 2), uy(cy + ch / 2), -0.005), scale=(cw * PX, ch * PX),
                      color=theme.PANEL, highlight_color=theme.PANEL_SOFT, model=Quad(radius=0.08, aspect=cw / ch))
        card.on_click = lambda: self.open("profile")
        label(root, cfg.nickname or "닉네임을 정해 주세요", cx + 26, cy + 36, scale=0.95,
              col=theme.TEXT if cfg.nickname else theme.PINK)
        label(root, mm.level_title(bar.level), cx + 26, cy + 84, scale=1.6)
        label(root, mm.xp_text(cfg.xp), cx + cw - 26, cy + 88, scale=0.72, col=theme.ACCENT_DARK, origin=(0.5, 0))
        XpBarView(root, cx + 26, cy + 124, cw - 52).set_ratio(bar.ratio)
        label(root, mm.next_unlock_text(cfg.xp), cx + 26, cy + 156, scale=0.66, col=theme.TEXT_SUB)
        h = self.shell.history
        if h is not None and h.found:
            line = f"{mm.record_text(h.wins, h.losses, h.draws)} · 승률 {mm.win_rate(h.wins, h.losses, h.draws)}" \
                   f" · 명중률 {mm.percent(h.hits, h.shots)}"
        else:
            line = "쓸 수 있는 것  " + mm.unlocked_text(bar.level)
        label(root, line, cx + 26, cy + 190, scale=0.68, col=theme.CANON)
        label(root, "눌러서 프로필 보기", cx + cw - 26, cy + 224, scale=0.58, col=theme.TEXT_SUB, origin=(0.5, 0))

        # 큰 매칭 시작 버튼
        my = cy + ch + 30
        big = make_button(root, "", cx + cw / 2, my + 60, cw, 120, on_click=lambda: self.open("match"))
        label(root, "매칭 시작", cx + cw / 2, my + 46, scale=1.9, col=theme.TEXT_ON_ACCENT, origin=(0, 0)).z = -0.05
        label(root, "레벨이 비슷한 상대와 온라인 대전", cx + cw / 2, my + 92, scale=0.7,
              col=theme.TEXT_ON_ACCENT, origin=(0, 0)).z = -0.05
        big.highlight_color = theme.ACCENT_DARK
        make_button(root, "종료", cx + 70, 900 - 60, 140, 46, on_click=self.shell.quit, primary=False,
                    text_scale=0.8)

        # 메뉴 칸 6개 (2열 × 3행)
        gx = 600
        gw = (W - gx - 48 - 20) / 2
        # 칸마다 탱크 색 계열의 파스텔 (띠 색, 바탕 색)
        items = [("local", "로컬 대전", "한 PC에서 둘이 번갈아 쏘기", theme.MINT, theme.MINT_SOFT),
                 ("profile", "프로필", "레벨, 전적, 명중률, 자주 쓴 함수", theme.ACCENT, theme.SKY_SOFT),
                 ("history", "대전 기록", "최근 판과 얻은 경험치", theme.CREAM, theme.CREAM_SOFT),
                 ("dex", "함수 도감 · 연습", "레벨별 함수와 예시 식", theme.LAVENDER, theme.LAVENDER_SOFT),
                 ("edit", "프로필 편집", "닉네임과 호스트 주소", theme.PINK, theme.PINK_SOFT),
                 ("settings", "설정", "소리, 음량, FPS 표시", theme.PURPLE_TEXT, theme.PANEL_SOFT)]
        for i, (key, title, sub, col, tint) in enumerate(items):
            r, c = divmod(i, 2)
            tile(root, gx + c * (gw + 20), cy + r * 120, gw, 104, title, sub,
                 on_click=(lambda k=key: self.open(k)), accent=col, tint=tint)

        # 최근 대전 (아래 판 높이에 맞춰 5판)
        ry = cy + 3 * 120 + 6
        box(root, gx, ry, W - gx - 48, 900 - 40 - ry)
        label(root, "최근 대전", gx + 24, ry + 30, scale=0.85)
        label(root, self.shell.history_status, W - 48 - 24, ry + 30, scale=0.6, col=theme.TEXT_SUB, origin=(0.5, 0))
        rows = list(h.matches[:HOME_ROWS]) if h is not None else []
        if not rows:
            msg = "아직 대전 기록이 없습니다. 매칭 시작으로 첫 판을 해 보세요." if cfg.nickname else \
                "프로필 편집에서 닉네임과 호스트 주소를 정하면 기록을 불러옵니다."
            label(root, msg, gx + 24, ry + 80, scale=0.68, col=theme.TEXT_SUB)
        for i, m in enumerate(rows):
            self._history_row(root, gx + 16, ry + 58 + i * 52, W - gx - 48 - 32, mm.match_row(m), compact=True)
        if self.notice_text:
            label(root, self.notice_text, cx, 900 - 104, scale=0.66, col=theme.PINK)

    def _history_row(self, root, x: float, y: float, w: float, row: mm.MatchRow, compact: bool = False) -> None:
        """대전 기록 한 줄: 결과 배지, 상대, 내용, 경험치, 시각."""
        h = 44 if compact else 50
        box(root, x, y, w, h, col=theme.PANEL_SOFT)
        badge = Entity(parent=root, model=Quad(radius=0.4, aspect=90 / 30), position=(ux(x + 60), uy(y + h / 2), -0.02),
                       scale=(90 * PX, 30 * PX), color=tone_color(row.tone))
        label(root, row.badge, x + 60, y + h / 2, scale=0.66, col=theme.TEXT_ON_ACCENT, origin=(0, 0)).z = -0.03
        label(root, row.opponent, x + 124, y + h / 2, scale=0.75)
        label(root, row.detail, x + 124 + min(260, w * 0.28), y + h / 2, scale=0.62, col=theme.TEXT_SUB)
        label(root, row.xp, x + w - 200, y + h / 2, scale=0.72, col=theme.ACCENT_DARK, origin=(0.5, 0))
        label(root, row.when, x + w - 16, y + h / 2, scale=0.58, col=theme.TEXT_SUB, origin=(0.5, 0))
        return badge

    # 매칭 시작 (온라인) -------------------------------------------------------------
    def _page_match(self, root) -> None:
        cfg = self.cfg
        x = 48 + 40
        W = screen_w_px()
        label(root, "레벨이 비슷한 상대와 묶입니다. 처음에는 레벨 차 1까지, 20초 기다릴 때마다 1씩 넓어집니다. "
                    "판 레벨은 두 사람 중 낮은 쪽이고, 끝나면 경험치를 받습니다.", x, TOP + 110, scale=0.72,
              col=theme.TEXT_SUB, wordwrap=95)
        bar = progression.xp_bar(cfg.xp)
        label(root, "닉네임", x, TOP + 190, scale=0.7, col=theme.TEXT_SUB)
        label(root, cfg.nickname or "(없음)", x, TOP + 226, scale=1.2, col=theme.TEXT if cfg.nickname else theme.PINK)
        label(root, "레벨", x + 380, TOP + 190, scale=0.7, col=theme.TEXT_SUB)
        label(root, mm.level_title(bar.level), x + 380, TOP + 226, scale=1.2)
        label(root, "호스트", x + 760, TOP + 190, scale=0.7, col=theme.TEXT_SUB)
        label(root, f"{cfg.host}:{cfg.port}", x + 760, TOP + 226, scale=1.2)
        make_button(root, "바꾸기", W - 48 - 40 - 70, TOP + 226, 140, 46, on_click=lambda: self.open("edit"),
                    primary=False, text_scale=0.8)
        self.online_status = label(root, "", x, TOP + 320, scale=0.95, col=theme.ACCENT_DARK, wordwrap=80)
        self.online_queue = label(root, "", x, TOP + 370, scale=0.75, col=theme.TEXT_SUB, wordwrap=90)
        self.match_btn = make_button(root, "매칭 시작", x + 160, TOP + 470, 320, 84, on_click=self.start_online,
                                     text_scale=1.3)
        self.cancel_btn = make_button(root, "매칭 취소", x + 160, TOP + 470, 320, 84, on_click=self.cancel_online,
                                      primary=False)
        self.cancel_btn.enabled = False
        if not cfg.nickname:
            self.online_status.text = "먼저 프로필 편집에서 닉네임을 정해 주세요"
            self.online_status.color = theme.PINK
            self.match_btn.enabled = False
            make_button(root, "프로필 편집으로", x + 160, TOP + 570, 320, 56, on_click=lambda: self.open("edit"),
                        primary=False)

    def start_online(self) -> None:
        """호스트에 접속한다. 접속과 대기는 update에서 살핀다 (화면이 멈추지 않게)."""
        if self.online_session is not None or not self.cfg.nickname:
            return
        from net.host import code_version
        from session import RemoteSession
        cfg = self.cfg
        self.online_events = []
        s = RemoteSession(cfg.host, cfg.port, cfg.nickname, version=code_version())
        s.on_event(self.online_events.append)
        s.net.start()
        self.online_session = s
        self.online_started = _time.monotonic()
        self.online_status.color = theme.ACCENT_DARK
        self.online_status.text = f"{cfg.host}:{cfg.port}에 접속하는 중…"
        self.online_queue.text = ""
        self.match_btn.enabled = False
        self.cancel_btn.enabled = True
        self.shell.audio.play("click")

    def cancel_online(self) -> None:
        """매칭을 그만둔다 (대기열에서 빠진다)."""
        s = self.online_session
        self.online_session = None
        if s is not None:
            s.close()
        if self.page == "match":
            self.match_btn.enabled = True
            self.cancel_btn.enabled = False
            self.online_status.color = theme.TEXT_SUB
            self.online_status.text = "매칭을 취소했습니다"
            self.online_queue.text = ""

    def _poll_online(self) -> None:
        """접속 상태, 대기열 안내, 판 시작을 확인한다."""
        s = self.online_session
        now = _time.monotonic()
        try:
            s.tick(now)
        except Exception as exc:   # 네트워크 문제로 메인 화면이 멈추지 않게
            s.last_error = str(exc)
            s.status = "failed"
        if s.status == "failed" or (s.my_id is None and now - self.online_started > CONNECT_TIMEOUT):
            reason = s.last_error or "응답이 없습니다"
            self.cancel_online()
            self.online_status.color = theme.DANGER
            self.online_status.text = f"접속 실패: {reason}"
            self.shell.audio.play("error")
            return
        if s.profile is not None and s.profile.xp != self.cfg.xp:
            # 호스트가 알려 준 경험치가 원본이다
            self.cfg.xp = s.profile.xp
            self.cfg.save()
            self._refresh_header()
        if s.my_id is None:
            return
        waited = int(now - self.online_started)
        q = s.queue_status
        self.online_status.color = theme.ACCENT_DARK
        self.online_status.text = f"상대를 찾는 중… {waited}초"
        if q is not None:
            self.online_queue.text = f"대기 {q.waiting}명 · 내 레벨 {q.level} · 지금 허용 레벨 차 ±{q.gap}"
        if s.state is not None:
            # 판이 시작됐다: 지금까지 받은 Event와 함께 게임 화면으로 넘긴다
            self.online_session = None
            s._handlers.remove(self.online_events.append)
            self.shell.start_online(s, list(self.online_events))

    # 로컬 대전 -------------------------------------------------------------------
    def _page_local(self, root) -> None:
        x = 48 + 40
        label(root, "한 PC에서 두 사람이 번갈아 쏩니다. 경험치는 온라인 대전에서만 쌓이고, "
                    "온라인에서 연 레벨까지 고를 수 있습니다.", x, TOP + 110, scale=0.72, col=theme.TEXT_SUB, wordwrap=95)
        allowed = mm.local_levels(self.cfg.xp, dev=self.shell.dev)
        if self.local_choice not in allowed:
            self.local_choice = allowed[-1]
        label(root, "레벨 고르기", x, TOP + 180, scale=0.85)
        self.level_buttons = {}
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            lv = entry.level
            open_ = lv in allowed
            text = f"Lv{lv} {entry.name}" if open_ else f"Lv{lv} 잠김"
            b = make_button(root, text, x + 95 + i * 210, TOP + 240, 190, 60,
                            on_click=(lambda v=lv: self._pick_local(v)), primary=lv == self.local_choice,
                            text_scale=0.85)
            if not open_:
                b.disabled = True
                b.color = theme.FIELD_LOCKED
                b.text_color = theme.TEXT_SUB
            self.level_buttons[lv] = b
        self.local_desc = label(root, "", x, TOP + 320, scale=0.75, col=theme.TEXT_SUB)
        self.local_example = label(root, "", x, TOP + 370, scale=0.75, col=theme.CANON)
        self._pick_local(self.local_choice, sound=False)
        make_button(root, "대전 시작", x + 160, TOP + 470, 320, 84, on_click=self._start_local, text_scale=1.3)

    def _pick_local(self, level: int, sound: bool = True) -> None:
        self.local_choice = level
        for lv, b in self.level_buttons.items():
            if b.disabled:
                continue
            b.color = theme.ACCENT if lv == level else theme.BUTTON_SOFT
            b.text_color = theme.TEXT_ON_ACCENT if lv == level else theme.ACCENT_DARK
        entry = mm.ENCYCLOPEDIA[level - 1]
        spec = get_level(level)
        self.local_desc.text = mm.wrap(f"{entry.desc}  (비용 한도 {spec.cost_cap})", 90)
        self.local_example.text = "예시  " + mm.example_line(entry)
        if sound:
            self.shell.audio.play("click")

    def _start_local(self) -> None:
        self.cfg.local_level = self.local_choice
        self.cfg.save()
        self.shell.start_local(self.local_choice)

    # 프로필 ---------------------------------------------------------------------
    def _page_profile(self, root) -> None:
        """왼쪽: 닉네임, 레벨, 경험치. 가운데: 전적 숫자 6칸. 오른쪽: 자주 쓴 함수, 레벨 해금."""
        W = screen_w_px()
        cfg = self.cfg
        h = self.shell.history
        x = 48 + 40
        bar = progression.xp_bar(cfg.xp)
        self._status_line(root)

        # 왼쪽: 나
        box(root, x, TOP + 90, 440, 330, col=theme.PANEL_SOFT)
        label(root, cfg.nickname or "닉네임 없음", x + 24, TOP + 130, scale=1.3,
              col=theme.TEXT if cfg.nickname else theme.PINK)
        label(root, mm.level_title(bar.level), x + 24, TOP + 182, scale=1.5, col=theme.ACCENT_DARK)
        label(root, mm.xp_text(cfg.xp), x + 416, TOP + 186, scale=0.7, col=theme.ACCENT_DARK, origin=(0.5, 0))
        XpBarView(root, x + 24, TOP + 222, 392).set_ratio(bar.ratio)
        label(root, mm.next_unlock_text(cfg.xp), x + 24, TOP + 256, scale=0.6, col=theme.TEXT_SUB)
        since = mm.local_time(h.created_at) if h is not None and h.found and h.created_at else "-"
        label(root, f"처음 접속  {since}", x + 24, TOP + 292, scale=0.62, col=theme.TEXT_SUB)
        label(root, f"호스트  {cfg.host}:{cfg.port}", x + 24, TOP + 322, scale=0.62, col=theme.TEXT_SUB)
        make_button(root, "프로필 편집", x + 24 + 95, TOP + 380, 190, 50, on_click=lambda: self.open("edit"),
                    primary=False, text_scale=0.8)
        make_button(root, "대전 기록", x + 24 + 300, TOP + 380, 190, 50, on_click=lambda: self.open("history"),
                    primary=False, text_scale=0.8)

        # 가운데: 숫자 칸
        sx = x + 470
        stats = mm.profile_stats(h) if h is not None and h.found else [
            (n, "-") for n in ("전적", "승률", "명중률", "발사", "판 수", "누적 경험치")]
        tints = (theme.SKY_SOFT, theme.MINT_SOFT, theme.CREAM_SOFT, theme.LAVENDER_SOFT, theme.PINK_SOFT,
                 theme.SKY_SOFT)   # 홈 화면 칸과 같은 파스텔
        for i, (name, value) in enumerate(stats):
            r, c = divmod(i, 2)
            bx, by = sx + c * 250, TOP + 90 + r * 112
            box(root, bx, by, 236, 100, col=tints[i % len(tints)])
            label(root, name, bx + 18, by + 30, scale=0.66, col=theme.TEXT_SUB)
            label(root, value, bx + 18, by + 68, scale=1.05)

        # 오른쪽: 자주 쓴 함수와 레벨 해금
        fx = sx + 520
        fw = W - 48 - 40 - fx
        box(root, fx, TOP + 90, fw, 330, col=theme.PANEL_SOFT)
        label(root, "자주 쓴 함수", fx + 20, TOP + 120, scale=0.8)
        funcs = list(h.top_funcs) if h is not None and h.found else []
        if not funcs:
            label(root, "아직 없음 (sin, cos는 레벨 3부터)", fx + 20, TOP + 162, scale=0.62, col=theme.TEXT_SUB)
        top = max((f.count for f in funcs), default=1)
        for i, f in enumerate(funcs[:5]):
            y = TOP + 162 + i * 40
            label(root, f.name, fx + 20, y, scale=0.7, col=theme.CANON)
            XpBarView(root, fx + 90, y, fw - 170, 12).set_ratio(f.count / top, col=theme.CANON)
            label(root, f"{f.count}발", fx + fw - 20, y, scale=0.62, col=theme.TEXT_SUB, origin=(0.5, 0))

        # 아래: 레벨 해금 줄
        uy0 = TOP + 450
        label(root, "레벨 해금", x, uy0, scale=0.8)
        n = len(mm.ENCYCLOPEDIA)
        cw = (W - 96 - 80 - (n - 1) * 14) / n
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            bx = x + i * (cw + 14)
            got = entry.level <= bar.level
            box(root, bx, uy0 + 26, cw, 150, col=theme.PANEL_SOFT if got else theme.FIELD_LOCKED)
            label(root, f"Lv{entry.level} {entry.name}", bx + 16, uy0 + 58, scale=0.85,
                  col=theme.ACCENT_DARK if got else theme.TEXT_SUB)
            label(root, entry.short, bx + 16, uy0 + 96, scale=0.58, col=theme.TEXT if got else theme.TEXT_SUB,
                  wordwrap=24)
            state = "열림" if got else f"{progression.min_xp_for_level(entry.level)} XP에 열림"
            label(root, state, bx + 16, uy0 + 148, scale=0.6, col=theme.OK if got else theme.TEXT_SUB)

    def _status_line(self, root) -> None:
        """오른쪽 위: 기록을 받은 상태와 새로고침 버튼."""
        W = screen_w_px()
        label(root, self.shell.history_status, W - 48 - 40 - 190, TOP + 44, scale=0.62, col=theme.TEXT_SUB,
              origin=(0.5, 0))
        make_button(root, "새로고침", W - 48 - 40 - 80, TOP + 44, 150, 46, on_click=self.shell.refresh_history,
                    primary=False, text_scale=0.8)

    # 대전 기록 -------------------------------------------------------------------
    def _page_history(self, root) -> None:
        W = screen_w_px()
        x = 48 + 40
        w = W - 96 - 80
        h = self.shell.history
        self._status_line(root)
        if h is not None and h.found:
            total = h.wins + h.losses + h.draws
            label(root, f"{mm.record_text(h.wins, h.losses, h.draws)} · 승률 {mm.win_rate(h.wins, h.losses, h.draws)}"
                        f" · 명중률 {mm.percent(h.hits, h.shots)} · 최근 {min(total, HISTORY_ROWS)}판",
                  x, TOP + 100, scale=0.8, col=theme.ACCENT_DARK)
        rows = list(h.matches[:HISTORY_ROWS]) if h is not None else []
        if not rows:
            msg = "아직 대전 기록이 없습니다." if self.cfg.nickname else "프로필 편집에서 닉네임을 정해 주세요."
            label(root, msg, x, TOP + 160, scale=0.8, col=theme.TEXT_SUB)
        for i, m in enumerate(rows):
            self._history_row(root, x, TOP + 130 + i * 58, w, mm.match_row(m))

    # 함수 도감 · 연습 ----------------------------------------------------------------
    def _page_dex(self, root) -> None:
        W = screen_w_px()
        x = 48 + 40
        level = self.cfg.level
        dev = self.shell.dev
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            y = TOP + 100 + i * 120
            open_ = entry.level <= level or dev
            box(root, x, y, W - 96 - 80, 108, col=theme.PANEL_SOFT if open_ else theme.FIELD_LOCKED)
            head = theme.ACCENT_DARK if open_ else theme.TEXT_SUB
            label(root, f"Lv{entry.level} {entry.name}", x + 20, y + 30, scale=0.95, col=head)
            label(root, entry.short, x + 220, y + 30, scale=0.72, col=theme.TEXT if open_ else theme.TEXT_SUB)
            label(root, entry.desc, x + 20, y + 62, scale=0.64, col=theme.TEXT_SUB)
            label(root, mm.example_line(entry), x + 20, y + 90, scale=0.64, col=theme.CANON if open_ else theme.TEXT_SUB)
            bx = W - 48 - 40 - 100
            if open_:
                make_button(root, "연습", bx, y + 54, 150, 54, on_click=(lambda v=entry.level: self._practice(v)),
                            primary=False, text_scale=0.85)
            else:
                need = progression.min_xp_for_level(entry.level) - self.cfg.xp
                label(root, f"잠김 · {need} XP 더", bx, y + 54, scale=0.66, col=theme.TEXT_SUB, origin=(0, 0))

    def _practice(self, level: int) -> None:
        self.cfg.local_level = level
        self.cfg.save()
        self.shell.start_local(level)

    # 프로필 편집 -------------------------------------------------------------------
    def _page_edit(self, root) -> None:
        x = 48 + 40
        cfg = self.cfg
        label(root, "닉네임 (영문, 숫자, _, - 2~16자)", x, TOP + 120, scale=0.78)
        self.nick_field = self._field(root, x, TOP + 166, mm.NICK_CHARS, cfg.nickname)
        label(root, "경험치와 기록은 닉네임별로 호스트에 저장됩니다. 닉네임을 바꾸면 다른 플레이어로 기록됩니다.",
              x + 560, TOP + 166, scale=0.62, col=theme.TEXT_SUB, wordwrap=46)
        label(root, "호스트 주소 (예: 3.35.10.20 또는 3.35.10.20:7777)", x, TOP + 240, scale=0.78)
        addr = cfg.host if cfg.port == 7777 else f"{cfg.host}:{cfg.port}"
        self.host_field = self._field(root, x, TOP + 286, mm.HOST_CHARS + "ABCDEFGHIJKLMNOPQRSTUVWXYZ", addr)
        self.nick_field.next_field = self.host_field
        self.host_field.next_field = self.nick_field
        self.edit_status = label(root, "", x, TOP + 350, scale=0.75, col=theme.TEXT_SUB)
        make_button(root, "저장", x + 110, TOP + 430, 220, 64, on_click=self.save_profile, text_scale=1.1)
        make_button(root, "취소", x + 350, TOP + 430, 180, 64, on_click=self.back, primary=False)

    def _field(self, root, x_px: float, y_px: float, chars: str, value: str) -> InputField:
        """입력칸 하나 (수식 입력칸과 같은 모양)."""
        w = 500
        Entity(parent=root, model=Quad(radius=0.25, aspect=(w + 4) / 48), position=(ux(x_px + w / 2), uy(y_px), -0.015),
               scale=((w + 4) * PX, 48 * PX), color=theme.LAVENDER)
        f = InputField(parent=root, default_value=value, character_limit=32, max_lines=1,
                       position=(ux(x_px + w / 2), uy(y_px)), scale=(w * PX, 44 * PX), color=theme.FIELD, z=-0.02)
        f.text_field.text_entity.color = theme.TEXT
        f.text_field.cursor.color = theme.ACCENT
        f.limit_content_to = chars
        f.submit_on = ["enter"]
        f.on_submit = self.save_profile
        f.highlight_color = theme.FIELD_ACTIVE
        return f

    def save_profile(self) -> None:
        """입력을 검사하고 저장한다. 닉네임이 바뀌면 경험치 사본을 비우고 호스트에서 다시 받는다."""
        nick = self.nick_field.text.strip()
        err = mm.nickname_error(nick)
        addr = mm.parse_address(self.host_field.text)
        if err or addr is None:
            self.edit_status.text = err or "호스트 주소를 확인해 주세요"
            self.edit_status.color = theme.DANGER
            self.shell.audio.play("error")
            return
        cfg = self.cfg
        changed = nick != cfg.nickname or addr != (cfg.host, cfg.port)
        if nick != cfg.nickname:
            cfg.xp = 0
            self.shell.history = None
        cfg.nickname = nick
        cfg.host, cfg.port = addr
        cfg.save()
        self._refresh_header()
        if changed:
            self.shell.refresh_history()
        self.open("profile")

    # 설정 -------------------------------------------------------------------------
    def _page_settings(self, root) -> None:
        x = 48 + 40
        label(root, "이 PC에만 저장됩니다 (data/client.json).", x, TOP + 110, scale=0.72, col=theme.TEXT_SUB)
        self.settings_values = {}
        rows = [("sound", "소리"), ("bgm", "배경 음악 음량"), ("sfx", "효과음 음량"), ("fps", "FPS 표시")]
        for i, (key, title) in enumerate(rows):
            y = TOP + 190 + i * 90
            box(root, x, y - 38, 760, 76, col=theme.PANEL_SOFT)
            label(root, title, x + 24, y, scale=0.9)
            if key in ("sound", "fps"):
                make_button(root, "바꾸기", x + 650, y, 150, 50, on_click=(lambda k=key: self._toggle(k)),
                            primary=False, text_scale=0.85)
            else:
                make_button(root, "-", x + 560, y, 60, 50, on_click=(lambda k=key: self._step(k, -1)), primary=False)
                make_button(root, "+", x + 690, y, 60, 50, on_click=(lambda k=key: self._step(k, 1)), primary=False)
            self.settings_values[key] = label(root, "", x + 400, y, scale=0.9, col=theme.ACCENT_DARK, origin=(0.5, 0))
        self._refresh_settings()

    def _refresh_settings(self) -> None:
        cfg = self.cfg
        v = self.settings_values
        v["sound"].text = "꺼짐" if cfg.muted else "켜짐"
        v["bgm"].text = f"{round(cfg.bgm_volume * 100)}%"
        v["sfx"].text = f"{round(cfg.sfx_volume * 100)}%"
        v["fps"].text = "켜짐" if cfg.show_fps else "꺼짐"

    def _toggle(self, key: str) -> None:
        if key == "sound":
            self.cfg.muted = self.shell.audio.toggle_mute()
        else:
            self.cfg.show_fps = not self.cfg.show_fps
        self.cfg.save()
        self._refresh_settings()
        self.shell.audio.play("click")

    def _step(self, key: str, d: int) -> None:
        if key == "bgm":
            self.cfg.bgm_volume += d * mm.VOLUME_STEP
        else:
            self.cfg.sfx_volume += d * mm.VOLUME_STEP
        self.cfg.clamp()
        self.cfg.save()
        self.shell.audio.set_volumes(self.cfg.bgm_volume, self.cfg.sfx_volume)
        self._refresh_settings()
        self.shell.audio.play("click")


def scene_point(p):
    """튜플을 Ursina Vec3로."""
    from ursina import Vec3
    return Vec3(*p)


# ---------------------------------------------------------------------------
# 화면 전환
# ---------------------------------------------------------------------------


class Shell(Entity):
    """메인 화면과 게임 화면을 오가는 관리자. eternal이라 scene.clear()에도 남는다.

    화면 전환은 버튼 콜백 안에서 바로 하지 않고 다음 프레임의 update에서 한다
    (콜백을 부른 Entity를 그 자리에서 지우지 않기 위함).
    프로필과 대전 기록(history)도 여기서 받아 두고, 메인 화면이 다시 만들어져도 유지한다.
    """

    def __init__(self, cfg: mm.ClientConfig | None = None):
        super().__init__(eternal=True)
        from client import dev_update
        self.cfg = cfg if cfg is not None else mm.ClientConfig.load()
        self.dev = dev_update.is_dev_mode()
        self.audio = audio.AudioPlayer()
        if self.cfg.muted and not self.audio.muted:
            self.audio.toggle_mute()
        self.audio.set_volumes(self.cfg.bgm_volume, self.cfg.sfx_volume)
        self.audio.start_bgm()
        self.session = None
        self.local_seed: int | None = None    # 로컬 대전 지형 시드 고정 (테스트용, None이면 무작위)
        self.view: Entity | None = None
        self.history = None                   # 마지막으로 받은 protocol.History
        self.history_status = ""              # "불러오는 중…", "11/30 18:05에 받음", 실패 이유
        self.history_version = 0              # 새 결과가 올 때마다 1씩 (화면이 다시 그릴 때를 안다)
        self._fetching = False
        self._fetch_result = None             # 스레드가 넣는 ("ok", History) 또는 ("err", 이유)
        self._pending: Callable[[], None] | None = None
        self.show_menu()

    def update(self) -> None:
        if self._fetch_result is not None:
            self._apply_fetch(*self._fetch_result)
            self._fetch_result = None
        if self._pending is not None:
            job, self._pending = self._pending, None
            job()

    def _later(self, job: Callable[[], None]) -> None:
        self._pending = job

    def _clear(self) -> None:
        """지난 화면을 모두 지운다. 세션을 닫고 반복 소리를 끈다."""
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
            self.session = None
        self.audio.stop_loops()
        u_scene.clear()
        camera.position = (0, 0, 0)
        camera.rotation = (0, 0, 0)
        self.view = None

    # 프로필과 대전 기록 받기 ------------------------------------------------------------
    def refresh_history(self) -> None:
        """호스트에 history_request를 보낸다 (별도 스레드, 화면은 멈추지 않음). 이미 받는 중이면 무시."""
        cfg = self.cfg
        if self._fetching or not cfg.nickname:
            return
        from net.client import fetch_history
        self._fetching = True
        self.history_status = "불러오는 중…"
        self.history_version += 1
        nick, host, port = cfg.nickname, cfg.host, cfg.port

        def work():
            try:
                res = asyncio.run(fetch_history(host, port, nick, limit=20, timeout=5.0))
                self._fetch_result = ("ok", res)
            except Exception as exc:    # 접속 실패, 시간 초과 등: 화면에 이유만 보여 준다
                self._fetch_result = ("err", str(exc) or type(exc).__name__)

        threading.Thread(target=work, daemon=True).start()

    def _apply_fetch(self, kind: str, value) -> None:
        self._fetching = False
        if kind == "ok" and value.nickname == self.cfg.nickname:
            self.history = value
            if value.found and value.xp != self.cfg.xp:
                self.cfg.xp = value.xp   # 호스트 DB가 원본
                self.cfg.save()
            from datetime import datetime
            self.history_status = datetime.now().strftime("%H:%M에 받음") if value.found else "호스트에 아직 기록 없음"
        elif kind == "err":
            self.history_status = "호스트에 연결하지 못했습니다"
        self.history_version += 1

    # 메인 화면 -------------------------------------------------------------------
    def show_menu(self, page: str = "home", notice: str | None = None) -> None:
        self._clear()
        self.view = MainMenu(self, start_page=page, notice=notice)

    def back_to_menu(self, page: str = "home", notice: str | None = None) -> None:
        """게임 화면에서 메인 화면으로 (다음 프레임에)."""
        self._later(lambda: self.show_menu(page, notice))

    # 게임 화면 -------------------------------------------------------------------
    def start_local(self, level: int) -> None:
        self._later(lambda: self._run_local(level))

    def _run_local(self, level: int) -> None:
        from session import LocalSession
        from client.app import GameClient
        self._clear()
        seed = self.local_seed if self.local_seed is not None else random.randrange(1_000_000)
        session = LocalSession(seed=seed, level_id=level, names=["1P", "2P"])
        self.session = session
        self.view = GameClient(session, None, show_fps=self.cfg.show_fps, audio_player=self.audio,
                               on_exit=self._game_exit, on_again=lambda: self.start_local(level))

    def start_online(self, session, events: list) -> None:
        self._later(lambda: self._run_online(session, events))

    def _run_online(self, session, events: list) -> None:
        from client.app import GameClient
        self._clear()
        self.session = session
        self.view = GameClient(session, session.my_id, show_fps=self.cfg.show_fps, audio_player=self.audio,
                               on_exit=self._game_exit, replay=events, on_reward=self._reward)

    def _game_exit(self) -> None:
        """게임 화면에서 나가면 홈으로. 온라인 판이었으면 기록을 새로 받는다."""
        online = self.session is not None and getattr(self.session, "my_id", None) is not None
        self.back_to_menu("home")
        if online:
            self.refresh_history()

    def _reward(self, reward) -> None:
        """온라인 판의 경험치를 설정 사본에 반영한다 (메인 화면 카드용)."""
        self.cfg.xp = reward.xp
        self.cfg.save()

    def quit(self) -> None:
        self._clear()
        application.quit()


def run_menu(size: tuple[int, int] = (1600, 900)) -> None:
    """창을 열고 메인 화면부터 시작한다. 창을 닫으면 돌아온다."""
    app = Ursina(title="수식 탱크 대전", size=size, borderless=False, development_mode=False)
    setup_korean_font()
    winime.disable_ime(winime.game_window_handle())   # B-008
    window.color = color.rgb32(*theme.SKY_HORIZON)
    Shell()
    app.run()
