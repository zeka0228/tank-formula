"""호스트 접속 클라이언트 (07 네트워크). 담당: 에이전트 E.

접속, Command 송신, Event 수신, ping. RemoteSession이 이 모듈을 쓴다.
stub: 에이전트 E가 구현한다.
"""

from __future__ import annotations


class NetClient:
    """호스트 하나와의 TCP 연결."""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
