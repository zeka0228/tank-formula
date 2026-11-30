"""ERD 생성 도구 테스트 (tools/erd.py). 담당: 에이전트 F.

마이그레이션을 새로 넣으면 ERD에도 자동으로 나타나는지, 외래 키마다 열 → 열 선이 그려지는지 본다.
"""

from __future__ import annotations

import re
import sqlite3
import xml.dom.minidom

from net.db import MIGRATIONS_DIR, apply_migrations
from tools import erd


def _db_facts():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    apply_migrations(conn, MIGRATIONS_DIR)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    fks = {(t, r[3], r[2]) for t in names for r in conn.execute(f"PRAGMA foreign_key_list({t})")}
    conn.close()
    return names, fks


def test_schema_read_covers_every_table_and_foreign_key():
    version, tables, rels = erd.read_schema()
    names, fks = _db_facts()
    assert set(tables) == names
    assert version == max(int(p.name[:3]) for p in MIGRATIONS_DIR.glob("*.sql"))
    assert {(r["child"], r["col"], r["parent"]) for r in rels if r["fk"]} == fks
    # 모든 관계는 실제로 있는 부모 열을 가리킨다
    for r in rels:
        assert r["pcol"] in {c["name"] for c in tables[r["parent"]]}


def test_svg_links_each_fk_row_to_pk_row():
    _, tables, rels = erd.read_schema()
    pic = erd.svg(tables, rels)
    xml.dom.minidom.parseString(pic.encode("utf-8"))          # 올바른 XML
    titles = re.findall(r"<title>(.*?)</title>", pic)
    assert len(titles) == len(rels)
    assert "match_players.match_id → matches.id" in titles
    assert "shots.hit_player_id → players.id" in titles
    assert "event_log.player_id → players.id (외래 키 없음)" in titles
    for t, cols in tables.items():                            # 테이블 이름과 모든 열 이름이 그림에
        assert f">{t}</text>" in pic
        for c in cols:
            assert f">{c['name']}</text>" in pic
    assert 'stroke-dasharray' in pic and "http://" not in pic.replace("http://www.w3.org/2000/svg", "")


def test_svg_edges_start_and_end_at_the_right_rows():
    """선의 첫 점은 외래 키 줄 높이, 끝 점은 기본 키 줄 높이에 있다."""
    _, tables, rels = erd.read_schema()
    pic = erd.svg(tables, rels)
    ys = {}
    for m in re.finditer(r'<text x="[\d.]+" y="([\d.]+)" fill="#111827"(?: font-weight="bold")?>(\w+)</text>', pic):
        ys.setdefault(m.group(2), []).append(float(m.group(1)) - 15 + erd.ROW_H / 2)
    edges = list(re.finditer(r'<path d="M([\d.]+),([\d.]+)(?: L[\d.]+,[\d.]+)* L([\d.]+),([\d.]+)" stroke=', pic))
    assert len(edges) == len(rels)
    for m, r in zip(edges, rels):
        cy, py = float(m.group(2)), float(m.group(4))
        assert cy in ys[r["col"]] and py in ys[r["pcol"]]


def test_new_table_goes_to_extra_column():
    tables = {"players": [dict(name="id", type="INTEGER", notnull=False, pk=True, fk=None, unique=False,
                                fk_col=None, default=None)],
              "new_thing": [dict(name="player_id", type="INTEGER", notnull=True, pk=False, fk="players",
                                 unique=False, fk_col="id", default=None)]}
    rels = [dict(child="new_thing", col="player_id", parent="players", pcol="id", fk=True, identifying=False,
                 nullable=False)]
    assert erd._columns_layout(tables) == [["players"], ["new_thing"]]
    assert "new_thing.player_id → players.id" in erd.svg(tables, rels)


def test_note_and_svg_files(tmp_path):
    out = tmp_path / "DB ERD.md"
    assert erd.main(["--note", str(out)]) == 0
    s = out.read_text(encoding="utf-8")
    assert s.startswith("# DB ERD") and "![[DB ERD.svg]]" in s
    assert "| `shots.hit_player_id` | `players.id` |" in s
    assert "| `id` | INTEGER | PK · ← `level_progress.player_id`" in s
    assert "한 줄 소개 (40자까지)" in s and "MMR 실력 (TrueSkill mu)" in s
    assert (tmp_path / "DB ERD.svg").read_text(encoding="utf-8").startswith("<svg")
