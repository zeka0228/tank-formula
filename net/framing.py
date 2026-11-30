"""줄 단위 JSON 읽기/쓰기 (07 네트워크). 담당: 에이전트 E.

한 줄에 메시지 하나, 최대 16 KB (core.protocol.MAX_LINE_BYTES).
asyncio StreamReader/StreamWriter 위에서 core.protocol의 encode/decode_envelope를 쓴다.

- 연결이 끊기면 ConnectionError를 던진다 (호출하는 쪽은 이것 하나만 잡으면 된다).
- 형식이 틀린 줄은 ProtocolError를 던진다. 한도를 넘는 줄은 끝까지 읽어 버린 뒤
  ProtocolError("too_long")을 던지므로, 호출하는 쪽이 원하면 다음 줄부터 계속 읽을 수 있다.
"""

from __future__ import annotations

import asyncio
import socket

from core.protocol import MAX_LINE_BYTES, Message, ProtocolError, decode_envelope, encode

# StreamReader 버퍼 한도. 한 줄 16 KB + 줄바꿈 + 여유. 이보다 길면 readuntil이 LimitOverrunError를 낸다.
STREAM_LIMIT = MAX_LINE_BYTES + 1024


async def read_message(reader: asyncio.StreamReader) -> tuple[int, Message]:
    """한 줄을 읽어 (seq, 메시지)를 돌려준다. 연결이 끊기면 ConnectionError."""
    try:
        line = await reader.readuntil(b"\n")
    except asyncio.IncompleteReadError as exc:
        # 줄바꿈 없이 연결이 끝났다 (정상 종료든 중간 끊김이든 같은 처리)
        raise ConnectionError("연결이 끊겼습니다") from exc
    except asyncio.LimitOverrunError:
        # 너무 긴 줄: 줄바꿈이 나올 때까지 버린 뒤 too_long으로 알린다.
        await _discard_line(reader)
        raise ProtocolError("too_long", f"한 줄이 {MAX_LINE_BYTES} bytes를 넘습니다") from None
    except (ConnectionResetError, BrokenPipeError, OSError) as exc:
        raise ConnectionError(str(exc)) from exc
    # decode_envelope가 길이, JSON, 봉투, 필드를 모두 검사한다
    return decode_envelope(line)


async def _discard_line(reader: asyncio.StreamReader) -> None:
    """다음 줄바꿈까지 읽어서 버린다. 그 전에 연결이 끝나면 ConnectionError."""
    while True:
        try:
            await reader.readuntil(b"\n")
            return
        except asyncio.LimitOverrunError as exc:
            # 버퍼에 쌓인 만큼 버리고 계속 찾는다
            await reader.readexactly(exc.consumed)
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError("연결이 끊겼습니다") from exc


async def write_message(writer: asyncio.StreamWriter, msg: Message, seq: int) -> None:
    """메시지 하나를 한 줄로 써서 보낸다. 연결이 끊겼으면 ConnectionError."""
    data = encode(msg, seq)
    try:
        writer.write(data)
        await writer.drain()
    except (ConnectionResetError, BrokenPipeError, OSError) as exc:
        raise ConnectionError(str(exc)) from exc


def set_nodelay(writer: asyncio.StreamWriter) -> None:
    """TCP_NODELAY를 켠다 (작은 메시지를 모아 보내느라 생기는 지연을 없앤다, 07 · 구성)."""
    sock = writer.get_extra_info("socket")
    if sock is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass  # 일부 환경(유닉스 소켓 등)에서는 지원하지 않는다
