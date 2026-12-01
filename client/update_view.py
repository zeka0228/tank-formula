"""켤 때 뜨는 업데이트 창 (S-070). 담당: 클라이언트.

메인 화면 위에 반투명 막을 깔고 가운데에 판 하나를 띄운다. 막이 클릭을 받아서 뒤의 메뉴는 눌리지 않는다.
상태는 client/updater.UpdateChecker가 다른 스레드에서 바꾸고, 이 창은 매 프레임 그 값을 읽어 다시 칠한다.

    새 버전 있음 ─ [업데이트] → 받는 중 (진행 막대, [취소]) → 설치 프로그램 실행, 게임 끝냄
                └ [나중에]   → 창을 닫고 이번 실행에서는 다시 묻지 않는다
    받기 실패   ─ [다시 시도] [웹에서 받기] [닫기]

게임 화면으로 넘어갈 때 scene.clear()가 지우지 않도록 모든 Entity를 eternal로 만들고, 닫을 때 직접 지운다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ursina import Button, Entity, camera, color, destroy, window

from client import theme, updater
from client.menu import XpBarView, box, label, make_button, screen_w_px

log = logging.getLogger(__name__)

W, H = 760, 330          # 판 크기 (px)


def _eternal(e: Entity) -> None:
    """e와 그 아래 모든 Entity를 eternal로 (scene.clear()는 자식도 하나씩 지우기 때문)."""
    e.eternal = True
    for c in e.children:
        _eternal(c)


def _kill(e: Entity) -> None:
    """eternal Entity를 자식부터 지운다. Ursina destroy()는 eternal을 건너뛰고 자식은 지우지 않으므로
    eternal을 풀고 하나씩 지운다 (Ursina 7과 8 모두)."""
    for c in list(e.children):
        _kill(c)
    e.eternal = False
    destroy(e)


class UpdatePrompt(Entity):
    """업데이트 창. checker.state가 바뀌면 버튼 줄을 다시 만든다."""

    def __init__(self, checker: updater.UpdateChecker, on_quit: Callable[[], None],
                 on_close: Callable[[], None] | None = None, launch: Callable = updater.launch_installer):
        super().__init__(parent=camera.ui, z=-0.5, eternal=True)
        self.checker = checker
        self.on_quit = on_quit           # 설치 프로그램을 띄운 뒤 게임을 끝내는 함수 (Shell.quit)
        self.on_close = on_close
        self.launch = launch
        self._drawn_state = ""
        info = checker.info
        # 화면 전체를 덮는 막: 클릭을 받아 뒤 메뉴로 넘기지 않는다
        Button(parent=self, model="quad", scale=(window.aspect_ratio * 2, 2), z=0.01,
               color=color.rgba32(36, 54, 84, 120), highlight_color=color.rgba32(36, 54, 84, 120),
               pressed_color=color.rgba32(36, 54, 84, 120), pressed_scale=1)
        self.x0 = (screen_w_px() - W) / 2        # 판 왼쪽 (px)
        self.y0 = (900 - H) / 2                   # 판 위 (px)
        x, y = self.x0, self.y0
        box(self, x, y, W, H, col=theme.FIELD, shadow=True, accent=True)   # 불투명 (뒤 메뉴 글자가 비치지 않게)
        tag = info.tag if info else "?"
        label(self, f"새 버전 {tag}이 나왔습니다", x + 40, y + 60, scale=1.3, col=theme.ACCENT_DARK, fit=W - 80)
        label(self, f"지금 버전 v{checker.current} · 업데이트하면 설치 프로그램이 열리고 게임은 닫힙니다",
              x + 40, y + 112, scale=0.72, col=theme.TEXT_SUB, fit=W - 80)
        self.status = label(self, "새 기능과 버그 수정이 들어 있습니다. 먼저 업데이트하는 것을 권합니다",
                            x + 40, y + 160, scale=0.78, col=theme.TEXT, fit=W - 80)
        self.bar = XpBarView(self, x + 40, y + 200, W - 80, 16)
        self.bar.enabled = False
        self.buttons: Entity | None = None
        self._redraw()

    # 그리기 --------------------------------------------------------------------
    def _redraw(self) -> None:
        """상태에 맞는 안내와 버튼 줄."""
        state = self.checker.state
        self._drawn_state = state
        if self.buttons is not None:
            _kill(self.buttons)
        self.buttons = Entity(parent=self)
        bx, by = self.x0 + 40, self.y0 + H - 60
        if state == "available":
            make_button(self.buttons, "업데이트", bx + 130, by, 260, 60, on_click=self.start, text_scale=1.1)
            make_button(self.buttons, "나중에", bx + 400, by, 220, 60, on_click=self.close, primary=False)
        elif state == "downloading":
            self.bar.enabled = True
            make_button(self.buttons, "취소", bx + 110, by, 220, 60, on_click=self.cancel, primary=False)
        elif state == "error":
            self.bar.enabled = False
            self.status.text = self.checker.error
            self.status.color = theme.DANGER
            make_button(self.buttons, "다시 시도", bx + 110, by, 220, 60, on_click=self.start)
            make_button(self.buttons, "웹에서 받기", bx + 350, by, 220, 60, on_click=self.open_page, primary=False)
            make_button(self.buttons, "닫기", bx + 560, by, 160, 60, on_click=self.close, primary=False)
        elif state == "ready":
            self.status.text = "설치 프로그램을 여는 중…"
        _eternal(self)

    def update(self) -> None:
        state = self.checker.state
        if state == "downloading":
            self.status.text = self.checker.progress_text()
            self.bar.set_ratio(self.checker.ratio())
        if state != self._drawn_state:
            self._redraw()
            if state == "ready":
                self._install()

    # 버튼 ----------------------------------------------------------------------
    def start(self) -> None:
        self.status.color = theme.TEXT
        self.checker.start_download()

    def cancel(self) -> None:
        self.checker.cancel.set()        # 받는 스레드가 다음 조각에서 멈추고 state가 error가 된다

    def open_page(self) -> None:
        updater.open_page(self.checker.info.page if self.checker.info else "")

    def _install(self) -> None:
        """다 받았으면 설치 프로그램을 띄우고 게임을 끝낸다. 띄우지 못하면 오류 상태로."""
        try:
            self.launch(self.checker.path)
        except OSError as e:
            log.exception("설치 프로그램 실행 실패")
            self.checker.error = f"설치 프로그램을 열지 못했습니다: {e}"
            self.checker.state = "error"
            return
        self.on_quit()

    def close(self) -> None:
        """나중에 / 닫기: 창을 지운다. 이번 실행에서는 다시 띄우지 않는다."""
        self.checker.state = "dismissed"
        if self.on_close:
            self.on_close()
        _kill(self)
