"""설치 파일 검사 (B-006). 담당: 에이전트 E.

pip은 BOM 없는 requirements 파일을 시스템 기본 인코딩으로 읽는다. 한국어 Windows(cp949)에서도
읽히도록 requirements 파일에는 ASCII만 쓴다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-host.txt"])
def test_requirements_are_ascii(name):
    raw = (ROOT / name).read_bytes()
    raw.decode("ascii")      # 한 글자라도 ASCII가 아니면 UnicodeDecodeError로 실패
    raw.decode("cp949")      # 한국어 Windows 기본 인코딩으로도 읽힌다
