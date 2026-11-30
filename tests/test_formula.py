"""formula 테스트. 담당: 에이전트 A.

테스트 항목은 08 테스트와 일정 · 테스트 계획을 따른다.
- 같은 함수는 같은 비용, 정규화 예시
- 악성 입력 거부
- 레벨 권한, 우회 차단
- 성능 (최악 입력 200 ms 이내)
- 무작위 식 퍼징 1,000개
"""

import math
import random
import re
import time
from pathlib import Path

import pytest

from core import formula
from core.formula import check_component, compile_shot
from core.levels import get_level
from core.types import CompiledShot, FormulaError, ShotSpec

ROOT = Path(__file__).resolve().parent.parent
L1, L2, L3, L4, L5 = (get_level(i) for i in range(1, 6))


def cost_of(src, level=L5, comp="x"):
    """오류가 없다고 확인한 뒤 비용만 돌려준다."""
    cost, _, errors = check_component(src, comp, level)
    assert errors == [], errors
    return cost


def codes(src, level=L5, comp="x"):
    """오류 코드 목록."""
    return [e.code for e in check_component(src, comp, level)[2]]


# ---------------------------------------------------------------------------
# 같은 함수는 같은 비용, 정규화
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("a, b", [("t*t", "t**2"), ("t+t+t", "3*t"), ("(t+1)*(t-1)", "t**2-1"),
                                  ("t*t*t", "t**3"), ("2*t+3*t", "5*t"), ("t/2", "0.5*t")])
def test_same_function_same_cost(a, b):
    """같은 함수를 다르게 적어도 비용과 정규화 결과가 같다."""
    ca, sa, _ = check_component(a, "x", L5)
    cb, sb, _ = check_component(b, "x", L5)
    assert (ca, sa) == (cb, sb)


@pytest.mark.parametrize("src, canonical, cost", [
    ("t*t", "t**2", 5),
    ("t**2", "t**2", 5),
    ("t + t + t", "3*t", 4),
    ("sin(t)**2 + cos(t)**2", "1", 1),
    ("(t+1)*(t-1)", "t**2 - 1", 7),
])
def test_normalization_examples(src, canonical, cost):
    """03 수식 시스템 · 정규화 예시 표 그대로."""
    assert check_component(src, "x", L5) == (cost, canonical, [])


@pytest.mark.parametrize("src, cost", [
    ("t", 1), ("pi", 1), ("e", 1), ("7", 1),
    ("2.5", 2), ("2.75", 3),                 # 소수 상수는 1 + 소수 자릿수
    ("t+1", 3), ("t-1", 3), ("-t", 2),      # +, -, 부호 반전 1
    ("2*t", 4),                              # × 2
    ("1/t", 5),                              # ÷ 3
    ("t**3", 5),                             # ** 4
    ("sqrt(t)", 5), ("abs(t-3)", 5),
    ("sin(t)", 4), ("cos(t)", 4), ("tan(t)", 5),
    ("exp(t)", 6), ("log(t)", 6),
    ("t if t < 2 else 0", 10),               # 분기 6 (비교 포함) + t 1 + 2 1 + t 1 + 0 1
    ("-t - 1", 4),                           # 모든 항이 음수면 맨 앞 부호 반전 1
])
def test_cost_table(src, cost):
    """03 수식 시스템 · 비용 표."""
    assert cost_of(src) == cost


def test_long_form_never_costs_more():
    """길게 쓴 사람도 손해를 보지 않는다: 전개형과 인수분해형 중 싼 쪽."""
    assert cost_of("t**2 + 2*t + 1") == cost_of("(t+1)**2")
    assert cost_of("(t**2 - 1)/(t - 1)") == cost_of("t + 1")


def test_trig_identity_and_tan():
    """sin/cos는 레벨 4에서 tan으로 모이고, 레벨 3에서는 tan이 잠겨 있어 그대로 남는다."""
    assert check_component("sin(t)/cos(t)", "x", L4)[:2] == (5, "tan(t)")
    cost3, canon3, err3 = check_component("sin(t)/cos(t)", "x", L3)
    assert err3 == [] and canon3 == "sin(t)/cos(t)" and cost3 > 5


def test_canonical_shows_decimals():
    """정규화 문자열은 입력 문법에 가깝게 (소수, abs, e, if-else)."""
    assert check_component("2.5*t", "x", L5)[1] == "2.5*t"
    assert check_component("abs(t-3)", "x", L5)[1] == "abs(t - 3)"
    assert check_component("e*t", "x", L5)[1] == "e*t"
    assert check_component("where(t < 2, t, 2*t)", "x", L5)[1] == "(t if t < 2 else 2*t)"


def test_z_zero_costs_nothing():
    """z = 0 은 비용 0, 어느 레벨에서나 통과."""
    for level in (L1, L4):
        assert check_component("0", "z", level) == (0, "0", [])
        assert check_component("", "z", level) == (0, "0", [])


# ---------------------------------------------------------------------------
# 악성 입력과 오류 코드
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src", [
    "__import__('os')", "().__class__", "lambda: 0", "t.real", "'a'*9", "9**9**9", "t" * 121,
    "[t]", "{t}", "t[0]", "t if t else 0", "t < 2", "t == 1", "t // 2", "t % 2", "~t", "t @ t",
    "(t, 1)", "not t", "t and 1", "1 < t < 2", "sin(x=t)", "sin(*t)", "(yield t)", "await t",
    "True", "None", "...", "1j", "t\n", "t;t", "f(t)", "t(1)", "sin", "open(t)", "eval(t)",
    "exec(t)", "getattr(t, t)", "t.__class__", "sin.__call__(t)",
])
def test_malicious_inputs_rejected(src):
    """악성이거나 허용되지 않은 입력은 오류로 거부되고 예외가 나지 않는다."""
    cost, canonical, errors = check_component(src, "x", L5)
    assert errors, src
    assert all(isinstance(e, FormulaError) for e in errors)
    assert (cost, canonical) == (0, "")
    assert isinstance(compile_shot(ShotSpec(src, "t"), L5), list)


@pytest.mark.parametrize("src, level, code", [
    ("t" * 121, L5, "too_long"),
    ("t'", L5, "bad_char"),
    ("t +", L5, "syntax"),
    ("t.real", L5, "forbidden_node"),
    ("x", L5, "unknown_name"),
    ("sin(t)", L2, "locked_function"),
    ("t**2", L1, "locked_function"),
    ("t*t", L1, "degree_too_high"),
    ("t**4", L2, "degree_too_high"),
    ("1001", L5, "bad_constant"),
    ("1.234", L5, "bad_constant"),
    ("t**6", L5, "bad_constant"),
    ("t**t", L5, "bad_constant"),
    ("+".join(["t"] * 40), L5, "too_complex"),
    ("sin(" * 13 + "t" + ")" * 13, L5, "too_complex"),
    ("(((t+1)**5)**5)", L5, "too_complex"),
    ("1/0", L5, "undefined"),
    ("log(-1)", L5, "undefined"),
    ("sqrt(-4)*t", L5, "undefined"),
    ("exp(27.5**5)", L5, "bad_constant"),
])
def test_error_codes(src, level, code):
    """03 수식 시스템 · 오류 코드 표의 각 코드가 나온다."""
    assert code in codes(src, level)


def test_error_messages_are_korean_and_helpful():
    """안내 문구 예시와 같은 내용."""
    err = check_component("sin(t)", "x", L2)[2][0]
    assert err.message == "sin은(는) 레벨 3부터 쓸 수 있습니다"
    err = check_component("x", "x", L5)[2][0]
    assert err.message == "알 수 없는 이름: x (변수는 t만 쓸 수 있습니다)"
    err = check_component("t*t", "x", L1)[2][0]
    assert err.message == "레벨 1에서는 1차식까지만 쓸 수 있습니다"


def test_syntax_error_has_column():
    """문법 오류는 위치를 알려 준다 (col은 0부터, 문구는 1부터)."""
    err = check_component("t + * 2", "x", L5)[2][0]
    assert err.code == "syntax" and err.col is not None
    assert f"{err.col + 1}번째" in err.message


def test_bad_char_column():
    """허용되지 않는 문자의 위치."""
    err = check_component("t + 'a'", "x", L5)[2][0]
    assert err.code == "bad_char" and err.col == 4


def test_non_string_input():
    """문자열이 아닌 입력(네트워크에서 잘못 온 값)도 예외 없이 거부."""
    assert codes(123) == ["syntax"]
    assert isinstance(compile_shot(ShotSpec(None, "t"), L5), list)


# ---------------------------------------------------------------------------
# 레벨 권한과 우회 차단
# ---------------------------------------------------------------------------

def test_level_permissions():
    """레벨 1에서 t**2, 레벨 2에서 sin(t), 레벨 3에서 z 입력이 막힌다."""
    assert codes("t**2", L1)
    assert codes("sin(t)", L2)
    assert codes("t", L3, comp="z") == ["z_locked"]
    # 한 레벨 위에서는 통과
    assert not codes("t**2", L2)
    assert not codes("sin(t)", L3)
    assert not codes("t", L4, comp="z")


def test_piecewise_locked_before_level5():
    """구간 함수는 레벨 5부터."""
    assert codes("t if t < 2 else 0", L4) == ["locked_function"]
    assert codes("where(t < 2, t, 0)", L4) == ["locked_function"]
    assert not codes("where(t < 2, t, 0)", L5)


def test_exp_log_bypass_blocked():
    """레벨 3에서 exp(2*log(t))로 t**2를 흉내 내는 우회는 1차 검사에서 막힌다."""
    assert set(codes("exp(2*log(t))", L3)) == {"locked_function"}


def test_exp_log_normalized_at_level4():
    """레벨 4에서는 exp(3*log(t))가 t**3으로 정규화되어 비용이 줄어든다."""
    assert check_component("exp(3*log(t))", "x", L4)[:2] == (5, "t**3")


def test_second_pass_uses_normalized_form():
    """레벨 1에서도 정규화하면 1차식인 입력은 통과한다."""
    assert check_component("(t+1)*(t+1) - t*t", "x", L1) == (6, "2*t + 1", [])


# ---------------------------------------------------------------------------
# compile_shot
# ---------------------------------------------------------------------------

def test_compile_shot_straight_line():
    """04 예시: 레벨 1에서 x = 20*t, y = 5*t."""
    shot = compile_shot(ShotSpec("20*t", "5*t"), L1)
    assert isinstance(shot, CompiledShot)
    assert shot.cost == 8
    assert shot.canonical == ("20*t", "5*t", "0")
    assert (shot.fx(1.0), shot.fy(2.0), shot.fz(3.0)) == (20.0, 10.0, 0.0)


def test_compile_shot_cost_over():
    """비용 합이 한도를 넘으면 cost_over 하나."""
    result = compile_shot(ShotSpec("20*t + 1", "5*t + 1"), L1)
    assert isinstance(result, list) and len(result) == 1
    assert result[0].code == "cost_over"
    assert result[0].message == "비용 12 / 한도 8"


def test_compile_shot_collects_all_component_errors():
    """여러 성분의 오류를 한 번에 돌려준다."""
    result = compile_shot(ShotSpec("x", "sin(t)", "t"), L2)
    assert {(e.component, e.code) for e in result} == {
        ("x", "unknown_name"), ("y", "locked_function"), ("z", "z_locked")}


def test_compiled_values_match_math():
    """컴파일된 함수 값이 math로 직접 계산한 값과 같다."""
    shot = compile_shot(ShotSpec("10*cos(t) + t**2/3", "exp(t/4)*sin(2*t)"), L5)
    shot_z = compile_shot(ShotSpec("t", "t", "sqrt(t+1) - abs(t-2)"), L4)
    assert isinstance(shot, CompiledShot) and isinstance(shot_z, CompiledShot)
    for t in (0.0, 0.5, 1.7, 3.0):
        assert shot.fx(t) == pytest.approx(10 * math.cos(t) + t * t / 3)
        assert shot.fy(t) == pytest.approx(math.exp(t / 4) * math.sin(2 * t))
        assert shot_z.fz(t) == pytest.approx(math.sqrt(t + 1) - abs(t - 2))


def test_piecewise_evaluation():
    """구간 함수는 조건에 따라 다른 값을 낸다."""
    shot = compile_shot(ShotSpec("t if t < 2 else 2*t", "where(t >= 1, 5, 0)"), L5)
    assert (shot.fx(1.0), shot.fx(3.0)) == (1.0, 6.0)
    assert (shot.fy(0.5), shot.fy(1.0)) == (0.0, 5.0)


@pytest.mark.parametrize("src, t, exc", [
    ("log(t-5)", 1.0, ValueError),        # 정의역 밖
    ("sqrt(t-5)", 1.0, ValueError),
    ("1/(t-1)", 1.0, ZeroDivisionError),
    ("exp(100*t)", 10.0, OverflowError),  # math.exp 넘침
    ("t**5", 100.0, OverflowError),       # 1e10 > 1e4 → fizzle
    ("1000*t", 11.0, OverflowError),      # 11000 > 1e4
])
def test_evaluation_errors_raise(src, t, exc):
    """평가할 수 없거나 범위를 넘으면 예외를 내서 시뮬이 fizzle로 처리하게 한다."""
    shot = compile_shot(ShotSpec(src, "t"), L4)
    assert isinstance(shot, CompiledShot)
    with pytest.raises(exc):
        shot.fx(t)


def test_evaluation_is_deterministic():
    """같은 입력을 두 번 컴파일해도 비트 단위로 같은 값 (호스트와 클라이언트 일치)."""
    spec = ShotSpec("3.25*sin(t)**3 - log(t+1)", "pi*t - e**2", "tan(t/3)*t")
    a = compile_shot(spec, L5)
    formula._analyze.cache_clear()
    b = compile_shot(spec, L5)
    assert isinstance(a, CompiledShot) and isinstance(b, CompiledShot)
    assert a.canonical == b.canonical and a.cost == b.cost
    for i in range(50):
        t = i * 0.137
        assert (a.fx(t), a.fy(t), a.fz(t)) == (b.fx(t), b.fy(t), b.fz(t))


def test_closure_returns_float():
    """평가 결과는 항상 float."""
    shot = compile_shot(ShotSpec("t", "3", "0"), L4)
    assert type(shot.fx(1)) is float and type(shot.fy(1)) is float and type(shot.fz(1)) is float


# ---------------------------------------------------------------------------
# 안전: 문자열 실행 코드가 없음
# ---------------------------------------------------------------------------

def test_no_string_execution_in_core():
    """core/ 어디에도 eval(, exec(, sympify( 호출이 없다 (에이전트 A 완료 기준)."""
    pattern = re.compile(r"eval\(|exec\(|sympify\(|lambdify\(|\bcompile\(")
    hits = [f"{p.name}:{i}" for p in (ROOT / "core").glob("*.py")
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if pattern.search(line)]
    assert hits == []


# ---------------------------------------------------------------------------
# 성능
# ---------------------------------------------------------------------------

WORST_INPUTS = [
    # 노드 60개 가까이 되는 삼각함수 곱
    "sin(t)**5*cos(t)**5+sin(2*t)**3*cos(3*t)**2+tan(t)**2*sin(t)-cos(t)**4",
    # 분모가 많은 유리식 (예전 simplify가 1.3초 걸리던 입력)
    "1/(sin(t)+1)+1/(cos(t)+1)+1/(sin(t)*cos(t)+1)+1/(tan(t)+2)+1/(t+1)",
    # 상수와 pi가 섞인 높은 차수 전개 (B-003)
    "((pi*t+e)**5+(t-pi)**5)**3",
    "(cos(((67.14+t)-(pi*2))**5) if t < 1 else pi)",
    "(91*t**3+pi*t**2+e*t+7.77)**5",
    # 거대한 상수 (B-003)
    "sqrt((e-exp((8.1+e)**2)))",
    "exp((e*27.57**5))",
    "(t/(79.91+-exp(1.43)))",
    # 모든 함수와 구간 함수
    "where(t<2,sin(t)**2+cos(t)**2*t,where(t<3,exp(t)*sin(t),log(t+1)**3))*(t+1)**3",
    "exp(sin(t))*log(cos(t)+2)*sqrt(t+1)*abs(t-3)/(tan(t)+exp(t)-log(t+1)+sin(cos(t)))",
    "sin(sin(sin(sin(sin(sin(sin(sin(sin(sin(t))))))))))",
    "(sin(t)**2-cos(t)**2)**3*(1-2*sin(t)**2)**2+sin(4*t)*cos(4*t)",
    "(7.13*t**5+3.17*t**4-9.91*t**3+t+1.01)**2*(t**2+3.33)",
]


def test_worst_case_performance():
    """최악 입력에서도 check_component가 200 ms 이내 (캐시 없이)."""
    check_component("sin(t)*t + 1", "x", L5)   # sympy 첫 호출 준비 시간은 빼고 잰다
    slow = []
    for src in WORST_INPUTS:
        formula._analyze.cache_clear()
        start = time.perf_counter()
        check_component(src, "x", L5)
        ms = (time.perf_counter() - start) * 1000
        if ms > 200:
            slow.append((src, round(ms)))
    assert slow == []


# ---------------------------------------------------------------------------
# 퍼징
# ---------------------------------------------------------------------------

_FUNCS = ["sin", "cos", "tan", "exp", "log", "sqrt", "abs"]


def _random_formula(rng: random.Random, depth: int = 0) -> str:
    """무작위 수식 문자열. 허용 문법과 일부 잘못된 조각을 섞는다."""
    k = rng.random()
    if depth > 4 or k < 0.25:
        if rng.random() < 0.05:   # 가끔 잘못된 이름과 상수
            return rng.choice(["x", "1001", "0.125"])
        return rng.choice(["t", "t", "t", "pi", "e", str(rng.randint(0, 9)),
                           f"{rng.randint(0, 99)}.{rng.randint(0, 99)}"])
    if k < 0.58:
        op = rng.choice(["+", "-", "*", "/", "*", "+"] * 5 + ["//"])
        return f"({_random_formula(rng, depth + 1)}{op}{_random_formula(rng, depth + 1)})"
    if k < 0.68:
        return f"{_random_formula(rng, depth + 1)}**{rng.choice([2, 2, 3, 3, 4, 5, 6])}"
    if k < 0.73:
        return f"-{_random_formula(rng, depth + 1)}"
    if k < 0.92:
        return f"{rng.choice(_FUNCS)}({_random_formula(rng, depth + 1)})"
    if k < 0.97:
        return (f"({_random_formula(rng, depth + 1)} if t {rng.choice(['<', '>=', '<=', '>'])} "
                f"{rng.randint(0, 5)} else {_random_formula(rng, depth + 1)})")
    # 가끔 망가진 조각
    return rng.choice(["t +", "sin(", "t)", "'", "t.real", "(t, t)", ""])


def test_fuzz_1000():
    """무작위 식 1,000개: 예외 없이 결과 또는 FormulaError. 컴파일된 식은 평가 오류만 낸다."""
    rng = random.Random(20261130)
    ok = errors = 0
    for _ in range(1000):
        src = _random_formula(rng)
        level = get_level(rng.randint(1, 5))
        cost, canonical, errs = check_component(src, "x", level)
        assert isinstance(cost, int) and isinstance(canonical, str)
        assert all(isinstance(e, FormulaError) for e in errs)
        shot = compile_shot(ShotSpec(src, "t", "0"), level)
        if isinstance(shot, list):
            errors += 1
            assert shot and all(isinstance(e, FormulaError) for e in shot)
            continue
        ok += 1
        assert shot.cost <= level.cost_cap
        for t in (0.0, 0.3, 1.0, 2.5, 7.0):
            try:
                v = shot.fx(t)
            except (ZeroDivisionError, ValueError, OverflowError):
                continue
            assert math.isfinite(v) and abs(v) <= formula.EVAL_LIMIT
    # 퍼저가 한쪽으로만 치우치지 않았는지
    assert ok > 200 and errors > 200, (ok, errors)
