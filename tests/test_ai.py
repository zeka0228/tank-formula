"""AI 대전 봇 테스트 (18 AI 대전).

- core.ai: 식 틀이 레벨 권한과 비용 한도를 지키는지, 계획이 같은 씨앗이면 같은지, 난이도 순서대로 잘 맞히는지
- session.AiSession: 시계를 테스트가 움직여 봇이 제한 시간 안에 스스로 쏘는지, 봇 몫의 Command를 사람이 못 보내는지,
  사람과 봇이 번갈아 한 판을 끝까지 치는지
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from core import ai, formula, levels, rules
from core.protocol import Fire, FlightDone, MatchOver, Ready, ShotFired, Turret
from core.types import ShotSpec
from session import AiSession


def bot_turn_state(seed: int, level_id: int) -> tuple[rules.GameState, int]:
    """두 사람이 ready를 보낸 직후의 상태와 지금 차례 탱크 id."""
    st, _ = rules.new_match(seed, level_id, ["P", "B"])
    for pid in (0, 1):
        st, _ = rules.apply(st, Ready(pid), 0.0)
    return st, st.turn_player


def fire_plan(st: rules.GameState, me: int, plan: ai.BotPlan) -> ShotFired | None:
    """계획대로 Command를 넣고 쏜 결과 (ShotFired, 거부면 None)."""
    for cmd in plan.commands:
        st, _ = rules.apply(st, cmd, 1.0)
    st, _ = rules.apply(st, Turret(me, plan.turret, plan.elev), 1.0)
    st, events = rules.apply(st, Fire(me, plan.shot, st.turn_no), 1.0)
    return next((e for e in events if isinstance(e, ShotFired)), None)


# ---------------------------------------------------------------------------
# 식 틀
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("level_id", [1, 2, 3, 4, 5])
def test_templates_pass_their_level(level_id):
    """레벨 L에서 봇이 고려하는 모든 식 틀이 그 레벨 권한과 비용 한도를 통과한다 (사람과 같은 검사)."""
    spec = levels.get_level(level_id)
    for key in ai.DIFFICULTIES:
        tpls = ai.templates_for(level_id, ai.skill_of(key))
        assert tpls, (level_id, key)
        for tpl in tpls:
            assert tpl.level <= level_id
            c = formula.compile_shot(tpl.spec, spec)
            assert not isinstance(c, list), (level_id, key, tpl, c)


def test_templates_by_difficulty():
    """쉬움은 레벨 2까지의 포물선, 보통은 레벨 3까지 z 없는 식, 어려움은 그 레벨의 모든 식 (옆으로 휘는 식 포함)."""
    easy = ai.templates_for(5, ai.skill_of("easy"))
    normal = ai.templates_for(5, ai.skill_of("normal"))
    hard = ai.templates_for(5, ai.skill_of("hard"))
    assert easy and all(t.level == 2 and t.spec.z == "0" for t in easy)
    assert all(t.side == 0 and t.spec.z == "0" for t in normal)
    assert any(t.side != 0 for t in hard) and len(hard) > len(normal) > len(easy)
    # 레벨 1은 누구나 직선뿐 (t의 1차식)
    for key in ai.DIFFICULTIES:
        assert [t.name for t in ai.templates_for(1, ai.skill_of(key))] == ["직선"]


def test_barrel_damage_lowers_cap_and_bot_still_fires():
    """포신 파손으로 한도가 줄면 비싼 식은 빠지고, 남은 식(없으면 마지막 수단 직선)으로 쏜다."""
    st, me = bot_turn_state(3, 4)
    st = replace(st, effects=("barrel",))
    cap = ai.cost_cap(st, me)
    assert cap == levels.get_level(4).cost_cap * 3 // 4
    choices = ai.compiled_templates(4, ai.skill_of("hard"), cap)
    assert choices and all(c.cost <= cap for _, c in choices)
    assert ai.compiled_templates(1, ai.skill_of("hard"), 4)[0][0].name == "직선"


def test_unknown_difficulty():
    with pytest.raises(ValueError):
        ai.skill_of("impossible")


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------


def test_plan_is_deterministic():
    """같은 상태와 같은 난수 씨앗이면 같은 계획 (호스트 없이도 다시 볼 수 있게)."""
    st, me = bot_turn_state(5, 2)
    a = ai.plan_turn(st, me, "normal", random.Random(1), 1.0)
    b = ai.plan_turn(st, me, "normal", random.Random(1), 1.0)
    assert a == b


@pytest.mark.parametrize("level_id", [1, 3, 5])
def test_plan_fires_legal_shot(level_id):
    """계획대로 보낸 Command가 모두 받아들여지고 발사가 거부되지 않는다 (규칙을 건너뛰지 않음)."""
    for diff in ai.DIFFICULTIES:
        st, me = bot_turn_state(11, level_id)
        plan = ai.plan_turn(st, me, diff, random.Random(0), 1.0)
        assert plan.target != me
        fired = fire_plan(st, me, plan)
        assert fired is not None, (level_id, diff, plan)
        assert fired.cost <= levels.get_level(level_id).cost_cap


def test_hard_aims_before_noise():
    """어려움은 손 떨림 전 조준이 대부분 맞는다 (예상 빗나감 0)."""
    zero = 0
    for seed in range(6):
        st, me = bot_turn_state(seed, 2)
        plan = ai.plan_turn(st, me, "hard", random.Random(seed), 1.0)
        zero += plan.miss == 0.0
    assert zero >= 4, zero


def test_difficulty_order_in_damage():
    """같은 판들에서 준 피해 합: 어려움 >= 보통 >= 쉬움 (난이도가 실제로 다름)."""
    total = {}
    for diff in ai.DIFFICULTIES:
        dealt = 0
        for seed in range(8):
            st, me = bot_turn_state(seed, 1)
            fired = fire_plan(st, me, ai.plan_turn(st, me, diff, random.Random(seed), 1.0))
            dealt += sum(d.amount for d in fired.damages if d.id != me)
        total[diff] = dealt
    assert total["hard"] >= total["normal"] >= total["easy"], total
    assert total["hard"] > total["easy"], total


def test_repair_when_tracks_broken():
    """보통 이상은 궤도가 부서져 연료가 0이면 수리부터 한다. 쉬움은 고치지 않는다."""
    st, me = bot_turn_state(7, 3)
    mods = [()] * len(st.tanks)
    mods[me] = ("tracks",)
    tanks = list(st.tanks)
    tanks[me] = replace(tanks[me], fuel=0.0)
    st = replace(st, modules=tuple(mods), effects=("tracks",), tanks=tuple(tanks))
    plan = ai.plan_turn(st, me, "normal", random.Random(0), 1.0)
    assert plan.commands and type(plan.commands[0]).__name__ == "Repair"
    easy = ai.plan_turn(st, me, "easy", random.Random(0), 1.0)
    assert not any(type(c).__name__ == "Repair" for c in easy.commands)


def test_drive_to_stops_when_out_of_fuel():
    """drive_to는 연료만큼만 가고, 보낸 Drive는 모두 rules가 받아들인 것이다."""
    st, me = bot_turn_state(9, 2)
    s2, cmds = ai.drive_to(st, me, 0.0, 100.0, 1.0)
    assert s2.tank(me).fuel <= 0.05 or len(cmds) > 1
    moved = sum(1 for c in cmds if type(c).__name__ == "Drive")
    assert moved * rules.MOVE_SPEED * rules.MAX_DRIVE_DT <= rules.FUEL_PER_TURN + 1e-6


# ---------------------------------------------------------------------------
# AiSession
# ---------------------------------------------------------------------------


def make_session(seed: int, level_id: int, difficulty: str, clock: list[float]) -> AiSession:
    return AiSession(seed, level_id, difficulty, "나", clock=lambda: clock[0], threaded=False)


def test_session_names_and_ids():
    clock = [0.0]
    s = make_session(1, 1, "hard", clock)
    assert [t.name for t in s.state.tanks] == ["나", "AI 어려움"]   # 이름을 넘기면 그대로
    assert s.is_ai and AiSession.HUMAN_ID == 0 and AiSession.BOT_ID == 1


def test_human_cannot_send_bot_commands():
    """사람 쪽 화면이 봇 탱크의 Command를 보내도 무시한다 (flight_done만 예외)."""
    clock = [0.0]
    s = make_session(2, 1, "easy", clock)
    s.start(0.0)
    before = s.state
    s.send(Turret(AiSession.BOT_ID, 30.0, 10.0), 0.0)
    assert s.state is before


def run_match(seed: int, level_id: int, difficulty: str, max_turns: int = 40) -> AiSession:
    """사람 쪽은 늘 하늘로 쏘고(피해 없음), 봇은 스스로 움직인다. 시계를 0.05초씩 움직이며 판을 끝까지."""
    clock = [0.0]
    s = make_session(seed, level_id, difficulty, clock)
    events = []
    s.on_event(events.append)
    s.start(0.0)
    bot_shots = 0
    while s.state.phase != "over" and s.state.turn_no <= max_turns:
        st = s.state
        if st.phase == "aim" and st.turn_player == AiSession.HUMAN_ID:
            s.send(Fire(AiSession.HUMAN_ID, ShotSpec("0", "10*t"), st.turn_no), clock[0])   # 하늘로 (피해 없음)
        elif st.phase == "flying":
            s.send(FlightDone(AiSession.HUMAN_ID, st.turn_no), clock[0])
        clock[0] += 0.05
        s.tick(clock[0])
        n = sum(1 for e in events if isinstance(e, ShotFired) and e.shooter == AiSession.BOT_ID)
        if n > bot_shots:
            bot_shots = n
            # 봇은 생각하는 시간이 지난 뒤, 제한 시간(60초)보다 훨씬 빨리 쏜다
            assert clock[0] < 60.0 * st.turn_no
    s.bot_shots = bot_shots
    s.events = events
    return s


@pytest.mark.parametrize("difficulty", ["easy", "hard"])
def test_bot_fires_by_itself(difficulty):
    """봇 차례가 오면 사람이 아무것도 하지 않아도 봇이 쏜다 (시간 초과로 넘기지 않는다)."""
    s = run_match(4, 2, difficulty, max_turns=6)
    assert s.bot_shots >= 2
    for e in s.events:
        if isinstance(e, ShotFired) and e.shooter == AiSession.BOT_ID:
            assert e.impact.kind != "fizzle"


def test_hard_bot_wins_against_bad_shooter():
    """어려움 봇은 아무 데나 쏘는 사람을 이긴다 (판이 MatchOver로 끝남)."""
    s = run_match(6, 1, "hard")
    over = [e for e in s.events if isinstance(e, MatchOver)]
    assert over and over[0].winner == AiSession.BOT_ID, (s.state.tanks, s.bot_shots)


def test_gui_ai_match():
    """실제 Ursina 창에서 홈 → AI 대전 화면(잠긴 레벨) → 한 판 → 결과 창 (tests/gui_ai_match.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_ai_match.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=280, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
