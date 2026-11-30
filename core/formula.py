"""수식 파싱, 정규화, 비용 계산, 컴파일 (03 수식 시스템). 담당: 에이전트 A.

지금은 계약 단계의 stub이다. 공개 함수 두 개의 시그니처만 고정한다.
eval, exec, compile, 문자열 sympify, lambdify는 어디에도 쓰지 않는다.
"""

from __future__ import annotations

from core.types import CompiledShot, Component, FormulaError, LevelSpec, ShotSpec


def check_component(src: str, comp: Component, level: LevelSpec) -> tuple[int, str, list[FormulaError]]:
    """한 성분을 검사한다. (비용, 정규화된 식 문자열, 오류 목록). 입력 중 실시간 표시용, 50 ms 이내.

    stub: 에이전트 A가 구현한다.
    """
    raise NotImplementedError("에이전트 A가 구현할 예정")


def compile_shot(spec: ShotSpec, level: LevelSpec) -> CompiledShot | list[FormulaError]:
    """세 성분을 검사하고 비용 합이 한도 이하면 평가 함수를 만든다. 호스트도 같은 함수로 재검증한다.

    stub: 에이전트 A가 구현한다.
    """
    raise NotImplementedError("에이전트 A가 구현할 예정")
