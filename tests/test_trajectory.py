"""trajectory 테스트. 담당: 에이전트 B.

테스트 항목은 08 테스트와 일정 · 테스트 계획을 따른다.
수식은 에이전트 A의 구현을 기다리지 않고 CompiledShot에 람다를 직접 넣어 만든다.
"""

from __future__ import annotations

import math
import time

import pytest

import core.trajectory as tr
from core.terrain import Terrain
from core.trajectory import (BARREL_LENGTH, MAX_SEG, MUZZLE_HEIGHT, T_MAX, TANK_RADIUS,
                             muzzle_position, simulate_shot)
from core.types import CompiledShot, TankState


def shot(fx, fy=lambda t: 0.0, fz=lambda t: 0.0) -> CompiledShot:
    """테스트용 CompiledShot. 비용과 정규화 식은 시뮬레이션에 쓰지 않는다."""
    return CompiledShot(fx=fx, fy=fy, fz=fz, cost=0, canonical=("", "", ""))


def tank(id_, x, z, yaw=0.0, y=0.0) -> TankState:
    return TankState(id=id_, name=f"T{id_}", pos=(x, y, z), yaw=yaw, hp=100, fuel=15.0)


FLAT = Terrain(0, hill_scale=0.0)


class WallTerrain(Terrain):
    """평지 위 x0 ≤ x ≤ x0+thick 구간에 높이 height인 벽이 있는 지형 (터널 테스트용)."""

    def __init__(self, x0=20.0, thick=1.0, height=30.0):
        super().__init__(0, hill_scale=0.0)
        self.x0, self.thick, self.wall_h = x0, thick, height
        self.max_height = height

    def height(self, x, z):
        return self.wall_h if self.x0 <= x <= self.x0 + self.thick else 0.0


def fire(s, shooter, others=(), terrain=FLAT):
    """shooter 탱크에서 포신 끝 기준으로 쏜다."""
    return simulate_shot(s, muzzle_position(shooter), shooter.yaw, terrain,
                         [shooter, *others], shooter.id)


# ---------------------------------------------------------------- 포신과 좌표 변환

def test_muzzle_position():
    assert muzzle_position(tank(0, 0, 0, yaw=0)) == pytest.approx((BARREL_LENGTH, MUZZLE_HEIGHT, 0))
    assert muzzle_position(tank(0, 5, 5, yaw=90, y=2)) == pytest.approx(
        (5, 2 + MUZZLE_HEIGHT, 5 + BARREL_LENGTH))
    # 포신 끝은 자기 충돌 구 밖에 있어야 한다
    m = muzzle_position(tank(0, 0, 0))
    assert math.dist(m, (0, 1.0, 0)) > TANK_RADIUS


def test_f0_is_subtracted():
    # x = 20t + 100이어도 포탄은 포신 끝에서 출발한다
    a = tank(0, -30, 0)
    r = fire(shot(lambda t: 20 * t + 100), a)
    assert r.samples[0] == (0.0, muzzle_position(a))
    assert r.samples[1][1][0] < muzzle_position(a)[0] + MAX_SEG + 1e-9


def test_yaw_rotation_and_right_axis():
    # yaw 90이면 수식 x(정면)는 월드 +z, 수식 z(오른쪽)는 월드 +x
    a = tank(0, 0, 0, yaw=90)
    r = fire(shot(lambda t: 0.0, fz=lambda t: 20 * t), a)
    assert r.impact.kind == "out"
    m = muzzle_position(a)
    assert r.impact.pos[0] > 59 and r.impact.pos[2] == pytest.approx(m[2])
    r = fire(shot(lambda t: 20 * t), a)
    assert r.impact.pos[2] > 59 and r.impact.pos[0] == pytest.approx(m[0])
    # yaw 0에서 수식 z(오른쪽)는 월드 -z
    r = fire(shot(lambda t: 0.0, fz=lambda t: 20 * t), tank(0, 0, 0))
    assert r.impact.pos[2] < -59


# ---------------------------------------------------------------- 08 테스트 계획

def test_straight_line_hits_tank_at_known_distance():
    # 08: 직선 x=20t가 평지에서 정해진 거리의 탱크를 맞힘
    a, b = tank(0, -30, 0), tank(1, 0, 0, yaw=180)
    r = fire(shot(lambda t: 20 * t), a, [b])
    assert r.impact.kind == "tank" and r.impact.tank_id == 1
    # 포탄 높이 1.8, 구 중심 높이 1.0 → 높이 차 0.8. 구 표면에 닿는 x를 직접 계산
    hit_x = 0 - math.sqrt(TANK_RADIUS ** 2 - 0.8 ** 2)
    expect_t = (hit_x - (-30 + BARREL_LENGTH)) / 20
    assert r.impact.t == pytest.approx(expect_t, abs=1e-9)
    assert r.impact.pos[0] == pytest.approx(hit_x, abs=1e-9)


def test_spec_level1_example_runs_on_real_terrain():
    # 04 예: x=20t, y=5t. 지형을 넘어 날아가다 어딘가에 끝난다
    terrain = Terrain.for_level(42, 1)
    a = tank(0, -30, 0, y=terrain.height(-30, 0))
    r = fire(shot(lambda t: 20 * t, lambda t: 5 * t), a, terrain=terrain)
    assert r.impact.kind in {"terrain", "out", "tank"}


def test_fast_shell_does_not_tunnel_through_wall():
    # 08: x=200t 빠른 포탄이 두께 1 m 벽을 뚫지 않음
    wall = WallTerrain(x0=20.0, thick=1.0)
    r = fire(shot(lambda t: 200 * t), tank(0, 0, 0), terrain=wall)
    assert r.impact.kind == "terrain"
    assert 20.0 - 1e-6 <= r.impact.pos[0] <= 21.0
    # 0.1 m 두께 판도 뚫지 않는다
    thin = WallTerrain(x0=20.0, thick=0.1)
    r = fire(shot(lambda t: 500 * t), tank(0, 0, 0), terrain=thin)
    assert r.impact.kind == "terrain"


def test_fast_shell_does_not_tunnel_through_tank():
    a, b = tank(0, -40, 0), tank(1, 40, 0)
    r = fire(shot(lambda t: 1000 * t), a, [b])
    assert r.impact.kind == "tank" and r.impact.tank_id == 1


def test_sharp_curve_segments_never_exceed_max_seg(monkeypatch):
    # 08: x=10*sin(30t) 같은 진동 궤적에서 선분 길이가 항상 0.5 m 이하
    seen = []
    orig = tr._earliest_hit

    def spy(p, q, *args):
        seen.append(math.dist(p, q))
        return orig(p, q, *args)

    monkeypatch.setattr(tr, "_earliest_hit", spy)
    # 같은 진동을 정면 쪽으로만 옮긴 식. sin 그대로면 뒤로 돌아와 자기 탱크에 맞는다
    r = fire(shot(lambda t: 10 * (1 - math.cos(30 * t))), tank(0, 0, 0))
    assert r.impact.kind == "timeout" and r.impact.t == T_MAX
    assert len(seen) > 1000
    assert max(seen) <= MAX_SEG


def test_piecewise_jump_is_broken():
    # 08: 구간 점프는 broken. 끊긴 지점에서 터진다
    r = fire(shot(lambda t: 20 * t if t < 1 else 20 * t + 30), tank(0, -30, 0))
    assert r.impact.kind == "broken"
    assert r.impact.t == pytest.approx(1.0, abs=1e-4)
    assert r.impact.pos[0] == pytest.approx(-30 + BARREL_LENGTH + 20, abs=1e-2)


def test_log_t_minus_5_is_fizzle():
    # 08: log(t-5)는 t=0에서 정의되지 않으므로 fizzle
    a = tank(0, 0, 0)
    r = fire(shot(lambda t: math.log(t - 5)), a)
    assert r.impact.kind == "fizzle" and r.impact.t == 0.0
    assert r.impact.pos == muzzle_position(a)


def test_fizzle_mid_flight_and_nan():
    # 비행 중 정의역을 벗어나면 그 직전 위치에서 fizzle
    r = fire(shot(lambda t: 5 * t, lambda t: math.sqrt(2 - t)), tank(0, -30, 0))
    assert r.impact.kind == "fizzle" and 1.9 < r.impact.t <= 2.0
    # nan, inf, 복소수도 fizzle
    r = fire(shot(lambda t: 5 * t if t < 1 else float("nan")), tank(0, -30, 0))
    assert r.impact.kind == "fizzle" and r.impact.t < 1.0
    r = fire(shot(lambda t: 5 * t, lambda t: 1j * t), tank(0, -30, 0))
    assert r.impact.kind == "fizzle"


def test_out_of_bounds():
    a = tank(0, 0, 0)
    r = fire(shot(lambda t: 20 * t), a)
    assert r.impact.kind == "out"
    assert r.impact.pos[0] > 60
    assert r.impact.t == pytest.approx((60 - BARREL_LENGTH) / 20, abs=MAX_SEG / 20)


def test_timeout_when_nothing_hit():
    r = fire(shot(lambda t: 0.0), tank(0, 0, 0))
    assert r.impact.kind == "timeout" and r.impact.t == T_MAX


def test_terrain_hit_point_is_on_surface():
    # 포물선이 평지에 떨어지면 착탄점 높이는 거의 0
    r = fire(shot(lambda t: 10 * t, lambda t: 5 * t - 5 * t * t), tank(0, -30, 0))
    assert r.impact.kind == "terrain"
    assert abs(r.impact.pos[1]) < 1e-5


def test_own_tank_ignored_before_arm_time():
    # 뒤로 빠르게 쏘면 자기 탱크를 ARM_TIME 전에 지나가므로 맞지 않는다
    a = tank(0, 0, 0)
    r = fire(shot(lambda t: -20 * t), a)
    assert r.impact.kind == "out"
    # 천천히 뒤로 쏘면 ARM_TIME이 되는 순간 자기 탱크에 맞는다
    r = fire(shot(lambda t: -5 * t), a)
    assert r.impact.kind == "tank" and r.impact.tank_id == 0
    assert r.impact.t == pytest.approx(tr.ARM_TIME, abs=1e-9)


def test_other_tank_hit_even_before_arm_time():
    # 다른 탱크는 ARM_TIME과 상관없이 맞는다
    a, b = tank(0, 0, 0), tank(1, 5, 0)
    r = fire(shot(lambda t: 20 * t), a, [b])
    assert r.impact.kind == "tank" and r.impact.tank_id == 1 and r.impact.t < tr.ARM_TIME


def test_earliest_of_terrain_and_tank():
    # 탱크 앞에 벽이 있으면 벽이 먼저
    wall = WallTerrain(x0=10.0, thick=1.0)
    a, b = tank(0, 0, 0), tank(1, 20, 0)
    r = fire(shot(lambda t: 20 * t), a, [b], terrain=wall)
    assert r.impact.kind == "terrain"
    # 벽이 탱크 뒤에 있으면 탱크가 먼저
    wall = WallTerrain(x0=30.0, thick=1.0)
    r = fire(shot(lambda t: 20 * t), a, [b], terrain=wall)
    assert r.impact.kind == "tank" and r.impact.tank_id == 1


def test_earliest_of_two_tanks():
    a, b, c = tank(0, -30, 0), tank(1, 10, 0), tank(2, 0, 0)
    r = fire(shot(lambda t: 20 * t), a, [b, c])
    assert r.impact.tank_id == 2


def test_samples_for_replay():
    a = tank(0, -30, 0)
    r = fire(shot(lambda t: 10 * t, lambda t: 5 * t - 5 * t * t), a)
    s = r.samples
    assert s[0] == (0.0, muzzle_position(a))
    assert s[-1] == (r.impact.t, r.impact.pos)
    times = [t for t, _ in s]
    assert times == sorted(times) and len(set(times)) == len(times)
    # 가운데 샘플은 0.25 m 이상 움직였거나 1/60초 이상 지난 것만
    for (t0, p0), (t1, p1) in zip(s[:-2], s[1:-1]):
        assert t1 - t0 >= tr.SAMPLE_DT - 1e-12 or math.dist(p0, p1) >= tr.SAMPLE_DIST


def _bits(result):
    """결과를 비트 단위로 비교하기 위해 모든 float를 hex 문자열로 바꾼다."""
    def h(v):
        return tuple(float(x).hex() for x in v)
    return ([(float(t).hex(), h(p)) for t, p in result.samples],
            result.impact.kind, float(result.impact.t).hex(), h(result.impact.pos),
            result.impact.tank_id)


def test_deterministic_bitwise():
    # 08: 같은 입력을 두 번 돌리면 결과가 비트 단위로 같음
    def run():
        terrain = Terrain(1234)
        a = tank(0, -30, 3, yaw=10, y=terrain.height(-30, 3))
        b = tank(1, 30, -4, yaw=190, y=terrain.height(30, -4))
        s = shot(lambda t: 12 * t + math.sin(3 * t), lambda t: 6 * t - 1.2 * t * t,
                 lambda t: 2 * math.sin(t))
        return _bits(fire(s, a, [b], terrain=terrain))
    assert run() == run()


@pytest.mark.parametrize("name,s", [
    ("직선", shot(lambda t: 20 * t, lambda t: 5 * t)),
    ("진동", shot(lambda t: 10 * (1 - math.cos(30 * t)), lambda t: 6 - 6 * math.exp(-10 * t))),
    # 최악에 가까운 경우: 초속 300 m로 10초 동안 낮게 원을 그림 (선분 약 8,000개)
    ("고속 원", shot(lambda t: 15 * math.sin(20 * t), lambda t: 3 - 3 * math.exp(-10 * t),
                    lambda t: 15 * (1 - math.cos(20 * t)))),
    ("나선", shot(lambda t: 3 * t + 8 * math.cos(6 * t), lambda t: 4 + math.sin(t),
                  lambda t: 8 * math.sin(6 * t))),
    ("느린 체공", shot(lambda t: 0.5 * t, lambda t: 9 * t - 0.4 * t * t)),
])
def test_performance_under_50ms(name, s):
    # 08: 성능, 한 발 50 ms 이내 (최대 비행 시간 10초를 다 쓰는 궤적 포함)
    terrain = Terrain(77)
    a = tank(0, -30, 0, y=terrain.height(-30, 0))
    b = tank(1, 30, 0, yaw=180, y=terrain.height(30, 0))
    best = math.inf
    for _ in range(3):
        start = time.perf_counter()
        fire(s, a, [b], terrain=terrain)
        best = min(best, time.perf_counter() - start)
    assert best < 0.050, f"{name}: {best * 1000:.1f} ms"


# ---------------------------------------------------------------- 포탑 각과 포신 높낮이 (S-041)


def test_aim_basis_is_orthonormal_and_matches_flat_basis():
    """aim_basis는 (앞, 위, 오른쪽) 정규 직교 기저이고, elev = 0이면 예전 basis와 같다."""
    for yaw in (0.0, 37.0, 200.0):
        for elev in (-10.0, 0.0, 25.0, 60.0):
            f, u, r = tr.aim_basis(yaw, elev)
            for v in (f, u, r):
                assert math.isclose(math.hypot(*v), 1.0, abs_tol=1e-12)
            for a, b in ((f, u), (f, r), (u, r)):
                assert abs(sum(x * y for x, y in zip(a, b))) < 1e-12
            assert u[1] > 0                          # 위는 늘 하늘 쪽
        (hf, hr), (f0, u0, r0) = tr.basis(yaw), tr.aim_basis(yaw, 0.0)
        assert f0 == pytest.approx(hf) and r0 == pytest.approx(hr) and u0 == pytest.approx((0.0, 1.0, 0.0))


def test_muzzle_follows_turret_and_elev():
    """포신 끝은 포탑 회전 중심에서 포신 방향으로 BARREL_LENGTH. 각도가 0이면 예전 자리."""
    t0 = tank(0, 5.0, 7.0, yaw=0.0)
    assert muzzle_position(t0) == pytest.approx((5.0 + BARREL_LENGTH, MUZZLE_HEIGHT, 7.0))
    left = TankState(0, "A", (0.0, 0.0, 0.0), 0.0, 100, 15.0, turret=90.0, elev=0.0)
    assert muzzle_position(left) == pytest.approx((0.0, MUZZLE_HEIGHT, BARREL_LENGTH))   # yaw 90 = +z
    up = TankState(0, "A", (0.0, 0.0, 0.0), 0.0, 100, 15.0, turret=0.0, elev=30.0)
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    assert muzzle_position(up) == pytest.approx((BARREL_LENGTH * c, MUZZLE_HEIGHT + BARREL_LENGTH * s, 0.0))
    assert tr.aim_yaw(left) == 90.0


def test_formula_frame_follows_barrel():
    """수식 x는 포신 방향, y는 포신의 위, z는 포신의 오른쪽 (S-041)."""
    m = (0.0, 50.0, 0.0)
    s = shot(lambda t: 10 * t)
    res = simulate_shot(s, m, 90.0, FLAT, [], 0)               # 포신이 +z를 보면 x는 +z로 간다
    t, p = res.samples[1]
    assert p[2] == pytest.approx(10 * t) and p[0] == pytest.approx(0.0, abs=1e-9)
    res = simulate_shot(s, m, 0.0, FLAT, [], 0, elev_deg=30.0)   # 30도 들면 x는 위로도 올라간다
    t, p = res.samples[1]
    assert p[1] - 50.0 == pytest.approx(10 * t * 0.5)
    assert p[0] == pytest.approx(10 * t * math.cos(math.radians(30)))
    up = shot(lambda t: 0.0, lambda t: 10 * t)                     # y는 포신에 수직인 위
    res = simulate_shot(up, m, 0.0, FLAT, [], 0, elev_deg=30.0)
    t, p = res.samples[1]
    assert p[0] == pytest.approx(-10 * t * 0.5) and p[1] - 50.0 == pytest.approx(10 * t * math.cos(math.radians(30)))
    side = shot(lambda t: 0.0, lambda t: 0.0, lambda t: 10 * t)   # z는 높낮이와 상관없이 수평 오른쪽
    res = simulate_shot(side, m, 0.0, FLAT, [], 0, elev_deg=30.0)
    t, p = res.samples[1]
    assert p == pytest.approx((0.0, 50.0, -10 * t))


def test_tangent_follows_barrel_frame():
    """장갑 판정용 접선도 포신 방향 좌표계로 돌린다 (S-041). elev 0이면 예전과 같다."""
    s = shot(lambda t: 10 * t)
    assert tr.tangent_at(s, 0.0, 1.0) == pytest.approx((10.0, 0.0, 0.0))
    v = tr.tangent_at(s, 90.0, 1.0, 30.0)
    assert v == pytest.approx((0.0, 5.0, 10 * math.cos(math.radians(30))), abs=1e-6)
