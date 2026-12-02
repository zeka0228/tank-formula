"""친구 창과 초대 알림 (19 친구와 초대, S-071).

친구 창은 화면(page)이 아니라 메인 화면 위에 뜨는 창이다. 그래서 커스텀 방에서 기다리는 중에도(매칭 화면을
떠나면 방에서 나가게 된다) 창을 열어 친구를 초대할 수 있다. 머리 줄의 '친구' 버튼이나 F키로 연다.

탭 세 개
- 친구 목록: 내 파티, 받은 요청(수락/거절), 친구(접속 상태, 파티 초대, 친선전 초대, 프로필, 삭제), 보낸 요청(취소)
- 플레이어 검색: 닉네임 일부로 찾고, 프로필 보기와 친구 추가
- 프로필: 고른 사람의 레벨, MMR, 전적, 자주 쓴 함수, 최근 대전 (history_request로 받는다)

초대 알림(InviteBanner)은 친구 창과 따로, 어느 메뉴 화면에서든 위쪽 가운데에 뜬다.
상태는 Shell.social_state(client/social_model.SocialState)에서 읽고, 요청은 Shell.social_send로 보낸다.
"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Callable

from ursina import Button, Entity, InputField, camera, color, destroy, window
from ursina.models.procedural.quad import Quad

from client import menu_model as mm
from client import social_model as sm
from client import textfit, theme
from core.protocol import (
    FriendRemove, FriendReply, FriendRequest, InviteSend, PartyLeave, PlayerSearch, SocialPlayer,
)

if TYPE_CHECKING:
    from client.menu import MainMenu

PX = theme.PX
PANEL_W = 860            # 친구 창 너비 (px)
PANEL_H = 730            # 친구 창 높이 (px)
ROW_H = 58               # 목록 한 줄 높이 (px)
ROW_GAP = 6
NICK_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"


def _ui():
    """client.menu의 그리기 도우미 (menu가 이 모듈을 부르므로 순환 import를 피해 늦게 불러온다)."""
    from client import menu
    return menu


class FriendsWindow(Entity):
    """메인 화면 위의 친구 창."""

    def __init__(self, menu: "MainMenu", tab: str = "friends"):
        super().__init__(parent=menu.ui, z=-0.4)
        self.menu = menu
        self.shell = menu.shell
        self.tab = tab
        self.page = 0                       # 목록이 길 때 몇 번째 쪽인지
        self.query = ""                     # 검색칸 글 (탭을 바꿔도 남긴다)
        self.viewed: str = ""               # 프로필 탭에서 보는 닉네임
        self.viewed_history = None          # 받은 protocol.History
        self.viewed_status = ""             # "불러오는 중…", 실패 이유
        self._fetch_result = None           # 스레드가 넣는 ("ok", History) 또는 ("err", 이유)
        self.field: InputField | None = None
        self._seen = -1
        ui = _ui()
        W = ui.screen_w_px()
        self.x0, self.y0 = W - 48 - PANEL_W, 150
        # 창 밖을 누르면 닫는다. 뒤의 버튼이 눌리지 않게 화면 전체를 덮는 반투명 판
        dim = theme.rgb(36, 54, 84, 70)
        back = Button(parent=self, model="quad", position=(0, 0, 0.01), scale=(4, 2), color=dim,
                      highlight_color=dim, pressed_color=dim)
        back.on_click = self.close
        # 뒤 화면 글자가 비치지 않게 불투명한 바탕 (theme.PANEL은 살짝 투명하다)
        ui.box(self, self.x0, self.y0, PANEL_W, PANEL_H, col=theme.rgb(255, 255, 255), accent=True, shadow=True)
        # 판 위를 누르면 닫히지 않게 판 크기의 버튼을 판 뒤에 깐다 (아무 일도 하지 않음).
        # 판 앞에 두면 투명해도 깊이 값이 판 안의 상자들을 가린다
        Button(parent=self, model=Quad(radius=0.03, aspect=PANEL_W / PANEL_H),
               position=(ui.ux(self.x0 + PANEL_W / 2), ui.uy(self.y0 + PANEL_H / 2), 0.005),
               scale=(PANEL_W * PX, PANEL_H * PX), color=color.clear, highlight_color=color.clear,
               pressed_color=color.clear)
        ui.label(self, "친구", self.x0 + 28, self.y0 + 40, scale=1.4)
        ui.make_button(self, "닫기 (Esc)", self.x0 + PANEL_W - 28 - 70, self.y0 + 40, 140, 44, on_click=self.close,
                       primary=False, text_scale=0.75)
        self.tab_root = Entity(parent=self)
        self.body = Entity(parent=self, z=-0.004)   # 본문 상자가 창 바탕보다 앞에 그려지게
        self.notice = ui.label(self, "", self.x0 + 28, self.y0 + PANEL_H - 26, scale=0.62, col=theme.TEXT_SUB,
                               fit=PANEL_W - 56)
        self.open_tab(tab, sound=False)

    # 열고 닫기 ------------------------------------------------------------------
    def close(self) -> None:
        self.menu.close_friends()

    def open_tab(self, tab: str, sound: bool = True) -> None:
        """탭을 바꾼다 (탭 단추와 검색칸을 새로 만든다)."""
        ui = _ui()
        if self.field is not None:
            self.query = self.field.text
        self.tab = tab
        self.page = 0
        destroy(self.tab_root)
        self.tab_root = Entity(parent=self)
        self.field = None
        tabs = [("friends", "친구 목록"), ("search", "플레이어 검색")]
        if self.viewed:
            tabs.append(("profile", "프로필"))
        for i, (key, name) in enumerate(tabs):
            b = ui.make_button(self.tab_root, name, self.x0 + 28 + 95 + i * 200, self.y0 + 96, 190, 46,
                               on_click=(lambda k=key: self.open_tab(k)), primary=key == tab, text_scale=0.75)
            if key != tab:
                b.text_color = theme.ACCENT_DARK
        if tab == "search":
            x = self.x0 + 28
            fw = PANEL_W - 56 - 150
            Entity(parent=self.tab_root, model=Quad(radius=0.25, aspect=(fw + 4) / 48),
                   position=(ui.ux(x + fw / 2), ui.uy(self.y0 + 160), -0.015), scale=((fw + 4) * PX, 48 * PX),
                   color=theme.LAVENDER)
            f = InputField(parent=self.tab_root, default_value=self.query, character_limit=16, max_lines=1,
                           position=(ui.ux(x + fw / 2), ui.uy(self.y0 + 160)), scale=(fw * PX, 44 * PX),
                           color=theme.FIELD, z=-0.02)
            f.text_field.text_entity.color = theme.TEXT
            f.text_field.cursor.color = theme.ACCENT
            f.limit_content_to = NICK_CHARS
            f.submit_on = ["enter"]
            f.on_submit = self.search
            textfit.clip_field(f)
            f.active = True
            self.field = f
            ui.make_button(self.tab_root, "검색", x + fw + 16 + 60, self.y0 + 160, 120, 46, on_click=self.search,
                           text_scale=0.8)
        if sound:
            self.shell.audio.play("click")
        self._seen = -1
        self.refresh()

    # 매 프레임 --------------------------------------------------------------------
    def update(self) -> None:
        if self.field is not None:
            self.field.color = theme.FIELD_ACTIVE if self.field.active else theme.FIELD
            self.field.text_field.text_entity.color = theme.TEXT
            textfit.follow_cursor(self.field)
        if self._fetch_result is not None:
            kind, value = self._fetch_result
            self._fetch_result = None
            if kind == "ok" and value.nickname == self.viewed:
                self.viewed_history = value
                self.viewed_status = "" if value.found else "없는 플레이어입니다"
            elif kind == "err":
                self.viewed_status = f"불러오지 못했습니다 ({value})"
            self._seen = -1
        if self._seen != self.shell.social_state.version:
            self.refresh()

    def input(self, key: str) -> None:
        if key == "escape":
            self.close()

    # 그리기 ----------------------------------------------------------------------
    def refresh(self) -> None:
        """본문을 다시 그린다 (친구 목록이나 검색 결과가 바뀌었을 때)."""
        st = self.shell.social_state
        self._seen = st.version
        destroy(self.body)
        self.body = Entity(parent=self, z=-0.004)   # 본문 상자가 창 바탕보다 앞에 그려지게
        if self.tab == "search":
            self._draw_search(self.body)
        elif self.tab == "profile":
            self._draw_profile(self.body)
        else:
            self._draw_friends(self.body)
        if not st.connected:
            self.notice.text = "친구 서버에 연결하는 중… (로그인한 계정만 쓸 수 있습니다)"
            self.notice.color = theme.TEXT_SUB
        elif st.notice is not None:
            self.notice.text = st.notice.text
            self.notice.color = theme.OK if st.notice.ok else theme.DANGER
        else:
            self.notice.text = f"접속한 친구 {st.online_count()}명"
            self.notice.color = theme.TEXT_SUB

    def _row(self, root, y: float, p: SocialPlayer, sub: str, buttons: list[tuple[str, Callable | None]],
             sub_col=None) -> None:
        """목록 한 줄: 동그라미, 닉네임, 작은 글 한 줄, 오른쪽 버튼들 (on_click이 None이면 회색 글자 버튼)."""
        ui = _ui()
        x, w = self.x0 + 28, PANEL_W - 56
        ui.box(root, x, y, w, ROW_H, col=theme.PANEL_SOFT)
        ui.avatar(root, x + 30, y + ROW_H / 2, 38, p.nickname, p.color)
        bw, gap = 104, 8
        right = x + w - 12
        name_w = w - 60 - len(buttons) * (bw + gap) - 16
        ui.label(root, p.nickname, x + 58, y + 19, scale=0.74, fit=name_w)
        ui.label(root, sub, x + 58, y + 41, scale=0.55, col=sub_col if sub_col is not None else theme.TEXT_SUB,
                 fit=name_w)
        for k, (text, fn) in enumerate(reversed(buttons)):
            cx = right - bw / 2 - k * (bw + gap)
            b = ui.make_button(root, text, cx, y + ROW_H / 2, bw, 40, on_click=fn, primary=False, text_scale=0.62)
            if fn is None:
                b.text_color = theme.TEXT_SUB
                b.color = theme.FIELD_LOCKED

    @staticmethod
    def _sub(p: SocialPlayer, extra: str = "") -> str:
        bits = [mm.level_title(p.level), f"MMR {p.mmr}"]
        if extra:
            bits.append(extra)
        if p.intro:
            bits.append(p.intro)
        return " · ".join(bits)

    def _pager(self, root, total: int, per: int, y: float) -> list[int]:
        """쪽 넘기기. 이 쪽에 보일 번호 목록을 돌려준다."""
        ui = _ui()
        pages = max(1, (total + per - 1) // per)
        self.page = min(self.page, pages - 1)
        if pages > 1:
            x = self.x0 + PANEL_W - 28
            ui.label(root, f"{self.page + 1} / {pages}", x - 170, y, scale=0.6, col=theme.TEXT_SUB, origin=(0, 0))
            ui.make_button(root, "이전", x - 250, y, 80, 36, on_click=lambda: self._turn(-1), primary=False,
                           text_scale=0.6)
            ui.make_button(root, "다음", x - 40, y, 80, 36, on_click=lambda: self._turn(1), primary=False,
                           text_scale=0.6)
        return list(range(self.page * per, min(total, (self.page + 1) * per)))

    def _turn(self, d: int) -> None:
        self.page = max(0, self.page + d)
        self.shell.audio.play("click")
        self.refresh()

    def _draw_friends(self, root) -> None:
        ui = _ui()
        st = self.shell.social_state
        me = self.menu.cfg.nickname
        x = self.x0 + 28
        block = sm.party_invite_block(self.menu.cfg.match_mode)   # 2대2 팀전이 아니면 파티 초대를 막는다
        # 내 파티
        y = self.y0 + 136
        ui.box(root, x, y, PANEL_W - 56, 96, col=theme.SKY_SOFT)
        ui.label(root, "내 파티", x + 20, y + 26, scale=0.75)
        if st.in_party:
            names = "  ".join(f"{n}{' (파티장)' if n == st.leader else ''}" for n in st.party)
            ui.label(root, names, x + 20, y + 62, scale=0.66, col=theme.ACCENT_DARK, fit=PANEL_W - 56 - 360)
            ui.make_button(root, "파티 나가기", x + PANEL_W - 56 - 80, y + 48, 140, 44, on_click=self.leave_party,
                           primary=False, text_scale=0.7)
            if st.is_leader(me):
                ui.make_button(root, "2대2 매칭 시작", x + PANEL_W - 56 - 250, y + 48, 180, 44,
                               on_click=self.menu.party_match, text_scale=0.7)
            else:
                ui.label(root, "파티장이 매칭을 시작하면 함께 들어갑니다", x + 120, y + 26, scale=0.55,
                         col=theme.TEXT_SUB)
        elif block:
            # 2대2 팀전이 아니면 파티 초대 버튼이 회색이다. 왜 못 누르는지 여기에 적는다 (S-073)
            ui.label(root, f"파티 없음 · {block}", x + 20, y + 62, scale=0.58, col=theme.PINK, fit=PANEL_W - 56 - 40)
        else:
            ui.label(root, "파티 없음 · 친구 줄의 '파티 초대'로 같은 팀이 되어 2대2 공개 매칭에 함께 들어갑니다",
                     x + 20, y + 62, scale=0.58, col=theme.TEXT_SUB, fit=PANEL_W - 56 - 40)
        # 받은 요청 → 친구 → 보낸 요청 (SocialState.friends가 이미 이 순서)
        rows = list(st.friends)
        top = y + 96 + 14
        per = 7
        idx = self._pager(root, len(rows), per, top + per * (ROW_H + ROW_GAP) + 18)
        if not rows:
            ui.label(root, "아직 친구가 없습니다. '플레이어 검색'에서 닉네임으로 찾아 친구를 추가해 보세요.",
                     x + 4, top + 30, scale=0.66, col=theme.TEXT_SUB)
        in_party = set(st.party)
        for n, i in enumerate(idx):
            p = rows[i]
            ry = top + n * (ROW_H + ROW_GAP)
            nick = p.nickname
            prof = (lambda q=nick: self.view_profile(q))
            if p.relation == "received":
                self._row(root, ry, p, self._sub(p, "친구 요청을 보냈습니다"), [
                    ("프로필", prof), ("수락", lambda q=nick: self.reply(q, True)),
                    ("거절", lambda q=nick: self.reply(q, False))], sub_col=theme.PINK)
            elif p.relation == "sent":
                self._row(root, ry, p, self._sub(p, "요청 보냄 · 답을 기다리는 중"), [
                    ("프로필", prof), ("요청 취소", lambda q=nick: self.remove(q))])
            else:
                online = p.status == "online"
                # 파티 초대는 접속 중인 친구에게, 2대2 팀전을 골랐을 때만 (그 밖에는 회색 버튼, S-073)
                party_btn = ("같은 파티", None) if nick in in_party else \
                    ("파티 초대", (lambda q=nick: self.invite_party(q)) if online and not block else None)
                room_ok = p.status in ("online",)
                self._row(root, ry, p, self._sub(p, sm.status_text(p)), [
                    party_btn, ("친선전 초대", (lambda q=nick: self.menu.invite_room(q)) if room_ok else None),
                    ("프로필", prof), ("삭제", lambda q=nick: self.remove(q))],
                    sub_col=getattr(theme, sm.STATUS_TONE.get(p.status, "TEXT_SUB")))

    def _draw_search(self, root) -> None:
        ui = _ui()
        st = self.shell.social_state
        x = self.x0 + 28
        top = self.y0 + 200
        res = st.search
        if res is None:
            ui.label(root, "닉네임 일부를 적고 Enter (대소문자 구분 없음, 가입한 계정만 나옵니다)", x + 4, top + 20,
                     scale=0.62, col=theme.TEXT_SUB)
            return
        if not res.players:
            ui.label(root, f"'{res.query}'인 플레이어가 없습니다", x + 4, top + 20, scale=0.66, col=theme.TEXT_SUB)
            return
        per = 7
        idx = self._pager(root, len(res.players), per, top + per * (ROW_H + ROW_GAP) + 18)
        for n, i in enumerate(idx):
            p = res.players[i]
            text, act = sm.action_for(p)
            nick = p.nickname
            fn = {"request": lambda q=nick: self.request(q), "accept": lambda q=nick: self.reply(q, True),
                  "cancel": lambda q=nick: self.remove(q)}.get(act)
            extra = sm.status_text(p) if p.relation == "friend" else ""
            self._row(root, top + n * (ROW_H + ROW_GAP), p, self._sub(p, extra),
                      [("프로필", lambda q=nick: self.view_profile(q)), (text, fn)])

    def _draw_profile(self, root) -> None:
        """고른 사람의 프로필 (내 프로필 화면을 줄인 모양)."""
        ui = _ui()
        x = self.x0 + 28
        w = PANEL_W - 56
        h = self.viewed_history
        top = self.y0 + 136
        if h is None or not h.found:
            ui.label(root, self.viewed_status or "불러오는 중…", x + 4, top + 30, scale=0.7, col=theme.TEXT_SUB)
            return
        ui.box(root, x, top, w, 120, col=theme.PANEL_SOFT)
        ui.avatar(root, x + 50, top + 60, 64, h.nickname, h.color)
        ui.label(root, h.nickname, x + 96, top + 36, scale=1.05, fit=w - 96 - 200)
        ui.label(root, h.intro or "소개 없음", x + 96, top + 74, scale=0.6, col=theme.TEXT_SUB, fit=w - 96 - 200)
        ui.label(root, mm.level_title(h.level), x + w - 20, top + 36, scale=0.9, col=theme.ACCENT_DARK, origin=(0.5, 0))
        ui.label(root, mm.xp_text(h.xp), x + w - 20, top + 74, scale=0.6, col=theme.TEXT_SUB, origin=(0.5, 0))
        rel = self._relation_of(h.nickname)
        text, act = sm.action_for(SocialPlayer(h.nickname, 1, 0, 0, "", rel))
        fn = {"request": lambda: self.request(h.nickname), "accept": lambda: self.reply(h.nickname, True),
              "cancel": lambda: self.remove(h.nickname)}.get(act)
        if text:
            b = ui.make_button(root, text, x + w - 20 - 70, top + 104, 140, 34, on_click=fn, primary=fn is not None,
                               text_scale=0.6)
            if fn is None:
                b.text_color = theme.TEXT_SUB
                b.color = theme.FIELD_LOCKED
        # 숫자 칸 6개 (3 × 2)
        tints = (theme.SKY_SOFT, theme.MINT_SOFT, theme.CREAM_SOFT, theme.LAVENDER_SOFT, theme.PINK_SOFT,
                 theme.SKY_SOFT)
        cw = (w - 2 * 12) / 3
        for i, (name, value) in enumerate(mm.profile_stats(h)):
            r, c = divmod(i, 3)
            bx, by = x + c * (cw + 12), top + 136 + r * 82
            ui.box(root, bx, by, cw, 72, col=tints[i])
            ui.label(root, name, bx + 14, by + 22, scale=0.58, col=theme.TEXT_SUB)
            ui.label(root, value, bx + 14, by + 50, scale=0.8, fit=cw - 24)
        funcs = ", ".join(f"{f.name} {f.count}발" for f in h.top_funcs[:5]) or "아직 없음"
        ui.label(root, f"자주 쓴 함수  {funcs}", x + 4, top + 318, scale=0.62, col=theme.CANON, fit=w - 8)
        ui.label(root, "최근 대전", x + 4, top + 352, scale=0.7)
        for i, m in enumerate(h.matches[:4]):
            self.menu._history_row(root, x, top + 372 + i * 50, w, mm.match_row(m), compact=True)
        if not h.matches:
            ui.label(root, "아직 대전 기록이 없습니다", x + 4, top + 392, scale=0.62, col=theme.TEXT_SUB)

    def _relation_of(self, nick: str) -> str:
        if nick == self.menu.cfg.nickname:
            return "me"
        for p in self.shell.social_state.friends:
            if p.nickname == nick:
                return p.relation
        return ""

    # 동작 ------------------------------------------------------------------------
    def _send(self, msg) -> None:
        if not self.shell.social_send(msg):
            self.notice.text = "친구 서버에 연결되어 있지 않습니다. 잠시 뒤 다시 해 주세요"
            self.notice.color = theme.DANGER
            self.shell.audio.play("error")
            return
        self.shell.audio.play("click")

    def search(self) -> None:
        q = (self.field.text if self.field is not None else self.query).strip()
        self.query = q
        if not q:
            return
        self.page = 0
        self._send(PlayerSearch(q))

    def request(self, nick: str) -> None:
        self._send(FriendRequest(nick))

    def reply(self, nick: str, accept: bool) -> None:
        self._send(FriendReply(nick, accept))

    def remove(self, nick: str) -> None:
        self._send(FriendRemove(nick))

    def invite_party(self, nick: str) -> None:
        # 회색 버튼은 on_click이 없지만, 다른 길로 불려도 2대2 팀전이 아니면 보내지 않고 이유를 알린다 (S-073)
        block = sm.party_invite_block(self.menu.cfg.match_mode)
        if block:
            self.shell.social_state.apply_notice(block, False)
            self.shell.audio.play("error")
            return
        self._send(InviteSend(nick, "party"))

    def leave_party(self) -> None:
        self._send(PartyLeave())

    def view_profile(self, nick: str) -> None:
        """그 사람의 프로필을 받아 프로필 탭에 보여 준다 (history_request, 별도 스레드)."""
        from net.client import fetch_history
        self.viewed = nick
        self.viewed_history = None
        self.viewed_status = "불러오는 중…"
        cfg = self.menu.cfg
        host, port = cfg.host, cfg.port

        def work():
            try:
                self._fetch_result = ("ok", asyncio.run(fetch_history(host, port, nick, limit=4, timeout=5.0)))
            except Exception as exc:    # 접속 실패, 시간 초과, 조회가 너무 잦음
                self._fetch_result = ("err", str(exc) or type(exc).__name__)

        threading.Thread(target=work, daemon=True).start()
        self.open_tab("profile")


class InviteBanner(Entity):
    """받은 초대 알림: 위쪽 가운데의 작은 판 (수락 / 거절). 초대가 여럿이면 먼저 온 것부터."""

    def __init__(self, menu: "MainMenu"):
        super().__init__(parent=menu.ui, z=-0.6)
        self.menu = menu
        self.shell = menu.shell
        self.root = Entity(parent=self)
        self._seen = -1

    def update(self) -> None:
        st = self.shell.social_state
        if self._seen == st.version:
            return
        self._seen = st.version
        destroy(self.root)
        self.root = Entity(parent=self)
        if not st.invites:
            return
        ui = _ui()
        inv = st.invites[0][0]
        W = ui.screen_w_px()
        w, h = 760, 70
        x, y = (W - w) / 2, 8
        ui.box(self.root, x, y, w, h, col=theme.CREAM_SOFT, accent=True, shadow=True)
        more = f"  (+{len(st.invites) - 1})" if len(st.invites) > 1 else ""
        ui.label(self.root, sm.invite_text(inv) + more, x + 20, y + h / 2, scale=0.62, fit=w - 20 - 240)
        ui.make_button(self.root, "수락", x + w - 170, y + h / 2, 100, 44,
                       on_click=lambda: self.menu.answer_invite(inv.id, True), text_scale=0.72)
        ui.make_button(self.root, "거절", x + w - 60, y + h / 2, 100, 44,
                       on_click=lambda: self.menu.answer_invite(inv.id, False), primary=False, text_scale=0.72)


class GameInviteBanner(Entity):
    """오프라인 대전과 AI 대전 중에 받은 초대 알림 (S-074). 위쪽 가운데에 메인 화면과 같은 모양으로 뜬다.

    대전 중에는 메인 화면(InviteBanner)이 없으므로 Shell이 게임 화면 위에 이것을 따로 띄운다.
    수락을 누르면 바로 나가지 않고 "지금 대전에서 나갑니다" 확인 창을 먼저 띄운다.
    확인 → Shell.accept_game_invite (판을 끝내고 메인 화면에서 초대를 따라간다), 취소 → 하던 대전을 계속.
    온라인 판은 호스트가 "대전 중"으로 보고 초대를 막으므로 여기 오지 않는다.
    """

    def __init__(self, shell):
        super().__init__(parent=camera.ui, z=-0.7)
        self.shell = shell
        self.root = Entity(parent=self)
        self.confirm: Entity | None = None      # 나가기 확인 창 (열려 있으면)
        self.confirm_id: int | None = None      # 확인 창이 묻고 있는 초대 번호
        self._seen = -1

    def update(self) -> None:
        st = self.shell.social_state
        if self._seen == st.version:
            return
        self._seen = st.version
        # 확인 창을 띄운 사이에 초대가 만료(60초)되었으면 창을 닫는다
        if self.confirm_id is not None and all(i.id != self.confirm_id for i, _ in st.invites):
            self.close_confirm()
        destroy(self.root)
        self.root = Entity(parent=self)
        if not st.invites:
            return
        ui = _ui()
        inv = st.invites[0][0]
        W = ui.screen_w_px()
        w, h = 760, 70
        x, y = (W - w) / 2, 8
        ui.box(self.root, x, y, w, h, col=theme.CREAM_SOFT, accent=True, shadow=True)
        more = f"  (+{len(st.invites) - 1})" if len(st.invites) > 1 else ""
        ui.label(self.root, sm.invite_text(inv) + more, x + 20, y + h / 2, scale=0.62, fit=w - 20 - 240)
        ui.make_button(self.root, "수락", x + w - 170, y + h / 2, 100, 44,
                       on_click=lambda: self.ask_leave(inv.id), text_scale=0.72)
        ui.make_button(self.root, "거절", x + w - 60, y + h / 2, 100, 44,
                       on_click=lambda: self.decline(inv.id), primary=False, text_scale=0.72)

    def ask_leave(self, invite_id: int) -> None:
        """수락을 눌렀다: 나가기 확인 창을 띄운다 (뒤의 게임 화면은 막이 클릭을 받아 눌리지 않는다)."""
        self.close_confirm()
        inv = next((i for i, _ in self.shell.social_state.invites if i.id == invite_id), None)
        if inv is None:
            return
        self.shell.audio.play("click")
        ui = _ui()
        self.confirm_id = invite_id
        root = self.confirm = Entity(parent=self, z=-0.05)
        Button(parent=root, model="quad", scale=(window.aspect_ratio * 2, 2), z=0.01,
               color=color.rgba32(36, 54, 84, 120), highlight_color=color.rgba32(36, 54, 84, 120),
               pressed_color=color.rgba32(36, 54, 84, 120), pressed_scale=1)
        w, h = 700, 260
        x, y = (ui.screen_w_px() - w) / 2, (900 - h) / 2
        ui.box(root, x, y, w, h, col=theme.FIELD, accent=True, shadow=True)
        ui.label(root, "초대를 수락하면 지금 대전에서 나갑니다", x + 40, y + 56, scale=1.05, col=theme.ACCENT_DARK,
                 fit=w - 80)
        where = "파티에 들어가 매칭 화면으로" if inv.kind == "party" else f"친구의 커스텀 방 {inv.room}(으)로"
        ui.label(root, f"하던 판은 여기서 끝나고 {where} 갑니다.", x + 40, y + 108, scale=0.72, col=theme.TEXT,
                 fit=w - 80)
        ui.label(root, "정말 나갈까요?", x + 40, y + 146, scale=0.72, col=theme.TEXT, fit=w - 80)
        ui.make_button(root, "확인 (나가기)", x + w - 330, y + h - 50, 180, 52,
                       on_click=lambda: self.shell.accept_game_invite(invite_id), text_scale=0.78)
        ui.make_button(root, "취소", x + w - 120, y + h - 50, 160, 52, on_click=self.cancel, primary=False,
                       text_scale=0.78)

    def cancel(self) -> None:
        """취소: 창만 닫고 대전을 계속한다 (초대 알림은 만료될 때까지 남는다)."""
        self.shell.audio.play("click")
        self.close_confirm()

    def close_confirm(self) -> None:
        if self.confirm is not None:
            destroy(self.confirm)
            self.confirm = None
        self.confirm_id = None

    def decline(self, invite_id: int) -> None:
        from core.protocol import InviteReply
        if self.shell.social_state.pop_invite(invite_id) is not None:
            self.shell.social_send(InviteReply(invite_id, False))
            self.shell.audio.play("click")

