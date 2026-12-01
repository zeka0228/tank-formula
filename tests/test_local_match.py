"""로컬 2인 대전 통합 테스트 (에이전트 C, 통합).

가짜 구현 없이 실제 수식(A), 지형과 궤적(B), 규칙과 LocalSession(C)으로 한 판을 끝까지 진행한다.
- test_real_match_*: 화면 없이 Command만으로 완주 (어디서나 실행)
- test_gui_local_match: 실제 Ursina 화면(GameClient, D)으로 완주. 별도 프로세스에서 실행하고,
  Linux에서는 xvfb-run이 있을 때, 다른 OS에서는 환경 변수 TANK_GUI_TEST=1일 때만 돈다.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import main as entry
from core import formula, levels, trajectory
from core.protocol import Aim, Fire, FlightDone, MatchOver, ShotFired, ShotRejected
from core.types import ShotSpec

# 정해진 식으로 판을 끝까지 치는 테스트라 공중 장애물(17)을 끈다 (conftest.no_obstacles, S-050)
pytestmark = pytest.mark.usefixtures("no_obstacles")

ROOT = Path(__file__).resolve().parent.parent


def fixed_session(seed: int, level_id: int, clock: list[float]):
    """시계를 테스트가 움직이는 LocalSession (make_local_session과 같은 경로로 만든다)."""
    session = entry.make_local_session(seed, level_id)
    session._clock = lambda: clock[0]
    return session


def aim_at(session, shooter: int, target: int) -> tuple[float, float]:
    """shooter를 target 쪽으로 돌리고 (포신 끝에서 target 충돌 구 중심까지 수평 거리, 높이 차)를 돌려준다."""
    st = session.state
    me, other = st.tank(shooter), st.tank(target)
    yaw = math.degrees(math.atan2(other.pos[2] - me.pos[2], other.pos[0] - me.pos[0]))
    session.send(Aim(shooter, yaw))
    m = trajectory.muzzle_position(session.state.tank(shooter))
    dist = math.hypot(other.pos[0] - m[0], other.pos[2] - m[2])
    return dist, other.pos[1] + trajectory.TANK_CENTER_Y - m[1]


def lob(dist: float, dy: float) -> ShotSpec:
    """t = 2에 목표에 닿는 레벨 2 포물선. 계수는 정수 (소수는 비용이 크다)."""
    return ShotSpec(f"{round(dist / 2)}*t", f"{round(dy / 2 + 10)}*t-5*t**2")


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_real_match_level2_to_the_end(seed):
    """레벨 2: A는 포물선으로 B를 맞히고, B는 하늘로 쏜다. A가 이겨야 한다."""
    clock = [0.0]
    session = fixed_session(seed, 2, clock)
    events = []
    session.on_event(events.append)
    session.start()
    for _ in range(10):
        st = session.state
        if st.phase == "over":
            break
        clock[0] += 1
        if st.turn_player == 0:
            shot = lob(*aim_at(session, 0, 1))
        else:
            shot = ShotSpec("0", "10*t")
        session.send(Fire(st.turn_player, shot, st.turn_no))
        fired = events[-1]
        assert isinstance(fired, ShotFired), fired
        clock[0] += fired.impact.t
        session.send(FlightDone(st.turn_player, st.turn_no))
    assert session.state.phase == "over" and session.state.winner == 0
    assert events[-1] == MatchOver(0, 0, (1, 2))   # S-032: 이긴 팀(개인전은 탱크 id)과 순위
    hits = [e for e in events if isinstance(e, ShotFired) and e.shooter == 0]
    assert all(e.impact.kind == "tank" and e.impact.tank_id == 1 for e in hits)


def test_real_formula_rejection_and_cost():
    """실제 수식 검사: 레벨 1에서 비용 초과와 허용되지 않은 거듭제곱은 shot_rejected, 차례는 그대로."""
    session = fixed_session(42, 1, [0.0])
    events = []
    session.on_event(events.append)
    session.start()
    session.send(Fire(0, ShotSpec("28.86*t", "-0.38*t"), 1), now=1)   # 소수 계수 → 비용 초과
    assert isinstance(events[-1], ShotRejected)
    assert events[-1].errors[0].code == "cost_over"
    session.send(Fire(0, ShotSpec("20*t", "5*t**2"), 1), now=2)        # 레벨 1은 차수 1
    assert isinstance(events[-1], ShotRejected)
    assert session.state.phase == "aim" and session.state.turn_player == 0
    # 05 명세의 예는 레벨 1에서 그대로 발사된다
    session.send(Fire(0, ShotSpec("20*t", "5*t"), 1), now=3)
    assert isinstance(events[-1], ShotFired) and events[-1].cost <= levels.get_level(1).cost_cap


def test_client_replay_matches_rules():
    """클라이언트가 재생용으로 다시 계산한 궤적의 끝이 규칙(호스트)의 착탄 지점과 같다 (같은 PC)."""
    from dataclasses import replace

    from core.terrain import Terrain
    session = fixed_session(42, 2, [0.0])
    events = []
    session.on_event(events.append)
    session.start()
    before = session.state.tanks
    session.send(Fire(0, lob(*aim_at(session, 0, 1)), 1))
    ev = events[-1]
    assert isinstance(ev, ShotFired)
    level = levels.get_level(2)
    compiled = formula.compile_shot(ev.shot, level)
    # 발사 직전 상태 (aim으로 바뀐 A의 yaw 포함, 피해 반영 전)
    tanks_before = [replace(before[0], yaw=ev.yaw), before[1]]
    result = trajectory.simulate_shot(compiled, ev.muzzle, ev.yaw, Terrain.for_level(42, 2), tanks_before, 0)
    assert result.impact == ev.impact


def _gui_command() -> list[str] | None:
    """GUI 테스트를 돌릴 명령. 돌릴 수 없는 환경이면 None."""
    script = [sys.executable, "-X", "utf8", "-I", str(ROOT / "tests" / "gui_local_match.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        return script
    if sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        return ["xvfb-run", "-a", "-s", "-screen 0 1280x720x24", *script]
    return None


def test_gui_local_match():
    """실제 Ursina 화면으로 main.py local과 같은 경로의 한 판을 완주한다."""
    pytest.importorskip("ursina")
    cmd = _gui_command()
    if cmd is None:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=240, cwd=ROOT)
    tail = proc.stdout.strip().splitlines()[-3:]
    assert proc.returncode == 0 and tail and tail[-1] == "OK winner=0", (tail, proc.stderr[-2000:])
