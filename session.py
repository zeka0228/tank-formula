"""클라이언트가 게임과 이야기하는 창구 (02 아키텍처).

client/는 GameState를 읽기만 하고, 모든 변경은 session.send(Command)로 한다.
- LocalSession: 같은 PC에서 rules.apply를 직접 부른다 (핫시트). 담당: 에이전트 C.
- RemoteSession: net/client로 호스트와 주고받는다. 담당: 에이전트 E.

LocalSession은 구현됨 (에이전트 C). RemoteSession은 아직 골격이다.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Callable

from core import rules
from core.protocol import Command, Event, FlightDone, Ready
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
    """핫시트 로컬 대전. 담당: 에이전트 C.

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
                 mode: str = "", room: str = "", friendly_fire: bool = True, same_level: bool = False):
        super().__init__()
        self.host = host
        self.port = port
        self.name = name
        self.auto_ready = auto_ready
        # mode, room: 공개 매칭 모드와 커스텀 방 (S-034). 방 코드는 room_info.code로 알 수 있다
        self.net = NetClient(host, port, name, version=version, token=token, session=session,
                             mode=mode, room=room, friendly_fire=friendly_fire, same_level=same_level)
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

    def close(self) -> None:
        self.net.close()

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
