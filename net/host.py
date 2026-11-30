"""호스트 권위 서버 (07 네트워크). 담당: 에이전트 E.

asyncio TCP 서버. 접속, 턴과 제한 시간, Command 검증과 rules.apply, Event 방송, 재접속.
화면이 없고 core/와 sympy만 쓴다 (EC2에서 실행).
stub: 에이전트 E가 구현한다.
"""

from __future__ import annotations


def run_host(port: int, db_path: str | None) -> None:
    """호스트를 띄우고 판이 끝날 때까지 돈다. db_path가 None이면 DB를 쓰지 않는다."""
    raise NotImplementedError("에이전트 E가 구현할 예정")
