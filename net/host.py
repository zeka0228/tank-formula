"""호스트 권위 서버 (07 네트워크). 담당: 에이전트 E.

asyncio TCP 서버. 접속, 턴과 제한 시간, Command 검증과 rules.apply, Event 방송, 재접속.
화면이 없고 core/와 sympy만 쓴다 (EC2에서 실행).

흐름:
1. 클라이언트가 접속해 hello를 보내면 자리(Slot)를 주고 welcome {player_id, token}을 보낸다.
   자리는 먼저 매칭 대기열에 들어가고, 대기 중에는 queue 안내를 받는다.
2. 레벨이 비슷한 사람이 판 인원(기본 2명)만큼 모이면 방(Room)을 만들고 rules.new_match로 판을 연다
   (07 · 레벨 매칭, core/progression.pick_group). 판 레벨은 참가자 중 가장 낮은 레벨이다.
3. 모두 ready를 보내면 rules가 match_start, turn을 낸다. 이후 Command는 rules.apply로 처리한다.
4. 0.05초마다 방마다 rules.advance_time을 불러 턴 제한 시간과 비행 대기를 처리한다.
5. match_over가 나오면 DB에 남기고 경험치(reward)를 알린 뒤, 잠깐 기다렸다가 그 방의 연결을 닫는다.
   --keep이 아니면 판 하나로 호스트가 끝나고, --keep이면 방 여러 개를 동시에 돌리며 계속 받는다.

부정 방지 (07 · 연결 끊김과 부정 방지):
- Command의 player_id는 믿지 않고 접속별 id로 덮어쓴다 (S-001).
- 발사는 수식 문자열만 받고 rules가 다시 컴파일, 비용 계산, 시뮬레이션을 한다.
- drive는 초당 30개까지만 받는다 (dt 0.1초 상한은 rules가 검사).

DB(에이전트 F의 Store)는 선택이다. 모든 Store 호출은 _db()로 감싸서, DB가 실패해도
게임은 계속된다. Store 쓰기는 Store 안의 전용 스레드가 처리한다 (10 데이터베이스).
"""

from __future__ import annotations

import asyncio
import dataclasses
import hmac
import logging
import secrets
import subprocess
import time
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from core import progression, rules
from core.protocol import (
    Account,
    CLIENT_TYPES,
    Command,
    DevSetXp,
    Drive,
    ErrorMsg,
    Event,
    Fire,
    FuncCount,
    Hello,
    History,
    HistoryRequest,
    LevelProgress,
    Login,
    MatchOver,
    MatchStart,
    MatchSummary,
    Message,
    Ping,
    Pong,
    Profile,
    ProfileUpdate,
    ProtocolError,
    QueueStatus,
    Ready,
    Reward,
    ShotFired,
    ShotRejected,
    Signup,
    Stats,
    StatsRequest,
    Turn,
    Welcome,
)
from core.rules import GameState
from net.framing import STREAM_LIMIT, read_message, set_nodelay, write_message

log = logging.getLogger("tank.host")

# 수치 (07 네트워크)
TICK_INTERVAL = 0.05        # advance_time 주기 (초), 20 Hz
RECONNECT_WINDOW = 60.0     # 끊긴 플레이어가 돌아올 수 있는 시간 (초)
HELLO_TIMEOUT = 10.0        # 접속 후 hello를 기다리는 시간 (초)
DRIVE_RATE_LIMIT = 30       # drive 초당 최대 개수
MAX_BAD_MESSAGES = 20       # 형식이 틀린 메시지를 이만큼 보내면 연결을 끊는다
LINGER_AFTER_OVER = 3.0     # match_over 뒤 연결을 닫기 전 기다리는 시간 (초)
MAX_PROBE_PINGS = 100       # hello 전에 답해 주는 ping 수 (지연 측정 전용 접속)
NAME_MIN, NAME_MAX = 2, 16  # 닉네임 길이 (10 데이터베이스 · players)
MAX_WAITING = 16            # --keep 호스트의 매칭 대기열 최대 인원
ACCOUNT_TYPES = (Signup, Login, ProfileUpdate, DevSetXp)   # hello 없이도 받는 계정 요청 (S-030)
MAX_ROOMS = 8               # 동시에 돌리는 방(판) 최대 개수 (t4g.micro 한 대 기준 넉넉한 값, 추측)


def code_version() -> str:
    """git 커밋 앞 7자리. git이 없거나 저장소가 아니면 'unknown'."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True, timeout=2,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class NullStore:
    """DB를 쓰지 않을 때 (또는 F의 Store가 준비되기 전) 쓰는 가짜 저장소. 아무것도 하지 않는다."""

    def upsert_player(self, nickname: str, token: str) -> int | None:
        return None

    def progress(self, player_id: int) -> list[tuple[int, int, int]]:
        return []

    def player_xp(self, player_id: int) -> int:
        return 0

    def match_rewards(self, match_id: int) -> list[tuple[int, int, int, int]]:
        return []

    def start_match(self, seed: int, level_id: int, players: list[Any], host_version: str) -> int | None:
        return None

    def record_shot(self, *args: Any, **kwargs: Any) -> None:
        return None

    def end_match(self, *args: Any, **kwargs: Any) -> None:
        return None

    def log_event(self, *args: Any, **kwargs: Any) -> None:
        return None


# ---------------------------------------------------------------------------
# 접속과 자리
# ---------------------------------------------------------------------------


class Conn:
    """TCP 연결 하나. 보내기는 전용 큐 + 쓰기 태스크 하나로 순서를 보장한다."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if isinstance(peer, tuple) else str(peer)
        self.slot: Slot | None = None
        self.out: asyncio.Queue[Message | None] = asyncio.Queue()
        self.seq = 0                      # 보내는 메시지 번호 (봉투 seq)
        self.closed = False
        self.bad_messages = 0
        self.drive_times: deque[float] = deque()   # 최근 1초 안의 drive 도착 시각
        self.last_error: str | None = None         # 마지막으로 보낸 error 코드 (hello 거절 로그용)
        self.writer_task = asyncio.get_running_loop().create_task(self._write_loop())

    def send(self, msg: Message) -> None:
        """보낼 메시지를 큐에 넣는다. 닫힌 연결이면 버린다."""
        if isinstance(msg, ErrorMsg):
            self.last_error = msg.code
        if not self.closed:
            self.out.put_nowait(msg)

    async def _write_loop(self) -> None:
        """큐에서 꺼내 한 줄씩 쓴다. None을 받으면 남은 것을 보낸 뒤 연결을 닫는다."""
        try:
            while True:
                msg = await self.out.get()
                if msg is None:
                    break
                self.seq += 1
                await write_message(self.writer, msg, self.seq)
        except (ConnectionError, ProtocolError) as exc:
            log.info("보내기 실패 %s: %s", self.peer, exc)
        finally:
            self.closed = True
            try:
                self.writer.close()
            except Exception:  # 이미 닫힌 소켓
                pass

    def close(self) -> None:
        """남은 메시지를 보낸 뒤 연결을 닫는다."""
        if not self.closed:
            self.out.put_nowait(None)
            self.closed = True


@dataclass
class Slot:
    """플레이어 자리 하나.

    대기열에 있을 때 id는 대기 순번이고, 방(Room)에 들어가면 그 판의 탱크 id가 된다.
    """

    id: int
    name: str
    token: str                            # 재접속 토큰 (원문은 호스트 메모리에만)
    conn: Conn | None = None
    db_id: Any = None                     # Store가 준 player id (DB 없으면 None)
    pending_ready: bool = False           # 판이 만들어지기 전에 받은 ready
    disconnected_at: float | None = None  # 끊긴 시각 (monotonic)
    xp: int = 0                           # 누적 경험치 (DB 없으면 0)
    level: int = 1                        # xp로 계산한 레벨
    queued_at: float = 0.0                # 대기열에 들어온 시각 (monotonic)
    room: "Room | None" = None            # 들어간 방. 대기 중이면 None
    last_queue_info: tuple | None = None  # 마지막으로 보낸 queue 안내 (같은 내용을 반복해 보내지 않게)


class Room:
    """판 하나. slots의 순서가 탱크 id다.

    호스트는 방을 여러 개 동시에 돌릴 수 있다 (--keep일 때). 방마다 GameState와 DB 판 id가 따로 있다.
    """

    def __init__(self, slots: list[Slot], level_id: int):
        self.slots = slots
        self.level_id = level_id
        self.state: GameState | None = None
        self.match_id: Any = None             # Store가 준 판 id
        self.over_at: float | None = None     # match_over를 보낸 시각


# ---------------------------------------------------------------------------
# 호스트
# ---------------------------------------------------------------------------


class Host:
    """대기열과 방(판)을 관리하는 호스트.

    - 접속한 사람은 먼저 대기열에 들어간다. 매칭 규칙(core/progression.pick_group)에 맞는
      players명이 모이면 방을 만들어 판을 시작한다.
    - level_id를 주면 모든 판을 그 레벨로 하고 레벨 차이를 보지 않는다 (먼저 온 순서로 묶음, 시험용).
      None이면 레벨이 비슷한 사람끼리 묶고 판 레벨은 가장 낮은 참가자 레벨이다.
    - keep이 아니면 판 하나만 하고 끝난다 (예전 동작). keep이면 방을 여러 개 동시에 돌리고 계속 받는다.

    테스트에서는 port=0으로 띄우고 self.port로 실제 포트를 읽는다.
    시간 상수(reconnect_window 등)는 테스트에서 줄일 수 있게 인스턴스 속성으로 둔다.
    """

    def __init__(self, port: int = 7777, bind: str = "0.0.0.0", level_id: int | None = None,
                 seed: int | None = None, players: int = 2, store: Any = None,
                 keep: bool = False, clock: Callable[[], float] = time.monotonic, dev_key: str | None = None):
        if players < 2:
            raise ValueError("플레이어는 2명 이상이어야 합니다")
        self.port = port
        self.bind = bind
        self.level_id = level_id              # 고정 레벨. None이면 레벨 매칭
        self.fixed_seed = seed
        self.capacity = players               # 판 하나의 인원
        self.store = store if store is not None else NullStore()
        self.keep = keep
        self.clock = clock
        self.dev_key = dev_key or None        # 개발자 모드 열쇠 (S-030). None이면 dev_set_xp를 받지 않는다
        self.version = code_version()
        # 테스트에서 줄일 수 있는 시간 값
        self.reconnect_window = RECONNECT_WINDOW
        self.hello_timeout = HELLO_TIMEOUT
        self.linger = LINGER_AFTER_OVER

        self.queue: list[Slot] = []           # 매칭 대기열 (먼저 온 순서)
        self.rooms: list[Room] = []           # 진행 중인 방
        self.matches_played = 0
        self.done = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    # 예전 단일 판 구조와 같은 이름으로 읽기 (테스트와 로그용) -------------------------
    @property
    def slots(self) -> list[Slot]:
        """대기열과 모든 방의 자리를 합친 목록."""
        return list(self.queue) + [s for room in self.rooms for s in room.slots]

    @property
    def state(self) -> GameState | None:
        """첫 번째 방의 상태. 방이 없으면 None."""
        return self.rooms[0].state if self.rooms else None

    @property
    def match_id(self) -> Any:
        """첫 번째 방의 DB 판 id."""
        return self.rooms[0].match_id if self.rooms else None

    # 시작과 종료 ---------------------------------------------------------------
    async def start(self) -> None:
        """서버 소켓을 열고 시간 처리 태스크를 시작한다."""
        self._server = await asyncio.start_server(
            self._on_connect, self.bind, self.port, limit=STREAM_LIMIT,
        )
        self.port = self._server.sockets[0].getsockname()[1]
        self._spawn(self._tick_loop())
        level = f"레벨 {self.level_id} 고정" if self.level_id is not None else "레벨 매칭"
        log.info("호스트 시작: %s:%d, %s, 판당 %d명, 버전 %s",
                 self.bind, self.port, level, self.capacity, self.version)

    async def serve(self) -> None:
        """start 후 판이 끝날 때까지 기다린다."""
        await self.start()
        try:
            await self.done.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        """서버와 모든 연결을 닫는다."""
        if self._server is not None:
            self._server.close()
        for slot in self.slots:
            if slot.conn is not None:
                slot.conn.close()
        for task in list(self._tasks):
            task.cancel()
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            except (asyncio.TimeoutError, Exception):
                pass
        self.done.set()

    def _spawn(self, coro) -> asyncio.Task:
        """태스크를 만들고 끝날 때 목록에서 빼도록 한다 (참조를 잃어 GC되지 않게)."""
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # DB ------------------------------------------------------------------------
    def _db(self, method: str, *args: Any) -> Any:
        """Store 메서드를 부른다. 없거나 실패하면 기록만 하고 None (게임은 계속)."""
        fn = getattr(self.store, method, None)
        if fn is None:
            return None
        try:
            return fn(*args)
        except NotImplementedError:
            return None  # F의 Store가 아직 stub
        except Exception:
            log.exception("DB 호출 실패: %s", method)
            return None

    def _log(self, kind: str, slot: "Slot | None" = None, conn: "Conn | None" = None,
             room: "Room | None" = None, **data: Any) -> None:
        """디버깅용 이벤트 로그 (DB event_log). 자리, 연결, 방에서 닉네임, 주소, 판 번호를 채운다.

        큐에 넣기만 하므로 게임 루프를 기다리게 하지 않고, 실패해도 게임은 계속된다.
        비밀번호, 세션, 토큰 원문은 넘기지 않는다 (Store도 이름으로 한 번 더 가린다).
        """
        fn = getattr(self.store, "log_event", None)
        if fn is None:
            return
        if conn is None and slot is not None:
            conn = slot.conn
        if room is None and slot is not None:
            room = slot.room
        try:
            fn(kind,
               player_id=slot.db_id if slot is not None else None,
               nickname=slot.name if slot is not None else data.pop("nickname", None),
               match_id=room.match_id if room is not None else data.pop("match_id", None),
               peer=conn.peer if conn is not None else None,
               **data)
        except Exception:
            log.exception("이벤트 로그 실패: %s", kind)

    def _log_hello(self, conn: "Conn", hello: Hello) -> None:
        """hello를 받아들인 뒤: 재접속이면 reconnect, 아니면 매칭 대기 시작(queue_join)."""
        slot = conn.slot
        if slot is None:
            return
        if hello.token:
            self._log("reconnect", slot=slot, conn=conn)
            return
        room = slot.room
        self._log("queue_join", slot=slot, conn=conn, version=hello.version, level=slot.level, xp=slot.xp,
                  logged_in=bool(hello.session), queue_size=len(self.queue),
                  matched_now=room is not None)

    def _log_events(self, room: "Room", events: list[Event], sender: "Slot | None") -> None:
        """판 안의 기록: 턴, 발사 결과, 거부, 판 시작과 종료, 오류. drive, aim처럼 잦은 것은 남기지 않는다."""
        st = room.state
        for ev in events:
            if isinstance(ev, Turn):
                who = room.slots[ev.player] if 0 <= ev.player < len(room.slots) else None
                self._log("turn", slot=who, room=room, turn_no=ev.turn_no, tank=ev.player,
                          seconds=round(ev.deadline, 1))
            elif isinstance(ev, ShotFired):
                shooter = room.slots[ev.shooter] if 0 <= ev.shooter < len(room.slots) else None
                self._log("shot_fired", slot=shooter, room=room, turn_no=st.turn_no if st else None,
                          shot=ev.shot, cost=ev.cost, yaw=ev.yaw, impact=ev.impact,
                          damages=[{"tank": d.id, "nickname": room.slots[d.id].name if d.id < len(room.slots) else None,
                                    "amount": d.amount, "hp": d.hp} for d in ev.damages])
            elif isinstance(ev, ShotRejected):
                self._log("shot_rejected", slot=sender, room=room, level="warn",
                          errors=[{"component": e.component, "code": e.code, "message": e.message}
                                  for e in ev.errors])
            elif isinstance(ev, MatchStart):
                self._log("match_start", room=room, seed=ev.seed, level_id=ev.level_id,
                          tanks=[{"id": t.id, "nickname": t.name, "hp": t.hp, "pos": t.pos} for t in ev.tanks],
                          teams=ev.teams, friendly_fire=ev.friendly_fire)
            elif isinstance(ev, MatchOver):
                self._log("match_over", room=room, winner=ev.winner,
                          winner_nickname=room.slots[ev.winner].name if ev.winner is not None else None,
                          detail=ev, final_hp={s.name: st.tanks[s.id].hp for s in room.slots} if st else None)
            elif isinstance(ev, ErrorMsg):
                self._log("game_error", slot=sender, room=room, level="warn", code=ev.code, message=ev.message)

    # 접속 처리 -----------------------------------------------------------------
    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """새 연결: hello를 받아 자리를 주고, 끊길 때까지 메시지를 읽는다."""
        set_nodelay(writer)
        conn = Conn(reader, writer)
        self._tasks.add(conn.writer_task)
        conn.writer_task.add_done_callback(self._tasks.discard)
        log.info("접속: %s", conn.peer)
        self._log("connect", conn=conn)
        try:
            first = await self._wait_hello(conn)
            if first is None:
                return
            if not isinstance(first, Hello):
                conn.send(ErrorMsg("bad_hello", "첫 메시지는 hello여야 합니다"))
                self._log("hello_rejected", conn=conn, level="warn", code="bad_hello", got=type(first).type)
                return
            if not self._accept_hello(conn, first):
                self._log("hello_rejected", conn=conn, level="warn", nickname=first.name.strip(),
                          code=conn.last_error, version=first.version, reconnect=bool(first.token))
                return
            self._log_hello(conn, first)
            await self._read_loop(conn)
        except ConnectionError:
            pass
        finally:
            slot = conn.slot
            room = slot.room if slot is not None else None
            phase = room.state.phase if room is not None and room.state is not None else (
                "queue" if slot is not None else "no_slot")
            self._log("disconnect", slot=slot, conn=conn, phase=phase)
            self._on_disconnect(conn)
            conn.close()

    async def _wait_hello(self, conn: Conn) -> Message | None:
        """첫 메시지를 기다린다. hello 전에 온 ping에는 pong, history_request에는 history로 답한다 (조회 전용 연결).

        자리를 차지하지 않고 왕복 지연만 재는 접속을 허용하기 위함이다. ping은 MAX_PROBE_PINGS개까지.
        시간 초과나 형식 오류면 오류를 보내고 None.
        """
        for _ in range(MAX_PROBE_PINGS + 1):
            try:
                _, msg = await asyncio.wait_for(read_message(conn.reader), self.hello_timeout)
            except asyncio.TimeoutError:
                conn.send(ErrorMsg("timeout", "hello를 받지 못해 연결을 끊습니다"))
                return None
            except ProtocolError as exc:
                conn.send(ErrorMsg(exc.code, f"잘못된 메시지: {exc.message}"))
                return None
            if isinstance(msg, HistoryRequest):
                # 메인 화면의 프로필, 대전 기록 조회: 자리를 차지하지 않고 답만 한다
                conn.send(self._history(msg))
                continue
            if isinstance(msg, ACCOUNT_TYPES):
                # 회원가입, 로그인, 프로필 편집, 개발자 경험치 (S-030): 자리 없이 답만 한다
                conn.send(self._account(msg, conn))
                continue
            if not isinstance(msg, Ping):
                return msg
            conn.send(Pong(msg.client_time, self.clock()))
        conn.send(ErrorMsg("bad_hello", "hello 없이 ping이 너무 많습니다"))
        return None

    def _accept_hello(self, conn: Conn, hello: Hello) -> bool:
        """hello 처리. 새 자리(대기열) 또는 재접속. 받아들이면 True."""
        if hello.token:
            slot = next((s for s in self.slots if s.token == hello.token), None)
            if slot is None:
                conn.send(ErrorMsg("bad_token", "재접속 토큰이 맞지 않습니다"))
                return False
            self._reattach(slot, conn)
            return True

        name = hello.name.strip()
        if not NAME_MIN <= len(name) <= NAME_MAX:
            conn.send(ErrorMsg("bad_name", f"닉네임은 {NAME_MIN}~{NAME_MAX}자여야 합니다"))
            return False
        if self.keep:
            full = len(self.queue) >= MAX_WAITING
        else:
            # 한 판만 하는 호스트: 판이 만들어졌거나 대기열이 정원만큼 찼으면 받지 않는다
            full = bool(self.rooms) or self.matches_played > 0 or len(self.queue) >= self.capacity
        if full:
            conn.send(ErrorMsg("full", "이미 판이 시작되었거나 자리가 없습니다"))
            return False
        if any(s.name == name for s in self.slots):
            conn.send(ErrorMsg("name_taken", "같은 닉네임이 이미 있습니다"))
            return False
        # 가입한 닉네임은 로그인 세션이 맞아야 한다 (S-030). 가입하지 않은 닉네임은 예전처럼 손님으로 받는다
        if self._db("session_status", name, hello.session) == "bad":
            conn.send(ErrorMsg("login_required", "가입한 닉네임입니다. 로그인한 뒤 접속해 주세요"))
            return False

        slot = Slot(id=len(self.queue), name=name, token=secrets.token_hex(16), conn=conn,
                    queued_at=self.clock())
        conn.slot = slot
        self.queue.append(slot)
        slot.db_id = self._db("upsert_player", name, slot.token)
        if slot.db_id is not None:
            xp = self._db("player_xp", slot.db_id)
            slot.xp = int(xp) if isinstance(xp, int) else 0
        slot.level = progression.level_for_xp(slot.xp)
        conn.send(Welcome(slot.id, slot.token))
        self._send_profile(slot)
        log.info("입장: %s → 대기 '%s' 레벨 %d (대기 %d명)", conn.peer, name, slot.level, len(self.queue))

        self._try_match()
        self._send_queue_info()
        return True

    def _send_profile(self, slot: Slot) -> None:
        """welcome 직후 profile (DB의 레벨별 전적과 경험치). DB가 없으면 빈 목록, 레벨 1."""
        progress = self._db("progress", slot.db_id) if slot.db_id is not None else None
        items = tuple(LevelProgress(int(a), int(b), int(c)) for a, b, c in (progress or []))
        if slot.conn is not None:
            slot.conn.send(Profile(slot.name, items, level=slot.level, xp=slot.xp))

    def _reattach(self, slot: Slot, conn: Conn) -> None:
        """재접속: 같은 자리로 돌려놓고 지금 상태를 다시 보낸다."""
        old = slot.conn
        if old is not None and old is not conn:
            old.slot = None   # 옛 연결이 끊길 때 자리를 비우지 않게
            old.close()
        slot.conn = conn
        slot.disconnected_at = None
        conn.slot = slot
        conn.send(Welcome(slot.id, slot.token))
        self._send_profile(slot)
        log.info("재접속: %s → %d번 '%s'", conn.peer, slot.id, slot.name)
        room = slot.room
        st = room.state if room is not None else None
        if st is None or st.phase == "lobby":
            slot.last_queue_info = None
            self._send_queue_info()
            return
        now = self.clock()
        conn.send(MatchStart(st.seed, st.level_id, st.tanks, st.turn_player, st.teams, st.friendly_fire))
        if st.phase == "aim":
            remaining = max(0.0, (st.deadline or now) - now)
            conn.send(Turn(st.turn_player, st.turn_no, remaining))
        elif st.phase == "over":
            conn.send(MatchOver(st.winner, st.alive_teams()[0] if st.winner is not None else None,
                                rules.placements(st)))
        # flying이면 비행이 끝난 뒤 오는 turn부터 받는다 (지난 포탄은 다시 재생하지 않음)

    def _on_disconnect(self, conn: Conn) -> None:
        """연결이 끊겼다. 대기 중이면 자리를 없애고, 판 중이면 60초 동안 자리를 남긴다."""
        slot = conn.slot
        conn.slot = None
        if slot is None or slot.conn is not conn:
            return
        slot.conn = None
        log.info("끊김: %d번 '%s'", slot.id, slot.name)
        room = slot.room
        if room is None:
            # 대기 중: 자리를 비우고 뒤 사람들의 번호를 당긴다 (바뀐 번호는 welcome으로 다시 알림)
            if slot in self.queue:
                self.queue.remove(slot)
            self._renumber_queue()
            self._send_queue_info()
        elif room.state is not None and room.state.phase == "lobby":
            # 방은 만들었지만 아직 시작 전: 방을 풀고 남은 사람은 대기열 앞으로 돌려보낸다
            self._dissolve(room)
        elif room.state is not None and room.state.phase != "over":
            slot.disconnected_at = self.clock()

    def _renumber_queue(self) -> None:
        """대기열 순번을 0부터 다시 매기고, 바뀐 사람에게 welcome으로 알린다."""
        for i, s in enumerate(self.queue):
            if s.id != i:
                s.id = i
                if s.conn is not None:
                    s.conn.send(Welcome(s.id, s.token))

    def _dissolve(self, room: Room) -> None:
        """시작 전 방을 없애고 연결된 사람을 대기열 앞으로 돌려보낸다 (먼저 보낸 ready는 유지)."""
        if room in self.rooms:
            self.rooms.remove(room)
        back = [s for s in room.slots if s.conn is not None]
        for s in back:
            s.room = None
            s.pending_ready = True
            s.last_queue_info = None
        self.queue[:0] = back
        self._renumber_queue()
        log.info("시작 전 방을 풉니다: %s", ", ".join(s.name for s in room.slots))
        self._try_match()
        self._send_queue_info()

    # 매칭 ----------------------------------------------------------------------
    def _try_match(self) -> None:
        """대기열에서 판을 이룰 수 있는 사람들을 묶어 방을 만든다. 못 묶으면 그대로 둔다."""
        while True:
            if not self.keep and (self.rooms or self.matches_played > 0):
                return   # 한 판만 하는 호스트
            if len(self.rooms) >= MAX_ROOMS or len(self.queue) < self.capacity:
                return
            if self.level_id is not None:
                group = self.queue[:self.capacity]       # 고정 레벨: 먼저 온 순서
            else:
                now = self.clock()
                waiting = [progression.Waiting(i, s.level, now - s.queued_at) for i, s in enumerate(self.queue)]
                keys = progression.pick_group(waiting, self.capacity)
                if keys is None:
                    return
                group = [self.queue[i] for i in keys]
            self._create_room(group)

    def _send_queue_info(self) -> None:
        """대기 중인 사람마다 대기 인원과 지금 허용 레벨 차이를 알린다 (바뀌었을 때만)."""
        now = self.clock()
        for s in self.queue:
            gap = progression.allowed_gap(now - s.queued_at) if self.level_id is None else progression.MAX_LEVEL_GAP
            info = (len(self.queue), s.level, gap)
            if s.conn is not None and info != s.last_queue_info:
                s.last_queue_info = info
                s.conn.send(QueueStatus(*info))

    def _create_room(self, group: list[Slot]) -> None:
        """대기열에서 group을 빼서 방을 만들고 판을 연다. 미리 받은 ready를 적용한다."""
        for s in group:
            self.queue.remove(s)
        level = self.level_id if self.level_id is not None else progression.match_level(s.level for s in group)
        room = Room(group, level)
        self.rooms.append(room)
        for i, s in enumerate(group):
            s.room = room
            if s.id != i:
                s.id = i
                if s.conn is not None:
                    s.conn.send(Welcome(s.id, s.token))
        self._renumber_queue()
        seed = self.fixed_seed if self.fixed_seed is not None else secrets.randbelow(2**31)
        room.state, events = rules.new_match(seed, level, [s.name for s in group])
        log.info("판 생성: seed %d, 레벨 %d, %s", seed, level,
                 ", ".join(f"{s.name}(Lv{s.level})" for s in group))
        self._log("match_found", room=room, seed=seed, level_id=level, queue_left=len(self.queue),
                  players=[{"slot": i, "nickname": s.name, "player_id": s.db_id, "level": s.level, "xp": s.xp,
                            "waited_s": round(self.clock() - s.queued_at, 1)} for i, s in enumerate(group)])
        self._dispatch(room, events, None)
        for slot in group:
            if slot.pending_ready:
                slot.pending_ready = False
                self._apply(room, Ready(slot.id), slot)

    # 메시지 처리 ---------------------------------------------------------------
    async def _read_loop(self, conn: Conn) -> None:
        """끊길 때까지 메시지를 읽어 처리한다."""
        while not conn.closed:
            try:
                _, msg = await read_message(conn.reader)
            except ProtocolError as exc:
                conn.bad_messages += 1
                if exc.code == "version" or conn.bad_messages > MAX_BAD_MESSAGES:
                    conn.send(ErrorMsg(exc.code, f"연결을 끊습니다: {exc.message}"))
                    return
                conn.send(ErrorMsg(exc.code, f"잘못된 메시지: {exc.message}"))
                continue
            if conn.slot is None:
                return   # 같은 토큰으로 다른 연결이 자리를 가져갔다
            self._handle(conn, msg)

    def _handle(self, conn: Conn, msg: Message) -> None:
        """메시지 하나 처리. Command는 rules.apply로, 나머지는 여기서 답한다."""
        slot = conn.slot
        assert slot is not None
        if type(msg).type not in CLIENT_TYPES or isinstance(msg, Hello):
            conn.send(ErrorMsg("bad_type", f"보낼 수 없는 메시지입니다: {type(msg).type}"))
            return
        if isinstance(msg, Ping):
            conn.send(Pong(msg.client_time, self.clock()))
            return
        if isinstance(msg, StatsRequest):
            conn.send(self._stats(slot))
            return
        if isinstance(msg, HistoryRequest):
            conn.send(self._history(msg))
            return
        if isinstance(msg, ACCOUNT_TYPES):
            conn.send(self._account(msg, conn))
            return
        # 여기부터 Command. player_id는 접속별 id로 덮어쓴다 (클라이언트 값을 믿지 않음, S-001)
        cmd: Command = replace(msg, player_id=slot.id)
        room = slot.room
        if room is None or room.state is None:
            if isinstance(cmd, Ready):
                slot.pending_ready = True   # 방이 만들어지면 적용
            else:
                conn.send(ErrorMsg("bad_phase", "아직 판이 시작되지 않았습니다"))
            return
        if isinstance(cmd, Drive) and not self._drive_allowed(conn):
            conn.send(ErrorMsg("rate", "이동 입력이 너무 많습니다"))
            return
        self._apply(room, cmd, slot)

    def _drive_allowed(self, conn: Conn) -> bool:
        """drive는 최근 1초 안에 30개까지만 받는다 (07 · 부정 방지)."""
        now = self.clock()
        q = conn.drive_times
        while q and now - q[0] >= 1.0:
            q.popleft()
        if len(q) >= DRIVE_RATE_LIMIT:
            return False
        q.append(now)
        return True

    def _account(self, msg: Signup | Login | ProfileUpdate | DevSetXp, conn: "Conn | None" = None) -> Account:
        """계정 요청 처리 (S-030). 거절 이유는 Account.code로 돌려준다 (연결은 끊지 않는다).

        결과는 성공, 실패 모두 이벤트 로그에 남긴다 (signup, login, profile_update, dev_set_xp).
        """
        res = self._account_inner(msg)
        nick = getattr(msg, "nickname", None) or getattr(msg, "target", None)
        extra: dict[str, Any] = {}
        if isinstance(msg, ProfileUpdate):
            extra = dict(new_nickname=msg.new_nickname.strip(), password_changed=bool(msg.new_password))
        elif isinstance(msg, DevSetXp):
            extra = dict(xp=msg.xp)
        self._log(res.action, conn=conn, level="info" if res.ok else "warn",
                  nickname=(nick or "").strip() or None, ok=res.ok, code=res.code or None, **extra)
        return res

    def _account_inner(self, msg: Signup | Login | ProfileUpdate | DevSetXp) -> Account:
        """_account의 실제 처리 (로그 없이)."""
        from net.db import AccountError   # host는 DB 없이도 돌아야 하므로 여기서 불러온다
        action = type(msg).type
        if not hasattr(self.store, "signup"):
            return Account(action, False, code="no_db", message="이 호스트는 DB 없이 떠 있어 계정을 쓸 수 없습니다")
        try:
            if isinstance(msg, Signup):
                nick = msg.nickname.strip()
                return Account(action, True, nickname=nick, session=self.store.signup(nick, msg.password))
            if isinstance(msg, Login):
                nick = msg.nickname.strip()
                return Account(action, True, nickname=nick, session=self.store.login(nick, msg.password))
            if isinstance(msg, ProfileUpdate):
                if any(s.name == msg.nickname for s in self.slots):
                    return Account(action, False, code="in_match", message="매칭이나 판 중에는 프로필을 바꿀 수 없습니다")
                new = self.store.update_profile(msg.nickname, msg.session, msg.new_nickname.strip(), msg.intro,
                                                msg.color, msg.new_password)
                return Account(action, True, nickname=new)
            # DevSetXp
            if self.dev_key is None:
                return Account(action, False, code="dev_disabled", message="호스트를 --dev-key로 띄워야 합니다")
            if not hmac.compare_digest(msg.dev_key.encode("utf-8"), self.dev_key.encode("utf-8")):
                return Account(action, False, code="bad_dev_key", message="개발자 열쇠가 맞지 않습니다")
            xp = self.store.set_xp(msg.target.strip(), msg.xp)
            log.info("개발자 모드: '%s' 경험치 %d", msg.target, xp)
            return Account(action, True, nickname=msg.target.strip(), xp=xp)
        except AccountError as exc:
            return Account(action, False, code=exc.code, message=exc.message)
        except Exception:
            log.exception("계정 처리 실패: %s", action)
            return Account(action, False, code="db_error", message="호스트 DB 오류")

    def _history(self, req: HistoryRequest) -> History:
        """history_request 응답. DB가 없거나 실패하면 found=False인 빈 기록."""
        res = self._db("history", req.nickname.strip(), req.limit)
        if isinstance(res, History):
            return res
        return History(req.nickname, False, 1, 0, 0, 0, 0, 0, 0, "", (), ())

    def _stats(self, slot: Slot) -> Stats:
        """stats_request 응답. Store에 stats(player_id)가 있으면 쓰고 없으면 빈 값."""
        res = self._db("stats", slot.db_id) if slot.db_id is not None else None
        if not res:
            return Stats((), ())
        recent, top = res
        recent_t = tuple(r if isinstance(r, MatchSummary) else MatchSummary(*r) for r in recent)
        top_t = tuple(f if isinstance(f, FuncCount) else FuncCount(*f) for f in top)
        return Stats(recent_t, top_t)

    # 규칙 적용과 방송 ----------------------------------------------------------
    def _apply(self, room: Room, cmd: Command, slot: Slot) -> None:
        """rules.apply를 부르고 Event를 나눠 보낸다. 발사는 DB에 기록한다."""
        assert room.state is not None
        before = room.state
        if isinstance(cmd, Fire):
            self._log("fire", slot=slot, room=room, turn_no=before.turn_no, shot=cmd.shot, phase=before.phase)
        elif isinstance(cmd, Ready):
            self._log("ready", slot=slot, room=room)
        room.state, events = rules.apply(room.state, cmd, self.clock())
        if isinstance(cmd, Fire):
            self._record_fire(room, before, cmd, slot, events)
        self._dispatch(room, events, slot)

    def _dispatch(self, room: Room, events: list[Event], sender: Slot | None) -> None:
        """Event 분배: 오류와 발사 거부는 보낸 사람에게만, 나머지는 방 안 모두에게."""
        for ev in events:
            if not isinstance(ev, MatchStart):
                self._log_events(room, [ev], sender)   # match_start는 DB 판 번호가 생긴 뒤에 남긴다
            if isinstance(ev, (ErrorMsg, ShotRejected)):
                if sender is not None and sender.conn is not None:
                    sender.conn.send(ev)
                continue
            self._broadcast(room, ev)
            if isinstance(ev, MatchStart):
                self._on_match_start(room)
                self._log_events(room, [ev], sender)
            elif isinstance(ev, MatchOver):
                self._on_match_over(room, ev.winner, "hp")

    @staticmethod
    def _broadcast(room: Room, msg: Message) -> None:
        """방에 연결된 모든 플레이어에게 보낸다."""
        for slot in room.slots:
            if slot.conn is not None:
                slot.conn.send(msg)

    def _on_match_start(self, room: Room) -> None:
        """판 시작을 DB에 남긴다."""
        st = room.state
        assert st is not None
        room.match_id = self._db("start_match", st.seed, st.level_id,
                                 [s.db_id for s in room.slots], self.version)
        log.info("판 시작: %s", ", ".join(f"{s.id}번 {s.name}" for s in room.slots))

    def _on_match_over(self, room: Room, winner: int | None, reason: str) -> None:
        """판 종료: DB에 남기고 경험치를 알린 뒤, 잠깐 뒤 연결을 닫는다."""
        st = room.state
        assert st is not None
        win_db = room.slots[winner].db_id if winner is not None else None
        final_hp = {s.db_id: st.tanks[s.id].hp for s in room.slots}
        self._log("match_end", room=room, reason=reason, winner=winner, turn_no=st.turn_no,
                  final_hp={s.name: st.tanks[s.id].hp for s in room.slots})
        if room.match_id is not None:
            self._db("end_match", room.match_id, win_db, reason, final_hp)
            self._send_rewards(room)
            self._db("backup")
        room.over_at = self.clock()
        self.matches_played += 1
        name = room.slots[winner].name if winner is not None else "없음 (무승부)"
        log.info("판 종료: 승자 %s, 이유 %s", name, reason)

    def _send_rewards(self, room: Room) -> None:
        """DB가 계산한 이번 판 경험치를 각자에게 보낸다 (match_over 뒤). DB가 없으면 보내지 않는다."""
        rows = self._db("match_rewards", room.match_id)
        if not rows:
            return
        by_db = {row[0]: row for row in rows}
        for slot in room.slots:
            row = by_db.get(slot.db_id)
            if row is None:
                continue
            _, gain, xp, level_before = row
            slot.xp = int(xp)
            slot.level = progression.level_for_xp(slot.xp)
            if slot.conn is not None:
                slot.conn.send(Reward(int(gain), slot.xp, slot.level, int(level_before)))
            log.info("경험치: %s +%d → %d (레벨 %d → %d)", slot.name, gain, slot.xp, level_before, slot.level)
            self._log("xp_change", slot=slot, room=room, gain=int(gain), xp_before=slot.xp - int(gain),
                      xp_after=slot.xp, level_before=int(level_before), level_after=slot.level)

    def _record_fire(self, room: Room, before: GameState, cmd: Fire, slot: Slot, events: list[Event]) -> None:
        """발사 하나를 DB shots에 남긴다 (승인과 거부 모두)."""
        if room.match_id is None:
            return
        fired = next((e for e in events if isinstance(e, ShotFired)), None)
        rejected = next((e for e in events if isinstance(e, ShotRejected)), None)
        if fired is None and rejected is None:
            return   # 차례 아님, 중복 등은 기록하지 않음
        if fired is not None:
            hit = fired.impact.tank_id
            values = dict(
                accepted=True, cost=fired.cost, canonical=_canonical(cmd, before.level_id),
                error_codes=(), impact=fired.impact,
                hit_player_id=room.slots[hit].db_id if hit is not None else None,
                damage_total=sum(d.amount for d in fired.damages),
            )
        else:
            values = dict(
                accepted=False, cost=0, canonical=("", "", ""),
                error_codes=tuple(e.code for e in rejected.errors), impact=None,
                hit_player_id=None, damage_total=0,
            )
        record = _make_shot_record(values)
        self._db("record_shot", room.match_id, before.turn_no, slot.db_id, cmd.shot, record)

    # 시간 처리 -----------------------------------------------------------------
    async def _tick_loop(self) -> None:
        """0.05초마다 제한 시간, 재접속 시간, 판 종료 후 정리, 매칭 범위 넓히기를 처리한다."""
        while True:
            await asyncio.sleep(TICK_INTERVAL)
            self._tick()

    def _tick(self) -> None:
        now = self.clock()
        for room in list(self.rooms):
            st = room.state
            if st is not None and st.phase in ("aim", "flying"):
                room.state, events = rules.advance_time(st, now)
                self._dispatch(room, events, None)
                self._check_forfeit(room, now)
            if room.over_at is not None and now - room.over_at >= self.linger:
                room.over_at = None
                self._finish(room)
        # 기다리는 동안 허용 레벨 차이가 넓어지므로 매번 다시 묶어 본다
        if self.queue:
            self._try_match()
            self._send_queue_info()

    def _check_forfeit(self, room: Room, now: float) -> None:
        """60초 넘게 돌아오지 않은 플레이어가 있으면 판을 끝낸다 (07 · 연결 끊김)."""
        st = room.state
        if st is None or st.phase not in ("aim", "flying"):
            return
        gone = [s for s in room.slots
                if s.conn is None and s.disconnected_at is not None
                and now - s.disconnected_at >= self.reconnect_window]
        if not gone:
            return
        # 남은 연결된 생존 플레이어가 하나면 그 사람이 승자, 아니면 무승부
        present = [s.id for s in room.slots if s.conn is not None and st.tanks[s.id].hp > 0]
        winner = present[0] if len(present) == 1 else None
        room.state = replace(st, phase="over", winner=winner, deadline=None, flight_acks=frozenset())
        log.info("재접속 시간 초과: %s", ", ".join(s.name for s in gone))
        self._log("forfeit_timeout", room=room, level="warn", gone=[s.name for s in gone], winner=winner)
        self._broadcast(room, MatchOver(winner))
        self._on_match_over(room, winner, "disconnect")

    def _finish(self, room: Room) -> None:
        """판이 끝난 뒤: 방의 연결을 닫고 방을 없앤다. keep이 아니면 호스트를 끝낸다."""
        for slot in room.slots:
            slot.room = None
            if slot.conn is not None:
                slot.conn.close()
        if room in self.rooms:
            self.rooms.remove(room)
        if not self.keep:
            self.done.set()
        else:
            log.info("방을 닫습니다 (남은 방 %d개, 대기 %d명)", len(self.rooms), len(self.queue))


def _canonical(cmd: Fire, level_id: int) -> tuple[str, str, str]:
    """승인된 발사의 정규화 식. rules가 이미 검사했으므로 다시 컴파일해도 같은 결과다 (캐시됨)."""
    from core import formula, levels
    try:
        compiled = formula.compile_shot(cmd.shot, levels.get_level(level_id))
        if not isinstance(compiled, list):
            return compiled.canonical
    except Exception:
        pass
    return ("", "", "")


def _make_shot_record(values: dict[str, Any]) -> Any:
    """F의 ShotRecord를 만든다. 필드는 F가 정하므로, 있는 필드 이름만 골라 채운다."""
    from net.db import ShotRecord
    if not dataclasses.is_dataclass(ShotRecord):
        return values
    names = {f.name for f in dataclasses.fields(ShotRecord)}
    kwargs = {k: v for k, v in values.items() if k in names}
    try:
        return ShotRecord(**kwargs)
    except TypeError:
        log.exception("ShotRecord 생성 실패 (필드: %s)", sorted(names))
        return values


def run_host(port: int, db_path: str | None, level_id: int | None = None, seed: int | None = None,
             players: int = 2, bind: str = "0.0.0.0", keep: bool = False, dev_key: str | None = None) -> None:
    """호스트를 띄우고 판이 끝날 때까지 돈다. db_path가 None이면 DB를 쓰지 않는다."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    store = None
    if db_path:
        from net.db import Store
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            store = Store(db_path)
        except NotImplementedError:
            log.warning("DB 모듈이 아직 준비되지 않아 DB 없이 실행합니다")

    async def _main() -> None:
        host = Host(port=port, bind=bind, level_id=level_id, seed=seed, players=players,
                    store=store, keep=keep, dev_key=dev_key)
        await host.serve()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        log.info("호스트를 멈춥니다")
    finally:
        close = getattr(store, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                log.exception("DB 닫기 실패")
