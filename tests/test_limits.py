"""호스트 과부하 방지 (S-057, net/limits.py) 테스트.

루프백은 기본으로 IP 제한에서 빠지므로, 호스트 테스트는 limits.limit_loopback=True로 켜고 시험한다.
"""

from __future__ import annotations

import asyncio
import time

from core.protocol import Account, encode, ErrorMsg, History, HistoryRequest, Ping, Pong, Signup
from net import limits
from net.framing import STREAM_LIMIT, read_message, write_message
from net.limits import PeerLimits, TokenBucket, is_loopback, peer_ip
from tests.test_net import host_factory, run_async, sessions  # noqa: F401  (pytest 픽스처를 다시 쓴다)


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


# ---------------------------------------------------------------------------
# 단위
# ---------------------------------------------------------------------------


def test_token_bucket_burst_then_refill():
    clock = FakeClock()
    b = TokenBucket(rate=2.0, burst=3.0, clock=clock)
    assert [b.take() for _ in range(4)] == [True, True, True, False]
    clock.t += 0.5                     # 0.5초 → 토큰 1개
    assert b.take() and not b.take()
    clock.t += 100                     # 오래 쉬어도 burst까지만 찬다
    assert [b.take() for _ in range(4)] == [True, True, True, False]
    clock.t -= 50                      # 시계가 뒤로 가도 토큰이 줄지 않는다
    assert not b.take()


def test_peer_ip_and_loopback():
    assert peer_ip(("1.2.3.4", 5555)) == "1.2.3.4"
    assert peer_ip(("::1", 5555, 0, 0)) == "::1"
    assert peer_ip(None) == ""
    assert is_loopback("127.0.0.1") and is_loopback("::1") and is_loopback("")
    assert not is_loopback("1.2.3.4") and not is_loopback("이상한값")


def test_peer_limits_connections_per_ip_and_total():
    pl = PeerLimits(FakeClock())
    for _ in range(limits.MAX_CONNECTIONS_PER_IP):
        assert pl.open("1.2.3.4") is None
    assert pl.open("1.2.3.4") is not None          # 같은 IP는 막힘
    assert pl.open("5.6.7.8") is None              # 다른 IP는 됨
    pl.close("1.2.3.4")
    assert pl.open("1.2.3.4") is None              # 하나 닫으면 다시 됨
    # 루프백은 IP 상한에서 빠진다 (로컬 대전, 로컬 서버 전환)
    for _ in range(limits.MAX_CONNECTIONS_PER_IP + 5):
        assert pl.open("127.0.0.1") is None
    # 전체 상한은 루프백에도 걸린다
    while pl.total < limits.MAX_CONNECTIONS:
        assert pl.open("127.0.0.1") is None
    assert pl.open("127.0.0.1") is not None and pl.refused_conns == 2


def test_peer_limits_account_and_history_buckets():
    clock = FakeClock()
    pl = PeerLimits(clock)
    got = [pl.allow_account("1.2.3.4") for _ in range(int(limits.ACCOUNT_BURST) + 1)]
    assert got[-1] is False and all(got[:-1])
    assert pl.allow_account("5.6.7.8")            # 다른 IP는 따로 센다
    clock.t += 1 / limits.ACCOUNT_RATE             # 토큰 1개 차는 시간
    assert pl.allow_account("1.2.3.4")
    got = [pl.allow_history("1.2.3.4") for _ in range(int(limits.HISTORY_BURST) + 1)]
    assert got[-1] is False and all(got[:-1])
    assert all(pl.allow_history("127.0.0.1") for _ in range(100))   # 루프백은 조회 제한 없음


def test_peer_limits_global_account_cap():
    """IP를 바꿔 가며 보내도 호스트 전체 계정 요청 수는 묶인다."""
    pl = PeerLimits(FakeClock())
    ok = [pl.allow_account(f"10.0.0.{i}") for i in range(int(limits.GLOBAL_ACCOUNT_BURST) + 3)]
    assert ok.count(True) == int(limits.GLOBAL_ACCOUNT_BURST)


def test_peer_limits_forgets_idle_ips():
    clock = FakeClock()
    pl = PeerLimits(clock)
    assert pl.open("1.2.3.4") is None
    pl.allow_history("1.2.3.4")
    clock.t += 1000
    pl.close("1.2.3.4")
    assert "1.2.3.4" not in pl.history and "1.2.3.4" not in pl.per_ip


# ---------------------------------------------------------------------------
# 호스트
# ---------------------------------------------------------------------------


async def _open(port: int):
    return await asyncio.open_connection("127.0.0.1", port, limit=STREAM_LIMIT)


async def _read_until(reader, kind, timeout=3.0):
    while True:
        _, msg = await asyncio.wait_for(read_message(reader), timeout)
        if isinstance(msg, kind):
            return msg


def _strict(h):
    """이 호스트는 루프백에도 IP 제한을 건다."""
    h.call(setattr, h.host.limits, "limit_loopback", True)


def test_host_refuses_connections_over_ip_cap(host_factory):
    h = host_factory()
    _strict(h)

    async def body():
        conns = [await _open(h.port) for _ in range(limits.MAX_CONNECTIONS_PER_IP)]
        # 열린 연결이 모두 세어질 때까지 ping으로 확인
        for r, w in conns:
            await write_message(w, Ping(1.0), 1)
            await _read_until(r, Pong)
        r, w = await _open(h.port)
        err = await _read_until(r, ErrorMsg)
        assert err.code == "rate"
        assert await r.read() == b""            # 바로 닫힌다
        for _, cw in conns:
            cw.close()

    run_async(body())
    assert h.call(lambda: h.host.limits.refused_conns) == 1
    # 다 닫히면 세던 수가 0으로 돌아온다
    end = time.monotonic() + 3
    while h.call(lambda: h.host.limits.total) and time.monotonic() < end:
        time.sleep(0.02)
    assert h.call(lambda: h.host.limits.total) == 0


def test_host_history_spam_gets_rate_error(host_factory):
    h = host_factory()
    _strict(h)

    async def body():
        r, w = await _open(h.port)
        replies = []
        for i in range(int(limits.HISTORY_BURST) + 5):
            await write_message(w, HistoryRequest("cat", 5), i + 1)
            _, msg = await asyncio.wait_for(read_message(r), 3)
            replies.append(msg)
        w.close()
        return replies

    replies = run_async(body())
    assert all(isinstance(m, History) for m in replies[: int(limits.HISTORY_BURST)])
    assert all(isinstance(m, ErrorMsg) and m.code == "rate" for m in replies[int(limits.HISTORY_BURST):])


def test_host_account_spam_gets_rate_and_loop_stays_free(host_factory, tmp_path):
    from net.db import Store
    store = Store(tmp_path / "t.db")
    h = host_factory(store=store)
    _strict(h)

    async def body():
        r, w = await _open(h.port)
        burst = int(limits.ACCOUNT_BURST)
        for i in range(burst + 2):
            await write_message(w, Signup(f"user{i}", "pw1234"), i + 1)
        # 해시가 도는 동안에도 게임 루프는 ping에 바로 답한다 (scrypt가 루프를 막지 않음)
        r2, w2 = await _open(h.port)
        t0 = time.perf_counter()
        await write_message(w2, Ping(1.0), 1)
        await _read_until(r2, Pong)
        ping_s = time.perf_counter() - t0
        got = [await _read_until(r, Account, timeout=10) for _ in range(burst + 2)]
        w.close()
        w2.close()
        return got, ping_s

    try:
        got, ping_s = run_async(body(), timeout=20)
    finally:
        store.close()
    oks = [a for a in got if a.ok]
    rated = [a for a in got if a.code == "rate"]
    assert len(oks) == int(limits.ACCOUNT_BURST) and len(rated) == 2
    assert ping_s < 0.5


def test_host_message_flood_is_dropped_then_disconnected(host_factory, monkeypatch):
    # 시험을 짧게: 한 번에 20개, 거의 채워지지 않는 통. 버린 메시지가 50개를 넘으면 끊는다
    monkeypatch.setattr(limits, "MSG_BURST", 20.0)
    monkeypatch.setattr(limits, "MSG_RATE", 0.01)
    monkeypatch.setattr(limits, "MAX_RATE_DROPS", 50)
    h = host_factory()

    async def body():
        r, w = await _open(h.port)
        # ping 80개를 한꺼번에 밀어 넣는다 (hello 전 ping 한도 100보다 적게)
        w.write(b"".join(encode(Ping(1.0), i + 1) for i in range(80)))
        await w.drain()
        pongs, errors, closed = 0, [], False
        try:
            while True:
                _, msg = await asyncio.wait_for(read_message(r), 3)
                if isinstance(msg, Pong):
                    pongs += 1
                elif isinstance(msg, ErrorMsg):
                    errors.append(msg.code)
        except ConnectionError:
            closed = True
        except asyncio.TimeoutError:
            pass
        w.close()
        return pongs, errors, closed

    pongs, errors, closed = run_async(body(), timeout=15)
    # burst만큼만 답하고, 넘친 것은 버리며 rate 오류는 한 번만 보낸 뒤, 너무 많이 버리면 끊는다
    assert pongs == 20 and errors == ["rate"] and closed
    assert h.call(lambda: h.host.limits.rate_drops) == 51


def test_normal_match_unaffected(host_factory, sessions):  # noqa: F811
    """평소 대전 흐름(접속, ping, 이동)은 상한에 걸리지 않는다."""
    from tests.test_net import joined_pair, pump
    h, a, b = joined_pair(host_factory, sessions)
    _strict(h)
    assert pump([a, b], lambda: False, timeout=1.0) is False   # 1초 동안 정상 ping, 갱신만 오간다
    assert not any(isinstance(e, ErrorMsg) and e.code == "rate" for e in a.events + b.events)
    assert h.call(lambda: h.host.limits.rate_drops) == 0
