"""경험치, 레벨, 매칭 규칙 (10 데이터베이스 · 경험치와 레벨, 07 네트워크 · 레벨 매칭).

순수 계산만 둔다. DB(net/db.py), 호스트(net/host.py), 화면(client/)이 같은 값을 쓰도록
수치와 공식을 여기 한곳에 모았다. core/ 규칙대로 ursina, net, client를 import하지 않는다.

경험치 설계 (근거는 볼트 "10 데이터베이스 · 경험치와 레벨")
- 판 하나: 승리 100, 패배 40, 무승부 60. 지더라도 꾸준히 오르게 해서 실력 차가 커도 진행이 멈추지 않는다.
- 연결이 끊겨 끝난 판: 남은 승자 60, 나간 사람 0 (판을 버리는 것으로 이득을 보지 않게).
- 언더독 보너스: 나보다 레벨이 높은 상대를 이기면 레벨 차 1마다 +20.
- 레벨 기준 누적 경험치: 1→0, 2→150, 3→400, 4→750, 5→1200.
  승률 50%면 판당 평균 70이라 첫 레벨업은 2~3판, 레벨 5까지는 약 17판 걸린다.

매칭 설계
- 대기열에서 레벨 차이가 허용 범위 안인 사람끼리 묶는다. 처음 허용 차이는 1이고,
  가장 오래 기다린 사람의 대기 시간이 20초 늘 때마다 1씩 넓힌다 (사람이 적어도 결국 매칭된다).
- 판 레벨은 참가자 중 가장 낮은 레벨이다. 모두가 그 레벨의 함수를 전부 쓸 수 있어 공평하다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Hashable, Iterable, Sequence

from core.levels import MAX_LEVEL, MIN_LEVEL

# 레벨 i+1에 도달하는 데 필요한 누적 경험치. 인덱스 0이 레벨 1이다.
LEVEL_XP: tuple[int, ...] = (0, 150, 400, 750, 1200)
assert len(LEVEL_XP) == MAX_LEVEL - MIN_LEVEL + 1, "레벨 수와 경험치 표 길이가 다르다"

# 판 결과별 기본 경험치
WIN_XP = 100
LOSS_XP = 40
DRAW_XP = 60
# 상대가 연결을 끊어 이긴 경우 (실제로 끝까지 싸우지 않았으므로 무승부와 같게)
DISCONNECT_WIN_XP = 60
# 연결을 끊어 진 경우
DISCONNECT_LOSS_XP = 0
# 나보다 높은 레벨의 상대를 이겼을 때 레벨 차 1마다 더 주는 경험치
UNDERDOG_BONUS = 20

# 매칭 허용 레벨 차이: 처음 1, MATCH_WIDEN_SECONDS마다 1씩 넓어진다
BASE_LEVEL_GAP = 1
MATCH_WIDEN_SECONDS = 20.0
MAX_LEVEL_GAP = MAX_LEVEL - MIN_LEVEL


def level_for_xp(xp: int) -> int:
    """누적 경험치로 레벨을 구한다 (1~5). 음수는 0으로 본다."""
    level = MIN_LEVEL
    for i, need in enumerate(LEVEL_XP):
        if xp >= need:
            level = MIN_LEVEL + i
    return level


def min_xp_for_level(level: int) -> int:
    """그 레벨이 시작되는 누적 경험치."""
    if not MIN_LEVEL <= level <= MAX_LEVEL:
        raise ValueError(f"레벨은 {MIN_LEVEL}~{MAX_LEVEL}만 있습니다: {level}")
    return LEVEL_XP[level - MIN_LEVEL]


@dataclass(frozen=True)
class XpBar:
    """경험치 막대 표시용 값.

    into: 지금 레벨 안에서 쌓은 경험치, span: 다음 레벨까지 필요한 전체 양.
    최고 레벨이면 span은 None이고 막대는 가득 찬 것으로 그린다.
    """

    level: int
    xp: int
    into: int
    span: int | None

    @property
    def ratio(self) -> float:
        """막대 채움 비율 0~1."""
        if self.span is None:
            return 1.0
        return max(0.0, min(1.0, self.into / self.span))

    @property
    def to_next(self) -> int | None:
        """다음 레벨까지 남은 경험치. 최고 레벨이면 None."""
        return None if self.span is None else self.span - self.into


def xp_bar(xp: int) -> XpBar:
    """누적 경험치를 레벨과 막대 값으로 바꾼다."""
    xp = max(0, int(xp))
    level = level_for_xp(xp)
    start = min_xp_for_level(level)
    if level >= MAX_LEVEL:
        return XpBar(level, xp, xp - start, None)
    return XpBar(level, xp, xp - start, min_xp_for_level(level + 1) - start)


def match_xp(won: bool | None, reason: str, my_level: int, other_levels: Iterable[int]) -> int:
    """판 하나에서 얻는 경험치.

    won: True 승리, False 패배, None 무승부.
    reason: 판 종료 이유 ('hp', 'forfeit', 'disconnect').
    my_level, other_levels: 판을 시작할 때의 레벨 (언더독 보너스 계산용).
    """
    others = list(other_levels)
    if reason == "disconnect":
        if won is True:
            return DISCONNECT_WIN_XP
        return DISCONNECT_LOSS_XP
    if won is None:
        return DRAW_XP
    if not won:
        return LOSS_XP
    # 이긴 사람: 진 사람들 중 가장 높은 레벨과의 차이만큼 보너스
    gap = max((lv - my_level for lv in others), default=0)
    return WIN_XP + UNDERDOG_BONUS * max(0, gap)


def match_level(levels: Iterable[int]) -> int:
    """참가자 레벨로 판 레벨을 정한다: 가장 낮은 레벨 (모두가 쓸 수 있는 함수만)."""
    lv = list(levels)
    return min(lv) if lv else MIN_LEVEL


def allowed_gap(waited: float) -> int:
    """기다린 시간(초)에 따른 허용 레벨 차이. 1에서 시작해 20초마다 1씩, 최대 4."""
    extra = int(max(0.0, waited) // MATCH_WIDEN_SECONDS)
    return min(MAX_LEVEL_GAP, BASE_LEVEL_GAP + extra)


@dataclass(frozen=True)
class Waiting:
    """매칭 대기열의 한 사람. key는 호출하는 쪽이 사람을 찾는 데 쓰는 값."""

    key: Hashable
    level: int
    waited: float     # 기다린 시간 (초)


def pick_group(waiting: Sequence[Waiting], size: int) -> list[Hashable] | None:
    """대기열에서 한 판을 이룰 size명을 고른다. 묶을 수 없으면 None.

    레벨순으로 정렬한 뒤 연속한 size명씩 창을 밀며 본다. 창 안의 레벨 차(최고 - 최저)가
    창 안에서 가장 오래 기다린 사람의 허용 차이 이하이면 후보가 된다.
    후보 중 레벨 차가 가장 작은 창, 같으면 더 오래 기다린 사람이 있는 창을 고른다.
    돌려주는 key 순서는 넘겨받은 대기열 순서(먼저 온 순서)다.
    """
    if size < 2 or len(waiting) < size:
        return None
    order = {w.key: i for i, w in enumerate(waiting)}
    ranked = sorted(waiting, key=lambda w: (w.level, -w.waited))
    best: tuple[int, float] | None = None
    best_group: list[Waiting] | None = None
    for i in range(len(ranked) - size + 1):
        group = ranked[i:i + size]
        spread = group[-1].level - group[0].level
        longest = max(w.waited for w in group)
        if spread > allowed_gap(longest):
            continue
        score = (spread, -longest)
        if best is None or score < best:
            best, best_group = score, group
    if best_group is None:
        return None
    return sorted((w.key for w in best_group), key=order.__getitem__)
