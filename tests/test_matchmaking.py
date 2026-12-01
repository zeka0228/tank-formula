"""core/matchmaking.py 테스트. 작은 대기열은 완전 탐색(brute force)과 목적 함수 값을 비교한다."""

import itertools
import random

import pytest

from core import matchmaking as M
from core import rating

INF = float("inf")


def _t(key, mu=1500.0, sigma=200.0, level=1, waited=0.0):
    return M.Ticket(key, mu, sigma, level, waited)


def _random(n, rng, waits=(0, 120)):
    return [M.Ticket(i, rng.gauss(1500, 300), rng.uniform(80, 500), rng.randint(1, 5), rng.uniform(*waits))
            for i in range(n)]


def _brute(ts, mode):
    """모든 집합 패킹을 다 보는 정답 (작은 n 전용)."""
    k = mode.players
    best = [INF]

    def rec(rem, acc):
        if acc >= best[0]:
            return
        if not rem:
            best[0] = acc
            return
        i, rest = rem[0], rem[1:]
        rec(rest, acc + M.skip_penalty(ts[i]))
        for c in itertools.combinations(rest, k - 1):
            cost = M.group_cost([ts[i]] + [ts[x] for x in c], mode)[0]
            if cost < INF:
                rec([x for x in rest if x not in c], acc + cost)

    rec(list(range(len(ts))), 0.0)
    return best[0]


def _valid(plan, tickets, mode):
    """판 인원, 중복 없음, 대기 + 판 = 전체, 모든 판이 허용 범위 안인지."""
    by = {t.key: t for t in tickets}
    seen = []
    for m in plan.matches:
        assert len(m.keys) == mode.players
        assert len(m.teams) == mode.n_teams
        assert M.feasible([by[k] for k in m.keys])
        seen.extend(m.keys)
    seen.extend(plan.waiting)
    assert sorted(seen) == sorted(by)
    assert plan.objective == pytest.approx(M.evaluate(plan.matches, tickets))


@pytest.mark.parametrize("mode_key", ["ffa", "team"])
def test_exact_equals_brute_force(mode_key):
    """4인 모드: 정확 DP의 J가 완전 탐색과 같다 (무작위 60번)."""
    mode = M.MODES[mode_key]
    rng = random.Random(7)
    for _ in range(60):
        ts = _random(rng.randint(4, 9), rng)
        plan = M.plan(ts, mode)
        assert plan.algo == "exact"
        _valid(plan, ts, mode)
        assert plan.objective == pytest.approx(_brute(ts, mode), abs=1e-9)


def test_hungarian_bound_and_near_optimal():
    """1대1: 헝가리안 하한 ≤ 정답 ≤ 결과. 무작위 60번 중 정답과 다른 경우는 적다."""
    mode = M.MODES["duel"]
    rng = random.Random(3)
    off = 0
    worst = 0.0
    for _ in range(60):
        ts = _random(rng.randint(2, 10), rng)
        plan = M.plan(ts, mode)
        assert plan.algo == "hungarian"
        _valid(plan, ts, mode)
        best = _brute(ts, mode)
        assert plan.lower_bound <= best + 1e-9 <= plan.objective + 2e-9
        off += plan.objective > best + 1e-9
        worst = max(worst, plan.objective - best)
    # 측정 (볼트 13장): 300번 중 295번 최적, 최대 차이 0.07. 여기서는 60번 중 3번 이하, 차이 0.1 미만
    assert off <= 3 and worst < 0.1


def test_hungarian_matrix_solver():
    """헝가리안 자체: 3×3 고전 예제의 최소 할당."""
    cost = [[4, 1, 3], [2, 0, 5], [3, 2, 2]]
    assign = M.hungarian(cost)
    assert sorted(assign) == [0, 1, 2]
    assert sum(cost[i][assign[i]] for i in range(3)) == 5


def test_duel_pairs_neighbours():
    """MMR이 1000, 1010, 2000, 2010이면 가까운 사람끼리 짝."""
    ts = [_t("a", 1000, waited=100), _t("b", 2000, waited=100), _t("c", 1010, waited=100), _t("d", 2010, waited=100)]
    plan = M.plan(ts, "duel")
    pairs = {frozenset(m.keys) for m in plan.matches}
    assert pairs == {frozenset("ac"), frozenset("bd")}


def test_new_players_too_far_wait():
    """막 들어온 두 사람의 MMR 차가 허용 폭보다 크면 묶지 않는다. 오래 기다리면 묶는다."""
    a, b = _t("a", 1000, 100), _t("b", 1700, 100)
    assert M.plan([a, b], "duel").matches == ()
    a2 = _t("a", 1000, 100, waited=M.FORCE_AFTER)
    assert len(M.plan([a2, b], "duel").matches) == 1


def test_level_gap_rule_still_applies():
    """레벨 차는 기존 규칙(처음 1, 20초마다 +1)을 따른다."""
    a, b = _t("a", level=1), _t("b", level=4)
    assert M.plan([a, b], "duel").matches == ()
    assert len(M.plan([_t("a", level=1, waited=40), b], "duel").matches) == 1


def test_team_split_balances_sums():
    """2대2: 1000, 1200, 1800, 2000 → {1000, 2000} vs {1200, 1800} (정리 3)."""
    ts = [_t(k, mu, 150, waited=200) for k, mu in zip("abcd", (1000, 1200, 1800, 2000))]
    plan = M.plan(ts, "team")
    (m,) = plan.matches
    assert {frozenset(t) for t in m.teams} == {frozenset("ad"), frozenset("bc")}
    # 자리 순서는 팀을 번갈아 (A1, B1, A2, B2)
    assert m.keys[0] in m.teams[0] and m.keys[1] in m.teams[1]


def test_ffa_groups_by_mmr():
    """8명 = 비슷한 4명 두 무리면 그 무리대로 묶인다."""
    lows = [_t(f"l{i}", 1000 + 10 * i) for i in range(4)]
    highs = [_t(f"h{i}", 2000 + 10 * i) for i in range(4)]
    plan = M.plan(lows + highs, "ffa")
    groups = {frozenset(m.keys) for m in plan.matches}
    assert groups == {frozenset(t.key for t in lows), frozenset(t.key for t in highs)}


def test_long_waiter_gets_priority():
    """5명 중 4명만 묶을 수 있으면 가장 오래 기다린 사람이 들어간다."""
    ts = [_t(i, 1500 + i, waited=w) for i, w in enumerate((5, 50, 6, 7, 8))]
    plan = M.plan(ts, "ffa")
    assert 1 in plan.matches[0].keys


@pytest.mark.parametrize("mode_key", ["duel", "ffa", "team"])
def test_large_queue_heuristics_valid(mode_key):
    """큰 대기열: 하이브리드의 빠른 쪽도 올바른 Plan을 낸다."""
    mode = M.MODES[mode_key]
    rng = random.Random(11)
    n = 60 if mode.players == 2 else 20
    ts = _random(n, rng)
    plan = M.plan(ts, mode)
    assert plan.algo == ("interval-dp" if mode.players == 2 else "interval-dp+local")
    _valid(plan, ts, mode)
    assert plan.matches


def test_interval_dp_exact_for_spread_cost(monkeypatch):
    """정리 1: cost가 MMR 폭의 증가 함수면 구간 DP가 완전 탐색과 같은 값을 낸다."""
    mode = M.MODES["ffa"]

    def spread_cost(group, mode):
        mus = [t.mu for t in group]
        return (max(mus) - min(mus)) / 100.0, tuple((t,) for t in group), 1.0

    monkeypatch.setattr(M, "group_cost", spread_cost)
    monkeypatch.setattr(M, "feasible", lambda g: True)
    rng = random.Random(5)
    for _ in range(40):
        ts = _random(rng.randint(4, 10), rng)
        assert M.interval_dp(ts, mode).objective == pytest.approx(_brute(ts, mode), abs=1e-9)


def test_quality_uses_rating_module():
    """group_cost의 q는 rating.quality와 같다 (1대1)."""
    a, b = _t("a", 1500, 200, waited=100), _t("b", 1600, 300, waited=100)
    cost, _, q = M.group_cost([a, b], M.MODES["duel"])
    assert q == pytest.approx(rating.quality([[rating.Rating(1500, 200)], [rating.Rating(1600, 300)]]))
    assert cost == pytest.approx(-__import__("math").log(q))


def test_too_few_players():
    plan = M.plan([_t("a")], "ffa")
    assert plan.matches == () and plan.waiting == ("a",)


def test_mmr_tolerance_steps_every_10s():
    """허용 MMR 폭은 10초마다 80씩 계단으로 넓어지고, 계단 안에서는 그대로다 (S-059)."""
    def tol(waited, sigma=0.0):
        return M.mmr_tolerance(M.Ticket("a", 1500.0, sigma, 1, waited))
    assert tol(0) == tol(9.9) == 150
    assert tol(10) == tol(19.9) == 230
    assert tol(60) == tol(89.9) == 150 + 480        # 60초에 계단 상한
    assert tol(90) == float("inf")
    # 기본 폭은 10 단위 (배치 중이면 더 넓다)
    assert tol(0, sigma=rating.SIGMA0) == 300 and tol(0, sigma=123.0) % 10 == 0
    # 모든 값이 10의 배수라 화면 숫자가 1씩 바뀌지 않는다
    assert all(tol(w / 2, s) % 10 == 0 for w in range(0, 179) for s in (0.0, 77.0, 300.0))


def test_same_level_toggle_blocks_level_gap():
    """"레벨 다른 사람과 매칭하지 않기"를 켠 사람이 있으면 그 판은 같은 레벨만 (S-059)."""
    a = M.Ticket("a", 1500.0, 100.0, 2, 30.0)                      # 끔: 30초면 레벨 차 2까지
    b = M.Ticket("b", 1500.0, 100.0, 3, 30.0)
    b_strict = M.Ticket("b", 1500.0, 100.0, 3, 30.0, same_level=True)
    c_strict = M.Ticket("c", 1500.0, 100.0, 2, 30.0, same_level=True)
    assert M.feasible([a, b])
    assert not M.feasible([a, b_strict])          # 켠 사람은 레벨이 다르면 안 묶인다
    assert M.feasible([a, c_strict])              # 끈 사람과 켠 사람도 같은 레벨이면 묶인다
    # 오래 기다려도(레벨 폭 최대) 켠 사람은 같은 레벨만
    old = M.Ticket("d", 1500.0, 100.0, 1, 500.0, same_level=True)
    assert not M.feasible([old, M.Ticket("e", 1500.0, 100.0, 2, 500.0)])
    # plan도 같은 규칙: 켠 사람(레벨 3)은 레벨 2인 a 대신 남고, 레벨 2끼리 묶인다
    p = M.plan([c_strict, b_strict, a], "duel")
    assert [sorted(k for t in m.teams for k in t) for m in p.matches] == [["a", "c"]] and list(p.waiting) == ["b"]
