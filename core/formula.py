"""수식 파싱, 정규화, 비용 계산, 컴파일 (03 수식 시스템). 담당: 에이전트 A.

처리 단계:
    1. 사전 검사: 길이 120자 이하, 허용 문자만
    2. ast.parse(mode="eval")
    3. AST 화이트리스트 + 레벨 권한 1차 검사 (입력 그대로 기준)
    4. AST를 재귀로 돌며 sympy 트리를 직접 만든다 (문자열 sympify 금지)
    5. 정규화 후보 {원식, expand, factor, cancel, 삼각 항등식 규칙} (명세 변경 기록 S-012)
    6. 레벨 권한 2차 검사 (정규화된 식 기준)
    7. 통과한 후보 중 비용이 가장 낮은 것을 고른다
    8. math 함수 호출로 이루어진 파이썬 클로저 트리로 컴파일

안전 원칙: 문자열을 실행하는 코드(eval, exec, compile, 문자열 sympify, lambdify)는
어디에도 쓰지 않는다. 입력은 ast 노드로만 다루고, 허용 목록에 없는 노드는 전부 거부한다.
"""

from __future__ import annotations

import ast
import math
import string
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

import sympy as sp
from sympy.logic.boolalg import BooleanFalse, BooleanTrue
from sympy.simplify.fu import TR2i, TR5, TR6
from sympy.printing.precedence import precedence
from sympy.printing.str import StrPrinter

from core.levels import unlock_level_of, unlock_level_of_func
from core.types import CompiledShot, Component, FormulaError, LevelSpec, ShotSpec

# ---------------------------------------------------------------------------
# 제한값 (03 수식 시스템)
# ---------------------------------------------------------------------------

MAX_LEN = 120                 # 성분 하나의 최대 글자 수
MAX_NODES = 60                # AST 식 노드 최대 개수
MAX_DEPTH = 12                # AST 식 노드 최대 깊이
MAX_CANDIDATE_NODES = 200     # 정규화 후보의 sympy 노드 수가 이보다 크면 버린다
MAX_CONST = 1000              # 상수 절댓값 한도
MAX_DECIMALS = 2              # 상수 소수점 아래 자릿수 한도
POW_MIN, POW_MAX = 2, 5       # 입력에 쓸 수 있는 정수 지수 범위
# t에 대한 차수 상한 추정치. ((t+1)**5)**5 ... 처럼 지수를 겹쳐 expand가 폭주하는 것을 막는다
# (명세 변경 기록 S-011)
MAX_DEGREE_BOUND = 15
EVAL_LIMIT = 1e4              # 평가 결과 절댓값이 이보다 크면 fizzle
# t가 없는 상수 부분(예: 27.5**5, exp(9))의 절댓값 한도. 좌표 한도 1e4보다 넉넉하게 둔다 (B-003)
MAX_CONST_VALUE = 1e6
# factor, cancel을 시도하는 최대 차수. 높은 차수의 기약 다항식 인수분해는 느리다
MAX_FACTOR_DEGREE = 12

# 허용 문자: 영문, 숫자, 공백, + - * / ( ) . , < > =
ALLOWED_CHARS = frozenset(string.ascii_letters + string.digits + " +-*/().,<>=")

# 입력에 쓸 수 있는 함수 이름과 인자 개수. where는 구간 함수라 allow_piecewise로 연다
FUNC_ARITY = {"sin": 1, "cos": 1, "tan": 1, "exp": 1, "log": 1, "sqrt": 1, "abs": 1, "where": 3}

# 시간 변수. 비행 시간은 0 이상이므로 nonnegative로 두면 abs(t) → t 같은 정리가 된다
T = sp.Symbol("t", nonnegative=True)

# 이름 → sympy 상수
_CONST_NAMES = {"pi": sp.pi, "e": sp.E}

# 입력 함수 이름 → sympy 함수
_SYMPY_FUNCS = {
    "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
    "exp": sp.exp, "log": sp.log, "sqrt": sp.sqrt, "abs": sp.Abs,
}

# sympy 함수 클래스 → (입력 이름, 비용). 2차 권한 검사, 비용, 컴파일에서 같이 쓴다
_FUNC_INFO = {
    sp.sin: ("sin", 3), sp.cos: ("cos", 3), sp.tan: ("tan", 4),
    sp.exp: ("exp", 5), sp.log: ("log", 5), sp.Abs: ("abs", 2),
}

# 비교 연산 AST → sympy 관계식, 그리고 비교 기호 문자열
_COMPARE_OPS = {ast.Lt: sp.Lt, ast.LtE: sp.Le, ast.Gt: sp.Gt, ast.GtE: sp.Ge}
_AST_REL = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}

# 입력 함수 이름 → math 함수 (상수 부분을 미리 계산할 때)
_MATH_BY_NAME = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "exp": math.exp,
                 "log": math.log, "sqrt": math.sqrt, "abs": abs}

_UNDEFINED_MESSAGE = "정의되지 않는 식입니다 (0으로 나누기, 음수의 로그 등)"

# 비용 상수 (03 수식 시스템 · 비용 표)
COST_ATOM = 1        # t, pi, e, 정수 상수
COST_ADD = 1         # +, -, 부호 반전
COST_MUL = 2
COST_DIV = 3
COST_POW = 4         # 정수 거듭제곱
COST_SQRT = 4
COST_BRANCH = 5      # 구간 분기 하나 6 = 분기 5 + 비교 연산 1
COST_COMPARE = 1


class _Reject(Exception):
    """검사 도중 더 진행할 수 없을 때 오류 목록을 들고 빠져나오기 위한 내부 예외."""

    def __init__(self, errors: list[FormulaError]):
        super().__init__(errors)
        self.errors = errors


# ---------------------------------------------------------------------------
# 1~3단계: 사전 검사, 파싱, 화이트리스트 + 1차 권한 검사
# ---------------------------------------------------------------------------

def _precheck(src: str, comp: Component) -> None:
    """길이와 문자를 검사한다. 문제가 있으면 _Reject."""
    if len(src) > MAX_LEN:
        raise _Reject([FormulaError(comp, "too_long", f"수식이 너무 깁니다 ({MAX_LEN}자 이하)")])
    bad = [(i, ch) for i, ch in enumerate(src) if ch not in ALLOWED_CHARS]
    if bad:
        # 같은 문자를 여러 번 알려 주지 않도록 처음 나온 순서대로 한 번씩만 모은다
        shown = "".join(dict.fromkeys(ch for _, ch in bad))
        raise _Reject([FormulaError(comp, "bad_char", f"쓸 수 없는 문자가 있습니다: {shown!r}", col=bad[0][0])])


def _parse(src: str, comp: Component) -> ast.Expression:
    """ast.parse(mode='eval'). 문법 오류는 syntax 오류로 바꾼다."""
    try:
        return ast.parse(src, mode="eval")
    except SyntaxError as exc:
        offset = exc.offset or 1
        raise _Reject([FormulaError(comp, "syntax", f"수식 문법이 잘못되었습니다 ({offset}번째 글자 근처)",
                                    col=offset - 1)]) from None
    except (RecursionError, MemoryError, ValueError):
        # 괄호를 아주 깊게 겹친 입력 등. 120자 제한 안에서는 거의 안 나오지만 막아 둔다
        raise _Reject([FormulaError(comp, "too_complex", "수식이 너무 복잡합니다")]) from None


def _locked_message(name: str) -> str:
    """잠긴 함수 안내 문구. 몇 레벨부터 열리는지 알려 준다."""
    lv = unlock_level_of_func(name)
    if lv is None:
        return f"{name}은(는) 쓸 수 없습니다"
    return f"{name}은(는) 레벨 {lv}부터 쓸 수 있습니다"


def _piecewise_message() -> str:
    """구간 함수 잠김 안내 문구."""
    return f"구간 함수(if-else, where)는 레벨 {unlock_level_of('allow_piecewise')}부터 쓸 수 있습니다"


class _Validator:
    """AST를 돌며 허용 목록과 1차 레벨 권한을 검사한다. 오류는 모아서 한 번에 돌려준다."""

    def __init__(self, src: str, comp: Component, level: LevelSpec):
        self.src = src
        self.comp = comp
        self.level = level
        self.errors: list[FormulaError] = []
        self.nodes = 0          # 식 노드 개수 (연산자, Load 같은 부속 노드는 세지 않음)
        self.max_depth = 0

    def err(self, code: str, message: str, node: ast.AST | None = None) -> None:
        """오류를 하나 추가한다. 같은 코드와 문구는 한 번만 남긴다."""
        col = getattr(node, "col_offset", None) if node is not None else None
        if any(e.code == code and e.message == message for e in self.errors):
            return
        self.errors.append(FormulaError(self.comp, code, message, col=col))

    def check(self, tree: ast.Expression) -> None:
        """트리 전체를 검사한다."""
        self.visit(tree.body, 1)
        if self.nodes > MAX_NODES or self.max_depth > MAX_DEPTH:
            self.err("too_complex", "수식이 너무 복잡합니다")

    def visit(self, node: ast.AST, depth: int) -> None:
        """노드 하나를 검사하고 자식으로 내려간다."""
        self.nodes += 1
        self.max_depth = max(self.max_depth, depth)
        # 노드 수가 너무 많으면 더 볼 필요가 없다 (거대한 입력에서 시간 낭비 방지)
        if self.nodes > MAX_NODES * 2:
            return

        if isinstance(node, ast.BinOp):
            if isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                self.visit(node.left, depth + 1)
                self.visit(node.right, depth + 1)
            elif isinstance(node.op, ast.Pow):
                self.visit_pow(node, depth)
            else:
                self.err("forbidden_node", "이 문법은 쓸 수 없습니다", node)
        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, (ast.USub, ast.UAdd)):
                self.visit(node.operand, depth + 1)
            else:
                self.err("forbidden_node", "이 문법은 쓸 수 없습니다", node)
        elif isinstance(node, ast.Constant):
            self.check_constant(node)
        elif isinstance(node, ast.Name):
            self.check_name(node)
        elif isinstance(node, ast.Call):
            self.visit_call(node, depth)
        elif isinstance(node, ast.IfExp):
            if not self.level.allow_piecewise:
                self.err("locked_function", _piecewise_message(), node)
            self.visit_compare(node.test, depth + 1)
            self.visit(node.body, depth + 1)
            self.visit(node.orelse, depth + 1)
        else:
            # Attribute, Subscript, Lambda, 비교(조건 위치가 아닌 곳), 문자열, 튜플 등 전부 거부
            self.err("forbidden_node", "이 문법은 쓸 수 없습니다", node)

    def visit_pow(self, node: ast.BinOp, depth: int) -> None:
        """** 검사. 지수는 2~5 정수 상수만 허용한다 (9**9**9 같은 폭주 방지)."""
        if not self.level.allow_pow:
            self.err("locked_function", f"거듭제곱(**)은 레벨 {unlock_level_of('allow_pow')}부터 쓸 수 있습니다", node)
        self.visit(node.left, depth + 1)
        ex = node.right
        ok = (isinstance(ex, ast.Constant) and type(ex.value) is int and POW_MIN <= ex.value <= POW_MAX)
        if not ok:
            self.err("bad_constant", f"지수는 {POW_MIN}~{POW_MAX} 사이의 정수만 쓸 수 있습니다", ex)
        # 지수 상수는 노드 수에는 넣되 비용과 상수 검사는 따로 하지 않는다
        self.nodes += 1

    def check_constant(self, node: ast.Constant) -> None:
        """상수 검사: int 또는 float만, 절댓값 1000 이하, 소수점 아래 2자리 이하."""
        value = node.value
        if type(value) not in (int, float):
            # bool, str, complex, None, Ellipsis 등
            self.err("bad_constant" if isinstance(value, (bool, complex)) else "forbidden_node",
                     "상수는 숫자만 쓸 수 있습니다", node)
            return
        r = _rational_of(self.src, node)
        if r is None or abs(r) > MAX_CONST or (10 ** MAX_DECIMALS) % r.q != 0:
            self.err("bad_constant", f"상수는 {MAX_CONST} 이하, 소수점 아래 {MAX_DECIMALS}자리까지입니다", node)

    def check_name(self, node: ast.Name) -> None:
        """이름 검사: t, pi, e만. 함수 이름은 호출 위치에서만 쓸 수 있다."""
        name = node.id
        if name == "t" or name in _CONST_NAMES:
            return
        if name in FUNC_ARITY:
            self.err("unknown_name", f"{name}은(는) 함수라서 {name}(...) 모양으로 써야 합니다", node)
        else:
            self.err("unknown_name", f"알 수 없는 이름: {name} (변수는 t만 쓸 수 있습니다)", node)

    def visit_call(self, node: ast.Call, depth: int) -> None:
        """함수 호출 검사: 이름 호출만, 키워드 인자 금지, 인자 개수 고정, 레벨 권한."""
        func = node.func
        if not isinstance(func, ast.Name):
            self.err("forbidden_node", "이 문법은 쓸 수 없습니다", node)
            return
        name = func.id
        if name not in FUNC_ARITY:
            if name == "t" or name in _CONST_NAMES:
                self.err("forbidden_node", f"{name}은(는) 함수가 아닙니다", node)
            else:
                self.err("unknown_name", f"알 수 없는 이름: {name} (변수는 t만 쓸 수 있습니다)", node)
            return
        if node.keywords or any(isinstance(a, ast.Starred) for a in node.args):
            self.err("forbidden_node", "이 문법은 쓸 수 없습니다", node)
            return
        if len(node.args) != FUNC_ARITY[name]:
            self.err("syntax", f"{name}에는 인자를 {FUNC_ARITY[name]}개 넣어야 합니다", node)
            return
        if name == "where":
            if not self.level.allow_piecewise:
                self.err("locked_function", _piecewise_message(), node)
            self.visit_compare(node.args[0], depth + 1)
            self.visit(node.args[1], depth + 1)
            self.visit(node.args[2], depth + 1)
            return
        if name not in self.level.funcs:
            self.err("locked_function", _locked_message(name), node)
        self.visit(node.args[0], depth + 1)

    def visit_compare(self, node: ast.AST, depth: int) -> None:
        """구간 함수의 조건 검사: 비교 연산 하나 (<, <=, >, >=)만."""
        self.nodes += 1
        self.max_depth = max(self.max_depth, depth)
        if (not isinstance(node, ast.Compare) or len(node.ops) != 1
                or type(node.ops[0]) not in _COMPARE_OPS):
            self.err("forbidden_node", "조건은 t < 2 처럼 비교 하나만 쓸 수 있습니다", node)
            return
        self.visit(node.left, depth + 1)
        self.visit(node.comparators[0], depth + 1)


def _rational_of(src: str, node: ast.Constant) -> sp.Rational | None:
    """숫자 상수를 정확한 유리수로 바꾼다. 입력 글자를 그대로 써서 부동소수 오차를 없앤다.

    예: "2.75" → 11/4. 문자열 sympify가 아니라 Rational의 숫자 문자열 생성자만 쓴다.
    """
    value = node.value
    if type(value) is int:
        return sp.Rational(value)
    text = ast.get_source_segment(src, node) or repr(value)
    try:
        r = sp.Rational(text)
    except (TypeError, ValueError):
        try:
            r = sp.Rational(repr(value))
        except (TypeError, ValueError):
            return None
    return r if r.is_finite else None


# ---------------------------------------------------------------------------
# 4단계: AST → sympy 직접 변환
# ---------------------------------------------------------------------------

class _Converter:
    """검사를 통과한 AST를 sympy 식으로 옮긴다.

    옮기면서 두 가지를 같이 센다.
    - t에 대한 차수 상한: ((t+1)**5)**5 처럼 지수를 겹쳐 expand가 폭주하는 입력을 막는다.
    - t가 없는 상수 부분의 실제 값(float): exp(27.57**5) 같은 거대한 상수는 sympy가
      부호를 판단하려고 수십 자리 정밀도로 계산하다 몇 초씩 멈춘다 (B-003).
      그래서 상수 부분은 math로 먼저 계산해 보고, 정의되지 않거나 너무 크면 거부한다.
    """

    def __init__(self, src: str, comp: Component):
        self.src = src
        self.comp = comp

    def convert(self, node: ast.AST) -> tuple[sp.Basic, int]:
        """(sympy 식, 차수 상한)."""
        expr, deg, _ = self._conv(node)
        return expr, deg

    def _bound(self, deg: int) -> int:
        """차수 상한을 검사한다. expand가 수만 개 항을 만드는 입력을 미리 막는다."""
        if deg > MAX_DEGREE_BOUND:
            raise _Reject([FormulaError(self.comp, "too_complex", "수식이 너무 복잡합니다 (차수가 너무 높습니다)")])
        return deg

    def _const(self, compute: Callable[[], float]) -> float:
        """상수 부분의 값을 math로 계산한다. 정의되지 않으면 undefined, 너무 크면 bad_constant."""
        try:
            v = float(compute())
        except (ZeroDivisionError, ValueError, OverflowError, TypeError):
            raise _Reject([FormulaError(self.comp, "undefined", _UNDEFINED_MESSAGE)]) from None
        if not math.isfinite(v):
            raise _Reject([FormulaError(self.comp, "undefined", _UNDEFINED_MESSAGE)])
        if abs(v) > MAX_CONST_VALUE:
            raise _Reject([FormulaError(self.comp, "bad_constant",
                                        f"상수 부분의 값이 너무 큽니다 ({MAX_CONST_VALUE:.0e} 이하)")])
        return v

    def _conv(self, node: ast.AST) -> tuple[sp.Basic, int, float | None]:
        """(sympy 식, 차수 상한, 상수 값 또는 None). t가 들어 있으면 상수 값은 None."""
        if isinstance(node, ast.Constant):
            r = _rational_of(self.src, node)
            return r, 0, float(r)
        if isinstance(node, ast.Name):
            if node.id == "t":
                return T, 1, None
            c = _CONST_NAMES[node.id]
            return c, 0, float(c)
        if isinstance(node, ast.UnaryOp):
            a, d, va = self._conv(node.operand)
            if isinstance(node.op, ast.USub):
                return -a, d, (None if va is None else -va)
            return a, d, va
        if isinstance(node, ast.BinOp):
            a, da, va = self._conv(node.left)
            if isinstance(node.op, ast.Pow):
                n = node.right.value
                deg = self._bound(da * n)
                v = None if va is None else self._const(lambda: va ** n)
                return sp.Pow(a, n), deg, v
            b, db, vb = self._conv(node.right)
            both = va is not None and vb is not None
            if isinstance(node.op, ast.Add):
                return sp.Add(a, b), max(da, db), (self._const(lambda: va + vb) if both else None)
            if isinstance(node.op, ast.Sub):
                return sp.Add(a, -b), max(da, db), (self._const(lambda: va - vb) if both else None)
            deg = self._bound(da + db)
            if isinstance(node.op, ast.Mult):
                return sp.Mul(a, b), deg, (self._const(lambda: va * vb) if both else None)
            # 나눗셈은 sympy처럼 a * b**-1로 만든다
            if vb is not None:
                self._const(lambda: 1.0 / vb)   # 상수 0으로 나누기는 여기서 막는다
            return sp.Mul(a, sp.Pow(b, -1)), deg, (self._const(lambda: va / vb) if both else None)
        if isinstance(node, ast.Call):
            name = node.func.id
            if name == "where":
                return self._piecewise(node.args[0], node.args[1], node.args[2])
            a, _, va = self._conv(node.args[0])
            v = None if va is None else self._const(lambda: _MATH_BY_NAME[name](va))
            # 함수 값은 t의 다항식이 아니므로 차수 상한은 1로 본다 (인자 쪽은 이미 검사됨)
            return _SYMPY_FUNCS[name](a), (0 if va is not None else 1), v
        if isinstance(node, ast.IfExp):
            return self._piecewise(node.test, node.body, node.orelse)
        # 화이트리스트를 통과했다면 여기 올 수 없다
        raise _Reject([FormulaError(self.comp, "forbidden_node", "이 문법은 쓸 수 없습니다")])

    def _piecewise(self, test: ast.Compare, body: ast.AST, orelse: ast.AST) -> tuple[sp.Basic, int, float | None]:
        """a if 조건 else b 를 sympy Piecewise로. 조건과 두 값이 모두 상수면 값도 계산한다."""
        left, dl, vl = self._conv(test.left)
        right, dr, vr = self._conv(test.comparators[0])
        cond = _COMPARE_OPS[type(test.ops[0])](left, right)
        a, da, va = self._conv(body)
        b, db, vb = self._conv(orelse)
        v = None
        if vl is not None and vr is not None:
            v = va if _REL_OPS[_AST_REL[type(test.ops[0])]](vl, vr) else vb
        return sp.Piecewise((a, cond), (b, True)), max(da, db, dl, dr), v


# ---------------------------------------------------------------------------
# 5단계: 정규화 후보
# ---------------------------------------------------------------------------

_UNDEFINED = (sp.I, sp.zoo, sp.nan, sp.oo, -sp.oo)


def _node_count(expr: sp.Basic, limit: int) -> int:
    """sympy 트리의 노드 수. limit을 넘으면 거기서 멈추고 limit + 1을 돌려준다."""
    n = 0
    for _ in sp.preorder_traversal(expr):
        n += 1
        if n > limit:
            break
    return n


def _is_defined(expr: sp.Basic) -> bool:
    """허수, 무한대, nan이 들어 있지 않은지. log(-1), 1/0 같은 상수가 여기서 걸린다."""
    return not expr.has(*_UNDEFINED)


def _pythagoras_sin(expr: sp.Basic) -> sp.Basic | None:
    """sin(x)**2 → 1 - cos(x)**2 로 바꾼 뒤 전개한다. sin(t)**2 + cos(t)**2 → 1 같은 정리용.

    바뀐 것이 없으면 None (전개는 expand 후보가 이미 했으므로 다시 하지 않는다. 시간 절약).
    """
    changed = TR5(expr)
    return None if changed == expr else sp.expand(changed)


def _pythagoras_cos(expr: sp.Basic) -> sp.Basic | None:
    """cos(x)**2 → 1 - sin(x)**2 로 바꾼 뒤 전개한다."""
    changed = TR6(expr)
    return None if changed == expr else sp.expand(changed)


def _rational_only(fn: Callable[[sp.Basic], sp.Basic]) -> Callable[[sp.Basic], sp.Basic | None]:
    """factor, cancel은 t의 유리식(함수, 구간 없음)일 때만 쓴다.

    삼각함수나 구간 함수가 섞인 식에서는 factor가 몇 초씩 걸리는 경우가 있었다 (명세 변경 기록 S-012).
    차수 상한(MAX_DEGREE_BOUND) 덕분에 유리식의 factor는 빠르다.
    """
    def wrapped(expr: sp.Basic) -> sp.Basic | None:
        # 계수가 유리수인 t의 유리식만. pi, e, exp(2) 같은 상수가 섞이면 factor가 그것을
        # 또 하나의 변수로 보고 다변수 인수분해를 하느라 1초 가까이 걸렸다 (B-003)
        if (expr.free_symbols - {T} or expr.has(sp.Piecewise) or not expr.is_rational_function(T)
                or expr.atoms(sp.Function, sp.NumberSymbol)):
            return None
        num, den = sp.fraction(sp.together(expr))
        if max(sp.degree(num, T), sp.degree(den, T)) > MAX_FACTOR_DEGREE:
            return None
        return fn(expr)
    return wrapped


# 정규화 변환 목록. 순서가 비용 동점일 때의 우선순위다 (원식이 맨 앞).
# 명세의 {simplify, expand, factor, trigsimp} 중 simplify와 trigsimp는 시간 상한이 없어
# 60노드 입력에서도 1초를 넘겨서, 한 번만 훑는 규칙 변환(fu의 TR 규칙)으로 바꿨다 (S-012).
_NORMALIZERS: tuple[Callable[[sp.Basic], sp.Basic | None], ...] = (
    sp.expand,                     # (t+1)*(t-1) → t**2 - 1
    _rational_only(sp.factor),     # t**2 + 2*t + 1 → (t + 1)**2
    _rational_only(sp.cancel),     # (t**2 - 1)/(t - 1) → t + 1
    _pythagoras_sin,               # sin(t)**2 + cos(t)**2 → 1
    _pythagoras_cos,
    TR2i,                          # sin(t)/cos(t) → tan(t)
)


# 정규화하는 동안 pi, e를 잠시 양수 기호로 바꿔 둔다. 그대로 두면 sympy가 (t - 2*pi + 67)**5를
# 전개하면서 항마다 부호를 판단하려고 pi를 수치 계산해 수백 ms가 걸렸다 (B-003)
_PI_MASK = sp.Symbol("_pi_mask", positive=True)
_E_MASK = sp.Symbol("_e_mask", positive=True)


def _mask(expr: sp.Basic) -> tuple[sp.Basic, dict]:
    """정규화 전에 식을 가린다. (가린 식, 되돌리기 표).

    - pi, e → 양수 기호
    - 함수의 인자 → 기호. cos(인자)의 인자를 전개하면 sympy가 인자가 pi의 배수인지
      확인하느라 느려진다 (B-003). 함수 인자는 입력 그대로 두고 바깥 구조만 정규화한다.
      같은 인자는 같은 기호가 되므로 sin(u)**2 + cos(u)**2 → 1 은 그대로 된다.
    """
    unmask = {_PI_MASK: sp.pi, _E_MASK: sp.E}
    arg_syms: dict[sp.Basic, sp.Symbol] = {}
    repl: dict[sp.Basic, sp.Basic] = {sp.pi: _PI_MASK, sp.E: _E_MASK}
    for node in sp.preorder_traversal(expr):
        if isinstance(node, sp.Function) and node.func in _FUNC_INFO:
            arg = node.args[0]
            if arg not in arg_syms:
                sym = sp.Symbol(f"_arg{len(arg_syms)}")
                arg_syms[arg] = sym
                unmask[sym] = arg
            repl[node] = node.func(arg_syms[arg])
    return expr.xreplace(repl), unmask


def _candidates(expr: sp.Basic) -> list[sp.Basic]:
    """정규화 후보 {원식, 전개, 인수분해, 약분, 삼각 항등식, sin/cos → tan}."""
    out = [expr]
    masked, unmask = _mask(expr)
    for fn in _NORMALIZERS:
        try:
            c = fn(masked)
            if c is not None:
                c = c.xreplace(unmask)
        except Exception:  # sympy 내부 오류는 그 후보만 버린다 (후보는 선택 사항이라 안전)
            continue
        if c is None or _node_count(c, MAX_CANDIDATE_NODES) > MAX_CANDIDATE_NODES or not _is_defined(c):
            continue
        if all(c != o for o in out):
            out.append(c)
    return out


# ---------------------------------------------------------------------------
# 6단계: 2차 레벨 권한 검사 (정규화된 식 기준)
# ---------------------------------------------------------------------------

def _violation(expr: sp.Basic, level: LevelSpec, comp: Component) -> FormulaError | None:
    """정규화된 식이 레벨 권한을 어기면 첫 오류를, 아니면 None을 돌려준다.

    t가 없는 상수 부분은 검사하지 않는다. 예: 레벨 2에서 e**2는 sympy가 exp(2)로 바꾸지만
    상수일 뿐이라 막을 이유가 없다. 상수로는 새로운 궤적을 만들 수 없다.
    """
    def walk(e: sp.Basic) -> FormulaError | None:
        if not e.has(T):
            return None
        if isinstance(e, sp.Pow):
            ex = e.exp
            if ex.is_Integer:
                if abs(int(ex)) >= 2 and not level.allow_pow:
                    return _degree_error(level, comp)
            elif ex.is_Rational and ex.q == 2:
                if "sqrt" not in level.funcs:
                    return FormulaError(comp, "locked_function", _locked_message("sqrt"))
                if abs(ex.p) > 1 and not level.allow_pow:
                    return _degree_error(level, comp)
            elif not ({"exp", "log"} <= level.funcs):
                # t**(1/3), 2**t 같은 일반 거듭제곱은 exp(log(..)*..)와 같아서 exp, log 권한이 필요
                return FormulaError(comp, "locked_function", _locked_message("exp"))
        elif isinstance(e, sp.Function) and not isinstance(e, sp.Piecewise):
            info = _FUNC_INFO.get(e.func)
            if info is None:
                # 정규화가 sinh, sec 같은 표에 없는 함수를 만들어 낸 경우. 이 후보는 쓰지 않는다
                return FormulaError(comp, "forbidden_node", "이 문법은 쓸 수 없습니다")
            if info[0] not in level.funcs:
                return FormulaError(comp, "locked_function", _locked_message(info[0]))
        elif isinstance(e, (sp.Piecewise, sp.core.relational.Relational, sp.And, sp.Or, sp.Not)):
            if not level.allow_piecewise:
                return FormulaError(comp, "locked_function", _piecewise_message())
        elif not isinstance(e, (sp.Add, sp.Mul, sp.Symbol, sp.Number, sp.Tuple, sp.functions.elementary.piecewise.ExprCondPair)):
            return FormulaError(comp, "forbidden_node", "이 문법은 쓸 수 없습니다")
        for a in e.args:
            v = walk(a)
            if v is not None:
                return v
        return None

    v = walk(expr)
    if v is not None:
        return v
    # 차수 제한은 정규화된 식이 t의 다항식일 때만 검사한다
    if level.max_degree is not None and expr.is_polynomial(T):
        deg = sp.degree(expr, T) if expr.has(T) else 0
        if deg > level.max_degree:
            return _degree_error(level, comp)
    return None


def _degree_error(level: LevelSpec, comp: Component) -> FormulaError:
    """차수 초과 오류."""
    if level.max_degree is None:
        return FormulaError(comp, "degree_too_high", f"거듭제곱(**)은 레벨 {unlock_level_of('allow_pow')}부터 쓸 수 있습니다")
    return FormulaError(comp, "degree_too_high",
                        f"레벨 {level.id}에서는 {level.max_degree}차식까지만 쓸 수 있습니다")


# ---------------------------------------------------------------------------
# 7단계: 비용
# ---------------------------------------------------------------------------

def _decimal_digits(r: sp.Rational) -> int | None:
    """유리수를 유한소수로 쓸 때 소수점 아래 자릿수. 4자리 안에 안 끝나면 None."""
    for k in range(0, 5):
        if (10 ** k) % r.q == 0:
            return k
    return None


def _const_cost(r: sp.Rational) -> int:
    """음이 아닌 유리수 상수 하나의 비용. 정수 1, 소수 1 + 자릿수, 분수 p/q는 1 + 1 + 3."""
    if r.q == 1:
        return COST_ATOM
    options = [COST_ATOM + COST_ATOM + COST_DIV]
    k = _decimal_digits(r)
    if k is not None:
        options.append(COST_ATOM + k)
    return min(options)


def _is_negative_term(e: sp.Basic) -> bool:
    """덧셈 안에서 빼기로 쓰이는 항인지 (계수가 음수)."""
    coeff, _ = e.as_coeff_Mul()
    return bool(coeff.is_negative)


def _cost(expr: sp.Basic) -> int | None:
    """정규화된 식의 비용. 비용을 셀 수 없는 노드가 있으면 None (그 후보는 버린다)."""
    if expr == 0:
        return 0   # z = 0 은 비용 0
    try:
        return _c(expr, False)
    except _NoCost:
        return None


class _NoCost(Exception):
    """비용 표에 없는 sympy 노드를 만났을 때."""


def _c(e: sp.Basic, absorb_sign: bool) -> int:
    """비용을 재귀로 센다. absorb_sign이면 음수 부호는 바깥 덧셈의 빼기로 흡수된 것으로 본다."""
    if e is T:
        return COST_ATOM
    if e is sp.pi or e is sp.E:
        return COST_ATOM
    if e.is_Rational:
        sign = COST_ADD if (e.is_negative and not absorb_sign) else 0
        return sign + _const_cost(abs(e))
    if e.is_Add:
        terms = e.args
        total = (len(terms) - 1) * COST_ADD + sum(_c(a, True) for a in terms)
        # 모든 항이 음수면 맨 앞 항의 부호 반전 하나는 따로 센다 (-t - 1)
        if all(_is_negative_term(a) for a in terms):
            total += COST_ADD
        return total
    if e.is_Mul or (e.is_Pow and e.exp.is_Rational and e.exp.is_negative):
        return _mul_cost(e, absorb_sign)
    if e.is_Pow:
        return _pow_cost(e)
    info = _FUNC_INFO.get(getattr(e, "func", None))
    if info is not None and isinstance(e, sp.Function):
        return info[1] + _c(e.args[0], False)
    if isinstance(e, sp.Piecewise):
        total = 0
        for expr_i, cond_i in e.args:
            total += _c(expr_i, False)
            if cond_i is not sp.true:
                total += COST_BRANCH + _c(cond_i, False)
        return total
    if isinstance(e, sp.core.relational.Relational):
        return COST_COMPARE + _c(e.lhs, False) + _c(e.rhs, False)
    if isinstance(e, (sp.And, sp.Or)):
        return (len(e.args) - 1) * COST_COMPARE + sum(_c(a, False) for a in e.args)
    if isinstance(e, sp.Not):
        return COST_COMPARE + _c(e.args[0], False)
    if isinstance(e, (BooleanTrue, BooleanFalse)):
        return 0
    raise _NoCost(type(e).__name__)


def _assemble(num: list[int], den: list[int]) -> int:
    """분자 비용 목록, 분모 비용 목록으로 곱셈/나눗셈 전체 비용을 만든다.

    분자 항 n개는 곱셈 n-1번, 분모가 있으면 나눗셈 한 번. 분자가 비면 분자는 상수 1이다.
    """
    n = sum(num) + COST_MUL * (len(num) - 1) if num else COST_ATOM
    if not den:
        return n
    d = sum(den) + COST_MUL * (len(den) - 1)
    return n + d + COST_DIV


def _mul_cost(e: sp.Basic, absorb_sign: bool) -> int:
    """곱셈(나눗셈 포함) 비용. 계수를 소수 하나로 쓰는 경우와 분수 p/q로 쓰는 경우 중 싼 쪽."""
    coeff, rest = e.as_coeff_Mul()
    if not coeff.is_Rational:
        raise _NoCost("float coeff")
    num: list[int] = []
    den: list[int] = []
    for f in sp.Mul.make_args(rest):
        if f.is_Pow and f.exp.is_Rational and f.exp.is_negative:
            # x**-k 는 분모의 x**k
            den.append(_c(sp.Pow(f.base, -f.exp), False))
        else:
            num.append(_c(f, False))
    sign = COST_ADD if (coeff.is_negative and not absorb_sign) else 0
    c = abs(coeff)
    if c == 1:
        return sign + _assemble(num, den)
    options = []
    # 계수를 정수나 유한소수 하나로 분자에 쓰는 경우 (예: 2.5*t)
    if c.q == 1 or _decimal_digits(c) is not None:
        options.append(_assemble(num + [_const_cost(c)], den))
    # 계수를 분자 p와 분모 q로 나눠 쓰는 경우 (예: t/3)
    num_b = num + ([COST_ATOM] if c.p != 1 else [])
    den_b = den + ([COST_ATOM] if c.q != 1 else [])
    options.append(_assemble(num_b, den_b))
    return sign + min(options)


def _pow_cost(e: sp.Pow) -> int:
    """양의 지수 거듭제곱 비용. 정수 지수 4, 1/2 지수는 sqrt 4, 그 밖은 exp(지수*log(밑))으로 본다."""
    base, ex = e.args
    if ex.is_Integer:
        return _c(base, False) + COST_POW
    if ex.is_Rational and ex.q == 2:
        # x**(1/2) = sqrt(x), x**(3/2) = sqrt(x)**3
        return _c(base, False) + COST_SQRT + (COST_POW if ex.p > 1 else 0)
    # 일반 거듭제곱: exp(5) + log(5) + 곱셈(2)
    return _c(base, False) + _c(ex, False) + 5 + 5 + COST_MUL


# ---------------------------------------------------------------------------
# 정규화된 식 문자열 (HUD 표시용)
# ---------------------------------------------------------------------------

def _decimal_text(r: sp.Rational) -> str | None:
    """유한소수로 쓸 수 있는 유리수를 소수 문자열로. 정수이거나 4자리 안에 안 끝나면 None."""
    if r.q == 1:
        return None
    k = _decimal_digits(r)
    if k is None:
        return None
    m = abs(r.p) * (10 ** k // r.q)          # 소수점을 k자리 옮긴 정수
    whole, frac = divmod(m, 10 ** k)
    sign = "-" if r.is_negative else ""
    return f"{sign}{whole}.{frac:0{k}d}"


class _CanonPrinter(StrPrinter):
    """입력 문법에 가깝게 출력한다: Abs → abs, E → e, Piecewise → a if 조건 else b."""

    def _print_Rational(self, e):
        # 유한소수로 끝나는 분수는 입력할 때처럼 소수로 보여 준다 (11/4 → 2.75)
        dec = _decimal_text(e)
        return dec if dec is not None else super()._print_Rational(e)

    def _print_Mul(self, e):
        # 계수가 유한소수면 2.5*t 처럼 앞에 붙인다 (sympy 기본은 5*t/2)
        coeff, rest = e.as_coeff_Mul()
        if coeff.is_Rational and coeff.q != 1 and rest != 1:
            dec = _decimal_text(abs(coeff))
            if dec is not None:
                sign = "-" if coeff.is_negative else ""
                return f"{sign}{dec}*{self.parenthesize(rest, precedence(e))}"
        return super()._print_Mul(e)

    def _print_Abs(self, e):
        return f"abs({self._print(e.args[0])})"

    def _print_Exp1(self, e):
        return "e"

    def _print_Piecewise(self, e):
        pieces = list(e.args)
        last_expr, last_cond = pieces[-1]
        out = self._print(last_expr) if last_cond is sp.true else "nan"
        if last_cond is not sp.true:
            pieces.append((None, None))
        for expr_i, cond_i in reversed(pieces[:-1]):
            out = f"({self._print(expr_i)} if {self._print(cond_i)} else {out})"
        return out


_PRINTER = _CanonPrinter()


def _canonical(expr: sp.Basic) -> str:
    """정규화된 식을 문자열로."""
    return _PRINTER.doprint(expr)


# ---------------------------------------------------------------------------
# 8단계: 클로저 컴파일
# ---------------------------------------------------------------------------

Fn = Callable[[float], float]

_MATH_FUNCS = {sp.sin: math.sin, sp.cos: math.cos, sp.tan: math.tan,
               sp.exp: math.exp, sp.log: math.log, sp.Abs: abs}

_REL_OPS = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}


def _compile_expr(e: sp.Basic) -> Fn:
    """sympy 식을 파이썬 클로저 트리로 만든다. 문자열을 실행하지 않는다.

    평가 오류는 예외 그대로 올라간다: 0으로 나누기 ZeroDivisionError,
    정의역 밖 ValueError, 너무 큰 값 OverflowError. 시뮬은 이를 fizzle로 처리한다.
    """
    if e is T:
        return lambda t: t
    if not e.has(T):
        # t가 없는 부분은 미리 계산한다 (exp(2), pi/3 등)
        try:
            value = float(e)
        except (TypeError, ValueError, OverflowError):
            def bad(t: float) -> float:
                raise ValueError("상수를 계산할 수 없습니다")
            return bad
        return lambda t: value
    if e.is_Add:
        parts = [_compile_expr(a) for a in e.args]

        def add(t: float) -> float:
            s = 0.0
            for p in parts:  # 항 순서를 고정해서 어느 컴퓨터에서나 같은 결과가 나오게 한다
                s += p(t)
            return s
        return add
    if e.is_Mul:
        parts = [_compile_expr(a) for a in e.args]

        def mul(t: float) -> float:
            s = 1.0
            for p in parts:
                s *= p(t)
            return s
        return mul
    if e.is_Pow:
        base_f = _compile_expr(e.base)
        ex = e.exp
        if ex.is_Integer:
            n = int(ex)
            # float ** int: 0의 음수 제곱은 ZeroDivisionError, 너무 크면 OverflowError
            return lambda t: float(base_f(t)) ** n
        if ex.is_Rational and ex.q == 2:
            p = int(ex.p)
            # math.sqrt는 음수에서 ValueError
            return lambda t: math.sqrt(base_f(t)) ** p
        exp_f = _compile_expr(ex)
        # math.pow는 음수 밑의 실수 지수에서 ValueError (복소수를 만들지 않는다)
        return lambda t: math.pow(base_f(t), exp_f(t))
    fn = _MATH_FUNCS.get(getattr(e, "func", None))
    if fn is not None and isinstance(e, sp.Function):
        arg_f = _compile_expr(e.args[0])
        return lambda t: fn(arg_f(t))
    if isinstance(e, sp.Piecewise):
        branches = [(_compile_expr(x), _compile_cond(c)) for x, c in e.args]

        def piecewise(t: float) -> float:
            for value_f, cond_f in branches:
                if cond_f(t):
                    return value_f(t)
            raise ValueError("어느 구간에도 속하지 않습니다")
        return piecewise
    raise ValueError(f"컴파일할 수 없는 식: {type(e).__name__}")


def _compile_cond(c: sp.Basic) -> Callable[[float], bool]:
    """구간 함수의 조건을 bool 클로저로."""
    if c is sp.true:
        return lambda t: True
    if c is sp.false:
        return lambda t: False
    if isinstance(c, sp.core.relational.Relational):
        lf, rf, op = _compile_expr(c.lhs), _compile_expr(c.rhs), _REL_OPS[c.rel_op]
        return lambda t: op(lf(t), rf(t))
    if isinstance(c, sp.And):
        parts = [_compile_cond(a) for a in c.args]
        return lambda t: all(p(t) for p in parts)
    if isinstance(c, sp.Or):
        parts = [_compile_cond(a) for a in c.args]
        return lambda t: any(p(t) for p in parts)
    if isinstance(c, sp.Not):
        inner = _compile_cond(c.args[0])
        return lambda t: not inner(t)
    raise ValueError(f"컴파일할 수 없는 조건: {type(c).__name__}")


def _guarded(f: Fn) -> Fn:
    """결과가 nan, inf이거나 절댓값이 EVAL_LIMIT을 넘으면 OverflowError를 낸다 (fizzle)."""
    def g(t: float) -> float:
        v = f(float(t))
        if isinstance(v, complex) or not math.isfinite(v) or abs(v) > EVAL_LIMIT:
            raise OverflowError(f"평가 값이 범위를 벗어났습니다: {v}")
        return float(v)
    return g


def _zero(t: float) -> float:
    """z(t) = 0 고정 성분."""
    return 0.0


# ---------------------------------------------------------------------------
# 분석 본체와 공개 함수
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Analysis:
    """성분 하나의 분석 결과. 캐시에 넣으므로 바뀌지 않는 값만 담는다."""

    cost: int
    canonical: str
    errors: tuple[FormulaError, ...]
    expr: sp.Basic | None


@lru_cache(maxsize=1024)
def _analyze(src: str, comp: Component, level: LevelSpec) -> _Analysis:
    """성분 하나를 1~7단계까지 처리한다. 입력 중 같은 식을 여러 번 묻기 때문에 캐시한다."""
    try:
        return _analyze_uncached(src, comp, level)
    except _Reject as rej:
        return _Analysis(0, "", tuple(rej.errors), None)


def _analyze_uncached(src: str, comp: Component, level: LevelSpec) -> _Analysis:
    # z 성분은 레벨 4 전까지 0으로 고정
    if comp == "z":
        if src.strip() in ("", "0"):
            return _Analysis(0, "0", (), sp.Integer(0))
        if not level.allow_z:
            raise _Reject([FormulaError(comp, "z_locked",
                                        f"z(t)는 레벨 {unlock_level_of('allow_z')}부터 쓸 수 있습니다")])

    _precheck(src, comp)
    tree = _parse(src, comp)

    v = _Validator(src, comp, level)
    v.check(tree)
    if v.errors:
        raise _Reject(v.errors)

    try:
        expr, _ = _Converter(src, comp).convert(tree.body)
    except (TypeError, ValueError, ZeroDivisionError, ArithmeticError):
        # 허수와 비교하는 경우 등 sympy가 식을 만들지 못할 때
        raise _Reject([FormulaError(comp, "undefined", _UNDEFINED_MESSAGE)]) from None
    if not _is_defined(expr):
        raise _Reject([FormulaError(comp, "undefined", _UNDEFINED_MESSAGE)])

    best: tuple[int, sp.Basic] | None = None
    first_violation: FormulaError | None = None
    for cand in _candidates(expr):
        bad = _violation(cand, level, comp)
        if bad is not None:
            if first_violation is None:
                first_violation = bad
            continue
        cost = _cost(cand)
        if cost is None:
            continue
        # 동점이면 먼저 나온 후보(원식 쪽)를 고른다
        if best is None or cost < best[0]:
            best = (cost, cand)
    if best is None:
        err = first_violation or FormulaError(comp, "too_complex", "수식이 너무 복잡합니다")
        raise _Reject([err])
    cost, chosen = best
    return _Analysis(cost, _canonical(chosen), (), chosen)


def check_component(src: str, comp: Component, level: LevelSpec) -> tuple[int, str, list[FormulaError]]:
    """한 성분을 검사한다. (비용, 정규화된 식 문자열, 오류 목록). 입력 중 실시간 표시용.

    오류가 있으면 비용 0, 정규화 식 ""과 오류 목록을 돌려준다.
    FormulaError.col은 입력 문자열의 0부터 세는 위치다 (안내 문구의 'n번째 글자'는 1부터).
    """
    if not isinstance(src, str):
        return 0, "", [FormulaError(comp, "syntax", "수식은 문자열이어야 합니다")]
    a = _analyze(src, comp, level)
    return a.cost, a.canonical, list(a.errors)


def compile_shot(spec: ShotSpec, level: LevelSpec) -> CompiledShot | list[FormulaError]:
    """세 성분을 검사하고 비용 합이 한도 이하면 평가 함수를 만든다. 호스트도 같은 함수로 재검증한다.

    평가 함수는 t(초)를 받아 좌표를 돌려준다. 평가할 수 없으면 예외
    (ZeroDivisionError, ValueError, OverflowError)를 내고, 시뮬은 이를 fizzle로 처리한다.
    결과가 nan, inf이거나 절댓값이 1e4를 넘을 때도 OverflowError를 낸다.
    """
    errors: list[FormulaError] = []
    analyses: dict[str, _Analysis] = {}
    for comp in ("x", "y", "z"):
        src = getattr(spec, comp)
        if not isinstance(src, str):
            errors.append(FormulaError(comp, "syntax", "수식은 문자열이어야 합니다"))
            continue
        a = _analyze(src, comp, level)
        errors.extend(a.errors)
        analyses[comp] = a
    if errors:
        return errors

    total = sum(a.cost for a in analyses.values())
    if total > level.cost_cap:
        # 가장 비싼 성분에 오류를 붙인다 (같으면 x, y, z 순서로 앞쪽)
        worst = max(("x", "y", "z"), key=lambda c: analyses[c].cost)
        return [FormulaError(worst, "cost_over", f"비용 {total} / 한도 {level.cost_cap}")]

    fns = []
    for comp in ("x", "y", "z"):
        expr = analyses[comp].expr
        fns.append(_zero if expr == 0 else _guarded(_compile_expr(expr)))
    return CompiledShot(
        fx=fns[0], fy=fns[1], fz=fns[2],
        cost=total,
        canonical=(analyses["x"].canonical, analyses["y"].canonical, analyses["z"].canonical),
    )
