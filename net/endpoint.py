"""접속할 서버 고르기: EC2가 응답하면 EC2, 아니면 이 PC 안의 로컬 서버 (S-051).

평소에는 EC2 호스트에 붙는다. 과제를 검증하는 쪽에서 실행할 때는 EC2가 꺼져 있으므로,
EC2가 응답하지 않으면 게임 프로세스 안에 호스트를 하나 띄우고(127.0.0.1, data/local.db)
거기에 붙는다. 그러면 계정, 기록, 매칭, DB까지 EC2 없이 한 PC에서 모두 확인할 수 있다.

- EC2 주소는 저장소 루트의 `server.json` (`{"ec2_host": "이름.duckdns.org", "port": 7777}`)에 적는다.
  EC2는 켤 때마다 공인 IP가 바뀌지만 서버가 부팅 때 DuckDNS에 새 IP를 등록하므로 이름은 그대로다 (S-053).
  IP를 직접 적어도 된다.
  게임 화면에서는 주소를 보여 주지도 고치지도 않는다 (S-055).
- 이번 실행만 다른 주소: 환경 변수 `TANK_SERVER=주소[:포트]` 또는 `main.py menu --server 주소`.
- EC2를 아예 찾지 않기: `TANK_OFFLINE=1` 또는 `main.py menu --offline`.
- 로컬 서버는 127.0.0.1에만 열리므로 다른 PC에서는 보이지 않고, 방화벽 창도 뜨지 않는다.
  같은 PC에서 게임을 하나 더 켜면 그 게임은 이미 떠 있는 로컬 서버를 그대로 쓴다 (2인 매칭 확인용).

ursina 없이 동작한다 (tests/test_endpoint.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from apppaths import APP_ROOT, RES_ROOT

log = logging.getLogger(__name__)

# server.json과 로컬 DB는 exe로 켰으면 exe 옆에서 찾는다 (사용자가 고치는 파일이므로, apppaths)
ROOT = APP_ROOT


def _server_file() -> Path:
    """쓸 server.json. exe 옆(또는 저장소 루트)에 있으면 그것, 없으면 exe 안에 묶어 둔 사본 (S-054).

    파일 하나짜리 exe는 server.json을 안에 넣어 배포하고, 주소를 바꾸고 싶으면 exe 옆에 같은 이름의 파일을 두면 된다.
    """
    outside = APP_ROOT / "server.json"
    return outside if outside.exists() else RES_ROOT / "server.json"


SERVER_FILE = _server_file()
LOCAL_DB = ROOT / "data" / "local.db"
LOCAL_HOST = "127.0.0.1"
DEFAULT_PORT = 7777
LOCAL_DEV_KEY = "local"          # 로컬 서버의 개발자 모드 열쇠 (127.0.0.1에만 열리므로 고정값으로 둔다)
PROBE_TIMEOUT = 1.5              # EC2 응답을 기다리는 시간(초). 넘으면 로컬로 간다
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class Target:
    """고른 접속 대상. kind는 'ec2' 또는 'local'."""

    kind: str
    host: str
    port: int
    reason: str = ""             # 화면에 보여 줄 한 줄 (왜 이 대상인지)


def is_loopback(host: str) -> bool:
    """같은 PC 주소인지."""
    return host.strip().lower() in LOOPBACK


def parse_address(text: str, default_port: int = DEFAULT_PORT) -> tuple[str, int] | None:
    """'주소' 또는 '주소:포트'. 틀리면 None (client.menu_model.parse_address와 같은 규칙)."""
    text = (text or "").strip()
    if not text:
        return None
    host, sep, port_text = text.rpartition(":")
    if not sep:
        host, port_text = text, ""
    if not host or any(not (c.isalnum() or c in ".-") for c in host):
        return None
    if port_text:
        if not port_text.isdigit():
            return None
        port = int(port_text)
    else:
        port = default_port
    return (host, port) if 1 <= port <= 65535 else None


def load_server_file(path: Path = SERVER_FILE) -> tuple[str, int] | None:
    """server.json의 EC2 주소. 파일이 없거나 비었거나 틀리면 None (게임은 로컬로 간다)."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    host = raw.get("ec2_host")
    port = raw.get("port", DEFAULT_PORT)
    if not isinstance(host, str) or not host.strip() or not isinstance(port, int) or isinstance(port, bool):
        return None
    return parse_address(f"{host.strip()}:{port}")


def ec2_candidates(override: str | None = None, saved: tuple[str, int] | None = None,
                   server_file: Path = SERVER_FILE) -> list[tuple[str, int]]:
    """EC2로 시도할 주소들 (앞에 있을수록 우선). 같은 주소와 같은 PC 주소는 뺀다.

    1. 이번 실행에서 직접 준 주소 (--server, TANK_SERVER)
    2. server.json
    3. 이 PC가 마지막으로 EC2에 로그인한 주소
    """
    out: list[tuple[str, int]] = []
    for addr in (parse_address(override) if override else None, load_server_file(server_file), saved):
        if addr and addr not in out and not is_loopback(addr[0]):
            out.append(addr)
    return out


async def _probe_one(host: str, port: int, timeout: float) -> bool:
    """ping 한 번에 pong이 오면 True. 우리 호스트가 아닌 다른 프로그램이 포트를 쓰고 있으면 False."""
    from net.client import measure_rtt
    try:
        rtts = await asyncio.wait_for(measure_rtt(host, port, count=1, interval=0), timeout)
    except Exception:            # 접속 거부, 시간 초과, 이상한 응답 모두 "응답 없음"
        return False
    return bool(rtts)


def probe(addresses: list[tuple[str, int]], timeout: float = PROBE_TIMEOUT) -> list[bool]:
    """주소들을 동시에 확인한다. 모두 합쳐 timeout 남짓이면 끝난다."""
    if not addresses:
        return []

    async def go():
        return await asyncio.gather(*(_probe_one(h, p, timeout) for h, p in addresses))

    return list(asyncio.run(go()))


def choose_target(override: str | None = None, saved: tuple[str, int] | None = None, offline: bool = False,
                  server_file: Path = SERVER_FILE, timeout: float = PROBE_TIMEOUT,
                  local_port: int = DEFAULT_PORT) -> Target:
    """EC2 후보를 확인해 응답하는 첫 주소를, 없으면 로컬 서버를 고른다. 로컬 서버를 띄우지는 않는다."""
    if offline:
        return Target("local", LOCAL_HOST, local_port, "오프라인으로 실행: 이 PC 안의 로컬 서버를 씁니다")
    if override and (addr := parse_address(override)) and is_loopback(addr[0]):
        return Target("local", LOCAL_HOST, addr[1], "같은 PC 주소를 받아 로컬 서버를 씁니다")
    cands = ec2_candidates(override, saved, server_file)
    if not cands:
        return Target("local", LOCAL_HOST, local_port, "EC2 주소가 없어 이 PC 안의 로컬 서버로 실행합니다")
    for addr, ok in zip(cands, probe(cands, timeout)):
        if ok:
            return Target("ec2", addr[0], addr[1], f"EC2 서버 {addr[0]}:{addr[1]}에 연결됨")
    # 화면 문구에는 주소를 넣지 않는다 (S-055). 어느 주소를 확인했는지는 로그에만 남긴다
    log.info("EC2 후보가 응답하지 않음: %s", ", ".join(f"{h}:{p}" for h, p in cands))
    return Target("local", LOCAL_HOST, local_port, "EC2 서버가 응답하지 않아 이 PC 안의 로컬 서버로 실행합니다")


def target_from_env(saved: tuple[str, int] | None = None, override: str | None = None,
                    offline: bool | None = None, environ: dict | None = None, **kw) -> Target:
    """명령줄 값이 없으면 환경 변수 TANK_SERVER, TANK_OFFLINE을 본다."""
    env = os.environ if environ is None else environ
    if override is None:
        override = env.get("TANK_SERVER") or None
    if offline is None:
        offline = env.get("TANK_OFFLINE", "").strip() not in ("", "0")
    return choose_target(override=override, saved=saved, offline=offline, **kw)


class LocalServer:
    """게임 프로세스 안에서 도는 로컬 호스트 (별도 스레드, 자기 asyncio 루프).

    같은 포트에 이미 우리 호스트가 떠 있으면 (같은 PC에서 켠 다른 게임 창) 새로 띄우지 않고 그것을 쓴다.
    """

    def __init__(self, port: int = DEFAULT_PORT, db_path: Path | str = LOCAL_DB, dev_key: str | None = None):
        self.port = port
        self.db_path = Path(db_path)
        self.dev_key = dev_key or os.environ.get("TANK_DEV_KEY") or LOCAL_DEV_KEY
        self.owned = False               # 이 프로세스가 띄웠는지 (False면 다른 창의 서버를 빌려 씀)
        self.error = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._host = None
        self._store = None
        self._thread: threading.Thread | None = None

    def start(self, timeout: float = 5.0) -> bool:
        """서버를 띄우거나 이미 떠 있는 것을 찾는다. 쓸 수 있으면 True."""
        if probe([(LOCAL_HOST, self.port)], timeout=0.5)[0]:
            log.info("로컬 서버가 이미 떠 있어 그대로 씁니다 (%s:%d)", LOCAL_HOST, self.port)
            return True
        from net.db import Store
        from net.host import Host
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._store = Store(str(self.db_path))
        except Exception as exc:          # DB를 못 열어도 게임은 DB 없이 돈다
            log.exception("로컬 DB를 열지 못했습니다")
            self.error = f"DB 열기 실패: {exc}"
            self._store = None
        ready = threading.Event()
        loop = asyncio.new_event_loop()
        self._loop = loop

        def run() -> None:
            asyncio.set_event_loop(loop)

            async def go() -> None:
                try:
                    host = Host(port=self.port, bind=LOCAL_HOST, store=self._store, keep=True, dev_key=self.dev_key)
                    await host.start()
                except Exception as exc:  # 포트를 다른 프로그램이 쓰는 등
                    self.error = f"로컬 서버를 띄우지 못했습니다: {exc}"
                    log.exception("로컬 서버 시작 실패")
                    ready.set()
                    return
                self._host = host
                self.owned = True
                ready.set()
                try:
                    await host.done.wait()
                finally:
                    await host.stop()
                    await asyncio.sleep(0.1)   # 연결 쓰기 태스크가 정리될 시간

            loop.run_until_complete(go())

        self._thread = threading.Thread(target=run, name="local-server", daemon=True)
        self._thread.start()
        ready.wait(timeout)
        if self.owned:
            log.info("로컬 서버 시작: %s:%d, DB %s", LOCAL_HOST, self.port, self.db_path)
        return self.owned

    def stop(self, timeout: float = 3.0) -> None:
        """서버를 멈추고 DB를 닫는다 (창을 닫을 때). 빌려 쓴 서버는 건드리지 않는다."""
        if self.owned and self._loop is not None and self._host is not None:
            self._loop.call_soon_threadsafe(self._host.done.set)
            if self._thread is not None:
                self._thread.join(timeout)
        self.owned = False
        if self._store is not None:
            try:
                self._store.close()
            except Exception:
                log.exception("로컬 DB 닫기 실패")
            self._store = None
