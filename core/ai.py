"""AI 대전의 봇 (18 AI 대전). 담당: 규칙.

봇은 사람과 똑같은 Command(Repair, Aim, Drive, Turret, Fire)만 쓴다. 규칙을 건너뛰는 특권은 없다.
수식도 사람처럼 그 판 레벨에서 열린 함수와 비용 한도 안에서만 쓰고, 호스트(rules)가 똑같이 검사한다.

한 턴의 생각 순서 (plan_turn):
    1. 수리: 궤도나 포신이 부서졌고 키트가 있으면 먼저 고친다 (보통, 어려움)
    2. 이동 후보: 제자리, 주울 만한 아이템 쪽, 몇 방향으로 연료만큼 (난이도마다 다름)
       이동은 rules.apply로 상태 사본에 직접 굴려 보므로, 막히는 언덕·장애물·탱크까지 실제와 같다
    3. 조준 탐색: 식 틀(TEMPLATES)마다 포탑 각과 포신 높낮이를 성기게 훑고, 좋은 몇 개를 좁혀 간다
       점수는 trajectory.simulate_shot으로 쏴 본 착탄점과 목표 탱크 중심의 거리 (작을수록 좋음)
    4. 마무리: 남은 후보를 rules.apply(Turret, Fire)로 진짜 쏴 보고 실제 피해(도탄, 치명타, 곡선 보너스 포함)로 고른다
    5. 손 떨림: 고른 각도에 난이도만큼 정규분포 오차를 더한다

식 틀은 계수를 정수로 둔다. 소수 계수는 비용이 커서 (03 · 비용) 정확한 조준은 수식 대신
비용이 들지 않는 포탑 각과 포신 높낮이(S-041)로 맞춘다. 사람이 쓰는 요령과 같다.

결정성: 난수는 넘겨받은 random.Random에서만 뽑는다. 같은 상태와 같은 난수 씨앗이면 같은 계획이 나온다.
core/ 규칙대로 ursina, net/, client/를 import하지 않는다.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

from core import armor, formula, items, levels, rules, trajectory
from core.protocol import Aim, Command, Drive, Fire, Repair, ShotFired, Turret
from core.rules import GameState
from core.types import CompiledShot, ShotSpec, TankState, Vec3

# ---------------------------------------------------------------------------
# 난이도
# ---------------------------------------------------------------------------

DIFFICULTIES = ("easy", "normal", "hard")
DIFFICULTY_NAMES = {"easy": "쉬움", "normal": "보통", "hard": "어려움"}


@dataclass(frozen=True)
class Skill:
    """난이도 하나의 성격. 값은 클라우드에서 봇끼리 쏴 본 명중률로 맞춘 추측 값이다 (18 · 4절)."""

    key: str
    name: str
    formulas: str            # 식 틀 고르기: "basic" 레벨 2까지의 직선·포물선, "plain" 레벨 3까지 z 없는 것, "all" 레벨 전부
    elev_step: float         # 높낮이를 성기게 훑는 간격 (도). 클수록 대충 본다
    top_k: int               # 좁혀 갈 후보 수
    refine: tuple[float, ...]  # 좁혀 갈 때 쓰는 걸음 (도). 길수록 정밀
    yaw_noise: float         # 포탑 각 손 떨림 (표준편차, 도)
    elev_noise: float        # 높낮이 손 떨림 (표준편차, 도)
    move: str                # "never" 안 움직임, "blocked" 쏠 곳이 없을 때만, "smart" 아이템과 자리까지 따짐
    repair: bool             # 부서지면 수리 키트를 쓰는지
    exact: bool              # 마지막에 실제 피해로 고르는지 (곡선 보너스, 장갑을 노림)
    think: float             # 턴이 시작되고 움직이기 전까지 최소로 기다리는 시간 (초, 연출)


SKILLS: dict[str, Skill] = {
    "easy": Skill("easy", "쉬움", "basic", elev_step=4.0, top_k=3, refine=(3.0, 1.5, 0.75),
                  yaw_noise=1.7, elev_noise=1.2, move="blocked", repair=False, exact=False, think=1.6),
    "normal": Skill("normal", "보통", "plain", elev_step=5.0, top_k=2, refine=(3.0, 1.5, 0.75),
                    yaw_noise=1.1, elev_noise=0.8, move="blocked", repair=True, exact=False, think=1.3),
    "hard": Skill("hard", "어려움", "all", elev_step=4.0, top_k=3, refine=(2.0, 1.0, 0.5, 0.25, 0.12),
                  yaw_noise=0.35, elev_noise=0.25, move="smart", repair=True, exact=True, think=1.0),
}

# 조준경 파손(turret 효과) 턴에는 사람도 미리보기를 못 보므로 봇의 손 떨림도 이만큼 커진다
BLIND_NOISE = 2.0
# 맞는 범위의 가운데를 찾을 때 한 걸음 (도)과 한쪽으로 재 보는 최대 걸음 수
HIT_STEP = 0.2
HIT_SCAN = 12
# 어려움이 실제 피해로 견주는 곡선 식 틀 수 (많을수록 오래 생각한다. 레벨 5에서 1.5초 안팎)
EXACT_MAX = 4
# 이만큼 빗나가면 "여기서는 쏠 곳이 없다"로 보고 자리를 옮겨 본다 (m)
MOVE_IF_MISS = 4.0
# 아이템 가치 (피해 몇 점과 맞먹는지). smart 이동이 자리와 아이템을 함께 견줄 때 쓴다
ITEM_VALUE = {"heal": 18.0, "repair": 8.0, "boost": 12.0}


def skill_of(difficulty: str) -> Skill:
    """난이도 키("easy" 등)로 Skill. 모르는 키면 ValueError."""
    if difficulty not in SKILLS:
        raise ValueError(f"모르는 난이도: {difficulty!r}")
    return SKILLS[difficulty]


# ---------------------------------------------------------------------------
# 식 틀
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Template:
    """봇이 쓰는 식 하나. level부터 쓸 수 있다. side가 0이 아니면 옆(z)으로 휘는 식 (그만큼 포탑을 반대로 튼다)."""

    level: int
    name: str
    x: str
    y: str
    z: str = "0"
    side: int = 0            # -1 왼쪽으로 휨, +1 오른쪽으로 휨, 0 곧음

    @property
    def spec(self) -> ShotSpec:
        return ShotSpec(self.x, self.y, self.z)


# 레벨별 식 틀. 앞의 것일수록 단순하다 (쉬움은 레벨 2까지의 직선·포물선만 쓴다).
# 비용은 클라우드에서 formula.compile_shot으로 잰 값이다 (주석의 숫자).
TEMPLATES: tuple[Template, ...] = (
    Template(1, "직선", "25*t", "0"),                                           # 4
    Template(2, "포물선", "20*t", "-5*t**2"),                                   # 13
    Template(2, "빠른 포물선", "30*t", "-5*t**2"),                              # 13
    Template(2, "느린 포물선", "15*t", "-5*t**2"),                              # 13
    Template(3, "솟았다 떨어지기", "15*t", "10*sin(t) - 5*t"),                  # 16
    Template(3, "물결 포물선", "20*t", "8*sin(t) - 5*t**2"),                    # 20
    Template(4, "오른쪽으로 휘기", "20*t", "-5*t**2", "6*sin(t)", side=1),      # 20
    Template(4, "왼쪽으로 휘기", "20*t", "-5*t**2", "-6*sin(t)", side=-1),      # 20
    Template(4, "오른쪽으로 꺾여 들기", "20*t", "-4*t**2", "3*t**2", side=1),   # 21
    Template(4, "왼쪽으로 꺾여 들기", "20*t", "-4*t**2", "-3*t**2", side=-1),   # 21
    Template(5, "평평하게 가다 내리꽂기", "20*t", "where(t < 1, 0, -6*(t - 1)**2)"),            # 24
    Template(5, "곧게 가다 오른쪽으로", "20*t", "-5*t**2", "where(t < 1, 0, 8*(t - 1))", side=1),   # 28
    Template(5, "곧게 가다 왼쪽으로", "20*t", "-5*t**2", "where(t < 1, 0, -8*(t - 1))", side=-1),  # 28
)
# 무엇도 쓸 수 없을 때(포신 파손으로 한도가 아주 낮을 때 등) 쏘는 마지막 식 (비용 4)
FALLBACK = Template(1, "직선", "25*t", "0")


def templates_for(level_id: int, skill: Skill) -> list[Template]:
    """이 레벨과 난이도에서 봇이 고려하는 식 틀 (비용 검사 전)."""
    usable = [t for t in TEMPLATES if t.level <= level_id]
    if skill.formulas == "basic":
        # 레벨 1은 직선, 레벨 2부터는 포물선 세 가지만 (직선은 언덕에 막히기 쉬워 뺀다)
        return [t for t in usable if t.level == min(level_id, 2)]
    if skill.formulas == "plain":
        return [t for t in usable if t.side == 0 and t.level <= 3]
    return usable


def cost_cap(state: GameState, tank_id: int) -> int:
    """이번 턴 이 탱크의 실제 비용 한도 (rules._on_fire와 같은 계산: 포신 파손 → 이월)."""
    cap = rules.level_spec(state).cost_cap   # 커스텀 방 비용 한도(S-067)도 같이 따른다
    if "barrel" in state.effects and state.turn_player == tank_id:
        cap = armor.damaged_cost_cap(cap)
    return cap + rules.carry_of(state, tank_id)


def compiled_templates(level_id: int, skill: Skill, cap: int) -> list[tuple[Template, CompiledShot]]:
    """식 틀을 이 레벨 권한과 한도 cap으로 컴파일한다. 통과한 것만. 하나도 없으면 FALLBACK.

    compile_shot은 결과를 캐시하므로 판 시작 때 warm_up으로 한 번 불러 두면 이후에는 sympy를 거의 쓰지 않는다.
    """
    spec_level = replace(levels.get_level(level_id), cost_cap=cap)
    out = []
    for tpl in templates_for(level_id, skill):
        c = formula.compile_shot(tpl.spec, spec_level)
        if not isinstance(c, list):
            out.append((tpl, c))
    if not out:
        c = formula.compile_shot(FALLBACK.spec, replace(spec_level, cost_cap=max(cap, 4)))
        if not isinstance(c, list):
            out.append((FALLBACK, c))
    return out


def warm_up(level_id: int) -> None:
    """판 시작 때 (메인 스레드에서) 이 레벨의 식 틀을 모두 한 번 컴파일해 캐시에 올린다.

    봇은 생각을 별도 스레드에서 하므로, 그 스레드가 sympy를 처음부터 돌리지 않게 하려는 것이다.
    """
    level = levels.get_level(level_id)
    for tpl in TEMPLATES + (FALLBACK,):
        if tpl.level <= level_id:
            formula.compile_shot(tpl.spec, level)


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Aiming:
    """조준 하나: 식 틀, 포탑 각(차체 기준), 높낮이, 예상 빗나감(m), 예상 피해."""

    template: Template
    turret: float
    elev: float
    miss: float
    damage: float = 0.0


@dataclass(frozen=True)
class BotPlan:
    """한 턴 동안 봇이 할 일. commands를 차례로 보낸 뒤 Turret(turret, elev)로 포신을 돌리고 shot을 쏜다."""

    commands: tuple[Command, ...]     # Repair, Aim, Drive... (포신 돌리기와 발사는 빼고)
    shot: ShotSpec
    turret: float
    elev: float
    target: int
    miss: float                       # 손 떨림 전 예상 빗나감 (m, 로그와 테스트용)
    note: str                         # 무엇을 했는지 한 줄 (실행 로그용)


def _dist(a: Vec3, b: Vec3) -> float:
    return math.dist(a, b)


def _center(t: TankState) -> Vec3:
    return (t.pos[0], t.pos[1] + trajectory.TANK_CENTER_Y, t.pos[2])


def _bearing(src: Vec3, dst: Vec3) -> float:
    """src에서 dst를 바라보는 수평 방향 (도, yaw 규칙: 0 = +x, 반시계 +)."""
    return math.degrees(math.atan2(dst[2] - src[2], dst[0] - src[0]))


def enemies_of(state: GameState, me: int) -> list[TankState]:
    """살아 있는 적 탱크 (팀전이면 다른 팀만)."""
    return [t for t in state.tanks if t.hp > 0 and t.id != me and state.team_of(t.id) != state.team_of(me)]


def pick_target(state: GameState, me: int, skill: Skill) -> TankState | None:
    """노릴 탱크. 어려움은 HP가 가장 낮은 적, 나머지는 가장 가까운 적."""
    foes = enemies_of(state, me)
    if not foes:
        return None
    pos = state.tank(me).pos
    if skill.key == "hard":
        return min(foes, key=lambda t: (t.hp, _dist(t.pos, pos)))
    return min(foes, key=lambda t: _dist(t.pos, pos))


def shot_miss(state: GameState, me: TankState, target: TankState, compiled: CompiledShot,
              turret: float, elev: float) -> float:
    """이 각도로 쏘면 목표에서 얼마나 빗나가는지 (m). 목표를 맞히면 0, 자기를 맞히거나 자기 옆에 떨어지면 큰 값."""
    turret, elev = rules.clamp_turret(turret, elev)
    shooter = replace(me, turret=turret, elev=elev)
    tanks = list(state.tanks)
    tanks[me.id] = shooter
    result = trajectory.simulate_shot(
        compiled, trajectory.muzzle_position(shooter), trajectory.aim_yaw(shooter),
        rules._terrain(state.seed, state.level_id), tanks, me.id,
        elev_deg=elev, obstacles=rules._layout(state).obstacles,
    )
    impact = result.impact
    if impact.kind == "fizzle":
        return 999.0
    if impact.kind == "tank" and impact.tank_id == target.id:
        return 0.0
    if impact.kind == "tank" and impact.tank_id == me.id:
        return 500.0
    miss = _dist(impact.pos, _center(target))
    # 내 폭발 범위 안에 떨어지면 내가 다친다
    if _dist(impact.pos, _center(me)) < rules.SPLASH_RADIUS + 1.0:
        miss += 100.0
    return miss


def search_aim(state: GameState, me: TankState, target: TankState, skill: Skill,
               choices: list[tuple[Template, CompiledShot]]) -> Aiming:
    """포탑 각과 높낮이를 훑어 목표에 가장 가깝게 떨어지는 조준을 찾는다 (손 떨림 전)."""
    bearing = _bearing(me.pos, target.pos)
    base_turret = bearing - me.yaw          # 차체 기준 포탑 각 (clamp_turret이 감아 준다)
    cand: list[tuple[float, int, float, float]] = []   # (빗나감, 틀 번호, 포탑, 높낮이)
    elevs = []
    e = trajectory.ELEV_MIN
    while e <= trajectory.ELEV_MAX + 1e-9:
        elevs.append(e)
        e += skill.elev_step
    for k, (tpl, comp) in enumerate(choices):
        # 옆으로 휘는 식은 휘는 반대쪽으로 포탑을 미리 틀어 둔다. 포탑 각은 왼쪽이 + 이므로 오른쪽으로 휘면(side +1) 왼쪽(+)으로
        offsets = (0.0,) if tpl.side == 0 else tuple(tpl.side * d for d in (4.0, 9.0, 15.0))
        for off in offsets:
            for el in elevs:
                miss = shot_miss(state, me, target, comp, base_turret + off, el)
                cand.append((miss, k, base_turret + off, el))
    cand.sort(key=lambda c: c[0])
    best: list[tuple[float, int, float, float]] = []
    seen: set[int] = set()
    # 틀마다 하나씩, 위에서부터 top_k개를 좁혀 간다 (한 틀이 모든 자리를 차지하지 않게)
    for c in cand:
        if c[1] in seen:
            continue
        seen.add(c[1])
        best.append(c)
        if len(best) >= skill.top_k:
            break
    refined = []
    for miss, k, tur, el in best:
        comp = choices[k][1]
        for step in skill.refine:
            if miss == 0.0:
                break
            improved = True
            while improved and miss > 0.0:
                improved = False
                for dt, de in ((step, 0), (-step, 0), (0, step), (0, -step)):
                    m = shot_miss(state, me, target, comp, tur + dt, el + de)
                    if m < miss:
                        miss, tur, el, improved = m, tur + dt, el + de, True
                        break
        if miss == 0.0:
            tur, el = center_hit(state, me, target, comp, tur, el)
        refined.append(Aiming(choices[k][0], *rules.clamp_turret(tur, el), miss))
    refined.sort(key=lambda a: a.miss)
    return refined[0] if refined else Aiming(choices[0][0], *rules.clamp_turret(base_turret, 10.0), 999.0)


def _hit_edge(state: GameState, me: TankState, target: TankState, comp: CompiledShot,
              tur: float, el: float, dt: float, de: float) -> float:
    """(tur, el)에서 (dt, de) 방향으로 몇 걸음까지 계속 맞는지 (걸음 수, 최대 HIT_SCAN)."""
    for i in range(1, HIT_SCAN + 1):
        if shot_miss(state, me, target, comp, tur + dt * i, el + de * i) > 0.0:
            return i - 1
    return HIT_SCAN


def center_hit(state: GameState, me: TankState, target: TankState, comp: CompiledShot,
               tur: float, el: float) -> tuple[float, float]:
    """맞는 조준을 찾았으면 "맞는 범위"의 가운데로 옮긴다.

    가장자리를 겨우 스치는 조준은 손 떨림 조금에도 빗나가므로, 포탑 각과 높낮이 각각
    양쪽으로 어디까지 맞는지 재서 그 가운데를 쓴다. 손 떨림의 크기가 같아도 명중률이 난이도대로 나오게 하려는 것이다.
    """
    for dt, de in ((HIT_STEP, 0.0), (0.0, HIT_STEP)):
        plus = _hit_edge(state, me, target, comp, tur, el, dt, de)
        minus = _hit_edge(state, me, target, comp, tur, el, -dt, -de)
        shift = (plus - minus) / 2.0
        tur, el = tur + dt * shift, el + de * shift
    return tur, el


def expected_damage(miss: float) -> float:
    """빗나감(m)으로 어림한 피해. 직격이면 40, 아니면 범위 피해 공식 (rules.SPLASH_*)."""
    if miss <= 0.0:
        return float(rules.DIRECT_DAMAGE)
    return max(0.0, rules.SPLASH_MAX * (1.0 - miss / rules.SPLASH_RADIUS))


def exact_damage(state: GameState, me: int, aiming: Aiming, now: float) -> float:
    """rules.apply로 진짜 쏴 본 결과: 적에게 준 피해 합 - 내가 받은 피해 × 2. 쏠 수 없으면 -1."""
    tpl = aiming.template
    s, _ = rules.apply(state, Turret(me, aiming.turret, aiming.elev), now)
    s, events = rules.apply(s, Fire(me, tpl.spec, s.turn_no), now)
    fired = next((e for e in events if isinstance(e, ShotFired)), None)
    if fired is None:
        return -1.0
    dealt = sum(d.amount for d in fired.damages if state.team_of(d.id) != state.team_of(me))
    hurt = sum(d.amount for d in fired.damages if d.id == me)
    return float(dealt - 2 * hurt)


def drive_to(state: GameState, me: int, heading: float, distance: float, now: float,
             seq0: int = 0) -> tuple[GameState, list[Command]]:
    """heading 쪽으로 차체를 돌리고 distance만큼 (연료와 길이 허락하는 만큼) 앞으로 간다.

    rules.apply로 굴려 보므로 결과 상태가 실제와 같다. 막혀서 더 못 가면 거기서 멈춘다.
    """
    cmds: list[Command] = [Aim(me, heading)]
    s, _ = rules.apply(state, cmds[0], now)
    moved = 0.0
    seq = seq0
    while moved < distance - 0.05 and s.tank(me).fuel > 0.05:
        before = s.tank(me).pos
        seq += 1
        cmd = Drive(me, 1.0, 0.0, rules.MAX_DRIVE_DT, seq)
        s2, _ = rules.apply(s, cmd, now)
        step = math.hypot(s2.tank(me).pos[0] - before[0], s2.tank(me).pos[2] - before[2])
        if step < 1e-6:
            break           # 막힘 (언덕, 장애물, 탱크)
        s = s2
        cmds.append(cmd)
        moved += step
    return s, cmds


def _item_bonus(state: GameState, me: int, before: GameState) -> float:
    """이동하며 주운 아이템의 가치 (smart 이동 비교용)."""
    got = {it.id for it in before.items} - {it.id for it in state.items}
    if not got:
        return 0.0
    tank = before.tank(me)
    value = 0.0
    for it in before.items:
        if it.id not in got:
            continue
        v = ITEM_VALUE.get(it.kind, 0.0)
        if it.kind == "heal":
            v *= 1.5 if tank.hp <= 60 else 0.6
        value += v
    return value


def plan_turn(state: GameState, me: int, difficulty: str, rng: random.Random, now: float = 0.0) -> BotPlan:
    """봇의 한 턴 계획. state는 봇 차례의 aim 단계여야 한다. now는 rules.apply에 넘길 시각 (턴 마감 전)."""
    skill = skill_of(difficulty)
    notes: list[str] = []
    commands: list[Command] = []
    s = state

    # 1. 수리: 궤도(못 움직임)나 포신(한도 줄어듦)이 부서졌으면
    broken = rules._broken(s, me)
    if skill.repair and broken and rules._kits(s, me) > 0 and ({"tracks", "barrel"} & set(broken)):
        s2, events = rules.apply(s, Repair(me), now)
        if s2 is not s:
            s = s2
            commands.append(Repair(me))
            notes.append("수리")

    target = pick_target(s, me, skill)
    if target is None:      # 적이 없으면 (판이 끝나는 중) 아무 데나 쏜다
        return BotPlan(tuple(commands), FALLBACK.spec, 0.0, 10.0, me, 999.0, "목표 없음")

    def best_from(st: GameState) -> Aiming:
        tank = st.tank(me)
        tgt = st.tank(target.id)
        choices = compiled_templates(st.level_id, skill, cost_cap(st, me))
        return search_aim(st, tank, tgt, skill, choices)

    # 2. 제자리에서 조준
    options: list[tuple[float, GameState, list[Command], Aiming, str]] = []
    here = best_from(s)
    options.append((expected_damage(here.miss), s, [], here, "제자리"))

    # 3. 자리 옮기기 후보
    fuel = s.tank(me).fuel
    if fuel > 1.0 and skill.move != "never":
        moves: list[tuple[float, float, str]] = []      # (방향, 거리, 설명)
        if skill.move == "smart":
            for it in s.items:
                d = math.hypot(it.pos[0] - s.tank(me).pos[0], it.pos[2] - s.tank(me).pos[2])
                if d <= fuel + items.PICKUP_RADIUS - 0.5:
                    moves.append((_bearing(s.tank(me).pos, it.pos), d, f"{items.ITEM_NAMES.get(it.kind, it.kind)} 줍기"))
        if here.miss > MOVE_IF_MISS:
            n = 6 if skill.move == "smart" else 4
            start = rng.uniform(0.0, 360.0)
            for i in range(n):
                moves.append(((start + i * 360.0 / n) % 360.0, min(fuel, 10.0), "자리 옮김"))
        seq0 = s.ack_seqs[me] if s.ack_seqs else 0
        for heading, dist, why in moves:
            s2, cmds = drive_to(s, me, heading, dist, now, seq0)
            if len(cmds) <= 1 or s2.tank(me).hp <= 0:
                continue
            aim2 = best_from(s2)
            value = expected_damage(aim2.miss) + _item_bonus(s2, me, s)
            options.append((value, s2, cmds, aim2, why))

    options.sort(key=lambda o: -o[0])
    _, s, moved_cmds, aiming, why = options[0]
    commands += moved_cmds
    if moved_cmds:
        notes.append(why)

    # 4. 어려움: 맞는 후보가 여럿이면 실제 피해(장갑, 곡선 보너스)로 고른다
    if skill.exact and aiming.miss <= 0.0:
        tank, tgt = s.tank(me), s.tank(target.id)
        choices = compiled_templates(s.level_id, skill, cost_cap(s, me))
        hits = []
        # 틀마다 다시 훑으므로 성기게 본다
        quick = replace(skill, top_k=1, elev_step=6.0, refine=(2.0, 1.0, 0.5))
        # 이미 맞힌 틀 + 곡선 보너스를 노릴 만한 틀(레벨 3 이상) 몇 개만 견준다 (생각 시간 상한)
        fancy = [c for c in choices if c[0].level >= 3 and c[0] != aiming.template]
        rng.shuffle(fancy)
        hits.append(replace(aiming, damage=exact_damage(s, me, aiming, now)))
        for tpl, comp in fancy[:EXACT_MAX]:
            a = search_aim(s, tank, tgt, quick, [(tpl, comp)])
            if a.miss <= 0.0:
                hits.append(replace(a, damage=exact_damage(s, me, a, now)))
        if hits:
            aiming = max(hits, key=lambda a: a.damage)

    # 5. 손 떨림
    noise = BLIND_NOISE if "turret" in s.effects else 1.0
    turret = aiming.turret + rng.gauss(0.0, skill.yaw_noise * noise)
    elev = aiming.elev + rng.gauss(0.0, skill.elev_noise * noise)
    turret, elev = rules.clamp_turret(turret, elev)
    notes.append(f"{aiming.template.name} (예상 빗나감 {aiming.miss:.1f} m)")
    return BotPlan(tuple(commands), aiming.template.spec, turret, elev, target.id, aiming.miss, ", ".join(notes))
