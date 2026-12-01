"""슬라이더 연습장 계산 (client/lab_model.py, S-047)과 결과 창 순위표 (menu_model.rank_rows, S-048)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from client import lab_model as lm
from client import menu_model as mm
from core import formula
from core.levels import get_level
from core.protocol import Damage


# ---------------------------------------------------------------------------
# 슬라이더 연습장
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lab", lm.LABS, ids=lambda lab: f"lv{lab.level}")
def test_every_slider_corner_passes_that_level(lab):
    """슬라이더를 어디에 두어도(양 끝과 처음 값) 그 레벨 검사기를 통과한다 (비용 한도만 뺌)."""
    level = get_level(lab.level)
    corners = [lm.defaults(lab)]
    for p in lab.params:
        for v in (p.lo, p.hi):
            corners.append({**lm.defaults(lab), p.key: v})
    for vals in corners:
        spec = lm.fill(lab, vals)
        for comp in ("x", "y", "z"):
            _, _, errors = formula.check_component(getattr(spec, comp), comp, level)
            assert not errors, (lab.level, vals, comp, getattr(spec, comp), errors)


@pytest.mark.parametrize("lab", lm.LABS, ids=lambda lab: f"lv{lab.level}")
def test_defaults_are_usable_in_a_real_match(lab):
    """처음 값 식은 대전 비용 한도 안이라 연습장에서 본 식을 그대로 대전에 쓸 수 있다."""
    shot = lm.shoot(lab.level, lm.fill(lab, lm.defaults(lab)))
    assert shot.ok and shot.cost <= shot.cap, (shot.cost, shot.cap)
    assert shot.points and shot.land is not None


def test_level1_and_level3_defaults_hit_the_target():
    """처음 들어왔을 때 맞는 모습부터 보이도록 레벨 1, 3 처음 값은 과녁을 맞힌다."""
    for level in (1, 3):
        lab = lm.lab_for(level)
        shot = lm.shoot(level, lm.fill(lab, lm.defaults(lab)))
        assert shot.hit, lm.result_line(shot, lm.TARGET_DEFAULT)
        assert lm.result_line(shot, lm.TARGET_DEFAULT).startswith("과녁 명중")


def test_snap_and_num():
    p = lm.Param("a", 0.5, 3, 0.1, 1, "")
    assert lm.snap(p, 1.234) == 1.2
    assert lm.snap(p, -9) == 0.5 and lm.snap(p, 99) == 3
    assert lm.num(20) == "20" and lm.num(12.5) == "12.5" and lm.num(-3) == "(-3)" and lm.num(0.30000004) == "0.3"


def test_fill_puts_numbers_into_template():
    lab = lm.lab_for(2)
    spec = lm.fill(lab, {"a": 18, "b": 12.5, "c": 4})
    assert (spec.x, spec.y, spec.z) == ("18*t", "12.5*t - 4*t**2", "0")
    assert lm.template_lines(lab) == ["x = a*t", "y = b*t - c*t**2"]
    # 음수는 괄호로 감싸 'b*t - (-3)*t**2'처럼 계산이 바뀌지 않게
    assert lm.fill(lab, {"c": -3}).y == "15*t - (-3)*t**2"


def test_scale_overlay_changes_only_one_coefficient():
    lab = lm.lab_for(2)
    vals = lm.defaults(lab)
    half = lm.scaled(vals, "c", 0.5)
    assert half["c"] == vals["c"] / 2 and half["a"] == vals["a"] and half["b"] == vals["b"]
    # 중력 c를 반으로 하면 더 멀리, 2배로 하면 더 가까이 떨어진다
    land = {f: lm.shoot(2, lm.fill(lab, lm.scaled(vals, "c", f))).land[0] for f in (0.5, 1.0, 2.0)}
    assert land[0.5] > land[1.0] > land[2.0]


def test_cost_cap_is_off_but_reported():
    """연습장은 비용 한도를 넘어도 쏘고, 대전 한도를 넘었다고 알린다."""
    lab = lm.lab_for(1)
    spec = lm.fill(lab, {"a": 37.5, "b": 3.25})          # 소수 자릿수가 많아 비싸다
    shot = lm.shoot(1, spec)
    assert shot.ok and shot.cost > shot.cap
    assert "넘음" in lm.cost_line(shot)


def test_bad_formula_reports_error_instead_of_crashing():
    from core.types import ShotSpec
    shot = lm.shoot(1, ShotSpec("20*t", "sin(t)"))       # sin은 레벨 3부터
    assert not shot.ok and shot.points == [] and "y" in shot.error
    assert lm.result_line(shot, 50).startswith("쏠 수 없음")
    assert lm.cost_line(shot) == ""


def test_side_axis_positive_is_right():
    """식의 z가 +면 위에서 본 그림에서 + (오른쪽)으로 휜다 (월드 좌표 방향과 헷갈리지 않게)."""
    lab = lm.lab_for(4)
    right = lm.shoot(4, lm.fill(lab, {"c": 8}))
    left = lm.shoot(4, lm.fill(lab, {"c": -8}))
    assert right.land[2] > 1 and left.land[2] < -1
    assert "오른쪽" in lm.result_line(right, 50) and "왼쪽" in lm.result_line(left, 50)


def test_bounds_cover_all_traces():
    lab = lm.lab_for(2)
    shots = [lm.shoot(2, lm.fill(lab, lm.scaled(lm.defaults(lab), "c", f))) for f in (0.5, 1, 2)]
    b = lm.bounds(shots, 50)
    for s in shots:
        for p in s.points:
            assert b.fwd[0] <= p[0] <= b.fwd[1] + 1e-9
            assert p[1] <= b.up[1] and abs(p[2]) <= b.side
    assert b.up[0] == 0.0          # 땅에 살짝 꽂힌 끝점 때문에 축이 아래로 늘지 않는다


# ---------------------------------------------------------------------------
# 결과 창 순위표
# ---------------------------------------------------------------------------


def test_shot_stats_counts_only_enemy_damage():
    st = mm.ShotStats()
    st.add(0, [Damage(1, 30, 70)])
    st.add(0, [Damage(0, 10, 90), Damage(2, 5, 95)], teams=(0, 1, 0, 1))   # 자기 자신, 아군 피해는 빼면 0
    st.add(1, [])
    st.add(2, [Damage(1, 20, 50), Damage(3, 25, 75)], teams=(0, 1, 0, 1))
    assert st.shots == {0: 2, 1: 1, 2: 1}
    assert st.hits == {0: 1, 2: 1}
    assert st.damage == {0: 30, 2: 45}


def test_rank_rows_ffa_order_ties_and_me():
    st = mm.ShotStats()
    st.add(2, [Damage(3, 60, 0)])
    st.add(1, [Damage(3, 40, 0)])
    rows = mm.rank_rows(["cat", "dog", "fox", "owl"], (2, 2, 1, 4), [0, 30, 50, 0], st, my_id=1)
    assert [r.id for r in rows] == [2, 1, 0, 3]                  # 같은 2등이면 준 피해가 큰 쪽이 위
    assert [r.place_text for r in rows] == ["1등", "공동 2등", "공동 2등", "4등"]
    assert rows[1].me and not rows[0].me
    assert mm.rank_cells(rows[1]) == ("공동 2등", "dog (나)", "30", "40", "1 / 1")
    assert mm.rank_cells(rows[3])[2] == "격파"


def test_rank_rows_team_names_and_no_tie_word():
    rows = mm.rank_rows(["cat", "dog", "fox", "owl"], (1, 2, 1, 2), [50, 0, 20, 0], mm.ShotStats(),
                        teams=(0, 1, 0, 1))
    assert [r.name for r in rows] == ["A팀 · cat", "A팀 · fox", "B팀 · dog", "B팀 · owl"]
    assert [r.place_text for r in rows] == ["1등", "1등", "2등", "2등"]


def test_rank_rows_without_places_falls_back_to_hp():
    """예전 호스트가 places를 보내지 않으면 남은 HP로 순위를 매긴다."""
    rows = mm.rank_rows(["a", "b", "c"], (), [10, 80, 10], mm.ShotStats())
    assert [(r.id, r.place) for r in rows] == [(1, 1), (0, 2), (2, 2)]


# ---------------------------------------------------------------------------
# 실제 화면 (별도 프로세스)
# ---------------------------------------------------------------------------


def test_gui_lab():
    """실제 Ursina 창에서 도감 → 슬라이더 연습장, 마우스로 슬라이더 끌기 (tests/gui_lab.py)."""
    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_lab.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=240, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
