"""SQLite 저장소 (10 데이터베이스). 담당: 에이전트 F.

호스트만 읽고 쓴다. 클라이언트는 DB를 보지 않고 네트워크 메시지(profile, stats)로만 결과를 받는다.

구조
- 연결(sqlite3.Connection)은 전용 DB 스레드 하나만 만들고 쓴다. 모든 작업은 큐로 그 스레드에 넘긴다.
  그래서 잠금 없이도 작업 순서가 호출 순서와 같고, 방금 넣은 쓰기를 다음 읽기가 반드시 본다.
- 돌려받을 값이 없는 쓰기(record_shot, end_match)는 큐에 넣고 바로 돌아온다 (게임 루프가 기다리지 않음).
- 값을 돌려받는 호출(upsert_player, start_match, verify_token, progress, ...)은 결과가 나올 때까지 기다린다.
  asyncio 호스트에서는 `await store.call("upsert_player", nick, token)`처럼 써서 루프를 막지 않는다.
- 큐에 넣은 쓰기가 실패해도 게임은 멈추지 않는다. 로그를 남기고 `failed_writes`를 하나 올린다.

마이그레이션
- `net/migrations/NNN_이름.sql` 파일을 번호 순으로, schema_version보다 큰 것만 적용한다.
  같은 DB를 두 번 열어도 이미 적용한 파일은 건너뛴다.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import hashlib
import hmac
import json
import logging
import math
import queue
import re
import secrets
import sqlite3
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from core import progression, rating
from core.levels import LEVELS, MIN_LEVEL
from core.protocol import (DevPlayerRow, FuncCount, History, LevelProgress, MatchRecord, MatchSummary,
                           ShotFired, SocialPlayer)
from core.types import FormulaError, Impact, ShotSpec

log = logging.getLogger(__name__)

# 마이그레이션 SQL 파일이 있는 폴더와 파일 이름 형식 (001_init.sql)
MIGRATIONS_DIR = Path(__file__).with_name("migrations")
_MIGRATION_NAME = re.compile(r"^(\d{3})_[A-Za-z0-9_]+\.sql$")

# 판 종료 이유 (matches.end_reason)
END_REASONS = frozenset({"hp", "forfeit", "disconnect"})

# 닉네임 길이 (10 데이터베이스 · 스키마: 2~16자)
NICK_MIN, NICK_MAX = 2, 16

# 통계에서 세는 함수 이름: 어느 레벨에서든 허용되는 함수 전부. 이름순으로 고정한다.
KNOWN_FUNCS: tuple[str, ...] = tuple(sorted(set().union(*(lv.funcs for lv in LEVELS))))

# 큐를 닫을 때 쓰는 표식
_STOP = object()


def _now() -> str:
    """현재 시각을 ISO 8601 UTC 문자열로 (초 단위, 끝에 Z)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 계정 (S-030) -----------------------------------------------------------------
# 계정 닉네임: 영문, 숫자, _, - 2~16자 (클라이언트 menu_model.NICK_CHARS와 같은 규칙)
ACCOUNT_NICK = re.compile(r"^[A-Za-z0-9_-]{2,16}$")
PASSWORD_MIN, PASSWORD_MAX = 4, 64
INTRO_MAX = 40
COLOR_COUNT = 6                  # 프로필 색 개수 (client/theme.PROFILE_COLORS)
XP_MAX = 99_999                  # 개발자 모드로 정할 수 있는 경험치 상한
# scrypt 매개변수: n=2^14, r=8, p=1 (메모리 16 MB, 한 번에 수십 ms). 바꾸면 저장 문자열에 함께 남아 예전 해시도 검사된다
SCRYPT_N, SCRYPT_R, SCRYPT_P = 1 << 14, 8, 1

# 계정 역할 (S-061, migration 006). 'dev'는 개발자 계정
ROLE_PLAYER, ROLE_DEV = "player", "dev"

# 개발자 모드 플레이어 조회·조정 (S-067)
DEV_LIST_MAX = 50                # 한 번에 돌려주는 플레이어 수 상한 (한 줄 16 KB 한도 안에 들도록)
MMR_MAX = 5000                   # 개발자가 정할 수 있는 MMR(mu) 상한. 하한은 0

# DB를 열 때마다 심는 개발자 계정: (닉네임, 비밀번호의 scrypt 해시).
# 비밀번호 원문은 저장소 어디에도 두지 않는다. 해시는 hash_password(원문)으로 한 번 만들어 붙여 넣었다.
# 처음 한 번만 만든다. 이미 있는 계정은 건드리지 않는다: 나중에 `main.py dev 닉네임 off`로 끈 표시나
# 바꾼 비밀번호가 DB를 다시 열 때 되살아나지 않게 하려는 것이다.
DEV_ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("UNICUS", "scrypt$16384$8$1$19db3d385e667949ee67e85667179123"
               "$bc7173f085ce4c0b95b4d0e117856fbb61c77adc92ac057ff1109941da92c42f"),
)


class AccountError(Exception):
    """계정 요청이 거절된 이유. code는 account 메시지의 code로 그대로 보낸다."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def hash_password(password: str, salt: bytes | None = None) -> str:
    """비밀번호를 소금(salt)을 친 scrypt로 해시한다. 'scrypt$n$r$p$소금hex$해시hex' 문자열."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str | None) -> bool:
    """저장된 해시와 비밀번호가 맞는지. 시간 차로 정보가 새지 않게 compare_digest로 비교한다."""
    if not stored:
        return False
    try:
        kind, n, r, p, salt_hex, digest_hex = stored.split("$")
        if kind != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=int(n), r=int(r),
                                p=int(p), dklen=len(digest_hex) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def _check_account_nick(nickname: str) -> None:
    if not isinstance(nickname, str) or not ACCOUNT_NICK.match(nickname):
        raise AccountError("bad_name", "닉네임은 영문, 숫자, _, - 로 2~16자여야 합니다")


def _check_password_rule(password: str) -> None:
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise AccountError("bad_password", f"비밀번호는 {PASSWORD_MIN}~{PASSWORD_MAX}자여야 합니다")


def hash_token(token: str) -> str:
    """재접속 토큰의 sha256 16진 문자열. DB에는 이것만 저장한다."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ShotRecord:
    """shots 테이블 한 줄에 들어갈 발사 결과 (입력 수식은 ShotSpec으로 따로 받는다).

    직접 만들기보다 아래 두 생성 함수를 쓴다.
    - `ShotRecord.fired(event, canonical, slot_players)`: 승인된 발사 (rules가 낸 ShotFired 이벤트에서)
    - `ShotRecord.rejected(errors)`: 거부된 발사 (ShotRejected의 errors에서)

    hit_player_id는 맞은 탱크 주인의 DB player id다 (탱크 id가 아님).
    """

    accepted: bool
    cost: int = 0
    canonical: tuple[str, ...] = ()          # 정규화 식 (x, y, z). 거부된 발사는 빈 튜플이나 ("", "", "")
    error_codes: tuple[str, ...] = ()        # 거부 이유 코드 (03장 오류 코드 표)
    impact: Impact | None = None             # 거부된 발사는 None
    hit_player_id: int | None = None         # impact.kind가 "tank"일 때 맞은 플레이어의 DB id
    damage_total: int = 0                    # 이 발사로 모든 탱크가 받은 피해 합

    @classmethod
    def fired(cls, event: ShotFired, canonical: tuple[str, str, str],
              slot_players: list[int] | tuple[int, ...]) -> "ShotRecord":
        """승인된 발사. canonical은 compile_shot 결과의 canonical을 넘긴다
        (ShotFired 메시지에는 정규화 식이 없어서 따로 받는다).
        slot_players는 start_match에 넘긴 것과 같은 목록이다 (탱크 id → DB player id)."""
        hit = event.impact.tank_id if event.impact.kind == "tank" else None
        return cls(
            accepted=True,
            cost=event.cost,
            canonical=tuple(canonical),
            impact=event.impact,
            hit_player_id=slot_players[hit] if hit is not None else None,
            damage_total=sum(d.amount for d in event.damages),
        )

    @classmethod
    def rejected(cls, errors: tuple[FormulaError, ...] | list[FormulaError]) -> "ShotRecord":
        """거부된 발사. 오류 코드만 남긴다 (안내 문구는 저장하지 않음)."""
        return cls(accepted=False, error_codes=tuple(e.code for e in errors))


class Store:
    """플레이어, 판, 발사 기록 저장소.

    사용 순서 (호스트):
        store = Store("data/tank.db")
        pid = store.upsert_player(nick, token)          # 처음 접속
        pid = store.verify_token(nick, token)           # 재접속, 틀리면 None
        mid = store.start_match(seed, level, [p0, p1], host_version)   # 리스트 순서 = 탱크 id
        store.record_shot(mid, turn_no, pid, spec, ShotRecord.fired(ev, canonical, [p0, p1]))  # 기다리지 않음
        store.end_match(mid, winner_pid, "hp", {p0: 0, p1: 40})                        # 기다리지 않음
        store.close()
    """

    def __init__(self, path: str, migrations_dir: Path | str = MIGRATIONS_DIR):
        # 파일이 없으면 만들고 마이그레이션을 적용한다. 부모 폴더(data/)도 없으면 만든다.
        self.path = str(path)
        self.failed_writes = 0              # 큐에 넣은 쓰기 중 실패한 수 (게임은 계속 진행)
        self.dropped_logs = 0               # log_event에서 버린 로그 수 (닫힌 뒤 호출 등)
        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)

        # DB 스레드를 띄우고 연결과 마이그레이션이 끝날 때까지 기다린다 (실패하면 여기서 예외)
        ready: Future = Future()
        self._thread = threading.Thread(
            target=self._worker, args=(ready, Path(migrations_dir)), name="tank-db", daemon=True
        )
        self._thread.start()
        ready.result()

    # ------------------------------------------------------------------
    # DB 스레드
    # ------------------------------------------------------------------

    def _worker(self, ready: Future, migrations_dir: Path) -> None:
        """DB 스레드 본체: 연결을 열고, 마이그레이션 후 큐의 작업을 하나씩 실행한다."""
        try:
            conn = sqlite3.connect(self.path, isolation_level=None)   # 트랜잭션은 직접 연다
            conn.execute("PRAGMA journal_mode=WAL")
            # WAL에서는 NORMAL이어도 프로그램이 죽어 DB가 깨지지 않는다. 전원이 꺼지면 마지막 몇 건만 잃을 수 있다.
            # 쓰기마다 디스크 동기화를 하지 않아 로그 1,000건 처리가 약 0.7 s → 수 ms로 준다 (이벤트 로그 추가 때 측정)
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            apply_migrations(conn, migrations_dir)
            seed_dev_accounts(conn)
        except BaseException as exc:  # 시작 실패는 생성자에게 그대로 전한다
            ready.set_exception(exc)
            return
        self._conn = conn
        ready.set_result(None)

        while True:
            item = self._queue.get()
            if item is _STOP:
                break
            fn, args, fut = item
            try:
                result = fn(conn, *args)
            except Exception as exc:
                if fut is None:
                    # 기다리는 쪽이 없는 쓰기: 게임을 멈추지 않고 기록만 남긴다
                    self.failed_writes += 1
                    log.exception("DB 쓰기 실패: %s", getattr(fn, "__name__", fn))
                else:
                    fut.set_exception(exc)
            else:
                if fut is not None:
                    fut.set_result(result)
        conn.close()

    def _submit(self, fn: Callable[..., Any], *args: Any, wait: bool) -> Future | None:
        """작업을 DB 스레드 큐에 넣는다. wait=True면 결과를 받을 Future를 돌려준다."""
        if self._closed:
            raise RuntimeError("닫힌 Store입니다")
        fut: Future | None = Future() if wait else None
        self._queue.put((fn, args, fut))
        return fut

    def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        """DB 스레드에서 fn을 실행하고 결과를 기다린다."""
        fut = self._submit(fn, *args, wait=True)
        assert fut is not None
        return fut.result()

    async def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """asyncio에서 값을 돌려받는 메서드를 루프를 막지 않고 부른다.

        예: `pid = await store.call("verify_token", nick, token)`
        """
        if method not in _ASYNC_METHODS:
            raise ValueError(f"call로 부를 수 없는 메서드입니다: {method}")
        fn = _ASYNC_METHODS[method]
        if kwargs:
            fn = functools.partial(fn, **kwargs)   # DB 스레드에서 conn을 첫 인자로 받도록 키워드만 묶는다
        fut = self._submit(fn, *args, wait=True)
        assert fut is not None
        return await asyncio.wrap_future(fut)

    def flush(self) -> None:
        """지금까지 큐에 넣은 작업이 모두 끝날 때까지 기다린다 (테스트와 백업 전에 쓴다)."""
        self._call(lambda conn: None)

    def close(self) -> None:
        """남은 쓰기를 모두 처리하고 연결을 닫는다. 두 번 불러도 괜찮다."""
        if self._closed:
            return
        self._closed = True
        self._queue.put(_STOP)
        self._thread.join()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # 공개 메서드 (10 데이터베이스 · 코드 구조)
    # ------------------------------------------------------------------

    def upsert_player(self, nickname: str, token: str) -> int:
        """플레이어를 만들거나 찾아서 id를 돌려준다. 이미 있는 닉네임이면 토큰 해시를 새 토큰으로 바꾼다.

        호스트는 접속마다 재접속 토큰을 새로 만들므로, 마지막 접속의 토큰만 verify_token을 통과한다.
        계정 비밀번호가 없는 구조라 같은 닉네임으로 접속하면 같은 플레이어로 본다 (명세 변경 기록 참고).
        닉네임 길이가 틀리거나 토큰이 비면 ValueError.
        """
        return self._call(_upsert_player, nickname, token)

    def verify_token(self, nickname: str, token: str) -> int | None:
        """재접속 확인. 닉네임과 토큰이 맞으면 player_id, 아니면 None."""
        return self._call(_verify_token, nickname, token)

    def start_match(self, seed: int, level_id: int, players: list[int], host_version: str,
                    mode: str = "duel", ranked: bool = True, teams: tuple[int, ...] | None = None) -> int:
        """판을 만들고 match_id를 돌려준다. players의 순서가 slot(탱크 id)이다.

        mode는 'duel', 'ffa', 'team'. ranked가 False(커스텀 방)면 MMR과 경험치를 바꾸지 않는다 (S-034).
        teams는 slot별 팀 번호 (없으면 개인전: slot = 팀).
        """
        return self._call(_start_match, seed, level_id, list(players), host_version, mode, ranked,
                          tuple(teams) if teams else None)

    def record_shot(self, match_id: int, turn_no: int, player_id: int, spec: ShotSpec,
                    result: ShotRecord) -> None:
        """발사 한 번을 기록한다. 큐에 넣고 바로 돌아온다."""
        self._submit(_record_shot, match_id, turn_no, player_id, spec, result, wait=False)

    def end_match(self, match_id: int, winner_id: int | None, reason: str, final_hp: dict[int, int],
                  places: dict[int, int] | None = None, leavers: tuple[int, ...] | None = None) -> None:
        """판을 끝내고 승패와 레벨 진행을 갱신한다. 큐에 넣고 바로 돌아온다.

        final_hp의 키는 player_id다. winner_id가 None이면 무승부로 보고 승패를 세지 않는다.
        참가자 모두에게 경험치를 주고(core/progression.match_xp), 오른 레벨을 연다 (S-026).
        얻은 경험치는 바로 뒤에 match_rewards(match_id)로 읽는다 (큐 순서대로 처리되므로 반드시 보인다).

        places: player_id별 순위 (1이 가장 좋음, S-032). 주면 승패를 순위로 정하고(1등이 승, 모두 같으면 무승부)
        ranked 판이면 MMR을 TrueSkill로 갱신한다 (S-034). 없으면 예전처럼 winner_id로만 정한다.
        leavers: 연결이 끊겨 나간 player_id. None이면 예전 규칙 (끊김으로 끝난 판의 진 사람 모두를 나간 사람으로).
        """
        if reason not in END_REASONS:
            raise ValueError(f"end_reason은 {sorted(END_REASONS)} 중 하나여야 합니다: {reason!r}")
        self._submit(_end_match, match_id, winner_id, reason, dict(final_hp),
                     dict(places) if places else None, tuple(leavers) if leavers is not None else None, wait=False)

    def player_rating(self, player_id: int) -> tuple[float, float]:
        """(mu, sigma). 쉬는 기간만큼 sigma를 키운 값이다 (rating.inflate, DB에는 판이 끝날 때만 쓴다)."""
        return self._call(_player_rating, player_id)

    def match_ratings(self, match_id: int) -> list[tuple[int, float | None, float | None, float | None, int | None]]:
        """끝난 판의 참가자별 (player_id, mu_before, mu_after, sigma_after, place). slot 순.

        MMR을 바꾸지 않은 판(커스텀, 예전 판)은 mu 값이 None이다.
        """
        return self._call(_match_ratings, match_id)

    def progress(self, player_id: int) -> list[tuple[int, int, int]]:
        """(level, wins, losses) 목록, 레벨 순. 해금된 레벨만 나온다."""
        return self._call(_progress, player_id)

    # 경험치 (S-026)

    def player_xp(self, player_id: int) -> int:
        """플레이어의 누적 경험치. 레벨은 core.progression.level_for_xp로 계산한다. 없는 id면 ValueError."""
        return self._call(_player_xp, player_id)

    def match_rewards(self, match_id: int) -> list[tuple[int, int, int, int]]:
        """끝난 판의 참가자별 (player_id, xp_gain, 지금 누적 xp, 판 시작 때 레벨). slot 순.

        아직 끝나지 않은 판이면 빈 목록.
        """
        return self._call(_match_rewards, match_id)

    def history(self, nickname: str, limit: int = 20) -> History:
        """메인 화면의 프로필과 대전 기록: 합계(승패, 명중률, 자주 쓴 함수)와 최근 limit판.

        없는 닉네임이면 found=False인 빈 History. limit은 1~30으로 자른다 (메시지 16 KB 한도).
        """
        return self._call(_history, nickname, limit)

    def grant_xp(self, nickname: str, amount: int) -> int:
        """관리용: 닉네임의 경험치를 amount만큼 더하고(음수면 빼되 0 아래로는 안 감) 새 누적 xp를 돌려준다.

        시연 준비나 테스트 매치 뒤 조정에 쓴다 (main.py xp). 없는 닉네임이면 ValueError.
        """
        return self._call(_grant_xp, nickname, amount)

    # 계정 (S-030). 거절되면 AccountError(code, message)

    def signup(self, nickname: str, password: str) -> str:
        """회원가입. 로그인 세션 원문을 돌려준다. 비밀번호 없는 예전 닉네임이면 그 기록을 이어받는다."""
        return self._call(_signup, nickname, password)

    def login(self, nickname: str, password: str) -> str:
        """로그인. 새 세션 원문을 돌려준다 (이전 세션은 끊긴다)."""
        return self._call(_login, nickname, password)

    def session_status(self, nickname: str, session: str | None) -> str:
        """hello 검사: 'guest'(계정 없는 닉네임), 'ok'(세션 맞음), 'bad'(계정인데 세션이 틀림)."""
        return self._call(_session_status, nickname, session)

    def update_profile(self, nickname: str, session: str, new_nickname: str, intro: str, color: int,
                       new_password: str = "") -> str:
        """프로필 편집. 바뀐 닉네임을 돌려준다."""
        return self._call(_update_profile, nickname, session, new_nickname, intro, color, new_password)

    def dev_set_level(self, nickname: str, session: str, level: int) -> int:
        """개발자 계정이 자기 레벨을 정한다 (S-061). 세션과 역할을 DB에서 확인한다. 정해진 경험치를 돌려준다."""
        return self._call(_dev_set_level, nickname, session, level)

    def dev_check(self, nickname: str, session: str) -> None:
        """세션이 맞는 개발자 계정인지 확인한다 (S-062). 아니면 AccountError."""
        return self._call(_dev_check, nickname, session)

    def dev_players(self, nickname: str, session: str, query: str = "", offset: int = 0,
                    limit: int = 20) -> tuple[tuple[DevPlayerRow, ...], int]:
        """개발자 모드: 플레이어 목록 (S-067). 세션과 역할을 DB에서 확인한다. (줄들, 전체 수)."""
        return self._call(_dev_players, nickname, session, query, offset, limit)

    def dev_player_set(self, nickname: str, session: str, target: str, level: int = 0, mmr: int = -1) -> DevPlayerRow:
        """개발자 모드: target의 레벨(0=그대로)과 MMR(-1=그대로)을 정한다 (S-067). 바뀐 줄을 돌려준다."""
        return self._call(_dev_player_set, nickname, session, target, level, mmr)

    def set_dev(self, nickname: str, on: bool) -> str:
        """개발자 표시를 켜거나 끈다 (S-061, 관리용). 없는 닉네임이면 ValueError."""
        return self._call(_set_dev, nickname, on)

    def role(self, nickname: str) -> str:
        """닉네임의 역할 ('player', 'dev'). 없는 닉네임이면 ''."""
        return self._call(_role, nickname)

    def set_xp(self, nickname: str, xp: int) -> int:
        """개발자 모드: 경험치를 xp로 정한다 (0~XP_MAX). 그 레벨까지 해금한다. 없는 닉네임이면 AccountError."""
        return self._call(_set_xp, nickname, xp)

    # 친구 (19 친구와 초대, S-071). 거절되면 AccountError(code, message)

    def search_players(self, me: str, query: str, limit: int = 20) -> tuple[SocialPlayer, ...]:
        """닉네임 일부로 가입한 계정을 찾는다 (대소문자 무시). relation은 me 입장의 관계."""
        return self._call(_search_players, me, query, limit)

    def friend_list(self, me: str) -> tuple[SocialPlayer, ...]:
        """me의 친구, 보낸 요청, 받은 요청 (status는 비워 둔다. 접속 상태는 호스트가 채운다)."""
        return self._call(_friend_list, me)

    def friend_request(self, me: str, other: str) -> str:
        """친구 요청. 'sent'(요청을 보냄) 또는 'accepted'(상대가 먼저 요청해 두어 바로 친구가 됨)."""
        return self._call(_friend_request, me, other)

    def friend_reply(self, me: str, other: str, accept: bool) -> str:
        """받은 요청에 답한다. 'accepted' 또는 'declined'."""
        return self._call(_friend_reply, me, other, accept)

    def friend_remove(self, me: str, other: str) -> bool:
        """친구를 끊거나 보낸 요청을 취소한다. 지운 줄이 있으면 True."""
        return self._call(_friend_remove, me, other)

    # profile / stats 메시지용 (07 네트워크, 10 데이터베이스 · 네트워크 메시지 추가)

    def profile_progress(self, player_id: int) -> tuple[LevelProgress, ...]:
        """profile 메시지의 progress 필드."""
        return self._call(_profile_progress, player_id)

    def recent_matches(self, player_id: int, limit: int = 10) -> tuple[MatchSummary, ...]:
        """stats 메시지의 recent 필드: 끝난 판만, 최근 것부터."""
        return self._call(_recent_matches, player_id, limit)

    def top_funcs(self, player_id: int | None = None, limit: int = 5) -> tuple[FuncCount, ...]:
        """stats 메시지의 top_funcs 필드: 승인된 발사 중 그 함수를 쓴 발사 수, 많은 순.

        player_id가 None이면 전체 플레이어 기준.
        """
        return self._call(_top_funcs, player_id, limit)

    # 디버깅용 이벤트 로그 (004_event_log.sql) -----------------------------------

    def log_event(self, kind: str, *, level: str = "info", player_id: int | None = None,
                  nickname: str | None = None, match_id: int | None = None, peer: str | None = None,
                  **data: Any) -> None:
        """이벤트 하나를 event_log에 남긴다. 큐에 넣고 바로 돌아오며, 절대 예외를 내지 않는다.

        예: store.log_event("login", nickname="cat", peer="1.2.3.4:5555", ok=False, code="wrong_password")
        data의 값은 JSON으로 바꿀 수 없으면 문자열로 저장한다. 비밀번호, 세션, 토큰 같은 이름의
        값은 실수로 넘겨도 "***"로 가린다 (SECRET_KEYS).
        """
        try:
            # 시각은 지금 찍고, JSON 만들기는 DB 스레드에서 한다 (호출하는 쪽 시간을 줄이기 위함).
            # 그래서 data에는 나중에 바뀌지 않는 값(새로 만든 dict, frozen dataclass)을 넘긴다
            if level not in LOG_LEVELS:
                # 로그 수준이 아닌 값(예: 플레이어 레벨 정수)이 level로 오면 버리지 않고 data에 남긴다 (B-012)
                data = {"level": level, **data}
                level = "info"
            row = (_now_ms(), str(kind), level, player_id, nickname, match_id, peer)
            self._submit(_insert_event, row, data, wait=False)
        except Exception:
            # 로그 때문에 게임이 멈추면 안 된다 (닫힌 Store 등). 버린 수만 센다
            self.dropped_logs += 1

    def query_events(self, *, kind: str | None = None, nickname: str | None = None,
                     match_id: int | None = None, player_id: int | None = None,
                     since: str | None = None, until: str | None = None,
                     level: str | None = None, after_id: int | None = None,
                     limit: int = 200) -> list[dict[str, Any]]:
        """조건에 맞는 로그를 오래된 순으로 돌려준다 (각 줄은 dict, data는 풀어 둔 dict).

        kind는 'match_*'처럼 끝에 *를 붙이면 앞부분이 같은 것을 모두 고른다.
        since/until은 ISO 시각 문자열 비교 (since 이상, until 미만). limit은 1~10000.
        """
        return self._call(_query_events, dict(kind=kind, nickname=nickname, match_id=match_id,
                                              player_id=player_id, since=since, until=until, level=level,
                                              after_id=after_id),
                          limit)

    def debug_summary(self) -> dict[str, Any]:
        """디버그 창의 DB 현황: 파일 크기, 테이블별 줄 수, 최근 판, MMR 상위 플레이어, 로그 종류별 수,
        그리고 이 Store의 큐 길이와 실패 수. DB 스레드에서 읽으므로 게임 루프를 막지 않는다 (call로 부를 때)."""
        return self._call(_store_debug_summary, self)

    def stats(self, player_id: int) -> tuple[tuple[MatchSummary, ...], tuple[FuncCount, ...]]:
        """stats 메시지 한 번에 필요한 (recent 최근 10판, top_funcs 이 플레이어의 상위 5개)."""
        return self._call(_stats, player_id)

    def backup(self, dest: str | None = None) -> str:
        """DB를 dest 파일로 백업하고 그 경로를 돌려준다. 큐에 쌓인 쓰기가 끝난 뒤의 상태가 들어간다.

        dest를 안 주면 DB 파일 옆에 backup-YYYYMMDD.db (같은 날은 덮어씀).
        sqlite3 명령줄 도구 대신 파이썬 sqlite3의 backup API를 쓴다 (EC2에 따로 설치할 필요 없음).
        """
        if dest is None:
            if self.path == ":memory:":
                raise ValueError("메모리 DB는 백업 경로를 지정해야 합니다")
            day = datetime.now(timezone.utc).strftime("%Y%m%d")
            dest = str(Path(self.path).with_name(f"backup-{day}.db"))
        return self._call(_backup, dest)


# ----------------------------------------------------------------------
# 마이그레이션
# ----------------------------------------------------------------------


def _list_migrations(migrations_dir: Path) -> list[tuple[int, Path]]:
    """폴더의 마이그레이션 파일을 (번호, 경로)로 번호순 정렬. 번호가 겹치면 ValueError."""
    found: dict[int, Path] = {}
    for p in sorted(migrations_dir.iterdir()):
        m = _MIGRATION_NAME.match(p.name)
        if not m:
            continue
        n = int(m.group(1))
        if n in found:
            raise ValueError(f"마이그레이션 번호가 겹칩니다: {found[n].name}, {p.name}")
        found[n] = p
    return sorted(found.items())


def current_version(conn: sqlite3.Connection) -> int:
    """적용된 마이그레이션 번호. schema_version 테이블이 없으면 0."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if row is None:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return row[0] or 0


def apply_migrations(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[int]:
    """아직 적용하지 않은 마이그레이션을 번호순으로 적용하고, 적용한 번호 목록을 돌려준다.

    파일 하나는 트랜잭션 하나로 실행한다. 중간에 실패하면 그 파일은 통째로 되돌리고 예외를 낸다.
    """
    applied: list[int] = []
    version = current_version(conn)
    for n, path in _list_migrations(Path(migrations_dir)):
        if n <= version:
            continue
        sql = path.read_text(encoding="utf-8")
        try:
            # executescript는 열린 트랜잭션을 먼저 커밋하므로 BEGIN과 COMMIT을 스크립트 안에 둔다
            conn.executescript(
                "BEGIN;\n" + sql
                + f"\n;DELETE FROM schema_version;\nINSERT INTO schema_version (version) VALUES ({n});\nCOMMIT;"
            )
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        applied.append(n)
    return applied


# ----------------------------------------------------------------------
# DB 스레드에서만 실행되는 함수들. 첫 인자는 그 스레드의 연결이다.
# ----------------------------------------------------------------------


class _Tx:
    """`with _Tx(conn):` 블록을 트랜잭션 하나로 묶는다. 예외가 나면 되돌린다."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN")
        return self.conn

    def __exit__(self, exc_type: Any, *_: Any) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")


def _check_nickname(nickname: str) -> None:
    """닉네임 길이 검사 (앞뒤 공백은 허용하지 않는다)."""
    if not isinstance(nickname, str) or nickname != nickname.strip():
        raise ValueError("닉네임 앞뒤에 공백을 둘 수 없습니다")
    if not NICK_MIN <= len(nickname) <= NICK_MAX:
        raise ValueError(f"닉네임은 {NICK_MIN}~{NICK_MAX}자여야 합니다")


def _upsert_player(conn: sqlite3.Connection, nickname: str, token: str) -> int:
    _check_nickname(nickname)
    if not token:
        raise ValueError("토큰이 비어 있습니다")
    h = hash_token(token)
    with _Tx(conn):
        row = conn.execute("SELECT id, token_hash FROM players WHERE nickname = ?", (nickname,)).fetchone()
        if row is not None:
            # 같은 닉네임: 같은 플레이어로 보고 재접속 토큰만 이번 접속 것으로 바꾼다
            if row[1] != h:
                conn.execute("UPDATE players SET token_hash = ? WHERE id = ?", (h, row[0]))
            return row[0]
        now = _now()
        pid = conn.execute(
            "INSERT INTO players (nickname, token_hash, created_at) VALUES (?, ?, ?)",
            (nickname, h, now),
        ).lastrowid
        # 새 플레이어는 레벨 1이 열린 상태로 시작한다
        conn.execute(
            "INSERT INTO level_progress (player_id, level_id, unlocked_at) VALUES (?, 1, ?)", (pid, now)
        )
        return pid


def _verify_token(conn: sqlite3.Connection, nickname: str, token: str) -> int | None:
    row = conn.execute("SELECT id, token_hash FROM players WHERE nickname = ?", (nickname,)).fetchone()
    if row is None or not token or row[1] != hash_token(token):
        return None
    return row[0]


def _start_match(conn: sqlite3.Connection, seed: int, level_id: int, players: list[int],
                 host_version: str, mode: str = "duel", ranked: bool = True,
                 teams: tuple[int, ...] | None = None) -> int:
    if len(players) < 2 or len(set(players)) != len(players):
        raise ValueError("판에는 서로 다른 플레이어가 2명 이상 있어야 합니다")
    if teams is not None and len(teams) != len(players):
        raise ValueError("teams는 플레이어마다 하나씩이어야 합니다")
    with _Tx(conn):
        mid = conn.execute(
            "INSERT INTO matches (seed, level_id, host_version, started_at, mode, ranked) VALUES (?, ?, ?, ?, ?, ?)",
            (seed, level_id, host_version, _now(), mode, int(bool(ranked))),
        ).lastrowid
        conn.executemany(
            "INSERT INTO match_players (match_id, player_id, slot, team) VALUES (?, ?, ?, ?)",
            [(mid, pid, slot, teams[slot] if teams else slot) for slot, pid in enumerate(players)],
        )
        return mid


def _record_shot(conn: sqlite3.Connection, match_id: int, turn_no: int, player_id: int,
                 spec: ShotSpec, result: ShotRecord) -> None:
    hit_pid = result.hit_player_id
    imp = result.impact
    conn.execute(
        """INSERT INTO shots (match_id, turn_no, player_id, x_src, y_src, z_src, canonical, cost,
                              accepted, error_codes, impact_kind, impact_t, impact_x, impact_y, impact_z,
                              hit_player_id, damage_total, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            match_id, turn_no, player_id, spec.x, spec.y, spec.z,
            json.dumps(list(result.canonical), ensure_ascii=False),
            result.cost,
            1 if result.accepted else 0,
            None if result.accepted else json.dumps(list(result.error_codes)),
            imp.kind if imp else None, imp.t if imp else None,
            imp.pos[0] if imp else None, imp.pos[1] if imp else None, imp.pos[2] if imp else None,
            hit_pid, result.damage_total, _now(),
        ),
    )


def _outcome(pid: int, winner_id: int | None, places: dict[int, int] | None) -> bool | None:
    """한 사람의 승패. True 승, False 패, None 무승부.

    순위가 있으면: 모두 같은 순위면 무승부, 아니면 1등이 승 (팀전은 이긴 팀 모두가 1등).
    없으면 예전처럼 winner_id로 정한다.
    """
    if places:
        if len(set(places.values())) == 1:
            return None
        return places.get(pid) == 1
    if winner_id is None:
        return None
    return pid == winner_id


def _end_match(conn: sqlite3.Connection, match_id: int, winner_id: int | None, reason: str,
               final_hp: dict[int, int], places: dict[int, int] | None = None,
               leavers: tuple[int, ...] | None = None) -> None:
    with _Tx(conn):
        row = conn.execute("SELECT level_id, ended_at, mode, ranked FROM matches WHERE id = ?",
                           (match_id,)).fetchone()
        if row is None:
            raise ValueError(f"없는 판입니다: {match_id}")
        level_id, ended_at, mode, ranked = row
        if ended_at is not None:
            raise ValueError(f"이미 끝난 판입니다: {match_id}")  # 승패를 두 번 세지 않는다
        pids = [r[0] for r in conn.execute("SELECT player_id FROM match_players WHERE match_id = ?", (match_id,))]
        if winner_id is not None and winner_id not in pids:
            raise ValueError(f"판에 없는 승자입니다: {winner_id}")
        now = _now()
        conn.execute(
            "UPDATE matches SET ended_at = ?, winner_id = ?, end_reason = ? WHERE id = ?",
            (now, winner_id, reason, match_id),
        )
        for pid, hp in final_hp.items():
            conn.execute(
                "UPDATE match_players SET final_hp = ? WHERE match_id = ? AND player_id = ?", (hp, match_id, pid)
            )
        if places:
            for pid, place in places.items():
                conn.execute("UPDATE match_players SET place = ? WHERE match_id = ? AND player_id = ?",
                             (place, match_id, pid))
        decided = _outcome(pids[0], winner_id, places) is not None if pids else False
        if decided:   # 무승부는 승패를 세지 않는다 (경험치는 준다)
            for pid in pids:
                won = bool(_outcome(pid, winner_id, places))
                # 이 레벨 줄이 없으면(고정 레벨 호스트에서 아직 안 열린 레벨로 들어온 경우) 만들고 승패를 더한다
                conn.execute(
                    """INSERT INTO level_progress (player_id, level_id, wins, losses, unlocked_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (player_id, level_id)
                       DO UPDATE SET wins = wins + excluded.wins, losses = losses + excluded.losses""",
                    (pid, level_id, int(won), int(not won), now),
                )

        # 경험치: 판 시작 때 레벨로 보너스를 계산하고, 오른 만큼 레벨을 연다 (S-026)
        xps = {pid: conn.execute("SELECT xp FROM players WHERE id = ?", (pid,)).fetchone()[0] for pid in pids}
        before = {pid: progression.level_for_xp(xp) for pid, xp in xps.items()}
        if leavers is None:
            # 예전 규칙: 끊김으로 끝난 판에서는 진 사람이 나간 사람
            leaver_set = {p for p in pids if reason == "disconnect" and _outcome(p, winner_id, places) is not True}
        else:
            leaver_set = set(leavers)
        for pid in pids:
            won = _outcome(pid, winner_id, places)
            others = [before[o] for o in pids if o != pid]
            if not ranked:
                gain = 0          # 커스텀 방은 경험치 없음 (S-034)
            elif pid in leaver_set:
                gain = progression.match_xp(False, "disconnect", before[pid], others)
            else:
                # 남은 사람: 끊김으로 끝난 판의 승자는 끊김 승리 경험치, 나머지는 평소처럼
                r = "disconnect" if reason == "disconnect" and won else ("hp" if reason == "disconnect" else reason)
                gain = progression.match_xp(won, r, before[pid], others)
            new_xp = xps[pid] + gain
            conn.execute("UPDATE players SET xp = ? WHERE id = ?", (new_xp, pid))
            conn.execute(
                "UPDATE match_players SET xp_gain = ?, level_before = ? WHERE match_id = ? AND player_id = ?",
                (gain, before[pid], match_id, pid),
            )
            _unlock_up_to(conn, pid, progression.level_for_xp(new_xp), now)

        # MMR (S-034): 순위가 있는 ranked 판만. 팀(개인전은 slot)별로 묶어 TrueSkill로 갱신한다
        # 개발자 계정(S-061)이 낀 판은 MMR을 바꾸지 않는다. 레벨을 마음대로 정하는 계정이라 실력 추정을 흐린다
        has_dev = conn.execute(
            "SELECT 1 FROM match_players mp JOIN players p ON p.id = mp.player_id "
            "WHERE mp.match_id = ? AND p.role = ?", (match_id, ROLE_DEV)).fetchone() is not None \
            if "role" in _columns(conn, "players") else False
        if ranked and not has_dev and places and len(set(places.values())) >= 1 and set(places) == set(pids):
            _update_ratings(conn, match_id, mode, pids, places, now)


def _update_ratings(conn: sqlite3.Connection, match_id: int, mode: str, pids: list[int],
                    places: dict[int, int], now: str) -> None:
    """판 참가자의 mu, sigma를 TrueSkill로 갱신하고 match_players에 전후 값을 남긴다."""
    team_of = dict(conn.execute("SELECT player_id, COALESCE(team, slot) FROM match_players WHERE match_id = ?",
                                (match_id,)).fetchall())
    teams: dict[int, list[int]] = {}
    for pid in pids:
        teams.setdefault(team_of[pid], []).append(pid)
    order = sorted(teams)
    ratings = {pid: rating.Rating(*_player_rating(conn, pid)) for pid in pids}
    team_ratings = [[ratings[p] for p in teams[t]] for t in order]
    # 팀 순위 = 팀원 중 가장 좋은 순위 (팀원은 원래 같은 순위)
    ranks = [min(places[p] for p in teams[t]) for t in order]
    beta = rating.MODE_BETA.get(mode, rating.BETA)
    new = rating.rate(team_ratings, ranks, beta=beta)
    for t, team_new in zip(order, new):
        for pid, r in zip(teams[t], team_new):
            conn.execute("UPDATE players SET mu = ?, sigma = ?, rated_at = ? WHERE id = ?", (r.mu, r.sigma, now, pid))
            conn.execute(
                "UPDATE match_players SET mu_before = ?, mu_after = ?, sigma_after = ? "
                "WHERE match_id = ? AND player_id = ?", (ratings[pid].mu, r.mu, r.sigma, match_id, pid))


def _player_rating(conn: sqlite3.Connection, player_id: int) -> tuple[float, float]:
    """(mu, sigma), 마지막 갱신 뒤 지난 날수만큼 sigma를 키운 값."""
    row = conn.execute("SELECT mu, sigma, rated_at FROM players WHERE id = ?", (player_id,)).fetchone()
    if row is None:
        raise ValueError(f"없는 플레이어입니다: {player_id}")
    mu, sigma, rated_at = row
    r = rating.Rating(float(mu), float(sigma))
    if rated_at:
        try:
            then = datetime.strptime(rated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            days = (datetime.now(timezone.utc) - then).total_seconds() / 86400.0
            r = rating.inflate(r, days)
        except ValueError:
            pass
    return r.mu, r.sigma


def _match_ratings(conn: sqlite3.Connection, match_id: int) -> list[tuple]:
    rows = conn.execute(
        "SELECT player_id, mu_before, mu_after, sigma_after, place FROM match_players WHERE match_id = ? ORDER BY slot",
        (match_id,))
    return [tuple(r) for r in rows]


def _unlock_up_to(conn: sqlite3.Connection, player_id: int, level: int, now: str) -> None:
    """레벨 1부터 level까지 level_progress 줄이 없으면 만든다 (= 해금 시각 기록)."""
    conn.executemany(
        """INSERT INTO level_progress (player_id, level_id, unlocked_at) VALUES (?, ?, ?)
           ON CONFLICT (player_id, level_id) DO NOTHING""",
        [(player_id, lv, now) for lv in range(MIN_LEVEL, level + 1)],
    )


def _player_xp(conn: sqlite3.Connection, player_id: int) -> int:
    row = conn.execute("SELECT xp FROM players WHERE id = ?", (player_id,)).fetchone()
    if row is None:
        raise ValueError(f"없는 플레이어입니다: {player_id}")
    return row[0]


def _match_rewards(conn: sqlite3.Connection, match_id: int) -> list[tuple[int, int, int, int]]:
    rows = conn.execute(
        """SELECT mp.player_id, mp.xp_gain, p.xp, mp.level_before
           FROM match_players mp JOIN players p ON p.id = mp.player_id
           WHERE mp.match_id = ? AND mp.xp_gain IS NOT NULL ORDER BY mp.slot""",
        (match_id,),
    )
    return [tuple(r) for r in rows]


HISTORY_MAX = 30   # 한 번에 돌려주는 최대 판 수 (메시지 한 줄 16 KB 안에 들어가게)

# 판 결과 (S-032): 순위(place)가 있으면 순위로, 없으면(예전 판) winner_id로. ?1은 player_id.
# 모두 같은 순위면 무승부, 1등이면 승 (팀전은 이긴 팀 모두 1등).
_RESULT_SQL = """CASE WHEN mp.place IS NOT NULL THEN (CASE
        WHEN (SELECT MIN(x.place) = MAX(x.place) FROM match_players x WHERE x.match_id = m.id) THEN 'draw'
        WHEN mp.place = 1 THEN 'win' ELSE 'loss' END)
    WHEN m.winner_id IS NULL THEN 'draw' WHEN m.winner_id = ?1 THEN 'win' ELSE 'loss' END"""


def _history(conn: sqlite3.Connection, nickname: str, limit: int) -> History:
    limit = max(1, min(HISTORY_MAX, int(limit)))
    row = conn.execute("SELECT id, xp, created_at, intro, color, password_hash IS NOT NULL FROM players "
                       "WHERE nickname = ?", (nickname,)).fetchone()
    if row is None:
        return History(nickname, False, 1, 0, 0, 0, 0, 0, 0, "", (), ())
    pid, xp, created, intro, color, has_account = row
    is_dev = "role" in _columns(conn, "players") and _role(conn, nickname) == ROLE_DEV
    mu, sigma = _player_rating(conn, pid)
    # 끝난 판의 승, 패, 무승부
    wins, losses, draws = conn.execute(
        f"""SELECT COALESCE(SUM(r = 'win'), 0), COALESCE(SUM(r = 'loss'), 0), COALESCE(SUM(r = 'draw'), 0)
           FROM (SELECT {_RESULT_SQL} AS r
                 FROM matches m JOIN match_players mp ON mp.match_id = m.id
                 WHERE mp.player_id = ?1 AND m.ended_at IS NOT NULL)""",
        (pid,),
    ).fetchone()
    # 승인된 발사와 그중 다른 탱크에 맞은 발사
    shots, hits = conn.execute(
        """SELECT COUNT(*), COALESCE(SUM(hit_player_id IS NOT NULL AND hit_player_id != player_id), 0)
           FROM shots WHERE player_id = ? AND accepted = 1""",
        (pid,),
    ).fetchone()
    rows = conn.execute(
        f"""SELECT m.id, m.ended_at, m.level_id, {_RESULT_SQL}, m.end_reason, COALESCE(mp.xp_gain, 0),
                  (SELECT GROUP_CONCAT(nickname, char(31)) FROM (
                       SELECT p.nickname FROM match_players o JOIN players p ON p.id = o.player_id
                       WHERE o.match_id = m.id AND o.player_id != ?1 ORDER BY o.slot)),
                  (SELECT COUNT(*) FROM shots s WHERE s.match_id = m.id AND s.player_id = ?1 AND s.accepted = 1),
                  (SELECT COUNT(*) FROM shots s WHERE s.match_id = m.id AND s.player_id = ?1 AND s.accepted = 1
                       AND s.hit_player_id IS NOT NULL AND s.hit_player_id != ?1),
                  (SELECT COALESCE(SUM(s.damage_total), 0) FROM shots s
                       WHERE s.match_id = m.id AND s.player_id = ?1 AND s.accepted = 1),
                  m.mode, m.ranked, mp.mu_before, mp.mu_after, mp.place
           FROM matches m JOIN match_players mp ON mp.match_id = m.id
           WHERE mp.player_id = ?1 AND m.ended_at IS NOT NULL
           ORDER BY m.ended_at DESC, m.id DESC LIMIT ?2""",
        (pid, limit),
    ).fetchall()
    matches = []
    for (mid, ended, level_id, result, reason, gain, opps, n_shots, n_hits, dmg,
         mode, ranked, mu_b, mu_a, place) in rows:
        delta = round(mu_a - mu_b) if mu_a is not None and mu_b is not None else 0
        matches.append(MatchRecord(mid, ended, level_id, result, reason or "hp",
                                   tuple(opps.split(chr(31))) if opps else (), gain, n_shots, n_hits, dmg,
                                   mode or "duel", bool(ranked), delta, int(place or 0)))
    return History(nickname, True, progression.level_for_xp(xp), xp, wins, losses, draws, shots, hits,
                   created, _top_funcs(conn, pid, 5), tuple(matches), intro or "", int(color or 0),
                   bool(has_account), round(mu), round(sigma), is_dev)


def _new_session(conn: sqlite3.Connection, pid: int) -> str:
    session = secrets.token_hex(16)
    conn.execute("UPDATE players SET session_hash = ? WHERE id = ?", (hash_token(session), pid))
    return session


def _signup(conn: sqlite3.Connection, nickname: str, password: str) -> str:
    _check_account_nick(nickname)
    _check_password_rule(password)
    pw = hash_password(password)
    with _Tx(conn):
        row = conn.execute("SELECT id, password_hash FROM players WHERE nickname = ?", (nickname,)).fetchone()
        if row is not None and row[1]:
            raise AccountError("name_taken", "이미 가입한 닉네임입니다")
        if row is None:
            # 재접속 토큰은 hello 때 정해진다. 그 전까지는 아무 토큰과도 맞지 않는 값을 넣어 둔다
            pid = conn.execute(
                "INSERT INTO players (nickname, token_hash, created_at) VALUES (?, ?, ?)",
                (nickname, "-", _now()),
            ).lastrowid
            _unlock_up_to(conn, pid, MIN_LEVEL, _now())
        else:
            pid = row[0]   # 비밀번호 없이 쓰던 닉네임: 기록을 이어받는다
        conn.execute("UPDATE players SET password_hash = ? WHERE id = ?", (pw, pid))
        return _new_session(conn, pid)


def _login(conn: sqlite3.Connection, nickname: str, password: str) -> str:
    row = conn.execute("SELECT id, password_hash FROM players WHERE nickname = ?", (nickname,)).fetchone()
    if row is None or not row[1]:
        raise AccountError("no_account", "가입하지 않은 닉네임입니다")
    if not check_password(password, row[1]):
        raise AccountError("wrong_password", "비밀번호가 맞지 않습니다")
    with _Tx(conn):
        return _new_session(conn, row[0])


def _session_status(conn: sqlite3.Connection, nickname: str, session: str | None) -> str:
    row = conn.execute("SELECT password_hash, session_hash FROM players WHERE nickname = ?",
                       (nickname,)).fetchone()
    if row is None or not row[0]:
        return "guest"
    if session and row[1] and hmac.compare_digest(row[1], hash_token(session)):
        return "ok"
    return "bad"


def _update_profile(conn: sqlite3.Connection, nickname: str, session: str, new_nickname: str, intro: str,
                    color: int, new_password: str = "") -> str:
    if _session_status(conn, nickname, session) != "ok":
        raise AccountError("bad_session", "로그인이 끊겼습니다. 다시 로그인해 주세요")
    _check_account_nick(new_nickname)
    intro = (intro or "").strip()
    if len(intro) > INTRO_MAX or any(ord(c) < 32 for c in intro):
        raise AccountError("bad_intro", f"소개는 {INTRO_MAX}자까지 한 줄로 적어 주세요")
    if not isinstance(color, int) or isinstance(color, bool) or not 0 <= color < COLOR_COUNT:
        raise AccountError("bad_color", "없는 색입니다")
    if new_password:
        _check_password_rule(new_password)
    with _Tx(conn):
        pid = conn.execute("SELECT id FROM players WHERE nickname = ?", (nickname,)).fetchone()[0]
        if new_nickname != nickname:
            taken = conn.execute("SELECT 1 FROM players WHERE nickname = ? AND id != ?", (new_nickname, pid)).fetchone()
            if taken:
                raise AccountError("name_taken", "이미 있는 닉네임입니다")
        conn.execute("UPDATE players SET nickname = ?, intro = ?, color = ? WHERE id = ?",
                     (new_nickname, intro, color, pid))
        if new_password:
            conn.execute("UPDATE players SET password_hash = ? WHERE id = ?", (hash_password(new_password), pid))
    return new_nickname


def seed_dev_accounts(conn: sqlite3.Connection, accounts: tuple[tuple[str, str], ...] = DEV_ACCOUNTS) -> None:
    """개발자 계정을 심는다 (S-061). 여러 번 불러도 결과가 같다.

    - 없으면: 비밀번호 해시와 역할 dev로 새로 만들고 레벨 1을 연다.
    - 비밀번호 없는 손님 닉네임으로만 있으면: 그 기록을 이어받아 해시와 역할 dev를 넣는다 (가입과 같은 규칙).
    - 비밀번호가 있는 계정이면: 건드리지 않는다 (끈 개발자 표시, 바꾼 비밀번호를 지킨다).
    EC2 DB, 로컬 DB(data/local.db), exe 안의 로컬 서버 모두 Store를 열 때 이 함수를 지나므로 따로 할 일이 없다.
    """
    if "role" not in _columns(conn, "players"):
        return   # 006 전의 마이그레이션 폴더로 연 DB (테스트용 예전 스키마)
    with _Tx(conn):
        for nickname, pw_hash in accounts:
            row = conn.execute("SELECT id, password_hash FROM players WHERE nickname = ?", (nickname,)).fetchone()
            if row is None:
                pid = conn.execute(
                    "INSERT INTO players (nickname, token_hash, created_at, password_hash, role) VALUES (?, ?, ?, ?, ?)",
                    (nickname, "-", _now(), pw_hash, ROLE_DEV),
                ).lastrowid
                _unlock_up_to(conn, pid, MIN_LEVEL, _now())
            elif not row[1]:
                conn.execute("UPDATE players SET role = ?, password_hash = ? WHERE id = ?", (ROLE_DEV, pw_hash, row[0]))


def _set_dev(conn: sqlite3.Connection, nickname: str, on: bool) -> str:
    """개발자 표시를 켜거나 끈다 (관리용 main.py dev). 바뀐 역할을 돌려준다."""
    role = ROLE_DEV if on else ROLE_PLAYER
    with _Tx(conn):
        cur = conn.execute("UPDATE players SET role = ? WHERE nickname = ?", (role, nickname))
        if cur.rowcount == 0:
            raise ValueError(f"없는 닉네임입니다: {nickname}")
    return role


def _role(conn: sqlite3.Connection, nickname: str) -> str:
    row = conn.execute("SELECT role FROM players WHERE nickname = ?", (nickname,)).fetchone()
    return row[0] if row else ""


def _dev_set_level(conn: sqlite3.Connection, nickname: str, session: str, level: int) -> int:
    """개발자 계정의 레벨을 level이 시작되는 경험치로 정한다. 정한 경험치를 돌려준다.

    클라이언트가 보낸 값은 믿지 않는다: 세션이 맞는지, 그 계정의 역할이 dev인지 DB에서 본다.
    """
    if _session_status(conn, nickname, session) != "ok":
        raise AccountError("bad_session", "로그인이 끊겼습니다. 다시 로그인해 주세요")
    if _role(conn, nickname) != ROLE_DEV:
        raise AccountError("not_dev", "개발자 계정만 쓸 수 있습니다")
    if not isinstance(level, int) or isinstance(level, bool) or not MIN_LEVEL <= level <= progression.MAX_LEVEL:
        raise AccountError("bad_level", f"레벨은 {MIN_LEVEL}~{progression.MAX_LEVEL}이어야 합니다")
    return _set_xp(conn, nickname, progression.min_xp_for_level(level))


def _dev_check(conn: sqlite3.Connection, nickname: str, session: str) -> None:
    """세션이 맞고 역할이 dev인지 확인한다 (디버깅 보기, S-062). 아니면 AccountError.

    _dev_set_level과 같은 순서로 본다: 세션이 끊겼는지 먼저, 그다음 개발자 계정인지.
    """
    if _session_status(conn, nickname, session) != "ok":
        raise AccountError("bad_session", "로그인이 끊겼습니다. 다시 로그인해 주세요")
    if _role(conn, nickname) != ROLE_DEV:
        raise AccountError("not_dev", "개발자 계정만 쓸 수 있습니다")


def _dev_row(conn: sqlite3.Connection, pid: int) -> DevPlayerRow:
    """플레이어 한 명을 개발자 목록의 한 줄로 만든다 (S-067)."""
    nickname, xp, role, has_account, created = conn.execute(
        "SELECT nickname, xp, role, password_hash IS NOT NULL, created_at FROM players WHERE id = ?",
        (pid,)).fetchone()
    mu, sigma = _player_rating(conn, pid)
    matches = conn.execute(
        "SELECT COUNT(*) FROM match_players mp JOIN matches m ON m.id = mp.match_id "
        "WHERE mp.player_id = ? AND m.ended_at IS NOT NULL", (pid,)).fetchone()[0]
    return DevPlayerRow(nickname, progression.level_for_xp(xp), xp, round(mu), round(sigma), role == ROLE_DEV,
                        bool(has_account), matches, created or "")


def _dev_players(conn: sqlite3.Connection, nickname: str, session: str, query: str = "", offset: int = 0,
                 limit: int = 20) -> tuple[tuple[DevPlayerRow, ...], int]:
    """개발자 모드: 플레이어 목록 (S-067). (이번 쪽의 줄들, query에 맞는 전체 수)를 돌려준다.

    요청마다 세션과 역할(dev)을 DB에서 다시 본다 (_dev_check). 클라이언트가 보낸 '개발자'라는 말은 믿지 않는다.
    query는 닉네임 일부 (대소문자 무시). LIKE의 %, _는 글자 그대로 찾도록 이스케이프한다.
    정렬은 최근에 만든 플레이어부터 (id 내림차순).
    """
    _dev_check(conn, nickname, session)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        offset = 0
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = 20
    limit = max(1, min(DEV_LIST_MAX, limit))
    q = (query or "").strip()[:NICK_MAX]
    pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    where = "WHERE nickname LIKE ? ESCAPE '\\'"
    total = conn.execute(f"SELECT COUNT(*) FROM players {where}", (pattern,)).fetchone()[0]
    ids = [r[0] for r in conn.execute(f"SELECT id FROM players {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                                      (pattern, limit, offset))]
    return tuple(_dev_row(conn, pid) for pid in ids), total


def _dev_player_set(conn: sqlite3.Connection, nickname: str, session: str, target: str, level: int = 0,
                    mmr: int = -1) -> DevPlayerRow:
    """개발자 모드: 다른 플레이어(target)의 레벨과 MMR을 정한다 (S-067, 디버깅용). 바뀐 뒤의 줄을 돌려준다.

    - level 1~5: 그 레벨이 시작되는 경험치로 맞춘다 (_set_xp와 같아 그 레벨까지 해금된다). 0이면 그대로.
    - mmr 0~MMR_MAX: TrueSkill mu를 그 값으로 정한다. sigma(불확실도)는 그대로 두고, rated_at을 지금으로
      바꿔 쉬는 기간 계산을 새로 시작한다. -1이면 그대로.
    세션과 역할 확인이 먼저다 (값이 틀려도 개발자가 아니면 not_dev가 나간다). 한 트랜잭션으로 바꾼다.
    """
    _dev_check(conn, nickname, session)
    def _is_int(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)
    if not _is_int(level) or not (level == 0 or MIN_LEVEL <= level <= progression.MAX_LEVEL):
        raise AccountError("bad_level", f"레벨은 {MIN_LEVEL}~{progression.MAX_LEVEL}이어야 합니다")
    if not _is_int(mmr) or not (mmr == -1 or 0 <= mmr <= MMR_MAX):
        raise AccountError("bad_mmr", f"MMR은 0~{MMR_MAX}이어야 합니다")
    if level == 0 and mmr == -1:
        raise AccountError("nothing", "바꿀 값이 없습니다")
    target = (target or "").strip()
    with _Tx(conn):
        row = conn.execute("SELECT id FROM players WHERE nickname = ?", (target,)).fetchone()
        if row is None:
            raise AccountError("no_account", f"없는 닉네임입니다: {target}")
        pid = row[0]
        now = _now()
        if level:
            conn.execute("UPDATE players SET xp = ? WHERE id = ?", (progression.min_xp_for_level(level), pid))
            _unlock_up_to(conn, pid, level, now)
        if mmr != -1:
            # sigma는 쉬는 기간만큼 커진 값이 아니라 DB에 저장된 값을 그대로 둔다
            conn.execute("UPDATE players SET mu = ?, rated_at = ? WHERE id = ?", (float(mmr), now, pid))
    return _dev_row(conn, pid)


def _set_xp(conn: sqlite3.Connection, nickname: str, xp: int) -> int:
    if not isinstance(xp, int) or isinstance(xp, bool) or not 0 <= xp <= XP_MAX:
        raise AccountError("bad_xp", f"경험치는 0~{XP_MAX}이어야 합니다")
    with _Tx(conn):
        row = conn.execute("SELECT id FROM players WHERE nickname = ?", (nickname,)).fetchone()
        if row is None:
            raise AccountError("no_account", f"없는 닉네임입니다: {nickname}")
        conn.execute("UPDATE players SET xp = ? WHERE id = ?", (xp, row[0]))
        _unlock_up_to(conn, row[0], progression.level_for_xp(xp), _now())
    return xp


def _grant_xp(conn: sqlite3.Connection, nickname: str, amount: int) -> int:
    with _Tx(conn):
        row = conn.execute("SELECT id, xp FROM players WHERE nickname = ?", (nickname,)).fetchone()
        if row is None:
            raise ValueError(f"없는 닉네임입니다: {nickname}")
        pid, xp = row
        new_xp = max(0, xp + int(amount))
        conn.execute("UPDATE players SET xp = ? WHERE id = ?", (new_xp, pid))
        _unlock_up_to(conn, pid, progression.level_for_xp(new_xp), _now())
        return new_xp


def _progress(conn: sqlite3.Connection, player_id: int) -> list[tuple[int, int, int]]:
    return [
        tuple(r) for r in conn.execute(
            "SELECT level_id, wins, losses FROM level_progress WHERE player_id = ? ORDER BY level_id", (player_id,)
        )
    ]


def _profile_progress(conn: sqlite3.Connection, player_id: int) -> tuple[LevelProgress, ...]:
    return tuple(LevelProgress(level=l, wins=w, losses=lo) for l, w, lo in _progress(conn, player_id))


def _recent_matches(conn: sqlite3.Connection, player_id: int, limit: int) -> tuple[MatchSummary, ...]:
    rows = conn.execute(
        """SELECT m.id, m.level_id, m.winner_id IS ? AS won, m.ended_at
           FROM matches m JOIN match_players mp ON mp.match_id = m.id
           WHERE mp.player_id = ? AND m.ended_at IS NOT NULL
           ORDER BY m.ended_at DESC, m.id DESC LIMIT ?""",
        (player_id, player_id, limit),
    )
    return tuple(MatchSummary(match_id=r[0], level_id=r[1], won=bool(r[2]), ended_at=r[3]) for r in rows)


# 함수 이름 목록을 SQL 안의 임시 표로 만든다: VALUES ('abs'), ('cos'), ...
_FUNCS_VALUES = ", ".join(f"('{name}')" for name in KNOWN_FUNCS)


def _top_funcs(conn: sqlite3.Connection, player_id: int | None, limit: int) -> tuple[FuncCount, ...]:
    # canonical은 JSON 문자열(["sin(t)", ...])이라 함수 이름 앞에는 항상 글자가 아닌 문자가 온다.
    # '[^a-z]' 조건으로 sin이 asin 같은 더 긴 이름 안에서 잘못 세지는 것을 막는다.
    # 같은 발사에서 여러 번 써도 한 번으로 센다 (= 그 함수를 쓴 발사 수).
    rows = conn.execute(
        f"""WITH funcs(name) AS (VALUES {_FUNCS_VALUES})
            SELECT f.name, COUNT(*) AS n
            FROM funcs f JOIN shots s
              ON s.accepted = 1 AND s.canonical GLOB '*[^a-z]' || f.name || '(*'
            WHERE ?1 IS NULL OR s.player_id = ?1
            GROUP BY f.name ORDER BY n DESC, f.name LIMIT ?2""",
        (player_id, limit),
    )
    return tuple(FuncCount(name=r[0], count=r[1]) for r in rows)


# ----------------------------------------------------------------------
# 이벤트 로그
# ----------------------------------------------------------------------

LOG_LEVELS = ("debug", "info", "warn", "error")
# 이 이름(소문자 비교, 부분 일치)이 들어간 data 키는 값을 가린다
SECRET_KEYS = ("password", "session", "token", "dev_key", "secret")
QUERY_LIMIT_MAX = 10_000


def _now_ms() -> str:
    """현재 시각, ISO 8601 UTC 밀리초까지 (로그 정렬용)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _mask_secrets(value: Any) -> Any:
    """dict와 list 안을 돌며 비밀값 이름의 키를 '***'로 바꾼다."""
    if isinstance(value, dict):
        return {k: ("***" if any(w in str(k).lower() for w in SECRET_KEYS) else _mask_secrets(v))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_secrets(v) for v in value]
    return value


def _to_jsonable(value: Any) -> Any:
    """dataclass, 튜플, set 등을 JSON으로 바꿀 수 있는 모양으로 (못 바꾸면 문자열)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return [_to_jsonable(v) for v in items]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _log_data_json(data: dict[str, Any]) -> str:
    """log_event의 data를 JSON 문자열로: 모양 바꾸기 → nan·inf를 문자열로 → 비밀값 가리기."""
    return json.dumps(_mask_secrets(_strip_nan(_to_jsonable(data))), ensure_ascii=False, allow_nan=False)


def _strip_nan(value: Any) -> Any:
    """nan, inf는 JSON 표준에 없으므로 문자열로 바꾼다 (_to_jsonable을 거친 값을 받는다)."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _strip_nan(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nan(v) for v in value]
    return value


def _insert_event(conn: sqlite3.Connection, row: tuple, data: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO event_log (at, kind, level, player_id, nickname, match_id, peer, data)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (*row, _log_data_json(data)),
    )


def _event_filter(f: dict[str, Any]) -> tuple[str, list[Any]]:
    """query_events 조건을 WHERE 절과 인자로 바꾼다. 도구 스크립트도 같이 쓴다."""
    where: list[str] = []
    args: list[Any] = []
    if f.get("kind"):
        k = f["kind"]
        if k.endswith("*"):
            where.append("substr(kind, 1, ?) = ?")
            args += [len(k) - 1, k[:-1]]
        else:
            where.append("kind = ?")
            args.append(k)
    for col in ("nickname", "match_id", "player_id", "level"):
        if f.get(col) is not None:
            where.append(f"{col} = ?")
            args.append(f[col])
    if f.get("since"):
        where.append("at >= ?")
        args.append(f["since"])
    if f.get("until"):
        where.append("at < ?")
        args.append(f["until"])
    if f.get("after_id") is not None:
        where.append("id > ?")            # 디버그 창이 마지막으로 받은 줄 다음부터 이어 받을 때
        args.append(int(f["after_id"]))
    return (" WHERE " + " AND ".join(where)) if where else "", args


EVENT_COLUMNS = ("id", "at", "kind", "level", "player_id", "nickname", "match_id", "peer", "data")


def _query_events(conn: sqlite3.Connection, filters: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    limit = max(1, min(QUERY_LIMIT_MAX, int(limit)))
    where, args = _event_filter(filters)
    cols = ", ".join(EVENT_COLUMNS)
    if filters.get("after_id") is not None:
        # 이어 받기: after_id 다음 줄부터 오래된 순으로 limit개 (빠지는 줄 없이)
        sql = f"SELECT {cols} FROM event_log{where} ORDER BY id LIMIT ?"
    else:
        # 최근 limit개를 고른 뒤 오래된 순으로 돌려준다
        sql = f"SELECT * FROM (SELECT {cols} FROM event_log{where} ORDER BY id DESC LIMIT ?) ORDER BY id"
    rows = conn.execute(sql, (*args, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(zip(EVENT_COLUMNS, r))
        d["data"] = json.loads(d["data"]) if d["data"] else {}
        out.append(d)
    return out


# ----------------------------------------------------------------------
# 디버그 창용 DB 현황
# ----------------------------------------------------------------------

DEBUG_RECENT_MATCHES = 12
DEBUG_TOP_PLAYERS = 15


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def debug_summary(conn: sqlite3.Connection, db_path: str | None = None) -> dict[str, Any]:
    """DB 현황을 dict로 (JSON으로 바로 보낼 수 있는 값만). 읽기 전용 연결에서도 돈다.

    마이그레이션이 덜 된 DB(예: MMR 열이 없는 예전 파일)에서도 있는 열만 골라 읽는다.
    """
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    out: dict[str, Any] = {"available": True, "schema_version": current_version(conn), "counts": counts}
    if db_path and db_path != ":memory:":
        p = Path(db_path)
        out["path"] = str(p)
        out["size_bytes"] = sum(f.stat().st_size for f in (p, Path(str(p) + "-wal")) if f.exists())

    mcols = _columns(conn, "matches") if "matches" in counts else set()
    pcols = _columns(conn, "players") if "players" in counts else set()
    mpcols = _columns(conn, "match_players") if "match_players" in counts else set()
    # 최근 판 (진행 중인 판 포함)
    matches = []
    if mcols:
        mode = "m.mode" if "mode" in mcols else "'duel'"
        ranked = "m.ranked" if "ranked" in mcols else "1"
        rows = conn.execute(
            f"""SELECT m.id, {mode}, {ranked}, m.level_id, m.started_at, m.ended_at, m.end_reason,
                       w.nickname FROM matches m LEFT JOIN players w ON w.id = m.winner_id
                ORDER BY m.id DESC LIMIT ?""", (DEBUG_RECENT_MATCHES,)).fetchall()
        extra = [c for c in ("team", "place", "xp_gain", "mu_before", "mu_after") if c in mpcols]
        for mid, mode_v, ranked_v, level_id, started, ended, reason, winner in rows:
            players = []
            for r in conn.execute(
                    f"""SELECT p.nickname, mp.slot, mp.final_hp{''.join(', mp.' + c for c in extra)}
                        FROM match_players mp JOIN players p ON p.id = mp.player_id
                        WHERE mp.match_id = ? ORDER BY mp.slot""", (mid,)):
                d = {"nickname": r[0], "slot": r[1], "final_hp": r[2]}
                d.update(zip(extra, r[3:]))
                players.append(d)
            shots = conn.execute("SELECT COUNT(*), COALESCE(SUM(accepted = 0), 0) FROM shots WHERE match_id = ?",
                                 (mid,)).fetchone()
            matches.append({"id": mid, "mode": mode_v, "ranked": bool(ranked_v), "level_id": level_id,
                            "started_at": started, "ended_at": ended, "end_reason": reason, "winner": winner,
                            "players": players, "shots": shots[0], "rejected": shots[1]})
    out["recent_matches"] = matches
    # 플레이어: MMR(mu)이 있으면 그 순, 없으면 경험치 순
    players = []
    if pcols:
        order = "p.mu DESC" if "mu" in pcols else ("p.xp DESC" if "xp" in pcols else "p.id")
        sel = ", ".join(f"p.{c}" if c in pcols else "NULL" for c in ("xp", "mu", "sigma"))
        acct = "p.password_hash IS NOT NULL" if "password_hash" in pcols else "0"
        rows = conn.execute(
            f"""SELECT p.id, p.nickname, {sel}, {acct}, p.created_at,
                       (SELECT COUNT(*) FROM match_players mp WHERE mp.player_id = p.id)
                FROM players p ORDER BY {order} LIMIT ?""", (DEBUG_TOP_PLAYERS,)).fetchall()
        for pid, nick, xp, mu, sigma, has_acct, created, n in rows:
            players.append({"id": pid, "nickname": nick, "xp": xp,
                            "level": progression.level_for_xp(xp or 0),
                            "mmr": round(mu) if mu is not None else None,
                            "sigma": round(sigma, 1) if sigma is not None else None,
                            "account": bool(has_acct), "created_at": created, "matches": n})
    out["players"] = players
    # 이벤트 로그: 종류별 수와 최근 1시간 경고·오류 수
    if "event_log" in counts:
        out["log_kinds"] = [{"kind": k, "count": n} for k, n in conn.execute(
            "SELECT kind, COUNT(*) FROM event_log GROUP BY kind ORDER BY COUNT(*) DESC, kind LIMIT 30")]
        out["log_levels"] = dict(conn.execute("SELECT level, COUNT(*) FROM event_log GROUP BY level"))
        last = conn.execute("SELECT MAX(id), MAX(at) FROM event_log").fetchone()
        out["last_log"] = {"id": last[0], "at": last[1]}
    return out


def _store_debug_summary(conn: sqlite3.Connection, store: "Store | None") -> dict[str, Any]:
    """debug_summary에 Store 쪽 상태(큐 길이, 실패 수)를 더한다."""
    out = debug_summary(conn, store.path if store is not None else None)
    if store is not None:
        out["store"] = {"queue": store._queue.qsize(), "failed_writes": store.failed_writes,
                        "dropped_logs": store.dropped_logs}
    return out


def _stats(conn: sqlite3.Connection, player_id: int) -> tuple[tuple[MatchSummary, ...], tuple[FuncCount, ...]]:
    return _recent_matches(conn, player_id, 10), _top_funcs(conn, player_id, 5)


def _backup(conn: sqlite3.Connection, dest: str) -> str:
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(dest)
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


# ---------------------------------------------------------------------------
# 친구 (19 친구와 초대, S-071)
# ---------------------------------------------------------------------------

SEARCH_MAX = 20          # 검색 결과 최대 인원 (메시지 한 줄 16 KB 안에 넉넉히 들어감)
SEARCH_QUERY_MAX = 16    # 검색어 최대 길이 (닉네임 최대 길이와 같다)
FRIEND_MAX = 50          # 친구와 보낸 요청을 합친 최대 수 (목록 메시지 크기와 화면 길이를 생각한 값)


def _account_id(conn: sqlite3.Connection, nickname: str) -> int | None:
    """가입한 계정(비밀번호 있음)의 id. 손님 닉네임이나 없는 닉네임이면 None."""
    row = conn.execute("SELECT id FROM players WHERE nickname = ? AND password_hash IS NOT NULL",
                       (nickname,)).fetchone()
    return row[0] if row else None


def _relations(conn: sqlite3.Connection, me_id: int) -> dict[int, str]:
    """me_id 입장의 관계 {상대 id: 'friend' | 'sent' | 'received'}."""
    out: dict[int, str] = {}
    for a, b, status in conn.execute(
            "SELECT player_id, friend_id, status FROM friends WHERE player_id = ?1 OR friend_id = ?1", (me_id,)):
        other = b if a == me_id else a
        if status == "accepted":
            out[other] = "friend"
        else:
            out[other] = "sent" if a == me_id else "received"
    return out


def _social_row(conn: sqlite3.Connection, pid: int, nickname: str, xp: int, intro: str, color: int,
                relation: str) -> SocialPlayer:
    mu, _ = _player_rating(conn, pid)
    return SocialPlayer(nickname, progression.level_for_xp(xp), round(mu), int(color or 0), intro or "", relation)


def _like_pattern(query: str) -> str:
    """LIKE의 특수 문자(%, _)를 글자 그대로 찾도록 \\로 감싼다 (닉네임에 _가 들어갈 수 있다)."""
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_players(conn: sqlite3.Connection, me: str, query: str, limit: int = SEARCH_MAX) -> tuple[SocialPlayer, ...]:
    query = (query or "").strip()[:SEARCH_QUERY_MAX]
    if not query:
        return ()
    limit = max(1, min(SEARCH_MAX, int(limit)))
    esc = _like_pattern(query)
    # 같은 닉네임 → 앞부분이 같은 닉네임 → 가나다순. SQLite의 LIKE는 ASCII 대소문자를 구분하지 않는다
    rows = conn.execute(
        """SELECT id, nickname, xp, intro, color FROM players
           WHERE password_hash IS NOT NULL AND nickname LIKE ?1 ESCAPE '\\'
           ORDER BY (lower(nickname) = lower(?2)) DESC, (nickname LIKE ?3 ESCAPE '\\') DESC, lower(nickname)
           LIMIT ?4""",
        ("%" + esc + "%", query, esc + "%", limit)).fetchall()
    me_id = _account_id(conn, me)
    rel = _relations(conn, me_id) if me_id is not None else {}
    return tuple(_social_row(conn, pid, nick, xp, intro, color, "me" if pid == me_id else rel.get(pid, ""))
                 for pid, nick, xp, intro, color in rows)


def _friend_list(conn: sqlite3.Connection, me: str) -> tuple[SocialPlayer, ...]:
    me_id = _account_id(conn, me)
    if me_id is None:
        return ()
    rel = _relations(conn, me_id)
    if not rel:
        return ()
    marks = ",".join("?" * len(rel))
    rows = conn.execute(f"SELECT id, nickname, xp, intro, color FROM players WHERE id IN ({marks})",
                        tuple(rel)).fetchall()
    order = {"received": 0, "friend": 1, "sent": 2}   # 받은 요청을 맨 위에 (답해야 하므로)
    out = [_social_row(conn, pid, nick, xp, intro, color, rel[pid]) for pid, nick, xp, intro, color in rows]
    out.sort(key=lambda p: (order[p.relation], p.nickname.lower()))
    return tuple(out)


def _friend_request(conn: sqlite3.Connection, me: str, other: str) -> str:
    me_id = _account_id(conn, me)
    if me_id is None:
        raise AccountError("bad_session", "로그인한 계정만 친구를 추가할 수 있습니다")
    other_id = _account_id(conn, other)
    if other_id is None:
        raise AccountError("no_player", "가입한 계정이 아닙니다")
    if other_id == me_id:
        raise AccountError("self", "나 자신은 친구로 추가할 수 없습니다")
    with _Tx(conn):
        rel = _relations(conn, me_id).get(other_id, "")
        if rel == "friend":
            raise AccountError("already", "이미 친구입니다")
        if rel == "sent":
            raise AccountError("already", "이미 친구 요청을 보냈습니다")
        if rel == "received":
            # 상대가 먼저 보낸 요청이 있다: 새 줄을 만들지 않고 그 요청을 받아들인다
            conn.execute("UPDATE friends SET status = 'accepted', accepted_at = ? WHERE player_id = ? AND friend_id = ?",
                         (_now(), other_id, me_id))
            return "accepted"
        mine = conn.execute("SELECT COUNT(*) FROM friends WHERE player_id = ?1 OR (friend_id = ?1 AND status = 'accepted')",
                            (me_id,)).fetchone()[0]
        if mine >= FRIEND_MAX:
            raise AccountError("limit", f"친구와 보낸 요청은 {FRIEND_MAX}명까지입니다")
        conn.execute("INSERT INTO friends (player_id, friend_id, status, created_at) VALUES (?, ?, 'pending', ?)",
                     (me_id, other_id, _now()))
        return "sent"


def _friend_reply(conn: sqlite3.Connection, me: str, other: str, accept: bool) -> str:
    me_id, other_id = _account_id(conn, me), _account_id(conn, other)
    if me_id is None or other_id is None:
        raise AccountError("no_request", "받은 친구 요청이 없습니다")
    with _Tx(conn):
        row = conn.execute("SELECT 1 FROM friends WHERE player_id = ? AND friend_id = ? AND status = 'pending'",
                           (other_id, me_id)).fetchone()
        if row is None:
            raise AccountError("no_request", "받은 친구 요청이 없습니다")
        if accept:
            conn.execute("UPDATE friends SET status = 'accepted', accepted_at = ? WHERE player_id = ? AND friend_id = ?",
                         (_now(), other_id, me_id))
            return "accepted"
        conn.execute("DELETE FROM friends WHERE player_id = ? AND friend_id = ?", (other_id, me_id))
        return "declined"


def _friend_remove(conn: sqlite3.Connection, me: str, other: str) -> bool:
    me_id, other_id = _account_id(conn, me), _account_id(conn, other)
    if me_id is None or other_id is None:
        return False
    with _Tx(conn):
        # 친구 사이면 어느 쪽 줄이든 지우고, 요청 중이면 내가 보낸 요청만 지운다 (받은 요청은 friend_reply로 거절)
        cur = conn.execute("""DELETE FROM friends WHERE (player_id = ?1 AND friend_id = ?2)
                              OR (player_id = ?2 AND friend_id = ?1 AND status = 'accepted')""", (me_id, other_id))
        return cur.rowcount > 0


# Store.call로 부를 수 있는 (값을 돌려주는) 메서드
_ASYNC_METHODS: dict[str, Callable[..., Any]] = {
    "upsert_player": _upsert_player,
    "verify_token": _verify_token,
    "start_match": lambda conn, seed, level, players, ver: _start_match(conn, seed, level, list(players), ver),
    "progress": _progress,
    "player_xp": _player_xp,
    "match_rewards": _match_rewards,
    "grant_xp": _grant_xp,
    "signup": _signup,
    "login": _login,
    "session_status": _session_status,
    "update_profile": _update_profile,
    "set_xp": _set_xp,
    "dev_set_level": _dev_set_level,
    "dev_check": _dev_check,
    "dev_players": _dev_players,
    "dev_player_set": _dev_player_set,
    "role": _role,
    "search_players": _search_players,
    "friend_list": _friend_list,
    "friend_request": _friend_request,
    "friend_reply": _friend_reply,
    "friend_remove": _friend_remove,
    "set_dev": _set_dev,
    "history": lambda conn, nick, limit=20: _history(conn, nick, limit),
    "profile_progress": _profile_progress,
    "recent_matches": lambda conn, pid, limit=10: _recent_matches(conn, pid, limit),
    "top_funcs": lambda conn, pid=None, limit=5: _top_funcs(conn, pid, limit),
    "stats": _stats,
    "query_events": lambda conn, limit=200, **f: _query_events(conn, f, limit),
    "backup": _backup,
    "debug_summary": lambda conn, store=None: _store_debug_summary(conn, store),
}
