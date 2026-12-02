"""클라이언트의 계산 부분 테스트 (06 렌더링과 UI). 담당: 에이전트 D.

창을 띄우지 않고 검증할 수 있는 것만 다룬다: 좌표 변환, 지형 메시, 점선, 재생 보간,
카메라 위치, HUD 문구, 미니맵 좌표, 디바운스와 비용 표시 규칙, 비행 재생.
화면에 실제로 어떻게 보이는지는 수동 확인(스크린숏)으로 본다.
"""

import math
import os
import random

import pytest

from core import trajectory
from core.protocol import ShotFired
from core.terrain import Terrain
from core.types import FormulaError, Impact, LevelSpec, ShotSpec

from client import app, camera, fonts, hud, input_panel, minimap, scene


def close(a, b, tol=1e-9):
    """두 벡터(튜플)가 tol 안에서 같은지."""
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# fonts
# ---------------------------------------------------------------------------


def test_nanum_font_is_bundled_with_license():
    """나눔고딕과 OFL 라이선스 파일이 assets/fonts에 같이 있다."""
    assert (fonts.FONT_DIR / fonts.NANUM_FILE).is_file()
    assert "SIL OPEN FONT LICENSE" in (fonts.FONT_DIR / "OFL.txt").read_text(encoding="utf-8")


def test_find_korean_font_prefers_nanum(tmp_path):
    """나눔고딕이 있으면 대체 폰트보다 먼저 고른다."""
    (tmp_path / fonts.NANUM_FILE).write_bytes(b"x")
    fallback = tmp_path / "malgun.ttf"
    fallback.write_bytes(b"x")
    assert fonts.find_korean_font(tmp_path, fallback) == tmp_path / fonts.NANUM_FILE


def test_find_korean_font_fallback_and_none(tmp_path):
    """나눔고딕이 없으면 대체 폰트, 둘 다 없으면 None."""
    fallback = tmp_path / "malgun.ttf"
    assert fonts.find_korean_font(tmp_path, fallback) is None
    fallback.write_bytes(b"x")
    assert fonts.find_korean_font(tmp_path, fallback) == fallback


# ---------------------------------------------------------------------------
# scene: 좌표
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("yaw", [0, 30, 90, 135, 180, 270, 333.3, -45])
def test_basis_matches_trajectory(yaw):
    """정면, 오른쪽 벡터가 포탄 계산(core.trajectory.basis)과 같다."""
    f, r = trajectory.basis(yaw)
    assert close(scene.forward_vec(yaw), f)
    assert close(scene.right_vec(yaw), r)


@pytest.mark.parametrize("yaw", [0, 45, 90, 200, 300])
def test_rotation_y_points_model_forward(yaw):
    """Ursina rotation_y = θ일 때 모형의 정면 (sin θ, 0, cos θ)이 게임 정면과 같다."""
    th = math.radians(scene.yaw_to_rotation_y(yaw))
    assert close((math.sin(th), 0.0, math.cos(th)), scene.forward_vec(yaw), 1e-9)


def test_formula_to_world_axes():
    """수식 x는 정면, y는 위, z는 오른쪽으로 옮겨진다 (yaw 90 = 북쪽(+z)을 봄)."""
    m = (1.0, 2.0, 3.0)
    assert close(scene.formula_to_world(m, 90, (5, 0, 0)), (1.0, 2.0, 8.0), 1e-9)
    assert close(scene.formula_to_world(m, 90, (0, 4, 0)), (1.0, 6.0, 3.0), 1e-9)
    # 북쪽을 볼 때 오른쪽은 동쪽(+x)
    assert close(scene.formula_to_world(m, 90, (0, 0, 2)), (3.0, 2.0, 3.0), 1e-9)


def test_tangent_and_aim_angles():
    """t = 0 접선: x = 10t, y = 10t는 정면 위 45도, z가 있으면 포탑이 오른쪽으로 돈다."""
    d = scene.tangent_at_zero(lambda t: 10 * t, lambda t: 10 * t, lambda t: 0.0)
    turret, pitch = scene.aim_angles(d)
    assert turret == pytest.approx(0.0, abs=1e-6)
    assert pitch == pytest.approx(45.0, abs=1e-3)
    d = scene.tangent_at_zero(lambda t: 10 * t, lambda t: 0.0, lambda t: 10 * t)
    turret, pitch = scene.aim_angles(d)
    assert turret == pytest.approx(45.0, abs=1e-3)
    assert pitch == pytest.approx(0.0, abs=1e-6)


def test_tangent_zero_speed_and_failure():
    """출발 속도가 0이어도 조금 뒤 변위로 방향을 잡고, 계산이 안 되면 None."""
    d = scene.tangent_at_zero(lambda t: t * t, lambda t: 0.0, lambda t: 0.0)
    assert d is not None and d[0] == pytest.approx(1.0)
    assert scene.tangent_at_zero(lambda t: 0.0, lambda t: 0.0, lambda t: 0.0) is None
    assert scene.tangent_at_zero(lambda t: 1 / 0, lambda t: 0.0, lambda t: 0.0) is None
    assert scene.tangent_at_zero(lambda t: float("nan"), lambda t: 0.0, lambda t: 0.0) is None


# ---------------------------------------------------------------------------
# scene: 지형 메시
# ---------------------------------------------------------------------------


def test_terrain_mesh_counts():
    """121 × 121 격자면 정점 14641개, 삼각형 28800개, 정점 색 14641개."""
    t = Terrain.for_level(7, 3)
    v, tri, col = scene.terrain_mesh_data(t.grid(), t.size)
    assert len(v) == 121 * 121
    assert len(tri) == 120 * 120 * 2
    assert len(col) == len(v)
    assert all(0.0 <= c <= 1.0 for rgba in col for c in rgba)


def _mesh_height(vertices, triangles, x, z):
    """메시 삼각형 중 (x, z)를 품는 것을 찾아 무게중심 보간으로 높이를 구한다."""
    for a, b, c in triangles:
        (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = vertices[a], vertices[b], vertices[c]
        det = (z2 - z3) * (x1 - x3) + (x3 - x2) * (z1 - z3)
        l1 = ((z2 - z3) * (x - x3) + (x3 - x2) * (z - z3)) / det
        l2 = ((z3 - z1) * (x - x3) + (x1 - x3) * (z - z3)) / det
        l3 = 1 - l1 - l2
        if min(l1, l2, l3) >= -1e-9:
            return l1 * y1 + l2 * y2 + l3 * y3
    raise AssertionError("삼각형을 찾지 못함")


def test_terrain_mesh_matches_height_function():
    """보이는 땅(메시)과 판정하는 땅(Terrain.height)이 같다: 대각선 분할이 일치해야 한다."""
    terrain = Terrain(11, size=6.0, resolution=7)
    v, tri, _ = scene.terrain_mesh_data(terrain.grid(), terrain.size)
    rng = random.Random(3)
    for _ in range(200):
        x, z = rng.uniform(-3, 3), rng.uniform(-3, 3)
        assert _mesh_height(v, tri, x, z) == pytest.approx(terrain.height(x, z), abs=1e-6)


def test_terrain_mesh_vertex_positions():
    """격자 점 (i, j)의 월드 좌표는 x = -60 + i, z = -60 + j (간격 1 m)."""
    t = Terrain.for_level(1, 1)
    v, _, _ = scene.terrain_mesh_data(t.grid(), t.size)
    assert v[0][0] == pytest.approx(-60) and v[0][2] == pytest.approx(-60)
    i, j = 5, 9
    assert v[i * 121 + j][0] == pytest.approx(-55) and v[i * 121 + j][2] == pytest.approx(-51)
    assert v[i * 121 + j][1] == pytest.approx(t.grid()[i][j])


def test_terrain_mesh_rejects_tiny_grid():
    """점이 하나뿐인 격자는 메시를 만들 수 없다."""
    with pytest.raises(ValueError):
        scene.terrain_mesh_data([[0.0]], 1.0)


# ---------------------------------------------------------------------------
# scene: 점선, 재생 보간
# ---------------------------------------------------------------------------


def test_dash_segments_pairs():
    """점선: 선분 2개 그리고 1개 건너뜀. 정점은 항상 짝수 개."""
    pts = [(float(k), 0.0, 0.0) for k in range(7)]
    segs = scene.dash_segments(pts, dash=2, gap=1)
    assert len(segs) % 2 == 0
    assert segs == [pts[0], pts[1], pts[1], pts[2], pts[3], pts[4], pts[4], pts[5]]
    assert scene.dash_segments(pts[:1]) == []


def test_resample_path_even_spacing():
    """다시 나눈 점들의 간격이 일정하고 양 끝은 그대로다."""
    pts = [(0.0, 0.0, 0.0), (3.0, 0.0, 0.0), (3.0, 4.0, 0.0)]
    out = scene.resample_path(pts, 0.5)
    assert out[0] == pts[0] and out[-1] == pts[-1]
    gaps = [math.dist(a, b) for a, b in zip(out, out[1:])]
    assert all(g == pytest.approx(0.5, abs=1e-9) for g in gaps[:-1])
    assert len(out) == 15


def test_sample_at_interpolates_and_clamps():
    """샘플 사이는 선형 보간, 범위 밖은 양 끝 값."""
    s = [(0.0, (0.0, 0.0, 0.0)), (1.0, (10.0, 0.0, 0.0)), (3.0, (10.0, 20.0, 0.0))]
    assert scene.sample_at(s, 0.5) == pytest.approx((5.0, 0.0, 0.0))
    assert scene.sample_at(s, 2.0) == pytest.approx((10.0, 10.0, 0.0))
    assert scene.sample_at(s, -1) == s[0][1]
    assert scene.sample_at(s, 9) == s[-1][1]
    with pytest.raises(ValueError):
        scene.sample_at([], 0.0)


def test_clip_and_straight_samples():
    """착탄 시각에서 자르면 마지막 점이 그 시각의 위치이고, 대체 직선은 양 끝을 잇는다."""
    s = scene.straight_samples((0, 0, 0), (10, 0, 0), 2.0, count=4)
    assert s[0] == (0.0, (0, 0, 0)) and s[-1][0] == pytest.approx(2.0)
    clipped = scene.clip_samples(s, 1.0)
    assert clipped[-1][0] == 1.0 and clipped[-1][1] == pytest.approx((5.0, 0.0, 0.0))
    assert all(t <= 1.0 for t, _ in clipped)


# ---------------------------------------------------------------------------
# camera
# ---------------------------------------------------------------------------


def test_follow_pose_behind_left_above():
    """기본 시점: 탱크 뒤 12 m(수평), 위 5 m 근처, 왼쪽으로 비켜 서고, 탱크 앞을 본다."""
    tank = (0.0, 0.0, 0.0)
    pos, look = camera.follow_pose(tank, 0.0, camera.Orbit())   # 정면 = +x
    assert pos[0] == pytest.approx(-camera.BACK_DISTANCE, abs=1e-6)
    assert pos[1] == pytest.approx(camera.HEIGHT + 1.0, abs=1e-6)
    # yaw 0일 때 오른쪽은 -z이므로 왼쪽은 +z
    assert pos[2] == pytest.approx(camera.SHOULDER)
    assert look[0] > 0


def test_orbit_rotate_zoom_reset():
    """마우스 회전은 각도 범위 안으로 자르고, 휠 배율도 범위 안, 리셋하면 기본값."""
    o = camera.Orbit()
    o.rotate(0.0, -10.0)
    assert o.pitch == camera.PITCH_MAX
    for _ in range(50):
        o.zoom_by(1)
    assert o.zoom == camera.ZOOM_MIN
    o.rotate(0.1, 0.0)
    assert o.view_yaw != 0
    o.reset()
    assert (o.view_yaw, o.zoom) == (0.0, 1.0)
    assert o.pitch == pytest.approx(math.degrees(math.atan2(camera.HEIGHT, camera.BACK_DISTANCE)))


def test_view_yaw_rotates_camera_around_tank():
    """view_yaw 180이면 카메라가 탱크 앞쪽으로 돌아간다."""
    o = camera.Orbit(view_yaw=180.0)
    pos, _ = camera.follow_pose((0.0, 0.0, 0.0), 0.0, o)
    assert pos[0] > 0


@pytest.mark.parametrize("target", [(10, 0, 0), (0, 0, 10), (-5, -5, 0), (3, 4, -12)])
def test_look_rotation_faces_target(target):
    """look_rotation 결과로 만든 정면 벡터가 목표 방향과 같다 (Ursina 회전 규칙)."""
    rx, ry = camera.look_rotation((0, 0, 0), target)
    p, y = math.radians(rx), math.radians(ry)
    fwd = (math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))
    n = math.sqrt(sum(c * c for c in target))
    assert close(fwd, tuple(c / n for c in target), 1e-9)


def test_chase_pose_and_smooth():
    """포탄 추적: 진행 방향 뒤쪽 위에서 포탄을 본다. 보간 계수는 0~1."""
    pos, look = camera.chase_pose((10.0, 5.0, 0.0), (9.0, 5.0, 0.0))
    assert pos[0] < 10 and pos[1] > 5 and look[0] > 10 and look[1] == 5.0
    assert pos[2] != 0.0   # 옆으로 비켜 서야 궤적 곡선이 보인다
    pos, _ = camera.chase_pose((0.0, 5.0, 0.0), (0.0, 4.0, 0.0))   # 수직 이동
    assert pos[1] > 5
    assert 0 < camera.smooth_factor(1 / 60) < 1
    assert camera.smooth_factor(0) == 0


# ---------------------------------------------------------------------------
# hud
# ---------------------------------------------------------------------------


def test_hud_texts():
    """상단 HUD와 연료 패널 문구가 목업 형식을 따른다."""
    assert hud.turn_line(7, "A") == "턴 7 · A의 차례"
    assert hud.seconds_text(41.2) == "42초"
    assert hud.seconds_text(-3) == "0초"
    assert hud.seconds_text(None) == ""
    assert hud.level_line(3, "삼각함수", 22) == "레벨 3 · 삼각함수 · 비용 한도 22"
    assert hud.level_line(2, None, None) == "레벨 2"
    assert hud.fuel_line(9.5, 15, (-18.2, 4.4, 21.6), 392) == "9.5 / 15 m · 위치 (-18, 4, 22)\n방향 32°"
    assert hud.hp_ratio(62, 100) == 0.62
    assert hud.hp_ratio(-5, 100) == 0.0
    assert hud.timer_color_key(8) == "red" and hud.timer_color_key(30) == "orange"


# ---------------------------------------------------------------------------
# minimap
# ---------------------------------------------------------------------------


def test_minimap_coordinates_north_up():
    """미니맵은 북쪽(+z) 고정: 동쪽 끝은 오른쪽, 북쪽 끝은 위쪽."""
    assert minimap.world_to_map(60, 0, 120) == (0.5, 0.0)
    assert minimap.world_to_map(0, 60, 120) == (0.0, 0.5)
    assert minimap.heading_rotation(90) == 0      # 북쪽을 보면 회전 없음
    assert minimap.heading_rotation(0) == 90      # 동쪽은 시계 방향 90도


def test_minimap_distance_line():
    """상대까지 수평 거리와 높이차 문구."""
    assert minimap.distance_line((0, 0, 0), (30, 6, 40), "B") == "적 B까지 50 m · 높이차 +6 m"
    assert minimap.distance_line((0, 5, 0), (3, 2, 4), "A") == "적 A까지 5 m · 높이차 -3 m"


def test_minimap_wedge_and_contour():
    """시야 부채꼴은 중심 + 호, 등고선 이미지는 240 × 240 RGBA."""
    pts = minimap.wedge_points((0, 0, 0), 90, 120, steps=4)
    assert len(pts) == 6 and pts[0] == (0.0, 0.0)
    mid = pts[3]
    assert mid[0] == pytest.approx(0, abs=1e-9) and mid[1] > 0   # 북쪽을 보면 부채꼴 가운데가 위
    t = Terrain.for_level(5, 2)
    data = minimap.contour_rgba(t.grid())
    assert len(data) == minimap.MAP_PX * minimap.MAP_PX * 4
    flat = minimap.contour_rgba([[0.0] * 3 for _ in range(3)], px=4)
    assert len(set(flat[k:k + 4] for k in range(0, len(flat), 4))) == 1   # 평지는 한 색


# ---------------------------------------------------------------------------
# input_panel
# ---------------------------------------------------------------------------

LEVEL = LevelSpec(3, "삼각함수", frozenset({"sin", "cos"}), True, False, False, None, 22)


def test_debouncer_waits_and_restarts():
    """0.2초 안에 다시 입력하면 기다림이 다시 시작되고, 지나면 한 번만 처리된다."""
    d = input_panel.Debouncer(0.2)
    d.touch("x", 0.0)
    assert d.due(0.1) == []
    d.touch("x", 0.15)
    assert d.due(0.3) == []
    assert d.waiting
    assert d.due(0.36) == ["x"]
    assert d.due(1.0) == []
    assert not d.waiting


def test_safe_check_handles_missing_module():
    """수식 모듈이 없거나 레벨을 모르면 None, 있으면 결과를 감싼다."""
    def missing(src, comp, level):
        raise NotImplementedError

    def ok(src, comp, level):
        return 4, "4*t", []

    assert input_panel.safe_check(missing, "4*t", "x", LEVEL) is None
    assert input_panel.safe_check(ok, "4*t", "x", None) is None
    r = input_panel.safe_check(ok, "4*t", "x", LEVEL)
    assert (r.cost, r.canonical, r.errors) == (4, "4*t", [])


def test_cost_level_colors():
    """비용 막대: 80% 미만 초록, 이상 노랑, 초과 빨강."""
    assert input_panel.cost_level(10, 22) == "ok"
    assert input_panel.cost_level(19, 22) == "warn"
    assert input_panel.cost_level(23, 22) == "over"
    assert input_panel.cost_level(None, 22) == "unknown"


def test_status_line_rules():
    """상태 줄: 모듈 없음 → 발사 허용, 오류 → 첫 오류와 발사 불가, 초과 → 불가, 정상 → 가능."""
    R = input_panel.ComponentResult
    ok = {"x": R(4, "4*t"), "y": R(15, "..."), "z": R(0, "0")}
    assert input_panel.status_line(ok, 22, True) == ("발사 가능 · 남은 비용 3", True)
    over = {"x": R(10), "y": R(15), "z": R(0)}
    assert input_panel.status_line(over, 22, True) == ("비용 한도를 3 넘었습니다", False)
    err = FormulaError("y", "unknown_name", "알 수 없는 이름: x", 2)
    bad = {"x": R(4), "y": R(None, "", [err]), "z": R(0)}
    assert input_panel.status_line(bad, 22, True) == ("y(t): 알 수 없는 이름: x", False)
    text, can = input_panel.status_line(ok, None, False)
    assert can and "아직" in text
    assert input_panel.status_line(ok, 22, True, waiting=True)[1] is False


def test_preview_mode_by_level():
    """대전 미리보기: 1~2 전체, 3 앞 30%, 4 위에서 본 모습, 5 없음 (09 게임성 제안)."""
    assert input_panel.preview_mode(1) == ("full", 1.0)
    assert input_panel.preview_mode(3) == ("partial", 0.3)
    assert input_panel.preview_mode(4)[0] == "topdown"
    assert input_panel.preview_mode(5) == ("none", 0.0)


def test_preview_mode_choice_overrides_level():
    """오프라인·AI 대전에서 고른 방식은 레벨과 상관없이 쓴다 (S-063). "auto"나 모르는 값이면 레벨대로."""
    assert input_panel.preview_mode(5, "full") == ("full", 1.0)
    assert input_panel.preview_mode(1, "none") == ("none", 0.0)
    assert input_panel.preview_mode(2, "partial") == ("partial", 0.3)
    assert input_panel.preview_mode(1, "topdown")[0] == "topdown"
    assert input_panel.preview_mode(3, "auto") == input_panel.preview_mode(3)
    assert input_panel.preview_mode(4, "???") == input_panel.preview_mode(4)


def test_allowed_hint():
    """안내 문구에 좌표 방향과 허용 함수가 들어간다."""
    assert "x는 포신 방향" in input_panel.allowed_hint(None)
    hint = input_panel.allowed_hint(LEVEL)
    assert "cos sin" in hint and "**" in hint and "조건식" not in hint


# ---------------------------------------------------------------------------
# app: 비행 재생
# ---------------------------------------------------------------------------


def test_flight_playback_stops_at_host_impact():
    """재생은 호스트의 impact.t에서 멈추고 마지막 위치는 호스트의 impact.pos다."""
    samples = [(k * 0.1, (k * 1.0, 0.0, 0.0)) for k in range(31)]   # 3초, 초속 10 m
    fp = app.FlightPlayback(samples, 2.0, (19.5, 0.0, 0.0))
    p = fp.step(1.0)
    assert p == pytest.approx((10.0, 0.0, 0.0)) and not fp.done
    p = fp.step(5.0)
    assert fp.done and p == (19.5, 0.0, 0.0)
    assert fp.samples[-1] == (2.0, (19.5, 0.0, 0.0))


def test_flight_playback_without_samples():
    """샘플이 없어도 착탄점에서 끝난다."""
    fp = app.FlightPlayback([], 0.0, (1.0, 2.0, 3.0))
    assert fp.step(0.016) == (1.0, 2.0, 3.0) and fp.done


def test_playback_rate_slows_only_fast_shots():
    """0.5초보다 빨리 끝나는 비행만 느려진다 (QA, S-066). 보통 비행과 즉시 착탄은 1배속."""
    assert app.playback_rate(2.0) == 1.0
    assert app.playback_rate(0.5) == 1.0
    assert app.playback_rate(0.1) == pytest.approx(0.2)
    assert app.playback_rate(0.0) == 1.0


def test_fast_flight_lasts_half_second():
    """착탄이 t = 0.1이면 화면에서는 0.5초 동안 날고, 마지막은 호스트 착탄점이다."""
    samples = [(k * 0.01, (k * 10.0, 0.0, 0.0)) for k in range(11)]   # 0.1초에 100 m
    fp = app.FlightPlayback(samples, 0.1, (100.0, 0.0, 0.0))
    assert fp.slow_motion
    frames = 0
    while not fp.done:
        p = fp.step(1 / 60)
        frames += 1
    # 60 FPS로 0.5초 = 30프레임 (부동소수 오차로 31까지 허용)
    assert 30 <= frames <= 31
    assert p == (100.0, 0.0, 0.0)
    # 중간 위치는 늦게 재생해도 같은 궤적을 따른다
    fp2 = app.FlightPlayback(samples, 0.1, (100.0, 0.0, 0.0))
    assert fp2.step(0.25) == pytest.approx((50.0, 0.0, 0.0))


def test_normal_flight_is_not_slowed():
    samples = [(k * 0.1, (k * 1.0, 0.0, 0.0)) for k in range(31)]
    fp = app.FlightPlayback(samples, 2.0, (19.5, 0.0, 0.0))
    assert not fp.slow_motion and fp.rate == 1.0


def test_playback_samples_falls_back_to_straight_line():
    """레벨 정보가 없으면(수식 모듈 미구현) 출발점과 착탄점을 잇는 직선으로 재생한다."""
    ev = ShotFired(0, ShotSpec("10*t", "0"), 0.0, (0.0, 1.0, 0.0), 1,
                   Impact("terrain", 2.0, (20.0, 1.0, 0.0)), ())
    s = app.playback_samples(ev, None, Terrain.for_level(1, 1), [])
    assert s[0][1] == (0.0, 1.0, 0.0) and s[-1][1] == pytest.approx((20.0, 1.0, 0.0))


def test_drive_axes_and_messages():
    """W/S가 throttle, A/D가 steer (A = 반시계 +). 착탄 문구는 종류별."""
    assert app.drive_axes({"w": 1}) == (1.0, 0.0)
    assert app.drive_axes({"s": 1, "a": 1}) == (-1.0, 1.0)
    assert app.drive_axes({"d": 1}) == (0.0, -1.0)
    assert app.drive_axes({}) == (0.0, 0.0)
    assert app.impact_message("tank", "B") == "명중! B"
    assert "불발" in app.impact_message("fizzle", None)


def test_drive_chunks_respect_rule_limit():
    """긴 프레임은 0.1초 이하 조각으로 나누고, 0.5초를 넘는 멈춤은 잘라 낸다."""
    assert app.drive_chunks(0.05) == [0.05]
    chunks = app.drive_chunks(0.25)
    assert len(chunks) == 3 and sum(chunks) == pytest.approx(0.25) and max(chunks) <= 0.1
    assert sum(app.drive_chunks(3.0)) == pytest.approx(0.5)
    assert all(c <= 0.1 + 1e-12 for c in app.drive_chunks(3.0))
    assert app.drive_chunks(0) == []


def test_center_line_by_phase():
    """판이 끝나면 차례 대신 승자를 보여 준다 (B-004 회귀)."""
    assert hud.center_line("aim", 3, "A") == "턴 3 · A의 차례"
    assert hud.center_line("flying", 3, "A") == "턴 3 · A의 차례"
    assert hud.center_line("over", 3, "A", "B") == "판 종료 · B 승리"
    assert hud.center_line("over", 3, "A", None) == "판 종료 · 무승부"
    assert hud.center_line("lobby", 0, "A") == "준비 중"


def test_bold_font_preferred_for_ui(tmp_path):
    """bold면 나눔고딕 굵게를 먼저 고르고, 없으면 보통 굵기로 돌아간다."""
    assert fonts.find_korean_font(bold=True).name == fonts.NANUM_BOLD_FILE
    (tmp_path / fonts.NANUM_FILE).write_bytes(b"x")
    assert fonts.find_korean_font(tmp_path, tmp_path / "none.ttf", bold=True).name == fonts.NANUM_FILE


def test_bundled_font_loads_by_name_after_register():
    """B-007: 폰트 폴더를 Panda3D 검색 경로에 넣으면 시스템에 나눔고딕이 없어도 파일 이름만으로 열린다.

    Ursina 7은 창을 만든 뒤 바꾼 fonts_folder를 검색하지 않아서, 이 등록이 없으면
    나눔고딕이 깔리지 않은 PC에서 "Could not load font file"로 꺼졌다.
    """
    from panda3d.core import Filename, FontPool, getModelPath

    assert fonts.register_font_dir(fonts.FONT_DIR) in (True, False)
    assert fonts.register_font_dir(fonts.FONT_DIR) is False   # 두 번 넣지 않는다
    dirs = [getModelPath().getDirectory(i) for i in range(getModelPath().getNumDirectories())]
    assert Filename.fromOsSpecific(str(fonts.FONT_DIR)) in dirs
    assert FontPool.loadFont(fonts.NANUM_BOLD_FILE) is not None


def test_sky_gradient_and_clouds():
    """하늘은 위가 진하고 아래로 갈수록 밝아지며, 구름 배치는 seed마다 같다."""
    rows = scene.sky_gradient_rows(64)
    assert rows[0] == scene.theme.SKY_TOP and rows[-1] == scene.theme.SKY_HORIZON
    assert sum(rows[0]) < sum(rows[40])
    assert scene.cloud_layout(3) == scene.cloud_layout(3)
    assert all(100 < math.hypot(x, z) < 200 and y > 30 for x, y, z, _ in scene.cloud_layout(3))


# ---------------------------------------------------------------------------
# effects (시각 효과 계산)
# ---------------------------------------------------------------------------

from client import effects  # noqa: E402


def test_ballistic_step_falls_and_drags():
    """입자는 중력으로 떨어지고, 저항이 있으면 느려진다."""
    p, v = effects.ballistic_step((0, 0, 0), (2.0, 0.0, 0.0), 0.5, gravity=10.0)
    assert p == pytest.approx((1.0, -2.5, 0.0)) and v == pytest.approx((2.0, -5.0, 0.0))
    _, v2 = effects.ballistic_step((0, 0, 0), (2.0, 0.0, 0.0), 0.5, gravity=0.0, drag=1.0)
    assert v2[0] == pytest.approx(1.0)


def test_trail_colors_fade_to_tail():
    """꼬리 색: 포탄 쪽은 밝고 불투명, 지나온 길은 옅게 남고, 출발점은 투명."""
    cols = effects.trail_colors(60)
    assert len(cols) == 60
    assert cols[-1][3] == 1.0 and cols[0][3] == 0.0
    assert 0.2 < cols[20][3] < 0.5          # 오래된 구간도 보일 만큼 남는다
    assert cols[-1][3] > cols[-15][3] > cols[20][3]
    assert effects.trail_colors(0) == [] and len(effects.trail_colors(1)) == 1


def test_ribbon_mesh_faces_camera():
    """궤적 띠: 점마다 정점 2개, 폭은 꼬리에서 머리로 넓어지고, 카메라 방향과 수직으로 벌어진다."""
    pts = [(float(i), 0.0, 0.0) for i in range(5)]
    verts, tris = effects.ribbon_mesh_data(pts, (2.0, 0.0, -10.0), 0.4, 0.1)
    assert len(verts) == 10 and len(tris) == 8
    width = lambda i: math.dist(verts[2 * i], verts[2 * i + 1])
    assert width(0) == pytest.approx(0.1) and width(4) == pytest.approx(0.4)
    # 카메라가 -z 쪽에 있으므로 띠는 위아래(y)로 벌어진다
    assert abs(verts[0][1] - verts[1][1]) == pytest.approx(0.1) and verts[0][2] == pytest.approx(0.0)
    assert effects.ribbon_mesh_data(pts[:1], (0, 0, 0), 1, 1) == ([], [])
    # 카메라가 진행 방향 위에 있어도 (옆 방향을 못 정해도) 오류 없이 만든다
    v2, _ = effects.ribbon_mesh_data(pts, (-5.0, 0.0, 0.0), 0.4, 0.1)
    assert len(v2) == 10 and all(math.isfinite(c) for v in v2 for c in v)


def test_ring_mesh_and_life():
    """충격파 고리 메시: 정점 2n개, 삼각형 2n개, 반지름 범위 안. 수명 비율은 0~1."""
    v, t = effects.ring_mesh_data(0.8, 1.0, segments=12)
    assert len(v) == 24 and len(t) == 24
    assert all(0.8 - 1e-9 <= math.hypot(x, z) <= 1.0 + 1e-9 for x, _, z in v)
    assert max(max(tri) for tri in t) < len(v)
    assert effects.life_fraction(0.5, 1.0) == 0.5 and effects.life_fraction(3, 1) == 1.0
    assert effects.life_fraction(1, 0) == 1.0
    assert effects.ease_out(0) == 0 and effects.ease_out(1) == 1


@pytest.mark.parametrize("d", [(0, 0, 1), (1, 0, 0), (0, 1, 0), (1, -1, 2)])
def test_direction_rotation_points_model_forward(d):
    """direction_rotation으로 돌린 모형의 정면(+z)이 d 방향을 본다."""
    rx, ry = effects.direction_rotation(d)
    p, y = math.radians(rx), math.radians(ry)
    fwd = (math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))
    n = math.sqrt(sum(c * c for c in d))
    assert close(fwd, tuple(c / n for c in d), 1e-9)


def test_debris_upward_and_repeatable():
    """파편은 위쪽으로 튀고, 같은 seed면 같은 모양."""
    vs = effects.debris_velocities(5, 12, 10.0)
    assert len(vs) == 12 and all(v[1] > 0 for v in vs)
    assert vs == effects.debris_velocities(5, 12, 10.0)


def test_shake_amplitude_decays():
    """카메라 흔들림은 시간이 지날수록 줄어 0이 된다."""
    assert camera.shake_offset_amplitude(1.0, 0.5, 0.5) == 1.0
    assert camera.shake_offset_amplitude(1.0, 0.25, 0.5) == pytest.approx(0.25)
    assert camera.shake_offset_amplitude(1.0, 0.0, 0.5) == 0.0


class FakeImm32:
    """imm32.dll 흉내: 불린 인자를 기록한다."""

    def __init__(self, result=1):
        self.calls = []
        self.result = result

    def ImmAssociateContextEx(self, hwnd, himc, flags):
        self.calls.append((hwnd, himc, flags))
        return self.result


def test_disable_ime_detaches_context_from_game_window():
    """B-008: 게임 창(과 자식 창)에서 입력기 컨텍스트를 떼어 낸다 (hIMC=NULL, IACE_CHILDREN)."""
    from client import winime

    imm = FakeImm32()
    assert winime.disable_ime(1234, imm32=imm) is True
    assert imm.calls == [(1234, None, 0x0001)]


def test_disable_ime_safe_without_window_or_on_failure():
    """창 핸들이 없거나 API가 실패해도 예외 없이 False. Windows가 아니면 아무것도 안 한다."""
    import os

    from client import winime

    imm = FakeImm32(result=0)
    assert winime.disable_ime(0, imm32=imm) is False and imm.calls == []
    assert winime.disable_ime(5, imm32=imm) is False
    if os.name != "nt":
        assert winime.disable_ime(5) is False


def test_level_examples_pass_their_level():
    """빈 칸 예시 식은 그 레벨에서 오류 없이 통과하고, 합이 비용 상한 안이다. z 예시는 z가 열린 레벨에만."""
    from core import formula, levels

    for lv in range(1, 6):
        level = levels.get_level(lv)
        total = 0
        for comp in ("x", "y", "z"):
            src = input_panel.example_for(lv, comp)
            if comp == "z" and not level.allow_z:
                assert "z" not in input_panel.EXAMPLES[lv]
                continue
            assert src, (lv, comp)
            cost, _canon, errors = formula.check_component(src, comp, level)
            assert errors == [], (lv, comp, src)
            total += cost
        assert total <= level.cost_cap, lv


def test_placeholder_shows_only_when_empty_and_open():
    """예시는 빈 칸에서만 보이고, 글자를 치거나 잠긴 칸이면 사라진다."""
    assert input_panel.placeholder_text("20*t", "", False) == "예: 20*t"
    assert input_panel.placeholder_text("20*t", "3", False) == ""
    assert input_panel.placeholder_text("5*sin(2*t)", "", True) == ""
    assert input_panel.example_for(9, "x") == input_panel.EXAMPLES[5]["x"]   # 없는 레벨은 가까운 아래 레벨


def test_tab_fills_example_only_on_empty_open_field():
    """Tab: 빈 칸에 회색 예시가 보이면 채우고, 글자가 있거나 잠긴 칸이면 다음 칸으로."""
    assert input_panel.tab_action("", "20*t", False) == "fill"
    assert input_panel.tab_action("3*t", "20*t", False) == "next"
    assert input_panel.tab_action("", "5*sin(2*t)", True) == "next"
    assert input_panel.tab_action("", "", False) == "next"


def test_tab_next_component_skips_locked_z():
    """다음 칸 순서는 x → y → z → x, z가 잠겼으면 y 다음은 x."""
    assert input_panel.next_component("x", True) == "y"
    assert input_panel.next_component("y", True) == "z"
    assert input_panel.next_component("z", True) == "x"
    assert input_panel.next_component("y", False) == "x"
    assert input_panel.next_component("z", False) == "x"


# ---------------------------------------------------------------------------
# 4인 개인전과 2대2 팀전 HUD (S-038)
# ---------------------------------------------------------------------------


def test_hud_card_sides_and_colors():
    # 1대1은 예전처럼 양쪽 한 장씩, 4인 개인전은 앞의 둘이 왼쪽
    assert hud.card_sides([0, 1]) == ([0], [1])
    assert hud.card_sides([0, 1, 2, 3]) == ([0, 1], [2, 3])
    assert hud.card_sides([0, 1, 2]) == ([0, 1], [2])
    # 2대2는 A팀(0번 팀)이 왼쪽
    assert hud.card_sides([0, 1, 2, 3], (0, 1, 0, 1)) == ([0, 2], [1, 3])
    # 색: 개인전은 탱크 번호, 팀전은 팀 번호
    assert [hud.color_index(i) for i in range(4)] == [0, 1, 2, 3]
    assert [hud.color_index(i, (0, 1, 0, 1)) for i in range(4)] == [0, 1, 0, 1]
    assert hud.card_name("cat", True, True, "A") == "A · cat (나)"
    assert hud.card_name("dog", False, False) == "dog (격파)"


@pytest.mark.parametrize("mode", ["ffa", "team"])
def test_gui_four_hud(mode):
    """실제 Ursina 화면으로 4인 판의 HP 카드, 팀 색, 아군 이름표를 확인한다 (별도 프로세스)."""
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_four_hud.py"), mode]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=root)
    assert result.returncode == 0 and result.stdout.strip().endswith("OK"), result.stdout[-2000:] + result.stderr[-2000:]


def test_cone_velocities_point_along_direction():
    """도탄 불꽃은 튕겨 나간 쪽으로 쏟아진다: 모든 조각이 그 방향 성분을 갖고, seed가 같으면 같다."""
    from client import effects
    d = (0.0, 0.6, 0.8)
    vs = effects.cone_velocities(7, d, 20, 10.0, spread=0.5)
    assert len(vs) == 20
    assert all(v[0] * d[0] + v[1] * d[1] + v[2] * d[2] > 0 for v in vs)
    assert all(5.4 <= math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) <= 11.1 for v in vs)
    assert vs == effects.cone_velocities(7, d, 20, 10.0, spread=0.5)
    # 방향이 0벡터여도 멈추지 않고 위쪽으로 본다
    assert all(v[1] > 0 for v in effects.cone_velocities(1, (0, 0, 0), 8, 5.0, spread=0.3))


def test_reflect_mirrors_direction_on_face():
    """면에서 튕긴 방향: 수직으로 맞으면 되돌아가고, 비스듬히 맞으면 면을 따라 미끄러진다."""
    from client import effects
    assert effects.reflect((0, -1, 0), (0, 1, 0)) == pytest.approx((0, 1, 0))
    assert effects.reflect((1, -1, 0), (0, 2, 0)) == pytest.approx((1, 1, 0))
    assert effects.reflect((1, 0, 0), (0, 0, 0)) == pytest.approx((-1, 0, 0))


def test_part_names_and_labels():
    """부위 이름: 다른 표기도 같은 부위로 맞추고, 한글 이름을 돌려준다."""
    assert scene.PARTS == ("track_l", "track_r", "barrel", "turret")
    assert scene.part_name("LEFT_TRACK") == "track_l" and scene.part_name("gun") == "barrel"
    assert scene.part_name("track_r") == "track_r" and scene.part_name("무엇") == "무엇"
    assert scene.part_label("right_track") == "오른쪽 궤도" and scene.part_label("turret") == "포탑"
    assert scene.part_label("모름") == "모름"
    assert scene.part_label("tracks") == "궤도"


def test_arrow_keys_turn_barrel():
    """방향키 (S-041): 왼쪽 화살표는 포탑을 왼쪽(+)으로, 위 화살표는 포신을 위로. 범위는 호스트와 같게 자른다."""
    from core import trajectory

    assert app.turret_axes({"left arrow": 1}) == (1.0, 0.0)
    assert app.turret_axes({"right arrow": 1, "up arrow": 1}) == (-1.0, 1.0)
    assert app.turret_axes({"down arrow": 1, "up arrow": 1}) == (0.0, 0.0)
    t, e = app.next_turret(0.0, 0.0, 1.0, 1.0, 0.5)
    assert t == pytest.approx(app.TURRET_SPEED * 0.5) and e == pytest.approx(app.ELEV_SPEED * 0.5)
    t, e = app.next_turret(179.0, trajectory.ELEV_MAX, 1.0, 1.0, 0.1)
    assert -180.0 <= t < -170.0 and e == trajectory.ELEV_MAX


def test_barrel_text():
    """연료 패널의 포신 방향 글."""
    assert hud.barrel_text(0.0, 0.0) == "포신 정면 수평"
    assert hud.barrel_text(30.4, 12.0) == "포신 왼쪽 30° 위 12°"
    assert hud.barrel_text(-45.0, -5.0) == "포신 오른쪽 45° 아래 5°"
    assert hud.fuel_line(9.5, 15, (0, 0, 0), 0, 10.0, 0.0).endswith("방향 0° · 포신 왼쪽 10° 수평")


def test_raw_key_char_us_layout():
    """B-014: 키 단추 이름을 미국식 배열 글자로. Ctrl, Alt 조합과 글자 아닌 키는 None."""
    assert input_panel.raw_key_char("t", False) == "t"
    assert input_panel.raw_key_char("8", True) == "*"
    assert input_panel.raw_key_char("9", True) == "(" and input_panel.raw_key_char("0", True) == ")"
    assert input_panel.raw_key_char("=", True) == "+" and input_panel.raw_key_char(",", True) == "<"
    assert input_panel.raw_key_char("space", False) == " "
    assert input_panel.raw_key_char("a", False, control=True) is None
    assert input_panel.raw_key_char("left arrow", False) is None
    assert input_panel.raw_key_char("enter", False) is None


def test_missing_chars_only_fills_lost_keystrokes():
    """B-014: 글자 이벤트가 온 글자는 그대로 두고, 안 온 글자만 대신 넣는다."""
    assert input_panel.missing_chars(["t"], ["t"]) == []
    assert input_panel.missing_chars(["t", "*"], []) == ["t", "*"]
    assert input_panel.missing_chars(["2", "2"], ["2"]) == ["2"]
    assert input_panel.missing_chars([], ["x"]) == []


def test_delete_forward_removes_char_right_of_cursor():
    """B-020: Del은 커서 오른쪽 글자를 지우고, 커서 위치는 그대로다."""
    assert input_panel.delete_forward("sin(t)", 0, 0) == "in(t)"
    assert input_panel.delete_forward("sin(t)", 3, 0) == "sint)"
    assert input_panel.delete_forward("sin(t)", 6, 0) == "sin(t)"     # 맨 끝: 그대로
    assert input_panel.delete_forward("", 0, 0) == ""
    assert input_panel.delete_forward("ab\ncd", 2, 0) == "abcd"      # 줄 끝: 다음 줄을 끌어올림
    assert set(input_panel.DELETE_KEYS) == {"delete", "delete hold"}


# ---------------------------------------------------------------------------
# 수식 결과 깜빡임 (B-026)
# ---------------------------------------------------------------------------


def test_canon_display_holds_last_value_while_error():
    """식이 맞으면 그 정규화 식, 오류가 나면 마지막으로 맞았던 식을 흐리게 붙잡는다."""
    ok = input_panel.ComponentResult(4, "5*cos(t)", [])
    typing = input_panel.ComponentResult(0, "", [FormulaError("x", "syntax", "문법", 3)])
    assert input_panel.canon_display(ok, "") == ("= 5*cos(t)", False)
    assert input_panel.canon_display(typing, "5*cos(t)") == ("= 5*cos(t)", True)
    assert input_panel.canon_display(typing, "") == ("", False)


def test_set_text_if_changed_skips_same_text():
    """같은 글이면 text를 다시 넣지 않는다 (Ursina Text는 넣을 때마다 글자를 새로 만든다)."""
    class Fake:
        def __init__(self):
            self._t, self.sets = "", 0

        @property
        def text(self):
            return self._t

        @text.setter
        def text(self, v):
            self._t, self.sets = v, self.sets + 1

    t = Fake()
    input_panel.set_text_if_changed(t, "= t")
    input_panel.set_text_if_changed(t, "= t")
    assert t.sets == 1
    input_panel.set_text_if_changed(t, "= 2*t")
    assert t.sets == 2 and t.text == "= 2*t"


class _FakeUser32:
    """winime.is_foreground 테스트용 가짜 user32 (B-030). 창 번호로 맨 앞 창과 부모 관계를 흉내 낸다."""

    def __init__(self, front, parents=None):
        self.front = front
        self.parents = parents or {}

    def GetForegroundWindow(self):
        return self.front

    def GetAncestor(self, hwnd, flag):
        return self.parents.get(hwnd, hwnd)


def test_is_foreground_compares_root_windows():
    """맨 앞 창이 게임 창(또는 그 자식)이면 True, 다른 프로그램이면 False, 판단 못 하면 None (B-030)."""
    from client import winime
    assert winime.is_foreground(100, _FakeUser32(100)) is True
    assert winime.is_foreground(100, _FakeUser32(200)) is False
    assert winime.is_foreground(100, _FakeUser32(101, {101: 100})) is True   # 게임 창의 자식이 앞
    assert winime.is_foreground(100, _FakeUser32(0)) is False                # 맨 앞 창 없음
    assert winime.is_foreground(0, _FakeUser32(100)) is None                 # 창 핸들 없음
    if os.name != "nt":
        assert winime.is_foreground(100) is None                             # Windows가 아니면 판단 안 함
