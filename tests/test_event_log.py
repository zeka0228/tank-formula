"""디버깅용 이벤트 로그 테스트 (net/db.py log_event, net/host.py 기록 지점, tools/event_log.py). 담당: 에이전트 F.

- 로그는 큐에 넣기만 하고 바로 돌아온다 (1,000건 넣기 시간과 루프 지연)
- 비밀번호, 세션, 토큰은 저장되지 않는다
- 실제 호스트 + 실제 Store로 가입, 로그인, 매칭, 판 진행, 종료, 경험치 변화가 시간순으로 남는다
- 조회 도구가 표, jsonl, csv로 내보낸다
"""

from __future__ import annotations

import asyncio
import csv
import json
import math
import sqlite3
import time

import pytest

from core.protocol import Login, Signup
from core.types import Impact, ShotSpec
from net.db import Store
from tools import event_log as tool

from test_net import host_factory, joined_pair, play_until_over, pump, sessions  # noqa: F401  (fixture)

# 정해진 식으로 판을 끝까지 치는 테스트라 공중 장애물(17)을 끈다 (conftest.no_obstacles, S-050)
pytestmark = pytest.mark.usefixtures("no_obstacles")


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "tank.db"))
    yield s
    s.close()


def _raw_rows(path: str) -> list[tuple]:
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT kind, level, player_id, nickname, match_id, peer, data FROM event_log ORDER BY id").fetchall()
    finally:
        con.close()


# ----------------------------------------------------------------------
# Store.log_event / query_events
# ----------------------------------------------------------------------


def test_log_event_stores_columns_and_json(store):
    store.log_event("login", nickname="cat", peer="1.2.3.4:5", player_id=7, match_id=None, ok=True, code=None)
    store.log_event("shot_fired", nickname="cat", match_id=3, shot=ShotSpec("t", "2*t"),
                    impact=Impact("tank", 1.5, (1.0, 2.0, 3.0), 1), level="debug")
    store.flush()
    rows = _raw_rows(store.path)
    assert rows[0][:6] == ("login", "info", 7, "cat", None, "1.2.3.4:5")
    assert json.loads(rows[0][6]) == {"ok": True, "code": None}
    kind, level, _, _, mid, _, data = rows[1]
    assert (kind, level, mid) == ("shot_fired", "debug", 3)
    d = json.loads(data)
    assert d["shot"] == {"x": "t", "y": "2*t", "z": "0"}
    assert d["impact"]["pos"] == [1.0, 2.0, 3.0] and d["impact"]["tank_id"] == 1


def test_at_has_milliseconds_and_order(store):
    for i in range(3):
        store.log_event("tick", i=i)
    ev = store.query_events(kind="tick")
    assert [e["data"]["i"] for e in ev] == [0, 1, 2]
    assert all(len(e["at"]) == len("2026-11-30T12:00:00.123Z") and e["at"].endswith("Z") for e in ev)


def test_secrets_are_masked(store):
    store.log_event("signup", nickname="cat", password="pw1234", session="abcd", nested={"token": "t0k3n",
                    "list": [{"dev_key": "k"}]}, new_password="zz")
    store.flush()
    raw = _raw_rows(store.path)[0][6]
    for secret in ("pw1234", "abcd", "t0k3n", '"k"', "zz"):
        assert secret not in raw
    d = json.loads(raw)
    assert d["password"] == "***" and d["nested"]["token"] == "***" and d["nested"]["list"][0]["dev_key"] == "***"


def test_odd_values_do_not_break(store):
    store.log_event("weird", f=math.nan, g=math.inf, s={3, 1}, o=object(), level="nope")
    store.flush()
    (kind, level, *_rest, data), = _raw_rows(store.path)
    d = json.loads(data)
    assert level == "info"                      # 모르는 수준은 info로
    assert d["level"] == "nope"                 # 버리지 않고 data에 남긴다 (B-012)
    assert d["f"] == "nan" and d["g"] == "inf" and d["s"] == [1, 3] and isinstance(d["o"], str)


def test_closed_store_log_does_not_raise(tmp_path):
    s = Store(str(tmp_path / "a.db"))
    s.close()
    s.log_event("late", x=1)                     # 예외 없이 버린다
    assert s.dropped_logs == 1


def test_query_filters(store):
    store.log_event("login", nickname="cat", ok=True)
    store.log_event("login", nickname="dog", ok=False, level="warn")
    store.log_event("match_found", match_id=5)
    store.log_event("match_start", match_id=5)
    store.log_event("match_end", match_id=6)
    assert [e["nickname"] for e in store.query_events(kind="login")] == ["cat", "dog"]
    assert len(store.query_events(nickname="dog")) == 1
    assert [e["kind"] for e in store.query_events(kind="match_*")] == ["match_found", "match_start", "match_end"]
    assert [e["kind"] for e in store.query_events(match_id=5)] == ["match_found", "match_start"]
    assert [e["kind"] for e in store.query_events(level="warn")] == ["login"]
    # limit은 최근 것을 고르되 오래된 순으로
    assert [e["kind"] for e in store.query_events(limit=2)] == ["match_start", "match_end"]
    first_at = store.query_events(limit=1)[0]["at"]
    assert store.query_events(since="2999-01-01") == []
    assert len(store.query_events(until="2000-01-01")) == 0 and store.query_events(since=first_at)


def test_synchronous_normal(store):
    # 1 = NORMAL (WAL에서 안전하고 쓰기가 빠름)
    assert store._call(lambda c: c.execute("PRAGMA synchronous").fetchone()[0]) == 1


def test_query_events_async(store):
    store.log_event("x", a=1)

    async def main():
        return await store.call("query_events", kind="x")

    assert asyncio.run(main())[0]["data"] == {"a": 1}


def test_log_event_does_not_block_loop(store):
    """로그 1,000건을 넣어도 asyncio 루프가 멈추지 않는다 (큐에 넣기만 함)."""

    async def main():
        lags: list[float] = []
        stop = False

        async def ticker():
            while not stop:
                t0 = time.perf_counter()
                await asyncio.sleep(0.005)
                lags.append(time.perf_counter() - t0 - 0.005)

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0.02)
        t0 = time.perf_counter()
        for i in range(1000):
            store.log_event("shot_fired", nickname="cat", match_id=1, turn_no=i, shot=ShotSpec("t", "t"),
                            damages=[{"tank": 1, "amount": 10, "hp": 90}])
        enqueue = time.perf_counter() - t0
        await asyncio.sleep(0.1)
        stop = True
        await task
        return enqueue, max(lags)

    enqueue, max_lag = asyncio.run(main())
    assert enqueue < 0.2, f"로그 1000건 큐에 넣기 {enqueue * 1000:.1f} ms"
    assert max_lag < 0.05, f"루프 최대 지연 {max_lag * 1000:.1f} ms"
    store.flush()
    assert len(store.query_events(limit=5000)) == 1000 and store.failed_writes == 0


# ----------------------------------------------------------------------
# 실제 호스트와 연결
# ----------------------------------------------------------------------


def test_host_logs_whole_flow(host_factory, sessions, tmp_path):  # noqa: F811
    """가입, 로그인 실패/성공, 매칭, 판 진행, 종료, 경험치 변화, 끊김이 이벤트 로그에 남는다."""
    from net.client import account_request

    path = str(tmp_path / "tank.db")
    store = Store(path)
    try:
        h = host_factory(store=store)
        ask = lambda msg: asyncio.run(account_request("127.0.0.1", h.port, msg))   # noqa: E731
        assert ask(Signup("alpha", "pw1234")).ok
        assert ask(Login("alpha", "wrong!")).code == "wrong_password"
        r = ask(Login("alpha", "pw1234"))
        assert r.ok
        # 세션 없는 hello는 거절되고 로그에 남는다
        bad = sessions(h.port, "alpha")
        assert bad.connect() is False or pump([bad], lambda: bad.status == "failed")
        a = sessions(h.port, "alpha", session=r.session)
        b = sessions(h.port, "bravo")
        assert a.connect() and b.connect()
        assert pump([a, b], lambda: a.state is not None and b.state is not None and a.state.turn_no == 1)
        assert play_until_over(a, b)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and h.thread.is_alive():
            time.sleep(0.05)
        store.flush()
        events = store.query_events(limit=10000)
    finally:
        store.close()

    kinds = [e["kind"] for e in events]
    for k in ("signup", "login", "hello_rejected", "connect", "queue_join", "match_found", "ready",
              "match_start", "turn", "fire", "shot_fired", "match_over", "match_end", "xp_change", "disconnect"):
        assert k in kinds, f"{k} 없음: {sorted(set(kinds))}"

    def first(kind, **cond):
        return next(e for e in events if e["kind"] == kind and all(e.get(c) == v for c, v in cond.items()))

    # 로그인: 실패(warn)와 성공 둘 다, 비밀번호와 세션 원문은 어디에도 없다
    logins = [e for e in events if e["kind"] == "login"]
    assert [(e["data"]["ok"], e["data"]["code"], e["level"]) for e in logins] == [
        (False, "wrong_password", "warn"), (True, None, "info")]
    assert first("hello_rejected")["data"]["code"] == "login_required"
    raw = json.dumps(events, ensure_ascii=False)
    assert "pw1234" not in raw and "wrong!" not in raw and r.session not in raw

    # 시간 순서: 가입 → 매칭 대기 → 매칭됨 → 판 시작 → 발사 → 판 종료 → 경험치
    order = [kinds.index(k) for k in ("signup", "queue_join", "match_found", "match_start", "fire",
                                      "shot_fired", "match_over", "match_end", "xp_change")]
    assert order == sorted(order)

    # queue_join에 플레이어 레벨이 data로 남는다 (B-012: 로그 수준 인자와 이름이 겹쳤음)
    qj = first("queue_join")
    assert qj["level"] == "info" and qj["data"]["player_level"] >= 1 and "xp" in qj["data"]

    found = first("match_found")
    assert [p["nickname"] for p in found["data"]["players"]] == ["alpha", "bravo"]
    mid = first("match_start")["match_id"]
    assert mid is not None and found["match_id"] is None   # 매칭 순간에는 아직 DB 판 번호가 없다
    # 판 안의 기록은 모두 같은 판 번호
    for k in ("turn", "fire", "shot_fired", "match_over", "match_end", "xp_change"):
        assert all(e["match_id"] == mid for e in events if e["kind"] == k), k
    shot = first("shot_fired")
    assert shot["nickname"] in ("alpha", "bravo") and shot["data"]["shot"]["x"].endswith("*t")
    assert shot["data"]["damages"] and shot["data"]["impact"]["kind"] == "tank"
    fire = first("fire")
    assert fire["data"]["shot"] == shot["data"]["shot"]
    end = first("match_end")
    assert end["data"]["reason"] == "hp" and min(end["data"]["final_hp"].values()) == 0
    xps = [e for e in events if e["kind"] == "xp_change"]
    assert {e["nickname"] for e in xps} == {"alpha", "bravo"}
    for e in xps:
        d = e["data"]
        assert d["xp_after"] - d["xp_before"] == d["gain"] > 0
    # DB의 경험치와 로그가 맞다
    con = sqlite3.connect(path)
    db_xp = dict(con.execute("SELECT nickname, xp FROM players"))
    con.close()
    assert {e["nickname"]: e["data"]["xp_after"] for e in xps} == {n: db_xp[n] for n in ("alpha", "bravo")}


def test_null_store_has_log_event():
    from net.host import NullStore
    assert NullStore().log_event("x", a=1) is None


# ----------------------------------------------------------------------
# tools/event_log.py
# ----------------------------------------------------------------------


@pytest.fixture
def filled_db(tmp_path):
    path = str(tmp_path / "tank.db")
    with Store(path) as s:
        s.log_event("signup", nickname="고양이", ok=True)
        s.log_event("login", nickname="고양이", ok=False, code="wrong_password", level="warn")
        s.log_event("match_start", match_id=3, seed=7)
        s.log_event("shot_fired", nickname="고양이", match_id=3, shot={"x": "t", "y": "t"}, long="가" * 300)
        s.log_event("match_end", match_id=3, reason="hp")
    return path


def test_tool_table(filled_db, capsys):
    assert tool.main([filled_db]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5 and "signup" in lines[0] and "#3" in lines[2]
    assert all(len(line) < 250 for line in lines)   # 긴 data는 잘린다


def test_tool_filters_and_jsonl(filled_db, tmp_path, capsys):
    out = tmp_path / "out" / "log.jsonl"
    assert tool.main([filled_db, "--match", "3", "--kind", "match_*", "--format", "jsonl", "--out", str(out),
                      "--limit", "0"]) == 0
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in rows] == ["match_start", "match_end"] and rows[0]["data"]["seed"] == 7
    assert tool.main([filled_db, "--nick", "고양이", "--level", "warn", "--format", "jsonl"]) == 0
    got = capsys.readouterr().out
    assert '"login"' in got and "signup" not in got.split("저장했습니다")[-1]


def test_tool_csv_with_bom(filled_db, tmp_path):
    out = tmp_path / "log.csv"
    assert tool.main([filled_db, "--format", "csv", "--out", str(out)]) == 0
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(out.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0] == list(tool.EVENT_COLUMNS) and len(rows) == 6
    assert json.loads(rows[1][-1]) == {"ok": True}


def test_tool_summary(filled_db, capsys):
    assert tool.main([filled_db, "--summary"]) == 0
    out = capsys.readouterr().out
    assert "signup" in out and "match_end" in out and len(out.splitlines()) == 5


def test_tool_missing_file_does_not_create(tmp_path, capsys):
    missing = tmp_path / "none.db"
    assert tool.main([str(missing)]) == 2
    assert not missing.exists()


def test_tool_reads_while_store_open(tmp_path, capsys):
    """호스트가 DB를 열고 쓰는 중에도 읽기 전용으로 읽힌다 (WAL)."""
    path = str(tmp_path / "tank.db")
    with Store(path) as s:
        s.log_event("a")
        s.flush()
        assert tool.main([path, "--format", "jsonl"]) == 0
        s.log_event("b")
    assert '"kind": "a"' in capsys.readouterr().out


def test_item_pickup_log_does_not_crash(tmp_path):
    """B-027: 아이템을 주우면 _log("item_pickup", kind=...)가 _log의 kind 인자와 겹쳐 TypeError로
    그 플레이어 연결 처리가 죽었다. 부하 테스트(Q-033) 호스트 로그에서 발견. 이제 item_kind로 남긴다."""
    from core import rules
    from core.items import ItemDrop, ItemPickup
    from core.protocol import ItemsUpdate
    from net.host import Host, Room, Slot

    st = Store(str(tmp_path / "t.db"))
    host = Host(port=0, store=st)
    a, b = Slot(id=0, name="aa", token="x"), Slot(id=1, name="bb", token="y")
    room = Room([a, b], 1)
    room.state, _ = rules.new_match(1, 1, ["aa", "bb"])
    pick = ItemPickup(0, 3, "heal", (0.0, 0.0, 0.0), 90, 0)
    drop = ItemDrop(4, "boost", (1.0, 0.0, 1.0))
    host._log_events(room, [ItemsUpdate((drop,), (0, 0), (4,), pick)], None)
    st.close()
    rows = [r for r in _raw_rows(str(tmp_path / "t.db")) if r[0] == "item_pickup"]
    assert rows and json.loads(rows[0][-1])["item_kind"] == "heal"
