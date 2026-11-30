"""terrain 테스트. 담당: 에이전트 B.

테스트 항목은 08 테스트와 일정 · 테스트 계획을 따른다.
"""

from __future__ import annotations

import pytest

from core.terrain import MAX_HEIGHT, Terrain


def test_same_seed_same_grid():
    # 같은 seed면 격자가 완전히 같아야 한다 (클라이언트가 seed로 지형을 다시 만든다)
    assert Terrain(42).grid() == Terrain(42).grid()


def test_different_seed_different_grid():
    assert Terrain(1).grid() != Terrain(2).grid()


def test_grid_shape_and_range():
    t = Terrain(7)
    g = t.grid()
    assert len(g) == 121 and all(len(row) == 121 for row in g)
    flat = [h for row in g for h in row]
    # 0 ~ 8 m 언덕
    assert min(flat) == pytest.approx(0.0)
    assert max(flat) == pytest.approx(MAX_HEIGHT)
    assert t.max_height == pytest.approx(MAX_HEIGHT)


def test_grid_is_copy():
    # 바깥에서 grid()를 고쳐도 판정용 높이는 바뀌지 않는다
    t = Terrain(3)
    g = t.grid()
    g[10][10] = 999.0
    assert t.height(-50.0, -50.0) != 999.0
    assert t.grid()[10][10] != 999.0


def test_height_at_grid_points():
    # 격자 점에서는 보간 없이 격자 값 그대로
    t = Terrain(5)
    g = t.grid()
    for i, j in [(0, 0), (10, 20), (60, 60), (120, 120), (37, 99)]:
        x = -60.0 + i * 1.0
        z = -60.0 + j * 1.0
        assert t.height(x, z) == pytest.approx(g[i][j], abs=1e-12)


def test_triangle_split_matches_mesh_rule():
    # 칸 (i, j)는 대각선 (i, j)–(i+1, j+1)로 나뉜다. u >= v면 삼각형 A, 아니면 B
    t = Terrain(11)
    g = t.grid()
    i, j = 40, 70
    x0, z0 = -60.0 + i, -60.0 + j
    h00, h10, h01, h11 = g[i][j], g[i + 1][j], g[i][j + 1], g[i + 1][j + 1]
    # 삼각형 A 안의 점
    u, v = 0.7, 0.2
    expect_a = h00 + u * (h10 - h00) + v * (h11 - h10)
    assert t.height(x0 + u, z0 + v) == pytest.approx(expect_a, abs=1e-12)
    # 삼각형 B 안의 점
    u, v = 0.2, 0.7
    expect_b = h00 + v * (h01 - h00) + u * (h11 - h01)
    assert t.height(x0 + u, z0 + v) == pytest.approx(expect_b, abs=1e-12)
    # 대각선 위에서는 두 삼각형이 이어진다
    for s in (0.1, 0.5, 0.9):
        on_diag = h00 + s * (h11 - h00)
        assert t.height(x0 + s, z0 + s) == pytest.approx(on_diag, abs=1e-9)


def test_height_continuous_across_cells():
    # 칸 경계 양쪽에서 높이가 이어진다 (메시에 틈이 없음)
    t = Terrain(13)
    eps = 1e-9
    for x in (-59.5, -0.5, 12.25, 44.75):
        z = 3.0
        assert t.height(x, z - eps) == pytest.approx(t.height(x, z + eps), abs=1e-6)
        assert t.height(z - eps, x) == pytest.approx(t.height(z + eps, x), abs=1e-6)


def test_out_of_bounds_height_clamps_to_edge():
    t = Terrain(9)
    assert t.height(100.0, 0.0) == pytest.approx(t.height(60.0, 0.0))
    assert t.height(-80.0, -80.0) == pytest.approx(t.height(-60.0, -60.0))


def test_in_bounds():
    t = Terrain(0)
    assert t.in_bounds(0.0, 0.0)
    assert t.in_bounds(60.0, -60.0)
    assert not t.in_bounds(60.01, 0.0)
    assert not t.in_bounds(0.0, -60.01)


def test_level_one_hills_are_low():
    # 레벨 1은 직선으로도 맞힐 수 있게 언덕이 낮다
    low = Terrain.for_level(42, 1)
    normal = Terrain.for_level(42, 2)
    assert low.max_height < normal.max_height
    assert normal.max_height == pytest.approx(MAX_HEIGHT)
    assert normal.grid() == Terrain(42).grid()


def test_flat_when_hill_scale_zero():
    t = Terrain(42, hill_scale=0.0)
    assert t.max_height == 0.0
    assert t.height(12.3, -4.5) == 0.0


def test_ridge_between_start_positions():
    # 두 탱크 시작 위치(x = ±30 근처) 사이 x = 0 근처가 평균적으로 더 높다
    higher = 0
    for seed in range(20):
        t = Terrain(seed)
        mid = sum(t.height(0.0, z) for z in range(-50, 51, 5))
        side = sum(t.height(x, z) for x in (-30.0, 30.0) for z in range(-50, 51, 5)) / 2
        if mid > side:
            higher += 1
    assert higher >= 16
