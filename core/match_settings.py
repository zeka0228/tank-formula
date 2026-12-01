"""판 설정 (S-067): 커스텀 방에서 방장이 바꾸는 턴 시간, 레벨, 비용 한도, 연료, 체력.

공개 매칭과 오프라인 대전은 기본값(DEFAULT) 그대로다. 커스텀 방에서만 방장이 고를 수 있고,
호스트는 받은 값을 clamp로 다시 고친 뒤에만 쓴다 (클라이언트 값을 믿지 않음).

값마다 고를 수 있는 목록(CHOICES)을 두고 화살표로 한 칸씩 옮긴다. 목록에 없는 값이 와도
가장 가까운 값으로 맞춘다. 모든 값은 정수라 JSON으로 그대로 오간다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from core import levels

# 고를 수 있는 값 (작은 것부터). 0은 '기본'(레벨 1은 자동, 비용은 레벨 기본 한도)
TURN_TIMES = (20, 30, 45, 60, 90, 120)          # 턴 제한 시간 (초)
COST_CAPS = (0, 8, 14, 22, 32, 45, 60, 80)      # 0 = 레벨 기본 한도
FUELS = (0, 5, 10, 15, 25, 40)                  # 턴당 이동 연료 (m)
HPS = (50, 100, 150, 200, 300)                  # 시작 체력 (= 최대 체력)
LEVEL_CHOICES = (0, 1, 2, 3, 4, 5)              # 0 = 자동 (참가자 중 가장 낮은 레벨)

CHOICES: dict[str, tuple[int, ...]] = {
    "level": LEVEL_CHOICES,
    "turn_time": TURN_TIMES,
    "cost_cap": COST_CAPS,
    "fuel": FUELS,
    "hp": HPS,
}

# 화면에 보이는 이름 (설정 줄 순서)
TITLES: dict[str, str] = {
    "level": "레벨",
    "turn_time": "턴 시간",
    "cost_cap": "비용 한도",
    "fuel": "연료",
    "hp": "체력",
}


@dataclass(frozen=True)
class MatchSettings:
    """판 설정 한 묶음. 기본값이 공개 매칭과 같은 규칙이다 (core/rules의 상수와 같아야 함)."""

    level: int = 0           # 0이면 자동 (참가자 중 가장 낮은 레벨). 1~5면 그 레벨
    turn_time: int = 60      # 턴 제한 시간 (초)
    cost_cap: int = 0        # 수식 비용 한도. 0이면 레벨 기본 한도
    fuel: int = 15           # 턴당 이동 연료 (m)
    hp: int = 100            # 시작 체력이자 최대 체력 (회복 아이템도 여기까지)


DEFAULT = MatchSettings()


def nearest(key: str, value: int) -> int:
    """value를 그 항목의 고를 수 있는 값 중 가장 가까운 것으로 (같으면 작은 쪽)."""
    options = CHOICES[key]
    return min(options, key=lambda v: (abs(v - value), v))


def clamp(s: MatchSettings, max_level: int = levels.MAX_LEVEL) -> MatchSettings:
    """모든 값을 고를 수 있는 값으로 맞춘다. 레벨은 max_level(모두가 연 레벨)을 넘지 않는다."""
    out = MatchSettings(**{k: nearest(k, int(getattr(s, k))) for k in CHOICES})
    if out.level > max_level:
        out = replace(out, level=max(levels.MIN_LEVEL, max_level))
    return out


def step(s: MatchSettings, key: str, d: int, max_level: int = levels.MAX_LEVEL) -> MatchSettings:
    """key 항목을 목록에서 d칸(-1 이전, +1 다음) 옮긴다. 끝에서는 멈춘다. 레벨은 max_level까지."""
    options = [v for v in CHOICES[key] if key != "level" or v <= max_level]
    cur = nearest(key, getattr(s, key))
    i = options.index(cur) if cur in options else len(options) - 1
    i = max(0, min(len(options) - 1, i + d))
    return replace(s, **{key: options[i]})


def resolve_level(s: MatchSettings, auto_level: int) -> int:
    """판 레벨: 설정이 0(자동)이면 auto_level (참가자 중 가장 낮은 레벨)."""
    return s.level if s.level else auto_level


def value_text(key: str, value: int, auto_level: int | None = None) -> str:
    """설정 값 한 칸 글자. 예: '60초', '레벨 기본 (22)', '자동 (Lv 2)'."""
    if key == "level":
        if value == 0:
            return f"자동 (Lv {auto_level})" if auto_level else "자동"
        return f"Lv {value} {levels.get_level(value).name}"
    if key == "turn_time":
        return f"{value}초"
    if key == "cost_cap":
        if value == 0:
            if auto_level:
                return f"레벨 기본 ({levels.get_level(auto_level).cost_cap})"
            return "레벨 기본"
        return str(value)
    if key == "fuel":
        return f"{value} m" if value else "0 (이동 없음)"
    return str(value)
