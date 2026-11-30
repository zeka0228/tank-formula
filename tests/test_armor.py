"""장갑 판정 테스트: 도탄, 치명타, 부위 파손 (14 도탄과 부위 파손).

앞부분은 core.armor만 따로, 뒷부분은 실제 수식(A), 궤적(B), 규칙(C)을 평지에서 함께 돌린다.
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from core import armor, levels, rules, trajectory
from core.protocol import Fire, FlightDone, ModuleState, Ready, Repair, ShotFired, ShotRejected, Turn, decode, encode
from core.types import ShotSpec, TankState

# 정면이 월드 -x인 탱크 (yaw 180)
TANK = TankState(1, "b", (10.0, 0.0, 5.0), 180.0, 100, 15.0)


def at(f, u, r):
    """TANK 기준 좌표 → 월드 점."""
    return armor.to_world(TANK, (f, u, r))


def d(f, u, r):
    """TANK 기준 방향 → 월드 방향."""
    return armor.dir_to_world(TANK, (f, u, r))


def down(deg):
    """정면 쪽에서 날아와 deg도 내리꽂히는 방향 (TANK 기준)."""
    a = math.radians(deg)
    return d(-math.cos(a), -math.sin(a), 0.0)


# ---------------------------------------------------------------------------
# core.armor 단독
# ---------------------------------------------------------------------------


def test_local_world_round_trip():
    p = (0.7, 1.2, -0.4)
    assert armor.to_local(TANK, armor.to_world(TANK, p)) == pytest.approx(p)
    v = (0.3, -0.5, 0.8)
    assert armor.dir_to_local(TANK, armor.dir_to_world(TANK, v)) == pytest.approx(v)


def test_local_axes_match_trajectory_basis():
    """armor의 (정면, 오른쪽)은 trajectory.basis와 같아야 수식 좌표와 맞는다."""
    for yaw in (0.0, 37.0, 90.0, 215.0):
        t = replace(TANK, yaw=yaw)
        fw, rg = trajectory.basis(yaw)
        assert armor.dir_to_world(t, (1, 0, 0)) == pytest.approx(fw)
        assert armor.dir_to_world(t, (0, 0, 1)) == pytest.approx(rg)


def test_flat_shot_on_glacis_ricochets():
    """수평으로 날아온 포탄은 75도 경사 장갑에서 튕긴다 (직선 한 줄이 통하지 않게)."""
    hit = armor.resolve(TANK, at(1.55, 0.8, 0.0), d(-1, 0, 0))
    assert (hit.part, hit.face, hit.ricochet) == ("hull", "front", True)
    assert hit.angle == pytest.approx(75.0, abs=0.01)
    assert armor.hit_damage(hit) == 10 and hit.module == ""      # 도탄도 크게 줄어든 피해는 들어간다 (S-044)


def test_glacis_penetrates_when_descending():
    """5도보다 더 내리꽂히면 경사 장갑을 관통한다 (0.75배)."""
    hit = armor.resolve(TANK, at(1.55, 0.8, 0.0), down(10))
    assert (hit.part, hit.face, hit.ricochet) == ("hull", "front", False)
    assert hit.angle == pytest.approx(65.0, abs=0.01)
    assert armor.hit_damage(hit) == 38


def test_turret_front_is_thick():
    hit = armor.resolve(TANK, at(1.4, 2.3, 0.6), d(-1, 0, 0))
    assert (hit.part, hit.face, hit.crit) == ("turret", "front", False)
    assert armor.hit_damage(hit) == 25 and hit.module == "turret"


def test_plunging_top_is_crit():
    """위에서 내리꽂는 포물선은 정수리 치명타."""
    hit = armor.resolve(TANK, at(0.0, 2.6, 0.0), down(60))
    assert (hit.part, hit.face, hit.crit, hit.ricochet) == ("turret", "top", True, False)
    assert armor.hit_damage(hit) == 75


def test_shallow_top_ricochets():
    """윗면도 너무 비스듬하면 (입사각 70도 초과) 튕긴다."""
    hit = armor.resolve(TANK, at(0.0, 2.6, 0.0), down(15))
    assert hit.face == "top" and hit.ricochet


def test_rear_is_crit():
    hit = armor.resolve(TANK, at(-1.5, 1.0, 0.0), d(1, 0, 0))
    assert (hit.part, hit.face, hit.crit) == ("hull", "rear", True)
    assert armor.hit_damage(hit) == 75 and hit.module == ""


def test_side_and_tracks():
    side = armor.resolve(TANK, at(0.0, 1.1, 1.55), d(0, 0, -1))
    assert (side.part, side.face, armor.hit_damage(side)) == ("hull", "right", 50)
    trk = armor.resolve(TANK, at(0.0, 0.5, 1.55), d(0, 0, -1))
    assert (trk.part, trk.module, armor.hit_damage(trk)) == ("tracks", "tracks", 38)


def test_barrel_never_ricochets():
    hit = armor.resolve(TANK, at(1.8, 1.8, 1.0), d(-0.2, 0, -1))
    assert hit.part == "barrel" and not hit.ricochet and hit.module == "barrel"
    assert armor.hit_damage(hit) == 25


def test_graze_counts_as_ricochet():
    """상자에 안 닿고 구 가장자리만 스치면 도탄."""
    hit = armor.resolve(TANK, at(0.5, 2.55, 1.4), d(-1, 0, 0))
    assert hit.ricochet and armor.hit_damage(hit) == 0


def test_zero_direction_does_not_crash():
    hit = armor.resolve(TANK, at(0.0, 2.6, 0.0), (0.0, 0.0, 0.0))
    assert hit.face == "top"


def test_point_lies_on_hit_face():
    hit = armor.resolve(TANK, at(0.0, 2.6, 0.0), down(60))
    assert armor.to_local(TANK, hit.point)[1] == pytest.approx(2.7)
    assert hit.normal == pytest.approx((0.0, 1.0, 0.0))


def test_ricochet_direction_reflects():
    r = armor.ricochet_direction((1.0, -1.0, 0.0), (0.0, 1.0, 0.0))
    assert r == pytest.approx((math.sqrt(0.5), math.sqrt(0.5), 0.0))


def test_damaged_cost_cap():
    assert [armor.damaged_cost_cap(c) for c in (22, 32, 45, 1)] == [16, 24, 33, 1]


def test_enabled_from_level_3():
    assert [armor.enabled(i) for i in range(1, 6)] == [False, False, True, True, True]


def test_messages():
    crit = armor.resolve(TANK, at(0.0, 2.6, 0.0), down(60))
    assert armor.hit_message(crit, "냥").startswith("치명타! 냥 포탑 윗면 ×1.5")
    assert "조준경 파손" in armor.hit_message(crit)
    ric = armor.resolve(TANK, at(1.55, 0.8, 0.0), d(-1, 0, 0))
    assert armor.hit_message(ric).startswith("도탄!") and "75°" in armor.hit_message(ric)
    assert armor.effects_message(("turret", "tracks"), 22) == \
        "궤도 파손: 이동 불가 · 조준경 파손: 미리보기 없음"
    assert armor.effects_message(("barrel",), 22) == "포신 파손: 비용 한도 16"
    assert armor.effects_message(()) == ""


def test_armor_hit_round_trips_protocol():
    hit = armor.resolve(TANK, at(0.0, 2.6, 0.0), down(60))
    from core.types import Impact
    ev = ShotFired(0, ShotSpec("t", "t"), 0.0, (0.0, 1.8, 0.0), 3, Impact("tank", 1.0, (1.0, 2.0, 3.0), 1), (), hit)
    assert decode(encode(ev)) == ev
    old = ShotFired(0, ShotSpec("t", "t"), 0.0, (0.0, 1.8, 0.0), 3, Impact("terrain", 1.0, (1.0, 2.0, 3.0)), ())
    assert decode(encode(old)).armor is None
    turn = Turn(1, 3, 60.0, ("tracks", "barrel"))
    assert decode(encode(turn)) == turn
    assert decode(encode(Turn(1, 3, 60.0))).effects == ()


# ---------------------------------------------------------------------------
# 실제 수식 + 궤적 + 규칙 (평지)
# ---------------------------------------------------------------------------


class Flat:
    """높이 0인 평지. trajectory가 쓰는 max_height도 둔다."""

    size = 120.0
    max_height = 0.0

    def height(self, x, z):
        return 0.0

    def in_bounds(self, x, z):
        return abs(x) <= 60 and abs(z) <= 60


@pytest.fixture
def flat(monkeypatch):
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: Flat())


def duel(level_id, shooter_pos=(-10.0, 0.0, 0.0), target_pos=(10.0, 0.0, 0.0), target_yaw=180.0):
    """두 탱크가 마주 본 aim 단계 상태. 0번이 +x를 보고 1번을 겨눈다."""
    s, _ = rules.new_match(1, level_id, ["A", "B"])
    for i in range(2):
        s, _ = rules.apply(s, Ready(i), 0.0)
    tanks = (replace(s.tanks[0], pos=shooter_pos, yaw=0.0), replace(s.tanks[1], pos=target_pos, yaw=target_yaw))
    return replace(s, tanks=tanks, turn_player=0)


def fire(s, x, y, z="0", pid=0, now=1.0):
    s, ev = rules.apply(s, Fire(pid, ShotSpec(x, y, z), s.turn_no), now)
    return s, ev


# 수평 직선: 포신 높이(1.8 m)로 날아가 상대 포신 끝(정면)에 맞는다
LINE = ("20*t", "0")
# 포물선 (비용 14): 약 1.9초 뒤 상대 정수리에 45도 넘게 내리꽂힌다 (x' = 9, y' = 10 - 10t)
PLUNGE = ("9*t", "10*t-5*t**2")


def test_line_vs_plunge_damage(flat):
    """같은 거리에서 직선은 두꺼운 정면에, 포물선은 정수리에 맞아 피해가 세 배 차이 난다."""
    s, ev = fire(duel(3), *LINE)
    line = ev[0]
    assert isinstance(line, ShotFired) and line.impact.kind == "tank" and line.armor is not None
    assert line.armor.face == "front" and not line.armor.crit

    s, ev = fire(duel(3), *PLUNGE)
    plunge = ev[0]
    assert plunge.impact.kind == "tank" and plunge.armor.crit and plunge.armor.face == "top"
    assert plunge.damages[0].amount == 75
    assert plunge.damages[0].amount >= 3 * line.damages[0].amount


def test_level_2_keeps_old_damage(flat):
    """레벨 1, 2는 장갑 판정 없이 예전 그대로 (직격 40 + 범위)."""
    s, ev = fire(duel(2), *PLUNGE)
    shot = ev[0]
    assert shot.armor is None and shot.impact.kind == "tank"
    assert shot.damages[0].amount > rules.DIRECT_DAMAGE


def test_tangent_matches_derivative():
    """착탄 접선은 수식의 도함수를 탱크 방향으로 돌린 것."""
    from core import formula
    comp = formula.compile_shot(ShotSpec(*PLUNGE), levels.get_level(3))
    v = trajectory.tangent_at(comp, 90.0, 2.0)
    # yaw 90: 정면 = +z. x' = 9 → z 성분, y' = 10 - 20 = -10
    assert v == pytest.approx((0.0, -10.0, 9.0), abs=1e-3)


def test_ricochet_small_damage_no_explosion(flat):
    """정면 경사 장갑에 수평으로 맞으면 도탄: 맞은 탱크만 10 (50 × 0.2), 폭발과 범위 피해, 부위 파손은 없다."""
    # 낮게 (1.8 → 0.9 m) 쏘되 거의 수평: 경사 장갑에 맞도록 상대를 조금 낮춰 둔다
    s = duel(3, target_pos=(10.0, 0.9, 0.0))
    s, ev = fire(s, "20*t", "0")
    shot = ev[0]
    assert shot.impact.kind == "tank"
    assert shot.armor.part == "hull" and shot.armor.ricochet and shot.armor.multiplier == 0.2
    assert [(d.id, d.amount) for d in shot.damages] == [(1, 10)]
    assert len(ev) == 1 and s.modules[1] == ()


def pass_turn(s, now):
    """지금 차례를 시간 초과로 넘긴다. 나온 Event도 돌려준다."""
    s = replace(s, deadline=now - 0.5, phase="aim")
    return rules.advance_time(s, now)


def test_tracks_stay_broken_then_auto_repair(flat):
    """궤도 파손은 고칠 때까지 남는다: 자기 턴 2번 동안 이동 불가, 그 뒤 저절로 고쳐진다."""
    s = duel(3, target_pos=(10.0, 1.3, 1.2))     # 포신 높이의 수평 사격이 오른쪽 궤도 높이로 가게
    s, ev = fire(s, "20*t", "0")
    shot, hit_ev = ev[0], ev[1]
    assert shot.armor.part == "tracks" and shot.armor.module == "tracks"
    assert isinstance(hit_ev, ModuleState) and hit_ev.reason == "hit" and hit_ev.broken == ("tracks",)
    assert s.modules[1] == ("tracks",)
    for pid in (0, 1):
        s, ev2 = rules.apply(s, FlightDone(pid, s.turn_no), 2.0)
    turn = next(e for e in ev2 if isinstance(e, Turn))
    assert turn.player == 1 and turn.effects == ("tracks",)
    assert s.tank(1).fuel == 0.0 and s.modules[1] == ("tracks",)      # 아직 부서진 채
    s, _ = pass_turn(s, 100.0)    # 1번 첫 파손 턴 끝 → 0번
    s, ev3 = pass_turn(s, 200.0)  # 0번 턴 끝 → 1번, 여전히 이동 불가
    assert s.turn_player == 1 and s.effects == ("tracks",) and s.tank(1).fuel == 0.0
    s, ev4 = pass_turn(s, 300.0)  # 1번 두 번째 파손 턴 끝 → 저절로 고쳐짐
    fixed = [e for e in ev4 if isinstance(e, ModuleState)]
    assert fixed and fixed[0].reason == "auto" and fixed[0].changed == ("tracks",) and fixed[0].broken == ()
    assert s.modules[1] == ()
    s, _ = pass_turn(s, 400.0)
    assert s.turn_player == 1 and s.effects == () and s.tank(1).fuel == rules.FUEL_PER_TURN


def test_repair_kit(flat):
    """R 수리: 부서진 부위를 모두 바로 고치고, 연료를 5 m 쓰고, 키트가 하나 준다. 발사는 그대로 된다."""
    s = duel(3)
    s = replace(s, modules=(("barrel", "turret"), ()), module_turns=((0, 0), ()), turn_player=1)
    s, _ = pass_turn(s, 1.0)
    assert s.turn_player == 0 and s.effects == ("barrel", "turret")
    s, ev = rules.apply(s, Repair(0), s.deadline - 1)
    state_ev = ev[0]
    assert isinstance(state_ev, ModuleState) and state_ev.reason == "repair"
    assert state_ev.changed == ("barrel", "turret") and state_ev.broken == () and state_ev.kits == 0
    assert s.modules[0] == () and s.effects == () and s.tank(0).fuel == rules.FUEL_PER_TURN - armor.REPAIR_FUEL
    # 고쳤으니 원래 한도(22)로 복잡한 식도 쏠 수 있다
    big = ("9*t+sin(t)", "10*t-5*t**2")     # 비용 19: 포신 파손 한도 16은 넘고 원래 한도 22 안
    s2, ev = fire(s, *big, now=s.deadline - 1)
    assert isinstance(ev[0], ShotFired)
    # 고칠 게 없으면 거부
    s3, ev = rules.apply(s, Repair(0), s.deadline - 1)
    assert ev[0].code == "no_damage"
    # 키트를 다 쓰면 거부 (기본 1개를 이미 썼다)
    s4 = replace(s, modules=(("tracks",), ()), module_turns=((0,), ()))
    s4, ev = rules.apply(s4, Repair(0), s.deadline - 1)
    assert ev[0].code == "no_kits" and s4.modules[0] == ("tracks",)
    # 수리 아이템을 주우면 (아이템 드롭 시스템) 다시 쓸 수 있다. 궤도를 고치면 막혀 있던 연료가 풀린다
    s4 = replace(s4, tanks=(replace(s4.tanks[0], fuel=0.0), s4.tanks[1]), effects=("tracks",))
    s4, ev = rules.add_repair_kits(s4, 0)
    assert ev[0].reason == "kit" and ev[0].kits == 1
    s4, ev = rules.apply(s4, Repair(0), s.deadline - 1)
    assert ev[0].reason == "repair" and s4.tank(0).fuel == rules.FUEL_PER_TURN - armor.REPAIR_FUEL
    # 자기 차례가 아니면 거부
    _, ev = rules.apply(s, Repair(1), s.deadline - 1)
    assert ev[0].code == "not_your_turn"


def test_rehit_resets_auto_repair(flat):
    """이미 부서진 부위를 또 맞으면 저절로 고쳐지는 시간이 처음부터 다시 간다."""
    s = duel(3, target_pos=(10.0, 1.3, 1.2))
    s = replace(s, modules=((), ("tracks",)), module_turns=((), (1,)))
    s, ev = fire(s, "20*t", "0")
    assert s.modules[1] == ("tracks",) and s.module_turns[1] == (0,)


def test_barrel_break_lowers_cost_cap(flat):
    """포신 파손 다음 턴에는 비용 한도가 22 → 16. 넘는 식은 호스트가 거부한다."""
    s = duel(3)
    s = replace(s, modules=(("barrel",), ()), module_turns=((0,), ()), turn_player=1)
    s, _ = pass_turn(s, 1.0)   # 1번 턴을 넘겨 0번 차례로
    assert s.turn_player == 0 and s.effects == ("barrel",)
    big = ("8.8*t + sin(t) + cos(t) + sin(2*t)", "10.35*t - 5*t**2 + sin(3*t) + cos(4*t)")
    s2, ev = fire(s, *big, now=s.deadline - 1)
    assert isinstance(ev[0], ShotRejected) and any(e.code == "cost_over" for e in ev[0].errors)
    s3, ev = fire(s, *PLUNGE, now=s.deadline - 1)
    assert isinstance(ev[0], ShotFired)


def test_no_module_on_spared_ally(flat):
    """아군 피해가 꺼진 팀전에서 아군을 맞히면 피해도 부위 파손도 없다."""
    s, _ = rules.new_match(1, 3, ["A", "B", "C", "D"], teams=[0, 1, 0, 1], friendly_fire=False)
    for i in range(4):
        s, _ = rules.apply(s, Ready(i), 0.0)
    tanks = list(s.tanks)
    tanks[0] = replace(tanks[0], pos=(-10.0, 0.0, 0.0), yaw=0.0)
    tanks[2] = replace(tanks[2], pos=(10.0, 1.3, 1.2), yaw=180.0)
    tanks[1] = replace(tanks[1], pos=(0.0, 0.0, 40.0))
    tanks[3] = replace(tanks[3], pos=(0.0, 0.0, -40.0))
    s = replace(s, tanks=tuple(tanks), turn_player=0)
    s, ev = fire(s, "20*t", "0")
    assert ev[0].armor is not None and ev[0].armor.module == "tracks"
    assert ev[0].damages == () and s.modules[2] == () and len(ev) == 1
