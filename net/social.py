"""친구와 초대 (볼트 19 친구와 초대, 명세 변경 S-071). 호스트 쪽. 담당: 에이전트 E.

메뉴에 있는 클라이언트는 게임 연결과 따로 "친구 연결"을 하나 열어 둔다 (net/social_client.py).
친구 연결의 첫 메시지는 hello가 아니라 social_login이고, 호스트는 그 연결을 자리(Slot)에 넣지 않는다.
그래서 친구 연결은 매칭 대기열, 커스텀 방, 판과 섞이지 않고, 같은 닉네임으로 게임 연결을 열어도 겹치지 않는다.

이 모듈의 SocialHub가 하는 일
- 접속 상태: 친구 연결이 있으면 "online", 대기열이면 "queue", 커스텀 방 대기실이면 "room", 판 중이면 "playing".
  SOCIAL_INTERVAL마다 친구 목록의 상태를 다시 계산해 바뀐 사람에게만 friends를 통째로 보낸다
  (매칭, 판 시작, 판 끝 같은 곳마다 알림 코드를 끼워 넣지 않으려고 주기적으로 비교한다).
- 검색과 친구 관계: DB(net/db.py의 friends 표)에 저장한다. 관계가 바뀌면 두 사람의 목록을 바로 다시 보낸다.
- 초대: 메모리에만 둔다 (INVITE_TTL초 뒤 사라짐). kind "party"는 파티(같은 팀)로 부르기,
  kind "room"은 내 커스텀 방(친선전)으로 부르기.
- 파티: 메모리에만 둔다. 파티장이 party_queue를 보내면 매칭표(ticket)를 만들어 파티원 모두에게 party_go를 보내고,
  각 클라이언트는 hello(mode="team", party=ticket)로 게임 연결을 연다. 호스트 매칭은 파티원을 같은 팀으로 묶는다
  (core/matchmaking.Ticket.party).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core import matchmaking
from core.protocol import (
    ErrorMsg,
    FriendList,
    FriendRemove,
    FriendReply,
    FriendRequest,
    Hello,
    InviteReceived,
    InviteReply,
    InviteSend,
    Message,
    PartyGo,
    PartyInfo,
    PartyKick,
    PartyLeave,
    PartyPromote,
    PartyQueue,
    Ping,
    PlayerList,
    PlayerSearch,
    Pong,
    ProtocolError,
    SocialLogin,
    SocialNotice,
    SocialPlayer,
)
from net import limits
from net.framing import read_message

if TYPE_CHECKING:   # 순환 import를 피한다 (host가 이 모듈을 부른다)
    from net.host import Conn, Host, Slot

log = logging.getLogger("tank.social")

SOCIAL_INTERVAL = 1.0        # 친구 접속 상태를 다시 계산하는 주기 (초)
ROWS_REFRESH = 60.0          # 친구 목록의 DB 값(레벨, MMR, 소개)을 다시 읽는 주기 (초)
INVITE_TTL = 60.0            # 답하지 않은 초대가 사라지는 시간 (초)
MAX_INVITES_OUT = 5          # 한 사람이 동시에 걸어 둘 수 있는 초대 수 (초대 폭탄 방지)
PARTY_GO_TIMEOUT = 20.0      # 파티 매칭을 시작한 뒤 파티원이 모두 대기열에 들어와야 하는 시간 (초)
PARTY_MODE = "team"          # 파티로 하는 공개 매칭 모드. 지금은 2대2 팀전만
PARTY_MAX = matchmaking.MODES[PARTY_MODE].team_size   # 파티 최대 인원 = 한 팀 인원 (2명)
INVITE_KINDS = ("party", "room")
# 친구 연결에서만 받는 요청 type (게임 연결로 오면 호스트가 거절한다)
SOCIAL_TYPES = frozenset(cls.type for cls in (SocialLogin, PlayerSearch, FriendRequest, FriendReply, FriendRemove,
                                              InviteSend, InviteReply, PartyLeave, PartyQueue,
                                              PartyKick, PartyPromote))


@dataclass
class Party:
    """파티 하나. members의 첫 사람이 파티장이다."""

    members: list[str]
    ticket: str | None = None        # 진행 중인 파티 매칭표 (party_go로 보낸 값)
    ticket_at: float = 0.0           # 매칭표를 만든 시각 (monotonic)

    @property
    def leader(self) -> str:
        return self.members[0] if self.members else ""


@dataclass
class Invite:
    """답을 기다리는 초대 하나."""

    id: int
    sender: str
    target: str
    kind: str                        # "party" 또는 "room"
    room: str = ""                   # kind가 room이면 방 코드
    mode: str = ""                   # kind가 room이면 방 모드
    at: float = 0.0                  # 보낸 시각 (monotonic)


@dataclass
class SocialUser:
    """친구 연결로 접속해 있는 사람 하나."""

    name: str
    conn: "Conn"
    rows: tuple[SocialPlayer, ...] = ()      # DB에서 읽은 친구 목록 (상태 없음)
    rows_at: float = -1e9                    # rows를 읽은 시각
    sent: tuple[SocialPlayer, ...] | None = None   # 마지막으로 보낸 friends (같은 것을 다시 보내지 않게)
    extra: dict[str, Any] = field(default_factory=dict)


class SocialHub:
    """친구 연결, 검색, 친구 관계, 초대, 파티를 맡는다. Host가 하나 만들어 들고 있는다."""

    def __init__(self, host: "Host"):
        self.host = host
        self.users: dict[str, SocialUser] = {}    # 닉네임 → 친구 연결로 접속한 사람
        self.parties: dict[str, Party] = {}       # 닉네임 → 그 사람이 들어 있는 파티 (같은 Party를 함께 가리킴)
        self.invites: dict[int, Invite] = {}      # 초대 id → 초대
        self._next_invite = 1
        self._last_tick = -1e9

    # 작은 도우미 ---------------------------------------------------------------
    def _now(self) -> float:
        return self.host.clock()

    def _send(self, name: str, msg: Message) -> None:
        user = self.users.get(name)
        if user is not None:
            user.conn.send(msg)

    def _notice(self, name: str, action: str, ok: bool, message: str, code: str = "") -> None:
        self._send(name, SocialNotice(action, ok, code, message))

    def presence(self) -> dict[str, str]:
        """닉네임 → 접속 상태. 게임 자리(대기열, 커스텀 방, 판)가 친구 연결보다 앞선다."""
        out = {name: "online" for name in self.users}
        h = self.host
        for s in h.queue:
            out[s.name] = "queue"
        for lobby in h.lobbies.values():
            for s in lobby.slots:
                out[s.name] = "room"
        for room in h.rooms:
            if room.state is not None and room.state.phase == "over":
                continue   # 끝난 판에서 결과 화면을 보는 중: 곧 메뉴로 돌아온다
            for s in room.slots:
                if s.conn is not None or s.disconnected_at is not None:
                    out[s.name] = "playing"
        return out

    # 친구 연결 ----------------------------------------------------------------
    async def session(self, conn: "Conn", login: SocialLogin) -> None:
        """social_login으로 시작한 연결을 끊길 때까지 처리한다."""
        name = login.nickname.strip()
        status = self.host._db("session_status", name, login.session) if name else None
        if status != "ok":
            conn.send(SocialNotice("social_login", False, "login_required", "로그인한 계정만 친구 기능을 쓸 수 있습니다"))
            return
        old = self.users.get(name)
        if old is not None and old.conn is not conn:
            # 같은 계정의 예전 친구 연결(다른 창, 끊긴 줄 모르는 연결)은 닫는다. 친구 연결은 한 계정에 하나
            old.conn.send(SocialNotice("social_login", False, "replaced", "다른 곳에서 친구 기능에 접속했습니다"))
            old.conn.close()
        user = SocialUser(name, conn)
        self.users[name] = user
        conn.social_name = name
        log.info("친구 연결: '%s' (%s)", name, conn.peer)
        self.host._log("social_login", conn=conn, nickname=name)
        conn.send(SocialNotice("social_login", True))
        self._reload(name)
        self._push_list(user, self.presence())
        self._send_party(name)
        for inv in self.invites.values():
            if inv.target == name:                # 다시 접속하기 전에 받은 초대 (다른 창에서 받았던 것)
                conn.send(self._invite_msg(inv))
        try:
            await self._loop(conn, name)
        finally:
            if self.users.get(name) is user:
                self._gone(name)

    async def _loop(self, conn: "Conn", name: str) -> None:
        """친구 연결의 메시지를 읽어 처리한다. 형식이 틀린 메시지가 많거나 너무 빠르면 끊는다."""
        while not conn.closed:
            try:
                _, msg = await read_message(conn.reader)
                conn.received()
            except ProtocolError as exc:
                conn.bad_messages += 1
                if exc.code == "version" or conn.bad_messages > 20:
                    conn.send(ErrorMsg(exc.code, f"연결을 끊습니다: {exc.message}"))
                    return
                conn.send(ErrorMsg(exc.code, f"잘못된 메시지: {exc.message}"))
                continue
            except (asyncio.IncompleteReadError, ConnectionError):
                return
            if self.users.get(name) is None or self.users[name].conn is not conn:
                return   # 같은 계정이 새 친구 연결을 열었다
            if conn.over_rate():
                self.host.limits.rate_drops += 1
                if conn.rate_drops > limits.MAX_RATE_DROPS:
                    return
                continue
            try:
                self.handle(name, msg)
            except Exception:   # 친구 기능의 실수로 호스트가 멈추지 않게
                log.exception("친구 메시지 처리 실패: %s", type(msg).type)
                self._notice(name, type(msg).type, False, "호스트 오류로 처리하지 못했습니다", "error")

    def _gone(self, name: str) -> None:
        """친구 연결이 끊겼다 (로그아웃, 게임 종료). 파티에서 빼고 그 사람의 초대를 지운다."""
        self.users.pop(name, None)
        log.info("친구 연결 끊김: '%s'", name)
        # 이 사람이 보내거나 받은 초대는 지운다. 받은 사람이 나중에 수락하면 "사라진 초대"로 답한다
        for iid in [i for i, inv in self.invites.items() if name in (inv.sender, inv.target)]:
            self.invites.pop(iid)
        self._leave_party(name, reason="연결이 끊겨")

    # 메시지 처리 ---------------------------------------------------------------
    def handle(self, name: str, msg: Message) -> None:
        """친구 연결에서 온 메시지 하나."""
        user = self.users[name]
        if isinstance(msg, Ping):
            user.conn.send(Pong(msg.client_time, self._now()))
        elif isinstance(msg, PlayerSearch):
            self._search(user, msg)
        elif isinstance(msg, FriendRequest):
            self._friend_change(name, msg.nickname.strip(), "friend_request")
        elif isinstance(msg, FriendReply):
            self._friend_change(name, msg.nickname.strip(), "friend_reply", msg.accept)
        elif isinstance(msg, FriendRemove):
            self._friend_change(name, msg.nickname.strip(), "friend_remove")
        elif isinstance(msg, InviteSend):
            self._invite(name, msg)
        elif isinstance(msg, InviteReply):
            self._invite_reply(name, msg)
        elif isinstance(msg, PartyLeave):
            self._leave_party(name, reason="")
        elif isinstance(msg, PartyQueue):
            self._party_queue(name, msg)
        elif isinstance(msg, PartyKick):
            self._party_kick(name, msg.nickname.strip())
        elif isinstance(msg, PartyPromote):
            self._party_promote(name, msg.nickname.strip())
        else:
            user.conn.send(ErrorMsg("bad_type", f"친구 연결에서는 보낼 수 없는 메시지입니다: {type(msg).type}"))

    def _search(self, user: SocialUser, msg: PlayerSearch) -> None:
        if not self.host.limits.allow_history(user.conn.ip):
            self._notice(user.name, "player_search", False, "검색이 너무 잦습니다. 잠시 뒤 다시 해 주세요", "rate")
            return
        query = msg.query.strip()[:16]
        rows = self.host._db("search_players", user.name, query) or ()
        where = self.presence()
        # 접속 상태는 친구에게만 보여 준다 (모르는 사람의 접속 여부는 알리지 않는다)
        rows = tuple(_with_status(p, where) if p.relation == "friend" else p for p in rows)
        user.conn.send(PlayerList(query, rows))

    def _friend_change(self, name: str, other: str, action: str, accept: bool = True) -> None:
        """친구 요청, 답, 끊기. DB가 거절하면 이유를 알린다. 바뀌면 두 사람의 목록을 바로 다시 보낸다."""
        from net.db import AccountError   # host는 DB 없이도 돌아야 하므로 여기서 불러온다
        store = self.host.store
        if not hasattr(store, "friend_request"):
            self._notice(name, action, False, "이 호스트는 DB 없이 떠 있어 친구 기능을 쓸 수 없습니다", "no_db")
            return
        try:
            if action == "friend_request":
                res = store.friend_request(name, other)
            elif action == "friend_reply":
                res = store.friend_reply(name, other, accept)
            else:
                res = "removed" if store.friend_remove(name, other) else "none"
        except AccountError as exc:
            self._notice(name, action, False, exc.message, exc.code)
            return
        except Exception:
            log.exception("친구 처리 실패: %s", action)
            self._notice(name, action, False, "호스트 DB 오류", "db_error")
            return
        self.host._log(action, nickname=name, other=other, result=res)
        mine = {"sent": f"{other}님에게 친구 요청을 보냈습니다", "accepted": f"이제 {other}님과 친구입니다",
                "declined": f"{other}님의 친구 요청을 거절했습니다", "removed": f"{other}님을 친구 목록에서 뺐습니다",
                "none": "이미 친구 목록에 없습니다"}[res]
        self._notice(name, action, res != "none", mine)
        theirs = {"sent": f"{name}님이 친구 요청을 보냈습니다", "accepted": f"이제 {name}님과 친구입니다"}.get(res)
        if theirs:
            self._notice(other, "friend_event", True, theirs)
        where = self.presence()
        for who in (name, other):
            if who in self.users:
                self._reload(who)
                self._push_list(self.users[who], where)

    # 초대 ----------------------------------------------------------------------
    def _is_friend(self, name: str, other: str) -> bool:
        user = self.users.get(name)
        return user is not None and any(p.nickname == other and p.relation == "friend" for p in user.rows)

    def _invite(self, name: str, msg: InviteSend) -> None:
        target = msg.nickname.strip()
        kind = msg.kind
        act = "invite"
        if kind not in INVITE_KINDS:
            self._notice(name, act, False, "알 수 없는 초대입니다", "bad_kind")
            return
        if not self._is_friend(name, target):
            self._notice(name, act, False, "친구만 초대할 수 있습니다", "not_friend")
            return
        where = self.presence()
        state = where.get(target, "offline")
        if target not in self.users:
            self._notice(name, act, False, f"{target}님은 접속해 있지 않습니다", "offline")
            return
        if kind == "party":
            if state != "online":
                self._notice(name, act, False, f"{target}님은 지금 매칭이나 대전 중입니다", "busy")
                return
            if where.get(name, "offline") != "online":
                self._notice(name, act, False, "매칭을 취소한 뒤 파티에 초대해 주세요", "busy")
                return
            mine = self.parties.get(name)
            if mine is not None and target in mine.members:
                self._notice(name, act, False, f"{target}님은 이미 같은 파티입니다", "already")
                return
            if mine is not None and (len(mine.members) >= PARTY_MAX or mine.leader != name):
                self._notice(name, act, False, "파티가 가득 찼거나 파티장이 아닙니다", "party_full")
                return
            room, mode = "", ""
        else:
            code = msg.room.strip().upper()
            lobby = self.host.lobbies.get(code)
            if lobby is None or not any(s.name == name for s in lobby.slots):
                self._notice(name, act, False, "먼저 커스텀 방을 만들거나 들어간 뒤 초대해 주세요", "no_room")
                return
            if len(lobby.slots) >= lobby.capacity:
                self._notice(name, act, False, "방이 가득 찼습니다", "room_full")
                return
            if state in ("queue", "playing", "room"):
                self._notice(name, act, False, f"{target}님은 지금 매칭이나 대전 중입니다", "busy")
                return
            room, mode = code, lobby.mode
        now = self._now()
        self._expire_invites(now)
        out = [inv for inv in self.invites.values() if inv.sender == name]
        if any(inv.target == target and inv.kind == kind for inv in out):
            self._notice(name, act, False, f"{target}님에게 이미 초대를 보냈습니다", "already")
            return
        if len(out) >= MAX_INVITES_OUT:
            self._notice(name, act, False, "답을 기다리는 초대가 너무 많습니다", "rate")
            return
        inv = Invite(self._next_invite, name, target, kind, room, mode, now)
        self._next_invite += 1
        self.invites[inv.id] = inv
        self._send(target, self._invite_msg(inv))
        what = "파티" if kind == "party" else f"친선전 (방 {room})"
        self._notice(name, act, True, f"{target}님을 {what}에 초대했습니다")
        self.host._log("invite", nickname=name, other=target, invite_kind=kind, room_code=room or None)

    @staticmethod
    def _invite_msg(inv: Invite) -> InviteReceived:
        return InviteReceived(inv.id, inv.sender, inv.kind, inv.room, inv.mode)

    def _expire_invites(self, now: float) -> None:
        for iid in [i for i, inv in self.invites.items() if now - inv.at > INVITE_TTL]:
            self.invites.pop(iid)

    def _invite_reply(self, name: str, msg: InviteReply) -> None:
        act = "invite_reply"
        self._expire_invites(self._now())
        inv = self.invites.get(msg.invite_id)
        if inv is None or inv.target != name:
            self._notice(name, act, False, "사라진 초대입니다 (시간이 지났거나 보낸 사람이 나갔습니다)", "gone")
            return
        self.invites.pop(inv.id)
        if not msg.accept:
            self._notice(inv.sender, "invite_event", False, f"{name}님이 초대를 거절했습니다", "declined")
            self._notice(name, act, True, "초대를 거절했습니다")
            return
        if inv.kind == "room":
            # 방 코드는 초대에 들어 있다. 받는 쪽 클라이언트가 그 코드로 들어간다 (방이 사라졌으면 hello가 no_room)
            self._notice(inv.sender, "invite_event", True, f"{name}님이 친선전 초대를 받았습니다")
            self._notice(name, act, True, f"방 {inv.room}에 들어갑니다")
            return
        # 파티 초대 수락
        if inv.sender not in self.users:
            self._notice(name, act, False, f"{inv.sender}님이 접속해 있지 않습니다", "offline")
            return
        party = self.parties.get(inv.sender)
        if party is not None and (len(party.members) >= PARTY_MAX or party.ticket is not None):
            self._notice(name, act, False, "파티가 가득 찼거나 매칭 중입니다", "party_full")
            return
        if self.presence().get(name) != "online":
            self._notice(name, act, False, "매칭을 취소한 뒤 수락해 주세요", "busy")
            return
        if self.parties.get(name) is not None:
            self._leave_party(name, reason="")         # 다른 파티에 있었으면 거기서 나온다
        if party is None:
            party = Party([inv.sender])
            self.parties[inv.sender] = party
        party.members.append(name)
        self.parties[name] = party
        log.info("파티: %s", ", ".join(party.members))
        self.host._log("party_join", nickname=name, leader=party.leader, members=list(party.members))
        self._notice(inv.sender, "invite_event", True, f"{name}님이 파티에 들어왔습니다")
        self._notice(name, act, True, f"{inv.sender}님의 파티에 들어갔습니다")
        for who in party.members:
            self._send_party(who)

    # 파티 ----------------------------------------------------------------------
    def _send_party(self, name: str) -> None:
        party = self.parties.get(name)
        self._send(name, PartyInfo(tuple(party.members), party.leader) if party else PartyInfo(()))

    def _leave_party(self, name: str, reason: str) -> None:
        """name을 파티에서 뺀다. 한 명만 남으면 파티를 없앤다. 매칭 중이던 파티 매칭표는 취소한다."""
        party = self.parties.pop(name, None)
        if party is None:
            return
        if name in party.members:
            party.members.remove(name)
        self.cancel_ticket(party, f"{name}님이 파티에서 나가")
        left = list(party.members)
        if len(left) <= 1:
            for who in left:
                self.parties.pop(who, None)
            party.members.clear()
        for who in left:
            self._notice(who, "party_event", False, f"{name}님이 {reason + ' ' if reason else ''}파티에서 나갔습니다")
            self._send_party(who)
        self._send_party(name)

    def _leader_target(self, name: str, act: str, target: str) -> Party | None:
        """파티장 전용 요청(내보내기, 위임)의 공통 검사. 맞으면 그 파티, 아니면 알림을 보내고 None."""
        party = self.parties.get(name)
        if party is None or party.leader != name:
            self._notice(name, act, False, "파티장만 할 수 있습니다", "not_leader")
            return None
        if target == name or target not in party.members:
            self._notice(name, act, False, f"{target}님은 내 파티에 없습니다", "not_member")
            return None
        return party

    def _party_kick(self, name: str, target: str) -> None:
        """파티장이 target을 내보낸다 (S-075). 나가기와 같이 처리하고, 내보내진 사람에게 따로 알린다."""
        if self._leader_target(name, "party_kick", target) is None:
            return
        self.host._log("party_kick", nickname=name, target=target)
        self._leave_party(target, reason="내보내져")
        self._notice(target, "party_event", False, f"{name}님이 나를 파티에서 내보냈습니다")

    def _party_promote(self, name: str, target: str) -> None:
        """파티장을 target에게 넘긴다 (S-075). members의 첫 사람이 파티장이므로 target을 맨 앞으로 옮긴다."""
        act = "party_promote"
        party = self._leader_target(name, act, target)
        if party is None:
            return
        if party.ticket is not None:     # 매칭표는 파티장이 만든 것이라, 매칭 중에는 바꾸지 않는다
            self._notice(name, act, False, "파티 매칭 중에는 파티장을 넘길 수 없습니다", "busy")
            return
        party.members.remove(target)
        party.members.insert(0, target)
        self.host._log("party_promote", nickname=name, target=target)
        for who in party.members:
            self._notice(who, "party_event", True, f"{target}님이 파티장이 되었습니다")
            self._send_party(who)

    def _party_queue(self, name: str, msg: PartyQueue) -> None:
        act = "party_queue"
        party = self.parties.get(name)
        if party is None or len(party.members) < 2:
            self._notice(name, act, False, "파티원이 없습니다. 친구를 파티에 초대해 주세요", "no_party")
            return
        if party.leader != name:
            self._notice(name, act, False, "파티장만 매칭을 시작할 수 있습니다", "not_leader")
            return
        where = self.presence()
        busy = [m for m in party.members if m not in self.users or where.get(m) != "online"]
        if busy:
            self._notice(name, act, False, f"{', '.join(busy)}님이 메뉴에 없습니다 (접속 끊김이나 대전 중)", "busy")
            return
        party.ticket = secrets.token_hex(8)
        party.ticket_at = self._now()
        log.info("파티 매칭 시작: %s", ", ".join(party.members))
        self.host._log("party_queue", nickname=name, members=list(party.members))
        for who in party.members:
            self._send(who, PartyGo(party.ticket, PARTY_MODE, bool(msg.same_level)))

    def party_for_hello(self, name: str, hello: Hello) -> tuple[str, str] | None:
        """hello.party 검사. 맞으면 None, 틀리면 (오류 코드, 안내 문구)."""
        party = self.parties.get(name)
        if party is None or party.ticket is None or party.ticket != hello.party:
            return "bad_party", "파티 매칭이 취소되었습니다. 파티장이 다시 시작해 주세요"
        if hello.room.strip():
            return "bad_party", "파티 매칭은 커스텀 방과 함께 쓸 수 없습니다"
        return None

    def party_size(self, ticket: str) -> int:
        """매칭표의 파티 인원 (없으면 0)."""
        for party in self.parties.values():
            if party.ticket == ticket:
                return len(party.members)
        return 0

    def cancel_ticket(self, party: Party, why: str) -> None:
        """파티 매칭표를 없애고, 이미 대기열에 들어온 파티원을 돌려보낸다 (파티 일부만 매칭되지 않게)."""
        ticket = party.ticket
        if ticket is None:
            return
        party.ticket = None
        h = self.host
        kicked = [s for s in h.queue if s.party == ticket]
        for s in kicked:
            h.queue.remove(s)
            h._log("queue_leave", slot=s, reason="party_cancel", mode=s.mode,
                   waited_s=round(h.clock() - s.queued_at, 1))
            c = s.conn
            s.conn = None
            if c is not None:
                c.slot = None
                c.send(ErrorMsg("party_cancel", f"{why} 파티 매칭이 취소되었습니다"))
                c.close()
        if kicked:
            h._renumber_queue()
            h._match_dirty = True
            h._send_queue_info()

    def queue_left(self, slot: "Slot") -> None:
        """파티로 대기하던 사람이 매칭을 취소했다(게임 연결을 닫음): 나머지 파티원도 돌려보낸다."""
        if not slot.party:
            return
        for party in {id(p): p for p in self.parties.values()}.values():
            if party.ticket == slot.party:
                self.cancel_ticket(party, f"{slot.name}님이 매칭을 취소해")
                for who in party.members:
                    if who != slot.name:
                        self._notice(who, "party_event", False, f"{slot.name}님이 매칭을 취소했습니다")

    def matched(self, group: list["Slot"]) -> None:
        """판이 만들어졌다: 그 판에 들어간 파티의 매칭표를 지운다 (판이 끝나면 다시 시작할 수 있게)."""
        tickets = {s.party for s in group if s.party}
        for party in {id(p): p for p in self.parties.values()}.values():
            if party.ticket in tickets:
                party.ticket = None

    # 주기 처리 -------------------------------------------------------------------
    def tick(self, now: float) -> None:
        """SOCIAL_INTERVAL마다 접속 상태를 다시 보내고, 지난 초대와 늦은 파티 매칭표를 정리한다."""
        if now - self._last_tick < SOCIAL_INTERVAL:
            return
        self._last_tick = now
        self._expire_invites(now)
        for party in {id(p): p for p in self.parties.values()}.values():
            if party.ticket is not None and now - party.ticket_at > PARTY_GO_TIMEOUT:
                arrived = sum(1 for s in self.host.queue if s.party == party.ticket)
                if arrived < len(party.members):
                    self.cancel_ticket(party, "파티원이 제때 들어오지 않아")
                    for who in party.members:
                        self._notice(who, "party_event", False, "파티원이 제때 들어오지 않아 매칭을 취소했습니다")
        if not self.users:
            return
        where = self.presence()
        for user in list(self.users.values()):
            if now - user.rows_at > ROWS_REFRESH:
                self._reload(user.name)
            self._push_list(user, where)

    def _reload(self, name: str) -> None:
        user = self.users.get(name)
        if user is None:
            return
        rows = self.host._db("friend_list", name)
        user.rows = tuple(rows) if rows else ()
        user.rows_at = self._now()

    def _push_list(self, user: SocialUser, where: dict[str, str]) -> None:
        rows = tuple(_with_status(p, where) if p.relation == "friend" else p for p in user.rows)
        if rows != user.sent:
            user.sent = rows
            user.conn.send(FriendList(rows))


def _with_status(p: SocialPlayer, where: dict[str, str]) -> SocialPlayer:
    return SocialPlayer(p.nickname, p.level, p.mmr, p.color, p.intro, p.relation, where.get(p.nickname, "offline"))
