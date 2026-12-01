"""공개 매칭 알고리즘 (1대1, 4인 개인전, 2대2 팀전). 근거와 증명은 볼트 "13 MMR과 매칭 알고리즘".

순수 계산만 둔다. 호스트(net/host.py)가 대기열을 Ticket 목록으로 넘기면 어떤 사람들을
어떤 판(과 팀)으로 묶을지 Plan으로 돌려준다.

목적 함수 (모든 모드 공통)
    J = Σ_(판 G) cost(G) + Σ_(못 묶인 사람 i) λ_i
- cost(G) = -ln q(G). q는 TrueSkill 매치 품질(core/rating.quality, 0~1)이라
  Σ cost를 줄이는 것은 모든 판 품질의 곱(= 모두가 비등할 확률)을 키우는 것과 같다.
- λ_i = LAMBDA0 · (1 + 기다린 시간 / WAIT_REF): 오래 기다린 사람을 남겨 두는 벌점.
  LAMBDA0을 크게 잡아서, 허용 범위 안의 판은 만들 수 있으면 만든다 (오래 기다린 사람이 먼저).
- 허용 범위(feasible): 판 안의 MMR 폭과 레벨 폭이 그 판에서 가장 오래 기다린 사람의 허용 폭 이하.
  허용 폭은 codeground의 personal_gap처럼 기본값 + 불확실도 + 대기 시간으로 넓어진다.

알고리즘 (codeground의 "작으면 정확, 크면 빠르게" 하이브리드를 모드별로)
- 1대1: 인원 ≤ 50이면 헝가리안(할당 문제 완화, 하한) + 순환 분해 복구, 크면 정렬 구간 DP.
- 4인 개인전, 2대2: 인원 ≤ EXACT_MAX면 비트마스크 DP로 J의 정확한 최솟값.
  크면 정렬 구간 DP(MMR 폭만 보는 경우 정확함이 증명된 구조)로 시작해 국소 탐색으로 다듬는다.
- 2대2 팀 나누기: 4명이면 나누는 방법이 3가지뿐이라 모두 계산해 품질이 가장 높은 것을 고른다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations
from typing import Hashable, Sequence

from core import progression, rating

# ---------------------------------------------------------------------------
# 모드
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Mode:
    """게임 모드. players명이 team_size명씩 팀을 이룬다 (team_size 1이면 개인전)."""

    key: str
    players: int
    team_size: int
    name: str            # 화면 표시 이름

    @property
    def n_teams(self) -> int:
        return self.players // self.team_size


MODES: dict[str, Mode] = {
    "duel": Mode("duel", 2, 1, "1대1"),
    "ffa": Mode("ffa", 4, 1, "4인 개인전"),
    "team": Mode("team", 4, 2, "2대2 팀전"),
}

# ---------------------------------------------------------------------------
# 수치 (추측 값, 시험 매치 뒤 조정)
# ---------------------------------------------------------------------------

# 허용 MMR 폭 = round10(G_MIN + K_SIGMA · (sigma / SIGMA0)) + STEP_MMR · min(⌊기다린 초 / STEP_SECONDS⌋, STEP_MAX)
# 기다린 시간 몫은 1초마다 조금씩이 아니라 10초마다 80씩 계단으로 넓힌다 (S-059). 화면 숫자가 계속 바뀌면
# 정신없다는 사용자 의견. 60초에 +480으로 예전 연속식(60초에 +450)과 거의 같은 속도다.
G_MIN = 150.0
K_SIGMA = 150.0          # 배치 중(불확실도 큼)이면 넓게: 어차피 실력을 잘 모른다
STEP_MMR = 80.0          # 한 계단에 넓히는 MMR
STEP_SECONDS = 10.0      # 계단 간격 (초)
STEP_MAX = 6             # 계단 수 상한 (60초, +480)
FORCE_AFTER = 90.0       # 이만큼 기다리면 MMR 폭 제한을 푼다 (codeground의 강제 매칭, 레벨 폭은 그대로)
LAMBDA0 = 10.0           # 못 묶인 사람 한 명의 기본 벌점 (cost 한 판보다 충분히 크게)
WAIT_REF = 30.0          # 30초 기다릴 때마다 벌점이 기본값만큼 더 커진다
HUNGARIAN_MAX = 50       # 1대1: 이 인원 이하면 헝가리안 (codeground threshold)
EXACT_MAX = 12           # 4인: 이 인원 이하면 정확한 비트마스크 DP (측정: 볼트 13장)
INTERVAL_SPAN = 3        # 구간 DP에서 한 판이 걸칠 수 있는 최대 폭 = players × 이 값
_INF = float("inf")


@dataclass(frozen=True)
class Ticket:
    """대기열의 한 사람. key는 호출하는 쪽이 사람을 찾는 값."""

    key: Hashable
    mu: float
    sigma: float
    level: int
    waited: float        # 기다린 시간 (초)
    same_level: bool = False   # 레벨이 같은 사람하고만 묶기 (S-059)
    party: Hashable = None     # 파티 (S-071). 같은 값의 사람은 모두 한 판, 같은 팀에 들어간다. None이면 혼자
    party_size: int = 1        # 그 파티의 인원 (대기열에 다 모인 파티만 넘긴다)


@dataclass(frozen=True)
class Match:
    """묶인 판 하나. teams는 팀별 key 목록 (개인전은 한 팀에 한 명)."""

    teams: tuple[tuple[Hashable, ...], ...]
    cost: float
    quality: float

    @property
    def keys(self) -> tuple[Hashable, ...]:
        """자리 순서. 팀전이면 A1, B1, A2, B2처럼 팀을 번갈아 앉힌다 (턴이 번갈아 돌도록)."""
        width = max(len(t) for t in self.teams)
        return tuple(t[i] for i in range(width) for t in self.teams if i < len(t))


@dataclass(frozen=True)
class Plan:
    """매칭 결과. objective는 J, lower_bound는 알 때만 (헝가리안 완화값)."""

    matches: tuple[Match, ...]
    waiting: tuple[Hashable, ...]
    algo: str
    objective: float
    lower_bound: float | None = None


# ---------------------------------------------------------------------------
# 허용 범위와 비용
# ---------------------------------------------------------------------------


def mmr_tolerance(t: Ticket) -> float:
    """이 사람이 받아들이는 MMR 폭. FORCE_AFTER초를 넘으면 무한대.

    기본 폭은 10 단위로 반올림하고, 기다린 시간은 STEP_SECONDS초마다 STEP_MMR씩 계단으로 더한다 (S-059).
    """
    if t.waited >= FORCE_AFTER:
        return _INF
    base = round((G_MIN + K_SIGMA * min(t.sigma / rating.SIGMA0, 1.0)) / 10.0) * 10.0
    steps = min(int(max(t.waited, 0.0) // STEP_SECONDS), STEP_MAX)
    return base + STEP_MMR * steps


def _units(group: Sequence[Ticket]) -> list[tuple[float, int]]:
    """폭을 잴 단위 (MMR, 레벨). 혼자 온 사람은 그대로, 파티는 한 단위로 (MMR 평균, 가장 낮은 레벨).

    파티는 친구끼리 스스로 모인 것이라, 파티 안의 실력 차이로 매칭이 막히지 않게 한다 (S-071).
    """
    units: list[tuple[float, int]] = []
    parties: dict[Hashable, list[Ticket]] = {}
    for t in group:
        if t.party is None:
            units.append((t.mu, t.level))
        else:
            parties.setdefault(t.party, []).append(t)
    for members in parties.values():
        units.append((sum(t.mu for t in members) / len(members), min(t.level for t in members)))
    return units


def parties_whole(group: Sequence[Ticket]) -> bool:
    """판 안의 파티가 모두 빠짐없이 들어왔는지 (파티 일부만 판에 들어가면 안 된다)."""
    count: dict[Hashable, int] = {}
    for t in group:
        if t.party is not None:
            count[t.party] = count.get(t.party, 0) + 1
    return all(count[t.party] == t.party_size for t in group if t.party is not None)


def feasible(group: Sequence[Ticket]) -> bool:
    """판으로 묶어도 되는지: MMR 폭과 레벨 폭이 가장 오래 기다린 사람의 허용 폭 이하.

    레벨 폭은 기존 레벨 매칭 규칙(progression.allowed_gap)을 그대로 쓴다. 판 레벨이 가장 낮은 사람
    기준이라 레벨 차가 크면 높은 사람이 해금한 함수를 못 쓰기 때문이다.
    파티(S-071)는 모두 함께 들어와야 하고, 폭은 파티를 한 단위로 보고 잰다 (_units).
    """
    if not parties_whole(group):
        return False
    longest = max(group, key=lambda t: (t.waited, -t.sigma))
    units = _units(group)
    spread = max(u[0] for u in units) - min(u[0] for u in units)
    lv_spread = max(u[1] for u in units) - min(u[1] for u in units)
    # "레벨 다른 사람과 매칭하지 않기"를 켠 사람이 한 명이라도 있으면 그 판은 모두 같은 레벨이어야 한다 (S-059).
    # 켠 사람은 자기 약속이 지켜지고, 끈 사람은 같은 레벨인 켠 사람과도 묶일 수 있다
    lv_limit = 0 if any(t.same_level for t in group) else progression.allowed_gap(longest.waited)
    return spread <= mmr_tolerance(longest) and lv_spread <= lv_limit


def skip_penalty(t: Ticket) -> float:
    """못 묶였을 때의 벌점 λ."""
    return LAMBDA0 * (1.0 + max(t.waited, 0.0) / WAIT_REF)


def _cost_of(q: float) -> float:
    return -math.log(q) if q > 1e-300 else 690.0


def split_teams(group: Sequence[Ticket], mode: Mode) -> tuple[tuple[tuple[Ticket, ...], ...], float]:
    """group을 mode의 팀으로 나누고 (팀들, 품질 q)를 돌려준다.

    개인전은 한 사람이 한 팀. 팀전은 가능한 모든 나누기를 계산해 q가 가장 큰 것을 고른다
    (2대2는 3가지). 정렬된 a ≤ b ≤ c ≤ d에서 합 차이가 가장 작은 나누기는 항상 {a, d} vs {b, c}이지만
    (볼트 13장 정리 3), q는 sigma도 보므로 3가지를 모두 계산한다.
    """
    beta = rating.MODE_BETA.get(mode.key, rating.BETA)
    if mode.team_size == 1:
        teams = tuple((t,) for t in group)
        return teams, rating.quality([[rating.Rating(t.mu, t.sigma)] for t in group], beta=beta)
    first, rest = group[0], list(group[1:])
    best: tuple[tuple[tuple[Ticket, ...], ...], float] | None = None
    # 첫 사람이 들어간 팀을 정하면 나머지가 정해진다 (같은 나누기를 두 번 세지 않음). 2팀만 지원
    for mates in combinations(rest, mode.team_size - 1):
        a = (first, *mates)
        b = tuple(t for t in rest if t not in mates)
        if not _party_together(a, b):
            continue   # 파티를 두 팀으로 가르는 나누기는 고르지 않는다 (S-071)
        q = rating.quality([[rating.Rating(t.mu, t.sigma) for t in a], [rating.Rating(t.mu, t.sigma) for t in b]],
                           beta=beta)
        if best is None or q > best[1]:
            best = ((a, b), q)
    if best is None:
        # 파티 때문에 나눌 수 없는 묶음 (예: 3명 파티). 품질 -1로 알려 group_cost가 버린다
        return (tuple(group[:mode.team_size]), tuple(group[mode.team_size:])), -1.0
    return best


def _party_together(*teams: Sequence[Ticket]) -> bool:
    """같은 파티 사람이 모두 같은 팀에 있는지."""
    where: dict[Hashable, int] = {}
    for i, team in enumerate(teams):
        for t in team:
            if t.party is not None and where.setdefault(t.party, i) != i:
                return False
    return True


def group_cost(group: Sequence[Ticket], mode: Mode) -> tuple[float, tuple[tuple[Ticket, ...], ...], float]:
    """판 하나의 (cost, 팀, q). 허용 범위 밖이면 cost는 무한대."""
    if not feasible(group):
        return _INF, (), 0.0
    teams, q = split_teams(group, mode)
    if q < 0.0:
        return _INF, (), 0.0
    return _cost_of(q), teams, q


def _match(teams: tuple[tuple[Ticket, ...], ...], cost: float, q: float) -> Match:
    return Match(tuple(tuple(t.key for t in team) for team in teams), cost, q)


# ---------------------------------------------------------------------------
# 진입 함수
# ---------------------------------------------------------------------------


def plan(tickets: Sequence[Ticket], mode: Mode | str) -> Plan:
    """대기열 tickets를 mode의 판으로 묶는다. 인원이 모자라면 빈 Plan."""
    mode = MODES[mode] if isinstance(mode, str) else mode
    tickets = list(tickets)
    if len(tickets) < mode.players:
        return Plan((), tuple(t.key for t in tickets), "none", sum(skip_penalty(t) for t in tickets))
    if mode.players == 2:
        if len(tickets) <= HUNGARIAN_MAX:
            return hungarian_pairs(tickets, mode)
        return interval_dp(tickets, mode)
    if len(tickets) <= EXACT_MAX:
        return exact_groups(tickets, mode)
    return local_search(interval_dp(tickets, mode), tickets, mode)


def evaluate(matches: Sequence[Match], tickets: Sequence[Ticket]) -> float:
    """주어진 판 목록의 목적 함수 J."""
    used = {k for m in matches for team in m.teams for k in team}
    return sum(m.cost for m in matches) + sum(skip_penalty(t) for t in tickets if t.key not in used)


# ---------------------------------------------------------------------------
# 1대1: 헝가리안 (할당 완화) + 순환 분해 복구
# ---------------------------------------------------------------------------


def hungarian(cost: list[list[float]]) -> list[int]:
    """정사각 비용 행렬의 최소 비용 할당 (Kuhn-Munkres, 퍼텐셜 방식 O(n³)).

    돌려주는 assign[i]는 i행이 고른 열. 무한대 비용은 아주 큰 유한값으로 바꿔 계산한다.
    """
    n = len(cost)
    big = 1e9
    a = [[0.0] * (n + 1)] + [[0.0] + [min(c, big) for c in row] for row in cost]   # 1부터 세는 행렬
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    p = [0] * (n + 1)          # p[j]: j열에 할당된 행
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [_INF] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], _INF, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = a[i0][j] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:                    # 찾은 증가 경로를 따라 할당을 바꾼다
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    assign = [0] * n
    for j in range(1, n + 1):
        assign[p[j] - 1] = j - 1
    return assign


def hungarian_pairs(tickets: Sequence[Ticket], mode: Mode) -> Plan:
    """1대1 짝짓기. 헝가리안으로 하한을 구하고, 순열의 순환을 짝으로 복구한다.

    1. 행렬 C[i][j] = cost(i, j) / 2 (i ≠ j), C[i][i] = λ_i.
       어떤 짝짓기든 짝은 2-순환, 남은 사람은 고정점인 순열이 되고 그 비용이 정확히 J이므로
       최소 할당값은 J의 하한이다 (할당 문제는 짝짓기 문제의 완화).
    2. 최소 할당 순열을 순환으로 나눈다. 고정점은 대기, 2-순환은 그대로 짝.
       길이 3 이상인 순환은 순환 위 이웃끼리만 짝짓는 문제를 DP로 정확히 푼다.
    3. 남은 사람끼리 다시 1~2를 반복하고, 작은 이웃(짝 2개 + 대기 2명)을 정확히 다시 푸는 국소 탐색으로 다듬는다.
    4. 결과 J가 하한과 같으면 최적이 증명된 것이다 (Plan.lower_bound로 비교).
    codeground는 순열에서 겹치지 않는 (i, assign[i])를 앞에서부터 골랐는데,
    그러면 3-순환에서 사람을 버리거나 비싼 짝을 고를 수 있어 이 복구 방식으로 바꿨다.
    """
    n = len(tickets)
    pair: dict[tuple[int, int], tuple[float, tuple, float]] = {}

    def pc(i: int, j: int) -> float:
        """i, j 짝의 비용 (캐시)."""
        key = (min(i, j), max(i, j))
        if key not in pair:
            pair[key] = group_cost([tickets[key[0]], tickets[key[1]]], mode)
        return pair[key][0]

    lam = [skip_penalty(t) for t in tickets]
    lower: float | None = None
    chosen: list[tuple[int, int]] = []
    left = list(range(n))
    # 남은 사람끼리 헝가리안을 다시 돌린다. 처음 한 번의 할당값이 전체 J의 하한이다.
    while len(left) >= 2:
        c = [[lam[i] if i == j else pc(i, j) / 2.0 for j in left] for i in left]
        assign = hungarian(c)
        if lower is None:
            lower = sum(min(c[a][assign[a]], 1e9) for a in range(len(left)))
        seen = [False] * len(left)
        found: list[tuple[int, int]] = []
        for s0 in range(len(left)):
            if seen[s0]:
                continue
            cyc = []
            x = s0
            while not seen[x]:
                seen[x] = True
                cyc.append(left[x])
                x = assign[x]
            found.extend(_best_cycle_matching(cyc, pc, lam))
        if not found:
            break
        chosen.extend(found)
        used_now = {i for ij in found for i in ij}
        left = [i for i in left if i not in used_now]
    chosen = _improve_pairs(chosen, left, pc, lam)
    matches = []
    for i, j in chosen:
        cost, teams, q = pair[(min(i, j), max(i, j))]
        matches.append(_match(teams, cost, q))
    used = {i for ij in chosen for i in ij}
    waiting = tuple(tickets[i].key for i in range(n) if i not in used)
    obj = sum(m.cost for m in matches) + sum(lam[i] for i in range(n) if i not in used)
    return Plan(tuple(matches), waiting, "hungarian", obj, lower)


def _exact_pairs(nodes: list[int], pc, lam: list[float]) -> tuple[float, list[tuple[int, int]]]:
    """nodes 안에서 (짝 비용 + 남는 사람 λ) 최소인 짝짓기를 비트마스크 DP로 정확히 구한다 (작은 집합 전용)."""
    memo: dict[int, tuple[float, list[tuple[int, int]]]] = {0: (0.0, [])}

    def go(mask: int) -> tuple[float, list[tuple[int, int]]]:
        if mask in memo:
            return memo[mask]
        low = (mask & -mask).bit_length() - 1
        rest = mask & ~(1 << low)
        val, prs = go(rest)
        best = (val + lam[nodes[low]], prs)
        m = rest
        while m:
            j = (m & -m).bit_length() - 1
            m &= m - 1
            c = pc(nodes[low], nodes[j])
            if c < _INF:
                val, prs = go(rest & ~(1 << j))
                if val + c < best[0]:
                    best = (val + c, prs + [(nodes[low], nodes[j])])
        memo[mask] = best
        return best

    return go((1 << len(nodes)) - 1)


def _improve_pairs(pairs: list[tuple[int, int]], left: list[int], pc, lam: list[float]) -> list[tuple[int, int]]:
    """짝 목록을 작은 이웃의 정확한 재배치로 다듬는다 (큰 이웃 국소 탐색).

    이웃 = 짝 두 개 + 대기 중인 사람 두 명까지 (최대 6명). 그 안에서 짝짓기를 _exact_pairs로 다시 풀어
    J가 엄격히 줄면 받는다. 짝 맞바꾸기, 대기자와 교체, 길이 5 이하의 증가 경로(대기 - 짝 - 짝 - 대기)를
    모두 포함한다. J가 엄격히 줄 때만 받으므로 반드시 멈춘다.
    """
    pairs = list(pairs)
    left = list(left)

    def current(sub_pairs, sub_left) -> float:
        return sum(pc(a, b) for a, b in sub_pairs) + sum(lam[w] for w in sub_left)

    improved = True
    while improved:
        improved = False
        pair_sets = [()] + [(x,) for x in range(len(pairs))] + list(combinations(range(len(pairs)), 2))
        left_sets = [()] + [(u,) for u in range(len(left))] + list(combinations(range(len(left)), 2))
        for ps in pair_sets:
            for ls in left_sets:
                if len(ps) * 2 + len(ls) < 2 or (not ps and len(ls) < 2):
                    continue
                sub_pairs = [pairs[x] for x in ps]
                sub_left = [left[u] for u in ls]
                nodes = [v for pr in sub_pairs for v in pr] + sub_left
                val, new_pairs = _exact_pairs(nodes, pc, lam)
                if val < current(sub_pairs, sub_left) - 1e-9:
                    pairs = [pr for x, pr in enumerate(pairs) if x not in ps] + new_pairs
                    used = {v for pr in new_pairs for v in pr}
                    left = [w for u, w in enumerate(left) if u not in ls] + [v for v in nodes if v not in used]
                    improved = True
                    break
            if improved:
                break
    return pairs


def _best_cycle_matching(cyc: list[int], pc, lam: list[float]) -> list[tuple[int, int]]:
    """순환 v0→v1→…→v(L-1)→v0 위에서 이웃끼리만 짝지어 (짝 비용 + 남는 사람 λ) 최소인 짝 목록.

    고리를 끊어 경로 DP를 두 번 한다: v0이 v(L-1)과 짝인 경우와 아닌 경우.
    """
    L = len(cyc)
    if L == 1:
        return []
    if L == 2:
        i, j = cyc
        return [(i, j)] if pc(i, j) < lam[i] + lam[j] else []

    def path(nodes: list[int]) -> tuple[float, list[tuple[int, int]]]:
        """경로 위 이웃 짝짓기 DP. f[k] = 앞 k개 노드의 최소 비용."""
        f: list[tuple[float, list[tuple[int, int]]]] = [(0.0, [])]
        for k, v in enumerate(nodes):
            best = (f[k][0] + lam[v], f[k][1])
            if k >= 1:
                u = nodes[k - 1]
                cand = f[k - 1][0] + pc(u, v)
                if cand < best[0]:
                    best = (cand, f[k - 1][1] + [(u, v)])
            f.append(best)
        return f[-1]

    a_cost, a_pairs = path(cyc)                                 # v0-v(L-1) 짝 없음
    first, last = cyc[0], cyc[-1]
    b_cost, b_pairs = path(cyc[1:-1])
    b_cost += pc(first, last)
    return a_pairs if a_cost <= b_cost else b_pairs + [(first, last)]


# ---------------------------------------------------------------------------
# 정렬 구간 DP (모든 모드, 인원이 많을 때)
# ---------------------------------------------------------------------------


def interval_dp(tickets: Sequence[Ticket], mode: Mode) -> Plan:
    """MMR 순으로 정렬해 "겹치지 않는 구간" 단위로 판을 만드는 DP.

    정리 1 (볼트 13장): cost가 판의 MMR 폭에 대해 감소하지 않는 함수면, 두 판이 MMR 순서에서 서로
    끼어들지 않는(한 판의 최댓값 ≤ 다른 판의 최솟값) 최적해가 있다. 그래서 각 판은 정렬 순서의
    구간 [j, i]를 차지하고, 구간 양 끝은 판에 들어가며, 안쪽에서는 λ가 큰(오래 기다린) 사람을
    우선 넣는 것이 최적이다. 이 구조에서 DP는
        f(i) = min( f(i-1) + λ_i,  min_j f(j-1) + cost(G_ji) + Σ_(구간 안 남는 사람) λ )
    이고 O(n · w · k log k) (w = 구간 최대 폭)이다. 실제 cost(-ln q)는 sigma도 보므로
    여기서는 "MMR 폭 근사에서 정확한" 해이고, 4인은 이어서 국소 탐색으로 다듬는다.
    1대1은 이 DP가 codeground의 정렬 greedy(이웃끼리)를 대기 벌점까지 포함해 일반화한 것이다.
    """
    k = mode.players
    order = sorted(range(len(tickets)), key=lambda i: (tickets[i].mu, -tickets[i].waited))
    ts = [tickets[i] for i in order]
    lam = [skip_penalty(t) for t in ts]
    n = len(ts)
    span = k * INTERVAL_SPAN
    f: list[float] = [0.0] * (n + 1)
    choice: list[tuple | None] = [None] * (n + 1)
    for i in range(1, n + 1):                      # i: 앞에서 i명을 처리했을 때
        f[i] = f[i - 1] + lam[i - 1]
        choice[i] = None
        end = i - 1
        for start in range(max(0, i - span), i - k + 1):
            inner = list(range(start + 1, end))
            inner.sort(key=lambda x: -lam[x])
            members = [start] + sorted(inner[:k - 2]) + [end]
            skipped = inner[k - 2:]
            cost, teams, q = group_cost([ts[x] for x in members], mode)
            if cost == _INF:
                continue
            cand = f[start] + cost + sum(lam[x] for x in skipped)
            if cand < f[i]:
                f[i] = cand
                choice[i] = (start, teams, cost, q)
    matches: list[Match] = []
    i = n
    while i > 0:
        ch = choice[i]
        if ch is None:
            i -= 1
            continue
        start, teams, cost, q = ch
        matches.append(_match(teams, cost, q))
        i = start
    matches.reverse()
    used = {key for m in matches for key in m.keys}
    waiting = tuple(t.key for t in tickets if t.key not in used)
    return Plan(tuple(matches), waiting, "interval-dp", f[n])


# ---------------------------------------------------------------------------
# 4인: 정확한 비트마스크 DP와 국소 탐색
# ---------------------------------------------------------------------------


def exact_groups(tickets: Sequence[Ticket], mode: Mode) -> Plan:
    """k명 판 묶기의 정확한 최적해 (가중 집합 패킹을 비트마스크 DP로).

    k ≥ 3인 집합 패킹은 일반적으로 NP-hard(정확 3-덮개 X3C를 포함)라 다항 시간 정확 해법은 기대할 수 없다.
    대기열이 작을 때(≤ EXACT_MAX)는 상태 수가 작아서 정확히 푼다:
        F(S) = min( λ_i + F(S - {i}),  min_(G ∋ i, G ⊆ S, 허용) cost(G) + F(S - G) ),  i = S의 가장 작은 원소
    가장 작은 원소를 반드시 처리하므로 같은 묶음을 순서만 바꿔 두 번 세지 않는다.
    """
    n = len(tickets)
    k = mode.players
    lam = [skip_penalty(t) for t in tickets]
    by_low: list[list[tuple[int, float, tuple, float]]] = [[] for _ in range(n)]
    for combo in combinations(range(n), k):
        cost, teams, q = group_cost([tickets[i] for i in combo], mode)
        if cost == _INF:
            continue
        mask = 0
        for i in combo:
            mask |= 1 << i
        by_low[combo[0]].append((mask, cost, teams, q))
    memo: dict[int, tuple[float, int, int]] = {0: (0.0, -1, 0)}   # mask → (값, 고른 묶음 번호 or -1, 다음 mask)

    def solve(mask: int) -> float:
        if mask in memo:
            return memo[mask][0]
        low = (mask & -mask).bit_length() - 1
        rest = mask & ~(1 << low)
        best = (lam[low] + solve(rest), -1, rest)
        for idx, (g, cost, _, _) in enumerate(by_low[low]):
            if g & mask == g:
                val = cost + solve(mask & ~g)
                if val < best[0]:
                    best = (val, idx, mask & ~g)
        memo[mask] = best
        return best[0]

    full = (1 << n) - 1
    total = solve(full)
    matches = []
    mask = full
    while mask:
        _, idx, nxt = memo[mask]
        if idx >= 0:
            low = (mask & -mask).bit_length() - 1
            _, cost, teams, q = by_low[low][idx]
            matches.append(_match(teams, cost, q))
        mask = nxt
    used = {key for m in matches for key in m.keys}
    waiting = tuple(t.key for t in tickets if t.key not in used)
    return Plan(tuple(matches), waiting, "exact", total)


def local_search(start: Plan, tickets: Sequence[Ticket], mode: Mode, max_rounds: int = 30) -> Plan:
    """구간 DP 결과를 작은 이웃의 정확한 재배치로 다듬는다 (큰 이웃 국소 탐색).

    이웃 = 판 하나 + 근처 대기자 최대 k명, 또는 MMR 평균이 이웃한 판 둘 + 근처 대기자 최대 2명 (최대 10명). 이 안을 exact_groups로
    다시 풀어 J가 엄격히 줄면 받는다. 한 사람 교체, 두 판 사이 맞바꾸기, 판 해체 후 재구성,
    대기자를 넣어 새 판 만들기를 모두 포함한다. J가 엄격히 줄 때만 받으므로 반드시 멈춘다 (국소 최적).
    """
    by_key = {t.key: t for t in tickets}
    groups: list[list[Ticket]] = [[by_key[k] for k in m.keys] for m in start.matches]
    waiting: list[Ticket] = [by_key[k] for k in start.waiting]

    def value(gs: list[list[Ticket]], ws: list[Ticket]) -> float:
        return sum(group_cost(g, mode)[0] for g in gs) + sum(skip_penalty(w) for w in ws)

    for _ in range(max_rounds):
        groups.sort(key=lambda g: sum(t.mu for t in g) / len(g))
        improved = False
        hoods: list[tuple[int, ...]] = [(i,) for i in range(len(groups))]
        hoods += [(i, i + 1) for i in range(len(groups) - 1)]
        hoods.append(())                                   # 대기자끼리만 새 판
        for hood in hoods:
            gs = [groups[i] for i in hood]
            center = (sum(t.mu for g in gs for t in g) / (len(gs) * mode.players)) if gs else None
            near = sorted(waiting, key=lambda w: abs(w.mu - center) if center is not None else -w.waited)
            near = near[:mode.players if len(gs) <= 1 else 2]
            sub = [t for g in gs for t in g] + near
            if len(sub) < mode.players:
                continue
            best = exact_groups(sub, mode)
            if best.objective < value(gs, near) - 1e-9:
                sub_by = {t.key: t for t in sub}
                keep = [g for i, g in enumerate(groups) if i not in hood]
                groups = keep + [[sub_by[k] for k in m.keys] for m in best.matches]
                near_keys = {w.key for w in near}
                waiting = [w for w in waiting if w.key not in near_keys] + [sub_by[k] for k in best.waiting]
                improved = True
                break
        if not improved:
            break
    matches = []
    for g in groups:
        cost, teams, q = group_cost(g, mode)
        matches.append(_match(teams, cost, q))
    obj = evaluate(matches, tickets)
    return Plan(tuple(matches), tuple(t.key for t in waiting), "interval-dp+local", obj)
