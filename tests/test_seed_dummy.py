"""tools/seed_dummy.py: 더미 전적이 실제 판과 같은 규칙으로 맞물리는지 확인한다."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from net import db as dbmod
from net.db import Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import seed_dummy  # noqa: E402


def _make_db(path: Path, nick: str = "TESTER_ONE") -> None:
    """계정 하나(비밀번호 있음)가 있는 새 DB를 만든다."""
    with Store(str(path)) as store:
        store.signup(nick, "password123")


def _row(path: Path, nick: str) -> tuple:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT password_hash, session_hash, token_hash FROM players WHERE nickname = ?",
                            (nick,)).fetchone()
    finally:
        conn.close()


def test_seed_counts_xp_and_hashes(tmp_path: Path) -> None:
    path = tmp_path / "local.db"
    _make_db(path)
    before = _row(path, "TESTER_ONE")
    out = seed_dummy.seed(str(path), "TESTER_ONE", 12, 7, None, False)

    # 백업 파일이 생기고, 승+패+무가 넣은 판 수와 같다
    assert out["backup"] and Path(out["backup"]).exists()
    assert out["wins"] + out["losses"] + out["draws"] == 12
    # 비밀번호, 세션, 토큰 해시는 그대로
    assert _row(path, "TESTER_ONE") == before

    conn = sqlite3.connect(path)
    try:
        pid, xp = conn.execute("SELECT id, xp FROM players WHERE nickname = 'TESTER_ONE'").fetchone()
        gained = conn.execute("SELECT SUM(xp_gain) FROM match_players WHERE player_id = ?", (pid,)).fetchone()[0]
        assert xp == gained                      # 경험치 = 판마다 얻은 경험치 합 (0에서 시작)
        # 판 시각은 과거로 펼쳐져 있고, 끝난 판만 있다
        times = [r[0] for r in conn.execute("SELECT ended_at FROM matches ORDER BY id")]
        assert all(times) and times == sorted(times)
        assert conn.execute("SELECT COUNT(*) FROM matches WHERE host_version != 'dummy'").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_seed_refuses_twice_without_force(tmp_path: Path) -> None:
    path = tmp_path / "local.db"
    _make_db(path)
    seed_dummy.seed(str(path), "TESTER_ONE", 3, 1, None, False, backup=False)
    with pytest.raises(SystemExit):
        seed_dummy.seed(str(path), "TESTER_ONE", 3, 1, None, False, backup=False)
    out = seed_dummy.seed(str(path), "TESTER_ONE", 3, 2, None, True, backup=False)
    assert out["wins"] + out["losses"] + out["draws"] == 6


def test_seed_copies_missing_account(tmp_path: Path) -> None:
    src = tmp_path / "tank.db"
    _make_db(src, "OLD_ACCOUNT")
    dest = tmp_path / "local.db"
    Store(str(dest)).close()
    with pytest.raises(SystemExit):                  # 계정이 없고 --copy-from도 없으면 멈춘다
        seed_dummy.seed(str(dest), "OLD_ACCOUNT", 3, 1, None, False, backup=False)
    seed_dummy.seed(str(dest), "OLD_ACCOUNT", 3, 1, str(src), False, backup=False)
    assert _row(dest, "OLD_ACCOUNT") == _row(src, "OLD_ACCOUNT")   # 해시까지 그대로 옮겨 옴


def test_now_restored(tmp_path: Path) -> None:
    path = tmp_path / "local.db"
    _make_db(path)
    real = dbmod._now
    seed_dummy.seed(str(path), "TESTER_ONE", 2, 3, None, False, backup=False)
    assert dbmod._now is real
