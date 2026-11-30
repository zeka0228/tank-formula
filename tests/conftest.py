"""pytest 공용 설정.

저장소 루트를 import 경로에 넣어 `from core.types import ...`가 어디서 실행해도 되게 한다.
(`python -X utf8 -I -m pytest`처럼 -I로 실행하면 현재 폴더가 경로에 들어가지 않기 때문)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
