"""곡선 보너스 테스트 (16 곡선 보너스).

앞부분은 core.curve의 궤적 모양 재기만 따로, 뒷부분은 실제 수식, 궤적, 규칙을 평지에서 함께 돌린다.
꼼수(촘촘한 떨림, 포물선, 포탑 돌리기)가 보너스를 못 받는지, 진짜 곡선만 받는지 본다.
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from core import armor, curve, rules
from core.protocol import Fire, Ready, ShotFired, decode, encode
from core.types import Impact, ShotSpec


def path(f, t_end=1.0, n=400):
    """수식 f(t) → (x, y, z) 를 촘촘하게 뽑은 점 목록 (월드 좌표처럼 쓴다)."""
    return [f(t_end * i / n) for i in range(n + 1)]


# ---------------------------------------------------------------------------
# core.curve 단독: 궤적 모양
# ---------------------------------------------------------------------------


def test_straight_and_lob_get_nothing():
    """직선과 포물선(위아래로만 휨)은 꺾임 0, 폭 0."""
    for f in (lambda t: (20 * t, 0, 0), lambda t: (9 * t, 10 * t - 5 * t * t, 0)):
        b = curve.evaluate(path(f), False)
        assert b.bend == 0.0 and b.width == 0.0 and b.total == 0.0


@pytest.mark.parametrize("f", [
    lambda t: (20 * t + 0.3 * math.sin(40 * t), 0, 0),     # 앞뒤로 떨기
    lambda t: (20 * t, 0, 0.3 * math.sin(40 * t)),          # 옆으로 작게 떨기
    lambda t: (20 * t, 0, 1.0 * math.sin(40 * t)),          # 옆으로 1 m씩 떨기
    lambda t: (20 * t, 0, 0.5 * math.sin(6 * math.pi * t)),  # 느리지만 좁은 S자
])
def test_wiggle_exploit_gets_almost_nothing(f):
    """식만 복잡하고 사실상 직선인 떨림은 보너스가 거의 없다 (경로 길이 꼼수 차단)."""
    assert curve.evaluate(path(f), False).curve < 0.04


def test_big_side_curve_gets_bonus():
    """옆으로 6 m 돌아 들어가는 곡선은 곡선 보너스가 거의 최대."""
    b = curve.evaluate(path(lambda t: (20 * t, 0, 6 * math.sin(math.pi * t))), False)
    assert b.bend > 70 and b.width > 5 and b.curve > 0.15


def test_single_wide_sweep_is_capped():
    """크게 한 바퀴 돌아도 곡선 보너스는 BEND_MAX, 합계는 TOTAL_MAX를 넘지 않는다."""
    circle = path(lambda t: (8 * math.sin(5 * t), 0, 8 * (1 - math.cos(5 * t))))
    b = curve.evaluate(circle, True)
    assert b.curve == pytest.approx(curve.BEND_MAX)
    # 곡선 + 엄폐만으로는 0.3까지. 합계 상한(TOTAL_MAX)은 17에서 장애물 보상까지 묶으려고 0.4로 올렸다
    assert b.total == pytest.approx(curve.BEND_MAX + curve.HIDDEN_BONUS)
    assert b.total <= curve.TOTAL_MAX


def test_slanted_straight_line_is_not_a_curve():
    """옆으로 비스듬히 날아가는 직선(포탑을 돌린 것과 같음)은 폭이 커도 꺾임이 없어 0."""
    b = curve.evaluate(path(lambda t: (20 * t, 0, 30 * t)), False)
    assert b.curve == 0.0


def test_short_path_gets_no_curve():
    b = curve.evaluate(path(lambda t: (math.sin(3 * t), 0, 1 - math.cos(3 * t))), False)
    assert b.curve == 0.0


def test_hidden_bonus_alone():
    b = curve.evaluate(path(lambda t: (20 * t, 0, 0)), True)
    assert b.cover == curve.HIDDEN_BONUS and b.total == curve.HIDDEN_BONUS


def test_half_hidden_target_is_not_hidden():
    """작은 둔덕에 중심만 가리고 꼭대기가 보이면 직선으로 맞힐 수 있으니 엄폐가 아니다."""
    bump = Wall()
    bump.height = lambda x, z: 1.5 if abs(x) <= 1 else 0.0
    assert not curve.target_hidden(bump, (-7.6, 1.8, 0.0), (10.0, 1.0, 0.0))
    assert curve.target_hidden(Wall(), (-7.6, 1.8, 0.0), (10.0, 1.0, 0.0))
    assert not curve.target_hidden(Flat(), (-7.6, 1.8, 0.0), (10.0, 1.0, 0.0))


def test_apply_and_message():
    b = curve.evaluate(path(lambda t: (20 * t, 0, 6 * math.sin(math.pi * t))), True)
    assert curve.apply(50, b) == round(50 * (1 + b.total))
    assert curve.apply(50, None) == 50 and curve.apply(50, curve.NO_BONUS) == 50
    msg = curve.bonus_message(b)
    assert msg.startswith("곡선 +") and msg.endswith("엄폐 +10%")
    assert curve.popup_text(b) == f"곡선 +{round(b.total * 100)}%"
    assert curve.popup_text(curve.evaluate(path(lambda t: (20 * t, 0, 0)), True)) == "엄폐 +10%"
    assert curve.popup_text(None) == ""
    assert curve.bonus_message(curve.NO_BONUS) == "" and curve.bonus_message(None) == ""


def test_curve_round_trips_protocol():
    b = curve.evaluate(path(lambda t: (20 * t, 0, 6 * math.sin(math.pi * t))), True)
    ev = ShotFired(0, ShotSpec("t", "t"), 0.0, (0.0, 1.8, 0.0), 3, Impact("tank", 1.0, (1.0, 2.0, 3.0), 1), (),
                   curve=b)
    assert decode(encode(ev)) == ev
    old = ShotFired(0, ShotSpec("t", "t"), 0.0, (0.0, 1.8, 0.0), 3, Impact("terrain", 1.0, (1.0, 2.0, 3.0)), ())
    assert decode(encode(old)).curve is None


# ---------------------------------------------------------------------------
# 실제 수식 + 궤적 + 규칙
# ---------------------------------------------------------------------------


class Flat:
    """높이 0인 평지."""

    size = 120.0
    max_height = 0.0

    def height(self, x, z):
        return 0.0

    def in_bounds(self, x, z):
        return abs(x) <= 60 and abs(z) <= 60


class Wall(Flat):
    """x = -2 ~ 2, z = -3 ~ 3에 높이 5 m 벽. 두 탱크 사이 직선 시야를 가린다."""

    max_height = 5.0

    def height(self, x, z):
        return 5.0 if abs(x) <= 2 and abs(z) <= 3 else 0.0


@pytest.fixture
def flat(monkeypatch, no_obstacles):
    """평지 판. 장갑/곡선만 보려고 공중 장애물(17)도 끈다 (conftest.no_obstacles)."""
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: Flat())


@pytest.fixture
def wall(monkeypatch):
    monkeypatch.setattr(rules, "_terrain", lambda seed, level_id: Wall())


def duel(level_id, target_pos=(10.0, 0.0, 0.0)):
    """0번(-10, 0, 0)이 +x를 보고 1번(정면 -x)을 겨눈 aim 단계 상태."""
    s, _ = rules.new_match(1, level_id, ["A", "B"])
    for i in range(2):
        s, _ = rules.apply(s, Ready(i), 0.0)
    tanks = (replace(s.tanks[0], pos=(-10.0, 0.0, 0.0), yaw=0.0), replace(s.tanks[1], pos=target_pos, yaw=180.0))
    return replace(s, tanks=tanks, turn_player=0)


def fire(s, x, y, z="0"):
    s, ev = rules.apply(s, Fire(0, ShotSpec(x, y, z), s.turn_no), 1.0)
    return s, ev[0]


# 옆으로 6 m 돌아 들어가 1초 뒤 상대에 닿는 곡선 (포신 끝 x = -7.6 → 상대 x = 10) (레벨 4부터 z를 쓸 수 있다)
SWEEP = ("17.6*t", "-0.5*t", "6*sin(pi*t)")


def test_real_side_curve_gets_bonus(flat):
    s, shot = fire(duel(4), *SWEEP)
    assert shot.impact.kind == "tank" and shot.armor is not None and not shot.armor.ricochet
    assert shot.curve is not None and shot.curve.curve > 0.15 and not shot.curve.hidden
    assert shot.damages[0].amount == round(armor.hit_damage(shot.armor) * (1 + shot.curve.total))


def test_real_straight_line_gets_nothing(flat):
    s, shot = fire(duel(4), "20*t", "-0.04*t")
    assert shot.impact.kind == "tank" and shot.curve is not None
    assert shot.curve.total == 0.0
    assert shot.damages[0].amount == armor.hit_damage(shot.armor)


def test_real_turret_rotation_is_not_a_curve(flat):
    """포탑을 옆으로 돌리고 수식으로 되돌아오는 꼼수: 실제 궤적이 직선이면 꺾임 0.

    포탑 90도(포신이 월드 +z)에 x = 0, z = 20*t 이면 포탄은 그냥 월드 +x로 곧게 날아간다.
    포신 끝이 z = 2.4에 있으니 상대도 z = 2.4에 둔다.
    """
    s = duel(4, target_pos=(10.0, 0.0, 2.4))
    s = replace(s, tanks=(replace(s.tanks[0], turret=90.0),) + s.tanks[1:])
    s, shot = fire(s, "0", "-0.04*t", "20*t")
    assert shot.impact.kind == "tank" and shot.curve is not None and shot.curve.total == 0.0


def test_real_wiggle_gets_almost_nothing(flat):
    s, shot = fire(duel(4), "20*t", "-0.04*t", "0.3*sin(40*t)")
    assert shot.impact.kind == "tank" and shot.curve.curve < 0.02


def test_level_3_vertical_curve_gets_no_curve(flat):
    """레벨 3은 z를 못 써서 포탄이 세로 평면 안에만 있다: 위아래 휨은 곡선 보너스가 아니다."""
    s, shot = fire(duel(3), "9*t", "10*t-5*t**2")
    assert shot.armor.crit and shot.curve.curve == 0.0
    assert shot.damages[0].amount == 75


def test_hidden_target_curve_around_wall(wall):
    """벽에 가려 안 보이던 상대를 옆으로 돌아 맞히면 곡선 + 엄폐 보너스."""
    s, shot = fire(duel(4), *SWEEP)
    assert shot.impact.kind == "tank"
    assert shot.curve.hidden and shot.curve.cover == curve.HIDDEN_BONUS
    assert shot.curve.total == pytest.approx(min(curve.TOTAL_MAX, shot.curve.curve + curve.HIDDEN_BONUS))


def test_ricochet_gets_no_bonus(flat):
    """도탄은 고정된 작은 피해(10) 그대로. 보너스가 붙지 않는다."""
    s = duel(3, target_pos=(10.0, 0.9, 0.0))
    s, shot = fire(s, "20*t", "0")
    assert shot.armor.ricochet and shot.curve is None
    assert [(d.id, d.amount) for d in shot.damages] == [(1, 10)]


def test_level_2_has_no_bonus(flat):
    s, shot = fire(duel(2), "9*t", "10*t-5*t**2")
    assert shot.armor is None and shot.curve is None


def test_crit_curve_boost_never_one_shots(flat, monkeypatch):
    """치명타 75 × 곡선 최대 1.3 × 공격력 아이템 1.3 = 127이어도 한 발 피해는 99에서 멈춘다."""
    full = curve.CurveBonus(180.0, 10.0, True, curve.BEND_MAX, curve.HIDDEN_BONUS, curve.TOTAL_MAX)
    monkeypatch.setattr(curve, "evaluate", lambda pts, hidden, *args, **kwargs: full)
    s = duel(3)
    s = replace(s, boosts=(3, 0))
    s, shot = fire(s, "9*t", "10*t-5*t**2")
    assert shot.armor.crit
    assert shot.damages[0].amount == curve.HIT_DAMAGE_CAP and shot.damages[0].hp == 1
    assert s.tanks[1].hp == 1
