"""친구와 초대 (19 친구와 초대, S-071): DB 친구 관계, 검색, 호스트의 친구 연결, 초대, 파티 매칭."""

import time

import pytest

from core import matchmaking
from core.protocol import (
    FriendList, FriendRemove, FriendReply, FriendRequest, InviteReceived, InviteReply, InviteSend, PartyGo,
    PartyInfo, PartyLeave, PartyQueue, PlayerList, PlayerSearch, SocialNotice,
)
from net.db import FRIEND_MAX, AccountError, Store
from net.social_client import SocialClient
from test_net import host_factory, pump, sessions   # noqa: F401  (fixture 재사용)

pytestmark = pytest.mark.usefixtures("no_obstacles")


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "tank.db"))
    yield s
    s.close()


def _accounts(store, *names):
    return {n: store.signup(n, "pass1234") for n in names}


def test_search_finds_accounts_only_case_insensitive(store):
    _accounts(store, "Alpha", "alps", "beta", "al_x")
    store.upsert_player("alguest", "tok")             # 비밀번호 없는 손님은 검색에 안 나온다
    names = [p.nickname for p in store.search_players("beta", "AL")]
    assert names == ["al_x", "Alpha", "alps"]          # 앞부분이 같은 것끼리 가나다순 (대소문자 무시)
    assert [p.nickname for p in store.search_players("beta", "alpha")] == ["Alpha"]
    # _는 글자 그대로 찾는다 (LIKE의 한 글자 와일드카드가 아님)
    assert [p.nickname for p in store.search_players("beta", "l_")] == ["al_x"]
    assert store.search_players("beta", "   ") == ()
    me = store.search_players("beta", "beta")[0]
    assert me.relation == "me" and me.level == 1 and me.mmr == 1500


def test_friend_request_accept_remove(store):
    _accounts(store, "aa", "bb", "cc")
    assert store.friend_request("aa", "bb") == "sent"
    assert [(p.nickname, p.relation) for p in store.friend_list("aa")] == [("bb", "sent")]
    assert [(p.nickname, p.relation) for p in store.friend_list("bb")] == [("aa", "received")]
    with pytest.raises(AccountError) as e:
        store.friend_request("aa", "bb")
    assert e.value.code == "already"
    assert store.friend_reply("bb", "aa", True) == "accepted"
    assert [p.relation for p in store.friend_list("aa")] == ["friend"]
    assert store.search_players("aa", "bb")[0].relation == "friend"
    # 끊기는 어느 쪽에서 해도 된다
    assert store.friend_remove("bb", "aa") is True
    assert store.friend_list("aa") == () and store.friend_list("bb") == ()
    assert store.friend_remove("bb", "aa") is False


def test_crossed_requests_become_friends(store):
    """상대가 먼저 요청해 두었으면 내 요청은 곧 수락이다 (줄이 두 개 생기지 않음)."""
    _accounts(store, "aa", "bb")
    store.friend_request("aa", "bb")
    assert store.friend_request("bb", "aa") == "accepted"
    assert [p.relation for p in store.friend_list("aa")] == ["friend"]


def test_decline_and_errors(store):
    _accounts(store, "aa", "bb")
    store.upsert_player("guest1", "tok")
    store.friend_request("aa", "bb")
    assert store.friend_reply("bb", "aa", False) == "declined"
    assert store.friend_list("aa") == ()
    for other, code in (("aa", "self"), ("guest1", "no_player"), ("nobody", "no_player")):
        with pytest.raises(AccountError) as e:
            store.friend_request("aa", other)
        assert e.value.code == code
    with pytest.raises(AccountError) as e:
        store.friend_reply("bb", "aa", True)
    assert e.value.code == "no_request"
    # 받은 요청은 friend_remove로 지우지 않는다 (거절은 friend_reply)
    store.friend_request("aa", "bb")
    assert store.friend_remove("bb", "aa") is False


def test_friend_limit(store):
    _accounts(store, "me")
    for i in range(FRIEND_MAX):
        store.signup(f"p{i:02d}", "pass1234")
        store.friend_request("me", f"p{i:02d}")
    store.signup("last", "pass1234")
    with pytest.raises(AccountError) as e:
        store.friend_request("me", "last")
    assert e.value.code == "limit"


def test_nickname_change_keeps_friends(store):
    ss = _accounts(store, "aa", "bb")
    store.friend_request("aa", "bb")
    store.friend_reply("bb", "aa", True)
    store.update_profile("bb", ss["bb"], "bb2", "", 0)
    assert [p.nickname for p in store.friend_list("aa")] == ["bb2"]


# ---------------------------------------------------------------------------
# 매칭: 파티는 같은 팀
# ---------------------------------------------------------------------------


def _t(key, mu, party=None, size=1, waited=0.0, level=1):
    return matchmaking.Ticket(key, mu, 200.0, level, waited, party=party, party_size=size)


def test_party_kept_on_same_team():
    """MMR로만 나누면 {1900, 1100} vs {1500, 1500}가 가장 비등하지만, 파티(1900+1500)는 갈라지지 않는다."""
    ts = [_t("a", 1900, "P", 2, waited=100), _t("b", 1500, "P", 2, waited=100),
          _t("c", 1500, waited=100), _t("d", 1100, waited=100)]
    plan = matchmaking.plan(ts, "team")
    assert len(plan.matches) == 1
    teams = [set(t) for t in plan.matches[0].teams]
    assert {"a", "b"} in teams


def test_incomplete_party_not_matched():
    ts = [_t("a", 1500, "P", 2), _t("c", 1500), _t("d", 1500), _t("e", 1500)]
    plan = matchmaking.plan(ts, "team")
    assert all("a" not in m.keys for m in plan.matches)


def test_party_spread_uses_party_average():
    """파티 안의 MMR 차이(1100~1900)로는 막히지 않는다: 파티는 평균 1500 한 단위로 잰다."""
    ts = [_t("a", 1900, "P", 2), _t("b", 1100, "P", 2), _t("c", 1500), _t("d", 1520)]
    assert matchmaking.feasible(ts)
    assert not matchmaking.feasible(ts[:1] + ts[2:] + [_t("e", 1500)])   # 파티 한 명만 들어간 판은 안 됨


# ---------------------------------------------------------------------------
# 호스트: 친구 연결
# ---------------------------------------------------------------------------


@pytest.fixture
def social_host(host_factory, tmp_path):
    store = Store(str(tmp_path / "tank.db"))
    h = host_factory(keep=True, level_id=None, store=store)
    sess = {n: store.signup(n, "pass1234") for n in ("ann", "bob", "cid", "dan")}
    clients: list[SocialClient] = []

    def connect(name):
        c = SocialClient("127.0.0.1", h.port, name, sess[name]).start()
        c.got = []
        clients.append(c)
        assert wait(c, lambda: c.connected)
        return c

    yield h, store, sess, connect
    for c in clients:
        c.close()
    h.stop()
    store.close()


def wait(c, cond, timeout=6.0):
    """c의 받은 메시지를 c.got에 모으며 cond()가 참이 될 때까지 기다린다."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        c.got.extend(c.poll())
        if cond():
            return True
        time.sleep(0.02)
    return False


def last(c, cls):
    return next((m for m in reversed(c.got) if isinstance(m, cls)), None)


def notices(c):
    return [m for m in c.got if isinstance(m, SocialNotice)]


def test_social_login_requires_session(social_host):
    h, store, sess, connect = social_host
    bad = SocialClient("127.0.0.1", h.port, "ann", "wrong").start()
    bad.got = []
    try:
        assert wait(bad, lambda: bad.stopped_reason == "login_required")
        assert not bad.connected
    finally:
        bad.close()


def test_search_request_accept_and_presence(social_host):
    h, store, sess, connect = social_host
    ann, bob = connect("ann"), connect("bob")
    ann.send(PlayerSearch("bo"))
    assert wait(ann, lambda: last(ann, PlayerList) is not None)
    rows = last(ann, PlayerList).players
    assert [p.nickname for p in rows] == ["bob"] and rows[0].status == ""   # 친구가 아니면 접속 상태를 숨긴다
    ann.send(FriendRequest("bob"))
    assert wait(bob, lambda: any("친구 요청" in n.message for n in notices(bob)))
    assert wait(bob, lambda: last(bob, FriendList) is not None and last(bob, FriendList).friends
                and last(bob, FriendList).friends[0].relation == "received")
    bob.send(FriendReply("ann", True))
    assert wait(ann, lambda: last(ann, FriendList).friends
                and last(ann, FriendList).friends[0].relation == "friend"
                and last(ann, FriendList).friends[0].status == "online")
    # bob이 나가면 ann의 목록에서 offline으로 바뀐다
    bob.close()
    assert wait(ann, lambda: last(ann, FriendList).friends[0].status == "offline")


def _befriend(store, a, b):
    store.friend_request(a, b)
    store.friend_reply(b, a, True)


def test_invite_only_friends_and_decline(social_host):
    h, store, sess, connect = social_host
    _befriend(store, "ann", "bob")
    ann, bob, cid = connect("ann"), connect("bob"), connect("cid")
    ann.send(InviteSend("cid", "party"))
    assert wait(ann, lambda: any(n.code == "not_friend" for n in notices(ann)))
    ann.send(InviteSend("bob", "party"))
    assert wait(bob, lambda: last(bob, InviteReceived) is not None)
    inv = last(bob, InviteReceived)
    assert inv.sender == "ann" and inv.kind == "party"
    assert wait(ann, lambda: any(n.action == "invite" and n.ok for n in notices(ann)))
    assert not any(n.code == "error" for n in notices(ann))
    bob.send(InviteReply(inv.id, False))
    assert wait(ann, lambda: any(n.code == "declined" for n in notices(ann)))
    # 이미 답한 초대에 다시 답하면 사라진 초대
    bob.send(InviteReply(inv.id, True))
    assert wait(bob, lambda: any(n.code == "gone" for n in notices(bob)))


def test_room_invite_needs_my_custom_room(social_host, sessions):
    h, store, sess, connect = social_host
    _befriend(store, "ann", "bob")
    ann, bob = connect("ann"), connect("bob")
    ann.send(InviteSend("bob", "room", "ABCD"))
    assert wait(ann, lambda: any(n.code == "no_room" for n in notices(ann)))
    game = sessions(h.port, "ann", session=sess["ann"], room="new")
    assert game.connect()
    assert pump([game], lambda: game.room_info is not None)
    code = game.room_info.code
    ann.send(InviteSend("bob", "room", code))
    assert wait(bob, lambda: last(bob, InviteReceived) is not None)
    inv = last(bob, InviteReceived)
    assert (inv.kind, inv.room, inv.mode) == ("room", code, "duel")
    bob.send(InviteReply(inv.id, True))
    assert wait(ann, lambda: any("친선전" in n.message for n in notices(ann)))
    # 받는 쪽은 그 코드로 들어간다 (커스텀 방, MMR·경험치 없음)
    friend = sessions(h.port, "bob", session=sess["bob"], room=code)
    assert friend.connect()
    assert pump([game, friend], lambda: friend.room_info is not None or friend.state is not None)


def test_party_queue_two_vs_two_same_team(social_host, sessions):
    """파티(ann+bob)가 2대2 공개 매칭에 들어가면, 다른 두 사람과 판이 열리고 파티는 같은 팀이다."""
    h, store, sess, connect = social_host
    _befriend(store, "ann", "bob")
    ann, bob = connect("ann"), connect("bob")
    ann.send(InviteSend("bob", "party"))
    assert wait(bob, lambda: last(bob, InviteReceived) is not None)
    bob.send(InviteReply(last(bob, InviteReceived).id, True))
    assert wait(ann, lambda: last(ann, PartyInfo) is not None and last(ann, PartyInfo).members == ("ann", "bob"))
    assert wait(bob, lambda: last(bob, PartyInfo) is not None and last(bob, PartyInfo).leader == "ann")
    bob.send(PartyQueue())
    assert wait(bob, lambda: any(n.code == "not_leader" for n in notices(bob)))
    ann.send(PartyQueue())
    assert wait(ann, lambda: last(ann, PartyGo) is not None) and wait(bob, lambda: last(bob, PartyGo) is not None)
    ticket = last(ann, PartyGo).ticket
    assert last(ann, PartyGo).mode == "team"
    # 파티 두 사람과 혼자 온 두 사람. 파티 두 사람의 MMR을 벌려 놓아도 같은 팀이어야 한다
    store.flush()
    pa = sessions(h.port, "ann", session=sess["ann"], mode="team", party=ticket)
    pb = sessions(h.port, "bob", session=sess["bob"], mode="team", party=ticket)
    solo = [sessions(h.port, n, session=sess[n], mode="team") for n in ("cid", "dan")]
    for s in [pa] + solo:
        assert s.connect(), s.last_error
    time.sleep(0.3)
    assert h.call(lambda: len(h.host.rooms)) == 0      # 파티원이 다 오기 전에는 묶지 않는다
    assert pb.connect(), pb.last_error
    everyone = [pa, pb] + solo
    assert pump(everyone, lambda: all(s.state is not None for s in everyone))
    teams = pa.state.teams
    assert teams[pa.my_id] == teams[pb.my_id]
    # 판 중에는 친구 목록 상태가 playing
    _befriend(store, "cid", "ann")
    cidc = connect("cid")
    assert wait(cidc, lambda: last(cidc, FriendList) is not None and last(cidc, FriendList).friends
                and last(cidc, FriendList).friends[0].status == "playing")


def test_party_member_cancel_kicks_partner(social_host, sessions):
    h, store, sess, connect = social_host
    _befriend(store, "ann", "bob")
    ann, bob = connect("ann"), connect("bob")
    ann.send(InviteSend("bob", "party"))
    assert wait(bob, lambda: last(bob, InviteReceived) is not None)
    bob.send(InviteReply(last(bob, InviteReceived).id, True))
    assert wait(ann, lambda: last(ann, PartyInfo) is not None and len(last(ann, PartyInfo).members) == 2)
    ann.send(PartyQueue())
    assert wait(ann, lambda: last(ann, PartyGo) is not None)
    ticket = last(ann, PartyGo).ticket
    pa = sessions(h.port, "ann", session=sess["ann"], mode="team", party=ticket)
    pb = sessions(h.port, "bob", session=sess["bob"], mode="team", party=ticket)
    assert pa.connect() and pb.connect()
    assert h.call(lambda: len(h.host.queue)) == 2
    pb.close()                                           # bob이 매칭 취소
    assert pump([pa], lambda: pa.last_error is not None and "파티" in pa.last_error)
    assert h.call(lambda: len(h.host.queue)) == 0
    # 취소된 매칭표로는 다시 들어갈 수 없다
    again = sessions(h.port, "ann", session=sess["ann"], mode="team", party=ticket)
    assert not again.connect(timeout=2)


def test_party_leave_and_disconnect(social_host):
    h, store, sess, connect = social_host
    _befriend(store, "ann", "bob")
    ann, bob = connect("ann"), connect("bob")
    ann.send(InviteSend("bob", "party"))
    assert wait(bob, lambda: last(bob, InviteReceived) is not None)
    bob.send(InviteReply(last(bob, InviteReceived).id, True))
    assert wait(ann, lambda: last(ann, PartyInfo) is not None and len(last(ann, PartyInfo).members) == 2)
    bob.send(PartyLeave())
    assert wait(ann, lambda: last(ann, PartyInfo).members == ())
    assert wait(bob, lambda: last(bob, PartyInfo).members == ())
    # 다시 파티를 만들고 파티장이 접속을 끊으면 파티가 풀린다
    ann.send(InviteSend("bob", "party"))
    assert wait(bob, lambda: sum(isinstance(m, InviteReceived) for m in bob.got) == 2)
    bob.send(InviteReply(last(bob, InviteReceived).id, True))
    assert wait(bob, lambda: len(last(bob, PartyInfo).members) == 2)
    ann.close()
    assert wait(bob, lambda: last(bob, PartyInfo).members == ())


def _make_party(connect, store, a="ann", b="bob"):
    """a가 파티장, b가 파티원인 파티를 만든다."""
    _befriend(store, a, b)
    ca, cb = connect(a), connect(b)
    ca.send(InviteSend(b, "party"))
    assert wait(cb, lambda: last(cb, InviteReceived) is not None)
    cb.send(InviteReply(last(cb, InviteReceived).id, True))
    assert wait(ca, lambda: last(ca, PartyInfo) is not None and len(last(ca, PartyInfo).members) == 2)
    return ca, cb


def test_party_kick_only_by_leader(social_host):
    """파티원 내보내기 (S-075): 파티원은 못 하고, 파티장이 하면 파티가 풀리고 내보내진 사람에게 알린다."""
    from core.protocol import PartyKick
    h, store, sess, connect = social_host
    ann, bob = _make_party(connect, store)
    bob.send(PartyKick("ann"))
    assert wait(bob, lambda: any(n.action == "party_kick" and not n.ok for n in notices(bob)))
    ann.send(PartyKick("cid"))
    assert wait(ann, lambda: any(n.code == "not_member" for n in notices(ann)))
    ann.send(PartyKick("bob"))
    assert wait(bob, lambda: last(bob, PartyInfo).members == ())
    assert wait(ann, lambda: last(ann, PartyInfo).members == ())
    assert wait(bob, lambda: any("내보냈습니다" in n.message for n in notices(bob)))


def test_party_promote_moves_leader(social_host):
    """파티장 위임 (S-075): 새 파티장이 members 맨 앞에 오고 두 사람 모두 새 PartyInfo를 받는다."""
    from core.protocol import PartyPromote
    h, store, sess, connect = social_host
    ann, bob = _make_party(connect, store)
    bob.send(PartyPromote("bob"))
    assert wait(bob, lambda: any(n.code == "not_leader" for n in notices(bob)))
    ann.send(PartyPromote("bob"))
    assert wait(ann, lambda: last(ann, PartyInfo).leader == "bob")
    assert wait(bob, lambda: last(bob, PartyInfo) == PartyInfo(("bob", "ann"), "bob"))
    # 이제 bob이 파티장: ann은 매칭을 시작하거나 내보낼 수 없고, bob은 다시 넘길 수 있다
    bob.send(PartyPromote("ann"))
    assert wait(ann, lambda: last(ann, PartyInfo).leader == "ann")


def test_social_messages_rejected_on_game_connection(social_host, sessions):
    h, store, sess, connect = social_host
    s = sessions(h.port, "ann", session=sess["ann"])
    assert s.connect()
    s.net.send(FriendRemove("bob"))
    assert pump([s], lambda: s.last_error is not None and "보낼 수 없는" in s.last_error)


def test_party_invite_only_in_team_mode():
    """파티 초대는 매칭 화면에서 2대2 팀전을 골랐을 때만 (S-073). 다른 모드면 이유 글을 돌려준다."""
    from client import social_model as sm
    assert sm.party_invite_block("team") == ""
    for mode in ("duel", "ffa", ""):
        assert "2대2 팀전" in sm.party_invite_block(mode)


def test_party_mates_under_my_nickname():
    """매칭 화면의 내 닉네임 밑 글: 나를 뺀 파티원, 파티장이면 (파티장)을 붙인다 (S-073)."""
    from client import social_model as sm
    from core.protocol import PartyInfo
    st = sm.SocialState()
    assert sm.party_mates(st, "ann") == []
    st.apply(PartyInfo(("ann", "bob"), "ann"), 0.0)
    assert sm.party_mates(st, "ann") == ["bob"]
    assert sm.party_mates(st, "bob") == ["ann (파티장)"]
    st.apply(PartyInfo((), ""), 0.0)       # 파티가 깨지면 다시 빈 목록
    assert sm.party_mates(st, "ann") == []


def test_gui_friends():
    """실제 Ursina 창에서 친구 창, 검색, 친선전 초대, 초대 알림, 파티 2대2 매칭 (tests/gui_friends.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_friends.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=200, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])


def test_gui_party():
    """실제 Ursina 창에서 대전 중 초대 확인 창, 머리 줄 파티 표시, 우클릭 위임과 내보내기 (tests/gui_party.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_party.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=200, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
