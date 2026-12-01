"""호스트의 모드별 공개 매칭, 커스텀 방, MMR 보상, 나간 사람 처리 (S-034)."""

import time

import pytest

from core.protocol import ErrorMsg, MatchOver, MatchStart, PlayerLeft, Reward, RoomInfo
from net.db import Store
from test_net import HostThread, host_factory, pump, sessions   # noqa: F401  (fixture 재사용)

# 정해진 식으로 판을 끝까지 치는 테스트라 공중 장애물(17)을 끈다 (conftest.no_obstacles, S-050)
pytestmark = pytest.mark.usefixtures("no_obstacles")


def _connect_all(ss):
    for s in ss:
        assert s.connect(), s.last_error


def _started(ss):
    return lambda: all(s.state is not None and s.state.turn_no >= 1 for s in ss)


def test_ffa_four_players_public(host_factory, sessions):
    """4인 개인전: 4명이 모이면 판이 열리고 탱크 4대, 팀 없음."""
    h = host_factory(keep=True, level_id=None)
    ss = [sessions(h.port, f"ffa{i}", mode="ffa") for i in range(4)]
    _connect_all(ss)
    assert pump(ss, _started(ss))
    st = ss[0].state
    assert len(st.tanks) == 4 and st.teams == ()
    assert sorted(s.my_id for s in ss) == [0, 1, 2, 3]


def test_modes_do_not_mix(host_factory, sessions):
    """1대1 대기자와 4인 대기자는 섞이지 않는다."""
    h = host_factory(keep=True, level_id=None)
    duel = sessions(h.port, "duelist")
    ffas = [sessions(h.port, f"f{i}", mode="ffa") for i in range(3)]
    _connect_all([duel] + ffas)
    assert pump([duel] + ffas, lambda: all(s.queue_status is not None for s in [duel] + ffas))
    time.sleep(0.3)
    assert h.call(lambda: len(h.host.rooms)) == 0
    assert pump(ffas, lambda: ffas[0].queue_status.waiting == 3)
    assert duel.queue_status.mode == "duel" and duel.queue_status.waiting == 1
    assert ffas[0].queue_status.mmr == 1500
    assert ffas[0].queue_status.mmr_gap > 0


def test_team_two_vs_two_public(host_factory, sessions):
    """2대2: 자리는 A, B, A, B, 같은 팀은 붙어서 시작."""
    h = host_factory(keep=True, level_id=None)
    ss = [sessions(h.port, f"team{i}", mode="team") for i in range(4)]
    _connect_all(ss)
    assert pump(ss, _started(ss))
    st = ss[0].state
    assert st.teams == (0, 1, 0, 1)
    start = next(e for e in ss[0].events if isinstance(e, MatchStart))
    assert start.teams == (0, 1, 0, 1) and start.friendly_fire is True


def test_bad_mode_rejected(host_factory, sessions):
    h = host_factory(keep=True)
    s = sessions(h.port, "weird", mode="battle")
    assert not s.connect(timeout=2)
    assert pump([s], lambda: s.last_error is not None)
    assert "모드" in s.last_error


def _all_ready(ss):
    """커스텀 방 대기실에서 모두 준비 완료를 누른다 (S-067)."""
    for s in ss:
        s.room_ready(True)


def test_custom_room_create_and_join(host_factory, sessions):
    """커스텀 방: 만든 사람이 코드를 받고, 친구가 코드로 들어와 모두 준비하면 판이 열린다 (ranked 아님)."""
    h = host_factory(keep=True, level_id=None)
    owner = sessions(h.port, "owner", mode="team", room="new", friendly_fire=False)
    assert owner.connect()
    assert pump([owner], lambda: owner.room_info is not None)
    code = owner.room_info.code
    assert len(code) == 4 and owner.room_info.capacity == 4 and owner.room_info.owner == "owner"
    assert owner.room_info.friendly_fire is False
    friends = [sessions(h.port, f"pal{i}", room=code.lower()) for i in range(3)]
    _connect_all(friends)
    ss = [owner] + friends
    assert pump(ss, lambda: all(s.room_info is not None and len(s.room_info.members) == 4 for s in ss))
    time.sleep(0.2)
    assert h.call(lambda: len(h.host.rooms)) == 0      # 정원이 차도 준비 전에는 시작하지 않는다 (S-067)
    _all_ready(ss)
    assert pump(ss, _started(ss))
    assert owner.state.teams == (0, 1, 0, 1) and owner.state.friendly_fire is False
    rooms = h.call(lambda: [(r.ranked, r.code, r.mode) for r in h.host.rooms])
    assert rooms == [(False, code, "team")]
    # 공개 대기열에는 아무도 없다
    assert h.call(lambda: len(h.host.queue)) == 0


def test_custom_room_bad_code_and_full(host_factory, sessions):
    h = host_factory(keep=True, level_id=None)
    s = sessions(h.port, "lost", room="ZZZZ")
    assert not s.connect(timeout=2)
    assert pump([s], lambda: s.last_error is not None) and "없습니다" in s.last_error
    a = sessions(h.port, "aaa", room="new")
    assert a.connect() and pump([a], lambda: a.room_info is not None)
    b = sessions(h.port, "bbb", room=a.room_info.code)
    assert b.connect()
    _all_ready([a, b])
    assert pump([a, b], _started([a, b]))   # 1대1 방은 둘이 차고 둘 다 준비하면 시작


def test_custom_lobby_owner_leaves(host_factory, sessions):
    """대기실에서 방장이 나가면 다음 사람이 방장, 모두 나가면 방이 없어진다."""
    h = host_factory(keep=True, level_id=None)
    a = sessions(h.port, "first", mode="ffa", room="new")
    assert a.connect() and pump([a], lambda: a.room_info is not None)
    code = a.room_info.code
    b = sessions(h.port, "second", room=code)
    assert b.connect() and pump([b], lambda: b.room_info is not None and len(b.room_info.members) == 2)
    assert b.room_info.mode == "ffa"     # 들어오는 사람의 모드와 관계없이 방의 모드
    a.close()
    assert pump([b], lambda: b.room_info.owner == "second" and b.room_info.members == ("second",))
    b.close()
    assert pump([], lambda: h.call(lambda: len(h.host.lobbies)) == 0)


def test_custom_room_ready_and_settings(host_factory, sessions):
    """S-067: 방장만 설정을 바꾸고, 설정이 바뀌면 준비가 풀리며, 모두 준비하면 그 설정으로 시작한다."""
    from core.match_settings import MatchSettings
    h = host_factory(keep=True, level_id=None)
    a = sessions(h.port, "boss", room="new")
    assert a.connect() and pump([a], lambda: a.room_info is not None)
    b = sessions(h.port, "guest", room=a.room_info.code)
    assert b.connect()
    assert pump([a, b], lambda: all(s.room_info is not None and len(s.room_info.members) == 2 for s in (a, b)))
    assert a.room_info.ready == (False, False) and a.room_info.settings == MatchSettings()
    # 손님은 설정을 바꿀 수 없다
    b.room_settings(MatchSettings(turn_time=20))
    assert pump([b], lambda: b.last_error is not None and "방장" in b.last_error)
    # 손님이 먼저 준비 → 방장이 설정을 바꾸면 준비가 풀린다
    b.room_ready(True)
    assert pump([a, b], lambda: a.room_info.ready == (False, True))
    # 목록에 없는 값은 가까운 값으로 맞춘다 (33초 → 30초, 비용 61 → 60, 체력 9999 → 300)
    a.room_settings(MatchSettings(turn_time=33, cost_cap=61, fuel=40, hp=9999))
    want = MatchSettings(turn_time=30, cost_cap=60, fuel=40, hp=300)
    assert pump([a, b], lambda: b.room_info.settings == want and b.room_info.ready == (False, False))
    # 레벨은 모두가 연 레벨까지만 (둘 다 레벨 1이라 5를 골라도 1)
    a.room_settings(MatchSettings(level=5, turn_time=30, cost_cap=60, fuel=40, hp=300))
    assert pump([a], lambda: a.room_info.settings.level == 1 and a.room_info.max_level == 1)
    # 준비 취소도 된다
    a.room_ready(True)
    assert pump([b], lambda: b.room_info.ready == (True, False))
    a.room_ready(False)
    assert pump([b], lambda: b.room_info.ready == (False, False))
    time.sleep(0.2)
    assert h.call(lambda: len(h.host.rooms)) == 0
    _all_ready([a, b])
    assert pump([a, b], _started([a, b]))
    st = a.state
    assert st.settings.turn_time == 30 and st.settings.cost_cap == 60
    assert all(t.hp == 300 and t.fuel == 40 for t in st.tanks)
    # 호스트 쪽 판도 같은 설정이다
    host_st = h.call(lambda: h.host.rooms[0].state)
    assert host_st.settings == st.settings and host_st.deadline is not None
    start = next(e for e in a.events if isinstance(e, MatchStart))
    assert start.settings.hp == 300


def test_custom_room_ready_resets_when_member_leaves(host_factory, sessions):
    """준비한 사람이 나가면 그 표시는 사라지고, 새로 들어온 사람은 준비 전이라 바로 시작하지 않는다."""
    h = host_factory(keep=True, level_id=None)
    a = sessions(h.port, "host1", room="new")
    assert a.connect() and pump([a], lambda: a.room_info is not None)
    code = a.room_info.code
    a.room_ready(True)
    b = sessions(h.port, "leaver", room=code)
    assert b.connect() and pump([a], lambda: len(a.room_info.members) == 2)
    b.close()
    assert pump([a], lambda: a.room_info.members == ("host1",) and a.room_info.ready == (True,))
    c = sessions(h.port, "newbie", room=code)
    assert c.connect() and pump([a, c], lambda: c.room_info is not None and len(c.room_info.members) == 2)
    assert c.room_info.ready == (True, False)
    time.sleep(0.2)
    assert h.call(lambda: len(h.host.rooms)) == 0
    c.room_ready(True)
    assert pump([a, c], _started([a, c]))


def test_ffa_leaver_is_destroyed_and_match_continues(host_factory, sessions):
    """4인 중 한 명이 재접속 시간을 넘기면 그 탱크만 격파 처리되고 판은 계속된다."""
    h = host_factory(keep=True, level_id=None, reconnect_window=0.3)
    ss = [sessions(h.port, f"p{i}", mode="ffa") for i in range(4)]
    _connect_all(ss)
    assert pump(ss, _started(ss))
    gone = next(s for s in ss if s.my_id == 3)
    rest = [s for s in ss if s is not gone]
    gone.close()
    assert pump(rest, lambda: all(any(isinstance(e, PlayerLeft) and e.id == 3 for e in s.events) for s in rest))
    assert rest[0].state.tanks[3].hp == 0 and rest[0].state.phase != "over"
    leavers = h.call(lambda: [r.leavers for r in h.host.rooms])
    assert leavers == [{3}]


def test_duel_ranked_reward_carries_mmr(host_factory, sessions, tmp_path):
    """실제 Store: 1대1 공개 판이 끝나면 reward에 MMR 변화와 순위가 온다."""
    store = Store(str(tmp_path / "tank.db"))
    try:
        h = host_factory(keep=True, level_id=3, store=store, reconnect_window=0.3)
        a = sessions(h.port, "alpha")
        b = sessions(h.port, "bravo")
        _connect_all([a, b])
        assert pump([a, b], _started([a, b]))
        b.close()          # bravo가 나가서 alpha 승리
        assert pump([a], lambda: a.reward is not None, timeout=10)
        assert any(isinstance(e, MatchOver) and e.winner == a.my_id for e in a.events)
        assert a.reward.ranked and a.reward.place == 1 and a.reward.mmr_delta > 0
        assert a.reward.mmr == 1500 + a.reward.mmr_delta
        store.flush()
        assert store.player_rating(store.upsert_player("bravo", "x"))[0] < 1500
    finally:
        store.close()


def test_same_level_toggle_reaches_host(host_factory, sessions):
    """hello.same_level을 켜면 대기 안내의 레벨 폭이 0("같은 레벨만")이고, 같은 레벨끼리는 그대로 묶인다 (S-059)."""
    h = host_factory(keep=True, level_id=None)
    a = sessions(h.port, "strict1", same_level=True)
    _connect_all([a])
    assert pump([a], lambda: a.queue_status is not None)
    assert a.queue_status.gap == 0
    assert h.call(lambda: h.host.queue[0].same_level) is True
    b = sessions(h.port, "loose1")
    _connect_all([b])
    assert pump([a, b], _started([a, b]))
