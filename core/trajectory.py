"""포탄 궤적 시뮬레이션과 충돌 (04 궤적 시뮬레이션과 충돌). 담당: 에이전트 B.

포탄 위치는 매 순간 수식으로 정해진다.

    P(t) = M + R_yaw · (f(t) - f(0)),   f(t) = (x(t), y(t), z(t)),   0 <= t <= T_MAX

M은 포신 끝 월드 좌표, R_yaw는 탱크 방향으로 돌리는 회전이다. 수식 좌표는 쏘는 탱크
기준으로 x = 정면, y = 위, z = 오른쪽이다.

시뮬레이터는 t를 적응형으로 늘려 가며 한 선분이 MAX_SEG(0.5 m)를 넘지 않게 자르고,
선분마다 탱크와 지형에 닿는지 본다. 선분이 짧으니 급하게 꺾이는 곡선이나 아주 빠른
포탄도 얇은 언덕이나 탱크를 뚫고 지나가지 못한다.

좌표 방향 (Ursina 월드와 같다, y가 위):
    yaw 0 = 월드 +x, 위에서 봤을 때 반시계로 증가 (02 · TankState).
    정면  forward = ( cos yaw, 0,  sin yaw)
    오른쪽 right   = ( sin yaw, 0, -cos yaw)
    예: yaw 90이면 정면 +z, 오른쪽 +x (Ursina 기본 카메라와 같은 배치).
    Ursina의 rotation_y는 위에서 봤을 때 시계 방향이므로 화면에서는 rotation_y = -yaw로 둔다.

결정성: math와 파이썬 float만 쓴다. 난수, 시계, 딕셔너리 순서에 의존하지 않는다.
"""

from __future__ import annotations

import math

from core.terrain import Terrain
from core.types import CompiledShot, Impact, ShotResult, TankState, Vec3

# 적응형 스텝 상수 (04 · 적응형 스텝 알고리즘)
MAX_SEG = 0.5        # 한 선분의 최대 길이 (m)
DT_INIT = 0.01       # 첫 스텝
DT_MIN = 1e-5        # 이보다 줄여도 선분이 길면 궤적이 끊긴 것으로 본다
DT_MAX = 0.05        # 스텝 상한
T_MAX = 10.0         # 최대 비행 시간
ARM_TIME = 0.3       # 이 시간 전에는 자기 탱크와 충돌하지 않음
TANK_RADIUS = 1.6    # 탱크 충돌 구 반지름 (m)
TANK_CENTER_Y = 1.0  # 충돌 구 중심 = 차체 바닥 + 1.0 m

# 지형 이분 탐색 횟수 (04 · 충돌 판정)
TERRAIN_BISECT = 20

# 포신 끝 위치 (명세 변경 기록 S-006). 탱크 충돌 구 밖에 있어야 한다.
MUZZLE_HEIGHT = 1.8  # 차체 바닥에서 포신 끝까지 높이 (m)
BARREL_LENGTH = 2.4  # 차체 중심에서 정면으로 포신 끝까지 거리 (m)

# 재생용 샘플 기록 조건 (04 · 재생용 샘플)
SAMPLE_DIST = 0.25       # 직전 샘플에서 이만큼 움직이면 기록 (m)
SAMPLE_DT = 1.0 / 60.0   # 직전 샘플에서 이만큼 시간이 지나면 기록


class _EvalError(Exception):
    """수식 평가가 실패했거나 nan/inf가 나왔다는 내부 신호 (→ fizzle)."""


def basis(yaw_deg: float) -> tuple[Vec3, Vec3]:
    """yaw(도)에 대한 (정면, 오른쪽) 단위 벡터. 위쪽은 항상 (0, 1, 0)."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return (c, 0.0, s), (s, 0.0, -c)


def muzzle_position(tank: TankState) -> Vec3:
    """탱크의 포신 끝 월드 좌표.

    차체 바닥 중심에서 정면으로 BARREL_LENGTH, 위로 MUZZLE_HEIGHT 떨어진 점이다.
    포신의 높낮이는 수식의 t = 0 접선이 정하므로(06 렌더링) 출발점은 이 한 점으로 고정한다.
    """
    (fx, _, fz), _ = basis(tank.yaw)
    x, y, z = tank.pos
    return (x + fx * BARREL_LENGTH, y + MUZZLE_HEIGHT, z + fz * BARREL_LENGTH)


def _eval3(shot: CompiledShot, t: float) -> tuple[float, float, float]:
    """수식 세 성분을 t에서 평가한다. 실패하거나 실수가 아니면 _EvalError."""
    try:
        a = float(shot.fx(t))
        b = float(shot.fy(t))
        c = float(shot.fz(t))
    except Exception as exc:  # 수식 오류는 종류와 상관없이 전부 fizzle로 처리한다
        raise _EvalError(str(exc)) from exc
    # nan, inf는 위치로 쓸 수 없다
    if not (math.isfinite(a) and math.isfinite(b) and math.isfinite(c)):
        raise _EvalError("nan 또는 inf")
    return a, b, c


def _seg_sphere(p: Vec3, q: Vec3, c: Vec3, r: float) -> tuple[float, float] | None:
    """선분 p→q가 중심 c, 반지름 r인 구 안에 있는 구간 [s_in, s_out] (0~1)을 돌려준다.

    선분 위의 점 p + s(q - p)와 c의 거리가 r 이하인 s 범위를 이차방정식으로 푼다.
    닿지 않으면 None.
    """
    dx, dy, dz = q[0] - p[0], q[1] - p[1], q[2] - p[2]
    mx, my, mz = p[0] - c[0], p[1] - c[1], p[2] - c[2]
    a = dx * dx + dy * dy + dz * dz
    b = 2.0 * (mx * dx + my * dy + mz * dz)
    cc = mx * mx + my * my + mz * mz - r * r
    if a == 0.0:
        # 선분 길이가 0이면 점 하나만 본다
        return (0.0, 1.0) if cc <= 0.0 else None
    disc = b * b - 4.0 * a * cc
    if disc < 0.0:
        return None
    root = math.sqrt(disc)
    s_in = (-b - root) / (2.0 * a)
    s_out = (-b + root) / (2.0 * a)
    # 선분 범위 [0, 1]과 겹치는 부분만 남긴다
    if s_out < 0.0 or s_in > 1.0:
        return None
    return max(s_in, 0.0), min(s_out, 1.0)


def _lerp(p: Vec3, q: Vec3, s: float) -> Vec3:
    """선분 p→q 위에서 비율 s(0~1)인 점."""
    return (p[0] + (q[0] - p[0]) * s, p[1] + (q[1] - p[1]) * s, p[2] + (q[2] - p[2]) * s)


def _below(terrain: Terrain, pt: Vec3) -> bool:
    """점이 지면보다 아래에 있으면 True."""
    return pt[1] < terrain.height(pt[0], pt[2])


def _hit_terrain(terrain: Terrain, p: Vec3, q: Vec3) -> float | None:
    """선분 p→q가 처음 지면 아래로 들어가는 비율 s(0~1). 안 들어가면 None.

    양 끝과 가운데 세 점을 보고(격자 1 m, 선분 0.5 m 이하라 충분), 처음으로 아래인 구간을
    TERRAIN_BISECT번 이분 탐색한다. 선분이 0.5 m 이하라 곡선 대신 직선 위에서 찾아도
    오차는 무시할 만하고, 탱크 판정과 같은 s 기준으로 "먼저 닿은 것"을 비교할 수 있다.
    """
    # 선분 전체가 지형 최고점보다 높으면 검사할 필요가 없다 (성능)
    if p[1] >= terrain.max_height and q[1] >= terrain.max_height:
        return None
    if _below(terrain, p):
        return 0.0
    m = _lerp(p, q, 0.5)
    if _below(terrain, m):
        lo, hi = 0.0, 0.5
    elif _below(terrain, q):
        lo, hi = 0.5, 1.0
    else:
        return None
    # lo는 지면 위, hi는 지면 아래. 경계를 좁혀 간다
    for _ in range(TERRAIN_BISECT):
        mid = (lo + hi) / 2.0
        if _below(terrain, _lerp(p, q, mid)):
            hi = mid
        else:
            lo = mid
    return hi


def _earliest_hit(p: Vec3, q: Vec3, t0: float, h: float, terrain: Terrain,
                  centers: list[tuple[int, Vec3]], shooter_id: int) -> Impact | None:
    """선분 p→q(시각 t0 ~ t0+h)에서 가장 먼저 닿는 것을 Impact로 돌려준다.

    후보는 탱크와 지형이다. 나중에 공중 장애물(09 게임성 제안)을 넣을 때는
    여기에 같은 방식(선분 위 비율 s를 돌려주는 판정)으로 후보를 하나 더 추가하고
    kind "obstacle"을 쓰면 된다.
    같은 s면 탱크를 먼저 둔다 (직격을 우선).
    """
    best_s: float | None = None
    best_kind = ""
    best_id: int | None = None

    # 1) 탱크: 선분-구 판정
    for tank_id, c in centers:
        span = _seg_sphere(p, q, c, TANK_RADIUS)
        if span is None:
            continue
        s_in, s_out = span
        if tank_id == shooter_id:
            # 쏜 탱크 자신은 t < ARM_TIME 동안 제외한다
            if t0 + h < ARM_TIME:
                continue
            s_arm = (ARM_TIME - t0) / h if h > 0.0 else 0.0
            if s_arm > s_out:
                continue
            s_in = max(s_in, s_arm)
        if best_s is None or s_in < best_s:
            best_s, best_kind, best_id = s_in, "tank", tank_id

    # 2) 지형
    s_ter = _hit_terrain(terrain, p, q)
    if s_ter is not None and (best_s is None or s_ter < best_s):
        best_s, best_kind, best_id = s_ter, "terrain", None

    if best_s is None:
        return None
    return Impact(kind=best_kind, t=t0 + h * best_s, pos=_lerp(p, q, best_s), tank_id=best_id)


TANGENT_H = 1e-4     # 착탄 접선을 구할 때의 수치 미분 간격


def tangent_at(shot: CompiledShot, yaw_deg: float, t: float) -> Vec3 | None:
    """시각 t에서 포탄 진행 방향 (월드 좌표, 길이는 속도 크기). 수식의 접선 R_yaw · f'(t)이다.

    P(t) = M + R_yaw · (f(t) - f(0))를 t로 미분하면 M과 f(0)이 사라져 R_yaw · f'(t)만 남는다.
    f'(t)는 수치 미분으로 구한다: 가능하면 중앙 차분, t가 0 근처면 앞쪽 차분.
    착탄 시각 바로 뒤에서 수식이 평가되지 않으면(구간 함수 경계 등) 뒤쪽 차분을 쓴다.
    평가가 안 되거나 길이가 0이면 None (도탄 판정은 호출하는 쪽이 대신 방향을 정한다).
    장갑 판정(core.armor, 14 도탄과 부위 파손)이 이 방향과 장갑 면의 각도를 본다.
    """
    h = TANGENT_H
    candidates = ((t - h, t + h), (t - h, t), (t, t + h)) if t >= h else ((t, t + h),)
    for a, b in candidates:
        try:
            pa, pb = _eval3(shot, a), _eval3(shot, b)
        except _EvalError:
            continue
        df = ((pb[0] - pa[0]) / (b - a), (pb[1] - pa[1]) / (b - a), (pb[2] - pa[2]) / (b - a))
        if not all(math.isfinite(c) for c in df) or df == (0.0, 0.0, 0.0):
            continue
        (fwx, _, fwz), (rgx, _, rgz) = basis(yaw_deg)
        return (df[0] * fwx + df[2] * rgx, df[1], df[0] * fwz + df[2] * rgz)
    return None


def simulate_shot(shot: CompiledShot, muzzle: Vec3, yaw_deg: float,
                  terrain: Terrain, tanks: list[TankState], shooter_id: int) -> ShotResult:
    """포탄을 포신 끝에서 쏘아 착탄까지 시뮬레이션한다.

    종료 종류 (04 · 종료 종류):
        tank     탱크 구에 닿음
        terrain  지형 아래로 들어감
        out      지도 밖으로 나감 (x, z 기준)
        timeout  T_MAX까지 아무것도 안 닿음 (공중 폭발)
        broken   스텝을 DT_MIN까지 줄여도 선분이 MAX_SEG보다 김 (구간 함수 점프 등)
        fizzle   수식 평가 오류, nan, inf
    """
    (fwx, _, fwz), (rgx, _, rgz) = basis(yaw_deg)
    mx, my, mz = muzzle

    # t = 0 값을 빼야 포탄이 포신 끝에서 출발한다
    try:
        x0, y0, z0 = _eval3(shot, 0.0)
    except _EvalError:
        return ShotResult(samples=[(0.0, muzzle)], impact=Impact("fizzle", 0.0, muzzle))

    def world(t: float) -> Vec3:
        """수식 좌표 → 월드 좌표. P(t) = M + R_yaw · (f(t) - f(0))."""
        a, b, c = _eval3(shot, t)
        a -= x0
        b -= y0
        c -= z0
        return (mx + a * fwx + c * rgx, my + b, mz + a * fwz + c * rgz)

    # 탱크 충돌 구 중심은 한 번만 계산한다 (입력 순서대로라 결정적)
    centers = [(tk.id, (tk.pos[0], tk.pos[1] + TANK_CENTER_Y, tk.pos[2])) for tk in tanks]

    samples: list[tuple[float, Vec3]] = [(0.0, muzzle)]
    last_t, last_p = 0.0, muzzle   # 마지막으로 기록한 샘플

    def finish(impact: Impact) -> ShotResult:
        """마지막 지점을 샘플에 넣고 결과를 만든다."""
        if samples[-1][0] != impact.t or samples[-1][1] != impact.pos:
            samples.append((impact.t, impact.pos))
        return ShotResult(samples=samples, impact=impact)

    t, dt, p = 0.0, DT_INIT, muzzle
    while t < T_MAX:
        # 이번 스텝 크기. 마지막 스텝은 T_MAX에 정확히 맞춘다
        h = min(dt, T_MAX - t)
        while True:
            try:
                q = world(t + h)
            except _EvalError:
                return finish(Impact("fizzle", t, p))
            d = math.dist(p, q)
            if d <= MAX_SEG:
                break
            if h <= DT_MIN:
                # 아무리 줄여도 멀리 뛴다 = 궤적이 끊겼다. 끊긴 지점에서 터진다
                return finish(Impact("broken", t, p))
            h /= 2.0
        dt = h

        hit = _earliest_hit(p, q, t, h, terrain, centers, shooter_id)
        if hit is not None:
            return finish(hit)

        t_next = T_MAX if t + h >= T_MAX else t + h
        if not terrain.in_bounds(q[0], q[2]):
            return finish(Impact("out", t_next, q))

        t, p = t_next, q
        # 재생용 샘플: 0.25 m 이상 움직였거나 1/60초가 지났으면 기록
        if t - last_t >= SAMPLE_DT or math.dist(p, last_p) >= SAMPLE_DIST:
            samples.append((t, p))
            last_t, last_p = t, p

        # 선분이 충분히 짧으면 스텝을 키운다
        if d < MAX_SEG / 4:
            dt = min(dt * 2.0, DT_MAX)

    return finish(Impact("timeout", T_MAX, p))
