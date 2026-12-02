"""머리 줄의 파티 표시 (S-075). 담당: 클라이언트.

파티에 들어 있으면 메인 화면 오른쪽 위 내 칩과 '친구' 버튼 사이에 파티원 동그라미를 하나 띄우고,
'친구' 버튼은 그만큼 왼쪽으로 민다. 파티장 쪽 동그라미(내가 파티장이면 내 칩의 동그라미)에는 왕관을 얹는다.
파티원 동그라미를 우클릭(또는 클릭)하면 작은 메뉴가 뜬다.

    파티장: 파티장 위임하기 (party_promote) · 파티원 내보내기 (party_kick) · 파티 나가기 (party_leave)
    파티원: 파티 나가기

상태는 SocialState(client/social_model.py)를 읽고, 바뀔 때마다 MainMenu._poll_social이 refresh를 부른다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ursina import Button, Entity, Mesh, destroy, mouse
from ursina.models.procedural.quad import Quad

from client import social_model as sm
from client import theme

if TYPE_CHECKING:
    from client.menu import MainMenu

ICON = 56                # 파티원 동그라미 지름 (px)
GAP = 16                 # 동그라미와 '친구' 버튼 사이 (px)
MENU_W, MENU_ROW = 190, 46


def _ui():
    """client.menu의 그리기 도우미 (menu가 이 모듈을 부르므로 늦게 불러온다)."""
    from client import menu
    return menu


def crown(parent, x_px: float, y_px: float, size_px: float = 24) -> Entity:
    """왕관 하나 (파티장 표시). x_px, y_px는 왕관 가운데. 글꼴에 왕관 글자가 없을 수 있어 도형으로 그린다.

    아래 띠(직사각형) 위에 뾰족한 산 세 개: 꼭짓점 7개로 된 다각형을 삼각형 부채로 채운다.
    """
    ui = _ui()
    # 가로 -0.5~0.5, 세로 -0.5~0.5 안의 왕관 윤곽 (왼쪽 아래부터 시계 반대 방향)
    pts = [(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (0.25, 0.0), (0.0, 0.5), (-0.25, 0.0), (-0.5, 0.5)]
    verts = [(0.0, -0.2, 0)] + [(x, y, 0) for x, y in pts]
    tris = []
    for k in range(1, len(verts)):
        nxt = k + 1 if k + 1 < len(verts) else 1
        tris += [0, k, nxt]
    e = Entity(parent=parent, model=Mesh(vertices=verts, triangles=tris, mode="triangle"),
               position=(ui.ux(x_px), ui.uy(y_px), -0.05), scale=(size_px * ui.PX, size_px * 0.8 * ui.PX),
               color=theme.WARN, double_sided=True)
    return e


class PartyIcon(Button):
    """파티원 동그라미. 우클릭이나 클릭으로 파티 메뉴를 연다. 올려 두면 아래에 닉네임이 뜬다."""

    def __init__(self, header: "PartyHeader", nick: str, x_px: float, y_px: float):
        ui = _ui()
        super().__init__(parent=header, model=Quad(radius=0.5), position=(ui.ux(x_px), ui.uy(y_px), -0.01),
                         scale=((ICON + 8) * ui.PX, (ICON + 8) * ui.PX), color=theme.PANEL,
                         highlight_color=theme.PANEL_SOFT, pressed_color=theme.FIELD_ACTIVE)
        self.header = header
        self.nick = nick
        self.cx_px = x_px                # 가운데 (px), 메뉴 판 자리를 정할 때 쓴다
        self.on_click = lambda: header.open_menu(nick)

    def input(self, key: str) -> None:
        if key == "right mouse down" and self.hovered:
            self.header.open_menu(self.nick)


class PartyHeader(Entity):
    """머리 줄의 파티 묶음: 파티원 동그라미, 왕관, 우클릭 메뉴. MainMenu가 하나 만든다."""

    def __init__(self, menu: "MainMenu"):
        super().__init__(parent=menu.ui)
        self.menu = menu
        self.shell = menu.shell
        self.root = Entity(parent=self)
        self.popup: Entity | None = None
        self.popup_buttons: list = []
        self.hover_label = None
        self.icons: list[PartyIcon] = []

    # 그리기 ----------------------------------------------------------------------
    def refresh(self) -> None:
        """파티 상태에 맞춰 다시 그리고, '친구' 버튼 자리를 옮긴다."""
        ui = _ui()
        menu = self.menu
        st = self.shell.social_state
        me = menu.cfg.nickname
        self.close_menu()
        destroy(self.root)
        self.root = Entity(parent=self)
        self.icons = []
        self.hover_label = None
        W, cw = ui.screen_w_px(), menu.CHIP_W
        mates = [n for n in st.party if n != me] if st.in_party and menu.logged_in else []
        # '친구' 버튼: 파티가 없으면 칩 바로 왼쪽, 있으면 파티원 동그라미만큼 더 왼쪽
        shift = len(mates) * (ICON + 8 + GAP)
        menu.friends_btn.x = ui.ux(W - 48 - cw - 20 - 75 - shift)
        if not mates:
            return
        colors = {p.nickname: p.color for p in st.friends}
        for k, nick in enumerate(mates):
            cx = W - 48 - cw - 20 - (ICON + 8) / 2 - k * (ICON + 8 + GAP)
            icon = PartyIcon(self, nick, cx, 70)
            icon.parent = self.root
            self.icons.append(icon)
            ui.avatar(self.root, cx, 70, ICON, nick, colors.get(nick, 0))
            if nick == st.leader:
                crown(self.root, cx, 70 - ICON / 2 - 6)
        if st.leader == me:
            # 내가 파티장: 내 칩의 동그라미(가운데 W - 48 - cw + 38, 지름 46) 위에 왕관
            crown(self.root, W - 48 - cw + 38, 70 - 23 - 6)
        self.hover_label = ui.label(self.root, "", 0, 112, scale=0.58, col=theme.ACCENT_DARK, origin=(0, 0))
        self.hover_label.z = -0.06

    def update(self) -> None:
        if self.hover_label is None:
            return
        hovered = next((i for i in self.icons if i.hovered), None)
        if hovered is None or self.popup is not None:
            self.hover_label.text = ""
            return
        st = self.shell.social_state
        text = f"{hovered.nick} (파티장)" if hovered.nick == st.leader else hovered.nick
        if self.hover_label.text != text:
            self.hover_label.text = text
            self.hover_label.x = hovered.x

    # 우클릭 메뉴 ------------------------------------------------------------------
    def menu_items(self, nick: str) -> list[tuple[str, str]]:
        """(글, 할 일) 목록. 할 일: promote, kick, leave. 파티장만 위임과 내보내기가 있다."""
        return party_menu_items(self.shell.social_state, self.menu.cfg.nickname, nick)

    def open_menu(self, nick: str) -> None:
        ui = _ui()
        self.close_menu()
        self.shell.audio.play("click")
        icon = next((i for i in self.icons if i.nick == nick), None)
        if icon is None:
            return
        items = self.menu_items(nick)
        root = self.popup = Entity(parent=self, z=-0.2)
        # 메뉴 판: 동그라미 아래, 화면 오른쪽 밖으로 나가지 않게
        x = min(icon.cx_px - MENU_W / 2, ui.screen_w_px() - 16 - MENU_W)
        y = 70 + ICON / 2 + 12
        h = 40 + len(items) * MENU_ROW + 10
        ui.box(root, x, y, MENU_W, h, col=theme.FIELD, accent=True, shadow=True)
        ui.label(root, nick, x + 16, y + 22, scale=0.62, col=theme.TEXT_SUB, fit=MENU_W - 32)
        self.popup_buttons = []
        for k, (text, act) in enumerate(items):
            b = ui.make_button(root, text, x + MENU_W / 2, y + 40 + MENU_ROW / 2 + k * MENU_ROW, MENU_W - 20,
                               MENU_ROW - 8, on_click=(lambda a=act: self.do(a, nick)),
                               primary=False, text_scale=0.66)
            if act == "kick":
                b.text_color = theme.DANGER      # 내보내기는 빨간 글자
            self.popup_buttons.append(b)

    def close_menu(self) -> None:
        if self.popup is not None:
            destroy(self.popup)
            self.popup = None
        self.popup_buttons = []

    def input(self, key: str) -> None:
        # 메뉴 밖을 누르거나 Esc면 메뉴를 닫는다 (메뉴 버튼을 누른 것은 그 버튼이 처리한다)
        if self.popup is None:
            return
        if key == "escape" or (key in ("left mouse down", "right mouse down")
                               and mouse.hovered_entity not in self.popup_buttons
                               and mouse.hovered_entity not in self.icons):
            self.close_menu()

    def do(self, act: str, nick: str) -> None:
        """메뉴 고르기: 호스트에 보내고 메뉴를 닫는다. 결과(새 파티)는 PartyInfo로 돌아온다."""
        from core.protocol import PartyKick, PartyLeave, PartyPromote
        msg = {"promote": PartyPromote(nick), "kick": PartyKick(nick), "leave": PartyLeave()}[act]
        self.close_menu()
        if not self.shell.social_send(msg):
            self.shell.audio.play("error")
            return
        self.shell.audio.play("click")


def party_menu_items(state: sm.SocialState, me: str, nick: str) -> list[tuple[str, str]]:
    """파티원 nick의 우클릭 메뉴 (글, 할 일). 화면 없이 테스트할 수 있게 따로 둔다."""
    if not state.in_party or nick not in state.party or nick == me:
        return []
    items = []
    if state.is_leader(me):
        items += [("파티장 위임하기", "promote"), ("파티원 내보내기", "kick")]
    items.append(("파티 나가기", "leave"))
    return items
