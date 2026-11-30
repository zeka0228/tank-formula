"""levels 테스트. 담당: 에이전트 A.

테스트 항목은 08 테스트와 일정 · 테스트 계획과 03 수식 시스템 · 레벨 해금을 따른다.
"""

import pytest

from core.levels import LEVELS, MAX_LEVEL, MIN_LEVEL, get_level, unlock_level_of, unlock_level_of_func
from core.types import LevelSpec


@pytest.mark.parametrize("level_id", range(MIN_LEVEL, MAX_LEVEL + 1))
def test_get_level_returns_spec(level_id):
    """레벨 1~5는 번호가 맞는 LevelSpec을 돌려준다."""
    spec = get_level(level_id)
    assert isinstance(spec, LevelSpec)
    assert spec.id == level_id


@pytest.mark.parametrize("bad", [0, 6, -1, True, 1.0, "1", None])
def test_get_level_rejects_out_of_range(bad):
    """범위 밖이거나 정수가 아니면 ValueError."""
    with pytest.raises(ValueError):
        get_level(bad)


def test_level_table_matches_spec():
    """03 수식 시스템의 레벨 표와 같은지 (이름, 권한, 차수, 비용 한도)."""
    expected = [
        # id, 이름, 함수, pow, 구간, z, 차수, 한도
        (1, "직선", set(), False, False, False, 1, 8),
        (2, "포물선", set(), True, False, False, 3, 14),
        (3, "삼각함수", {"sin", "cos"}, True, False, False, None, 22),
        (4, "3D", {"sin", "cos", "tan", "exp", "log", "sqrt", "abs"}, True, False, True, None, 32),
        (5, "구간 함수", {"sin", "cos", "tan", "exp", "log", "sqrt", "abs"}, True, True, True, None, 45),
    ]
    for row, spec in zip(expected, LEVELS):
        assert (spec.id, spec.name, set(spec.funcs), spec.allow_pow, spec.allow_piecewise,
                spec.allow_z, spec.max_degree, spec.cost_cap) == row


def test_levels_only_grow():
    """레벨이 오를수록 권한과 비용 한도는 줄지 않는다."""
    for lo, hi in zip(LEVELS, LEVELS[1:]):
        assert lo.funcs <= hi.funcs
        assert hi.cost_cap > lo.cost_cap
        for flag in ("allow_pow", "allow_piecewise", "allow_z"):
            assert getattr(hi, flag) >= getattr(lo, flag)


def test_level_spec_is_hashable():
    """formula가 (입력, 레벨) 단위로 캐시하므로 LevelSpec은 해시 가능해야 한다."""
    assert len({spec for spec in LEVELS}) == len(LEVELS)


def test_unlock_helpers():
    """오류 문구용 '몇 레벨부터' 조회."""
    assert unlock_level_of_func("sin") == 3
    assert unlock_level_of_func("tan") == 4
    assert unlock_level_of_func("nope") is None
    assert unlock_level_of("allow_pow") == 2
    assert unlock_level_of("allow_z") == 4
    assert unlock_level_of("allow_piecewise") == 5
