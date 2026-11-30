"""시드 기반 지형 높이 (04 궤적 시뮬레이션과 충돌 · 지형 생성). 담당: 에이전트 B.

지금은 계약 단계의 stub이다. 높이는 전부 0인 평지를 돌려주므로
클라이언트(D)와 규칙(C)이 미리 화면과 이동을 만들어 볼 수 있다.
"""

from __future__ import annotations


class Terrain:
    """정사각형 지도 위의 높이장. 지도는 x, z ∈ [-size/2, size/2]."""

    def __init__(self, seed: int, size: float = 120.0, resolution: int = 121):
        # seed: 같은 seed면 항상 같은 지형
        # size: 지도 한 변 길이 (m)
        # resolution: 한 변의 격자 점 개수 (121이면 간격 1 m)
        self.seed = seed
        self.size = size
        self.resolution = resolution

    def height(self, x: float, z: float) -> float:
        """(x, z) 위치의 지면 높이. 렌더링 메시와 같은 삼각형 분할로 보간한다.

        stub: 평지 (항상 0.0).
        """
        return 0.0

    def grid(self) -> list[list[float]]:
        """메시 생성용 높이표. grid()[i][j]는 x 방향 i번째, z 방향 j번째 격자 점의 높이.

        stub: 전부 0.0.
        """
        return [[0.0] * self.resolution for _ in range(self.resolution)]

    def in_bounds(self, x: float, z: float) -> bool:
        """(x, z)가 지도 안이면 True."""
        half = self.size / 2
        return -half <= x <= half and -half <= z <= half
