"""계정 하나에 그럴듯한 더미 전적을 넣는다 (전적, 프로필, 대전 기록 화면 확인용).

    python -X utf8 tools/seed_dummy.py                                  # data/local.db의 SUNAZUKA_AKIRA에 40판
    python -X utf8 tools/seed_dummy.py --db data/local.db --nick SUNAZUKA_AKIRA --matches 40
    python -X utf8 tools/seed_dummy.py --copy-from data/tank.db         # 계정이 없으면 다른 DB에서 계정 줄을 옮겨 온다

하는 일
- 쓰기 전에 DB를 `data/backup-before-dummy-<시각>.db`로 통째로 백업한다. 되돌릴 때는 게임을 끄고 이 파일로 바꾼다.
- 상대 플레이어(게스트, 비밀번호 없음) 12명을 만들고, 1대1, 4인 개인전, 2대2, 커스텀 방 판을 섞어 만든다.
- 판마다 턴을 실제처럼 흉내 낸다: 레벨에 맞는 식(core.formula로 검사해 비용과 정규화 식을 얻음)을 쏘고,
  맞으면 피해를 깎아 체력이 0이 된 쪽이 진다. 가끔 기권, 상대의 연결 끊김, 거부된 발사, 무승부도 섞는다.
- 판 시작, 발사, 판 끝은 호스트가 쓰는 것과 같은 net.db 함수(_start_match, _record_shot, _end_match)로 넣는다.
  그래서 승패 수, 경험치(match_players.xp_gain, players.xp), 레벨 해금(level_progress), MMR(TrueSkill)이
  실제 판과 같은 규칙으로 맞물린다. 시각만 과거로 펼친다 (net.db._now를 가짜 시계로 바꿔 끼움).
- 비밀번호 해시와 세션 해시는 만들거나 바꾸지 않는다. --copy-from은 있던 값을 그대로 옮길 뿐이다.

더미 판은 matches.host_version = 'dummy'로 표시한다. 같은 계정에 더미 판이 이미 있으면 --force 없이는 다시 넣지 않는다.
"""

from __future__ import annotations

import argparse
import random
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import net.db as db  # noqa: E402  (경로를 넣은 뒤 불러온다)
from core import progression, rules  # noqa: E402
from core.formula import compile_shot  # noqa: E402
from core.levels import get_level  # noqa: E402
from core.types import Impact, ShotSpec  # noqa: E402

DUMMY_VERSION = "dummy"           # matches.host_version에 남기는 표시
TIME_FMT = "%Y-%m-%dT%H:%M:%SZ"   # net.db._now와 같은 형식

# 상대 플레이어: (닉네임, 경험치, mu, sigma, 소개, 색 번호). 레벨은 경험치로 정해진다 (0/150/400/750/1200)
OPPONENTS: tuple[tuple[str, int, float, float, str, int], ...] = (
    ("MINT_CHOCO", 1350, 1620.0, 160.0, "sin(t) lover", 3),
    ("parabola_kim", 820, 1540.0, 190.0, "t**2 is all you need", 1),
    ("GOMDORI", 1500, 1710.0, 140.0, "", 4),
    ("tan_gent", 1280, 1580.0, 170.0, "where/else master", 2),
    ("NEKO_CANNON", 960, 1490.0, 210.0, "meow", 5),
    ("slope_zero", 450, 1390.0, 240.0, "learning...", 0),
    ("DDUKBOKKI", 1240, 1450.0, 180.0, "spicy shots", 1),
    ("vector_park", 1900, 1780.0, 130.0, "3D only", 3),
    ("HAPPY_CAT", 700, 1420.0, 220.0, "", 5),
    ("cosine_lee", 1210, 1530.0, 175.0, "cos > sin", 2),
    ("RIDGE_LINE", 1600, 1650.0, 150.0, "hide behind hills", 4),
    ("t_plus_one", 300, 1360.0, 260.0, "first week", 0),
)

# 레벨별로 쏠 식. 계수를 조금씩 바꿔 쓰고, 통과하지 못하면 원래 식으로 돌아간다 (client/formula_book.PRESETS와 같은 모양)
FORMULAS: dict[int, tuple[tuple[str, str, str], ...]] = {
    1: (("{a}*t", "{b}*t", "0"),),
    2: (("{a}*t", "{c}*t - 5*t**2", "0"), ("{a}*t", "{c}*t - 4*t**2", "0")),
    3: (("{a}*t", "{d}*sin(t) + 3", "0"), ("{a}*t", "{c}*t - 5*t**2", "0"), ("18*t", "20*sin(t) - 3*t", "0")),
    4: (("{a}*t", "15*t - 5*t**2", "{e}*sin(2*t)"), ("{a}*t", "12*t - 4*t**2", "-{e}*sin(t)"),
        ("{a}*t", "6*cos(2*t) + 2*t", "6*sin(2*t)"), ("{a}*t", "{d}*sin(t) + 3", "0")),
    5: (("{a}*t", "15*t if t < 2 else 30 - 10*(t - 2)", "0"),
        ("{a}*t", "10*t - 3*t**2", "0 if t < 1.5 else 6*(t - 1.5)"),
        ("{a}*t", "15*t - 5*t**2", "{e}*sin(2*t)"), ("{a}*t", "{c}*t - 5*t**2", "0")),
}

# 거부된 발사로 남길 식과 오류 코드 (가끔 섞는다)
REJECTED = (
    (ShotSpec("20*t", "15*t - 5*t**", "0"), "syntax"),
    (ShotSpec("20*t", "15*t - 5*t**2 + 3*sin(4*t) + 2*cos(3*t)", "4*sin(5*t)"), "cost_over"),
    (ShotSpec("20*t", "exp(t)", "0"), "locked_function"),
)

_compiled: dict[tuple[str, str, str, int], tuple[tuple[str, str, str], int] | None] = {}


def _compile(spec: ShotSpec, level: int) -> tuple[tuple[str, str, str], int] | None:
    """식을 실제 검사기로 돌려 (정규화 식, 비용)을 얻는다. 통과하지 못하면 None. 같은 식은 한 번만 검사한다."""
    key = (spec.x, spec.y, spec.z, level)
    if key not in _compiled:
        res = compile_shot(spec, get_level(level))
        _compiled[key] = (tuple(res.canonical), res.cost) if not isinstance(res, list) else None
    return _compiled[key]


def pick_formula(rng: random.Random, level: int) -> tuple[ShotSpec, tuple[str, str, str], int]:
    """레벨에 맞는 식 하나를 골라 (식, 정규화 식, 비용)을 돌려준다."""
    templates = [f for lv in range(1, level + 1) for f in FORMULAS[lv] if lv >= level - 1]
    tpl = rng.choice(templates)
    nums = dict(a=rng.choice((14, 16, 18, 20, 22, 25)), b=rng.choice((2, 3, 4, 5, 6)),
                c=rng.choice((10, 12, 15, 18, 20)), d=rng.choice((6, 8, 10, 12)), e=rng.choice((3, 4, 5, 6, 8)))
    spec = ShotSpec(*(s.format(**nums) for s in tpl))
    got = _compile(spec, level)
    if got is None:   # 계수 때문에 한도를 넘으면 계수 없는 기본 식으로
        spec = ShotSpec(*(s.format(a=20, b=2, c=15, d=10, e=5) for s in tpl))
        got = _compile(spec, level)
    if got is None:
        spec = ShotSpec("20*t", "2*t", "0")
        got = _compile(spec, 1)
    assert got is not None
    return spec, got[0], got[1]


class Clock:
    """net.db._now 대신 쓰는 가짜 시계. 판마다 앞으로 감는다."""

    def __init__(self, start: datetime):
        self.t = start

    def now(self) -> str:
        return self.t.strftime(TIME_FMT)

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


def ensure_player(conn: sqlite3.Connection, nick: str, xp: int, mu: float, sigma: float,
                  intro: str, color: int) -> int:
    """게스트 상대 플레이어를 만들거나(있으면 그대로) id를 돌려준다. 토큰은 버리는 무작위 값이다."""
    row = conn.execute("SELECT id FROM players WHERE nickname = ?", (nick,)).fetchone()
    if row is not None:
        return row[0]
    pid = db._upsert_player(conn, nick, secrets.token_hex(16))
    conn.execute("UPDATE players SET xp = ?, mu = ?, sigma = ?, intro = ?, color = ? WHERE id = ?",
                 (xp, mu, sigma, intro, color, pid))
    db._unlock_up_to(conn, pid, progression.level_for_xp(xp), db._now())
    return pid


def copy_account(conn: sqlite3.Connection, src_path: str, nick: str) -> int:
    """다른 DB에 있는 계정 줄을 해시까지 그대로 옮겨 온다 (비밀번호와 로그인 상태가 그대로 유지됨)."""
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    try:
        src.row_factory = sqlite3.Row
        row = src.execute("SELECT * FROM players WHERE nickname = ?", (nick,)).fetchone()
        if row is None:
            raise SystemExit(f"{src_path}에도 {nick} 계정이 없습니다")
        progress = src.execute("SELECT level_id, unlocked_at FROM level_progress WHERE player_id = ?",
                               (row["id"],)).fetchall()
    finally:
        src.close()
    dest_cols = {r[1] for r in conn.execute("PRAGMA table_info(players)")}
    cols = [c for c in row.keys() if c != "id" and c in dest_cols]
    with db._Tx(conn):
        pid = conn.execute(f"INSERT INTO players ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [row[c] for c in cols]).lastrowid
        # 승패 수는 옮기지 않는다 (판 기록이 없으니 0에서 시작해 더미 판으로 채운다). 해금 시각만 옮긴다
        conn.executemany("INSERT INTO level_progress (player_id, level_id, unlocked_at) VALUES (?, ?, ?)",
                         [(pid, lv, at) for lv, at in progress])
    return pid


def play_match(conn: sqlite3.Connection, rng: random.Random, clock: Clock, me: int, others: list[int],
               mode: str, ranked: bool, skill: dict[int, float]) -> dict:
    """판 하나를 흉내 내 DB에 넣는다. 돌려주는 값은 요약 출력용."""
    players = [me] + others
    rng.shuffle(players)
    teams = (0, 1, 0, 1) if mode == "team" else None
    levels = [progression.level_for_xp(db._player_xp(conn, p)) for p in players]
    level = progression.match_level(levels)
    mid = db._start_match(conn, rng.randrange(1, 2**31), level, players, DUMMY_VERSION, mode, ranked, teams)

    hp = {p: rules.MAX_HP for p in players}
    team_of = {p: (teams[i] if teams else i) for i, p in enumerate(players)}
    death_order: list[int] = []          # 먼저 죽은 사람부터
    reason, leavers, forfeiter = "hp", (), None
    draw = False
    turn = 0

    def alive() -> list[int]:
        return [p for p in players if hp[p] > 0 and p not in leavers and p != forfeiter]

    def teams_alive() -> set[int]:
        return {team_of[p] for p in alive()}

    while len(teams_alive()) > 1 and turn < 60:
        for shooter in players:
            if shooter not in alive() or len(teams_alive()) <= 1:
                continue
            turn += 1
            clock.advance(rng.uniform(15, 50))     # 생각하고 쏘는 데 걸린 시간
            # 상대 연결 끊김 (1대1에서 상대만, 드물게. 4인 판은 나간 탱크만 빠지고 계속되므로 흉내 내지 않는다)
            if mode == "duel" and shooter != me and ranked and rng.random() < 0.02:
                leavers, reason = (shooter,), "disconnect"
                death_order.append(shooter)
                break
            # 체력이 낮으면 가끔 기권 (1대1만)
            if mode == "duel" and hp[shooter] < 30 and rng.random() < 0.05:
                forfeiter, reason = shooter, "forfeit"
                death_order.append(shooter)
                break
            # 가끔 식을 잘못 넣어 거부된 뒤 다시 쏜다
            if rng.random() < 0.06:
                bad, code = rng.choice(REJECTED)
                db._record_shot(conn, mid, turn, shooter, bad, db.ShotRecord(accepted=False, error_codes=(code,)))
                clock.advance(rng.uniform(5, 15))
            spec, canonical, cost = pick_formula(rng, level)
            enemies = [p for p in alive() if team_of[p] != team_of[shooter]]
            target = rng.choice(enemies)
            t_hit = round(rng.uniform(1.2, 4.5), 3)
            pos = (round(rng.uniform(-60, 60), 2), round(rng.uniform(0, 8), 2), round(rng.uniform(-60, 60), 2))
            if rng.random() < skill[shooter]:
                # 명중: 기본 피해 + 가끔 치명타나 곡선 보너스 (한 발 최대 99)
                dmg = min(hp[target], rng.choice((18, 22, 25, 28, 30, 34, 38)) + (rng.random() < 0.15) * 20)
                hp[target] -= dmg
                rec = db.ShotRecord(accepted=True, cost=cost, canonical=canonical,
                                    impact=Impact("tank", t_hit, pos, players.index(target)),
                                    hit_player_id=target, damage_total=dmg)
                if hp[target] == 0:
                    death_order.append(target)
                    # 아주 드물게 1대1에서 폭발에 쏜 사람도 같이 쓰러져 무승부
                    if mode == "duel" and rng.random() < 0.05:
                        hp[shooter] = 0
                        draw = True
            else:
                kind = rng.choice(("terrain", "terrain", "terrain", "out", "obstacle", "timeout"))
                rec = db.ShotRecord(accepted=True, cost=cost, canonical=canonical,
                                    impact=Impact(kind, t_hit, pos), damage_total=0)
            db._record_shot(conn, mid, turn, shooter, spec, rec)
            if draw:
                break
        if leavers or forfeiter is not None or draw:
            break

    # 순위: 무승부면 모두 1등. 팀전은 남은 팀 1등, 나머지 2등. 개인전은 남은 사람 1등, 늦게 죽은 순서대로
    if draw:
        places = {p: 1 for p in players}
        winner = None
    elif mode == "team":
        win_team = next(iter(teams_alive()))
        places = {p: 1 if team_of[p] == win_team else 2 for p in players}
        winner = next(p for p in players if team_of[p] == win_team)
    else:
        survivors = alive()
        rest = [p for p in players if p not in survivors and p not in death_order]
        order = survivors + rest + list(reversed(death_order))
        places = {p: i + 1 for i, p in enumerate(order)}
        winner = order[0]
    final_hp = {p: hp[p] for p in players}
    db._end_match(conn, mid, winner, reason, final_hp, places, leavers)
    return {"id": mid, "mode": mode, "ranked": ranked, "level": level, "place": places[me],
            "draw": draw, "reason": reason}


def seed(db_path: str, nick: str, matches: int, seed_no: int, copy_from: str | None, force: bool,
         backup: bool = True) -> dict:
    """더미 데이터를 넣고 요약을 돌려준다."""
    path = Path(db_path)
    if not path.exists():
        raise SystemExit(f"DB 파일이 없습니다: {path}")
    # 1. Store를 한 번 열어 마이그레이션을 끝까지 적용한다 (오래된 DB여도 열을 맞춘다)
    db.Store(str(path)).close()
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=15)
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        row = conn.execute("SELECT id, created_at, role FROM players WHERE nickname = ?", (nick,)).fetchone()
        if row is None and not copy_from:
            raise SystemExit(f"{path}에 {nick} 계정이 없습니다. --copy-from으로 다른 DB에서 옮겨 올 수 있습니다")
        me, created, role = row if row is not None else (None, None, None)
        if me is not None:
            done = conn.execute("SELECT COUNT(*) FROM matches m JOIN match_players mp ON mp.match_id = m.id "
                                "WHERE mp.player_id = ? AND m.host_version = ?", (me, DUMMY_VERSION)).fetchone()[0]
            if done and not force:
                raise SystemExit(f"{nick}에게 더미 판이 이미 {done}판 있습니다. 더 넣으려면 --force")
        if role == db.ROLE_DEV:
            print("주의: 개발자 계정이라 MMR은 바뀌지 않습니다 (S-061)")

        # 2. 백업 (첫 쓰기 전에. 계정을 옮겨 오는 것도 쓰기라 그 앞에서 뜬다)
        backup_path = None
        if backup:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = db._backup(conn, str(path.parent / f"backup-before-dummy-{stamp}.db"))
        if me is None:
            copy_account(conn, copy_from, nick)
            me, created = conn.execute("SELECT id, created_at FROM players WHERE nickname = ?", (nick,)).fetchone()

        # 3. 가짜 시계: 계정을 만든 뒤부터 지금 30분 전까지 판을 고르게 펼친다 (최대 14일)
        now = datetime.now(timezone.utc)
        start = max(datetime.strptime(created, TIME_FMT).replace(tzinfo=timezone.utc) + timedelta(minutes=10),
                    now - timedelta(days=14))
        end = now - timedelta(minutes=30)
        if end <= start:
            start = end - timedelta(hours=matches)
        clock = Clock(start)
        gap = (end - start).total_seconds() / max(1, matches)
        real_now = db._now
        db._now = clock.now          # net.db 안의 모든 시각 기록이 가짜 시계를 쓴다

        rng = random.Random(seed_no)
        try:
            opp_ids = [ensure_player(conn, *o) for o in OPPONENTS]
            # 명중 확률: 나는 0.40, 상대는 MMR이 높을수록 조금 더 잘 맞힌다
            skill = {me: 0.40}
            for (_, _, mu, *_), pid in zip(OPPONENTS, opp_ids):
                skill[pid] = 0.30 + (mu - 1350) / 4000
            results = []
            for i in range(matches):
                clock.t = start + timedelta(seconds=gap * i + rng.uniform(0, gap * 0.5))
                roll = rng.random()
                if roll < 0.55:
                    mode, ranked, n = "duel", True, 1
                elif roll < 0.70:
                    mode, ranked, n = "ffa", True, 3
                elif roll < 0.88:
                    mode, ranked, n = "team", True, 3
                else:
                    mode, ranked, n = rng.choice(("duel", "ffa")), False, 1   # 커스텀 방: MMR, 경험치 없음
                    n = 1 if mode == "duel" else 3
                others = rng.sample(opp_ids, n)
                results.append(play_match(conn, rng, clock, me, others, mode, ranked, skill))
        finally:
            db._now = real_now

        # 4. 요약: 게임이 보여 주는 것과 같은 계산(_history)으로 확인한다
        hist = db._history(conn, nick, 10)
        mu, sigma = db._player_rating(conn, me)
        return {"backup": backup_path, "matches": len(results), "wins": hist.wins, "losses": hist.losses,
                "draws": hist.draws, "xp": hist.xp, "level": hist.level, "mu": round(mu), "sigma": round(sigma),
                "shots": hist.shots, "hits": hist.hits,
                "top_funcs": [(f.name, f.count) for f in hist.top_funcs]}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="계정 하나에 더미 전적을 넣는다 (화면 확인용)")
    ap.add_argument("--db", default=str(ROOT / "data" / "local.db"), help="SQLite 파일 (기본 data/local.db)")
    ap.add_argument("--nick", default="SUNAZUKA_AKIRA", help="전적을 넣을 계정 닉네임")
    ap.add_argument("--matches", type=int, default=40, help="넣을 판 수 (기본 40)")
    ap.add_argument("--seed", type=int, default=20261201, help="난수 씨앗 (같으면 같은 전적)")
    ap.add_argument("--copy-from", default=None, help="계정이 없을 때 계정 줄을 옮겨 올 DB (예: data/tank.db)")
    ap.add_argument("--force", action="store_true", help="더미 판이 이미 있어도 더 넣는다")
    args = ap.parse_args(argv)
    if not 1 <= args.matches <= 500:
        ap.error("--matches는 1~500")
    out = seed(args.db, args.nick, args.matches, args.seed, args.copy_from, args.force)
    print(f"백업: {out['backup']}")
    print(f"{args.nick}: {out['matches']}판 넣음 → {out['wins']}승 {out['losses']}패 {out['draws']}무, "
          f"경험치 {out['xp']} (레벨 {out['level']}), MMR {out['mu']} ±{out['sigma']}, "
          f"발사 {out['shots']} 중 명중 {out['hits']}")
    print("많이 쓴 함수:", ", ".join(f"{n} {c}" for n, c in out["top_funcs"]) or "없음")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
