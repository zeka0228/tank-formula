"""메인 화면과 화면 전환 (06 렌더링과 UI · 메인 화면). 담당: 클라이언트.

창 하나 안에서 메인 화면 ↔ 게임 화면을 오간다. Ursina 창은 한 프로세스에 하나만 만들 수 있으므로
화면을 바꿀 때는 scene.clear()로 지난 화면의 Entity를 모두 지우고 새로 만든다.
화면 전환을 맡는 Shell은 eternal Entity라서 지워지지 않는다.

메인 화면 구성 (목업 v2와 같은 파스텔 셀 셰이딩, 흰 둥근 패널)
- 뒤: 천천히 도는 카메라로 보는 지형과 탱크 두 대
- 왼쪽: 제목, 내 정보 (닉네임, 레벨, 경험치 막대, 다음 해금), 메뉴 버튼
- 오른쪽: 고른 메뉴의 패널 (로컬 대전 / 온라인 매칭 / 함수 도감 · 연습 / 설정 / 게임 방법)

경험치의 원본은 호스트 DB다. 메인 화면은 마지막으로 받은 값(data/client.json)을 보여 준다.
"""

from __future__ import annotations

import math
import random
import time as _time
from typing import Callable

from ursina import (Button, Entity, InputField, Text, Ursina, application, camera, color, destroy, held_keys,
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


def ux(px: float) -> float:
    """1600 × 900 기준 왼쪽에서 px 떨어진 UI x 좌표."""
    return -window.aspect_ratio / 2 + px * PX


def uy(px: float) -> float:
    """위에서 px 떨어진 UI y 좌표."""
    return 0.5 - px * PX


def screen_w_px() -> float:
    """화면 너비 (목업 px 단위)."""
    return window.aspect_ratio * 900


def make_button(parent, text: str, x_px: float, y_px: float, w_px: float, h_px: float,
                on_click: Callable[[], None] | None = None, primary: bool = True, text_scale: float = 0.9) -> Button:
    """둥근 버튼. x_px, y_px는 버튼 가운데. primary면 하늘색 바탕에 흰 글자, 아니면 옅은 바탕에 남색 글자."""
    b = Button(text=text, parent=parent, position=(ux(x_px), uy(y_px), -0.02), scale=(w_px * PX, h_px * PX),
               color=theme.ACCENT if primary else theme.rgb(226, 240, 255),
               model=Quad(radius=0.3, aspect=w_px / h_px))
    b.text_color = theme.TEXT_ON_ACCENT if primary else theme.ACCENT_DARK
    b.text_entity.scale *= text_scale
    if on_click is not None:
        b.on_click = on_click
    return b


def label(parent, text: str, x_px: float, y_px: float, scale: float = 0.8, col=None, origin=(-0.5, 0),
          wordwrap: int = 0) -> Text:
    """글 한 줄 (왼쪽 기준). wordwrap은 줄바꿈 글자 수 (0이면 안 함)."""
    if wordwrap:
        text = mm.wrap(text, wordwrap)
    return Text(text, parent=parent, position=(ux(x_px), uy(y_px), -0.02), origin=origin, scale=scale,
                color=col if col is not None else theme.TEXT, use_tags=False)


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


# ---------------------------------------------------------------------------
# 메인 화면
# ---------------------------------------------------------------------------


class MainMenu(Entity):
    """메인 화면. 버튼은 shell(Shell)의 메서드를 부른다."""

    MENU_ITEMS = (("local", "로컬 대전"), ("online", "온라인 매칭"), ("dex", "함수 도감 · 연습"),
                  ("settings", "설정"), ("quit", "종료"))

    def __init__(self, shell: "Shell", start_page: str = "help", notice: str | None = None):
        super().__init__()
        self.shell = shell
        self.cfg = shell.cfg
        self.page = ""
        self.pages: dict[str, Entity] = {}
        self.online_session = None          # 매칭 중인 RemoteSession
        self.online_events: list = []       # 판 시작 전에 받은 Event (게임 화면에 다시 넘긴다)
        self.online_started = 0.0
        self.local_choice = self.cfg.local_level
        self._orbit = 0.0

        self._build_world()
        ui = Entity(parent=camera.ui)
        self.ui = ui
        W = screen_w_px()

        # 제목
        label(ui, "수식 탱크 대전", 56, 78, scale=2.6, col=theme.ACCENT_DARK)
        label(ui, "x(t), y(t), z(t)를 직접 써서 쏘는 3D 턴제 탱크 대전", 60, 128, scale=0.8, col=theme.TEXT_SUB)

        # 내 정보 카드
        theme.panel(ui, (ux(48), uy(160)), (520 * PX, 210 * PX))
        self.nick_text = label(ui, "", 72, 196, scale=0.85, col=theme.TEXT_SUB)
        self.level_text = label(ui, "", 72, 236, scale=1.5, col=theme.TEXT)
        self.xp_value = label(ui, "", 544, 240, scale=0.75, col=theme.ACCENT_DARK, origin=(0.5, 0))
        self.xp_bar = XpBarView(ui, 72, 272, 472)
        self.next_text = label(ui, "", 72, 302, scale=0.68, col=theme.TEXT_SUB)
        self.unlock_text = label(ui, "", 72, 334, scale=0.68, col=theme.CANON)

        # 메뉴 버튼
        self.menu_buttons: dict[str, Button] = {}
        for i, (key, title) in enumerate(self.MENU_ITEMS):
            b = make_button(ui, title, 48 + 260, 430 + i * 72, 520, 58,
                            on_click=(lambda k=key: self.open(k)), primary=False, text_scale=1.0)
            self.menu_buttons[key] = b
        label(ui, "Esc: 게임 방법 · F11: 전체 화면", 60, 860, scale=0.6, col=theme.TEXT_SUB)

        # 오른쪽 패널 자리
        self.right_x = 620
        self.right_w = W - 620 - 48
        self.notice = label(ui, notice or "", self.right_x + 24, 862, scale=0.7, col=theme.PINK)

        self.refresh_profile()
        self.open(start_page)

    # 배경 ---------------------------------------------------------------------
    def _build_world(self) -> None:
        """배경 지형과 탱크 두 대. 게임과 같은 그리기 코드를 쓴다."""
        terrain = Terrain.for_level(MENU_SEED, 1)
        self.world = Entity()
        scene.Backdrop(MENU_SEED, terrain.size, parent=self.world)
        scene.TerrainView(terrain.grid(), terrain.size, parent=self.world)
        state, _ = rules.new_match(MENU_SEED, 1, ["1P", "2P"])
        self.tanks = []
        for k, t in enumerate(state.tanks):
            view = scene.TankView(t.id, t.name, k, parent=self.world)
            view.set_pose(t.pos, t.yaw)
            view.set_label(None)
            self.tanks.append(view)
        a, b = state.tanks[0].pos, state.tanks[1].pos
        self.center = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
        # 두 탱크와 언덕이 한눈에 들어오도록 멀리, 높이서 내려다본다
        self.radius = max(60.0, terrain.size * 0.75)
        camera.fov = 60

    def update(self) -> None:
        """카메라를 천천히 돌리고, 매칭 중이면 접속 상태를 살핀다."""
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

    # 내 정보 --------------------------------------------------------------------
    def refresh_profile(self) -> None:
        """설정의 경험치로 카드를 다시 쓴다."""
        cfg = self.cfg
        bar = progression.xp_bar(cfg.xp)
        self.nick_text.text = f"닉네임  {cfg.nickname}" if cfg.nickname else "닉네임  (온라인 매칭에서 정해요)"
        self.level_text.text = mm.level_title(bar.level)
        self.xp_value.text = mm.xp_text(cfg.xp)
        self.xp_bar.set_ratio(bar.ratio)
        self.next_text.text = mm.next_unlock_text(cfg.xp)
        self.unlock_text.text = "쓸 수 있는 것  " + mm.unlocked_text(bar.level)

    # 패널 전환 ------------------------------------------------------------------
    def open(self, key: str) -> None:
        """메뉴 하나를 연다. 종료는 바로 끝낸다."""
        if key == "quit":
            self.shell.quit()
            return
        if self.online_session is not None and key != "online":
            self.cancel_online()
        self.shell.audio.play("click")
        for k, b in self.menu_buttons.items():
            on = k == key
            b.color = theme.ACCENT if on else theme.rgb(226, 240, 255)
            b.text_color = theme.TEXT_ON_ACCENT if on else theme.ACCENT_DARK
        for page in self.pages.values():
            destroy(page)
        self.pages.clear()
        self.page = key
        builder = {"local": self._page_local, "online": self._page_online, "dex": self._page_dex,
                   "settings": self._page_settings}.get(key, self._page_help)
        root = Entity(parent=self.ui)
        theme.panel(root, (ux(self.right_x), uy(160)), (self.right_w * PX, 670 * PX))
        builder(root)
        self.pages[key] = root

    def input(self, key: str) -> None:
        if key == "escape" and not any(isinstance(e, InputField) and e.active for e in self._fields()):
            self.open("help")

    def _fields(self) -> list:
        return [getattr(self, n) for n in ("nick_field", "host_field") if getattr(self, n, None) is not None]

    def _title(self, root, text: str, sub: str = "") -> None:
        x = self.right_x + 32
        label(root, text, x, 204, scale=1.4, col=theme.TEXT)
        if sub:
            label(root, sub, x, 246, scale=0.7, col=theme.TEXT_SUB, wordwrap=70)

    # 게임 방법 -------------------------------------------------------------------
    def _page_help(self, root) -> None:
        self._title(root, "게임 방법", "포탄이 날아갈 길을 수식으로 써서 상대 탱크를 맞히는 턴제 대전입니다.")
        x = self.right_x + 32
        lines = [
            "1. 내 차례에 WASD로 탱크를 움직이고 (연료만큼), 마우스 오른쪽 끌기로 시점을 돌립니다.",
            "2. 아래 칸에 x(t), y(t), z(t)를 씁니다. x는 정면, y는 위, z는 오른쪽, t는 초입니다.",
            "3. 식이 길고 복잡할수록 비용이 큽니다. 레벨마다 비용 한도와 쓸 수 있는 함수가 다릅니다.",
            "4. Enter로 발사. 상대의 HP를 먼저 0으로 만들면 이깁니다.",
            "5. 온라인 대전을 하면 경험치가 쌓이고, 레벨이 오를 때마다 새 함수가 열립니다.",
            "",
            f"경험치  승리 {progression.WIN_XP} · 패배 {progression.LOSS_XP} · 무승부 {progression.DRAW_XP}"
            f" · 높은 레벨을 이기면 레벨 차마다 +{progression.UNDERDOG_BONUS}",
            "레벨 기준  " + " · ".join(f"Lv{i + 1} {xp}" for i, xp in enumerate(progression.LEVEL_XP)),
            "단축키  P 미리보기 · M 소리 · Tab 입력칸 · Esc 나가기",
        ]
        for i, line in enumerate(lines):
            label(root, line, x, 300 + i * 40, scale=0.72, col=theme.TEXT if i < 5 else theme.ACCENT_DARK,
                  wordwrap=90)

    # 로컬 대전 -------------------------------------------------------------------
    def _page_local(self, root) -> None:
        self._title(root, "로컬 대전", "한 PC에서 두 사람이 번갈아 쏩니다. 경험치는 온라인 대전에서만 쌓입니다.")
        x = self.right_x + 32
        allowed = mm.local_levels(self.cfg.xp, dev=self.shell.dev)
        if self.local_choice not in allowed:
            self.local_choice = allowed[-1]
        label(root, "레벨 고르기", x, 300, scale=0.8)
        self.level_buttons = {}
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            lv = entry.level
            open_ = lv in allowed
            text = f"Lv{lv} {entry.name}" if open_ else f"Lv{lv} 잠김"
            b = make_button(root, text, x + 80 + i * 170, 350, 156, 52,
                            on_click=(lambda v=lv: self._pick_local(v)), primary=lv == self.local_choice,
                            text_scale=0.8)
            if not open_:
                b.disabled = True
                b.color = theme.FIELD_LOCKED
                b.text_color = theme.TEXT_SUB
            self.level_buttons[lv] = b
        self.local_desc = label(root, "", x, 420, scale=0.72, col=theme.TEXT_SUB, wordwrap=80)
        self.local_example = label(root, "", x, 470, scale=0.72, col=theme.CANON)
        self._pick_local(self.local_choice, sound=False)
        make_button(root, "대전 시작", x + 120, 560, 240, 64, on_click=self._start_local, text_scale=1.1)

    def _pick_local(self, level: int, sound: bool = True) -> None:
        self.local_choice = level
        for lv, b in self.level_buttons.items():
            if b.disabled:
                continue
            b.color = theme.ACCENT if lv == level else theme.rgb(226, 240, 255)
            b.text_color = theme.TEXT_ON_ACCENT if lv == level else theme.ACCENT_DARK
        entry = mm.ENCYCLOPEDIA[level - 1]
        spec = get_level(level)
        self.local_desc.text = mm.wrap(f"{entry.desc}  (비용 한도 {spec.cost_cap})", 60)
        self.local_example.text = "예시  " + mm.example_line(entry)
        if sound:
            self.shell.audio.play("click")

    def _start_local(self) -> None:
        self.cfg.local_level = self.local_choice
        self.cfg.save()
        self.shell.start_local(self.local_choice)

    # 온라인 매칭 -------------------------------------------------------------------
    def _page_online(self, root) -> None:
        self._title(root, "온라인 매칭",
                    "호스트에 접속하면 레벨이 비슷한 상대와 묶입니다. 처음에는 레벨 차 1까지, 20초마다 넓어집니다. "
                    "판 레벨은 두 사람 중 낮은 쪽입니다.")
        x = self.right_x + 32
        label(root, "닉네임 (영문, 숫자 2~16자)", x, 310, scale=0.72)
        self.nick_field = self._field(root, x, 350, mm.NICK_CHARS, self.cfg.nickname)
        label(root, "호스트 주소 (예: 3.35.10.20:7777)", x, 400, scale=0.72)
        addr = self.cfg.host if self.cfg.port == 7777 else f"{self.cfg.host}:{self.cfg.port}"
        self.host_field = self._field(root, x, 440, mm.HOST_CHARS + "ABCDEFGHIJKLMNOPQRSTUVWXYZ", addr)
        self.nick_field.next_field = self.host_field
        self.host_field.next_field = self.nick_field
        self.online_status = label(root, "", x, 500, scale=0.78, col=theme.ACCENT_DARK, wordwrap=80)
        self.online_queue = label(root, "", x, 540, scale=0.7, col=theme.TEXT_SUB, wordwrap=80)
        self.match_btn = make_button(root, "매칭 시작", x + 120, 610, 240, 64, on_click=self.start_online,
                                     text_scale=1.1)
        self.cancel_btn = make_button(root, "취소", x + 380, 610, 160, 64, on_click=self.cancel_online,
                                      primary=False)
        self.cancel_btn.enabled = False

    def _field(self, root, x_px: float, y_px: float, chars: str, value: str) -> InputField:
        """입력칸 하나 (수식 입력칸과 같은 모양)."""
        w = 420
        Entity(parent=root, model=Quad(radius=0.25, aspect=(w + 4) / 44), position=(ux(x_px + w / 2), uy(y_px), -0.015),
               scale=((w + 4) * PX, 44 * PX), color=theme.rgb(170, 205, 245))
        f = InputField(parent=root, default_value=value, character_limit=32, max_lines=1,
                       position=(ux(x_px + w / 2), uy(y_px)), scale=(w * PX, 40 * PX), color=theme.FIELD, z=-0.02)
        f.text_field.text_entity.color = theme.TEXT
        f.text_field.cursor.color = theme.ACCENT
        f.limit_content_to = chars
        f.submit_on = ["enter"]
        f.on_submit = self.start_online
        f.highlight_color = theme.FIELD_ACTIVE
        return f

    def start_online(self) -> None:
        """입력을 확인하고 호스트에 접속한다. 접속과 대기는 update에서 살핀다 (화면이 멈추지 않게)."""
        if self.online_session is not None:
            return
        nick = self.nick_field.text.strip()
        err = mm.nickname_error(nick)
        addr = mm.parse_address(self.host_field.text)
        if err or addr is None:
            self.online_status.text = err or "호스트 주소를 확인해 주세요 (예: 3.35.10.20 또는 3.35.10.20:7777)"
            self.online_status.color = theme.DANGER
            self.shell.audio.play("error")
            return
        self.cfg.nickname = nick
        self.cfg.host, self.cfg.port = addr
        self.cfg.save()
        self.refresh_profile()

        from net.host import code_version
        from session import RemoteSession
        self.online_events = []
        s = RemoteSession(addr[0], addr[1], nick, version=code_version())
        s.on_event(self.online_events.append)
        s.net.start()
        self.online_session = s
        self.online_started = _time.monotonic()
        self.online_status.color = theme.ACCENT_DARK
        self.online_status.text = f"{addr[0]}:{addr[1]}에 접속하는 중…"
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
        if getattr(self, "match_btn", None) is not None and self.page == "online":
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
            self.refresh_profile()
        if s.my_id is None:
            return
        waited = int(now - self.online_started)
        q = s.queue_status
        self.online_status.color = theme.ACCENT_DARK
        self.online_status.text = f"상대를 찾는 중… {waited}초"
        if q is not None:
            self.online_queue.text = (f"대기 {q.waiting}명 · 내 레벨 {q.level} · 지금 허용 레벨 차 ±{q.gap}")
        if s.state is not None:
            # 판이 시작됐다: 지금까지 받은 Event와 함께 게임 화면으로 넘긴다
            self.online_session = None
            s._handlers.remove(self.online_events.append)
            self.shell.start_online(s, list(self.online_events))

    # 함수 도감 · 연습 ----------------------------------------------------------------
    def _page_dex(self, root) -> None:
        self._title(root, "함수 도감 · 연습", "레벨이 오를 때마다 새 함수가 열립니다. 열린 레벨은 바로 연습할 수 있습니다.")
        x = self.right_x + 32
        level = self.cfg.level
        dev = self.shell.dev
        for i, entry in enumerate(mm.ENCYCLOPEDIA):
            y = 300 + i * 104
            open_ = entry.level <= level or dev
            head = theme.ACCENT_DARK if open_ else theme.TEXT_SUB
            label(root, f"Lv{entry.level} {entry.name}", x, y, scale=0.95, col=head)
            label(root, entry.short, x + 190, y, scale=0.72, col=theme.TEXT if open_ else theme.TEXT_SUB)
            label(root, entry.desc, x, y + 32, scale=0.62, col=theme.TEXT_SUB, wordwrap=96)
            label(root, mm.example_line(entry), x, y + 60, scale=0.62, col=theme.CANON if open_ else theme.TEXT_SUB)
            bx = self.right_x + self.right_w - 110
            if open_:
                make_button(root, "연습", bx, y + 24, 140, 50, on_click=(lambda v=entry.level: self._practice(v)),
                            primary=False, text_scale=0.85)
            else:
                need = progression.min_xp_for_level(entry.level) - self.cfg.xp
                label(root, f"잠김 · {need} XP", bx, y + 24, scale=0.66, col=theme.TEXT_SUB, origin=(0, 0))

    def _practice(self, level: int) -> None:
        self.cfg.local_level = level
        self.cfg.save()
        self.shell.start_local(level)

    # 설정 -------------------------------------------------------------------------
    def _page_settings(self, root) -> None:
        self._title(root, "설정", "이 PC에만 저장됩니다 (data/client.json).")
        x = self.right_x + 32
        self.settings_values = {}
        rows = [("sound", "소리"), ("bgm", "배경 음악 음량"), ("sfx", "효과음 음량"), ("fps", "FPS 표시")]
        for i, (key, title) in enumerate(rows):
            y = 320 + i * 80
            label(root, title, x, y, scale=0.85)
            if key in ("sound", "fps"):
                make_button(root, "바꾸기", x + 470, y, 140, 50, on_click=(lambda k=key: self._toggle(k)),
                            primary=False, text_scale=0.85)
            else:
                make_button(root, "-", x + 400, y, 56, 50, on_click=(lambda k=key: self._step(k, -1)), primary=False)
                make_button(root, "+", x + 540, y, 56, 50, on_click=(lambda k=key: self._step(k, 1)), primary=False)
            self.settings_values[key] = label(root, "", x + 300, y, scale=0.85, col=theme.ACCENT_DARK, origin=(0.5, 0))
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
    """튜플을 Ursina Vec3로 (look_at 인자)."""
    from ursina import Vec3
    return Vec3(*p)


# ---------------------------------------------------------------------------
# 화면 전환
# ---------------------------------------------------------------------------


class Shell(Entity):
    """메인 화면과 게임 화면을 오가는 관리자. eternal이라 scene.clear()에도 남는다.

    화면 전환은 버튼 콜백 안에서 바로 하지 않고 다음 프레임의 update에서 한다
    (콜백을 부른 Entity를 그 자리에서 지우지 않기 위함).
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
        self._pending: Callable[[], None] | None = None
        self.show_menu()

    def update(self) -> None:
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

    # 메인 화면 -------------------------------------------------------------------
    def show_menu(self, page: str = "help", notice: str | None = None) -> None:
        self._clear()
        self.view = MainMenu(self, start_page=page, notice=notice)

    def back_to_menu(self, page: str = "help", notice: str | None = None) -> None:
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
        page = "online" if self.session is not None and getattr(self.session, "my_id", None) is not None else "help"
        self.back_to_menu(page)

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
