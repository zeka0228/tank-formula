"""발사식 이전 기록과 퀵슬롯 (06 렌더링과 UI · 이전 기록과 퀵슬롯, S-049). ursina 없이 테스트한다.

- ShotHistory: 이 PC에서 쏜 식을 최근 것부터 30개까지 남긴다 (data/shot_history.json).
  같은 식을 다시 쏘면 새로 쌓지 않고 맨 위로 올린다.
- QuickSlots: 판 시작 전에 메인 화면에서 미리 써 두는 식 7칸 (data/quick_slots.json).
- 둘 다 이 PC에만 저장한다. 호스트 DB나 protocol은 바꾸지 않는다
  (대전 기록 화면의 '발사 식 다시 보기'는 따로 남은 일이다).
- 파일이 없거나 깨졌으면 빈 목록으로 시작하고, 저장에 실패해도 게임은 멈추지 않는다.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from apppaths import APP_ROOT

# 저장 파일은 쓰기 위치에 둔다: 저장소 루트, exe로 켰으면 exe 옆 (apppaths)
ROOT = APP_ROOT
HISTORY_PATH = ROOT / "data" / "shot_history.json"
SLOTS_PATH = ROOT / "data" / "quick_slots.json"

HISTORY_MAX = 30      # 이전 기록에 남기는 식 수
SLOT_COUNT = 7        # 퀵슬롯 칸 수
FORMULA_MAX = 80      # 입력칸 글자 수 한도와 같다 (input_panel의 character_limit)
COMPONENTS = ("x", "y", "z")


@dataclass(frozen=True)
class SavedShot:
    """저장해 둔 식 하나. z가 없으면 "0"."""

    x: str
    y: str
    z: str = "0"
    level: int = 1        # 쏜 판의 레벨 (퀵슬롯은 0)
    note: str = ""        # 결과 한 마디 ("명중 · 피해 23", "빗나감" 등)
    when: str = ""        # 쏜 시각 (ISO 형식, 이 PC 시간)

    def texts(self) -> dict[str, str]:
        """입력칸에 넣을 x, y, z 글."""
        return {"x": self.x, "y": self.y, "z": self.z}

    def key(self) -> tuple[str, str, str]:
        """같은 식인지 비교할 때 쓰는 값. 공백 차이는 무시한다."""
        return tuple(_squash(v) for v in (self.x, self.y, self.z or "0"))


def _squash(src: str) -> str:
    """공백을 모두 뺀 식 ("15*t - 5*t**2"와 "15*t-5*t**2"를 같은 식으로 본다)."""
    return "".join(str(src).split())


def _clean(src) -> str:
    """파일에서 읽은 식 하나를 다듬는다. 문자열이 아니면 빈 값, 너무 길면 자른다."""
    if not isinstance(src, str):
        return ""
    return src.strip()[:FORMULA_MAX]


def is_blank(texts: dict[str, str]) -> bool:
    """x, y가 모두 비었으면 True (z만 있는 식은 쏠 수 없으니 빈 칸으로 본다)."""
    return not (texts.get("x", "").strip() or texts.get("y", "").strip())


def _from_raw(raw) -> SavedShot | None:
    """JSON 한 항목 → SavedShot. 모양이 틀리면 None."""
    if not isinstance(raw, dict):
        return None
    x, y, z = (_clean(raw.get(c, "")) for c in COMPONENTS)
    if not (x or y):
        return None
    level = raw.get("level", 1)
    level = level if isinstance(level, int) and not isinstance(level, bool) else 1
    note = raw.get("note", "")
    when = raw.get("when", "")
    return SavedShot(x or "0", y or "0", z or "0", level,
                     note if isinstance(note, str) else "", when if isinstance(when, str) else "")


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data) -> bool:
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError:
        return False


class ShotHistory:
    """이 PC에서 쏜 식 목록. items[0]이 가장 최근."""

    def __init__(self, path: Path | None = HISTORY_PATH, limit: int = HISTORY_MAX):
        self.path = path          # None이면 파일에 쓰지 않는다 (테스트, 저장하지 않는 화면)
        self.limit = limit
        self.items: list[SavedShot] = []

    @classmethod
    def load(cls, path: Path | None = HISTORY_PATH, limit: int = HISTORY_MAX) -> "ShotHistory":
        """파일에서 읽는다. 없거나 깨졌으면 빈 목록."""
        h = cls(path, limit)
        raw = _read_json(path) if path is not None else None
        if isinstance(raw, list):
            for r in raw:
                s = _from_raw(r)
                if s is not None and all(s.key() != o.key() for o in h.items):
                    h.items.append(s)
        h.items = h.items[:limit]
        return h

    def add(self, texts: dict[str, str], level: int, note: str = "", when: str | None = None) -> SavedShot | None:
        """쏜 식을 맨 위에 넣고 저장한다. 같은 식이 이미 있으면 그것을 지우고 새 결과로 올린다."""
        if is_blank(texts):
            return None
        shot = SavedShot(_clean(texts.get("x", "")) or "0", _clean(texts.get("y", "")) or "0",
                         _clean(texts.get("z", "")) or "0", int(level), note,
                         when if when is not None else datetime.now().isoformat(timespec="seconds"))
        self.items = [shot] + [s for s in self.items if s.key() != shot.key()]
        del self.items[self.limit:]
        self.save()
        return shot

    def clear(self) -> None:
        """기록을 모두 지운다."""
        self.items = []
        self.save()

    def save(self) -> bool:
        if self.path is None:
            return True
        return _write_json(self.path, [asdict(s) for s in self.items])


class QuickSlots:
    """퀵슬롯 7칸. 빈 칸은 None."""

    def __init__(self, path: Path | None = SLOTS_PATH):
        self.path = path
        self.slots: list[SavedShot | None] = [None] * SLOT_COUNT

    @classmethod
    def load(cls, path: Path | None = SLOTS_PATH) -> "QuickSlots":
        """파일에서 읽는다. 칸 수가 다르면 앞에서부터 7칸만 쓴다."""
        q = cls(path)
        raw = _read_json(path) if path is not None else None
        if isinstance(raw, list):
            for i, r in enumerate(raw[:SLOT_COUNT]):
                q.slots[i] = _from_raw(r)
        return q

    def set(self, index: int, texts: dict[str, str]) -> None:
        """index번 칸(0부터)에 식을 넣는다. x, y가 모두 비었으면 칸을 비운다."""
        if not 0 <= index < SLOT_COUNT:
            raise IndexError(index)
        if is_blank(texts):
            self.slots[index] = None
            return
        self.slots[index] = SavedShot(_clean(texts.get("x", "")) or "0", _clean(texts.get("y", "")) or "0",
                                      _clean(texts.get("z", "")) or "0", level=0)

    def get(self, index: int) -> SavedShot | None:
        return self.slots[index] if 0 <= index < SLOT_COUNT else None

    def filled(self) -> int:
        """채워진 칸 수."""
        return sum(s is not None for s in self.slots)

    def save(self) -> bool:
        if self.path is None:
            return True
        return _write_json(self.path, [asdict(s) if s is not None else None for s in self.slots])


# ---------------------------------------------------------------------------
# 추천 식 (퀵슬롯 등록 화면에서 눌러 바로 칸에 넣는다)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Preset:
    """추천 식 하나. level은 이 식을 쓸 수 있는 가장 낮은 레벨."""

    level: int
    name: str
    x: str
    y: str
    z: str = "0"

    def texts(self) -> dict[str, str]:
        return {"x": self.x, "y": self.y, "z": self.z}


# 모두 그 레벨의 함수와 비용 한도 안에서 통과한다 (tests/test_formula_book.py에서 check_component로 확인).
# 레벨 1·2는 한도에 꽉 차는 식, 3부터는 모양이 다른 식을 고른다
PRESETS: tuple[Preset, ...] = (
    Preset(1, "직선 낮게", "20*t", "2*t"),
    Preset(1, "직선 높게", "15*t", "6*t"),
    Preset(2, "포물선 기본", "20*t", "15*t - 5*t**2"),
    Preset(2, "높은 포물선", "10*t", "25*t - 5*t**2"),
    Preset(2, "낮고 빠른 포물선", "30*t", "8*t - 4*t**2"),
    Preset(3, "물결 비행", "20*t", "10*sin(t) + 3"),
    Preset(3, "솟았다 떨어지기", "18*t", "20*sin(t) - 3*t"),
    Preset(4, "오른쪽으로 휘기", "20*t", "15*t - 5*t**2", "5*sin(2*t)"),
    Preset(4, "왼쪽으로 돌아 들어가기", "20*t", "12*t - 4*t**2", "-8*sin(t)"),
    Preset(4, "나선", "20*t", "6*cos(2*t) + 2*t", "6*sin(2*t)"),
    Preset(5, "솟았다 내리꽂기", "20*t", "15*t if t < 2 else 30 - 10*(t - 2)"),
    Preset(5, "옆으로 꺾기", "20*t", "10*t - 3*t**2", "0 if t < 1.5 else 6*(t - 1.5)"),
)


def usable_presets(level: int) -> list[Preset]:
    """지금 레벨에서 쓸 수 있는 추천 식. 높은 레벨 것부터 (더 쓸모 있는 식이 앞에)."""
    return sorted((p for p in PRESETS if p.level <= level), key=lambda p: -p.level)


def fill_empty(slots: "QuickSlots", presets: list[Preset]) -> int:
    """빈 칸에 아직 칸에 없는 추천 식을 차례로 넣는다. 넣은 수를 돌려준다 (저장은 부르는 쪽이)."""
    have = {s.key() for s in slots.slots if s is not None}
    queue = [p for p in presets if SavedShot(p.x, p.y, p.z).key() not in have]
    n = 0
    for i in range(SLOT_COUNT):
        if slots.slots[i] is None and queue:
            slots.set(i, queue.pop(0).texts())
            n += 1
    return n


def next_target(slots: "QuickSlots", after: int = -1) -> int:
    """추천 식을 넣을 다음 칸: after 뒤의 첫 빈 칸, 없으면 앞에서부터 첫 빈 칸, 다 찼으면 after 다음 칸."""
    order = list(range(after + 1, SLOT_COUNT)) + list(range(0, after + 1))
    for i in order:
        if slots.slots[i] is None:
            return i
    return (after + 1) % SLOT_COUNT


# ---------------------------------------------------------------------------
# 화면에 보일 글
# ---------------------------------------------------------------------------

def formula_line(shot: SavedShot, width: int = 64) -> str:
    """목록 한 줄: "x = 20*t   y = 15*t - 5*t**2   z = 3*cos(t)". z가 0이면 뺀다. 길면 …로 자른다."""
    parts = [f"x = {shot.x}", f"y = {shot.y}"]
    if _squash(shot.z) not in ("", "0"):
        parts.append(f"z = {shot.z}")
    line = "   ".join(parts)
    return line if len(line) <= width else line[:width - 1] + "…"


def when_text(iso: str) -> str:
    """"2026-12-01T14:39:05" → "12/01 14:39". 못 읽으면 ""."""
    try:
        return datetime.fromisoformat(iso).strftime("%m/%d %H:%M")
    except (TypeError, ValueError):
        return ""


def history_meta(shot: SavedShot) -> str:
    """기록 줄 오른쪽 작은 글: "Lv2 · 명중 · 피해 23 · 12/01 14:39"."""
    parts = [f"Lv{shot.level}"]
    if shot.note:
        parts.append(shot.note)
    w = when_text(shot.when)
    if w:
        parts.append(w)
    return " · ".join(parts)


def shot_note(kind: str, dealt: int, ricochet: bool = False) -> str:
    """쏜 결과 한 마디. dealt는 쏜 사람이 다른 탱크에 준 피해 합."""
    if ricochet:
        return "도탄" + (f" · 피해 {dealt}" if dealt else "")
    if kind == "tank" or dealt > 0:
        return f"명중 · 피해 {dealt}" if dealt else "명중"
    return {"terrain": "지형", "out": "지도 밖", "timeout": "시간 초과", "broken": "끊김",
            "fizzle": "불발"}.get(kind, "빗나감")


def load_result(shot: SavedShot, z_open: bool) -> tuple[dict[str, str], str]:
    """불러올 입력칸 글과 안내 줄. z가 잠긴 레벨이면 z를 빼고 그렇다고 알린다."""
    texts = shot.texts()
    dropped = not z_open and _squash(shot.z) not in ("", "0")
    if not z_open:
        texts["z"] = ""
    elif _squash(texts["z"]) == "0":
        texts["z"] = ""          # 빈 z칸은 0과 같다. 회색 예시가 보이도록 비워 둔다
    msg = "식을 불러왔습니다" + (" · z는 레벨 4부터라 뺐습니다" if dropped else "")
    return texts, msg


def page_count(n: int, per_page: int) -> int:
    """n개를 per_page씩 나눈 쪽 수 (빈 목록도 1쪽)."""
    return max(1, -(-n // per_page))


def page_slice(n: int, page: int, per_page: int) -> tuple[int, int, int]:
    """page(0부터)를 범위 안으로 바로잡고 (page, 시작, 끝) 인덱스를 돌려준다."""
    page = max(0, min(page_count(n, per_page) - 1, page))
    return page, page * per_page, min(n, (page + 1) * per_page)
