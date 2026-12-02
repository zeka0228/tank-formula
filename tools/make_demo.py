"""시연 게임 대본 만들기 (S-078). core/demo.py의 SCRIPT를 계산해 출력한다.

    python -X utf8 tools/make_demo.py [--seed N] [--tries K]

하는 일 (라운드 1~5, AI가 먼저):
    1. AI 차례: 몇 가지 이동 후보(상대를 기준으로 옆, 비스듬히, 3~5 m)를 실제 규칙(rules.apply)으로 굴려 보고,
       그 자리에서 포신 각을 훑어 "맞히는 조준"(라운드 2, 4) 또는 "8 m 넘게 빗나가는 조준"(나머지)을 찾는다.
       라운드 2의 명중은 부위 파손이 없는 것(차체), 라운드 4의 명중은 포신 파손이 나는 것으로 고른다.
    2. 내 차례: 이동 후보를 굴린 뒤, 그 자리에서 상대를 바라보게 차체를 돌리고(포탑 0, 높낮이 0)
       레벨 k 함수만 쓴 식 틀의 계수를 훑어 실제 시뮬레이터에서 상대에 명중하는 값을 찾는다.
       맞는 범위가 있으면 그 가운데 값을 써서 아주 작은 수치 차이에도 빗나가지 않게 한다.
    3. 마지막으로 체력을 "내 앞 네 발 피해 합보다 크고 다섯 발 합 이하"로 정해, 레벨 5 식으로 끝나게 한다.

결과는 tests/test_demo.py가 DemoSession으로 처음부터 끝까지 다시 굴려 확인한다.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import demo, formula, levels, rules  # noqa: E402
from core.demo import BOT_ID, HUMAN_ID, DemoScript, TurnScript  # noqa: E402
from core.protocol import Fire, FlightDone, Ready, ShotFired, Turret  # noqa: E402
from core.rules import GameState  # noqa: E402
from core.types import ShotSpec  # noqa: E402

NOW = 0.0
BIG_HP = 1000            # 대본을 찾는 동안은 아무도 격파되지 않게 체력을 크게 둔다


def bearing(src, dst) -> float:
    """src에서 dst를 보는 수평 방향 (도, yaw 규칙)."""
    return math.degrees(math.atan2(dst[2] - src[2], dst[0] - src[0])) % 360.0


def run(state: GameState, cmds) -> GameState:
    for c in cmds:
        state, _ = rules.apply(state, c, NOW)
    return state


def try_fire(state: GameState, pid: int, spec: ShotSpec, turret: float, elev: float):
    """(turret, elev)로 돌리고 쏴 본 결과 (상태, ShotFired 또는 None)."""
    s, _ = rules.apply(state, Turret(pid, turret, elev), NOW)
    s, events = rules.apply(s, Fire(pid, spec, s.turn_no), NOW)
    fired = next((e for e in events if isinstance(e, ShotFired)), None)
    return s, fired


def finish_turn(state: GameState) -> GameState:
    """비행 끝 알림을 모두 보내 다음 차례로."""
    for t in state.tanks:
        state, _ = rules.apply(state, FlightDone(t.id, state.turn_no), NOW)
    return state


def hit_info(fired: ShotFired | None, target: int):
    """(맞혔는지, 피해, 부위 파손 이름). 도탄은 맞힌 것으로 치지 않는다."""
    if fired is None or fired.impact.kind != "tank" or fired.impact.tank_id != target:
        return False, 0, ""
    if fired.armor is not None and fired.armor.ricochet:
        return False, 0, ""
    dmg = sum(d.amount for d in fired.damages if d.id == target)
    module = fired.armor.module if fired.armor is not None else ""
    return dmg > 0, dmg, module


def miss_ok(state: GameState, fired: ShotFired | None, shooter: int, target: int) -> bool:
    """빗나감 조건: 땅에 떨어지고, 누구도 다치지 않고, 상대에서 8~16 m (그럴듯하게 아깝게)."""
    if fired is None or fired.impact.kind != "terrain" or fired.damages:
        return False
    t = state.tank(target)
    d = math.dist(fired.impact.pos, (t.pos[0], t.pos[1] + 1.0, t.pos[2]))
    return 8.0 <= d <= 16.0


# ---------------------------------------------------------------------------
# AI 조준
# ---------------------------------------------------------------------------

# 라운드마다 AI가 쓰는 식 (봇의 식 틀과 같은 포물선 종류)
AI_SHOTS = (
    ShotSpec("20*t", "-5*t**2"),
    ShotSpec("20*t", "-5*t**2"),
    ShotSpec("15*t", "10*sin(t) - 5*t"),
    ShotSpec("20*t", "-5*t**2"),
    ShotSpec("30*t", "-5*t**2"),
)


def ai_aim(state: GameState, k: int):
    """AI 라운드 k의 (turret, elev, 결과)를 찾는다. 없으면 None."""
    me = state.tank(BOT_ID)
    target = state.tank(HUMAN_ID)
    spec = AI_SHOTS[k - 1]
    base = (bearing(me.pos, target.pos) - me.yaw + 180.0) % 360.0 - 180.0
    want_hit = k in demo.HIT_ROUNDS
    good: dict[str, list[tuple[float, float]]] = {}   # 부위 파손 이름 → 조건을 만족한 (포탑 각 차이, 높낮이)

    def scan(dts, els):
        for dt in dts:
            for el in els:
                _, fired = try_fire(state, BOT_ID, spec, base + dt, el)
                if want_hit:
                    ok, _dmg, module = hit_info(fired, HUMAN_ID)
                    if ok:
                        good.setdefault(module, []).append((round(dt, 2), round(el, 2)))
                elif miss_ok(state, fired, BOT_ID, HUMAN_ID):
                    good.setdefault("", []).append((round(dt, 2), round(el, 2)))

    scan([x * 0.5 for x in range(-12, 13)], [x * 0.5 for x in range(-10, 101)])
    step = 0.5
    if k == demo.REPAIR_ROUND and good:
        # 포신은 작아서 성긴 격자로는 잘 안 잡힌다. 맞은 자리 둘레를 0.1도 간격으로 다시 훑는다
        pts = [p for v in good.values() for p in v]
        good.clear()
        dts = sorted({round(p[0] + d * 0.1, 2) for p in pts for d in range(-5, 6)})
        els = sorted({round(p[1] + d * 0.1, 2) for p in pts for d in range(-5, 6)})
        scan(dts, els)
        step = 0.1
    if want_hit:
        # 라운드 2는 부위 파손 없이 (차체), 라운드 4는 포신 > 조준경 > 궤도 순으로 고친다고 보여 줄 부위
        order = ("barrel", "turret", "tracks") if k == demo.REPAIR_ROUND else ("",)
    else:
        order = ("",)
    for module in order:
        pts = good.get(module, [])
        if not pts:
            continue
        gs = set(pts)

        # 조건을 만족하는 점 중 이웃(± 한 칸)도 만족하는 점이 많은 곳 (가장자리를 피함)
        def score(p):
            dt, el = p
            return sum((round(dt + a, 2), round(el + b, 2)) in gs for a in (-step, 0, step) for b in (-step, 0, step))

        dt, el = max(pts, key=lambda p: (score(p), -abs(p[0]), -abs(p[1] - 20)))
        if want_hit and score((dt, el)) < 5:
            continue
        return base + dt, el, spec
    return None


# ---------------------------------------------------------------------------
# 내 식
# ---------------------------------------------------------------------------


def frange(a: float, b: float, step: float):
    n = int(round((b - a) / step))
    return [round(a + i * step, 4) for i in range(n + 1)]


def fmt(v: float) -> str:
    """계수를 식에 넣을 글로: 정수면 정수, 아니면 소수 한 자리."""
    r = round(v, 1)
    return str(int(r)) if r == int(r) else f"{r:.1f}"


def my_templates(k: int, dist: float, dy: float):
    """레벨 k 식 틀: (계수 → ShotSpec 함수, 바깥 계수 후보, 안쪽 계수 후보). 안쪽 계수는 맞는 범위의 가운데를 고른다."""
    if k == 1:
        # 직선: 앞으로 20, 위로 b (한 자리 소수). 높이 차만큼 기울인다
        return (lambda a, b: ShotSpec(fmt(a) + "*t", fmt(b) + "*t"), [20.0, 25.0, 15.0],
                frange(-4.0, 4.0, 0.1))
    if k == 2:
        # 포물선: 앞으로 a, 위로 b*t - 5*t**2
        return (lambda a, b: ShotSpec(fmt(a) + "*t", fmt(b) + "*t - 5*t**2"), [20.0, 15.0, 25.0],
                frange(0.0, 30.0, 0.1))
    if k == 3:
        # 삼각함수: 앞으로 a, 위로 b*sin(t) (t = pi에서 다시 0으로 내려오는 아치). a는 거리/pi 근처
        a0 = dist / math.pi
        return (lambda b, a: ShotSpec(fmt(a) + "*t", fmt(b) + "*sin(t)"), [10.0, 12.0, 8.0, 14.0, 6.0, 16.0],
                frange(a0 * 0.75, a0 * 1.25, 0.1))
    if k == 4:
        # 3D: 옆으로 6*sin(t) 만큼 휘었다가 t = pi에 다시 가운데로. 위로는 포물선. a는 거리/pi 근처
        a0 = round(dist / math.pi, 1)
        return (lambda a, b: ShotSpec(fmt(a) + "*t", fmt(b) + "*t - 5*t**2", "6*sin(t)"),
                frange(a0 - 0.6, a0 + 0.6, 0.1), frange(5.0, 30.0, 0.1))
    # 구간 함수: 1초 동안 곧게 솟았다가 그 뒤로 포물선으로 내리꽂기
    return (lambda a, c: ShotSpec(fmt(a) + "*t", f"where(t < 1, 10*t, 10 - {fmt(c)}*(t - 1)**2)"),
            [20.0, 18.0, 22.0, 16.0, 24.0, 15.0, 25.0], frange(0.5, 15.0, 0.1))


def solve_mine(state: GameState, k: int):
    """내 라운드 k: 지금 자리(차체는 이미 상대를 봄, 포탑 0, 높낮이 0)에서 맞는 식. (spec, 피해, 맞는 폭) 또는 None."""
    me = state.tank(HUMAN_ID)
    tgt = state.tank(BOT_ID)
    dist = math.hypot(tgt.pos[0] - me.pos[0], tgt.pos[2] - me.pos[2])
    make, outer, inner = my_templates(k, dist, tgt.pos[1] - me.pos[1])
    lv = levels.get_level(k)
    best = None
    for a in outer:
        run_ = []
        runs = []
        for b in inner:
            spec = make(a, b)
            # 그 레벨 함수만 썼는지 (비용은 시연 판 레벨 5 한도 45로 본다)
            c = formula.compile_shot(spec, replace(lv, cost_cap=levels.get_level(demo.LEVEL).cost_cap))
            if isinstance(c, list):
                ok = False
            else:
                _, fired = try_fire(state, HUMAN_ID, spec, 0.0, 0.0)
                ok, dmg, _m = hit_info(fired, BOT_ID)
            if ok:
                run_.append((b, dmg))
            elif run_:
                runs.append(run_)
                run_ = []
        if run_:
            runs.append(run_)
        if runs:
            r = max(runs, key=len)
            b, dmg = r[len(r) // 2]
            cand = (make(a, b), dmg, len(r))
            if best is None or len(r) > best[2]:
                best = cand
            if len(r) >= 5:
                return best
    return best if best and best[2] >= 3 else None


# ---------------------------------------------------------------------------
# 이동 후보
# ---------------------------------------------------------------------------


def move_options(state: GameState, pid: int, k: int):
    """(heading, steps) 후보. 상대를 기준으로 옆과 비스듬히, 라운드마다 번갈아 왼쪽 오른쪽."""
    me = state.tank(pid)
    other = state.tank(1 - pid)
    b = bearing(me.pos, other.pos)
    side = 1 if (k + pid) % 2 else -1
    out = []
    for off in (90, 60, 120, 45, 135):
        for s in (side, -side):
            for steps in (8, 10, 6):
                out.append(((b + s * off) % 360.0, steps))
    return out


def moved_ok(before: GameState, after: GameState, pid: int, steps: int) -> bool:
    """실제로 대본 거리의 80% 넘게 움직였는지 (막혀서 제자리면 다른 후보)."""
    a, b = before.tank(pid).pos, after.tank(pid).pos
    return math.hypot(a[0] - b[0], a[2] - b[2]) >= 0.8 * steps * demo.STEP_M and after.tank(pid).hp > 0


def build(seed: int, verbose: bool = True) -> DemoScript | None:
    script = DemoScript(seed=seed, hp=BIG_HP, ai=(), me=())
    state = demo.new_state(script, ["나", "AI"])
    state, _ = rules.apply(state, Ready(HUMAN_ID), NOW)
    state, _ = rules.apply(state, Ready(BOT_ID), NOW)
    ai_turns, my_turns, my_dmg = [], [], []
    for k in range(1, demo.ROUNDS + 1):
        # AI 차례
        assert state.turn_player == BOT_ID and demo.round_of(state.turn_no) == k
        found = None
        for heading, steps in move_options(state, BOT_ID, k):
            ts0 = TurnScript(round(heading, 1), steps, 0.0, 0.0, 0.0, ShotSpec("0", "0"))
            s1 = run(state, demo.move_commands(BOT_ID, ts0)[:-1])
            if not moved_ok(state, s1, BOT_ID, steps):
                continue
            face = round(s1.tank(BOT_ID).yaw, 1)
            aim = ai_aim(s1, k)
            if aim is None:
                continue
            turret, elev, spec = aim
            found = TurnScript(round(heading, 1), steps, face, round(turret, 2), round(elev, 2), spec)
            break
        if found is None:
            if verbose:
                print(f"seed {seed}: AI 라운드 {k} 실패")
            return None
        state = run(state, demo.move_commands(BOT_ID, found))
        state, fired = try_fire(state, BOT_ID, found.shot, found.turret, found.elev)
        if verbose:
            print(f"  AI {k}: {found} → {fired.impact.kind} {[(d.id, d.amount) for d in fired.damages]}"
                  f" {fired.armor.module if fired.armor else ''}")
        ai_turns.append(found)
        state = finish_turn(state)

        # 내 차례
        assert state.turn_player == HUMAN_ID
        found = None
        # 수리 라운드에는 움직이지 않는다 (궤도가 부서졌어도 대본이 어긋나지 않게)
        options = [(state.tank(HUMAN_ID).yaw, 0)] if k == demo.REPAIR_ROUND else move_options(state, HUMAN_ID, k)
        for heading, steps in options:
            ts0 = TurnScript(round(heading, 1), steps, 0.0, 0.0, 0.0, ShotSpec("0", "0"))
            s1 = run(state, demo.move_commands(HUMAN_ID, ts0)[:-1])
            if steps and not moved_ok(state, s1, HUMAN_ID, steps):
                continue
            face = round(bearing(s1.tank(HUMAN_ID).pos, s1.tank(BOT_ID).pos), 1)
            s2 = run(s1, [demo.Aim(HUMAN_ID, face)])
            if k == demo.REPAIR_ROUND:
                s2, _ = rules.apply(s2, rules.Repair(HUMAN_ID), NOW)    # 시연에서 수리한 뒤 쏜다
            sol = solve_mine(s2, k)
            if sol is None:
                continue
            spec, dmg, width = sol
            found = TurnScript(round(heading, 1), steps, face, 0.0, 0.0, spec)
            break
        if found is None:
            if verbose:
                print(f"seed {seed}: 내 라운드 {k} 실패")
            return None
        state = run(state, demo.move_commands(HUMAN_ID, found))
        if k == demo.REPAIR_ROUND:
            state, _ = rules.apply(state, rules.Repair(HUMAN_ID), NOW)
        state, fired = try_fire(state, HUMAN_ID, found.shot, 0.0, 0.0)
        ok, dmg, _ = hit_info(fired, BOT_ID)
        assert ok
        my_dmg.append(dmg)
        if verbose:
            print(f"  나 {k}: {found} → {dmg} (cost {fired.cost})")
        my_turns.append(found)
        state = finish_turn(state)
    # 체력: 앞 네 발 합보다 크고 다섯 발 합 이하인 가장 둥근 값
    lo, hi = sum(my_dmg[:4]) + 1, sum(my_dmg)
    hp = next((v for step in (50, 25, 10, 5, 1) for v in range(math.ceil(lo / step) * step, hi + 1, step)), hi)
    if verbose:
        print(f"  피해 {my_dmg} → 체력 {hp}")
    return DemoScript(seed=seed, hp=hp, ai=tuple(ai_turns), me=tuple(my_turns))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--tries", type=int, default=30)
    args = p.parse_args()
    for seed in range(args.seed, args.seed + args.tries):
        print(f"seed {seed}")
        script = build(seed)
        if script is not None:
            print(repr(script))
            return
    print("대본을 찾지 못했습니다")


if __name__ == "__main__":
    main()
