"""게임 규칙과 상태 (05 게임 규칙과 상태). 담당: 에이전트 C.

게임 상태는 apply(state, command, now) 하나로만 바뀐다. 이 함수는 시스템 시간이나
전역 난수를 직접 읽지 않으므로 같은 Command 순서와 같은 now를 넣으면 로컬이든 호스트든
같은 판이 나온다. (시작 위치는 seed로 만든 random.Random에서만 뽑는다.)

제한 시간은 advance_time(state, now)이 처리한다. LocalSession과 호스트가 매 프레임 부르고,
apply도 Command를 처리하기 전에 먼저 부른다. (명세 변경 기록 S-005)

Command와 Event 데이터클래스는 core/protocol.py에 있다.
수식 검사(core.formula, core.levels)와 궤적 계산(core.trajectory)은 모듈 속성으로 불러서,
테스트에서 가짜 구현으로 바꿔 끼울 수 있게 한다.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Literal

from core import armor, curve, formula, items, levels, obstacles, trajectory
from core.match_settings import DEFAULT as DEFAULT_SETTINGS, MatchSettings
from core.protocol import (
    Aim,
    Command,
    Damage,
    Drive,
    ErrorMsg,
    Event,
    Fire,
    FlightDone,
    ItemsUpdate,
    MatchOver,
    MatchStart,
    PlayerLeft,
    Ready,
    ShotFired,
    Turret,
    ModuleState,
    Repair,
    ShotRejected,
    TankStateUpdate,
    Turn,
)
from core.terrain import Terrain
from core.armor import ArmorHit
from core.curve import CurveBonus
from core.items import ItemDrop, ItemPickup
from core.types import LevelSpec, TankState, Vec3

# 수치 (05 · 수치, 모두 추측 값이라 C가 조정할 수 있다)
MAX_HP = 100
FUEL_PER_TURN = 15.0        # 턴당 이동 연료 (m)
MOVE_SPEED = 5.0            # m/s
TURN_SPEED = 60.0           # 도/s
MAX_SLOPE_DEG = 35.0        # 이보다 가파른 곳은 못 올라감
TURN_TIME_LIMIT = 60.0      # 턴 제한 시간 (초)
DIRECT_DAMAGE = 40          # 직격 피해
SPLASH_RADIUS = 5.0         # 범위 피해 반경 (m)
SPLASH_MAX = 30             # 범위 피해 최대치: round(30 * (1 - d / 5))
MAX_DRIVE_DT = 0.1          # drive 한 번의 dt 상한 (초)
FLIGHT_GRACE = 2.0          # 착탄 시각 + 이 시간이 지나면 flight_done을 기다리지 않고 넘김

# 시작 위치 (추측). 지도 중심에서 이 반경 범위의 원 위에 탱크를 고르게 놓는다.
SPAWN_RADIUS_MIN = 22.0
SPAWN_RADIUS_MAX = 32.0
TEAM_SPREAD_DEG = 28.0      # 팀전: 같은 팀 탱크 사이의 각도 (원 위에서 붙어서 시작, S-032)

# 폭발(범위 피해)이 일어나는 착탄 종류 (04 · 종료 종류). out, fizzle은 폭발 없음.
# 공중 장애물(17)에 닿아도 그 자리에서 터진다. 기뢰는 더 크게 터진다 (obstacles.MINE_BLAST_*)
EXPLODING_KINDS = frozenset({"tank", "terrain", "timeout", "broken", "obstacle"})

# 비용 이월 (17 · 2절): 이번 발에서 남긴 비용의 절반을 다음 자기 턴 한도에 더한다
CARRY_MAX = 10              # 이월 상한. 레벨 한도의 절반을 넘지 않는다 (carry_limit)

# 판 설정 기본값(S-068)은 위 상수와 같아야 공개 매칭 규칙이 그대로다
assert (DEFAULT_SETTINGS.hp, DEFAULT_SETTINGS.fuel, DEFAULT_SETTINGS.turn_time) == \
    (MAX_HP, FUEL_PER_TURN, TURN_TIME_LIMIT), "match_settings.DEFAULT와 rules 상수가 어긋남"

Phase = Literal["lobby", "aim", "flying", "over"]


@dataclass(frozen=True)
class GameState:
    """한 판의 전체 상태. 지형은 seed로 다시 만들 수 있으므로 넣지 않는다.

    앞의 7개 필드는 02, 05 명세 그대로다. 뒤의 기본값 있는 필드는 제한 시간과
    flight_done 처리를 순수 함수로 하기 위해 추가했다 (명세 변경 기록 S-005).
    """

    seed: int
    level_id: int
    tanks: tuple[TankState, ...]
    turn_player: int             # 지금 차례인 탱크 id
    turn_no: int                 # 1부터 증가
    phase: Phase
    winner: int | None = None
    # 아래는 S-005에서 추가
    ready: frozenset[int] = frozenset()        # lobby에서 ready를 보낸 player id
    deadline: float | None = None              # aim: 턴 마감 시각, flying: 비행 대기 마감 시각 (now 기준 절대 시각)
    flight_acks: frozenset[int] = frozenset()  # flying 중 flight_done을 보낸 player id
    ack_seqs: tuple[int, ...] = ()             # 탱크별 마지막으로 반영한 Drive.seq (TankStateUpdate.ack_seq)
    # 아래는 S-032 (4인 개인전, 2대2 팀전)에서 추가
    teams: tuple[int, ...] = ()                # 탱크별 팀 번호. 비어 있으면 개인전 (탱크 id = 팀 번호)
    friendly_fire: bool = True                 # False면 같은 팀(자기 포함)에는 피해가 없다
    out_turn: tuple[int, ...] = ()             # 탱크별 격파된 턴 번호, 살아 있으면 0 (순위 계산용)
    team_last: tuple[int, ...] = ()            # 팀별 마지막으로 쏜 탱크 id, 아직 없으면 -1 (팀전 턴 순서)
    # 아래는 14 도탄과 부위 파손에서 추가
    modules: tuple[tuple[str, ...], ...] = ()  # 탱크별 부서진 부위. 고칠 때까지 자기 턴마다 효과가 붙는다 (S-044)
    effects: tuple[str, ...] = ()              # 지금 차례인 탱크에 붙은 효과 ("tracks", "barrel", "turret")
    repair_kits: tuple[int, ...] = ()          # 탱크별 남은 수리 키트. 비어 있으면 모두 armor.REPAIR_KITS
    # 아래는 15 아이템 드롭에서 추가
    items: tuple[ItemDrop, ...] = ()           # 지금 맵 위에 있는 아이템
    boosts: tuple[int, ...] = ()               # 탱크별 남은 공격력 증가 턴 (비어 있으면 모두 0)
    next_item: int = 0                         # 다음에 떨어질 아이템의 id
    # 아래는 17 공중 장애물과 궤적 보상에서 추가
    carry: tuple[int, ...] = ()                # 탱크별 다음 자기 턴에 더해질 비용 이월 (비어 있으면 모두 0)
    # 아래는 S-068 커스텀 방 판 설정에서 추가 (공개 매칭은 기본값 = 위 상수들)
    settings: MatchSettings = DEFAULT_SETTINGS  # 턴 시간, 비용 한도, 연료, 체력
    # 한 번 터진 기뢰의 장애물 id (S-070). 터진 기뢰는 그 판에서 사라진다
    gone_mines: frozenset[int] = frozenset()

    def tank(self, tank_id: int) -> TankState:
        """id로 탱크를 찾는다. 탱크 id는 tanks 안의 위치와 같다."""
        return self.tanks[tank_id]

    def alive_ids(self) -> list[int]:
        """HP가 남은 탱크 id 목록."""
        return [t.id for t in self.tanks if t.hp > 0]

    def team_of(self, tank_id: int) -> int:
        """탱크의 팀 번호. 개인전이면 탱크 id와 같다."""
        return self.teams[tank_id] if self.teams else tank_id

    @property
    def n_teams(self) -> int:
        """팀 수. 팀 번호는 0부터 빈틈없이 매긴다."""
        return (max(self.teams) + 1) if self.teams else len(self.tanks)

    def alive_teams(self) -> list[int]:
        """살아 있는 탱크가 하나라도 있는 팀 번호 목록."""
        return sorted({self.team_of(i) for i in self.alive_ids()})


# ---------------------------------------------------------------------------
# 보조 함수
# ---------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _terrain(seed: int, level_id: int) -> Terrain:
    """seed와 레벨별 지형. 레벨 1은 언덕이 낮다 (Terrain.for_level).

    만들 때 계산이 많아서 캐시한다 (Terrain은 만든 뒤 바뀌지 않는다).
    """
    return Terrain.for_level(seed, level_id)


def _layout(state: GameState) -> obstacles.Layout:
    """이 판의 공중 장애물과 링 (17). seed와 레벨로 정해지고 캐시된다.

    이미 터진 기뢰(gone_mines)는 빼고 돌려준다. 그래서 궤적 계산, AI, 아이템 자리 모두 사라진 기뢰를 무시한다.
    """
    return obstacles.without(obstacles.layout(state.seed, state.level_id), state.gone_mines)


def carry_limit(level_id: int, base_cap: int | None = None) -> int:
    """레벨의 비용 이월 상한 = min(CARRY_MAX, 기본 한도의 절반).

    레벨 1(한도 8)에 +10을 얹으면 한도가 두 배가 넘어 레벨 차이가 무너지므로 절반으로 묶는다.
    base_cap: 커스텀 방에서 비용 한도를 바꿨으면 그 값 (S-068). None이면 레벨 기본 한도.
    """
    cap = base_cap if base_cap else levels.get_level(level_id).cost_cap
    return min(CARRY_MAX, cap // 2)


def carry_of(state: GameState, tank_id: int) -> int:
    """탱크의 비용 이월. 예전 상태(carry가 빈 튜플)면 0."""
    return state.carry[tank_id] if state.carry else 0


def next_carry(level_id: int, cap: int, cost: int, base_cap: int | None = None) -> int:
    """이번 발의 한도 cap과 비용 cost로 다음 턴 이월량을 구한다: (남은 비용) // 2, carry_limit까지."""
    return max(0, min(carry_limit(level_id, base_cap), (cap - cost) // 2))


def level_spec(state: GameState) -> LevelSpec:
    """이 판의 레벨 규칙. 커스텀 방에서 비용 한도를 바꿨으면(S-068) 그 한도로 바꿔 끼운다.

    포신 파손과 비용 이월은 여기에 넣지 않는다 (턴마다 따로 더하고 뺀다).
    """
    level = levels.get_level(state.level_id)
    cap = state.settings.cost_cap
    return replace(level, cost_cap=cap) if cap and cap != level.cost_cap else level


def turn_time(state: GameState) -> float:
    """이 판의 턴 제한 시간 (초). 공개 매칭은 TURN_TIME_LIMIT."""
    return float(state.settings.turn_time)


def fuel_per_turn(state: GameState) -> float:
    """이 판의 턴당 이동 연료 (m). 공개 매칭은 FUEL_PER_TURN."""
    return float(state.settings.fuel)


def max_hp(state: GameState) -> int:
    """이 판의 시작 체력이자 최대 체력. 공개 매칭은 MAX_HP."""
    return int(state.settings.hp)


def _set_carry(state: GameState, tank_id: int, value: int) -> GameState:
    """탱크 하나의 비용 이월을 바꾼 새 상태."""
    carry = list(state.carry) if state.carry else [0] * len(state.tanks)
    carry[tank_id] = value
    return replace(state, carry=tuple(carry))


def forward_vector(yaw_deg: float) -> tuple[float, float]:
    """차체 정면 방향의 (x, z) 단위 벡터.

    yaw 0 = 월드 +x, 반시계 증가 (02 · TankState). 위에서 내려다본 x-z 평면에서
    수학 좌표처럼 (cos, sin)을 쓴다. 포탄 회전(trajectory의 R_yaw)과 같아야 하므로
    trajectory.basis(yaw)의 정면 벡터와 같다 (B가 정한 좌표 방향).
    """
    r = math.radians(yaw_deg)
    return math.cos(r), math.sin(r)


def _norm_yaw(yaw: float) -> float:
    """yaw를 [0, 360) 범위로 맞춘다."""
    return yaw % 360.0


def _finite(*values: float) -> bool:
    """모든 값이 nan, inf가 아닌 실수면 True."""
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _error(code: str, message: str) -> list[Event]:
    """거부 응답 하나짜리 Event 목록."""
    return [ErrorMsg(code, message)]


def _replace_tank(state: GameState, tank: TankState) -> GameState:
    """tanks 튜플에서 tank.id 자리만 바꾼 새 상태."""
    tanks = list(state.tanks)
    tanks[tank.id] = tank
    return replace(state, tanks=tuple(tanks))


def _tank_update(state: GameState, tank_id: int) -> TankStateUpdate:
    """탱크 위치 방송 Event."""
    t = state.tank(tank_id)
    return TankStateUpdate(t.id, t.pos, t.yaw, t.fuel, state.ack_seqs[tank_id], turret=t.turret, elev=t.elev)


def _spawn_angles(count: int, teams: tuple[int, ...], base: float) -> list[float]:
    """탱크별 시작 각도. 개인전은 원 위에 고르게, 팀전은 팀마다 원의 한 구역에 모아 둔다.

    팀전: 팀 j의 중심 각도는 base + 360·j/팀 수, 그 팀의 m번째 팀원은 중심에서
    (m - (팀원 수-1)/2) · TEAM_SPREAD_DEG만큼 벌린다. 2대2면 두 팀이 원의 반대편에 둘씩 붙는다.
    """
    if not teams:
        return [base + 360.0 * i / count for i in range(count)]
    n_teams = max(teams) + 1
    seen: dict[int, int] = {}
    sizes = {t: teams.count(t) for t in set(teams)}
    angles = []
    for team in teams:
        m = seen.get(team, 0)
        seen[team] = m + 1
        angles.append(base + 360.0 * team / n_teams + (m - (sizes[team] - 1) / 2) * TEAM_SPREAD_DEG)
    return angles


def _spawn_positions(seed: int, count: int, terrain: Terrain,
                     teams: tuple[int, ...] = ()) -> list[tuple[Vec3, float]]:
    """seed로 시작 위치와 yaw를 정한다. 탱크는 지도 중심을 바라본다.

    원 위에 놓고(_spawn_angles), 시작 각도와 반경만 seed로 흔든다. y는 지형 높이에 붙인다.
    """
    rng = random.Random(seed)
    base = rng.uniform(0.0, 360.0)
    result: list[tuple[Vec3, float]] = []
    for angle in _spawn_angles(count, teams, base):
        radius = rng.uniform(SPAWN_RADIUS_MIN, SPAWN_RADIUS_MAX)
        fx, fz = forward_vector(angle)
        x, z = fx * radius, fz * radius
        y = terrain.height(x, z)
        yaw = _norm_yaw(angle + 180.0)     # 중심 쪽을 바라봄
        result.append(((x, y, z), yaw))
    return result


# ---------------------------------------------------------------------------
# 공개 함수
# ---------------------------------------------------------------------------


def new_match(seed: int, level_id: int, names: list[str], teams: tuple[int, ...] | list[int] | None = None,
              friendly_fire: bool = True, settings: MatchSettings = DEFAULT_SETTINGS) -> tuple[GameState, list[Event]]:
    """새 판을 만든다. 탱크 시작 위치는 seed로 정하고 지형에 붙인다. phase는 lobby.

    탱크 id는 names의 순서(0, 1, ...)다. lobby에서는 아직 Event가 없고,
    모든 플레이어가 ready를 보내면 match_start와 turn이 나온다.
    teams: 탱크별 팀 번호 (0부터 빈틈없이, 팀이 2개 이상). None이나 빈 값이면 개인전.
    friendly_fire: False면 같은 팀에는 피해가 없다 (S-032, 공개 팀전 기본은 True).
    settings: 커스텀 방의 판 설정 (S-068). 체력과 연료로 탱크를 만들고, 턴 시간과 비용 한도는 판 내내 쓴다.
        settings.level은 여기서 보지 않는다 (판 레벨은 level_id로 이미 정해서 넘긴다).
    """
    if len(names) < 2:
        raise ValueError("플레이어는 2명 이상이어야 합니다")
    team_t = tuple(int(t) for t in teams) if teams else ()
    if team_t:
        if len(team_t) != len(names) or set(team_t) != set(range(max(team_t) + 1)) or max(team_t) < 1:
            raise ValueError("팀 번호는 탱크마다 하나씩, 0부터 빈틈없이, 2팀 이상이어야 합니다")
    try:
        levels.get_level(level_id)  # 범위 밖 레벨이면 여기서 ValueError
    except NotImplementedError:
        pass  # A의 levels가 아직 stub이면 검사를 건너뛴다
    terrain = _terrain(seed, level_id)
    tanks = tuple(
        TankState(id=i, name=name, pos=pos, yaw=yaw, hp=int(settings.hp), fuel=float(settings.fuel))
        for i, (name, (pos, yaw)) in enumerate(zip(names, _spawn_positions(seed, len(names), terrain, team_t)))
    )
    n_teams = (max(team_t) + 1) if team_t else len(tanks)
    state = GameState(
        seed=seed, level_id=level_id, tanks=tanks, turn_player=0, turn_no=1, phase="lobby",
        ack_seqs=(0,) * len(tanks), teams=team_t, friendly_fire=bool(friendly_fire),
        out_turn=(0,) * len(tanks), team_last=(-1,) * n_teams, modules=((),) * len(tanks),
        repair_kits=(armor.REPAIR_KITS,) * len(tanks),
        boosts=(0,) * len(tanks),
        carry=(0,) * len(tanks),
        settings=settings,
    )
    return state, []


def advance_time(state: GameState, now: float) -> tuple[GameState, list[Event]]:
    """제한 시간을 처리한다 (S-005).

    - aim: 마감 시각이 지나면 발사 없이 다음 플레이어로 넘긴다.
    - flying: 착탄 시각 + 2초가 지나면 flight_done을 다 못 받아도 넘긴다.
    시간 말고는 아무것도 바꾸지 않으므로 매 프레임 불러도 된다.
    """
    if state.deadline is None or now < state.deadline:
        return state, []
    if state.phase in ("aim", "flying"):
        return _end_turn(state, now)
    return state, []


def apply(state: GameState, cmd: Command, now: float) -> tuple[GameState, list[Event]]:
    """Command 하나를 적용해 (새 상태, 발생한 Event 목록)을 돌려준다.

    now는 제한 시간 판정에만 쓰고 호출하는 쪽(LocalSession, 호스트)이 넣어 준다.
    처리 전에 advance_time을 먼저 불러서, 마감이 지난 뒤 도착한 fire는 다음 턴 기준으로 본다.
    거부된 Command는 상태를 바꾸지 않고 error(또는 shot_rejected) Event를 돌려준다.
    """
    state, events = advance_time(state, now)

    pid = cmd.player_id
    if not isinstance(pid, int) or not 0 <= pid < len(state.tanks):
        return state, events + _error("bad_player", "없는 플레이어입니다")

    if isinstance(cmd, Ready):
        new_state, more = _on_ready(state, pid, now)
    elif isinstance(cmd, Drive):
        new_state, more = _on_drive(state, cmd)
    elif isinstance(cmd, Aim):
        new_state, more = _on_aim(state, cmd)
    elif isinstance(cmd, Turret):
        new_state, more = _on_turret(state, cmd)
    elif isinstance(cmd, Repair):
        new_state, more = _on_repair(state, cmd)
    elif isinstance(cmd, Fire):
        new_state, more = _on_fire(state, cmd, now)
    elif isinstance(cmd, FlightDone):
        new_state, more = _on_flight_done(state, cmd, now)
    else:
        new_state, more = state, _error("bad_command", "알 수 없는 명령입니다")
    return new_state, events + more


# ---------------------------------------------------------------------------
# Command별 처리
# ---------------------------------------------------------------------------


def _check_turn(state: GameState, pid: int) -> list[Event] | None:
    """aim 단계이고 pid의 차례인지 확인한다. 아니면 거부 Event를 돌려준다."""
    if state.phase != "aim":
        return _error("bad_phase", "지금은 조작할 수 없습니다")
    if pid != state.turn_player:
        return _error("not_your_turn", "자기 차례가 아닙니다")
    return None


def _on_ready(state: GameState, pid: int, now: float) -> tuple[GameState, list[Event]]:
    """lobby에서 준비 완료. 모두 준비되면 첫 턴을 시작한다."""
    if state.phase != "lobby":
        return state, []  # 이미 시작한 판에서의 ready는 무시 (재접속 등)
    ready = state.ready | {pid}
    state = replace(state, ready=ready)
    if len(ready) < len(state.tanks):
        return state, []
    state = replace(state, phase="aim", deadline=now + turn_time(state))
    events: list[Event] = [
        match_start_event(state),
        Turn(state.turn_player, state.turn_no, turn_time(state)),
    ]
    return state, events


def match_start_event(state: GameState) -> MatchStart:
    """지금 상태의 match_start. 판 설정(S-068)은 기본값이 아닐 때만 의미가 있지만 늘 같이 보낸다."""
    return MatchStart(state.seed, state.level_id, state.tanks, state.turn_player, state.teams,
                      state.friendly_fire, state.settings)


def _on_drive(state: GameState, cmd: Drive) -> tuple[GameState, list[Event]]:
    """차체 회전과 이동 (05 · 이동).

    1. steer로 차체를 돌린다 (연료 소모 없음).
    2. throttle * 5 m/s * dt만큼 정면으로 움직인다. 남은 연료만큼만 간다.
    3. 지도 밖, 35도보다 가파른 오르막, 다른 탱크와 겹침이면 이동만 취소한다 (회전은 남긴다).
    결과는 항상 tank_state로 알려서 클라이언트 예측을 보정하게 한다.
    """
    rejected = _check_turn(state, cmd.player_id)
    if rejected:
        return state, rejected
    if not _finite(cmd.throttle, cmd.steer, cmd.dt) or not 0 < cmd.dt <= MAX_DRIVE_DT:
        return state, _error("bad_drive", "이동 입력이 올바르지 않습니다")

    tank = state.tank(cmd.player_id)
    throttle = _clamp(cmd.throttle, -1.0, 1.0)
    steer = _clamp(cmd.steer, -1.0, 1.0)

    yaw = _norm_yaw(tank.yaw + steer * TURN_SPEED * cmd.dt)
    tank = replace(tank, yaw=yaw)

    # 이동할 거리. 뒤로 갈 때(throttle < 0)도 연료는 거리만큼 쓴다.
    want = abs(throttle) * MOVE_SPEED * cmd.dt
    dist = min(want, tank.fuel)
    if dist > 0:
        fx, fz = forward_vector(yaw)
        sign = 1.0 if throttle > 0 else -1.0
        x = tank.pos[0] + fx * dist * sign
        z = tank.pos[2] + fz * dist * sign
        if _can_move(state, tank, x, z, dist):
            y = _terrain(state.seed, state.level_id).height(x, z)
            tank = replace(tank, pos=(x, y, z), fuel=max(0.0, tank.fuel - dist))

    state = _replace_tank(state, tank)
    seqs = list(state.ack_seqs)
    seqs[tank.id] = cmd.seq
    state = replace(state, ack_seqs=tuple(seqs))
    events: list[Event] = [_tank_update(state, tank.id)]
    # 아이템 줍기 (15): 움직인 뒤 바닥 중심이 아이템 가까이 오면 줍는다
    state, more = _pick_items(state, tank.id)
    return state, events + more


def _can_move(state: GameState, tank: TankState, x: float, z: float, dist: float) -> bool:
    """(x, z)로 옮겨도 되는지. 지도 밖, 가파른 오르막, 탱크끼리 겹침을 막는다."""
    terrain = _terrain(state.seed, state.level_id)
    if not terrain.in_bounds(x, z):
        return False
    # 경사: 오르막일 때만 막는다. 내리막은 아무리 가팔라도 내려갈 수 있다.
    rise = terrain.height(x, z) - tank.pos[1]
    if rise > 0 and math.degrees(math.atan2(rise, dist)) > MAX_SLOPE_DEG:
        return False
    # 땅에 닿은 공중 장애물(기둥, 낮은 방패 범위)은 지나갈 수 없다 (17)
    if obstacles.blocks_ground(_layout(state), x, z, terrain.height(x, z), trajectory.TANK_RADIUS):
        return False
    # 다른 탱크와 2 × TANK_RADIUS 안으로 들어가면 취소 (x-z 평면 거리). 파괴된 탱크도 장애물이다.
    min_gap = 2 * trajectory.TANK_RADIUS
    for other in state.tanks:
        if other.id == tank.id:
            continue
        if math.hypot(other.pos[0] - x, other.pos[2] - z) < min_gap:
            return False
    return True


def _on_aim(state: GameState, cmd: Aim) -> tuple[GameState, list[Event]]:
    """차체 방향만 바꾼다. 연료 소모 없음."""
    rejected = _check_turn(state, cmd.player_id)
    if rejected:
        return state, rejected
    if not _finite(cmd.yaw):
        return state, _error("bad_aim", "방향 값이 올바르지 않습니다")
    tank = replace(state.tank(cmd.player_id), yaw=_norm_yaw(cmd.yaw))
    state = _replace_tank(state, tank)
    return state, [_tank_update(state, tank.id)]


def clamp_turret(turret: float, elev: float) -> tuple[float, float]:
    """포탑 각을 [-180, 180)으로 감고, 높낮이를 [ELEV_MIN, ELEV_MAX]로 자른다 (S-041)."""
    t = (turret + 180.0) % 360.0 - 180.0
    e = min(trajectory.ELEV_MAX, max(trajectory.ELEV_MIN, elev))
    return t, e


def _on_turret(state: GameState, cmd: Turret) -> tuple[GameState, list[Event]]:
    """포탑 좌우 각과 포신 높낮이를 바꾼다. 연료 소모 없음. 자기 차례의 aim 단계에서만."""
    rejected = _check_turn(state, cmd.player_id)
    if rejected:
        return state, rejected
    if not _finite(cmd.turret, cmd.elev):
        return state, _error("bad_aim", "포신 각도 값이 올바르지 않습니다")
    turret, elev = clamp_turret(cmd.turret, cmd.elev)
    tank = replace(state.tank(cmd.player_id), turret=turret, elev=elev)
    state = _replace_tank(state, tank)
    return state, [_tank_update(state, tank.id)]


def _on_fire(state: GameState, cmd: Fire, now: float) -> tuple[GameState, list[Event]]:
    """수식 검증 후 발사 (05 · Command 목록, 04 · 종료 종류).

    - turn_no가 지금 턴과 다르면 중복 발사(재전송)로 보고 아무 Event 없이 무시한다.
    - 차례가 아니거나 aim 단계가 아니면 error.
    - 수식 오류나 비용 초과면 shot_rejected, 상태는 그대로 (다시 입력할 수 있음).
    - 승인되면 궤적을 끝까지 계산하고 피해를 바로 반영한 뒤 flying으로 간다.
      승패는 비행 애니메이션이 끝나고(_end_turn) 알린다.
    """
    if cmd.turn_no != state.turn_no:
        return state, []
    rejected = _check_turn(state, cmd.player_id)
    if rejected:
        return state, rejected

    level = level_spec(state)   # 커스텀 방에서 바꾼 비용 한도 (S-068)
    base_cap = level.cost_cap
    if "barrel" in state.effects:
        # 포신 파손: 이번 턴 비용 한도가 줄어든다 (14 · 6절). 호스트가 검사하므로 우회할 수 없다
        level = replace(level, cost_cap=armor.damaged_cost_cap(level.cost_cap))
    # 비용 이월 (17): 지난 발에서 남긴 비용을 더한다. 포신 파손으로 줄어든 뒤에 더한다
    level = replace(level, cost_cap=level.cost_cap + carry_of(state, cmd.player_id))
    compiled = formula.compile_shot(cmd.shot, level)
    if isinstance(compiled, list):
        return state, [ShotRejected(tuple(compiled))]

    shooter = state.tank(cmd.player_id)
    muzzle = trajectory.muzzle_position(shooter)
    aim_yaw = trajectory.aim_yaw(shooter)
    layout = _layout(state)
    result = trajectory.simulate_shot(
        compiled, muzzle, aim_yaw, _terrain(state.seed, state.level_id), list(state.tanks), shooter.id,
        elev_deg=shooter.elev, obstacles=layout.obstacles,
    )
    impact = result.impact
    # 기뢰에 닿았으면 기뢰 중심에서 크게 터진다 (17). 다른 장애물은 보통 폭발
    mine = None
    if impact.kind == "obstacle":
        hit_ob = obstacles.obstacle_at(layout, impact.pos, impact.t)
        mine = hit_ob if hit_ob is not None and hit_ob.kind == "mine" else None

    # 장갑 판정 (14): 레벨 3부터, 탱크에 맞았을 때만. 방향은 착탄 순간 수식의 접선
    armor_hit: ArmorHit | None = None
    if impact.kind == "tank" and impact.tank_id is not None and armor.enabled(state.level_id):
        direction = trajectory.tangent_at(compiled, aim_yaw, impact.t, shooter.elev)
        if direction is None and len(result.samples) >= 2:
            # 접선을 못 구하면 마지막 재생 구간 방향으로 대신한다
            (_, a), (_, b) = result.samples[-2], result.samples[-1]
            direction = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        armor_hit = armor.resolve(state.tank(impact.tank_id), impact.pos, direction or (0.0, -1.0, 0.0))

    spared = _spared(state, shooter.id)
    if mine is not None:
        damages = _compute_damages(state.tanks, impact.kind, mine.center, None, spared, None, blast=True)
    else:
        damages = _compute_damages(state.tanks, impact.kind, impact.pos, impact.tank_id, spared, armor_hit)

    # 궤적 보너스 (16 곡선 + 17 장애물): 도탄이 아닌 직격에만, 맞은 탱크의 피해에만 곱한다.
    # 곡선과 엄폐는 장갑 판정이 있는 레벨 3부터 (16 그대로), 아슬아슬과 링은 장애물이 있는 모든 레벨에서.
    # 모두 한 합계에 더하고 상한(curve.TOTAL_MAX)을 하나만 둔다 (17 · 3절: 같은 묘기의 겹치는 보상 방지)
    bonus: CurveBonus | None = None
    if impact.kind == "tank" and impact.tank_id is not None and not (armor_hit is not None and armor_hit.ricochet):
        shape = armor_hit is not None
        hidden = False
        if shape:
            target = state.tank(impact.tank_id)
            center = (target.pos[0], target.pos[1] + trajectory.TANK_CENTER_Y, target.pos[2])
            hidden = curve.target_hidden(_terrain(state.seed, state.level_id), muzzle, center,
                                         trajectory.TANK_RADIUS)
        gap = obstacles.closest_gap(layout, result.samples)
        passed = len(obstacles.rings_passed(layout, result.samples))
        if shape or gap is not None or passed:
            bonus = curve.evaluate([p for _, p in result.samples], hidden, gap, passed, shape=shape)
            damages = [_rescale(state, d, curve.apply(d.amount, bonus)) if d.id == impact.tank_id else d
                       for d in damages]
    # 공격력 증가 (15): 쏜 탱크에 남은 턴이 있으면 이 발의 모든 피해에 배율을 곱한다 (도탄 감소 피해 포함)
    boost = _boost_of(state, shooter.id)
    if boost > 0:
        damages = [_rescale(state, d, items.boosted(d.amount, boost)) for d in damages]
    # 한 발 피해 상한 (16): 치명타, 곡선, 공격력 아이템이 겹쳐도 만피 탱크를 한 방에 격파하지 못한다
    damages = [_rescale(state, d, min(d.amount, curve.HIT_DAMAGE_CAP)) for d in damages]
    tanks = list(state.tanks)
    out = list(state.out_turn) if state.out_turn else [0] * len(tanks)
    for d in damages:
        tanks[d.id] = replace(tanks[d.id], hp=d.hp)
        if d.hp <= 0 and out[d.id] == 0:
            out[d.id] = state.turn_no          # 이 턴에 격파 (순위 계산용)

    # 부위 파손: 맞은 탱크가 살아 있고 피해를 받았으면 고칠 때까지 부서진 상태로 남는다 (S-044).
    extra: list[Event] = []
    if armor_hit is not None and armor_hit.module and not armor_hit.ricochet:
        hit_id = impact.tank_id
        if any(d.id == hit_id and d.amount > 0 for d in damages) and tanks[hit_id].hp > 0:
            state = _set_modules(state, hit_id, _broken(state, hit_id) + (armor_hit.module,))
            extra.append(_module_event(state, hit_id, (armor_hit.module,), "hit"))

    # 비용 이월 (17): 이번 한도에서 남긴 비용의 절반을 다음 자기 턴에 더한다
    state = _set_carry(state, shooter.id, next_carry(state.level_id, level.cost_cap, compiled.cost, base_cap))
    state = replace(
        state,
        tanks=tuple(tanks),
        out_turn=tuple(out),
        phase="flying",
        deadline=now + max(0.0, impact.t) + FLIGHT_GRACE,
        flight_acks=frozenset(),
        # 터진 기뢰는 다음 발부터 없다 (S-070). 클라이언트도 같은 mine_hit으로 찾아 지운다
        gone_mines=state.gone_mines | {mine.id} if mine is not None else state.gone_mines,
    )
    fired = ShotFired(
        shooter=shooter.id, shot=cmd.shot, yaw=aim_yaw, muzzle=muzzle,
        cost=compiled.cost, impact=impact, damages=tuple(damages), elev=shooter.elev, armor=armor_hit,
        curve=bonus,
    )
    return state, [fired] + extra


def _rescale(state: GameState, d: Damage, amount: int) -> Damage:
    """피해량을 amount로 바꾼 Damage. 남은 HP는 발사 전 HP에서 다시 계산한다."""
    return Damage(d.id, amount, max(0, state.tank(d.id).hp - amount))


# ---------------------------------------------------------------------------
# 부위 파손과 수리 (14 · 6절, S-044)
# ---------------------------------------------------------------------------


def _broken(state: GameState, tank_id: int) -> tuple[str, ...]:
    """탱크의 부서진 부위."""
    return tuple(state.modules[tank_id]) if state.modules else ()


def _set_modules(state: GameState, tank_id: int, mods_of_tank) -> GameState:
    """탱크의 부서진 부위를 바꾼 새 상태. 순서는 armor.MODULE_ORDER로 맞추고 중복은 없앤다."""
    mods = list(state.modules) if state.modules else [()] * len(state.tanks)
    mods[tank_id] = armor.sorted_modules(mods_of_tank)
    return replace(state, modules=tuple(mods))


def _kits(state: GameState, tank_id: int) -> int:
    """남은 수리 키트."""
    return state.repair_kits[tank_id] if state.repair_kits else armor.REPAIR_KITS


def _module_event(state: GameState, tank_id: int, changed: tuple[str, ...], reason: str) -> ModuleState:
    """부위 상태 방송 Event."""
    mods = state.modules[tank_id] if state.modules else ()
    return ModuleState(tank_id, tuple(mods), armor.sorted_modules(changed), reason, _kits(state, tank_id))


def _on_repair(state: GameState, cmd: Repair) -> tuple[GameState, list[Event]]:
    """수리 키트 (R): 부서진 부위를 모두 바로 고친다. 대가로 이번 턴 연료를 REPAIR_FUEL(5 m)만큼 쓴다.

    발사 전(aim 단계)에만 된다. 고친 효과는 이번 턴에 바로 풀린다 (미리보기, 비용 한도).
    궤도를 고치면 막혀 있던 이번 턴 연료(15)가 풀리고 거기서 5를 뺀다.
    키트는 판 시작 때 1개, 더는 맵의 수리 아이템으로 얻는다 (add_repair_kits).
    """
    rejected = _check_turn(state, cmd.player_id)
    if rejected:
        return state, rejected
    pid = cmd.player_id
    broken = _broken(state, pid)
    if not broken:
        return state, _error("no_damage", "고칠 부위가 없습니다")
    kits = _kits(state, pid)
    if kits <= 0:
        return state, _error("no_kits", "수리 키트를 다 썼습니다")
    state = _set_modules(state, pid, ())
    all_kits = list(state.repair_kits) if state.repair_kits else [armor.REPAIR_KITS] * len(state.tanks)
    all_kits[pid] = kits - 1
    state = replace(state, repair_kits=tuple(all_kits), effects=())
    tank = state.tank(pid)
    # 궤도 파손으로 막혀 있던 턴이면 연료를 원래대로 풀어 준 뒤 수리 몫을 뺀다
    fuel = fuel_per_turn(state) if "tracks" in broken and tank.fuel == 0.0 else tank.fuel
    state = _replace_tank(state, replace(tank, fuel=max(0.0, fuel - armor.REPAIR_FUEL)))
    return state, [_module_event(state, pid, tuple(broken), "repair"), _tank_update(state, pid)]


def can_take_repair(state: GameState, tank_id: int) -> bool:
    """수리 아이템을 주울 수 있는지 (키트가 REPAIR_MAX보다 적음)."""
    return _kits(state, tank_id) < armor.REPAIR_MAX


def add_repair_kits(state: GameState, tank_id: int, n: int = 1) -> tuple[GameState, list[Event]]:
    """수리 키트를 n개 더한다. 아이템 드롭 시스템이 수리 아이템을 주웠을 때 부른다.

    상태만 바꾸고 ModuleState(reason="kit")로 알린다. 턴, 단계와 상관없이 부를 수 있다.
    REPAIR_MAX(2)를 넘지 않는다. 이미 가득이면 아무것도 하지 않는다 (can_take_repair로 먼저 확인).
    """
    if not 0 <= tank_id < len(state.tanks) or n <= 0:
        return state, []
    kits = list(state.repair_kits) if state.repair_kits else [armor.REPAIR_KITS] * len(state.tanks)
    if kits[tank_id] >= armor.REPAIR_MAX:
        return state, []
    kits[tank_id] = min(armor.REPAIR_MAX, kits[tank_id] + n)
    state = replace(state, repair_kits=tuple(kits))
    return state, [_module_event(state, tank_id, (), "kit")]


def _boost_of(state: GameState, tank_id: int) -> int:
    """탱크의 남은 공격력 증가 턴. 예전 상태(boosts가 빈 튜플)면 0."""
    return state.boosts[tank_id] if state.boosts else 0


def items_update(state: GameState, dropped: tuple[int, ...] = (), picked: ItemPickup | None = None) -> ItemsUpdate:
    """지금 상태의 아이템 전체를 담은 Event (15). 재접속한 플레이어에게 다시 보낼 때도 쓴다."""
    boosts = state.boosts if state.boosts else (0,) * len(state.tanks)
    return ItemsUpdate(state.items, boosts, dropped, picked)


def _pick_items(state: GameState, tank_id: int) -> tuple[GameState, list[Event]]:
    """탱크가 밟고 있는 아이템을 줍는다 (15 · 줍기).

    쓸모없는 아이템은 줍지 않고 맵에 남긴다: HP가 가득이면 회복, 수리 횟수가 최대면 수리 키트.
    공격력 증가는 언제나 주울 수 있고 남은 턴을 BOOST_TURNS로 다시 채운다 (쌓이지 않음).
    """
    events: list[Event] = []
    for item in items.touching(state.tank(tank_id).pos, state.items):
        tank = state.tank(tank_id)
        extra: list[Event] = []
        if item.kind == "heal":
            if tank.hp >= max_hp(state):
                continue
            state = _replace_tank(state, replace(tank, hp=items.heal(tank.hp, max_hp(state))))
        elif item.kind == "repair":
            if not can_take_repair(state, tank_id):
                continue
            state, extra = add_repair_kits(state, tank_id, 1)
        elif item.kind == "boost":
            boosts = list(state.boosts) if state.boosts else [0] * len(state.tanks)
            boosts[tank_id] = items.BOOST_TURNS
            state = replace(state, boosts=tuple(boosts))
        else:
            continue
        state = replace(state, items=tuple(it for it in state.items if it.id != item.id))
        picked = ItemPickup(tank_id, item.id, item.kind, item.pos, state.tank(tank_id).hp, _boost_of(state, tank_id))
        events += extra + [items_update(state, picked=picked)]
    return state, events


def _spared(state: GameState, shooter_id: int) -> frozenset[int]:
    """피해를 받지 않는 탱크 id. 아군 피해가 꺼진 팀전이면 쏜 탱크의 팀 전체 (자기 포함)."""
    if state.friendly_fire or not state.teams:
        return frozenset()
    team = state.team_of(shooter_id)
    return frozenset(i for i in range(len(state.tanks)) if state.team_of(i) == team)


def _compute_damages(tanks: tuple[TankState, ...], kind: str, pos: Vec3,
                     hit_id: int | None, spared: frozenset[int] = frozenset(),
                     armor_hit: ArmorHit | None = None, blast: bool = False) -> list[Damage]:
    """착탄 한 번의 피해 목록 (05 · 수치).

    - 직격(kind == "tank")이면 맞은 탱크에 40.
    - 폭발하는 종류면 반경 5 m 안의 모든 탱크(쏜 탱크 포함)에 round(30 * (1 - d / 5)).
      d는 착탄 지점과 탱크 충돌 구 중심(바닥 + TANK_CENTER_Y) 사이의 3차원 거리.
    - 이미 HP 0인 탱크는 더 맞지 않는다. 피해 0인 탱크는 목록에 넣지 않는다.
    - spared에 든 탱크(아군 피해가 꺼진 팀전의 같은 팀)는 맞지 않는다 (S-032).
    - armor_hit가 있으면 (레벨 3부터, 14 도탄과 부위 파손):
        도탄이면 폭발하지 않는다. 맞은 탱크만 round(50 × 0.2) = 10을 받는다 (S-044).
        아니면 직접 맞은 탱크는 round(50 × 배율)만 받고 범위 피해는 따로 받지 않는다.
        다른 탱크는 예전처럼 범위 피해를 받는다.
    - blast가 True면 공중 기뢰 폭발이다 (17). pos는 기뢰 중심이고, 반경과 최대치가
      obstacles.MINE_BLAST_RADIUS(7 m), MINE_BLAST_MAX(35)로 커진다.
    """
    radius, peak = (obstacles.MINE_BLAST_RADIUS, obstacles.MINE_BLAST_MAX) if blast else (SPLASH_RADIUS, SPLASH_MAX)
    if kind not in EXPLODING_KINDS:
        return []
    if armor_hit is not None and armor_hit.ricochet:
        # 도탄: 폭발하지 않으므로 맞은 탱크만 크게 줄어든 피해를 받는다 (S-044)
        t = tanks[hit_id] if hit_id is not None else None
        amount = armor.hit_damage(armor_hit)
        if t is None or t.hp <= 0 or t.id in spared or amount <= 0:
            return []
        return [Damage(t.id, amount, max(0, t.hp - amount))]
    result: list[Damage] = []
    for t in tanks:
        if t.hp <= 0 or t.id in spared:
            continue
        amount = 0
        if armor_hit is not None and kind == "tank" and hit_id == t.id:
            amount = armor.hit_damage(armor_hit)
            if amount > 0:
                result.append(Damage(t.id, amount, max(0, t.hp - amount)))
            continue
        if kind == "tank" and hit_id == t.id:
            amount += DIRECT_DAMAGE
        center = (t.pos[0], t.pos[1] + trajectory.TANK_CENTER_Y, t.pos[2])
        d = math.dist(center, pos)
        if d < radius:
            amount += round(peak * (1 - d / radius))
        if amount > 0:
            result.append(Damage(t.id, amount, max(0, t.hp - amount)))
    return result


def _on_flight_done(state: GameState, cmd: FlightDone, now: float) -> tuple[GameState, list[Event]]:
    """비행 애니메이션 종료 알림. 모든 플레이어에게서 받으면 턴을 넘긴다.

    지난 턴의 flight_done이나 flying이 아닐 때 온 것은 조용히 무시한다 (늦게 온 메시지).
    """
    if state.phase != "flying" or cmd.turn_no != state.turn_no:
        return state, []
    acks = state.flight_acks | {cmd.player_id}
    state = replace(state, flight_acks=acks)
    if len(acks) < len(state.tanks):
        return state, []
    return _end_turn(state, now)


def forfeit(state: GameState, ids: list[int] | set[int], now: float) -> tuple[GameState, list[Event]]:
    """재접속 시간이 지나도 돌아오지 않은 탱크를 격파된 것으로 처리한다 (S-034).

    격파 턴은 -1로 남겨 같은 판에서 정상적으로 격파된 누구보다 낮은 순위가 되게 한다
    (TrueSkill 2처럼 나간 사람은 꼴찌). 살아 있는 팀이 하나 이하가 되면 판이 끝나고,
    나간 사람이 지금 차례였다면 다음 차례로 넘긴다. 이미 끝난 판이면 아무것도 하지 않는다.
    """
    if state.phase in ("lobby", "over"):
        return state, []
    tanks = list(state.tanks)
    out = list(state.out_turn) if state.out_turn else [0] * len(tanks)
    events: list[Event] = []
    for i in sorted(ids):
        if 0 <= i < len(tanks) and tanks[i].hp > 0:
            tanks[i] = replace(tanks[i], hp=0)
            out[i] = -1
            events.append(PlayerLeft(i))
    if not events:
        return state, []
    state = replace(state, tanks=tuple(tanks), out_turn=tuple(out))
    if len(state.alive_teams()) <= 1 or (state.phase == "aim" and state.turn_player in ids):
        state, more = _end_turn(state, now)
        events += more
    return state, events


def placements(state: GameState) -> tuple[int, ...]:
    """탱크별 순위 (1이 가장 좋음, 같은 값은 공동 순위). 판이 끝난 상태에서 부른다 (S-032).

    팀(개인전은 한 사람이 한 팀)마다 "버틴 정도"를 (살아 있는 팀원 수, 팀이 마지막으로 격파된 턴)로 잰다.
    살아남은 팀이 가장 좋고, 나머지는 늦게 전멸한 팀일수록 좋다. 같은 턴에 전멸하면 공동 순위.
    순위 = 1 + (나보다 엄격히 잘 버틴 팀 수). 탱크는 자기 팀의 순위를 받는다.
    """
    n = len(state.tanks)
    out = state.out_turn if state.out_turn else (0,) * n
    score: dict[int, tuple[int, int]] = {}
    for team in range(state.n_teams):
        members = [i for i in range(n) if state.team_of(i) == team]
        alive = sum(1 for i in members if state.tanks[i].hp > 0)
        last = max((out[i] for i in members), default=0)
        score[team] = (1, 0) if alive else (0, last)
    team_place = {t: 1 + sum(1 for o in score.values() if o > s) for t, s in score.items()}
    return tuple(team_place[state.team_of(i)] for i in range(n))


def _next_player(state: GameState) -> int:
    """다음 차례 탱크 id (S-032).

    개인전: 지금 차례 다음 id부터 돌아가며 찾은 첫 생존 탱크 (예전과 같음).
    팀전: 팀을 번갈아 간다. 지금 팀 다음 번호부터 살아 있는 팀원이 있는 첫 팀을 고르고,
    그 팀 안에서는 그 팀이 마지막으로 쏜 탱크 다음 id부터 첫 생존 탱크. 한 팀이 한 명만 남아도
    턴은 팀 단위로 번갈아서, 인원이 적은 팀이 연속으로 밀리지 않는다 (아르틸러리 게임의 흔한 방식).
    """
    n = len(state.tanks)
    if not state.teams:
        return next((state.turn_player + k) % n for k in range(1, n + 1)
                    if state.tanks[(state.turn_player + k) % n].hp > 0)
    n_teams = state.n_teams
    cur = state.team_of(state.turn_player)
    alive = set(state.alive_ids())
    for dt in range(1, n_teams + 1):
        team = (cur + dt) % n_teams
        members = [i for i in range(n) if state.teams[i] == team]
        if not any(i in alive for i in members):
            continue
        last = state.team_last[team] if state.team_last else -1
        start = members.index(last) + 1 if last in members else 0
        for k in range(len(members)):
            cand = members[(start + k) % len(members)]
            if cand in alive:
                return cand
    raise AssertionError("살아 있는 팀이 없는데 다음 차례를 찾았습니다")


def _end_turn(state: GameState, now: float) -> tuple[GameState, list[Event]]:
    """턴을 끝낸다. 살아 있는 팀이 하나 이하면 판을 끝내고, 아니면 다음 플레이어로 넘긴다.

    개인전은 한 사람이 한 팀이라 "살아남은 탱크가 1대 이하"와 같다.
    다음 차례는 _next_player. 다음 차례 탱크의 연료를 채우고 턴 번호를 1 올린다.
    """
    # 지금 차례 팀의 마지막 사수를 기록한다 (팀전 턴 순서)
    if state.team_last:
        last = list(state.team_last)
        last[state.team_of(state.turn_player)] = state.turn_player
        state = replace(state, team_last=tuple(last))
    # 비용 이월 (17): 쏘지 않고 끝난 턴(시간 초과, 나감)이면 이월이 사라진다. 이월은 "다음 한 발"에만 쓴다
    if state.phase == "aim" and carry_of(state, state.turn_player):
        state = _set_carry(state, state.turn_player, 0)
    # 공격력 증가 (15): 방금 끝난 차례의 탱크는 남은 턴이 하나 준다 (쏘지 않고 넘긴 턴도 센다)
    boost_changed = _boost_of(state, state.turn_player) > 0
    if boost_changed:
        boosts = list(state.boosts)
        boosts[state.turn_player] -= 1
        state = replace(state, boosts=tuple(boosts))
    alive_teams = state.alive_teams()
    if len(alive_teams) <= 1:
        alive = state.alive_ids()
        winner = alive[0] if alive else None   # 동시에 모두 HP 0이면 무승부
        winner_team = alive_teams[0] if alive_teams else None
        state = replace(state, phase="over", winner=winner, deadline=None, flight_acks=frozenset())
        return state, [MatchOver(winner, winner_team, placements(state))]

    nxt = _next_player(state)
    # 다음 차례 탱크의 부서진 부위가 이번 턴 효과가 된다 (고칠 때까지 매번, S-044). 궤도 파손이면 연료 0
    effects = armor.sorted_modules(state.modules[nxt]) if state.modules else ()
    fuel = 0.0 if "tracks" in effects else fuel_per_turn(state)
    state = _replace_tank(state, replace(state.tank(nxt), fuel=fuel))
    state = replace(
        state,
        phase="aim",
        turn_player=nxt,
        turn_no=state.turn_no + 1,
        deadline=now + turn_time(state),
        flight_acks=frozenset(),
        effects=effects,
    )
    events: list[Event] = [_tank_update(state, nxt), Turn(nxt, state.turn_no, turn_time(state), effects,
                                                                          carry_of(state, nxt))]
    # 아이템 드롭 (15): 정해진 턴이 시작될 때 맵에 떨어진다. 공격력 증가 턴이 줄었으면 그것도 알린다
    layout = _layout(state)
    dropped = items.roll_drops(state.seed, state.turn_no, _terrain(state.seed, state.level_id), state.tanks,
                               state.items, state.next_item, state.teams,
                               avoid=lambda x, z, y: obstacles.blocks_ground(layout, x, z, y, items.PICKUP_RADIUS))
    if dropped:
        state = replace(state, items=state.items + tuple(dropped), next_item=state.next_item + len(dropped))
    if dropped or boost_changed:
        events.append(items_update(state, dropped=tuple(d.id for d in dropped)))
    return state, events
