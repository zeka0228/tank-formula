"""호스트 접속 클라이언트 (07 네트워크). 담당: 에이전트 E.

접속, 메시지 송신, 수신, ping, 자동 재접속. RemoteSession이 이 모듈을 쓴다.

Ursina 화면은 자기 루프(동기)로 돌기 때문에, 네트워크는 별도 스레드 하나에서
asyncio 루프를 돌린다. 두 쪽은 스레드 안전한 큐로만 이야기한다.

- 받은 메시지: ``inbox``에 (받은 시각, 메시지)로 쌓인다. 화면 쪽이 매 프레임 꺼내 간다.
- 연결 상태 변화: ``inbox``에 (시각, NetStatus)로 쌓인다.
- 보내기: ``send(msg)``는 어느 스레드에서 불러도 되고 바로 돌아온다.

연결이 끊기면 welcome에서 받은 token으로 RECONNECT_WINDOW 동안 1초마다 다시 접속한다.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass

from core.protocol import ErrorMsg, Hello, Leave, Message, Ping, Pong, ProtocolError, Welcome
from net.framing import STREAM_LIMIT, read_message, set_nodelay, write_message
from net.tls import connect_kwargs

log = logging.getLogger("tank.client")

PING_INTERVAL = 2.0         # ping 주기 (초)
CONNECT_TIMEOUT = 5.0       # TCP 접속 제한 시간 (초)
RECONNECT_WINDOW = 10.0     # 끊긴 뒤 재접속을 시도하는 시간 (초), 호스트와 같다 (S-069)
RECONNECT_DELAY = 1.0       # 재접속 시도 간격 (초)
RTT_KEEP = 50               # 최근 왕복 지연을 몇 개 보관할지
LEAVE_TIMEOUT = 0.5         # 닫기 전에 leave를 보내며 기다리는 최대 시간 (초)

# 호스트가 이 오류를 보내면 다시 접속해도 소용없으므로 재접속하지 않는다
FATAL_ERRORS = frozenset({"version", "bad_token", "full", "bad_name", "name_taken", "bad_hello", "login_required",
                          "party_cancel", "bad_party"})


async def open_stream(host: str, port: int, timeout: float = CONNECT_TIMEOUT
                      ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """호스트에 접속한다. EC2 같은 바깥 주소는 TLS로, 같은 PC 주소는 평문으로 (net/tls.py, S-056).

    TLS 연결은 인증서 확인(핸드셰이크)까지 timeout 안에 끝나야 한다.
    """
    return await asyncio.wait_for(
        asyncio.open_connection(host, port, limit=STREAM_LIMIT, **connect_kwargs(host)), timeout,
    )


@dataclass(frozen=True)
class NetStatus:
    """연결 상태 변화 알림.

    kind: ``connected`` (welcome 받음), ``disconnected`` (끊김, 재접속 시도 중),
    ``failed`` (포기. message에 이유).
    """

    kind: str
    message: str = ""


class NetClient:
    """호스트 하나와의 TCP 연결 (별도 스레드에서 돈다)."""

    def __init__(self, host: str, port: int, name: str = "플레이어", version: str = "dev",
                 token: str | None = None, session: str | None = None, mode: str = "",
                 room: str = "", friendly_fire: bool = True, same_level: bool = False, party: str = ""):
        self.host = host
        self.port = port
        self.name = name
        self.version = version
        self.token = token                 # welcome에서 받으면 바뀐다
        self.session = session             # 로그인 세션 (S-030). 가입한 닉네임은 이것이 있어야 들어간다
        self.mode = mode                   # 'duel', 'ffa', 'team', 빈 값이면 호스트 기본 (S-034)
        self.room = room                   # 커스텀 방: "" 공개 매칭, "new" 새 방, 그 밖에는 방 코드
        self.friendly_fire = friendly_fire # 새 커스텀 방의 아군 피해
        self.same_level = same_level       # 공개 매칭에서 같은 레벨하고만 (S-059)
        self.party = party                 # 파티 매칭표 (S-071, 친구 연결의 party_go에서 받음)
        self.player_id: int | None = None
        self.inbox: queue.Queue[tuple[float, Message | NetStatus]] = queue.Queue()
        self.rtts: deque[float] = deque(maxlen=RTT_KEEP)   # 왕복 지연 (초)
        self.reconnect_window = RECONNECT_WINDOW
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._out: asyncio.Queue | None = None
        self._seq = 0
        self._closing = False
        self._welcomed = threading.Event()  # 첫 welcome 또는 실패를 받으면 set
        self._welcome_count = 0             # 받은 welcome 수 (재접속 성공 판단용)

    # 공개 함수 (화면 스레드에서 부른다) -----------------------------------------
    def start(self) -> None:
        """네트워크 스레드를 시작한다. 바로 돌아온다."""
        self._thread = threading.Thread(target=self._thread_main, name="net-client", daemon=True)
        self._thread.start()

    def wait_welcome(self, timeout: float = CONNECT_TIMEOUT + 1.0) -> bool:
        """첫 welcome을 받을 때까지 기다린다. 받으면 True (실패나 시간 초과면 False)."""
        return self._welcomed.wait(timeout) and self.player_id is not None

    def send(self, msg: Message) -> None:
        """메시지를 보낸다 (스레드 안전). 연결이 끊겨 있으면 버린다."""
        loop, out = self._loop, self._out
        if loop is None or out is None or self._closing:
            return
        try:
            loop.call_soon_threadsafe(out.put_nowait, msg)
        except RuntimeError:
            pass  # 루프가 이미 닫힘

    @property
    def rtt(self) -> float | None:
        """가장 최근 왕복 지연 (초). 아직 없으면 None."""
        return self.rtts[-1] if self.rtts else None

    def close(self, leave: bool = True) -> None:
        """연결을 닫고 스레드를 끝낸다.

        leave가 True면 닫기 전에 leave를 보내 스스로 나간다고 알린다 (B-024). 호스트는 판 중이면 내 탱크를
        바로 격파 처리하고(상대는 곧바로 승리) 닉네임을 풀어 준다. False면 그냥 끊는다 (선이 빠진 것과 같아
        호스트가 10초 동안 재접속을 기다린다. 시험에서 프로그램이 죽은 상황을 만들 때 쓴다).
        """
        self._closing = True
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._begin_stop, leave)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    # 네트워크 스레드 ---------------------------------------------------------------
    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._run())
        except asyncio.CancelledError:
            pass
        finally:
            loop.close()
            self._welcomed.set()

    def _begin_stop(self, leave: bool) -> None:
        """루프 안에서 불린다: 연결이 살아 있으면 leave를 보낸 뒤, 아니면 바로 루프를 멈춘다."""
        if leave and self._writer is not None and self._out is not None and self.player_id is not None:
            asyncio.get_running_loop().create_task(self._leave_then_stop(self._writer))
        else:
            self._stop_loop()

    async def _leave_then_stop(self, writer: asyncio.StreamWriter) -> None:
        """leave 한 줄을 직접 쓰고(보낼 큐를 거치지 않아 바로 나감) 루프를 멈춘다. 실패해도 멈춘다."""
        try:
            self._seq += 1
            await asyncio.wait_for(write_message(writer, Leave(), self._seq), LEAVE_TIMEOUT)
        except Exception as exc:  # 이미 끊긴 연결 등: 그냥 닫으면 호스트가 재접속 시간 뒤에 처리한다
            log.info("leave 보내기 실패: %s", exc)
        self._stop_loop()

    def _stop_loop(self) -> None:
        """루프 안에서 불린다: 모든 태스크를 취소한다."""
        for task in asyncio.all_tasks():
            task.cancel()

    def _push(self, item: Message | NetStatus) -> None:
        self.inbox.put((time.monotonic(), item))

    async def _run(self) -> None:
        """접속 → 끊기면 재접속을 반복한다."""
        lost_at: float | None = None      # 마지막으로 연결을 잃은 시각
        while not self._closing:
            count_before = self._welcome_count
            try:
                fatal = await self._session()
            except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
                fatal = None
                log.info("연결 실패: %s", exc)
            if self._closing:
                return
            if fatal is not None:
                self._push(NetStatus("failed", fatal))
                return
            if self.token is None:
                # welcome을 받은 적이 없으면 재접속할 자리가 없다
                self._push(NetStatus("failed", "호스트에 접속할 수 없습니다"))
                return
            now = time.monotonic()
            if self._welcome_count > count_before or lost_at is None:
                # 방금 연결은 성공했다가 끊겼다: 재접속 시간을 새로 센다
                lost_at = now
                self._push(NetStatus("disconnected", "연결이 끊겼습니다. 다시 접속하는 중…"))
            if now - lost_at >= self.reconnect_window:
                self._push(NetStatus("failed", "재접속 시간이 지났습니다"))
                return
            await asyncio.sleep(RECONNECT_DELAY)

    async def _session(self) -> str | None:
        """한 번의 연결. 정상적으로 끊기면 None, 다시 접속해도 소용없는 오류면 그 이유."""
        reader, writer = await open_stream(self.host, self.port, CONNECT_TIMEOUT)
        set_nodelay(writer)
        self._writer = writer
        self._out = asyncio.Queue()
        writer_task = asyncio.get_running_loop().create_task(self._write_loop(writer, self._out))
        ping_task: asyncio.Task | None = None
        try:
            self._out.put_nowait(Hello(self.name, self.version, self.token, self.session,
                                          self.mode, self.room, self.friendly_fire, self.same_level,
                                          self.party))
            while True:
                try:
                    _, msg = await read_message(reader)
                except ProtocolError as exc:
                    log.warning("호스트가 보낸 메시지 형식 오류: %s", exc)
                    continue
                if isinstance(msg, Pong):
                    self.rtts.append(max(0.0, time.perf_counter() - msg.client_time))
                    continue
                if isinstance(msg, Welcome):
                    self.player_id = msg.player_id
                    self.token = msg.token
                    self._welcome_count += 1
                    self._push(msg)
                    self._push(NetStatus("connected"))
                    self._welcomed.set()
                    if ping_task is None:
                        ping_task = asyncio.get_running_loop().create_task(self._ping_loop())
                    continue
                if isinstance(msg, ErrorMsg) and msg.code in FATAL_ERRORS:
                    self._push(msg)
                    return msg.message
                self._push(msg)
        except ConnectionError:
            return None
        finally:
            self._out = None
            writer_task.cancel()
            if ping_task is not None:
                ping_task.cancel()
            try:
                writer.close()
            except Exception:
                pass

    async def _write_loop(self, writer: asyncio.StreamWriter, out: asyncio.Queue) -> None:
        """보낼 큐를 비우며 한 줄씩 쓴다."""
        try:
            while True:
                msg = await out.get()
                self._seq += 1
                await write_message(writer, msg, self._seq)
        except (ConnectionError, ProtocolError) as exc:
            log.info("보내기 실패: %s", exc)

    async def _ping_loop(self) -> None:
        """PING_INTERVAL마다 ping. client_time은 이 PC의 perf_counter 시각.

        Windows의 time.monotonic은 약 15.6 ms 단위라 서울 리전 왕복(수 ms)이 0으로 찍힌다 (B-017).
        """
        while True:
            if self._out is not None:
                self._out.put_nowait(Ping(time.perf_counter()))
            await asyncio.sleep(PING_INTERVAL)


async def measure_rtt(host: str, port: int, count: int = 20, interval: float = 0.1) -> list[float]:
    """hello 없이 ping만 count번 보내 왕복 지연(초) 목록을 돌려준다.

    호스트는 hello 전의 ping에 pong으로 답하므로 자리를 차지하지 않는다 (main.py ping).
    """
    reader, writer = await open_stream(host, port, CONNECT_TIMEOUT)
    set_nodelay(writer)
    rtts: list[float] = []
    try:
        for i in range(count):
            await write_message(writer, Ping(time.perf_counter()), i + 1)  # 고해상도 시계 (B-017)
            _, msg = await asyncio.wait_for(read_message(reader), CONNECT_TIMEOUT)
            if isinstance(msg, Pong):
                rtts.append(max(0.0, time.perf_counter() - msg.client_time))
            await asyncio.sleep(interval)
    finally:
        writer.close()
    return rtts


async def fetch_history(host: str, port: int, nickname: str, limit: int = 20,
                        timeout: float = CONNECT_TIMEOUT) -> "History":
    """hello 없이 history_request만 보내 프로필과 대전 기록을 받는다 (매칭 대기열에 들어가지 않음).

    메인 화면의 프로필, 대전 기록 화면이 별도 스레드에서 asyncio.run으로 부른다.
    접속 실패나 시간 초과는 예외(OSError, asyncio.TimeoutError, ConnectionError)로 올린다.
    """
    from core.protocol import History, HistoryRequest

    reader, writer = await open_stream(host, port, timeout)
    try:
        await write_message(writer, HistoryRequest(nickname, limit), 1)
        while True:
            _, msg = await asyncio.wait_for(read_message(reader), timeout)
            if isinstance(msg, History):
                return msg
            if isinstance(msg, ErrorMsg):
                # 호스트가 거절함 (예: 조회가 너무 잦아 rate, S-057): 기다리지 않고 이유를 올린다
                raise ConnectionError(msg.message or msg.code)
    finally:
        writer.close()


async def account_request(host: str, port: int, msg: "Message", timeout: float = CONNECT_TIMEOUT) -> "Account":
    """hello 없이 계정 요청(signup, login, profile_update, dev_set_level) 하나를 보내고 account 응답을 받는다 (S-030).

    개발자 모드 플레이어 조회·조정(dev_players, dev_player_set, S-067)도 같은 길로 보내고 dev_player_list를 받는다.
    메인 화면이 별도 스레드에서 asyncio.run으로 부른다. 접속 실패나 시간 초과는 예외로 올린다.
    """
    from core.protocol import Account, DevPlayerList, DevPlayerSet, DevPlayersRequest

    dev_players = isinstance(msg, (DevPlayersRequest, DevPlayerSet))
    want = DevPlayerList if dev_players else Account
    reader, writer = await open_stream(host, port, timeout)
    try:
        await write_message(writer, msg, 1)
        while True:
            _, reply = await asyncio.wait_for(read_message(reader), timeout)
            if isinstance(reply, want):
                return reply
            if isinstance(reply, ErrorMsg):
                return want(type(msg).type, False, code=reply.code, message=reply.message)
    finally:
        writer.close()
