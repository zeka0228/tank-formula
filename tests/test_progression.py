"""경험치, 레벨, 매칭 규칙 테스트 (core/progression, 명세 변경 S-026, S-027)."""

from __future__ import annotations

import pytest

from core import progression as pg
from core.levels import MAX_LEVEL


def test_level_thresholds():
    assert [pg.level_for_xp(x) for x in (0, 149, 150, 399, 400, 749, 750, 1199, 1200, 99999)] == \
        [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
    assert pg.level_for_xp(-10) == 1
    assert [pg.min_xp_for_level(lv) for lv in range(1, MAX_LEVEL + 1)] == list(pg.LEVEL_XP)
    with pytest.raises(ValueError):
        pg.min_xp_for_level(6)


def test_thresholds_increase_each_level():
    """레벨이 오를수록 다음 레벨까지 필요한 양이 늘어난다 (150, 250, 350, 450)."""
    steps = [b - a for a, b in zip(pg.LEVEL_XP, pg.LEVEL_XP[1:])]
    assert steps == sorted(steps) and len(set(steps)) == len(steps)


def test_xp_bar():
    bar = pg.xp_bar(200)
    assert (bar.level, bar.into, bar.span, bar.to_next) == (2, 50, 250, 200)
    assert bar.ratio == pytest.approx(0.2)
    top = pg.xp_bar(1500)
    assert (top.level, top.span, top.to_next, top.ratio) == (5, None, None, 1.0)


def test_match_xp_values():
    assert pg.match_xp(True, "hp", 1, [1]) == 100
    assert pg.match_xp(False, "hp", 1, [1]) == 40
    assert pg.match_xp(None, "hp", 1, [1]) == 60
    assert pg.match_xp(True, "forfeit", 1, [1]) == 100
    # 연결 끊김: 남은 승자 60, 나간 사람 0, 둘 다 나가 무승부면 0
    assert pg.match_xp(True, "disconnect", 1, [1]) == 60
    assert pg.match_xp(False, "disconnect", 1, [1]) == 0
    assert pg.match_xp(None, "disconnect", 1, [1]) == 0
    # 언더독: 레벨 2 높은 상대를 이기면 +40, 낮은 상대를 이기면 보너스 없음
    assert pg.match_xp(True, "hp", 1, [3]) == 140
    assert pg.match_xp(True, "hp", 3, [1]) == 100


def test_matches_needed_for_progress():
    """설계 목표: 이기기만 하면 2판, 반반이면 3판에 첫 레벨업. 반반으로 레벨 5까지 20판 안쪽."""
    def matches_to(level, wins_ratio_pattern):
        xp, n = 0, 0
        while pg.level_for_xp(xp) < level:
            won = wins_ratio_pattern[n % len(wins_ratio_pattern)]
            xp += pg.match_xp(won, "hp", pg.level_for_xp(xp), [pg.level_for_xp(xp)])
            n += 1
        return n
    assert matches_to(2, [True]) == 2
    assert matches_to(2, [True, False]) == 3
    assert matches_to(2, [False]) == 4          # 계속 져도 4판이면 오른다
    assert 15 <= matches_to(5, [True, False]) <= 20


def test_match_level_is_lowest():
    assert pg.match_level([3, 2]) == 2
    assert pg.match_level([]) == 1


def test_allowed_gap_widens_over_time():
    assert [pg.allowed_gap(t) for t in (0, 19.9, 20, 40, 60, 600)] == [1, 1, 2, 3, 4, 4]


def W(key, level, waited=0.0):
    return pg.Waiting(key, level, waited)


def test_pick_group_pairs_close_levels():
    q = [W("a", 1), W("b", 4), W("c", 2)]
    assert pg.pick_group(q, 2) == ["a", "c"]          # 먼저 온 순서로 돌려준다


def test_pick_group_waits_when_gap_too_big():
    assert pg.pick_group([W("a", 1), W("b", 4)], 2) is None
    # 오래 기다리면 범위가 넓어져 결국 묶인다 (차이 3 → 40초)
    assert pg.pick_group([W("a", 1, 40.0), W("b", 4, 5.0)], 2) == ["a", "b"]


def test_pick_group_prefers_same_level_then_longest_wait():
    q = [W("a", 2, 1.0), W("b", 3, 30.0), W("c", 2, 2.0), W("d", 3, 31.0)]
    # 같은 레벨 쌍 둘 중 더 오래 기다린 (b, d)
    assert pg.pick_group(q, 2) == ["b", "d"]


def test_pick_group_three_players_and_short_queue():
    assert pg.pick_group([W("a", 1)], 2) is None
    assert pg.pick_group([W("a", 1), W("b", 2), W("c", 2)], 3) == ["a", "b", "c"]
    assert pg.pick_group([W("a", 1), W("b", 2), W("c", 3)], 3) is None
