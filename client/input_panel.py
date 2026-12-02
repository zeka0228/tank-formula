"""수식 입력칸, 정규화 식, 성분별 비용, 비용 막대, 상태 줄, 버튼 (06 렌더링과 UI, UI 목업 v2의 7~10번). 담당: 에이전트 D.

- 입력이 바뀌면 0.2초 뒤에 core.formula.check_component로 비용과 오류를 다시 구한다 (디바운스).
- z(t)는 레벨이 z를 허용하기 전에는 잠기고 `0`이 보인다.
- 비용 합이 한도를 넘거나 오류가 있으면 발사 버튼을 끈다.
- 수식 모듈(에이전트 A)이 아직 없으면 비용 칸을 비워 두고 상태 줄에 그 사실을 적는다.
  발사는 막지 않는다 (규칙 쪽에서 다시 검증한다).
계산 부분은 ursina 없이 테스트한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from core.types import Component, FormulaError, LevelSpec

DEBOUNCE_SEC = 0.2       # 입력 후 비용 계산까지 기다리는 시간 (06 · 입력 규칙)
WARN_RATIO = 0.8         # 비용이 한도의 80% 이상이면 노란색
COMPONENTS: tuple[Component, ...] = ("x", "y", "z")
# 입력칸에 칠 수 있는 문자 (영문 소문자, 숫자, 연산자, 괄호, 비교, 공백)
ALLOWED_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789.+-*/()<>=, _"


class Debouncer:
    """키(성분)별로 마지막 입력 시각을 기억했다가, delay가 지나면 한 번만 처리하게 한다."""

    def __init__(self, delay: float = DEBOUNCE_SEC):
        self.delay = delay
        self._pending: dict[str, float] = {}

    def touch(self, key: str, now: float) -> None:
        """key가 바뀌었다고 알린다. 이미 기다리는 중이면 시각을 새로 미룬다."""
        self._pending[key] = now

    def due(self, now: float) -> list[str]:
        """처리할 때가 된 키 목록을 돌려주고 대기 목록에서 지운다."""
        ready = [k for k, t in self._pending.items() if now - t >= self.delay]
        for k in ready:
            del self._pending[k]
        return ready

    @property
    def waiting(self) -> bool:
        """아직 계산을 기다리는 입력이 있으면 True."""
        return bool(self._pending)


@dataclass
class ComponentResult:
    """한 성분의 검사 결과. cost가 None이면 아직 모름 (계산 전이거나 수식 모듈이 없음)."""

    cost: int | None = None
    canonical: str = ""
    errors: list[FormulaError] = field(default_factory=list)


def safe_check(check: Callable, src: str, comp: Component, level: LevelSpec | None) -> ComponentResult | None:
    """check_component를 부르되, 수식 모듈이나 레벨 정보가 아직 없으면 None을 돌려준다."""
    if level is None:
        return None
    try:
        cost, canonical, errors = check(src, comp, level)
    except NotImplementedError:
        return None
    return ComponentResult(cost, canonical, list(errors))


def total_cost(results: dict[str, ComponentResult]) -> int | None:
    """세 성분 비용 합. 하나라도 모르면 None."""
    costs = [r.cost for r in results.values()]
    if any(c is None for c in costs):
        return None
    return sum(costs)


def cost_level(total: int | None, cap: int | None) -> str:
    """비용 막대 색 이름: 'ok'(초록), 'warn'(노랑, 80% 이상), 'over'(빨강, 한도 초과), 'unknown'."""
    if total is None or cap is None:
        return "unknown"
    if total > cap:
        return "over"
    if total >= cap * WARN_RATIO:
        return "warn"
    return "ok"


def first_error(results: dict[str, ComponentResult]) -> FormulaError | None:
    """x, y, z 순서로 첫 번째 오류."""
    for comp in COMPONENTS:
        r = results.get(comp)
        if r and r.errors:
            return r.errors[0]
    return None


def status_line(results: dict[str, ComponentResult], cap: int | None, checker_ready: bool,
                waiting: bool = False) -> tuple[str, bool]:
    """상태 줄 글과 발사 가능 여부.

    - 수식 모듈이 없으면: 비용을 계산할 수 없다는 안내, 발사는 허용 (규칙에서 검증)
    - 오류가 있으면: 첫 번째 오류 문구, 발사 불가
    - 한도 초과면: 초과량 안내, 발사 불가
    - 아니면: 발사 가능과 남는 비용
    """
    if not checker_ready:
        return "수식 검사를 아직 쓸 수 없습니다 · 발사하면 규칙에서 검증합니다", True
    if waiting:
        return "검사 중…", False
    err = first_error(results)
    if err is not None:
        return f"{err.component}(t): {err.message}", False
    total = total_cost(results)
    if total is None or cap is None:
        return "검사 중…", False
    if total > cap:
        return f"비용 한도를 {total - cap} 넘었습니다", False
    return f"발사 가능 · 남은 비용 {cap - total}", True


# 미리보기 방식별 진하게 그리는 앞부분 비율. 키는 client.menu_model.PREVIEW_CHOICES("auto" 빼고)와 같다
PREVIEW_RATIOS: dict[str, float] = {"full": 1.0, "partial": 0.3, "topdown": 1.0, "none": 0.0}


def canon_display(result: ComponentResult, last_ok: str) -> tuple[str, bool]:
    """수식 오른쪽 결과(정규화 식)에 보여 줄 글과, 지난 값을 그대로 보여 주는 중인지 (B-026).

    - 지금 식이 맞으면 그 정규화 식 ("= 5*cos(t)").
    - 지금 식에 오류가 있으면(치는 중인 "cos(" 등) 마지막으로 맞았던 식을 그대로 둔다. 글이 사라졌다
      나타났다 하지 않도록, 진짜로 새 값이 나올 때까지 고정한다. 두 번째 값이 True면 흐리게 그린다.
    - 맞았던 적이 없으면 빈 글.
    """
    if result.canonical:
        return f"= {result.canonical}", False
    if last_ok:
        return f"= {last_ok}", True
    return "", False


def set_text_if_changed(t, text: str) -> None:
    """Text의 글이 바뀔 때만 다시 넣는다 (B-026).

    Ursina Text는 text를 넣을 때마다 글자 노드를 모두 지우고 새로 만든다. 같은 글을 매 프레임 넣으면
    그 사이 프레임에 글자가 겹치거나 빠져 보여 깜빡인다 (클라우드 화면에서 겹친 글자 프레임 확인).
    """
    if t.text != text:
        t.text = text


def preview_mode(level_id: int, choice: str = "auto") -> tuple[str, float]:
    """대전 미리보기 방식 (09 게임성 제안 · 대전 미리보기 단계, 추측).

    ('full', 1.0) 전체 / ('partial', 0.3) 앞 30% / ('topdown', 1.0) 미니맵에만 / ('none', 0.0) 없음
    choice가 "auto"(기본, 온라인 대전은 항상 이것)면 레벨로 정한다.
    오프라인·AI 대전 설정창에서 고른 방식(S-063)이 오면 레벨과 상관없이 그 방식을 쓴다.
    LevelSpec에 미리보기 필드가 생기면 그것을 따르도록 바꾼다.
    """
    if choice in PREVIEW_RATIOS:
        return choice, PREVIEW_RATIOS[choice]
    if level_id <= 2:
        return "full", 1.0
    if level_id == 3:
        return "partial", 0.3
    if level_id == 4:
        return "topdown", 1.0
    return "none", 0.0


# 빈 입력칸에 흐리게 보여 줄 레벨별 예시 식. 모두 그 레벨의 함수와 비용 상한 안에서 통과한다 (테스트로 확인).
EXAMPLES: dict[int, dict[str, str]] = {
    1: {"x": "20*t", "y": "5*t"},
    2: {"x": "20*t", "y": "15*t - 5*t**2"},
    3: {"x": "20*t", "y": "10*sin(t) + 3"},
    4: {"x": "20*t", "y": "15*t - 5*t**2", "z": "5*sin(2*t)"},
    5: {"x": "20*t", "y": "15*t if t < 2 else 30 - 5*(t - 2)", "z": "3*cos(t)"},
}


def example_for(level_id: int, comp: str) -> str:
    """레벨과 성분에 맞는 예시 식. 없으면 가장 가까운 아래 레벨의 것, 그래도 없으면 ""."""
    for lv in sorted((k for k in EXAMPLES if k <= level_id), reverse=True):
        if comp in EXAMPLES[lv]:
            return EXAMPLES[lv][comp]
    return ""


def placeholder_text(example: str, typed: str, locked: bool) -> str:
    """입력칸이 비었고 잠기지 않았을 때만 "예: 식"을 보여 준다. 글자를 치면 사라진다."""
    if locked or typed or not example:
        return ""
    return f"예: {example}"


# 키보드 단추 이름 → 글자 (미국식 배열). (shift 없음, shift 있음). B-014: 글자 이벤트가 안 올 때 대신 쓴다
_RAW_CHARS: dict[str, tuple[str, str]] = {
    **{c: (c, c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{d: (d, s) for d, s in zip("1234567890", "!@#$%^&*()")},
    "-": ("-", "_"), "=": ("=", "+"), ",": (",", "<"), ".": (".", ">"), "/": ("/", "?"), "space": (" ", " "),
}


def raw_key_char(key: str, shift: bool, control: bool = False, alt: bool = False) -> str | None:
    """눌린 키보드 단추 이름을 입력될 글자로 바꾼다. 글자 키가 아니거나 Ctrl, Alt 조합이면 None."""
    if control or alt or key not in _RAW_CHARS:
        return None
    return _RAW_CHARS[key][1 if shift else 0]


def missing_chars(raw: list[str], typed: list[str]) -> list[str]:
    """한 프레임에 눌린 글자 키(raw) 중 글자 이벤트(typed)가 오지 않은 것. 같은 글자는 하나씩 짝짓는다.

    Windows에서 입력기 상태에 따라 글자 이벤트(WM_CHAR)가 오지 않아 입력칸에 아무것도 안 들어가는 일이 있었다 (B-008, B-014).
    키 단추 이벤트는 그때도 오므로, 짝이 없는 글자만 직접 넣는다. 둘 다 오면 아무것도 더하지 않는다.
    """
    left = list(typed)
    out = []
    for c in raw:
        if c in left:
            left.remove(c)
        else:
            out.append(c)
    return out


# Del 키 이름. Ursina는 누르고 있으면 "delete hold"를 반복해서 보낸다
DELETE_KEYS = ("delete", "delete hold")


def delete_forward(text: str, x: int, y: int) -> str:
    """커서(x열, y줄) 오른쪽 글자 하나를 지운 글을 돌려준다 (B-020).

    Ursina TextField(7.0, 8.3 모두)에는 Backspace(왼쪽 지우기)만 있고 Del(오른쪽 지우기)이 없다.
    줄 끝이면 다음 줄을 끌어올리고, 글 맨 끝이면 그대로 둔다. 커서 위치는 바뀌지 않는다.
    """
    lines = text.split("\n")
    if y >= len(lines):
        return text
    line = lines[y]
    if x < len(line):
        lines[y] = line[:x] + line[x + 1:]
    elif y + 1 < len(lines):
        lines[y] = line + lines.pop(y + 1)
    return "\n".join(lines)


def tab_action(typed: str, example: str, locked: bool) -> str:
    """입력칸에서 Tab을 누르면 할 일. 빈 칸에 회색 예시가 보이면 "fill"(예시를 그대로 채움), 아니면 "next"(다음 칸)."""
    return "fill" if placeholder_text(example, typed, locked) else "next"


def next_component(comp: str, z_open: bool) -> str:
    """Tab으로 옮겨 갈 다음 입력칸. x → y → z → x 순서이고, 잠긴 z는 건너뛴다."""
    order = [c for c in COMPONENTS if c != "z" or z_open]
    return order[(order.index(comp) + 1) % len(order)] if comp in order else order[0]


def allowed_hint(level: LevelSpec | None) -> str:
    """입력칸 아래 안내: 좌표 방향과 쓸 수 있는 함수."""
    base = "x는 포신 방향, y는 포신 위, z는 오른쪽 · 변수는 t"
    if level is None:
        return base
    ops = "+ - * /" + (" **" if level.allow_pow else "")
    funcs = " ".join(sorted(level.funcs))
    extra = " · 조건식 (a if t < b else c)" if level.allow_piecewise else ""
    return f"{base} · 쓸 수 있는 것: {ops} {funcs}{extra}".rstrip()


# ---------------------------------------------------------------------------
# Ursina 화면 요소
# ---------------------------------------------------------------------------

from ursina import Button, Entity, InputField, Text, camera, color, window  # noqa: E402
from ursina.models.procedural.quad import Quad  # noqa: E402

from client import formula_book as fb  # noqa: E402
from client import theme  # noqa: E402
from client.formula_popup import FormulaListPopup  # noqa: E402

PX = theme.PX
FIELD_COLOR = theme.FIELD
CANON_STALE = theme.rgb(30, 160, 130, 110)   # 오류가 난 동안 붙잡고 있는 지난 정규화 식 (흐린 CANON, B-026)
LOCKED_COLOR = theme.FIELD_LOCKED
COST_COLORS = {
    "ok": theme.OK,
    "warn": theme.WARN,
    "over": theme.DANGER,
    "unknown": theme.TEXT_SUB,
}


def ux(px: float) -> float:
    """목업 기준 왼쪽에서 px 떨어진 곳의 UI x 좌표 (1600 × 900 기준)."""
    return -window.aspect_ratio / 2 + px * PX


def uy(px: float) -> float:
    """목업 기준 위에서 px 떨어진 곳의 UI y 좌표."""
    return 0.5 - px * PX


class FormulaPanel(Entity):
    """하단 수식 패널. on_fire, on_preview_toggle, on_formula_changed 콜백을 앱이 채운다."""

    ROW_Y = {"x": 723, "y": 770, "z": 817}   # 목업 v2의 각 줄 세로 위치 (px)

    def __init__(self, check: Callable | None = None, **kwargs):
        super().__init__(parent=camera.ui, **kwargs)
        # check_component 함수 (테스트나 수식 모듈이 없을 때 바꿔 끼울 수 있게 주입)
        self.check = check
        self.level: LevelSpec | None = None
        self.results: dict[str, ComponentResult] = {c: ComponentResult() for c in COMPONENTS}
        self._last_canon: dict[str, str] = {c: "" for c in COMPONENTS}   # 성분별 마지막으로 맞았던 정규화 식
        self.checker_ready = True
        self.debouncer = Debouncer()
        self.clock = 0.0
        self.can_fire = False
        self.on_fire: Callable[[], None] | None = None
        self.on_preview_toggle: Callable[[], None] | None = None
        self.on_formula_changed: Callable[[], None] | None = None
        self.on_sound: Callable[[str], None] | None = None   # 효과음 이름을 받는 콜백 (앱이 audio.play를 넣는다)
        # 이전 기록과 퀵슬롯 (S-049). 앱이 파일에서 읽은 것으로 바꿔 끼운다. 기본은 저장하지 않는 빈 목록
        self.history = fb.ShotHistory(path=None)
        self.slots = fb.QuickSlots(path=None)
        self.popup: FormulaListPopup | None = None
        self._popup_page = 0
        # 거부 사유처럼 잠깐 보여 줄 상태 줄 글과 그 끝 시각
        self._flash_text = ""
        self._flash_until = -1.0

        right = window.aspect_ratio * 900 - 16   # 패널 오른쪽 끝 (px)
        theme.panel(self, (ux(16), uy(690)), ((right - 16) * PX, 195 * PX))

        self.fields: dict[str, InputField] = {}
        self.canon_texts: dict[str, Text] = {}
        self.cost_texts: dict[str, Text] = {}
        self.error_marks: dict[str, Entity] = {}
        self.placeholders: dict[str, Text] = {}
        self._tab_frame = -1   # 마지막으로 Tab을 처리한 프레임 번호
        # 프레임 번호 → (입력칸, 눌린 글자 키들, 실제로 들어온 글자들). B-014 대체 입력용
        self._keys: dict[int, tuple[str, list[str], list[str]]] = {}
        self.level_id = 1
        # 시연 게임(S-078)이 차례마다 넣는 회색 예시 식. None이면 레벨별 EXAMPLES를 쓴다.
        # dict면 그 식만 보여 주고 (빈 dict면 아무 예시도 없음), Tab 한 번에 빈 칸 셋을 모두 채운다
        self.example_override: dict[str, str] | None = None
        # 입력칸 너비: 오른쪽 성분 비용 칸 앞에 퀵슬롯·이전 기록 버튼 줄(130 px)을 두려고 823에서 줄였다 (S-049)
        comp_cost_x = right - 370
        list_btn_x = comp_cost_x - 30 - 65     # 퀵슬롯·이전 기록 버튼 가운데 (px)
        field_w = 690
        canon_x = 107 + field_w + 12
        for comp in COMPONENTS:
            y = uy(self.ROW_Y[comp])
            Text(f"{comp}(t) =", parent=self, position=(ux(34), y, -0.01), origin=(-0.5, 0), scale=0.95,
                 color=theme.AXIS[comp])
            # 입력칸 테두리 (하늘색 얇은 둥근 판을 입력칸 뒤에 깐다)
            Entity(parent=self, model=Quad(radius=0.25, aspect=(field_w + 4) / 40), position=(ux(107 + field_w / 2), y, -0.005),
                   scale=((field_w + 4) * PX, 40 * PX), color=theme.rgb(170, 205, 245))
            f = InputField(parent=self, default_value="", character_limit=80, max_lines=1,
                           position=(ux(107 + field_w / 2), y), scale=(field_w * PX, 36 * PX), color=FIELD_COLOR, z=-0.01)
            f.text_field.text_entity.color = theme.TEXT
            f.text_field.cursor.color = theme.ACCENT
            f.limit_content_to = ALLOWED_CHARS
            f.submit_on = ["enter"]
            f.on_submit = self._submit
            f.on_value_changed = (lambda c=comp: self._changed(c))
            # Tab은 패널이 직접 처리한다 (빈 칸이면 예시 채우기, 아니면 다음 칸). Ursina의 들여쓰기와 기본 칸 이동은 끈다
            f.text_field.shortcuts["indent"] = ()
            f.text_field.shortcuts["dedent"] = ()
            f.input = self._field_input(f, comp)
            f.text_field.text_input = self._field_text_input(f, comp)
            self.fields[comp] = f
            # 빈 칸에 흐리게 보이는 예시 식 (입력칸 글자와 같은 자리, 입력칸보다 앞)
            self.placeholders[comp] = Text("", parent=self, position=(ux(107 + 10), y, -0.02), origin=(-0.5, 0),
                                           scale=0.8, color=theme.rgb(108, 126, 154, 120),
                                           use_tags=False)   # '<'를 색 태그로 읽지 않게
            self.canon_texts[comp] = Text("", parent=self, position=(ux(canon_x), y), origin=(-0.5, 0), scale=0.75,
                                          color=theme.CANON, use_tags=False)
            self.cost_texts[comp] = Text("", parent=self, position=(ux(comp_cost_x), y), origin=(0.5, 0), scale=0.75,
                                         color=theme.TEXT)
            # 오류 위치 밑줄: 입력칸 커서와 같은 좌표계(글자 한 칸 = 1)에 둔다
            mark = Entity(parent=f.text_field.cursor_parent, model="quad", origin=(-0.5, 0.5), y=-1.0,
                          scale=(1, 0.12), color=theme.DANGER, enabled=False)
            self.error_marks[comp] = mark
        self.z_lock_text = Text("레벨 4부터 입력 가능", parent=self, position=(ux(150), uy(self.ROW_Y["z"])),
                                origin=(-0.5, 0), scale=0.7, color=theme.TEXT_SUB, z=-0.02)
        self.hint = Text("", parent=self, position=(ux(107), uy(853), -0.01), origin=(-0.5, 0), scale=0.6,
                         color=theme.TEXT_SUB)

        # 오른쪽: 비용 막대, 상태 줄, 버튼
        bar_left = right - 345
        bar_w = 330
        Text("비용", parent=self, position=(ux(bar_left), uy(714), -0.01), origin=(-0.5, 0), scale=0.75, color=theme.TEXT)
        self.cost_big = Text("", parent=self, position=(ux(bar_left + bar_w), uy(720), -0.01), origin=(0.5, 0), scale=1.3,
                             color=theme.ACCENT_DARK)
        Entity(parent=self, model="quad", origin=(-0.5, 0), position=(ux(bar_left), uy(748)),
               scale=(bar_w * PX, 14 * PX), color=theme.BAR_BG, z=-0.005)
        self.cost_bar = Entity(parent=self, model="quad", origin=(-0.5, 0), position=(ux(bar_left), uy(748), -0.01),
                               scale=(0.0001, 14 * PX), color=COST_COLORS["ok"])
        self.bar_w = bar_w * PX
        self.status = Text("", parent=self, position=(ux(bar_left), uy(776), -0.01), origin=(-0.5, 0), scale=0.65)
        self.preview_btn = Button(text="미리보기 (P)", parent=self, position=(ux(bar_left + 80), uy(822)),
                                  scale=(160 * PX, 46 * PX), color=theme.rgb(226, 240, 255), z=-0.01,
                                  model=Quad(radius=0.3, aspect=160 / 46))
        self.preview_btn.text_color = theme.ACCENT_DARK
        self.preview_btn.on_click = lambda: self.on_preview_toggle and self.on_preview_toggle()
        self.fire_btn = Button(text="발사 (Enter)", parent=self, position=(ux(bar_left + 250), uy(822)),
                               scale=(160 * PX, 46 * PX), color=theme.ACCENT, z=-0.01,
                               model=Quad(radius=0.3, aspect=160 / 46))
        self.fire_btn.on_click = self._submit
        for btn in (self.preview_btn, self.fire_btn):
            btn.text_entity.scale *= 0.8
        # 퀵슬롯(위)과 이전 기록(아래) 버튼. 누르면 수식 패널 위에 목록이 열린다
        self.quick_btn = Button(text="퀵슬롯 (Q)", parent=self, position=(ux(list_btn_x), uy(735)),
                                scale=(130 * PX, 44 * PX), color=theme.rgb(226, 240, 255), z=-0.01,
                                model=Quad(radius=0.3, aspect=130 / 44))
        self.history_btn = Button(text="이전 기록 (H)", parent=self, position=(ux(list_btn_x), uy(789)),
                                  scale=(130 * PX, 44 * PX), color=theme.rgb(226, 240, 255), z=-0.01,
                                  model=Quad(radius=0.3, aspect=130 / 44))
        for btn, kind in ((self.quick_btn, "quick"), (self.history_btn, "history")):
            btn.text_color = theme.ACCENT_DARK
            btn.text_entity.scale *= 0.7
            btn.on_click = (lambda k=kind: self.toggle_list(k))
        self._refresh()

    # 상태 설정 --------------------------------------------------------------
    def set_level(self, level: LevelSpec | None, level_id: int) -> None:
        """레벨을 바꾼다. z 잠금, 안내 문구, 전체 재검사를 반영한다."""
        self.level = level
        self.level_id = level_id
        z_open = bool(level and level.allow_z) or (level is None and level_id >= 4)
        zf = self.fields["z"]
        zf.ignore_input = not z_open
        zf.collision = z_open
        if not z_open:
            zf.text = ""
            zf.active = False
        zf.color = FIELD_COLOR if z_open else LOCKED_COLOR
        self.z_lock_text.enabled = not z_open
        self.z_lock_text.text = "0   레벨 4부터 입력 가능"
        self.hint.text = allowed_hint(level)
        for comp in COMPONENTS:
            self.debouncer.touch(comp, self.clock - DEBOUNCE_SEC)
        self._refresh()

    def set_texts(self, texts: dict[str, str]) -> None:
        """입력칸 내용을 한꺼번에 바꾼다 (핫시트에서 차례가 바뀔 때 각자의 식으로)."""
        for comp in COMPONENTS:
            self.fields[comp].text = texts.get(comp, "")
            self._last_canon[comp] = ""          # 다른 사람(핫시트)의 식 결과를 붙잡고 있지 않게
            self.debouncer.touch(comp, self.clock - DEBOUNCE_SEC)

    def texts(self) -> dict[str, str]:
        """지금 입력칸 내용. 잠긴 z는 "0"."""
        out = {c: self.fields[c].text.strip() for c in COMPONENTS}
        if not self.z_open():
            out["z"] = "0"
        return out

    def z_open(self) -> bool:
        """z 입력칸이 열려 있으면 True."""
        return not self.z_lock_text.enabled

    def any_active(self) -> bool:
        """입력칸 중 하나라도 포커스가 있으면 True. 이때는 WASD와 P를 조작으로 쓰지 않는다."""
        return any(f.active for f in self.fields.values())

    def focus(self, comp: str = "x") -> None:
        """입력칸에 포커스를 준다."""
        for c, f in self.fields.items():
            f.active = (c == comp)

    def blur(self) -> None:
        """모든 입력칸의 포커스를 뺀다."""
        for f in self.fields.values():
            f.active = False

    def set_enabled_input(self, enabled: bool) -> None:
        """자기 차례가 아닐 때 입력과 버튼을 막는다."""
        for comp, f in self.fields.items():
            f.ignore_input = not enabled or (comp == "z" and not self.z_open())
            if not enabled:
                f.active = False
        self.fire_btn.disabled = not enabled or not self.can_fire
        self.preview_btn.disabled = not enabled

    def flash(self, text: str, seconds: float = 3.0) -> None:
        """상태 줄에 seconds초 동안 text를 보여 준다 (발사 거부, 차례 아님 등)."""
        self._flash_text = text
        self._flash_until = self.clock + seconds

    # 퀵슬롯과 이전 기록 (S-049) -------------------------------------------------
    def toggle_list(self, kind: str) -> None:
        """퀵슬롯("quick") 또는 이전 기록("history") 목록을 연다. 같은 목록이 열려 있으면 닫는다."""
        same = self.popup is not None and self.popup.kind == kind
        self.close_list()
        if same:
            return
        self._sound("click")
        items = list(self.slots.slots) if kind == "quick" else list(self.history.items)
        page = self._popup_page if kind == "history" else 0
        self.popup = FormulaListPopup(kind, items, on_pick=self.load_shot, on_close=self.close_list, page=page,
                                      on_clear=self._clear_history if kind == "history" else None)

    def close_list(self) -> None:
        """열린 목록을 닫는다 (없으면 아무것도 안 함)."""
        if self.popup is None:
            return
        from ursina import destroy
        if self.popup.kind == "history":
            self._popup_page = self.popup.page   # 다시 열면 보던 쪽부터
        destroy(self.popup)
        self.popup = None

    def list_open(self) -> bool:
        return self.popup is not None

    def pick_number(self, n: int) -> bool:
        """목록이 열려 있을 때 숫자 키 n으로 고른다."""
        return self.popup is not None and self.popup.pick(n)

    def load_shot(self, shot: fb.SavedShot, name: str) -> None:
        """고른 식을 입력칸에 넣고 목록을 닫는다. z가 잠긴 레벨이면 z는 뺀다."""
        texts, msg = fb.load_result(shot, self.z_open())
        self.set_texts(texts)
        for comp in COMPONENTS:
            f = self.fields[comp]
            f.text_field.cursor.x = len(f.text)
            f.text_field.cursor.y = 0
        self.close_list()
        self.flash(f"{name}: {msg}", 2.5)
        self._sound("click")

    def record_shot(self, texts: dict[str, str], level_id: int, note: str) -> None:
        """쏜 식을 이전 기록 맨 위에 남긴다. 다음에 열면 1쪽부터."""
        self.history.add(texts, level_id, note)
        self._popup_page = 0

    def _clear_history(self) -> None:
        self.history.clear()
        self._popup_page = 0
        self.close_list()
        self.flash("이전 기록을 지웠습니다", 2.0)

    def _sound(self, name: str) -> None:
        if self.on_sound is not None:
            self.on_sound(name)

    # 내부 동작 --------------------------------------------------------------
    def _field_input(self, field: InputField, comp: str):
        """입력칸의 input을 감싼다. 포커스 중 Tab이면 press_tab으로 처리하고 키를 먹는다 (뒤의 엔티티에 안 감)."""
        original = field.input

        def handler(key: str):
            if key == "tab" and field.active:
                # Ursina 7은 True를 돌려줘도 키를 먹지 않아서, 포커스를 넘겨받은 칸이 같은 Tab을 또 처리한다.
                # 한 프레임에 Tab은 한 번만 처리한다.
                frame = self._frame()
                if frame != self._tab_frame:
                    self._tab_frame = frame
                    self.press_tab(comp)
                return True
            if key in DELETE_KEYS and field.active:
                self._delete_forward(field, comp)
                return True
            if field.active:
                from ursina import held_keys
                ch = raw_key_char(key, bool(held_keys["shift"]), bool(held_keys["control"]), bool(held_keys["alt"]))
                if ch is not None:
                    self._keys.setdefault(self._frame(), (comp, [], []))[1].append(ch)
            return original(key)

        return handler

    def _field_text_input(self, field: InputField, comp: str):
        """입력칸의 글자 입력을 감싼다.

        - 들어온 글자를 기록해 둔다 (대체 입력과 겹치지 않게, B-014).
        - Ursina가 "("를 치면 ")"를 저절로 붙이는 것을 끈다. 사용자가 ")"까지 치면 "sin(t))"가 되었다.
        """
        tf = field.text_field
        original = tf.text_input

        def handler(key: str):
            if not tf.active:
                return
            self._keys.setdefault(self._frame(), (comp, [], []))[2].append(key)
            self._insert(field, key, original)

        return handler

    @staticmethod
    def _insert(field: InputField, key: str, original) -> None:
        """글자 하나를 커서 자리에 넣는다. 괄호를 자동으로 닫지 않는다."""
        tf = field.text_field
        original(key)
        if key in "([{":
            closer = {"(": ")", "[": "]", "{": "}"}[key]
            x, y = int(tf.cursor.x), int(tf.cursor.y)
            lines = tf.text.split("\n")
            if y < len(lines) and lines[y][x:x + 1] == closer:
                lines[y] = lines[y][:x] + lines[y][x + 1:]
                field.text = "\n".join(lines)
                tf.cursor.x, tf.cursor.y = x, y

    def _delete_forward(self, field: InputField, comp: str) -> None:
        """Del: 선택한 글이 있으면 그것을, 없으면 커서 오른쪽 글자 하나를 지운다 (B-020)."""
        tf = field.text_field
        if tf.selection and tf.selection[0] != tf.selection[1]:
            tf.delete_selected()                # Backspace와 같이 선택 영역부터 지운다
        else:
            x, y = int(tf.cursor.x), int(tf.cursor.y)
            after = delete_forward(field.text, x, y)
            if after == field.text:
                return                          # 맨 끝: 지울 것이 없다
            field.text = after                  # text를 넣으면 커서가 끝으로 가므로 되돌린다
            tf.cursor.x, tf.cursor.y = x, y
            tf.render()
        self._changed(comp)

    def _flush_missing_keys(self) -> None:
        """지난 프레임들에서 키는 눌렸는데 글자 이벤트가 안 온 글자를 직접 넣는다 (B-014)."""
        now = self._frame()
        for frame in [f for f in self._keys if f < now]:
            comp, raw, typed = self._keys.pop(frame)
            field = self.fields[comp]
            if not field.active or field.ignore_input:
                continue
            lost = missing_chars(raw, typed)
            if lost:
                # 실제 PC에서 이 대체 입력이 쓰였는지 로그로 확인할 수 있게 남긴다
                import logging
                logging.getLogger(__name__).info("글자 이벤트 없이 키로 넣음: %r", "".join(lost))
            for ch in lost:
                self._insert(field, ch, field.text_field.__class__.text_input.__get__(field.text_field))

    @staticmethod
    def _frame() -> int:
        """지금 프레임 번호 (한 프레임에 Tab을 한 번만 처리하려고 쓴다)."""
        from panda3d.core import ClockObject
        return ClockObject.getGlobalClock().getFrameCount()

    def example(self, comp: str) -> str:
        """comp 칸의 회색 예시 식. 시연 게임이면 대본 식, 아니면 레벨별 예시."""
        if self.example_override is not None:
            return self.example_override.get(comp, "")
        return example_for(self.level_id, comp)

    def fill_examples(self) -> bool:
        """시연 게임: 빈 칸 모두에 예시 식을 채운다. 하나라도 채웠으면 True."""
        filled = False
        for comp in COMPONENTS:
            f = self.fields[comp]
            locked = comp == "z" and not self.z_open()
            example = self.example(comp)
            if tab_action(f.text, example, locked) == "fill":
                f.text = example
                f.text_field.cursor.x = len(example)
                f.text_field.cursor.y = 0
                self._changed(comp)
                filled = True
        return filled

    def tab_focus(self) -> None:
        """포커스가 없을 때 Tab: x 칸에 포커스만 준다. 같은 Tab으로 예시까지 채우지 않게 이 프레임을 기록한다.

        시연 게임(예시 식이 대본에서 옴)이면 포커스 없이 바로 세 칸을 채운다. 그대로 Enter를 누르면 발사된다.
        """
        self._tab_frame = self._frame()
        if self.example_override and self.fill_examples():
            return
        self.focus("x")

    def press_tab(self, comp: str) -> None:
        """Tab: 빈 칸에 회색 예시가 보이면 그 식을 채우고, 아니면 다음 칸으로 포커스를 옮긴다."""
        f = self.fields[comp]
        locked = comp == "z" and not self.z_open()
        example = self.example(comp)
        if self.example_override and tab_action(f.text, example, locked) == "fill":
            self.fill_examples()        # 시연 게임: 한 번에 세 칸 모두
        elif tab_action(f.text, example, locked) == "fill":
            f.text = example
            f.text_field.cursor.x = len(example)
            f.text_field.cursor.y = 0
            self._changed(comp)
        else:
            self.focus(next_component(comp, self.z_open()))

    def _changed(self, comp: str) -> None:
        """입력이 바뀌었다: 디바운스 타이머를 다시 건다."""
        self.debouncer.touch(comp, self.clock)
        self.error_marks[comp].enabled = False

    def _submit(self) -> None:
        """Enter나 발사 버튼."""
        if self.can_fire and self.on_fire:
            self.on_fire()

    def _run_checks(self, comps: list[str]) -> None:
        """디바운스가 끝난 성분을 검사한다."""
        texts = self.texts()
        for comp in comps:
            src = texts[comp] or "0"
            if self.check is None:
                res = None
            else:
                res = safe_check(self.check, src, comp, self.level)
            if res is None:
                self.checker_ready = False
                self.results[comp] = ComponentResult()
            else:
                self.checker_ready = True
                self.results[comp] = res
        if comps and self.on_formula_changed:
            self.on_formula_changed()

    def _refresh(self) -> None:
        """비용, 정규화 식, 오류 표시, 막대, 상태 줄, 버튼을 결과에 맞게 다시 그린다."""
        cap = self.level.cost_cap if self.level else None
        for comp in COMPONENTS:
            r = self.results[comp]
            if r.canonical:
                self._last_canon[comp] = r.canonical
            text, stale = canon_display(r, self._last_canon[comp])
            set_text_if_changed(self.canon_texts[comp], text)
            # 지난 값을 붙잡고 있는 동안은 흐리게 (지금 식의 결과가 아님을 알 수 있게)
            want = CANON_STALE if stale else theme.CANON
            if self.canon_texts[comp].color != want:
                self.canon_texts[comp].color = want
            set_text_if_changed(self.cost_texts[comp], "" if r.cost is None else str(r.cost))
            mark = self.error_marks[comp]
            err = r.errors[0] if r.errors else None
            if err is not None and err.col is not None:
                mark.x = err.col
                mark.enabled = True
            else:
                mark.enabled = False
            self.fields[comp].highlight_color = theme.FIELD_ACTIVE
        total = total_cost(self.results)
        level_key = cost_level(total, cap)
        if cap is None:
            set_text_if_changed(self.cost_big, "? / ?")
        else:
            set_text_if_changed(self.cost_big, f"{'?' if total is None else total} / {cap}")
        ratio = 0.0 if (total is None or not cap) else min(1.0, total / cap)
        self.cost_bar.scale_x = max(0.0001, self.bar_w * ratio)
        self.cost_bar.color = COST_COLORS[level_key]
        text, ok = status_line(self.results, cap, self.checker_ready, self.debouncer.waiting)
        if self.clock < self._flash_until:
            set_text_if_changed(self.status, self._flash_text)
            self.status.color = theme.PINK
        else:
            set_text_if_changed(self.status, text)
            self.status.color = theme.OK if ok else theme.DANGER
        self.can_fire = ok
        self.fire_btn.disabled = not ok
        self.fire_btn.color = theme.ACCENT if ok else theme.rgb(170, 185, 205)

    def update(self) -> None:
        """매 프레임: 디바운스가 끝난 성분을 검사하고 표시를 갱신한다."""
        from ursina import time
        self.clock += time.dt
        self._flush_missing_keys()
        # 포커스 칸은 파란 테두리 대신 밝은 배경으로 표시한다
        for comp, f in self.fields.items():
            if comp == "z" and not self.z_open():
                continue
            f.color = theme.FIELD_ACTIVE if f.active else FIELD_COLOR
        for comp, ph in self.placeholders.items():
            locked = comp == "z" and not self.z_open()
            set_text_if_changed(ph, placeholder_text(self.example(comp), self.fields[comp].text, locked))
        due = self.debouncer.due(self.clock)
        if due:
            self._run_checks(due)
        self._refresh()
