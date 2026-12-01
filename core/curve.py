"""휘어 들어간 궤적의 추가 피해 (16 곡선 보너스).

왜 있는가: 장갑 판정(14)으로 "어디에 어떤 각도로" 맞았는지는 보상하지만, 옆으로 크게 휘어
들어가는 어려운 궤적 자체에는 보상이 없었다. 그렇다고 수식 비용이 높을수록 피해를 주면
`t + 0.3*sin(40*t)`처럼 식만 복잡하고 사실상 직선인 포탄도 큰 피해를 받는다.
그래서 수식이 아니라 **실제로 날아간 궤적의 모양**을 잰다.

재는 것 (모두 월드 좌표의 실제 궤적, 수평면만):
1. 꺾임 각도: 궤적을 길이가 같은 굵은 구간 BEND_PIECES(10)개로 나누고, 구간마다 그 안의 점을
   평균 낸 중심점을 이은 선의 수평 방향이 얼마나 바뀌었는지 다 더한다. 평균을 내므로 구간보다
   촘촘한 떨림은 지워지고, 크게 휘는 것만 남는다. 처음 진행 방향과 착탄 방향의 차이도 이 합에 들어간다.
2. 옆 폭: 발사점과 착탄점을 이은 직선에서 옆으로 가장 멀리 벗어난 거리.
   느린 S자 떨림(폭 0.5 m)처럼 방향은 자주 바뀌어도 폭이 좁으면 보너스를 줄인다.
3. 엄폐 사격: 발사 순간 포신 끝에서 타겟(충돌 구의 중심, 꼭대기, 좌우 끝)이 지형에 완전히 가려 있었는가.

    곡선 보너스 = BEND_MAX × min(1, 꺾임 / BEND_FULL_DEG) × min(1, 옆 폭 / WIDTH_FULL)
    엄폐 보너스 = HIDDEN_BONUS (가려 있었으면)
    아슬아슬 보너스 = NEAR_BONUS (공중 장애물 표면에 NEAR_DIST 안까지 스쳤으면, 17)
    링 보너스 = RING_BONUS × 통과한 링 수 (RING_MAX개까지, 17)
    합계는 TOTAL_MAX(0.4)를 넘지 않는다.

한 묶음인 이유 (17 · 3절): 기둥 뒤 링을 지나려면 옆으로 휘어야 하고, 장애물을 스치려면 장애물 옆을
돌아야 한다. 같은 묘기 하나가 곡선, 링, 아슬아슬에서 따로 상한까지 받으면 보상이 겹친다.
그래서 모두 같은 합계에 더하고 상한을 하나만 둔다. 상한을 0.3에서 0.4로 올린 것은
곡선+엄폐만으로 이미 0.3에 닿을 수 있어서, 장애물 보상이 의미가 있게 하려는 것이다.
한 발 피해 상한 HIT_DAMAGE_CAP(99)은 그대로라 만피 탱크를 한 방에 격파하지는 못한다.

포신 방향이나 수식 좌표가 아니라 실제 궤적만 보므로, 포탑을 돌려 "옆으로 가는 척"할 수 없다.
타겟과의 높이나 좌우 좌표 차이는 보지 않는다 (위치 운이고, 직선도 포신 각도만으로 맞힌다).
위아래로 휘는 것(포물선)은 세지 않는다: 가장 기본 모양이고, 윗면 치명타(14)로 이미 보상받는다.

결정성: math와 float만 쓴다. core/ 규칙대로 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from core.terrain import Terrain
from core.types import Vec3

# ---------------------------------------------------------------------------
# 수치 (16 · 플레이 테스트 전 값)
# ---------------------------------------------------------------------------

BEND_PIECES = 10            # 궤적을 나누는 굵은 구간 수. 이보다 촘촘한 떨림은 평균으로 지워진다
BEND_DEADBAND_DEG = 1.0     # 이음매 하나에서 이보다 작은 방향 변화는 버린다 (평균 뒤 남은 잔떨림)
BEND_FULL_DEG = 90.0        # 이만큼 꺾이면 곡선 보너스 최대
BEND_MAX = 0.2              # 곡선 보너스 최대 (+20%)
WIDTH_FULL = 4.0            # 옆으로 이만큼(m) 벗어나면 폭 조건 만점. 탱크 폭(3 m)보다 조금 넓게
HIDDEN_BONUS = 0.1          # 발사 순간 지형에 가려 안 보이던 타겟을 맞히면 +10%
TOTAL_MAX = 0.4             # 모든 궤적 보너스 합의 상한 (+40%). 16에서는 0.3이었다 (17 · 3절, S-050)
NEAR_DIST = 1.0             # 공중 장애물 표면에서 이 거리(m) 안을 스치면 아슬아슬 (17)
NEAR_BONUS = 0.1            # 아슬아슬 보너스 (+10%)
RING_BONUS = 0.1            # 링 하나당 보너스 (+10%)
RING_MAX = 2                # 링 보너스를 세는 최대 개수
MIN_PATH = 3.0              # 궤적이 이보다 짧으면(m) 모양을 잴 수 없으니 곡선 보너스 0
MIN_FLAT = 1e-3             # 수평 성분이 이보다 짧은 선(거의 수직)은 방향을 정할 수 없어 건너뛴다
LOS_STEP = 0.5              # 시야 검사 때 직선을 따라가는 간격 (m)

# 한 발이 탱크 하나에 줄 수 있는 피해 상한. 만피(100)인 탱크를 한 방에 격파하지 못한다.
# 치명타 75 × 곡선 1.3 × 공격력 아이템 1.3 = 127 같은 겹침을 여기서 막는다.
HIT_DAMAGE_CAP = 99


@dataclass(frozen=True)
class CurveBonus:
    """곡선 보너스 판정 결과. ShotFired.curve로 네트워크에 실린다."""

    bend: float          # 꺾임 각도 합 (도, 수평면)
    width: float         # 발사점-착탄점 직선에서 옆으로 가장 멀리 벗어난 거리 (m)
    hidden: bool         # 발사 순간 타겟이 지형에 가려 있었는가
    curve: float         # 곡선 보너스 (0 ~ BEND_MAX)
    cover: float         # 엄폐 보너스 (0 또는 HIDDEN_BONUS)
    total: float         # 합계 (0 ~ TOTAL_MAX). 피해 배율은 1 + total
    # 아래는 17 공중 장애물과 궤적 보상에서 추가 (사용자 확인 2026-12-01). 예전 메시지와 맞게 기본값을 둔다
    gap: float = -1.0    # 궤적이 장애물 표면에 가장 가까이 간 거리 (m). 장애물이 없는 판이면 -1
    near: float = 0.0    # 아슬아슬 보너스 (0 또는 NEAR_BONUS)
    rings: int = 0       # 통과한 링 수
    ring: float = 0.0    # 링 보너스 (RING_BONUS × min(rings, RING_MAX))


NO_BONUS = CurveBonus(0.0, 0.0, False, 0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# 궤적 모양 재기
# ---------------------------------------------------------------------------


def _resample(points: Sequence[Vec3], n: int) -> list[Vec3]:
    """폴리라인을 길이가 같은 간격의 점 n+1개로 다시 뽑는다 (처음과 끝 포함)."""
    cum = [0.0]
    for a, b in zip(points, points[1:]):
        cum.append(cum[-1] + math.dist(a, b))
    total = cum[-1]
    out: list[Vec3] = []
    j = 0
    for k in range(n + 1):
        s = total * k / n
        while j < len(points) - 2 and cum[j + 1] < s:
            j += 1
        seg = cum[j + 1] - cum[j]
        f = 0.0 if seg <= 0.0 else min(1.0, max(0.0, (s - cum[j]) / seg))
        a, b = points[j], points[j + 1]
        out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f))
    return out


def path_length(points: Sequence[Vec3]) -> float:
    """폴리라인 길이 (m)."""
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def coarse_points(points: Sequence[Vec3], pieces: int = BEND_PIECES) -> list[Vec3]:
    """궤적을 길이가 같은 굵은 구간 pieces개로 나눠, 구간마다 중심점(평균)을 구한다.

    처음과 끝에는 발사점과 착탄점을 그대로 둔다. 그래서 중심점을 이은 선은
    "발사점 → 구간 중심들 → 착탄점"이고, 첫 선과 마지막 선이 처음 진행 방향과 착탄 방향이다.

    구간 하나를 촘촘한 점(구간당 8개)으로 평균 내므로, 파장이 구간보다 짧은 떨림
    (예: `t + 0.3*sin(40*t)`)은 평균에서 거의 사라진다.
    """
    per = 8
    dense = _resample(points, pieces * per)
    half = per          # 구간 중심에서 앞뒤로 구간 하나 길이만큼 (창 = 구간 두 개)
    centers = [points[0]]
    for k in range(pieces):
        mid = k * per + per // 2
        chunk = dense[max(0, mid - half):min(len(dense), mid + half + 1)]
        m = len(chunk)
        centers.append((sum(p[0] for p in chunk) / m, sum(p[1] for p in chunk) / m,
                        sum(p[2] for p in chunk) / m))
    centers.append(points[-1])
    return centers


def bend_degrees(points: Sequence[Vec3], pieces: int = BEND_PIECES) -> float:
    """수평면에서 진행 방향이 바뀐 양의 합 (도). 위아래 휘어짐은 세지 않는다.

    굵은 중심점을 이은 선마다 수평 방향각을 구하고, 이웃한 선 사이 차이(-180 ~ 180)의
    절댓값을 더한다. BEND_DEADBAND_DEG보다 작은 차이는 평균 뒤 남은 잔떨림으로 보고 버린다.
    거의 수직인 선은 방향이 없으니 건너뛰고 앞뒤 선끼리 비교한다.
    """
    cps = coarse_points(points, pieces)
    headings: list[float] = []
    for a, b in zip(cps, cps[1:]):
        dx, dz = b[0] - a[0], b[2] - a[2]
        if math.hypot(dx, dz) < MIN_FLAT:
            continue
        headings.append(math.degrees(math.atan2(dz, dx)))
    total = 0.0
    for h0, h1 in zip(headings, headings[1:]):
        d = abs((h1 - h0 + 180.0) % 360.0 - 180.0)
        if d >= BEND_DEADBAND_DEG:
            total += d
    return total


def side_width(points: Sequence[Vec3], pieces: int = BEND_PIECES) -> float:
    """발사점과 착탄점을 이은 수평 직선에서 옆으로 가장 멀리 벗어난 거리 (m).

    수평면에서만 잰다 (위로 높이 뜬 포물선은 폭 0). 두 점이 수평으로 거의 같으면
    발사점에서의 수평 거리 최댓값을 쓴다.
    """
    cps = coarse_points(points, pieces)
    (ax, _, az), (bx, _, bz) = cps[0], cps[-1]
    dx, dz = bx - ax, bz - az
    n = math.hypot(dx, dz)
    best = 0.0
    for p in cps:
        px, pz = p[0] - ax, p[2] - az
        d = abs(px * dz - pz * dx) / n if n > MIN_FLAT else math.hypot(px, pz)
        best = max(best, d)
    return best


def _line_blocked(terrain: Terrain, a: Vec3, b: Vec3, step: float) -> bool:
    """a에서 b까지 직선 위의 점 중 하나라도 지면 아래면 True (step 간격으로 본다)."""
    n = max(1, int(math.dist(a, b) / step))
    for i in range(1, n):
        s = i / n
        x = a[0] + (b[0] - a[0]) * s
        y = a[1] + (b[1] - a[1]) * s
        z = a[2] + (b[2] - a[2]) * s
        if y < terrain.height(x, z):
            return True
    return False


def target_hidden(terrain: Terrain, muzzle: Vec3, center: Vec3, radius: float = 1.6,
                  step: float = LOS_STEP) -> bool:
    """발사 순간 포신 끝에서 타겟이 지형에 완전히 가려 있으면 True.

    충돌 구의 중심, 꼭대기, 좌우 끝(포신 끝에서 본 옆) 네 점으로 가는 직선이 모두 막혀야 가려진 것으로 본다.
    한 점이라도 보이면 직선 포탄으로 그 점을 맞힐 수 있으므로, 작은 둔덕 뒤에 반쯤 숨은 타겟을
    직선으로 쏘고 엄폐 보너스를 받는 일을 막는다. 다른 탱크는 가림막으로 치지 않는다 (지형만).
    """
    dx, dz = center[0] - muzzle[0], center[2] - muzzle[2]
    n = math.hypot(dx, dz)
    sx, sz = ((-dz / n) * radius, (dx / n) * radius) if n > MIN_FLAT else (radius, 0.0)
    probes = (
        center,
        (center[0], center[1] + radius, center[2]),
        (center[0] + sx, center[1], center[2] + sz),
        (center[0] - sx, center[1], center[2] - sz),
    )
    return all(_line_blocked(terrain, muzzle, p, step) for p in probes)


def evaluate(points: Sequence[Vec3], hidden: bool, gap: float | None = None, rings: int = 0,
             shape: bool = True) -> CurveBonus:
    """궤적 점들(발사점 ~ 착탄점, 월드 좌표)과 시야, 장애물 측정값으로 보너스를 정한다.

    gap: 장애물 표면까지 가장 가까웠던 거리 (obstacles.closest_gap). None이면 장애물 없는 판.
    rings: 통과한 링 수 (obstacles.rings_passed의 개수).
    shape: False면 곡선과 엄폐는 재지 않는다. 장갑 판정이 없는 레벨 1~2의 직격에서
    장애물 보상(아슬아슬, 링)만 줄 때 쓴다. 곡선 보너스는 16대로 레벨 3부터다.
    """
    pts = list(points)
    if not shape or len(pts) < 2 or path_length(pts) < MIN_PATH:
        bend, width, curve = 0.0, 0.0, 0.0
    else:
        bend = bend_degrees(pts)
        width = side_width(pts)
        curve = BEND_MAX * min(1.0, bend / BEND_FULL_DEG) * min(1.0, width / WIDTH_FULL)
    hidden = hidden and shape
    cover = HIDDEN_BONUS if hidden else 0.0
    near = NEAR_BONUS if gap is not None and gap <= NEAR_DIST else 0.0
    ring = RING_BONUS * min(max(0, rings), RING_MAX)
    total = min(TOTAL_MAX, curve + cover + near + ring)
    return CurveBonus(round(bend, 1), round(width, 2), hidden, round(curve, 3), cover, round(total, 3),
                      gap=round(gap, 2) if gap is not None else -1.0, near=near, rings=max(0, rings),
                      ring=round(ring, 3))


def apply(amount: int, bonus: CurveBonus | None) -> int:
    """피해에 보너스 배율 (1 + total)을 곱한다 (반올림)."""
    if bonus is None or bonus.total <= 0.0:
        return amount
    return round(amount * (1.0 + bonus.total))


# ---------------------------------------------------------------------------
# 안내 문구 (HUD)
# ---------------------------------------------------------------------------


def popup_text(bonus: CurveBonus | None) -> str:
    """착탄 안내 줄 뒤와 착탄점 위에 띄우는 짧은 글자. 보너스가 없으면 빈 문자열.

    예: "곡선 +30%" (곡선이 있으면 합계), "엄폐 +10%" (엄폐만). 안내 줄이 좁아서 한 마디로 줄인다.
    머리말은 곡선 → 링 → 아슬아슬 → 엄폐 순으로 처음 붙은 것이다 (17). 예: "링×2 +20%"."""
    if bonus is None or bonus.total <= 0.0:
        return ""
    return f"{_labels(bonus)[0][0]} +{round(bonus.total * 100)}%"


def _labels(bonus: CurveBonus) -> list[tuple[str, float]]:
    """붙은 보너스들의 (이름, 값) 목록. 순서는 곡선, 링, 아슬아슬, 엄폐."""
    parts = []
    if bonus.curve > 0.0:
        parts.append(("곡선", bonus.curve))
    if bonus.ring > 0.0:
        parts.append((f"링×{bonus.rings}" if bonus.rings > 1 else "링", bonus.ring))
    if bonus.near > 0.0:
        parts.append(("아슬아슬", bonus.near))
    if bonus.cover > 0.0:
        parts.append(("엄폐", bonus.cover))
    return parts


def bonus_message(bonus: CurveBonus | None) -> str:
    """보너스 내역 한 줄 (디버그 창, 기록용). 보너스가 없으면 빈 문자열. 예: "곡선 +19% · 엄폐 +10%".

    합계가 상한(TOTAL_MAX)에 걸렸으면 끝에 "(상한 40%)"를 붙인다."""
    if bonus is None or bonus.total <= 0.0:
        return ""
    parts = [f"{name} +{round(v * 100)}%" for name, v in _labels(bonus)]
    raw = bonus.curve + bonus.cover + bonus.near + bonus.ring
    if raw > bonus.total + 1e-9:
        parts.append(f"(상한 {round(TOTAL_MAX * 100)}%)")
    return " · ".join(parts)
