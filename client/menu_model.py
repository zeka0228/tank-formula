"""메인 화면의 데이터와 문구 (06 렌더링과 UI · 메인 화면). ursina 없이 테스트한다.

- ClientConfig: 이 PC에 남기는 설정과 마지막으로 받은 내 정보 (data/client.json).
  경험치의 원본은 호스트 DB다. 여기 값은 메인 화면에 보여 주기 위한 사본이고,
  온라인에 접속할 때마다 호스트가 보낸 profile, reward로 덮어쓴다.
- 함수 도감 항목, 경험치 막대와 결과 문구.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from apppaths import APP_ROOT
from client import audio
from client.hangul import HANGUL_CHARS
from core import progression
from core.levels import LEVELS, MAX_LEVEL, MIN_LEVEL, get_level

# 설정 파일은 쓰기 위치에 둔다: 저장소 루트, exe로 켰으면 exe 옆 (apppaths)
ROOT = APP_ROOT
CONFIG_PATH = ROOT / "data" / "client.json"

# 닉네임: 2~16자. 입력기를 끄고 쓰므로 (B-008) 영문, 숫자, _, - 만 받는다
NICK_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
NICK_MIN, NICK_MAX = 2, 16
HOST_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789.-:"
# 비밀번호에 쓸 수 있는 글자: 출력 가능한 ASCII (게임 창은 입력기를 꺼 둔다, B-008)
PASSWORD_CHARS = "".join(chr(c) for c in range(33, 127))
# 소개: 출력 가능한 ASCII + 한글. 한글은 입력기 대신 게임 안 두벌식 조합기로 친다 (S-064, client/hangul.py)
INTRO_CHARS = "".join(chr(c) for c in range(32, 127)) + HANGUL_CHARS
PASSWORD_MIN, PASSWORD_MAX = 4, 64    # net/db.py와 같은 값
INTRO_MAX = 40
VOLUME_STEP = 0.1


@dataclass
class ClientConfig:
    """이 PC의 설정과 마지막으로 알고 있는 내 레벨. 모르는 키나 틀린 값은 기본값으로 둔다."""

    nickname: str = ""
    host: str = "127.0.0.1"
    port: int = 7777
    xp: int = 0                    # 마지막으로 호스트에게 받은 누적 경험치 (표시용 사본)
    muted: bool = False
    bgm_volume: float = 1.0        # 0~1, 기본 음량에 곱한다
    sfx_volume: float = 1.0
    bgm_track: str = audio.BGM     # 고른 BGM의 파일 이름 (client.audio.BGM_TRACKS)
    show_fps: bool = False
    mute_in_background: bool = True  # 창이 뒤로 가면 소리 끄기 (S-023). 설정 화면 스위치로 끌 수 있다 (B-022)
    local_level: int = 1           # 오프라인 대전에서 마지막으로 고른 레벨 (예전 이름 "로컬 대전", 키는 그대로)
    ai_level: int = 1              # AI 대전에서 마지막으로 고른 레벨 (18)
    ai_difficulty: str = "normal"  # AI 대전에서 마지막으로 고른 난이도 'easy', 'normal', 'hard'
    local_preview: str = "auto"    # 오프라인 대전 궤적 미리보기 방식 (S-063). "auto"면 레벨대로
    ai_preview: str = "auto"       # AI 대전 궤적 미리보기 방식 (S-063)
    session: str = ""              # 로그인 세션 (S-030). 비밀번호가 아니라 호스트가 준 무작위 값. 빈 값이면 로그아웃 상태
    color: int = 0                 # 프로필 색 번호 사본 (theme.PROFILE_COLORS)
    match_mode: str = "duel"       # 매칭 화면에서 마지막으로 고른 모드 'duel', 'ffa', 'team' (S-034)
    mmr: int = 1500                # 마지막으로 호스트에게 받은 MMR (표시용 사본)
    room_code: str = ""            # 마지막으로 입력한 커스텀 방 코드
    same_level: bool = False       # 공개 매칭에서 레벨 다른 사람과 매칭하지 않기 (S-059)
    # 접속 대상 (S-051): "ec2" 또는 "local". 위의 host~mmr은 지금 대상의 값이고,
    # 다른 대상의 계정(닉네임, 세션, 경험치 사본)은 profiles에 따로 둔다. EC2 DB와 로컬 DB의 계정은 서로 다르기 때문
    target: str = ""
    profiles: dict = field(default_factory=dict)

    @property
    def level(self) -> int:
        """경험치로 계산한 레벨."""
        return progression.level_for_xp(self.xp)

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "ClientConfig":
        """파일에서 읽는다. 없거나 깨졌으면 기본값 (게임은 멈추지 않는다)."""
        cfg = cls()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cfg
        if not isinstance(raw, dict):
            return cfg
        for f in fields(cls):
            if f.name not in raw:
                continue
            value = raw[f.name]
            default = getattr(cfg, f.name)
            # 타입이 맞는 값만 받는다 (bool은 int의 하위 타입이라 따로 본다)
            if isinstance(default, dict):
                ok = isinstance(value, dict)
            elif isinstance(default, bool):
                ok = isinstance(value, bool)
            elif isinstance(default, float):
                ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            elif isinstance(default, int):
                ok = isinstance(value, int) and not isinstance(value, bool)
            else:
                ok = isinstance(value, str)
            if ok:
                setattr(cfg, f.name, float(value) if isinstance(default, float) else value)
        cfg.clamp()
        return cfg

    def clamp(self) -> None:
        """범위를 벗어난 값을 바로잡는다."""
        self.xp = max(0, self.xp)
        self.port = self.port if 1 <= self.port <= 65535 else 7777
        self.bgm_volume = round(min(1.0, max(0.0, self.bgm_volume)), 2)
        self.sfx_volume = round(min(1.0, max(0.0, self.sfx_volume)), 2)
        self.bgm_track = self.bgm_track if self.bgm_track in audio.bgm_names() else audio.BGM
        self.local_level = min(MAX_LEVEL, max(MIN_LEVEL, self.local_level))
        self.ai_level = min(MAX_LEVEL, max(MIN_LEVEL, self.ai_level))
        self.ai_difficulty = self.ai_difficulty if self.ai_difficulty in AI_DIFFICULTIES else "normal"
        self.local_preview = self.local_preview if self.local_preview in PREVIEW_CHOICES else "auto"
        self.ai_preview = self.ai_preview if self.ai_preview in PREVIEW_CHOICES else "auto"
        self.color = self.color if 0 <= self.color < 6 else 0   # theme.PROFILE_COLORS 개수
        self.match_mode = self.match_mode if self.match_mode in MODE_NAMES else "duel"
        self.room_code = "".join(c for c in self.room_code.upper() if c.isalnum())[:8]
        self.target = self.target if self.target in TARGETS else ""
        self.profiles = {k: v for k, v in self.profiles.items() if k in TARGETS and isinstance(v, dict)}

    def use_target(self, kind: str, host: str, port: int) -> None:
        """접속 대상을 바꾼다 (S-051). 지금 대상의 계정 값을 profiles에 넣어 두고, 새 대상의 값을 꺼낸다.

        같은 대상이면 주소만 바꾼다. 처음 쓰는 대상이면 로그아웃 상태로 시작한다 (닉네임은 입력칸에 미리 채우려고 남긴다).
        예전 설정 파일(target 없음)은 저장된 주소로 대상을 짐작한다.
        """
        if kind not in TARGETS:
            raise ValueError(f"모르는 접속 대상: {kind}")
        if not self.target:
            self.target = "local" if self.host.strip().lower() in LOOPBACK else "ec2"
        if kind != self.target:
            self.profiles[self.target] = {k: getattr(self, k) for k in PROFILE_KEYS}
            saved = self.profiles.get(kind, {})
            fresh = ClientConfig()
            for k in PROFILE_KEYS:
                value = saved.get(k, getattr(fresh, k))
                if k == "nickname" and k not in saved:
                    value = self.nickname
                if isinstance(value, type(getattr(fresh, k))) and not isinstance(value, bool):
                    setattr(self, k, value)
                else:
                    setattr(self, k, getattr(fresh, k))
            self.target = kind
        self.host, self.port = host, port
        self.clamp()

    def saved_ec2(self) -> tuple[str, int] | None:
        """이 PC가 마지막으로 쓴 EC2 주소 (없으면 None). 시작할 때 EC2 후보로 쓴다."""
        if self.target == "ec2" or (not self.target and self.host.strip().lower() not in LOOPBACK):
            return (self.host, self.port) if self.host else None
        p = self.profiles.get("ec2", {})
        host, port = p.get("host"), p.get("port", 7777)
        return (host, port) if isinstance(host, str) and host and isinstance(port, int) else None

    def save(self, path: Path = CONFIG_PATH) -> bool:
        """파일에 쓴다. 실패하면 False (읽기 전용 폴더 등)."""
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError:
            return False


TARGETS = ("ec2", "local")
TARGET_NAMES = {"ec2": "온라인 서버 (EC2)", "local": "로컬 서버 (이 PC)"}
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def server_text(cfg: "ClientConfig", dev: bool = False) -> str:
    """플레이어에게 보여 줄 접속 서버 이름 (S-055).

    주소는 게임이 server.json과 EC2 응답 확인으로 정하므로(S-051) 플레이어가 고칠 일이 없다.
    그래서 화면에는 서버 종류만 보이고, IP와 포트는 개발자 계정으로 로그인했을 때(S-061)만 붙인다.
    """
    kind = cfg.target or ("local" if cfg.host.strip().lower() in LOOPBACK else "ec2")
    name = TARGET_NAMES[kind]
    return f"{name}  {cfg.host}:{cfg.port}" if dev else name


# 접속 대상마다 따로 두는 값 (호스트 주소와 그 호스트 DB에 있는 내 계정)
PROFILE_KEYS = ("host", "port", "nickname", "session", "xp", "color", "mmr")


def nickname_error(nick: str) -> str | None:
    """닉네임이 틀렸으면 안내 문구, 맞으면 None."""
    if not NICK_MIN <= len(nick) <= NICK_MAX:
        return f"닉네임은 {NICK_MIN}~{NICK_MAX}자로 적어 주세요"
    if any(c not in NICK_CHARS for c in nick):
        return "닉네임은 영문, 숫자, _, - 만 쓸 수 있습니다"
    return None


def parse_address(text: str, default_port: int = 7777) -> tuple[str, int] | None:
    """'주소' 또는 '주소:포트'를 (주소, 포트)로. 틀리면 None."""
    text = text.strip()
    m = re.fullmatch(r"([A-Za-z0-9.\-]+)(?::(\d{1,5}))?", text)
    if not m:
        return None
    port = int(m.group(2)) if m.group(2) else default_port
    if not 1 <= port <= 65535:
        return None
    return m.group(1), port


def wrap(text: str, width: int) -> str:
    """띄어쓰기 기준으로 한 줄이 width 글자를 넘지 않게 줄을 바꾼다 (한 단어가 더 길면 그대로 둔다)."""
    lines: list[str] = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            if line and len(line) + 1 + len(word) > width:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}" if line else word
        lines.append(line)
    return "\n".join(lines)


def local_levels(xp: int, dev: bool = False) -> list[int]:
    """오프라인 대전과 AI 대전에서 고를 수 있는 레벨: 경험치로 연 레벨까지. 개발 모드면 전부."""
    top = MAX_LEVEL if dev else progression.level_for_xp(xp)
    return list(range(MIN_LEVEL, top + 1))


def allowed_local_level(level: int, xp: int, dev: bool = False) -> int:
    """오프라인 대전과 AI 대전을 시작할 레벨을 확정한다 (B-018).

    잠긴 레벨 버튼이 눌려도, client.json에 잠긴 레벨이 남아 있어도 열린 레벨로만 시작하게 하는 마지막 관문.
    열린 레벨이면 그대로, 아니면 연 레벨 중 가장 높은 것을 돌려준다.
    """
    allowed = local_levels(xp, dev)
    return level if level in allowed else allowed[-1]


# ---------------------------------------------------------------------------
# 궤적 미리보기 고르기 (S-063): 오프라인·AI 대전에서만. 온라인 대전은 늘 레벨대로("auto")
# ---------------------------------------------------------------------------

# "auto" = 레벨대로 (Lv1~2 전체, Lv3 앞 30%, Lv4 미니맵만, Lv5 없음). 나머지 키는 input_panel.PREVIEW_RATIOS와 같다
PREVIEW_CHOICES = ("auto", "full", "partial", "topdown", "none")
PREVIEW_NAMES = {"auto": "레벨대로", "full": "전체", "partial": "앞 30%", "topdown": "미니맵만", "none": "없음"}
_PREVIEW_TEXT = {
    "full": "포탄이 날아갈 길을 끝까지 주황 점선으로 보여 줍니다 (원래 Lv1~2 방식).",
    "partial": "앞 30%만 진하게, 나머지는 흐리게 보여 줍니다 (원래 Lv3 방식).",
    "topdown": "3D 화면에는 그리지 않고 미니맵에 위에서 본 모습만 보여 줍니다 (원래 Lv4 방식).",
    "none": "궤적을 전혀 보여 주지 않습니다 (원래 Lv5 방식).",
}
_LEVEL_PREVIEW = {1: "full", 2: "full", 3: "partial", 4: "topdown", 5: "none"}   # input_panel.preview_mode와 같은 표


def preview_text(choice: str, level: int) -> str:
    """미리보기 고르기 아래 설명 한 줄. "레벨대로"면 지금 고른 레벨에서 실제로 어떻게 보이는지 덧붙인다."""
    if choice == "auto":
        real = _LEVEL_PREVIEW.get(level, "none")
        return f"레벨대로: Lv{level}에서는 '{PREVIEW_NAMES[real]}' 방식입니다. 온라인 대전은 늘 이 규칙을 따릅니다."
    return _PREVIEW_TEXT.get(choice, "")


# ---------------------------------------------------------------------------
# AI 대전 (18)
# ---------------------------------------------------------------------------

# 난이도 키와 이름. core.ai.DIFFICULTIES와 같은 값 (메뉴가 sympy를 쓰는 core.ai를 import하지 않게 따로 둔다)
AI_DIFFICULTIES = ("easy", "normal", "hard")
AI_DIFFICULTY_NAMES = {"easy": "쉬움", "normal": "보통", "hard": "어려움"}
_AI_TEXT = {
    "easy": "쉬움: 직선과 포물선만 쓰고 조준이 많이 흔들립니다. 막혔을 때만 자리를 옮기고, 수리하지 않습니다.",
    "normal": "보통: 레벨 3까지의 곧은 식을 골라 쓰고, 쏠 곳이 없으면 자리를 옮깁니다. 부서지면 수리합니다.",
    "hard": "어려움: 그 레벨의 모든 식(옆으로 휘는 식, 구간 함수)을 견주어 피해가 가장 큰 것을 고르고, "
            "HP가 낮은 적을 노리며 아이템도 주우러 갑니다.",
}


def ai_difficulty_text(key: str, level: int) -> str:
    """AI 대전 화면의 난이도 설명 한 줄. 레벨 1, 2는 휘는 식이 없어서 어려움 설명을 줄인다."""
    text = _AI_TEXT.get(key, "")
    if key == "hard" and level < 4:
        text = "어려움: 그 레벨의 모든 식을 견주어 피해가 가장 큰 것을 고르고, 조준이 거의 흔들리지 않습니다. " \
               "HP가 낮은 적을 노리며 아이템도 주우러 갑니다."
    return text


# ---------------------------------------------------------------------------
# 경험치 막대와 문구
# ---------------------------------------------------------------------------


def level_title(level: int) -> str:
    """'Lv 2 포물선'."""
    return f"Lv {level} {get_level(level).name}"


def xp_text(xp: int) -> str:
    """막대 옆 글: '50 / 250 XP' 또는 최고 레벨이면 '1300 XP · 최고 레벨'."""
    bar = progression.xp_bar(xp)
    if bar.span is None:
        return f"{bar.xp} XP · 최고 레벨"
    return f"{bar.into} / {bar.span} XP"


def next_unlock_text(xp: int) -> str:
    """'다음 레벨 (150 XP 남음): 삼각함수 · sin, cos'. 최고 레벨이면 모든 함수가 열렸다고."""
    bar = progression.xp_bar(xp)
    if bar.to_next is None:
        return "모든 함수가 열렸습니다"
    nxt = ENCYCLOPEDIA[bar.level]   # 다음 레벨 항목 (인덱스 = 레벨 - 1 + 1)
    return f"다음 레벨까지 {bar.to_next} XP · {nxt.name}: {nxt.short}"


def unlocked_text(level: int) -> str:
    """지금 쓸 수 있는 것 한 줄 요약."""
    spec = get_level(level)
    parts = ["+ - * /", "t"]
    if spec.allow_pow:
        parts.append("**")
    parts += sorted(spec.funcs)
    if spec.allow_z:
        parts.append("z(t)")
    if spec.allow_piecewise:
        parts.append("if-else")
    return " ".join(parts)


def reward_lines(xp_gain: int, xp: int, level: int, prev_level: int, outcome: str,
                 mmr: int = 0, mmr_delta: int = 0, ranked: bool = True) -> list[str]:
    """판이 끝난 뒤 결과 창 문구. outcome은 '승리', '패배', '무승부', '2등' 등.

    mmr이 있으면 MMR 변화 줄을 더한다 (S-034). 커스텀 방(ranked False)은 바뀌지 않았다고 알린다.
    """
    if not ranked:
        return [f"{outcome} · 커스텀 방", "커스텀 방은 MMR과 경험치가 바뀌지 않습니다"]
    lines = [f"+{xp_gain} XP ({outcome})"]
    if mmr:
        lines.append(f"MMR {mmr} ({mmr_delta:+d})")
    if level > prev_level:
        new = ", ".join(ENCYCLOPEDIA[lv - 1].short for lv in range(prev_level + 1, level + 1))
        lines.append(f"레벨 업! {level_title(prev_level)} → {level_title(level)}")
        lines.append(f"새로 열림: {new}")
    else:
        lines.append(f"{level_title(level)} · {xp_text(xp)}")
    return lines


def outcome_for(winner: int | None, my_id: int | None, places: tuple[int, ...] = (),
                teams: tuple[int, ...] = ()) -> str:
    """내 입장에서 판 결과 이름.

    팀전은 내 팀의 승패, 3명 이상 개인전은 순위('1등 승리', '3등'), 1대1은 승리/패배 (S-032).
    """
    if winner is None:
        return "무승부"
    if my_id is None:
        return "판 종료"
    if teams:
        return "승리" if teams[winner] == teams[my_id] else "패배"
    if len(places) > 2 and my_id < len(places):
        return "1등 승리" if places[my_id] == 1 else f"{places[my_id]}등"
    return "승리" if winner == my_id else "패배"


def leave_reason(left: set[int] | frozenset[int], winner: int | None, my_id: int | None,
                 teams: tuple[int, ...] = ()) -> str:
    """판이 누군가 나가서 끝났을 때 결과 창에 띄울 사유 한 줄 (S-077). 아니면 "".

    left는 판을 끝낸 PlayerLeft의 탱크 id들이다 (마지막 발사 뒤에 나간 사람만, app이 모은다).
    나가기 버튼, 10초 넘는 끊김, 긴 끊김 3번 뒤 또 끊김이 모두 호스트에서 같은 PlayerLeft로 오므로
    여기서는 구분하지 않고 "나갔습니다"로 묶는다.
    - 내 편(나 또는 내 팀)이 이겼고 나간 사람이 상대면: "상대방이 나갔습니다" (팀전은 "상대 팀이 나갔습니다")
    - 내 팀이 졌고 나간 사람이 내 팀원이면: "팀원이 나갔습니다"
    - 무승부, 관전/핫시트(my_id None), 나간 사람이 없으면 ""
    """
    if not left or winner is None or my_id is None:
        return ""

    def side(i: int) -> int:
        """같은 편 비교용 번호. 개인전은 탱크 id가 곧 편이다."""
        return teams[i] if teams and i < len(teams) else i

    mine = side(my_id)
    if side(winner) == mine:
        if any(side(i) != mine for i in left):
            return "상대 팀이 나갔습니다" if teams else "상대방이 나갔습니다"
        return ""
    if teams and any(side(i) == mine and i != my_id for i in left):
        return "팀원이 나갔습니다"
    return ""


# 모드 표시 이름 (core/matchmaking.MODES와 같은 키)
MODE_NAMES = {"duel": "1대1", "ffa": "4인 개인전", "team": "2대2 팀전"}
TEAM_NAMES = ("A팀", "B팀", "C팀", "D팀")


def winner_title(winner: int | None, names: list[str], teams: tuple[int, ...] = ()) -> str:
    """판 종료 제목. 팀전이면 'A팀 승리! (cat, dog)', 개인전이면 'cat 승리!'."""
    if winner is None:
        return "무승부"
    if teams:
        team = teams[winner]
        mates = ", ".join(n for i, n in enumerate(names) if teams[i] == team)
        return f"{TEAM_NAMES[team]} 승리! ({mates})"
    return f"{names[winner]} 승리!"


# ---------------------------------------------------------------------------
# 4인 결과 순위표 (S-048)
# ---------------------------------------------------------------------------


class ShotStats:
    """판 하나 동안 탱크별 발사 수, 명중 수, 준 피해를 센다 (결과 창 순위표용).

    클라이언트가 받은 ShotFired만으로 센다 (프로토콜 변경 없음). 나와 같은 팀, 자기 자신에게 준 피해는
    "준 피해"에 넣지 않는다. 명중은 적에게 피해를 1 이상 준 발사 수다.
    판 중간에 재접속하면 그 전 발사는 모른다 (결과 창 아래에 따로 알리지 않는다, 기록은 호스트 DB가 원본).
    """

    def __init__(self) -> None:
        self.shots: dict[int, int] = {}
        self.hits: dict[int, int] = {}
        self.damage: dict[int, int] = {}

    def add(self, shooter: int, damages, teams: tuple[int, ...] = ()) -> None:
        """ShotFired 한 번. damages는 protocol.Damage 목록 (id, amount, hp)."""
        def ally(i: int) -> bool:
            return i == shooter or (bool(teams) and i < len(teams) and shooter < len(teams)
                                    and teams[i] == teams[shooter])

        dealt = sum(d.amount for d in damages if not ally(d.id) and d.amount > 0)
        self.shots[shooter] = self.shots.get(shooter, 0) + 1
        if dealt > 0:
            self.hits[shooter] = self.hits.get(shooter, 0) + 1
            self.damage[shooter] = self.damage.get(shooter, 0) + dealt


@dataclass(frozen=True)
class RankRow:
    """순위표 한 줄."""

    id: int
    place: int
    place_text: str     # '1등', '공동 2등'
    name: str           # 팀전이면 'A팀 · cat'
    hp: int
    damage: int
    hits: int
    shots: int
    me: bool


def rank_rows(names: list[str], places: tuple[int, ...], hp: list[int], stats: ShotStats,
              teams: tuple[int, ...] = (), my_id: int | None = None) -> list[RankRow]:
    """결과 창 순위표. 순위가 좋은 순서, 같은 순위면 준 피해가 큰 순서, 그다음 id 순서.

    places가 비었거나 길이가 안 맞으면(예전 호스트) 남은 HP가 큰 순서로 순위를 매긴다.
    """
    n = len(names)
    if len(places) != n:
        places = tuple(1 + sum(1 for o in hp if o > h) for h in hp)
    rows = []
    for i in range(n):
        # 팀전은 팀원끼리 순위가 늘 같으므로 '공동'을 붙이지 않는다
        tied = not teams and sum(1 for p in places if p == places[i]) > 1
        team = f"{TEAM_NAMES[teams[i]]} · " if teams and i < len(teams) else ""
        rows.append(RankRow(i, places[i], f"{'공동 ' if tied else ''}{places[i]}등", team + names[i],
                            max(0, hp[i]), stats.damage.get(i, 0), stats.hits.get(i, 0), stats.shots.get(i, 0),
                            i == my_id))
    return sorted(rows, key=lambda r: (r.place, -r.damage, r.id))


def rank_cells(row: RankRow) -> tuple[str, str, str, str, str]:
    """순위표 칸 글자: 순위, 이름, 남은 HP, 준 피해, 명중/발사."""
    name = row.name + (" (나)" if row.me else "")
    return (row.place_text, name, "격파" if row.hp <= 0 else str(row.hp), str(row.damage),
            f"{row.hits} / {row.shots}")


RANK_HEADERS = ("순위", "이름", "남은 HP", "준 피해", "명중 / 발사")


def mmr_text(mmr: int, sigma: int | None = None) -> str:
    """MMR 표시. 불확실도가 크면(배치 중) 표시를 붙인다 (core/rating.PROVISIONAL_SIGMA)."""
    from core import rating
    tail = " (배치 중)" if sigma is not None and sigma > rating.PROVISIONAL_SIGMA else ""
    return f"MMR {mmr}{tail}"


# 개발자 모드 플레이어 조회·조정 (S-067) ----------------------------------------------
DEV_PAGE_ROWS = 10        # 플레이어 관리 화면 한 쪽의 줄 수
DEV_MMR_MAX = 5000        # net/db.MMR_MAX와 같은 값 (호스트가 다시 검사한다)
DEV_HEADERS = ("닉네임", "레벨", "경험치", "MMR", "판", "구분")


def dev_row_cols(row) -> tuple[str, ...]:
    """플레이어 관리 표의 한 줄 글 (DEV_HEADERS 순서). row는 protocol.DevPlayerRow."""
    from core import rating
    mmr = f"{row.mmr}" + ("*" if row.mmr_sigma > rating.PROVISIONAL_SIGMA else "")   # *: 배치 중
    kind = "개발자" if row.dev else ("계정" if row.has_account else "손님")
    return (row.nickname, f"Lv{row.level}", str(row.xp), mmr, str(row.matches), kind)


def dev_mmr_value(text: str) -> int | str:
    """MMR 입력칸 글을 검사한다. 맞으면 정수, 틀리면 안내 문구(str)."""
    t = text.strip()
    if not t.isdigit():
        return f"MMR은 0~{DEV_MMR_MAX} 사이 정수로 적어 주세요"
    v = int(t)
    if v > DEV_MMR_MAX:
        return f"MMR은 0~{DEV_MMR_MAX} 사이 정수로 적어 주세요"
    return v


def dev_page_text(offset: int, shown: int, total: int) -> str:
    """플레이어 관리 화면의 쪽 안내 (예: '1~10 / 전체 41명')."""
    if total <= 0 or shown <= 0:
        return "찾은 플레이어 없음"
    return f"{offset + 1}~{offset + shown} / 전체 {total}명"


def queue_line(q) -> str:
    """매칭 대기 안내 한 줄. q는 protocol.QueueStatus."""
    # 허용 폭은 10초마다 80씩 넓어지는 어림값이라 "약"을 붙인다 (S-059)
    gap = "제한 없음" if q.mmr_gap < 0 else f"약 ±{q.mmr_gap}"
    return (f"{MODE_NAMES.get(q.mode, q.mode)} 대기 {q.waiting}명 · 내 MMR {q.mmr} · 허용 MMR 차 {gap}"
            f" · 레벨 {q.level} ({'같은 레벨만' if q.gap == 0 else f'±{q.gap}'})")


@dataclass(frozen=True)
class RoomSeat:
    """커스텀 방 대기실 참가자 한 줄 (S-068). 빈 자리는 name이 ""."""

    name: str
    owner: bool
    ready: bool
    me: bool
    team: str            # 2대2면 "A팀"/"B팀", 아니면 ""


def room_settings_rows(info) -> list[tuple[str, str, str]]:
    """커스텀 방 설정 줄 (S-068): (항목 key, 제목, 지금 값 글자). info는 protocol.RoomInfo."""
    from core import match_settings as ms
    st = info.settings
    level = ms.resolve_level(st, info.auto_level)
    rows = []
    for key, title in ms.TITLES.items():
        value = getattr(st, key)
        hint = info.auto_level if key == "level" else level
        rows.append((key, title, ms.value_text(key, value, hint)))
    return rows


# 커스텀 방 대기실의 '대전 모드' 줄 (S-076): 화살표로 이 순서대로 옮긴다. (모드, 아군 피해)
# 아군 피해는 2대2 팀전에서만 의미가 있어 팀전만 켬/끔 두 칸이다.
ROOM_MODE_CHOICES: tuple[tuple[str, bool], ...] = (
    ("duel", True),
    ("ffa", True),
    ("team", True),
    ("team", False),
)


def room_mode_text(info) -> str:
    """대전 모드 줄에 보일 글자 (예: '2대2 팀전 · 아군 피해 끔')."""
    name = MODE_NAMES.get(info.mode, info.mode)
    if info.mode != "team":
        return name
    return f"{name} · 아군 피해 {'켬' if info.friendly_fire else '끔'}"


def room_mode_step(info, d: int, current: tuple[str, bool] | None = None) -> tuple[str, bool] | None:
    """방장이 화살표를 눌렀을 때 옮겨 갈 (모드, 아군 피해). 갈 곳이 없으면 None.

    지금 들어온 사람보다 정원이 적은 모드는 건너뛴다 (예: 3명이 있으면 1대1은 고를 수 없다).
    current를 주면 그 값에서 옮긴다 (빠르게 여러 번 누를 때 호스트 답을 기다리지 않게).
    """
    from core import matchmaking
    cur = current or (info.mode, info.friendly_fire if info.mode == "team" else True)
    choices = list(ROOM_MODE_CHOICES)
    i = choices.index(cur) if cur in choices else 0
    n = len(info.members)
    j = i + d
    while 0 <= j < len(choices):
        mode = choices[j][0]
        if matchmaking.MODES[mode].players >= n:
            return choices[j]
        j += d
    return None


def room_team_colors(team: str):
    """대기실 자리의 (팀 글자 색, 자리 바탕 색). A팀 빨강, B팀 파랑 (S-076). 팀이 없으면 (보조 글자 색, None)."""
    from client import theme
    if team == "A팀":
        return theme.TEAM_A, theme.TEAM_A_SOFT
    if team == "B팀":
        return theme.TEAM_B, theme.TEAM_B_SOFT
    return theme.TEXT_SUB, None


def room_seats(info, me: str) -> list[RoomSeat]:
    """커스텀 방 참가자 줄. 정원만큼 (모자란 자리는 빈 자리). 팀전은 들어온 순서로 A, B, A, B."""
    ready = tuple(info.ready) + (False,) * (len(info.members) - len(info.ready))
    out = []
    for i in range(info.capacity):
        team = ("A팀" if i % 2 == 0 else "B팀") if info.mode == "team" else ""
        if i < len(info.members):
            name = info.members[i]
            out.append(RoomSeat(name, name == info.owner, bool(ready[i]), name == me, team))
        else:
            out.append(RoomSeat("", False, False, False, team))
    return out


def room_can_start(info) -> bool:
    """방장이 게임 시작을 누를 수 있는지: 정원이 찼고 방장을 뺀 모두가 준비 완료 (S-076, 호스트 Lobby.all_ready와 같음)."""
    ready = tuple(info.ready) + (False,) * (len(info.members) - len(info.ready))
    return len(info.members) >= info.capacity and all(ready[1:len(info.members)])


def room_status(info, me: str) -> str:
    """커스텀 방 안내 한 줄: 몇 명 모였고 몇 명 준비했는지, 무엇을 기다리는지.

    방장은 준비 완료를 누르지 않으므로 준비 수는 방장을 뺀 인원으로 센다 (S-076).
    """
    n, cap = len(info.members), info.capacity
    guests = max(0, n - 1)
    ready = sum(1 for name, r in zip(info.members, info.ready) if r and name != info.owner)
    if n < cap:
        wait = f"{cap - n}명 더 들어오고 모두 준비하면 방장이 시작할 수 있습니다."
    elif ready < guests:
        wait = f"{guests - ready}명이 더 준비하면 방장이 시작할 수 있습니다."
    elif info.owner == me:
        wait = "모두 준비했습니다. 게임 시작을 눌러 주세요."
    else:
        wait = "모두 준비했습니다. 방장이 시작하기를 기다립니다."
    owner = "설정은 방장만 바꿀 수 있습니다." if info.owner != me else "설정을 바꾸면 모두의 준비가 풀립니다."
    return f"{n}/{cap}명 · 준비 {ready}/{guests}명 · {wait} {owner}"


def my_ready(info, me: str) -> bool:
    """방 안내에서 내 준비 완료 여부."""
    for name, r in zip(info.members, info.ready):
        if name == me:
            return bool(r)
    return False


def room_line(info) -> str:
    """커스텀 방 안내 한 줄. info는 protocol.RoomInfo."""
    ff = "" if info.mode != "team" else (" · 아군 피해 켬" if info.friendly_fire else " · 아군 피해 끔")
    who = ", ".join(info.members)
    return (f"방 코드 {info.code} · {MODE_NAMES.get(info.mode, info.mode)}{ff} · "
            f"{len(info.members)}/{info.capacity}명 (방장 {info.owner}): {who}")


# ---------------------------------------------------------------------------
# 함수 도감
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    """도감 한 칸: 레벨에서 새로 열리는 것과 예시 식 (모두 그 레벨에서 통과, 테스트로 확인)."""

    level: int
    name: str
    short: str                 # 새로 열리는 것 한 줄
    desc: str                  # 설명
    example: dict[str, str]    # 성분 → 식


ENCYCLOPEDIA: tuple[Entry, ...] = (
    Entry(1, "직선", "+ - * /, t (1차식)",
          "포탄이 곧게 날아간다. x는 앞으로, y는 위로. 기울기를 바꿔 각도를 정한다.",
          {"x": "20*t", "y": "5*t"}),
    Entry(2, "포물선", "** 거듭제곱 (3차식까지)",
          "y에 -5*t**2를 넣으면 중력처럼 떨어진다. 언덕 너머를 넘겨 칠 수 있다.",
          {"x": "20*t", "y": "15*t - 5*t**2"}),
    Entry(3, "삼각함수", "sin, cos",
          "sin, cos로 출렁이는 궤적을 만든다. 장애물 사이를 물결치듯 지나간다.",
          {"x": "20*t", "y": "10*sin(t) + 3"}),
    Entry(4, "3D", "z(t) 입력, tan, exp, log, sqrt, abs",
          "z(t)가 열려 옆으로 휘는 궤적을 쓸 수 있다. 정면에 없는 상대도 노린다.",
          {"x": "20*t", "y": "15*t - 5*t**2", "z": "5*sin(2*t)"}),
    Entry(5, "구간 함수", "a if t < b else c",
          "시간에 따라 식을 바꾼다. 올라가다가 정해진 순간 꺾어 떨어지게 할 수 있다.",
          {"x": "20*t", "y": "15*t if t < 2 else 30 - 5*(t - 2)", "z": "3*cos(t)"}),
)
assert [e.level for e in ENCYCLOPEDIA] == [lv.id for lv in LEVELS]


def example_line(entry: Entry) -> str:
    """'x = 20*t · y = 5*t'."""
    return " · ".join(f"{c} = {s}" for c, s in entry.example.items())


# ---------------------------------------------------------------------------
# 프로필과 대전 기록 문구 (호스트가 보낸 History 메시지에서)
# ---------------------------------------------------------------------------

RESULT_NAMES = {"win": "승리", "loss": "패배", "draw": "무승부"}
REASON_NAMES = {"hp": "", "forfeit": "기권", "disconnect": "연결 끊김"}


def percent(part: int, whole: int) -> str:
    """'40%'. 분모가 0이면 '-'."""
    return f"{round(100 * part / whole)}%" if whole else "-"


def record_text(wins: int, losses: int, draws: int) -> str:
    """'3승 1패 1무'."""
    return f"{wins}승 {losses}패 {draws}무"


def win_rate(wins: int, losses: int, draws: int) -> str:
    """무승부를 포함한 전체 판 중 승리 비율."""
    return percent(wins, wins + losses + draws)


def local_time(iso: str) -> str:
    """ISO 8601 UTC 문자열을 이 PC 시간대의 '11/30 18:05'로. 읽을 수 없으면 원문 앞 16자."""
    from datetime import datetime
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return t.astimezone().strftime("%m/%d %H:%M")
    except (ValueError, AttributeError):
        return (iso or "")[:16]


@dataclass(frozen=True)
class MatchRow:
    """대전 기록 한 줄을 화면에 그릴 값."""

    badge: str        # '승리' / '패배' / '무승부'
    tone: str         # 'win' / 'loss' / 'draw' (색 고르기용)
    opponent: str     # 'vs bravo'
    detail: str       # 'Lv1 직선 · 명중 2/3 · 피해 70'
    xp: str           # '+100 XP'
    when: str         # '11/30 18:05 · 연결 끊김'


def match_row(m) -> MatchRow:
    """protocol.MatchRecord → MatchRow."""
    opp = ", ".join(m.opponents) if m.opponents else "알 수 없음"
    level_name = get_level(m.level_id).name if MIN_LEVEL <= m.level_id <= MAX_LEVEL else "?"
    detail = f"Lv{m.level_id} {level_name} · 명중 {m.hits}/{m.shots} · 피해 {m.damage}"
    mode = getattr(m, "mode", "duel")
    if mode != "duel" or not getattr(m, "ranked", True):
        # 1대1 공개 매칭이 아니면 모드, 순위, 커스텀 여부를 앞에 붙인다 (S-034)
        place = f" {m.place}등" if getattr(m, "place", 0) and mode == "ffa" else ""
        custom = " 커스텀" if not getattr(m, "ranked", True) else ""
        detail = f"{MODE_NAMES.get(mode, mode)}{place}{custom} · " + detail
    reason = REASON_NAMES.get(m.reason, m.reason)
    when = local_time(m.ended_at) + (f" · {reason}" if reason else "")
    tone = m.result if m.result in RESULT_NAMES else "draw"
    xp = f"+{m.xp_gain} XP"
    if getattr(m, "mmr_delta", 0):
        xp += f" · MMR {m.mmr_delta:+d}"
    return MatchRow(RESULT_NAMES.get(m.result, m.result), tone, f"vs {opp}", detail, xp, when)


def profile_stats(h) -> list[tuple[str, str]]:
    """프로필 화면의 숫자 칸: [(이름, 값)]. h는 protocol.History."""
    total = h.wins + h.losses + h.draws
    return [
        ("전적", record_text(h.wins, h.losses, h.draws)),
        ("승률", win_rate(h.wins, h.losses, h.draws)),
        ("명중률", f"{percent(h.hits, h.shots)}"),
        ("발사", f"{h.shots}발 · 명중 {h.hits}"),
        ("MMR", mmr_text(getattr(h, "mmr", 1500), getattr(h, "mmr_sigma", None))[4:] + f" · {total}판"),
        ("누적 경험치", f"{h.xp} XP"),
    ]


# ---------------------------------------------------------------------------
# 계정과 프로필 편집 (S-030)
# ---------------------------------------------------------------------------


def password_error(pw: str, confirm: str | None = None) -> str | None:
    """비밀번호가 틀렸으면 안내 문구. confirm을 주면 같은지도 본다."""
    if not PASSWORD_MIN <= len(pw) <= PASSWORD_MAX:
        return f"비밀번호는 {PASSWORD_MIN}~{PASSWORD_MAX}자로 적어 주세요"
    if any(c not in PASSWORD_CHARS for c in pw):
        return "비밀번호는 영문, 숫자, 기호만 쓸 수 있습니다 (빈칸 없이)"
    if confirm is not None and confirm != pw:
        return "비밀번호 확인이 다릅니다"
    return None


def intro_error(intro: str) -> str | None:
    if len(intro.strip()) > INTRO_MAX:
        return f"소개는 {INTRO_MAX}자까지 적을 수 있습니다"
    if any(c not in INTRO_CHARS for c in intro):
        return "소개는 한글, 영문, 숫자, 기호로 적어 주세요"
    return None


def parse_xp(text: str) -> int | None:
    """개발자 모드 경험치 칸: 0~99999 정수만."""
    text = text.strip()
    if not text.isdigit() or len(text) > 5:
        return None
    return int(text)


def initial(nick: str) -> str:
    """프로필 동그라미에 쓰는 첫 글자 (없으면 '?')."""
    return nick[:1].upper() if nick else "?"


def step_track(names: list[str], current: str, d: int) -> str:
    """설정 화면 배경 음악 화살표: names에서 current의 d칸 옆 곡 (양 끝은 반대쪽으로 돈다).

    곡 목록은 client/audio.BGM_TRACKS에서 받아 오므로 곡이 늘어나도 그대로 쓴다. 모르는 곡이면 첫 곡.
    """
    if not names:
        return current
    if current not in names:
        return names[0]
    return names[(names.index(current) + d) % len(names)]
