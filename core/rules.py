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

from core import formula, levels, trajectory
from core.protocol import (
    Aim,
    Command,
    Damage,
    Drive,
    ErrorMsg,
    Event,
    Fire,
    FlightDone,
    MatchOver,
    MatchStart,
    Ready,
    ShotFired,
    ShotRejected,
    TankStateUpdate,
    Turn,
)
from core.terrain import Terrain
from core.types import TankState, Vec3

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

# 폭발(범위 피해)이 일어나는 착탄 종류 (04 · 종료 종류). out, fizzle은 폭발 없음.
EXPLODING_KINDS = frozenset({"tank", "terrain", "timeout", "broken"})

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

    def tank(self, tank_id: int) -> TankState:
        """id로 탱크를 찾는다. 탱크 id는 tanks 안의 위치와 같다."""
        return self.tanks[tank_id]

    def alive_ids(self) -> list[int]:
        """HP가 남은 탱크 id 목록."""
        return [t.id for t in self.tanks if t.hp > 0]


# ---------------------------------------------------------------------------
# 보조 함수
# ---------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _terrain(seed: int, level_id: int) -> Terrain:
    """seed와 레벨별 지형. 레벨 1은 언덕이 낮다 (Terrain.for_level).

    만들 때 계산이 많아서 캐시한다 (Terrain은 만든 뒤 바뀌지 않는다).
    """
    return Terrain.for_level(seed, level_id)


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
    return TankStateUpdate(t.id, t.pos, t.yaw, t.fuel, state.ack_seqs[tank_id])


def _spawn_positions(seed: int, count: int, terrain: Terrain) -> list[tuple[Vec3, float]]:
    """seed로 시작 위치와 yaw를 정한다. 탱크는 지도 중심을 바라본다.

    원 위에 고르게 놓고, 시작 각도와 반경만 seed로 흔든다. y는 지형 높이에 붙인다.
    """
    rng = random.Random(seed)
    base = rng.uniform(0.0, 360.0)
    result: list[tuple[Vec3, float]] = []
    for i in range(count):
        angle = base + 360.0 * i / count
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


def new_match(seed: int, level_id: int, names: list[str]) -> tuple[GameState, list[Event]]:
    """새 판을 만든다. 탱크 시작 위치는 seed로 정하고 지형에 붙인다. phase는 lobby.

    탱크 id는 names의 순서(0, 1, ...)다. lobby에서는 아직 Event가 없고,
    모든 플레이어가 ready를 보내면 match_start와 turn이 나온다.
    """
    if len(names) < 2:
        raise ValueError("플레이어는 2명 이상이어야 합니다")
    try:
        levels.get_level(level_id)  # 범위 밖 레벨이면 여기서 ValueError
    except NotImplementedError:
        pass  # A의 levels가 아직 stub이면 검사를 건너뛴다
    terrain = _terrain(seed, level_id)
    tanks = tuple(
        TankState(id=i, name=name, pos=pos, yaw=yaw, hp=MAX_HP, fuel=FUEL_PER_TURN)
        for i, (name, (pos, yaw)) in enumerate(zip(names, _spawn_positions(seed, len(names), terrain)))
    )
    state = GameState(
        seed=seed, level_id=level_id, tanks=tanks, turn_player=0, turn_no=1, phase="lobby",
        ack_seqs=(0,) * len(tanks),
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
    state = replace(state, phase="aim", deadline=now + TURN_TIME_LIMIT)
    events: list[Event] = [
        MatchStart(state.seed, state.level_id, state.tanks, state.turn_player),
        Turn(state.turn_player, state.turn_no, TURN_TIME_LIMIT),
    ]
    return state, events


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
    return state, [_tank_update(state, tank.id)]


def _can_move(state: GameState, tank: TankState, x: float, z: float, dist: float) -> bool:
    """(x, z)로 옮겨도 되는지. 지도 밖, 가파른 오르막, 탱크끼리 겹침을 막는다."""
    terrain = _terrain(state.seed, state.level_id)
    if not terrain.in_bounds(x, z):
        return False
    # 경사: 오르막일 때만 막는다. 내리막은 아무리 가팔라도 내려갈 수 있다.
    rise = terrain.height(x, z) - tank.pos[1]
    if rise > 0 and math.degrees(math.atan2(rise, dist)) > MAX_SLOPE_DEG:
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

    level = levels.get_level(state.level_id)
    compiled = formula.compile_shot(cmd.shot, level)
    if isinstance(compiled, list):
        return state, [ShotRejected(tuple(compiled))]

    shooter = state.tank(cmd.player_id)
    muzzle = trajectory.muzzle_position(shooter)
    result = trajectory.simulate_shot(
        compiled, muzzle, shooter.yaw, _terrain(state.seed, state.level_id), list(state.tanks), shooter.id,
    )
    impact = result.impact

    damages = _compute_damages(state.tanks, impact.kind, impact.pos, impact.tank_id)
    tanks = list(state.tanks)
    for d in damages:
        tanks[d.id] = replace(tanks[d.id], hp=d.hp)

    state = replace(
        state,
        tanks=tuple(tanks),
        phase="flying",
        deadline=now + max(0.0, impact.t) + FLIGHT_GRACE,
        flight_acks=frozenset(),
    )
    fired = ShotFired(
        shooter=shooter.id, shot=cmd.shot, yaw=shooter.yaw, muzzle=muzzle,
        cost=compiled.cost, impact=impact, damages=tuple(damages),
    )
    return state, [fired]


def _compute_damages(tanks: tuple[TankState, ...], kind: str, pos: Vec3,
                     hit_id: int | None) -> list[Damage]:
    """착탄 한 번의 피해 목록 (05 · 수치).

    - 직격(kind == "tank")이면 맞은 탱크에 40.
    - 폭발하는 종류면 반경 5 m 안의 모든 탱크(쏜 탱크 포함)에 round(30 * (1 - d / 5)).
      d는 착탄 지점과 탱크 충돌 구 중심(바닥 + TANK_CENTER_Y) 사이의 3차원 거리.
    - 이미 HP 0인 탱크는 더 맞지 않는다. 피해 0인 탱크는 목록에 넣지 않는다.
    """
    if kind not in EXPLODING_KINDS:
        return []
    result: list[Damage] = []
    for t in tanks:
        if t.hp <= 0:
            continue
        amount = 0
        if kind == "tank" and hit_id == t.id:
            amount += DIRECT_DAMAGE
        center = (t.pos[0], t.pos[1] + trajectory.TANK_CENTER_Y, t.pos[2])
        d = math.dist(center, pos)
        if d < SPLASH_RADIUS:
            amount += round(SPLASH_MAX * (1 - d / SPLASH_RADIUS))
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


def _end_turn(state: GameState, now: float) -> tuple[GameState, list[Event]]:
    """턴을 끝낸다. 살아남은 탱크가 1대 이하면 판을 끝내고, 아니면 다음 플레이어로 넘긴다.

    다음 차례는 지금 차례 다음 id부터 돌아가며 찾은 첫 생존 탱크다.
    다음 차례 탱크의 연료를 채우고 턴 번호를 1 올린다.
    """
    alive = state.alive_ids()
    if len(alive) <= 1:
        winner = alive[0] if alive else None   # 동시에 모두 HP 0이면 무승부
        state = replace(state, phase="over", winner=winner, deadline=None, flight_acks=frozenset())
        return state, [MatchOver(winner)]

    n = len(state.tanks)
    nxt = next(
        (state.turn_player + k) % n for k in range(1, n + 1)
        if state.tanks[(state.turn_player + k) % n].hp > 0
    )
    state = _replace_tank(state, replace(state.tank(nxt), fuel=FUEL_PER_TURN))
    state = replace(
        state,
        phase="aim",
        turn_player=nxt,
        turn_no=state.turn_no + 1,
        deadline=now + TURN_TIME_LIMIT,
        flight_acks=frozenset(),
    )
    return state, [_tank_update(state, nxt), Turn(nxt, state.turn_no, TURN_TIME_LIMIT)]
