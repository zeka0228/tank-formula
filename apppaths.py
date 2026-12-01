"""실행 위치에 따른 폴더 두 가지 (S-053, exe 배포).

- 저장소에서 `python main.py`로 켤 때: 둘 다 저장소 루트.
- PyInstaller로 만든 exe로 켤 때:
  - RES_ROOT: exe에 묶인 읽기 전용 파일(assets, net/migrations 등)이 풀린 곳 (sys._MEIPASS, 보통 `_internal`)
  - APP_ROOT: exe가 있는 폴더. 사용자가 고칠 `server.json`과 쓰기가 필요한 `data/`, `logs/`는 여기에 둔다.
    `_internal` 안에 쓰면 사용자가 찾기 어렵고, 다시 빌드할 때 지워지기 때문이다.

읽기 전용 파일은 모듈마다 `Path(__file__)` 기준으로 찾는다. PyInstaller가 모듈의 __file__을
`_internal/<패키지>/<모듈>.py` 위치로 정해 주므로 그대로 동작한다. 이 모듈은 쓰기 위치만 바꿔 준다.
"""

from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))     # PyInstaller exe 안에서 돌고 있으면 True

_REPO_ROOT = Path(__file__).resolve().parent
RES_ROOT = Path(getattr(sys, "_MEIPASS", _REPO_ROOT)) if FROZEN else _REPO_ROOT
APP_ROOT = Path(sys.executable).resolve().parent if FROZEN else _REPO_ROOT
