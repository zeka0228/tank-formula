"""EC2 연결 암호화 (TLS, S-056).

게임 통신은 줄 단위 JSON이라 그대로 두면 가입, 로그인 비밀번호가 평문으로 오간다.
EC2 호스트와 클라이언트 사이는 Python ssl 모듈로 TLS를 씌운다. 프로토콜(core.protocol)은 그대로이고
전송 계층만 감싼다.

인증서
- EC2 서버에서 자체 서명 인증서를 만든다 (scripts/ec2/setup-tls.ps1). 개인 키는 서버에만 있고 저장소에 올리지 않는다.
- 공개 인증서만 저장소의 net/server_cert.pem에 두고 exe에도 넣는다.
- 클라이언트는 이 인증서 하나만 믿는다 (인증서 고정, pinning). 다른 인증서를 내미는 서버와는 연결하지 않는다.
  주소 대신 인증서로 서버를 확인하므로 호스트 이름 검사는 끈다 (IP나 다른 이름으로 접속해도 같은 서버면 통과).

평문으로 두는 경우
- 같은 PC 주소(127.0.0.0/8, localhost, ::1): 게임 안에서 띄우는 로컬 서버와 테스트. 밖으로 나가지 않는다.
- 환경 변수 TANK_TLS=0: 같은 네트워크의 PC에서 `main.py host`를 인증서 없이 띄워 시험할 때.
"""

from __future__ import annotations

import ipaddress
import os
import ssl
from pathlib import Path

CERT_PATH = Path(__file__).with_name("server_cert.pem")   # exe에서는 풀린 임시 폴더의 net/ (tank_formula.spec)
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})

_client_ctx: ssl.SSLContext | None = None


def tls_enabled(host: str, environ: dict | None = None) -> bool:
    """이 주소에 TLS로 붙어야 하는지. 같은 PC 주소와 TANK_TLS=0이면 False."""
    env = os.environ if environ is None else environ
    if env.get("TANK_TLS", "").strip() == "0":
        return False
    return not is_loopback(host)


def is_loopback(host: str) -> bool:
    """같은 PC 주소인지 (localhost, ::1, 127.0.0.0/8 전체)."""
    host = host.strip().lower()
    if host in LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False                                     # 이름(DuckDNS 등)은 바깥 주소로 본다


def client_context(cert_path: Path | str | None = None) -> ssl.SSLContext:
    """고정한 서버 인증서 하나만 믿는 클라이언트 컨텍스트. 인증서 파일이 없으면 FileNotFoundError."""
    global _client_ctx
    if cert_path is None and _client_ctx is not None:
        return _client_ctx
    path = Path(cert_path) if cert_path is not None else CERT_PATH
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)        # 기본이 CERT_REQUIRED (인증서 검증 필수)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False                           # 이름 대신 고정한 인증서로 확인한다 (위 설명)
    ctx.load_verify_locations(cafile=str(path))          # 믿는 인증서는 이것 하나뿐 (시스템 인증서 저장소는 쓰지 않음)
    if cert_path is None:
        _client_ctx = ctx
    return ctx


def connect_kwargs(host: str) -> dict:
    """asyncio.open_connection에 넘길 TLS 인자. 평문이면 빈 dict."""
    if not tls_enabled(host):
        return {}
    # server_hostname은 SNI용. 이름 검사는 하지 않으므로 값은 무엇이든 된다
    return {"ssl": client_context(), "server_hostname": host}


def server_context(cert_file: str, key_file: str) -> ssl.SSLContext:
    """호스트용 컨텍스트 (main.py host --tls-cert --tls-key). 클라이언트 인증서는 요구하지 않는다."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return ctx
