"""아이템 드롭 테스트 (15 아이템 드롭).

- 드롭 시점: 2인 3, 7, 11번째 턴 / 4인 5, 13번째 턴
- 같은 seed면 같은 자리, 같은 종류 (결정적)
- 드롭 자리 조건: 탱크에서 떨어짐, 아이템끼리 떨어짐, 맵 안
- 줍기: 회복(가득이면 안 주움), 공격력 증가(3턴, 배율), 수리 키트(최대면 안 주움)
- 네트워크: ItemsUpdate 직렬화, RemoteSession 사본 갱신
"""

from __future__ import annotations

import math
from dataclasses import replace

from core import items, rules
from core.items import ItemDrop, ItemPickup
from core.protocol import Drive, ItemsUpdate, Ready, decode, encode
from core.terrain import Terrain


def _started(names=("a", "b"), seed=7, level=1, teams=None):
    """lobby를 지나 첫 턴이 시작된 상태."""
    state, _ = rules.new_match(seed, level, list(names), teams=teams)
    for i in range(len(names)):
        state, _ = rules.apply(state, Ready(i), 0.0)
    return state


def _skip_turns(state, n, now=0.0):
    """제한 시간을 넘겨 턴을 n번 넘긴다. 마지막 상태와 모든 Event."""
    events = []
    for _ in range(n):
        now = state.deadline + 0.01
        state, ev = rules.advance_time(state, now)
        events += ev
    return state, events, now


# ---------------------------------------------------------------------------
# 드롭 시점과 개수
# ---------------------------------------------------------------------------


def test_drop_turns_two_players():
    turns = [t for t in range(1, 16) if items.is_drop_turn(t, 2)]
    assert turns == [3, 7, 11, 15]


def test_drop_turns_four_players():
    turns = [t for t in range(1, 30) if items.is_drop_turn(t, 4)]
    assert turns == [5, 13, 21, 29]


def test_drop_count_and_cap():
    assert items.drop_count(2) == 1
    assert items.drop_count(4) == 2
    assert items.max_on_map(2) == 3


def test_no_items_on_first_round():
    state = _started()
    state, events, _ = _skip_turns(state, 1)
    assert state.turn_no == 2
    assert state.items == ()
    assert not any(isinstance(e, ItemsUpdate) for e in events)


def test_item_drops_on_turn_three():
    state = _started()
    state, events, _ = _skip_turns(state, 2)
    assert state.turn_no == 3
    assert len(state.items) == 1
    upd = [e for e in events if isinstance(e, ItemsUpdate)]
    assert len(upd) == 1
    assert upd[0].items == state.items
    assert upd[0].dropped == (state.items[0].id,)
    assert state.items[0].kind in items.ITEM_KINDS
    assert state.next_item == 1


def test_drops_are_deterministic():
    a, _, _ = _skip_turns(_started(seed=11), 6)
    b, _, _ = _skip_turns(_started(seed=11), 6)
    assert a.items == b.items and len(a.items) == 2


def test_map_cap_stops_drops():
    state = _started()
    state, _, _ = _skip_turns(state, 2 + 4 * 4)    # 3, 7, 11, 15, 19번째 턴 드롭 기회 5번
    assert len(state.items) == items.max_on_map(2)


def test_four_player_drop_two():
    state = _started(names=("a", "b", "c", "d"))
    state, _, _ = _skip_turns(state, 4)
    assert state.turn_no == 5
    assert len(state.items) == 2


# ---------------------------------------------------------------------------
# 드롭 자리
# ---------------------------------------------------------------------------


def test_spots_keep_distance():
    terrain = Terrain.for_level(3, 1)
    state = _started(seed=3)
    tanks = state.tanks
    got = []
    for turn in (3, 7, 11):
        got += items.roll_drops(3, turn, terrain, tanks, got, len(got))
    assert len(got) == 3
    for it in got:
        assert terrain.in_bounds(it.pos[0], it.pos[2])
        assert abs(it.pos[1] - terrain.height(it.pos[0], it.pos[2])) < 1e-9
        assert all(math.hypot(t.pos[0] - it.pos[0], t.pos[2] - it.pos[2]) >= items.MIN_TANK_GAP for t in tanks)
    for i, a in enumerate(got):
        for b in got[i + 1:]:
            assert math.hypot(a.pos[0] - b.pos[0], a.pos[2] - b.pos[2]) >= items.MIN_ITEM_GAP


def test_spot_is_fair_between_two_tanks():
    """2인: 고른 자리는 두 탱크까지 거리 차이가 아무 후보보다 작거나 같다 (평균보다 공평)."""
    terrain = Terrain.for_level(5, 1)
    state = _started(seed=5)
    drop = items.roll_drops(5, 3, terrain, state.tanks, [], 0)[0]
    d = [math.hypot(t.pos[0] - drop.pos[0], t.pos[2] - drop.pos[2]) for t in state.tanks]
    # 탱크 사이 거리가 40 m 이상이라 무작위 자리는 대개 차이가 크다. 고른 자리는 10 m 안
    assert abs(d[0] - d[1]) < 10.0


# ---------------------------------------------------------------------------
# 줍기
# ---------------------------------------------------------------------------


def _with_item(state, kind, tank_id=0, ahead=1.5):
    """탱크 정면 ahead m 앞에 아이템을 하나 놓는다."""
    t = state.tank(tank_id)
    fx, fz = rules.forward_vector(t.yaw)
    pos = (t.pos[0] + fx * ahead, t.pos[1], t.pos[2] + fz * ahead)
    return replace(state, items=(ItemDrop(9, kind, pos),), next_item=10)


def _drive(state, pid=0, seq=1):
    return rules.apply(state, Drive(pid, 1.0, 0.0, 0.05, seq), 1.0)


def test_heal_pickup():
    state = _started()
    state = rules._replace_tank(state, replace(state.tank(0), hp=50))
    state = _with_item(state, "heal")
    state, events = _drive(state)
    assert state.tank(0).hp == 50 + items.HEAL_AMOUNT
    assert state.items == ()
    upd = [e for e in events if isinstance(e, ItemsUpdate)]
    assert upd and upd[-1].picked == ItemPickup(0, 9, "heal", upd[-1].picked.pos, 80, 0)


def test_heal_caps_at_max_hp():
    state = _started()
    state = rules._replace_tank(state, replace(state.tank(0), hp=90))
    state, _ = _drive(_with_item(state, "heal"))
    assert state.tank(0).hp == rules.MAX_HP


def test_full_hp_leaves_heal_on_map():
    state = _with_item(_started(), "heal")
    state, events = _drive(state)
    assert len(state.items) == 1
    assert not any(isinstance(e, ItemsUpdate) for e in events)


def test_far_item_not_picked():
    state = _with_item(_started(), "boost", ahead=6.0)
    state, _ = _drive(state)
    assert len(state.items) == 1


def test_only_mover_picks_up():
    """다른 탱크 옆에 있는 아이템은 그 탱크 차례가 아니면 줍지 않는다 (움직인 탱크만 줍는다)."""
    state = _with_item(_started(), "boost", tank_id=1)
    state, _ = _drive(state, pid=0)
    assert len(state.items) == 1


def test_boost_three_turns_and_damage():
    state, _ = _drive(_with_item(_started(), "boost"))
    assert state.boosts[0] == items.BOOST_TURNS
    assert items.boosted(50, 3) == 65
    assert items.boosted(75, 1) == 98      # 치명타도 만피 한 방은 아님
    assert items.boosted(10, 0) == 10
    # 자기 턴이 끝날 때마다 하나씩 준다. 상대 턴에는 줄지 않는다
    state, events, _ = _skip_turns(state, 1)
    assert state.boosts[0] == 2
    assert any(isinstance(e, ItemsUpdate) and e.boosts[0] == 2 for e in events)
    state, _, _ = _skip_turns(state, 1)
    assert state.boosts[0] == 2
    state, _, _ = _skip_turns(state, 4)
    assert state.boosts[0] == 0


def test_boost_multiplies_shot_damage(monkeypatch):
    """공격력 증가가 남은 탱크가 쏜 포탄은 피해 × 1.3."""
    from core.protocol import Damage

    def fake_damages(tanks, kind, pos, hit_id, spared=frozenset(), armor_hit=None):
        return [Damage(1, 40, 60)]

    monkeypatch.setattr(rules, "_compute_damages", fake_damages)
    state = _started(level=1)
    state = replace(state, boosts=(2, 0))
    from core.protocol import Fire, ShotFired
    from core.types import ShotSpec
    state, events = rules.apply(state, Fire(0, ShotSpec("20*t", "0"), state.turn_no), 1.0)
    fired = next(e for e in events if isinstance(e, ShotFired))
    assert fired.damages[0].amount == 52
    assert fired.damages[0].hp == 48
    assert state.tank(1).hp == 48


def test_repair_pickup_adds_kit():
    state = _started()
    before = rules.repair_kits_of(state, 0) if hasattr(rules, "repair_kits_of") else state.repair_kits[0]
    state, events = _drive(_with_item(state, "repair"))
    after = rules.repair_kits_of(state, 0) if hasattr(rules, "repair_kits_of") else state.repair_kits[0]
    assert after == before + 1
    assert state.items == ()


def test_repair_full_leaves_item():
    state = _started()
    while rules.can_take_repair(state, 0):
        state, _ = rules.add_repair_kits(state, 0, 1)
    state, _ = _drive(_with_item(state, "repair"))
    assert len(state.items) == 1


# ---------------------------------------------------------------------------
# 네트워크와 화면 문구
# ---------------------------------------------------------------------------


def test_items_update_roundtrip():
    msg = ItemsUpdate((ItemDrop(0, "heal", (1.0, 2.0, 3.0)),), (0, 3), (0,),
                      ItemPickup(1, 0, "heal", (1.0, 2.0, 3.0), 80, 0))
    assert decode(encode(msg)) == msg
    assert decode(encode(ItemsUpdate(()))) == ItemsUpdate(())


def test_remote_session_tracks_items():
    from session import RemoteSession

    s = RemoteSession.__new__(RemoteSession)
    RemoteSession.__init__(s, "127.0.0.1", 1, "a")
    state = _started()
    from core.protocol import MatchStart, Turn
    s._on_message(0.0, MatchStart(state.seed, state.level_id, state.tanks, 0))
    s._on_message(0.0, Turn(0, 3, 60.0))
    drop = ItemDrop(0, "heal", (1.0, 0.0, 1.0))
    s._on_message(0.0, ItemsUpdate((drop,), (0, 0), (0,)))
    assert s.state.items == (drop,)
    s._on_message(0.0, ItemsUpdate((), (3, 0), (), ItemPickup(0, 0, "boost", (1.0, 0.0, 1.0), 100, 3)))
    assert s.state.items == () and s.state.boosts == (3, 0)


def test_messages():
    assert items.pickup_message("heal", "a", True) == "회복 +30"
    assert "공격력 증가" in items.pickup_message("boost", "a", True)
    assert items.pickup_message("heal", "cat", False) == "cat 님이 회복 아이템을 주웠습니다"
    assert items.boost_tag(2) == "공격↑2" and items.boost_tag(0) == ""


def test_items_view_math():
    from client import items_view as iv

    assert iv.drop_height(0.0) == iv.DROP_FROM
    assert iv.drop_height(iv.DROP_TIME) == 0.0
    assert iv.drop_height(iv.DROP_TIME / 2) > iv.DROP_FROM / 2      # 처음엔 천천히
    assert abs(iv.bob_height(0.3, 1) - iv.HOVER) <= iv.BOB_AMP
    assert iv.pickup_popup("heal") == "+30 HP"
    assert set(iv.ITEM_RGB) == set(items.ITEM_KINDS)
    assert iv.map_dots([ItemDrop(2, "boost", (1.0, 0.0, -4.0))]) == [(2, "boost", 1.0, -4.0)]
