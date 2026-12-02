"""네트워크 메시지 계약 (07 네트워크 · 메시지 형식, 10 데이터베이스 · 네트워크 메시지 추가).

모든 메시지는 한 줄에 JSON 하나이고 같은 봉투를 쓴다.

    {"v": 1, "type": "fire", "seq": 17, "data": {...}}

- 메시지 type 하나 = 데이터클래스 하나. 클래스 속성 ``type``에 이름이 들어 있다.
- ``encode(msg, seq)``는 봉투를 씌워 ``\\n``으로 끝나는 UTF-8 bytes를 만든다.
- ``decode(line)``은 봉투와 필드를 엄격하게 검사하고, 어긋나면 ``ProtocolError``를 던진다.
  (알 수 없는 type, 필드 누락, 모르는 필드, 타입이 다른 값, 버전 불일치, 16 KB 초과)

로컬 대전에서도 같은 데이터클래스를 쓴다. rules.apply는 Command를 받아 Event를 돌려주고,
LocalSession은 직렬화 없이 그대로 전달한다. 온라인에서는 net/이 이 모듈로 직렬화한다.

이 파일을 바꾸려면 계약 에이전트의 검토가 필요하다.
"""

from __future__ import annotations

import json
import math
import types
import typing
from dataclasses import MISSING, dataclass, fields, is_dataclass
from typing import Any, ClassVar, Literal, Union

from core.armor import ArmorHit
from core.curve import CurveBonus
from core.items import ItemDrop, ItemPickup
from core.match_settings import DEFAULT as DEFAULT_SETTINGS, MatchSettings
from core.types import FormulaError, Impact, ShotSpec, TankState, Vec3

# 프로토콜 버전. 봉투의 v가 이것과 다르면 호스트가 error {code: "version"}을 보내고 끊는다.
PROTOCOL_VERSION = 1

# 한 줄 최대 크기 (줄바꿈 문자 제외, UTF-8 bytes 기준)
MAX_LINE_BYTES = 16 * 1024


class ProtocolError(Exception):
    """메시지가 형식에 맞지 않을 때 던지는 예외.

    code 값:
    - ``too_long``: 한 줄이 16 KB를 넘음
    - ``json``: JSON이 아니거나 UTF-8이 아님
    - ``envelope``: 봉투(v, type, seq, data) 구조가 틀림
    - ``version``: 프로토콜 버전이 다름
    - ``unknown_type``: 등록되지 않은 type
    - ``missing_field``: 필수 필드 누락
    - ``unknown_field``: 정의되지 않은 필드
    - ``bad_value``: 필드 값의 타입이나 범위가 틀림 (nan, inf 포함)
    """

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 보조 데이터 (메시지 안에 들어가는 작은 구조)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Damage:
    """발사 한 번으로 탱크 하나가 받은 피해."""

    id: int          # 탱크 id
    amount: int      # 받은 피해량
    hp: int          # 피해를 받은 뒤 남은 HP


@dataclass(frozen=True)
class LevelProgress:
    """플레이어의 레벨별 전적 (profile 메시지용)."""

    level: int
    wins: int
    losses: int


@dataclass(frozen=True)
class MatchSummary:
    """최근 판 한 줄 요약 (stats 메시지용)."""

    match_id: int
    level_id: int
    won: bool
    ended_at: str    # ISO 8601 UTC


@dataclass(frozen=True)
class MatchRecord:
    """대전 기록 한 줄 (history 메시지용). 결과는 이 플레이어 입장."""

    match_id: int
    ended_at: str                # ISO 8601 UTC
    level_id: int
    result: str                  # 'win', 'loss', 'draw'
    reason: str                  # 'hp', 'forfeit', 'disconnect'
    opponents: tuple[str, ...]   # 상대 닉네임
    xp_gain: int
    shots: int                   # 승인된 발사 수
    hits: int                    # 그중 탱크에 맞은 수
    damage: int                  # 준 피해 합
    mode: str = "duel"           # 'duel', 'ffa', 'team' (S-034)
    ranked: bool = True          # False면 커스텀 방 (MMR, 경험치 없음)
    mmr_delta: int = 0           # 이 판의 MMR 변화
    place: int = 0               # 순위 (1이 가장 좋음), 모르면 0


@dataclass(frozen=True)
class FuncCount:
    """자주 쓴 함수와 사용 횟수 (stats 메시지용)."""

    name: str
    count: int


# ---------------------------------------------------------------------------
# 클라이언트 → 호스트
# ---------------------------------------------------------------------------
# Ready, Drive, Aim, Fire, FlightDone은 rules.apply가 받는 Command이기도 하다.
# 모든 Command는 player_id를 가진다. 온라인에서는 클라이언트가 welcome에서 받은
# 자기 id를 넣어 보내지만, 호스트는 이 값을 믿지 않고 접속별 id로 덮어쓴다.


@dataclass(frozen=True)
class Hello:
    """접속 직후 첫 메시지. 재접속이면 token을 넣는다."""

    type: ClassVar[str] = "hello"
    name: str
    version: str                 # 클라이언트 코드 버전 (git 커밋 앞 7자리 등)
    token: str | None = None     # 재접속 때만
    session: str | None = None   # 로그인 세션 (S-030). 비밀번호가 있는 닉네임은 이것이 맞아야 들어온다
    mode: str = ""               # 'duel', 'ffa', 'team' (S-034). 빈 값이면 호스트 기본 모드
    room: str = ""               # 커스텀 방: ""이면 공개 매칭, "new"면 새 방 만들기, 그 밖에는 방 코드로 들어가기
    friendly_fire: bool = True   # 새 커스텀 방의 아군 피해 (팀전에서만 의미 있음)
    same_level: bool = False     # 공개 매칭에서 레벨이 같은 사람하고만 묶기 (S-059). 끄면 예전처럼 레벨 차를 넓혀 간다
    party: str = ""              # 파티 매칭표 (S-071, party_go에서 받은 값). 있으면 파티원과 같은 팀으로 2대2 공개 매칭


@dataclass(frozen=True)
class Ready:
    """로비에서 준비 완료."""

    type: ClassVar[str] = "ready"
    player_id: int


@dataclass(frozen=True)
class RoomReady:
    """커스텀 방 대기실에서 준비 완료(True)나 준비 취소(False) (S-068).

    방이 가득 차고 모두 준비 완료면 판이 시작된다. 판 안의 ready(Ready)와는 다른 메시지다.
    """

    type: ClassVar[str] = "room_ready"
    ready: bool


@dataclass(frozen=True)
class RoomSettings:
    """커스텀 방의 판 설정 바꾸기 (S-068). 방장만 보낼 수 있다.

    호스트는 값을 고를 수 있는 값으로 다시 맞추고(match_settings.clamp), 바뀌면 모두의 준비를 푼다.
    """

    type: ClassVar[str] = "room_settings"
    settings: MatchSettings


@dataclass(frozen=True)
class RoomStart:
    """커스텀 방 방장의 '게임 시작' (S-076). 방장만 보낼 수 있다.

    방장은 준비 완료를 누르지 않는다. 정원이 차고 방장을 뺀 모두가 준비 완료일 때만 받아들이고,
    그 전에는 not_ready 오류로 거절한다. 예전(S-068)처럼 모두 준비하면 저절로 시작하지는 않는다.
    """

    type: ClassVar[str] = "room_start"


@dataclass(frozen=True)
class RoomMode:
    """커스텀 방의 대전 모드 바꾸기 (S-076). 방장만 보낼 수 있다.

    방을 만든 뒤에도 대기실에서 1대1, 4인 개인전, 2대2 팀전을 오갈 수 있다. 이미 들어온 사람이
    새 모드 정원보다 많으면 호스트가 거절한다(room_too_many). 바뀌면 모두의 준비를 푼다.
    friendly_fire는 2대2 팀전에서만 의미가 있다.
    """

    type: ClassVar[str] = "room_mode"
    mode: str                    # 'duel', 'ffa', 'team'
    friendly_fire: bool = True


@dataclass(frozen=True)
class Drive:
    """차체 이동과 회전. 20 Hz로 보낸다."""

    type: ClassVar[str] = "drive"
    player_id: int
    throttle: float              # -1 ~ 1 (전진 +)
    steer: float                 # -1 ~ 1 (반시계 +)
    dt: float                    # 초, 0.1 이하만 유효
    seq: int                     # 예측 보정용 입력 번호 (tank_state.ack_seq와 짝)


@dataclass(frozen=True)
class Aim:
    """차체 방향만 따로 바꿀 때 (연료 소모 없음)."""

    type: ClassVar[str] = "aim"
    player_id: int
    yaw: float                   # 도(degree)


@dataclass(frozen=True)
class Turret:
    """포탑 좌우 각과 포신 높낮이를 바꾼다 (방향키, S-041). 연료 소모 없음. 범위 밖 값은 호스트가 자른다."""

    type: ClassVar[str] = "turret"
    player_id: int
    turret: float                # 도. 차체 정면 기준, 반시계(왼쪽) +
    elev: float                  # 도. 위 +


@dataclass(frozen=True)
class Repair:
    """수리 키트로 부서진 부위를 모두 고친다 (R, S-044). 자기 차례, 발사 전에만. 연료를 5 m 쓴다."""

    type: ClassVar[str] = "repair"
    player_id: int


@dataclass(frozen=True)
class Fire:
    """수식 발사. turn_no가 현재 턴과 다르면 중복 발사로 보고 무시한다."""

    type: ClassVar[str] = "fire"
    player_id: int
    shot: ShotSpec
    turn_no: int


@dataclass(frozen=True)
class FlightDone:
    """클라이언트의 비행 애니메이션이 끝났음을 알림."""

    type: ClassVar[str] = "flight_done"
    player_id: int
    turn_no: int


@dataclass(frozen=True)
class Ping:
    """왕복 지연 측정."""

    type: ClassVar[str] = "ping"
    client_time: float


@dataclass(frozen=True)
class Leave:
    """플레이어가 스스로 나간다 (Esc → 나가기, 매칭 취소, 메인 화면으로). 보낸 뒤 클라이언트가 연결을 닫는다.

    연결이 그냥 끊긴 것(재접속을 10초 기다림)과 달리, 판 중이면 호스트가 그 탱크를 바로 격파 처리해
    남은 사람이 곧바로 연결 끊김 승리를 받는다. 이 자리로는 재접속할 수 없고 닉네임도 바로 풀린다.
    """

    type: ClassVar[str] = "leave"


@dataclass(frozen=True)
class StatsRequest:
    """내 통계 요청 (DB)."""

    type: ClassVar[str] = "stats_request"


@dataclass(frozen=True)
class HistoryRequest:
    """닉네임의 프로필과 대전 기록 요청 (메인 화면의 프로필, 대전 기록).

    hello 없이 보낼 수 있어 매칭 대기열에 들어가지 않는다 (ping처럼 조회만 하는 연결).
    """

    type: ClassVar[str] = "history_request"
    nickname: str
    limit: int = 20


@dataclass(frozen=True)
class Signup:
    """회원가입 (S-030). hello 없이 보낸다. 성공하면 account {ok, session}.

    비밀번호는 호스트가 소금(salt)을 친 scrypt 해시로만 저장한다. EC2와의 연결은 TLS로 암호화된다
    (net/tls.py, S-056). 같은 PC 안의 로컬 서버는 평문이지만 이 PC 밖으로 나가지 않는다.
    """

    type: ClassVar[str] = "signup"
    nickname: str
    password: str


@dataclass(frozen=True)
class Login:
    """로그인 (S-030). hello 없이 보낸다. 성공하면 account {ok, session}. 새 로그인은 이전 세션을 끊는다."""

    type: ClassVar[str] = "login"
    nickname: str
    password: str


@dataclass(frozen=True)
class ProfileUpdate:
    """프로필 편집 (S-030). session이 맞아야 한다. 빈 new_password는 비밀번호를 바꾸지 않는다."""

    type: ClassVar[str] = "profile_update"
    nickname: str
    session: str
    new_nickname: str
    intro: str
    color: int
    new_password: str = ""


@dataclass(frozen=True)
class DevSetLevel:
    """개발자 모드: 로그인한 개발자 계정이 자기 레벨을 1~5로 정한다 (S-061). hello 없이 보낸다.

    호스트는 클라이언트를 믿지 않고 DB에서 session이 맞는지, 그 계정의 역할(players.role)이 'dev'인지 확인한다.
    성공하면 account {ok, xp}: xp는 그 레벨이 시작되는 누적 경험치.
    (예전의 열쇠 방식 dev_set_xp는 S-061에서 없앴다.)
    """

    type: ClassVar[str] = "dev_set_level"
    nickname: str
    session: str
    level: int


@dataclass(frozen=True)
class DebugRequest:
    """디버깅 보기 (S-062): 개발자 계정이 디버그 창 자료 하나를 달라고 한다. hello 없이 보낸다.

    what은 "net"(네트워크 현황), "db"(DB 현황), "events"(이벤트 로그) 중 하나.
    query는 events의 거르기 조건 (디버그 창 주소의 쿼리 문자열 그대로, 예: "kind=fire&limit=200").
    호스트는 DevSetLevel과 같이 DB에서 session과 역할(players.role = 'dev')을 확인한 뒤에만 답한다.
    """

    type: ClassVar[str] = "debug_request"
    nickname: str
    session: str
    what: str
    query: str = ""


# 친구와 초대 (19 친구와 초대, S-071) ------------------------------------------------------
# 메뉴에 있는 동안 클라이언트는 게임 연결과 따로 "친구 연결"을 하나 열어 둔다. 첫 메시지가 social_login이고,
# 그 뒤로는 아래 요청만 오간다. 친구 연결은 자리(Slot)를 차지하지 않으므로 매칭이나 판과 섞이지 않는다.


@dataclass(frozen=True)
class SocialLogin:
    """친구 연결 열기. hello 대신 첫 메시지로 보낸다. 로그인 세션이 맞는 계정만 받는다.

    답은 social {action: "social_login", ok}와 friends, party. 같은 계정의 예전 친구 연결은 호스트가 닫는다.
    """

    type: ClassVar[str] = "social_login"
    nickname: str
    session: str


@dataclass(frozen=True)
class PlayerSearch:
    """다른 플레이어 검색 (닉네임 일부, 대소문자 무시). 답은 player_list. 개발자 조회와 달리 누구나 쓴다."""

    type: ClassVar[str] = "player_search"
    query: str


@dataclass(frozen=True)
class FriendRequest:
    """친구 요청 보내기. 상대가 먼저 나에게 요청해 두었으면 바로 친구가 된다."""

    type: ClassVar[str] = "friend_request"
    nickname: str


@dataclass(frozen=True)
class FriendReply:
    """받은 친구 요청에 답하기 (accept가 False면 거절)."""

    type: ClassVar[str] = "friend_reply"
    nickname: str
    accept: bool


@dataclass(frozen=True)
class FriendRemove:
    """친구 끊기, 또는 내가 보낸 요청 취소."""

    type: ClassVar[str] = "friend_remove"
    nickname: str


@dataclass(frozen=True)
class InviteSend:
    """친구 초대. kind가 "party"면 팀(파티)으로 부르기 (함께 2대2 공개 매칭),
    "room"이면 내 커스텀 방(친선전, MMR·경험치 없음)으로 부르기. room에는 그 방 코드.
    """

    type: ClassVar[str] = "invite"
    nickname: str
    kind: str
    room: str = ""


@dataclass(frozen=True)
class InviteReply:
    """받은 초대에 답하기. invite_id는 invite_received의 id."""

    type: ClassVar[str] = "invite_reply"
    invite_id: int
    accept: bool


@dataclass(frozen=True)
class PartyLeave:
    """파티에서 나가기 (파티장이 나가면 다음 사람이 파티장)."""

    type: ClassVar[str] = "party_leave"


@dataclass(frozen=True)
class PartyQueue:
    """파티장이 파티 전원을 2대2 공개 매칭에 넣는다. 호스트는 파티원 모두에게 party_go를 보낸다."""

    type: ClassVar[str] = "party_queue"
    same_level: bool = False


@dataclass(frozen=True)
class PartyKick:
    """파티장이 파티원 한 명을 내보낸다 (S-075). 파티장만 보낼 수 있다."""

    type: ClassVar[str] = "party_kick"
    nickname: str


@dataclass(frozen=True)
class PartyPromote:
    """파티장이 다른 파티원에게 파티장을 넘긴다 (S-075). 파티 매칭 중에는 넘길 수 없다."""

    type: ClassVar[str] = "party_promote"
    nickname: str


@dataclass(frozen=True)
class DevPlayersRequest:
    """개발자 모드 (S-067): 개발자 계정이 플레이어 목록을 본다. hello 없이 보낸다.

    query는 닉네임 일부 (빈 값이면 모두), offset/limit은 쪽 나누기 (limit은 호스트가 1~50으로 자른다).
    호스트는 DevSetLevel과 같이 요청마다 DB에서 session과 역할(players.role = 'dev')을 확인한다.
    답은 dev_player_list.
    """

    type: ClassVar[str] = "dev_players"
    nickname: str
    session: str
    query: str = ""
    offset: int = 0
    limit: int = 20


@dataclass(frozen=True)
class DevPlayerSet:
    """개발자 모드 (S-067): 개발자 계정이 다른 플레이어(target)의 레벨과 MMR을 정한다 (디버깅용).

    level은 1~5 (0이면 그대로), mmr은 0~MMR 상한 (-1이면 그대로). 둘 다 그대로면 거절한다.
    레벨은 그 레벨이 시작되는 경험치로, MMR은 TrueSkill mu로 정한다 (sigma는 그대로).
    호스트는 요청마다 DB에서 session과 역할(dev)을 확인한다. 답은 바뀐 줄 하나가 든 dev_player_list.
    """

    type: ClassVar[str] = "dev_player_set"
    nickname: str
    session: str
    target: str
    level: int = 0
    mmr: int = -1


# ---------------------------------------------------------------------------
# 호스트 → 클라이언트
# ---------------------------------------------------------------------------
# MatchStart, TankStateUpdate, Turn, ShotRejected, ShotFired, MatchOver, ErrorMsg는
# rules.apply가 돌려주는 Event이기도 하다.


@dataclass(frozen=True)
class Welcome:
    """hello에 대한 응답. token은 재접속용으로 클라이언트가 보관한다."""

    type: ClassVar[str] = "welcome"
    player_id: int
    token: str


@dataclass(frozen=True)
class MatchStart:
    """판 시작 (재접속 때도 현재 상태로 다시 보낸다)."""

    type: ClassVar[str] = "match_start"
    seed: int
    level_id: int
    tanks: tuple[TankState, ...]
    turn_player: int
    teams: tuple[int, ...] = ()      # 탱크별 팀 번호 (S-032). 비어 있으면 개인전 (모두 자기 팀)
    friendly_fire: bool = True       # 아군 피해 여부 (팀전에서만 의미 있음)
    settings: MatchSettings = DEFAULT_SETTINGS   # 판 설정 (S-068): 턴 시간, 비용 한도, 연료, 체력


@dataclass(frozen=True)
class TankStateUpdate:
    """움직이는 탱크의 위치 방송 (20 Hz). 메시지 type 이름은 tank_state."""

    type: ClassVar[str] = "tank_state"
    id: int
    pos: Vec3
    yaw: float
    fuel: float
    ack_seq: int                 # 호스트가 마지막으로 반영한 drive.seq
    turret: float = 0.0          # 포탑 각 (도, S-041)
    elev: float = 0.0            # 포신 높낮이 (도, S-041)


@dataclass(frozen=True)
class Turn:
    """새 턴 시작."""

    type: ClassVar[str] = "turn"
    player: int                  # 차례인 탱크 id
    turn_no: int
    deadline: float              # 남은 초 (호스트 시각 기준)
    # 이번 턴 차례인 탱크에 붙은 부위 파손 효과 (14 도탄과 부위 파손). "tracks", "barrel", "turret"
    effects: tuple[str, ...] = ()
    # 비용 이월 (17): 지난 발에서 남긴 비용으로 이번 턴 비용 한도에 더해지는 양. 사용자 확인 뒤 추가 (2026-12-01)
    carry: int = 0


@dataclass(frozen=True)
class ShotRejected:
    """수식 오류나 비용 초과로 발사를 거부함."""

    type: ClassVar[str] = "shot_rejected"
    errors: tuple[FormulaError, ...]


@dataclass(frozen=True)
class ShotFired:
    """발사 승인과 호스트가 계산한 결과. 클라이언트는 impact.t에서 재생을 멈춘다."""

    type: ClassVar[str] = "shot_fired"
    shooter: int
    shot: ShotSpec
    yaw: float                   # 포신의 수평 방향 = 차체 yaw + 포탑 각 (S-041)
    muzzle: Vec3
    cost: int
    impact: Impact
    damages: tuple[Damage, ...]
    # 장갑 판정 결과 (14). 레벨 3 미만이거나 탱크가 아닌 착탄이면 None. 예전 호스트와 맞게 기본값 None
    armor: ArmorHit | None = None
    elev: float = 0.0            # 포신 높낮이 (도, S-041)
    # 궤적 보너스 (16 곡선 + 17 아슬아슬, 링). 도탄이 아닌 직격에만 붙고, 아니면 None. 예전 호스트와 맞게 기본값 None
    curve: CurveBonus | None = None


@dataclass(frozen=True)
class ModuleState:
    """탱크 하나의 부위 파손 상태가 바뀜 (S-044). 맞아서 부서짐, 수리 키트로 고침, 수리 아이템으로 키트가 늘어남.

    broken은 바뀐 뒤 부서져 있는 부위 전체, changed는 이번에 부서지거나 고쳐진 부위.
    """

    type: ClassVar[str] = "module_state"
    id: int                      # 탱크 id
    broken: tuple[str, ...]      # 지금 부서진 부위: "tracks", "barrel", "turret"
    changed: tuple[str, ...]     # 이번에 바뀐 부위
    reason: str                  # "hit" | "repair" | "kit" (수리 아이템을 주워 키트가 늘어남)
    kits: int                    # 남은 수리 키트


@dataclass(frozen=True)
class MatchOver:
    """판 종료. 무승부(동시 HP 0)면 winner는 None.

    팀전이면 winner는 이긴 팀의 탱크 하나(살아남은 첫 탱크), winner_team은 그 팀 번호 (S-032).
    places는 탱크별 순위 (1이 가장 좋음, 같은 값은 공동 순위). MMR 갱신에 쓴다.
    예전 호스트가 보내지 않아도 읽히도록 기본값을 둔다.
    """

    type: ClassVar[str] = "match_over"
    winner: int | None
    winner_team: int | None = None
    places: tuple[int, ...] = ()


@dataclass(frozen=True)
class Pong:
    """ping 응답."""

    type: ClassVar[str] = "pong"
    client_time: float
    host_time: float


@dataclass(frozen=True)
class ErrorMsg:
    """일반 오류 (버전 불일치, 차례 아님 등). 메시지 type 이름은 error."""

    type: ClassVar[str] = "error"
    code: str
    message: str                 # 한국어 안내 문구


@dataclass(frozen=True)
class Profile:
    """welcome 직후 보내는 내 정보 (DB).

    level, xp는 경험치 진행 (core/progression). 옛 호스트가 보내지 않아도 읽히도록 기본값을 둔다.
    """

    type: ClassVar[str] = "profile"
    nickname: str
    progress: tuple[LevelProgress, ...]
    level: int = 1
    xp: int = 0
    mmr: int = 1500              # MMR (TrueSkill mu, S-034)
    mmr_sigma: int = 500         # 불확실도. 300보다 크면 배치 중


@dataclass(frozen=True)
class Stats:
    """stats_request 응답: 최근 10판 요약, 자주 쓴 함수 상위 5개 (DB)."""

    type: ClassVar[str] = "stats"
    recent: tuple[MatchSummary, ...]
    top_funcs: tuple[FuncCount, ...]


@dataclass(frozen=True)
class History:
    """history_request 응답: 프로필 합계와 최근 대전 기록 (DB). 없는 닉네임이면 found=False."""

    type: ClassVar[str] = "history"
    nickname: str
    found: bool
    level: int
    xp: int
    wins: int
    losses: int
    draws: int
    shots: int                   # 승인된 발사 수 (전체)
    hits: int                    # 탱크 명중 수 (전체)
    created_at: str              # 처음 접속한 시각, 없으면 ""
    top_funcs: tuple[FuncCount, ...]
    matches: tuple[MatchRecord, ...]
    intro: str = ""              # 한 줄 소개 (S-030)
    color: int = 0               # 프로필 색 번호 (S-030, client/theme.PROFILE_COLORS)
    has_account: bool = False    # 비밀번호가 있는 계정인지 (S-030)
    mmr: int = 1500              # MMR (TrueSkill mu, S-034)
    mmr_sigma: int = 500         # 불확실도. 300보다 크면 배치 중
    dev: bool = False            # 개발자 계정인지 (S-061, players.role = 'dev'). 클라이언트는 개발자 모드 입구 표시에만 쓴다


@dataclass(frozen=True)
class Account:
    """signup, login, profile_update, dev_set_level의 응답 (S-030, S-061).

    action은 요청 type. ok가 False면 code와 message에 이유. session은 signup, login에서만 (그 밖에는 "").
    nickname은 바뀐 뒤의 닉네임, xp는 dev_set_level에서 정한 경험치 (그 밖에는 -1).
    """

    type: ClassVar[str] = "account"
    action: str
    ok: bool
    nickname: str = ""
    session: str = ""
    code: str = ""
    message: str = ""
    xp: int = -1


@dataclass(frozen=True)
class DebugData:
    """debug_request의 응답 (S-062). 한 줄 16 KB 한도를 넘지 않게 여러 조각으로 나눠 보낸다.

    자료(JSON)를 zlib으로 줄인 뒤 base64로 바꿔 chunk에 나눠 담는다 (net.debug.pack_debug).
    part는 0부터, parts는 전체 조각 수. ok가 False면 조각 없이 code와 message에 이유 (parts = 0).
    """

    type: ClassVar[str] = "debug_data"
    what: str
    ok: bool
    part: int = 0
    parts: int = 0
    chunk: str = ""
    code: str = ""
    message: str = ""


@dataclass(frozen=True)
class DevPlayerRow:
    """dev_player_list의 한 줄: 플레이어 한 명의 요약 (S-067)."""

    nickname: str
    level: int
    xp: int
    mmr: int                     # TrueSkill mu (반올림)
    mmr_sigma: int               # 불확실도 (쉬는 기간만큼 커진 값)
    dev: bool                    # 개발자 계정인지
    has_account: bool            # 비밀번호가 있는 계정인지 (False면 손님 닉네임)
    matches: int                 # 끝난 판 수
    created_at: str


@dataclass(frozen=True)
class DevPlayerList:
    """dev_players, dev_player_set의 응답 (S-067).

    action은 요청 type. ok가 False면 rows 없이 code와 message에 이유.
    total은 query에 맞는 전체 플레이어 수 (dev_player_set이면 1), offset은 요청한 시작 위치.
    """

    type: ClassVar[str] = "dev_player_list"
    action: str
    ok: bool
    rows: tuple[DevPlayerRow, ...] = ()
    total: int = 0
    offset: int = 0
    code: str = ""
    message: str = ""


@dataclass(frozen=True)
class QueueStatus:
    """매칭 대기 중 안내 (07 · 레벨 매칭). 대기열이나 허용 레벨 차이가 바뀔 때 보낸다.

    메시지 type 이름은 queue.
    """

    type: ClassVar[str] = "queue"
    waiting: int                 # 대기열에 있는 사람 수 (나 포함, 같은 모드만)
    level: int                   # 내 레벨
    gap: int                     # 지금 허용하는 레벨 차이
    mode: str = "duel"           # 기다리는 모드 (S-034)
    mmr: int = 1500              # 내 MMR
    mmr_gap: int = -1            # 지금 허용하는 MMR 차이, -1이면 제한 없음


@dataclass(frozen=True)
class Reward:
    """판이 끝난 뒤 내가 얻은 경험치 (DB가 있을 때만). match_over 뒤에 온다."""

    type: ClassVar[str] = "reward"
    xp_gain: int                 # 이번 판에서 얻은 경험치
    xp: int                      # 얻은 뒤 누적 경험치
    level: int                   # 얻은 뒤 레벨
    prev_level: int              # 판 시작 때 레벨 (다르면 레벨 업)
    mmr: int = 0                 # 판이 끝난 뒤 MMR (S-034). ranked가 아니면 그대로
    mmr_delta: int = 0           # 이번 판 MMR 변화
    place: int = 0               # 이번 판 순위 (1이 가장 좋음), 모르면 0
    ranked: bool = True          # False면 커스텀 방 (MMR, 경험치 없음)


@dataclass(frozen=True)
class RoomInfo:
    """커스텀 방 안내 (S-034). 방을 만들거나 누가 들어오고 나갈 때 방 안 모두에게 보낸다.

    메시지 type 이름은 room. 정원이 차고 방장을 뺀 모두가 준비 완료(room_ready)면 방장이
    게임 시작(room_start)을 눌러 판을 연다 (S-068, S-076). 방장의 ready 값은 늘 False다.
    방장이 설정(room_settings)이나 모드(room_mode, S-076)를 바꿀 때도 보낸다.
    """

    type: ClassVar[str] = "room"
    code: str                    # 방 코드 (친구에게 알려 줄 4글자)
    mode: str
    members: tuple[str, ...]     # 들어온 순서 (팀전은 1, 3번째가 A팀, 2, 4번째가 B팀)
    capacity: int
    owner: str
    friendly_fire: bool = True
    # 아래는 S-068 (준비 완료와 판 설정)
    ready: tuple[bool, ...] = ()               # members와 같은 순서로 준비 완료 여부
    settings: MatchSettings = DEFAULT_SETTINGS  # 방장이 고른 판 설정
    auto_level: int = 1                        # 설정 레벨이 '자동'일 때 판 레벨 (참가자 중 가장 낮은 레벨)
    max_level: int = 5                         # 고를 수 있는 가장 높은 레벨 (참가자 모두가 연 레벨)


@dataclass(frozen=True)
class ItemsUpdate:
    """맵 위 아이템과 공격력 증가 상태 전체 (15 아이템 드롭).

    아이템이 떨어지거나, 누가 줍거나, 공격력 증가 턴이 줄 때마다 호스트가 통째로 보낸다.
    통째로 보내므로 재접속한 클라이언트도 이것 하나로 맞춰진다.
    """

    type: ClassVar[str] = "items"
    items: tuple[ItemDrop, ...]          # 지금 맵 위에 있는 아이템 전부
    boosts: tuple[int, ...] = ()         # 탱크별 남은 공격력 증가 턴 (0이면 없음)
    dropped: tuple[int, ...] = ()        # 이번에 새로 떨어진 아이템 id (떨어지는 연출용)
    picked: ItemPickup | None = None     # 방금 주운 것 (없으면 None)


@dataclass(frozen=True)
class PlayerLeft:
    """판 중에 나간 플레이어 (S-034). 재접속 시간이 지나면 그 탱크는 격파된 것으로 보고 판은 계속된다."""

    type: ClassVar[str] = "player_left"
    id: int                      # 탱크 id


@dataclass(frozen=True)
class SocialPlayer:
    """검색 결과나 친구 목록의 한 사람 (S-071).

    relation: "" 아무 관계 없음, "friend" 친구, "sent" 내가 요청을 보냄, "received" 상대가 나에게 요청함, "me" 나.
    status: 친구일 때만 채운다. "offline", "online"(메뉴), "queue"(매칭 대기), "playing"(판 중). 남에게는 "".
    """

    nickname: str
    level: int
    mmr: int
    color: int
    intro: str
    relation: str = ""
    status: str = ""


@dataclass(frozen=True)
class SocialNotice:
    """친구 연결 요청의 결과나 알림 한 줄 (S-071). action은 요청 type 또는 알림 종류."""

    type: ClassVar[str] = "social"
    action: str
    ok: bool
    code: str = ""
    message: str = ""            # 한국어 안내 문구


@dataclass(frozen=True)
class PlayerList:
    """player_search의 답 (최대 20명)."""

    type: ClassVar[str] = "player_list"
    query: str
    players: tuple[SocialPlayer, ...]


@dataclass(frozen=True)
class FriendList:
    """친구 목록 전체 (친구, 보낸 요청, 받은 요청). 관계나 접속 상태가 바뀔 때마다 통째로 보낸다."""

    type: ClassVar[str] = "friends"
    friends: tuple[SocialPlayer, ...]


@dataclass(frozen=True)
class InviteReceived:
    """친구가 나를 초대했다. kind는 "party" 또는 "room". 답은 invite_reply(id)."""

    type: ClassVar[str] = "invite_received"
    id: int
    sender: str
    kind: str
    room: str = ""
    mode: str = ""               # room일 때 방 모드


@dataclass(frozen=True)
class PartyInfo:
    """지금 내 파티 (S-071). members가 비면 파티 없음. 첫 사람이 파티장."""

    type: ClassVar[str] = "party"
    members: tuple[str, ...]
    leader: str = ""


@dataclass(frozen=True)
class PartyGo:
    """파티장이 2대2 공개 매칭을 시작했다. 클라이언트는 hello(mode, party=ticket)로 게임 연결을 연다."""

    type: ClassVar[str] = "party_go"
    ticket: str
    mode: str = "team"
    same_level: bool = False


# ---------------------------------------------------------------------------
# 묶음 타입과 등록표
# ---------------------------------------------------------------------------

# rules.apply가 받는 입력
Command = Union[Ready, Drive, Aim, Turret, Repair, Fire, FlightDone]

# rules.apply가 돌려주는 출력
Event = Union[MatchStart, TankStateUpdate, Turn, ShotRejected, ShotFired, MatchOver, ErrorMsg, PlayerLeft,
              ModuleState, ItemsUpdate]

ClientMessage = Union[Hello, Ready, Drive, Aim, Turret, Repair, Fire, FlightDone, Ping, StatsRequest, HistoryRequest,
                      Signup, Login, ProfileUpdate, DevSetLevel, DebugRequest, Leave, RoomReady, RoomSettings, RoomMode,
                      RoomStart,
                      SocialLogin, PlayerSearch, FriendRequest, FriendReply, FriendRemove, InviteSend, InviteReply,
                      PartyLeave, PartyQueue, PartyKick, PartyPromote, DevPlayersRequest, DevPlayerSet]
HostMessage = Union[
    Welcome, MatchStart, TankStateUpdate, Turn, ShotRejected, ShotFired,
    MatchOver, Pong, ErrorMsg, Profile, Stats, QueueStatus, Reward, History, Account, RoomInfo, PlayerLeft,
    ModuleState,
    ItemsUpdate,
    DebugData,
    SocialNotice, PlayerList, FriendList, InviteReceived, PartyInfo, PartyGo,
    DevPlayerList,
]
Message = Union[ClientMessage, HostMessage]

_CLIENT_CLASSES: tuple[type, ...] = typing.get_args(ClientMessage)
_HOST_CLASSES: tuple[type, ...] = typing.get_args(HostMessage)

# type 이름 → 클래스
MESSAGE_TYPES: dict[str, type] = {cls.type: cls for cls in _CLIENT_CLASSES + _HOST_CLASSES}

# 방향별 type 이름. 호스트는 CLIENT_TYPES 밖의 메시지를 받으면 거부한다.
CLIENT_TYPES: frozenset[str] = frozenset(cls.type for cls in _CLIENT_CLASSES)
HOST_TYPES: frozenset[str] = frozenset(cls.type for cls in _HOST_CLASSES)

assert len(MESSAGE_TYPES) == len(_CLIENT_CLASSES) + len(_HOST_CLASSES), "type 이름 중복"


# ---------------------------------------------------------------------------
# 타입 힌트 기반 변환기
# ---------------------------------------------------------------------------
# 데이터클래스의 타입 힌트를 읽어 JSON 값과 오간다. 지원하는 힌트:
# int, float, str, bool, None, X | None, Literal[...], tuple[X, ...], tuple[A, B, C],
# list[X], 그리고 데이터클래스. 그 밖의 힌트는 계약 작성 실수이므로 TypeError.

_HINT_CACHE: dict[type, dict[str, Any]] = {}


def _hints(cls: type) -> dict[str, Any]:
    """데이터클래스 필드의 실제 타입 힌트 (문자열 주석을 풀어서) 를 캐시해 돌려준다."""
    if cls not in _HINT_CACHE:
        _HINT_CACHE[cls] = typing.get_type_hints(cls)
    return _HINT_CACHE[cls]


def _to_json(value: Any, hint: Any) -> Any:
    """파이썬 값을 JSON에 넣을 수 있는 값으로 바꾼다. 타입이 맞는지도 같이 확인한다."""
    origin = typing.get_origin(hint)

    # X | None, Union[...]: 맞는 쪽을 찾아 변환
    if origin in (Union, types.UnionType):
        for arg in typing.get_args(hint):
            try:
                return _to_json(value, arg)
            except (ProtocolError, TypeError):
                continue
        raise ProtocolError("bad_value", f"{value!r}는 {hint}에 맞지 않습니다")
    if hint is type(None):
        if value is not None:
            raise ProtocolError("bad_value", f"{value!r}는 None이어야 합니다")
        return None
    if origin is Literal:
        if value not in typing.get_args(hint):
            raise ProtocolError("bad_value", f"{value!r}는 {typing.get_args(hint)} 중 하나여야 합니다")
        return value
    if origin in (tuple, list):
        if not isinstance(value, (tuple, list)):
            raise ProtocolError("bad_value", f"{value!r}는 목록이어야 합니다")
        return [_to_json(v, h) for v, h in zip(value, _item_hints(hint, len(value)))]
    if is_dataclass(hint):
        if not isinstance(value, hint):
            raise ProtocolError("bad_value", f"{value!r}는 {hint.__name__}이어야 합니다")
        return _dataclass_to_json(value)
    return _check_scalar(value, hint)


def _from_json(obj: Any, hint: Any, path: str) -> Any:
    """JSON 값을 타입 힌트에 맞는 파이썬 값으로 되돌린다. 목록은 tuple로 만든다."""
    origin = typing.get_origin(hint)

    if origin in (Union, types.UnionType):
        for arg in typing.get_args(hint):
            try:
                return _from_json(obj, arg, path)
            except ProtocolError:
                continue
        raise ProtocolError("bad_value", f"{path}: {obj!r}는 {hint}에 맞지 않습니다")
    if hint is type(None):
        if obj is not None:
            raise ProtocolError("bad_value", f"{path}: null이어야 합니다")
        return None
    if origin is Literal:
        if obj not in typing.get_args(hint) or isinstance(obj, bool):
            raise ProtocolError("bad_value", f"{path}: {obj!r}는 {typing.get_args(hint)} 중 하나여야 합니다")
        return obj
    if origin in (tuple, list):
        if not isinstance(obj, list):
            raise ProtocolError("bad_value", f"{path}: 목록이어야 합니다")
        items = [
            _from_json(v, h, f"{path}[{i}]")
            for i, (v, h) in enumerate(zip(obj, _item_hints(hint, len(obj), path)))
        ]
        return items if origin is list else tuple(items)
    if is_dataclass(hint):
        if not isinstance(obj, dict):
            raise ProtocolError("bad_value", f"{path}: 객체여야 합니다")
        return _dataclass_from_json(hint, obj, path)
    try:
        return _check_scalar(obj, hint)
    except ProtocolError as exc:
        raise ProtocolError(exc.code, f"{path}: {exc.message}") from None


def _item_hints(hint: Any, n: int, path: str = "") -> list[Any]:
    """tuple[X, ...], tuple[A, B, C], list[X]의 원소별 힌트 목록을 만든다.

    고정 길이 tuple은 길이가 다르면 ProtocolError.
    """
    args = typing.get_args(hint)
    if typing.get_origin(hint) is list or (len(args) == 2 and args[1] is Ellipsis):
        return [args[0]] * n
    if len(args) != n:
        raise ProtocolError("bad_value", f"{path}: 원소가 {len(args)}개여야 합니다 (받은 것 {n}개)")
    return list(args)


def _check_scalar(value: Any, hint: Any) -> Any:
    """int, float, str, bool 값을 검사한다.

    - bool은 int의 하위 클래스라서 int/float 자리에 True가 들어오지 않게 따로 막는다.
    - float 자리에는 int도 받고 float로 바꾼다 (JSON에서 1.0이 1로 올 수 있음).
    - nan, inf는 JSON 표준이 아니고 시뮬레이션을 망가뜨리므로 거부한다.
    """
    if hint is bool:
        if isinstance(value, bool):
            return value
    elif hint is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif hint is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(value):
                raise ProtocolError("bad_value", f"{value!r}: 유한한 수여야 합니다")
            return float(value)
    elif hint is str:
        if isinstance(value, str):
            return value
    else:
        raise TypeError(f"protocol이 지원하지 않는 타입 힌트: {hint!r}")
    raise ProtocolError("bad_value", f"{value!r}는 {hint.__name__}이어야 합니다")


def _dataclass_to_json(obj: Any) -> dict[str, Any]:
    """데이터클래스 인스턴스를 dict로 바꾼다 (필드 순서 유지)."""
    hints = _hints(type(obj))
    return {f.name: _to_json(getattr(obj, f.name), hints[f.name]) for f in fields(obj)}


def _dataclass_from_json(cls: type, obj: dict[str, Any], path: str) -> Any:
    """dict를 데이터클래스로 되돌린다. 모르는 필드와 빠진 필수 필드를 거부한다."""
    hints = _hints(cls)
    known = {f.name for f in fields(cls)}
    extra = set(obj) - known
    if extra:
        raise ProtocolError("unknown_field", f"{path}: 정의되지 않은 필드 {sorted(extra)}")
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        if f.name in obj:
            kwargs[f.name] = _from_json(obj[f.name], hints[f.name], f"{path}.{f.name}")
        elif f.default is MISSING and f.default_factory is MISSING:
            raise ProtocolError("missing_field", f"{path}: 필수 필드 '{f.name}'가 없습니다")
    return cls(**kwargs)


# ---------------------------------------------------------------------------
# 공개 함수
# ---------------------------------------------------------------------------


def encode(msg: Message, seq: int = 0) -> bytes:
    """메시지를 봉투에 넣어 한 줄 JSON bytes (끝에 \\n) 로 만든다.

    seq는 보내는 쪽이 메시지마다 1씩 올리는 번호다 (중복 처리용).
    16 KB를 넘거나 필드 값이 타입과 맞지 않으면 ProtocolError.
    """
    cls = type(msg)
    if MESSAGE_TYPES.get(getattr(cls, "type", None)) is not cls:
        raise ProtocolError("unknown_type", f"등록되지 않은 메시지 클래스: {cls.__name__}")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ProtocolError("envelope", f"seq는 0 이상의 정수여야 합니다: {seq!r}")
    envelope = {"v": PROTOCOL_VERSION, "type": cls.type, "seq": seq, "data": _dataclass_to_json(msg)}
    # ensure_ascii=False: 한글 이름을 그대로 UTF-8로 보낸다.
    # allow_nan=False: 혹시 남은 nan이 있으면 여기서 ValueError가 난다.
    text = json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    raw = text.encode("utf-8")
    if len(raw) > MAX_LINE_BYTES:
        raise ProtocolError("too_long", f"메시지가 {len(raw)} bytes로 한도 {MAX_LINE_BYTES}를 넘습니다")
    return raw + b"\n"


def decode_envelope(line: bytes | str) -> tuple[int, Message]:
    """한 줄을 읽어 (seq, 메시지)를 돌려준다. 형식이 틀리면 ProtocolError."""
    if isinstance(line, str):
        line = line.encode("utf-8")
    # 줄 끝의 \n, \r\n은 떼고 검사한다.
    line = line.rstrip(b"\r\n")
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError("too_long", f"한 줄이 {len(line)} bytes로 한도 {MAX_LINE_BYTES}를 넘습니다")
    try:
        # nan, Infinity 같은 비표준 상수는 받지 않는다.
        env = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("json", f"JSON이 아닙니다: {exc}") from None

    if not isinstance(env, dict) or set(env) != {"v", "type", "seq", "data"}:
        raise ProtocolError("envelope", "봉투는 v, type, seq, data 네 필드여야 합니다")
    if env["v"] != PROTOCOL_VERSION or isinstance(env["v"], bool):
        raise ProtocolError("version", f"프로토콜 버전이 다릅니다 (받은 것 {env['v']!r}, 기대 {PROTOCOL_VERSION})")
    seq = env["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ProtocolError("envelope", f"seq는 0 이상의 정수여야 합니다: {seq!r}")
    cls = MESSAGE_TYPES.get(env["type"]) if isinstance(env["type"], str) else None
    if cls is None:
        raise ProtocolError("unknown_type", f"알 수 없는 메시지 type: {env['type']!r}")
    if not isinstance(env["data"], dict):
        raise ProtocolError("envelope", "data는 객체여야 합니다")
    return seq, _dataclass_from_json(cls, env["data"], cls.type)


def decode(line: bytes | str) -> Message:
    """한 줄을 읽어 메시지 데이터클래스로 되돌린다. 형식이 틀리면 ProtocolError."""
    return decode_envelope(line)[1]


def _reject_constant(name: str) -> Any:
    """json.loads가 NaN, Infinity, -Infinity를 만나면 부른다. 전부 거부한다."""
    raise ProtocolError("bad_value", f"JSON 비표준 상수 {name}는 쓸 수 없습니다")
