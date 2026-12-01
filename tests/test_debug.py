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
        # 호스트의 디버그 창은 DB 탭을 숨긴다 (S-062): 개발자 모드 전용
        assert get_json(base + "/api/info") == {"db": False, "remote": False, "who": None}
        d = get_json(base + "/api/db")
        assert d["available"] is False and d["dev_only"] and "디버깅 보기" in d["reason"]
        assert "counts" not in d
        # DB 현황 내용은 개발자 확인을 거친 길(소켓 없는 allow_db 서버)로 확인한다
        view = debug.DebugServer(host=h.host, store=store, allow_db=True)
        d = asyncio.run(view.db())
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
    assert d["available"] is False and d["dev_only"]
    assert asyncio.run(debug.DebugServer(host=h.host, allow_db=True).db())["reason"].endswith("(--db 없음)")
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
            # main.py debug --db 창도 DB 탭은 숨긴다 (S-062). 내용은 allow_db로 확인한다
            hidden = await loop.run_in_executor(None, get_json, base + "/api/db")
            assert hidden["available"] is False and hidden["dev_only"]
            server.allow_db = True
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


# ----------------------------------------------------------------------
# 디버깅 보기 (S-062): 개발자 계정만, 게임 연결로 받아 오는 창
# ----------------------------------------------------------------------


def test_pack_debug_round_trip_and_limit():
    """한 줄 16 KB 한도 안으로 나눠 보내고 그대로 되돌린다. 너무 크면 ValueError."""
    from core.protocol import MAX_LINE_BYTES, DebugData, encode
    data = {"rows": [{"닉네임": f"탱크{i}", "v": i * 1.5, "x": "가" * (i % 50)} for i in range(3000)]}
    chunks = debug.pack_debug(data)
    assert len(chunks) >= 2 and debug.unpack_debug(chunks) == data
    for i, c in enumerate(chunks):
        assert len(encode(DebugData("db", True, part=i, parts=len(chunks), chunk=c), 1)) < MAX_LINE_BYTES
    import os
    with pytest.raises(ValueError):
        debug.pack_debug({"noise": os.urandom(debug.CHUNK_CHARS * debug.MAX_PARTS).hex()})


def _dev_host(host_factory, tmp_path):  # noqa: F811
    """회원가입한 alpha가 있는 호스트. (h, store, session)"""
    from core.protocol import Signup
    from net.client import account_request
    store = Store(str(tmp_path / "tank.db"))
    h = host_factory(store=store, keep=True)
    session = asyncio.run(account_request("127.0.0.1", h.port, Signup("alpha", "pw1234"))).session
    return h, store, session


def test_debug_request_only_for_dev(host_factory, sessions, tmp_path):  # noqa: F811
    """debug_request는 DB에서 세션과 역할(dev)을 확인한 뒤에만 자료를 준다. 클라이언트 말은 믿지 않는다."""
    h, store, session = _dev_host(host_factory, tmp_path)
    try:
        fetch = lambda nick, sess, what, q="": asyncio.run(   # noqa: E731
            debug.RemoteDebug("127.0.0.1", h.port, nick, sess).fetch(what, q))
        # 보통 계정: 세 가지 모두 거절
        for what in debug.DEBUG_WHATS:
            r = fetch("alpha", session, what)
            assert r["available"] is False and r["code"] == "not_dev"
        store.set_dev("alpha", True)
        # 세션이 틀리면 개발자 계정이어도 거절, 없는 자료도 거절
        assert fetch("alpha", "0" * 32, "db")["code"] == "bad_session"
        assert fetch("alpha", session, "secret")["code"] == "bad_what"
        # 개발자: 네트워크, DB, 로그 모두 받는다
        n = fetch("alpha", session, "net")
        assert n["available"] and n["port"] == h.port
        d = fetch("alpha", session, "db")
        assert d["available"] and "alpha" in {p["nickname"] for p in d["players"]}
        store.flush()
        e = fetch("alpha", session, "events", "kind=debug_view&limit=10")["events"]
        assert e and all(x["kind"] == "debug_view" and x["data"]["ok"] is False for x in e)
        # 개발자 표시를 끄면 다시 거절
        store.set_dev("alpha", False)
        assert fetch("alpha", session, "net")["code"] == "not_dev"
    finally:
        store.close()


def test_debug_request_without_db(host_factory):  # noqa: F811
    h = host_factory()
    r = asyncio.run(debug.RemoteDebug("127.0.0.1", h.port, "alpha", "x").fetch("net"))
    assert r["available"] is False and r["code"] == "no_db"


def test_debug_window_through_game_connection(host_factory, tmp_path):  # noqa: F811
    """게임의 디버깅 보기 창: 이 PC에 열쇠 달린 서버를 열고, 자료는 호스트에서 게임 연결로 받아 온다."""
    h, store, session = _dev_host(host_factory, tmp_path)
    win = debug.DebugWindow()
    try:
        store.set_dev("alpha", True)
        url = win.open("127.0.0.1", h.port, "alpha", session, open_browser=False)
        assert url.startswith("http://127.0.0.1:") and "?key=" in url
        base, key = url.split("?")
        # 열쇠 없이는 같은 PC에서도 못 본다 (개발자 세션을 빌려 쓰지 못하게)
        assert get(base + "api/info")[0] == 403
        assert get_json(base + "api/info?" + key) == {"db": True, "remote": True, "who": "alpha"}
        status, html = get(url)
        assert status == 200 and 'id="dbtab" hidden' in html.decode("utf-8")
        assert get_json(base + "api/net?" + key)["port"] == h.port
        assert get_json(base + "api/db?" + key)["available"]
        assert "events" in get_json(base + "api/events?limit=5&" + key)
        # 다시 눌러도 같은 서버 (주소가 그대로)
        assert win.open("127.0.0.1", h.port, "alpha", session, open_browser=False) == url
        # 호스트가 개발자가 아니라고 하면 창에는 이유가 보인다
        store.set_dev("alpha", False)
        d = get_json(base + "api/db?" + key)
        assert d["available"] is False and d["code"] == "not_dev"
        assert get_json(base + "api/events?" + key)["events"] == []
    finally:
        win.stop()
        store.close()
