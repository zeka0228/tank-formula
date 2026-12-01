"""오른쪽 위 미니맵, 북쪽 고정 (06 렌더링과 UI, UI 목업 v2의 2번). 담당: 에이전트 D.

- 240 × 240 px. 지도 x(동) → 오른쪽, z(북) → 위쪽.
- 지형 등고선 이미지는 판 시작 때 Terrain.grid()로 한 번만 만든다.
- 탱크(삼각형), 카메라 시야 부채꼴, 미리보기 궤적의 위에서 본 모습, 축척 막대는 매 프레임 갱신한다.
- 아래 줄에 차례인 탱크에서 상대까지의 수평 거리와 높이차를 숫자로 보여 준다.
공중 장애물과 링은 아직 계약(GameState)에 없어서 그리지 않는다.
"""

from __future__ import annotations

import math
from typing import Sequence

from core.types import Vec3

MAP_PX = 240             # 미니맵 한 변 (px)
CONTOUR_BANDS = 5        # 등고선 단계 수
SCALE_BAR_M = 20         # 축척 막대 길이 (m)
FOV_HALF_DEG = 40.0      # 시야 부채꼴 반각 (도, 화면 가로 시야의 대략 절반)
FOV_RADIUS_M = 35.0      # 시야 부채꼴 반지름 (m)


def world_to_map(x: float, z: float, size: float) -> tuple[float, float]:
    """월드 (x, z)를 미니맵 좌표 (u, v)로 바꾼다. 지도 전체가 [-0.5, 0.5] 정사각형, 북쪽(+z)이 위."""
    return (x / size, z / size)


def heading_rotation(yaw_deg: float) -> float:
    """탱크 삼각형(기본으로 위=북쪽을 가리킴)의 UI rotation_z. Ursina UI는 시계 방향이 +.

    yaw 0(동쪽)이면 화면에서 시계 방향 90도, yaw 90(북쪽)이면 0도.
    """
    return 90.0 - yaw_deg


def distance_line(me: Vec3, other: Vec3, other_name: str) -> str:
    """미니맵 아래 줄: `적 B까지 72 m · 높이차 +6 m` (수평 거리, 상대 높이 - 내 높이)."""
    dist = math.hypot(other[0] - me[0], other[2] - me[2])
    dh = other[1] - me[1]
    return f"적 {other_name}까지 {round(dist)} m · 높이차 {round(dh):+d} m"


def wedge_points(center: Vec3, yaw_deg: float, size: float, half_deg: float = FOV_HALF_DEG,
                 radius: float = FOV_RADIUS_M, steps: int = 8) -> list[tuple[float, float]]:
    """시야 부채꼴의 미니맵 좌표 점들 (첫 점이 중심, 이어서 호 위의 점들)."""
    pts = [world_to_map(center[0], center[2], size)]
    for k in range(steps + 1):
        a = math.radians(yaw_deg - half_deg + 2 * half_deg * k / steps)
        pts.append(world_to_map(center[0] + math.cos(a) * radius, center[2] + math.sin(a) * radius, size))
    return pts


def contour_rgba(grid: Sequence[Sequence[float]], px: int = MAP_PX, bands: int = CONTOUR_BANDS) -> bytes:
    """높이표로 등고선 지도 픽셀 (RGBA, 위쪽 줄부터)을 만든다.

    높이를 bands 단계로 나눠 단계마다 초록 명암을 다르게 칠하고,
    이웃 픽셀과 단계가 다르면 밝은 선을 그어 등고선을 만든다.
    grid[i][j]는 x 방향 i, z 방향 j. 화면 맨 위 줄은 북쪽 끝(z 최대)이다.
    """
    n = len(grid)
    flat = [h for row in grid for h in row]
    hmin, hmax = min(flat), max(flat)
    span = hmax - hmin

    def band(col: int, row: int) -> int:
        # 픽셀 (col, row) → 가장 가까운 격자 점의 높이 단계
        i = min(n - 1, round(col / (px - 1) * (n - 1)))
        j = min(n - 1, round((px - 1 - row) / (px - 1) * (n - 1)))
        if span <= 0:
            return 0
        return min(bands - 1, int((grid[i][j] - hmin) / span * bands))

    bands_px = [[band(c, r) for c in range(px)] for r in range(px)]
    out = bytearray()
    for r in range(px):
        for c in range(px):
            b = bands_px[r][c]
            edge = (c + 1 < px and bands_px[r][c + 1] != b) or (r + 1 < px and bands_px[r + 1][c] != b)
            if edge:
                out += bytes((250, 255, 245, 255))
            else:
                # 낮은 곳 진한 풀색 → 높은 곳 연두 (파스텔)
                k = b / max(1, bands - 1)
                out += bytes((round(120 + 80 * k), round(196 + 40 * k), round(128 + 6 * k), 255))
    return bytes(out)


# ---------------------------------------------------------------------------
# Ursina 화면 요소
# ---------------------------------------------------------------------------

from PIL import Image  # noqa: E402  (ursina가 Pillow를 같이 설치한다)
from ursina import Entity, Mesh, Text, Texture, camera, color, destroy, window  # noqa: E402
from ursina.models.procedural.quad import Quad  # noqa: E402

from client import textfit, theme  # noqa: E402

PX = theme.PX
TANK_MAP_COLORS = theme.HP_COLORS


def _triangle_mesh() -> Mesh:
    """위쪽을 가리키는 작은 삼각형 (탱크 표시용)."""
    return Mesh(vertices=[(0, 0.6, 0), (0.45, -0.45, 0), (-0.45, -0.45, 0)], triangles=[(0, 1, 2)])


class Minimap(Entity):
    """오른쪽 위 미니맵 패널."""

    def __init__(self, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        half_w = window.aspect_ratio / 2
        panel_w, panel_h = 258 * PX, 312 * PX
        x0 = half_w - 16 * PX - panel_w
        y0 = 0.5 - 84 * PX
        theme.panel(self, (x0, y0), (panel_w, panel_h))
        self.title = Text("미니맵 · 파란 부채꼴 = 시야", parent=self, position=(x0 + 12 * PX, y0 - 12 * PX, -0.01),
                          origin=(-0.5, 0.5), scale=0.55, color=theme.TEXT_SUB)
        self.map_size = MAP_PX * PX
        # 지도 영역의 중심 (UI 좌표)
        self.map_root = Entity(parent=self, position=(x0 + 9 * PX + self.map_size / 2, y0 - 34 * PX - self.map_size / 2,
                                                      -0.01))
        self.map_img = Entity(parent=self.map_root, model=Quad(radius=0.04), scale=self.map_size, color=color.white)
        Text("N", parent=self.map_root, position=(self.map_size / 2 - 10 * PX, self.map_size / 2 - 10 * PX, -0.03),
             origin=(0, 0), scale=0.65, color=theme.ACCENT_DARK)
        # 축척 막대: 20 m
        bar_len = self.map_size * SCALE_BAR_M / 120.0
        self.scale_bar = Entity(parent=self.map_root, model="quad", origin=(-0.5, 0),
                                position=(-self.map_size / 2 + 10 * PX, -self.map_size / 2 + 12 * PX, -0.03),
                                scale=(bar_len, 2 * PX), color=theme.TEXT)
        self.scale_text = Text(f"{SCALE_BAR_M} m", parent=self.map_root,
                               position=(-self.map_size / 2 + 14 * PX + bar_len, -self.map_size / 2 + 12 * PX, -0.03),
                               origin=(-0.5, 0), scale=0.5, color=theme.TEXT)
        self.wedge = Entity(parent=self.map_root, z=-0.01, color=color.rgba32(40, 140, 255, 70))
        self.preview = Entity(parent=self.map_root, z=-0.02, color=theme.PREVIEW)
        self.tanks: dict[int, Entity] = {}
        self.footer = Text("", parent=self, position=(x0 + 12 * PX, y0 - panel_h + 24 * PX, -0.01), origin=(-0.5, 0.5),
                           scale=0.58, color=theme.TEXT)
        self.world_size = 120.0
        self.text_w = panel_w - 24 * PX          # 패널 안 글 한 줄 최대 너비 (양옆 12 px 여백, B-021)

    # 판 시작 때 한 번 ---------------------------------------------------------
    def set_terrain(self, grid, size: float) -> None:
        """등고선 이미지를 만들어 붙인다. 판 시작 때 한 번만 부른다."""
        self.world_size = size
        img = Image.frombytes("RGBA", (MAP_PX, MAP_PX), contour_rgba(grid))
        self.map_img.texture = Texture(img)
        self.title.text = f"미니맵 · 파란 부채꼴 = 시야 · {size:g} × {size:g} m"
        self.scale_bar.scale_x = self.map_size * SCALE_BAR_M / size

    # 매 프레임 ---------------------------------------------------------------
    def _to_ui(self, x: float, z: float):
        """월드 (x, z)를 지도 영역 안 UI 좌표로."""
        u, v = world_to_map(x, z, self.world_size)
        return (u * self.map_size, v * self.map_size)

    def set_tanks(self, tanks) -> None:
        """탱크 표시를 갱신한다. tanks는 (id, index, pos, yaw) 목록."""
        for tid, index, pos, yaw in tanks:
            mark = self.tanks.get(tid)
            if mark is None:
                mark = Entity(parent=self.map_root, model=_triangle_mesh(), scale=16 * PX, z=-0.04,
                              color=TANK_MAP_COLORS[index % len(TANK_MAP_COLORS)], double_sided=True)
                self.tanks[tid] = mark
            mark.x, mark.y = self._to_ui(pos[0], pos[2])
            mark.rotation_z = heading_rotation(yaw)

    def set_items(self, dots) -> None:
        """아이템 점을 갱신한다 (15 아이템 드롭). dots는 (id, (r, g, b), x, z) 목록. 없어진 점은 지운다."""
        marks = getattr(self, "item_marks", None)
        if marks is None:
            marks = self.item_marks = {}
        keep = set()
        for iid, rgb, x, z in dots:
            keep.add(iid)
            mark = marks.get(iid)
            if mark is None:
                # 탱크 삼각형보다 작은 둥근 점, 흰 테두리를 깔아 지형 색 위에서도 보이게
                mark = Entity(parent=self.map_root, model=Quad(radius=0.5), scale=11 * PX, z=-0.03,
                              color=color.white)
                Entity(parent=mark, model=Quad(radius=0.5), scale=0.7, z=-0.001, color=color.rgba(*rgb, 1))
                marks[iid] = mark
            mark.x, mark.y = self._to_ui(x, z)
        for iid in [i for i in marks if i not in keep]:
            destroy(marks.pop(iid))

    def set_view(self, center: Vec3, yaw_deg: float) -> None:
        """카메라 시야 부채꼴을 갱신한다."""
        pts = [(u * self.map_size, v * self.map_size, 0) for u, v in wedge_points(center, yaw_deg, self.world_size)]
        tris = [(0, k, k + 1) for k in range(1, len(pts) - 1)]
        self.wedge.model = Mesh(vertices=pts, triangles=tris, static=False)
        self.wedge.double_sided = True

    def set_preview(self, points: Sequence[Vec3] | None) -> None:
        """미리보기 궤적을 위에서 본 모습으로 그린다. None이나 빈 목록이면 지운다."""
        if not points or len(points) < 2:
            self.preview.enabled = False
            return
        verts = []
        prev = None
        for p in points[:: max(1, len(points) // 60)]:
            q = (*self._to_ui(p[0], p[2]), 0)
            if prev is not None:
                verts += [prev, q]
            prev = q
        if len(verts) < 2:
            self.preview.enabled = False
            return
        self.preview.model = Mesh(vertices=verts, mode="line", thickness=2, static=False)
        self.preview.enabled = True

    def set_footer(self, text: str) -> None:
        """아래 줄 글 (상대까지 거리와 높이차). 긴 닉네임이면 패널 안에 맞게 줄이거나 자른다 (B-021)."""
        if getattr(self.footer, "fit_full_text", None) != text:   # 매 프레임 불리므로 바뀔 때만
            textfit.fit_text(self.footer, self.text_w, min_ratio=0.8, text=text)
