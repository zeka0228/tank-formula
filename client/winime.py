"""Windows 입력기(IME)를 게임 창에서 끈다 (B-008). 담당: 에이전트 D.

증상: 한/영 키를 한 번 누르면 그 뒤로 수식 입력칸에 아무 글자도 들어가지 않았다
(한글 모드, 영문 모드, 윗줄 숫자, 숫자 패드 모두).
입력칸은 Panda3D의 글자 이벤트(keystroke)만 받는데, 한국어 입력기가 이 창에 붙어 있으면
글자가 입력기 조합 메시지로 가서 Panda3D가 글자 이벤트를 만들지 않는 것으로 보인다.

수식에는 영문, 숫자, 기호만 쓰므로 게임 창에서 입력기를 떼어 낸다 (ImmAssociateContextEx에 hIMC=NULL).
그러면 한/영 키를 눌러도 이 창에는 언제나 영문 그대로 들어간다. 다른 프로그램의 입력기에는 영향이 없다.
Windows가 아니면 아무 일도 하지 않는다.
"""

from __future__ import annotations

import os
from typing import Any


def disable_ime(hwnd: int, imm32: Any = None) -> bool:
    """hwnd 창과 그 자식 창에서 입력기를 뗀다. 성공하면 True. Windows가 아니거나 실패하면 False.

    imm32는 테스트에서 가짜를 끼우기 위한 자리. 주지 않으면 ctypes로 imm32.dll을 연다.
    """
    if not hwnd:
        return False
    if imm32 is None:
        if os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            imm32 = ctypes.WinDLL("imm32")
            imm32.ImmAssociateContextEx.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.DWORD]
            imm32.ImmAssociateContextEx.restype = wintypes.BOOL
        except (OSError, AttributeError):
            return False
    IACE_CHILDREN = 0x0001   # 자식 창까지 같은 설정
    try:
        return bool(imm32.ImmAssociateContextEx(hwnd, None, IACE_CHILDREN))
    except Exception:
        return False


def game_window_handle() -> int:
    """지금 Ursina 창의 Windows 창 핸들. 못 구하면 0."""
    try:
        from ursina import application

        handle = application.base.win.getWindowHandle()
        return int(handle.getIntHandle()) if handle is not None else 0
    except Exception:
        return 0


VK_HANGUL = 0x15   # 한/영 키 (한국어 자판 배열이 주는 가상 키. 입력기를 떼어 내도 키 상태는 읽힌다)


def hangul_key_down(user32: Any = None) -> bool:
    """한/영 키가 지금 눌려 있는지 (S-064).

    입력기를 떼어 낸 창에서 한/영 키는 Panda3D 키 이벤트로 오지 않으므로 Windows 키 상태를 직접 읽는다.
    user32는 테스트용 가짜 자리. Windows가 아니거나 실패하면 False.
    """
    if user32 is None:
        if os.name != "nt":
            return False
        try:
            import ctypes

            user32 = ctypes.WinDLL("user32")
        except (OSError, AttributeError):
            return False
    try:
        return bool(user32.GetAsyncKeyState(VK_HANGUL) & 0x8000)
    except Exception:
        return False


GA_ROOT = 2   # GetAncestor: 맨 위 부모 창


def is_foreground(hwnd: int, user32: Any = None) -> bool | None:
    """hwnd 창이 지금 Windows의 맨 앞 창(키보드 포커스를 가진 창)이면 True, 아니면 False (B-030).

    Panda3D 창 속성의 foreground 값은 Windows에서 바뀌지 않거나 비어 있어서(설치본에서 백그라운드여도
    소리가 계속 남), Windows에서는 GetForegroundWindow로 직접 비교한다. 자식 창이 앞일 수도 있어
    둘 다 맨 위 부모 창(GA_ROOT)으로 바꿔서 비교한다.
    user32는 테스트용 가짜 자리. Windows가 아니거나, 창 핸들이 없거나, 실패하면 None (판단 못 함).
    """
    if not hwnd:
        return None
    if user32 is None:
        if os.name != "nt":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32")
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
        except (OSError, AttributeError):
            return None
    try:
        fg = user32.GetForegroundWindow()
        if not fg:
            return False          # 맨 앞 창이 없음 (잠금 화면, 창 전환 중): 우리 창이 앞이 아니다
        mine = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        front = user32.GetAncestor(fg, GA_ROOT) or fg
        return int(front) == int(mine)
    except Exception:
        return None
