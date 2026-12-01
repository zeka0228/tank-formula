"""긴 글 자르기 (client/textfit.shorten, B-021). 글자 폭 대신 글자 수로 재서 ursina 없이 돈다."""

from __future__ import annotations

from client import textfit


def fits(n: int):
    """글자 수가 n 이하면 칸에 들어간다고 보는 측정 함수."""
    return lambda s: len(s) <= n


def test_short_text_unchanged():
    assert textfit.shorten("cat", fits(10)) == "cat"
    assert textfit.shorten("", fits(0)) == ""


def test_long_text_gets_ellipsis_and_fits():
    out = textfit.shorten("WWWWWWWWWWWWWWWW", fits(8))
    assert out == "WWWWWWW…" and len(out) <= 8


def test_trailing_space_dropped_before_ellipsis():
    # '…' 앞에 띄어쓰기가 남지 않는다
    assert textfit.shorten("ab cd efgh", fits(4)) == "ab…"


def test_too_narrow_gives_only_ellipsis():
    assert textfit.shorten("abcdef", fits(1)) == "…"


def test_each_line_cut_separately():
    out = textfit.shorten("abcdefgh\nxy", fits(5))
    assert out == "abcd…\nxy"


def test_result_is_longest_prefix():
    # 측정 함수가 무엇이든 (예: 폭이 글자마다 다름) 들어가는 가장 긴 앞부분을 고른다
    widths = {"i": 1, "W": 3, "…": 1}
    measure = lambda s: sum(widths.get(c, 2) for c in s) <= 10
    out = textfit.shorten("iiiWWWiii", measure)
    assert measure(out) and out.endswith("…")
    assert not measure(out[:-1] + "W" + "…")


def test_gui_long_text():
    """실제 Ursina 화면에서 긴 닉네임과 80자 식이 칸 안에 머무는지 확인한다 (별도 프로세스)."""
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    import pytest
    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_long_text.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=root)
    assert result.returncode == 0 and result.stdout.strip().endswith("OK"), result.stdout[-2000:] + result.stderr[-2000:]
