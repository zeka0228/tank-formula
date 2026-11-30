"""레벨별 수식 권한과 비용 한도 (03 수식 시스템 · 레벨 해금). 담당: 에이전트 A.

레벨이 오를수록 쓸 수 있는 함수가 늘고 비용 한도가 커진다.
수치(비용 한도)는 명세의 추측값이며 테스트 매치 뒤에 조정한다.

- 레벨 1 직선: + - * /, 상수, t. 1차식까지.
- 레벨 2 포물선: ** (정수 지수). 3차식까지.
- 레벨 3 삼각함수: sin, cos. 차수 제한 없음.
- 레벨 4 3D: z(t) 입력, tan, exp, log, sqrt, abs.
- 레벨 5 구간 함수: a if t < 2 else b, where(t < 2, a, b).
"""

from __future__ import annotations

from core.types import LevelSpec

# 레벨 번호 범위 (1 ~ 5)
MIN_LEVEL = 1
MAX_LEVEL = 5

# 레벨 3, 4에서 새로 열리는 함수 이름 (입력에 쓰는 이름 그대로)
_TRIG = frozenset({"sin", "cos"})
_LEVEL4_FUNCS = _TRIG | frozenset({"tan", "exp", "log", "sqrt", "abs"})

# 레벨 정의. 인덱스 0이 레벨 1이다.
# 구간 함수(where, if-else)는 funcs가 아니라 allow_piecewise로 연다.
LEVELS: tuple[LevelSpec, ...] = (
    LevelSpec(id=1, name="직선", funcs=frozenset(), allow_pow=False,
              allow_piecewise=False, allow_z=False, max_degree=1, cost_cap=8),
    LevelSpec(id=2, name="포물선", funcs=frozenset(), allow_pow=True,
              allow_piecewise=False, allow_z=False, max_degree=3, cost_cap=14),
    LevelSpec(id=3, name="삼각함수", funcs=_TRIG, allow_pow=True,
              allow_piecewise=False, allow_z=False, max_degree=None, cost_cap=22),
    LevelSpec(id=4, name="3D", funcs=_LEVEL4_FUNCS, allow_pow=True,
              allow_piecewise=False, allow_z=True, max_degree=None, cost_cap=32),
    LevelSpec(id=5, name="구간 함수", funcs=_LEVEL4_FUNCS, allow_pow=True,
              allow_piecewise=True, allow_z=True, max_degree=None, cost_cap=45),
)


def get_level(level_id: int) -> LevelSpec:
    """레벨 번호로 LevelSpec을 돌려준다. 범위 밖이면 ValueError."""
    # bool은 int의 하위 타입이라 True가 레벨 1로 통과하지 않게 따로 막는다
    if isinstance(level_id, bool) or not isinstance(level_id, int):
        raise ValueError(f"레벨 번호는 정수여야 합니다: {level_id!r}")
    if not MIN_LEVEL <= level_id <= MAX_LEVEL:
        raise ValueError(f"레벨은 {MIN_LEVEL}~{MAX_LEVEL}만 있습니다: {level_id}")
    return LEVELS[level_id - 1]


def unlock_level_of_func(name: str) -> int | None:
    """함수 이름이 처음 허용되는 레벨 번호. 어느 레벨에도 없으면 None.

    오류 문구("sin은 레벨 3부터 쓸 수 있습니다")를 만들 때 쓴다.
    """
    for spec in LEVELS:
        if name in spec.funcs:
            return spec.id
    return None


def unlock_level_of(flag: str) -> int | None:
    """allow_pow, allow_piecewise, allow_z 같은 권한이 처음 켜지는 레벨 번호."""
    for spec in LEVELS:
        if getattr(spec, flag):
            return spec.id
    return None
