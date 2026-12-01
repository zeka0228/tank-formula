"""net 테스트. 담당: 에이전트 E.

테스트 항목은 08 테스트와 일정 · 테스트 계획과 에이전트 E 완료 기준을 따른다.

- framing: 왕복, 16 KB 초과 줄, 연결 끊김
- 호스트: hello/welcome, 버전 불일치, 첫 메시지 검사, 닉네임, 정원, player_id 덮어쓰기, drive 초당 제한
- 한 프로세스 안에서 호스트 + RemoteSession 2개로 한 판 완주 (실제 수식, 궤적, 규칙)
- 내 탱크 예측과 보정, 다른 탱크 보간
- 재접속 (자동 재접속, 토큰으로 새 프로그램에서 복귀), 60초(테스트에서는 줄임) 초과 시 판 종료
- DB 훅: 가짜 Store로 호출 순서와 값 확인

호스트는 별도 스레드의 asyncio 루프에서 돌리고, 테스트 본문은 RemoteSession.tick을 직접 부른다.
실제 TCP(127.0.0.1, 빈 포트)를 쓴다.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import fields

import pytest

from core import progression, rules, trajectory
from core.protocol import (
    Drive,
    Turret,
    ErrorMsg,
    Fire,
    FlightDone,
    Hello,
    MatchOver,
    MatchStart,
    Ping,
    PlayerLeft,
    Pong,
    ProtocolError,
    QueueStatus,
    Ready,
    ShotFired,
    TankStateUpdate,
    Turn,
    Welcome,
    encode,
)
from core.protocol import Profile as ProfileMsg
from core.types import ShotSpec
from net import host as host_mod
from net.framing import read_message, write_message
from net.host import Host
from session import RemoteSession, _lerp_angle, _sample

# 정해진 식으로 판을 끝까지 치는 테스트라 공중 장애물(17)을 끈다 (conftest.no_obstacles, S-050)
pytestmark = pytest.mark.usefixtures("no_obstacles")

LEVEL = 3       # 레벨 3: 포물선 직격 식이 비용 한도 안에 들어간다 (레벨 2는 cost_over)
SEED = 7


# ---------------------------------------------------------------------------
# 도우미
# ---------------------------------------------------------------------------


class HostThread:
    """Host를 별도 스레드의 asyncio 루프에서 돌린다."""

    def __init__(self, **kwargs):
        kwargs.setdefault("port", 0)
        kwargs.setdefault("bind", "127.0.0.1")
        kwargs.setdefault("level_id", LEVEL)
        kwargs.setdefault("seed", SEED)
        self.kwargs = kwargs
        self.loop = asyncio.new_event_loop()
        self.host: Host | None = None
        self._ready = threading.Event()
        self.thread = threading.Thread(target=self._main, daemon=True)

    def _main(self):
        asyncio.set_event_loop(self.loop)

        async def run():
            self.host = Host(**self.kwargs)
            await self.host.start()
            self._ready.set()
            await self.host.done.wait()
            await self.host.stop()

        try:
            self.loop.run_until_complete(run())
        finally:
            self._ready.set()

    def start(self, **attrs) -> "HostThread":
        self.thread.start()
        assert self._ready.wait(5)
        for k, v in attrs.items():
            self.call(setattr, self.host, k, v)
        return self

    @property
    def port(self) -> int:
        return self.host.port

    def call(self, fn, *args):
        """호스트 루프 안에서 fn을 부르고 결과를 기다린다 (스레드 안전하게 상태 읽기)."""
        fut = asyncio.run_coroutine_threadsafe(_acall(fn, *args), self.loop)
        return fut.result(5)

    def stop(self):
        if self.host is not None and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.host.done.set)
        self.thread.join(5)


async def _acall(fn, *args):
    return fn(*args)


@pytest.fixture
def host_factory():
    """테스트가 끝나면 호스트와 세션을 모두 정리한다."""
    made: list = []

    def make(**kwargs) -> HostThread:
        attrs = {k: kwargs.pop(k) for k in list(kwargs)
                 if k in ("reconnect_window", "linger", "hello_timeout", "long_drop", "max_long_drops")}
        attrs.setdefault("linger", 0.3)
        h = HostThread(**kwargs).start(**attrs)
        made.append(h)
        return h

    yield make
    for obj in made:
        obj.stop()


@pytest.fixture
def sessions():
    made: list[RemoteSession] = []

    def make(port: int, name: str, **kwargs) -> RemoteSession:
        s = RemoteSession("127.0.0.1", port, name, **kwargs)
        s.events = []
        s.on_event(s.events.append)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def pump(sessions_, until, timeout=10.0, step=0.01):
    """세션들의 tick을 돌리며 until()이 참이 될 때까지 기다린다."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for s in sessions_:
            s.tick(time.monotonic())
        if until():
            return True
        time.sleep(step)
    return False


def aim_shot(state, shooter_id: int, target_id: int) -> ShotSpec:
    """shooter가 정면의 target을 직격하는 포물선 식 (2초 비행). 시작 위치는 서로 마주 본다."""
    a, b = state.tanks[shooter_id], state.tanks[target_id]
    m = trajectory.muzzle_position(a)
    (fx, _, fz), _ = trajectory.basis(a.yaw)
    dist = (b.pos[0] - m[0]) * fx + (b.pos[2] - m[2]) * fz
    dh = b.pos[1] + trajectory.TANK_CENTER_Y - m[1]
    t_end = 2.0
    # 소수 한 자리에 묶은 꼴 t*(a-5*t)은 비용이 15라, 포신 파손(레벨 3 한도 16)이 붙어도 쏠 수 있다 (14 도탄과 부위 파손)
    return ShotSpec(f"{dist / t_end:.1f}*t", f"t*({(dh + 5 * t_end * t_end) / t_end:.1f}-5*t)")


async def raw_connect(port: int):
    """프로토콜을 직접 다루는 시험용 연결."""
    return await asyncio.open_connection("127.0.0.1", port)


def run_async(coro, timeout=10.0):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def joined_pair(host_factory, sessions, **host_kwargs):
    """호스트 하나에 A, B가 접속해 판이 시작된 상태를 만든다."""
    h = host_factory(**host_kwargs)
    a = sessions(h.port, "에이")
    b = sessions(h.port, "비이")
    assert a.connect() and b.connect()
    assert (a.my_id, b.my_id) == (0, 1)
    assert pump([a, b], lambda: a.state is not None and b.state is not None
                and a.state.turn_no == 1 and b.state.turn_no == 1)
    return h, a, b


# ---------------------------------------------------------------------------
# framing
# ---------------------------------------------------------------------------


async def _pipe():
    """서버-클라이언트 소켓 한 쌍을 만든다."""
    got: asyncio.Queue = asyncio.Queue()

    async def on_conn(r, w):
        await got.put((r, w))

    server = await asyncio.start_server(on_conn, "127.0.0.1", 0, limit=host_mod.STREAM_LIMIT)
    port = server.sockets[0].getsockname()[1]
    cr, cw = await asyncio.open_connection("127.0.0.1", port, limit=host_mod.STREAM_LIMIT)
    sr, sw = await got.get()
    return server, (cr, cw), (sr, sw)


def test_framing_roundtrip_and_seq():
    async def body():
        server, (cr, cw), (sr, sw) = await _pipe()
        await write_message(cw, Hello("에이", "dev"), 1)
        await write_message(cw, Ping(1.5), 2)
        assert await read_message(sr) == (1, Hello("에이", "dev"))
        assert await read_message(sr) == (2, Ping(1.5))
        cw.close()
        sw.close()
        server.close()
    run_async(body())


def test_framing_too_long_line_is_skipped():
    """16 KB를 넘는 줄은 too_long으로 거부하고, 다음 줄은 정상으로 읽는다."""
    async def body():
        server, (cr, cw), (sr, sw) = await _pipe()
        cw.write(b"x" * (40 * 1024) + b"\n")
        cw.write(encode(Ping(2.0), 3))
        await cw.drain()
        with pytest.raises(ProtocolError) as exc:
            await read_message(sr)
        assert exc.value.code == "too_long"
        assert await read_message(sr) == (3, Ping(2.0))
        cw.close()
        server.close()
    run_async(body())


def test_framing_eof_is_connection_error():
    async def body():
        server, (cr, cw), (sr, sw) = await _pipe()
        cw.write(b'{"v":1')   # 줄 중간에서 끊김
        await cw.drain()
        cw.close()
        with pytest.raises(ConnectionError):
            await read_message(sr)
        server.close()
    run_async(body())


# ---------------------------------------------------------------------------
# 호스트: 접속 규칙
# ---------------------------------------------------------------------------


def test_hello_gets_welcome_and_profile(host_factory):
    h = host_factory()

    async def body():
        r, w = await raw_connect(h.port)
        await write_message(w, Hello("에이", "dev"), 1)
        seq1, m1 = await read_message(r)
        seq2, m2 = await read_message(r)
        assert isinstance(m1, Welcome) and m1.player_id == 0 and len(m1.token) == 32
        assert m2 == ProfileMsg("에이", ())
        assert (seq1, seq2) == (1, 2)
        # 대기열 안내: 나 혼자 대기 중, 레벨 1 (S-027)
        _, m3 = await read_message(r)
        assert m3 == QueueStatus(waiting=1, level=1, gap=progression.MAX_LEVEL_GAP)
        await write_message(w, Ping(12.5), 2)
        _, pong = await read_message(r)
        assert isinstance(pong, Pong) and pong.client_time == 12.5
        w.close()
    run_async(body())


def test_version_mismatch_disconnects(host_factory):
    h = host_factory()

    async def body():
        r, w = await raw_connect(h.port)
        w.write(json.dumps({"v": 99, "type": "hello", "seq": 1,
                            "data": {"name": "에이", "version": "x"}}).encode() + b"\n")
        await w.drain()
        _, msg = await read_message(r)
        assert isinstance(msg, ErrorMsg) and msg.code == "version"
        with pytest.raises(ConnectionError):
            await read_message(r)
    run_async(body())


@pytest.mark.parametrize("first, code", [
    (Ready(0), "bad_hello"),
    (Hello("A", "dev"), "bad_name"),                 # 1자
    (Hello("가" * 17, "dev"), "bad_name"),           # 17자
    (Hello("에이", "dev", "틀린토큰"), "bad_token"),
])
def test_bad_first_message_rejected(host_factory, first, code):
    h = host_factory()

    async def body():
        r, w = await raw_connect(h.port)
        await write_message(w, first, 1)
        _, msg = await read_message(r)
        assert isinstance(msg, ErrorMsg) and msg.code == code
        with pytest.raises(ConnectionError):
            await read_message(r)
    run_async(body())


def test_full_and_duplicate_name(host_factory, sessions):
    h, a, b = joined_pair(host_factory, sessions)
    c = sessions(h.port, "씨이")
    assert not c.connect()
    assert "자리가 없습니다" in (c.last_error or "")


def test_duplicate_name_rejected_in_lobby(host_factory, sessions):
    h = host_factory()
    a = sessions(h.port, "에이")
    assert a.connect()
    a2 = sessions(h.port, "에이")
    assert not a2.connect()
    assert "닉네임" in (a2.last_error or "")


def test_player_id_is_overwritten(host_factory, sessions):
    """B(1번)가 player_id=0으로 속여 발사해도 호스트는 1번으로 보고 거부한다."""
    h, a, b = joined_pair(host_factory, sessions)
    assert a.state.turn_player == 0
    b.send(Fire(0, ShotSpec("10*t", "0"), 1))
    assert pump([a, b], lambda: any(isinstance(e, ErrorMsg) and e.code == "not_your_turn" for e in b.events))
    # A는 아무것도 받지 않았다 (오류는 보낸 사람에게만)
    assert not any(isinstance(e, ErrorMsg) for e in a.events)
    assert h.call(lambda: h.host.state.phase) == "aim"


def test_drive_rate_limit(host_factory, sessions):
    """drive는 초당 30개까지만. 넘으면 rate 오류."""
    h, a, b = joined_pair(host_factory, sessions)
    for i in range(40):
        a.net.send(Drive(0, 0.0, 1.0, 0.01, i + 1))
    assert pump([a], lambda: sum(isinstance(e, ErrorMsg) and e.code == "rate" for e in a.events) >= 10)
    acks = [e.ack_seq for e in a.events if isinstance(e, TankStateUpdate) and e.id == 0]
    assert max(acks) == 30


def test_shot_rejected_only_to_sender(host_factory, sessions):
    h, a, b = joined_pair(host_factory, sessions)
    a.send(Fire(0, ShotSpec("t**t**t**t", "0"), 1))
    assert pump([a, b], lambda: any(e.type == "shot_rejected" for e in a.events))
    time.sleep(0.1)
    pump([b], lambda: False, timeout=0.05)
    assert not any(e.type == "shot_rejected" for e in b.events)


# ---------------------------------------------------------------------------
# 한 판 완주
# ---------------------------------------------------------------------------


def play_until_over(a: RemoteSession, b: RemoteSession, max_turns: int = 12, timeout: float = 30.0):
    """차례인 쪽이 상대를 겨눠 쏘고, 두 화면 모두 shot_fired를 받으면 바로 flight_done을 보낸다."""
    fired_turns: set[int] = set()
    done_sent: dict[int, set[int]] = {0: set(), 1: set()}
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for s in (a, b):
            s.tick(time.monotonic())
        for s in (a, b):
            st = s.state
            if st is None:
                continue
            if st.phase == "over":
                continue
            if st.phase == "aim" and st.turn_player == s.my_id and st.turn_no not in fired_turns:
                fired_turns.add(st.turn_no)
                s.send(Fire(s.my_id, aim_shot(st, s.my_id, 1 - s.my_id), st.turn_no))
            if st.phase == "flying" and st.turn_no not in done_sent[s.my_id]:
                done_sent[s.my_id].add(st.turn_no)
                s.send(FlightDone(s.my_id, st.turn_no))
        if all(s.state is not None and s.state.phase == "over" for s in (a, b)):
            return True
        if len(fired_turns) > max_turns:
            return False
        time.sleep(0.005)
    return False


class FakeStore:
    """호출을 기록하는 가짜 Store (F의 Store와 같은 이름의 메서드)."""

    def __init__(self):
        self.calls: list[tuple] = []
        self._next = 100

    def upsert_player(self, nickname, token):
        self._next += 1
        self.calls.append(("upsert_player", nickname))
        return self._next

    def progress(self, player_id):
        self.calls.append(("progress", player_id))
        return [(1, 2, 3)]

    def start_match(self, seed, level_id, players, host_version, mode="duel", ranked=True, teams=None):
        self.calls.append(("start_match", seed, level_id, tuple(players)))
        self.mode = (mode, ranked, teams)
        return 7

    def record_shot(self, match_id, turn_no, player_id, spec, record):
        self.calls.append(("record_shot", match_id, turn_no, player_id, spec, record))

    def end_match(self, match_id, winner_id, reason, final_hp, places=None, leavers=None):
        self.calls.append(("end_match", match_id, winner_id, reason, dict(final_hp)))
        self.places, self.leavers = places, leavers

    def stats(self, player_id):
        self.calls.append(("stats", player_id))
        return ((), ())


def test_full_match_two_clients(host_factory, sessions):
    """완료 기준: 호스트 + 클라이언트 2개로 한 판 완주. 두 화면의 결과가 호스트와 같다."""
    store = FakeStore()
    h, a, b = joined_pair(host_factory, sessions, store=store)
    assert play_until_over(a, b)
    host_state = h.call(lambda: h.host.state)
    # 판이 끝나면 호스트가 상태를 정리하므로 끝나기 직전 값은 DB 호출로 확인한다
    winners = {s.state.winner for s in (a, b)}
    assert len(winners) == 1
    winner = winners.pop()
    assert winner in (0, 1)
    for s in (a, b):
        assert s.state.tanks[1 - winner].hp == 0
        assert s.state.tanks[winner].hp > 0
        overs = [e for e in s.events if isinstance(e, MatchOver)]
        places = (1, 2) if winner == 0 else (2, 1)
        assert overs == [MatchOver(winner, winner, places)]   # S-032: 이긴 팀(개인전은 탱크 id)과 순위
        # 발사 결과는 두 화면에 같은 내용으로 왔다
    fired_a = [e for e in a.events if isinstance(e, ShotFired)]
    fired_b = [e for e in b.events if isinstance(e, ShotFired)]
    assert fired_a == fired_b and len(fired_a) >= 2
    assert all(e.impact.kind == "tank" for e in fired_a)

    # DB 훅: 플레이어 2명 → 판 시작 → 발사마다 기록 → 판 종료
    names = [c[0] for c in store.calls]
    assert names[:2] == ["upsert_player", "progress"]
    assert ("start_match", SEED, LEVEL, (101, 102)) in store.calls
    shots = [c for c in store.calls if c[0] == "record_shot"]
    assert len(shots) == len(fired_a)
    assert all(c[1] == 7 for c in shots)
    assert [c[2] for c in shots] == list(range(1, len(shots) + 1))   # turn_no 순서
    end = [c for c in store.calls if c[0] == "end_match"]
    assert len(end) == 1
    _, mid, win_db, reason, final_hp = end[0]
    assert (mid, reason) == (7, "hp")
    assert win_db == 101 + winner
    assert final_hp[102 - winner] == 0
    # 판이 끝나고 linger가 지나면 호스트가 끝난다 (keep 아님)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and h.thread.is_alive():
        time.sleep(0.05)
    assert not h.thread.is_alive()
    assert host_state is None or host_state.phase == "over"


def test_shot_record_fields_match_store():
    """호스트가 채우는 ShotRecord 필드 이름이 F의 ShotRecord에 있는 이름과 겹친다 (stub이면 건너뛰지 않고 빈 값)."""
    from net.db import ShotRecord
    rec = host_mod._make_shot_record({"accepted": True, "cost": 3})
    names = {f.name for f in fields(ShotRecord)}
    if "accepted" in names:
        assert rec.accepted is True
    else:
        assert isinstance(rec, ShotRecord)


def test_profile_from_store(host_factory, sessions):
    store = FakeStore()
    h = host_factory(store=store)
    a = sessions(h.port, "에이")
    assert a.connect()
    assert pump([a], lambda: a.profile is not None)   # profile은 welcome 바로 뒤에 온다
    assert a.profile.nickname == "에이" and a.profile.progress[0].wins == 2


# ---------------------------------------------------------------------------
# 예측, 보정, 보간
# ---------------------------------------------------------------------------


def test_prediction_matches_host(host_factory, sessions):
    """내 drive는 바로 사본에 반영되고, 보정 후 위치가 호스트와 같다."""
    h, a, b = joined_pair(host_factory, sessions)
    start = a.state.tanks[0].pos
    for i in range(10):
        a.send(Drive(0, 1.0, 0.0, 0.05, i + 1))
    moved = a.state.tanks[0].pos
    assert abs((moved[0] - start[0]) ** 2 + (moved[2] - start[2]) ** 2 - 2.5 ** 2) < 1e-6   # 5 m/s × 0.5초
    assert pump([a], lambda: any(isinstance(e, TankStateUpdate) and e.ack_seq == 10 for e in a.events))
    host_pos = h.call(lambda: h.host.state.tanks[0].pos)
    assert a.state.tanks[0].pos == pytest.approx(host_pos)
    assert a.snaps == 0
    # B 화면에서도 100 ms 보간 지연 뒤 같은 곳에 도착한다
    assert pump([b], lambda: b.state.tanks[0].pos == pytest.approx(host_pos), timeout=2)


def test_lerp_angle_short_way():
    assert _lerp_angle(350.0, 10.0, 0.5) == pytest.approx(0.0)
    assert _lerp_angle(10.0, 350.0, 0.25) == pytest.approx(5.0)
    assert _lerp_angle(0.0, 90.0, 0.5) == pytest.approx(45.0)


def test_sample_interpolates_and_clamps():
    buf = [(1.0, (0.0, 0.0, 0.0), 0.0), (2.0, (10.0, 0.0, 0.0), 90.0)]
    assert _sample(buf, 0.5) == ((0.0, 0.0, 0.0), 0.0)
    pos, yaw = _sample(buf, 1.5)
    assert pos == pytest.approx((5.0, 0.0, 0.0)) and yaw == pytest.approx(45.0)
    assert _sample(buf, 3.0) == ((10.0, 0.0, 0.0), 90.0)   # 앞질러 추측하지 않음


# ---------------------------------------------------------------------------
# 재접속
# ---------------------------------------------------------------------------


def _drop_connection(s: RemoteSession) -> None:
    """네트워크 스레드에서 소켓을 강제로 끊는다 (선이 빠진 상황)."""
    loop = s.net._loop
    loop.call_soon_threadsafe(lambda: s.net._writer.transport.abort())


def test_auto_reconnect_keeps_seat(host_factory, sessions):
    """완료 기준: 재접속. 끊겼다가 자동으로 같은 자리에 돌아오고 현재 상태를 다시 받는다."""
    h, a, b = joined_pair(host_factory, sessions)
    a.send(Drive(0, 1.0, 0.0, 0.1, 1))
    assert pump([a, b], lambda: any(isinstance(e, TankStateUpdate) and e.ack_seq == 1 for e in a.events))
    before = h.call(lambda: h.host.state.tanks[0].pos)
    a.events.clear()
    _drop_connection(a)
    assert pump([a, b], lambda: any(isinstance(e, ErrorMsg) and e.code == "disconnected" for e in a.events))
    assert pump([a, b], lambda: any(isinstance(e, MatchStart) for e in a.events), timeout=5)
    assert pump([a, b], lambda: any(isinstance(e, Turn) for e in a.events))
    assert a.my_id == 0 and a.status == "connected"
    assert a.state.tanks[0].pos == pytest.approx(before)
    assert a.state.turn_no == 1 and a.state.turn_player == 0
    # 돌아온 뒤에도 발사가 된다
    a.send(Fire(0, aim_shot(a.state, 0, 1), 1))
    assert pump([a, b], lambda: any(isinstance(e, ShotFired) for e in b.events))


def test_rejoin_with_token_from_new_program(host_factory, sessions):
    """프로그램을 다시 켜서 --token으로 접속하면 같은 자리로 돌아간다."""
    h, a, b = joined_pair(host_factory, sessions)
    token = a.token
    a.close(leave=False)   # 프로그램이 죽은 상황: leave 없이 끊김
    a2 = sessions(h.port, "에이", token=token)
    assert a2.connect()
    assert a2.my_id == 0
    assert pump([a2], lambda: a2.state is not None and a2.state.turn_no == 1)


def test_forfeit_after_reconnect_window(host_factory, sessions):
    """재접속 시간 안에 돌아오지 않으면 남은 사람이 이긴다 (테스트는 0.5초로 줄임)."""
    store = FakeStore()
    h, a, b = joined_pair(host_factory, sessions, store=store, reconnect_window=0.5)
    a.close(leave=False)   # leave 없이 끊김 (선이 빠짐): 재접속 시간을 기다린 뒤 처리
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    assert b.state.winner == 1
    end = [c for c in store.calls if c[0] == "end_match"]
    assert end and end[0][3] == "disconnect"


def test_leave_gives_opponent_win_at_once(host_factory, sessions):
    """B-024: 판 중에 나가기(leave)를 하면 재접속 시간(여기선 60초 그대로)을 기다리지 않고 상대가 바로 이긴다."""
    store = FakeStore()
    h, a, b = joined_pair(host_factory, sessions, store=store, keep=True)
    t0 = time.monotonic()
    a.close()   # Esc → 나가기와 같음: leave를 보내고 닫는다
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    assert time.monotonic() - t0 < 5
    assert b.state.winner == 1
    assert any(isinstance(e, PlayerLeft) and e.id == 0 for e in b.events)
    end = [c for c in store.calls if c[0] == "end_match"]
    assert end and end[0][3] == "disconnect"


def test_leave_then_rematch_same_nickname(host_factory, sessions):
    """B-024: 나간 뒤 같은 닉네임으로 다시 매칭하면 '같은 닉네임' 오류 없이 대기열에 들어간다."""
    h, a, b = joined_pair(host_factory, sessions, level_id=None, keep=True)
    a.close()
    a2 = sessions(h.port, "에이")
    assert a2.connect(), a2.last_error
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    # 결과를 본 b도 다시 매칭하면 둘이 새 판에서 만난다
    b.close()
    b2 = sessions(h.port, "비이")
    assert b2.connect(), b2.last_error
    assert pump([a2, b2], lambda: a2.state is not None and b2.state is not None and b2.state.turn_no == 1)


def test_rematch_without_leave_frees_old_seat(host_factory, sessions):
    """B-024: 예전 클라이언트처럼 leave 없이 끊긴 뒤 같은 닉네임으로 새로 들어와도 받는다.

    재접속을 기다리던 예전 자리는 버려지고(바로 격파 처리), 남아 있던 상대는 곧바로 이긴다.
    """
    h, a, b = joined_pair(host_factory, sessions, level_id=None, keep=True)
    a.close(leave=False)
    assert pump([], lambda: h.call(lambda: h.host.rooms[0].slots[0].conn) is None, timeout=3)
    a2 = sessions(h.port, "에이")
    assert a2.connect(), a2.last_error
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    assert b.state.winner == 1


def test_connected_same_nickname_still_rejected(host_factory, sessions):
    """연결이 살아 있는 같은 닉네임은 여전히 막는다 (창 두 개로 같은 이름)."""
    h, a, b = joined_pair(host_factory, sessions, level_id=None, keep=True)
    a2 = sessions(h.port, "에이")
    assert not a2.connect()
    assert "닉네임" in (a2.last_error or "")
    assert b.state.phase != "over"


def test_left_seat_cannot_reconnect_with_token(host_factory, sessions):
    """스스로 나간 자리는 토큰으로 돌아올 수 없다 (이미 격파 처리됨)."""
    h, a, b = joined_pair(host_factory, sessions, keep=True)
    token = a.token
    a.close()
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    a2 = sessions(h.port, "에이", token=token)
    assert not a2.connect()


def test_leave_in_queue_frees_name(host_factory, sessions):
    """매칭 대기 중에 취소(leave)하고 바로 다시 들어와도 된다."""
    h = host_factory(level_id=None, keep=True)
    a = sessions(h.port, "에이")
    assert a.connect()
    a.close()
    a2 = sessions(h.port, "에이")
    assert a2.connect(), a2.last_error
    assert pump([], lambda: h.call(lambda: len(h.host.queue)) == 1, timeout=3)


def test_reconnect_window_is_ten_seconds():
    """S-069: 끊겼을 때 기다리는 시간은 호스트와 클라이언트 모두 10초, 긴 끊김은 5초 넘게, 3번."""
    from net import client as client_mod
    assert host_mod.RECONNECT_WINDOW == 10.0 and client_mod.RECONNECT_WINDOW == 10.0
    assert host_mod.LONG_DROP == 5.0 and host_mod.MAX_LONG_DROPS == 3


def _drop_and_return(h, a, b) -> None:
    """a의 선을 뽑았다가 자동 재접속으로 돌아올 때까지 기다린다 (재접속 시도 간격 1초)."""
    a.events.clear()
    _drop_connection(a)
    assert pump([a, b], lambda: any(isinstance(e, ErrorMsg) and e.code == "disconnected" for e in a.events))
    assert pump([a, b], lambda: a.status == "connected" and any(isinstance(e, MatchStart) for e in a.events),
                timeout=5)


def test_short_drop_is_not_counted(host_factory, sessions):
    """S-069: 긴 끊김 기준(여기선 5초 그대로)보다 짧게 끊겼다 돌아오면 세지 않는다."""
    h, a, b = joined_pair(host_factory, sessions)
    _drop_and_return(h, a, b)
    assert h.call(lambda: h.host.rooms[0].slots[0].long_drops) == 0
    assert b.state.phase != "over"


def test_after_three_long_drops_next_drop_loses_at_once(host_factory, sessions):
    """S-069: 긴 끊김이 3번 쌓이면 그다음 끊김은 재접속 시간을 기다리지 않고 바로 상대 승리.

    시험에서는 긴 끊김 기준을 0.2초로 줄인다 (자동 재접속이 1초 뒤라 끊길 때마다 긴 끊김이 된다).
    재접속 시간은 30초로 늘려, 판이 끝난 것이 시간 초과가 아니라 즉시 처리 때문임을 보인다.
    """
    store = FakeStore()
    h, a, b = joined_pair(host_factory, sessions, store=store, reconnect_window=30.0, long_drop=0.2)
    for n in (1, 2, 3):
        _drop_and_return(h, a, b)
        assert h.call(lambda: h.host.rooms[0].slots[0].long_drops) == n
        assert b.state.phase != "over"
    t0 = time.monotonic()
    _drop_connection(a)
    assert pump([b], lambda: b.state.phase == "over", timeout=5)
    assert time.monotonic() - t0 < 5
    assert b.state.winner == 1
    end = [c for c in store.calls if c[0] == "end_match"]
    assert end and end[0][3] == "disconnect"


def test_lobby_disconnect_frees_seat(host_factory, sessions):
    """판 전에 나가면 자리가 비고, 다음 사람이 0번을 받는다."""
    h = host_factory()
    a = sessions(h.port, "에이")
    assert a.connect()
    a.close()
    assert pump([], lambda: h.call(lambda: len(h.host.slots)) == 0, timeout=3)
    b = sessions(h.port, "비이")
    assert b.connect() and b.my_id == 0


# ---------------------------------------------------------------------------
# main.py 인자
# ---------------------------------------------------------------------------


def test_main_host_join_args():
    import main
    p = main.build_parser()
    args = p.parse_args(["host", "--port", "9000", "--db", "data/t.db", "--level", "3", "--keep"])
    assert (args.port, args.db, args.level, args.keep, args.players) == (9000, "data/t.db", 3, True, 2)
    args = p.parse_args(["join", "1.2.3.4", "--name", "에이", "--token", "abc"])
    assert (args.ip, args.port, args.name, args.token) == ("1.2.3.4", 7777, "에이", "abc")


def test_main_join_unreachable_returns_1(capsys):
    """호스트가 없으면 접속 실패를 알리고 1로 끝난다 (화면을 열지 않음)."""
    import socket

    import main
    with socket.socket() as s:   # 빈 포트를 하나 얻고 닫아서 아무도 듣지 않게 한다
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert main.main(["join", "127.0.0.1", "--port", str(port), "--name", "에이"]) == 1
    assert "접속 실패" in capsys.readouterr().out


def test_rules_ready_before_match_is_kept(host_factory, sessions):
    """auto_ready=False로 들어와도 직접 보낸 ready로 판이 시작된다."""
    h = host_factory()
    a = sessions(h.port, "에이", auto_ready=False)
    b = sessions(h.port, "비이", auto_ready=False)
    assert a.connect() and b.connect()
    a.send(Ready(0))
    time.sleep(0.1)
    assert h.call(lambda: h.host.state.phase) == "lobby"
    b.send(Ready(1))
    assert pump([a, b], lambda: a.state is not None and b.state is not None)
    assert rules.MAX_HP == a.state.tanks[0].hp


def test_full_match_with_real_store(host_factory, sessions, tmp_path):
    """F의 실제 Store(SQLite)와 연결해 한 판을 끝내면 판, 발사, 전적이 DB에 남는다."""
    import sqlite3

    from net.db import Store

    store = Store(str(tmp_path / "tank.db"))
    try:
        h, a, b = joined_pair(host_factory, sessions, store=store)
        assert play_until_over(a, b)
        winner = a.state.winner
        n_shots = len([e for e in a.events if isinstance(e, ShotFired)])
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and h.thread.is_alive():
            time.sleep(0.05)
        store.flush()
    finally:
        store.close()
    con = sqlite3.connect(tmp_path / "tank.db")
    try:
        (mid, seed, level, w_name, reason), = con.execute(
            "SELECT m.id, m.seed, m.level_id, p.nickname, m.end_reason FROM matches m "
            "JOIN players p ON p.id = m.winner_id").fetchall()
        assert (seed, level, reason) == (SEED, LEVEL, "hp")
        assert w_name == ["에이", "비이"][winner]
        assert con.execute("SELECT COUNT(*) FROM shots WHERE match_id = ? AND accepted = 1",
                           (mid,)).fetchone()[0] == n_shots
        assert con.execute("SELECT COUNT(*) FROM shots WHERE impact_kind = 'tank'").fetchone()[0] == n_shots
        hps = dict(con.execute("SELECT p.nickname, mp.final_hp FROM match_players mp "
                               "JOIN players p ON p.id = mp.player_id").fetchall())
        assert hps[["에이", "비이"][1 - winner]] == 0
    finally:
        con.close()
    assert list(tmp_path.glob("backup-*.db"))   # 판이 끝나면 백업


def test_ping_before_hello_does_not_take_seat(host_factory, sessions):
    """main.py ping: hello 없이 ping에 답하고, 자리를 차지하지 않는다."""
    from net.client import measure_rtt
    h = host_factory()
    rtts = asyncio.run(measure_rtt("127.0.0.1", h.port, count=5, interval=0.0))
    assert len(rtts) == 5 and all(0 <= r < 1.0 for r in rtts)
    assert h.call(lambda: len(h.host.slots)) == 0
    a = sessions(h.port, "에이")
    assert a.connect() and a.my_id == 0


def test_main_ping_prints_rtt(host_factory, capsys):
    import main
    h = host_factory()
    assert main.main(["ping", "127.0.0.1", "--port", str(h.port), "--count", "3"]) == 0
    assert "왕복 지연 3회" in capsys.readouterr().out



# ---------------------------------------------------------------------------
# 레벨 매칭과 경험치 (S-026, S-027)
# ---------------------------------------------------------------------------


def _store_with_xp(tmp_path, **xps):
    """닉네임별 경험치를 미리 넣어 둔 실제 Store."""
    from net.db import Store
    store = Store(str(tmp_path / "tank.db"))
    for nick, xp in xps.items():
        store.upsert_player(nick, "setup")
        if xp:
            store.grant_xp(nick, xp)
    return store


def test_level_matching_pairs_close_levels(host_factory, sessions, tmp_path):
    """레벨 1, 4, 2가 차례로 오면 1과 2가 레벨 1 판을 하고, 4는 대기열에 남는다."""
    store = _store_with_xp(tmp_path, alpha=0, delta=750, bravo=150)
    try:
        h = host_factory(level_id=None, keep=True, seed=None, store=store)
        a = sessions(h.port, "alpha")
        d = sessions(h.port, "delta")
        assert a.connect() and d.connect()
        assert pump([a, d], lambda: d.queue_status is not None and d.queue_status.waiting == 2)
        assert d.queue_status.level == 4 and d.queue_status.gap == 1
        assert d.profile.level == 4 and d.profile.xp == 750
        time.sleep(0.2)
        assert h.call(lambda: len(h.host.rooms)) == 0       # 차이 3이라 아직 안 묶인다
        b = sessions(h.port, "bravo")
        assert b.connect()
        assert pump([a, b], lambda: a.state is not None and b.state is not None)
        assert a.state.level_id == 1 and b.state.level_id == 1     # 판 레벨 = 낮은 쪽
        assert (a.my_id, b.my_id) == (0, 1)
        assert a.queue_status is None
        assert pump([d], lambda: d.queue_status.waiting == 1)
        assert d.state is None
    finally:
        store.close()


def test_level_gap_widens_with_wait(host_factory, sessions):
    """시계를 40초 앞으로 돌리면 허용 차이가 3이 되어 레벨 1과 4가 묶인다 (DB 없이 FakeStore로 레벨 지정)."""
    clock = [1000.0]

    class LevelStore(FakeStore):
        def player_xp(self, pid):
            return {101: 0, 102: 750}[pid]

    h = host_factory(level_id=None, keep=True, store=LevelStore(), clock=lambda: clock[0])
    a = sessions(h.port, "에이")
    b = sessions(h.port, "비이")
    assert a.connect() and b.connect()
    time.sleep(0.2)
    assert h.call(lambda: len(h.host.rooms)) == 0
    clock[0] += 40.0
    assert pump([a, b], lambda: a.state is not None and b.state is not None)
    assert a.state.level_id == 1


def test_keep_host_runs_rooms_at_once(host_factory, sessions):
    """--keep 호스트는 4명이 오면 방 두 개를 동시에 돌린다. 방마다 탱크 id는 0, 1."""
    h = host_factory(level_id=None, keep=True)
    ss = [sessions(h.port, n) for n in ("에이", "비이", "씨이", "디이")]
    for s in ss:
        assert s.connect()
    assert pump(ss, lambda: all(s.state is not None and s.state.turn_no == 1 for s in ss))
    assert h.call(lambda: len(h.host.rooms)) == 2
    assert sorted(s.my_id for s in ss) == [0, 0, 1, 1]
    # 첫 방의 발사는 둘째 방에 가지 않는다
    a, b, c, d = ss
    shooter = a if a.my_id == a.state.turn_player else b
    shooter.send(Fire(shooter.my_id, ShotSpec("10*t", "5*t"), 1))   # DB 없음 → 레벨 1 판이라 1차식
    assert pump([a, b], lambda: any(isinstance(e, ShotFired) for e in b.events))
    time.sleep(0.1)
    pump([c, d], lambda: False, timeout=0.05)
    assert not any(isinstance(e, ShotFired) for e in c.events + d.events)


def test_single_match_host_rejects_third(host_factory, sessions):
    """keep이 아닌 호스트는 판 하나만: 세 번째 사람은 full."""
    h, a, b = joined_pair(host_factory, sessions)
    c = sessions(h.port, "씨이")
    assert not c.connect()
    assert "자리가 없습니다" in (c.last_error or "")


def test_room_dissolves_if_player_leaves_before_start(host_factory, sessions):
    """방이 만들어졌지만 시작 전(ready 전)에 한 명이 나가면, 남은 사람은 대기열로 돌아가 다음 사람과 묶인다."""
    h = host_factory(level_id=None, keep=True)
    a = sessions(h.port, "에이", auto_ready=False)
    b = sessions(h.port, "비이", auto_ready=False)
    assert a.connect() and b.connect()
    assert pump([], lambda: h.call(lambda: len(h.host.rooms)) == 1)
    b.send(Ready(1))
    a.close()
    assert pump([b], lambda: h.call(lambda: len(h.host.rooms)) == 0 and b.queue_status is not None)
    assert b.my_id == 0
    c = sessions(h.port, "씨이")
    assert c.connect()
    # b의 ready는 기억되어 있고 c는 auto_ready이므로 바로 시작한다
    assert pump([b, c], lambda: b.state is not None and c.state is not None and c.state.turn_no == 1)


def test_rewards_after_match_with_real_store(host_factory, sessions, tmp_path):
    """한 판이 끝나면 각자 reward를 받는다: 승자 +100, 패자 +40. profile도 새 값으로 바뀐다."""
    store = _store_with_xp(tmp_path)
    try:
        h, a, b = joined_pair(host_factory, sessions, store=store)
        assert play_until_over(a, b)
        assert pump([a, b], lambda: a.reward is not None and b.reward is not None)
        winner = a.state.winner
        win, lose = (a, b) if winner == 0 else (b, a)
        assert (win.reward.xp_gain, win.reward.xp, win.reward.level, win.reward.prev_level) == (100, 100, 1, 1)
        assert (lose.reward.xp_gain, lose.reward.xp) == (40, 40)
        assert win.profile.xp == 100
        # reward는 match_over 뒤에 온다
        kinds = [e.type for e in win.events if e.type in ("match_over", "reward")]
        assert kinds == ["match_over", "reward"]
    finally:
        store.close()


def test_main_xp_command(tmp_path, capsys):
    import main
    from net.db import Store
    db = str(tmp_path / "t.db")
    with Store(db) as s:
        s.upsert_player("alpha", "t")
    assert main.main(["xp", "alpha", "400", "--db", db]) == 0
    assert "레벨 3" in capsys.readouterr().out
    assert main.main(["xp", "nobody", "10", "--db", db]) == 1
    assert main.main(["xp", "alpha", "1", "--db", str(tmp_path / "none.db")]) == 1


def test_main_host_level_defaults_to_matching():
    import main
    assert main.build_parser().parse_args(["host"]).level is None


# ---------------------------------------------------------------------------
# 프로필과 대전 기록 조회 (S-029)
# ---------------------------------------------------------------------------


def test_history_lookup_without_taking_seat(host_factory, sessions, tmp_path):
    """한 판 끝난 뒤 hello 없이 history_request로 기록을 받는다. 대기열에 들어가지 않는다."""
    from net.client import fetch_history
    store = _store_with_xp(tmp_path)
    try:
        h, a, b = joined_pair(host_factory, sessions, store=store, keep=True)
        assert play_until_over(a, b)
        assert pump([a, b], lambda: a.reward is not None)
        winner = a.state.winner
        hist = asyncio.run(fetch_history("127.0.0.1", h.port, "에이"))
        assert hist.found and hist.nickname == "에이"
        assert (hist.wins, hist.losses, hist.draws) == ((1, 0, 0) if winner == 0 else (0, 1, 0))
        assert hist.xp == (100 if winner == 0 else 40)
        assert len(hist.matches) == 1
        m = hist.matches[0]
        assert m.opponents == ("비이",) and m.result == ("win" if winner == 0 else "loss")
        assert m.reason == "hp" and m.level_id == LEVEL and m.xp_gain == hist.xp
        assert m.shots >= 1 and m.hits == m.shots          # aim_shot은 모두 직격
        assert hist.shots == m.shots and hist.hits == m.hits
        none = asyncio.run(fetch_history("127.0.0.1", h.port, "없는사람"))
        assert not none.found and none.matches == ()
        assert h.call(lambda: len(h.host.queue)) == 0
    finally:
        store.close()


def test_history_without_db_is_empty(host_factory):
    from net.client import fetch_history
    h = host_factory()
    hist = asyncio.run(fetch_history("127.0.0.1", h.port, "에이"))
    assert not hist.found and hist.level == 1


# ---------------------------------------------------------------------------
# 계정: 회원가입, 로그인, 프로필 편집, 개발자 경험치 (S-030)
# ---------------------------------------------------------------------------


def test_signup_login_and_hello_needs_session(host_factory, sessions, tmp_path):
    from core.protocol import Login, ProfileUpdate, Signup
    from net.client import account_request, fetch_history
    store = _store_with_xp(tmp_path)
    try:
        h = host_factory(store=store, keep=True)
        ask = lambda msg: asyncio.run(account_request("127.0.0.1", h.port, msg))   # noqa: E731
        r = ask(Signup("alpha", "pw1234"))
        assert r.ok and r.action == "signup" and len(r.session) == 32
        assert ask(Signup("alpha", "pw9999")).code == "name_taken"
        assert ask(Login("alpha", "nope!")).code == "wrong_password"
        r = ask(Login("alpha", "pw1234"))
        assert r.ok
        session = r.session
        # 세션 없이 가입한 닉네임으로 hello → login_required, 세션이 있으면 들어간다
        bad = sessions(h.port, "alpha")
        assert bad.connect() is False or pump([bad], lambda: bad.status == "failed")
        assert "로그인" in (bad.last_error or "")
        ok = sessions(h.port, "alpha", session=session)
        assert ok.connect()
        assert pump([ok], lambda: ok.my_id is not None)
        # 판(대기열) 중에는 프로필을 못 바꾼다
        assert ask(ProfileUpdate("alpha", session, "alpha", "안녕", 2)).code == "in_match"
        ok.close()
        assert pump([], lambda: h.call(lambda: len(h.host.queue)) == 0)
        r = ask(ProfileUpdate("alpha", session, "alpha", "안녕", 2))
        assert r.ok and r.nickname == "alpha"
        hist = asyncio.run(fetch_history("127.0.0.1", h.port, "alpha"))
        assert (hist.intro, hist.color, hist.has_account) == ("안녕", 2, True)
        # 가입하지 않은 닉네임은 예전처럼 손님으로 들어온다
        guest = sessions(h.port, "guest1")
        assert guest.connect()
        assert pump([guest], lambda: guest.my_id is not None)
    finally:
        store.close()


def test_account_requests_without_db(host_factory):
    from core.protocol import DevSetLevel, Signup
    from net.client import account_request
    h = host_factory()
    r = asyncio.run(account_request("127.0.0.1", h.port, Signup("alpha", "pw1234")))
    assert not r.ok and r.code == "no_db"
    r = asyncio.run(account_request("127.0.0.1", h.port, DevSetLevel("alpha", "x", 3)))
    assert not r.ok and r.code == "no_db"


def test_dev_set_level_only_for_dev_role(host_factory, sessions, tmp_path):
    """개발자 모드 (S-061): DB 역할이 dev인 계정이 자기 세션으로만 레벨을 정한다. 클라이언트 말은 믿지 않는다."""
    from core.protocol import DevSetLevel, Signup
    from net.client import account_request, fetch_history
    store = _store_with_xp(tmp_path)
    try:
        h = host_factory(store=store, keep=True)
        ask = lambda msg: asyncio.run(account_request("127.0.0.1", h.port, msg))   # noqa: E731
        session = ask(Signup("alpha", "pw1234")).session
        # 보통 계정은 거절
        assert ask(DevSetLevel("alpha", session, 3)).code == "not_dev"
        assert fetch_dev(h.port, "alpha") is False
        store.set_dev("alpha", True)
        assert asyncio.run(fetch_history("127.0.0.1", h.port, "alpha")).dev is True
        # 세션이 틀리면 개발자 계정이어도 거절
        assert ask(DevSetLevel("alpha", "0" * 32, 3)).code == "bad_session"
        assert ask(DevSetLevel("alpha", session, 6)).code == "bad_level"
        assert ask(DevSetLevel("alpha", session, 0)).code == "bad_level"
        r = ask(DevSetLevel("alpha", session, 4))
        assert r.ok and r.xp == 750 and r.nickname == "alpha"
        assert asyncio.run(fetch_history("127.0.0.1", h.port, "alpha")).level == 4
        r = ask(DevSetLevel("alpha", session, 1))       # 내리기도 된다
        assert r.ok and r.xp == 0
        # 매칭이나 판 중에는 못 바꾼다
        s = sessions(h.port, "alpha", session=session)
        assert s.connect() and pump([s], lambda: s.my_id is not None)
        assert ask(DevSetLevel("alpha", session, 5)).code == "in_match"
        s.close()
        # 끄면 다시 거절
        assert pump([], lambda: h.call(lambda: len(h.host.queue)) == 0)
        store.set_dev("alpha", False)
        assert ask(DevSetLevel("alpha", session, 5)).code == "not_dev"
    finally:
        store.close()


def test_dev_players_over_network(host_factory, sessions, tmp_path):
    """개발자 모드 플레이어 조회·조정 (S-067): hello 없이도, 판 중 연결에서도 되고, 요청마다 역할을 다시 본다."""
    from core.protocol import DevPlayerSet, DevPlayersRequest, Signup
    from net.client import account_request, fetch_history
    store = _store_with_xp(tmp_path)
    try:
        h = host_factory(store=store, keep=True)
        ask = lambda msg: asyncio.run(account_request("127.0.0.1", h.port, msg))   # noqa: E731
        session = ask(Signup("dev_a", "pw1234")).session
        other = ask(Signup("bravo", "pw1234")).session
        # 보통 계정은 목록도 조정도 거절
        r = ask(DevPlayersRequest("dev_a", session))
        assert (r.type, r.ok, r.code, r.rows) == ("dev_player_list", False, "not_dev", ())
        assert ask(DevPlayerSet("bravo", other, "dev_a", level=5)).code == "not_dev"
        store.set_dev("dev_a", True)
        assert ask(DevPlayersRequest("dev_a", "0" * 32)).code == "bad_session"
        r = ask(DevPlayersRequest("dev_a", session, "bra"))
        assert r.ok and r.total == 1 and r.rows[0].nickname == "bravo" and r.rows[0].level == 1
        r = ask(DevPlayerSet("dev_a", session, "bravo", level=3, mmr=1900))
        assert r.ok and (r.rows[0].level, r.rows[0].mmr) == (3, 1900)
        hist = asyncio.run(fetch_history("127.0.0.1", h.port, "bravo"))
        assert (hist.level, hist.mmr) == (3, 1900)
        assert ask(DevPlayerSet("dev_a", session, "bravo", mmr=99999)).code == "bad_mmr"
        # 대상이 매칭 중이어도 바꿀 수 있다 (자기 레벨과 달리 판에 끼어들지 않는 디버깅용)
        s = sessions(h.port, "bravo", session=other)
        assert s.connect() and pump([s], lambda: s.my_id is not None)
        assert ask(DevPlayerSet("dev_a", session, "bravo", level=2)).ok
        s.close()
        # 이벤트 로그에 조정이 남는다 (세션 원문은 남기지 않는다)
        assert pump([], lambda: bool(store.query_events(kind="dev_player_set")))
        ev = store.query_events(kind="dev_player_set")
        assert any(e["data"].get("target") == "bravo" and e["data"].get("ok") for e in ev)
        assert session not in json.dumps(ev, ensure_ascii=False, default=str)
        # 역할을 끄면 바로 다음 요청부터 거절
        store.set_dev("dev_a", False)
        assert ask(DevPlayersRequest("dev_a", session)).code == "not_dev"
    finally:
        store.close()


def fetch_dev(port: int, nickname: str) -> bool:
    from net.client import fetch_history
    return asyncio.run(fetch_history("127.0.0.1", port, nickname)).dev


def test_turret_syncs_to_host_and_other_client(host_factory, sessions):
    """방향키 포탑 명령 (S-041): 내 화면에는 바로, 호스트와 상대 화면에는 tank_state로 같은 각이 간다.
    늦게 온 tank_state가 내가 막 정한 각을 되돌리지 않는다."""
    h, a, b = joined_pair(host_factory, sessions)
    for i in range(1, 6):
        a.send(Turret(0, 10.0 * i, 4.0 * i))
    assert (a.state.tanks[0].turret, a.state.tanks[0].elev) == (50.0, 20.0)
    assert pump([a, b], lambda: b.state.tanks[0].turret == 50.0 and b.state.tanks[0].elev == 20.0)
    assert h.call(lambda: (h.host.state.tanks[0].turret, h.host.state.tanks[0].elev)) == (50.0, 20.0)
    assert (a.state.tanks[0].turret, a.state.tanks[0].elev) == (50.0, 20.0)
