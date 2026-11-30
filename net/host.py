"""호스트 권위 서버 (07 네트워크). 담당: 에이전트 E.

asyncio TCP 서버. 접속, 턴과 제한 시간, Command 검증과 rules.apply, Event 방송, 재접속.
화면이 없고 core/와 sympy만 쓴다 (EC2에서 실행).

흐름:
1. 클라이언트가 접속해 hello를 보내면 자리(Slot)를 주고 welcome {player_id, token}을 보낸다.
2. 정원(기본 2명)이 차면 rules.new_match로 판을 만든다 (lobby).
3. 모두 ready를 보내면 rules가 match_start, turn을 낸다. 이후 Command는 rules.apply로 처리한다.
4. 0.05초마다 rules.advance_time을 불러 턴 제한 시간과 비행 대기를 처리한다.
5. match_over가 나오면 잠깐 기다렸다가 연결을 닫고 끝낸다 (--keep이면 새 로비를 연다).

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
import logging
import secrets
import subprocess
import time
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from core import rules
from core.protocol import (
    CLIENT_TYPES,
    Command,
    Drive,
    ErrorMsg,
    Event,
    Fire,
    FuncCount,
    Hello,
    LevelProgress,
    MatchOver,
    MatchStart,
    MatchSummary,
    Message,
    Ping,
    Pong,
    Profile,
    ProtocolError,
    Ready,
    ShotFired,
    ShotRejected,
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

    def start_match(self, seed: int, level_id: int, players: list[Any], host_version: str) -> int | None:
        return None

    def record_shot(self, *args: Any, **kwargs: Any) -> None:
        return None

    def end_match(self, *args: Any, **kwargs: Any) -> None:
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
        self.writer_task = asyncio.get_running_loop().create_task(self._write_loop())

    def send(self, msg: Message) -> None:
        """보낼 메시지를 큐에 넣는다. 닫힌 연결이면 버린다."""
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
    """플레이어 자리 하나. id는 판의 탱크 id와 같다."""

    id: int
    name: str
    token: str                            # 재접속 토큰 (원문은 호스트 메모리에만)
    conn: Conn | None = None
    db_id: Any = None                     # Store가 준 player id (DB 없으면 None)
    pending_ready: bool = False           # 판이 만들어지기 전에 받은 ready
    disconnected_at: float | None = None  # 끊긴 시각 (monotonic)


# ---------------------------------------------------------------------------
# 호스트
# ---------------------------------------------------------------------------


class Host:
    """판 하나(또는 keep이면 여러 판)를 진행하는 호스트.

    테스트에서는 port=0으로 띄우고 self.port로 실제 포트를 읽는다.
    시간 상수(reconnect_window 등)는 테스트에서 줄일 수 있게 인스턴스 속성으로 둔다.
    """

    def __init__(self, port: int = 7777, bind: str = "0.0.0.0", level_id: int = 1,
                 seed: int | None = None, players: int = 2, store: Any = None,
                 keep: bool = False, clock: Callable[[], float] = time.monotonic):
        if players < 2:
            raise ValueError("플레이어는 2명 이상이어야 합니다")
        self.port = port
        self.bind = bind
        self.level_id = level_id
        self.fixed_seed = seed
        self.capacity = players
        self.store = store if store is not None else NullStore()
        self.keep = keep
        self.clock = clock
        self.version = code_version()
        # 테스트에서 줄일 수 있는 시간 값
        self.reconnect_window = RECONNECT_WINDOW
        self.hello_timeout = HELLO_TIMEOUT
        self.linger = LINGER_AFTER_OVER

        self.slots: list[Slot] = []
        self.state: GameState | None = None
        self.match_id: Any = None             # Store가 준 판 id
        self.matches_played = 0
        self.done = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self._over_at: float | None = None    # match_over를 보낸 시각

    # 시작과 종료 ---------------------------------------------------------------
    async def start(self) -> None:
        """서버 소켓을 열고 시간 처리 태스크를 시작한다."""
        self._server = await asyncio.start_server(
            self._on_connect, self.bind, self.port, limit=STREAM_LIMIT,
        )
        self.port = self._server.sockets[0].getsockname()[1]
        self._spawn(self._tick_loop())
        log.info("호스트 시작: %s:%d, 레벨 %d, 정원 %d명, 버전 %s",
                 self.bind, self.port, self.level_id, self.capacity, self.version)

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

    # 접속 처리 -----------------------------------------------------------------
    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """새 연결: hello를 받아 자리를 주고, 끊길 때까지 메시지를 읽는다."""
        set_nodelay(writer)
        conn = Conn(reader, writer)
        self._tasks.add(conn.writer_task)
        conn.writer_task.add_done_callback(self._tasks.discard)
        log.info("접속: %s", conn.peer)
        try:
            first = await self._wait_hello(conn)
            if first is None:
                return
            if not isinstance(first, Hello):
                conn.send(ErrorMsg("bad_hello", "첫 메시지는 hello여야 합니다"))
                return
            if not self._accept_hello(conn, first):
                return
            await self._read_loop(conn)
        except ConnectionError:
            pass
        finally:
            self._on_disconnect(conn)
            conn.close()

    async def _wait_hello(self, conn: Conn) -> Message | None:
        """첫 메시지를 기다린다. hello 전에 온 ping에는 pong으로 답한다 (main.py ping의 지연 측정용).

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
            if not isinstance(msg, Ping):
                return msg
            conn.send(Pong(msg.client_time, self.clock()))
        conn.send(ErrorMsg("bad_hello", "hello 없이 ping이 너무 많습니다"))
        return None

    def _accept_hello(self, conn: Conn, hello: Hello) -> bool:
        """hello 처리. 새 자리 또는 재접속. 받아들이면 True."""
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
        if self.state is not None or len(self.slots) >= self.capacity:
            conn.send(ErrorMsg("full", "이미 판이 시작되었거나 자리가 없습니다"))
            return False
        if any(s.name == name for s in self.slots):
            conn.send(ErrorMsg("name_taken", "같은 닉네임이 이미 있습니다"))
            return False

        slot = Slot(id=len(self.slots), name=name, token=secrets.token_hex(16), conn=conn)
        conn.slot = slot
        self.slots.append(slot)
        slot.db_id = self._db("upsert_player", name, slot.token)
        conn.send(Welcome(slot.id, slot.token))
        self._send_profile(slot)
        log.info("입장: %s → %d번 '%s' (%d/%d)", conn.peer, slot.id, name, len(self.slots), self.capacity)

        if len(self.slots) == self.capacity:
            self._create_match()
        return True

    def _send_profile(self, slot: Slot) -> None:
        """welcome 직후 profile (DB의 레벨별 전적). DB가 없으면 빈 목록."""
        progress = self._db("progress", slot.db_id) if slot.db_id is not None else None
        items = tuple(LevelProgress(int(a), int(b), int(c)) for a, b, c in (progress or []))
        if slot.conn is not None:
            slot.conn.send(Profile(slot.name, items))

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
        st = self.state
        if st is None or st.phase == "lobby":
            return
        now = self.clock()
        conn.send(MatchStart(st.seed, st.level_id, st.tanks, st.turn_player))
        if st.phase == "aim":
            remaining = max(0.0, (st.deadline or now) - now)
            conn.send(Turn(st.turn_player, st.turn_no, remaining))
        elif st.phase == "over":
            conn.send(MatchOver(st.winner))
        # flying이면 비행이 끝난 뒤 오는 turn부터 받는다 (지난 포탄은 다시 재생하지 않음)

    def _on_disconnect(self, conn: Conn) -> None:
        """연결이 끊겼다. 판 전이면 자리를 없애고, 판 중이면 60초 동안 자리를 남긴다."""
        slot = conn.slot
        conn.slot = None
        if slot is None or slot.conn is not conn:
            return
        slot.conn = None
        log.info("끊김: %d번 '%s'", slot.id, slot.name)
        if self.state is None:
            # 판 전: 자리를 비우고 뒤 사람들의 번호를 당긴다 (바뀐 번호는 welcome으로 다시 알림)
            self.slots.remove(slot)
            for i, s in enumerate(self.slots):
                if s.id != i:
                    s.id = i
                    if s.conn is not None:
                        s.conn.send(Welcome(s.id, s.token))
        elif self.state.phase != "over":
            slot.disconnected_at = self.clock()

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
        # 여기부터 Command. player_id는 접속별 id로 덮어쓴다 (클라이언트 값을 믿지 않음, S-001)
        cmd: Command = replace(msg, player_id=slot.id)
        if self.state is None:
            if isinstance(cmd, Ready):
                slot.pending_ready = True   # 판이 만들어지면 적용
            else:
                conn.send(ErrorMsg("bad_phase", "아직 판이 시작되지 않았습니다"))
            return
        if isinstance(cmd, Drive) and not self._drive_allowed(conn):
            conn.send(ErrorMsg("rate", "이동 입력이 너무 많습니다"))
            return
        self._apply(cmd, slot)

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
    def _create_match(self) -> None:
        """정원이 찼다: 판을 만들고, 미리 받은 ready를 적용한다."""
        seed = self.fixed_seed if self.fixed_seed is not None else secrets.randbelow(2**31)
        self.state, events = rules.new_match(seed, self.level_id, [s.name for s in self.slots])
        log.info("판 생성: seed %d, 레벨 %d", seed, self.level_id)
        self._dispatch(events, None)
        for slot in self.slots:
            if slot.pending_ready:
                slot.pending_ready = False
                self._apply(Ready(slot.id), slot)

    def _apply(self, cmd: Command, slot: Slot) -> None:
        """rules.apply를 부르고 Event를 나눠 보낸다. 발사는 DB에 기록한다."""
        assert self.state is not None
        before = self.state
        self.state, events = rules.apply(self.state, cmd, self.clock())
        if isinstance(cmd, Fire):
            self._record_fire(before, cmd, slot, events)
        self._dispatch(events, slot)

    def _dispatch(self, events: list[Event], sender: Slot | None) -> None:
        """Event 분배: 오류와 발사 거부는 보낸 사람에게만, 나머지는 모두에게."""
        for ev in events:
            if isinstance(ev, (ErrorMsg, ShotRejected)):
                if sender is not None and sender.conn is not None:
                    sender.conn.send(ev)
                continue
            self._broadcast(ev)
            if isinstance(ev, MatchStart):
                self._on_match_start()
            elif isinstance(ev, MatchOver):
                self._on_match_over(ev.winner, "hp")

    def _broadcast(self, msg: Message) -> None:
        """연결된 모든 플레이어에게 보낸다."""
        for slot in self.slots:
            if slot.conn is not None:
                slot.conn.send(msg)

    def _on_match_start(self) -> None:
        """판 시작을 DB에 남긴다."""
        st = self.state
        assert st is not None
        self.match_id = self._db("start_match", st.seed, st.level_id,
                                 [s.db_id for s in self.slots], self.version)
        log.info("판 시작: %s", ", ".join(f"{s.id}번 {s.name}" for s in self.slots))

    def _on_match_over(self, winner: int | None, reason: str) -> None:
        """판 종료: DB에 남기고, 잠깐 뒤 연결을 닫는다."""
        st = self.state
        assert st is not None
        win_db = self.slots[winner].db_id if winner is not None else None
        final_hp = {s.db_id: st.tanks[s.id].hp for s in self.slots}
        if self.match_id is not None:
            self._db("end_match", self.match_id, win_db, reason, final_hp)
            self._db("backup")
        self._over_at = self.clock()
        self.matches_played += 1
        name = self.slots[winner].name if winner is not None else "없음 (무승부)"
        log.info("판 종료: 승자 %s, 이유 %s", name, reason)

    def _record_fire(self, before: GameState, cmd: Fire, slot: Slot, events: list[Event]) -> None:
        """발사 하나를 DB shots에 남긴다 (승인과 거부 모두)."""
        if self.match_id is None:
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
                hit_player_id=self.slots[hit].db_id if hit is not None else None,
                damage_total=sum(d.amount for d in fired.damages),
            )
        else:
            values = dict(
                accepted=False, cost=0, canonical=("", "", ""),
                error_codes=tuple(e.code for e in rejected.errors), impact=None,
                hit_player_id=None, damage_total=0,
            )
        record = _make_shot_record(values)
        self._db("record_shot", self.match_id, before.turn_no, slot.db_id, cmd.shot, record)

    # 시간 처리 -----------------------------------------------------------------
    async def _tick_loop(self) -> None:
        """0.05초마다 제한 시간, 재접속 시간, 판 종료 후 정리를 처리한다."""
        while True:
            await asyncio.sleep(TICK_INTERVAL)
            self._tick()

    def _tick(self) -> None:
        now = self.clock()
        st = self.state
        if st is not None and st.phase in ("aim", "flying"):
            self.state, events = rules.advance_time(st, now)
            self._dispatch(events, None)
            self._check_forfeit(now)
        if self._over_at is not None and now - self._over_at >= self.linger:
            self._over_at = None
            self._finish()

    def _check_forfeit(self, now: float) -> None:
        """60초 넘게 돌아오지 않은 플레이어가 있으면 판을 끝낸다 (07 · 연결 끊김)."""
        st = self.state
        if st is None or st.phase not in ("aim", "flying"):
            return
        gone = [s for s in self.slots
                if s.conn is None and s.disconnected_at is not None
                and now - s.disconnected_at >= self.reconnect_window]
        if not gone:
            return
        # 남은 연결된 생존 플레이어가 하나면 그 사람이 승자, 아니면 무승부
        present = [s.id for s in self.slots if s.conn is not None and st.tanks[s.id].hp > 0]
        winner = present[0] if len(present) == 1 else None
        self.state = replace(st, phase="over", winner=winner, deadline=None, flight_acks=frozenset())
        log.info("재접속 시간 초과: %s", ", ".join(s.name for s in gone))
        over = MatchOver(winner)
        self._broadcast(over)
        self._on_match_over(winner, "disconnect")

    def _finish(self) -> None:
        """판이 끝난 뒤: 연결을 닫고, keep이면 새 로비를 연다. 아니면 호스트를 끝낸다."""
        for slot in self.slots:
            if slot.conn is not None:
                slot.conn.close()
        self.slots = []
        self.state = None
        self.match_id = None
        if not self.keep:
            self.done.set()
        else:
            log.info("새 로비를 엽니다")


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


def run_host(port: int, db_path: str | None, level_id: int = 1, seed: int | None = None,
             players: int = 2, bind: str = "0.0.0.0", keep: bool = False) -> None:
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
                    store=store, keep=keep)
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
