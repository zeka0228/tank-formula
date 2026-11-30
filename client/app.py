"""Ursina 앱 생성, session 연결, Event 분배 (06 렌더링과 UI). 담당: 에이전트 D.

ursina는 client/ 안에서만 import한다. 테스트가 ursina 없이도 돌도록
지금 골격에서는 import하지 않는다.
stub: 에이전트 D가 구현한다.
"""

from __future__ import annotations

from session import Session


def run_app(session: Session) -> None:
    """창을 열고 session과 연결해 게임 화면을 돈다."""
    raise NotImplementedError("에이전트 D가 구현할 예정")
