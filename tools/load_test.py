"""호스트 부하 테스트: 가짜 플레이어(봇) 여러 명이 실제 게임처럼 접속해 대전한다.

    python -X utf8 tools/load_test.py --host unicustank.duckdns.org --bots 15 --minutes 60 --prefix LTPC
    python -X utf8 tools/load_test.py --host 127.0.0.1 --bots 4 --minutes 2          # 같은 PC 로컬 호스트로 시험
    python -X utf8 tools/load_test.py --host 127.0.0.1 --force-tls --bots 15 ...      # EC2 안에서 TLS 그대로 붙기

봇 한 명이 하는 일 (게임 화면이 하는 순서 그대로)
1. 회원가입 (이미 있으면 로그인). 요청마다 새 연결을 여는 것도 게임과 같다 (net.client.account_request).
   호스트가 "요청이 너무 잦습니다"(rate)로 거절하면 몇 초 뒤 다시 시도하고, 몇 번 거절됐는지 센다.
2. 메인 화면처럼 프로필, 대전 기록을 한 번 조회한다 (fetch_history).
3. 1대1, 4인 개인전, 2대2 중 하나로 매칭 대기열에 들어간다 (RemoteSession, 게임과 같은 클래스).
4. 내 차례가 오면 사람처럼 몇 초 생각한 뒤 AI 대전 봇(core.ai.plan_turn)과 같은 방법으로
   조준, 이동, 포신 돌리기, 발사를 한다. 일부 턴에는 먼저 길고 복잡한 식(거부되거나 무거운 식)을 쏴 본다.
   매번 새 상수를 넣어 호스트의 식 캐시에 걸리지 않게 하므로, 호스트가 sympy로 식을 새로 분석하는 최악 쪽이다.
5. 판이 끝나면 결과 화면처럼 잠깐 쉬고, 기록을 다시 조회한 뒤 다시 매칭한다. --minutes가 지날 때까지 반복.

재는 것 (클라이언트 쪽)
- 계정 요청, 기록 조회의 성공, 거절(rate) 횟수와 걸린 시간
- 접속 성공, 실패(이유별), 매칭 대기 시간, 끝난 판 수
- ping 왕복 지연(RTT), 발사 → shot_fired(호스트가 식을 검사하고 궤적을 계산해 돌려준 시각) 지연
- 받은 오류(error 메시지)를 코드별로
서버 쪽 CPU, 메모리는 tools/server_monitor.py로 따로 잰다.

결과는 30초마다 한 줄씩 찍고, 끝나면 --out JSON 파일에 모아 쓴다.
봇 닉네임은 --prefix + 두 자리 번호다 (예: LTPC01). 테스트 뒤 tools/load_cleanup.py로 이 계정들을 지운다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import net.client as netclient  # noqa: E402  (경로를 넣은 뒤 불러온다)
from core import ai  # noqa: E402
from core.levels import get_level  # noqa: E402
from core.protocol import (  # noqa: E402
    Drive,
    ErrorMsg,
    Fire,
    FlightDone,
    Login,
    MatchOver,
    MatchStart,
    ShotFired,
    ShotRejected,
    Signup,
    Turret,
)
from core.types import ShotSpec  # noqa: E402
from session import RemoteSession  # noqa: E402

MODES = {"duel": 0.5, "ffa": 0.25, "team": 0.25}   # 매칭 모드 비율 (1대1이 가장 많다고 가정)
TICK = 0.02                 # 봇 루프 주기 (초). 발사 응답 지연을 이 단위로 잰다
REPORT_EVERY = 30.0         # 진행 상황 한 줄 출력 주기 (초)
DRIVE_GAP = 0.1             # Drive 간격 (AI 대전 봇과 같음)
TURRET_STEPS = 9            # 포신을 돌리는 동안 보내는 Turret 수
RETRY_RATE = (3.0, 8.0)     # rate 거절 뒤 다시 시도까지 (초)


# 무거운 식 만들기 ------------------------------------------------------------------
def heavy_formula(rng: random.Random, level: int) -> ShotSpec:
    """그 레벨에서 쓸 수 있는 함수로 만든 길고 복잡한 식 (120자 안). 대부분 비용 한도를 넘어 거부된다.

    사람이 식을 이것저것 넣어 보다가 거부당하는 경우를 흉내 낸다. 상수를 매번 바꿔 호스트 캐시에 걸리지 않는다.
    """
    spec = get_level(level)
    funcs = sorted(spec.funcs)

    def c() -> str:
        return f"{rng.randint(1, 9)}.{rng.randint(1, 9)}" if rng.random() < 0.5 else str(rng.randint(2, 30))

    def gen(d: int) -> str:
        if d <= 0 or rng.random() < 0.2:
            return rng.choice(["t", c(), "t"])
        k = rng.random()
        if funcs and k < 0.35:
            return f"{rng.choice(funcs)}({gen(d - 1)})"
        if spec.allow_pow and k < 0.5:
            return f"({gen(d - 1)})**{rng.randint(2, 3)}"
        if spec.allow_piecewise and k < 0.6:
            return f"where(t<{rng.randint(1, 4)},{gen(d - 1)},{gen(d - 1)})"
        return f"({gen(d - 1)}{rng.choice('+-*')}{gen(d - 1)})"

    def comp() -> str:
        for _ in range(20):
            s = gen(5)
            if len(s) <= 120:
                return s
        return f"{c()}*t"

    return ShotSpec(comp(), comp(), comp() if spec.allow_z else "0")


def pct(values: list[float], p: float) -> float | None:
    """백분위수 (ms 단위로 바꾸지 않은 원래 값). 값이 없으면 None."""
    if not values:
        return None
    s = sorted(values)
    k = min(len(s) - 1, max(0, math.ceil(p / 100.0 * len(s)) - 1))
    return s[k]


def ms(v: float | None) -> float | None:
    return None if v is None else round(v * 1000.0, 1)


class Stats:
    """모든 봇이 함께 쓰는 측정값. 봇 루프(한 스레드)와 일꾼 스레드가 같이 쓰므로 lock을 건다."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.count: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()          # 받은 error 메시지 코드별
        self.fail_reasons: Counter[str] = Counter()    # 접속 실패 이유별
        self.account_lat: list[float] = []
        self.history_lat: list[float] = []
        self.rtt: list[float] = []
        self.fire_lat: list[float] = []
        self.heavy_lat: list[float] = []
        self.queue_wait: list[float] = []
        self.connect_lat: list[float] = []
        self.match_len: list[float] = []
        # 최근 구간(REPORT_EVERY) 값: 진행 줄에 찍고 비운다
        self.win_rtt: list[float] = []
        self.win_fire: list[float] = []

    def add(self, key: str, n: int = 1) -> None:
        with self.lock:
            self.count[key] += n


class Bot:
    """가짜 플레이어 한 명. step(now)를 봇 루프가 TICK마다 부른다."""

    def __init__(self, idx: int, args: argparse.Namespace, stats: Stats, pool: ThreadPoolExecutor,
                 rng: random.Random):
        self.name = f"{args.prefix}{idx:02d}"
        self.args = args
        self.stats = stats
        self.pool = pool
        self.rng = rng
        self.password = args.password
        self.session_key: str | None = None      # 로그인 세션
        self.phase = "start"                     # start, account, menu, history, queue, match, after
        self.wake_at = 0.0                       # 이 시각까지 쉰다
        self.job: Future | None = None
        self.job_started = 0.0
        self.rs: RemoteSession | None = None
        self.mode = "duel"
        self.queued_at = 0.0
        self.connected = False
        self.match_started = 0.0
        self.over_at: float | None = None
        self.planned_turn = -1
        self.plan_job: Future | None = None
        self.queue: list[tuple[float, object]] = []
        self.fire_sent: float | None = None      # 마지막 발사를 보낸 시각 (shot_fired/rejected 지연 계산)
        self.fire_heavy = False
        self.fallback_turn = -1
        self.flight_done_at: tuple[float, int] | None = None
        self.seq = 0
        self.last_rtt_n = 0
        self.plan_ready_at = 0.0
        self._heavy_ids: set[int] = set()        # 이번 턴에 넣은 무거운 식 Fire의 id

    # 일꾼 스레드에서 도는 일 -----------------------------------------------------------
    def _account(self) -> tuple[str, object]:
        """회원가입, 이미 있으면 로그인. (결과 종류, 값)."""
        host, port = self.args.host, self.args.port
        t0 = time.perf_counter()
        res = asyncio.run(netclient.account_request(host, port, Signup(self.name, self.password)))
        if not res.ok and res.code not in ("rate",):
            # 이미 가입한 닉네임 (테스트를 다시 돌림): 로그인
            res = asyncio.run(netclient.account_request(host, port, Login(self.name, self.password)))
        dt = time.perf_counter() - t0
        return ("ok" if res.ok else res.code or "fail", (res, dt))

    def _history(self) -> tuple[str, float]:
        t0 = time.perf_counter()
        try:
            asyncio.run(netclient.fetch_history(self.args.host, self.args.port, self.name, 20))
            return "ok", time.perf_counter() - t0
        except ConnectionError as exc:
            return ("rate" if "잦" in str(exc) else "conn_error"), time.perf_counter() - t0
        except (OSError, asyncio.TimeoutError) as exc:
            return f"io:{type(exc).__name__}", time.perf_counter() - t0

    # 봇 루프 --------------------------------------------------------------------------
    def step(self, now: float) -> None:
        if now < self.wake_at:
            if self.rs is not None:
                self.rs.tick(now)
            return
        getattr(self, f"_p_{self.phase}")(now)

    def _p_start(self, now: float) -> None:
        self.job = self.pool.submit(self._account)
        self.job_started = now
        self.phase = "account"

    def _p_account(self, now: float) -> None:
        if not self.job.done():
            return
        try:
            kind, (res, dt) = self.job.result()
        except Exception as exc:     # 접속 자체 실패
            self.stats.add(f"account_io_{type(exc).__name__}")
            self.phase, self.wake_at = "start", now + self.rng.uniform(*RETRY_RATE)
            return
        with self.stats.lock:
            self.stats.account_lat.append(dt)
            self.stats.count[f"account_{kind}"] += 1
        if kind == "ok":
            self.session_key = res.session
            self.phase, self.wake_at = "menu", now + self.rng.uniform(0.5, 3.0)
        else:
            self.phase, self.wake_at = "start", now + self.rng.uniform(*RETRY_RATE)

    def _p_menu(self, now: float) -> None:
        self.job = self.pool.submit(self._history)
        self.phase = "history"

    def _p_history(self, now: float) -> None:
        if not self.job.done():
            return
        kind, dt = self.job.result()
        with self.stats.lock:
            self.stats.history_lat.append(dt)
            self.stats.count[f"history_{kind}"] += 1
        self._join(now)

    def _join(self, now: float) -> None:
        """매칭 대기열에 들어간다 (모드는 비율대로)."""
        r = self.rng.random()
        acc = 0.0
        for mode, w in MODES.items():
            acc += w
            if r <= acc:
                self.mode = mode
                break
        self.rs = RemoteSession(self.args.host, self.args.port, self.name, session=self.session_key,
                                mode=self.mode)
        self.rs.on_event(lambda ev, now_=None: self._on_event(ev))
        self.rs.net.start()
        self.queued_at = now
        self.connected = False
        self.over_at = None
        self.match_started = 0.0
        self.planned_turn = -1
        self.queue = []
        self.fire_sent = None
        self.flight_done_at = None
        self.phase = "queue"
        self.stats.add(f"join_{self.mode}")

    def _leave(self, now: float, rest: float) -> None:
        if self.rs is not None:
            self.rs.close()
            self.rs = None
        self.phase, self.wake_at = "menu", now + rest

    def _on_event(self, ev: object) -> None:
        now = time.monotonic()
        st = self.stats
        if isinstance(ev, MatchStart):
            with st.lock:
                st.queue_wait.append(now - self.queued_at)
                st.count[f"match_start_{self.mode}"] += 1
            self.match_started = now
            self.phase = "match"
        elif isinstance(ev, (ShotFired, ShotRejected)):
            mine = isinstance(ev, ShotRejected) or (self.rs is not None and ev.shooter == self.rs.my_id)
            if mine and self.fire_sent is not None:
                lat = now - self.fire_sent
                with st.lock:
                    (st.heavy_lat if self.fire_heavy else st.fire_lat).append(lat)
                    if not self.fire_heavy:
                        st.win_fire.append(lat)
                    st.count["shot_rejected" if isinstance(ev, ShotRejected) else "shot_fired"] += 1
                    if self.fire_heavy:
                        st.count["heavy_" + ("rejected" if isinstance(ev, ShotRejected) else "accepted")] += 1
                self.fire_sent = None
            if isinstance(ev, ShotRejected) and not self.fire_heavy and self.rs is not None and self.rs.state:
                # 진짜 식이 거부됨: 마지막 수단 식으로 다시 (AI 봇과 같음)
                s = self.rs.state
                if self.fallback_turn != s.turn_no:
                    self.fallback_turn = s.turn_no
                    self.queue.append((now + 0.5, Fire(self.rs.my_id, ai.FALLBACK.spec, s.turn_no)))
            if isinstance(ev, ShotFired) and self.rs is not None and self.rs.state is not None:
                # 화면이 비행 애니메이션을 다 보여 준 뒤 flight_done을 보낸다
                self.flight_done_at = (now + min(8.0, max(0.3, ev.impact.t)), self.rs.state.turn_no)
        elif isinstance(ev, MatchOver):
            if self.over_at is None:
                self.over_at = now
                with st.lock:
                    st.count["match_over"] += 1
                    if self.match_started:
                        st.match_len.append(now - self.match_started)
        elif isinstance(ev, ErrorMsg):
            with st.lock:
                st.errors[ev.code] += 1

    def _p_queue(self, now: float) -> None:
        rs = self.rs
        rs.tick(now)
        if not self.connected and rs.my_id is not None:
            self.connected = True
            with self.stats.lock:
                self.stats.connect_lat.append(now - self.queued_at)
                self.stats.count["connected"] += 1
        if rs.status == "failed":
            with self.stats.lock:
                self.stats.fail_reasons[rs.last_error or "?"] += 1
                self.stats.count["connect_failed"] += 1
            self._leave(now, self.rng.uniform(3.0, 8.0))
        self._sample_rtt()

    def _p_match(self, now: float) -> None:
        rs = self.rs
        rs.tick(now)
        self._sample_rtt()
        if self.phase != "match" or self.rs is None:
            return
        if self.over_at is not None:
            if now - self.over_at >= 3.5:
                # 결과 화면을 잠깐 보고 메인 화면으로 (호스트가 먼저 연결을 닫는다)
                self._leave(now, self.rng.uniform(self.args.rest_min, self.args.rest_max))
            return
        if rs.status == "failed":
            with self.stats.lock:
                self.stats.fail_reasons[rs.last_error or "?"] += 1
                self.stats.count["match_dropped"] += 1
            self._leave(now, 5.0)
            return
        st = rs.state
        if st is None or rs.my_id is None:
            return
        if self.flight_done_at is not None and now >= self.flight_done_at[0]:
            rs.send(FlightDone(rs.my_id, self.flight_done_at[1]))
            self.flight_done_at = None
        me = rs.my_id
        if st.phase == "aim" and st.turn_player == me and me < len(st.tanks) and st.tank(me).hp > 0:
            if self.planned_turn != st.turn_no:
                self.planned_turn = st.turn_no
                self.queue = []
                think = self.rng.uniform(self.args.think_min, self.args.think_max)
                diff = self.rng.choice(("easy", "normal", "normal", "hard"))
                rng = random.Random(self.rng.random())
                self.plan_job = self.pool.submit(ai.plan_turn, st, me, diff, rng, now)
                self.plan_ready_at = now + think
            if self.plan_job is not None and self.plan_job.done() and now >= self.plan_ready_at:
                self._build_queue(now, st)
                self.plan_job = None
        while self.queue and self.queue[0][0] <= now:
            _, cmd = self.queue.pop(0)
            if isinstance(cmd, Fire):
                self.fire_sent = now
                self.fire_heavy = id(cmd) in self._heavy_ids
                self.stats.add("fire_sent_heavy" if self.fire_heavy else "fire_sent")
            elif isinstance(cmd, Drive):
                self.seq += 1
                cmd = replace(cmd, seq=self.seq)
            rs.send(cmd)

    def _build_queue(self, now: float, st) -> None:
        me = self.rs.my_id
        try:
            plan = self.plan_job.result()
        except Exception:
            self.stats.add("plan_error")
            plan = ai.BotPlan((), ai.FALLBACK.spec, 0.0, 12.0, me, 999.0, "계획 실패")
        q: list[tuple[float, object]] = []
        t = now
        for cmd in plan.commands:
            q.append((t, replace(cmd, player_id=me)))
            t += DRIVE_GAP if isinstance(cmd, Drive) else 0.4
        tank = st.tank(me)
        d = (plan.turret - tank.turret + 180.0) % 360.0 - 180.0
        for i in range(1, TURRET_STEPS + 1):
            k = i / TURRET_STEPS
            q.append((t + 0.9 * k, Turret(me, tank.turret + d * k, tank.elev + (plan.elev - tank.elev) * k)))
        t += 1.5
        self._heavy_ids = set()
        if self.rng.random() < self.args.heavy:
            # 먼저 무거운 식을 한 번 넣어 본다. 대부분 거부되고, 통과하면 그 식이 이번 턴 발사가 된다
            hv = Fire(me, heavy_formula(self.rng, st.level_id), st.turn_no)
            self._heavy_ids.add(id(hv))
            q.append((t, hv))
            t += 1.5
        q.append((t, Fire(me, plan.shot, st.turn_no)))
        self.queue = q

    def _sample_rtt(self) -> None:
        """RemoteSession이 2초마다 잰 ping 왕복 지연 중 새로 생긴 것만 모은다."""
        if self.rs is None:
            return
        rtts = self.rs.net.rtts
        n = len(rtts)
        if n == self.last_rtt_n and n < rtts.maxlen:
            return
        new = list(rtts)[self.last_rtt_n:] if n < rtts.maxlen else list(rtts)[-1:]
        self.last_rtt_n = n
        if new:
            with self.stats.lock:
                self.stats.rtt.extend(new)
                self.stats.win_rtt.extend(new)

    def close(self) -> None:
        if self.rs is not None:
            self.rs.close()
            self.rs = None


def summary(stats: Stats, args: argparse.Namespace, elapsed: float) -> dict:
    with stats.lock:
        def dist(v: list[float]) -> dict:
            return {"n": len(v), "p50_ms": ms(pct(v, 50)), "p95_ms": ms(pct(v, 95)), "p99_ms": ms(pct(v, 99)),
                    "max_ms": ms(max(v) if v else None)}
        return {
            "host": args.host, "port": args.port, "bots": args.bots, "prefix": args.prefix,
            "minutes_planned": args.minutes, "elapsed_s": round(elapsed, 1),
            "counts": dict(stats.count), "errors_by_code": dict(stats.errors),
            "connect_fail_reasons": dict(stats.fail_reasons),
            "ping_rtt": dist(stats.rtt), "fire_to_result": dist(stats.fire_lat),
            "heavy_fire_to_result": dist(stats.heavy_lat), "account_request": dist(stats.account_lat),
            "history_request": dist(stats.history_lat), "connect_to_welcome": dist(stats.connect_lat),
            "queue_wait_s": {"n": len(stats.queue_wait),
                             "p50": round(pct(stats.queue_wait, 50) or 0, 1),
                             "max": round(max(stats.queue_wait), 1) if stats.queue_wait else None},
            "match_len_s": {"n": len(stats.match_len),
                            "p50": round(pct(stats.match_len, 50) or 0, 1),
                            "max": round(max(stats.match_len), 1) if stats.match_len else None},
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="호스트 부하 테스트 (가짜 플레이어 여러 명)")
    ap.add_argument("--host", required=True, help="호스트 주소 (EC2 이름 또는 127.0.0.1)")
    ap.add_argument("--port", type=int, default=7777)
    ap.add_argument("--bots", type=int, default=10, help="봇 수")
    ap.add_argument("--minutes", type=float, default=5.0, help="돌릴 시간 (분)")
    ap.add_argument("--prefix", default="LT", help="봇 닉네임 앞부분 (영문, 숫자, 최대 14자)")
    ap.add_argument("--password", default="loadtest-pw", help="봇 계정 비밀번호 (테스트 전용)")
    ap.add_argument("--ramp", type=float, default=30.0, help="봇을 이 시간(초)에 걸쳐 차례로 켠다")
    ap.add_argument("--think-min", type=float, default=4.0, help="내 차례에 생각하는 최소 시간 (초)")
    ap.add_argument("--think-max", type=float, default=15.0, help="내 차례에 생각하는 최대 시간 (초)")
    ap.add_argument("--rest-min", type=float, default=5.0, help="판이 끝난 뒤 쉬는 최소 시간 (초)")
    ap.add_argument("--rest-max", type=float, default=20.0, help="판이 끝난 뒤 쉬는 최대 시간 (초)")
    ap.add_argument("--heavy", type=float, default=0.3, help="턴마다 무거운 식을 먼저 넣어 볼 확률")
    ap.add_argument("--force-tls", action="store_true",
                    help="같은 PC 주소(127.0.0.1)에도 TLS로 붙는다 (EC2 안에서 돌릴 때. 서버가 TLS만 받으므로)")
    ap.add_argument("--seed", type=int, default=None, help="난수 씨앗")
    ap.add_argument("--out", default=None, help="결과 JSON 파일")
    args = ap.parse_args(argv)
    if not (1 <= args.bots <= 99) or len(args.prefix) > 14:
        ap.error("--bots는 1~99, --prefix는 14자까지")

    if args.force_tls:
        from net.tls import client_context
        netclient.connect_kwargs = lambda host: {"ssl": client_context(), "server_hostname": "tank"}

    rng = random.Random(args.seed)
    stats = Stats()
    pool = ThreadPoolExecutor(max_workers=max(4, args.bots // 2), thread_name_prefix="bot-work")
    bots = [Bot(i + 1, args, stats, pool, random.Random(rng.random())) for i in range(args.bots)]
    start = time.monotonic()
    for i, b in enumerate(bots):
        b.wake_at = start + args.ramp * i / max(1, args.bots)
    end = start + args.minutes * 60.0
    next_report = start + REPORT_EVERY
    print(f"[load] {args.bots}명, {args.minutes}분, 호스트 {args.host}:{args.port}, 닉네임 {args.prefix}01~", flush=True)
    try:
        while True:
            now = time.monotonic()
            if now >= end:
                break
            for b in bots:
                try:
                    b.step(now)
                except Exception as exc:     # 봇 하나의 버그가 테스트 전체를 멈추지 않게
                    stats.add(f"bot_exception_{type(exc).__name__}")
                    b.close()
                    b.phase, b.wake_at = "menu", now + 5.0
            if now >= next_report:
                next_report += REPORT_EVERY
                phases = Counter(b.phase for b in bots)
                with stats.lock:
                    wr, wf = stats.win_rtt, stats.win_fire
                    line = (f"[load] {int(now - start):5d}s  상태 {dict(phases)}  판 끝 {stats.count['match_over']}"
                            f"  발사 {stats.count['shot_fired']}  RTT p50/p95 {ms(pct(wr, 50))}/{ms(pct(wr, 95))} ms"
                            f"  발사응답 p50/p95 {ms(pct(wf, 50))}/{ms(pct(wf, 95))} ms"
                            f"  오류 {dict(stats.errors)}")
                    stats.win_rtt, stats.win_fire = [], []
                print(line, flush=True)
            time.sleep(TICK)
    except KeyboardInterrupt:
        print("[load] 중단", flush=True)
    finally:
        for b in bots:
            b.close()
        pool.shutdown(wait=False, cancel_futures=True)
    result = summary(stats, args, time.monotonic() - start)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
