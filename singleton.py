"""게임 창을 하나만 띄운다 (B-025).

증상: 바탕 화면이나 시작 메뉴의 게임 아이콘을 여러 번 누르면 게임 창이 그 수만큼 켜졌다.

Windows에서는 이름 있는 뮤텍스(named mutex)로 막는다. 먼저 켜진 게임이 뮤텍스를 만들어 끝날 때까지 쥐고 있고,
나중에 켜진 게임은 같은 이름의 뮤텍스가 이미 있으면(ERROR_ALREADY_EXISTS) 먼저 켜진 창을 앞으로 꺼내고 바로 끝난다.
프로세스가 끝나면(비정상 종료 포함) Windows가 뮤텍스를 저절로 치우므로 잠금이 남아 다음 실행을 막는 일이 없다.
Windows가 아니면(클라우드 테스트, 리눅스) 잠금 파일에 fcntl.flock을 걸어 같은 일을 한다.

개발할 때 한 PC에서 창 두 개로 대전을 시험하려면 환경 변수 TANK_MULTI=1 또는 `main.py menu --multi`로 끈다.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

MUTEX_NAME = "Local\\TankFormulaGame"     # 같은 Windows 사용자 세션 안에서만 하나 (다른 계정과는 상관없음)
WINDOW_TITLE = "수식 탱크 대전"             # client.menu.run_menu의 창 제목과 같아야 먼저 켜진 창을 찾는다
LOCK_FILE = Path(tempfile.gettempdir()) / "tank_formula_game.lock"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9

_held: Any = None   # 쥐고 있는 뮤텍스 핸들 또는 잠금 파일. 프로세스가 끝날 때까지 놓지 않는다


def multi_allowed(flag: bool | None = None, env: dict | None = None) -> bool:
    """여러 창을 허용하는지. --multi 플래그나 환경 변수 TANK_MULTI=1이면 True."""
    env = os.environ if env is None else env
    return bool(flag) or env.get("TANK_MULTI", "") == "1"


def acquire(kernel32: Any = None) -> bool:
    """이 프로세스가 첫 게임이면 잠금을 잡고 True. 이미 다른 게임이 켜져 있으면 False.

    kernel32는 테스트에서 가짜를 끼우는 자리. 잠금 자체가 실패하면(권한 등) 게임은 켜지도록 True를 돌려준다.
    """
    global _held
    if _held is not None:
        return True
    if kernel32 is not None or os.name == "nt":
        return _acquire_windows(kernel32)
    return _acquire_posix()


def _acquire_windows(kernel32: Any) -> bool:
    """CreateMutexW로 이름 있는 뮤텍스를 만든다. 이미 있으면 False."""
    global _held
    try:
        if kernel32 is None:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            get_error = ctypes.get_last_error
        else:
            get_error = kernel32.GetLastError
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return True          # 뮤텍스를 못 만들면 막지 않는다 (게임이 아예 안 켜지는 것보다 낫다)
        if get_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _held = handle
        return True
    except (OSError, AttributeError):
        return True


def _acquire_posix() -> bool:
    """잠금 파일에 배타 잠금을 건다. 다른 프로세스가 쥐고 있으면 False."""
    global _held
    try:
        import fcntl

        f = open(LOCK_FILE, "a+")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        _held = f
        return True
    except (OSError, ImportError):
        return True


def focus_existing(user32: Any = None) -> bool:
    """먼저 켜진 게임 창을 찾아 최소화를 풀고 앞으로 꺼낸다. 찾으면 True. Windows가 아니면 False."""
    if user32 is None:
        if os.name != "nt":
            return False
        try:
            import ctypes

            user32 = ctypes.WinDLL("user32")
        except (OSError, AttributeError):
            return False
    try:
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False          # 아직 창을 만드는 중(로딩)일 수 있다. 그래도 두 번째 게임은 끈다
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def release() -> None:
    """잠금을 놓는다 (테스트용. 실제 게임은 프로세스가 끝날 때 운영체제가 놓는다)."""
    global _held
    if _held is None:
        return
    if hasattr(_held, "close"):
        _held.close()
    elif os.name == "nt":
        try:
            import ctypes

            ctypes.WinDLL("kernel32").CloseHandle(_held)
        except (OSError, AttributeError):
            pass
    _held = None
