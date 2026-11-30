"""나눔고딕 설정, 없으면 개발용으로 맑은 고딕 (06 렌더링과 UI · 한글 폰트). 담당: 에이전트 D.

Ursina 기본 폰트에는 한글 글리프가 없어서 한글이 네모로 깨진다.
그래서 창을 만든 직후 setup_korean_font()를 불러 기본 폰트를 바꾼다.

- 배포용: assets/fonts/NanumGothic.ttf (SIL OFL 1.1, 라이선스 전문은 같은 폴더 OFL.txt)
- 개발용 대체: C:/Windows/Fonts/malgun.ttf (재배포 불가라 제출물에는 넣지 않는다)
"""

from __future__ import annotations

from pathlib import Path

# 저장소 루트 기준 폰트 폴더. client/의 한 단계 위가 루트다.
FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
NANUM_FILE = "NanumGothic.ttf"
NANUM_BOLD_FILE = "NanumGothicBold.ttf"   # 흰 패널 위에서 잘 읽히도록 UI 기본은 굵은 글꼴
# 나눔고딕이 없을 때만 쓰는 Windows 기본 한글 폰트
MALGUN_PATH = Path("C:/Windows/Fonts/malgun.ttf")


def find_korean_font(font_dir: Path = FONT_DIR, fallback: Path = MALGUN_PATH, bold: bool = False) -> Path | None:
    """쓸 수 있는 한글 폰트 파일 경로를 찾는다. (bold면 나눔고딕 굵게 →) 나눔고딕 → 맑은 고딕 순서, 없으면 None.

    ursina 없이 동작하므로 테스트에서 바로 부를 수 있다.
    """
    if bold and (font_dir / NANUM_BOLD_FILE).is_file():
        return font_dir / NANUM_BOLD_FILE
    nanum = font_dir / NANUM_FILE
    if nanum.is_file():
        return nanum
    if fallback.is_file():
        return fallback
    return None


def setup_korean_font() -> Path | None:
    """Ursina의 폰트 폴더와 기본 폰트를 한글 폰트로 바꾼다. 쓴 폰트 경로를 돌려준다.

    Ursina(...)로 창을 만든 뒤, Text를 처음 만들기 전에 불러야 한다.
    한글 폰트를 못 찾으면 기본 폰트를 그대로 두고 None을 돌려준다 (한글은 네모로 보인다).
    """
    from ursina import Text, application  # ursina는 client/ 안에서만 import한다

    font = find_korean_font(bold=True)
    if font is None:
        print("경고: 한글 폰트를 찾지 못했습니다. assets/fonts/NanumGothic.ttf를 확인하세요.")
        return None
    # B-007: Ursina 7은 fonts_folder를 시작할 때만 읽어서, 창을 만든 뒤 바꾸면 검색되지 않는다.
    # 그래서 폰트 폴더를 Panda3D 모델 검색 경로에 직접 넣는다 (Ursina 8도 같은 경로로 찾는다).
    register_font_dir(font.parent)
    application.fonts_folder = font.parent
    Text.default_font = font.name
    return font


def register_font_dir(folder: Path) -> bool:
    """folder를 Panda3D 모델 검색 경로 맨 앞에 넣는다. 이미 있으면 그대로 두고 False."""
    from panda3d.core import Filename, getModelPath

    fn = Filename.fromOsSpecific(str(folder))
    path = getModelPath()
    for i in range(path.getNumDirectories()):
        if path.getDirectory(i) == fn:
            return False
    path.prependDirectory(fn)
    return True
