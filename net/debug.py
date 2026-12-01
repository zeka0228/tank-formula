"""디버그 창 (개발용): 이벤트 로그, DB 현황, 네트워크 현황을 브라우저 창 하나로 본다. 담당: 에이전트 F.

구조
- 호스트 안에서 작은 HTTP 서버(asyncio)를 하나 더 연다 (`main.py host --debug-port 7780`).
  기본은 127.0.0.1에만 열려 같은 PC에서만 볼 수 있다. EC2라면 SSH 터널로 본다
  (`ssh -L 7780:127.0.0.1:7780 ec2-user@<IP>` 뒤 http://127.0.0.1:7780).
- 페이지(net/debug_page.html)는 1~3초마다 JSON을 가져와 그린다. 외부 라이브러리 없음.
- 네트워크 현황은 게임 루프 안에서 메모리 값만 모아 만든다 (DB, 디스크를 건드리지 않아 수 ms 이하).
- DB 현황과 로그는 Store의 DB 스레드에서 읽고(`await store.call(...)`), 게임 루프는 기다리지 않는다.
- 호스트 없이 DB 파일만 볼 때(`main.py debug --db data/tank.db`)는 같은 페이지를 읽기 전용 연결로 띄운다.
- 게임의 "디버깅 보기" 버튼 (S-062): 개발자 계정으로 로그인한 게임이 자기 PC(127.0.0.1)에 이 서버를 하나 띄우고,
  자료는 게임 연결(debug_request → debug_data)로 호스트에서 받아 온다 (RemoteDebug). EC2도 SSH 터널 없이 된다.

DB 탭은 개발자 모드 전용 (S-062)
- DB 현황(/api/db)은 "디버깅 보기"로 연 창에서만 보인다. 그 창의 자료는 호스트가 DB에서 세션과
  역할(players.role = 'dev')을 확인한 뒤에만 내준다.
- `main.py host --debug-port`와 `main.py debug --db`로 여는 창은 네트워크와 로그 탭만 보이고 DB 탭은 숨는다.

보안
- 루프백(127.0.0.1, ::1, localhost)이 아닌 주소로 열려면 열쇠(--debug-key)가 꼭 있어야 하고,
  요청마다 `?key=열쇠`가 맞아야 한다. 비밀번호, 세션, 토큰은 처음부터 로그와 화면에 없다.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import secrets
import socket
import sqlite3
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

log = logging.getLogger(__name__)

PAGE_PATH = Path(__file__).with_name("debug_page.html")
DEFAULT_DEBUG_PORT = 7780
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
MAX_REQUEST_BYTES = 8192        # 요청 줄 + 헤더 최대 크기 (GET만 받는다)
REQUEST_TIMEOUT = 5.0
EVENTS_LIMIT_MAX = 1000         # 한 번에 보내는 로그 줄 수 상한
LAG_WINDOW = 10.0               # 루프 지연 최대값을 보는 시간 (초)
DEBUG_WHATS = ("net", "db", "events")   # debug_request로 달라고 할 수 있는 자료 (S-062)
CHUNK_CHARS = 12000             # debug_data 한 조각의 base64 글자 수 (한 줄 16 KB 한도 안)
MAX_PARTS = 64                  # 조각 수 상한 (줄인 뒤 약 750 KB). 넘으면 too_big
DB_DEV_ONLY = "DB 현황은 개발자 모드에서만 볼 수 있습니다. 개발자 계정으로 로그인한 게임의 홈 화면에서 '디버깅 보기'를 누르세요."


# ---------------------------------------------------------------------------
# 게임 연결로 보내는 자료 나누기 (S-062)
# ---------------------------------------------------------------------------


def pack_debug(data: Any) -> list[str]:
    """자료를 JSON → zlib → base64로 바꿔 CHUNK_CHARS 글자씩 나눈다. 조각이 MAX_PARTS를 넘으면 ValueError.

    base64는 ASCII뿐이라 한 글자가 1바이트로 나가므로, 조각 하나가 메시지 한 줄 한도(16 KB)를 넘지 않는다.
    """
    raw = json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
    text = base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    chunks = [text[i:i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)] or [""]
    if len(chunks) > MAX_PARTS:
        raise ValueError(f"자료가 너무 큽니다 ({len(chunks)}조각)")
    return chunks


def unpack_debug(chunks: list[str]) -> Any:
    """pack_debug의 반대. 조각을 순서대로 이어 붙여 원래 자료로 되돌린다."""
    return json.loads(zlib.decompress(base64.b64decode("".join(chunks))).decode("utf-8"))


# ---------------------------------------------------------------------------
# 네트워크 현황 (게임 루프 안에서 부른다: 메모리만 읽음)
# ---------------------------------------------------------------------------


def tcp_rtt_ms(writer: Any) -> float | None:
    """운영체제가 재는 TCP 왕복 지연(ms). Linux만 (EC2 호스트). 다른 OS나 실패하면 None.

    Linux의 struct tcp_info에서 tcpi_rtt(마이크로초)는 바이트 68 위치의 u32다.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return None
        raw = sock.getsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_INFO", 11), 104)
        if len(raw) < 72:
            return None
        return round(struct.unpack_from("I", raw, 68)[0] / 1000.0, 2)
    except (OSError, struct.error, AttributeError):
        return None


def _slot_info(slot: Any, now: float) -> dict[str, Any]:
    return {"nickname": slot.name, "id": slot.id, "level": slot.level, "xp": slot.xp,
            "mmr": round(slot.mu), "sigma": round(slot.sigma, 1), "mode": slot.mode,
            "connected": slot.conn is not None,
            "disconnected_s": round(now - slot.disconnected_at, 1) if slot.disconnected_at is not None else None}


def network_snapshot(host: Any) -> dict[str, Any]:
    """호스트의 지금 상태: 연결, 대기열(모드별), 커스텀 방, 진행 중인 방, 메시지 속도, 루프 지연, DB 큐."""
    now = time.monotonic()
    clock_now = host.clock()
    net = host.net
    rate_in, rate_out = net.rates()
    recent_lags = [lag for t, lag in net.lags if now - t <= LAG_WINDOW]

    conns = []
    for c in sorted(host.conns, key=lambda c: c.opened_at):
        slot = c.slot
        where = "조회 전용"
        if slot is not None:
            if slot.room is not None:
                where = f"방 {slot.room.match_id if slot.room.match_id is not None else '?'}"
            elif slot.lobby is not None:
                where = f"커스텀 {slot.lobby.code}"
            else:
                where = f"대기 ({slot.mode})"
        conns.append({
            "peer": c.peer, "nickname": slot.name if slot else None, "where": where,
            "age_s": round(now - c.opened_at, 1),
            "idle_s": round(now - c.last_recv, 1) if c.last_recv is not None else None,
            "msgs_in": c.msgs_in, "msgs_out": c.msgs_out, "send_queue": c.out.qsize(),
            "rtt_ms": tcp_rtt_ms(c.writer), "closed": c.closed,
        })

    queues: dict[str, list[dict[str, Any]]] = {}
    for s in host.queue:
        d = _slot_info(s, clock_now)
        d["waited_s"] = round(clock_now - s.queued_at, 1)
        queues.setdefault(s.mode, []).append(d)

    lobbies = [{"code": lb.code, "mode": lb.mode, "capacity": lb.capacity, "friendly_fire": lb.friendly_fire,
                "players": [s.name for s in lb.slots]} for lb in host.lobbies.values()]

    rooms = []
    for r in host.rooms:
        st = r.state
        players = []
        for s in r.slots:
            d = _slot_info(s, clock_now)
            if st is not None and 0 <= s.id < len(st.tanks):
                d["hp"] = st.tanks[s.id].hp
            if r.teams and 0 <= s.id < len(r.teams):
                d["team"] = r.teams[s.id]
            players.append(d)
        rooms.append({
            "match_id": r.match_id, "mode": r.mode, "ranked": r.ranked, "code": r.code,
            "level_id": r.level_id,
            "phase": st.phase if st else None, "turn_no": st.turn_no if st else None,
            "turn_player": r.slots[st.turn_player].name if st and 0 <= st.turn_player < len(r.slots) else None,
            "time_left_s": round(st.deadline - clock_now, 1) if st is not None and st.deadline else None,
            "players": players,
        })

    store = host.store
    store_info: dict[str, Any] = {"enabled": hasattr(store, "path"), "path": getattr(store, "path", None)}
    if hasattr(store, "_queue"):
        store_info.update(queue=store._queue.qsize(), failed_writes=store.failed_writes,
                          dropped_logs=getattr(store, "dropped_logs", 0))

    return {
        "available": True,
        "version": host.version, "bind": host.bind, "port": host.port, "keep": host.keep,
        "level_fixed": host.level_id, "default_mode": host.default_mode,
        "uptime_s": round(now - net.started_at, 1),
        "matches_played": host.matches_played,
        "connections_total": net.connections_total,
        "msgs_in": net.msgs_in, "msgs_out": net.msgs_out,
        "rate_in": round(rate_in, 1), "rate_out": round(rate_out, 1),
        "loop_lag_ms": {"max": round(max(recent_lags, default=0.0) * 1000, 1),
                        "avg": round(sum(recent_lags) / len(recent_lags) * 1000, 2) if recent_lags else 0.0},
        # 과부하 방지로 거절한 수 (S-057): 연결, 무거운 요청(계정, 기록 조회), 속도 상한으로 버린 메시지
        "limits": {"refused_conns": host.limits.refused_conns, "refused_requests": host.limits.refused_requests,
                   "rate_drops": host.limits.rate_drops} if hasattr(host, "limits") else None,
        "connections": conns, "queues": queues, "lobbies": lobbies, "rooms": rooms, "store": store_info,
    }


# ---------------------------------------------------------------------------
# DB 읽기 (호스트 안: Store의 DB 스레드 / 호스트 없이: 읽기 전용 연결)
# ---------------------------------------------------------------------------


def _open_readonly(db_path: str) -> sqlite3.Connection:
    if not Path(db_path).is_file():
        raise FileNotFoundError(f"DB 파일이 없습니다: {db_path}")
    return sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)


def _offline_db(db_path: str) -> dict[str, Any]:
    from net.db import debug_summary
    conn = _open_readonly(db_path)
    try:
        return debug_summary(conn, db_path)
    finally:
        conn.close()


def _offline_events(db_path: str, filters: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    from net.db import _query_events
    conn = _open_readonly(db_path)
    try:
        return _query_events(conn, filters, limit)
    finally:
        conn.close()


def _event_filters(q: dict[str, str]) -> tuple[dict[str, Any], int]:
    """쿼리 문자열 → query_events 조건과 limit."""
    def num(name: str) -> int | None:
        v = q.get(name, "").strip()
        return int(v) if v.lstrip("-").isdigit() else None
    filters = {
        "kind": q.get("kind") or None, "nickname": q.get("nick") or None,
        "match_id": num("match"), "level": q.get("level") or None, "after_id": num("after"),
    }
    limit = num("limit") or 200
    return filters, max(1, min(EVENTS_LIMIT_MAX, limit))


# ---------------------------------------------------------------------------
# HTTP 서버
# ---------------------------------------------------------------------------


class DebugServer:
    """디버그 페이지와 JSON을 내주는 작은 HTTP 서버 (GET만).

    host가 있으면 호스트 안, 없으면 db_path만으로 (읽기 전용) 동작한다.
    """

    def __init__(self, host: Any = None, store: Any = None, db_path: str | None = None, key: str | None = None,
                 allow_db: bool = False, remote: "RemoteDebug | None" = None, always_key: bool = False):
        """allow_db: DB 탭을 보여 줄지 (S-062). 개발자 확인을 거친 경로(호스트의 debug_request 처리,
        게임의 디버깅 보기 창)만 True로 만든다.
        remote: 자료를 게임 연결로 호스트에서 받아 오는 RemoteDebug (게임의 디버깅 보기 창).
        always_key: 루프백에서도 열쇠를 요구한다 (디버깅 보기 창: 같은 PC의 다른 프로그램이 개발자 세션을 빌려 쓰지 못하게).
        """
        self.host = host
        self.store = store
        self.db_path = db_path
        self.key = key or None
        self.allow_db = allow_db
        self.remote = remote
        self.always_key = always_key
        self.require_key = False
        self.port: int | None = None
        self.bind = "127.0.0.1"
        self._server: asyncio.base_events.Server | None = None

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.bind in ("0.0.0.0", "::") else self.bind
        return f"http://{host}:{self.port}/" + (f"?key={self.key}" if self.require_key else "")

    async def start(self, bind: str = "127.0.0.1", port: int = DEFAULT_DEBUG_PORT) -> None:
        """서버를 연다. 루프백이 아닌 주소인데 열쇠가 없으면 ValueError (밖에서 몰래 보지 못하게)."""
        self.bind = bind
        self.require_key = self.always_key or bind not in LOOPBACK
        if self.require_key and not self.key:
            raise ValueError("디버그 창을 루프백 밖에 열려면 --debug-key가 필요합니다")
        self._server = await asyncio.start_server(self._on_client, bind, port)
        self.port = self._server.sockets[0].getsockname()[1]
        log.info("디버그 창 서버: %s:%d", bind, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            except (asyncio.TimeoutError, Exception):
                pass
            self._server = None

    # 요청 처리 ---------------------------------------------------------------
    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), REQUEST_TIMEOUT)
            if len(head) > MAX_REQUEST_BYTES:
                await self._send(writer, 431, {"error": "요청이 너무 큽니다"})
                return
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split(" ")
            if len(parts) != 3 or parts[0] != "GET":
                await self._send(writer, 405, {"error": "GET만 받습니다"})
                return
            status, body, ctype = await self._route(parts[1])
            await self._send(writer, status, body, ctype)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        except Exception:
            log.exception("디버그 요청 처리 실패")
            try:
                await self._send(writer, 500, {"error": "디버그 서버 오류"})
            except Exception:
                pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _route(self, target: str) -> tuple[int, Any, str]:
        """경로별 응답 (상태 코드, 본문, 형식)."""
        url = urlsplit(target)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        if self.require_key and not hmac.compare_digest(q.get("key", "").encode(), (self.key or "").encode()):
            return 403, {"error": "열쇠(key)가 맞지 않습니다"}, "json"
        path = url.path.rstrip("/") or "/"
        if path in ("/", "/index.html"):
            return 200, PAGE_PATH.read_bytes(), "text/html; charset=utf-8"
        if path == "/api/info":
            # 페이지가 처음에 읽는다: DB 탭을 보일지, 자료가 게임 연결을 거쳐 오는지 (그러면 덜 자주 묻는다)
            return 200, {"db": self.allow_db, "remote": self.remote is not None,
                         "who": self.remote.nickname if self.remote is not None else None}, "json"
        if path == "/api/net":
            if self.remote is not None:
                return 200, await self.remote.fetch("net"), "json"
            return 200, self.net(), "json"
        if path == "/api/db":
            if not self.allow_db:
                return 200, {"available": False, "dev_only": True, "reason": DB_DEV_ONLY}, "json"
            if self.remote is not None:
                return 200, await self.remote.fetch("db"), "json"
            return 200, await self.db(), "json"
        if path == "/api/events":
            if self.remote is not None:
                # 거르기 조건은 호스트가 다시 읽는다. 열쇠는 이 창만의 것이므로 넘기지 않는다
                q.pop("key", None)
                res = await self.remote.fetch("events", urlencode(q))
                return 200, res if "events" in res else {"events": [], **res}, "json"
            filters, limit = _event_filters(q)
            return 200, {"events": await self.events(filters, limit)}, "json"
        return 404, {"error": f"없는 경로: {path}"}, "json"

    def net(self) -> dict[str, Any]:
        if self.host is None:
            return {"available": False, "reason": "호스트 없이 DB 파일만 보는 중입니다"}
        return network_snapshot(self.host)

    async def db(self) -> dict[str, Any]:
        try:
            if self.store is not None and hasattr(self.store, "call"):
                return await self.store.call("debug_summary", store=self.store)
            if self.db_path:
                return await asyncio.to_thread(_offline_db, self.db_path)
        except Exception as exc:
            log.exception("DB 현황 읽기 실패")
            return {"available": False, "reason": f"DB 읽기 실패: {exc}"}
        return {"available": False, "reason": "DB 없이 떠 있는 호스트입니다 (--db 없음)"}

    async def events(self, filters: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        try:
            if self.store is not None and hasattr(self.store, "call"):
                return await self.store.call("query_events", limit=limit, **filters)
            if self.db_path:
                return await asyncio.to_thread(_offline_events, self.db_path, filters, limit)
        except Exception:
            log.exception("로그 읽기 실패")
        return []

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, status: int, body: Any, ctype: str = "json") -> None:
        if ctype == "json":
            data = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        else:
            data = body
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
                  431: "Request Header Fields Too Large", 500: "Internal Server Error"}.get(status, "OK")
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode("latin-1") + data
        )
        await writer.drain()


# ---------------------------------------------------------------------------
# 게임의 "디버깅 보기" 창 (S-062)
# ---------------------------------------------------------------------------


class RemoteDebug:
    """디버그 창 자료를 게임 연결(debug_request → debug_data)로 호스트에서 받아 온다.

    요청마다 짧은 연결을 하나 열고 닫는다 (메인 화면의 기록 조회와 같은 방식, hello 없음).
    실패하면 예외 대신 {"available": False, "reason": ...}를 돌려줘 페이지가 이유를 보여 준다.
    """

    def __init__(self, host: str, port: int, nickname: str, session: str, timeout: float = 5.0):
        self.host = host
        self.port = port
        self.nickname = nickname
        self.session = session
        self.timeout = timeout

    async def fetch(self, what: str, query: str = "") -> dict[str, Any]:
        from core.protocol import DebugData, DebugRequest, ErrorMsg
        from net.client import open_stream
        from net.framing import read_message, write_message
        try:
            # EC2는 TLS로만 받으므로 다른 게임 연결과 같은 open_stream을 쓴다 (S-056).
            # 평문으로 붙으면 서버가 TLS 인사를 기다리느라 응답 없이 시간 초과가 난다
            reader, writer = await open_stream(self.host, self.port, self.timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            return {"available": False, "reason": f"호스트에 연결하지 못했습니다 ({type(exc).__name__})"}
        try:
            await write_message(writer, DebugRequest(self.nickname, self.session, what, query), 1)
            chunks: list[str | None] = []
            while True:
                _, msg = await asyncio.wait_for(read_message(reader), self.timeout)
                if isinstance(msg, ErrorMsg):
                    return {"available": False, "reason": msg.message or msg.code}
                if not isinstance(msg, DebugData) or msg.what != what:
                    continue
                if not msg.ok:
                    return {"available": False, "code": msg.code, "reason": msg.message or msg.code}
                if not chunks:
                    chunks = [None] * max(1, msg.parts)
                if 0 <= msg.part < len(chunks):
                    chunks[msg.part] = msg.chunk
                if all(c is not None for c in chunks):
                    data = unpack_debug([c or "" for c in chunks])
                    return data if isinstance(data, dict) else {"available": False, "reason": "알 수 없는 자료"}
        except Exception as exc:          # 시간 초과, 연결 끊김, 깨진 자료: 페이지에 이유만 보여 준다
            return {"available": False, "reason": f"호스트 응답을 받지 못했습니다 ({type(exc).__name__})"}
        finally:
            writer.close()


class DebugWindow:
    """게임 프로세스 안에서 디버깅 보기 창의 작은 서버를 돌린다 (자기 asyncio 루프를 가진 스레드 하나).

    127.0.0.1의 빈 포트에 열고, 이 창만의 열쇠를 주소에 넣는다. 같은 게임에서 버튼을 다시 누르면
    서버는 그대로 두고 접속 정보만 바꾼 뒤 같은 주소를 연다.
    """

    def __init__(self) -> None:
        self.server: DebugServer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.url: str | None = None

    def open(self, host: str, port: int, nickname: str, session: str, open_browser: bool = True) -> str:
        """서버를 (처음이면) 띄우고 브라우저로 연다. 창 주소를 돌려준다."""
        remote = RemoteDebug(host, port, nickname, session)
        if self.server is None:
            ready = threading.Event()
            box: dict[str, Any] = {}

            def run() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                server = DebugServer(key=secrets.token_urlsafe(16), allow_db=True, remote=remote, always_key=True)
                try:
                    loop.run_until_complete(server.start("127.0.0.1", 0))
                except Exception as exc:
                    box["error"] = exc
                    ready.set()
                    return
                box["server"], box["loop"] = server, loop
                ready.set()
                loop.run_forever()

            threading.Thread(target=run, name="debug-window", daemon=True).start()
            ready.wait(5.0)
            if "error" in box or "server" not in box:
                raise RuntimeError(f"디버깅 보기 창을 열지 못했습니다: {box.get('error', '시간 초과')}")
            self.server, self.loop = box["server"], box["loop"]
        else:
            self.server.remote = remote       # 다른 계정, 다른 서버로 바뀌었을 수 있다
        self.url = self.server.url
        if open_browser:
            open_window(self.url)
        return self.url

    def stop(self) -> None:
        """서버를 닫는다 (게임을 끌 때). 열린 적이 없으면 아무것도 하지 않는다."""
        if self.server is None or self.loop is None:
            return
        server, loop = self.server, self.loop
        self.server = self.loop = None
        try:
            asyncio.run_coroutine_threadsafe(server.stop(), loop).result(2.0)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)


def serve_db(db_path: str, port: int = DEFAULT_DEBUG_PORT, bind: str = "127.0.0.1", open_browser: bool = True) -> None:
    """호스트 없이 DB 파일만으로 디버그 창을 띄운다 (Ctrl+C로 끝). main.py debug --db가 부른다."""
    _open_readonly(db_path).close()   # 파일이 없으면 여기서 FileNotFoundError

    async def main() -> None:
        server = DebugServer(db_path=db_path)
        await server.start(bind, port)
        print(f"디버그 창: {server.url}  (Ctrl+C로 끝)")
        if open_browser:
            open_window(server.url)
        await asyncio.Event().wait()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


def open_window(url: str) -> None:
    """기본 브라우저로 디버그 창을 연다. 실패해도 주소는 이미 출력했으므로 넘어간다."""
    import webbrowser
    try:
        webbrowser.open(url, new=1)
    except Exception:
        pass
