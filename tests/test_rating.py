"""core/rating.py 테스트 (TrueSkill 계열 MMR).

기대값은 참고 구현 trueskill 0.4.5 (Heungsub Lee, 순수 파이썬)를 같은 수치
(mu 1500, sigma 500, beta 250, tau 5, 무승부 확률 0.05)로 돌려 얻은 값이다 (볼트 13장 · 검증).
"""

import math

import pytest

from core import rating as R

# (팀별 (mu, sigma), 순위, 기대 결과, 기대 품질)
GOLDEN = [
    ([[(1500, 500)], [(1500, 500)]], [0, 1],
     [[(1758.001, 430.985)], [(1241.999, 430.985)]], 0.447214),
    ([[(1500, 500)], [(1500, 500)]], [0, 0],
     [[(1500.0, 387.349)], [(1500.0, 387.349)]], 0.447214),
    ([[(1800, 120)], [(1300, 300)]], [1, 0],
     [[(1751.885, 117.002)], [(1600.284, 247.74)]], 0.428067),
    ([[(1500, 500)], [(1500, 500)], [(1500, 500)], [(1500, 500)]], [0, 1, 2, 3],
     [[(1976.357, 382.704)], [(1638.481, 348.419)], [(1361.519, 348.419)], [(1023.643, 382.704)]], 0.089443),
    ([[(1600, 200)], [(1450, 350)], [(1500, 90)], [(1700, 400)]], [2, 0, 1, 1],
     [[(1483.782, 179.258)], [(1747.013, 271.303)], [(1508.485, 87.472)], [(1609.622, 250.969)]], 0.279649),
    ([[(1500, 500), (1700, 300)], [(1600, 200), (1550, 250)]], [0, 1],
     [[(1735.439, 439.327), (1784.773, 287.46)], [(1562.31, 196.377), (1491.123, 242.815)]], 0.599758),
    ([[(1500, 500), (1700, 300)], [(1600, 200), (1550, 250)]], [0, 0],
     [[(1481.959, 399.762), (1693.504, 279.873)], [(1602.888, 194.199), (1554.512, 238.502)]], 0.599758),
    ([[(1200, 80)], [(2400, 80)]], [0, 1],
     [[(1261.528, 78.385)], [(2338.472, 78.385)]], 0.005125),
]


def _teams(spec):
    return [[R.Rating(m, s) for m, s in team] for team in spec]


@pytest.mark.parametrize("teams,ranks,expected,q", GOLDEN)
def test_rate_matches_reference(teams, ranks, expected, q):
    """참고 구현과 mu, sigma가 0.01 이내로 같다 (4인 EP 반복 포함)."""
    out = R.rate(_teams(teams), ranks)
    for got_team, exp_team in zip(out, expected):
        for got, (mu, sigma) in zip(got_team, exp_team):
            assert got.mu == pytest.approx(mu, abs=0.01)
            assert got.sigma == pytest.approx(sigma, abs=0.01)
    assert R.quality(_teams(teams)) == pytest.approx(q, abs=1e-6)


def test_winner_gains_and_sigma_shrinks():
    """이긴 사람 mu는 오르고 진 사람은 내린다. 둘 다 sigma가 준다."""
    a, b = R.rate_ffa([R.Rating(), R.Rating()], [1, 2])
    assert a.mu > R.MU0 > b.mu
    assert a.sigma < R.SIGMA0 and b.sigma < R.SIGMA0


def test_upset_moves_more_than_expected_win():
    """약한 쪽이 이기면 강한 쪽이 이길 때보다 크게 움직인다."""
    strong, weak = R.Rating(1800, 150), R.Rating(1300, 150)
    s1, _ = R.rate_ffa([strong, weak], [0, 1])
    s2, _ = R.rate_ffa([strong, weak], [1, 0])
    assert abs(s2.mu - strong.mu) > abs(s1.mu - strong.mu)


def test_ffa_order_is_monotonic():
    """같은 실력 4명이 순위대로 끝나면 결과 mu도 순위 순서다."""
    out = R.rate_ffa([R.Rating()] * 4, [3, 1, 0, 2])
    assert out[2].mu > out[1].mu > out[3].mu > out[0].mu


def test_rank_order_independent_of_input_order():
    """입력 순서를 바꿔도 같은 사람은 같은 결과."""
    rs = [R.Rating(1500, 300), R.Rating(1600, 200), R.Rating(1400, 400), R.Rating(1550, 100)]
    a = R.rate_ffa(rs, [1, 0, 3, 2])
    perm = [2, 0, 3, 1]
    b = R.rate_ffa([rs[i] for i in perm], [[1, 0, 3, 2][i] for i in perm])
    for k, i in enumerate(perm):
        assert b[k].mu == pytest.approx(a[i].mu, abs=1e-6)


def test_extreme_upset_is_finite():
    """실력 차가 아주 큰 이변에서도 nan, inf가 나오지 않는다 (cdf가 0에 가까운 경우)."""
    a, b = R.rate_ffa([R.Rating(500, 50), R.Rating(5000, 50)], [0, 1])
    assert all(math.isfinite(x) for x in (a.mu, a.sigma, b.mu, b.sigma))
    assert a.mu > 500 and b.mu < 5000


def test_quality_two_team_closed_form():
    """두 팀 품질 공식 sqrt(nβ²/(nβ²+Σσ²))·exp(-Δ²/(2(nβ²+Σσ²)))과 같다."""
    a, b = R.Rating(1600, 200), R.Rating(1450, 300)
    denom = 2 * R.BETA ** 2 + a.sigma ** 2 + b.sigma ** 2
    expected = math.sqrt(2 * R.BETA ** 2 / denom) * math.exp(-(a.mu - b.mu) ** 2 / (2 * denom))
    assert R.quality([[a], [b]]) == pytest.approx(expected, rel=1e-9)


def test_win_probability_symmetry():
    a, b = [R.Rating(1600, 200)], [R.Rating(1450, 300)]
    assert R.win_probability(a, b) + R.win_probability(b, a) == pytest.approx(1.0)
    assert R.win_probability(a, b) > 0.5


def test_inflate_grows_sigma_up_to_cap():
    r = R.Rating(1500, 100)
    assert R.inflate(r, 0).sigma == 100
    assert R.inflate(r, 10).sigma == pytest.approx(math.sqrt(100 ** 2 + 10 * R.INFLATE_PER_DAY ** 2))
    assert R.inflate(r, 10 ** 6).sigma == R.SIGMA0


def test_bad_input():
    with pytest.raises(ValueError):
        R.rate([[R.Rating()]], [0])
    with pytest.raises(ValueError):
        R.rate([[R.Rating()], []], [0, 1])
