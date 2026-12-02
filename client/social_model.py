"""친구 창의 상태와 글 (19 친구와 초대, S-071). 화면(Ursina) 없이 테스트할 수 있게 계산만 둔다.

Shell(client/menu.py)이 친구 연결(net/social_client.SocialClient)에서 받은 메시지를 SocialState.apply에 넘기고,
친구 창(client/friends_view.py)은 이 상태를 읽어 그린다. version이 바뀌면 화면을 다시 그린다.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.protocol import (
    FriendList, InviteReceived, PartyGo, PartyInfo, PlayerList, SocialNotice, SocialPlayer,
)

INVITE_SHOW = 60.0          # 받은 초대를 보여 주는 시간 (초). 호스트의 INVITE_TTL과 같다
NOTICE_SHOW = 6.0           # 알림 한 줄을 보여 주는 시간 (초)

STATUS_TEXT = {"online": "접속 중", "queue": "매칭 대기 중", "room": "커스텀 방", "playing": "대전 중",
               "offline": "오프라인"}
STATUS_TONE = {"online": "OK", "queue": "WARN", "room": "WARN", "playing": "PINK", "offline": "TEXT_SUB"}
RELATION_TEXT = {"friend": "친구", "sent": "요청 보냄", "received": "요청 받음", "me": "나", "": ""}


@dataclass
class Notice:
    text: str
    ok: bool
    at: float


class SocialState:
    """친구 목록, 파티, 받은 초대, 검색 결과, 알림. 친구 연결이 바뀌어도(재접속) 화면 쪽은 이것만 본다."""

    def __init__(self) -> None:
        self.friends: tuple[SocialPlayer, ...] = ()
        self.party: tuple[str, ...] = ()
        self.leader = ""
        self.invites: list[tuple[InviteReceived, float]] = []   # (초대, 받은 시각)
        self.search: PlayerList | None = None
        self.notice: Notice | None = None
        self.go: PartyGo | None = None           # 파티장이 시작한 매칭 (메인 화면이 꺼내 간다)
        self.connected = False
        self.version = 0                         # 바뀔 때마다 1씩 (화면이 다시 그릴 때를 안다)

    def reset(self) -> None:
        """로그아웃이나 다른 계정으로 로그인: 모두 비운다 (version은 이어서 올려 화면이 다시 그리게)."""
        version = self.version
        self.__init__()
        self.version = version + 1

    def apply_notice(self, text: str, ok: bool, now: float | None = None) -> None:
        """화면 쪽에서 만든 알림 한 줄 (예: 공개 매칭 중이라 초대할 수 없음)."""
        import time
        self.notice = Notice(text, ok, time.monotonic() if now is None else now)
        self.version += 1

    def apply(self, msg, now: float) -> None:
        """친구 연결에서 받은 메시지 하나를 반영한다."""
        if isinstance(msg, FriendList):
            self.friends = msg.friends
        elif isinstance(msg, PlayerList):
            self.search = msg
        elif isinstance(msg, PartyInfo):
            self.party, self.leader = msg.members, msg.leader
        elif isinstance(msg, InviteReceived):
            self.invites = [(i, t) for i, t in self.invites if i.id != msg.id] + [(msg, now)]
        elif isinstance(msg, PartyGo):
            self.go = msg
        elif isinstance(msg, SocialNotice):
            if msg.action == "social_login":
                self.connected = msg.ok
                if msg.ok:
                    return     # 접속 성공은 알림 줄에 띄우지 않는다
            if msg.message:
                self.notice = Notice(msg.message, msg.ok, now)
        else:
            return
        self.version += 1

    def tick(self, now: float) -> None:
        """오래된 초대와 알림을 지운다."""
        keep = [(i, t) for i, t in self.invites if now - t < INVITE_SHOW]
        if len(keep) != len(self.invites):
            self.invites = keep
            self.version += 1
        if self.notice is not None and now - self.notice.at > NOTICE_SHOW:
            self.notice = None
            self.version += 1

    def pop_invite(self, invite_id: int) -> InviteReceived | None:
        for k, (inv, _) in enumerate(self.invites):
            if inv.id == invite_id:
                del self.invites[k]
                self.version += 1
                return inv
        return None

    # 읽기 --------------------------------------------------------------------
    @property
    def in_party(self) -> bool:
        return len(self.party) >= 2

    def is_leader(self, me: str) -> bool:
        return self.in_party and self.leader == me

    def by_relation(self, relation: str) -> list[SocialPlayer]:
        return [p for p in self.friends if p.relation == relation]

    def badge(self) -> int:
        """머리 줄 친구 버튼에 붙일 숫자: 받은 친구 요청 + 받은 초대."""
        return len(self.by_relation("received")) + len(self.invites)

    def online_count(self) -> int:
        return sum(1 for p in self.by_relation("friend") if p.status not in ("", "offline"))


PARTY_MODE = "team"         # 파티는 2대2 팀전(같은 팀 2명)에서만 쓴다 (S-073)
PARTY_MODE_BLOCK = "파티 초대는 2대2 팀전에서만 할 수 있습니다. 매칭 화면에서 2대2 팀전을 골라 주세요"


def party_invite_block(mode: str) -> str:
    """파티 초대를 막는 이유 (막지 않으면 ""). 매칭 화면에서 고른 모드가 2대2 팀전이 아니면 막는다.

    파티는 같은 팀 2명이 함께 2대2 공개 매칭에 들어가는 기능이라, 1대1이나 4인 개인전을 고른 채로는
    파티를 만들 까닭이 없다. 화면(친구 창)의 버튼과 초대 함수가 모두 이것을 본다.
    """
    return "" if mode == PARTY_MODE else PARTY_MODE_BLOCK


def party_mates(state: SocialState, me: str) -> list[str]:
    """매칭 화면의 내 닉네임 밑에 보일 파티원 글 (나를 뺀 파티원, 파티장이면 표시)."""
    if not state.in_party:
        return []
    return [f"{n} (파티장)" if n == state.leader else n for n in state.party if n != me]


def status_text(p: SocialPlayer) -> str:
    return STATUS_TEXT.get(p.status, "")


def invite_text(inv: InviteReceived) -> str:
    """초대 알림 한 줄."""
    if inv.kind == "party":
        return f"{inv.sender}님이 파티에 초대했습니다 (함께 2대2 공개 매칭)"
    mode = {"duel": "1대1", "ffa": "4인 개인전", "team": "2대2 팀전"}.get(inv.mode, "")
    return f"{inv.sender}님이 친선전에 초대했습니다 ({mode} 커스텀 방 {inv.room})"


def action_for(p: SocialPlayer) -> tuple[str, str]:
    """검색 결과 한 줄의 관계 버튼 (글, 할 일). 할 일: request, accept, cancel, "" (누를 수 없음)."""
    return {"": ("친구 추가", "request"), "received": ("요청 수락", "accept"), "sent": ("요청 취소", "cancel"),
            "friend": ("친구", ""), "me": ("나", "")}.get(p.relation, ("", ""))


def header_text(state: SocialState) -> str:
    """머리 줄 친구 버튼 글."""
    n = state.badge()
    return f"친구 ({n})" if n else "친구"
