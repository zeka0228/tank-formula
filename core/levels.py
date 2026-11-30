"""레벨별 수식 권한과 비용 한도 (03 수식 시스템 · 레벨 해금). 담당: 에이전트 A.

지금은 계약 단계의 stub이다. get_level의 시그니처만 고정한다.
"""

from __future__ import annotations

from core.types import LevelSpec

# 레벨 번호 범위 (1 ~ 5)
MIN_LEVEL = 1
MAX_LEVEL = 5


def get_level(level_id: int) -> LevelSpec:
    """레벨 번호로 LevelSpec을 돌려준다. 범위 밖이면 ValueError.

    stub: 에이전트 A가 레벨 1~5의 실제 값으로 채운다.
    """
    raise NotImplementedError("에이전트 A가 구현할 예정")
