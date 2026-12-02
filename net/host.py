"""호스트 권위 서버 (07 네트워크). 담당: 에이전트 E.

asyncio TCP 서버. 접속, 턴과 제한 시간, Command 검증과 rules.apply, Event 방송, 재접속.
화면이 없고 core/와 sympy만 쓴다 (EC2에서 실행).

흐름:
1. 클라이언트가 접속해 hello를 보내면 자리(Slot)를 주고 welcome {player_id, token}을 보낸다.
   자리는 먼저 매칭 대기열에 들어가고, 대기 중에는 queue 안내를 받는다.
2. 레벨이 비슷한 사람이 판 인원(기본 2명)만큼 모이면 방(Room)을 만들고 rules.new_match로 판을 연다
   (07 · 레벨 매칭, core/progression.pick_group). 판 레벨은 참가자 중 가장 낮은 레벨이다.
3. 모두 ready를 보내면 rules가 match_start, turn을 낸다. 이후 Command는 rules.apply로 처리한다.
4. 0.05초마다 방마다 rules.advance_time을 불러 턴 제한 시간과 비행 대기를 처리한다.
5. match_over가 나오면 DB에 남기고 경험치(reward)를 알린 뒤, 잠깐 기다렸다가 그 방의 연결을 닫는다.
   --keep이 아니면 판 하나로 호스트가 끝나고, --keep이면 방 여러 개를 동시에 돌리며 계속 받는다.

부정 방지 (07 · 연결 끊김과 부정 방지):
- Command의 player_id는 믿지 않고 접속별 id로 덮어쓴다 (S-001).
- 발사는 수식 문자열만 받고 rules가 다시 컴파일, 비용 계산, 시뮬레이션을 한다.
- drive는 초당 30개까지만 받는다 (dt 0.1초 상한은 rules가 검사).

DB(에이전트 F의 Store)는 선택이다. 모든 Store 호출은 _db()로 감싸서, DB가 실패해도
게임은 계속된다. Store 쓰기는 Store 안의 전용 스레드가 처리한다 (10 데이터베이스).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import secrets
import subprocess
import time
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from core import levels, match_settings, matchmaking, progression, rating, rules
from core.match_settings import MatchSettings
from core.protocol import (
    Account,
    CLIENT_TYPES,
    Command,
    DebugData,
    DebugRequest,
    DevPlayerList,
    DevPlayerSet,
    DevPlayersRequest,
    DevSetLevel,
    Drive,
    ErrorMsg,
    Event,
    Fire,
    FuncCount,
    Hello,
    History,
    HistoryRequest,
    Leave,
    LevelProgress,
    Login,
    MatchOver,
    MatchStart,
    MatchSummary,
    Message,
    Ping,
    Pong,
    Profile,
    ProfileUpdate,
    ProtocolError,
    QueueStatus,
    Ready,
    Reward,
    RoomInfo,
    RoomMode,
    RoomReady,
    RoomSettings,
    RoomStart,
    ModuleState,
    ItemsUpdate,
    ShotFired,
    ShotRejected,
    Signup,
    SocialLogin,
    Stats,
    StatsRequest,
    Turn,
    Welcome,
)
from core.rules import GameState
from net import limits
from net.framing import STREAM_LIMIT, read_message, set_nodelay, write_message
from net.limits import PeerLimits, TokenBucket, peer_ip
from net.social import SOCIAL_TYPES, SocialHub

log = logging.getLogger("tank.host")

# 수치 (07 네트워크)
TICK_INTERVAL = 0.05        # advance_time 주기 (초), 20 Hz
RECONNECT_WINDOW = 10.0     # 끊긴 플레이어가 돌아올 수 있는 시간 (초). 60초는 상대가 너무 오래 기다려 10초로 (S-069)
LONG_DROP = 5.0             # 이 시간 넘게 끊겼다 돌아오면 "긴 끊김" 한 번으로 센다 (초, S-069)
MAX_LONG_DROPS = 3          # 한 판에서 긴 끊김이 이만큼 쌓이면 다음 끊김은 기다리지 않고 바로 격파 (S-069)
HELLO_TIMEOUT = 10.0        # 접속 후 hello를 기다리는 시간 (초)
DRIVE_RATE_LIMIT = 30       # drive 초당 최대 개수
MAX_BAD_MESSAGES = 20       # 형식이 틀린 메시지를 이만큼 보내면 연결을 끊는다
LINGER_AFTER_OVER = 3.0     # match_over 뒤 연결을 닫기 전 기다리는 시간 (초)
MAX_PROBE_PINGS = 100       # hello 전에 답해 주는 ping 수 (지연 측정 전용 접속)
NAME_MIN, NAME_MAX = 2, 16  # 닉네임 길이 (10 데이터베이스 · players)
MAX_WAITING = 32            # --keep 호스트의 매칭 대기열 최대 인원 (시연 30명이 한꺼번에 줄 서도 받게, 16 → 32)
ACCOUNT_TYPES = (Signup, Login, ProfileUpdate, DevSetLevel)   # hello 없이도 받는 계정 요청 (S-030, S-061)
DEV_PLAYER_TYPES = (DevPlayersRequest, DevPlayerSet)           # 개발자 모드 플레이어 조회·조정 (S-067)
MAX_ROOMS = 16              # 동시에 돌리는 방(판) 최대 개수. 30명이 모두 1대1이어도 다 들어가게 (부하 테스트 뒤 8 → 16)
MATCH_INTERVAL = 1.0        # 대기열이 그대로일 때 매칭 알고리즘을 다시 돌리는 주기 (초, codeground와 같음)
MAX_LOBBIES = 16            # 동시에 열어 둘 수 있는 커스텀 방 수
ROOM_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 헷갈리는 0, O, 1, I 제외
ROOM_CODE_LEN = 4


def code_version() -> str:
    """git 커밋 앞 7자리. git이 없거나 저장소가 아니면 'unknown'.

    exe로 켰으면 git을 부르지 않고 빌드할 때 묶어 둔 build_version.txt를 읽는다
    (exe 옆에는 저장소가 없고, 창 모드 exe에서 git을 부르면 콘솔 창이 잠깐 뜨기 때문, tools/build_exe.py).
    """
    from apppaths import FROZEN, RES_ROOT
    if FROZEN:
        try:
            return (RES_ROOT / "build_version.txt").read_text(encoding="utf-8").strip() or "unknown"
        except OSError:
            return "unknown"
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True, timeout=2,
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class NullStore:
    """DB를 쓰지 않을 때 (또는 F의 Store가 준비되기 전) 쓰는 가짜 저장소. 아무것도 하지 않는다."""

    def upsert_player(self, nickname: str, token: str) -> int | None:
        return None

    def progress(self, player_id: int) -> list[tuple[int, int, int]]:
        return []

    def player_xp(self, player_id: int) -> int:
        return 0

    def match_rewards(self, match_id: int) -> list[tuple[int, int, int, int]]:
        return []

    def start_match(self, *args: Any, **kwargs: Any) -> int | None:
        return None

    def player_rating(self, player_id: int) -> tuple[float, float]:
        return rating.MU0, rating.SIGMA0

    def match_ratings(self, match_id: int) -> list[tuple]:
        return []

    def record_shot(self, *args: Any, **kwargs: Any) -> None:
        return None

    def end_match(self, *args: Any, **kwargs: Any) -> None:
        return None

    def log_event(self, *args: Any, **kwargs: Any) -> None:
        return None


# ---------------------------------------------------------------------------
# 접속과 자리
# ---------------------------------------------------------------------------


class Conn:
    """TCP 연결 하나. 보내기는 전용 큐 + 쓰기 태스크 하나로 순서를 보장한다."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 clock: Callable[[], float] = time.monotonic):
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if isinstance(peer, tuple) else str(peer)
        self.ip = peer_ip(peer)                    # IP별 상한용 (net/limits.py, S-057)
        # 과부하 방지 (S-057): 연결당 메시지 속도 상한과, 상한에 걸려 버린 메시지 수
        self.msg_bucket = TokenBucket(limits.MSG_RATE, limits.MSG_BURST, clock)
        self.rate_drops = 0
        self.last_rate_error = -1e9                # 마지막으로 rate 오류를 보낸 시각
        self.clock = clock
        self.slot: Slot | None = None
        self.out: asyncio.Queue[Message | None] = asyncio.Queue()
        self.seq = 0                      # 보내는 메시지 번호 (봉투 seq)
        self.closed = False
        self.bad_messages = 0
        self.drive_times: deque[float] = deque()   # 최근 1초 안의 drive 도착 시각
        self.last_error: str | None = None         # 마지막으로 보낸 error 코드 (hello 거절 로그용)
        # 디버그 창용 통계 (net/debug.py가 읽기만 한다)
        self.opened_at = time.monotonic()
        self.last_recv: float | None = None        # 마지막으로 메시지를 받은 시각 (monotonic)
        self.msgs_in = 0
        self.msgs_out = 0
        self.counters: "NetCounters | None" = None # 호스트 전체 합계 (Host가 붙인다)
        self.social_name: str | None = None        # 친구 연결이면 그 닉네임 (S-071, net/social.py)
        self.writer_task = asyncio.get_running_loop().create_task(self._write_loop())

    def send(self, msg: Message) -> None:
        """보낼 메시지를 큐에 넣는다. 닫힌 연결이면 버린다."""
        if isinstance(msg, ErrorMsg):
            self.last_error = msg.code
        if self.closed:
            return
        if self.out.qsize() >= limits.MAX_OUT_QUEUE:
            # 상대가 받지 않아 보낼 것이 끝없이 쌓인다: 메모리를 지키려고 연결을 끊는다 (S-057)
            log.info("보낼 메시지가 %d개 쌓여 연결을 끊습니다: %s", limits.MAX_OUT_QUEUE, self.peer)
            self.abort()
            return
        self.out.put_nowait(msg)

    def abort(self) -> None:
        """쌓인 메시지를 보내지 않고 바로 끊는다 (받지 않는 연결, S-057)."""
        self.closed = True
        try:
            self.writer.close()
        except Exception:  # 이미 닫힌 소켓
            pass
        self.writer_task.cancel()

    def over_rate(self) -> bool:
        """메시지 하나를 받을 때 부른다. 연결당 속도 상한을 넘었으면 True (그 메시지는 버린다, S-057).

        넘을 때마다 rate 오류를 보내면 오류가 답장 폭탄이 되므로 RATE_ERROR_INTERVAL에 한 번만 보낸다.
        """
        if self.msg_bucket.take():
            return False
        self.rate_drops += 1
        now = self.clock()
        if now - self.last_rate_error >= limits.RATE_ERROR_INTERVAL:
            self.last_rate_error = now
            self.send(ErrorMsg("rate", "메시지를 너무 빨리 보냅니다"))
        return True

    async def _write_loop(self) -> None:
        """큐에서 꺼내 한 줄씩 쓴다. None을 받으면 남은 것을 보낸 뒤 연결을 닫는다."""
        try:
            while True:
                msg = await self.out.get()
                if msg is None:
                    break
                self.seq += 1
                await write_message(self.writer, msg, self.seq)
                self.msgs_out += 1
                if self.counters is not None:
                    self.counters.msgs_out += 1
        except (ConnectionError, ProtocolError) as exc:
            log.info("보내기 실패 %s: %s", self.peer, exc)
        finally:
            self.closed = True
            try:
                self.writer.close()
            except Exception:  # 이미 닫힌 소켓
                pass

    def close(self) -> None:
        """남은 메시지를 보낸 뒤 연결을 닫는다."""
        if not self.closed:
            self.out.put_nowait(None)
            self.closed = True

    def received(self) -> None:
        """메시지 하나를 받았다 (디버그 창 통계)."""
        self.last_recv = time.monotonic()
        self.msgs_in += 1
        if self.counters is not None:
            self.counters.msgs_in += 1


class NetCounters:
    """호스트 전체 네트워크 합계와 게임 루프 지연 (디버그 창용). 게임 루프에서만 고친다."""

    def __init__(self) -> None:
        self.started_at = time.monotonic()
        self.msgs_in = 0
        self.msgs_out = 0
        self.connections_total = 0
        # (시각, 받은 수, 보낸 수) 1초 간격 표본. 초당 메시지 수를 계산한다 (최근 10개)
        self.samples: deque[tuple[float, int, int]] = deque(maxlen=10)
        # (시각, 지연 초) tick 지연 표본. 최근 10초의 최대 지연을 보여 준다
        self.lags: deque[tuple[float, float]] = deque(maxlen=400)

    def sample(self, now: float) -> None:
        """1초에 한 번 합계를 표본으로 남긴다 (tick에서 부름)."""
        if not self.samples or now - self.samples[-1][0] >= 1.0:
            self.samples.append((now, self.msgs_in, self.msgs_out))

    def rates(self) -> tuple[float, float]:
        """최근 표본 사이의 초당 (받은, 보낸) 메시지 수. 표본이 모자라면 0."""
        if len(self.samples) < 2:
            return 0.0, 0.0
        (t0, i0, o0), (t1, i1, o1) = self.samples[0], self.samples[-1]
        dt = max(t1 - t0, 1e-6)
        return (i1 - i0) / dt, (o1 - o0) / dt


@dataclass
class Slot:
    """플레이어 자리 하나.

    대기열에 있을 때 id는 대기 순번이고, 방(Room)에 들어가면 그 판의 탱크 id가 된다.
    """

    id: int
    name: str
    token: str                            # 재접속 토큰 (원문은 호스트 메모리에만)
    conn: Conn | None = None
    db_id: Any = None                     # Store가 준 player id (DB 없으면 None)
    pending_ready: bool = False           # 판이 만들어지기 전에 받은 ready
    disconnected_at: float | None = None  # 끊긴 시각 (monotonic)
    xp: int = 0                           # 누적 경험치 (DB 없으면 0)
    level: int = 1                        # xp로 계산한 레벨
    queued_at: float = 0.0                # 대기열에 들어온 시각 (monotonic)
    room: "Room | None" = None            # 들어간 방. 대기 중이면 None
    last_queue_info: tuple | None = None  # 마지막으로 보낸 queue 안내 (같은 내용을 반복해 보내지 않게)
    mode: str = "duel"                    # 기다리는 모드 'duel', 'ffa', 'team' (S-034)
    same_level: bool = False              # 같은 레벨하고만 매칭 (S-059)
    mu: float = rating.MU0                # MMR (TrueSkill mu, DB 없으면 기본값)
    sigma: float = rating.SIGMA0          # MMR 불확실도
    lobby: "Lobby | None" = None          # 들어간 커스텀 방 (판이 시작되기 전)
    party: str = ""                       # 파티 매칭표 (S-071). 같은 값의 사람은 같은 팀으로 묶는다
    long_drops: int = 0                   # 이 판에서 LONG_DROP초 넘게 끊겼다가 돌아온 횟수 (S-069)
    left: bool = False                    # 스스로 나갔거나 같은 닉네임이 새로 들어와 버린 자리 (B-024).
                                          # 판 결과에는 남지만 재접속할 수 없고 닉네임을 차지하지 않는다


class Room:
    """판 하나. slots의 순서가 탱크 id다.

    호스트는 방을 여러 개 동시에 돌릴 수 있다 (--keep일 때). 방마다 GameState와 DB 판 id가 따로 있다.
    """

    def __init__(self, slots: list[Slot], level_id: int, mode: str = "duel", teams: tuple[int, ...] = (),
                 ranked: bool = True, friendly_fire: bool = True, code: str | None = None,
                 settings: MatchSettings = match_settings.DEFAULT):
        self.slots = slots
        self.level_id = level_id
        self.mode = mode                      # 'duel', 'ffa', 'team'
        self.teams = teams                    # 자리별 팀 번호 (개인전은 빈 값)
        self.ranked = ranked                  # False면 커스텀 방 (MMR, 경험치 없음)
        self.friendly_fire = friendly_fire
        self.code = code                      # 커스텀 방 코드 (공개 매칭은 None)
        self.settings = settings              # 판 설정 (커스텀 방에서 방장이 고른 것, S-068)
        self.state: GameState | None = None
        self.match_id: Any = None             # Store가 준 판 id
        self.over_at: float | None = None     # match_over를 보낸 시각
        self.leavers: set[int] = set()        # 재접속 시간이 지나 격파 처리된 자리 id
        self.places: tuple[int, ...] = ()     # 판이 끝난 뒤 탱크별 순위


class Lobby:
    """커스텀 방의 대기실 (S-034). 코드를 아는 사람만 들어온다.

    정원이 차고 방장을 뺀 모두가 준비 완료(room_ready)를 누른 뒤 방장이 게임 시작(room_start)을 누르면
    판(Room)이 된다 (S-068, S-076). 그 전까지 방장은 판 설정(턴 시간, 레벨, 비용 한도, 연료, 체력)과
    대전 모드를 바꿀 수 있고, 바뀌면 모두의 준비가 풀린다. 방장은 준비 완료를 누르지 않는다.

    slots의 순서가 들어온 순서이자 판의 자리 순서다. 팀전이면 1, 3번째가 A팀, 2, 4번째가 B팀.
    """

    def __init__(self, code: str, mode: str, friendly_fire: bool,
                 settings: MatchSettings = match_settings.DEFAULT, fixed_level: int | None = None):
        self.code = code
        self.mode = mode
        self.friendly_fire = friendly_fire
        self.slots: list[Slot] = []
        self.settings = settings          # 방장이 고른 판 설정
        self.ready: set[str] = set()      # 준비 완료를 누른 닉네임 (호스트 안에서 닉네임은 겹치지 않는다)
        self.fixed_level = fixed_level    # 호스트가 --level로 레벨을 고정했으면 그 값 (자동 레벨 대신)

    @property
    def capacity(self) -> int:
        return matchmaking.MODES[self.mode].players

    @property
    def max_level(self) -> int:
        """고를 수 있는 가장 높은 레벨 = 참가자 중 가장 낮은 레벨 (모두가 연 레벨까지만, B-018과 같은 원칙)."""
        if self.fixed_level is not None:
            return levels.MAX_LEVEL
        return progression.match_level(s.level for s in self.slots)

    @property
    def auto_level(self) -> int:
        """설정 레벨이 '자동'일 때의 판 레벨: 공개 매칭과 같은 규칙 (가장 낮은 참가자 레벨)."""
        if self.fixed_level is not None:
            return self.fixed_level
        return progression.match_level(s.level for s in self.slots)

    def level_id(self) -> int:
        """판을 열 때 쓸 레벨."""
        return match_settings.resolve_level(self.settings, self.auto_level)

    def all_ready(self) -> bool:
        """정원이 다 찼고 방장을 뺀 모두가 준비 완료인지 (방장이 게임 시작을 누를 수 있는지, S-076)."""
        return len(self.slots) >= self.capacity and all(s.name in self.ready for s in self.slots[1:])

    def info(self) -> RoomInfo:
        """방 안내 메시지. 방장은 가장 먼저 들어와 남아 있는 사람."""
        owner = self.slots[0].name if self.slots else ""
        return RoomInfo(self.code, self.mode, tuple(s.name for s in self.slots), self.capacity, owner,
                        self.friendly_fire, tuple(s.name in self.ready for s in self.slots), self.settings,
                        self.auto_level, self.max_level)


# ---------------------------------------------------------------------------
# 호스트
# ---------------------------------------------------------------------------


class Host:
    """대기열과 방(판)을 관리하는 호스트.

    - 접속한 사람은 먼저 대기열에 들어간다. 매칭 규칙(core/progression.pick_group)에 맞는
      players명이 모이면 방을 만들어 판을 시작한다.
    - level_id를 주면 모든 판을 그 레벨로 하고 레벨 차이를 보지 않는다 (먼저 온 순서로 묶음, 시험용).
      None이면 레벨이 비슷한 사람끼리 묶고 판 레벨은 가장 낮은 참가자 레벨이다.
    - keep이 아니면 판 하나만 하고 끝난다 (예전 동작). keep이면 방을 여러 개 동시에 돌리고 계속 받는다.

    테스트에서는 port=0으로 띄우고 self.port로 실제 포트를 읽는다.
    시간 상수(reconnect_window 등)는 테스트에서 줄일 수 있게 인스턴스 속성으로 둔다.
    """

    def __init__(self, port: int = 7777, bind: str = "0.0.0.0", level_id: int | None = None,
                 seed: int | None = None, players: int = 2, store: Any = None,
                 keep: bool = False, clock: Callable[[], float] = time.monotonic, debug_key: str | None = None,
                 debug_port: int | None = None, debug_bind: str = "127.0.0.1", ssl: Any = None):
        if players < 2:
            raise ValueError("플레이어는 2명 이상이어야 합니다")
        # 예전 --players 값을 기본 모드로 바꾼다: 2명은 1대1, 4명은 4인 개인전 (S-034)
        default_mode = {2: "duel", 4: "ffa"}.get(players)
        if default_mode is None:
            raise ValueError("판 인원은 2명(1대1) 또는 4명(4인 개인전)만 됩니다")
        self.port = port
        self.bind = bind
        self.level_id = level_id              # 고정 레벨. None이면 레벨 매칭
        self.fixed_seed = seed
        self.default_mode = default_mode      # hello에 모드가 없을 때 쓰는 모드
        self.store = store if store is not None else NullStore()
        self.keep = keep
        self.clock = clock
        # 디버그 창 열쇠 (루프백 밖에 열 때만 필요). 개발자 모드와는 상관없다: 개발자 모드는 DB 역할로만 연다 (S-061)
        self.debug_key = debug_key or None
        self.version = code_version()
        # 테스트에서 줄일 수 있는 시간 값
        self.reconnect_window = RECONNECT_WINDOW
        self.long_drop = LONG_DROP
        self.max_long_drops = MAX_LONG_DROPS
        self.hello_timeout = HELLO_TIMEOUT
        self.linger = LINGER_AFTER_OVER

        self.queue: list[Slot] = []           # 공개 매칭 대기열 (모든 모드, 먼저 온 순서)
        self.rooms: list[Room] = []           # 진행 중인 방
        self.lobbies: dict[str, Lobby] = {}   # 커스텀 방 대기실 (코드 → 방)
        self._match_dirty = True              # 대기열이 바뀌어 매칭을 바로 다시 돌려야 하는지
        self._last_match_at = -1e9            # 마지막으로 매칭 알고리즘을 돌린 시각
        self.matches_played = 0
        self.done = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        # 디버그 창 (net/debug.py). debug_port가 None이면 열지 않는다
        self.net = NetCounters()
        self.conns: set[Conn] = set()         # 열려 있는 모든 연결 (hello 전 조회용 연결 포함)
        # 과부하 방지 (S-057, net/limits.py): 연결 수, IP별 무거운 요청 상한
        self.limits = PeerLimits(clock)
        self._account_sem: asyncio.Semaphore | None = None   # 계정 요청 동시 처리 수 (start에서 만든다)
        self.debug_port = debug_port
        self.debug_bind = debug_bind
        self.debug_server: Any = None
        self._debug_view: Any = None          # 디버깅 보기(debug_request)용, 소켓 없는 DebugServer (S-062)
        self.ssl = ssl                        # TLS 컨텍스트 (net/tls.server_context, S-056). None이면 평문
        self.social = SocialHub(self)         # 친구, 초대, 파티 (S-071, net/social.py)

    # 예전 단일 판 구조와 같은 이름으로 읽기 (테스트와 로그용) -------------------------
    @property
    def capacity(self) -> int:
        """기본 모드 한 판의 인원 (예전 이름)."""
        return matchmaking.MODES[self.default_mode].players

    @property
    def slots(self) -> list[Slot]:
        """대기열, 커스텀 방 대기실, 모든 방의 자리를 합친 목록."""
        return (list(self.queue) + [s for lobby in self.lobbies.values() for s in lobby.slots]
                + [s for room in self.rooms for s in room.slots])

    @property
    def state(self) -> GameState | None:
        """첫 번째 방의 상태. 방이 없으면 None."""
        return self.rooms[0].state if self.rooms else None

    @property
    def match_id(self) -> Any:
        """첫 번째 방의 DB 판 id."""
        return self.rooms[0].match_id if self.rooms else None

    # 시작과 종료 ---------------------------------------------------------------
    async def start(self) -> None:
        """서버 소켓을 열고 시간 처리 태스크를 시작한다."""
        self._account_sem = asyncio.Semaphore(limits.ACCOUNT_CONCURRENCY)
        self._server = await asyncio.start_server(
            self._on_connect, self.bind, self.port, limit=STREAM_LIMIT, ssl=self.ssl,
        )
        self.port = self._server.sockets[0].getsockname()[1]
        self._spawn(self._tick_loop())
        if self.debug_port is not None:
            from net.debug import DebugServer   # 디버그 창을 쓸 때만 불러온다
            self.debug_server = DebugServer(host=self, store=self.store, key=self.debug_key)
            await self.debug_server.start(self.debug_bind, self.debug_port)
            self.debug_port = self.debug_server.port
        level = f"레벨 {self.level_id} 고정" if self.level_id is not None else "레벨 매칭"
        log.info("호스트 시작: %s:%d, %s, 판당 %d명, 버전 %s, %s",
                 self.bind, self.port, level, self.capacity, self.version,
                 "TLS 암호화" if self.ssl is not None else "평문")

    async def serve(self) -> None:
        """start 후 판이 끝날 때까지 기다린다."""
        await self.start()
        try:
            await self.done.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        """서버와 모든 연결을 닫는다."""
        if self.debug_server is not None:
            await self.debug_server.stop()
        if self._server is not None:
            self._server.close()
        for slot in self.slots:
            if slot.conn is not None:
                slot.conn.close()
        for task in list(self._tasks):
            task.cancel()
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            except (asyncio.TimeoutError, Exception):
                pass
        self.done.set()

    def _spawn(self, coro) -> asyncio.Task:
        """태스크를 만들고 끝날 때 목록에서 빼도록 한다 (참조를 잃어 GC되지 않게)."""
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # DB ------------------------------------------------------------------------
    def _db(self, method: str, *args: Any) -> Any:
        """Store 메서드를 부른다. 없거나 실패하면 기록만 하고 None (게임은 계속)."""
        fn = getattr(self.store, method, None)
        if fn is None:
            return None
        try:
            return fn(*args)
        except NotImplementedError:
            return None  # F의 Store가 아직 stub
        except Exception:
            log.exception("DB 호출 실패: %s", method)
            return None

    def _log(self, kind: str, slot: "Slot | None" = None, conn: "Conn | None" = None,
             room: "Room | None" = None, **data: Any) -> None:
        """디버깅용 이벤트 로그 (DB event_log). 자리, 연결, 방에서 닉네임, 주소, 판 번호를 채운다.

        큐에 넣기만 하므로 게임 루프를 기다리게 하지 않고, 실패해도 게임은 계속된다.
        비밀번호, 세션, 토큰 원문은 넘기지 않는다 (Store도 이름으로 한 번 더 가린다).
        """
        fn = getattr(self.store, "log_event", None)
        if fn is None:
            return
        if conn is None and slot is not None:
            conn = slot.conn
        if room is None and slot is not None:
            room = slot.room
        try:
            fn(kind,
               player_id=slot.db_id if slot is not None else None,
               nickname=slot.name if slot is not None else data.pop("nickname", None),
               match_id=room.match_id if room is not None else data.pop("match_id", None),
               peer=conn.peer if conn is not None else None,
               **data)
        except Exception:
            log.exception("이벤트 로그 실패: %s", kind)

    def _log_hello(self, conn: "Conn", hello: Hello) -> None:
        """hello를 받아들인 뒤: 재접속이면 reconnect, 아니면 매칭 대기 시작(queue_join)."""
        slot = conn.slot
        if slot is None:
            return
        if hello.token:
            self._log("reconnect", slot=slot, conn=conn)
            return
        room = slot.room
        self._log("queue_join", slot=slot, conn=conn, version=hello.version, player_level=slot.level, xp=slot.xp,
                  logged_in=bool(hello.session), queue_size=len(self.queue), mode=slot.mode,
                  mmr=round(slot.mu), sigma=round(slot.sigma), same_level=slot.same_level, custom_code=slot.lobby.code if slot.lobby else None,
                  matched_now=room is not None)

    def _log_events(self, room: "Room", events: list[Event], sender: "Slot | None") -> None:
        """판 안의 기록: 턴, 발사 결과, 거부, 판 시작과 종료, 오류. drive, aim처럼 잦은 것은 남기지 않는다."""
        st = room.state
        for ev in events:
            if isinstance(ev, Turn):
                who = room.slots[ev.player] if 0 <= ev.player < len(room.slots) else None
                self._log("turn", slot=who, room=room, turn_no=ev.turn_no, tank=ev.player,
                          seconds=round(ev.deadline, 1), effects=list(ev.effects))
            elif isinstance(ev, ShotFired):
                shooter = room.slots[ev.shooter] if 0 <= ev.shooter < len(room.slots) else None
                self._log("shot_fired", slot=shooter, room=room, turn_no=st.turn_no if st else None,
                          shot=ev.shot, cost=ev.cost, yaw=ev.yaw, impact=ev.impact,
                          damages=[{"tank": d.id, "nickname": room.slots[d.id].name if d.id < len(room.slots) else None,
                                    "amount": d.amount, "hp": d.hp} for d in ev.damages],
                          armor=ev.armor)
                self._log_armor(room, shooter, ev, st.turn_no if st else None)
            elif isinstance(ev, ModuleState):
                # 부위 파손 상태 변화 (S-044): 맞아서 부서짐, 수리 키트, 응급 수리
                who = room.slots[ev.id] if 0 <= ev.id < len(room.slots) else None
                self._log("module_state", slot=who, room=room, turn_no=st.turn_no if st else None, tank=ev.id,
                          broken=list(ev.broken), changed=list(ev.changed), reason=ev.reason, kits=ev.kits)
            elif isinstance(ev, ShotRejected):
                self._log("shot_rejected", slot=sender, room=room, level="warn",
                          errors=[{"component": e.component, "code": e.code, "message": e.message}
                                  for e in ev.errors])
            elif isinstance(ev, MatchStart):
                self._log("match_start", room=room, seed=ev.seed, level_id=ev.level_id,
                          tanks=[{"id": t.id, "nickname": t.name, "hp": t.hp, "pos": t.pos} for t in ev.tanks],
                          teams=ev.teams, friendly_fire=ev.friendly_fire)
            elif isinstance(ev, MatchOver):
                self._log("match_over", room=room, winner=ev.winner,
                          winner_nickname=room.slots[ev.winner].name if ev.winner is not None else None,
                          detail=ev, final_hp={s.name: st.tanks[s.id].hp for s in room.slots} if st else None)
            elif isinstance(ev, ItemsUpdate):
                # 아이템 드롭 (15): 떨어짐과 주움만 남긴다 (공격력 증가 턴이 주는 것은 turn 기록으로 충분)
                if ev.dropped:
                    self._log("item_drop", room=room, turn_no=st.turn_no if st else None,
                              items=[{"id": it.id, "kind": it.kind, "pos": it.pos}
                                     for it in ev.items if it.id in ev.dropped])
                if ev.picked is not None:
                    who = room.slots[ev.picked.tank_id] if 0 <= ev.picked.tank_id < len(room.slots) else None
                    self._log("item_pickup", slot=who, room=room, turn_no=st.turn_no if st else None,
                              item=ev.picked.item_id, item_kind=ev.picked.kind, hp=ev.picked.hp,
                              boost=ev.picked.boost)
            elif isinstance(ev, ErrorMsg):
                self._log("game_error", slot=sender, room=room, level="warn", code=ev.code, message=ev.message)

    def _log_armor(self, room: "Room", shooter: "Slot | None", ev: ShotFired, turn_no: int | None) -> None:
        """장갑 판정 기록 (14 도탄과 부위 파손): ricochet, critical_hit, module_damage를 따로 남겨 걸러 보기 쉽게.
        궤적 보너스(16, 17)는 장갑 판정이 없는 레벨 1~2 직격에도 붙을 수 있어 따로 남긴다."""
        hit = ev.armor
        if ev.impact.tank_id is None:
            return
        tid = ev.impact.tank_id
        target = room.slots[tid].name if 0 <= tid < len(room.slots) else None
        amount = next((d.amount for d in ev.damages if d.id == tid), 0)
        if hit is not None:
            common = dict(slot=shooter, room=room, turn_no=turn_no, target=tid, target_nickname=target,
                          part=hit.part, face=hit.face, angle=hit.angle)
            if hit.ricochet:
                self._log("ricochet", amount=amount, **common)
                return
            if hit.crit:
                self._log("critical_hit", multiplier=hit.multiplier, amount=amount, **common)
            if hit.module and amount > 0:
                self._log("module_damage", module=hit.module, amount=amount, **common)
        else:
            common = dict(slot=shooter, room=room, turn_no=turn_no, target=tid, target_nickname=target)
        if ev.curve is not None and ev.curve.total > 0:
            # 궤적 보너스 (16 곡선 + 17 장애물): 꺾임, 옆 폭, 엄폐, 장애물 최근접 거리, 링 수를 남겨 수치 조정에 쓴다
            self._log("curve_bonus", bend=ev.curve.bend, width=ev.curve.width, hidden=ev.curve.hidden,
                      gap=ev.curve.gap, rings=ev.curve.rings, bonus=ev.curve.total, amount=amount, **common)

    # 접속 처리 -----------------------------------------------------------------
    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """새 연결: hello를 받아 자리를 주고, 끊길 때까지 메시지를 읽는다."""
        set_nodelay(writer)
        conn = Conn(reader, writer, self.clock)
        refused = self.limits.open(conn.ip)
        if refused is not None:
            # 연결 수 상한 (S-057): 이유만 알리고 바로 닫는다. 자리, 로그 DB는 건드리지 않는다
            log.info("연결 거절 %s: %s", conn.peer, refused)
            conn.send(ErrorMsg("rate", refused))
            conn.close()
            return
        conn.counters = self.net
        self.net.connections_total += 1
        self.conns.add(conn)
        self._tasks.add(conn.writer_task)
        conn.writer_task.add_done_callback(self._tasks.discard)
        log.info("접속: %s", conn.peer)
        self._log("connect", conn=conn)
        try:
            first = await self._wait_hello(conn)
            if first is None:
                return
            if isinstance(first, SocialLogin):
                # 친구 연결 (S-071): 자리 없이 친구, 초대, 파티 메시지만 오간다
                await self.social.session(conn, first)
                return
            if not isinstance(first, Hello):
                conn.send(ErrorMsg("bad_hello", "첫 메시지는 hello여야 합니다"))
                self._log("hello_rejected", conn=conn, level="warn", code="bad_hello", got=type(first).type)
                return
            if not self._accept_hello(conn, first):
                self._log("hello_rejected", conn=conn, level="warn", nickname=first.name.strip(),
                          code=conn.last_error, version=first.version, reconnect=bool(first.token))
                return
            self._log_hello(conn, first)
            await self._read_loop(conn)
        except ConnectionError:
            pass
        finally:
            slot = conn.slot
            room = slot.room if slot is not None else None
            phase = room.state.phase if room is not None and room.state is not None else (
                "queue" if slot is not None else "no_slot")
            self._log("disconnect", slot=slot, conn=conn, phase=phase)
            self._on_disconnect(conn)
            conn.close()
            self.conns.discard(conn)
            self.limits.close(conn.ip)

    async def _wait_hello(self, conn: Conn) -> Message | None:
        """첫 메시지를 기다린다. hello 전에 온 ping에는 pong, history_request에는 history로 답한다 (조회 전용 연결).

        자리를 차지하지 않고 왕복 지연만 재는 접속을 허용하기 위함이다. ping은 MAX_PROBE_PINGS개까지.
        시간 초과나 형식 오류면 오류를 보내고 None.
        """
        for _ in range(MAX_PROBE_PINGS + 1):
            try:
                _, msg = await asyncio.wait_for(read_message(conn.reader), self.hello_timeout)
                conn.received()
            except asyncio.TimeoutError:
                conn.send(ErrorMsg("timeout", "hello를 받지 못해 연결을 끊습니다"))
                return None
            except ProtocolError as exc:
                conn.send(ErrorMsg(exc.code, f"잘못된 메시지: {exc.message}"))
                return None
            if conn.over_rate():
                self.limits.rate_drops += 1
                if conn.rate_drops > limits.MAX_RATE_DROPS:
                    return None
                continue
            if isinstance(msg, HistoryRequest):
                # 메인 화면의 프로필, 대전 기록 조회: 자리를 차지하지 않고 답만 한다
                conn.send(self._history(msg, conn))
                continue
            if isinstance(msg, ACCOUNT_TYPES):
                # 회원가입, 로그인, 프로필 편집, 개발자 경험치 (S-030): 자리 없이 답만 한다
                conn.send(await self._account_async(msg, conn))
                continue
            if isinstance(msg, DEV_PLAYER_TYPES):
                # 개발자 모드 플레이어 조회·조정 (S-067): 개발자 확인 뒤 답만 하고 자리는 잡지 않는다
                conn.send(await self._dev_players_reply(msg, conn))
                continue
            if isinstance(msg, DebugRequest):
                # 게임의 디버깅 보기 창 (S-062): 개발자 확인 뒤 자료만 보내고 자리는 잡지 않는다
                for part in await self._debug_reply(msg, conn):
                    conn.send(part)
                continue
            if not isinstance(msg, Ping):
                return msg   # hello, 또는 친구 연결을 여는 social_login (S-071)
            conn.send(Pong(msg.client_time, self.clock()))
        conn.send(ErrorMsg("bad_hello", "hello 없이 ping이 너무 많습니다"))
        return None

    def _accept_hello(self, conn: Conn, hello: Hello) -> bool:
        """hello 처리. 새 자리(공개 대기열 또는 커스텀 방) 또는 재접속. 받아들이면 True."""
        if hello.token:
            slot = next((s for s in self.slots if s.token == hello.token and not s.left), None)
            if slot is None:
                conn.send(ErrorMsg("bad_token", "재접속 토큰이 맞지 않습니다"))
                return False
            self._reattach(slot, conn)
            return True

        name = hello.name.strip()
        if not NAME_MIN <= len(name) <= NAME_MAX:
            conn.send(ErrorMsg("bad_name", f"닉네임은 {NAME_MIN}~{NAME_MAX}자여야 합니다"))
            return False
        mode = hello.mode or self.default_mode
        if mode not in matchmaking.MODES:
            conn.send(ErrorMsg("bad_mode", f"알 수 없는 모드입니다: {mode}"))
            return False
        room_code = hello.room.strip().upper()
        if hello.party:
            # 파티 매칭 (S-071): 파티장이 시작한 매칭표가 맞아야 하고, 모드는 2대2 팀전으로 정해진다
            bad = self.social.party_for_hello(name, hello)
            if bad is not None:
                conn.send(ErrorMsg(*bad))
                return False
            mode = "team"
        if self.keep:
            full = len(self.queue) >= MAX_WAITING and not room_code
        else:
            # 한 판만 하는 호스트: 판이 만들어졌거나 대기 인원이 정원만큼 찼으면 받지 않는다
            waiting = len(self.queue) + sum(len(lb.slots) for lb in self.lobbies.values())
            full = bool(self.rooms) or self.matches_played > 0 or waiting >= matchmaking.MODES[mode].players
        if full:
            conn.send(ErrorMsg("full", "이미 판이 시작되었거나 자리가 없습니다"))
            return False
        # 같은 닉네임: 연결이 살아 있는 자리가 있으면 거절한다. 연결이 끊긴 자리(판 중 재접속 대기,
        # 판이 끝난 뒤 정리 대기)만 있으면 그 사람이 나갔다가 새로 매칭하는 것이므로 받는다 (B-024)
        same = [s for s in self.slots if s.name == name and not s.left]
        if any(s.conn is not None for s in same):
            conn.send(ErrorMsg("name_taken", "같은 닉네임이 이미 있습니다"))
            return False
        # 가입한 닉네임은 로그인 세션이 맞아야 한다 (S-030). 가입하지 않은 닉네임은 예전처럼 손님으로 받는다
        if self._db("session_status", name, hello.session) == "bad":
            conn.send(ErrorMsg("login_required", "가입한 닉네임입니다. 로그인한 뒤 접속해 주세요"))
            return False
        # 커스텀 방: 만들거나 코드로 들어간다 (S-034)
        lobby: Lobby | None = None
        if room_code == "NEW":
            if len(self.lobbies) >= MAX_LOBBIES:
                conn.send(ErrorMsg("full", "커스텀 방이 너무 많습니다. 잠시 뒤 다시 시도해 주세요"))
                return False
            lobby = Lobby(self._new_code(), mode, hello.friendly_fire, fixed_level=self.level_id)
            self.lobbies[lobby.code] = lobby
        elif room_code:
            lobby = self.lobbies.get(room_code)
            if lobby is None:
                conn.send(ErrorMsg("no_room", f"방 {room_code}이(가) 없습니다"))
                return False
            if len(lobby.slots) >= lobby.capacity:
                conn.send(ErrorMsg("room_full", "방이 가득 찼습니다"))
                return False

        # 새 자리로 들어가기로 했으니 예전 자리는 버린다: 판 중이면 바로 격파 처리 (상대가 곧바로 승리)
        for old in same:
            self._abandon(old, "rejoin")

        slot = Slot(id=0, name=name, token=secrets.token_hex(16), conn=conn, queued_at=self.clock(),
                    mode=lobby.mode if lobby is not None else mode, same_level=bool(hello.same_level),
                    party=hello.party if lobby is None else "")
        conn.slot = slot
        slot.db_id = self._db("upsert_player", name, slot.token)
        if slot.db_id is not None:
            xp = self._db("player_xp", slot.db_id)
            slot.xp = int(xp) if isinstance(xp, int) else 0
            mmr = self._db("player_rating", slot.db_id)
            if isinstance(mmr, tuple) and len(mmr) == 2:
                slot.mu, slot.sigma = float(mmr[0]), float(mmr[1])
        slot.level = progression.level_for_xp(slot.xp)

        if lobby is not None:
            slot.lobby = lobby
            slot.id = len(lobby.slots)
            lobby.slots.append(slot)
            conn.send(Welcome(slot.id, slot.token))
            self._send_profile(slot)
            log.info("커스텀 방 %s: '%s' 입장 (%d/%d)", lobby.code, name, len(lobby.slots), lobby.capacity)
            self._lobby_changed(lobby)
            return True

        slot.id = len(self.queue)
        self.queue.append(slot)
        conn.send(Welcome(slot.id, slot.token))
        self._send_profile(slot)
        log.info("입장: %s → %s 대기 '%s' 레벨 %d MMR %d (대기 %d명)", conn.peer, mode, name, slot.level,
                 round(slot.mu), len(self.queue))
        self._match_dirty = True
        self._try_match()
        self._send_queue_info()
        return True

    def _new_code(self) -> str:
        """겹치지 않는 커스텀 방 코드."""
        while True:
            code = "".join(secrets.choice(ROOM_CODE_CHARS) for _ in range(ROOM_CODE_LEN))
            if code not in self.lobbies and all(r.code != code for r in self.rooms):
                return code

    def _lobby_changed(self, lobby: Lobby) -> None:
        """커스텀 방 인원, 준비, 설정, 모드가 바뀌었다.

        비었으면 없애고, 아니면 모두에게 안내한다. 판은 저절로 열지 않고 방장이 게임 시작을 눌러야 연다 (S-076).
        """
        if not lobby.slots:
            self.lobbies.pop(lobby.code, None)
            log.info("커스텀 방 %s를 닫습니다 (빈 방)", lobby.code)
            return
        # 나간 사람의 준비 표시는 지운다. 방장은 준비 표시가 없다 (방장이 나가 새 방장이 되면 그 표시도 지움, S-076).
        # 낮은 레벨 사람이 들어오면 고른 레벨을 모두가 연 레벨로 낮춘다
        lobby.ready &= {s.name for s in lobby.slots[1:]}
        fixed = match_settings.clamp(lobby.settings, lobby.max_level)
        if fixed != lobby.settings:
            lobby.settings = fixed
            lobby.ready.clear()
        for i, s in enumerate(lobby.slots):
            if s.id != i:
                s.id = i
                if s.conn is not None:
                    s.conn.send(Welcome(s.id, s.token))
        info = lobby.info()
        for s in lobby.slots:
            if s.conn is not None:
                s.conn.send(info)

    def _start_lobby(self, lobby: Lobby) -> None:
        """방장이 게임 시작을 눌렀다: 대기실을 판(Room)으로 바꾼다 (S-076, 확인은 부르는 쪽에서)."""
        self.lobbies.pop(lobby.code, None)
        spec = matchmaking.MODES[lobby.mode]
        # 들어온 순서대로 팀을 번갈아 (A, B, A, B). 개인전은 팀 없음
        teams = tuple(i % spec.n_teams for i in range(spec.players)) if spec.team_size > 1 else ()
        group = list(lobby.slots)
        for s in group:
            s.lobby = None
        self._create_room(group, lobby.mode, teams, ranked=False, friendly_fire=lobby.friendly_fire,
                          code=lobby.code, settings=lobby.settings, level_id=lobby.level_id())

    def _room_message(self, slot: Slot, msg: RoomReady | RoomSettings | RoomMode | RoomStart) -> None:
        """커스텀 방 대기실의 준비 완료와 설정 바꾸기 (S-068), 모드 바꾸기 (S-076)."""
        lobby = slot.lobby
        if lobby is None or slot.conn is None:
            if slot.conn is not None:
                slot.conn.send(ErrorMsg("no_room", "커스텀 방 대기실에 있을 때만 할 수 있습니다"))
            return
        if isinstance(msg, RoomReady):
            if lobby.slots and lobby.slots[0] is slot:
                slot.conn.send(lobby.info())   # 방장은 준비 완료가 없다 (게임 시작을 누른다, S-076). 화면만 맞춘다
                return
            if msg.ready:
                lobby.ready.add(slot.name)
            else:
                lobby.ready.discard(slot.name)
            self._log("room_ready", slot=slot, code=lobby.code, ready=msg.ready)
            self._lobby_changed(lobby)
            return
        if not lobby.slots or lobby.slots[0] is not slot:
            slot.conn.send(ErrorMsg("not_owner", "방장만 판 설정을 바꿀 수 있습니다"))
            return
        if isinstance(msg, RoomMode):
            self._room_mode(slot, lobby, msg)
            return
        if isinstance(msg, RoomStart):
            # 게임 시작 (S-076): 정원이 차고 다른 모두가 준비 완료일 때만
            if not lobby.all_ready():
                slot.conn.send(ErrorMsg("not_ready", "모두 들어와 준비 완료를 눌러야 시작할 수 있습니다"))
                return
            if len(self.rooms) >= MAX_ROOMS:
                slot.conn.send(ErrorMsg("full", "진행 중인 판이 너무 많습니다. 잠시 뒤 다시 눌러 주세요"))
                return
            self._log("room_start", slot=slot, code=lobby.code, mode=lobby.mode)
            self._start_lobby(lobby)
            return
        new = match_settings.clamp(msg.settings, lobby.max_level)
        if new == lobby.settings:
            slot.conn.send(lobby.info())   # 고칠 것이 없어도 지금 값을 다시 알려 준다 (화면을 맞추게)
            return
        lobby.settings = new
        lobby.ready.clear()                # 바뀐 설정을 모두 다시 확인하도록 준비를 푼다
        self._log("room_settings", slot=slot, code=lobby.code, settings=dataclasses.asdict(new))
        self._lobby_changed(lobby)

    def _room_mode(self, slot: Slot, lobby: Lobby, msg: RoomMode) -> None:
        """방장이 대기실에서 대전 모드(1대1, 4인 개인전, 2대2 팀전)와 아군 피해를 바꾼다 (S-076, B-029).

        - 이미 들어온 사람이 새 모드 정원보다 많으면 거절한다. 누구를 내보낼지 호스트가 고르지 않는다
          (방장이 직접 인원을 맞춘 뒤 다시 바꾸면 된다).
        - 팀은 따로 저장하지 않는다. 들어온 순서(1, 3번째 A팀 / 2, 4번째 B팀)로 정해지므로 모드만 바꾸면 된다.
        - 바뀌면 모두의 준비를 푼다 (설정 바꾸기와 같은 원칙: 바뀐 판을 모두 다시 확인하도록).
        """
        spec = matchmaking.MODES.get(msg.mode)
        if spec is None:
            slot.conn.send(ErrorMsg("bad_mode", f"모르는 모드입니다: {msg.mode}"))
            return
        if len(lobby.slots) > spec.players:
            slot.conn.send(ErrorMsg("room_too_many",
                                    f"지금 {len(lobby.slots)}명이 있어 {spec.name}({spec.players}명)로 바꿀 수 없습니다"))
            slot.conn.send(lobby.info())   # 방장 화면을 지금 모드로 되돌리게
            return
        ff = bool(msg.friendly_fire)
        if msg.mode == lobby.mode and ff == lobby.friendly_fire:
            slot.conn.send(lobby.info())
            return
        lobby.mode = msg.mode
        lobby.friendly_fire = ff
        for s in lobby.slots:
            s.mode = msg.mode              # 디버그 창 등에서 보는 자리별 모드도 맞춘다
        lobby.ready.clear()
        self._log("room_mode", slot=slot, code=lobby.code, mode=msg.mode, friendly_fire=ff)
        self._lobby_changed(lobby)

    def _send_profile(self, slot: Slot) -> None:
        """welcome 직후 profile (DB의 레벨별 전적, 경험치, MMR). DB가 없으면 빈 목록, 레벨 1."""
        progress = self._db("progress", slot.db_id) if slot.db_id is not None else None
        items = tuple(LevelProgress(int(a), int(b), int(c)) for a, b, c in (progress or []))
        if slot.conn is not None:
            slot.conn.send(Profile(slot.name, items, level=slot.level, xp=slot.xp, mmr=round(slot.mu),
                                   mmr_sigma=round(slot.sigma)))

    def _reattach(self, slot: Slot, conn: Conn) -> None:
        """재접속: 같은 자리로 돌려놓고 지금 상태를 다시 보낸다."""
        old = slot.conn
        if old is not None and old is not conn:
            old.slot = None   # 옛 연결이 끊길 때 자리를 비우지 않게
            old.close()
        slot.conn = conn
        if slot.disconnected_at is not None and self.clock() - slot.disconnected_at >= self.long_drop:
            # 오래 끊겼다 돌아옴: 한 판에서 MAX_LONG_DROPS번 쌓이면 다음 끊김은 바로 격파 (S-069)
            slot.long_drops += 1
            self._log("long_drop", slot=slot, room=slot.room, count=slot.long_drops,
                      seconds=round(self.clock() - slot.disconnected_at, 1))
        slot.disconnected_at = None
        conn.slot = slot
        conn.send(Welcome(slot.id, slot.token))
        self._send_profile(slot)
        log.info("재접속: %s → %d번 '%s'", conn.peer, slot.id, slot.name)
        if slot.lobby is not None:
            conn.send(slot.lobby.info())
            return
        room = slot.room
        st = room.state if room is not None else None
        if st is None or st.phase == "lobby":
            slot.last_queue_info = None
            self._send_queue_info()
            return
        now = self.clock()
        conn.send(rules.match_start_event(st))
        if st.items or any(st.boosts):
            # 아이템 드롭 (15): 맵 위 아이템과 공격력 증가를 통째로 다시 보낸다
            conn.send(rules.items_update(st))
        if st.phase == "aim":
            remaining = max(0.0, (st.deadline or now) - now)
            conn.send(Turn(st.turn_player, st.turn_no, remaining))
        elif st.phase == "over":
            conn.send(MatchOver(st.winner, st.alive_teams()[0] if st.winner is not None else None,
                                rules.placements(st)))
        # flying이면 비행이 끝난 뒤 오는 turn부터 받는다 (지난 포탄은 다시 재생하지 않음)

    def _on_disconnect(self, conn: Conn) -> None:
        """연결이 끊겼다. 대기 중이면 자리를 없애고, 판 중이면 재접속 시간(10초) 동안 자리를 남긴다.

        다만 이 판에서 긴 끊김(5초 넘게)이 이미 MAX_LONG_DROPS번 있었으면 기다리지 않고 바로 격파한다 (S-069).
        """
        slot = conn.slot
        conn.slot = None
        if slot is None or slot.conn is not conn:
            return
        slot.conn = None
        log.info("끊김: %d번 '%s'", slot.id, slot.name)
        room = slot.room
        if slot.lobby is not None:
            # 커스텀 방 대기실: 자리를 빼고 남은 사람에게 알린다 (방장이 나가면 다음 사람이 방장)
            lobby = slot.lobby
            slot.lobby = None
            if slot in lobby.slots:
                lobby.slots.remove(slot)
            self._lobby_changed(lobby)
        elif room is None:
            # 대기 중: 자리를 비우고 뒤 사람들의 번호를 당긴다 (바뀐 번호는 welcome으로 다시 알림)
            if slot in self.queue:
                self.queue.remove(slot)
                self._log("queue_leave", slot=slot, reason="disconnect", mode=slot.mode,
                          waited_s=round(self.clock() - slot.queued_at, 1))
                self.social.queue_left(slot)   # 파티로 기다렸으면 나머지 파티원도 돌려보낸다 (S-071)
            self._renumber_queue()
            self._match_dirty = True
            self._send_queue_info()
        elif room.state is not None and room.state.phase == "lobby":
            # 방은 만들었지만 아직 시작 전: 방을 풀고 남은 사람은 대기열 앞으로 돌려보낸다
            self._dissolve(room)
        elif room.state is not None and room.state.phase != "over":
            slot.disconnected_at = self.clock()
            if slot.long_drops >= self.max_long_drops:
                self._abandon(slot, "drops")

    def _abandon(self, slot: Slot, why: str) -> None:
        """자리를 버린다 (B-024). why: 'leave'(스스로 나가기), 'rejoin'(같은 닉네임이 새로 들어옴), 'drops'(긴 끊김이 쌓인 뒤 또 끊김, S-069).

        판 중이면 재접속 시간(10초)을 기다리지 않고 그 탱크를 바로 격파 처리한다. 1대1이면 남은 사람이
        곧바로 연결 끊김 승리를 받는다. 대기열, 커스텀 방 대기실, 시작 전 방의 자리는 연결이 닫힐 때
        _on_disconnect가 지금처럼 정리하므로 여기서는 판(방) 안의 자리만 표시한다.
        """
        room = slot.room
        if room is None or slot not in room.slots:
            return
        slot.left = True
        st = room.state
        if st is None or st.phase not in ("aim", "flying") or slot.id in room.leavers:
            return
        log.info("나감 (%s): %d번 '%s', 바로 격파 처리", why, slot.id, slot.name)
        self._log("player_leave", slot=slot, room=room, why=why, turn_no=st.turn_no)
        room.leavers.add(slot.id)
        room.state, events = rules.forfeit(st, {slot.id}, self.clock())
        self._dispatch(room, events, None, reason="disconnect")

    def _renumber_queue(self) -> None:
        """대기열 순번을 0부터 다시 매기고, 바뀐 사람에게 welcome으로 알린다."""
        for i, s in enumerate(self.queue):
            if s.id != i:
                s.id = i
                if s.conn is not None:
                    s.conn.send(Welcome(s.id, s.token))

    def _dissolve(self, room: Room) -> None:
        """시작 전 방을 없애고 연결된 사람을 돌려보낸다 (먼저 보낸 ready는 유지).

        공개 매칭 방은 대기열 앞으로, 커스텀 방은 같은 코드의 대기실로 돌아간다.
        """
        if room in self.rooms:
            self.rooms.remove(room)
        back = [s for s in room.slots if s.conn is not None]
        for s in back:
            s.room = None
            s.pending_ready = True
            s.last_queue_info = None
        log.info("시작 전 방을 풉니다: %s", ", ".join(s.name for s in room.slots))
        if room.code is not None:
            lobby = Lobby(room.code, room.mode, room.friendly_fire, room.settings, fixed_level=self.level_id)
            self.lobbies[room.code] = lobby
            for s in back:
                s.lobby = lobby
                lobby.slots.append(s)
            self._lobby_changed(lobby)
            return
        self.queue[:0] = back
        self._renumber_queue()
        self._match_dirty = True
        self._try_match()
        self._send_queue_info()

    # 매칭 ----------------------------------------------------------------------
    def _ticket(self, s: Slot, now: float, key: int = 0) -> matchmaking.Ticket:
        """대기열 자리를 매칭 알고리즘 입력으로. key는 waiting 목록의 위치 (Slot은 해시가 안 됨).

        파티(S-071)는 매칭표를 party로 넘겨 같은 판, 같은 팀에 들어가게 한다.
        """
        size = self.social.party_size(s.party) if s.party else 1
        return matchmaking.Ticket(key, s.mu, s.sigma, s.level, now - s.queued_at, s.same_level,
                                  party=s.party or None, party_size=max(1, size))

    def _matchable(self, mode: str) -> list[Slot]:
        """그 모드로 기다리는 사람 중 매칭에 넣을 사람. 파티원이 아직 다 오지 않은 파티는 기다린다 (S-071)."""
        waiting = [s for s in self.queue if s.mode == mode]
        count: dict[str, int] = {}
        for s in waiting:
            if s.party:
                count[s.party] = count.get(s.party, 0) + 1
        return [s for s in waiting if not s.party or count[s.party] >= self.social.party_size(s.party)]

    def _try_match(self, force: bool = False) -> None:
        """모드별 대기열을 매칭 알고리즘(core/matchmaking.plan)으로 묶어 방을 만든다 (S-034).

        대기열이 바뀌었을 때(_match_dirty)나 MATCH_INTERVAL초마다만 돌린다 (기다리는 동안 허용 폭이 넓어짐).
        고정 레벨 호스트(--level)는 시험용이라 예전처럼 먼저 온 순서로 묶는다 (팀은 품질로 나눔).
        """
        if not self.keep and (self.rooms or self.matches_played > 0):
            return   # 한 판만 하는 호스트
        now = self.clock()
        if not (force or self._match_dirty or now - self._last_match_at >= MATCH_INTERVAL):
            return
        self._match_dirty = False
        self._last_match_at = now
        for key, spec in matchmaking.MODES.items():
            waiting = self._matchable(key)
            if len(waiting) < spec.players:
                continue
            if self.level_id is not None:
                while len(waiting) >= spec.players and len(self.rooms) < MAX_ROOMS:
                    group = _first_group(waiting, spec.players)
                    if group is None:
                        break
                    waiting = [s for s in waiting if s not in group]
                    tickets = [self._ticket(s, now, i) for i, s in enumerate(group)]
                    teams_t, _ = matchmaking.split_teams(tickets, spec)
                    m = matchmaking.Match(tuple(tuple(t.key for t in team) for team in teams_t), 0.0, 0.0)
                    self._create_room_from(group, m, spec)
                continue
            result = matchmaking.plan([self._ticket(s, now, i) for i, s in enumerate(waiting)], spec)
            if result.matches:
                log.info("매칭 %s: %s로 %d판 (J %.3f%s)", key, result.algo, len(result.matches), result.objective,
                         f", 하한 {result.lower_bound:.3f}" if result.lower_bound is not None else "")
            for m in result.matches:
                if len(self.rooms) >= MAX_ROOMS:
                    break
                log.info("  품질 %.3f: %s", m.quality, " vs ".join(
                    "+".join(f"{waiting[k].name}({round(waiting[k].mu)})" for k in team) for team in m.teams))
                self._create_room_from(waiting, m, spec)

    def _create_room_from(self, waiting: list[Slot], m: matchmaking.Match, spec: matchmaking.Mode) -> None:
        """매칭 결과 m(key = waiting 위치)으로 공개 매칭 방을 만든다. 자리는 팀을 번갈아 앉힌다."""
        seats = [waiting[k] for k in m.keys]
        teams: tuple[int, ...] = ()
        if spec.team_size > 1:
            where = {k: ti for ti, team in enumerate(m.teams) for k in team}
            teams = tuple(where[k] for k in m.keys)
        self._create_room(seats, spec.key, teams, ranked=True, quality=round(m.quality, 4))

    def _send_queue_info(self) -> None:
        """대기 중인 사람마다 같은 모드 대기 인원, 허용 레벨 차이, 허용 MMR 차이를 알린다 (바뀌었을 때만)."""
        now = self.clock()
        for s in self.queue:
            waited = now - s.queued_at
            if self.level_id is None:
                gap = 0 if s.same_level else progression.allowed_gap(waited)   # 0이면 같은 레벨만 (S-059)
                tol = matchmaking.mmr_tolerance(self._ticket(s, now))
                mmr_gap = -1 if tol == float("inf") else round(tol)
            else:
                gap, mmr_gap = progression.MAX_LEVEL_GAP, -1
            same = sum(1 for o in self.queue if o.mode == s.mode)
            info = (same, s.level, gap, s.mode, round(s.mu), mmr_gap)
            if s.conn is not None and info != s.last_queue_info:
                s.last_queue_info = info
                s.conn.send(QueueStatus(*info))

    def _create_room(self, group: list[Slot], mode: str = "duel", teams: tuple[int, ...] = (),
                     ranked: bool = True, friendly_fire: bool = True, code: str | None = None,
                     quality: float | None = None, settings: MatchSettings = match_settings.DEFAULT,
                     level_id: int | None = None) -> None:
        """group(자리 순서)으로 방을 만들고 판을 연다. 미리 받은 ready를 적용한다. quality는 매칭 품질 (기록용).

        settings, level_id: 커스텀 방에서 방장이 고른 판 설정과 레벨 (S-068). 공개 매칭은 기본값과 자동 레벨.
        """
        for s in group:
            if s in self.queue:
                self.queue.remove(s)
        self.social.matched(group)   # 파티 매칭표는 판이 만들어지면 다 쓴 것 (S-071)
        if level_id is not None:
            level = level_id
        else:
            level = self.level_id if self.level_id is not None else progression.match_level(s.level for s in group)
        room = Room(group, level, mode, teams, ranked, friendly_fire, code, settings)
        self.rooms.append(room)
        for i, s in enumerate(group):
            s.room = room
            if s.id != i:
                s.id = i
                if s.conn is not None:
                    s.conn.send(Welcome(s.id, s.token))
        self._renumber_queue()
        seed = self.fixed_seed if self.fixed_seed is not None else secrets.randbelow(2**31)
        room.state, events = rules.new_match(seed, level, [s.name for s in group], teams or None, friendly_fire,
                                             settings)
        log.info("판 생성: %s%s, seed %d, 레벨 %d, %s", mode, "" if ranked else f" (커스텀 {code})", seed, level,
                 ", ".join(f"{s.name}(Lv{s.level}, MMR {round(s.mu)})" for s in group))
        self._log("match_found", room=room, seed=seed, level_id=level, queue_left=len(self.queue),
                  mode=mode, ranked=ranked, custom_code=code, friendly_fire=friendly_fire, quality=quality,
                  settings=dataclasses.asdict(settings) if settings != match_settings.DEFAULT else None,
                  players=[{"slot": i, "nickname": s.name, "player_id": s.db_id, "level": s.level, "xp": s.xp,
                            "team": teams[i] if teams else i, "mmr": round(s.mu), "sigma": round(s.sigma),
                            "waited_s": round(self.clock() - s.queued_at, 1)} for i, s in enumerate(group)])
        self._dispatch(room, events, None)
        for slot in group:
            if slot.pending_ready:
                slot.pending_ready = False
                self._apply(room, Ready(slot.id), slot)

    # 메시지 처리 ---------------------------------------------------------------
    async def _read_loop(self, conn: Conn) -> None:
        """끊길 때까지 메시지를 읽어 처리한다."""
        while not conn.closed:
            try:
                _, msg = await read_message(conn.reader)
                conn.received()
            except ProtocolError as exc:
                conn.bad_messages += 1
                if exc.code == "version" or conn.bad_messages > MAX_BAD_MESSAGES:
                    conn.send(ErrorMsg(exc.code, f"연결을 끊습니다: {exc.message}"))
                    return
                conn.send(ErrorMsg(exc.code, f"잘못된 메시지: {exc.message}"))
                continue
            if conn.slot is None:
                return   # 같은 토큰으로 다른 연결이 자리를 가져갔다
            if isinstance(msg, Leave):
                # 스스로 나가기 (B-024): 속도 상한과 상관없이 받고, 자리를 버린 뒤 연결을 닫는다
                self._abandon(conn.slot, "leave")
                return
            if conn.over_rate():
                self.limits.rate_drops += 1
                if conn.rate_drops > limits.MAX_RATE_DROPS:
                    conn.send(ErrorMsg("rate", "메시지를 너무 많이 보내 연결을 끊습니다"))
                    return
                continue
            self._handle(conn, msg)

    def _handle(self, conn: Conn, msg: Message) -> None:
        """메시지 하나 처리. Command는 rules.apply로, 나머지는 여기서 답한다."""
        slot = conn.slot
        assert slot is not None
        if type(msg).type not in CLIENT_TYPES or isinstance(msg, Hello) or type(msg).type in SOCIAL_TYPES:
            # 친구 메시지(S-071)는 친구 연결에서만 받는다. 게임 연결에서 오면 Command로 넘기지 않고 거절한다
            conn.send(ErrorMsg("bad_type", f"보낼 수 없는 메시지입니다: {type(msg).type}"))
            return
        if isinstance(msg, Ping):
            conn.send(Pong(msg.client_time, self.clock()))
            return
        if isinstance(msg, StatsRequest):
            conn.send(self._stats(slot))
            return
        if isinstance(msg, HistoryRequest):
            conn.send(self._history(msg, conn))
            return
        if isinstance(msg, ACCOUNT_TYPES):
            # 비밀번호 해시가 게임 루프를 막지 않게 따로 돌린다 (S-057). 답은 끝나는 대로 보낸다
            self._spawn(self._reply_account(msg, conn))
            return
        if isinstance(msg, DebugRequest):
            self._spawn(self._send_debug(msg, conn))
            return
        if isinstance(msg, DEV_PLAYER_TYPES):
            self._spawn(self._send_dev_players(msg, conn))
            return
        if isinstance(msg, (RoomReady, RoomSettings, RoomMode, RoomStart)):
            self._room_message(slot, msg)   # 커스텀 방 대기실 (S-068, 모드는 S-076)
            return
        # 여기부터 Command. player_id는 접속별 id로 덮어쓴다 (클라이언트 값을 믿지 않음, S-001)
        cmd: Command = replace(msg, player_id=slot.id)
        room = slot.room
        if room is None or room.state is None:
            if isinstance(cmd, Ready):
                slot.pending_ready = True   # 방이 만들어지면 적용
            else:
                conn.send(ErrorMsg("bad_phase", "아직 판이 시작되지 않았습니다"))
            return
        if isinstance(cmd, Drive) and not self._drive_allowed(conn):
            conn.send(ErrorMsg("rate", "이동 입력이 너무 많습니다"))
            return
        self._apply(room, cmd, slot)

    def _drive_allowed(self, conn: Conn) -> bool:
        """drive는 최근 1초 안에 30개까지만 받는다 (07 · 부정 방지)."""
        now = self.clock()
        q = conn.drive_times
        while q and now - q[0] >= 1.0:
            q.popleft()
        if len(q) >= DRIVE_RATE_LIMIT:
            return False
        q.append(now)
        return True

    # 디버깅 보기 (S-062) ---------------------------------------------------------------
    async def _send_debug(self, msg: DebugRequest, conn: Conn) -> None:
        """판 중 연결에서 온 debug_request: 처리가 끝나면 조각을 보낸다."""
        for part in await self._debug_reply(msg, conn):
            conn.send(part)

    async def _debug_reply(self, msg: DebugRequest, conn: "Conn | None" = None) -> list[DebugData]:
        """debug_request 처리. 개발자 계정(세션 + players.role = 'dev')인지 DB에서 확인한 뒤에만 자료를 준다.

        클라이언트가 보낸 '개발자'라는 표시는 믿지 않는다 (S-061과 같은 원칙). 거절은 ok=False 한 조각.
        자료는 디버그 창(net/debug.py)이 쓰는 것과 같다: net = 네트워크 현황, db = DB 현황, events = 이벤트 로그.
        """
        from net import debug    # 디버깅 보기를 쓸 때만 불러온다

        def refuse(code: str, message: str) -> list[DebugData]:
            # 거절만 로그에 남긴다 (성공은 창이 1~3초마다 물어 로그가 넘치므로 남기지 않는다)
            self._log("debug_view", conn=conn, level="warn", nickname=msg.nickname.strip() or None,
                      what=msg.what, ok=False, code=code)
            return [DebugData(msg.what, False, code=code, message=message)]

        if conn is not None and not self.limits.allow_debug(conn.ip):
            return [DebugData(msg.what, False, code="rate", message="요청이 너무 잦습니다. 잠시 뒤 다시 해 주세요")]
        if msg.what not in debug.DEBUG_WHATS:
            return refuse("bad_what", f"없는 자료입니다: {msg.what}")
        if not hasattr(self.store, "call"):
            return refuse("no_db", "이 호스트는 DB 없이 떠 있어 개발자 확인을 할 수 없습니다")
        from net.db import AccountError
        try:
            await self.store.call("dev_check", msg.nickname.strip(), msg.session)
        except AccountError as exc:
            return refuse(exc.code, exc.message)
        except Exception:
            log.exception("디버깅 보기: 개발자 확인 실패")
            return refuse("db_error", "호스트 DB 오류")
        if self._debug_view is None:
            # 소켓을 열지 않는 디버그 서버: 자료 만드는 함수만 빌려 쓴다
            self._debug_view = debug.DebugServer(host=self, store=self.store, allow_db=True)
        view = self._debug_view
        if msg.what == "net":
            data: Any = view.net()
        elif msg.what == "db":
            data = await view.db()
        else:
            q = {k: v[-1] for k, v in debug.parse_qs(msg.query).items()}
            filters, limit = debug._event_filters(q)
            data = {"events": await view.events(filters, limit)}
        try:
            chunks = debug.pack_debug(data)
        except ValueError as exc:
            return refuse("too_big", str(exc))
        return [DebugData(msg.what, True, part=i, parts=len(chunks), chunk=c) for i, c in enumerate(chunks)]

    # 개발자 모드 플레이어 조회·조정 (S-067) ---------------------------------------------
    async def _send_dev_players(self, msg: DevPlayersRequest | DevPlayerSet, conn: Conn) -> None:
        """판 중 연결에서 온 dev_players / dev_player_set: 처리가 끝나면 답을 보낸다."""
        conn.send(await self._dev_players_reply(msg, conn))

    async def _dev_players_reply(self, msg: DevPlayersRequest | DevPlayerSet,
                                 conn: "Conn | None" = None) -> DevPlayerList:
        """dev_players(목록), dev_player_set(레벨, MMR 조정) 처리.

        개발자인지는 요청마다 DB가 세션과 역할(players.role = 'dev')로 다시 확인한다 (Store._dev_check).
        클라이언트가 보낸 '개발자'라는 표시는 믿지 않는다 (S-061, S-062와 같은 원칙).
        잦은 요청은 디버깅 보기와 같은 IP별 한도로 DB에 닿기 전에 거른다.
        로그: 조정은 성공, 실패 모두 남기고, 목록은 거절만 남긴다 (화면을 넘길 때마다 쌓이지 않게).
        """
        from net.db import AccountError    # host는 DB 없이도 돌아야 하므로 여기서 불러온다
        action = type(msg).type
        nick = msg.nickname.strip()
        target = msg.target.strip() if isinstance(msg, DevPlayerSet) else None

        def log_it(ok: bool, code: str = "", **extra: Any) -> None:
            if isinstance(msg, DevPlayerSet):
                self._log(action, conn=conn, level="info" if ok else "warn", nickname=nick or None, ok=ok,
                          code=code or None, target=target, to_level=msg.level or None,
                          to_mmr=None if msg.mmr == -1 else msg.mmr, **extra)
            elif not ok:
                self._log(action, conn=conn, level="warn", nickname=nick or None, ok=False, code=code)

        def refuse(code: str, message: str) -> DevPlayerList:
            log_it(False, code)
            return DevPlayerList(action, False, code=code, message=message)

        if conn is not None and not self.limits.allow_debug(conn.ip):
            return refuse("rate", "요청이 너무 잦습니다. 잠시 뒤 다시 해 주세요")
        if not hasattr(self.store, "call"):
            return refuse("no_db", "이 호스트는 DB 없이 떠 있어 개발자 확인을 할 수 없습니다")
        try:
            if isinstance(msg, DevPlayersRequest):
                rows, total = await self.store.call("dev_players", nick, msg.session, msg.query, msg.offset,
                                                    msg.limit)
                return DevPlayerList(action, True, rows=tuple(rows), total=total, offset=max(0, msg.offset))
            row = await self.store.call("dev_player_set", nick, msg.session, target, msg.level, msg.mmr)
        except AccountError as exc:
            return refuse(exc.code, exc.message)
        except Exception:
            log.exception("개발자 모드 플레이어 처리 실패: %s", action)
            return refuse("db_error", "호스트 DB 오류")
        log.info("개발자 모드: '%s'가 '%s'를 레벨 %d, MMR %d로", nick, row.nickname, row.level, row.mmr)
        log_it(True, xp=row.xp, mmr=row.mmr)
        return DevPlayerList(action, True, rows=(row,), total=1)

    async def _reply_account(self, msg: Signup | Login | ProfileUpdate | DevSetLevel, conn: Conn) -> None:
        """판 중 연결에서 온 계정 요청: 처리가 끝나면 답을 보낸다."""
        conn.send(await self._account_async(msg, conn))

    async def _account_async(self, msg: Signup | Login | ProfileUpdate | DevSetLevel, conn: Conn) -> Account:
        """계정 요청을 게임 루프를 막지 않고 처리한다 (S-057).

        회원가입, 로그인, 비밀번호 변경은 scrypt(일부러 무거운 계산)를 돌리므로
        1) IP별, 호스트 전체 토큰 통으로 연타를 거르고 (거절은 code="rate"인 account 응답, 연결은 유지)
        2) 동시에 ACCOUNT_CONCURRENCY개까지만, 별도 스레드에서 돌린다.
        """
        action = type(msg).type
        if not self.limits.allow_account(conn.ip):
            return Account(action, False, code="rate", message="요청이 너무 잦습니다. 잠시 뒤 다시 해 주세요")
        if isinstance(msg, (ProfileUpdate, DevSetLevel)) and any(s.name == msg.nickname for s in self.slots):
            # 자리 목록은 게임 루프에서만 읽는다 (스레드로 넘기기 전에 검사)
            res = Account(action, False, code="in_match", message="매칭이나 판 중에는 프로필이나 레벨을 바꿀 수 없습니다")
            self._log(action, conn=conn, level="warn", nickname=msg.nickname.strip() or None, ok=False,
                      code=res.code)
            return res
        if self._account_sem is None:          # start 없이 부른 경우 (테스트)
            self._account_sem = asyncio.Semaphore(limits.ACCOUNT_CONCURRENCY)
        async with self._account_sem:
            return await asyncio.to_thread(self._account, msg, conn)

    def _account(self, msg: Signup | Login | ProfileUpdate | DevSetLevel, conn: "Conn | None" = None) -> Account:
        """계정 요청 처리 (S-030). 거절 이유는 Account.code로 돌려준다 (연결은 끊지 않는다).

        결과는 성공, 실패 모두 이벤트 로그에 남긴다 (signup, login, profile_update, dev_set_level).
        """
        res = self._account_inner(msg)
        nick = getattr(msg, "nickname", None)
        extra: dict[str, Any] = {}
        if isinstance(msg, ProfileUpdate):
            extra = dict(new_nickname=msg.new_nickname.strip(), password_changed=bool(msg.new_password))
        elif isinstance(msg, DevSetLevel):
            extra = dict(to_level=msg.level, xp=res.xp)
        self._log(res.action, conn=conn, level="info" if res.ok else "warn",
                  nickname=(nick or "").strip() or None, ok=res.ok, code=res.code or None, **extra)
        return res

    def _account_inner(self, msg: Signup | Login | ProfileUpdate | DevSetLevel) -> Account:
        """_account의 실제 처리 (로그 없이)."""
        from net.db import AccountError   # host는 DB 없이도 돌아야 하므로 여기서 불러온다
        action = type(msg).type
        if not hasattr(self.store, "signup"):
            return Account(action, False, code="no_db", message="이 호스트는 DB 없이 떠 있어 계정을 쓸 수 없습니다")
        try:
            if isinstance(msg, Signup):
                nick = msg.nickname.strip()
                return Account(action, True, nickname=nick, session=self.store.signup(nick, msg.password))
            if isinstance(msg, Login):
                nick = msg.nickname.strip()
                return Account(action, True, nickname=nick, session=self.store.login(nick, msg.password))
            if isinstance(msg, ProfileUpdate):
                # 판 중인지는 _account_async가 게임 루프에서 먼저 검사한다
                new = self.store.update_profile(msg.nickname, msg.session, msg.new_nickname.strip(), msg.intro,
                                                msg.color, msg.new_password)
                return Account(action, True, nickname=new)
            # DevSetLevel (S-061): 세션과 역할(dev)은 DB가 확인한다. 클라이언트가 보낸 '개발자'라는 말은 믿지 않는다
            nick = msg.nickname.strip()
            xp = self.store.dev_set_level(nick, msg.session, msg.level)
            log.info("개발자 모드: '%s' 레벨 %d (경험치 %d)", nick, msg.level, xp)
            return Account(action, True, nickname=nick, xp=xp)
        except AccountError as exc:
            return Account(action, False, code=exc.code, message=exc.message)
        except Exception:
            log.exception("계정 처리 실패: %s", action)
            return Account(action, False, code="db_error", message="호스트 DB 오류")

    def _history(self, req: HistoryRequest, conn: "Conn | None" = None) -> History | ErrorMsg:
        """history_request 응답. DB가 없거나 실패하면 found=False인 빈 기록.

        같은 IP에서 너무 잦으면 DB를 읽지 않고 rate 오류로 답한다 (S-057).
        """
        if conn is not None and not self.limits.allow_history(conn.ip):
            return ErrorMsg("rate", "기록 조회가 너무 잦습니다. 잠시 뒤 다시 해 주세요")
        res = self._db("history", req.nickname.strip(), req.limit)
        if isinstance(res, History):
            return res
        return History(req.nickname, False, 1, 0, 0, 0, 0, 0, 0, "", (), ())

    def _stats(self, slot: Slot) -> Stats:
        """stats_request 응답. Store에 stats(player_id)가 있으면 쓰고 없으면 빈 값."""
        res = self._db("stats", slot.db_id) if slot.db_id is not None else None
        if not res:
            return Stats((), ())
        recent, top = res
        recent_t = tuple(r if isinstance(r, MatchSummary) else MatchSummary(*r) for r in recent)
        top_t = tuple(f if isinstance(f, FuncCount) else FuncCount(*f) for f in top)
        return Stats(recent_t, top_t)

    # 규칙 적용과 방송 ----------------------------------------------------------
    def _apply(self, room: Room, cmd: Command, slot: Slot) -> None:
        """rules.apply를 부르고 Event를 나눠 보낸다. 발사는 DB에 기록한다."""
        assert room.state is not None
        before = room.state
        if isinstance(cmd, Fire):
            self._log("fire", slot=slot, room=room, turn_no=before.turn_no, shot=cmd.shot, phase=before.phase)
        elif isinstance(cmd, Ready):
            self._log("ready", slot=slot, room=room)
        room.state, events = rules.apply(room.state, cmd, self.clock())
        if isinstance(cmd, Fire):
            self._record_fire(room, before, cmd, slot, events)
        self._dispatch(room, events, slot)

    def _dispatch(self, room: Room, events: list[Event], sender: Slot | None, reason: str = "hp") -> None:
        """Event 분배: 오류와 발사 거부는 보낸 사람에게만, 나머지는 방 안 모두에게.

        reason은 이 Event들로 판이 끝날 때의 종료 이유 (나간 사람 처리로 끝나면 'disconnect').
        """
        for ev in events:
            if not isinstance(ev, MatchStart):
                self._log_events(room, [ev], sender)   # match_start는 DB 판 번호가 생긴 뒤에 남긴다
            if isinstance(ev, (ErrorMsg, ShotRejected)):
                if sender is not None and sender.conn is not None:
                    sender.conn.send(ev)
                continue
            self._broadcast(room, ev)
            if isinstance(ev, MatchStart):
                self._on_match_start(room)
                self._log_events(room, [ev], sender)
            elif isinstance(ev, MatchOver):
                self._on_match_over(room, ev.winner, reason, ev.places)

    @staticmethod
    def _broadcast(room: Room, msg: Message) -> None:
        """방에 연결된 모든 플레이어에게 보낸다."""
        for slot in room.slots:
            if slot.conn is not None:
                slot.conn.send(msg)

    def _on_match_start(self, room: Room) -> None:
        """판 시작을 DB에 남긴다."""
        st = room.state
        assert st is not None
        room.match_id = self._db("start_match", st.seed, st.level_id,
                                 [s.db_id for s in room.slots], self.version, room.mode, room.ranked,
                                 room.teams or None)
        log.info("판 시작: %s", ", ".join(f"{s.id}번 {s.name}" for s in room.slots))

    def _on_match_over(self, room: Room, winner: int | None, reason: str,
                       places: tuple[int, ...] = ()) -> None:
        """판 종료: DB에 남기고 경험치와 MMR을 알린 뒤, 잠깐 뒤 연결을 닫는다.

        places(탱크별 순위)는 DB에서 승패와 MMR 갱신에 쓴다 (S-034). 나간 사람은 leavers로 따로 넘긴다.
        """
        st = room.state
        assert st is not None
        win_db = room.slots[winner].db_id if winner is not None else None
        final_hp = {s.db_id: st.tanks[s.id].hp for s in room.slots}
        if not places:
            places = rules.placements(st)
        room.places = places
        self._log("match_end", room=room, reason=reason, winner=winner, turn_no=st.turn_no,
                  final_hp={s.name: st.tanks[s.id].hp for s in room.slots},
                  places={s.name: places[s.id] for s in room.slots},
                  leavers=[room.slots[i].name for i in sorted(room.leavers)])
        if room.match_id is not None:
            place_db = {s.db_id: places[s.id] for s in room.slots}
            leavers = tuple(room.slots[i].db_id for i in sorted(room.leavers))
            self._db("end_match", room.match_id, win_db, reason, final_hp, place_db, leavers)
            self._send_rewards(room)
            self._db("backup")
        room.over_at = self.clock()
        self.matches_played += 1
        name = room.slots[winner].name if winner is not None else "없음 (무승부)"
        log.info("판 종료: 승자 %s, 이유 %s", name, reason)

    def _send_rewards(self, room: Room) -> None:
        """DB가 계산한 이번 판 경험치를 각자에게 보낸다 (match_over 뒤). DB가 없으면 보내지 않는다."""
        rows = self._db("match_rewards", room.match_id)
        if not rows:
            return
        by_db = {row[0]: row for row in rows}
        ratings = {r[0]: r for r in (self._db("match_ratings", room.match_id) or [])}
        for slot in room.slots:
            row = by_db.get(slot.db_id)
            if row is None:
                continue
            _, gain, xp, level_before = row
            slot.xp = int(xp)
            slot.level = progression.level_for_xp(slot.xp)
            delta = 0
            rr = ratings.get(slot.db_id)
            if rr is not None and rr[1] is not None and rr[2] is not None:
                delta = round(rr[2] - rr[1])
                slot.mu, slot.sigma = float(rr[2]), float(rr[3])
            place = room.places[slot.id] if slot.id < len(room.places) else 0
            if slot.conn is not None:
                slot.conn.send(Reward(int(gain), slot.xp, slot.level, int(level_before), round(slot.mu), delta,
                                      place, room.ranked))
            log.info("보상: %s 경험치 +%d → %d (레벨 %d → %d), MMR %+d → %d, %d등", slot.name, gain, slot.xp,
                     level_before, slot.level, delta, round(slot.mu), place)
            self._log("xp_change", slot=slot, room=room, gain=int(gain), xp_before=slot.xp - int(gain),
                      xp_after=slot.xp, level_before=int(level_before), level_after=slot.level)
            if rr is not None and rr[1] is not None and rr[2] is not None:
                self._log("rating_change", slot=slot, room=room, mode=room.mode, place=place,
                          mu_before=round(rr[1], 1), mu_after=round(rr[2], 1), sigma_after=round(rr[3], 1),
                          mmr_before=round(rr[1]), mmr_after=round(rr[2]))

    def _record_fire(self, room: Room, before: GameState, cmd: Fire, slot: Slot, events: list[Event]) -> None:
        """발사 하나를 DB shots에 남긴다 (승인과 거부 모두)."""
        if room.match_id is None:
            return
        fired = next((e for e in events if isinstance(e, ShotFired)), None)
        rejected = next((e for e in events if isinstance(e, ShotRejected)), None)
        if fired is None and rejected is None:
            return   # 차례 아님, 중복 등은 기록하지 않음
        if fired is not None:
            hit = fired.impact.tank_id
            values = dict(
                accepted=True, cost=fired.cost, canonical=_canonical(cmd, before.level_id, before.settings.cost_cap),
                error_codes=(), impact=fired.impact,
                hit_player_id=room.slots[hit].db_id if hit is not None else None,
                damage_total=sum(d.amount for d in fired.damages),
            )
        else:
            values = dict(
                accepted=False, cost=0, canonical=("", "", ""),
                error_codes=tuple(e.code for e in rejected.errors), impact=None,
                hit_player_id=None, damage_total=0,
            )
        record = _make_shot_record(values)
        self._db("record_shot", room.match_id, before.turn_no, slot.db_id, cmd.shot, record)

    # 시간 처리 -----------------------------------------------------------------
    async def _tick_loop(self) -> None:
        """0.05초마다 제한 시간, 재접속 시간, 판 종료 후 정리, 매칭 범위 넓히기를 처리한다."""
        while True:
            t0 = time.monotonic()
            await asyncio.sleep(TICK_INTERVAL)
            now = time.monotonic()
            # 예정보다 늦게 깬 만큼이 루프 지연이다 (디버그 창에 최근 최대값을 보여 줌)
            self.net.lags.append((now, max(0.0, now - t0 - TICK_INTERVAL)))
            self.net.sample(now)
            self._tick()

    def _tick(self) -> None:
        now = self.clock()
        for room in list(self.rooms):
            st = room.state
            if st is not None and st.phase in ("aim", "flying"):
                room.state, events = rules.advance_time(st, now)
                self._dispatch(room, events, None)
                self._check_forfeit(room, now)
            if room.over_at is not None and now - room.over_at >= self.linger:
                room.over_at = None
                self._finish(room)
        self.social.tick(now)   # 친구 접속 상태, 초대와 파티 매칭표 시간 (S-071)
        # 기다리는 동안 허용 폭이 넓어지므로 MATCH_INTERVAL마다 다시 묶어 본다
        if self.queue:
            self._try_match()
            self._send_queue_info()

    def _check_forfeit(self, room: Room, now: float) -> None:
        """재접속 시간(10초) 넘게 돌아오지 않은 플레이어의 탱크를 격파 처리한다 (07 · 연결 끊김, S-034).

        rules.forfeit가 그 탱크를 꼴찌 순위로 격파하고 player_left를 낸다. 살아 있는 팀이 하나 이하가 되면
        판이 끝나고(종료 이유 'disconnect'), 아니면 남은 사람끼리 계속한다 (4인, 2대2).
        """
        st = room.state
        if st is None or st.phase not in ("aim", "flying"):
            return
        gone = [s for s in room.slots
                if s.conn is None and s.disconnected_at is not None and s.id not in room.leavers
                and now - s.disconnected_at >= self.reconnect_window]
        if not gone:
            return
        log.info("재접속 시간 초과: %s", ", ".join(s.name for s in gone))
        room.leavers.update(s.id for s in gone)
        self._log("forfeit_timeout", room=room, level="warn", gone=[s.name for s in gone])
        room.state, events = rules.forfeit(st, {s.id for s in gone}, now)
        self._dispatch(room, events, None, reason="disconnect")

    def _finish(self, room: Room) -> None:
        """판이 끝난 뒤: 방의 연결을 닫고 방을 없앤다. keep이 아니면 호스트를 끝낸다."""
        for slot in room.slots:
            slot.room = None
            if slot.conn is not None:
                slot.conn.close()
        if room in self.rooms:
            self.rooms.remove(room)
        if not self.keep:
            self.done.set()
        else:
            log.info("방을 닫습니다 (남은 방 %d개, 대기 %d명)", len(self.rooms), len(self.queue))


def _first_group(waiting: list[Slot], players: int) -> list[Slot] | None:
    """고정 레벨 호스트의 먼저 온 순서 묶기. 파티(S-071)는 통째로 넣고, 자리가 모자라면 건너뛴다."""
    group: list[Slot] = []
    done: set[str] = set()
    for s in waiting:
        if s.party:
            if s.party in done:
                continue
            done.add(s.party)
            unit = [o for o in waiting if o.party == s.party]
        else:
            unit = [s]
        if len(group) + len(unit) <= players:
            group += unit
        if len(group) == players:
            return group
    return None


def _canonical(cmd: Fire, level_id: int, cost_cap: int = 0) -> tuple[str, str, str]:
    """승인된 발사의 정규화 식. rules가 이미 검사했으므로 다시 컴파일해도 같은 결과다 (캐시됨).

    한도 검사는 이미 끝났으므로, 포신 파손, 이월, 커스텀 비용 한도(S-068)에 걸리지 않게 넉넉히 연다.
    """
    from core import formula, levels
    try:
        level = levels.get_level(level_id)
        level = dataclasses.replace(level, cost_cap=max(level.cost_cap, cost_cap) + 1000)
        compiled = formula.compile_shot(cmd.shot, level)
        if not isinstance(compiled, list):
            return compiled.canonical
    except Exception:
        pass
    return ("", "", "")


def _make_shot_record(values: dict[str, Any]) -> Any:
    """F의 ShotRecord를 만든다. 필드는 F가 정하므로, 있는 필드 이름만 골라 채운다."""
    from net.db import ShotRecord
    if not dataclasses.is_dataclass(ShotRecord):
        return values
    names = {f.name for f in dataclasses.fields(ShotRecord)}
    kwargs = {k: v for k, v in values.items() if k in names}
    try:
        return ShotRecord(**kwargs)
    except TypeError:
        log.exception("ShotRecord 생성 실패 (필드: %s)", sorted(names))
        return values


def run_host(port: int, db_path: str | None, level_id: int | None = None, seed: int | None = None,
             players: int = 2, bind: str = "0.0.0.0", keep: bool = False, debug_key: str | None = None,
             debug_port: int | None = None, debug_bind: str = "127.0.0.1",
             tls_cert: str | None = None, tls_key: str | None = None) -> None:
    """호스트를 띄우고 판이 끝날 때까지 돈다. db_path가 None이면 DB를 쓰지 않는다.

    tls_cert, tls_key를 주면 게임 포트를 TLS로 연다 (S-056). 디버그 창은 그대로 HTTP (127.0.0.1 + SSH 터널).
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    ssl_ctx = None
    if tls_cert or tls_key:
        if not (tls_cert and tls_key):
            raise SystemExit("--tls-cert와 --tls-key는 함께 줘야 합니다")
        from net.tls import server_context
        ssl_ctx = server_context(tls_cert, tls_key)   # 파일이 없거나 틀리면 여기서 멈춘다 (평문으로 몰래 뜨지 않게)
    store = None
    if db_path:
        from net.db import Store
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            store = Store(db_path)
        except NotImplementedError:
            log.warning("DB 모듈이 아직 준비되지 않아 DB 없이 실행합니다")

    import applog
    # ERROR 이상 로그는 DB event_log에도 (kind 'error', S-038). DB가 없으면 파일에만
    err_handler = applog.attach_event_log(store) if store is not None else None

    async def _main() -> None:
        applog.install_asyncio_handler(asyncio.get_running_loop())
        host = Host(port=port, bind=bind, level_id=level_id, seed=seed, players=players,
                    store=store, keep=keep, debug_key=debug_key, debug_port=debug_port, debug_bind=debug_bind,
                    ssl=ssl_ctx)
        await host.start()
        if host.debug_server is not None:
            log.info("디버그 창: %s", host.debug_server.url)
        try:
            await host.done.wait()
        finally:
            await host.stop()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        log.info("호스트를 멈춥니다")
    finally:
        applog.detach_handler(err_handler)
        close = getattr(store, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                log.exception("DB 닫기 실패")
