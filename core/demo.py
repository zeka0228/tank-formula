"""시연 게임 (S-078): 발표에서 레벨 1~5 함수를 차례로 보여 주는 고정 대본 AI 대전.

개발자 계정의 홈 화면 '시연 게임' 버튼으로만 들어간다. 판은 AI 대전(18)과 같은 규칙(rules.apply)으로 돌지만
지형, 시작 위치, 두 탱크의 움직임, AI의 사격이 모두 아래 대본(SCRIPT)대로 정해져 있다.

라운드 k (1~5) 순서:
    1. AI 차례: 대본대로 몇 m 움직이고 포신을 돌려 쏜다. 라운드 2, 4에는 반드시 나를 맞히고 나머지는 빗나간다.
       라운드 4의 명중은 내 포신을 부순다 (부위 파손, 14). 그래서 바로 이어지는 내 차례에 수리 키트(R)를 보여 줄 수 있다.
       수리 키트는 판 시작 때 1개 있고(armor.REPAIR_KITS) 그전에는 쓸 일이 없으므로 이때까지 남아 있다.
    2. 내 차례: 내 탱크도 대본대로 움직이고 차체를 돌린다 (그동안은 WASD, 방향키, 발사가 막힌다).
       다 움직이면 입력칸에 레벨 k 함수만 쓴 식이 회색 예시로 뜨고, Tab 한 번에 세 칸이 다 채워져 Enter로 쏠 수 있다.
       식은 "움직인 뒤의 내 위치에서 상대 위치"를 맞히도록 tools/make_demo.py가 실제 시뮬레이터로 미리 계산해 둔 값이다.
    라운드 5에서 내 레벨 5 식이 명중하면 AI가 격파되어 판이 끝난다 (체력 HP를 그렇게 맞춰 둠).

AI가 먼저 쏘는 이유: 사용자가 말한 "2턴, 4턴에는 날 맞추고 4턴에서 내가 수리"를 한 라운드 안에서
"AI가 맞힘 → 내가 수리하고 레벨 4 식 발사"로 이어지게 하려는 것이다 (명세 변경 기록 S-078).

바람 같은 무작위 요소는 이 게임에 없다. 시작 위치와 아이템 드롭은 seed로만 정해지고, 장갑·곡선 보너스도
난수를 쓰지 않으므로 같은 대본이면 어느 PC에서나 같은 판이 나온다 (tests/test_demo.py가 끝까지 굴려 확인한다).
core/ 규칙대로 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from core import rules
from core.match_settings import MatchSettings
from core.protocol import Aim, Command, Drive
from core.rules import GameState
from core.types import ShotSpec

LEVEL = 5                 # 시연 판은 레벨 5 (모든 함수가 열리고 비용 한도 45). 레벨 잠금은 이 판에서 따로 보지 않는다
ROUNDS = 5                # 레벨 1~5 한 번씩
HUMAN_ID = 0
BOT_ID = 1
HIT_ROUNDS = (2, 4)       # AI가 반드시 나를 맞히는 라운드
REPAIR_ROUND = 4          # 이 라운드의 AI 명중이 포신을 부순다 → 내 차례에 수리
STEP_M = rules.MOVE_SPEED * rules.MAX_DRIVE_DT   # Drive 하나로 가는 거리 (0.5 m)


@dataclass(frozen=True)
class TurnScript:
    """한 차례의 대본.

    heading 쪽으로 차체를 돌리고 steps × 0.5 m 앞으로 간 뒤, 차체를 face 방향으로 돌리고 포신을 (turret, elev)로 둔다.
    shot은 그 자리에서 쏘는 식 (내 차례면 회색 예시로 보여 줄 식).
    """

    heading: float
    steps: int
    face: float
    turret: float
    elev: float
    shot: ShotSpec


@dataclass(frozen=True)
class DemoScript:
    """시연 판 하나: seed, 체력, 라운드별 AI와 내 대본."""

    seed: int
    hp: int
    ai: tuple[TurnScript, ...]
    me: tuple[TurnScript, ...]


def round_of(turn_no: int) -> int:
    """턴 번호 → 라운드 (AI가 홀수 턴, 내가 짝수 턴). 1, 2 → 1 / 3, 4 → 2 ..."""
    return (turn_no + 1) // 2


def turn_script(script: DemoScript, state: GameState) -> TurnScript | None:
    """지금 차례의 대본. 대본이 끝났으면 (라운드 6부터) None."""
    k = round_of(state.turn_no)
    if not 1 <= k <= ROUNDS:
        return None
    return (script.ai if state.turn_player == BOT_ID else script.me)[k - 1]


def settings_for(script: DemoScript) -> MatchSettings:
    """시연 판 설정: 레벨 5, 턴 시간은 넉넉히(설명하며 쏠 수 있게), 체력은 대본 값."""
    return MatchSettings(level=LEVEL, turn_time=600, cost_cap=0, fuel=int(rules.FUEL_PER_TURN), hp=script.hp)


def new_state(script: DemoScript, names: list[str]) -> GameState:
    """시연 판의 첫 상태 (lobby). AI(탱크 1)가 먼저 쏜다."""
    state, _ = rules.new_match(script.seed, LEVEL, names, settings=settings_for(script))
    return replace(state, turn_player=BOT_ID)


def move_commands(pid: int, ts: TurnScript, seq0: int = 0) -> list[Command]:
    """대본의 이동을 Command 줄로: 차체 돌리기 → 앞으로 steps번 → 쏠 방향으로 차체 돌리기.

    막히면 Drive가 그 자리에 멈출 뿐 거부되지 않으므로, 상태가 대본과 조금 달라도 판은 계속된다.
    """
    cmds: list[Command] = []
    if ts.steps > 0:
        cmds.append(Aim(pid, ts.heading))
        for i in range(ts.steps):
            cmds.append(Drive(pid, 1.0, 0.0, rules.MAX_DRIVE_DT, seq0 + i + 1))
    cmds.append(Aim(pid, ts.face))
    return cmds


def hint_texts(ts: TurnScript) -> dict[str, str]:
    """입력칸 회색 예시 (내 차례). z가 0이면 칸을 비워 둔다."""
    return {"x": ts.shot.x, "y": ts.shot.y, "z": "" if ts.shot.z in ("", "0") else ts.shot.z}


# ---------------------------------------------------------------------------
# 대본 (tools/make_demo.py가 계산해 출력한 값을 그대로 붙였다. 고치려면 그 도구를 다시 돌린다)
# ---------------------------------------------------------------------------

# 시작: 두 탱크가 약 58 m 떨어져 서로를 본다 (seed 13, 레벨 5 지형과 공중 장애물).
# 이동은 매 차례 상대를 옆에 두고 4 m (Drive 8번) 좌우로 오간다. 라운드 4의 나는 수리를 보여 주려고 제자리.
# 피해: 내 다섯 발이 55, 50, 50, 54, 50 → 체력 250이면 다섯 번째 발(레벨 5 식)에서 정확히 격파된다.
# AI는 라운드 2에 차체(38), 라운드 4에 포신(25, 포신 파손)을 맞히고 나머지는 8~16 m 빗나간다.
SCRIPT = DemoScript(
    seed=13,
    hp=250,
    ai=(
        TurnScript(3.2, 8, 3.2, 94.01, 30.5, ShotSpec("20*t", "-5*t**2")),                  # 1 빗나감
        TurnScript(183.3, 8, 183.3, -93.99, 26.0, ShotSpec("20*t", "-5*t**2")),             # 2 명중 (차체)
        TurnScript(3.2, 8, 3.2, 93.97, 13.5, ShotSpec("15*t", "10*sin(t) - 5*t")),          # 3 빗나감
        TurnScript(183.3, 8, 183.3, -93.96, 27.0, ShotSpec("20*t", "-5*t**2")),             # 4 명중 (포신 파손)
        TurnScript(359.3, 8, 359.3, 95.44, 16.0, ShotSpec("30*t", "-5*t**2")),              # 5 빗나감
    ),
    me=(
        # 레벨 1 직선: 높이 차만큼 살짝 위로
        TurnScript(7.2, 8, 273.3, 0.0, 0.0, ShotSpec("15*t", "0.2*t")),
        # 레벨 2 포물선
        TurnScript(179.3, 8, 273.2, 0.0, 0.0, ShotSpec("20*t", "14.2*t - 5*t**2")),
        # 레벨 3 삼각함수: t = pi에서 다시 땅 높이로 내려오는 사인 아치
        TurnScript(7.2, 8, 273.3, 0.0, 0.0, ShotSpec("18.2*t", "10*sin(t)")),
        # 레벨 4 3D: 오른쪽으로 6*sin(t)만큼 휘었다가 t = pi(상대 위치)에 다시 가운데로
        TurnScript(273.3, 0, 269.3, 0.0, 0.0, ShotSpec("18.1*t", "16*t - 5*t**2", "6*sin(t)")),
        # 레벨 5 구간 함수: 1초 동안 곧게 솟았다가 그 뒤 포물선으로 내리꽂기
        TurnScript(3.2, 8, 269.4, 0.0, 0.0, ShotSpec("20*t", "where(t < 1, 10*t, 10 - 2.6*(t - 1)**2)")),
    ),
)
