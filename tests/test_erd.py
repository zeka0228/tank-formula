"""ERD 생성 도구 테스트 (tools/erd.py). 담당: 에이전트 F.

마이그레이션을 새로 넣으면 ERD에도 자동으로 나타나는지, 외래 키가 모두 관계선이 되는지 본다.
"""

from __future__ import annotations

import sqlite3

from net.db import MIGRATIONS_DIR, apply_migrations
from tools import erd


def test_erd_covers_every_table_column_and_foreign_key():
    version, tables, rels = erd.read_schema()
    conn = sqlite3.connect(":memory:", isolation_level=None)
    apply_migrations(conn, MIGRATIONS_DIR)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    fks = {(t, r[3], r[2]) for t in names for r in conn.execute(f"PRAGMA foreign_key_list({t})")}
    conn.close()

    assert set(tables) == names
    assert version == max(int(p.name[:3]) for p in MIGRATIONS_DIR.glob("*.sql"))
    assert {(r["child"], r["col"], r["parent"]) for r in rels if r["fk"]} == fks
    text = erd.mermaid(tables, rels, erd.column_comments())
    assert text.startswith("erDiagram\n")
    for t, cols in tables.items():
        assert f"    {t} {{" in text
        for c in cols:
            assert f" {c['name']}" in text


def test_erd_details():
    _, tables, rels = erd.read_schema()
    text = erd.mermaid(tables, rels, erd.column_comments())
    assert 'matches ||--o{ match_players : "참가자"' in text          # 식별 관계는 실선
    assert 'players |o..o{ shots : "맞은 사람"' in text               # NULL 가능 외래 키
    assert 'players |o..o{ event_log' in text                        # 외래 키 없는 뜻 관계
    assert "INTEGER match_id PK,FK" in text and "TEXT nickname UK" in text
    assert '"한 줄 소개 (40자까지)"' in text                            # 마이그레이션 줄 끝 주석
    assert '"MMR 실력 (TrueSkill mu)"' in text                        # 따로 적은 설명


def test_erd_note_file(tmp_path):
    out = tmp_path / "DB ERD.md"
    assert erd.main(["--note", "--out", str(out)]) == 0
    s = out.read_text(encoding="utf-8")
    assert s.startswith("# DB ERD") and "```mermaid\nerDiagram" in s and "| players | shots.hit_player_id |" in s
