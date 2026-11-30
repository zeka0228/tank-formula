"""DB 스키마를 ERD 그림(SVG)으로 만든다. 담당: 에이전트 F.

마이그레이션(net/migrations/*.sql)을 메모리 DB에 모두 적용한 뒤 실제 테이블, 열, 외래 키를 읽으므로
스키마가 바뀌어도 이 스크립트를 다시 돌리면 ERD가 맞춰진다. 열 설명은 마이그레이션 SQL의 줄 끝 주석에서 가져온다.

그림은 테이블마다 열을 한 줄씩 그리고, 외래 키 열의 줄에서 그 열이 가리키는 기본 키 열의 줄로 선을 잇는다
(Mermaid erDiagram은 테이블끼리만 이을 수 있어서 직접 SVG를 그린다. 외부 프로그램은 필요 없다).

예 (저장소 폴더에서):
    python -X utf8 -I tools/erd.py --svg erd.svg                        # 그림만
    python -X utf8 -I tools/erd.py --note "<볼트>/명세서/DB ERD.md"     # 노트와 같은 폴더의 DB ERD.svg를 함께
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
    """(스키마 버전, {테이블: 열 목록}, 관계 목록).

    관계 하나는 child(자식 테이블), col(외래 키 열), parent(부모 테이블), pcol(부모 열), fk(진짜 외래 키인지),
    identifying(외래 키가 기본 키의 일부인지), nullable(NULL 가능한지).
    """
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        versions = apply_migrations(conn, migrations_dir)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        tables: dict[str, list[dict]] = {}
        rels: list[dict] = []
        for t in names:
            # 외래 키 열 → (부모 테이블, 부모 열). 부모 열을 적지 않은 외래 키는 부모의 기본 키를 가리킨다
            fks = {r[3]: (r[2], r[4]) for r in conn.execute(f"PRAGMA foreign_key_list({t})")}
            uniques = set()
            for idx in conn.execute(f"PRAGMA index_list({t})"):
                if idx[2] and idx[3] == "u":   # UNIQUE 제약 (기본 키 색인은 빼고)
                    cols = [r[2] for r in conn.execute(f"PRAGMA index_info({idx[1]})")]
                    if len(cols) == 1:
                        uniques.add(cols[0])
            cols = []
            for cid, name, typ, notnull, default, pk in conn.execute(f"PRAGMA table_info({t})"):
                cols.append(dict(name=name, type=typ or "ANY", notnull=bool(notnull), default=default,
                                 pk=bool(pk), fk=fks.get(name, (None,))[0], unique=name in uniques,
                                 fk_col=fks.get(name, (None, None))[1]))
            tables[t] = cols
            for c in cols:
                if c["fk"]:
                    rels.append(dict(child=t, col=c["name"], parent=c["fk"], pcol=c["fk_col"], fk=True,
                                     identifying=c["pk"], nullable=not c["notnull"]))
        for child, col, parent in LOGICAL_REFS:
            if child in tables and parent in tables:
                rels.append(dict(child=child, col=col, parent=parent, pcol=None, fk=False, identifying=False,
                                 nullable=True))
        # 부모 열이 비어 있으면 부모의 (하나뿐인) 기본 키 열
        for r in rels:
            if not r["pcol"]:
                pks = [c["name"] for c in tables[r["parent"]] if c["pk"]]
                r["pcol"] = pks[0] if len(pks) == 1 else "id"
    finally:
        conn.close()
    return (max(versions) if versions else 0), tables, rels




# ----------------------------------------------------------------------
# SVG 그림
# ----------------------------------------------------------------------

# 테이블을 놓을 세로 칸 (왼쪽부터). 관계선이 테이블을 가로지르지 않게 부모 테이블을 양쪽 끝에,
# 자식 테이블을 가운데에 둔다. 여기 없는 새 테이블은 맨 오른쪽 칸에 쌓인다.
LAYOUT = [
    ["players", "schema_version"],
    ["level_progress", "match_players", "shots", "event_log"],
    ["matches"],
]

# 그림 치수 (px). 글자는 고정폭 글꼴이라 글자 수로 폭을 셀 수 있다
FONT = 12.5
CHAR_W = 7.6          # 고정폭 12.5px 글자 하나의 폭 (근사)
ROW_H = 22
HEAD_H = 30
BADGE_W = 46          # 왼쪽 PK/FK 표시 칸
TABLE_GAP = 36        # 같은 칸 안 테이블 사이
LANE_W = 16           # 관계선 한 가닥이 쓰는 폭
GAP_MIN = 70          # 칸 사이 최소 폭
MARGIN = 24

# 부모 테이블마다 선 색 (없으면 회색). 밝은 바탕에서 구분되는 색
EDGE_COLORS = {"players": "#2563eb", "matches": "#d9480f"}
EDGE_DEFAULT = "#6b7280"


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _columns_layout(tables: dict[str, list[dict]]) -> list[list[str]]:
    cols = [[t for t in col if t in tables] for col in LAYOUT]
    placed = {t for col in cols for t in col}
    extra = [t for t in tables if t not in placed]
    if extra:
        cols.append(extra)
    return [c for c in cols if c]


def _table_width(cols: list[dict]) -> float:
    name_w = max(len(c["name"]) for c in cols)
    type_w = max(len(c["type"].split("(")[0]) + (5 if not c["notnull"] and not c["pk"] else 0) for c in cols)
    return BADGE_W + (name_w + 2 + type_w) * CHAR_W + 18


def svg(tables: dict[str, list[dict]], rels: list[dict]) -> str:
    """테이블마다 열을 한 줄씩, 외래 키 줄 → 기본 키 줄로 꺾은선을 잇는 SVG."""
    layout = _columns_layout(tables)
    col_of = {t: i for i, col in enumerate(layout) for t in col}
    widths = {t: _table_width(tables[t]) for t in tables}
    col_w = [max(widths[t] for t in col) for col in layout]

    # 관계선마다 지나갈 칸 사이(gap) 정하기. gap i는 칸 i와 i+1 사이
    def gaps_of(r) -> list[int]:
        a, b = col_of[r["child"]], col_of[r["parent"]]
        if a == b:                       # 같은 칸: 오른쪽 gap으로 돌아 나간다
            return [min(a, len(layout) - 2)] if len(layout) > 1 else [0]
        lo, hi = sorted((a, b))
        return [lo] if hi - lo == 1 else [lo, hi - 1]   # 멀면 양 끝 gap과 위쪽 통로를 쓴다

    n_gaps = max(len(layout) - 1, 1)
    gap_edges: list[list[int]] = [[] for _ in range(n_gaps)]
    far = [i for i, r in enumerate(rels) if len(gaps_of(r)) == 2]
    for i, r in enumerate(rels):
        for g in gaps_of(r):
            gap_edges[g].append(i)
    gap_w = [max(GAP_MIN, 30 + LANE_W * len(e)) for e in gap_edges]

    top = MARGIN + 26 + LANE_W * len(far)          # 제목과 위쪽 통로 아래부터 테이블
    xs, x = [], MARGIN
    for i, w in enumerate(col_w):
        xs.append(x)
        x += w + (gap_w[i] if i < len(gap_w) else 0)
    width = x + MARGIN

    # 테이블 위치와 줄 y
    box: dict[str, tuple[float, float, float, float]] = {}
    row_y: dict[tuple[str, str], float] = {}
    height = 0.0
    for i, col in enumerate(layout):
        y = top
        for t in col:
            w = col_w[i]
            h = HEAD_H + ROW_H * len(tables[t])
            box[t] = (xs[i], y, w, h)
            for k, c in enumerate(tables[t]):
                row_y[(t, c["name"])] = y + HEAD_H + ROW_H * k + ROW_H / 2
            y += h + TABLE_GAP
        height = max(height, y)
    height += MARGIN - TABLE_GAP + 50                  # 아래 범례 두 줄 자리

    def side_x(t: str, right: bool) -> float:
        bx, _, bw, _ = box[t]
        return bx + bw if right else bx

    # gap 안에서 선마다 세로 줄(lane) 정하기: 세로로 짧게 움직이는 선일수록 자식 쪽에 가깝게 두면
    # 가로 구간이 다른 선의 세로 구간을 덜 가로지른다
    lane_x: dict[tuple[int, int], float] = {}
    for g, edges in enumerate(gap_edges):
        gx0 = xs[g] + col_w[g] if g < len(xs) else 0
        gx1 = gx0 + gap_w[g]

        def span(i: int) -> float:
            r = rels[i]
            return abs(row_y[(r["child"], r["col"])] - row_y[(r["parent"], r["pcol"])])

        # 이 gap의 오른쪽 칸에 자식이 있는 선과 왼쪽 칸에 자식이 있는 선을 나눠, 각각 자기 쪽부터 채운다
        right_child = sorted([i for i in edges if col_of[rels[i]["child"]] > g], key=span)
        left_child = sorted([i for i in edges if col_of[rels[i]["child"]] <= g], key=span)
        for k, i in enumerate(right_child):
            lane_x[(g, i)] = gx1 - 18 - LANE_W * k
        for k, i in enumerate(left_child):
            lane_x[(g, i)] = gx0 + 18 + LANE_W * k

    paths = []
    for i, r in enumerate(rels):
        c, p = r["child"], r["parent"]
        cy, py = row_y[(c, r["col"])], row_y[(p, r["pcol"])]
        a, b = col_of[c], col_of[p]
        gs = gaps_of(r)
        if a == b:
            g = gs[0]
            right = g >= a
            lx = lane_x[(g, i)]
            pts = [(side_x(c, right), cy), (lx, cy), (lx, py), (side_x(p, right), py)]
        elif len(gs) == 1:
            lx = lane_x[(gs[0], i)]
            pts = [(side_x(c, b > a), cy), (lx, cy), (lx, py), (side_x(p, a > b), py)]
        else:
            ty = MARGIN + 26 + LANE_W * far.index(i) + LANE_W / 2
            # 자식 쪽 gap, 부모 쪽 gap
            cg, pg = (gs[1], gs[0]) if a > b else (gs[0], gs[1])
            l1, l2 = lane_x[(cg, i)], lane_x[(pg, i)]
            pts = [(side_x(c, b > a), cy), (l1, cy), (l1, ty), (l2, ty), (l2, py), (side_x(p, a > b), py)]
        d = "M" + " L".join(f"{px:.1f},{qy:.1f}" for px, qy in pts)
        color = EDGE_COLORS.get(p, EDGE_DEFAULT)
        dash = "" if r["fk"] else ' stroke-dasharray="6 4"'
        title = f"{c}.{r['col']} → {p}.{r['pcol']}" + ("" if r["fk"] else " (외래 키 없음)")
        paths.append(f'<path d="{d}" stroke="{color}"{dash} marker-start="url(#many-{p})" '
                     f'marker-end="url(#one-{p})"><title>{_esc(title)}</title></path>')

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
           f'viewBox="0 0 {width:.0f} {height:.0f}" font-family="Consolas, \'D2Coding\', \'Courier New\', monospace" '
           f'font-size="{FONT}">',
           "<defs>"]
    for parent in sorted({r["parent"] for r in rels}):
        color = EDGE_COLORS.get(parent, EDGE_DEFAULT)
        # 부모 쪽: 세로 막대 둘 (정확히 하나), 자식 쪽: 까마귀 발 (여럿)
        out.append(f'<marker id="one-{parent}" viewBox="0 0 12 12" refX="11" refY="6" markerWidth="12" '
                   f'markerHeight="12" orient="auto"><path d="M5,1 V11 M8,1 V11" stroke="{color}" '
                   f'stroke-width="1.5" fill="none"/></marker>')
        out.append(f'<marker id="many-{parent}" viewBox="0 0 12 12" refX="1" refY="6" markerWidth="12" '
                   f'markerHeight="12" orient="auto"><path d="M1,1 L10,6 L1,11 M1,6 H10" stroke="{color}" '
                   f'stroke-width="1.5" fill="none"/></marker>')
    out.append("</defs>")
    out.append(f'<rect width="100%" height="100%" fill="#ffffff"/>')
    out.append(f'<text x="{MARGIN}" y="{MARGIN + 6}" font-size="15" font-weight="bold" fill="#111827">'
               f'탱크 대전 DB · 외래 키 열 → 가리키는 기본 키 열</text>')

    # 선을 테이블보다 먼저 그려 테이블 테두리 아래로 깔리게 한다
    out.append('<g fill="none" stroke-width="1.6">')
    out.extend(paths)
    out.append("</g>")

    fk_rows = {(r["child"], r["col"]) for r in rels}
    pk_rows = {(r["parent"], r["pcol"]) for r in rels}
    for t, (bx, by, bw, bh) in box.items():
        out.append(f'<g><rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="6" '
                   f'fill="#ffffff" stroke="#374151" stroke-width="1.2"/>')
        out.append(f'<path d="M{bx:.1f},{by + HEAD_H:.1f} V{by + 6:.1f} Q{bx:.1f},{by:.1f} {bx + 6:.1f},{by:.1f} '
                   f'H{bx + bw - 6:.1f} Q{bx + bw:.1f},{by:.1f} {bx + bw:.1f},{by + 6:.1f} V{by + HEAD_H:.1f} Z" '
                   f'fill="#1f2937"/>')
        out.append(f'<text x="{bx + 10:.1f}" y="{by + 20:.1f}" font-weight="bold" fill="#ffffff">{_esc(t)}</text>')
        for k, c in enumerate(tables[t]):
            ry = by + HEAD_H + ROW_H * k
            key = (t, c["name"])
            if key in fk_rows or key in pk_rows:
                tint = "#eef2ff" if key in pk_rows else "#fff7ed"
                out.append(f'<rect x="{bx + 1:.1f}" y="{ry:.1f}" width="{bw - 2:.1f}" height="{ROW_H}" fill="{tint}"/>')
            if k:
                out.append(f'<line x1="{bx:.1f}" y1="{ry:.1f}" x2="{bx + bw:.1f}" y2="{ry:.1f}" stroke="#e5e7eb"/>')
            badges = [b for b, on in (("PK", c["pk"]), ("FK", c["fk"]), ("UK", c["unique"])) if on]
            if badges:
                out.append(f'<text x="{bx + 6:.1f}" y="{ry + 15:.1f}" font-size="9.5" font-weight="bold" '
                           f'fill="#4b5563">{"·".join(badges)}</text>')
            weight = ' font-weight="bold"' if c["pk"] else ""
            out.append(f'<text x="{bx + BADGE_W:.1f}" y="{ry + 15:.1f}" fill="#111827"{weight}>{_esc(c["name"])}</text>')
            typ = c["type"].split("(")[0] + ("" if c["notnull"] or c["pk"] else " NULL")
            out.append(f'<text x="{bx + bw - 8:.1f}" y="{ry + 15:.1f}" text-anchor="end" fill="#6b7280">'
                       f'{_esc(typ)}</text>')
        out.append("</g>")

    # 범례
    ly = height - MARGIN - 20
    for k, line in enumerate(("실선: 외래 키 · 점선: 외래 키 없이 뜻으로만 이어짐 · 까마귀 발: 여러 줄(자식) · 두 막대: 한 줄(부모)",
                              "파란 바탕 줄: 가리켜지는 기본 키 · 주황 바탕 줄: 외래 키 열 · NULL: 비어 있을 수 있음")):
        out.append(f'<text x="{MARGIN}" y="{ly + 18 * k:.1f}" font-size="11.5" fill="#4b5563">{_esc(line)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------
# 옵시디언 노트
# ----------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def note(version: int, tables: dict[str, list[dict]], rels: list[dict], comments: dict,
         svg_name: str = "DB ERD.svg") -> str:
    """옵시디언 노트 전체: 그림, 관계 표, 테이블별 열 표."""
    n_cols = sum(len(c) for c in tables.values())
    refs_to: dict[tuple[str, str], list[str]] = {}
    for r in rels:
        refs_to.setdefault((r["parent"], r["pcol"]), []).append(f"{r['child']}.{r['col']}")
    out = [
        "# DB ERD",
        "",
        f"현재 스키마 버전 **{version}** (마이그레이션 `net/migrations/001`~`{version:03d}`), "
        f"테이블 {len(tables)}개, 열 {n_cols}개.",
        "",
        "> [!note] 자동 생성",
        "> 이 노트와 그림은 `python -X utf8 -I tools/erd.py --note <이 파일>`로 만든다. 손으로 고치지 말고, "
        "스키마(마이그레이션)를 바꾼 PR에서 다시 만들어 넣는다. 설명은 마이그레이션 SQL의 줄 끝 주석에서 온다.",
        "",
        f"![[{svg_name}]]",
        "",
        "- 선은 외래 키 **열**에서 그 열이 가리키는 기본 키 **열**로 이어진다. 까마귀 발이 자식(여러 줄), 두 막대가 부모(한 줄).",
        "- 실선은 외래 키, 점선은 외래 키 없이 뜻으로만 이어지는 관계 (`event_log`는 지운 플레이어의 로그도 남기려고 외래 키를 걸지 않았다).",
        "- `schema_version`은 마이그레이션 번호 한 줄만 두는 표라 관계가 없다.",
        "- 시각 열은 모두 ISO 8601 UTC 문자열이다. 자세한 규칙은 [[10 데이터베이스]].",
        "",
        "## 관계 (열 → 열)",
        "",
        "| 외래 키 열 | 가리키는 열 | 뜻 | 외래 키 | 비어 있을 수 |",
        "|---|---|---|---|---|",
    ]
    for r in rels:
        out.append(f"| `{r['child']}.{r['col']}` | `{r['parent']}.{r['pcol']}` | "
                   f"{REL_LABELS.get((r['child'], r['col']), r['col'])} | {'예' if r['fk'] else '아니오'} | "
                   f"{'예' if r['nullable'] else '아니오'} |")
    out += ["", "## 테이블별 열", ""]
    for t, cols in tables.items():
        out += [f"### {t}", "", "| 열 | 형 | 키 | 비어 있을 수 | 설명 |", "|---|---|---|---|---|"]
        for c in cols:
            keys = []
            if c["pk"]:
                keys.append("PK")
            if c["fk"]:
                keys.append(f"FK → `{c['fk']}.{c['fk_col'] or 'id'}`")
            else:
                for r in rels:
                    if r["child"] == t and r["col"] == c["name"]:
                        keys.append(f"→ `{r['parent']}.{r['pcol']}` (외래 키 없음)")
            if c["unique"]:
                keys.append("UNIQUE")
            if (t, c["name"]) in refs_to:
                keys.append("← " + ", ".join(f"`{x}`" for x in refs_to[(t, c["name"])]))
            nullable = "예" if not c["notnull"] and not c["pk"] else ""
            desc = comments.get((t, c["name"]), "")
            if c["default"] is not None:
                desc = (desc + " " if desc else "") + f"(기본값 {c['default']})"
            out.append(f"| `{c['name']}` | {c['type']} | {_cell(' · '.join(keys))} | {nullable} | {_cell(desc)} |")
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DB 스키마를 ERD 그림(SVG)과 옵시디언 노트로")
    p.add_argument("--svg", help="그림만 이 파일로 저장")
    p.add_argument("--note", help="옵시디언 노트 경로. 같은 폴더에 'DB ERD.svg'도 함께 저장")
    args = p.parse_args(argv)
    version, tables, rels = read_schema()
    picture = svg(tables, rels)
    if not args.svg and not args.note:
        sys.stdout.write(picture)
        return 0
    if args.svg:
        Path(args.svg).parent.mkdir(parents=True, exist_ok=True)
        Path(args.svg).write_text(picture, encoding="utf-8", newline="\n")
        print(f"그림을 {args.svg}에 저장했습니다")
    if args.note:
        note_path = Path(args.note)
        note_path.parent.mkdir(parents=True, exist_ok=True)
        svg_path = note_path.with_name("DB ERD.svg")
        svg_path.write_text(picture, encoding="utf-8", newline="\n")
        note_path.write_text(note(version, tables, rels, column_comments(), svg_path.name),
                             encoding="utf-8", newline="\n")
        print(f"스키마 버전 {version}, 테이블 {len(tables)}개를 {note_path}와 {svg_path.name}에 저장했습니다")
    return 0


if __name__ == "__main__":
    sys.exit(main())
