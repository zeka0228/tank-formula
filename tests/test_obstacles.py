"""공중 장애물과 궤적 보상 테스트 (17 공중 장애물과 궤적 보상).

1. core.obstacles 단독: 배치, 충돌(상자, 구, 움직이는 방패), 거리, 링 통과, 이동 막기
2. core.trajectory: 장애물에 닿으면 kind "obstacle"
3. core.curve: 아슬아슬, 링이 곡선 보너스와 한 합계(상한 0.4)로 묶이는지
4. core.rules: 장애물 착탄 폭발, 기뢰 큰 폭발, 장애물 보상, 비용 이월
5. 프로토콜 왕복과 예전 메시지 호환, 클라이언트 순수 계산
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from core import curve, formula, levels, obstacles, rules, trajectory
from core.obstacles import Layout, Obstacle, Ring
from core.protocol import Fire, Ready, ShotFired, Turn, decode, encode
from core.types import FormulaError, Impact, ShotSpec, TankState


class Flat:
    """높이 0인 평지 (trajectory가 쓰는 max_height 포함)."""

    size = 120.0
    max_height = 0.0

    def height(self, x, z):
        return 0.0

    def in_bounds(self, x, z):
        return abs(x) <= 60 and abs(z) <= 60


def wall_at(x=0.0, y=2.0, oid=0, half=(0.3, 3.0, 5.0), yaw=0.0) -> Obstacle:
    """x 위치에 yaw 0(두께가 x 방향)인 벽 하나."""
    return Obstacle(oid, "wall", (x, y, 0.0), half, yaw)


def compiled(x, y, z="0", level=5):
    shot = formula.compile_shot(ShotSpec(x, y, z), levels.get_level(level))
    assert not isinstance(shot, list), shot
    return shot


# ---------------------------------------------------------------------------
# 1. 배치
# ---------------------------------------------------------------------------


def test_spawn_axis_matches_rules():
    """spawn_axis는 rules._spawn_positions의 첫 탱크 각도와 같다 (가운데 벽을 그 축에 수직으로 세우려고)."""
    for seed in (1, 7, 42, 2026):
        (pos, _), _ = rules._spawn_positions(seed, 2, Flat())
        ang = math.degrees(math.atan2(pos[2], pos[0])) % 360
        assert ang == pytest.approx(obstacles.spawn_axis(seed) % 360, abs=1e-6)


def test_layout_is_deterministic_and_level_gated():
    """같은 (seed, 레벨)이면 같은 배치. 레벨 1은 비어 있고, 종류는 09 제안표의 해금 레벨을 따른다."""
    assert obstacles.layout(5, 1) == obstacles.EMPTY
    unlock = {"wall": 2, "ceiling": 3, "mine": 3, "pillar": 4, "shield": 5}
    for seed in (1, 2, 3, 99):
        for level in range(2, 6):
            a = obstacles.layout(seed, level)
            obstacles.layout.cache_clear()
            assert obstacles.layout(seed, level) == a
            kinds = {o.kind for o in a.obstacles}
            assert all(unlock[k] <= level for k in kinds)
            assert 1 <= len(a.rings) <= obstacles.LEVEL_PLAN[level][2]
            # 링은 장애물(방패 제외)과 겹치지 않는다
            for r in a.rings:
                assert all(obstacles.distance(o, r.center, 0.0) > r.radius for o in a.obstacles if o.kind != "shield")
            # 가운데 장애물은 반드시 있다
            assert a.obstacles and a.obstacles[0].kind == obstacles.LEVEL_PLAN[level][0][0]


def test_layout_stays_away_from_spawns():
    """장애물 중심은 모두 시작 반경(22 m)보다 안쪽, 서로 충분히 떨어져 있다."""
    for seed in range(1, 30):
        lay = obstacles.layout(seed, 5)
        for o in lay.obstacles:
            assert math.hypot(o.center[0], o.center[2]) < rules.SPAWN_RADIUS_MIN - 3
        scattered = lay.obstacles[1:]
        for i, a in enumerate(scattered):
            for b in scattered[i + 1:]:
                assert math.hypot(a.center[0] - b.center[0], a.center[2] - b.center[2]) >= obstacles.SCATTER_GAP - 1e-9


def test_layout_heights_follow_terrain():
    """벽은 발밑 지면보다 떠 있고, 기둥은 땅에 박혀 있다."""
    from core.terrain import Terrain
    for seed in (3, 8):
        terrain = Terrain.for_level(seed, 5)
        for o in obstacles.layout(seed, 5).obstacles:
            ground = terrain.height(o.center[0], o.center[2])
            if o.kind == "pillar":
                assert obstacles.bottom_y(o) < ground
            elif o.kind in ("wall", "shield"):
                assert obstacles.bottom_y(o) > ground


# ---------------------------------------------------------------------------
# 1-2. 충돌과 거리
# ---------------------------------------------------------------------------


def test_segment_hits_wall_box():
    """벽을 가로지르는 선분은 벽 앞면(x = -0.3)에서 닿고, 벽 위로 지나가면 안 닿는다."""
    w = wall_at()
    s = obstacles.segment_hit(w, (-1.0, 2.0, 0.0), (1.0, 2.0, 0.0), 0.0, 0.1)
    assert s == pytest.approx(0.35)
    assert obstacles.segment_hit(w, (-1.0, 6.0, 0.0), (1.0, 6.0, 0.0), 0.0, 0.1) is None
    # 옆으로 비켜 가도 안 닿는다
    assert obstacles.segment_hit(w, (-1.0, 2.0, 6.0), (1.0, 2.0, 6.0), 0.0, 0.1) is None


def test_rotated_wall_uses_its_axes():
    """yaw 90인 벽은 두께가 z 방향이다."""
    w = wall_at(yaw=90.0)
    assert obstacles.segment_hit(w, (0.0, 2.0, -1.0), (0.0, 2.0, 1.0), 0.0, 0.1) is not None
    assert obstacles.segment_hit(w, (-1.0, 2.0, 0.0), (1.0, 2.0, 0.0), 0.0, 0.1) is not None   # 판 안을 지나감
    assert obstacles.segment_hit(w, (-1.0, 2.0, 0.6), (1.0, 2.0, 0.6), 0.0, 0.1) is None


def test_mine_is_a_sphere():
    mine = Obstacle(0, "mine", (0.0, 5.0, 0.0), (1.0, 1.0, 1.0))
    s = obstacles.segment_hit(mine, (-2.0, 5.0, 0.0), (2.0, 5.0, 0.0), 0.0, 0.1)
    assert s == pytest.approx(0.25)
    assert obstacles.segment_hit(mine, (-2.0, 6.5, 0.0), (2.0, 6.5, 0.0), 0.0, 0.1) is None


def test_shield_moves_with_time():
    """방패는 c축으로 사인 왕복한다. 같은 선분이라도 시각에 따라 맞거나 안 맞는다."""
    sh = Obstacle(0, "shield", (0.0, 2.0, 0.0), (0.3, 3.0, 1.0), 0.0, swing=4.0, period=4.0)
    assert obstacles.center_at(sh, 0.0) == pytest.approx((0.0, 2.0, 0.0))
    # t = 1 (1/4 주기)에 c축(yaw 0이면 (0, 0, -1)) 방향으로 4 m
    assert obstacles.center_at(sh, 1.0) == pytest.approx((0.0, 2.0, -4.0))
    p, q = (-1.0, 2.0, 0.0), (1.0, 2.0, 0.0)
    assert obstacles.segment_hit(sh, p, q, 0.0, 0.05) is not None
    assert obstacles.segment_hit(sh, p, q, 1.0, 1.05) is None


def test_distance_and_closest_gap():
    w = wall_at()
    assert obstacles.distance(w, (0.0, 2.0, 0.0), 0.0) == 0.0
    assert obstacles.distance(w, (1.3, 2.0, 0.0), 0.0) == pytest.approx(1.0)
    assert obstacles.distance(w, (0.0, 5.0 + 0.5, 0.0), 0.0) == pytest.approx(0.5)
    lay = Layout((w,), ())
    samples = [(0.0, (-5.0, 5.8, 0.0)), (0.1, (0.0, 5.8, 0.0)), (0.2, (5.0, 5.8, 0.0)), (0.3, (5.0, 0.0, 0.0))]
    assert obstacles.closest_gap(lay, samples) == pytest.approx(0.8)
    assert obstacles.closest_gap(obstacles.EMPTY, samples) is None


def test_ring_pass():
    """링 원판을 지나가면 통과, 원 밖이나 면을 안 건너면 아니다. 같은 링은 한 번만 센다."""
    ring = Ring(0, (0.0, 5.0, 0.0), 0.0, 1.5)
    assert obstacles.ring_crossed(ring, (-0.2, 5.5, 0.3), (0.2, 5.4, 0.3))
    assert not obstacles.ring_crossed(ring, (-0.2, 7.0, 0.0), (0.2, 7.0, 0.0))
    assert not obstacles.ring_crossed(ring, (0.1, 5.0, 0.0), (0.4, 5.0, 0.0))
    lay = Layout((), (ring, Ring(1, (10.0, 5.0, 0.0), 0.0, 1.5)))
    samples = [(i * 0.1, (-2.0 + i, 5.0, 0.0)) for i in range(15)] + [(2.0, (0.0, 5.0, 0.0))]
    assert obstacles.rings_passed(lay, samples) == (0, 1)


def test_pillar_blocks_driving_but_high_wall_does_not():
    pillar = Obstacle(0, "pillar", (0.0, 11.5, 0.0), (2.0, 12.0, 2.0))
    high = Obstacle(1, "wall", (10.0, 5.0, 0.0), (0.3, 3.0, 5.0))       # 바닥 2 m... 탱크보다 낮다
    floating = Obstacle(2, "wall", (20.0, 9.0, 0.0), (0.3, 3.0, 5.0))   # 바닥 6 m: 밑으로 지나감
    lay = Layout((pillar, high, floating), ())
    assert obstacles.blocks_ground(lay, 3.0, 0.0, 0.0, 1.6)
    assert not obstacles.blocks_ground(lay, 4.0, 0.0, 0.0, 1.6)
    assert obstacles.blocks_ground(lay, 10.0, 0.0, 0.0, 1.6)
    assert not obstacles.blocks_ground(lay, 20.0, 0.0, 0.0, 1.6)


# ---------------------------------------------------------------------------
# 2. 궤적 시뮬레이션
# ---------------------------------------------------------------------------


def test_simulate_stops_at_wall():
    """수평 직선은 벽 앞에서 kind "obstacle"로 멈추고, 벽이 없으면 그대로 날아간다."""
    shot = compiled("20*t", "0")
    muzzle = (-10.0, 1.8, 0.0)
    res = trajectory.simulate_shot(shot, muzzle, 0.0, Flat(), [], 99, obstacles=(wall_at(),))
    assert res.impact.kind == "obstacle" and res.impact.tank_id is None
    assert res.impact.pos[0] == pytest.approx(-0.3, abs=1e-6)
    res2 = trajectory.simulate_shot(shot, muzzle, 0.0, Flat(), [], 99)
    assert res2.impact.kind != "obstacle"


def test_tank_in_front_of_wall_wins():
    """벽보다 앞에 있는 탱크는 먼저 맞는다."""
    shot = compiled("20*t", "0")
    tank = TankState(1, "B", (-4.0, 0.8, 0.0), 180.0, 100, 15.0)
    res = trajectory.simulate_shot(shot, (-10.0, 1.8, 0.0), 0.0, Flat(), [tank], 0, obstacles=(wall_at(),))
    assert res.impact.kind == "tank" and res.impact.tank_id == 1


# ---------------------------------------------------------------------------
# 3. 보너스 묶음
# ---------------------------------------------------------------------------


def straight(n=200):
    return [(20 * i / n, 0.0, 0.0) for i in range(n + 1)]


def test_near_and_ring_bonus_values():
    b = curve.evaluate(straight(), False, gap=0.6, rings=1)
    assert (b.near, b.ring, b.rings, b.total) == (curve.NEAR_BONUS, curve.RING_BONUS, 1, 0.2)
    assert b.gap == 0.6
    far = curve.evaluate(straight(), False, gap=1.5, rings=0)
    assert far.near == 0.0 and far.total == 0.0
    assert curve.evaluate(straight(), False).gap == -1.0     # 장애물 없는 판


def test_ring_count_is_capped():
    b = curve.evaluate(straight(), False, rings=5)
    assert b.rings == 5 and b.ring == pytest.approx(curve.RING_BONUS * curve.RING_MAX)


def test_one_pool_with_one_cap():
    """곡선 최대 + 엄폐 + 아슬아슬 + 링 2개를 다 받아도 합계는 TOTAL_MAX(0.4)."""
    circle = [(8 * math.sin(5 * t / 400), 0.0, 8 * (1 - math.cos(5 * t / 400))) for t in range(401)]
    b = curve.evaluate(circle, True, gap=0.2, rings=2)
    assert b.curve + b.cover + b.near + b.ring > curve.TOTAL_MAX
    assert b.total == pytest.approx(curve.TOTAL_MAX)
    assert curve.bonus_message(b).endswith("(상한 40%)")


def test_shape_off_skips_curve_and_cover():
    """레벨 1~2(장갑 판정 없음)는 곡선과 엄폐를 재지 않고 장애물 보상만 준다 (16대로 곡선은 레벨 3부터)."""
    side = [(20 * i / 200, 0.0, 6 * math.sin(math.pi * i / 200)) for i in range(201)]
    b = curve.evaluate(side, True, gap=0.5, rings=0, shape=False)
    assert b.curve == 0.0 and b.cover == 0.0 and not b.hidden and b.total == curve.NEAR_BONUS


def test_popup_and_message_text():
    assert curve.popup_text(curve.evaluate(straight(), False, gap=0.5)) == "아슬아슬 +10%"
    assert curve.popup_text(curve.evaluate(straight(), False, gap=0.5, rings=2)) == "링×2 +30%"
    assert curve.bonus_message(curve.evaluate(straight(), False, gap=0.5, rings=1)) == "링 +10% · 아슬아슬 +10%"


# ---------------------------------------------------------------------------
# 4. 규칙
# ---------------------------------------------------------------------------


@pytest.fixture
def flat_layout(monkeypatch):
    """평지 + 테스트가 정한 장애물 배치. set(layout)으로 바꾼다."""
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: Flat())
    box = {"layout": obstacles.EMPTY}
    monkeypatch.setattr(obstacles, "layout", lambda seed, level_id: box["layout"])

    def set_layout(lay):
        box["layout"] = lay
    return set_layout


def duel(level_id, shooter_pos=(-10.0, 0.0, 0.0), target_pos=(10.0, 0.0, 0.0)):
    """두 탱크가 마주 본 aim 단계. 0번이 +x를 본다."""
    s, _ = rules.new_match(1, level_id, ["A", "B"])
    for i in range(2):
        s, _ = rules.apply(s, Ready(i), 0.0)
    tanks = (replace(s.tanks[0], pos=shooter_pos, yaw=0.0), replace(s.tanks[1], pos=target_pos, yaw=180.0))
    return replace(s, tanks=tanks, turn_player=0)


def fire(s, x, y, z="0", pid=0, now=1.0):
    return rules.apply(s, Fire(pid, ShotSpec(x, y, z), s.turn_no), now)


def test_rules_wall_blocks_and_explodes(flat_layout):
    """벽에 막힌 포탄은 그 자리에서 터진다. 벽에서 5 m 넘게 떨어진 상대는 피해가 없다."""
    flat_layout(Layout((wall_at(x=0.0, y=2.0),), ()))
    s, ev = fire(duel(2), "20*t", "0")
    shot = ev[0]
    assert isinstance(shot, ShotFired) and shot.impact.kind == "obstacle"
    assert shot.damages == () and shot.curve is None


def test_rules_mine_blast_is_bigger(flat_layout):
    """기뢰는 기뢰 중심에서 반경 7 m로 크게 터진다. 같은 거리의 보통 폭발(5 m)이면 피해가 없는 상대도 맞는다."""
    mine = Obstacle(0, "mine", (4.0, 1.8, 0.0), (0.9, 0.9, 0.9))
    flat_layout(Layout((mine,), ()))
    s, ev = fire(duel(2), "20*t", "0")
    shot = ev[0]
    assert shot.impact.kind == "obstacle"
    target = next(d for d in shot.damages if d.id == 1)
    d = math.dist((4.0, 1.8, 0.0), (10.0, trajectory.TANK_CENTER_Y, 0.0))
    assert d > rules.SPLASH_RADIUS
    assert target.amount == round(obstacles.MINE_BLAST_MAX * (1 - d / obstacles.MINE_BLAST_RADIUS))


def test_rules_mine_is_gone_after_blast(flat_layout):
    """한 번 터진 기뢰는 그 판에서 사라진다 (S-070). 같은 식을 다시 쏘면 기뢰 자리를 지나 탱크에 맞는다."""
    mine = Obstacle(3, "mine", (4.0, 1.8, 0.0), (0.9, 0.9, 0.9))
    flat_layout(Layout((mine,), ()))
    s, ev = fire(duel(2), "20*t", "0")
    assert ev[0].impact.kind == "obstacle"
    assert s.gone_mines == frozenset({3})
    assert rules._layout(s).obstacles == ()
    # 다음 발: 같은 자리에서 같은 식 → 이번에는 기뢰가 없어 상대 탱크에 직격
    s = replace(s, phase="aim", turn_player=0, turn_no=s.turn_no + 1)
    s, ev = fire(s, "20*t", "0")
    assert ev[0].impact.kind == "tank"
    assert s.gone_mines == frozenset({3})


def test_rules_wall_stays_after_hit(flat_layout):
    """기뢰가 아닌 장애물(벽)은 맞아도 그대로 남는다."""
    flat_layout(Layout((wall_at(x=0.0, y=2.0),), ()))
    s, ev = fire(duel(2), "20*t", "0")
    assert ev[0].impact.kind == "obstacle"
    assert s.gone_mines == frozenset()
    assert len(rules._layout(s).obstacles) == 1


def test_without_keeps_rings_and_other_obstacles():
    """without은 고른 id만 빼고, 링과 나머지 장애물은 그대로 둔다. 빈 집합이면 원본 그대로."""
    a = Obstacle(0, "wall", (0.0, 2.0, 0.0), (0.3, 1.0, 3.0))
    b = Obstacle(1, "mine", (4.0, 1.8, 0.0), (0.9, 0.9, 0.9))
    ring = Ring(0, (0.0, 5.0, 0.0), 0.0)
    lay = Layout((a, b), (ring,))
    assert obstacles.without(lay, frozenset()) is lay
    assert obstacles.without(lay, {1}) == Layout((a,), (ring,))


def test_rules_near_miss_bonus_on_level_2(flat_layout):
    """레벨 2 직격도 벽 바로 위를 스치면 아슬아슬 보너스를 받는다 (장갑 판정이 없어도)."""
    # 포물선이 지나는 높이 바로 아래에 벽 윗면을 둔다
    s0 = duel(2)
    plain_state, plain = fire(s0, "9*t", "10*t-5*t**2")
    base = plain[0]
    assert base.impact.kind == "tank"
    # 포물선의 x = 0 지점(시각 약 1.07초) 높이 아래 0.5 m에 벽 윗면
    muzzle = trajectory.muzzle_position(s0.tanks[0])
    t0 = (0.0 - muzzle[0]) / 9.0
    y_mid = muzzle[1] + 10 * t0 - 5 * t0 * t0
    flat_layout(Layout((Obstacle(0, "wall", (0.0, y_mid - 0.5 - 1.0, 0.0), (0.3, 1.0, 3.0)),), ()))
    _, ev = fire(duel(2), "9*t", "10*t-5*t**2")
    shot = ev[0]
    assert shot.impact.kind == "tank" and shot.curve is not None
    assert shot.curve.near == curve.NEAR_BONUS and shot.curve.gap <= curve.NEAR_DIST
    hit = next(d for d in shot.damages if d.id == 1).amount
    assert hit == round(next(d for d in base.damages if d.id == 1).amount * (1 + curve.NEAR_BONUS))


def test_rules_ring_bonus(flat_layout):
    """수평 직선이 지나는 자리에 링을 두면 링 보너스."""
    flat_layout(Layout((), (Ring(0, (0.0, 1.8, 0.0), 0.0, 1.0),)))
    _, ev = fire(duel(2), "20*t", "0")
    shot = ev[0]
    assert shot.impact.kind == "tank" and shot.curve is not None and shot.curve.rings == 1
    assert shot.curve.total == curve.RING_BONUS


def test_no_bonus_without_obstacles_on_level_2(flat_layout):
    """장애물이 없는 판의 레벨 2 직격은 예전처럼 보너스 없음 (curve None)."""
    _, ev = fire(duel(2), "20*t", "0")
    assert ev[0].curve is None


# ---------------------------------------------------------------------------
# 4-2. 비용 이월
# ---------------------------------------------------------------------------


def test_carry_numbers():
    """이월 = (한도 - 비용) // 2, 레벨 한도의 절반과 10 중 작은 값까지."""
    assert rules.carry_limit(1) == 4 and rules.carry_limit(2) == 7
    assert rules.carry_limit(3) == 10 and rules.carry_limit(5) == 10
    assert rules.next_carry(3, 22, 4) == 9
    assert rules.next_carry(3, 22, 0) == 10
    assert rules.next_carry(1, 8, 0) == 4
    assert rules.next_carry(3, 22, 22) == 0


def test_cheap_shot_carries_to_next_own_turn(flat_layout):
    """싸게 쏘면 다음 자기 턴 Turn에 carry가 실리고, 그 턴은 한도가 늘어 비싼 식도 받아 준다."""
    level = levels.get_level(2)
    s = duel(2)
    s, ev = fire(s, "1*t", "0")                    # 아주 싼 식
    cost = ev[0].cost
    expect = rules.next_carry(2, level.cost_cap, cost)
    assert expect > 0 and rules.carry_of(s, 0) == expect
    # 상대 턴: 비행 끝 → 1번 차례 (carry 0)
    s, ev = rules.apply(s, rules.FlightDone(0, s.turn_no), 2.0)
    s, ev = rules.apply(s, rules.FlightDone(1, s.turn_no), 2.0)
    turn = next(e for e in ev if isinstance(e, Turn))
    assert turn.player == 1 and turn.carry == 0
    s, ev = fire(s, "0", "10*t", pid=1, now=3.0)
    s, ev = rules.apply(s, rules.FlightDone(0, s.turn_no), 4.0)
    s, ev = rules.apply(s, rules.FlightDone(1, s.turn_no), 4.0)
    turn = next(e for e in ev if isinstance(e, Turn))
    assert turn.player == 0 and turn.carry == expect


def test_carry_raises_cap_on_host(flat_layout, monkeypatch):
    """한도보다 비싼 식은 거부되지만, 이월이 있으면 그만큼 비싼 식까지 승인된다."""
    s = duel(1)
    cap = levels.get_level(1).cost_cap
    # 비용을 마음대로 정하는 가짜 수식 검사: 식 x의 길이가 비용
    real = formula.compile_shot

    def fake(shot, level):
        res = real(ShotSpec("10*t", "0"), levels.get_level(1))
        cost = len(shot.x)
        if cost > level.cost_cap:
            return [FormulaError("x", "cost_over", "over")]
        return replace(res, cost=cost)
    monkeypatch.setattr(formula, "compile_shot", fake)
    over = "a" * (cap + 3)
    _, ev = fire(s, over, "0")
    assert type(ev[0]).__name__ == "ShotRejected"
    s2 = replace(s, carry=(3, 0))
    _, ev = fire(s2, over, "0")
    assert isinstance(ev[0], ShotFired) and ev[0].cost == cap + 3


def test_skipped_turn_loses_carry(flat_layout):
    """쏘지 않고 시간이 지나면 이월이 사라진다 (이월은 다음 한 발에만)."""
    s = replace(duel(2), carry=(5, 0))
    s, ev = rules.advance_time(s, 1000.0)
    assert rules.carry_of(s, 0) == 0


# ---------------------------------------------------------------------------
# 5. 프로토콜과 클라이언트 순수 계산
# ---------------------------------------------------------------------------


def test_protocol_round_trip_and_old_messages():
    bonus = curve.evaluate(straight(), False, gap=0.4, rings=1)
    ev = ShotFired(0, ShotSpec("t", "0"), 0.0, (0.0, 1.8, 0.0), 3, Impact("obstacle", 1.0, (5.0, 2.0, 0.0)), (),
                   curve=bonus)
    assert decode(encode(ev)) == ev
    assert decode(encode(Turn(1, 4, 60.0, (), 7))).carry == 7
    # 예전 호스트가 보낸 메시지 (새 필드 없음)도 읽힌다
    old = encode(Turn(1, 4, 60.0)).decode().replace(',"carry":0', "")
    assert '"carry"' not in old and decode(old).carry == 0
    old_curve = curve.CurveBonus(10.0, 1.0, False, 0.05, 0.0, 0.05)
    assert decode(encode(replace(ev, curve=old_curve))).curve.rings == 0


def test_client_pure_helpers():
    pytest.importorskip("ursina")
    from client import app, obstacles_view
    verts, tris = obstacles_view.torus_mesh_data(1.5, 0.2, segments=12, sides=6)
    assert len(verts) == 72 and len(tris) == 144
    # 링 고리는 지역 x(법선) 방향 두께가 굵기 이하
    assert max(abs(v[0]) for v in verts) <= 0.2 + 1e-9
    lay = obstacles.layout(3, 4)
    dots = obstacles_view.map_dots(lay)
    assert len(dots) == len(lay.obstacles) + len(lay.rings)
    assert len({d[0] for d in dots}) == len(dots) and min(d[0] for d in dots) >= obstacles_view.MAP_ID_BASE
    level = levels.get_level(3)
    assert app.turn_level(level, (), 5).cost_cap == level.cost_cap + 5
    assert app.turn_level(level, ("barrel",), 5).cost_cap == rules.armor.damaged_cost_cap(level.cost_cap) + 5
    assert app.turn_level(level, ()) is level
    assert obstacles_view.ursina_rotation_y(30.0) == -30.0
    assert app.impact_message("obstacle", None) == "공중 장애물에 막혔습니다"


def test_items_avoid_pillars():
    """아이템은 기둥 속에 떨어지지 않는다 (avoid)."""
    import random
    from core import items
    rng = random.Random(1)
    spot = items.choose_spot(rng, Flat(), [], [], avoid=lambda x, z, y: True)
    assert spot is None
    spot = items.choose_spot(random.Random(1), Flat(), [], [], avoid=lambda x, z, y: x > 0)
    assert spot is not None and spot[0] <= 0


@pytest.mark.parametrize("level", [3, 5])
def test_gui_obstacles(level):
    """실제 Ursina 화면으로 장애물, 링, 미니맵 점이 만들어지고, 장애물 착탄 연출이 오류 없이 끝나는지 (별도 프로세스)."""
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_obstacles.py"), str(level)]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=root)
    assert result.returncode == 0 and result.stdout.strip().endswith("OK"), result.stdout[-2000:] + result.stderr[-2000:]


def test_mine_look_helpers():
    """기뢰 모습 (사용자 요청 2026-12-01): 어두운 몸체, 사방 가시 13개(위는 경고등 자리라 뺌), 빨간 등 깜빡임."""
    pytest.importorskip("ursina")
    from client import obstacles_view as ov
    dirs = ov.spike_directions()
    assert len(dirs) == 13 and all(abs(math.hypot(*d) - 1) < 1e-9 for d in dirs)
    assert (0.0, 1.0, 0.0) not in dirs
    assert sum(ov.obstacle_rgba("mine")[:3]) < 0.7          # 맵에서 가장 어두운 색
    period = 1 / ov.MINE_BLINK_HZ
    assert ov.lamp_on(0.0) and not ov.lamp_on(period * 0.6) and ov.lamp_on(period)
