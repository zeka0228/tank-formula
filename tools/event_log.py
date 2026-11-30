"""디버깅용 이벤트 로그(event_log) 조회와 내보내기. 담당: 에이전트 F.

호스트가 돌고 있어도 읽을 수 있다 (WAL 모드라 읽기 전용 연결이 쓰기를 막지 않음).

예 (저장소 폴더에서):
    python -X utf8 -I tools/event_log.py data/tank.db                       # 최근 50줄 표
    python -X utf8 -I tools/event_log.py data/tank.db --match 12 --limit 0  # 12번 판 전부
    python -X utf8 -I tools/event_log.py data/tank.db --nick cat --kind "login*"
    python -X utf8 -I tools/event_log.py data/tank.db --since 2026-12-01 --format jsonl --out out/log.jsonl
    python -X utf8 -I tools/event_log.py data/tank.db --summary            # 종류별 개수

    python -X utf8 -I tools/event_log.py data/tank.db --format txt --limit 0 --out logs/event_log.txt  # 분석용 TXT
    python -X utf8 -I tools/event_log.py data/tank.db --errors --format txt     # 경고와 오류만 (traceback 포함)

--format: table(기본, 사람이 읽기), txt(자르지 않은 전체 텍스트, traceback 포함), jsonl(한 줄에 한 이벤트),
          csv(엑셀용, UTF-8 BOM)
--limit 0이면 조건에 맞는 것을 모두 (기본 50). 결과는 항상 오래된 순.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable, TextIO

# 이 스크립트는 -I(격리 모드)로 실행하므로 저장소 루트를 직접 경로에 넣는다
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from net.db import EVENT_COLUMNS, _event_filter  # noqa: E402  (경로를 넣은 뒤 불러온다)

# 표 형식에서 data를 자르는 길이
DATA_WIDTH = 120


def open_readonly(db_path: str) -> sqlite3.Connection:
    """DB를 읽기 전용으로 연다. 파일이 없으면 FileNotFoundError (새 파일을 만들지 않는다)."""
    if not Path(db_path).is_file():
        raise FileNotFoundError(f"DB 파일이 없습니다: {db_path}")
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def fetch(conn: sqlite3.Connection, filters: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """조건에 맞는 이벤트를 오래된 순으로. limit이 0 이하면 전부."""
    where, args = _event_filter(filters)
    sql = f"SELECT {', '.join(EVENT_COLUMNS)} FROM event_log{where} ORDER BY id DESC"
    if limit > 0:
        sql += " LIMIT ?"
        args = [*args, limit]
    rows = conn.execute(f"SELECT * FROM ({sql}) ORDER BY id", args).fetchall()
    out = []
    for r in rows:
        d = dict(zip(EVENT_COLUMNS, r))
        d["data"] = json.loads(d["data"]) if d["data"] else {}
        out.append(d)
    return out


def summary(conn: sqlite3.Connection, filters: dict[str, Any]) -> list[tuple[str, int, str, str]]:
    """종류별 (kind, 개수, 처음 시각, 마지막 시각). 많은 순."""
    where, args = _event_filter(filters)
    return conn.execute(
        f"SELECT kind, COUNT(*), MIN(at), MAX(at) FROM event_log{where} GROUP BY kind ORDER BY COUNT(*) DESC, kind",
        args,
    ).fetchall()


def write_table(events: Iterable[dict[str, Any]], out: TextIO) -> None:
    """사람이 읽는 표: 시각, 수준, 종류, 판, 닉네임, 세부 내용(잘라서)."""
    for e in events:
        data = json.dumps(e["data"], ensure_ascii=False, separators=(",", ":"))
        if len(data) > DATA_WIDTH:
            data = data[:DATA_WIDTH - 1] + "…"
        match = f"#{e['match_id']}" if e["match_id"] is not None else "-"
        out.write(f"{e['at']}  {e['level']:<5}  {e['kind']:<16} {match:<6} {e['nickname'] or '-':<16} {data}\n")


def write_txt(events: Iterable[dict[str, Any]], out: TextIO) -> None:
    """분석용 텍스트: 한 이벤트를 머리줄 + 들여 쓴 세부 내용으로, 자르지 않는다.

    data 안의 traceback은 줄바꿈을 살려 그대로 붙인다 (오류 원인 찾기용).
    """
    for e in events:
        head = (f"[{e['at']}] #{e['id']} {e['level'].upper()} {e['kind']}"
                + (f" match={e['match_id']}" if e["match_id"] is not None else "")
                + (f" player={e['nickname']}" if e["nickname"] else "")
                + (f"(id {e['player_id']})" if e["player_id"] is not None else "")
                + (f" peer={e['peer']}" if e["peer"] else ""))
        out.write(head + "\n")
        data = dict(e["data"])
        tb = data.pop("traceback", None)
        for k, v in data.items():
            text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            out.write(f"    {k}: {text}\n")
        if tb:
            out.write("    traceback:\n")
            for line in str(tb).rstrip().splitlines():
                out.write(f"      {line}\n")
        out.write("\n")


def write_jsonl(events: Iterable[dict[str, Any]], out: TextIO) -> None:
    for e in events:
        out.write(json.dumps(e, ensure_ascii=False) + "\n")


def write_csv(events: Iterable[dict[str, Any]], out: TextIO) -> None:
    w = csv.writer(out)
    w.writerow(EVENT_COLUMNS)
    for e in events:
        w.writerow([json.dumps(e[c], ensure_ascii=False) if c == "data" else e[c] for c in EVENT_COLUMNS])


WRITERS = {"table": write_table, "txt": write_txt, "jsonl": write_jsonl, "csv": write_csv}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="탱크 대전 이벤트 로그 조회와 내보내기")
    p.add_argument("db", help="DB 파일 경로 (예: data/tank.db)")
    p.add_argument("--kind", help="이벤트 종류. 끝에 *를 붙이면 앞부분 일치 (예: 'match_*')")
    p.add_argument("--nick", help="닉네임")
    p.add_argument("--match", type=int, help="판 번호 (matches.id)")
    p.add_argument("--player", type=int, help="플레이어 id")
    p.add_argument("--level", choices=("debug", "info", "warn", "error"), help="수준")
    p.add_argument("--since", help="이 시각 이후 (ISO, 예: 2026-12-01T09:00)")
    p.add_argument("--until", help="이 시각 전")
    p.add_argument("--limit", type=int, default=50, help="최근 몇 줄 (0이면 전부, 기본 50)")
    p.add_argument("--format", choices=sorted(WRITERS), default="table")
    p.add_argument("--out", help="파일로 저장 (없으면 화면에 출력)")
    p.add_argument("--summary", action="store_true", help="종류별 개수만")
    p.add_argument("--errors", action="store_true", help="경고(warn)와 오류(error)만")
    args = p.parse_args(argv)

    filters = dict(kind=args.kind, nickname=args.nick, match_id=args.match, player_id=args.player,
                   level=args.level, since=args.since, until=args.until)
    try:
        conn = open_readonly(args.db)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    try:
        if args.summary:
            rows = summary(conn, filters)
            for kind, n, first, last in rows:
                print(f"{kind:<18} {n:>7}  {first} ~ {last}")
            return 0
        if args.errors and not args.level:
            # 수준 두 개를 고르는 조건이 없으므로 전부 읽은 뒤 거른다 (limit은 거른 뒤에 적용)
            events = [e for e in fetch(conn, filters, 0) if e["level"] in ("warn", "error")]
            if args.limit > 0:
                events = events[-args.limit:]
        else:
            events = fetch(conn, filters, args.limit)
    except sqlite3.OperationalError as exc:
        print(f"이벤트 로그를 읽을 수 없습니다 (마이그레이션 004 전의 DB?): {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    writer = WRITERS[args.format]
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        # csv는 엑셀에서 한글이 깨지지 않게 BOM을 붙인다
        enc = "utf-8-sig" if args.format == "csv" else "utf-8"
        with open(args.out, "w", encoding=enc, newline="") as f:
            writer(events, f)
        print(f"{len(events)}줄을 {args.out}에 저장했습니다")
    else:
        writer(events, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
