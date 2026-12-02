"""클라이언트가 게임과 이야기하는 창구 (02 아키텍처).

client/는 GameState를 읽기만 하고, 모든 변경은 session.send(Command)로 한다.
- LocalSession: 같은 PC에서 rules.apply를 직접 부른다 (핫시트). 담당: 에이전트 C.
- AiSession: LocalSession에 봇(core.ai)을 붙인 사람 대 AI 대전 (18 AI 대전).
- RemoteSession: net/client로 호스트와 주고받는다. 담당: 에이전트 E.

LocalSession은 구현됨 (에이전트 C). RemoteSession은 아직 골격이다.
"""

from __future__ import annotations

import random
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable

from core import rules
from core.protocol import Command, Drive, Event, Fire, FlightDone, Ready, Turret
from core.rules import GameState

# Event를 받을 콜백
EventHandler = Callable[[Event], None]


class Session(ABC):
    """LocalSession과 RemoteSession의 공통 인터페이스."""

    def __init__(self) -> None:
        self._handlers: list[EventHandler] = []

    def on_event(self, handler: EventHandler) -> None:
        """Event를 받을 콜백을 등록한다. 등록 순서대로 불린다."""
        self._handlers.append(handler)

    def _emit(self, events: list[Event]) -> None:
        """구현체가 Event를 구독자에게 나눠 줄 때 쓴다."""
        for ev in events:
            for handler in self._handlers:
                handler(ev)

    @property
    @abstractmethod
    def state(self) -> GameState | None:
        """지금 알고 있는 게임 상태. 판이 시작되기 전이면 None."""

    @abstractmethod
    def send(self, cmd: Command) -> None:
        """Command를 보낸다. 결과는 on_event 콜백으로 돌아온다."""

    @abstractmethod
    def tick(self, now: float) -> None:
        """매 프레임 부른다. 제한 시간 처리(로컬)나 수신 메시지 처리(원격)를 한다."""

    def close(self) -> None:
        """연결이나 자원을 정리한다. 기본은 아무것도 하지 않는다."""


class LocalSession(Session):
    """핫시트 오프라인 대전 (예전 이름 로컬 대전). 담당: 에이전트 C.

    한 PC에서 두 사람이 번갈아 조작한다. send(cmd)는 rules.apply를 바로 부르고,
    나온 Event를 등록된 콜백에 직렬화 없이 그대로 넘긴다.

    - 시간: now를 넣지 않으면 time.monotonic()을 쓴다. 테스트는 clock을 바꿔 끼운다.
    - 핫시트에는 화면이 하나뿐이라 flight_done을 한 번만 받아도 모든 플레이어 몫으로 처리한다.
    - start(now)는 모든 플레이어의 ready를 대신 보낸다 (로비 화면이 없을 때 편의용).
    """

    def __init__(self, seed: int, level_id: int, names: list[str],
                 clock: Callable[[], float] | None = None, teams: tuple[int, ...] | None = None,
                 friendly_fire: bool = True):
        super().__init__()
        self.seed = seed
        self.level_id = level_id
        self.names = names
        # 시간 공급자. 기본은 단조 증가 시계 (시스템 시간이 바뀌어도 뒤로 가지 않음)
        self._clock = clock or time.monotonic
        # teams가 있으면 팀전 (S-032). 로컬 4인, 2대2 핫시트도 같은 규칙으로 돈다
        self._state, events = rules.new_match(seed, level_id, names, teams, friendly_fire)
        self._emit(events)

    @property
    def state(self) -> GameState | None:
        """지금 게임 상태. LocalSession은 만들 때부터 상태가 있으므로 None이 되지 않는다."""
        return self._state

    def _apply(self, cmd: Command, now: float) -> None:
        """rules.apply로 상태를 바꾸고 Event를 구독자에게 넘긴다.

        상태를 먼저 바꾼 뒤 Event를 보내므로, 콜백 안에서 state를 읽으면 새 상태가 보인다.
        """
        self._state, events = rules.apply(self._state, cmd, now)
        self._emit(events)

    def send(self, cmd: Command, now: float | None = None) -> None:
        """Command를 적용한다. 결과는 on_event 콜백으로 돌아온다."""
        if now is None:
            now = self._clock()
        if isinstance(cmd, FlightDone):
            # 핫시트: 같은 화면을 보고 있으므로 모든 플레이어의 flight_done으로 본다
            for tank in self._state.tanks:
                self._apply(FlightDone(tank.id, cmd.turn_no), now)
            return
        self._apply(cmd, now)

    def start(self, now: float | None = None) -> None:
        """모든 플레이어의 ready를 보내 판을 시작한다."""
        if now is None:
            now = self._clock()
        for tank in self._state.tanks:
            self._apply(Ready(tank.id), now)

    def tick(self, now: float | None = None) -> None:
        """매 프레임 부른다. 턴 제한 시간과 비행 대기 시간을 처리한다."""
        if now is None:
            now = self._clock()
        self._state, events = rules.advance_time(self._state, now)
        self._emit(events)


# ---------------------------------------------------------------------------
# AiSession (18 AI 대전)
# ---------------------------------------------------------------------------


class AiSession(LocalSession):
    """사람(탱크 0) 대 봇(탱크 1) 대전. 네트워크 없이 이 PC에서만 돈다 (18 AI 대전).

    LocalSession과 같은 규칙으로 돌고, 봇의 차례가 오면 core.ai.plan_turn으로 계획을 세운 뒤
    사람처럼 Command를 시간에 맞춰 하나씩 보낸다 (생각 → 수리 → 차체 돌리기 → 이동 → 포신 돌리기 → 발사).
    한 번에 다 보내지 않는 것은 사람이 화면에서 봇이 움직이는 모습을 볼 수 있게 하려는 것이다.

    - 계획은 별도 스레드에서 세운다 (어려움은 1초 남짓 걸려 화면이 멈추지 않게). GameState는 바꿀 수 없는
      값이라 스레드에 그대로 넘겨도 안전하다. threaded=False면 tick 안에서 바로 세운다 (테스트용).
    - 난수는 (seed, 턴 번호, 난이도)로 만든 random.Random만 쓰므로 같은 판이면 같은 수를 둔다.
    - 계획이 어긋나 발사가 거부되면(있어서는 안 되지만) 마지막 수단 식으로 다시 쏜다. 봇이 턴을 날리지 않게.
    """

    HUMAN_ID = 0
    BOT_ID = 1
    DRIVE_GAP = 0.1          # Drive 하나를 보내는 간격 (초). Drive.dt와 같게 해 실제 속도로 보이게
    TURRET_TIME = 0.9        # 포신을 목표 각도까지 돌리는 데 쓰는 시간 (초)
    TURRET_STEPS = 9         # 그동안 보내는 Turret 수
    AIM_PAUSE = 0.6          # 포신을 다 돌리고 쏘기 전 잠깐 멈춤 (초)

    def __init__(self, seed: int, level_id: int, difficulty: str, player_name: str = "플레이어",
                 clock: Callable[[], float] | None = None, threaded: bool = True):
        from core import ai

        self.difficulty = difficulty
        self.skill = ai.skill_of(difficulty)
        names = [player_name or "플레이어", f"AI {self.skill.name}"]   # 화면이 내 카드에 "(나)"를 붙인다
        super().__init__(seed, level_id, names, clock)
        self.threaded = threaded
        self._planned_turn = 0              # 계획을 세우기 시작한 턴 번호
        self._result: tuple | None = None   # (턴 번호, 계획 core.ai.BotPlan 또는 None, 오류). 스레드가 한 번에 채운다
        self._queue: list[tuple[float, Command]] = []   # (보낼 시각, Command)
        self._turn_started = 0.0
        self._fired_turn = 0
        self.last_note = ""                 # 봇이 이번 턴에 한 일 (로그용)
        ai.warm_up(level_id)                # 식 틀을 미리 컴파일 (스레드에서 sympy를 처음 돌리지 않게)
        # 봇은 바로 준비 완료. 사람이 Space(ready)를 누르면 판이 시작된다
        self._apply(Ready(self.BOT_ID), self._clock())

    @property
    def is_ai(self) -> bool:
        """화면이 AI 대전인지 알 때 쓴다 (결과 창 문구 등)."""
        return True

    def tick(self, now: float | None = None) -> None:
        """제한 시간 처리(LocalSession) 뒤에 봇 차례면 봇을 움직인다."""
        if now is None:
            now = self._clock()
        super().tick(now)
        self._bot_step(now)

    def send(self, cmd: Command, now: float | None = None) -> None:
        """사람의 Command. 봇 몫의 Command를 사람이 대신 보내지 못하게 막는다 (flight_done은 모두의 몫)."""
        if getattr(cmd, "player_id", self.HUMAN_ID) == self.BOT_ID and not isinstance(cmd, FlightDone):
            return
        super().send(cmd, now)

    # 봇 --------------------------------------------------------------------------
    def _bot_step(self, now: float) -> None:
        st = self._state
        if st.phase != "aim" or st.turn_player != self.BOT_ID or st.tank(self.BOT_ID).hp <= 0:
            return
        if self._planned_turn != st.turn_no:
            self._start_plan(st, now)
        result = self._result
        if result is None or result[0] != st.turn_no:
            return          # 아직 생각 중
        if not self._queue and self._fired_turn != st.turn_no:
            self._build_queue(st, now, result[1])
        while self._queue and self._queue[0][0] <= now:
            _, cmd = self._queue.pop(0)
            self._send_bot(cmd, now)

    def _start_plan(self, st: GameState, now: float) -> None:
        """이번 턴 계획을 세우기 시작한다."""
        from core import ai

        self._planned_turn = st.turn_no
        self._result = None
        self._queue = []
        self._turn_started = now
        rng = random.Random(f"{st.seed}:{st.turn_no}:{self.difficulty}")

        turn_no = st.turn_no

        def work() -> None:
            # 지난 턴의 늦은 결과가 이번 턴 계획을 덮지 않게 턴 번호를 함께 넣는다 (튜플 하나를 한 번에 바꿔 끼움)
            try:
                self._result = (turn_no, ai.plan_turn(st, self.BOT_ID, self.difficulty, rng, now), None)
            except Exception as exc:       # 계획이 실패해도 판은 계속 (마지막 수단 식으로 쏜다)
                self._result = (turn_no, None, exc)

        if self.threaded:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def _build_queue(self, st: GameState, now: float, plan) -> None:
        """계획을 시각이 붙은 Command 줄로 바꾼다. 생각하는 시간(skill.think)이 지난 뒤부터 보낸다."""
        from core import ai

        if plan is None:        # 계획 실패: 포신을 조금 들고 마지막 수단 식
            plan = ai.BotPlan((), ai.FALLBACK.spec, 0.0, 12.0, self.HUMAN_ID, 999.0, "계획 실패")
        self.last_note = plan.note
        t = max(now, self._turn_started + self.skill.think)
        queue: list[tuple[float, Command]] = []
        for cmd in plan.commands:
            queue.append((t, cmd))
            t += self.DRIVE_GAP if isinstance(cmd, Drive) else 0.4
        # 포신은 지금 각도에서 목표 각도까지 나눠서 돌린다 (한 번에 휙 돌지 않게)
        me = st.tank(self.BOT_ID)
        t0, e0 = me.turret, me.elev
        dturret = (plan.turret - t0 + 180.0) % 360.0 - 180.0
        for i in range(1, self.TURRET_STEPS + 1):
            k = i / self.TURRET_STEPS
            queue.append((t + self.TURRET_TIME * k, Turret(self.BOT_ID, t0 + dturret * k, e0 + (plan.elev - e0) * k)))
        t += self.TURRET_TIME + self.AIM_PAUSE
        queue.append((t, Fire(self.BOT_ID, plan.shot, st.turn_no)))
        self._queue = queue

    def _send_bot(self, cmd: Command, now: float) -> None:
        """봇의 Command를 규칙에 넣는다. 발사가 거부되면 마지막 수단 식으로 한 번 더 쏜다."""
        from core import ai

        before = self._state.turn_no
        self._state, events = rules.apply(self._state, cmd, now)
        self._emit(events)
        if isinstance(cmd, Fire):
            self._fired_turn = before
            if self._state.phase == "aim" and self._state.turn_no == before:
                self._state, events = rules.apply(self._state, Fire(self.BOT_ID, ai.FALLBACK.spec, before), now)
                self._emit(events)


# ---------------------------------------------------------------------------
# DemoSession (시연 게임, S-078)
# ---------------------------------------------------------------------------


class DemoSession(AiSession):
    """발표용 시연 게임: 대본(core.demo.SCRIPT)대로 도는 AI 대전 (S-078).

    - 판: 대본의 seed, 레벨 5, 대본 체력. AI가 먼저 쏜다.
    - AI 차례: 계획을 세우지 않고 대본의 이동, 포신 각, 식을 그대로 BotPlan으로 만들어 AiSession과 같은 속도로 보낸다.
    - 내 차례: 차례가 오면 내 탱크도 대본대로 움직이고 차체를 돌린다. 그동안과 그 뒤에도 사람의 이동(WASD),
      차체·포탑 돌리기는 받지 않는다 (미리 계산한 식이 맞으려면 위치와 방향이 대본과 같아야 해서).
      다 움직인 뒤에만 발사를 받고, demo_hint()가 그 라운드의 식을 돌려준다 (화면이 회색 예시로 띄움).
    - 수리(R)는 언제나 받는다. 라운드 4에 AI가 포신을 부순 뒤 사람이 직접 고치는 것이 시연 순서다.
    - 대본이 끝난 뒤(라운드 6부터, 사람이 다른 식을 쏴서 판이 길어진 경우)는 보통 AI 대전(어려움)처럼 돈다.
    """

    START_PAUSE = 0.9        # 내 차례가 시작되고 움직이기 전 잠깐 (차례 알림 글이 보이는 동안)
    YAW_STEPS = 6            # 차체를 돌릴 때 나눠 보내는 Aim 수 (한 번에 휙 돌지 않게)
    YAW_TIME = 0.6           # 그동안 걸리는 시간 (초)

    def __init__(self, player_name: str = "플레이어", clock: Callable[[], float] | None = None,
                 threaded: bool = True, script=None):
        from core import demo

        self.script = script or demo.SCRIPT
        super().__init__(seed=self.script.seed, level_id=demo.LEVEL, difficulty="hard", player_name=player_name,
                         clock=clock, threaded=threaded)
        # AiSession이 만든 판을 시연 판(대본 체력, 긴 턴 시간, AI 먼저)으로 바꿔 끼운다
        self.names = [player_name or "플레이어", "AI"]
        self._state = demo.new_state(self.script, self.names)
        self._my_queue: list[tuple[float, Command]] = []
        self._my_planned = 0                # 내 대본 이동을 시작한 턴 번호
        self._my_ready = 0                  # 내 대본 이동을 마친 턴 번호 (이 턴에는 발사와 예시를 받는다)
        self._apply(Ready(self.BOT_ID), self._clock())

    @property
    def is_demo(self) -> bool:
        """화면이 시연 게임인지 알 때 쓴다 (회색 예시를 대본 식으로)."""
        return True

    def _script_turn(self, st: GameState | None = None):
        from core import demo
        st = st or self._state
        return demo.turn_script(self.script, st) if st.phase in ("aim", "flying") else None

    def demo_hint(self) -> dict[str, str] | None:
        """지금 보여 줄 회색 예시 식. 내 차례이고 대본 이동을 마쳤을 때만, 아니면 None."""
        from core import demo
        st = self._state
        if st.phase != "aim" or st.turn_player != self.HUMAN_ID or self._my_ready != st.turn_no:
            return None
        ts = self._script_turn(st)
        return demo.hint_texts(ts) if ts is not None else None

    def demo_round(self) -> int:
        """지금 라운드 (1~5가 대본, 그 뒤는 6 이상)."""
        from core import demo
        return demo.round_of(self._state.turn_no)

    def send(self, cmd: Command, now: float | None = None) -> None:
        """사람의 Command. 대본 동안 이동, 차체·포탑 돌리기는 버리고, 대본 이동이 끝나기 전 발사도 버린다."""
        st = self._state
        pid = getattr(cmd, "player_id", self.HUMAN_ID)
        if pid == self.HUMAN_ID and self._script_turn(st) is not None:
            if isinstance(cmd, (Drive, Aim, Turret)):
                return
            if isinstance(cmd, Fire) and self._my_ready != st.turn_no:
                return
        super().send(cmd, now)

    def tick(self, now: float | None = None) -> None:
        if now is None:
            now = self._clock()
        super().tick(now)
        self._my_step(now)

    # AI 차례: 대본을 계획으로 ---------------------------------------------------------
    def _start_plan(self, st: GameState, now: float) -> None:
        from core import ai, demo

        ts = self._script_turn(st)
        if ts is None:
            super()._start_plan(st, now)      # 대본이 끝났으면 보통 AI
            return
        self._planned_turn = st.turn_no
        self._queue = []
        self._turn_started = now
        cmds = tuple(demo.move_commands(self.BOT_ID, ts, st.ack_seqs[self.BOT_ID] if st.ack_seqs else 0))
        plan = ai.BotPlan(cmds, ts.shot, ts.turret, ts.elev, self.HUMAN_ID, 0.0,
                          f"시연 라운드 {demo.round_of(st.turn_no)}")
        self._result = (st.turn_no, plan, None)

    # 내 차례: 대본 이동 ----------------------------------------------------------------
    def _yaw_steps(self, t: float, yaw0: float, yaw1: float) -> list[tuple[float, Command]]:
        """yaw0에서 yaw1까지 짧은 쪽으로 YAW_STEPS번에 나눠 돌리는 Aim 줄 (마지막 값이 정확히 yaw1)."""
        d = (yaw1 - yaw0 + 180.0) % 360.0 - 180.0
        out = []
        for i in range(1, self.YAW_STEPS + 1):
            k = i / self.YAW_STEPS
            yaw = yaw1 if i == self.YAW_STEPS else yaw0 + d * k
            out.append((t + self.YAW_TIME * k, Aim(self.HUMAN_ID, yaw)))
        return out

    def _my_step(self, now: float) -> None:
        from core import demo

        st = self._state
        if st.phase != "aim" or st.turn_player != self.HUMAN_ID:
            return
        ts = self._script_turn(st)
        if ts is None:
            return
        if self._my_planned != st.turn_no:
            # 대본 이동을 시각이 붙은 Command 줄로: 차체 돌리기(나눠서) → 앞으로 → 쏠 방향으로 차체 돌리기(나눠서)
            self._my_planned = st.turn_no
            me = st.tank(self.HUMAN_ID)
            t = now + self.START_PAUSE
            queue: list[tuple[float, Command]] = []
            yaw = me.yaw
            for cmd in demo.move_commands(self.HUMAN_ID, ts, st.ack_seqs[self.HUMAN_ID] if st.ack_seqs else 0):
                if isinstance(cmd, Aim):
                    queue += self._yaw_steps(t, yaw, cmd.yaw)
                    t += self.YAW_TIME + 0.2
                    yaw = cmd.yaw
                else:
                    t += self.DRIVE_GAP
                    queue.append((t, cmd))
            self._my_queue = queue
        while self._my_queue and self._my_queue[0][0] <= now:
            _, cmd = self._my_queue.pop(0)
            self._apply(cmd, now)        # 사람 몫이지만 대본이 보내는 것이라 send의 거름망을 거치지 않는다
        if not self._my_queue:
            self._my_ready = st.turn_no


# ---------------------------------------------------------------------------
# RemoteSession (에이전트 E)
# ---------------------------------------------------------------------------
# 아래 import는 RemoteSession에서만 쓴다. net은 session을 import하지 않으므로 순환이 없다.
import math  # noqa: E402
import queue  # noqa: E402
from dataclasses import replace  # noqa: E402

from core.protocol import (  # noqa: E402
    Aim,
    Drive,
    ErrorMsg,
    MatchOver,
    MatchStart,
    ItemsUpdate,
    PlayerLeft,
    Profile,
    QueueStatus,
    Reward,
    RoomInfo,
    RoomMode,
    RoomReady,
    RoomSettings,
    RoomStart,
    ShotFired,
    Stats,
    StatsRequest,
    TankStateUpdate,
    Turn,
    Turret,
    Welcome,
)
from core.types import TankState, Vec3  # noqa: E402
from net.client import NetClient, NetStatus  # noqa: E402


class RemoteSession(Session):
    """호스트에 접속한 온라인 대전. 예측 보정과 보간 포함. 담당: 에이전트 E.

    호스트가 게임 상태의 유일한 원본이다. 이 클래스는 받은 Event로 GameState 사본을 만들고
    client/가 그 사본을 읽는다 (LocalSession과 같은 인터페이스).

    - 내 탱크: drive를 보내는 즉시 rules.apply로 사본에 미리 적용한다 (예측).
      tank_state를 받으면 호스트 위치에서 시작해 ack_seq 뒤의 drive만 다시 적용한다 (보정, 07 · 지연 예산).
    - 다른 탱크: 받은 tank_state를 시각과 함께 쌓아 두고, 100 ms 전 시점을 두 스냅샷 사이에서 보간해 보여 준다.
    - 네트워크 수신은 별도 스레드(NetClient)에서 하고, tick(now)에서 화면 스레드로 꺼내 처리한다.
      그래서 on_event 콜백은 항상 tick을 부른 스레드(화면 스레드)에서 불린다.
    - auto_ready가 True면 welcome을 받자마자 ready를 보낸다 (온라인에는 로비 화면이 없어서, S-014).
    """

    INTERP_DELAY = 0.1      # 다른 탱크 보간 지연 (초)
    SNAP_DISTANCE = 1.0     # 보정 전후 차이가 이보다 크면 "튐"으로 센다 (m)

    def __init__(self, host: str, port: int, name: str, token: str | None = None,
                 auto_ready: bool = True, version: str = "dev", session: str | None = None,
                 mode: str = "", room: str = "", friendly_fire: bool = True, same_level: bool = False,
                 party: str = ""):
        super().__init__()
        self.host = host
        self.port = port
        self.name = name
        self.auto_ready = auto_ready
        # mode, room: 공개 매칭 모드와 커스텀 방 (S-034). 방 코드는 room_info.code로 알 수 있다
        self.net = NetClient(host, port, name, version=version, token=token, session=session,
                             mode=mode, room=room, friendly_fire=friendly_fire, same_level=same_level,
                             party=party)
        self.my_id: int | None = None
        self.profile = None                  # Profile 메시지 (DB 전적)
        self.stats = None                    # 마지막 Stats 메시지
        self.queue_status = None             # 매칭 대기 안내 (QueueStatus). 판이 시작되면 None
        self.reward = None                   # 판이 끝난 뒤 받은 경험치 (Reward)
        self.room_info = None                # 커스텀 방 안내 (RoomInfo, S-034)
        self.status = "connecting"           # connecting / connected / disconnected / failed
        self.snaps = 0                       # 보정 때 1 m 넘게 튄 횟수 (측정용)
        self.last_error: str | None = None   # 마지막으로 받은 오류 안내 (접속 실패 이유 표시용)
        self._state: GameState | None = None
        self._auth_me: TankState | None = None   # 호스트가 마지막으로 알려 준 내 탱크
        self._pending: list = []             # 아직 ack 안 된 drive/aim Command
        self._my_turret: tuple[float, float] | None = None   # 이번 턴에 내가 정한 포탑 각, 높낮이 (S-041)
        self._interp: dict[int, list[tuple[float, Vec3, float]]] = {}   # id → [(받은 시각, pos, yaw)]

    # 연결 ----------------------------------------------------------------------
    def connect(self, timeout: float = 6.0) -> bool:
        """접속해서 welcome을 기다린다. 받으면 True. my_id가 정해진다."""
        self.net.start()
        ok = self.net.wait_welcome(timeout)
        self.tick(time.monotonic())   # welcome, profile을 처리해 my_id를 채운다
        return ok and self.my_id is not None

    @property
    def token(self) -> str | None:
        """재접속 토큰 (welcome에서 받음)."""
        return self.net.token

    @property
    def rtt(self) -> float | None:
        """가장 최근 왕복 지연 (초)."""
        return self.net.rtt

    def close(self, leave: bool = True) -> None:
        """연결을 닫는다. leave면 스스로 나간다고 먼저 알린다 (판 중이면 상대가 바로 승리, B-024)."""
        self.net.close(leave)

    # Session 인터페이스 ----------------------------------------------------------
    @property
    def state(self) -> GameState | None:
        """받은 Event로 만든 상태 사본. match_start 전이면 None."""
        return self._state

    def send(self, cmd: Command) -> None:
        """Command를 호스트로 보낸다. 내 drive와 aim은 사본에 미리 적용한다."""
        self.net.send(cmd)
        if isinstance(cmd, (Drive, Aim, Turret)) and self._can_predict(cmd.player_id):
            # aim은 seq가 없어 다시 적용할 수 없으므로 보정 목록에는 drive만 남긴다
            if isinstance(cmd, Drive):
                self._pending.append(cmd)
            self._state = self._predict(self._state, cmd)
            if isinstance(cmd, Turret):
                me = self._state.tanks[cmd.player_id]
                self._my_turret = (me.turret, me.elev)

    def room_ready(self, ready: bool) -> None:
        """커스텀 방 대기실에서 준비 완료(True) / 준비 취소(False) (S-068)."""
        self.net.send(RoomReady(bool(ready)))

    def room_settings(self, settings) -> None:
        """커스텀 방의 판 설정을 바꾼다 (방장만, S-068). 바뀐 값은 room 안내로 돌아온다."""
        self.net.send(RoomSettings(settings))

    def room_start(self) -> None:
        """커스텀 방 방장의 게임 시작 (S-076). 다른 모두가 준비 완료가 아니면 호스트가 not_ready로 거절한다."""
        self.net.send(RoomStart())

    def room_mode(self, mode: str, friendly_fire: bool = True) -> None:
        """커스텀 방의 대전 모드를 바꾼다 (방장만, S-076). 바뀐 모드는 room 안내로 돌아온다."""
        self.net.send(RoomMode(mode, bool(friendly_fire)))

    def request_stats(self) -> None:
        """내 통계를 요청한다. 답은 self.stats에 들어온다."""
        self.net.send(StatsRequest())

    def tick(self, now: float) -> None:
        """받은 메시지를 처리하고 다른 탱크 위치를 보간한다. 매 프레임 부른다."""
        while True:
            try:
                recv_at, item = self.net.inbox.get_nowait()
            except queue.Empty:
                break
            self._on_message(recv_at, item)
        self._interpolate(now)

    # 수신 처리 ---------------------------------------------------------------------
    def _on_message(self, recv_at: float, msg) -> None:
        """메시지 하나로 사본을 고치고, Event면 구독자에게 넘긴다."""

        if isinstance(msg, NetStatus):
            self._on_status(msg)
            return
        if isinstance(msg, Welcome):
            self.my_id = msg.player_id
            if self.auto_ready:
                self.net.send(Ready(msg.player_id))
            return
        if isinstance(msg, Profile):
            self.profile = msg
            return
        if isinstance(msg, Stats):
            self.stats = msg
            return
        if isinstance(msg, RoomInfo):
            self.room_info = msg
            self._emit([msg])
            return
        if isinstance(msg, QueueStatus):
            self.queue_status = msg
            self._emit([msg])
            return
        if isinstance(msg, Reward):
            self.reward = msg
            # 경험치가 바뀌었으니 가지고 있던 profile도 새 값으로 맞춘다 (메인 화면 표시용)
            if self.profile is not None:
                self.profile = replace(self.profile, level=msg.level, xp=msg.xp)
                if msg.ranked and msg.mmr:
                    self.profile = replace(self.profile, mmr=msg.mmr)
            self._emit([msg])
            return

        if isinstance(msg, ErrorMsg):
            self.last_error = msg.message

        st = self._state
        if isinstance(msg, MatchStart):
            n = len(msg.tanks)
            # match_start에는 turn_no가 없다. 바로 뒤에 오는 turn이 채운다 (그 전까지 0).
            self._state = GameState(
                seed=msg.seed, level_id=msg.level_id, tanks=tuple(msg.tanks),
                turn_player=msg.turn_player, turn_no=0, phase="aim", ack_seqs=(0,) * n,
                teams=tuple(msg.teams), friendly_fire=msg.friendly_fire, out_turn=(0,) * n,
                team_last=(-1,) * ((max(msg.teams) + 1) if msg.teams else n),
                settings=msg.settings,   # 커스텀 방 판 설정 (S-068): 최대 체력, 연료, 비용 한도, 턴 시간
            )
            self._pending.clear()
            self.queue_status = None
            self._auth_me = msg.tanks[self.my_id] if self.my_id is not None and self.my_id < n else None
            self._interp = {t.id: [(recv_at, t.pos, t.yaw)] for t in msg.tanks}
        elif st is None:
            pass   # 판 시작 전에 온 Event (오류 안내 등)는 사본 없이 그대로 넘긴다
        elif isinstance(msg, Turn):
            self._my_turret = None
            if msg.player != self.my_id:
                self._pending.clear()
            self._state = replace(st, phase="aim", turn_player=msg.player, turn_no=msg.turn_no,
                                  deadline=None, flight_acks=frozenset(), effects=tuple(msg.effects))
        elif isinstance(msg, TankStateUpdate):
            self._on_tank_state(recv_at, msg)
        elif isinstance(msg, ShotFired):
            tanks = list(st.tanks)
            for d in msg.damages:
                tanks[d.id] = replace(tanks[d.id], hp=d.hp)
            self._state = replace(st, tanks=tuple(tanks), phase="flying")
            if self._auth_me is not None:
                hp = tanks[self._auth_me.id].hp
                self._auth_me = replace(self._auth_me, hp=hp)
        elif isinstance(msg, ItemsUpdate):
            # 아이템 드롭 (15): 호스트가 통째로 보내므로 그대로 바꿔 끼운다. 회복이면 HP도 맞춘다
            tanks = list(st.tanks)
            if msg.picked is not None and 0 <= msg.picked.tank_id < len(tanks):
                tanks[msg.picked.tank_id] = replace(tanks[msg.picked.tank_id], hp=msg.picked.hp)
            self._state = replace(st, tanks=tuple(tanks), items=tuple(msg.items), boosts=tuple(msg.boosts))
            if self._auth_me is not None and msg.picked is not None and msg.picked.tank_id == self._auth_me.id:
                self._auth_me = replace(self._auth_me, hp=msg.picked.hp)
        elif isinstance(msg, PlayerLeft):
            # 나간 플레이어의 탱크는 격파된 것으로 (S-034)
            if 0 <= msg.id < len(st.tanks):
                tanks = list(st.tanks)
                tanks[msg.id] = replace(tanks[msg.id], hp=0)
                self._state = replace(st, tanks=tuple(tanks))
        elif isinstance(msg, MatchOver):
            self._state = replace(st, phase="over", winner=msg.winner)
        self._emit([msg])

    def _on_status(self, status) -> None:
        """연결 상태 변화를 기록하고, 화면에 띄울 수 있게 ErrorMsg로 넘긴다."""
        self.status = status.kind
        if status.kind == "disconnected":
            self._emit([ErrorMsg("disconnected", status.message)])
        elif status.kind == "failed":
            self.last_error = self.last_error or status.message
            self._emit([ErrorMsg("failed", f"접속 실패: {status.message}")])

    def _on_tank_state(self, recv_at: float, msg) -> None:
        """tank_state 처리. 내 탱크는 보정, 다른 탱크는 보간 버퍼에 쌓는다."""

        st = self._state
        assert st is not None
        tank = replace(st.tanks[msg.id], pos=tuple(msg.pos), yaw=msg.yaw, fuel=msg.fuel,
                       turret=msg.turret, elev=msg.elev)
        if msg.id == self.my_id:
            if self._my_turret is not None:
                # 방향키를 누르는 동안 호스트 값이 늦게 와도 포신이 뒤로 튀지 않게, 내가 정한 값을 유지한다.
                # 호스트도 같은 rules로 같은 값을 만든다.
                tank = replace(tank, turret=self._my_turret[0], elev=self._my_turret[1])
            before = st.tanks[msg.id].pos
            self._auth_me = tank
            # ack_seq까지는 호스트가 반영했다. 그 뒤의 입력만 다시 적용한다.
            self._pending = [c for c in self._pending if c.seq > msg.ack_seq]
            new = _with_tank(st, tank)
            for cmd in self._pending:
                new = self._predict(new, cmd)
            self._state = new
            if math.dist(before, new.tanks[msg.id].pos) > self.SNAP_DISTANCE:
                self.snaps += 1
        else:
            buf = self._interp.setdefault(msg.id, [])
            buf.append((recv_at, tuple(msg.pos), msg.yaw))
            del buf[:-20]   # 오래된 스냅샷은 버린다
            # 연료는 바로 반영, 위치는 _interpolate가 정한다
            # 포탑 각과 높낮이도 바로 반영한다 (보간하지 않음, S-041)
            self._state = _with_tank(st, replace(st.tanks[msg.id], fuel=msg.fuel, turret=msg.turret,
                                                 elev=msg.elev))

    # 예측과 보간 -------------------------------------------------------------------
    def _can_predict(self, player_id: int) -> bool:
        st = self._state
        return (st is not None and self.my_id is not None and player_id == self.my_id
                and st.phase == "aim" and st.turn_player == self.my_id)

    @staticmethod
    def _predict(state: GameState, cmd) -> GameState:
        """rules.apply로 입력 하나를 사본에 적용한다. 거부되면 사본은 그대로다.

        사본의 deadline은 None이라 apply 안의 advance_time이 턴을 넘기지 않는다.
        아이템 줍기(15)는 예측하지 않는다: 탱크의 위치, 방향, 연료, 포탑만 가져오고 HP, 아이템,
        수리 횟수는 호스트가 보내는 items, module_state 메시지로만 바꾼다. 예측이 어긋나 아이템이
        화면에서 사라졌다 다시 생기는 일을 막는다.
        """
        new, _ = rules.apply(state, cmd, 0.0)
        pid = getattr(cmd, "player_id", None)
        if not isinstance(pid, int) or not 0 <= pid < len(new.tanks):
            return new
        t = new.tanks[pid]
        moved = replace(state.tanks[pid], pos=t.pos, yaw=t.yaw, fuel=t.fuel, turret=t.turret, elev=t.elev)
        return replace(_with_tank(state, moved), ack_seqs=new.ack_seqs)

    def _interpolate(self, now: float) -> None:
        """다른 탱크를 now - 100 ms 시점 위치로 놓는다."""
        st = self._state
        if st is None:
            return
        render_t = now - self.INTERP_DELAY
        tanks = list(st.tanks)
        changed = False
        for tid, buf in self._interp.items():
            if tid == self.my_id or not buf or tid >= len(tanks):
                continue
            pos, yaw = _sample(buf, render_t)
            if pos != tanks[tid].pos or yaw != tanks[tid].yaw:
                tanks[tid] = replace(tanks[tid], pos=pos, yaw=yaw)
                changed = True
        if changed:
            self._state = replace(st, tanks=tuple(tanks))


def _with_tank(state: GameState, tank) -> GameState:
    """tanks에서 tank.id 자리만 바꾼 새 상태."""
    tanks = list(state.tanks)
    tanks[tank.id] = tank
    return replace(state, tanks=tuple(tanks))


def _lerp_angle(a: float, b: float, k: float) -> float:
    """각도(도)를 짧은 쪽으로 보간한다. 359 → 1은 2도만 돈다."""
    d = (b - a + 180.0) % 360.0 - 180.0
    return (a + d * k) % 360.0


def _sample(buf: list[tuple[float, Vec3, float]], t: float) -> tuple[Vec3, float]:
    """시각 t의 (pos, yaw)를 스냅샷 목록에서 선형 보간한다.

    t가 첫 스냅샷보다 이르면 첫 값, 마지막보다 늦으면 마지막 값 (앞질러 추측하지 않음).
    """
    if t <= buf[0][0]:
        return buf[0][1], buf[0][2]
    if t >= buf[-1][0]:
        return buf[-1][1], buf[-1][2]
    for (t0, p0, y0), (t1, p1, y1) in zip(buf, buf[1:]):
        if t0 <= t <= t1:
            k = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            pos = tuple(a + (b - a) * k for a, b in zip(p0, p1))
            return pos, _lerp_angle(y0, y1, k)
    return buf[-1][1], buf[-1][2]
