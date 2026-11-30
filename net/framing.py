"""줄 단위 JSON 읽기/쓰기 (07 네트워크). 담당: 에이전트 E.

한 줄에 메시지 하나, 최대 16 KB (core.protocol.MAX_LINE_BYTES).
stub: 에이전트 E가 asyncio StreamReader/StreamWriter 위에 구현한다.
"""

from __future__ import annotations

import asyncio

from core.protocol import Message


async def read_message(reader: asyncio.StreamReader) -> tuple[int, Message]:
    """한 줄을 읽어 (seq, 메시지)를 돌려준다. 연결이 끊기면 ConnectionError."""
    raise NotImplementedError("에이전트 E가 구현할 예정")


async def write_message(writer: asyncio.StreamWriter, msg: Message, seq: int) -> None:
    """메시지 하나를 한 줄로 써서 보낸다."""
    raise NotImplementedError("에이전트 E가 구현할 예정")
