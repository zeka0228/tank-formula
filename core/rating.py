"""MMR 레이팅 (TrueSkill 계열). 근거는 볼트 "13 MMR과 매칭 알고리즘".

순수 계산만 둔다 (core/ 규칙: ursina, net, client를 import하지 않는다).

모델 (Herbrich 2007 TrueSkill, Minka 2018 TrueSkill 2의 일부)
- 플레이어 실력 s ~ N(mu, sigma²). mu가 MMR, sigma는 "아직 모르는 정도".
- 한 판에서 낸 성과 p = s + N(0, beta²). 팀 성과는 팀원 성과의 합.
- 순위가 높은 팀의 성과가 낮은 팀보다 eps(무승부 폭) 넘게 크면 승리, 차이가 eps 안이면 무승부.
- 결과를 관측하면 베이즈 갱신으로 mu, sigma를 고친다. 팀이 3개 이상(4인 개인전)이면
  인수 그래프(factor graph)의 팀 성과 사슬에서 EP(expectation propagation)를 수렴할 때까지 돌린다.

TrueSkill 2에서 가져온 것
- 판마다 실력 변화 tau² (dynamics)에 더해, 오래 쉬면 sigma가 다시 커진다 (inflate).
- 연결을 끊고 나간 사람은 그 판의 꼴찌로 친다 (호스트가 순위를 만들 때 처리).
- 한 사람의 실력 하나를 모든 모드에서 같이 쓰고, 모드별로 성과 잡음 beta만 다르게 둔다.

모든 수식은 표준 정규분포의 pdf, cdf, 역cdf만 쓴다 (statistics.NormalDist, 표준 라이브러리).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Sequence

# 기본 수치. TrueSkill 원 논문의 비율(sigma0 = mu0/3, beta = sigma0/2, tau = sigma0/100)을
# 1500 기준 MMR 눈금에 맞춘 값이다.
MU0 = 1500.0             # 처음 MMR
SIGMA0 = 500.0           # 처음 불확실도 (mu0 / 3)
BETA = 250.0             # 성과 잡음: 실력 차가 beta면 약 76% 이긴다
TAU = 5.0                # 판마다 더하는 실력 변화 (sigma가 0으로 줄어 굳는 것을 막음)
DRAW_PROBABILITY = 0.05  # 실력이 같을 때 무승부가 날 확률 (동시 격파가 드물어서 낮게)
INFLATE_PER_DAY = 15.0   # 쉬는 하루마다 sigma²에 더하는 양의 제곱근 (TrueSkill 2의 시간 변화)
PROVISIONAL_SIGMA = 300.0  # sigma가 이보다 크면 "배치 중"으로 표시

# 모드별 성과 잡음. 4인 개인전은 남의 포탄에 휘말리는 등 운 요소가 커서 크게 둔다 (추측 값).
MODE_BETA = {"duel": BETA, "ffa": BETA * 1.2, "team": BETA}

_N = NormalDist()
_TINY = 1e-12            # 0으로 나누기 방지


@dataclass(frozen=True)
class Rating:
    """한 사람의 실력 분포 N(mu, sigma²)."""

    mu: float = MU0
    sigma: float = SIGMA0

    @property
    def conservative(self) -> float:
        """보수적 점수 mu - 3 sigma. 실력이 이 값보다 클 확률이 약 99.9%."""
        return self.mu - 3.0 * self.sigma

    @property
    def provisional(self) -> bool:
        """아직 판 수가 적어 불확실도가 큰지 (배치 중)."""
        return self.sigma > PROVISIONAL_SIGMA


# ---------------------------------------------------------------------------
# 가우스 분포 (자연 매개변수: pi = 1/분산, tau = mu/분산)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Gauss:
    """자연 매개변수로 저장한 정규분포. 곱셈과 나눗셈이 덧셈과 뺄셈이 된다."""

    pi: float = 0.0     # 정밀도. 0이면 "정보 없음" (균등 분포)
    tau: float = 0.0    # 정밀도 × 평균

    @staticmethod
    def of(mu: float, var: float) -> "_Gauss":
        pi = 1.0 / var
        return _Gauss(pi, pi * mu)

    @property
    def mu(self) -> float:
        return self.tau / self.pi if self.pi > _TINY else 0.0

    @property
    def var(self) -> float:
        return 1.0 / self.pi if self.pi > _TINY else math.inf

    def __mul__(self, o: "_Gauss") -> "_Gauss":
        return _Gauss(self.pi + o.pi, self.tau + o.tau)

    def __truediv__(self, o: "_Gauss") -> "_Gauss":
        return _Gauss(self.pi - o.pi, self.tau - o.tau)


# ---------------------------------------------------------------------------
# 잘린 정규분포의 보정 함수 v, w (TrueSkill 논문의 식)
# ---------------------------------------------------------------------------


def _v_win(t: float, e: float) -> float:
    """승리(d > e)로 잘랐을 때 평균 이동량 v = pdf(t-e) / cdf(t-e)."""
    x = t - e
    denom = _N.cdf(x)
    if denom < 1e-300:
        return -x   # 아주 큰 이변: 극한값 (밀스 비율의 점근식)
    return _N.pdf(x) / denom


def _w_win(t: float, e: float) -> float:
    """승리로 잘랐을 때 분산 축소 비율 w = v (v + t - e). 0과 1 사이."""
    if _N.cdf(t - e) < 1e-300:
        return 1.0 - 1e-9 if t - e < 0 else 0.0   # 극한: 분산이 거의 다 줄어든다
    v = _v_win(t, e)
    w = v * (v + t - e)
    return min(max(w, 0.0), 1.0 - 1e-9)


def _v_draw(t: float, e: float) -> float:
    """무승부(|d| <= e)로 잘랐을 때 평균 이동량."""
    a = abs(t)
    denom = _N.cdf(e - a) - _N.cdf(-e - a)
    if denom < 1e-300:
        v = -a + e if a > e else 0.0
    else:
        v = (_N.pdf(-e - a) - _N.pdf(e - a)) / denom
    return -v if t < 0 else v


def _w_draw(t: float, e: float) -> float:
    """무승부로 잘랐을 때 분산 축소 비율."""
    a = abs(t)
    denom = _N.cdf(e - a) - _N.cdf(-e - a)
    if denom < 1e-300:
        return 1.0 - 1e-9
    v = (_N.pdf(-e - a) - _N.pdf(e - a)) / denom
    w = v * v + ((e - a) * _N.pdf(e - a) - (-e - a) * _N.pdf(-e - a)) / denom
    return min(max(w, 0.0), 1.0 - 1e-9)


def draw_margin(draw_probability: float, n_players: int, beta: float) -> float:
    """무승부 폭 eps. 실력이 같은 두 팀(합계 n_players명)이 무승부일 확률이 draw_probability가 되게 한다.

    두 팀 성과 차 d ~ N(0, n beta²)이므로 P(|d| <= eps) = p  →  eps = cdf⁻¹((p+1)/2) · sqrt(n) · beta.
    """
    if draw_probability <= 0:
        return 0.0
    return _N.inv_cdf((draw_probability + 1.0) / 2.0) * math.sqrt(n_players) * beta


# ---------------------------------------------------------------------------
# 갱신
# ---------------------------------------------------------------------------


def rate(teams: Sequence[Sequence[Rating]], ranks: Sequence[int], *, beta: float = BETA,
         tau: float = TAU, draw_probability: float = DRAW_PROBABILITY,
         max_iter: int = 30, tol: float = 1e-6) -> list[list[Rating]]:
    """판 결과로 모든 참가자의 Rating을 갱신해 돌려준다 (입력 순서 그대로).

    teams: 팀마다 팀원 Rating 목록. 1대1과 4인 개인전은 한 팀에 한 명.
    ranks: 팀별 순위. 작을수록 잘한 것이고, 같은 값이면 무승부 (예: [0, 1, 1, 3]).

    계산 순서 (인수 그래프의 메시지 전달)
    1. 사전분포: s ~ N(mu, sigma² + tau²)
    2. 팀 성과 t_j = Σ s_i + 잡음  →  N(Σmu, Σ(sigma²+tau²) + n_j beta²)
    3. 순위대로 정렬한 이웃 팀의 차 d_j = t_j - t_(j+1)에 승리 또는 무승부 조건을 건다.
       팀이 셋 이상이면 이 사슬에서 EP를 수렴할 때까지 앞뒤로 돈다 (둘이면 한 번에 정확).
    4. 각 팀 성과에 들어온 메시지를 팀원 실력까지 내려보내 사후분포를 구한다.
    """
    n_teams = len(teams)
    if n_teams < 2 or len(ranks) != n_teams or any(len(t) == 0 for t in teams):
        raise ValueError("팀은 2개 이상, 팀마다 1명 이상, 순위는 팀 수만큼이어야 합니다")

    order = sorted(range(n_teams), key=lambda j: ranks[j])        # 잘한 팀부터
    sorted_teams = [teams[j] for j in order]
    sorted_ranks = [ranks[j] for j in order]
    b2, t2 = beta * beta, tau * tau

    # 2단계: 팀 성과의 사전분포
    priors = []
    for team in sorted_teams:
        mu = sum(r.mu for r in team)
        var = sum(r.sigma ** 2 + t2 for r in team) + len(team) * b2
        priors.append(_Gauss.of(mu, var))

    # 3단계: 이웃 팀 차 사슬에서 EP. msg_up[j]: 인자 j(d_j = t_j - t_(j+1))가 t_j에 보내는 메시지,
    # msg_dn[j]: 인자 j가 t_(j+1)에 보내는 메시지. 처음엔 "정보 없음".
    m = n_teams - 1
    msg_up = [_Gauss() for _ in range(m)]
    msg_dn = [_Gauss() for _ in range(m)]
    eps = [draw_margin(draw_probability, len(sorted_teams[j]) + len(sorted_teams[j + 1]), beta)
           for j in range(m)]
    draws = [sorted_ranks[j] == sorted_ranks[j + 1] for j in range(m)]

    def marginal(j: int) -> _Gauss:
        """팀 j 성과의 지금 근사 사후분포 = 사전 × 양옆 인자에서 온 메시지."""
        g = priors[j]
        if j < m:
            g = g * msg_up[j]
        if j > 0:
            g = g * msg_dn[j - 1]
        return g

    def update(j: int) -> float:
        """인자 j 하나를 갱신하고 메시지 변화량(평균 기준)을 돌려준다."""
        cav_a = marginal(j) / msg_up[j]          # 인자 j를 뺀 t_j의 분포 (cavity)
        cav_b = marginal(j + 1) / msg_dn[j]
        mu_d = cav_a.mu - cav_b.mu
        var_d = cav_a.var + cav_b.var
        c = math.sqrt(var_d)
        tt, ee = mu_d / c, eps[j] / c
        if draws[j]:
            v, w = _v_draw(tt, ee), _w_draw(tt, ee)
        else:
            v, w = _v_win(tt, ee), _w_win(tt, ee)
        # 잘린 분포의 모멘트로 맞춘 d의 새 분포, 그리고 d로 가는 메시지 = 새 분포 / cavity
        post_d = _Gauss.of(mu_d + c * v, var_d * (1.0 - w))
        msg_d = post_d / _Gauss.of(mu_d, var_d)
        if msg_d.pi <= _TINY:
            return 0.0
        # d = t_a - t_b  →  t_a = d + t_b,  t_b = t_a - d
        new_up = _Gauss.of(msg_d.mu + cav_b.mu, msg_d.var + cav_b.var)
        new_dn = _Gauss.of(cav_a.mu - msg_d.mu, msg_d.var + cav_a.var)
        delta = max(abs(new_up.mu - msg_up[j].mu) if msg_up[j].pi > _TINY else math.inf,
                    abs(new_dn.mu - msg_dn[j].mu) if msg_dn[j].pi > _TINY else math.inf)
        msg_up[j], msg_dn[j] = new_up, new_dn
        return delta

    for _ in range(max_iter):
        delta = 0.0
        for j in range(m):                        # 앞으로
            delta = max(delta, update(j))
        for j in range(m - 2, 0, -1):             # 뒤로 (양 끝은 앞으로 갈 때 이미 갱신)
            delta = max(delta, update(j))
        if m == 1 or delta < tol:
            break

    # 4단계: 팀 성과로 들어온 메시지를 팀원에게 내려보낸다
    out_sorted: list[list[Rating]] = []
    for j, team in enumerate(sorted_teams):
        msg_t = marginal(j) / priors[j]           # 결과가 팀 성과에 준 정보
        new_team = []
        for i, r in enumerate(team):
            prior_var = r.sigma ** 2 + t2
            if msg_t.pi <= _TINY:
                new_team.append(Rating(r.mu, math.sqrt(prior_var)))
                continue
            # t = p_i + Σ_(k≠i) p_k 이므로 p_i로 가는 메시지는 다른 팀원 몫을 빼고 분산을 더한다
            others_mu = sum(o.mu for k, o in enumerate(team) if k != i)
            others_var = sum(o.sigma ** 2 + t2 + b2 for k, o in enumerate(team) if k != i)
            to_perf = _Gauss.of(msg_t.mu - others_mu, msg_t.var + others_var)
            to_skill = _Gauss.of(to_perf.mu, to_perf.var + b2)     # p = s + 잡음
            post = _Gauss.of(r.mu, prior_var) * to_skill
            new_team.append(Rating(post.mu, math.sqrt(post.var)))
        out_sorted.append(new_team)

    result: list[list[Rating]] = [[] for _ in range(n_teams)]
    for pos, j in enumerate(order):
        result[j] = out_sorted[pos]
    return result


def rate_ffa(players: Sequence[Rating], places: Sequence[int], **kw) -> list[Rating]:
    """개인전(1대1, 4인) 편의 함수: 한 사람이 한 팀. places는 1등이 가장 작은 값."""
    return [team[0] for team in rate([[p] for p in players], places, **kw)]


# ---------------------------------------------------------------------------
# 매치 품질과 승리 확률
# ---------------------------------------------------------------------------


def quality(teams: Sequence[Sequence[Rating]], *, beta: float = BETA) -> float:
    """매치 품질 q (0~1). 실력이 모두 같다고 보고 계산한 "무승부에 가까운 정도".

    q = sqrt(det(b²AᵀA) / det(b²AᵀA + AᵀΣA)) · exp(-½ μᵀA (b²AᵀA + AᵀΣA)⁻¹ Aᵀμ)
    A는 (사람 수 × (팀 수-1)) 행렬로, 이웃 팀 차 j에서 팀 j 팀원은 +1, 팀 j+1 팀원은 -1.
    두 팀이면 q = sqrt(n b² / (n b² + Σσ²)) · exp(-(Δμ)² / (2 (n b² + Σσ²))).
    팀이 정렬되어 있을 필요는 없다 (q는 팀 순서에 무관하다).
    """
    players = [r for team in teams for r in team]
    m = len(teams) - 1
    if m < 1:
        raise ValueError("팀이 2개 이상이어야 합니다")
    a_cols: list[list[float]] = []
    idx = 0
    starts = []
    for team in teams:
        starts.append(idx)
        idx += len(team)
    n = len(players)
    for j in range(m):
        col = [0.0] * n
        for k in range(len(teams[j])):
            col[starts[j] + k] = 1.0
        for k in range(len(teams[j + 1])):
            col[starts[j + 1] + k] = -1.0
        a_cols.append(col)
    b2 = beta * beta
    ata = [[b2 * sum(a_cols[r][i] * a_cols[c][i] for i in range(n)) for c in range(m)] for r in range(m)]
    asa = [[sum(a_cols[r][i] * players[i].sigma ** 2 * a_cols[c][i] for i in range(n)) for c in range(m)]
           for r in range(m)]
    mid = [[ata[r][c] + asa[r][c] for c in range(m)] for r in range(m)]
    amu = [sum(a_cols[r][i] * players[i].mu for i in range(n)) for r in range(m)]
    det_ata, det_mid = _det(ata), _det(mid)
    if det_mid <= 0:
        return 0.0
    x = _solve(mid, amu)
    expo = -0.5 * sum(amu[r] * x[r] for r in range(m))
    return math.sqrt(det_ata / det_mid) * math.exp(expo)


def win_probability(team_a: Sequence[Rating], team_b: Sequence[Rating], *, beta: float = BETA) -> float:
    """A팀이 B팀을 이길 확률 (무승부 폭 무시). P(t_a - t_b > 0)."""
    n = len(team_a) + len(team_b)
    delta = sum(r.mu for r in team_a) - sum(r.mu for r in team_b)
    var = n * beta * beta + sum(r.sigma ** 2 for r in list(team_a) + list(team_b))
    return _N.cdf(delta / math.sqrt(var))


def inflate(r: Rating, days: float, per_day: float = INFLATE_PER_DAY, cap: float = SIGMA0) -> Rating:
    """쉬는 동안 실력이 변했을 수 있으므로 sigma를 키운다 (sigma² += per_day² · days, 최대 cap)."""
    if days <= 0:
        return r
    return Rating(r.mu, min(cap, math.sqrt(r.sigma ** 2 + per_day ** 2 * days)))


# ---------------------------------------------------------------------------
# 작은 행렬 계산 (팀 수 - 1 ≤ 3이라 가우스 소거로 충분하다)
# ---------------------------------------------------------------------------


def _det(a: list[list[float]]) -> float:
    """행렬식 (부분 피벗 가우스 소거)."""
    m = [row[:] for row in a]
    n = len(m)
    det = 1.0
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-300:
            return 0.0
        if p != c:
            m[c], m[p] = m[p], m[c]
            det = -det
        det *= m[c][c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            for k in range(c, n):
                m[r][k] -= f * m[c][k]
    return det


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """a x = b를 푼다 (부분 피벗 가우스 소거)."""
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]
