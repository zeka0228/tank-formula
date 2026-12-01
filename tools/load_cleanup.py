"""부하 테스트(tools/load_test.py)가 만든 봇 계정과 그 판 기록을 DB에서 지운다.

    python3 tools/load_cleanup.py --db data/tank.db --prefix LTPC --prefix LTEC            # 지울 것만 보여 준다
    python3 tools/load_cleanup.py --db data/tank.db --prefix LTPC --prefix LTEC --apply    # 백업한 뒤 지운다

- --apply면 지우기 전에 DB를 `data/backup-before-loadclean-<시각>.db`로 통째로 백업한다 (SQLite backup API라
  호스트가 켜져 있어도 안전하다). 되돌릴 때는 호스트를 끄고 이 파일로 바꾼다.
- 지우는 것: 닉네임이 prefix로 시작하는 계정(players), 그 계정의 레벨 진행(level_progress),
  봇만 참가한 판(matches)과 그 판의 참가자(match_players), 발사(shots), 이벤트 로그(event_log)의 봇 줄.
- 사람이 한 명이라도 낀 판은 지우지 않고 남긴다 (사람 전적이 깨지지 않게). 그런 판이 있으면 알려 준다.
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(description="부하 테스트 봇 계정 정리")
    ap.add_argument("--db", default="data/tank.db")
    ap.add_argument("--prefix", action="append", required=True, help="봇 닉네임 앞부분 (여러 번 줄 수 있음)")
    ap.add_argument("--apply", action="store_true", help="실제로 지운다 (없으면 개수만 보여 줌)")
    args = ap.parse_args()
    for p in args.prefix:
        if len(p) < 3:
            ap.error("prefix는 3자 이상 (실수로 사람 계정을 지우지 않게)")

    conn = sqlite3.connect(args.db, timeout=10)
    conn.execute("PRAGMA busy_timeout = 10000")
    like = " OR ".join("nickname LIKE ? ESCAPE '\\'" for _ in args.prefix)
    pats = [p.replace("_", "\\_").replace("%", "\\%") + "%" for p in args.prefix]
    bots = [r[0] for r in conn.execute(f"SELECT id FROM players WHERE {like}", pats)]
    if not bots:
        print("지울 봇 계정이 없습니다")
        return 0
    q = ",".join("?" * len(bots))
    touched = [r[0] for r in conn.execute(f"SELECT DISTINCT match_id FROM match_players WHERE player_id IN ({q})", bots)]
    mixed = []
    only_bots = []
    for m in touched:
        others = conn.execute(f"SELECT COUNT(*) FROM match_players WHERE match_id = ? AND player_id NOT IN ({q})",
                              [m, *bots]).fetchone()[0]
        (mixed if others else only_bots).append(m)
    ev_like = " OR ".join("nickname LIKE ? ESCAPE '\\'" for _ in args.prefix)
    n_ev = conn.execute(f"SELECT COUNT(*) FROM event_log WHERE {ev_like}", pats).fetchone()[0]
    print(f"봇 계정 {len(bots)}개, 봇만 참가한 판 {len(only_bots)}개, 사람이 낀 판 {len(mixed)}개 (남김), "
          f"봇 이벤트 로그 {n_ev}줄")
    if mixed:
        print("사람이 낀 판 번호:", mixed[:20])
        print("이 판들이 있으면 봇 계정을 지울 수 없어 정리를 멈춥니다 (참가자 줄이 계정을 가리킴)")
        return 1
    if not args.apply:
        print("--apply를 붙이면 백업한 뒤 지웁니다")
        return 0

    backup = Path(args.db).with_name(f"backup-before-loadclean-{time.strftime('%Y%m%d-%H%M%S')}.db")
    dst = sqlite3.connect(backup)
    conn.backup(dst)
    dst.close()
    print("백업:", backup)

    mq = ",".join("?" * len(only_bots)) or "NULL"
    with conn:
        if only_bots:
            conn.execute(f"DELETE FROM event_log WHERE match_id IN ({mq})", only_bots)
            conn.execute(f"DELETE FROM shots WHERE match_id IN ({mq})", only_bots)
            conn.execute(f"DELETE FROM match_players WHERE match_id IN ({mq})", only_bots)
            conn.execute(f"DELETE FROM matches WHERE id IN ({mq})", only_bots)
        conn.execute(f"DELETE FROM event_log WHERE {ev_like}", pats)
        conn.execute(f"DELETE FROM event_log WHERE player_id IN ({q})", bots)
        conn.execute(f"DELETE FROM level_progress WHERE player_id IN ({q})", bots)
        conn.execute(f"DELETE FROM players WHERE id IN ({q})", bots)
    left = conn.execute(f"SELECT COUNT(*) FROM players WHERE {like}", pats).fetchone()[0]
    print(f"지움. 남은 봇 계정 {left}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
