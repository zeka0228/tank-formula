"""친구 연결 클라이언트 (볼트 19 친구와 초대, S-065). 담당: 에이전트 E.

메뉴에 있는 동안 호스트와 연결 하나를 계속 열어 두고, 친구 목록, 접속 상태, 초대, 파티 소식을 받는다.
게임 연결(net/client.NetClient)과는 따로다. 첫 메시지는 hello가 아니라 social_login이라 자리를 차지하지 않는다.

NetClient처럼 별도 스레드에서 asyncio 루프를 돌리고, 화면 쪽과는 스레드 안전한 큐로만 이야기한다.
- 받은 메시지: ``inbox``에 쌓인다. 화면(client/menu.Shell)이 매 프레임 꺼내 간다.
- 보내기: ``send(msg)``는 어느 스레드에서 불러도 되고 바로 돌아온다. 끊겨 있으면 버린다.
- 끊기면 RETRY_DELAY초마다 다시 접속한다. 로그인이 틀렸거나 다른 곳에서 접속했으면 다시 붙지 않는다.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time

from core.protocol import Message, Ping, SocialLogin, SocialNotice
from net.client import CONNECT_TIMEOUT, open_stream
from net.framing import read_message, set_nodelay, write_message

log = logging.getLogger("tank.social_client")

RETRY_DELAY = 3.0        # 끊긴 뒤 다시 접속하기 전 기다리는 시간 (초)
PING_INTERVAL = 10.0     # 연결이 살아 있는지 확인하는 ping 주기 (초). 끊김을 빨리 알아채려고
FATAL_CODES = frozenset({"login_required", "replaced"})   # 다시 접속해도 소용없는 거절


class SocialClient:
    """호스트와의 친구 연결 하나 (별도 스레드에서 돈다)."""

    def __init__(self, host: str, port: int, nickname: str, session: str):
        self.host = host
        self.port = port
        self.nickname = nickname
        self.session = session
        self.inbox: queue.Queue[Message] = queue.Queue()
        self.connected = False             # 지금 social_login이 받아들여진 상태인지
        self.stopped_reason = ""           # 다시 붙지 않기로 한 이유 (FATAL_CODES)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._out: asyncio.Queue | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._thread_main, name="tank-social", daemon=True)

    def start(self) -> "SocialClient":
        self._thread.start()
        return self

    def send(self, msg: Message) -> bool:
        """보낼 메시지를 넣는다. 연결이 없으면 False (화면이 '연결 중' 안내를 띄운다)."""
        loop, out = self._loop, self._out
        if loop is None or out is None or not self.connected:
            return False
        loop.call_soon_threadsafe(out.put_nowait, msg)
        return True

    def close(self) -> None:
        """연결을 닫고 스레드를 멈춘다. 기다리지 않는다."""
        self._stop.set()
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(lambda: None)
            except RuntimeError:   # 이미 닫힌 루프
                pass

    def poll(self) -> list[Message]:
        """지금까지 받은 메시지를 모두 꺼낸다 (화면 스레드에서)."""
        out = []
        while True:
            try:
                out.append(self.inbox.get_nowait())
            except queue.Empty:
                return out

    # 스레드 --------------------------------------------------------------------
    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._run())
        except Exception:
            log.exception("친구 연결 스레드 오류")
        finally:
            self._loop = None
            loop.close()

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._session()
            except (OSError, asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError) as exc:
                log.info("친구 연결 끊김: %s", exc)
            except Exception:
                log.exception("친구 연결 오류")
            self.connected = False
            if self.stopped_reason or self._stop.is_set():
                return
            # 기다리는 동안에도 close()를 바로 알아채도록 짧게 나눠 잔다
            end = time.monotonic() + RETRY_DELAY
            while time.monotonic() < end and not self._stop.is_set():
                await asyncio.sleep(0.1)

    async def _session(self) -> None:
        reader, writer = await open_stream(self.host, self.port, CONNECT_TIMEOUT)
        set_nodelay(writer)
        out: asyncio.Queue = asyncio.Queue()
        self._out = out
        seq = 0
        reading = sending = None
        try:
            seq += 1
            await write_message(writer, SocialLogin(self.nickname, self.session), seq)
            reading = asyncio.ensure_future(read_message(reader))
            sending = asyncio.ensure_future(out.get())
            next_ping = time.monotonic() + PING_INTERVAL
            while not self._stop.is_set():
                done, _ = await asyncio.wait({reading, sending}, timeout=0.2,
                                             return_when=asyncio.FIRST_COMPLETED)
                if reading in done:
                    _, msg = reading.result()
                    if isinstance(msg, SocialNotice) and msg.action == "social_login":
                        self.connected = msg.ok
                        if not msg.ok and msg.code in FATAL_CODES:
                            self.stopped_reason = msg.code
                    self.inbox.put(msg)
                    if self.stopped_reason:
                        return
                    reading = asyncio.ensure_future(read_message(reader))
                if sending in done:
                    seq += 1
                    await write_message(writer, sending.result(), seq)
                    sending = asyncio.ensure_future(out.get())
                if time.monotonic() >= next_ping:
                    next_ping = time.monotonic() + PING_INTERVAL
                    seq += 1
                    await write_message(writer, Ping(time.perf_counter()), seq)
        finally:
            for task in (reading, sending):
                if task is not None:
                    task.cancel()
            self._out = None
            self.connected = False
            writer.close()
