"""메인 화면과 화면 전환 (06 렌더링과 UI · 메인 화면, S-028, S-029, S-030). 담당: 클라이언트.

창 하나 안에서 메인 화면 ↔ 게임 화면을 오간다. Ursina 창은 한 프로세스에 하나만 만들 수 있으므로
게임 화면으로 갈 때는 scene.clear()로 지난 화면의 Entity를 모두 지우고 새로 만든다.
화면 전환을 맡는 Shell은 eternal Entity라서 지워지지 않는다.

메인 화면은 여러 화면(page)을 오가는 구조다. 홈에서 버튼을 누르면 그 화면으로 들어가고,
화면 왼쪽 위 "뒤로"나 Esc로 홈에 돌아온다.

    홈 ─┬─ 매칭 시작 (온라인)        ─ 대기 → 게임 화면
        ├─ 오프라인 대전              ─ 레벨 고르기 → 게임 화면 (한 PC 둘이 번갈아, 서버 없이)
        ├─ AI 대전                    ─ 레벨 × 난이도(쉬움, 보통, 어려움) 고르기 → 게임 화면 (18 AI 대전)
        ├─ 프로필                     ─ 전적, 승률, 명중률, 자주 쓴 함수, 해금 → 프로필 편집 / 대전 기록
        ├─ 대전 기록                  ─ 최근 판 (상대, 결과, 경험치, 명중)
        ├─ 함수 도감 · 연습           ─ 슬라이더 연습장 (계수를 끌어 궤적 보기, S-047)
        ├─ 프로필 편집                ─ 닉네임, 한 줄 소개, 프로필 색, 비밀번호 (호스트 DB에 저장)
        ├─ 설정                       ─ 소리, 배경 음악 고르기, 음량, FPS
        ├─ 계정                       ─ 로그인 / 회원가입 (호스트 주소 포함), 로그아웃 (S-030)
        └─ 개발자 모드 (개발자 계정)  ─ 내 레벨을 1~5로 정하기 (DB에 개발자 표시가 켜진 계정만, S-061)

프로필과 대전 기록은 호스트 DB에서 온다. 매칭 대기열에 들어가지 않는 조회 전용 연결
(history_request)을 별도 스레드에서 보내고, 받은 값은 Shell.history에 둔다.
색은 모두 client/theme.py의 이름으로만 쓴다 (그래픽 작업이 색을 바꾸면 그대로 따라간다).
"""

from __future__ import annotations

import asyncio
import math
import os
import random
import threading
import time as _time
from typing import Callable

from ursina import (Button, Entity, InputField, Mesh, Text, Ursina, application, camera, color, destroy,
                    scene as u_scene, time, window)
from ursina.models.procedural.quad import Quad

from core import progression, rules
from core.levels import get_level
from core.terrain import Terrain
from client import audio, menu_model as mm, scene, textfit, theme, winime
from client.hangul_field import HangulField
from client.camera import look_rotation
from client.fonts import setup_korean_font

PX = theme.PX
MENU_SEED = 20261130      # 메인 화면 배경 지형 시드 (늘 같은 풍경)
CONNECT_TIMEOUT = 10.0    # 온라인 접속을 기다리는 최대 시간 (초)
TOP = 130                 # 제목 줄 아래, 화면 본문이 시작하는 높이 (px)
ROOM_ROW = 52             # 커스텀 방 대기실 판의 줄 간격 (px, S-068). 대전 모드 줄이 늘어 58 → 52 (S-076)
HISTORY_ROWS = 10         # 대전 기록 화면에 보이는 줄 수
HOME_ROWS = 5             # 홈 화면 '최근 대전'에 보이는 줄 수
TILE_STEP = 92            # 홈 화면 메뉴 칸 한 줄 높이 (칸 80 + 틈 12, px)
TONE = {"win": "OK", "loss": "PINK", "draw": "WARN"}   # 결과별 theme 색 이름


def ux(px: float) -> float:
    """1600 × 900 기준 왼쪽에서 px 떨어진 UI x 좌표."""
    return -window.aspect_ratio / 2 + px * PX


def uy(px: float) -> float:
    """위에서 px 떨어진 UI y 좌표."""
    return 0.5 - px * PX


INTRO_FIELD_W = 940     # 프로필 편집의 한 줄 소개 칸 폭 (px, 한글 40자가 들어가는 폭, S-064)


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


def style_toggle(b: Button, on: bool, enabled: bool = True) -> None:
    """켬/끔 버튼 색 (S-059, QA): 켜면 진한 민트 바탕, 끄면 진한 회색 바탕, 둘 다 흰 글자.

    옅은 보조 버튼 색으로는 켬과 끔이 구분되지 않는다는 의견에 따라 두 상태 모두 진한 색으로 칠한다.
    쓸 수 없을 때(예: 2대2가 아닐 때 아군 피해)만 옅은 색.
    """
    if not enabled:
        b.color = theme.BUTTON_SOFT
        if b.text_entity is not None:
            b.text_color = theme.TEXT_SUB
        return
    b.color = theme.TOGGLE_ON if on else theme.TOGGLE_OFF
    if b.text_entity is not None:
        b.text_color = theme.TEXT_ON_ACCENT


def label(parent, text: str, x_px: float, y_px: float, scale: float = 0.8, col=None, origin=(-0.5, 0),
          wordwrap: int = 0, fit: float = 0) -> Text:
    """글 한 줄 (기본 왼쪽 기준). wordwrap은 줄바꿈 글자 수 (0이면 안 함).

    fit은 글이 차지해도 되는 최대 너비 (px, 0이면 검사 안 함). 닉네임처럼 길이가 정해지지 않은 글에 준다.
    넘치면 글자를 조금 줄이고, 그래도 길면 뒤를 "…"로 자른다 (B-021, client/textfit.py).
    """
    if wordwrap:
        text = mm.wrap(text, wordwrap)
    t = Text(text, parent=parent, position=(ux(x_px), uy(y_px), -0.02), origin=origin, scale=scale,
             color=col if col is not None else theme.TEXT, use_tags=False)
    if fit:
        textfit.fit_text(t, fit * PX)
    return t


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


def avatar(parent, x_px: float, y_px: float, size_px: float, nick: str, color_idx: int) -> Entity:
    """프로필 동그라미: 프로필 색 바탕에 닉네임 첫 글자. x_px, y_px는 가운데."""
    cols = theme.PROFILE_COLORS
    e = Entity(parent=parent, model=Quad(radius=0.5), position=(ux(x_px), uy(y_px), -0.02),
               scale=(size_px * PX, size_px * PX), color=cols[color_idx % len(cols)])
    t = label(parent, mm.initial(nick), x_px, y_px, scale=size_px / 40, col=theme.TEXT_ON_ACCENT, origin=(0, 0))
    t.z = -0.03
    return e


class Switch(Entity):
    """ON/OFF 스위치 (설정 화면). 켜지면 하늘색 바탕에 손잡이가 오른쪽, 꺼지면 회색 바탕에 왼쪽.

    x_px, y_px는 가운데. 누르면 on_click을 부르고, 실제 상태는 set()으로 바꾼다 (설정 값이 원본).
    """

    W, H = 112, 48

    def __init__(self, parent, x_px: float, y_px: float, on_click: Callable[[], None]):
        super().__init__(parent=parent)
        w, h = self.W, self.H
        self.cx, self.cy = x_px, y_px
        self.track = Button(parent=self, model=Quad(radius=0.5, aspect=w / h), position=(ux(x_px), uy(y_px), -0.02),
                            scale=(w * PX, h * PX), color=theme.BAR_BG)
        self.track.on_click = on_click
        self.knob = Entity(parent=self, model=Quad(radius=0.5), scale=((h - 10) * PX, (h - 10) * PX),
                           color=theme.TEXT_ON_ACCENT, position=(ux(x_px), uy(y_px), -0.03))
        self.word = label(self, "", x_px, y_px, scale=0.7, origin=(0, 0))
        self.word.z = -0.03
        self.on = None

    def set(self, on: bool) -> None:
        if on == self.on:
            return
        first = self.on is None
        self.on = on
        w, h = self.W, self.H
        off = (w - h) / 2                     # 가운데에서 손잡이까지
        knob_x = ux(self.cx + (off if on else -off))
        if first:
            self.knob.x = knob_x
        else:
            self.knob.animate_x(knob_x, duration=0.12)
        self.track.color = theme.ACCENT if on else theme.rgb(205, 200, 228)
        self.track.highlight_color = theme.ACCENT_DARK if on else theme.LAVENDER
        self.word.text = "ON" if on else "OFF"
        self.word.x = ux(self.cx + (-off / 1.6 if on else off / 1.6))
        self.word.color = theme.TEXT_ON_ACCENT if on else theme.PURPLE_TEXT


def arrow_button(parent, x_px: float, y_px: float, direction: int, on_click: Callable[[], None]) -> Button:
    """좌(-1)/우(+1) 화살표 버튼: 옅은 하늘색 동그라미 안에 남색 삼각형 (글꼴에 ◀▶가 없어도 보이게 직접 그린다)."""
    size = 52
    b = Button(parent=parent, model=Quad(radius=0.5), position=(ux(x_px), uy(y_px), -0.02),
               scale=(size * PX, size * PX), color=theme.BUTTON_SOFT, highlight_color=theme.LAVENDER_SOFT)
    b.on_click = on_click
    d = 1 if direction > 0 else -1
    tri = Mesh(vertices=[(d * 0.5, 0, 0), (-d * 0.35, 0.55, 0), (-d * 0.35, -0.55, 0)],
               triangles=[(0, 1, 2) if d < 0 else (0, 2, 1)])
    Entity(parent=parent, model=tri, double_sided=True, color=theme.ACCENT_DARK,
           position=(ux(x_px + d * 2), uy(y_px), -0.03), scale=(18 * PX, 18 * PX))
    return b


# ---------------------------------------------------------------------------
# 메인 화면
# ---------------------------------------------------------------------------


class MainMenu(Entity):
    """메인 화면. 화면(page) 하나를 그리고, 홈 ↔ 각 화면을 오간다. 버튼은 shell(Shell)의 메서드를 부른다."""

    CHIP_W = 380              # 오른쪽 위 내 정보 칩 너비 (px)
    SLOT_CHECK_W = 200        # 퀵슬롯 줄 오른쪽 비용·오류 글 칸 너비 (px)
    TITLES = {"home": "", "match": "매칭 시작", "local": "오프라인 대전", "ai": "AI 대전", "profile": "프로필", "history": "대전 기록",
              "dex": "함수 도감 · 연습", "lab": "슬라이더 연습장", "edit": "프로필 편집", "settings": "설정",
              "slots": "퀵슬롯 등록",
              "account": "계정", "dev": "개발자 모드", "dev_players": "플레이어 조회·조정"}

    def __init__(self, shell: "Shell", start_page: str = "home", notice: str | None = None):
        super().__init__()
        self.shell = shell
        self.cfg = shell.cfg
        self.page = ""
        self.page_root: Entity | None = None
        self.online_session = None          # 매칭 중인 RemoteSession
        self.online_events: list = []       # 판 시작 전에 받은 Event (게임 화면에 다시 넘긴다)
        self.online_started = 0.0
        self.online_room = ""               # 매칭 중인 커스텀 방 ("" 공개, "new" 새 방, 코드)
        self.local_choice = self.cfg.local_level
        self.ai_choice = self.cfg.ai_level              # AI 대전에서 고른 레벨
        self.ai_difficulty = self.cfg.ai_difficulty     # AI 대전에서 고른 난이도 ("easy" 등)
        self.local_preview = self.cfg.local_preview     # 오프라인 대전 궤적 미리보기 방식 (S-063)
        self.ai_preview = self.cfg.ai_preview           # AI 대전 궤적 미리보기 방식 (S-063)
        self.fields: list[InputField] = []  # 지금 화면의 입력칸 (Tab으로 돌아가며 옮긴다)
        self.account_mode = "login"         # 계정 화면: "login" 또는 "signup"
        self.busy = False                   # 호스트에 계정 요청을 보내고 답을 기다리는 중
        self._orbit = 0.0
        self._seen_version = shell.history_version
        self.notice_text = notice
        self.lab_level = 1                  # 슬라이더 연습장에서 보는 레벨
        self.lab = None                     # 지금 열린 슬라이더 연습장 (client.lab_view.LabPage)
        self.hangul = None                  # 한 줄 소개 칸의 한글 조합기 (client.hangul_field.HangulField)
        self.friends_win = None             # 친구 창 (client.friends_view.FriendsWindow, S-071). 닫혀 있으면 None
        self.pending_room_invites: list[str] = []   # 커스텀 방이 만들어지면 친선전 초대를 보낼 친구 닉네임
        self.hangul_on = True               # 소개 칸은 한글 모드로 시작한다 (S-064: 한글로 쓰고 싶다는 요청)
        self._hangul_toggled_at = 0.0
        self._hangul_key_was_down = False
        # 플레이어 조회·조정 화면 (S-067): 찾는 글, 쪽 시작 위치, 받은 줄, 전체 수, 고른 닉네임
        self.dp_query = ""
        self.dp_offset = 0
        self.dp_rows: tuple = ()
        self.dp_total = 0
        self.dp_selected = ""
        self.dp_loaded = False

        self._build_world()
        self.ui = Entity(parent=camera.ui)
        self._build_header()
        from client.friends_view import InviteBanner
        self.invite_banner = InviteBanner(self)   # 받은 초대 알림 (S-071), 어느 화면에서든 위쪽 가운데
        self.open(start_page, sound=False)
        if self.cfg.nickname:
            shell.refresh_history()

    @property
    def logged_in(self) -> bool:
        return bool(self.cfg.nickname and self.cfg.session)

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
        self._poll_social()
        if self.lab is not None and self.page == "lab":
            self.lab.tick(time.dt)
        # 입력칸: 글을 쓰는 중인 칸은 옅은 하늘색 (Ursina 기본은 검게 바뀐다)
        for f in self._fields():
            f.color = theme.FIELD_ACTIVE if f.active else theme.FIELD
            f.text_field.text_entity.color = theme.TEXT
            textfit.follow_cursor(f)          # 칸보다 긴 글은 커서가 보이게 가로로 민다 (B-021)
        self._poll_hangul_key()
        if self.page == "edit" and self.logged_in and self.fields and \
                getattr(self, "_preview_key", None) != (self.nick_field.text, self.intro_field.text, self.edit_color):
            self._refresh_preview()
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
        cw = self.CHIP_W
        chip = Button(parent=ui, position=(ux(W - 48 - cw / 2), uy(70), -0.01), scale=(cw * PX, 76 * PX),
                      color=theme.PANEL, highlight_color=theme.PANEL_SOFT, model=Quad(radius=0.3, aspect=cw / 76))
        chip.on_click = lambda: self.open("profile" if self.logged_in else "account")
        self.chip_root = Entity(parent=ui)
        # 칩 안 배치 (B-021): 윗줄 = 닉네임(왼쪽) + 레벨 이름(오른쪽), 아랫줄 = 경험치 막대 + 경험치 글(오른쪽).
        # 예전에는 '닉네임 · 레벨' 한 줄과 경험치 글이 같은 줄이라 긴 닉네임이 경험치 글과 칩 밖으로 넘쳤다
        self.chip_name = label(ui, "", W - 48 - cw + 70, 50, scale=0.8)
        self.chip_level = label(ui, "", W - 68, 50, scale=0.62, col=theme.ACCENT_DARK, origin=(0.5, 0))
        self.chip_xp = label(ui, "", W - 68, 84, scale=0.56, col=theme.TEXT_SUB, origin=(0.5, 0))
        # 친구 창 버튼 (S-071): 칩 왼쪽. 받은 친구 요청과 초대 수를 괄호에 보여 준다
        self.friends_btn = make_button(ui, "친구", W - 48 - cw - 20 - 75, 70, 150, 56, on_click=self.toggle_friends,
                                       primary=False, text_scale=0.85)
        self._friends_seen = -1
        # 파티 표시 (S-075): 파티원 동그라미와 왕관, 우클릭 메뉴. 파티가 생기면 '친구' 버튼을 왼쪽으로 민다
        from client.party_view import PartyHeader
        self.party_header = PartyHeader(self)
        # 접속 대상 한 줄 (S-051): EC2에 붙었는지, EC2가 응답하지 않아 로컬 서버로 왔는지
        self.conn_label = label(ui, "", W - 48, 124, scale=0.6, col=theme.TEXT_SUB, origin=(0.5, 0))
        self._refresh_header()

    def _refresh_header(self) -> None:
        cfg = self.cfg
        bar = progression.xp_bar(cfg.xp)
        W, cw = screen_w_px(), self.CHIP_W
        left, right = W - 48 - cw + 70, W - 68          # 칩 안 글자 영역 (px)
        destroy(self.chip_root)
        self.chip_root = Entity(parent=self.ui)
        avatar(self.chip_root, W - 48 - cw + 38, 70, 46, cfg.nickname if self.logged_in else "", cfg.color)
        # 레벨 이름과 경험치 글을 먼저 놓고, 닉네임과 막대는 남은 너비에 맞춘다
        textfit.fit_text(self.chip_level, (right - left) * 0.55 * PX, text=mm.level_title(bar.level))
        level_w = textfit.ui_width(self.chip_level) / PX
        name = cfg.nickname if self.logged_in else "로그인 안 함"
        textfit.fit_text(self.chip_name, (right - left - level_w - 12) * PX, text=name)
        self.chip_xp.text = mm.xp_text(cfg.xp)
        xp_w = textfit.ui_width(self.chip_xp) / PX
        XpBarView(self.chip_root, left, 84, max(40.0, right - left - xp_w - 12), 10).set_ratio(bar.ratio)
        self.conn_label.text = self.shell.connection_text()
        self.conn_label.color = theme.ACCENT_DARK if cfg.target == "ec2" else theme.TEXT_SUB

    # 화면 전환 ------------------------------------------------------------------
    def open(self, key: str, sound: bool = True) -> None:
        """화면 하나를 연다. 지난 화면의 요소는 지운다. 종료는 바로 끝낸다."""
        if key == "quit":
            self.shell.quit()
            return
        if self.online_session is not None and key != "match":
            self.cancel_online()
        if self.friends_win is not None:
            self.close_friends()
        if sound:
            self.shell.audio.play("click")
        if self.page_root is not None:
            destroy(self.page_root)
        self.fields = []
        self.hangul = None          # 한 줄 소개 칸의 한글 조합기 (프로필 편집 화면에서만)
        self.lab = None
        if key in ("dev", "dev_players") and not self.shell.dev:
            key = "home"
        self.page = key if key in self.TITLES else "home"
        root = Entity(parent=self.ui)
        self.page_root = root
        builder = getattr(self, f"_page_{self.page}")
        if self.page != "home":
            self._frame(root, self.TITLES[self.page])
        builder(root)

    def back(self) -> None:
        """한 단계 위로: 프로필 편집 → 프로필, 슬라이더 연습장 → 도감, 플레이어 조회·조정 → 개발자 모드, 나머지 → 홈."""
        if self.page == "lab":
            self.open("dex")
            return
        if self.page == "dev_players":
            self.open("dev")
            return
        self.open("profile" if self.page == "edit" and self.logged_in else "home")

    def input(self, key: str) -> None:
        if key == "right alt" and self.hangul is not None and self.hangul.field.active:
            self.toggle_hangul()     # 오른쪽 Alt를 한/영 키로 쓰는 자판
        if self.friends_win is not None:
            return   # 친구 창이 열려 있으면 키는 친구 창이 받는다 (Esc는 창 닫기)
        typing = any(f.active for f in self._fields())
        if key == "f" and not typing and self.logged_in:
            self.toggle_friends()   # F키로 친구 창 (S-071)
            return
        if key == "escape" and not typing and self.page != "home":
            self.back()

    def _fields(self) -> list:
        return [f for f in self.fields if f is not None]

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
        card.on_click = lambda: self.open("profile" if self.logged_in else "account")
        if self.logged_in:
            avatar(root, cx + cw - 50, cy + 40, 52, cfg.nickname, cfg.color)
        label(root, cfg.nickname if self.logged_in else "로그인 / 회원가입을 해 주세요", cx + 26, cy + 36, scale=0.95,
              col=theme.TEXT if self.logged_in else theme.PINK, fit=cw - 26 - 90)   # 오른쪽 동그라미 앞까지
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
        label(root, "눌러서 프로필 보기" if self.logged_in else "눌러서 로그인", cx + cw - 26, cy + 224, scale=0.58,
              col=theme.TEXT_SUB, origin=(0.5, 0))

        # 큰 매칭 시작 버튼
        my = cy + ch + 30
        big = make_button(root, "", cx + cw / 2, my + 60, cw, 120, on_click=lambda: self.open("match"))
        label(root, "매칭 시작", cx + cw / 2, my + 46, scale=1.9, col=theme.TEXT_ON_ACCENT, origin=(0, 0)).z = -0.05
        label(root, "레벨이 비슷한 상대와 온라인 대전", cx + cw / 2, my + 92, scale=0.7,
              col=theme.TEXT_ON_ACCENT, origin=(0, 0)).z = -0.05
        big.highlight_color = theme.ACCENT_DARK
        if self.shell.dev:
            # 개발자 계정이면 아래 줄에 버튼 4개: 종료, 로그아웃, 개발자 모드, 디버깅 보기 (S-061, S-062).
            # 카드 폭(cw = 520) 안에 들어가게 버튼 폭을 122로 줄인다
            bw, gap = 122, 10
            xs = [cx + bw / 2 + i * (bw + gap) for i in range(4)]
            make_button(root, "종료", xs[0], 900 - 60, bw, 46, on_click=self.shell.quit, primary=False,
                        text_scale=0.8)
            make_button(root, "로그아웃", xs[1], 900 - 60, bw, 46, on_click=self.logout, primary=False,
                        text_scale=0.8)
            # 개발자 모드와 디버깅 보기 입구는 호스트가 history에 dev=True를 줄 때만 보인다 (players.role).
            # 보이는 것은 화면 표시일 뿐이고, 실제 자료는 호스트가 요청마다 DB에서 개발자인지 다시 확인한다
            make_button(root, "개발자 모드", xs[2], 900 - 60, bw, 46, on_click=lambda: self.open("dev"),
                        col=theme.PURPLE_TEXT, text_scale=0.75)
            make_button(root, "디버깅 보기", xs[3], 900 - 60, bw, 46, on_click=self.open_debug,
                        col=theme.PURPLE_TEXT, text_scale=0.75)
            # 디버깅 보기 바로 위: 발표용 시연 게임 (S-078). 대본대로 도는 AI 대전, 레벨 1~5 식을 차례로 보여 준다
            make_button(root, "시연 게임", xs[3], 900 - 60 - 56, bw, 46, on_click=self.start_demo,
                        col=theme.PURPLE_TEXT, text_scale=0.75)
        else:
            make_button(root, "종료", cx + 70, 900 - 60, 140, 46, on_click=self.shell.quit, primary=False,
                        text_scale=0.8)
            make_button(root, "로그아웃" if self.logged_in else "로그인", cx + 230, 900 - 60, 160, 46,
                        on_click=self.logout if self.logged_in else (lambda: self.open("account")), primary=False,
                        text_scale=0.8)

        # 메뉴 칸 8개 (2열 × 4행). 퀵슬롯 등록이 들어오며 3행에서 4행으로 늘고 칸 높이를 104에서 80으로 줄였다 (S-049).
        # AI 대전은 오프라인 대전 오른쪽 (S-060)
        gx = 600
        gw = (W - gx - 48 - 20) / 2
        # 칸마다 탱크 색 계열의 파스텔 (띠 색, 바탕 색)
        items = [("local", "오프라인 대전", "한 PC에서 둘이 번갈아 쏘기", theme.MINT, theme.MINT_SOFT),
                 ("ai", "AI 대전", "레벨과 난이도를 골라 AI와 1대1", theme.LAVENDER, theme.LAVENDER_SOFT),
                 ("profile", "프로필", "레벨, 전적, 명중률, 자주 쓴 함수", theme.ACCENT, theme.SKY_SOFT),
                 ("history", "대전 기록", "최근 판과 얻은 경험치", theme.CREAM, theme.CREAM_SOFT),
                 ("dex", "함수 도감 · 연습", "레벨별 함수와 예시 식", theme.LAVENDER, theme.LAVENDER_SOFT),
                 ("edit", "프로필 편집", "닉네임, 소개, 프로필 색, 비밀번호", theme.PINK, theme.PINK_SOFT),
                 ("settings", "설정", "소리, 백그라운드 소리, 배경 음악, 음량, FPS 표시", theme.PURPLE_TEXT, theme.PANEL_SOFT),
                 ("slots", "퀵슬롯 등록", "판 전에 식 7개를 써 두고 Q로 불러오기", theme.MINT, theme.MINT_SOFT)]
        for i, (key, title, sub, col, tint) in enumerate(items):
            r, c = divmod(i, 2)
            tile(root, gx + c * (gw + 20), cy + r * TILE_STEP, gw, TILE_STEP - 12, title, sub,
                 on_click=(lambda k=key: self.open(k)), accent=col, tint=tint)

        # 최근 대전 (아래 판 높이에 맞춰 5판)
        rows_of_tiles = (len(items) + 1) // 2
        ry = cy + rows_of_tiles * TILE_STEP + 6
        box(root, gx, ry, W - gx - 48, 900 - 40 - ry)
        label(root, "최근 대전", gx + 24, ry + 30, scale=0.85)
        label(root, self.shell.history_status, W - 48 - 24, ry + 30, scale=0.6, col=theme.TEXT_SUB, origin=(0.5, 0))
        rows = list(h.matches[:HOME_ROWS]) if h is not None else []
        if not rows:
            msg = "아직 대전 기록이 없습니다. 매칭 시작으로 첫 판을 해 보세요." if self.logged_in else \
                "로그인하면 호스트에 저장된 기록을 불러옵니다."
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
        name_w = min(260, w * 0.28)          # 상대 이름 칸 너비 (4인전이면 이름이 여럿이라 길다)
        label(root, row.opponent, x + 124, y + h / 2, scale=0.75, fit=name_w - 14)
        # 내용은 경험치 글(가운데 x + w - 200, 폭 약 110 px) 앞까지
        label(root, row.detail, x + 124 + name_w, y + h / 2, scale=0.62, col=theme.TEXT_SUB,
              fit=(w - 270) - (124 + name_w))
        label(root, row.xp, x + w - 200, y + h / 2, scale=0.72, col=theme.ACCENT_DARK, origin=(0.5, 0))
        label(root, row.when, x + w - 16, y + h / 2, scale=0.58, col=theme.TEXT_SUB, origin=(0.5, 0))
        return badge

    # 매칭 시작 (온라인) -------------------------------------------------------------
    def _page_match(self, root) -> None:
        """매칭 화면 (S-034): 모드 고르기(1대1, 4인 개인전, 2대2 팀전), 공개 매칭, 커스텀 방 만들기와 코드로 들어가기."""
        cfg = self.cfg
        x = 48 + 40
        label(root, "MMR(실력 점수)과 레벨이 비슷한 사람끼리 묶습니다. 오래 기다릴수록 허용 폭이 넓어지고, "
                    "판 레벨은 참가자 중 낮은 쪽입니다. 친구와 하려면 오른쪽에서 커스텀 방을 만들어 코드를 알려 주세요.",
              x, TOP + 100, scale=0.68, col=theme.TEXT_SUB, wordwrap=100)
        # 모드 고르기
        label(root, "모드", x, TOP + 165, scale=0.75, col=theme.TEXT_SUB)
        self.mode_buttons = {}
        for i, (key, name) in enumerate(mm.MODE_NAMES.items()):
            self.mode_buttons[key] = make_button(root, name, x + 170 + i * 220, TOP + 165, 200, 52,
                                                 on_click=(lambda k=key: self._pick_mode(k)), text_scale=0.85)
        self._pick_mode(cfg.match_mode, sound=False)
        # 파티 안내 (S-071): 공개 매칭은 파티장이 시작하고, 파티원은 같은 팀으로 2대2에 함께 들어간다.
        # 글은 _show_party가 채운다 (매칭 화면을 연 뒤 초대를 수락해도 바로 바뀌게, S-073)
        self.party_hint = label(root, "", x + 740, TOP + 165, scale=0.62, col=theme.ACCENT_DARK)
        # 내 정보
        bar = progression.xp_bar(cfg.xp)
        label(root, "닉네임", x, TOP + 230, scale=0.7, col=theme.TEXT_SUB)
        label(root, cfg.nickname if self.logged_in else "(로그인 안 함)", x, TOP + 266, scale=1.1,
              col=theme.TEXT if self.logged_in else theme.PINK, fit=310)   # 오른쪽 '레벨' 칸 앞까지
        # 파티원 닉네임은 내 닉네임 바로 밑에 작게 (S-073). 파티가 없으면 빈 글
        self.party_label = label(root, "", x, TOP + 302, scale=0.72, col=theme.ACCENT_DARK)
        self._show_party()
        label(root, "레벨", x + 330, TOP + 230, scale=0.7, col=theme.TEXT_SUB)
        label(root, mm.level_title(bar.level), x + 330, TOP + 266, scale=1.1)
        label(root, "MMR", x + 630, TOP + 230, scale=0.7, col=theme.TEXT_SUB)
        self.mmr_label = label(root, str(cfg.mmr), x + 630, TOP + 266, scale=1.1)
        # 접속 서버는 보여 주기만 한다 (S-055). 주소는 게임이 정하고 플레이어가 바꾸지 않는다
        label(root, "서버", x + 830, TOP + 230, scale=0.7, col=theme.TEXT_SUB)
        label(root, mm.server_text(cfg, self.shell.dev), x + 830, TOP + 266, scale=1.1)
        # 아래쪽(접속 안내, 공개 매칭, 커스텀 방 만들기)은 한 묶음이다. 커스텀 방 대기실에 들어가면 이 묶음을
        # 숨기고 같은 자리에 대기실 판(준비 완료, 판 설정)을 그린다 (S-068)
        root_page = root
        root = self.match_lower = Entity(parent=root_page)
        self.room_root = None               # 커스텀 방 대기실 판 (방 안내를 받을 때마다 다시 그린다)
        self._room_drawn = None             # 마지막으로 그린 방 안내 (같으면 다시 그리지 않음)
        self._room_pending = None           # 방장이 마지막으로 보낸 설정과 보낸 시각 (답을 기다리는 중)
        self.match_page_root = root_page
        self.online_status = label(root, "", x, TOP + 335, scale=0.95, col=theme.ACCENT_DARK, wordwrap=80)
        self.online_queue = label(root, "", x, TOP + 380, scale=0.72, col=theme.TEXT_SUB, wordwrap=110)
        # 공개 매칭 (왼쪽)
        self.match_btn = make_button(root, "공개 매칭 시작", x + 170, TOP + 480, 340, 80,
                                     on_click=self.start_online, text_scale=1.15)
        self.cancel_btn = make_button(root, "매칭 취소", x + 170, TOP + 480, 340, 80, on_click=self.cancel_online,
                                      primary=False)
        self.cancel_btn.enabled = False
        # 레벨 다른 사람과 매칭하지 않기 (S-059): 켜면 같은 레벨하고만, 끄면 기다릴수록 레벨 차를 넓힌다
        self.level_btn = make_button(root, "", x + 170, TOP + 565, 340, 52, on_click=self._toggle_level,
                                     text_scale=0.78)
        self._toggle_level(flip=False)
        # 커스텀 방 (오른쪽)
        cx = x + 420
        label(root, "커스텀 방 (MMR, 경험치 변화 없음)", cx, TOP + 440, scale=0.72, col=theme.TEXT_SUB)
        self.room_create_btn = make_button(root, "방 만들기", cx + 90, TOP + 490, 180, 52,
                                           on_click=lambda: self.start_online(room="new"), primary=False,
                                           text_scale=0.85)
        # 아군 피해 켬/끔은 공개 매칭에는 쓰이지 않는다(공개 2대2는 늘 켬). 그래서 이 화면에서 빼고
        # 방을 만든 뒤 대기실의 '대전 모드' 줄에서 방장이 고른다 (S-076). 새 방은 켬으로 시작한다
        label(root, "방 코드", cx, TOP + 560, scale=0.72, col=theme.TEXT_SUB)
        self.code_field = self._field(root, cx + 90, TOP + 560, "ABCDEFGHJKLMNPQRSTUVWXYZ23456789abcdefghjkmnpqrstuvwxyz",
                                      cfg.room_code, w=160, on_submit=self._join_code)
        self.room_join_btn = make_button(root, "들어가기", cx + 380, TOP + 560, 160, 52, on_click=self._join_code,
                                         primary=False, text_scale=0.85)
        if not self.logged_in:
            self.online_status.text = "먼저 로그인하거나 회원가입해 주세요"
            self.online_status.color = theme.PINK
            for b in (self.match_btn, self.room_create_btn, self.room_join_btn):
                b.enabled = False
            make_button(root, "로그인 / 회원가입", x + 170, TOP + 640, 340, 56, on_click=lambda: self.open("account"),
                        primary=False)

    def _pick_mode(self, key: str, sound: bool = True) -> None:
        """매칭 모드를 고른다 (공개 매칭과 새 커스텀 방에 쓰인다). 공개 매칭 중에는 바꾸지 않는다.

        커스텀 방 대기실에 있을 때는 방장이면 그 방의 모드를 바꾼다 (S-076, B-029). 예전에는 방을 만든 뒤
        이 버튼을 눌러도 아무 일이 없어, 방을 만들기 전에 고른 모드로 고정되었다.
        """
        if key not in mm.MODE_NAMES:
            return
        s = self.online_session
        if s is not None:
            info = s.room_info
            if info is not None and info.owner == self.cfg.nickname:
                # 팀전으로 갈 때 아군 피해는 지금 방 값을 이어 간다 (다른 모드면 켬)
                ff = info.friendly_fire if info.mode == "team" else True
                self._room_set_mode((key, ff))
            return
        self.cfg.match_mode = key
        self.cfg.save()
        self._paint_mode_buttons(key)
        if self.friends_win is not None:
            self.friends_win._seen = -1     # 파티 초대 버튼은 모드에 따라 켜지고 꺼진다 (S-073)
        if sound:
            self.shell.audio.play("click")

    def _paint_mode_buttons(self, key: str) -> None:
        """위쪽 모드 버튼 셋 중 key만 진하게 칠한다."""
        for k, b in getattr(self, "mode_buttons", {}).items():
            b.color = theme.ACCENT if k == key else theme.BUTTON_SOFT
            b.text_color = theme.TEXT_ON_ACCENT if k == key else theme.ACCENT_DARK

    def _toggle_level(self, flip: bool = True) -> None:
        """공개 매칭의 "레벨 다른 사람과 매칭하지 않기" 켜고 끄기 (S-059). 매칭 중에는 바꾸지 않는다."""
        if flip:
            if self.online_session is not None:
                return
            self.cfg.same_level = not self.cfg.same_level
            self.cfg.save()
            self.shell.audio.play("click")
        on = self.cfg.same_level
        self.level_btn.text = "레벨 다른 사람과 매칭 안 함: " + ("켬" if on else "끔")
        style_toggle(self.level_btn, on, True)

    def _join_code(self) -> None:
        """입력한 코드의 커스텀 방에 들어간다."""
        code = "".join(c for c in self.code_field.text.upper() if c.isalnum())
        if not code:
            self.online_status.color = theme.DANGER
            self.online_status.text = "방 코드를 적어 주세요"
            self.shell.audio.play("error")
            return
        self.cfg.room_code = code
        self.cfg.save()
        self.start_online(room=code)

    def start_online(self, room: str = "", party: str = "") -> None:
        """호스트에 접속한다. room이 ""이면 공개 매칭, "new"면 새 커스텀 방, 그 밖에는 방 코드.

        party는 파티 매칭표 (S-071, 친구 연결의 party_go). 있으면 파티원과 같은 팀으로 2대2 공개 매칭.
        파티에 들어 있는데 공개 매칭을 누르면: 파티장은 파티 전원의 매칭을 시작하고(party_queue),
        파티원은 파티장이 시작하기를 기다린다. 접속과 대기는 update에서 살핀다 (화면이 멈추지 않게).
        """
        if self.online_session is not None or not self.logged_in:
            return
        st = self.shell.social_state
        if not room and not party and st.in_party:
            if st.is_leader(self.cfg.nickname):
                self.party_match()
            else:
                self.online_status.color = theme.ACCENT_DARK
                self.online_status.text = "파티원입니다. 파티장이 매칭을 시작하면 함께 들어갑니다"
            return
        from net.host import code_version
        from session import RemoteSession
        cfg = self.cfg
        self.online_events = []
        s = RemoteSession(cfg.host, cfg.port, cfg.nickname, version=code_version(), session=cfg.session,
                          mode="team" if party else cfg.match_mode, room=room,
                          same_level=cfg.same_level, party=party)
        s.on_event(self.online_events.append)
        s.net.start()
        self.online_session = s
        self.online_room = room
        self.online_started = _time.monotonic()
        self.online_status.color = theme.ACCENT_DARK
        self.online_status.text = f"{mm.server_text(cfg, self.shell.dev)}에 접속하는 중…"
        self.online_queue.text = ""
        for b in (self.match_btn, self.room_create_btn, self.room_join_btn):
            b.enabled = False
        self.cancel_btn.enabled = True
        self.cancel_btn.text = "방 나가기" if room else "매칭 취소"
        self.shell.audio.play("click")

    def cancel_online(self) -> None:
        """매칭을 그만둔다 (대기열이나 커스텀 방에서 빠진다)."""
        s = self.online_session
        self.online_session = None
        if s is not None:
            s.close()
        if self.page == "match":
            self._hide_room()
            for b in (self.match_btn, self.room_create_btn, self.room_join_btn):
                b.enabled = True
            self.cancel_btn.enabled = False
            self.online_status.color = theme.TEXT_SUB
            self.online_status.text = "매칭을 취소했습니다"
            self.online_queue.text = ""

    def _poll_online(self) -> None:
        """접속 상태, 대기열이나 방 안내, 판 시작을 확인한다."""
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
        if s.profile is not None and (s.profile.xp, s.profile.mmr) != (self.cfg.xp, self.cfg.mmr):
            # 호스트가 알려 준 경험치와 MMR이 원본이다
            self.cfg.xp = s.profile.xp
            self.cfg.mmr = s.profile.mmr
            self.cfg.save()
            self._refresh_header()
            if self.page == "match":
                self.mmr_label.text = mm.mmr_text(s.profile.mmr, s.profile.mmr_sigma)[4:]
        if s.my_id is None:
            return
        waited = int(now - self.online_started)
        self.online_status.color = theme.ACCENT_DARK
        if s.room_info is not None:
            info = s.room_info
            while self.pending_room_invites:
                # 친구 창에서 '친선전 초대'를 누른 뒤 만든 방: 코드가 정해졌으니 초대를 보낸다 (S-071)
                from core.protocol import InviteSend
                self.shell.social_send(InviteSend(self.pending_room_invites.pop(0), "room", info.code))
            self.online_status.text = (f"커스텀 방 {info.code} · 친구에게 이 코드를 알려 주세요 "
                                       f"({len(info.members)}/{info.capacity}명, 모두 준비 완료를 누르면 시작)")
            self.online_queue.text = mm.room_line(info)
            if s.state is None and self.page == "match":
                self._show_room(s, info)
        else:
            self.online_status.text = f"{mm.MODE_NAMES.get(self.cfg.match_mode, '')} 상대를 찾는 중… {waited}초"
            if s.queue_status is not None:
                self.online_queue.text = mm.queue_line(s.queue_status)
        if s.state is not None:
            # 판이 시작됐다: 지금까지 받은 Event와 함께 게임 화면으로 넘긴다
            self.online_session = None
            s._handlers.remove(self.online_events.append)
            self.shell.start_online(s, list(self.online_events))

    # 친구와 초대 (S-071) -------------------------------------------------------------
    def toggle_friends(self) -> None:
        """머리 줄의 친구 버튼, F키: 친구 창을 열거나 닫는다. 로그인하지 않았으면 계정 화면으로."""
        if self.friends_win is not None:
            self.close_friends()
            return
        if not self.logged_in:
            self.open("account")
            return
        from client.friends_view import FriendsWindow
        for f in self._fields():
            f.active = False          # 뒤 화면의 입력칸이 글자를 받지 않게
        self.shell.audio.play("click")
        self.friends_win = FriendsWindow(self)

    def close_friends(self) -> None:
        if self.friends_win is not None:
            destroy(self.friends_win)
            self.friends_win = None

    def _poll_social(self) -> None:
        """친구 버튼 글을 맞추고, 파티장이 시작한 매칭(party_go)이 오면 따라 들어간다."""
        st = self.shell.social_state
        if self._friends_seen != st.version:
            self._friends_seen = st.version
            from client import social_model as sm
            self.friends_btn.text = sm.header_text(st)
            if self.friends_btn.text_entity is not None:
                self.friends_btn.text_color = theme.PINK if st.badge() else theme.ACCENT_DARK
            if st.in_party and self.cfg.match_mode != "team" and self.online_session is None:
                # 파티는 2대2 팀전용이다 (S-073). 파티가 생기면 (초대를 받아 수락한 쪽도) 모드를 2대2로 맞춘다
                if self.page == "match":
                    self._pick_mode("team", sound=False)
                else:
                    self.cfg.match_mode = "team"
                    self.cfg.save()
            self._show_party()
            self.party_header.refresh()
        if st.go is not None:
            go, st.go = st.go, None
            self._party_go(go)

    def _show_party(self) -> None:
        """매칭 화면의 파티 글 두 개(내 닉네임 밑 파티원, 모드 줄 오른쪽 안내)를 지금 파티에 맞춘다 (S-073)."""
        if self.page != "match" or getattr(self, "party_label", None) is None:
            return
        from client import social_model as sm
        st = self.shell.social_state
        mates = sm.party_mates(st, self.cfg.nickname)
        self.party_label.text = ""
        self.party_hint.text = ""
        if not mates:
            return
        textfit.fit_text(self.party_label, 310 * PX, text="+ " + ", ".join(mates))   # 닉네임 칸 너비까지
        who = "파티장" if st.is_leader(self.cfg.nickname) else "파티원"
        hint = f"파티 ({who}) · 공개 매칭은 2대2로 함께 들어갑니다"
        textfit.fit_text(self.party_hint, (screen_w_px() - 96 - 40 - 740 - 40) * PX, text=hint)

    def _party_go(self, go) -> None:
        """파티 매칭표를 받았다: 매칭 화면을 열고 그 표로 2대2 공개 매칭에 들어간다."""
        if self.online_session is not None:
            self.cancel_online()
        self.cfg.match_mode = "team"
        if self.page != "match":
            self.open("match", sound=False)
        else:
            self.close_friends()
            self._pick_mode("team", sound=False)
        self.start_online(party=go.ticket)

    def party_match(self) -> None:
        """파티장: 파티 전원을 2대2 공개 매칭에 넣는다 (호스트가 모두에게 party_go를 보낸다)."""
        from core.protocol import PartyQueue
        if not self.shell.social_send(PartyQueue(same_level=self.cfg.same_level)):
            self.shell.audio.play("error")
            return
        self.shell.audio.play("click")

    def invite_room(self, nick: str) -> None:
        """친선전 초대: 내 커스텀 방으로 부른다. 방이 없으면 지금 고른 모드로 새 방을 만든 뒤 보낸다."""
        from core.protocol import InviteSend
        s = self.online_session
        if s is not None and s.room_info is not None:
            self.shell.social_send(InviteSend(nick, "room", s.room_info.code))
            self.shell.audio.play("click")
            return
        if s is not None:
            self.shell.social_state.apply_notice("공개 매칭 중입니다. 매칭을 취소한 뒤 친선전에 초대해 주세요", False)
            self.shell.audio.play("error")
            return
        self.pending_room_invites.append(nick)
        self.open("match")
        self.start_online(room="new")

    def answer_invite(self, invite_id: int, accept: bool) -> None:
        """초대 알림의 수락, 거절. 친선전을 수락하면 그 방 코드로 들어간다."""
        from core.protocol import InviteReply
        st = self.shell.social_state
        inv = st.pop_invite(invite_id)
        if inv is None:
            return
        self.shell.social_send(InviteReply(invite_id, accept))
        self.shell.audio.play("click")
        if accept:
            self.follow_invite(inv)

    def follow_invite(self, inv) -> None:
        """수락한 초대를 따라간다. 친선전은 그 방 코드로 들어가고, 파티는 매칭 화면을 연다
        (파티가 생기면 _poll_social이 모드를 2대2로 맞추고 내 닉네임 밑에 파티원을 보인다)."""
        if inv.kind == "party":
            if self.page != "match" and self.online_session is None:
                self.open("match", sound=False)
            return
        if inv.kind == "room":
            if self.online_session is not None:
                self.cancel_online()      # 공개 매칭 중이었으면 빠져나와 친구 방으로
            if self.page != "match":
                self.open("match", sound=False)
            self.start_online(room=inv.room)

    # 커스텀 방 대기실 (S-068) ----------------------------------------------------------
    def _show_room(self, s, info) -> None:
        """커스텀 방 대기실 판을 그린다: 왼쪽 판 설정(방장만 화살표), 오른쪽 참가자와 준비, 아래 버튼.

        방 안내(room)가 올 때마다 통째로 다시 그린다. 같은 안내면 그대로 둔다.
        """
        if self._room_drawn is info:
            return
        self._room_drawn = info
        if self.room_root is not None:
            destroy(self.room_root)
        self.match_lower.enabled = False
        root = self.room_root = Entity(parent=self.match_page_root)
        me = self.cfg.nickname
        owner = info.owner == me
        x = 48 + 40
        # 위쪽 모드 버튼도 방의 모드를 가리키게 한다 (방장은 그 버튼으로도 모드를 바꿀 수 있다, S-076)
        self._paint_mode_buttons(info.mode)
        label(root, f"커스텀 방 {info.code}", x, TOP + 305, scale=1.25, col=theme.ACCENT_DARK)
        label(root, "친구에게 방 코드를 알려 주세요 (MMR, 경험치 변화 없음)", x + 300, TOP + 305, scale=0.72,
              col=theme.TEXT_SUB)
        self.room_status_label = label(root, mm.room_status(info, me), x, TOP + 345, scale=0.72,
                                       col=theme.TEXT_SUB, wordwrap=120)
        # 왼쪽: 판 설정
        label(root, "판 설정" + ("" if owner else " (방장만 바꿀 수 있음)"), x, TOP + 390, scale=0.8)
        w = 620
        # 첫 줄: 대전 모드와 아군 피해 (S-076). 지금 인원보다 정원이 적은 모드는 화살표가 건너뛴다
        y = TOP + 435
        box(root, x, y - 25, w, 50, col=theme.PANEL_SOFT)
        label(root, "대전 모드", x + 24, y, scale=0.85)
        if owner:
            arrow_button(root, x + 250, y, -1, lambda: self._room_mode_step(-1))
            arrow_button(root, x + w - 40, y, 1, lambda: self._room_mode_step(1))
        label(root, mm.room_mode_text(info), x + (250 + w - 40) / 2, y, scale=0.82, col=theme.ACCENT_DARK,
              origin=(0, 0), fit=w - 250 - 100)
        # 나머지 줄: 판 설정 (S-068)
        for i, (key, title, text) in enumerate(mm.room_settings_rows(info), start=1):
            y = TOP + 435 + i * ROOM_ROW
            box(root, x, y - 25, w, 50, col=theme.PANEL_SOFT)
            label(root, title, x + 24, y, scale=0.85)
            if owner:
                arrow_button(root, x + 250, y, -1, (lambda k=key: self._room_step(k, -1)))
                arrow_button(root, x + w - 40, y, 1, (lambda k=key: self._room_step(k, 1)))
            label(root, text, x + (250 + w - 40) / 2, y, scale=0.82, col=theme.ACCENT_DARK, origin=(0, 0),
                  fit=w - 250 - 100)
        # 오른쪽: 참가자와 준비
        rx, rw = x + 680, 560
        label(root, "참가자", rx, TOP + 390, scale=0.8)
        for i, seat in enumerate(mm.room_seats(info, me)):
            y = TOP + 435 + i * ROOM_ROW
            # 2대2는 A팀 빨강, B팀 파랑으로 자리 바탕과 팀 글자를 칠한다 (S-076). 준비 여부는 오른쪽 글자 색으로 본다
            team_col, team_soft = mm.room_team_colors(seat.team)
            bg = team_soft if team_soft is not None else (theme.MINT_SOFT if seat.ready else theme.PANEL_SOFT)
            box(root, rx, y - 25, rw, 50, col=bg)
            if seat.team:
                label(root, seat.team, rx + 20, y, scale=0.72, col=team_col)
            nx = rx + (90 if seat.team else 24)
            if not seat.name:
                label(root, "빈 자리", nx, y, scale=0.8, col=theme.TEXT_SUB)
                continue
            tags = " (방장)" if seat.owner else ""
            tags += " · 나" if seat.me else ""
            label(root, seat.name + tags, nx, y, scale=0.82, col=theme.TEXT, fit=rw - (nx - rx) - 150)
            if seat.owner:
                # 방장은 준비 완료가 없다 (게임 시작을 누른다, S-076)
                label(root, "방장", rx + rw - 24, y, scale=0.78, col=theme.ACCENT_DARK, origin=(0.5, 0))
                continue
            label(root, "준비 완료" if seat.ready else "준비 중", rx + rw - 24, y, scale=0.78,
                  col=theme.TOGGLE_ON if seat.ready else theme.TEXT_SUB, origin=(0.5, 0))
        # 아래 버튼: 방장은 게임 시작, 다른 사람은 준비 완료 / 준비 취소. 그리고 방 나가기
        by = TOP + 435 + 4 * ROOM_ROW + 6      # 참가자는 4줄까지라 다섯째 줄 자리에 버튼을 둔다 (줄과 붙지 않게 6px 띄움)
        if owner:
            # 방장 (S-076): 정원이 차고 다른 모두가 준비 완료여야 색이 들어오고 누를 수 있다. 그 전에는 회색이며
            # on_click을 달지 않는다 (Ursina Button.disabled는 겉모습만 바꾸고 클릭은 그대로 넘기기 때문, B-018)
            can = mm.room_can_start(info)
            self.room_ready_btn = make_button(root, "게임 시작", rx + 150, by, 300, 56,
                                              on_click=self._room_start if can else None, primary=can,
                                              text_scale=1.05)
            if not can:
                self.room_ready_btn.disabled = True
                self.room_ready_btn.color = theme.FIELD_LOCKED
                self.room_ready_btn.text_color = theme.TEXT_SUB
        else:
            mine = mm.my_ready(info, me)
            # 준비 전이면 진한 '준비 완료', 준비한 뒤면 옅은 '준비 취소'
            self.room_ready_btn = make_button(root, "준비 취소" if mine else "준비 완료", rx + 150, by, 300, 56,
                                              on_click=self._room_toggle_ready, primary=not mine, text_scale=1.05)
        make_button(root, "방 나가기", rx + 430, by, 220, 56, on_click=self.cancel_online, primary=False)

    def _hide_room(self) -> None:
        """대기실 판을 지우고 원래 매칭 화면 아래쪽을 다시 보인다 (방을 나갔을 때)."""
        if getattr(self, "room_root", None) is not None:
            destroy(self.room_root)
            self.room_root = None
        self._room_drawn = None
        self._room_pending = None
        self._room_mode_pending = None
        self._paint_mode_buttons(self.cfg.match_mode)   # 방을 나오면 내가 고른 모드로 되돌린다
        if getattr(self, "match_lower", None) is not None:
            self.match_lower.enabled = True

    def _room_step(self, key: str, d: int) -> None:
        """방장: 판 설정 한 항목을 화살표로 한 칸 옮겨 호스트에 보낸다. 화면은 돌아온 방 안내로 바뀐다."""
        from core import match_settings as ms
        s = self.online_session
        info = s.room_info if s is not None else None
        if info is None or info.owner != self.cfg.nickname:
            return
        # 빠르게 여러 번 누르면 호스트 답이 오기 전에 다음 칸을 보낸다. 마지막으로 보낸 값에서 이어 가야
        # 앞서 바꾼 항목이 지난 값으로 덮이지 않는다. 보낸 값이 돌아오거나 2초가 지나면 방 안내 값을 쓴다
        pending = self._room_pending
        base = info.settings
        if pending is not None and _time.monotonic() - pending[1] < 2.0 and pending[0] != info.settings:
            base = pending[0]
        new = ms.step(base, key, d, info.max_level)
        if new != base:
            s.room_settings(new)
            self._room_pending = (new, _time.monotonic())
            self.shell.audio.play("click")

    def _room_mode_step(self, d: int) -> None:
        """방장: '대전 모드' 줄 화살표. 1대1 → 4인 개인전 → 2대2(아군 피해 켬) → 2대2(끔) 순서로 옮긴다."""
        s = self.online_session
        info = s.room_info if s is not None else None
        if info is None or info.owner != self.cfg.nickname:
            return
        # 판 설정 화살표와 같은 까닭으로, 답이 오기 전 다시 누르면 마지막으로 보낸 값에서 이어 간다
        pending = getattr(self, "_room_mode_pending", None)
        cur = None
        if pending is not None and _time.monotonic() - pending[1] < 2.0:
            cur = pending[0]
        nxt = mm.room_mode_step(info, d, cur)
        if nxt is None:
            self.shell.audio.play("error")   # 끝이거나, 인원이 많아 갈 수 있는 모드가 없다
            return
        self._room_set_mode(nxt)

    def _room_set_mode(self, choice: tuple[str, bool]) -> None:
        """방장: 커스텀 방 모드를 (모드, 아군 피해)로 바꿔 달라고 호스트에 보낸다. 화면은 돌아온 방 안내로 바뀐다."""
        s = self.online_session
        info = s.room_info if s is not None else None
        if info is None:
            return
        from core import matchmaking
        if matchmaking.MODES[choice[0]].players < len(info.members):
            # 호스트도 거절하지만, 이유를 바로 보여 준다
            self.room_status_label.text = (f"지금 {len(info.members)}명이 있어 "
                                           f"{mm.MODE_NAMES[choice[0]]}로 바꿀 수 없습니다")
            self.room_status_label.color = theme.DANGER
            self.shell.audio.play("error")
            return
        cur = (info.mode, info.friendly_fire if info.mode == "team" else True)
        if choice == cur:
            return
        s.room_mode(*choice)
        self._room_mode_pending = (choice, _time.monotonic())
        self.shell.audio.play("click")

    def _room_start(self) -> None:
        """방장: 게임 시작 (S-076). 다시 확인한 뒤 보낸다 (회색일 때 눌린 클릭이 새어 들어와도 무시)."""
        s = self.online_session
        info = s.room_info if s is not None else None
        if info is None or info.owner != self.cfg.nickname or not mm.room_can_start(info):
            self.shell.audio.play("error")
            return
        s.room_start()
        self.shell.audio.play("click")

    def _room_toggle_ready(self) -> None:
        """준비 완료 ↔ 준비 취소."""
        s = self.online_session
        info = s.room_info if s is not None else None
        if info is None:
            return
        s.room_ready(not mm.my_ready(info, self.cfg.nickname))
        self.shell.audio.play("click")

    # 오프라인 대전 ----------------------------------------------------------------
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
            # 잠긴 레벨은 on_click을 아예 달지 않는다. Ursina Button.disabled는 겉모습만 바꾸고
            # 클릭은 그대로 on_click으로 넘기기 때문 (B-018)
            b = make_button(root, text, x + 95 + i * 210, TOP + 240, 190, 60,
                            on_click=(lambda v=lv: self._pick_local(v)) if open_ else None,
                            primary=lv == self.local_choice, text_scale=0.85)
            if not open_:
                b.disabled = True
                b.color = theme.FIELD_LOCKED
                b.text_color = theme.TEXT_SUB
            self.level_buttons[lv] = b
        self.local_desc = label(root, "", x, TOP + 320, scale=0.75, col=theme.TEXT_SUB)
        self.local_example = label(root, "", x, TOP + 370, scale=0.75, col=theme.CANON)
        # 궤적 미리보기 고르기 (S-063): 레벨과 상관없이 연습할 수 있게
        self.local_preview_buttons, self.local_preview_desc = self._preview_row(
            root, x, TOP + 430, self.local_preview, self._pick_local_preview)
        self._pick_local(self.local_choice, sound=False)
        make_button(root, "대전 시작", x + 160, TOP + 620, 320, 84, on_click=self._start_local, text_scale=1.3)

    def _pick_local(self, level: int, sound: bool = True) -> None:
        if level not in mm.local_levels(self.cfg.xp, dev=self.shell.dev):
            return                              # 잠긴 레벨은 고를 수 없다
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
        self._pick_local_preview(self.local_preview, sound=False)   # "레벨대로" 설명이 레벨을 따라 바뀐다
        if sound:
            self.shell.audio.play("click")

    # 궤적 미리보기 고르기 (S-063) ---------------------------------------------------
    def _preview_row(self, root, x: float, y: float, chosen: str, on_pick) -> tuple[dict, Text]:
        """"궤적 미리보기" 제목, 방식 버튼 5개, 설명 한 줄을 그린다. 버튼 묶음과 설명 Text를 돌려준다."""
        label(root, "궤적 미리보기", x, y, scale=0.85)
        buttons = {}
        for i, key in enumerate(mm.PREVIEW_CHOICES):
            buttons[key] = make_button(root, mm.PREVIEW_NAMES[key], x + 95 + i * 210, y + 50, 190, 60,
                                       on_click=(lambda k=key: on_pick(k)), primary=key == chosen, text_scale=0.9)
        desc = label(root, "", x, y + 105, scale=0.72, col=theme.CANON)
        return buttons, desc

    def _pick_local_preview(self, key: str, sound: bool = True) -> None:
        self.local_preview = key if key in mm.PREVIEW_CHOICES else "auto"
        self._paint_choice(self.local_preview_buttons, self.local_preview)
        self.local_preview_desc.text = mm.wrap(mm.preview_text(self.local_preview, self.local_choice), 90)
        if sound:
            self.shell.audio.play("click")

    def _pick_ai_preview(self, key: str, sound: bool = True) -> None:
        self.ai_preview = key if key in mm.PREVIEW_CHOICES else "auto"
        self._paint_choice(self.ai_preview_buttons, self.ai_preview)
        self.ai_preview_desc.text = mm.wrap(mm.preview_text(self.ai_preview, self.ai_choice), 90)
        if sound:
            self.shell.audio.play("click")

    def _start_local(self) -> None:
        self.cfg.local_level = self.local_choice
        self.cfg.local_preview = self.local_preview
        self.cfg.save()
        self.shell.start_local(self.local_choice, self.local_preview)

    # AI 대전 (18) ---------------------------------------------------------------
    def _page_ai(self, root) -> None:
        """레벨(연 레벨까지)과 난이도를 골라 AI와 1대1. 서버 없이 이 PC에서만 돈다."""
        x = 48 + 40
        label(root, "AI와 1대1로 겨룹니다. AI도 그 레벨에서 열린 함수와 비용 한도만 씁니다. "
                    "서버 없이 이 PC에서 돌고 경험치는 쌓이지 않습니다.", x, TOP + 100, scale=0.72,
              col=theme.TEXT_SUB, wordwrap=95)
        allowed = mm.local_levels(self.cfg.xp, dev=self.shell.dev)
        if self.ai_choice not in allowed:
            self.ai_choice = allowed[-1]
        if self.ai_difficulty not in mm.AI_DIFFICULTIES:
            self.ai_difficulty = "normal"
        label(root, "레벨 고르기", x, TOP + 160, scale=0.85)
        self.ai_level_buttons = {}
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            lv = entry.level
            open_ = lv in allowed
            text = f"Lv{lv} {entry.name}" if open_ else f"Lv{lv} 잠김"
            # 잠긴 레벨은 on_click을 달지 않는다 (B-018과 같은 규칙: Button.disabled는 클릭을 막지 않음)
            b = make_button(root, text, x + 95 + i * 210, TOP + 215, 190, 60,
                            on_click=(lambda v=lv: self._pick_ai(v)) if open_ else None,
                            primary=lv == self.ai_choice, text_scale=0.85)
            if not open_:
                b.disabled = True
                b.color = theme.FIELD_LOCKED
                b.text_color = theme.TEXT_SUB
            self.ai_level_buttons[lv] = b
        label(root, "난이도", x, TOP + 285, scale=0.85)
        self.ai_diff_buttons = {}
        for i, key in enumerate(mm.AI_DIFFICULTIES):
            self.ai_diff_buttons[key] = make_button(
                root, mm.AI_DIFFICULTY_NAMES[key], x + 95 + i * 210, TOP + 340, 190, 60,
                on_click=(lambda k=key: self._pick_ai_difficulty(k)), primary=key == self.ai_difficulty,
                text_scale=0.9)
        self.ai_desc = label(root, "", x, TOP + 410, scale=0.72, col=theme.TEXT_SUB)
        self.ai_diff_desc = label(root, "", x, TOP + 450, scale=0.72, col=theme.CANON)
        # 궤적 미리보기 고르기 (S-063). 난이도 설명이 두 줄이 될 수 있어 그 아래에 둔다
        self.ai_preview_buttons, self.ai_preview_desc = self._preview_row(
            root, x, TOP + 495, self.ai_preview, self._pick_ai_preview)
        self._pick_ai(self.ai_choice, sound=False)
        make_button(root, "AI와 대전 시작", x + 160, TOP + 665, 320, 76, on_click=self._start_ai, text_scale=1.2)

    def _paint_choice(self, buttons: dict, chosen) -> None:
        """고른 버튼만 진한 색으로 (잠긴 버튼은 그대로)."""
        for key, b in buttons.items():
            if b.disabled:
                continue
            b.color = theme.ACCENT if key == chosen else theme.BUTTON_SOFT
            b.text_color = theme.TEXT_ON_ACCENT if key == chosen else theme.ACCENT_DARK

    def _pick_ai(self, level: int, sound: bool = True) -> None:
        """AI 대전 레벨 고르기. 잠긴 레벨은 버튼이 눌려도 무시한다 (연 레벨까지만, Q-015와 같은 규칙)."""
        if level not in mm.local_levels(self.cfg.xp, dev=self.shell.dev):
            return
        self.ai_choice = level
        self._paint_choice(self.ai_level_buttons, level)
        entry = mm.ENCYCLOPEDIA[level - 1]
        self.ai_desc.text = mm.wrap(f"{entry.desc}  (비용 한도 {get_level(level).cost_cap})", 90)
        self._pick_ai_difficulty(self.ai_difficulty, sound=False)
        self._pick_ai_preview(self.ai_preview, sound=False)   # "레벨대로" 설명이 레벨을 따라 바뀐다
        if sound:
            self.shell.audio.play("click")

    def _pick_ai_difficulty(self, key: str, sound: bool = True) -> None:
        self.ai_difficulty = key
        self._paint_choice(self.ai_diff_buttons, key)
        self.ai_diff_desc.text = mm.wrap(mm.ai_difficulty_text(key, self.ai_choice), 90)
        if sound:
            self.shell.audio.play("click")

    def _start_ai(self) -> None:
        # 시작할 때도 한 번 더 확인한다: 잠긴 레벨로는 시작하지 않는다
        allowed = mm.local_levels(self.cfg.xp, dev=self.shell.dev)
        if self.ai_choice not in allowed:
            self.ai_choice = allowed[-1]
        self.cfg.ai_level = self.ai_choice
        self.cfg.ai_difficulty = self.ai_difficulty
        self.cfg.ai_preview = self.ai_preview
        self.cfg.save()
        self.shell.start_ai(self.ai_choice, self.ai_difficulty, self.ai_preview)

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
        if self.logged_in:
            avatar(root, x + 56, TOP + 140, 64, cfg.nickname, cfg.color)
        # 닉네임과 소개는 왼쪽 판(너비 440) 안에서 끝나야 오른쪽 전적 칸과 겹치지 않는다
        label(root, cfg.nickname if self.logged_in else "로그인 안 함", x + 100, TOP + 126, scale=1.2,
              col=theme.TEXT if self.logged_in else theme.PINK, fit=440 - 100 - 20)
        intro = h.intro if h is not None and h.found and h.intro else ("소개 없음" if self.logged_in else "")
        label(root, intro, x + 100, TOP + 160, scale=0.62, col=theme.TEXT_SUB, fit=440 - 100 - 20)
        label(root, mm.level_title(bar.level), x + 24, TOP + 206, scale=1.3, col=theme.ACCENT_DARK)
        label(root, mm.xp_text(cfg.xp), x + 416, TOP + 208, scale=0.7, col=theme.ACCENT_DARK, origin=(0.5, 0))
        XpBarView(root, x + 24, TOP + 240, 392).set_ratio(bar.ratio)
        label(root, mm.next_unlock_text(cfg.xp), x + 24, TOP + 268, scale=0.6, col=theme.TEXT_SUB)
        since = mm.local_time(h.created_at) if h is not None and h.found and h.created_at else "-"
        label(root, f"처음 접속  {since}", x + 24, TOP + 298, scale=0.62, col=theme.TEXT_SUB)
        label(root, f"서버  {mm.server_text(cfg, self.shell.dev)}", x + 24, TOP + 326, scale=0.62, col=theme.TEXT_SUB)
        make_button(root, "프로필 편집" if self.logged_in else "로그인", x + 24 + 95, TOP + 380, 190, 50,
                    on_click=lambda: self.open("edit" if self.logged_in else "account"),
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
            msg = "아직 대전 기록이 없습니다." if self.logged_in else "로그인하면 기록을 볼 수 있습니다."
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
                make_button(root, "슬라이더", bx - 170, y + 54, 150, 54,
                            on_click=(lambda v=entry.level: self.open_lab(v)), primary=False, text_scale=0.85)
                make_button(root, "연습", bx, y + 54, 150, 54, on_click=(lambda v=entry.level: self._practice(v)),
                            primary=False, text_scale=0.85)
            else:
                need = progression.min_xp_for_level(entry.level) - self.cfg.xp
                label(root, f"잠김 · {need} XP 더", bx, y + 54, scale=0.66, col=theme.TEXT_SUB, origin=(0, 0))

    def open_lab(self, level: int) -> None:
        """슬라이더 연습장을 그 레벨로 연다 (S-047)."""
        self.lab_level = level
        self.open("lab")

    def _page_lab(self, root) -> None:
        """슬라이더 연습장: 계수를 끌면 대전과 같은 시뮬로 궤적이 바로 바뀐다. 그리기는 client/lab_view.py."""
        from client.lab_view import LabPage
        level = self.lab_level if (self.lab_level <= self.cfg.level or self.shell.dev) else 1
        self.lab = LabPage(self, root, level)

    def _practice(self, level: int) -> None:
        self.cfg.local_level = level
        self.cfg.save()
        self.shell.start_local(level)

    # 프로필 편집 -------------------------------------------------------------------
    def _page_edit(self, root) -> None:
        """프로필 편집 (S-030): 닉네임, 한 줄 소개, 프로필 색, 새 비밀번호. 저장하면 호스트 DB에 바로 쓴다."""
        x = 48 + 40
        cfg = self.cfg
        if not self.logged_in:
            label(root, "프로필은 호스트에 저장됩니다. 먼저 로그인하거나 회원가입해 주세요.", x, TOP + 130, scale=0.85,
                  col=theme.PINK)
            make_button(root, "로그인 / 회원가입", x + 160, TOP + 220, 320, 64, on_click=lambda: self.open("account"))
            return
        h = self.shell.history
        intro = h.intro if h is not None and h.found else ""
        self.edit_color = h.color if h is not None and h.found else cfg.color
        label(root, "닉네임 (영문, 숫자, _, - 2~16자 · 로그인할 때도 이 이름)", x, TOP + 110, scale=0.74)
        self.nick_field = self._field(root, x, TOP + 152, mm.NICK_CHARS, cfg.nickname, on_submit=self.save_profile)
        label(root, f"한 줄 소개 ({mm.INTRO_MAX}자까지 · 한/영 키나 오른쪽 버튼으로 한글·영문 바꾸기)", x, TOP + 214, scale=0.74)
        self.intro_field = self._field(root, x, TOP + 256, mm.INTRO_CHARS, intro, w=INTRO_FIELD_W,
                                       on_submit=self.save_profile)
        # 게임 창에는 Windows 입력기가 없어서 (B-008) 게임 안 두벌식 조합기로 한글을 받는다 (S-064).
        # 한글은 영문보다 넓어서 칸을 넓히고 글자를 조금 작게 (0.8배) 그려야 한글 40자가 칸 안에 들어간다
        self.hangul = HangulField(self.intro_field, mm.INTRO_MAX, text_scale=0.8)
        # 한/영 버튼은 칸 오른쪽 끝 위 (칸 옆에 두면 오른쪽 미리 보기 카드와 겹친다)
        self.hangul_button = make_button(root, "한글", x + INTRO_FIELD_W - 45, TOP + 212, 90, 36,
                                         on_click=self.toggle_hangul, primary=False, text_scale=0.75)
        self._set_hangul(self.hangul_on, sound=False)
        label(root, "프로필 색", x, TOP + 318, scale=0.74)
        self.swatch_ring = Entity(parent=root, model=Quad(radius=0.5), scale=(66 * PX, 66 * PX), color=theme.PURPLE_TEXT)
        self.swatches = []
        for i, col in enumerate(theme.PROFILE_COLORS):
            sx = x + 30 + i * 84
            b = Button(parent=root, model=Quad(radius=0.5), position=(ux(sx), uy(TOP + 372), -0.02),
                       scale=(54 * PX, 54 * PX), color=col, highlight_color=col)
            b.on_click = (lambda k=i: self._pick_color(k))
            self.swatches.append(b)
        self.color_name = label(root, "", x + 30 + 6 * 84, TOP + 372, scale=0.72, col=theme.TEXT_SUB)
        self._pick_color(self.edit_color, sound=False)
        label(root, "새 비밀번호 (바꿀 때만, 4자 이상)", x, TOP + 434, scale=0.74)
        self.newpw_field = self._field(root, x, TOP + 476, mm.PASSWORD_CHARS, "", hide=True,
                                       on_submit=self.save_profile)
        self.edit_status = label(root, "", x, TOP + 536, scale=0.75, col=theme.TEXT_SUB)
        make_button(root, "저장", x + 110, TOP + 610, 220, 64, on_click=self.save_profile, text_scale=1.1)
        make_button(root, "취소", x + 350, TOP + 610, 180, 64, on_click=self.back, primary=False)
        make_button(root, "로그아웃", x + 560, TOP + 610, 180, 64, on_click=self.logout, primary=False)
        # 오른쪽: 미리 보기 카드
        W = screen_w_px()
        px_ = W - 48 - 40 - 420
        box(root, px_, TOP + 100, 420, 200, col=theme.PANEL_SOFT)
        self.preview_root = Entity(parent=root)
        self.preview_x = px_
        self._refresh_preview()

    # 한글 입력 (S-064) -------------------------------------------------------------
    def toggle_hangul(self) -> None:
        """한/영 바꾸기 (한/영 키, 오른쪽 Alt, 입력칸 옆 버튼). 바꾼 뒤에도 소개 칸에 바로 이어서 칠 수 있게 한다."""
        if self.hangul is None:
            return
        now = _time.monotonic()
        if now - self._hangul_toggled_at < 0.2:
            return                   # 한 번 누름이 두 경로(키 상태, 키 이벤트)로 들어와도 한 번만 바꾼다
        self._hangul_toggled_at = now
        self._set_hangul(not self.hangul_on)
        field = self.hangul.field
        if not field.active:
            # 버튼을 누르면 입력칸 포커스가 풀리므로, 클릭 처리가 끝난 다음 프레임에 다시 켠다
            from ursina import invoke
            invoke(setattr, field, "active", True, delay=0.01)

    def _set_hangul(self, on: bool, sound: bool = True) -> None:
        self.hangul_on = bool(on)    # 화면을 다시 열어도 마지막 모드를 기억한다 (이번 실행 동안)
        if self.hangul is not None:
            self.hangul.set_mode(self.hangul_on)
        btn = getattr(self, "hangul_button", None)
        if btn is not None and self.page == "edit":
            btn.text = "한글" if self.hangul_on else "영문"
            style_toggle(btn, self.hangul_on)     # 다른 켬/끔 버튼과 같은 색 (켜면 민트 = 한글)
        if sound:
            self.shell.audio.play("click")

    def _poll_hangul_key(self) -> None:
        """한/영 키는 Panda3D 키 이벤트로 오지 않아서 Windows 키 상태를 읽는다. 누르는 순간 한 번만 바꾼다."""
        if self.hangul is None or self.page != "edit":
            return
        down = winime.hangul_key_down()
        if down and not self._hangul_key_was_down and self.hangul.field.active:
            self.toggle_hangul()
        self._hangul_key_was_down = down

    def _refresh_preview(self) -> None:
        """프로필 편집 오른쪽 미리 보기 (입력할 때마다 다시 그린다)."""
        if getattr(self, "preview_root", None) is None or self.page != "edit":
            return
        destroy(self.preview_root)
        self.preview_root = Entity(parent=self.page_root)
        x, y = self.preview_x, TOP + 100
        nick = self.nick_field.text.strip() or "?"
        avatar(self.preview_root, x + 60, y + 60, 72, nick, self.edit_color)
        label(self.preview_root, nick, x + 112, y + 44, scale=1.1, fit=420 - 112 - 20)   # 미리 보기 판 너비 420
        label(self.preview_root, mm.level_title(self.cfg.level), x + 112, y + 82, scale=0.72, col=theme.ACCENT_DARK)
        label(self.preview_root, self.intro_field.text.strip() or "(소개 없음)", x + 24, y + 150, scale=0.68,
              col=theme.TEXT_SUB, fit=420 - 48)
        self._preview_key = (self.nick_field.text, self.intro_field.text, self.edit_color)

    def _pick_color(self, k: int, sound: bool = True) -> None:
        self.edit_color = max(0, min(len(theme.PROFILE_COLORS) - 1, int(k)))
        b = self.swatches[self.edit_color]
        self.swatch_ring.position = (b.x, b.y, -0.015)
        self.color_name.text = theme.PROFILE_COLOR_NAMES[self.edit_color]
        if sound:
            self.shell.audio.play("click")
        self._refresh_preview()

    def _field(self, root, x_px: float, y_px: float, chars: str, value: str, w: float = 500, hide: bool = False,
               on_submit: Callable[[], None] | None = None) -> InputField:
        """입력칸 하나 (수식 입력칸과 같은 모양). hide면 비밀번호처럼 *로 보인다. Tab으로 다음 칸."""
        Entity(parent=root, model=Quad(radius=0.25, aspect=(w + 4) / 48), position=(ux(x_px + w / 2), uy(y_px), -0.015),
               scale=((w + 4) * PX, 48 * PX), color=theme.LAVENDER)
        f = InputField(parent=root, default_value=value, character_limit=64, max_lines=1,
                       position=(ux(x_px + w / 2), uy(y_px)), scale=(w * PX, 44 * PX), color=theme.FIELD, z=-0.02)
        f.text_field.text_entity.color = theme.TEXT
        f.text_field.cursor.color = theme.ACCENT
        textfit.clip_field(f)                 # 칸보다 긴 글이 칸 밖(옆 글자, 다른 칸)으로 그려지지 않게 (B-021)
        f.limit_content_to = chars
        if hide:
            f.hide_content = True
            f.text_field.render()
        f.submit_on = ["enter"]
        if on_submit is not None:
            f.on_submit = on_submit
        f.highlight_color = theme.FIELD_ACTIVE
        if self.fields:
            self.fields[-1].next_field = f
            f.next_field = self.fields[0]
        self.fields.append(f)
        return f

    def _say(self, text: str, ok: bool = False, wait: bool = False) -> None:
        """계정 화면, 프로필 편집, 개발자 모드의 안내 줄."""
        lab = getattr(self, "edit_status", None)
        if lab is None:
            return
        lab.text = text
        lab.color = theme.ACCENT_DARK if wait else (theme.OK if ok else theme.DANGER)
        if not ok and not wait:
            self.shell.audio.play("error")

    def save_profile(self) -> None:
        """입력을 검사하고 호스트에 profile_update를 보낸다. 답이 오면 프로필 화면으로."""
        from core.protocol import ProfileUpdate
        if self.busy:
            return
        nick = self.nick_field.text.strip()
        intro = self.intro_field.text.strip()
        pw = self.newpw_field.text
        err = mm.nickname_error(nick) or mm.intro_error(intro) or (mm.password_error(pw) if pw else None)
        if err:
            self._say(err)
            return
        cfg = self.cfg
        msg = ProfileUpdate(cfg.nickname, cfg.session, nick, intro, self.edit_color, pw)
        self._say("호스트에 저장하는 중…", wait=True)
        self.busy = True
        self.shell.account(msg, self._profile_saved)

    def _profile_saved(self, res) -> None:
        self.busy = False
        if isinstance(res, str):          # 접속 실패
            self._say(res)
            return
        if not res.ok:
            if res.code == "bad_session":
                self.logout(notice=res.message)
                return
            self._say(res.message or res.code)
            return
        cfg = self.cfg
        cfg.nickname = res.nickname
        cfg.color = self.edit_color
        cfg.save()
        self._refresh_header()
        self.shell.refresh_history(force=True)
        self.open("profile")

    # 계정 (로그인, 회원가입) ------------------------------------------------------------
    def _page_account(self, root) -> None:
        """로그인 / 회원가입 (S-030). 로그인한 상태면 계정 정보와 로그아웃."""
        x = 48 + 40
        cfg = self.cfg
        if self.logged_in:
            avatar(root, x + 40, TOP + 150, 72, cfg.nickname, cfg.color)
            label(root, f"{cfg.nickname} 로 로그인했습니다", x + 100, TOP + 136, scale=1.1, fit=800)
            label(root, f"서버 {mm.server_text(cfg, self.shell.dev)}", x + 100, TOP + 176, scale=0.72,
                  col=theme.TEXT_SUB)
            label(root, "다른 계정으로 들어가려면 로그아웃하세요.", x, TOP + 250, scale=0.75,
                  col=theme.TEXT_SUB)
            make_button(root, "프로필 편집", x + 110, TOP + 330, 220, 60, on_click=lambda: self.open("edit"))
            make_button(root, "로그아웃", x + 350, TOP + 330, 180, 60, on_click=self.logout, primary=False)
            return
        signup = self.account_mode == "signup"
        # 탭: 로그인 / 회원가입
        for i, (mode, name) in enumerate((("login", "로그인"), ("signup", "회원가입"))):
            on = self.account_mode == mode
            b = make_button(root, name, x + 90 + i * 190, TOP + 110, 180, 52, on_click=(lambda m=mode: self._set_mode(m)),
                            primary=on, text_scale=0.9)
            if not on:
                b.color = theme.BUTTON_SOFT
        # 접속 서버: 입력칸이 아니라 읽기 전용 한 줄 (S-055).
        # 주소는 시작할 때 server.json과 EC2 응답으로 정해진다 (S-051). 다른 주소는 개발용 --server / TANK_SERVER로만.
        label(root, "접속 서버", x, TOP + 180, scale=0.72)
        box(root, x - 2, TOP + 206, 504, 48, col=theme.LAVENDER_SOFT)   # 입력칸과 같은 폭
        label(root, mm.server_text(cfg, self.shell.dev), x + 16, TOP + 230, scale=0.85)
        label(root, "닉네임 (영문, 숫자, _, - 2~16자)", x, TOP + 274, scale=0.72)
        self.nick_field = self._field(root, x, TOP + 314, mm.NICK_CHARS, cfg.nickname, on_submit=self.submit_account)
        label(root, "비밀번호 (4자 이상)", x, TOP + 368, scale=0.72)
        self.pw_field = self._field(root, x, TOP + 408, mm.PASSWORD_CHARS, "", hide=True, on_submit=self.submit_account)
        self.pw2_field = None
        if signup:
            label(root, "비밀번호 확인", x, TOP + 462, scale=0.72)
            self.pw2_field = self._field(root, x, TOP + 502, mm.PASSWORD_CHARS, "", hide=True,
                                         on_submit=self.submit_account)
        by = TOP + (590 if signup else 500)
        self.edit_status = label(root, self.notice_text or "", x, by - 44, scale=0.72, col=theme.PINK)
        self.notice_text = None
        make_button(root, "가입하기" if signup else "로그인", x + 110, by + 20, 220, 64, on_click=self.submit_account,
                    text_scale=1.1)
        make_button(root, "나중에 (로컬만)", x + 350, by + 20, 220, 64, on_click=lambda: self.open("home"),
                    primary=False, text_scale=0.85)
        # 오른쪽 안내
        W = screen_w_px()
        gx = x + 600
        box(root, gx, TOP + 200, W - 48 - 40 - gx, 316, col=theme.LAVENDER_SOFT)
        server_tip = ("지금은 EC2가 응답하지 않아 이 PC 안의 로컬 서버를 씁니다. 로컬 계정은 EC2 계정과 따로입니다."
                      if cfg.target == "local" else "접속 서버는 게임이 자동으로 정합니다. EC2가 꺼져 있으면 로컬 서버로 바뀝니다.")
        tips = [server_tip,
                "계정은 서버 DB에 저장됩니다. 경험치, 레벨, 대전 기록이 계정에 쌓입니다.",
                "비밀번호는 소금을 친 해시로만 저장되고 원문은 남지 않습니다.",
                "EC2 서버와의 연결은 TLS로 암호화됩니다. 로컬 서버는 이 PC 밖으로 나가지 않습니다.",
                "전에 비밀번호 없이 쓰던 닉네임으로 가입하면 그 기록을 이어받습니다."]
        for i, t in enumerate(tips):
            label(root, mm.wrap("· " + t, 44), gx + 24, TOP + 240 + i * 56, scale=0.64, col=theme.TEXT_SUB)

    def _set_mode(self, mode: str) -> None:
        self.account_mode = mode
        self.open("account")

    def submit_account(self) -> None:
        """로그인 또는 회원가입 요청을 보낸다."""
        from core.protocol import Login, Signup
        if self.busy:
            return
        addr = (self.cfg.host, self.cfg.port)       # 게임이 고른 서버 그대로 (S-055)
        nick = self.nick_field.text.strip()
        pw = self.pw_field.text
        confirm = self.pw2_field.text if self.pw2_field is not None else None
        err = mm.nickname_error(nick) or mm.password_error(pw, confirm)
        if err:
            self._say(err)
            return
        msg = Signup(nick, pw) if self.account_mode == "signup" else Login(nick, pw)
        self._say("호스트에 확인하는 중…", wait=True)
        self.busy = True
        self.shell.account(msg, self._account_done, address=addr)
        self._pending_addr = addr

    def _account_done(self, res) -> None:
        self.busy = False
        if isinstance(res, str):
            self._say(res)
            return
        if not res.ok:
            self._say(res.message or res.code)
            return
        cfg = self.cfg
        host, port = self._pending_addr
        before = (cfg.nickname, cfg.host, cfg.port)
        # 같은 PC 주소면 로컬 계정, 아니면 EC2 계정으로 기억한다 (S-051, 대상마다 계정이 따로)
        cfg.use_target("local" if host.strip().lower() in mm.LOOPBACK else "ec2", host, port)
        if (res.nickname, host, port) != before:
            cfg.xp = 0                     # 다른 계정이나 다른 호스트: 호스트에서 다시 받는다
            self.shell.history = None
        cfg.nickname = res.nickname
        cfg.session = res.session
        cfg.save()
        self._refresh_header()
        self.shell.audio.play("click")
        self.shell.refresh_history(force=True)
        self.open("profile")

    def logout(self, notice: str | None = None) -> None:
        """로그아웃: 이 PC의 세션만 지운다 (호스트의 기록은 그대로)."""
        self.cfg.session = ""
        self.cfg.save()
        self.shell.history = None
        self.shell.dev = False           # 개발자 모드는 로그인한 개발자 계정에만 (S-061)
        self.shell.stop_debug_window()   # 디버깅 보기 창도 닫는다 (로그아웃한 세션으로 계속 묻지 않게, S-062)
        self.notice_text = notice
        self._refresh_header()
        self.account_mode = "login"
        self.open("account")

    # 시연 게임 (개발자 계정, S-078) ---------------------------------------------------
    def start_demo(self) -> None:
        """홈 화면의 시연 게임 버튼. 개발자가 아니게 됐으면(로그아웃 등) 아무것도 하지 않는다."""
        if not self.shell.dev:
            return
        self.shell.start_demo()

    # 디버깅 보기 (개발자 계정, S-062) --------------------------------------------------
    def open_debug(self) -> None:
        """홈 화면의 디버깅 보기 버튼: 브라우저에 디버그 창(네트워크, DB, 로그)을 연다.

        개발자가 아니게 됐으면(로그아웃 등) 아무것도 하지 않는다. 결과 한 줄을 홈 화면 아래에 보여 준다.
        """
        if not self.shell.dev:
            return
        msg = self.shell.open_debug()
        self.notice_text = msg
        self.open("home", sound=False)

    # 개발자 모드 (개발자 계정, S-061) ---------------------------------------------------
    def _page_dev(self, root) -> None:
        """개발자 계정이 자기 레벨을 1~5로 정한다.

        입구는 호스트가 history에 dev=True를 줄 때만 보이지만, 그것은 화면 표시일 뿐이다.
        실제로 바꿀지는 호스트가 DB에서 세션과 역할(players.role = 'dev')을 확인해 정한다.
        """
        x = 48 + 40
        cfg = self.cfg
        label(root, f"{cfg.nickname} 계정의 레벨을 바로 정합니다. 시연 준비와 테스트용입니다 "
                    f"({mm.server_text(cfg, True)} DB에 저장).", x, TOP + 110, scale=0.72, col=theme.TEXT_SUB,
              fit=screen_w_px() - 96 - 80)
        self.dev_now = label(root, "", x, TOP + 170, scale=0.9)
        self._dev_show_level()
        label(root, "정할 레벨 (그 레벨이 시작되는 경험치로 맞춥니다. 매칭과 로컬 대전, 도감이 이 레벨을 따릅니다)",
              x, TOP + 230, scale=0.66, col=theme.TEXT_SUB)
        for i, need in enumerate(progression.LEVEL_XP):
            lv = progression.MIN_LEVEL + i
            make_button(root, f"Lv{lv}", x + 60 + i * 140, TOP + 300, 120, 72,
                        on_click=(lambda v=lv: self.dev_apply(v)), primary=(lv == cfg.level), text_scale=1.1)
            label(root, f"경험치 {need}", x + 60 + i * 140, TOP + 356, scale=0.58, col=theme.TEXT_SUB,
                  origin=(0, 0))
        self.edit_status = label(root, "", x, TOP + 420, scale=0.75, col=theme.TEXT_SUB)
        label(root, "개발자 표시는 호스트 DB에서만 켜고 끕니다: python -X utf8 -I main.py dev 닉네임 on|off --db <DB 파일>",
              x, TOP + 480, scale=0.58, col=theme.TEXT_SUB)
        # 다른 플레이어 조회·조정 (S-067)
        make_button(root, "플레이어 조회·조정", x + 160, TOP + 570, 320, 60, on_click=self.dev_players_open)
        label(root, "모든 플레이어를 찾아보고 레벨과 MMR을 바꿉니다 (디버깅용)", x + 340, TOP + 570, scale=0.66,
              col=theme.TEXT_SUB)

    def _dev_show_level(self) -> None:
        self.dev_now.text = f"지금: {mm.level_title(self.cfg.level)} · 경험치 {self.cfg.xp}"

    def dev_apply(self, level: int) -> None:
        """레벨 버튼: 호스트에 dev_set_level을 보낸다."""
        from core.protocol import DevSetLevel
        if self.busy:
            return
        self._say("호스트에 보내는 중…", wait=True)
        self.busy = True
        self.shell.account(DevSetLevel(self.cfg.nickname, self.cfg.session, level), self._dev_done)

    def _dev_done(self, res) -> None:
        self.busy = False
        if isinstance(res, str):
            self._say(res)
            return
        if not res.ok:
            self._say(res.message or res.code)
            return
        self.cfg.xp = res.xp
        self.cfg.save()
        self._say(f"{mm.level_title(self.cfg.level)}로 바꿨습니다 (경험치 {res.xp})", ok=True)
        if self.page == "dev":
            self.open("dev", sound=False)      # 버튼 강조를 새 레벨로
            self._say(f"{mm.level_title(self.cfg.level)}로 바꿨습니다 (경험치 {res.xp})", ok=True)
        self._refresh_header()
        self.shell.refresh_history(force=True)

    # 플레이어 조회·조정 (개발자 계정, S-067) --------------------------------------------
    def _page_dev_players(self, root) -> None:
        """모든 플레이어를 찾아보고, 고른 플레이어의 레벨과 MMR을 바꾼다 (디버깅용).

        왼쪽: 닉네임 찾기 칸, 표(한 쪽 10줄), 이전/다음 쪽. 줄을 누르면 고른다.
        오른쪽: 고른 플레이어의 지금 값, 레벨 버튼 Lv1~Lv5, MMR 입력칸과 적용 버튼.
        화면 입구는 개발자에게만 보이지만, 목록과 조정은 호스트가 요청마다 DB에서 세션과 역할을 다시 확인한다.
        """
        W = screen_w_px()
        x = 48 + 40
        table_w = min(980.0, W - 96 - 80 - 520)   # 오른쪽 조정 판에 약 500 px을 남긴다
        self.dp_query_field = self._field(root, x, TOP + 110, mm.NICK_CHARS, self.dp_query, w=360,
                                          on_submit=self.dev_players_search)
        make_button(root, "찾기", x + 360 + 80, TOP + 110, 120, 48, on_click=self.dev_players_search, text_scale=0.85)
        label(root, "닉네임 일부 (비우면 전체, 최근 가입 순)", x + 360 + 160, TOP + 110, scale=0.6, col=theme.TEXT_SUB)
        # 표 머리
        cols = (0, 0.34, 0.46, 0.62, 0.78, 0.86)            # 표 너비에 대한 열 시작 비율
        y0 = TOP + 170
        for c, h in zip(cols, mm.DEV_HEADERS):
            label(root, h, x + 16 + c * table_w, y0, scale=0.62, col=theme.TEXT_SUB)
        row_h = 44
        for i, row in enumerate(self.dp_rows):
            y = y0 + 40 + i * row_h
            sel = row.nickname == self.dp_selected
            make_button(root, "", x + table_w / 2, y, table_w, row_h - 6, primary=False,
                        col=theme.MINT_SOFT if sel else theme.PANEL_SOFT,
                        on_click=(lambda n=row.nickname: self.dev_players_pick(n)))
            for c, text in zip(cols, mm.dev_row_cols(row)):
                t = label(root, text, x + 16 + c * table_w, y, scale=0.66,
                          col=theme.ACCENT_DARK if sel else theme.TEXT,
                          fit=(0.32 * table_w if c == 0 else 0))
                t.z = -0.03                                   # 줄 버튼 위에 보이게
        if not self.dp_rows:
            label(root, "불러오는 중…" if not self.dp_loaded else "찾은 플레이어가 없습니다", x + 16, y0 + 40,
                  scale=0.7, col=theme.TEXT_SUB)
        y_nav = y0 + 40 + mm.DEV_PAGE_ROWS * row_h + 10
        make_button(root, "이전 쪽", x + 70, y_nav, 140, 44, primary=False, text_scale=0.8,
                    on_click=lambda: self.dev_players_page(-1))
        make_button(root, "다음 쪽", x + 230, y_nav, 140, 44, primary=False, text_scale=0.8,
                    on_click=lambda: self.dev_players_page(1))
        label(root, mm.dev_page_text(self.dp_offset, len(self.dp_rows), self.dp_total), x + 330, y_nav, scale=0.66,
              col=theme.TEXT_SUB)
        label(root, "MMR 옆 *는 배치 중 (불확실도가 큼)", x + table_w - 300, y_nav, scale=0.56, col=theme.TEXT_SUB)
        # 오른쪽: 고른 플레이어 조정
        rx = x + table_w + 40
        box(root, rx, TOP + 150, W - 96 - (rx - 48) - 24, 520, col=theme.PANEL_SOFT)
        rx += 24
        picked = next((r for r in self.dp_rows if r.nickname == self.dp_selected), None)
        if picked is None:
            label(root, "왼쪽 표에서 플레이어를 고르세요", rx, TOP + 200, scale=0.75, col=theme.TEXT_SUB)
        else:
            label(root, picked.nickname, rx, TOP + 200, scale=1.0, fit=W - 96 - (rx - 48) - 60)
            label(root, f"{mm.level_title(picked.level)} · 경험치 {picked.xp} · {mm.mmr_text(picked.mmr, picked.mmr_sigma)}",
                  rx, TOP + 245, scale=0.62, col=theme.TEXT_SUB, fit=W - 96 - (rx - 48) - 60)
            label(root, "레벨 (그 레벨이 시작되는 경험치로)", rx, TOP + 300, scale=0.62, col=theme.TEXT_SUB)
            for i in range(len(progression.LEVEL_XP)):
                lv = progression.MIN_LEVEL + i
                make_button(root, f"Lv{lv}", rx + 40 + i * 86, TOP + 350, 76, 56, primary=(lv == picked.level),
                            on_click=(lambda v=lv: self.dev_players_set(level=v)), text_scale=0.95)
            label(root, f"MMR (0~{mm.DEV_MMR_MAX}, 처음 값 1500)", rx, TOP + 420, scale=0.62, col=theme.TEXT_SUB)
            self.dp_mmr_field = self._field(root, rx, TOP + 470, "0123456789", str(picked.mmr), w=200,
                                            on_submit=self.dev_players_apply_mmr)
            make_button(root, "MMR 적용", rx + 200 + 90, TOP + 470, 150, 48, on_click=self.dev_players_apply_mmr,
                        text_scale=0.85)
            label(root, "불확실도는 그대로 둡니다. 바꾼 값은 호스트 DB에 바로 저장됩니다.", rx, TOP + 530, scale=0.56,
                  col=theme.TEXT_SUB)
        self.edit_status = label(root, "", rx, TOP + 620, scale=0.68, col=theme.TEXT_SUB,
                                 fit=W - 96 - (rx - 48) - 60)
        if not self.dp_loaded:
            self.dev_players_load()

    def dev_players_open(self) -> None:
        """개발자 모드 화면의 버튼: 목록을 새로 받으며 플레이어 조회·조정 화면을 연다 (찾던 글은 기억)."""
        self.dp_loaded = False
        self.dp_rows = ()
        self.open("dev_players")

    def dev_players_load(self) -> None:
        """지금 찾는 글과 쪽으로 호스트에 dev_players를 보낸다."""
        from core.protocol import DevPlayersRequest
        if self.busy or not self.logged_in:
            return
        self.busy = True
        self.shell.account(DevPlayersRequest(self.cfg.nickname, self.cfg.session, self.dp_query, self.dp_offset,
                                             mm.DEV_PAGE_ROWS), self._dev_players_loaded)

    def _dev_players_loaded(self, res) -> None:
        self.busy = False
        self.dp_loaded = True
        if self.page != "dev_players":
            return
        if isinstance(res, str) or not res.ok:
            self.dp_rows, self.dp_total = (), 0
            self.open("dev_players", sound=False)
            self._say(res if isinstance(res, str) else (res.message or res.code))
            return
        self.dp_rows, self.dp_total = res.rows, res.total
        self.open("dev_players", sound=False)

    def dev_players_search(self) -> None:
        """찾기: 입력칸의 글로 첫 쪽부터 다시 받는다."""
        self.dp_query = self.dp_query_field.text.strip()
        self.dp_offset = 0
        self.dp_selected = ""
        self.dp_loaded = False
        self.open("dev_players", sound=False)

    def dev_players_page(self, step: int) -> None:
        """이전(-1) / 다음(+1) 쪽. 범위 밖이면 무시한다."""
        new = self.dp_offset + step * mm.DEV_PAGE_ROWS
        if new < 0 or new >= max(self.dp_total, 1) or self.busy:
            return
        self.dp_offset = new
        self.dp_loaded = False
        self.open("dev_players")

    def dev_players_pick(self, nickname: str) -> None:
        """표의 줄을 눌러 플레이어를 고른다."""
        self.dp_selected = nickname
        self.open("dev_players")

    def dev_players_apply_mmr(self) -> None:
        v = mm.dev_mmr_value(self.dp_mmr_field.text)
        if isinstance(v, str):
            self._say(v)
            return
        self.dev_players_set(mmr=v)

    def dev_players_set(self, level: int = 0, mmr: int = -1) -> None:
        """고른 플레이어의 레벨(0=그대로)이나 MMR(-1=그대로)을 호스트에 dev_player_set으로 보낸다."""
        from core.protocol import DevPlayerSet
        if self.busy or not self.dp_selected:
            return
        self._say("호스트에 보내는 중…", wait=True)
        self.busy = True
        self.shell.account(DevPlayerSet(self.cfg.nickname, self.cfg.session, self.dp_selected, level, mmr),
                           self._dev_players_set_done)

    def _dev_players_set_done(self, res) -> None:
        self.busy = False
        if isinstance(res, str) or not res.ok:
            self._say(res if isinstance(res, str) else (res.message or res.code))
            return
        row = res.rows[0]
        self.dp_rows = tuple(row if r.nickname == row.nickname else r for r in self.dp_rows)
        if self.page == "dev_players":
            self.open("dev_players", sound=False)
            self._say(f"{row.nickname}: {mm.level_title(row.level)} · 경험치 {row.xp} · MMR {row.mmr}로 바꿨습니다",
                      ok=True)
        if row.nickname == self.cfg.nickname:      # 자기 계정을 바꿨으면 위쪽 칩도 새로
            self.cfg.xp = row.xp
            self.cfg.save()
            self._refresh_header()
            self.shell.refresh_history(force=True)

    # 퀵슬롯 등록 (S-049) -------------------------------------------------------------
    def _page_slots(self, root) -> None:
        """퀵슬롯 7칸(왼쪽)과 추천 식(오른쪽). 저장하면 지금 레벨로 비용을 검사해 칸 옆에 보여 준다.

        - 칸 번호를 누르면 그 칸이 '넣을 칸'으로 골라진다 (기본은 첫 빈 칸).
        - 오른쪽 추천 식을 누르면 넣을 칸에 바로 들어가고 저장된다. 다음 빈 칸으로 넘어간다.
        - 대전 중 수식 패널의 '퀵슬롯 (Q)'로 목록을 열고 하나를 누르면 그 식이 입력칸에 들어간다.
        """
        from client import formula_book as fb
        from client.input_panel import ALLOWED_CHARS
        W = screen_w_px()
        x = 48 + 40
        self.quick = fb.QuickSlots.load(fb.SLOTS_PATH)
        level = self.cfg.level
        z_open = level >= 4
        label(root, f"이 PC에만 저장됩니다 (data/quick_slots.json). 지금 레벨 {level} 기준으로 비용을 검사합니다."
                    + ("" if z_open else " · z는 레벨 4부터"), x, TOP + 100, scale=0.66, col=theme.TEXT_SUB)
        self.slot_fields = []
        self.slot_checks = []
        self.slot_nums = []
        preset_w = 400                                   # 오른쪽 추천 식 칸 너비
        avail = W - 96 - 80 - preset_w - 24              # 왼쪽 퀵슬롯 줄 너비
        check_w = self.SLOT_CHECK_W
        lab_w = 64
        fw = (avail - lab_w - check_w - 3 * 46) / 3      # 입력칸 하나 너비 (앞에 "x(t)" 글 46 px)
        for i in range(fb.SLOT_COUNT):
            y = TOP + 150 + i * 62
            box(root, x, y - 27, avail, 54, col=theme.PANEL_SOFT)
            num = make_button(root, str(i + 1), x + 28, y, 44, 44, on_click=(lambda k=i: self._pick_slot(k)),
                              primary=False, text_scale=1.0)
            self.slot_nums.append(num)
            shot = self.quick.get(i)
            row = {}
            for k, comp in enumerate(fb.COMPONENTS):
                cx = x + lab_w + k * (fw + 46)
                label(root, f"{comp}(t)", cx, y, scale=0.66, col=theme.AXIS[comp])
                value = ""
                if shot is not None:
                    value = getattr(shot, comp)
                    value = "" if comp == "z" and value.strip() == "0" else value
                f = self._field(root, cx + 42, y, ALLOWED_CHARS, value, w=fw, on_submit=self.save_slots)
                f.character_limit = fb.FORMULA_MAX     # 대전 입력칸과 같은 80자
                # 칸이 좁아서 글자를 줄인다 (그대로면 긴 식이 옆 칸 이름 위로 넘친다)
                f.text_field.scale_x *= 0.62
                f.text_field.scale_y *= 0.62
                f.text_field.y *= 0.62                 # 줄인 만큼 글자 줄을 가운데로 내린다
                row[comp] = f
            self.slot_fields.append(row)
            self.slot_checks.append(label(root, "", x + avail - check_w + 6, y, scale=0.56, col=theme.TEXT_SUB))
        by = TOP + 150 + fb.SLOT_COUNT * 62 + 10
        self.edit_status = label(root, "", x, by, scale=0.7, col=theme.TEXT_SUB)
        make_button(root, "저장", x + avail - 380, by, 180, 52, on_click=self.save_slots, text_scale=1.0)
        make_button(root, "모두 비우기", x + avail - 170, by, 180, 52, on_click=self._clear_slots, primary=False,
                    text_scale=0.85)

        # 오른쪽: 추천 식. 지금 레벨에서 못 쓰는 것은 회색으로 잠가 둔다 (다음에 무엇이 열리는지 보이게)
        px_ = x + avail + 24
        box(root, px_, TOP + 80, preset_w, 900 - 40 - 20 - TOP - 80, col=theme.LAVENDER_SOFT)
        label(root, "추천 식", px_ + 20, TOP + 108, scale=0.9)
        self.slot_target_text = label(root, "", px_ + preset_w - 20, TOP + 108, scale=0.6, col=theme.ACCENT_DARK,
                                      origin=(0.5, 0))
        make_button(root, "빈 칸 모두 추천으로", px_ + preset_w / 2, TOP + 150, preset_w - 40, 40,
                    on_click=self._fill_presets, primary=False, text_scale=0.75)
        self.preset_buttons = []
        for i, pr in enumerate(fb.PRESETS):
            y = TOP + 176 + i * 44
            open_ = pr.level <= level
            b = Button(parent=root, model=Quad(radius=0.25, aspect=(preset_w - 40) / 40),
                       position=(ux(px_ + preset_w / 2), uy(y + 20), -0.02), scale=((preset_w - 40) * PX, 40 * PX),
                       color=theme.PANEL if open_ else theme.FIELD_LOCKED,
                       highlight_color=theme.FIELD_ACTIVE if open_ else theme.FIELD_LOCKED)
            b.on_click = (lambda q=pr: self._use_preset(q))
            self.preset_buttons.append(b)
            head = theme.ACCENT_DARK if open_ else theme.TEXT_SUB
            label(root, f"Lv{pr.level} {pr.name}", px_ + 32, y + 11, scale=0.58, col=head).z = -0.03
            line = fb.formula_line(fb.SavedShot(pr.x, pr.y, pr.z), 44)
            label(root, line, px_ + 32, y + 29, scale=0.5, col=theme.CANON if open_ else theme.TEXT_SUB).z = -0.03
        self.slot_target = fb.next_target(self.quick)
        self._check_slots()
        self._show_target()

    def _pick_slot(self, i: int) -> None:
        """칸 번호를 눌렀다: 추천 식을 넣을 칸으로 고른다."""
        self.slot_target = i
        self._show_target()
        self.shell.audio.play("click")

    def _show_target(self) -> None:
        """넣을 칸 번호를 진하게, 나머지는 옅게. 오른쪽 위에 '→ n번 칸에 넣기'."""
        for i, b in enumerate(self.slot_nums):
            on = i == self.slot_target
            b.color = theme.ACCENT if on else theme.BUTTON_SOFT
            b.text_color = theme.TEXT_ON_ACCENT if on else theme.ACCENT_DARK
        self.slot_target_text.text = f"누르면 {self.slot_target + 1}번 칸에"

    def _use_preset(self, preset) -> None:
        """추천 식 하나를 넣을 칸에 넣고 바로 저장한다. 레벨이 모자라면 안내만."""
        from client import formula_book as fb
        if preset.level > self.cfg.level:
            self._say(f"'{preset.name}'은(는) 레벨 {preset.level}부터 쓸 수 있습니다")
            return
        i = self.slot_target
        for comp, f in self.slot_fields[i].items():
            v = getattr(preset, comp)
            f.text = "" if comp == "z" and v.strip() == "0" else v
        self.slot_target = i
        self.save_slots()                       # 저장하면서 넣을 칸이 다음 빈 칸으로 넘어간다
        self._say(f"{i + 1}번 칸에 '{preset.name}'을(를) 넣고 저장했습니다", ok=True)

    def _fill_presets(self) -> None:
        """빈 칸을 지금 레벨의 추천 식으로 모두 채우고 저장한다 (이미 칸에 있는 식은 건너뜀)."""
        from client import formula_book as fb
        for i in range(len(self.slot_fields)):
            self.quick.set(i, self._slot_texts(i))
        n = fb.fill_empty(self.quick, fb.usable_presets(self.cfg.level))
        for i, row in enumerate(self.slot_fields):
            shot = self.quick.get(i)
            if shot is None:
                continue
            for comp, f in row.items():
                v = getattr(shot, comp)
                f.text = "" if comp == "z" and v.strip() == "0" else v
        self.save_slots()
        self._say(f"추천 식 {n}개를 빈 칸에 넣고 저장했습니다" if n else "빈 칸이 없거나 넣을 추천 식이 없습니다",
                  ok=bool(n), wait=not n)

    def _slot_texts(self, i: int) -> dict[str, str]:
        return {c: f.text.strip() for c, f in self.slot_fields[i].items()}

    def _check_slots(self) -> int:
        """칸마다 지금 레벨로 비용을 검사해 옆에 적는다. 오류가 있는 칸 수를 돌려준다."""
        from client import formula_book as fb
        from core.formula import check_component
        level = get_level(self.cfg.level)
        bad = 0
        for i, lab in enumerate(self.slot_checks):
            texts = self._slot_texts(i)
            if fb.is_blank(texts):
                textfit.fit_text(lab, (self.SLOT_CHECK_W - 12) * PX, text="비어 있음")
                lab.color = theme.TEXT_SUB
                continue
            total, err = 0, None
            for comp in fb.COMPONENTS:
                try:
                    cost, _, errors = check_component(texts[comp] or "0", comp, level)
                except NotImplementedError:
                    cost, errors = 0, []
                if errors and err is None:
                    err = f"{comp}: {errors[0].message}"
                total += cost or 0
            if err is None and total > level.cost_cap:
                err = f"비용 {total} / {level.cost_cap} 초과"
            if err is not None:
                bad += 1
                # 오류 글은 두 줄까지, 줄마다 칸 너비(SLOT_CHECK_W)에 맞춘다. 넘치면 '…' (B-021)
                lines = mm.wrap(err, 26).split("\n")
                if len(lines) > 2:
                    lines = [lines[0], lines[1] + textfit.ELLIPSIS]
                lab.color = theme.DANGER
                textfit.fit_text(lab, (self.SLOT_CHECK_W - 12) * PX, min_ratio=0.85, text="\n".join(lines))
            else:
                textfit.fit_text(lab, (self.SLOT_CHECK_W - 12) * PX, text=f"비용 {total} / {level.cost_cap}")
                lab.color = theme.OK
        return bad

    def save_slots(self) -> None:
        """입력칸 내용을 퀵슬롯 파일에 쓴다. 이 레벨에서 못 쓰는 식도 저장은 한다 (레벨이 오르면 쓸 수 있다)."""
        for i in range(len(self.slot_fields)):
            self.quick.set(i, self._slot_texts(i))
        ok = self.quick.save()
        bad = self._check_slots()
        # 넣을 칸이 방금 채워졌으면 다음 빈 칸으로 옮긴다
        from client import formula_book as fb
        if getattr(self, "slot_nums", None) and self.quick.get(self.slot_target) is not None:
            self.slot_target = fb.next_target(self.quick, self.slot_target)
            self._show_target()
        if not ok:
            self._say("저장하지 못했습니다 (data 폴더에 쓸 수 없음)")
        elif bad:
            self._say(f"저장했습니다 · {bad}칸은 지금 레벨에서 쏠 수 없습니다", wait=True)
        else:
            self._say(f"저장했습니다 · {self.quick.filled()}칸", ok=True)
        self.shell.audio.play("click")

    def _clear_slots(self) -> None:
        for row in self.slot_fields:
            for f in row.values():
                f.text = ""
        self.save_slots()

    # 설정 -------------------------------------------------------------------------
    def _page_settings(self, root) -> None:
        """설정: 켜고 끄는 것은 ON/OFF 스위치, 곡과 음량은 좌우 화살표로 고른다."""
        x = 48 + 40
        label(root, "이 PC에만 저장됩니다 (data/client.json).", x, TOP + 110, scale=0.72, col=theme.TEXT_SUB)
        self.settings_values = {}
        self.switches = {}
        rows = [("sound", "소리"), ("bgmute", "백그라운드에서 소리 끄기"), ("track", "배경 음악"),
                ("bgm", "배경 음악 음량"), ("sfx", "효과음 음량"), ("fps", "FPS 표시")]
        w = 860
        for i, (key, title) in enumerate(rows):
            y = TOP + 180 + i * 88
            box(root, x, y - 38, w, 76, col=theme.PANEL_SOFT)
            label(root, title, x + 28, y, scale=0.9)
            if key in ("sound", "bgmute", "fps"):
                self.switches[key] = Switch(root, x + w - 90, y, on_click=(lambda k=key: self._toggle(k)))
                continue
            # 화살표 두 개 사이에 값 (곡 이름 또는 음량)
            left, right = x + 440, x + w - 60
            if key == "track":
                arrow_button(root, left, y, -1, lambda: self._track(-1))
                arrow_button(root, right, y, 1, lambda: self._track(1))
            else:
                arrow_button(root, left, y, -1, (lambda k=key: self._step(k, -1)))
                arrow_button(root, right, y, 1, (lambda k=key: self._step(k, 1)))
                bar = XpBarView(root, (left + right) / 2 - 90, y + 22, 180, 8)
                self.settings_values[key + "_bar"] = bar
            self.settings_values[key] = label(root, "", (left + right) / 2, y - (8 if key != "track" else 0),
                                              scale=0.9 if key == "track" else 0.85, col=theme.ACCENT_DARK,
                                              origin=(0, 0))
        self._refresh_settings()

    def _refresh_settings(self) -> None:
        cfg = self.cfg
        v = self.settings_values
        self.switches["sound"].set(not cfg.muted)
        self.switches["bgmute"].set(cfg.mute_in_background)
        self.switches["fps"].set(cfg.show_fps)
        names = audio.bgm_names()
        cur = cfg.bgm_track if cfg.bgm_track in names else names[0]
        v["track"].text = f"{audio.bgm_title(cur)}   {names.index(cur) + 1} / {len(names)}"
        v["bgm"].text = f"{round(cfg.bgm_volume * 100)}%"
        v["sfx"].text = f"{round(cfg.sfx_volume * 100)}%"
        v["bgm_bar"].set_ratio(cfg.bgm_volume)
        v["sfx_bar"].set_ratio(cfg.sfx_volume)

    def _toggle(self, key: str) -> None:
        """ON/OFF 스위치 (소리, 백그라운드에서 소리 끄기, FPS 표시). 누르는 즉시 data/client.json에 저장한다."""
        if key == "sound":
            self.cfg.muted = self.shell.audio.toggle_mute()
        elif key == "bgmute":
            self.cfg.mute_in_background = not self.cfg.mute_in_background
            self.shell.audio.set_mute_in_background(self.cfg.mute_in_background)
        else:
            self.cfg.show_fps = not self.cfg.show_fps
        self.cfg.save()
        self._refresh_settings()
        self.shell.audio.play("click")

    def _track(self, d: int) -> None:
        """배경 음악 화살표: 이전(-1)/다음(+1) 곡으로 바꾸고 바로 튼다. 고른 곡은 다음에 켤 때도 나온다."""
        name = mm.step_track(audio.bgm_names(), self.shell.audio.bgm, d)
        self.cfg.bgm_track = self.shell.audio.set_bgm(name)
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

    def __init__(self, cfg: mm.ClientConfig | None = None, target=None, local_server=None):
        """target: net.endpoint.Target (EC2냐 로컬이냐, S-051). None이면 설정 파일의 주소를 그대로 쓴다 (테스트).

        local_server: 이 프로세스가 띄운 net.endpoint.LocalServer. 창을 닫을 때 멈춘다.
        """
        super().__init__(eternal=True)
        self.cfg = cfg if cfg is not None else mm.ClientConfig.load()
        self.target = target
        self.local_server = local_server
        notice = None
        if target is not None:
            self.cfg.use_target(target.kind, target.host, target.port)
            self.cfg.save()
            if target.kind == "local":
                notice = target.reason
                if local_server is not None and local_server.error:
                    notice = f"{target.reason}. {local_server.error} (오프라인 대전과 AI 대전은 할 수 있습니다)"
        # 개발자 모드 (S-061): 로그인한 계정이 호스트 DB에서 개발자 계정일 때만 True. history를 받으면 정해진다
        self.dev = False
        self.debug_window = None              # 디버깅 보기 창 (net.debug.DebugWindow, S-062). 처음 누를 때 만든다
        self.audio = audio.AudioPlayer()
        if self.cfg.muted and not self.audio.muted:
            self.audio.toggle_mute()
        self.audio.set_volumes(self.cfg.bgm_volume, self.cfg.sfx_volume)
        self.audio.set_mute_in_background(self.cfg.mute_in_background)   # B-022: 설정 파일의 값을 따른다
        self.audio.set_bgm(self.cfg.bgm_track)
        self.audio.start_bgm()
        self.session = None
        self.local_seed: int | None = None    # 오프라인·AI 대전 지형 시드 고정 (테스트용, None이면 무작위)
        self.view: Entity | None = None
        self.history = None                   # 마지막으로 받은 protocol.History
        self.history_status = ""              # "불러오는 중…", "11/30 18:05에 받음", 실패 이유
        self.history_version = 0              # 새 결과가 올 때마다 1씩 (화면이 다시 그릴 때를 안다)
        self._fetching = False
        self._fetch_result = None             # 스레드가 넣는 ("ok", History) 또는 ("err", 이유)
        self._again = False                   # 받는 중에 다시 받기를 요청받음
        self._done_jobs: list = []            # 계정 요청 스레드가 넣는 (done, 결과)
        self._pending: Callable[[], None] | None = None
        # 친구 연결 (S-071, net/social_client.py): 로그인해 있는 동안 계속 열어 둔다
        from client.social_model import SocialState
        self.social = None
        self.social_key: tuple | None = None   # 지금 친구 연결의 (주소, 포트, 닉네임, 세션)
        self.social_state = SocialState()
        self.game_invites = None               # 오프라인·AI 대전 중 초대 알림 (friends_view.GameInviteBanner, S-074)
        # 새 버전 확인 (S-072): 설치한 exe로 켰을 때만 GitHub에 묻는다. 기다리지 않고 다른 스레드에서 하며,
        # 오프라인이면 조용히 넘어간다. 새 버전이 있으면 메인 화면 위에 업데이트 창을 띄운다
        from client import updater
        self.updater = updater.UpdateChecker()
        self.update_prompt = None
        if updater.should_check():
            self.updater.start_check()
        # 로그인하지 않았으면 계정 화면부터 (회원가입 / 로그인, "나중에"로 홈)
        self.show_menu("home" if self.cfg.nickname and self.cfg.session else "account", notice=notice)

    def connection_text(self) -> str:
        """머리 줄에 보여 줄 접속 대상 한 줄."""
        cfg = self.cfg
        if cfg.target == "local":
            return "● 로컬 서버 (이 PC) · EC2 없이 실행 중"
        return f"● {mm.server_text(cfg, self.dev)}"     # 주소는 개발 모드에서만 (S-055)

    def update(self) -> None:
        # 메인 화면에서도 창이 뒤로 가면 소리를 끈다 (S-023, B-022). 대전 중에는 GameClient가 같은 일을 한다
        if self.view is None:
            from client.app import window_in_foreground
            fg = window_in_foreground()
            if fg is not None:
                self.audio.set_background(not fg)
        while self._done_jobs:
            done, res = self._done_jobs.pop(0)
            try:
                done(res)
            except Exception:              # 화면이 바뀌어 콜백 대상이 없어졌을 때 등: 메인 화면은 멈추지 않는다
                import logging
                logging.getLogger(__name__).exception("계정 응답 처리 실패")
        if self._fetch_result is not None:
            self._apply_fetch(*self._fetch_result)
            self._fetch_result = None
        self._social_tick()
        self._game_invite_tick()
        if self._pending is not None:
            job, self._pending = self._pending, None
            job()
        # 업데이트 창은 메인 화면에서만 띄운다 (대전 중에 확인이 끝나면 메인 화면으로 돌아왔을 때)
        if self.updater.state == "available" and self.update_prompt is None and isinstance(self.view, MainMenu):
            self._show_update_prompt()

    def _show_update_prompt(self) -> None:
        """새 버전 안내 창 (S-072). 업데이트를 누르면 받아서 설치 프로그램을 띄우고 게임을 끝낸다."""
        from client.update_view import UpdatePrompt
        self.update_prompt = UpdatePrompt(self.updater, on_quit=self.quit)

    # 친구 연결 (S-071) ---------------------------------------------------------------
    def _social_tick(self) -> None:
        """로그인 상태에 맞춰 친구 연결을 열고 닫으며, 받은 메시지를 SocialState에 반영한다."""
        cfg = self.cfg
        key = (cfg.host, cfg.port, cfg.nickname, cfg.session) if cfg.nickname and cfg.session else None
        if key != self.social_key:
            self.stop_social()
            self.social_key = key
            if key is not None:
                from net.social_client import SocialClient
                self.social = SocialClient(*key).start()
        now = _time.monotonic()
        if self.social is not None:
            for msg in self.social.poll():
                self.social_state.apply(msg, now)
        self.social_state.tick(now)

    def _game_invite_tick(self) -> None:
        """오프라인 대전이나 AI 대전 중이면 초대 알림 판을 띄워 둔다 (S-074). 온라인 판에는 띄우지 않는다."""
        if self.game_invites is not None or self.view is None or isinstance(self.view, MainMenu):
            return
        from session import LocalSession          # AiSession도 LocalSession이다
        if isinstance(self.session, LocalSession):
            from client.friends_view import GameInviteBanner
            self.game_invites = GameInviteBanner(self)

    def accept_game_invite(self, invite_id: int) -> None:
        """대전 중 초대를 수락하고 나가기를 확인했다: 수락을 보내고, 판을 끝낸 뒤 메인 화면에서 초대를 따라간다."""
        from core.protocol import InviteReply
        inv = self.social_state.pop_invite(invite_id)
        if inv is None:                            # 그 사이 만료됨: 창만 닫고 대전을 계속
            if self.game_invites is not None:
                self.game_invites.close_confirm()
            return
        self.social_send(InviteReply(invite_id, True))
        self.audio.play("click")

        def go():
            self.show_menu("match" if inv.kind == "party" else "home")
            self.view.follow_invite(inv)
        self._later(go)

    def social_send(self, msg) -> bool:
        """친구 연결로 보낸다. 연결이 없으면 False."""
        return self.social is not None and self.social.send(msg)

    def stop_social(self) -> None:
        if self.social is not None:
            self.social.close()
            self.social = None
        self.social_key = None
        self.social_state.reset()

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
        if self.game_invites is not None:          # 대전 중 초대 알림도 판과 함께 지운다 (S-074)
            destroy(self.game_invites)
            self.game_invites = None
        u_scene.clear()
        camera.position = (0, 0, 0)
        camera.rotation = (0, 0, 0)
        self.view = None

    # 프로필과 대전 기록 받기 ------------------------------------------------------------
    def refresh_history(self, force: bool = False) -> None:
        """호스트에 history_request를 보낸다 (별도 스레드, 화면은 멈추지 않음).

        이미 받는 중이면 무시한다. force면 지금 받는 것이 끝난 뒤 한 번 더 받는다 (저장 직후 새 값을 보려고).
        로그인하지 않았으면 받지 않는다.
        """
        cfg = self.cfg
        if not (cfg.nickname and cfg.session):
            return
        if self._fetching:
            self._again = self._again or force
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
            dev = bool(value.found and value.dev and self.cfg.session)
            if dev != self.dev:
                self.dev = dev
                if isinstance(self.view, MainMenu) and self.view.page == "home":
                    self.view.open("home", sound=False)   # 개발자 모드 입구를 보이거나 숨긴다
            if value.found and (value.xp, value.color, value.mmr) != (self.cfg.xp, self.cfg.color, self.cfg.mmr):
                self.cfg.xp = value.xp   # 호스트 DB가 원본
                self.cfg.color = value.color
                self.cfg.mmr = value.mmr
                self.cfg.save()
            from datetime import datetime
            self.history_status = datetime.now().strftime("%H:%M에 받음") if value.found else "호스트에 아직 기록 없음"
        elif kind == "err":
            self.history_status = "호스트에 연결하지 못했습니다"
        self.history_version += 1
        if self._again:
            self._again = False
            self.refresh_history()

    # 계정 요청 (S-030) -------------------------------------------------------------------
    def account(self, msg, done: Callable[[object], None], address: tuple[str, int] | None = None) -> None:
        """계정 요청을 별도 스레드에서 보낸다. 답(Account) 또는 실패 문구(str)를 다음 프레임에 done으로 넘긴다."""
        from net.client import account_request
        host, port = address if address is not None else (self.cfg.host, self.cfg.port)

        def work():
            try:
                res = asyncio.run(account_request(host, port, msg, timeout=5.0))
            except Exception as exc:    # 접속 실패, 시간 초과
                where = f"서버 {host}:{port}" if self.dev else "서버"   # 주소는 개발 모드에서만 (S-055)
                res = f"{where}에 연결하지 못했습니다 ({type(exc).__name__})"
            self._done_jobs.append((done, res))

        threading.Thread(target=work, daemon=True).start()

    # 메인 화면 -------------------------------------------------------------------
    def show_menu(self, page: str = "home", notice: str | None = None) -> None:
        self._clear()
        self.view = MainMenu(self, start_page=page, notice=notice)

    def back_to_menu(self, page: str = "home", notice: str | None = None) -> None:
        """게임 화면에서 메인 화면으로 (다음 프레임에)."""
        self._later(lambda: self.show_menu(page, notice))

    # 게임 화면 -------------------------------------------------------------------
    def start_local(self, level: int, preview: str | None = None) -> None:
        """오프라인 대전 시작. preview(궤적 미리보기 방식, S-063)를 안 주면 마지막으로 고른 값."""
        preview = self.cfg.local_preview if preview is None else preview
        self._later(lambda: self._run_local(level, preview))

    def _run_local(self, level: int, preview: str = "auto") -> None:
        from session import LocalSession
        # 마지막 관문: 어느 경로로 들어왔든 경험치로 연 레벨까지만 (개발 모드는 전부) (B-018)
        level = mm.allowed_local_level(level, self.cfg.xp, dev=self.dev)
        from client.app import GameClient
        self._clear()
        seed = self.local_seed if self.local_seed is not None else random.randrange(1_000_000)
        session = LocalSession(seed=seed, level_id=level, names=["1P", "2P"])
        self.session = session
        self.view = GameClient(session, None, show_fps=self.cfg.show_fps, audio_player=self.audio, save_formulas=True,
                               on_exit=self._game_exit, on_again=lambda: self.start_local(level, preview),
                               dev_tools=self.dev, preview_choice=preview)

    def start_ai(self, level: int, difficulty: str, preview: str | None = None) -> None:
        """AI 대전 시작. preview(궤적 미리보기 방식, S-063)를 안 주면 마지막으로 고른 값."""
        preview = self.cfg.ai_preview if preview is None else preview
        self._later(lambda: self._run_ai(level, difficulty, preview))

    def _run_ai(self, level: int, difficulty: str, preview: str = "auto") -> None:
        """AI 대전 (18): 나는 탱크 0, AI는 탱크 1. 온라인처럼 내 탱크만 조작하고 카메라도 내 탱크를 따라간다."""
        from session import AiSession
        from client.app import GameClient
        # 마지막 관문: 경험치로 연 레벨까지만 (오프라인 대전과 같은 규칙, B-018)
        level = mm.allowed_local_level(level, self.cfg.xp, dev=self.dev)
        self._clear()
        seed = self.local_seed if self.local_seed is not None else random.randrange(1_000_000)
        session = AiSession(seed=seed, level_id=level, difficulty=difficulty,
                            player_name=self.cfg.nickname if self.logged_in_any() else "플레이어")
        self.session = session
        self.view = GameClient(session, AiSession.HUMAN_ID, show_fps=self.cfg.show_fps, audio_player=self.audio,
                               save_formulas=True, on_exit=self._game_exit,
                               on_again=lambda: self.start_ai(level, difficulty, preview), dev_tools=self.dev,
                               preview_choice=preview)

    def start_demo(self) -> None:
        """시연 게임 시작 (S-078). 개발자 계정의 홈 화면 버튼에서만 들어온다."""
        self._later(self._run_demo)

    def _run_demo(self) -> None:
        """시연 게임: 대본(core.demo.SCRIPT)대로 도는 AI 대전. 레벨 5 판이라 레벨 잠금을 보지 않고,
        미리보기는 관객이 궤적을 볼 수 있게 늘 "전체"로 그린다."""
        from session import DemoSession
        from client.app import GameClient
        self._clear()
        session = DemoSession(player_name=self.cfg.nickname if self.logged_in_any() else "플레이어")
        self.session = session
        self.view = GameClient(session, DemoSession.HUMAN_ID, show_fps=self.cfg.show_fps, audio_player=self.audio,
                               save_formulas=False, on_exit=self._game_exit, on_again=self.start_demo,
                               dev_tools=self.dev, preview_choice="full")

    def logged_in_any(self) -> bool:
        """로그인해 있으면 True (AI 대전에서 내 탱크 이름을 닉네임으로)."""
        return bool(self.cfg.nickname and self.cfg.session)

    def start_online(self, session, events: list) -> None:
        self._later(lambda: self._run_online(session, events))

    def _run_online(self, session, events: list) -> None:
        from client.app import GameClient
        self._clear()
        self.session = session
        self.view = GameClient(session, session.my_id, show_fps=self.cfg.show_fps, audio_player=self.audio, save_formulas=True,
                               on_exit=self._game_exit, replay=events, on_reward=self._reward, dev_tools=self.dev)

    def _game_exit(self) -> None:
        """게임 화면에서 나가면 홈으로. 온라인 판이었으면 기록을 새로 받는다."""
        online = self.session is not None and getattr(self.session, "my_id", None) is not None
        self.back_to_menu("home")
        if online:
            self.refresh_history()

    def _reward(self, reward) -> None:
        """온라인 판의 경험치와 MMR을 설정 사본에 반영한다 (메인 화면 카드용)."""
        self.cfg.xp = reward.xp
        if reward.ranked and reward.mmr:
            self.cfg.mmr = reward.mmr
        self.cfg.save()

    def quit(self) -> None:
        self._clear()
        self.stop_social()
        self.stop_debug_window()
        self.stop_local_server()
        application.quit()

    # 디버깅 보기 (S-062) ---------------------------------------------------------------
    def open_debug(self, open_browser: bool = True) -> str:
        """디버그 창을 브라우저로 연다. 화면에 보여 줄 한 줄을 돌려준다.

        창의 작은 서버는 이 PC(127.0.0.1)에만 열리고, 자료는 게임이 접속한 호스트(EC2 또는 로컬 서버)에
        debug_request로 받아 온다. 호스트가 요청마다 개발자인지 DB에서 확인한다.
        """
        cfg = self.cfg
        if not (self.dev and cfg.nickname and cfg.session):
            return "개발자 계정으로 로그인해야 디버깅 보기를 쓸 수 있습니다"
        from net.debug import DebugWindow
        if self.debug_window is None:
            self.debug_window = DebugWindow()
        try:
            self.debug_window.open(cfg.host, cfg.port, cfg.nickname, cfg.session, open_browser=open_browser)
        except Exception as exc:          # 포트를 못 여는 등: 게임은 계속된다
            return f"디버깅 보기 창을 열지 못했습니다 ({type(exc).__name__})"
        return "브라우저에 디버깅 보기 창을 열었습니다 (네트워크, DB, 로그)"

    def stop_debug_window(self) -> None:
        """디버깅 보기 창의 서버를 닫는다."""
        if self.debug_window is not None:
            self.debug_window.stop()
            self.debug_window = None

    def stop_local_server(self) -> None:
        """이 프로세스가 띄운 로컬 서버를 멈추고 DB를 닫는다 (S-051)."""
        if self.local_server is not None:
            self.local_server.stop()
            self.local_server = None


def pick_target(cfg: mm.ClientConfig, server: str | None = None, offline: bool | None = None):
    """EC2가 응답하면 EC2, 아니면 로컬 서버를 띄워 고른다 (S-051). (Target, LocalServer 또는 None)."""
    from net import endpoint
    target = endpoint.target_from_env(saved=cfg.saved_ec2(), override=server, offline=offline)
    local = None
    if target.kind == "local":
        local = endpoint.LocalServer(port=target.port)
        local.start()
    return target, local


def run_menu(size: tuple[int, int] = (1600, 900), server: str | None = None, offline: bool | None = None) -> None:
    """창을 열고 메인 화면부터 시작한다. 창을 닫으면 돌아온다.

    EC2 확인(최대 약 1.5초)은 창을 만드는 동안 다른 스레드에서 한다.
    """
    import atexit
    import logging

    cfg = mm.ClientConfig.load()
    picked: dict = {}

    def work():
        try:
            picked["value"] = pick_target(cfg, server, offline)
        except Exception:            # 고르기에 실패해도 게임은 연다 (설정 파일의 주소 그대로)
            logging.getLogger(__name__).exception("접속 대상 고르기 실패")

    worker = threading.Thread(target=work, name="pick-target", daemon=True)
    worker.start()
    app = Ursina(title="수식 탱크 대전", size=size, borderless=False, development_mode=False)
    setup_korean_font()
    winime.disable_ime(winime.game_window_handle())   # B-008
    window.color = color.rgb32(*theme.SKY_HORIZON)
    worker.join(10)
    target, local = picked.get("value", (None, None))
    if target is not None:
        logging.getLogger(__name__).info("접속 대상: %s %s:%d (%s)", target.kind, target.host, target.port,
                                         target.reason)
    shell = Shell(cfg, target=target, local_server=local)
    atexit.register(shell.stop_local_server)        # 창의 X로 닫아도 DB를 닫는다
    app.run()
