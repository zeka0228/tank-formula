"""시드 기반 지형 높이 (04 궤적 시뮬레이션과 충돌 · 지형 생성). 담당: 에이전트 B.

지형은 정사각형 격자 위의 높이표(height grid)이고, 격자 칸 하나를 삼각형 두 개로 나눠
그 위를 평면으로 보간한다. 렌더링 메시(client/scene.py)도 반드시 같은 분할을 써야
"보이는 땅 = 맞는 땅"이 된다.

삼각형 분할 규칙 (D가 메시를 만들 때 그대로 따른다):
    격자 점 (i, j)의 월드 좌표는 x = -size/2 + i*step, z = -size/2 + j*step.
    칸 (i, j)–(i+1, j+1)은 대각선 (i, j)–(i+1, j+1)로 자른다.
        삼각형 A: (i, j), (i+1, j), (i+1, j+1)   ← 칸 안에서 u >= v 인 쪽
        삼각형 B: (i, j), (i, j+1), (i+1, j+1)   ← 칸 안에서 u <  v 인 쪽
    여기서 u = (x - x_i) / step, v = (z - z_j) / step (0~1).

생성 방법:
    random.Random(seed)로 진폭, 파장, 방향, 위상을 정한 사인파 6개를 더하고,
    두 탱크 시작 위치(x = ±30 근처) 사이를 가르도록 x = 0을 따라 길게 뻗은 언덕(가우스 능선)을
    더한다. 그 뒤 격자 전체를 0 ~ MAX_HEIGHT * hill_scale 범위로 맞춘다.
    파이썬 float와 math만 쓰므로 같은 seed면 같은 PC에서 항상 같은 지형이 나온다.
"""

from __future__ import annotations

import math
import random

# 지형 생성 상수 (04 · 지형 생성, 모두 추측 값)
MAX_HEIGHT = 8.0          # 가장 높은 곳의 높이 (m)
WAVE_COUNT = 6            # 더하는 사인파 개수
WAVE_AMP = (0.3, 1.0)     # 사인파 진폭 범위 (정규화 전 상대값)
WAVE_LEN = (18.0, 60.0)   # 사인파 파장 범위 (m)
RIDGE_AMP = 3.0           # 가운데 능선 높이 (정규화 전 상대값)
RIDGE_WIDTH = 9.0         # 가운데 능선 폭 (가우스의 표준 폭, m)

# 레벨별 언덕 높이 배율. 레벨 1은 직선으로도 맞힐 수 있게 낮게 만든다 (04 · 지형 생성).
LEVEL_HILL_SCALE = {1: 0.35}


class Terrain:
    """정사각형 지도 위의 높이장. 지도는 x, z ∈ [-size/2, size/2]."""

    def __init__(self, seed: int, size: float = 120.0, resolution: int = 121,
                 hill_scale: float = 1.0):
        # seed: 같은 seed면 항상 같은 지형
        # size: 지도 한 변 길이 (m)
        # resolution: 한 변의 격자 점 개수 (121이면 간격 1 m)
        # hill_scale: 언덕 높이 배율 (레벨 1은 Terrain.for_level이 낮게 넣어 준다)
        if resolution < 2:
            raise ValueError("resolution은 2 이상이어야 한다")
        self.seed = seed
        self.size = float(size)
        self.resolution = resolution
        self.hill_scale = float(hill_scale)
        self.half = self.size / 2
        self.step = self.size / (resolution - 1)   # 격자 간격 (m)
        self._grid = self._generate()
        # 궤적 판정에서 "이 높이보다 위에 있으면 지형 검사를 건너뛴다"에 쓰는 최댓값
        self.max_height = max(max(row) for row in self._grid)

    @classmethod
    def for_level(cls, seed: int, level_id: int, size: float = 120.0,
                  resolution: int = 121) -> "Terrain":
        """레벨에 맞는 언덕 높이로 지형을 만든다. 규칙(C)과 화면(D)은 이것으로 만든다."""
        return cls(seed, size, resolution, hill_scale=LEVEL_HILL_SCALE.get(level_id, 1.0))

    # ------------------------------------------------------------------ 생성

    def _generate(self) -> list[list[float]]:
        """seed로 높이표를 만든다. grid[i][j]는 x 방향 i번째, z 방향 j번째 점."""
        rng = random.Random(self.seed)
        waves = []
        for _ in range(WAVE_COUNT):
            # 난수를 뽑는 순서가 바뀌면 같은 seed의 지형이 달라지므로 순서를 고정한다
            amp = rng.uniform(*WAVE_AMP)
            length = rng.uniform(*WAVE_LEN)
            angle = rng.uniform(0.0, 2 * math.pi)
            phase = rng.uniform(0.0, 2 * math.pi)
            k = 2 * math.pi / length
            # 파동 방향 (cos, sin)에 파수 k를 미리 곱해 둔다
            waves.append((amp, k * math.cos(angle), k * math.sin(angle), phase))

        n = self.resolution
        raw = [[0.0] * n for _ in range(n)]
        for i in range(n):
            x = -self.half + i * self.step
            # 가운데 능선: x = 0에서 가장 높고 양쪽으로 갈수록 낮아진다
            ridge = RIDGE_AMP * math.exp(-(x / RIDGE_WIDTH) ** 2)
            row = raw[i]
            for j in range(n):
                z = -self.half + j * self.step
                h = ridge
                for amp, kx, kz, phase in waves:
                    h += amp * math.sin(kx * x + kz * z + phase)
                row[j] = h

        # 0 ~ MAX_HEIGHT * hill_scale 범위로 맞춘다
        lo = min(min(r) for r in raw)
        hi = max(max(r) for r in raw)
        span = hi - lo
        top = MAX_HEIGHT * self.hill_scale
        if span <= 0.0:
            return [[0.0] * n for _ in range(n)]
        scale = top / span
        return [[(h - lo) * scale for h in r] for r in raw]

    # ------------------------------------------------------------------ 조회

    def height(self, x: float, z: float) -> float:
        """(x, z) 위치의 지면 높이. 렌더링 메시와 같은 삼각형 분할로 보간한다.

        지도 밖 좌표는 가장자리로 끌어당겨(clamp) 가장자리 높이를 돌려준다.
        """
        n1 = self.resolution - 1
        # 격자 좌표 (실수). 0 ~ resolution-1 범위로 자른다
        gx = (x + self.half) / self.step
        gz = (z + self.half) / self.step
        if gx < 0.0:
            gx = 0.0
        elif gx > n1:
            gx = float(n1)
        if gz < 0.0:
            gz = 0.0
        elif gz > n1:
            gz = float(n1)

        # 칸 번호. 오른쪽/위쪽 끝에서는 마지막 칸을 쓴다
        i = min(int(gx), n1 - 1)
        j = min(int(gz), n1 - 1)
        u = gx - i
        v = gz - j

        g = self._grid
        h00 = g[i][j]
        h11 = g[i + 1][j + 1]
        if u >= v:
            # 삼각형 A: (0,0) → (1,0) → (1,1)
            h10 = g[i + 1][j]
            return h00 + u * (h10 - h00) + v * (h11 - h10)
        # 삼각형 B: (0,0) → (0,1) → (1,1)
        h01 = g[i][j + 1]
        return h00 + v * (h01 - h00) + u * (h11 - h01)

    def grid(self) -> list[list[float]]:
        """메시 생성용 높이표. grid()[i][j]는 x 방향 i번째, z 방향 j번째 격자 점의 높이.

        내부 표를 바꾸지 못하게 복사본을 돌려준다.
        """
        return [row[:] for row in self._grid]

    def in_bounds(self, x: float, z: float) -> bool:
        """(x, z)가 지도 안이면 True."""
        half = self.half
        return -half <= x <= half and -half <= z <= half
