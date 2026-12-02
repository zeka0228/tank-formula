"""시연 게임 (S-078) 검증: 대본을 실제 규칙과 시뮬레이터로 처음부터 끝까지 굴려 본다.

- 내 식 다섯 개가 각각 그 레벨 함수만 쓰고, 대본대로 움직인 뒤의 자리에서 상대에 명중한다.
- AI는 라운드 2, 4에만 나를 맞히고, 라운드 4의 명중은 포신을 부순다. 그때 수리 키트가 남아 있어 고칠 수 있다.
- 다섯 번째 식(레벨 5)에서 AI가 격파되고 나는 이긴다.
- 대본 동안 사람의 이동과 포탑 입력은 무시되고, 대본 이동이 끝나기 전 발사도 무시된다.
"""

from __future__ import annotations

from dataclasses import replace

from core import armor, demo, formula, levels
from core.protocol import Drive, Fire, Repair, ShotFired, Turret
from session import DemoSession


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make():
    clock = Clock()
    s = DemoSession("나", clock=clock, threaded=False)
    shots: list[ShotFired] = []
    s.on_event(lambda ev: shots.append(ev) if isinstance(ev, ShotFired) else None)
    return s, clock, shots


def run_until(s, clock, cond, limit=120.0):
    """cond()가 참이 될 때까지 0.05초씩 시간을 흘린다."""
    end = clock.t + limit
    while not cond():
        assert clock.t < end, "시간 안에 조건이 안 됨"
        clock.t += 0.05
        s.tick()


def test_each_formula_uses_only_its_level():
    cap = levels.get_level(demo.LEVEL).cost_cap
    for k, ts in enumerate(demo.SCRIPT.me, start=1):
        lv = replace(levels.get_level(k), cost_cap=cap)
        c = formula.compile_shot(ts.shot, lv)
        assert not isinstance(c, list), (k, c)
        if k > 1:
            # 한 레벨 아래에서는 안 된다 (그 레벨에서 새로 열린 것을 쓴다)
            below = formula.compile_shot(ts.shot, replace(levels.get_level(k - 1), cost_cap=cap))
            assert isinstance(below, list), k


def test_full_demo_plays_as_scripted():
    s, clock, shots = make()
    assert s.state.turn_player == demo.BOT_ID          # AI가 먼저
    s.start()
    my_hp = s.state.tank(demo.HUMAN_ID).hp
    for k in range(1, demo.ROUNDS + 1):
        # AI 차례
        n = len(shots)
        run_until(s, clock, lambda: len(shots) > n)
        ai_shot = shots[-1]
        assert ai_shot.shooter == demo.BOT_ID
        hit_me = any(d.id == demo.HUMAN_ID for d in ai_shot.damages)
        assert hit_me == (k in demo.HIT_ROUNDS), (k, ai_shot.impact)
        if k == demo.REPAIR_ROUND:
            assert ai_shot.armor is not None and ai_shot.armor.module == "barrel"
        # 내 차례: 대본 이동이 끝나면 예시 식이 뜬다
        run_until(s, clock, lambda: s.state.turn_player == demo.HUMAN_ID and s.state.phase == "aim")
        assert s.demo_hint() is None                    # 아직 움직이는 중
        # 움직이는 동안 사람의 입력은 무시된다
        before = s.state.tank(demo.HUMAN_ID)
        s.send(Drive(demo.HUMAN_ID, 1.0, 0.0, 0.1, 999))
        s.send(Turret(demo.HUMAN_ID, 30.0, 20.0))
        s.send(Fire(demo.HUMAN_ID, demo.SCRIPT.me[k - 1].shot, s.state.turn_no))
        assert s.state.phase == "aim" and s.state.tank(demo.HUMAN_ID).turret == before.turret
        run_until(s, clock, lambda: s.demo_hint() is not None)
        hint = s.demo_hint()
        assert hint["x"] == demo.SCRIPT.me[k - 1].shot.x
        if k == demo.REPAIR_ROUND:
            assert "barrel" in s.state.effects
            assert s.state.repair_kits[demo.HUMAN_ID] >= 1
            s.send(Repair(demo.HUMAN_ID))
            assert not s.state.effects and not s.state.modules[demo.HUMAN_ID]
        texts = {c: hint.get(c) or "0" for c in "xyz"}
        n = len(shots)
        s.send(Fire(demo.HUMAN_ID, type(demo.SCRIPT.me[0].shot)(texts["x"], texts["y"], texts["z"]), s.state.turn_no))
        assert len(shots) == n + 1, f"라운드 {k} 발사가 거부됨"
        mine = shots[-1]
        assert mine.impact.kind == "tank" and mine.impact.tank_id == demo.BOT_ID, (k, mine.impact)
        assert not (mine.armor and mine.armor.ricochet)
        if k < demo.ROUNDS:
            assert s.state.tank(demo.BOT_ID).hp > 0, f"라운드 {k}에 너무 일찍 격파"
        run_until(s, clock, lambda: s.state.phase != "flying")
    assert s.state.phase == "over" and s.state.winner == demo.HUMAN_ID
    assert s.state.tank(demo.HUMAN_ID).hp < my_hp                   # 두 번 맞았다
    assert armor.REPAIR_KITS >= 1


def test_hint_only_on_my_turn_and_ai_moves_by_script():
    s, clock, shots = make()
    s.start()
    start = s.state.tank(demo.BOT_ID).pos
    assert s.demo_hint() is None
    run_until(s, clock, lambda: len(shots) > 0)
    moved = s.state.tank(demo.BOT_ID).pos
    assert abs(moved[0] - start[0]) + abs(moved[2] - start[2]) > 3.0    # 4 m쯤 움직였다
    assert s.demo_hint() is None


def test_gui_demo():
    """실제 Ursina 창에서 개발자 홈 → 시연 게임 → 다섯 라운드 (Tab 채우기, 라운드 4 수리) → 결과 창 (tests/gui_demo.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    import pytest

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_demo.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=380, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
