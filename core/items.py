"""아이템 드롭 (15 아이템 드롭). 맵에 떨어진 아이템을 탱크가 밟아서 줍는다.

여기에는 아이템의 수치, 데이터 구조, 순수 계산 함수만 둔다. 게임 상태에 반영하는 일은
core/rules.py가 이 함수들을 불러서 한다 (_end_turn에서 드롭, _on_drive에서 줍기, _on_fire에서 공격력 증가).

난수는 seed와 턴 번호로 만든 random.Random에서만 뽑는다. 그래서 같은 판은 로컬이든 호스트든
같은 턴에 같은 자리에 같은 아이템이 떨어진다 (rules의 "전역 난수를 읽지 않는다" 약속을 지킴).

core/는 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Iterable, Literal, Sequence

from core.types import TankState, Vec3

ItemKind = Literal["repair", "heal", "boost"]

# ---------------------------------------------------------------------------
# 수치 (15 · 수치와 이유)
# ---------------------------------------------------------------------------

ITEM_KINDS: tuple[str, ...] = ("repair", "heal", "boost")
# 드롭 가중치. 회복이 가장 흔하고, 판을 크게 흔드는 수리와 공격력 증가는 조금 드물다.
ITEM_WEIGHTS: dict[str, int] = {"heal": 4, "repair": 3, "boost": 3}

FIRST_DROP_ROUND = 2        # 두 번째 라운드가 시작될 때 첫 드롭 (첫 라운드는 아이템 없이 탐색)
DROP_EVERY_ROUNDS = 2       # 그다음부터 두 라운드마다 드롭

HEAL_AMOUNT = 30            # 회복량 (HP 100 기준 30%)
BOOST_TURNS = 3             # 공격력 증가가 남는 자기 턴 수 (주운 턴 포함)
BOOST_MULT = 1.3            # 공격력 배율. 치명타 75 → 98이라 만피 한 방 격파는 안 된다

PICKUP_RADIUS = 2.5         # 탱크 바닥 중심과 아이템 사이 수평 거리가 이 안이면 줍는다 (m)
MIN_TANK_GAP = 8.0          # 드롭 자리는 모든 탱크에서 이만큼 떨어진다 (떨어지자마자 줍는 일 방지)
MIN_ITEM_GAP = 6.0          # 아이템끼리 최소 거리
DROP_RADIUS_MAX = 30.0      # 지도 중심에서 이 반경 안에만 떨어진다 (가장자리 구석 방지)
DROP_MAX_SLOPE_DEG = 25.0   # 이보다 가파른 비탈에는 놓지 않는다 (탱크 등판 한계 35도보다 여유)
DROP_CANDIDATES = 24        # 자리 후보 수. 그중 가장 공평한 자리를 고른다

# 아이템 이름 (화면 문구)
ITEM_NAMES: dict[str, str] = {"repair": "수리 키트", "heal": "회복", "boost": "공격력 증가"}
# 조사까지 붙인 이름 (다른 플레이어가 주웠을 때 안내)
_ITEM_OBJ: dict[str, str] = {"repair": "수리 키트를", "heal": "회복 아이템을", "boost": "공격력 증가를"}


@dataclass(frozen=True)
class ItemDrop:
    """맵 위에 떨어져 있는 아이템 하나. ItemsUpdate로 네트워크에 실린다."""

    id: int                     # 판 안에서 0부터 증가하는 번호
    kind: str                   # "repair" | "heal" | "boost"
    pos: Vec3                   # 월드 좌표 (y는 지면 높이)


@dataclass(frozen=True)
class ItemPickup:
    """방금 누가 무엇을 주웠는지 (연출과 안내 문구용)."""

    tank_id: int
    item_id: int
    kind: str
    pos: Vec3
    hp: int                     # 주운 뒤 HP (회복이 아니면 그대로)
    boost: int                  # 주운 뒤 남은 공격력 증가 턴


# ---------------------------------------------------------------------------
# 드롭 시점과 개수
# ---------------------------------------------------------------------------


def is_drop_turn(turn_no: int, n_tanks: int) -> bool:
    """이 턴 번호가 시작될 때 아이템이 떨어지는지.

    라운드 = 탱크 수만큼의 턴 (모두 한 번씩 쏨). 두 번째 라운드의 첫 턴에 처음 떨어지고,
    그 뒤로 두 라운드마다 떨어진다. 2인이면 3, 7, 11 … 번째 턴, 4인이면 5, 13, 21 … 번째 턴.
    탱크 수는 판 시작 때의 수(격파 포함)로 셈해서 누가 격파돼도 주기가 흔들리지 않는다.
    """
    if n_tanks <= 0:
        return False
    first = n_tanks * (FIRST_DROP_ROUND - 1) + 1
    every = n_tanks * DROP_EVERY_ROUNDS
    return turn_no >= first and (turn_no - first) % every == 0


def drop_count(n_tanks: int) -> int:
    """한 번에 떨어지는 개수. 2인은 1개, 3인 이상(4인 개인전, 2대2)은 2개."""
    return 1 if n_tanks <= 2 else 2


def max_on_map(n_tanks: int) -> int:
    """맵 위에 동시에 있을 수 있는 최대 개수. 다 차 있으면 그 턴은 떨어지지 않는다."""
    return n_tanks + 1


# ---------------------------------------------------------------------------
# 드롭 자리 고르기
# ---------------------------------------------------------------------------


def _rng(seed: int, turn_no: int) -> random.Random:
    """seed와 턴 번호로 정해지는 난수기. 정수만 섞으므로 파이썬 실행마다 같다 (str hash와 달리)."""
    return random.Random(seed * 1_000_003 + turn_no * 7_919 + 17)


def _slope_ok(terrain, x: float, z: float, step: float = 1.0) -> bool:
    """(x, z) 둘레 1 m 안의 경사가 DROP_MAX_SLOPE_DEG 이하인지."""
    h = terrain.height(x, z)
    limit = math.tan(math.radians(DROP_MAX_SLOPE_DEG)) * step
    for dx, dz in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)):
        if abs(terrain.height(x + dx, z + dz) - h) > limit:
            return False
    return True


def _fairness(x: float, z: float, tanks: Sequence[TankState], teams: Sequence[int]) -> float:
    """자리의 불공평함 (작을수록 공평). 팀(개인전은 탱크)마다 가장 가까운 살아 있는 탱크까지의
    거리를 구하고, 가장 먼 팀과 가장 가까운 팀의 차이를 쓴다. 한쪽 바로 앞에 떨어지는 일을 줄인다."""
    best: dict[int, float] = {}
    for t in tanks:
        if t.hp <= 0:
            continue
        team = teams[t.id] if teams else t.id
        d = math.hypot(t.pos[0] - x, t.pos[2] - z)
        best[team] = min(best.get(team, d), d)
    if len(best) < 2:
        return 0.0
    return max(best.values()) - min(best.values())


def choose_spot(rng: random.Random, terrain, tanks: Sequence[TankState],
                taken: Iterable[Vec3], teams: Sequence[int] = (), avoid=None) -> Vec3 | None:
    """아이템 하나를 놓을 자리. 조건에 맞는 후보 중 가장 공평한 곳, 없으면 None.

    조건: 지도 안, 중심에서 DROP_RADIUS_MAX 안, 비탈이 완만, 모든 탱크(격파 포함, 잔해도 장애물)에서
    MIN_TANK_GAP 이상, 이미 있는 아이템에서 MIN_ITEM_GAP 이상.
    avoid(x, z, 지면 높이)가 True인 자리도 뺀다 (17: 기둥 같은 땅에 닿은 장애물 속은 주울 수 없다).
    """
    taken = list(taken)
    best: tuple[float, Vec3] | None = None
    for _ in range(DROP_CANDIDATES):
        # 원 안에 고르게 뽑으려고 반경은 sqrt를 쓴다
        r = DROP_RADIUS_MAX * math.sqrt(rng.random())
        a = rng.uniform(0.0, 2.0 * math.pi)
        x, z = r * math.cos(a), r * math.sin(a)
        if not terrain.in_bounds(x, z) or not _slope_ok(terrain, x, z):
            continue
        if any(math.hypot(t.pos[0] - x, t.pos[2] - z) < MIN_TANK_GAP for t in tanks):
            continue
        if any(math.hypot(p[0] - x, p[2] - z) < MIN_ITEM_GAP for p in taken):
            continue
        if avoid is not None and avoid(x, z, terrain.height(x, z)):
            continue
        score = _fairness(x, z, tanks, teams)
        if best is None or score < best[0]:
            best = (score, (x, terrain.height(x, z), z))
    return best[1] if best else None


def roll_drops(seed: int, turn_no: int, terrain, tanks: Sequence[TankState], items: Sequence[ItemDrop],
               next_id: int, teams: Sequence[int] = (), avoid=None) -> list[ItemDrop]:
    """이 턴에 새로 떨어질 아이템 목록 (드롭 턴이 아니면 빈 목록).

    종류는 ITEM_WEIGHTS로 뽑고, 자리는 choose_spot. 맵 위 개수가 max_on_map에 닿으면 그만 떨어뜨린다.
    같은 (seed, turn_no, 탱크 위치, 기존 아이템)이면 언제나 같은 결과다.
    """
    n = len(tanks)
    if not is_drop_turn(turn_no, n):
        return []
    rng = _rng(seed, turn_no)
    kinds = list(ITEM_WEIGHTS)
    weights = [ITEM_WEIGHTS[k] for k in kinds]
    room = max(0, max_on_map(n) - len(items))
    taken = [it.pos for it in items]
    new: list[ItemDrop] = []
    for _ in range(min(drop_count(n), room)):
        kind = rng.choices(kinds, weights)[0]
        spot = choose_spot(rng, terrain, tanks, taken, teams, avoid)
        if spot is None:
            break
        new.append(ItemDrop(next_id + len(new), kind, spot))
        taken.append(spot)
    return new


# ---------------------------------------------------------------------------
# 줍기와 효과
# ---------------------------------------------------------------------------


def touching(pos: Vec3, items: Sequence[ItemDrop]) -> list[ItemDrop]:
    """탱크 바닥 중심 pos에서 PICKUP_RADIUS 안에 있는 아이템들 (가까운 순)."""
    near = [(math.hypot(it.pos[0] - pos[0], it.pos[2] - pos[2]), it) for it in items]
    return [it for d, it in sorted(near, key=lambda p: (p[0], p[1].id)) if d <= PICKUP_RADIUS]


def heal(hp: int, max_hp: int) -> int:
    """회복 아이템을 먹은 뒤 HP. 최대 HP를 넘지 않는다."""
    return min(max_hp, hp + HEAL_AMOUNT)


def boosted(amount: int, boost_turns: int) -> int:
    """공격력 증가가 남아 있으면 피해에 BOOST_MULT를 곱한다 (반올림). 0은 0 그대로."""
    if boost_turns <= 0 or amount <= 0:
        return amount
    return round(amount * BOOST_MULT)


def pickup_message(kind: str, name: str | None, mine: bool, kits: int | None = None) -> str:
    """주웠을 때 안내 문구. 예: "회복 +30", "cat 님이 공격력 증가를 주웠습니다"."""
    if mine:
        if kind == "heal":
            return f"회복 +{HEAL_AMOUNT}"
        if kind == "boost":
            return f"공격력 증가 ×{BOOST_MULT} ({BOOST_TURNS}턴)"
        if kind == "repair":
            return "수리 키트 +1" + (f" (남은 수리 {kits}회)" if kits is not None else "")
    return f"{name or '상대'} 님이 {_ITEM_OBJ.get(kind, kind + '을(를)')} 주웠습니다"


def boost_tag(turns: int) -> str:
    """HUD 카드에 붙이는 공격력 증가 표시. 없으면 빈 문자열."""
    return f"공격↑{turns}" if turns > 0 else ""
