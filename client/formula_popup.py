"""수식 패널 위에 뜨는 퀵슬롯 목록과 이전 기록 목록 (06 렌더링과 UI · 이전 기록과 퀵슬롯, S-049).

- 줄 하나가 통째로 버튼이다. 누르면 그 식을 입력칸에 불러오고 목록을 닫는다.
- 숫자 키 1~8로도 고를 수 있다 (퀵슬롯은 1~7, 이전 기록은 지금 쪽의 1~8번째 줄).
- 이전 기록은 한 쪽에 8줄씩, 아래 ◀ ▶로 쪽을 넘긴다 (마우스 휠은 카메라 거리에 쓰여서 쓰지 않는다).
데이터와 글은 client.formula_book에 있고, 이 파일은 그리기만 한다.
"""

from __future__ import annotations

from typing import Callable

from ursina import Button, Entity, Text, camera, destroy, window
from ursina.models.procedural.quad import Quad

from client import formula_book as fb
from client import textfit, theme

PX = theme.PX
WIDTH = 780               # 목록 판 너비 (px)
ROW_H = 52                # 줄 높이
ROW_GAP = 6
HISTORY_PER_PAGE = 8
BOTTOM = 680              # 목록 판 아래 끝 (수식 패널 바로 위, px)
TITLES = {"quick": "퀵슬롯", "history": "이전 기록"}


def ux(px: float) -> float:
    """1600 × 900 기준 왼쪽에서 px 떨어진 UI x 좌표."""
    return -window.aspect_ratio / 2 + px * PX


def uy(px: float) -> float:
    """위에서 px 떨어진 UI y 좌표."""
    return 0.5 - px * PX


def rows_on_page(kind: str, n_items: int, page: int) -> list[int]:
    """지금 쪽에 보일 항목 인덱스. 퀵슬롯은 늘 7칸 전부."""
    if kind == "quick":
        return list(range(fb.SLOT_COUNT))
    _, lo, hi = fb.page_slice(n_items, page, HISTORY_PER_PAGE)
    return list(range(lo, hi))


class FormulaListPopup(Entity):
    """퀵슬롯 또는 이전 기록 목록. on_pick(SavedShot, 이름)을 부모(FormulaPanel)가 채운다."""

    def __init__(self, kind: str, items: list, on_pick: Callable[[fb.SavedShot, str], None],
                 on_close: Callable[[], None], page: int = 0, on_clear: Callable[[], None] | None = None):
        super().__init__(parent=camera.ui, z=-0.2)
        self.kind = kind
        self.items = items                    # 퀵슬롯: 7칸 (None은 빈 칸), 이전 기록: 최근 것부터
        self.on_pick = on_pick
        self.on_close = on_close
        self.on_clear = on_clear
        self.page = page
        self.visible: list[int] = []          # 숫자 키 n → self.visible[n-1] 항목
        self._build()

    # 그리기 ------------------------------------------------------------------
    def _build(self) -> None:
        for c in list(self.children):
            destroy(c)
        # 오른쪽 끝을 비용 막대 왼쪽에 맞춘다. 오른쪽 위 미니맵과 겹치지 않고, 퀵슬롯·이전 기록 버튼 바로 위에 뜬다
        right = window.aspect_ratio * 900 - 16 - 355
        left = right - WIDTH
        self.visible = rows_on_page(self.kind, len(self.items), self.page)
        n_rows = fb.SLOT_COUNT if self.kind == "quick" else HISTORY_PER_PAGE
        pager = self.kind == "history"
        height = 60 + n_rows * (ROW_H + ROW_GAP) + (50 if pager else 10)
        top = BOTTOM - height
        theme.panel(self, (ux(left), uy(top)), (WIDTH * PX, height * PX), shadow=True)

        title = TITLES[self.kind]
        if self.kind == "history":
            title += f" · 최근 {len(self.items)}개" if self.items else ""
        self._text(title, left + 24, top + 32, 0.95)
        keys = "1~7" if self.kind == "quick" else "1~8"
        self._text(f"눌러서 불러오기 · 숫자 {keys} · Esc 닫기", left + 24 + (110 if self.kind == "quick" else 260),
                   top + 34, 0.58, theme.TEXT_SUB)
        close = self._button("닫기", right - 60, top + 32, 84, 36, self.on_close, soft=True)
        close.text_entity.scale *= 0.75

        y = top + 60
        if self.kind == "history" and not self.items:
            self._text("아직 쏜 식이 없습니다. 발사하면 여기에 쌓입니다.", left + 24, y + 30, 0.7, theme.TEXT_SUB)
        for n, idx in enumerate(self.visible, start=1):
            self._row(n, idx, left + 14, y + (n - 1) * (ROW_H + ROW_GAP), WIDTH - 28)
        if pager:
            py = top + height - 30
            pages = fb.page_count(len(self.items), HISTORY_PER_PAGE)
            self._text(f"{self.page + 1} / {pages}", left + WIDTH / 2, py, 0.7, theme.ACCENT_DARK, origin=(0, 0))
            prev_b = self._button("◀", left + WIDTH / 2 - 80, py, 56, 34, lambda: self.turn(-1), soft=True)
            next_b = self._button("▶", left + WIDTH / 2 + 80, py, 56, 34, lambda: self.turn(1), soft=True)
            prev_b.disabled = self.page <= 0
            next_b.disabled = self.page >= pages - 1
            if self.items and self.on_clear is not None:
                clear = self._button("기록 지우기", right - 90, py, 140, 34, self.on_clear, soft=True)
                clear.text_entity.scale *= 0.7

    def _row(self, n: int, idx: int, x: float, y: float, w: float) -> None:
        """줄 하나: 왼쪽 번호, 식, 아래 작은 글 (레벨·결과·시각 또는 빈 칸 안내)."""
        shot = self.items[idx] if idx < len(self.items) else None
        empty = shot is None
        b = Button(parent=self, model=Quad(radius=0.25, aspect=w / ROW_H), position=(ux(x + w / 2), uy(y + ROW_H / 2), -0.01),
                   scale=(w * PX, ROW_H * PX), color=theme.FIELD_LOCKED if empty else theme.PANEL_SOFT,
                   highlight_color=theme.FIELD_LOCKED if empty else theme.FIELD_ACTIVE, pressed_color=theme.FIELD_ACTIVE)
        if not empty:
            b.on_click = (lambda s=shot, k=n: self.pick(k))
        self._text(str(n), x + 22, y + ROW_H / 2, 0.85, theme.ACCENT_DARK if not empty else theme.TEXT_SUB,
                   origin=(0, 0))
        if empty:
            self._text("비어 있음 · 메인 화면의 '퀵슬롯 등록'에서 채웁니다", x + 48, y + ROW_H / 2, 0.64, theme.TEXT_SUB)
            return
        line = self._text(fb.formula_line(shot, 70), x + 48, y + 17, 0.66, theme.CANON)
        textfit.fit_text(line, (w - 60) * PX, min_ratio=0.85)   # 줄 판 오른쪽 끝을 넘지 않게 (B-021)
        sub = fb.history_meta(shot) if self.kind == "history" else f"퀵슬롯 {n}"
        self._text(sub, x + 48, y + 38, 0.54, theme.TEXT_SUB)

    def _text(self, text: str, x: float, y: float, scale: float, col=None, origin=(-0.5, 0)) -> Text:
        # 식에 '<'가 있을 수 있어 색 태그로 읽지 않게 한다
        return Text(text, parent=self, position=(ux(x), uy(y), -0.03), origin=origin, scale=scale,
                    color=col if col is not None else theme.TEXT, use_tags=False)

    def _button(self, text: str, x: float, y: float, w: float, h: float, on_click, soft: bool = False) -> Button:
        b = Button(text=text, parent=self, position=(ux(x), uy(y), -0.03), scale=(w * PX, h * PX),
                   color=theme.BUTTON_SOFT if soft else theme.ACCENT, model=Quad(radius=0.3, aspect=w / h))
        b.text_color = theme.ACCENT_DARK if soft else theme.TEXT_ON_ACCENT
        b.on_click = on_click
        return b

    # 동작 --------------------------------------------------------------------
    def pick(self, n: int) -> bool:
        """화면의 n번째 줄(1부터)을 고른다. 빈 칸이거나 없는 줄이면 False."""
        if not 1 <= n <= len(self.visible):
            return False
        idx = self.visible[n - 1]
        shot = self.items[idx] if idx < len(self.items) else None
        if shot is None:
            return False
        name = f"퀵슬롯 {n}" if self.kind == "quick" else "이전 기록"
        self.on_pick(shot, name)
        return True

    def turn(self, d: int) -> None:
        """이전 기록 쪽 넘기기."""
        page, _, _ = fb.page_slice(len(self.items), self.page + d, HISTORY_PER_PAGE)
        if page != self.page:
            self.page = page
            self._build()
