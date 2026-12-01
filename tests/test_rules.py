"""rules 테스트. 담당: 에이전트 C.

테스트 항목은 08 테스트와 일정 · 테스트 계획을 따른다.
- 핫시트 한 판을 Command 목록으로 끝까지 진행, 승자 확인
- 차례가 아닌 fire, 같은 turn_no 두 번 fire 거부

수식(A)과 궤적(B)은 아직 stub일 수 있어서, 이 파일은 fake_core 픽스처로 가짜 구현을 끼운다.
가짜 compile_shot은 식을 그대로 canonical에 넣고, 가짜 simulate_shot은 x 식에 적힌
지시어("hit:1", "ground:3,4", "out", "fizzle")대로 착탄 결과를 만든다.
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from core import formula, levels, rules, trajectory
from core.protocol import (
    Aim, Drive, ErrorMsg, Fire, FlightDone, MatchOver, MatchStart, Ready,
    ShotFired, ShotRejected, TankStateUpdate, Turn, Turret,
)
from core.terrain import Terrain
from core.trajectory import basis
from core.types import CompiledShot, FormulaError, Impact, LevelSpec, ShotResult, ShotSpec

# fake_core가 바꿔 끼우기 전의 B 실제 구현 (통합 테스트용)
REAL_SIMULATE = trajectory.simulate_shot
REAL_MUZZLE = trajectory.muzzle_position

LEVEL = LevelSpec(
    id=1, name="테스트", funcs=frozenset(), allow_pow=False, allow_piecewise=False,
    allow_z=False, max_degree=1, cost_cap=10,
)


def _center(tank):
    """탱크 충돌 구 중심."""
    return (tank.pos[0], tank.pos[1] + trajectory.TANK_CENTER_Y, tank.pos[2])


def fake_compile_shot(spec, level):
    """x가 "bad"면 오류, 아니면 식 문자열을 그대로 담은 CompiledShot."""
    if spec.x == "bad":
        return [FormulaError("x", "syntax", "식을 읽을 수 없습니다", 0)]
    return CompiledShot(
        fx=lambda t: 0.0, fy=lambda t: 0.0, fz=lambda t: 0.0,
        cost=3, canonical=(spec.x, spec.y, spec.z),
    )


def fake_simulate_shot(shot, muzzle, yaw_deg, terrain, tanks, shooter_id, elev_deg=0.0, obstacles=()):
    """x 식의 지시어대로 착탄을 만든다."""
    cmd = shot.canonical[0]
    if cmd.startswith("hit:"):
        tid = int(cmd[4:])
        target = next(t for t in tanks if t.id == tid)
        impact = Impact("tank", 1.5, _center(target), tid)
    elif cmd.startswith("ground:"):
        x, z = (float(v) for v in cmd[7:].split(","))
        impact = Impact("terrain", 2.0, (x, terrain.height(x, z), z))
    elif cmd == "out":
        impact = Impact("out", 3.0, (999.0, 0.0, 0.0))
    else:
        impact = Impact("fizzle", 0.0, muzzle)
    return ShotResult(samples=[(0.0, muzzle), (impact.t, impact.pos)], impact=impact)


class FlatTerrain:
    """높이가 항상 0인 평지. 이동과 피해 테스트가 B의 실제 지형 모양에 흔들리지 않게 쓴다 (B-001)."""

    size = 120.0

    def height(self, x, z):
        return 0.0

    def in_bounds(self, x, z):
        half = self.size / 2
        return -half <= x <= half and -half <= z <= half


FLAT = FlatTerrain()


@pytest.fixture(autouse=True)
def fake_core(monkeypatch):
    """A, B의 함수와 지형을 가짜로 바꾼다. 실제 구현이 병합된 뒤에도 규칙만 따로 검증하기 위함."""
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: FLAT)
    monkeypatch.setattr(levels, "get_level", lambda level_id: LEVEL)
    monkeypatch.setattr(formula, "compile_shot", fake_compile_shot)
    monkeypatch.setattr(trajectory, "simulate_shot", fake_simulate_shot)
    monkeypatch.setattr(trajectory, "muzzle_position", lambda t: (t.pos[0], t.pos[1] + 2.0, t.pos[2]))


def started(seed=42, names=("A", "B"), now=0.0):
    """ready까지 마친 aim 단계 상태."""
    s, _ = rules.new_match(seed, 1, list(names))
    for i in range(len(names)):
        s, _ = rules.apply(s, Ready(i), now)
    return s


def finish_flight(s, now):
    """모든 플레이어의 flight_done을 보낸다."""
    events = []
    for t in s.tanks:
        s, ev = rules.apply(s, FlightDone(t.id, s.turn_no), now)
        events += ev
    return s, events


def place(s, tank_id, x, z):
    """테스트용으로 탱크를 (x, z)로 옮긴다 (평지 stub이면 y = 0)."""
    t = s.tank(tank_id)
    tanks = list(s.tanks)
    tanks[tank_id] = replace(t, pos=(x, rules._terrain(s.seed, s.level_id).height(x, z), z))
    return replace(s, tanks=tuple(tanks))


# ---------------------------------------------------------------------------
# new_match, ready
# ---------------------------------------------------------------------------


def test_new_match_lobby():
    s, ev = rules.new_match(7, 1, ["A", "B"])
    assert ev == []
    assert s.phase == "lobby" and s.turn_no == 1 and s.turn_player == 0
    assert [t.id for t in s.tanks] == [0, 1]
    assert [t.name for t in s.tanks] == ["A", "B"]
    assert all(t.hp == rules.MAX_HP and t.fuel == rules.FUEL_PER_TURN for t in s.tanks)


def test_new_match_same_seed_same_positions():
    a, _ = rules.new_match(5, 1, ["A", "B"])
    b, _ = rules.new_match(5, 1, ["A", "B"])
    c, _ = rules.new_match(6, 1, ["A", "B"])
    assert a == b
    assert a.tanks != c.tanks


def test_new_match_tanks_on_terrain_and_apart(monkeypatch):
    """시작 위치는 B의 실제 지형(Terrain) 높이에 붙어야 한다."""
    terrain = Terrain.for_level(11, 1)
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: terrain)
    s, _ = rules.new_match(11, 1, ["A", "B", "C"])
    for t in s.tanks:
        assert terrain.in_bounds(t.pos[0], t.pos[2])
        assert t.pos[1] == terrain.height(t.pos[0], t.pos[2])
    for a in s.tanks:
        for b in s.tanks:
            if a.id < b.id:
                assert math.hypot(a.pos[0] - b.pos[0], a.pos[2] - b.pos[2]) > 20


def test_new_match_needs_two_players():
    with pytest.raises(ValueError):
        rules.new_match(1, 1, ["혼자"])


def test_ready_all_starts_match():
    s, _ = rules.new_match(42, 1, ["A", "B"])
    s, ev = rules.apply(s, Ready(0), now=10)
    assert ev == [] and s.phase == "lobby"
    s, ev = rules.apply(s, Ready(0), now=10)   # 같은 ready 두 번은 영향 없음
    assert ev == [] and s.phase == "lobby"
    s, ev = rules.apply(s, Ready(1), now=10)
    assert s.phase == "aim"
    assert isinstance(ev[0], MatchStart) and ev[0].tanks == s.tanks
    assert ev[1] == Turn(0, 1, rules.TURN_TIME_LIMIT)
    assert s.deadline == 10 + rules.TURN_TIME_LIMIT


def test_unknown_player_rejected():
    s = started()
    s2, ev = rules.apply(s, Fire(5, ShotSpec("hit:1", "0"), 1), now=1)
    assert s2 == s and ev[0].type == "error" and ev[0].code == "bad_player"


def test_spec_example():
    """05 · 테스트 가능한 진행 예 그대로."""
    s, ev = rules.new_match(seed=42, level_id=1, names=["A", "B"])
    s, ev = rules.apply(s, Ready(0), now=0)
    s, ev = rules.apply(s, Ready(1), now=0)
    s, ev = rules.apply(s, Fire(0, ShotSpec("20*t", "5*t"), turn_no=1), now=1)
    assert ev[0].type == "shot_fired" and s.phase == "flying"


# ---------------------------------------------------------------------------
# fire 거부
# ---------------------------------------------------------------------------


def test_fire_not_your_turn_rejected():
    s = started()
    s2, ev = rules.apply(s, Fire(1, ShotSpec("hit:0", "0"), 1), now=1)
    assert s2 == s
    assert len(ev) == 1 and isinstance(ev[0], ErrorMsg) and ev[0].code == "not_your_turn"


def test_fire_same_turn_twice_rejected():
    s = started()
    s, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=1)
    assert isinstance(ev[0], ShotFired)
    hp_after_first = s.tank(1).hp
    # 비행 중 같은 turn_no로 다시 발사: 거부, 피해 없음
    s2, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=1.1)
    assert s2 == s and not any(isinstance(e, ShotFired) for e in ev)
    # 턴이 넘어간 뒤 늦게 도착한 같은 발사: Event 없이 무시
    s, _ = finish_flight(s, now=3)
    assert s.turn_no == 2
    s3, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=3.5)
    assert s3 == s and ev == []
    assert s.tank(1).hp == hp_after_first


def test_fire_in_lobby_rejected():
    s, _ = rules.new_match(42, 1, ["A", "B"])
    s2, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=0)
    assert s2 == s and ev[0].code == "bad_phase"


def test_fire_formula_error_keeps_turn():
    s = started()
    s2, ev = rules.apply(s, Fire(0, ShotSpec("bad", "0"), 1), now=1)
    assert s2 == s
    assert isinstance(ev[0], ShotRejected) and ev[0].errors[0].code == "syntax"
    # 고쳐서 다시 쏘면 된다
    s2, ev = rules.apply(s2, Fire(0, ShotSpec("hit:1", "0"), 1), now=2)
    assert isinstance(ev[0], ShotFired)


# ---------------------------------------------------------------------------
# 피해
# ---------------------------------------------------------------------------


def test_direct_hit_damage_70():
    s = started()
    s, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=1)
    fired = ev[0]
    assert fired.shooter == 0 and fired.cost == 3 and fired.impact.kind == "tank"
    # 직격 40 + 구 중심에 맞았으므로 범위 30
    assert [(d.id, d.amount, d.hp) for d in fired.damages] == [(1, 70, 30)]
    assert s.tank(1).hp == 30 and s.tank(0).hp == 100


def test_splash_damage_by_distance():
    s = started()
    s = place(s, 1, 10.0, 0.0)
    b = s.tank(1)
    # 구 중심(바닥 + 1 m)에서 수평으로 2.5 m 떨어진 지면 착탄 → 평지에서는 d = √(2.5² + 1²)
    s, ev = rules.apply(s, Fire(0, ShotSpec("ground:12.5,0", "0"), 1), now=1)
    d = math.dist(_center(b), ev[0].impact.pos)
    expected = round(30 * (1 - d / 5))
    assert ev[0].damages[0].id == 1 and ev[0].damages[0].amount == expected
    assert s.tank(1).hp == 100 - expected


def test_self_damage():
    s = started()
    a = s.tank(0)
    s, ev = rules.apply(s, Fire(0, ShotSpec(f"ground:{a.pos[0] + 1},{a.pos[2]}", "0"), 1), now=1)
    assert [d.id for d in ev[0].damages] == [0]
    assert s.tank(0).hp < 100


def test_out_and_fizzle_no_damage():
    s = started()
    s1, ev = rules.apply(s, Fire(0, ShotSpec("out", "0"), 1), now=1)
    assert ev[0].impact.kind == "out" and ev[0].damages == ()
    s2, ev = rules.apply(s, Fire(0, ShotSpec("fizzle", "0"), 1), now=1)
    assert ev[0].impact.kind == "fizzle" and ev[0].damages == ()
    assert s1.tanks == s.tanks and s2.tanks == s.tanks


# ---------------------------------------------------------------------------
# 턴 진행과 제한 시간
# ---------------------------------------------------------------------------


def test_flight_done_from_all_advances_turn():
    s = started()
    s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 1), now=0.5)
    assert s.tank(0).fuel < rules.FUEL_PER_TURN
    s, _ = rules.apply(s, Fire(0, ShotSpec("out", "0"), 1), now=1)
    s, ev = rules.apply(s, FlightDone(0, 1), now=4)
    assert ev == [] and s.phase == "flying"      # 한 명만으로는 안 넘어감
    s, ev = rules.apply(s, FlightDone(1, 1), now=4)
    assert s.phase == "aim" and s.turn_player == 1 and s.turn_no == 2
    assert ev[-1] == Turn(1, 2, rules.TURN_TIME_LIMIT)
    assert s.tank(1).fuel == rules.FUEL_PER_TURN
    assert s.deadline == 4 + rules.TURN_TIME_LIMIT


def test_stale_flight_done_ignored():
    s = started()
    s2, ev = rules.apply(s, FlightDone(0, 1), now=1)   # aim 단계에서 온 flight_done
    assert s2 == s and ev == []


def test_flight_timeout_advances_without_acks():
    s = started()
    s, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=10)
    impact_t = ev[0].impact.t
    s2, ev = rules.advance_time(s, 10 + impact_t + rules.FLIGHT_GRACE - 0.01)
    assert s2 == s and ev == []
    s2, ev = rules.advance_time(s, 10 + impact_t + rules.FLIGHT_GRACE)
    assert s2.phase == "aim" and s2.turn_player == 1 and isinstance(ev[-1], Turn)


def test_turn_timeout_skips_player():
    s = started(now=0)
    s2, ev = rules.advance_time(s, rules.TURN_TIME_LIMIT - 0.01)
    assert s2 == s and ev == []
    s2, ev = rules.advance_time(s, rules.TURN_TIME_LIMIT)
    assert s2.turn_player == 1 and s2.turn_no == 2 and s2.phase == "aim"
    assert ev[-1] == Turn(1, 2, rules.TURN_TIME_LIMIT)


def test_late_fire_after_deadline_ignored():
    """마감이 지난 뒤 도착한 fire는 apply가 먼저 턴을 넘기므로 turn_no가 달라 무시된다."""
    s = started(now=0)
    s, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=rules.TURN_TIME_LIMIT + 1)
    assert s.turn_player == 1 and s.turn_no == 2
    assert not any(isinstance(e, ShotFired) for e in ev)
    assert isinstance(ev[-1], Turn)


# ---------------------------------------------------------------------------
# drive, aim
# ---------------------------------------------------------------------------


def test_drive_moves_forward_and_uses_fuel():
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    s, ev = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 7), now=1)
    t = s.tank(0)
    assert t.pos[0] == pytest.approx(0.5) and t.pos[2] == pytest.approx(0.0)
    assert t.fuel == pytest.approx(rules.FUEL_PER_TURN - 0.5)
    assert ev == [TankStateUpdate(0, t.pos, t.yaw, t.fuel, 7)]


@pytest.mark.parametrize("yaw", [0.0, 37.0, 90.0, 200.0])
def test_forward_matches_trajectory_basis(yaw):
    """이동 방향과 포탄의 정면 방향(B의 basis)이 같아야 한다."""
    (fx, _, fz), _ = basis(yaw)
    assert rules.forward_vector(yaw) == pytest.approx((fx, fz))


def test_drive_direction_follows_yaw():
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=90.0))
    s, _ = rules.apply(s, Drive(0, -1.0, 0.0, 0.1, 1), now=1)   # 후진
    fx, fz = rules.forward_vector(90.0)
    assert s.tank(0).pos[0] == pytest.approx(-fx * 0.5)
    assert s.tank(0).pos[2] == pytest.approx(-fz * 0.5)


def test_drive_steer_rotates():
    s = started()
    yaw0 = s.tank(0).yaw
    s, _ = rules.apply(s, Drive(0, 0.0, 1.0, 0.1, 1), now=1)
    assert s.tank(0).yaw == pytest.approx((yaw0 + 6.0) % 360)
    assert s.tank(0).fuel == rules.FUEL_PER_TURN


def test_drive_no_fuel_only_rotates():
    s = started()
    s = rules._replace_tank(s, replace(s.tank(0), fuel=0.0))
    pos0, yaw0 = s.tank(0).pos, s.tank(0).yaw
    s, _ = rules.apply(s, Drive(0, 1.0, -1.0, 0.1, 1), now=1)
    assert s.tank(0).pos == pos0
    assert s.tank(0).yaw == pytest.approx((yaw0 - 6.0) % 360)


def test_drive_limited_by_remaining_fuel():
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0, fuel=0.2))
    s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 1), now=1)
    assert s.tank(0).pos[0] == pytest.approx(0.2) and s.tank(0).fuel == 0.0


def test_full_fuel_drive_distance():
    """연료 15 m를 다 쓰면 정확히 15 m 가고 멈춘다 (0.1초 × 30번 = 15 m, 그다음은 제자리)."""
    s = started()
    s = place(s, 0, -10.0, 0.0)
    s = place(s, 1, 40.0, 40.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    for i in range(40):
        s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, i), now=1)
    assert s.tank(0).pos[0] == pytest.approx(5.0)
    assert s.tank(0).fuel == pytest.approx(0.0)


@pytest.mark.parametrize("dt", [0.0, -0.1, 0.11, float("nan")])
def test_drive_bad_dt_rejected(dt):
    s = started()
    s2, ev = rules.apply(s, Drive(0, 1.0, 0.0, dt, 1), now=1)
    assert s2 == s and ev[0].code == "bad_drive"


def test_drive_throttle_clamped():
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    s, _ = rules.apply(s, Drive(0, 5.0, 0.0, 0.1, 1), now=1)
    assert s.tank(0).pos[0] == pytest.approx(0.5)


def test_drive_not_your_turn():
    s = started()
    s2, ev = rules.apply(s, Drive(1, 1.0, 0.0, 0.1, 1), now=1)
    assert s2 == s and ev[0].code == "not_your_turn"


def test_drive_blocked_by_other_tank():
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = place(s, 1, 2 * trajectory.TANK_RADIUS + 0.3, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    s, ev = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 3), now=1)
    assert s.tank(0).pos[0] == 0.0 and s.tank(0).fuel == rules.FUEL_PER_TURN
    assert ev[0].ack_seq == 3     # 취소돼도 보정용 상태는 보낸다


def test_drive_blocked_at_map_edge():
    s = started()
    half = rules._terrain(s.seed, s.level_id).size / 2
    s = place(s, 0, half - 0.1, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 1), now=1)
    assert s.tank(0).pos[0] == pytest.approx(half - 0.1)


class _RampTerrain:
    """x > 0 쪽이 기울기 slope(높이/거리)인 경사면, x ≤ 0은 평지."""

    size = 120.0

    def __init__(self, slope):
        self.slope = slope

    def height(self, x, z):
        return max(0.0, x) * self.slope

    def in_bounds(self, x, z):
        return abs(x) <= 60 and abs(z) <= 60


@pytest.mark.parametrize("deg, moves", [(30.0, True), (40.0, False)])
def test_drive_slope_limit(monkeypatch, deg, moves):
    terrain = _RampTerrain(math.tan(math.radians(deg)))
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: terrain)
    s = started()
    s = place(s, 0, 0.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=0.0))
    s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 1), now=1)
    if moves:
        assert s.tank(0).pos[0] == pytest.approx(0.5)
        assert s.tank(0).pos[1] == pytest.approx(terrain.height(0.5, 0))
    else:
        assert s.tank(0).pos[0] == 0.0


def test_drive_downhill_always_allowed(monkeypatch):
    terrain = _RampTerrain(math.tan(math.radians(60)))
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: terrain)
    s = started()
    s = place(s, 0, 1.0, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), yaw=180.0))   # -x 쪽(내리막)으로
    s, _ = rules.apply(s, Drive(0, 1.0, 0.0, 0.1, 1), now=1)
    assert s.tank(0).pos[0] == pytest.approx(0.5)


def test_aim_sets_yaw_without_fuel():
    s = started()
    s, ev = rules.apply(s, Aim(0, 370.0), now=1)
    assert s.tank(0).yaw == pytest.approx(10.0)
    assert s.tank(0).fuel == rules.FUEL_PER_TURN
    assert isinstance(ev[0], TankStateUpdate)
    s2, ev = rules.apply(s, Aim(1, 0.0), now=1)
    assert s2 == s and ev[0].code == "not_your_turn"


def test_fire_uses_tank_yaw_and_muzzle():
    s = started()
    s, _ = rules.apply(s, Aim(0, 33.0), now=1)
    s, ev = rules.apply(s, Fire(0, ShotSpec("out", "0"), 1), now=2)
    a = s.tank(0)
    assert ev[0].yaw == 33.0 and ev[0].muzzle == (a.pos[0], a.pos[1] + 2.0, a.pos[2])


# ---------------------------------------------------------------------------
# 승패와 한 판 전체
# ---------------------------------------------------------------------------


def run(commands, seed=42, names=("A", "B")):
    """(Command, now) 목록을 처음부터 끝까지 넣고 (마지막 상태, 전체 Event)를 돌려준다."""
    s, events = rules.new_match(seed, 1, list(names))
    for cmd, now in commands:
        s, ev = rules.apply(s, cmd, now)
        events += ev
    return s, events


def hotseat_commands():
    """A가 B를 두 번 직격해서 이기는 한 판. 중간에 B는 빗나가고, A는 한 번 수식 오류를 낸다."""
    return [
        (Ready(0), 0), (Ready(1), 0),
        # 턴 1: A가 조금 움직이고 수식 오류 뒤 직격 (B HP 30)
        (Drive(0, 1.0, 0.2, 0.1, 1), 1), (Drive(0, 1.0, 0.2, 0.1, 2), 1.1),
        (Fire(0, ShotSpec("bad", "0"), 1), 2),
        (Fire(0, ShotSpec("hit:1", "0"), 1), 3),
        (FlightDone(0, 1), 5), (FlightDone(1, 1), 5),
        # 턴 2: B가 지도 밖으로 빗나감
        (Aim(1, 45.0), 6),
        (Fire(1, ShotSpec("out", "0"), 2), 7),
        (Fire(1, ShotSpec("hit:0", "0"), 2), 7.1),    # 비행 중 중복 발사 → 거부
        (FlightDone(0, 2), 11), (FlightDone(1, 2), 11),
        # 턴 3: A의 차례가 아닌 B의 발사 → 거부, 그다음 A가 직격으로 마무리
        (Fire(1, ShotSpec("hit:0", "0"), 3), 12),
        (Fire(0, ShotSpec("hit:1", "0"), 3), 13),
        (FlightDone(0, 3), 15), (FlightDone(1, 3), 15),
    ]


def test_hotseat_full_match_by_commands():
    s, events = run(hotseat_commands())
    assert s.phase == "over" and s.winner == 0
    assert s.tank(1).hp == 0 and s.tank(0).hp == 100
    assert events[-1] == MatchOver(0, 0, (1, 2))   # S-032: 이긴 팀(개인전은 탱크 id)과 순위
    fired = [e for e in events if isinstance(e, ShotFired)]
    assert [f.shooter for f in fired] == [0, 1, 0]
    turns = [e.turn_no for e in events if isinstance(e, Turn)]
    assert turns == [1, 2, 3]
    assert sum(isinstance(e, ShotRejected) for e in events) == 1
    codes = [e.code for e in events if isinstance(e, ErrorMsg)]
    assert codes == ["bad_phase", "not_your_turn"]


def test_hotseat_deterministic():
    assert run(hotseat_commands()) == run(hotseat_commands())


def test_commands_after_over_rejected():
    s, _ = run(hotseat_commands())
    s2, ev = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), s.turn_no), now=20)
    assert s2 == s and ev[0].code == "bad_phase"
    s3, ev = rules.advance_time(s, 10_000)
    assert s3 == s and ev == []


def test_draw_when_all_destroyed():
    s = started()
    # 두 탱크를 붙여 놓고 HP를 낮춘 뒤 사이에 착탄 → 둘 다 파괴, 무승부
    s = place(s, 0, 0.0, 0.0)
    s = place(s, 1, 3.4, 0.0)
    s = rules._replace_tank(s, replace(s.tank(0), hp=5))
    s = rules._replace_tank(s, replace(s.tank(1), hp=5))
    s, ev = rules.apply(s, Fire(0, ShotSpec("ground:1.7,0", "0"), 1), now=1)
    assert {d.id for d in ev[0].damages} == {0, 1}
    s, ev = finish_flight(s, now=4)
    assert s.phase == "over" and s.winner is None and ev[-1] == MatchOver(None, None, (1, 1))   # S-032: 공동 순위


def test_three_players_skip_destroyed():
    s = started(names=("A", "B", "C"))
    s = rules._replace_tank(s, replace(s.tank(1), hp=10))
    s, _ = rules.apply(s, Fire(0, ShotSpec("hit:1", "0"), 1), now=1)
    assert s.tank(1).hp == 0
    s, ev = finish_flight(s, now=4)
    assert s.phase == "aim" and s.turn_player == 2    # 파괴된 B는 건너뜀


def test_fire_with_real_trajectory_and_terrain(monkeypatch):
    """B의 실제 지형과 궤적으로 A가 B를 포물선으로 맞히면 직격 피해가 들어간다.

    수식(A)은 아직 가짜라서, 포신 끝에서 B 충돌 구 중심까지 t = 1에 닿는 포물선을 직접 만든다.
    """
    terrain = Terrain.for_level(42, 1)
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: terrain)
    monkeypatch.setattr(trajectory, "simulate_shot", REAL_SIMULATE)
    monkeypatch.setattr(trajectory, "muzzle_position", REAL_MUZZLE)
    s = started()
    a, b = s.tank(0), s.tank(1)
    # A가 B를 정면으로 바라보게 한다
    yaw = math.degrees(math.atan2(b.pos[2] - a.pos[2], b.pos[0] - a.pos[0]))
    s, _ = rules.apply(s, Aim(0, yaw), now=1)
    m = REAL_MUZZLE(s.tank(0))
    target = _center(b)
    dist = math.hypot(target[0] - m[0], target[2] - m[2])
    dy = target[1] - m[1]
    peak = 30.0   # 가운데 언덕을 넘도록 높게

    def compile_arc(spec, level):
        return CompiledShot(
            fx=lambda t: dist * t,
            fy=lambda t: dy * t + 4 * peak * t * (1 - t),
            fz=lambda t: 0.0,
            cost=5, canonical=(spec.x, spec.y, spec.z),
        )

    monkeypatch.setattr(formula, "compile_shot", compile_arc)
    s, ev = rules.apply(s, Fire(0, ShotSpec("arc", "arc"), 1), now=2)
    fired = ev[0]
    assert isinstance(fired, ShotFired)
    assert fired.impact.kind == "tank" and fired.impact.tank_id == 1
    hit = {d.id: d for d in fired.damages}
    assert hit[1].amount >= rules.DIRECT_DAMAGE and s.tank(1).hp == hit[1].hp


# ---------------------------------------------------------------------------
# S-032: 4인 개인전, 2대2 팀전
# ---------------------------------------------------------------------------

from core.protocol import Damage   # noqa: E402
from core.rules import placements   # noqa: E402


def _start(names, teams=None, ff=True):
    """lobby를 지나 첫 턴까지 진행한 상태."""
    s, _ = rules.new_match(42, 1, names, teams, ff)
    for i in range(len(names)):
        s, _ = rules.apply(s, Ready(i), 0.0)
    return s


def _kill(s, ids, turn):
    """ids 탱크를 turn에 격파된 것으로 만든다 (테스트 편의)."""
    tanks = list(s.tanks)
    out = list(s.out_turn)
    for i in ids:
        tanks[i] = replace(tanks[i], hp=0)
        out[i] = turn
    return replace(s, tanks=tuple(tanks), out_turn=tuple(out))


def test_team_match_start_carries_teams():
    s, _ = rules.new_match(42, 1, ["a", "b", "c", "d"], (0, 1, 0, 1), False)
    s2, ev = s, []
    for i in range(4):
        s2, ev = rules.apply(s2, Ready(i), 0.0)
    start = ev[0]
    assert start.teams == (0, 1, 0, 1) and start.friendly_fire is False
    assert s2.n_teams == 2 and s2.team_last == (-1, -1)


def test_bad_teams_rejected():
    with pytest.raises(ValueError):
        rules.new_match(1, 1, ["a", "b"], (0, 0))          # 한 팀뿐
    with pytest.raises(ValueError):
        rules.new_match(1, 1, ["a", "b", "c"], (0, 2, 2))  # 번호에 빈틈


def test_teammates_spawn_close_and_teams_apart():
    """2대2: 같은 팀은 가깝게, 다른 팀은 멀리 시작한다."""
    s, _ = rules.new_match(7, 1, ["a", "b", "c", "d"], (0, 1, 0, 1))
    d = lambda i, j: math.dist((s.tanks[i].pos[0], s.tanks[i].pos[2]), (s.tanks[j].pos[0], s.tanks[j].pos[2]))
    assert d(0, 2) < d(0, 1) and d(1, 3) < d(1, 2)


def test_team_turns_alternate_teams_and_rotate_members():
    """팀 턴 순서: A1 → B1 → A2 → B2 → A1, 한 명이 빠지면 그 팀 남은 사람이 연달아 맡는다."""
    s = _start(["a1", "b1", "a2", "b2"], (0, 1, 0, 1))
    order = [s.turn_player]
    for _ in range(4):
        s, _ = rules._end_turn(s, 0.0)
        order.append(s.turn_player)
    assert order == [0, 1, 2, 3, 0]
    s = _kill(s, [2], 5)                                  # A팀 a2 격파
    seq = []
    for _ in range(4):
        s, _ = rules._end_turn(s, 0.0)
        seq.append(s.turn_player)
    assert seq == [1, 0, 3, 0]                           # B, A(a1), B, A(a1)


def test_ffa_turns_skip_dead():
    s = _start(["a", "b", "c", "d"])
    s = _kill(s, [1], 1)
    s, _ = rules._end_turn(s, 0.0)
    assert s.turn_player == 2


def test_team_win_when_other_team_wiped():
    s = _start(["a1", "b1", "a2", "b2"], (0, 1, 0, 1))
    s = _kill(s, [1, 3], 3)
    s = _kill(s, [2], 2)                                  # 이긴 팀도 한 명은 잃음
    s, ev = rules._end_turn(s, 0.0)
    assert s.phase == "over"
    assert ev[-1] == MatchOver(0, 0, (1, 2, 1, 2))


def test_team_not_over_while_member_alive():
    s = _start(["a1", "b1", "a2", "b2"], (0, 1, 0, 1))
    s = _kill(s, [1], 1)
    s, _ = rules._end_turn(s, 0.0)
    assert s.phase == "aim"


def test_ffa_placements_by_elimination_turn():
    """4인: 늦게 격파될수록 좋은 순위, 같은 턴이면 공동."""
    s = _start(["a", "b", "c", "d"])
    s = _kill(s, [3], 2)
    s = _kill(s, [0, 1], 5)
    assert placements(s) == (2, 2, 1, 4)


def test_ffa_draw_all_same_turn():
    s = _start(["a", "b", "c", "d"])
    s = _kill(s, [0, 1, 2, 3], 4)
    s, ev = rules._end_turn(s, 0.0)
    assert ev[-1] == MatchOver(None, None, (1, 1, 1, 1))


def test_friendly_fire_off_spares_team():
    """아군 피해를 끄면 같은 팀(자기 포함)은 범위 피해를 받지 않는다."""
    s = _start(["a1", "b1", "a2", "b2"], (0, 1, 0, 1), ff=False)
    spared = rules._spared(s, 0)
    assert spared == frozenset({0, 2})
    pos = s.tanks[2].pos
    center = (pos[0], pos[1] + trajectory.TANK_CENTER_Y, pos[2])
    assert rules._compute_damages(s.tanks, "terrain", center, None, spared) == []
    assert rules._compute_damages(s.tanks, "terrain", center, None)[0].id == 2   # 켜면 맞는다


def test_fire_records_out_turn():
    """실제 발사로 격파되면 out_turn에 그 턴이 남는다."""
    s = _start(["a", "b", "c", "d"])
    tanks = list(s.tanks)
    tanks[1] = replace(tanks[1], hp=1)
    s = replace(s, tanks=tuple(tanks))
    target = s.tanks[1].pos
    real = rules._compute_damages
    try:
        rules._compute_damages = lambda tanks, kind, pos, hit, spared=frozenset(), armor_hit=None: [Damage(1, 1, 0)]
        s, ev = rules.apply(s, Fire(0, ShotSpec("t", "0"), s.turn_no), 0.0)
    finally:
        rules._compute_damages = real
    assert s.out_turn[1] == 1 and s.tanks[1].hp == 0


def test_turret_sets_angles_without_fuel_and_clamps():
    """방향키 포탑 명령 (S-041): 자기 차례에만, 연료는 그대로, 각은 감고 높낮이는 자른다."""
    s = started()
    s, ev = rules.apply(s, Turret(0, 200.0, 90.0), now=1)
    a = s.tank(0)
    assert a.turret == pytest.approx(-160.0) and a.elev == trajectory.ELEV_MAX
    assert a.fuel == rules.FUEL_PER_TURN
    assert isinstance(ev[0], TankStateUpdate) and ev[0].turret == a.turret and ev[0].elev == a.elev
    s, _ = rules.apply(s, Turret(0, 10.0, -50.0), now=1)
    assert s.tank(0).elev == trajectory.ELEV_MIN
    s2, ev = rules.apply(s, Turret(1, 0.0, 0.0), now=1)
    assert s2 == s and ev[0].code == "not_your_turn"
    s3, ev = rules.apply(s, Turret(0, float("nan"), 0.0), now=1)
    assert s3 == s and ev[0].code == "bad_aim"


def test_fire_uses_barrel_direction(monkeypatch):
    """발사는 포신 방향 (차체 yaw + 포탑 각, 높낮이)으로 계산하고 shot_fired에 담는다."""
    seen = {}

    def spy(shot, muzzle, yaw_deg, terrain, tanks, shooter_id, elev_deg=0.0, obstacles=()):
        seen.update(yaw=yaw_deg, elev=elev_deg, muzzle=muzzle)
        return fake_simulate_shot(shot, muzzle, yaw_deg, terrain, tanks, shooter_id, elev_deg)

    s = started()
    s, _ = rules.apply(s, Aim(0, 30.0), now=1)
    s, _ = rules.apply(s, Turret(0, 15.0, 20.0), now=1)
    monkeypatch.setattr(trajectory, "simulate_shot", spy)
    s, ev = rules.apply(s, Fire(0, ShotSpec("out", "0"), 1), now=2)
    assert seen["yaw"] == pytest.approx(45.0) and seen["elev"] == pytest.approx(20.0)
    assert ev[0].yaw == pytest.approx(45.0) and ev[0].elev == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# 판 설정 (S-068): 커스텀 방의 턴 시간, 비용 한도, 연료, 체력
# ---------------------------------------------------------------------------


def test_match_settings_change_rules():
    """설정한 체력, 연료로 시작하고 턴 시간과 비용 한도가 규칙에 그대로 쓰인다."""
    from core.match_settings import MatchSettings
    ms = MatchSettings(turn_time=20, cost_cap=60, fuel=5, hp=200)
    s, _ = rules.new_match(1, 1, ["a", "b"], settings=ms)
    assert all(t.hp == 200 and t.fuel == 5.0 for t in s.tanks)
    s, _ = rules.apply(s, Ready(0), now=0)
    s, ev = rules.apply(s, Ready(1), now=10)
    assert ev[0].settings == ms and ev[1] == Turn(0, 1, 20.0)
    assert s.deadline == 30
    assert rules.level_spec(s).cost_cap == 60
    assert rules.carry_limit(1, 60) == rules.CARRY_MAX
    # 시간이 지나면 다음 턴도 20초, 연료도 5
    s, ev = rules.advance_time(s, 30)
    assert ev[-1] == Turn(1, 2, 20.0) and s.tank(1).fuel == 5.0


def test_match_settings_default_is_public_rules():
    """기본 설정은 공개 매칭 상수와 같다 (레벨 기본 한도 그대로)."""
    s, _ = rules.new_match(1, 2, ["a", "b"])
    assert rules.level_spec(s).cost_cap == levels.get_level(2).cost_cap
    assert rules.max_hp(s) == rules.MAX_HP and rules.turn_time(s) == rules.TURN_TIME_LIMIT
