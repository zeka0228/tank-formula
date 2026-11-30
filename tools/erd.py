"""DB 스키마를 ERD(Mermaid erDiagram)로 만든다. 담당: 에이전트 F.

마이그레이션(net/migrations/*.sql)을 메모리 DB에 모두 적용한 뒤 실제 테이블, 열, 외래 키를 읽으므로
스키마가 바뀌어도 이 스크립트를 다시 돌리면 ERD가 맞춰진다. 열 설명은 마이그레이션 SQL의 줄 끝 주석에서 가져온다.

예 (저장소 폴더에서):
    python -X utf8 -I tools/erd.py                      # Mermaid 코드만 화면에
    python -X utf8 -I tools/erd.py --note --out erd.md  # 옵시디언 노트 전체 (머리말, 그림, 표)
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

# 이 스크립트는 -I(격리 모드)로 실행하므로 저장소 루트를 직접 경로에 넣는다
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from net.db import MIGRATIONS_DIR, apply_migrations  # noqa: E402

# 외래 키는 걸지 않았지만 뜻으로 이어지는 열 (event_log는 지운 플레이어도 남기려고 외래 키가 없다)
LOGICAL_REFS = [("event_log", "player_id", "players"), ("event_log", "match_id", "matches")]

# 관계선 위 이름 (자식 테이블, 열) → 설명. 없으면 열 이름을 쓴다
REL_LABELS = {
    ("level_progress", "player_id"): "레벨별 승패",
    ("match_players", "match_id"): "참가자",
    ("match_players", "player_id"): "참가",
    ("matches", "winner_id"): "승자",
    ("shots", "match_id"): "발사",
    ("shots", "player_id"): "쏜 사람",
    ("shots", "hit_player_id"): "맞은 사람",
    ("event_log", "player_id"): "로그 (외래 키 없음)",
    ("event_log", "match_id"): "로그 (외래 키 없음)",
}

# 마이그레이션에 줄 끝 주석이 없는 열의 설명 (주석이 위 문단에 있거나 여러 열이 함께 쓰는 경우)
EXTRA_COMMENTS = {
    ("players", "created_at"): "가입 시각",
    ("players", "xp"): "경험치, 레벨은 여기서 계산 (core/progression.LEVEL_XP)",
    ("players", "password_hash"): "소금 친 scrypt 해시, NULL이면 비밀번호 없는 예전 닉네임",
    ("players", "session_hash"): "로그인 세션의 sha256",
    ("players", "mu"): "MMR 실력 (TrueSkill mu)",
    ("players", "sigma"): "MMR 불확실도 (TrueSkill sigma)",
    ("players", "rated_at"): "마지막 MMR 변화 시각",
    ("matches", "ended_at"): "NULL이면 진행 중이거나 비정상 종료",
    ("matches", "mode"): "'duel', 'ffa', 'team'",
    ("matches", "ranked"): "MMR 반영 여부 (커스텀 방은 0)",
    ("match_players", "slot"): "탱크 id",
    ("match_players", "xp_gain"): "이 판에서 얻은 경험치",
    ("match_players", "level_before"): "판 시작 때 레벨",
    ("match_players", "team"): "팀 번호",
    ("match_players", "place"): "순위 (1이 가장 좋음)",
    ("shots", "impact_kind"): "착탄 종류",
    ("schema_version", "version"): "적용된 마이그레이션 번호 (한 줄)",
}

# CREATE TABLE 안의 열 정의나 ALTER TABLE ... ADD COLUMN 줄에서 (테이블, 열, 주석)을 뽑는 식
_CREATE = re.compile(r"CREATE TABLE (\w+)")
_ADD = re.compile(r"ALTER TABLE (\w+) ADD COLUMN (\w+)[^-]*--\s*(.+)")
_COL = re.compile(r"^\s+(\w+)\s+[A-Z]+[^-]*--\s*(.+)")


def column_comments(migrations_dir: Path = MIGRATIONS_DIR) -> dict[tuple[str, str], str]:
    """마이그레이션 SQL의 줄 끝 주석 → {(테이블, 열): 설명}. 한 줄에 열이 여럿이면 첫 열에만 붙는다."""
    out: dict[tuple[str, str], str] = {}
    for path in sorted(migrations_dir.glob("*.sql")):
        table = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if m := _CREATE.search(line):
                table = m.group(1)
            elif m := _ADD.search(line):
                out[(m.group(1), m.group(2))] = m.group(3).strip()
            elif table and (m := _COL.match(line)):
                out[(table, m.group(1))] = m.group(2).strip()
            if line.startswith(");"):
                table = None
    for key, text in EXTRA_COMMENTS.items():
        out.setdefault(key, text)
    return out


def read_schema(migrations_dir: Path = MIGRATIONS_DIR) -> tuple[int, dict[str, list[dict]], list[dict]]:
    """(스키마 버전, {테이블: 열 목록}, 관계 목록). 관계는 자식, 열, 부모, 외래 키 여부, 식별 관계 여부."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        versions = apply_migrations(conn, migrations_dir)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        tables: dict[str, list[dict]] = {}
        rels: list[dict] = []
        for t in names:
            fks = {r[3]: r[2] for r in conn.execute(f"PRAGMA foreign_key_list({t})")}
            uniques = set()
            for idx in conn.execute(f"PRAGMA index_list({t})"):
                if idx[2] and idx[3] == "u":   # UNIQUE 제약 (기본 키 색인은 빼고)
                    cols = [r[2] for r in conn.execute(f"PRAGMA index_info({idx[1]})")]
                    if len(cols) == 1:
                        uniques.add(cols[0])
            cols = []
            for cid, name, typ, notnull, default, pk in conn.execute(f"PRAGMA table_info({t})"):
                cols.append(dict(name=name, type=typ or "ANY", notnull=bool(notnull), default=default,
                                 pk=bool(pk), fk=fks.get(name), unique=name in uniques))
            tables[t] = cols
            for c in cols:
                if c["fk"]:
                    rels.append(dict(child=t, col=c["name"], parent=c["fk"], fk=True, identifying=c["pk"]))
        for child, col, parent in LOGICAL_REFS:
            if child in tables and parent in tables:
                rels.append(dict(child=child, col=col, parent=parent, fk=False, identifying=False))
    finally:
        conn.close()
    return (max(versions) if versions else 0), tables, rels


def _clean(text: str) -> str:
    """Mermaid 따옴표 안에 넣을 수 있게 다듬는다."""
    return text.replace('"', "'").replace("\n", " ")


def mermaid(tables: dict[str, list[dict]], rels: list[dict], comments: dict[tuple[str, str], str]) -> str:
    lines = ["erDiagram"]
    for r in rels:
        # 부모 하나에 자식 0개 이상. 외래 키가 NOT NULL이 아니면 부모 쪽도 0 또는 1
        child_col = next(c for c in tables[r["child"]] if c["name"] == r["col"])
        left = "||" if child_col["notnull"] else "|o"
        line = "--" if r["identifying"] else ".."
        label = REL_LABELS.get((r["child"], r["col"]), r["col"])
        lines.append(f'    {r["parent"]} {left}{line}o{{ {r["child"]} : "{_clean(label)}"')
    for t, cols in tables.items():
        lines.append(f"    {t} {{")
        for c in cols:
            keys = [k for k, on in (("PK", c["pk"]), ("FK", c["fk"]), ("UK", c["unique"])) if on]
            note = comments.get((t, c["name"]), "")
            if not c["notnull"] and not c["pk"]:
                note = ("NULL 가능. " + note) if note else "NULL 가능"
            parts = [f'        {c["type"].split("(")[0]} {c["name"]}']
            if keys:
                parts.append(",".join(keys))
            if note:
                parts.append(f'"{_clean(note)}"')
            lines.append(" ".join(parts))
        lines.append("    }")
    return "\n".join(lines) + "\n"


def note(version: int, tables: dict[str, list[dict]], rels: list[dict], comments: dict) -> str:
    """옵시디언 노트 전체."""
    n_cols = sum(len(c) for c in tables.values())
    out = [
        "# DB ERD",
        "",
        f"현재 스키마 버전 **{version}** (마이그레이션 `net/migrations/001`~`{version:03d}`), "
        f"테이블 {len(tables)}개, 열 {n_cols}개.",
        "",
        "> [!note] 자동 생성",
        "> 이 노트는 `python -X utf8 -I tools/erd.py --note --out <이 파일>`로 만든다. 손으로 고치지 말고, "
        "스키마(마이그레이션)를 바꾼 PR에서 다시 만들어 넣는다. 설명은 마이그레이션 SQL의 줄 끝 주석에서 온다.",
        "",
        "- 실선은 외래 키가 기본 키의 일부인 식별 관계, 점선은 그 밖의 관계.",
        "- `event_log`는 지운 플레이어의 로그도 남기려고 외래 키를 걸지 않았다. 점선은 뜻으로만 이어지는 관계다.",
        "- `schema_version`은 마이그레이션 번호 한 줄만 두는 표라 관계가 없다.",
        "- 시각 열은 모두 ISO 8601 UTC 문자열이다. 자세한 규칙은 [[10 데이터베이스]].",
        "",
        "```mermaid",
        mermaid(tables, rels, comments).rstrip(),
        "```",
        "",
        "## 관계",
        "",
        "| 부모 | 자식.열 | 뜻 | 외래 키 |",
        "|---|---|---|---|",
    ]
    for r in rels:
        out.append(f"| {r['parent']} | {r['child']}.{r['col']} | "
                   f"{REL_LABELS.get((r['child'], r['col']), r['col'])} | {'예' if r['fk'] else '아니오'} |")
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DB 스키마를 Mermaid ERD로")
    p.add_argument("--note", action="store_true", help="옵시디언 노트 전체 (머리말, 그림, 관계 표)")
    p.add_argument("--out", help="파일로 저장 (없으면 화면에)")
    args = p.parse_args(argv)
    version, tables, rels = read_schema()
    comments = column_comments()
    text = note(version, tables, rels, comments) if args.note else mermaid(tables, rels, comments)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
        print(f"스키마 버전 {version}, 테이블 {len(tables)}개를 {args.out}에 저장했습니다")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
