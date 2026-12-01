"""디버그 창 테스트 (net/debug.py, Store.debug_summary, main.py debug). 담당: 에이전트 F.

- 호스트 안 디버그 서버: 페이지, 네트워크 현황, DB 현황, 로그 이어 받기
- 루프백 밖에 열 때 열쇠 검사
- 호스트 없이 DB 파일만 볼 때 (읽기 전용)
- 예전 스키마 DB에서도 DB 현황이 나오는지
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request

import pytest

from net.db import DEV_ACCOUNTS

from net import debug
from net.db import Store, apply_migrations
from net.host import NetCounters

from test_net import host_factory, joined_pair, play_until_over, pump, sessions  # noqa: F401  (fixture)

# 정해진 식으로 판을 끝까지 치는 테스트라 공중 장애물(17)을 끈다 (conftest.no_obstacles, S-050)
pytestmark = pytest.mark.usefixtures("no_obstacles")


def get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def get_json(url: str) -> dict:
    status, body = get(url)
    assert status == 200, (status, body[:200])
    return json.loads(body)


# ----------------------------------------------------------------------
# 호스트 안 디버그 서버
# ----------------------------------------------------------------------


def test_host_debug_server_shows_everything(host_factory, sessions, tmp_path):  # noqa: F811
    store = Store(str(tmp_path / "tank.db"))
    try:
        h, a, b = joined_pair(host_factory, sessions, store=store, keep=True, debug_port=0)
        base = f"http://127.0.0.1:{h.host.debug_port}"
        assert h.host.debug_server.url == base + "/"

        # 페이지
        status, html = get(base + "/")
        assert status == 200 and "탱크 대전 디버그" in html.decode("utf-8")

        # 네트워크: 두 사람이 한 방에 있다
        n = get_json(base + "/api/net")
        assert n["available"] and n["port"] == h.port
        names = sorted(c["nickname"] for c in n["connections"])
        assert names == ["비이", "에이"]
        assert all(c["msgs_in"] >= 2 and c["msgs_out"] >= 2 for c in n["connections"])
        if sys.platform.startswith("linux"):
            assert all(isinstance(c["rtt_ms"], float) for c in n["connections"])
        (room,) = n["rooms"]
        assert room["phase"] == "aim" and room["turn_no"] == 1 and room["match_id"] is not None
        assert [p["nickname"] for p in room["players"]] == ["에이", "비이"]
        assert all(p["hp"] == 100 and p["connected"] for p in room["players"])
        assert n["store"]["enabled"] and n["store"]["failed_writes"] == 0
        assert n["msgs_in"] >= 4 and n["loop_lag_ms"]["max"] >= 0

        # 한 판 끝까지
        assert play_until_over(a, b)
        store.flush()
        d = get_json(base + "/api/db")
        assert d["available"] and d["counts"]["matches"] == 1 and d["counts"]["shots"] >= 1
        (m,) = d["recent_matches"]
        assert m["ended_at"] and m["end_reason"] == "hp" and len(m["players"]) == 2
        # 심어 둔 개발자 계정(S-061, net/db.DEV_ACCOUNTS)은 판을 하지 않은 계정으로 함께 보인다
        dev_nicks = {n for n, _ in DEV_ACCOUNTS}
        assert {p["nickname"] for p in d["players"]} - dev_nicks == {"에이", "비이"}
        assert all(p["mmr"] is not None for p in d["players"])
        assert d["store"]["queue"] >= 0 and d["schema_version"] >= 4
        kinds = {k["kind"] for k in d["log_kinds"]}
        assert {"match_start", "shot_fired", "match_end"} <= kinds

        # 로그: 최근 것 → after로 이어 받기 (빠지는 줄 없음)
        first = get_json(base + "/api/events?limit=5")["events"]
        assert len(first) == 5 and first == sorted(first, key=lambda e: e["id"])
        all_ev = get_json(base + "/api/events?limit=1000")["events"]
        mid = all_ev[len(all_ev) // 2]["id"]
        rest = get_json(base + f"/api/events?after={mid}&limit=1000")["events"]
        assert [e["id"] for e in rest] == [e["id"] for e in all_ev if e["id"] > mid]
        shots = get_json(base + "/api/events?kind=shot_*&nick=에이".replace("에이", "%EC%97%90%EC%9D%B4"))["events"]
        assert shots and all(e["kind"].startswith("shot_") and e["nickname"] == "에이" for e in shots)

        # 잘못된 경로, 방법
        assert get(base + "/nope")[0] == 404
        req = urllib.request.Request(base + "/api/net", data=b"x", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            code = 200
        except urllib.error.HTTPError as e:
            code = e.code
        assert code == 405
    finally:
        store.close()


def test_debug_server_without_db(host_factory):  # noqa: F811
    h = host_factory(debug_port=0)
    base = f"http://127.0.0.1:{h.host.debug_port}"
    d = get_json(base + "/api/db")
    assert d["available"] is False and "--db" in d["reason"]
    assert get_json(base + "/api/events")["events"] == []
    n = get_json(base + "/api/net")
    assert n["connections"] == [] and n["store"]["enabled"] is False


def test_debug_not_opened_by_default(host_factory):  # noqa: F811
    h = host_factory()
    assert h.host.debug_server is None and h.host.debug_port is None


def test_non_loopback_needs_key(host_factory):  # noqa: F811
    async def try_start():
        s = debug.DebugServer()
        await s.start("0.0.0.0", 0)

    with pytest.raises(ValueError):
        asyncio.run(try_start())

    h = host_factory(debug_port=0, debug_bind="0.0.0.0", debug_key="열쇠")
    base = f"http://127.0.0.1:{h.host.debug_port}"
    assert get(base + "/api/net")[0] == 403
    assert get(base + "/api/net?key=wrong")[0] == 403
    assert get(base + "/?key=%EC%97%B4%EC%87%A0")[0] == 200
    assert get_json(base + "/api/net?key=%EC%97%B4%EC%87%A0")["available"]
    assert "key=" in h.host.debug_server.url


def test_debug_request_does_not_stall_game_loop(host_factory, sessions, tmp_path):  # noqa: F811
    """디버그 요청 200번을 보내는 동안 호스트 tick 지연이 50 ms를 넘지 않는다."""
    store = Store(str(tmp_path / "tank.db"))
    try:
        h, a, b = joined_pair(host_factory, sessions, store=store, debug_port=0)
        base = f"http://127.0.0.1:{h.host.debug_port}"
        t0 = time.monotonic()
        for i in range(200):
            get(base + ("/api/net", "/api/db", "/api/events?limit=300")[i % 3])
        elapsed = time.monotonic() - t0
        lags = h.call(lambda: [lag for t, lag in h.host.net.lags if t >= t0])
        assert lags and max(lags) < 0.05, f"최대 tick 지연 {max(lags) * 1000:.1f} ms ({elapsed:.2f}초 동안)"
    finally:
        store.close()


# ----------------------------------------------------------------------
# 호스트 없이 DB 파일만
# ----------------------------------------------------------------------


def test_offline_server_reads_db_file(tmp_path):
    path = str(tmp_path / "tank.db")
    with Store(path) as s:
        a = s.upsert_player("alpha", "t")
        b = s.upsert_player("bravo", "t")
        mid = s.start_match(1, 1, [a, b], "v")
        s.end_match(mid, a, "hp", {a: 50, b: 0})
        s.log_event("login", nickname="alpha", ok=True)

    async def main():
        server = debug.DebugServer(db_path=path)
        await server.start("127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.port}"
        loop = asyncio.get_running_loop()
        try:
            n = await loop.run_in_executor(None, get_json, base + "/api/net")
            d = await loop.run_in_executor(None, get_json, base + "/api/db")
            e = await loop.run_in_executor(None, get_json, base + "/api/events?kind=login")
        finally:
            await server.stop()
        return n, d, e

    n, d, e = asyncio.run(main())
    assert n["available"] is False
    assert d["counts"]["matches"] == 1 and d["recent_matches"][0]["winner"] == "alpha" and "store" not in d
    assert [x["nickname"] for x in e["events"]] == ["alpha"]
    # 읽기 전용이라 파일을 바꾸지 않는다 (WAL 파일도 만들지 않음)
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM event_log").fetchone()[0] == 1
    con.close()


def test_debug_summary_on_old_schema(tmp_path):
    """MMR, 경험치 열이 없는 예전 DB(001만 적용)에서도 현황이 나온다."""
    mig = tmp_path / "mig"
    mig.mkdir()
    from net.db import MIGRATIONS_DIR
    (mig / "001_init.sql").write_text((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"), encoding="utf-8")
    conn = sqlite3.connect(str(tmp_path / "old.db"), isolation_level=None)
    apply_migrations(conn, mig)
    conn.execute("INSERT INTO players (nickname, token_hash, created_at) VALUES ('old', 'h', 'now')")
    conn.execute("INSERT INTO matches (seed, level_id, host_version, started_at) VALUES (1, 1, 'v', 'now')")
    from net.db import debug_summary
    d = debug_summary(conn)
    conn.close()
    assert d["schema_version"] == 1 and d["counts"]["players"] == 1
    assert d["recent_matches"][0]["mode"] == "duel" and d["players"][0]["mmr"] is None
    assert "log_kinds" not in d


def test_main_debug_mode(tmp_path, capsys):
    import main
    assert main.main(["debug", "--db", str(tmp_path / "none.db"), "--no-browser"]) == 2
    assert not (tmp_path / "none.db").exists()
    assert main.main(["debug", "--no-browser"]) == 0
    assert "http://127.0.0.1:7780/" in capsys.readouterr().out
    args = main.build_parser().parse_args(["host", "--debug-port", "7780"])
    assert args.debug_port == 7780 and args.debug_bind == "127.0.0.1"


# ----------------------------------------------------------------------
# 작은 부품
# ----------------------------------------------------------------------


def test_net_counters_rates():
    c = NetCounters()
    c.sample(0.0)
    c.msgs_in, c.msgs_out = 30, 10
    c.sample(0.5)            # 1초가 안 지나 표본을 남기지 않는다
    c.sample(2.0)
    assert c.rates() == (15.0, 5.0)


def test_event_filters_parsing():
    f, limit = debug._event_filters({"kind": "match_*", "nick": "a", "match": "3", "after": "10", "limit": "99999"})
    assert f == {"kind": "match_*", "nickname": "a", "match_id": 3, "level": None, "after_id": 10}
    assert limit == debug.EVENTS_LIMIT_MAX
    f, limit = debug._event_filters({"match": "x", "after": ""})
    assert f["match_id"] is None and f["after_id"] is None and limit == 200


def test_page_has_no_external_resources():
    html = debug.PAGE_PATH.read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html   # 인터넷 없이도 열린다
    for api in ("/api/net", "/api/db", "/api/events"):
        assert api in html
