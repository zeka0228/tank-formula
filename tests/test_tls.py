"""TLS 연결 테스트 (S-056).

테스트마다 openssl로 임시 자체 서명 인증서를 만든다 (개인 키를 저장소에 두지 않으려고). openssl이 없으면 건너뛴다.
호스트는 127.0.0.1에 TLS로 띄우고, 클라이언트 쪽은 connect_kwargs를 바꿔 같은 PC 주소에도 TLS를 쓰게 한다.
"""

from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess
import threading
from pathlib import Path

import pytest

from core.protocol import Login, Signup
from net import client as client_mod
from net import tls
from net.host import Host

OPENSSL = shutil.which("openssl")
needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="openssl이 없어 인증서를 만들 수 없음")


def make_cert(folder: Path, name: str = "test.local") -> tuple[Path, Path]:
    """자체 서명 인증서와 키를 만들어 (cert, key) 경로를 돌려준다."""
    cert, key = folder / f"{name}.crt", folder / f"{name}.key"
    subprocess.run([OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", f"/CN={name}", "-addext", f"subjectAltName=DNS:{name}",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    return cert, key


class TlsHost:
    """별도 스레드에서 TLS 호스트를 돌린다."""

    def __init__(self, cert: Path, key: Path):
        self.ctx = tls.server_context(str(cert), str(key))
        self.loop = asyncio.new_event_loop()
        self.host: Host | None = None
        ready = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(self.loop)

            async def go() -> None:
                self.host = Host(port=0, bind="127.0.0.1", keep=True, ssl=self.ctx)
                await self.host.start()
                ready.set()
                await self.host.done.wait()
                await self.host.stop()

            self.loop.run_until_complete(go())

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert ready.wait(5)

    @property
    def port(self) -> int:
        return self.host.port

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.host.done.set)
        self.thread.join(3)


@pytest.fixture
def certs(tmp_path):
    return make_cert(tmp_path, "server"), make_cert(tmp_path, "impostor")


@pytest.fixture
def tls_host(certs):
    (cert, key), _ = certs
    h = TlsHost(cert, key)
    yield h
    h.stop()


def use_pinned(monkeypatch, cert: Path) -> None:
    """클라이언트가 이 인증서 하나만 믿고 127.0.0.1에도 TLS로 붙게 한다."""
    ctx = tls.client_context(cert)
    monkeypatch.setattr(client_mod, "connect_kwargs", lambda host: {"ssl": ctx, "server_hostname": host})


def test_tls_enabled_rules():
    assert tls.tls_enabled("unicustank.duckdns.org", environ={})
    assert tls.tls_enabled("3.35.10.20", environ={})
    assert not tls.tls_enabled("127.0.0.1", environ={})
    assert not tls.tls_enabled("localhost", environ={})
    assert not tls.tls_enabled("::1", environ={})
    assert not tls.tls_enabled("127.0.0.2", environ={})
    assert not tls.tls_enabled("3.35.10.20", environ={"TANK_TLS": "0"})


def test_repo_has_server_certificate_only():
    """저장소에는 공개 인증서만 있고 개인 키는 없다."""
    assert tls.CERT_PATH.exists(), "net/server_cert.pem이 없습니다 (scripts/ec2/setup-tls.ps1)"
    text = tls.CERT_PATH.read_text(encoding="ascii")
    assert "BEGIN CERTIFICATE" in text and "PRIVATE KEY" not in text
    tls.client_context(tls.CERT_PATH)          # 읽을 수 있는 인증서인지


@needs_openssl
def test_ping_over_tls(tls_host, certs, monkeypatch):
    (cert, _), _ = certs
    use_pinned(monkeypatch, cert)
    rtts = asyncio.run(client_mod.measure_rtt("127.0.0.1", tls_host.port, count=3, interval=0.0))
    assert len(rtts) == 3


@needs_openssl
def test_signup_and_login_over_tls(tls_host, certs, monkeypatch):
    """비밀번호가 오가는 계정 요청이 TLS 위에서 그대로 동작한다 (DB 없는 호스트는 거절 응답이라도 account로 온다)."""
    (cert, _), _ = certs
    use_pinned(monkeypatch, cert)
    for msg in (Signup("tlsuser", "secret-pass"), Login("tlsuser", "secret-pass")):
        reply = asyncio.run(client_mod.account_request("127.0.0.1", tls_host.port, msg, timeout=5.0))
        assert reply.action == msg.type


@needs_openssl
def test_other_certificate_is_rejected(tls_host, certs, monkeypatch):
    """고정한 인증서와 다른 인증서를 내미는 서버에는 붙지 않는다 (가로채기 방지)."""
    _, (impostor, _) = certs
    use_pinned(monkeypatch, impostor)
    with pytest.raises(ssl.SSLError):
        asyncio.run(client_mod.measure_rtt("127.0.0.1", tls_host.port, count=1, interval=0.0))


@needs_openssl
def test_plain_client_gets_nothing(tls_host, monkeypatch):
    """TLS 호스트는 평문 ping에 답하지 않는다 (평문으로 몰래 받지 않음)."""
    monkeypatch.setattr(client_mod, "connect_kwargs", lambda host: {})
    with pytest.raises((ConnectionError, OSError, asyncio.TimeoutError)):
        asyncio.run(asyncio.wait_for(
            client_mod.measure_rtt("127.0.0.1", tls_host.port, count=1, interval=0.0), 3.0))


@needs_openssl
def test_net_client_session_over_tls(tls_host, certs, monkeypatch):
    """게임 연결(NetClient)도 hello, welcome, ping이 TLS 위에서 돈다."""
    (cert, _), _ = certs
    use_pinned(monkeypatch, cert)
    from net.host import code_version
    net = client_mod.NetClient("127.0.0.1", tls_host.port, name="암호", version=code_version())
    net.start()
    try:
        assert net.wait_welcome(5.0)
        assert net.player_id is not None
    finally:
        net.close()


@needs_openssl
def test_debug_view_over_tls(tls_host, certs, monkeypatch):
    """디버깅 보기(debug_request)도 TLS로 붙어 호스트 답을 받는다 (평문이면 시간 초과가 났음).

    DB 없는 호스트라 거절(no_db 등)이 오지만, 답이 왔다는 것이 핵심이다.
    """
    (cert, _), _ = certs
    use_pinned(monkeypatch, cert)
    from net import debug
    r = asyncio.run(debug.RemoteDebug("127.0.0.1", tls_host.port, "alpha", "x", timeout=3.0).fetch("net"))
    assert r.get("available") is False
    assert "code" in r, r          # 연결 실패나 시간 초과가 아니라 호스트의 거절 코드
