"""게임 창 하나만 띄우기 (B-025) 테스트."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import main as entry
import singleton

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    """테스트마다 잠금 파일을 임시 폴더로 바꾸고, 끝나면 놓는다."""
    monkeypatch.setattr(singleton, "LOCK_FILE", tmp_path / "game.lock")
    singleton.release()
    yield
    singleton.release()


class FakeKernel32:
    """CreateMutexW 흉내: 이미 만든 이름이면 GetLastError가 ERROR_ALREADY_EXISTS."""

    def __init__(self, exists: bool):
        self.exists = exists
        self.closed = []

    def CreateMutexW(self, attrs, owner, name):
        assert name == singleton.MUTEX_NAME
        return 77

    def GetLastError(self):
        return singleton.ERROR_ALREADY_EXISTS if self.exists else 0

    def CloseHandle(self, h):
        self.closed.append(h)


def test_windows_first_instance_holds_mutex():
    assert singleton.acquire(FakeKernel32(exists=False)) is True
    assert singleton._held == 77


def test_windows_second_instance_is_refused():
    k = FakeKernel32(exists=True)
    assert singleton.acquire(k) is False
    assert k.closed == [77]          # 남의 뮤텍스 핸들은 바로 닫는다


def test_posix_lock_blocks_other_process():
    """이 프로세스가 잠금을 쥐면 다른 프로세스는 잡지 못한다."""
    if sys.platform.startswith("win"):
        pytest.skip("Windows는 뮤텍스로 확인한다")
    assert singleton.acquire() is True
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import singleton; "
            f"singleton.LOCK_FILE = __import__('pathlib').Path({str(singleton.LOCK_FILE)!r}); "
            "print(singleton.acquire())")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout.strip()
    assert out == "False"
    singleton.release()
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout.strip()
    assert out == "True"


def test_focus_existing_restores_window():
    calls = []

    class FakeUser32:
        def FindWindowW(self, cls, title):
            calls.append(("find", title))
            return 5

        def ShowWindow(self, h, cmd):
            calls.append(("show", h, cmd))

        def SetForegroundWindow(self, h):
            calls.append(("front", h))

    assert singleton.focus_existing(FakeUser32()) is True
    assert calls == [("find", singleton.WINDOW_TITLE), ("show", 5, singleton.SW_RESTORE), ("front", 5)]


def test_window_title_matches_menu():
    """먼저 켜진 창을 제목으로 찾으므로 메뉴 창 제목과 같아야 한다."""
    src = (ROOT / "client" / "menu.py").read_text(encoding="utf-8")
    assert f'Ursina(title="{singleton.WINDOW_TITLE}"' in src


def test_multi_allowed():
    assert singleton.multi_allowed(None, {}) is False
    assert singleton.multi_allowed(True, {}) is True
    assert singleton.multi_allowed(None, {"TANK_MULTI": "1"}) is True


def test_main_menu_exits_when_already_running(monkeypatch, capsys):
    """두 번째 실행은 메뉴를 열지 않고 0으로 끝난다 (ursina를 불러오기 전에 끝난다)."""
    monkeypatch.delenv("TANK_MULTI", raising=False)
    monkeypatch.setattr(singleton, "acquire", lambda: False)
    focused = []
    monkeypatch.setattr(singleton, "focus_existing", lambda: focused.append(1) or True)
    assert entry.main(["menu"]) == 0
    assert focused == [1]
    assert "이미 켜져" in capsys.readouterr().out


def test_parser_has_multi_flag():
    assert entry.build_parser().parse_args(["menu", "--multi"]).multi is True
