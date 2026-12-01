"""pytest 공용 설정.

저장소 루트를 import 경로에 넣어 `from core.types import ...`가 어디서 실행해도 되게 한다.
(`python -X utf8 -I -m pytest`처럼 -I로 실행하면 현재 폴더가 경로에 들어가지 않기 때문)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import pytest  # noqa: E402


@pytest.fixture
def no_obstacles(monkeypatch):
    """공중 장애물과 링(17)을 끈 판. 정해진 포물선으로 한 판을 끝까지 치는 통합 테스트용.

    그 테스트들은 "장애물 없이 맞는 식"을 미리 적어 둔 것이라, 장애물이 생긴 뒤에도
    흐름(턴, 피해, 보상, 기록)만 검증하려고 배치를 빈 것으로 바꾼다 (S-050).
    장애물 자체는 test_obstacles.py가 검증한다.
    """
    from core import obstacles
    monkeypatch.setattr(obstacles, "layout", lambda seed, level_id: obstacles.EMPTY)
