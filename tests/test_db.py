"""db 테스트. 담당: 에이전트 F.

테스트 항목은 10 데이터베이스 · 테스트를 따른다.
- 임시 파일 DB로 플레이어 생성 → 판 시작 → 발사 기록 → 판 종료 → 진행도 조회
- 같은 닉네임 중복, 틀린 토큰 거부
- 쓰기 1,000건을 큐에 넣어도 게임 루프가 멈추지 않는지 (루프 지연 측정)
- 마이그레이션을 두 번 실행해도 안전한지
- tools/stats.sql의 쿼리가 테스트 데이터로 결과를 내는지
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path

import pytest

from core.formula import compile_shot
from core.levels import get_level
from core.protocol import Damage, FuncCount, LevelProgress, ShotFired
from core.types import FormulaError, Impact, ShotSpec
from net import db as dbmod
from net.db import KNOWN_FUNCS, ShotRecord, Store, apply_migrations, current_version, hash_token

ROOT = Path(__file__).resolve().parents[1]
STATS_SQL = ROOT / "tools" / "stats.sql"


@pytest.fixture
def store(tmp_path):
    """임시 파일 DB. 테스트가 끝나면 닫는다."""
    s = Store(str(tmp_path / "data" / "tank.db"))
    yield s
    s.close()


def _fired(shooter: int, spec: ShotSpec, level: int, kind: str = "terrain", tank_id: int | None = None,
           damage: int = 0) -> tuple[ShotFired, tuple[str, str, str]]:
    """실제 compile_shot으로 비용과 정규화 식을 만든 ShotFired 이벤트."""
    compiled = compile_shot(spec, get_level(level))
    assert not isinstance(compiled, list), compiled
    damages = (Damage(id=tank_id, amount=damage, hp=100 - damage),) if tank_id is not None else ()
    ev = ShotFired(shooter=shooter, shot=spec, yaw=0.0, muzzle=(0.0, 1.0, 0.0), cost=compiled.cost,
                   impact=Impact(kind=kind, t=2.5, pos=(10.0, 0.5, -3.0), tank_id=tank_id), damages=damages)
    return ev, compiled.canonical


def _play_one_match(store: Store, level: int = 3) -> tuple[int, int, int]:
    """두 명이 한 판을 하고 1번이 이기는 흐름. (p1, p2, match_id)."""
    p1 = store.upsert_player("alice", "tok-a")
    p2 = store.upsert_player("bob", "tok-b")
    mid = store.start_match(seed=42, level_id=level, players=[p1, p2], host_version="abc1234")
    slots = [p1, p2]
    # 1턴: alice가 sin을 써서 bob(탱크 1)을 맞힘
    spec = ShotSpec("3*t", "10*sin(t)")
    ev, canon = _fired(0, spec, level, kind="tank", tank_id=1, damage=35)
    store.record_shot(mid, 1, p1, spec, ShotRecord.fired(ev, canon, slots))
    # 2턴: bob이 거부된 발사
    bad = ShotSpec("t**", "t")
    errs = compile_shot(bad, get_level(level))
    assert isinstance(errs, list)
    store.record_shot(mid, 2, p2, bad, ShotRecord.rejected(errs))
    # 2턴: bob이 다시 쏘고 지형에 맞음 (cos 사용)
    spec2 = ShotSpec("2*t", "cos(t) + t")
    ev2, canon2 = _fired(1, spec2, level)
    store.record_shot(mid, 2, p2, spec2, ShotRecord.fired(ev2, canon2, slots))
    store.end_match(mid, p1, "hp", {p1: 100, p2: 0})
    store.flush()
    return p1, p2, mid


# ----------------------------------------------------------------------
# 전체 흐름
# ----------------------------------------------------------------------


def test_full_flow(store):
    p1, p2, mid = _play_one_match(store, level=3)
    # 진행도: alice는 레벨 3 1승, bob은 레벨 3 1패. 해금은 경험치로만 (S-026): 100 xp는 아직 레벨 1
    assert store.progress(p1) == [(1, 0, 0), (3, 1, 0)]
    assert store.player_xp(p1) == 100 and store.player_xp(p2) == 40
    assert store.progress(p2) == [(1, 0, 0), (3, 0, 1)]
    assert store.profile_progress(p1)[1] == LevelProgress(level=3, wins=1, losses=0)

    conn = sqlite3.connect(store.path)
    m = conn.execute("SELECT seed, level_id, host_version, winner_id, end_reason, ended_at FROM matches").fetchone()
    assert m[:5] == (42, 3, "abc1234", p1, "hp") and m[5] is not None
    hp = dict(conn.execute("SELECT player_id, final_hp FROM match_players WHERE match_id = ?", (mid,)))
    assert hp == {p1: 100, p2: 0}
    slots = dict(conn.execute("SELECT slot, player_id FROM match_players"))
    assert slots == {0: p1, 1: p2}

    rows = conn.execute(
        "SELECT turn_no, player_id, x_src, canonical, cost, accepted, error_codes, impact_kind,"
        " impact_x, hit_player_id, damage_total FROM shots ORDER BY id"
    ).fetchall()
    assert len(rows) == 3
    hit, rejected, miss = rows
    assert hit[:3] == (1, p1, "3*t") and hit[5] == 1 and hit[6] is None
    assert json.loads(hit[3])[1] == "10*sin(t)" and hit[4] > 0
    assert hit[7:] == ("tank", 10.0, p2, 35)
    assert rejected[5] == 0 and json.loads(rejected[6]) == ["syntax"] and rejected[7] is None
    assert rejected[4] == 0 and rejected[10] == 0
    assert miss[7] == "terrain" and miss[9] is None
    conn.close()


def test_token_stored_as_hash_only(store):
    store.upsert_player("alice", "secret-token")
    store.flush()
    conn = sqlite3.connect(store.path)
    (h,) = conn.execute("SELECT token_hash FROM players WHERE nickname = 'alice'").fetchone()
    conn.close()
    assert h == hash_token("secret-token") and len(h) == 64
    assert "secret-token" not in Path(store.path).read_bytes().decode("latin-1")


def test_db_file_created_under_data(tmp_path):
    # data/ 폴더가 없어도 만들어진다
    path = tmp_path / "data" / "sub" / "tank.db"
    with Store(str(path)) as s:
        s.upsert_player("alice", "t")
    assert path.exists()


def test_repo_gitignore_covers_db_files():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "data/" in text and "*.db" in text


# ----------------------------------------------------------------------
# 닉네임과 토큰
# ----------------------------------------------------------------------


def test_same_nickname_is_same_player_and_token_rotates(store):
    a = store.upsert_player("alice", "tok-1")
    assert store.upsert_player("alice", "tok-1") == a
    # 접속마다 새 토큰: 같은 플레이어로 보고 토큰만 바뀐다
    assert store.upsert_player("alice", "tok-2") == a
    assert store.verify_token("alice", "tok-2") == a
    assert store.verify_token("alice", "tok-1") is None
    conn = sqlite3.connect(store.path)
    # 심어 둔 개발자 계정(S-061)은 빼고 센다
    assert conn.execute("SELECT COUNT(*) FROM players WHERE role != 'dev'").fetchone()[0] == 1
    conn.close()


def test_wrong_token_rejected(store):
    a = store.upsert_player("alice", "tok-a")
    assert store.verify_token("alice", "tok-a") == a
    assert store.verify_token("alice", "wrong") is None
    assert store.verify_token("alice", "") is None
    assert store.verify_token("nobody", "tok-a") is None


def test_nickname_unique_in_schema(store):
    store.upsert_player("alice", "t")
    store.flush()
    conn = sqlite3.connect(store.path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO players (nickname, token_hash, created_at) VALUES ('alice', 'x', 'now')")
    conn.close()


@pytest.mark.parametrize("nick", ["a", "x" * 17, " alice", "alice ", ""])
def test_bad_nickname(store, nick):
    with pytest.raises(ValueError):
        store.upsert_player(nick, "tok")


def test_empty_token(store):
    with pytest.raises(ValueError):
        store.upsert_player("alice", "")


def test_new_player_starts_with_level_1(store):
    pid = store.upsert_player("alice", "t")
    assert store.progress(pid) == [(1, 0, 0)]


# ----------------------------------------------------------------------
# 판 시작과 종료
# ----------------------------------------------------------------------


def test_start_match_needs_two_distinct_players(store):
    a = store.upsert_player("alice", "t")
    with pytest.raises(ValueError):
        store.start_match(1, 1, [a], "v")
    with pytest.raises(ValueError):
        store.start_match(1, 1, [a, a], "v")


def test_start_match_unknown_player_rejected(store):
    a = store.upsert_player("alice", "t")
    with pytest.raises(sqlite3.IntegrityError):
        store.start_match(1, 1, [a, 999], "v")
    # 실패한 판은 남지 않는다 (트랜잭션 되돌림)
    conn = sqlite3.connect(store.path)
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0
    conn.close()


def test_end_match_bad_reason_raises_now(store):
    with pytest.raises(ValueError):
        store.end_match(1, None, "timeout", {})


def test_draw_counts_no_win_or_loss(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = store.start_match(1, 2, [a, b], "v")
    store.end_match(mid, None, "hp", {a: 0, b: 0})
    assert store.progress(a) == [(1, 0, 0)]
    assert store.progress(b) == [(1, 0, 0)]
    (recent_a, _) = store.stats(a)
    assert len(recent_a) == 1 and recent_a[0].won is False


def test_win_at_max_level_unlocks_nothing_more(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = store.start_match(1, 5, [a, b], "v")
    store.end_match(mid, a, "forfeit", {a: 50, b: 20})
    assert store.progress(a) == [(1, 0, 0), (5, 1, 0)]


def test_wins_accumulate_and_unlock_once(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    for _ in range(3):
        mid = store.start_match(1, 1, [a, b], "v")
        store.end_match(mid, a, "hp", {a: 10, b: 0})
    assert store.progress(a) == [(1, 3, 0), (2, 0, 0)]
    assert store.progress(b) == [(1, 0, 3)]


def test_queued_write_failure_does_not_stop_store(store):
    # 끝난 판을 다시 끝내거나 없는 판을 끝내면 큐 안에서 실패한다: 승패를 두 번 세지 않고 저장소는 계속 동작
    p1, p2, mid = _play_one_match(store)
    store.end_match(mid, p2, "hp", {})
    store.end_match(9999, None, "hp", {})
    store.flush()
    assert store.failed_writes == 2
    assert store.progress(p2) == [(1, 0, 0), (3, 0, 1)]
    assert store.upsert_player("carol", "t") > 0


def test_end_match_winner_must_be_in_match(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    c = store.upsert_player("carol", "t")
    mid = store.start_match(1, 1, [a, b], "v")
    store.end_match(mid, c, "hp", {})
    store.flush()
    assert store.failed_writes == 1
    conn = sqlite3.connect(store.path)
    assert conn.execute("SELECT ended_at FROM matches").fetchone()[0] is None
    conn.close()


# ----------------------------------------------------------------------
# profile / stats
# ----------------------------------------------------------------------


def test_stats_recent_and_top_funcs(store):
    p1, p2, mid = _play_one_match(store)
    recent, top = store.stats(p1)
    assert [(r.match_id, r.level_id, r.won) for r in recent] == [(mid, 3, True)]
    assert recent[0].ended_at.endswith("Z")
    assert top == (FuncCount("sin", 1),)
    assert store.stats(p2)[1] == (FuncCount("cos", 1),)
    # 전체 기준: 거부된 발사는 세지 않는다
    assert store.top_funcs() == (FuncCount("cos", 1), FuncCount("sin", 1))


def test_recent_matches_limit_and_order(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    ids = []
    for i in range(12):
        mid = store.start_match(i, 1, [a, b], "v")
        store.end_match(mid, a if i % 2 else b, "hp", {})
        ids.append(mid)
    # 끝나지 않은 판은 나오지 않는다
    store.start_match(99, 1, [a, b], "v")
    recent, _ = store.stats(a)
    assert len(recent) == 10
    assert [r.match_id for r in recent] == ids[::-1][:10]
    assert [r.won for r in recent] == [bool(i % 2) for i in range(11, 1, -1)]


def test_top_funcs_does_not_count_inside_longer_names(store):
    # sqrt 안의 "sqrt("는 세되, 다른 이름 속의 일부(예: 가짜 "asin(")는 sin으로 세지 않는다
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = store.start_match(1, 4, [a, b], "v")
    rec = ShotRecord(accepted=True, cost=5, canonical=("asin(t)", "sqrt(t) + sqrt(2*t)", "0"),
                     impact=Impact("out", 1.0, (0.0, 0.0, 0.0)))
    store.record_shot(mid, 1, a, ShotSpec("asin(t)", "sqrt(t)"), rec)
    assert store.top_funcs(a) == (FuncCount("sqrt", 1),)


def test_known_funcs_cover_all_levels():
    assert set(KNOWN_FUNCS) == {"sin", "cos", "tan", "exp", "log", "sqrt", "abs"}


def test_async_call(store):
    async def main():
        pid = await store.call("upsert_player", "alice", "t")
        b = await store.call("upsert_player", "bob", "t")
        mid = await store.call("start_match", 1, 1, [pid, b], "v")
        store.end_match(mid, pid, "hp", {})
        return pid, await store.call("stats", pid), await store.call("progress", pid)

    pid, (recent, top), prog = asyncio.run(main())
    assert len(recent) == 1 and recent[0].won and top == ()
    assert prog == [(1, 1, 0)]   # 1승(100 xp)으로는 아직 레벨 2가 안 열린다 (S-026)
    assert asyncio.run(store.call("player_xp", pid)) == 100
    with pytest.raises(ValueError):
        asyncio.run(store.call("record_shot"))


def test_backup(store, tmp_path):
    p1, _, _ = _play_one_match(store)
    dest = store.backup(str(tmp_path / "bk" / "b.db"))
    conn = sqlite3.connect(dest)
    assert conn.execute("SELECT COUNT(*) FROM shots").fetchone()[0] == 3
    conn.close()
    default = Path(store.backup())
    assert default.parent == Path(store.path).parent
    assert re.fullmatch(r"backup-\d{8}\.db", default.name)


def test_closed_store_refuses(tmp_path):
    s = Store(str(tmp_path / "a.db"))
    s.close()
    s.close()  # 두 번 닫아도 괜찮다
    with pytest.raises(RuntimeError):
        s.upsert_player("alice", "t")


def test_close_drains_queue(tmp_path):
    path = str(tmp_path / "a.db")
    s = Store(path)
    a = s.upsert_player("alice", "t")
    b = s.upsert_player("bob", "t")
    mid = s.start_match(1, 1, [a, b], "v")
    rec = ShotRecord.rejected([FormulaError("x", "syntax", "문법 오류")])
    for i in range(200):
        s.record_shot(mid, i, a, ShotSpec("t", "t"), rec)
    s.close()
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM shots").fetchone()[0] == 200
    conn.close()


def test_pragmas(store):
    assert store._call(lambda c: c.execute("PRAGMA journal_mode").fetchone()[0]) == "wal"
    assert store._call(lambda c: c.execute("PRAGMA foreign_keys").fetchone()[0]) == 1


# ----------------------------------------------------------------------
# 쓰기 스레드가 밀려도 게임 루프가 멈추지 않는지
# ----------------------------------------------------------------------


def test_queue_does_not_block_event_loop(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = store.start_match(1, 3, [a, b], "v")
    spec = ShotSpec("3*t", "10*sin(t)")
    ev, canon = _fired(0, spec, 3)
    rec = ShotRecord.fired(ev, canon, [a, b])

    async def main():
        lags: list[float] = []
        stop = False

        async def ticker():
            # 5 ms마다 깨어나는 게임 루프 흉내: 늦게 깬 만큼이 지연이다
            while not stop:
                t0 = time.perf_counter()
                await asyncio.sleep(0.005)
                lags.append(time.perf_counter() - t0 - 0.005)

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0.02)
        t0 = time.perf_counter()
        for i in range(1000):
            store.record_shot(mid, i, a, spec, rec)
        enqueue = time.perf_counter() - t0
        await asyncio.sleep(0.1)
        stop = True
        await task
        return enqueue, max(lags)

    enqueue, max_lag = asyncio.run(main())
    # 측정값은 실패 메시지에 남긴다. 기준은 넉넉하게 (CI 기계 차이)
    assert enqueue < 0.1, f"쓰기 1000건 큐에 넣기 {enqueue * 1000:.1f} ms"
    assert max_lag < 0.05, f"루프 최대 지연 {max_lag * 1000:.1f} ms"
    store.flush()
    assert store._call(lambda c: c.execute("SELECT COUNT(*) FROM shots").fetchone()[0]) == 1000
    assert store.failed_writes == 0


# ----------------------------------------------------------------------
# 마이그레이션
# ----------------------------------------------------------------------


def test_migration_twice_is_safe(tmp_path):
    path = str(tmp_path / "a.db")
    with Store(path) as s:
        a = s.upsert_player("alice", "t")
    with Store(path) as s:  # 다시 열어도 테이블을 다시 만들지 않고 자료가 남아 있다
        assert s.verify_token("alice", "t") == a
    conn = sqlite3.connect(path)
    assert apply_migrations(conn) == []
    # 가장 큰 마이그레이션 파일 번호까지 적용됨 (새 파일이 생겨도 고칠 필요 없게)
    assert current_version(conn) == max(int(p.name[:3]) for p in dbmod.MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    conn.close()


def test_migrations_apply_in_order_and_only_new(tmp_path):
    mig = tmp_path / "mig"
    mig.mkdir()
    (mig / "001_init.sql").write_text("CREATE TABLE schema_version (version INTEGER NOT NULL);"
                                      "CREATE TABLE a (x INTEGER);", encoding="utf-8")
    (mig / "README.txt").write_text("무시되는 파일", encoding="utf-8")
    conn = sqlite3.connect(str(tmp_path / "m.db"), isolation_level=None)
    assert apply_migrations(conn, mig) == [1]
    (mig / "002_add_b.sql").write_text("CREATE TABLE b (y INTEGER);", encoding="utf-8")
    assert apply_migrations(conn, mig) == [2]
    assert apply_migrations(conn, mig) == []
    assert current_version(conn) == 2
    conn.close()


def test_failed_migration_rolls_back(tmp_path):
    mig = tmp_path / "mig"
    mig.mkdir()
    (mig / "001_init.sql").write_text("CREATE TABLE schema_version (version INTEGER NOT NULL);", encoding="utf-8")
    (mig / "002_bad.sql").write_text("CREATE TABLE c (z INTEGER); THIS IS NOT SQL;", encoding="utf-8")
    conn = sqlite3.connect(str(tmp_path / "m.db"), isolation_level=None)
    with pytest.raises(sqlite3.Error):
        apply_migrations(conn, mig)
    assert current_version(conn) == 1
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'c'").fetchone() is None
    conn.close()


def test_duplicate_migration_number(tmp_path):
    mig = tmp_path / "mig"
    mig.mkdir()
    (mig / "001_a.sql").write_text("", encoding="utf-8")
    (mig / "001_b.sql").write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        Store(str(tmp_path / "x.db"), migrations_dir=mig)


def test_schema_matches_spec_tables(store):
    names = {r[0] for r in store._call(
        lambda c: c.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall())}
    assert {"players", "level_progress", "matches", "match_players", "shots", "schema_version"} <= names


# ----------------------------------------------------------------------
# tools/stats.sql
# ----------------------------------------------------------------------


def _stats_statements() -> list[str]:
    """stats.sql을 주석을 뺀 문장 단위로 나눈다."""
    body = "\n".join(line for line in STATS_SQL.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def test_stats_sql_runs_on_test_data(store):
    _play_one_match(store, level=3)
    _play_one_match(store, level=3)  # 같은 플레이어로 한 판 더 (upsert는 같은 id)
    store.flush()
    stmts = _stats_statements()
    assert len(stmts) == 6
    conn = sqlite3.connect(store.path)
    results = [conn.execute(s).fetchall() for s in stmts]
    conn.close()
    by_level, funcs, errors, kinds, players, matches = results
    # 레벨 3: 승인된 발사 4개 중 2개 명중
    assert by_level[0][0] == 3 and by_level[0][1] == 4 and by_level[0][3] == 0.5
    assert dict(funcs) == {"sin": 2, "cos": 2}
    assert errors == [("syntax", 2)]
    assert dict((k, n) for k, n, _ in kinds) == {"tank": 2, "terrain": 2}
    assert players[0][:4] == ("alice", 2, 0, 2) and players[0][4] == 1.0
    assert len(matches) == 2 and matches[0][2:4] == (2, 3) and matches[0][5] == "hp"


def test_stats_sql_func_list_matches_levels():
    # stats.sql 안의 함수 목록이 레벨 정의와 어긋나지 않게
    names = re.findall(r"\('([a-z]+)'\)", STATS_SQL.read_text(encoding="utf-8"))
    assert tuple(sorted(names)) == KNOWN_FUNCS


def test_db_module_does_not_import_client():
    src = Path(dbmod.__file__).read_text(encoding="utf-8")
    assert "ursina" not in src and "from client" not in src


# ----------------------------------------------------------------------
# 경험치와 레벨 (S-026)
# ----------------------------------------------------------------------


def _match(store, a, b, winner, reason="hp", level=1):
    mid = store.start_match(1, level, [a, b], "v")
    store.end_match(mid, winner, reason, {a: 0, b: 0})
    return mid


def test_xp_for_win_loss_draw_and_rewards(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    assert store.player_xp(a) == 0
    mid = _match(store, a, b, a)
    assert store.match_rewards(mid) == [(a, 100, 100, 1), (b, 40, 40, 1)]
    mid = _match(store, a, b, None)
    assert store.match_rewards(mid) == [(a, 60, 160, 1), (b, 60, 100, 1)]
    # 160 xp로 레벨 2가 열린다
    assert [lv for lv, _, _ in store.progress(a)] == [1, 2]
    assert [lv for lv, _, _ in store.progress(b)] == [1]


def test_disconnect_gives_leaver_nothing(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = _match(store, a, b, a, reason="disconnect")
    assert store.match_rewards(mid) == [(a, 60, 60, 1), (b, 0, 0, 1)]


def test_underdog_bonus_uses_level_before_match(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    store.grant_xp("bob", 400)          # bob 레벨 3
    mid = _match(store, a, b, a)
    assert store.match_rewards(mid) == [(a, 140, 140, 1), (b, 40, 440, 3)]


def test_grant_xp_unlocks_and_clamps(store):
    a = store.upsert_player("alice", "t")
    assert store.grant_xp("alice", 1200) == 1200
    assert [lv for lv, _, _ in store.progress(a)] == [1, 2, 3, 4, 5]
    assert store.grant_xp("alice", -5000) == 0      # 0 아래로 내려가지 않는다 (해금 기록은 남는다)
    with pytest.raises(ValueError):
        store.grant_xp("nobody", 10)


def test_unfinished_match_has_no_rewards(store):
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    mid = store.start_match(1, 1, [a, b], "v")
    assert store.match_rewards(mid) == []


def test_migration_002_keeps_levels_unlocked_by_old_rule(tmp_path):
    """001만 적용된 옛 DB에서 이기고 레벨 3까지 연 플레이어는 002 적용 뒤 400 xp (레벨 3)로 시작한다."""
    import shutil

    from net.db import MIGRATIONS_DIR
    old = tmp_path / "old_mig"
    old.mkdir()
    shutil.copy(MIGRATIONS_DIR / "001_init.sql", old / "001_init.sql")
    path = str(tmp_path / "old.db")
    with Store(path, migrations_dir=old) as s:
        a = s.upsert_player("alice", "t")
        s._call(lambda c: c.executemany(
            "INSERT INTO level_progress (player_id, level_id, unlocked_at) VALUES (?, ?, 'x')",
            [(a, 2), (a, 3)]))
        b = s.upsert_player("bob", "t")
    with Store(path) as s:
        assert s.player_xp(a) == 400
        assert s.player_xp(b) == 0


def test_history_counts_and_records(store):
    """history: 승·패·무 합계, 판별 상대와 경험치, 없는 닉네임 (S-029)."""
    a = store.upsert_player("alice", "t")
    b = store.upsert_player("bob", "t")
    _match(store, a, b, a)
    _match(store, a, b, b)
    _match(store, a, b, None)
    h = store.history("alice")
    assert h.found and (h.wins, h.losses, h.draws) == (1, 1, 1)
    assert h.xp == 200 and h.level == 2
    assert [m.result for m in h.matches] == ["draw", "loss", "win"]       # 최근 것부터
    assert all(m.opponents == ("bob",) for m in h.matches)
    assert [m.xp_gain for m in h.matches] == [60, 40, 100]
    assert len(store.history("alice", limit=2).matches) == 2
    assert not store.history("nobody").found


# --- 계정 (S-030) -------------------------------------------------------------


def test_password_hash_is_salted_and_checked():
    from net.db import check_password, hash_password
    a, b = hash_password("pw1234"), hash_password("pw1234")
    assert a != b and a.startswith("scrypt$") and "pw1234" not in a     # 소금이 달라 같은 비밀번호도 다른 해시
    assert check_password("pw1234", a) and check_password("pw1234", b)
    assert not check_password("pw1235", a)
    assert not check_password("pw1234", None) and not check_password("pw1234", "깨진$값")


def test_signup_login_and_session(store):
    from net.db import AccountError
    s1 = store.signup("alpha", "pw1234")
    assert store.session_status("alpha", s1) == "ok"
    assert store.session_status("alpha", None) == "bad" and store.session_status("alpha", "x") == "bad"
    assert store.session_status("nobody", None) == "guest"
    # 비밀번호는 원문으로 저장하지 않는다
    store.flush()
    with pytest.raises(AccountError) as e:
        store.signup("alpha", "other1")
    assert e.value.code == "name_taken"
    for nick, pw, code in (("a", "pw1234", "bad_name"), ("한글이름", "pw1234", "bad_name"), ("beta", "pw", "bad_password")):
        with pytest.raises(AccountError) as e:
            store.signup(nick, pw)
        assert e.value.code == code
    with pytest.raises(AccountError) as e:
        store.login("alpha", "wrong!")
    assert e.value.code == "wrong_password"
    with pytest.raises(AccountError) as e:
        store.login("nobody", "pw1234")
    assert e.value.code == "no_account"
    s2 = store.login("alpha", "pw1234")
    assert store.session_status("alpha", s2) == "ok" and store.session_status("alpha", s1) == "bad"   # 새 로그인이 옛 세션을 끊는다


def test_signup_claims_guest_nickname_with_its_record(store):
    """비밀번호 없이 쓰던 닉네임으로 가입하면 경험치와 기록을 이어받는다."""
    a = store.upsert_player("alpha", "t")
    b = store.upsert_player("bravo", "t")
    _match(store, a, b, a)
    store.signup("alpha", "pw1234")
    h = store.history("alpha")
    assert h.has_account and h.xp == 100 and h.wins == 1
    assert not store.history("bravo").has_account


def test_update_profile_and_rename(store):
    from net.db import AccountError
    s = store.signup("alpha", "pw1234")
    store.upsert_player("bravo", "t")
    assert store.update_profile("alpha", s, "alpha", "포물선 장인", 3) == "alpha"
    h = store.history("alpha")
    assert (h.intro, h.color) == ("포물선 장인", 3)
    for args, code in (((s, "bravo", "", 0), "name_taken"), ((s, "alpha", "x" * 41, 0), "bad_intro"),
                       ((s, "alpha", "", 6), "bad_color"), (("nope", "alpha", "", 0), "bad_session"),
                       ((s, "alpha", "", 0, "pw"), "bad_password")):
        with pytest.raises(AccountError) as e:
            store.update_profile("alpha", *args)
        assert e.value.code == code, args
    # 닉네임과 비밀번호 바꾸기: 기록은 그대로 따라간다, 세션도 유지
    assert store.update_profile("alpha", s, "alpha2", "", 1, "newpw99") == "alpha2"
    assert not store.history("alpha").found and store.history("alpha2").found
    assert store.session_status("alpha2", s) == "ok"
    store.login("alpha2", "newpw99")
    with pytest.raises(AccountError):
        store.login("alpha2", "pw1234")


def test_set_xp_unlocks_levels(store):
    from net.db import AccountError
    a = store.upsert_player("alpha", "t")
    assert store.set_xp("alpha", 750) == 750
    assert [lv for lv, _, _ in store.progress(a)] == [1, 2, 3, 4]
    assert store.set_xp("alpha", 0) == 0 and store.player_xp(a) == 0
    for nick, xp, code in (("alpha", -1, "bad_xp"), ("alpha", 10 ** 6, "bad_xp"), ("nobody", 10, "no_account")):
        with pytest.raises(AccountError) as e:
            store.set_xp(nick, xp)
        assert e.value.code == code


# ---------------------------------------------------------------------------
# MMR과 게임 모드 (S-034)
# ---------------------------------------------------------------------------


def _players(store, names):
    return [store.upsert_player(n, f"tok-{n}") for n in names]


def test_new_player_default_rating(store):
    (p,) = _players(store, ["alice"])
    assert store.player_rating(p) == (1500.0, 500.0)


def test_duel_mmr_update_with_places(store):
    """1대1 ranked: 이긴 사람 MMR이 오르고 진 사람이 내린다. 값은 core.rating과 같다."""
    from core import rating
    a, b = _players(store, ["alice", "bob"])
    mid = store.start_match(1, 1, [a, b], "v", "duel", True)
    store.end_match(mid, a, "hp", {a: 50, b: 0}, {a: 1, b: 2}, ())
    store.flush()
    exp_a, exp_b = rating.rate_ffa([rating.Rating(), rating.Rating()], [1, 2])
    assert store.player_rating(a)[0] == pytest.approx(exp_a.mu, abs=0.01)
    assert store.player_rating(b)[0] == pytest.approx(exp_b.mu, abs=0.01)
    rows = store.match_ratings(mid)
    assert rows[0][0] == a and rows[0][1] == 1500.0 and rows[0][4] == 1


def test_ffa_places_and_history(store):
    """4인: 순위로 승패를 정하고 (1등만 승), MMR은 순위 순서대로."""
    ps = _players(store, ["p0", "p1", "p2", "p3"])
    mid = store.start_match(1, 1, ps, "v", "ffa", True)
    places = {ps[0]: 3, ps[1]: 1, ps[2]: 2, ps[3]: 4}
    store.end_match(mid, ps[1], "hp", {p: 0 for p in ps}, places, ())
    store.flush()
    mus = [store.player_rating(p)[0] for p in ps]
    assert mus[1] > mus[2] > mus[0] > mus[3]
    h = store.history("p2")
    assert (h.wins, h.losses, h.draws) == (0, 1, 0)
    assert h.matches[0].mode == "ffa" and h.matches[0].place == 2 and h.matches[0].mmr_delta > 0
    assert store.history("p1").wins == 1


def test_team_win_counts_for_both_members(store):
    """2대2: 이긴 팀 두 명 모두 승, MMR 상승."""
    a1, b1, a2, b2 = _players(store, ["a1", "b1", "a2", "b2"])
    mid = store.start_match(1, 1, [a1, b1, a2, b2], "v", "team", True, (0, 1, 0, 1))
    store.end_match(mid, a1, "hp", {a1: 10, b1: 0, a2: 0, b2: 0}, {a1: 1, b1: 2, a2: 1, b2: 2}, ())
    store.flush()
    assert store.history("a2").wins == 1 and store.history("b1").losses == 1
    assert store.player_rating(a2)[0] > 1500 > store.player_rating(b2)[0]
    rewards = {r[0]: r[1] for r in store.match_rewards(mid)}
    assert rewards[a2] == 100 and rewards[b1] == 40


def test_custom_match_changes_nothing(store):
    """커스텀 방(ranked=False): MMR과 경험치가 그대로, 기록에는 남는다."""
    a, b = _players(store, ["alice", "bob"])
    mid = store.start_match(1, 1, [a, b], "v", "duel", False)
    store.end_match(mid, a, "hp", {a: 50, b: 0}, {a: 1, b: 2}, ())
    store.flush()
    assert store.player_rating(a) == (1500.0, 500.0)
    assert all(r[1] == 0 for r in store.match_rewards(mid))
    h = store.history("alice")
    assert h.wins == 1 and h.matches[0].ranked is False and h.matches[0].mmr_delta == 0


def test_leaver_gets_no_xp_others_normal(store):
    """4인에서 한 명이 나가면 그 사람만 경험치 0, 나머지 진 사람은 평소처럼 40."""
    ps = _players(store, ["p0", "p1", "p2", "p3"])
    mid = store.start_match(1, 1, ps, "v", "ffa", True)
    places = {ps[0]: 1, ps[1]: 2, ps[2]: 3, ps[3]: 4}
    store.end_match(mid, ps[0], "hp", {p: 0 for p in ps}, places, (ps[3],))
    store.flush()
    gains = {r[0]: r[1] for r in store.match_rewards(mid)}
    assert gains[ps[3]] == 0 and gains[ps[1]] == 40 and gains[ps[0]] == 100


def test_history_mmr_fields(store):
    (a,) = _players(store, ["alice"])
    h = store.history("alice")
    assert h.mmr == 1500 and h.mmr_sigma == 500


# ---------------------------------------------------------------------------
# 개발자 계정 (S-061)
# ---------------------------------------------------------------------------


def test_dev_account_seeded_with_hash_only(store, tmp_path):
    """DB를 열면 개발자 계정이 심겨 있다. 비밀번호는 scrypt 해시로만 있고, 다시 열어도 하나뿐이다."""
    nick, pw_hash = dbmod.DEV_ACCOUNTS[0]
    assert pw_hash.startswith("scrypt$")
    assert store.role(nick) == dbmod.ROLE_DEV
    h = store.history(nick)
    assert h.found and h.has_account and h.dev and h.level == 1
    store.close()
    again = Store(str(tmp_path / "tank.db"))
    try:
        conn = sqlite3.connect(str(tmp_path / "tank.db"))
        assert conn.execute("SELECT COUNT(*) FROM players WHERE nickname = ?", (nick,)).fetchone()[0] == 1
        assert conn.execute("SELECT password_hash FROM players WHERE nickname = ?", (nick,)).fetchone()[0] == pw_hash
        conn.close()
    finally:
        again.close()


def test_seed_keeps_switched_off_flag_and_claims_guest(tmp_path):
    """끈 개발자 표시는 다시 열어도 그대로. 손님 닉네임으로만 있었으면 이어받아 개발자 계정이 된다."""
    nick = dbmod.DEV_ACCOUNTS[0][0]
    path = str(tmp_path / "t.db")
    with Store(path) as s:
        s.set_dev(nick, False)
    with Store(path) as s:
        assert s.role(nick) == dbmod.ROLE_PLAYER
    conn = sqlite3.connect(str(tmp_path / "g.db"))
    apply_migrations(conn)
    conn.execute("INSERT INTO players (nickname, token_hash, created_at) VALUES (?, 'x', '2026-01-01T00:00:00Z')",
                 (nick,))
    conn.commit()
    conn.close()
    with Store(str(tmp_path / "g.db")) as s:
        assert s.role(nick) == dbmod.ROLE_DEV and s.history(nick).has_account


def test_dev_set_level_checks_session_and_role(store):
    from net.db import AccountError
    session = store.signup("alpha", "pw1234")
    with pytest.raises(AccountError) as e:
        store.dev_set_level("alpha", session, 3)
    assert e.value.code == "not_dev"
    store.set_dev("alpha", True)
    for sess, lv, code in (("bad", 3, "bad_session"), (session, 0, "bad_level"), (session, 6, "bad_level"),
                           (session, True, "bad_level")):
        with pytest.raises(AccountError) as e:
            store.dev_set_level("alpha", sess, lv)
        assert e.value.code == code
    assert store.dev_set_level("alpha", session, 5) == 1200
    assert store.history("alpha").level == 5
    assert store.dev_set_level("alpha", session, 2) == 150
    with pytest.raises(ValueError):
        store.set_dev("nobody", True)


def test_dev_players_list_and_search(store):
    """개발자 모드 플레이어 목록 (S-067): 요청마다 세션과 역할을 보고, 닉네임 일부로 찾고, 쪽을 나눈다."""
    from net.db import AccountError
    session = store.signup("dev_a", "pw1234")
    for nick in ("alpha", "alps", "bravo"):
        store.signup(nick, "pw1234")
    store.upsert_player("a%b", "tok")             # 손님 닉네임 (계정 닉네임 규칙 밖의 글자도 들어올 수 있다)
    with pytest.raises(AccountError) as e:
        store.dev_players("dev_a", session)
    assert e.value.code == "not_dev"
    store.set_dev("dev_a", True)
    with pytest.raises(AccountError) as e:
        store.dev_players("dev_a", "wrong")
    assert e.value.code == "bad_session"
    rows, total = store.dev_players("dev_a", session)
    names = [r.nickname for r in rows]
    assert total >= 5 and names[0] == "a%b"                      # 최근에 만든 플레이어부터
    assert {"alpha", "alps", "bravo", "dev_a"} <= set(names)
    rows, total = store.dev_players("dev_a", session, "AL")       # 대소문자 무시
    assert total == 2 and {r.nickname for r in rows} == {"alpha", "alps"}
    rows, total = store.dev_players("dev_a", session, "%")        # %는 글자 그대로
    assert [r.nickname for r in rows] == ["a%b"] and total == 1
    rows, total = store.dev_players("dev_a", session, "_")        # _도 글자 그대로
    assert [r.nickname for r in rows] == ["dev_a"]
    assert rows[0].dev and rows[0].has_account and rows[0].level == 1
    guest = store.dev_players("dev_a", session, "a%b")[0][0]
    assert not guest.has_account and not guest.dev and guest.mmr == 1500
    page, total = store.dev_players("dev_a", session, "", offset=1, limit=2)
    assert len(page) == 2 and page[0].nickname == names[1]
    assert len(store.dev_players("dev_a", session, limit=999)[0]) <= dbmod.DEV_LIST_MAX


def test_dev_player_set_level_and_mmr(store):
    """개발자 모드 (S-067): 다른 플레이어의 레벨과 MMR을 정한다. 값과 권한을 DB에서 검사한다."""
    from net.db import AccountError
    session = store.signup("dev_a", "pw1234")
    store.signup("alpha", "pw1234")
    other = store.signup("bravo", "pw1234")
    with pytest.raises(AccountError) as e:
        store.dev_player_set("dev_a", session, "alpha", level=3)
    assert e.value.code == "not_dev"
    store.set_dev("dev_a", True)
    for kw, code in ((dict(level=6), "bad_level"), (dict(level=True), "bad_level"), (dict(mmr=-5), "bad_mmr"),
                     (dict(mmr=dbmod.MMR_MAX + 1), "bad_mmr"), (dict(mmr=1.5), "bad_mmr"), ({}, "nothing")):
        with pytest.raises(AccountError) as e:
            store.dev_player_set("dev_a", session, "alpha", **kw)
        assert e.value.code == code, kw
    with pytest.raises(AccountError) as e:
        store.dev_player_set("dev_a", session, "nobody", level=2)
    assert e.value.code == "no_account"
    # 개발자 아닌 계정은 자기 세션이 맞아도 남의 값을 못 바꾼다
    with pytest.raises(AccountError) as e:
        store.dev_player_set("bravo", other, "alpha", level=5)
    assert e.value.code == "not_dev"
    row = store.dev_player_set("dev_a", session, "alpha", level=4)
    assert (row.nickname, row.level, row.xp, row.mmr) == ("alpha", 4, 750, 1500)
    assert store.history("alpha").level == 4
    row = store.dev_player_set("dev_a", session, "alpha", mmr=2100)
    assert (row.level, row.mmr) == (4, 2100)                     # 레벨은 그대로
    assert store.history("alpha").mmr == 2100
    row = store.dev_player_set("dev_a", session, " alpha ", level=1, mmr=0)   # 내리기, 앞뒤 공백
    assert (row.level, row.xp, row.mmr) == (1, 0, 0)


def test_match_with_dev_account_keeps_mmr(store):
    """개발자 계정이 낀 ranked 판은 MMR을 바꾸지 않는다 (경험치와 승패는 그대로)."""
    a, b = _players(store, ["alice", "bob"])
    store.set_dev("bob", True)
    mid = store.start_match(1, 1, [a, b], "v", "duel", True)
    store.end_match(mid, a, "hp", {a: 50, b: 0}, {a: 1, b: 2}, ())
    store.flush()
    assert store.player_rating(a) == (1500.0, 500.0) and store.player_rating(b) == (1500.0, 500.0)
    assert store.history("alice").wins == 1
    assert {r[0]: r[1] for r in store.match_rewards(mid)}[a] == 100
