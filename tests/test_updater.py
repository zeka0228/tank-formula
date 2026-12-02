"""켤 때 업데이트 확인 (S-072, client/updater.py). 네트워크 없이 opener를 바꿔 끼워 검사한다."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from client import updater as u

SETUP = "https://github.com/zeka0228/tank-formula/releases/download/v1.2/TankFormula-Setup.exe"


def release(tag="v1.2", assets=None, **extra):
    """최신 Release API 응답 모양."""
    if assets is None:
        assets = [{"name": u.ASSET_NAME, "browser_download_url": SETUP, "size": 10}]
    return {"tag_name": tag, "name": f"수식 탱크 대전 {tag}", "html_url": "https://example/r", "assets": assets,
            "draft": False, "prerelease": False, **extra}


class FakeResp(io.BytesIO):
    """urlopen이 돌려주는 것처럼 with와 headers를 지원하는 응답."""

    def __init__(self, body: bytes, length: int | None = None):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}


def opener_for(routes: dict):
    """url → bytes 또는 예외."""
    def opener(url, timeout, accept="application/vnd.github+json"):
        v = routes[url]
        if isinstance(v, Exception):
            raise v
        return FakeResp(v)
    return opener


@pytest.mark.parametrize("text,want", [("v1.2.3", (1, 2, 3)), ("1.2", (1, 2)), ("V2", (2,)), ("1.10-beta", (1, 10)),
                                       ("", None), ("latest", None), ("abc1234", None)])
def test_parse_version(text, want):
    assert u.parse_version(text) == want


@pytest.mark.parametrize("latest,current,want", [
    ("v1.1", "1.0", True), ("v1.10", "1.9", True), ("v1.1", "1.1", False), ("v1.1.0", "1.1", False),
    ("v1.0", "1.1", False), ("v2", "1.9.9", True), ("nightly", "1.0", False), ("v1.1", "unknown", False),
])
def test_is_newer(latest, current, want):
    assert u.is_newer(latest, current) is want


def test_should_check_only_installed_exe_by_default():
    assert u.should_check(frozen=True, env={}) is True
    assert u.should_check(frozen=False, env={}) is False
    assert u.should_check(frozen=False, env={"TANK_UPDATE_CHECK": "1"}) is True
    assert u.should_check(frozen=True, env={"TANK_NO_UPDATE": "1"}) is False


def test_parse_release_newer_with_installer():
    info = u.parse_release(release("v1.2"), current="1.1")
    assert info is not None and info.version == "1.2" and info.tag == "v1.2"
    assert info.url == SETUP and info.size == 10 and info.page == "https://example/r"


def test_parse_release_skips_same_old_draft_prerelease_and_missing_asset():
    assert u.parse_release(release("v1.1"), current="1.1") is None
    assert u.parse_release(release("v1.0"), current="1.1") is None
    assert u.parse_release(release("v1.2", draft=True), current="1.1") is None
    assert u.parse_release(release("v1.2", prerelease=True), current="1.1") is None
    assert u.parse_release(release("v1.2", assets=[{"name": "other.zip", "browser_download_url": "x"}]),
                           current="1.1") is None
    assert u.parse_release(["not", "a", "dict"], current="1.1") is None


def test_check_latest_reads_api():
    op = opener_for({u.LATEST_URL: json.dumps(release("v1.2")).encode()})
    assert u.check_latest("1.1", opener=op).tag == "v1.2"
    assert u.check_latest("1.2", opener=op) is None


@pytest.mark.parametrize("err", [urllib.error.URLError("오프라인"), TimeoutError("시간 초과"), OSError("DNS"),
                                 urllib.error.HTTPError(u.LATEST_URL, 404, "Not Found", {}, None)])
def test_check_latest_offline_returns_none(err):
    """인터넷이 없거나 GitHub가 응답하지 않아도 예외 없이 None (게임은 그대로 켜진다)."""
    assert u.check_latest("1.1", opener=opener_for({u.LATEST_URL: err})) is None


def test_check_latest_bad_json_returns_none():
    assert u.check_latest("1.1", opener=opener_for({u.LATEST_URL: b"<html>"})) is None


def test_download_writes_file_and_reports_progress(tmp_path):
    body = b"x" * (u.CHUNK * 2 + 5)
    info = u.UpdateInfo("1.2", "v1.2", "n", SETUP, len(body))
    seen = []
    out = u.download(info, tmp_path / "s.exe", lambda d, t: seen.append((d, t)), opener=opener_for({SETUP: body}))
    assert out.read_bytes() == body
    assert seen[-1] == (len(body), len(body)) and len(seen) == 3
    assert not (tmp_path / "s.exe.part").exists()


def test_download_size_mismatch_removes_partial(tmp_path):
    info = u.UpdateInfo("1.2", "v1.2", "n", SETUP, 999)
    with pytest.raises(RuntimeError, match="크기"):
        u.download(info, tmp_path / "s.exe", opener=opener_for({SETUP: b"short"}))
    assert list(tmp_path.iterdir()) == []


def test_download_network_error_is_runtime_error(tmp_path):
    info = u.UpdateInfo("1.2", "v1.2", "n", SETUP, 10)
    with pytest.raises(RuntimeError, match="받지 못했습니다"):
        u.download(info, tmp_path / "s.exe", opener=opener_for({SETUP: urllib.error.URLError("끊김")}))
    assert list(tmp_path.iterdir()) == []


def test_download_cancel(tmp_path):
    info = u.UpdateInfo("1.2", "v1.2", "n", SETUP, 0)
    ev = threading.Event()
    ev.set()
    with pytest.raises(RuntimeError, match="취소"):
        u.download(info, tmp_path / "s.exe", cancel=ev, opener=opener_for({SETUP: b"abc"}))
    assert list(tmp_path.iterdir()) == []


def test_installer_path_is_safe(tmp_path):
    info = u.UpdateInfo("1.2", "v1.2/../x", "n", SETUP, 0)
    p = u.installer_path(info, tmp_path)
    assert p.parent == tmp_path and "/" not in p.name[len("TankFormula-Setup-"):]


def test_launch_installer_detached(tmp_path):
    calls = []
    u.launch_installer(tmp_path / "s.exe", popen=lambda args, **kw: calls.append((args, kw)))
    args, kw = calls[0]
    assert args == [str(tmp_path / "s.exe")]
    assert kw.get("start_new_session") or kw.get("creationflags")
    assert kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_clean_env_drops_pyinstaller_vars():
    """B-031: 설치 프로그램이 옛 게임의 임시 폴더 위치를 물려받지 않게 한다."""
    env = u.clean_env({"PATH": "x", "_PYI_APPLICATION_HOME_DIR": "C:/t/_MEI1", "_PYI_ARCHIVE_FILE": "a.exe",
                       "_PYI_PARENT_PROCESS_LEVEL": "1", "_MEIPASS2": "C:/t/_MEI1"})
    assert env == {"PATH": "x", "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def _wait(checker, states, limit=5.0):
    end = time.monotonic() + limit
    while checker.state not in states and time.monotonic() < end:
        time.sleep(0.01)
    return checker.state


def test_checker_flow(tmp_path):
    body = b"setup-bytes"
    op = opener_for({u.LATEST_URL: json.dumps(release("v1.2", assets=[
        {"name": u.ASSET_NAME, "browser_download_url": SETUP, "size": len(body)}])).encode(), SETUP: body})
    c = u.UpdateChecker(current="1.1", opener=op, folder=tmp_path)
    c.start_check()
    assert _wait(c, ("available", "none")) == "available"
    c.start_download()
    assert _wait(c, ("ready", "error")) == "ready"
    assert c.path.read_bytes() == body and c.ratio() == 1.0
    assert c.progress_text().startswith("받는 중 100%")


def test_checker_offline_is_none(tmp_path):
    c = u.UpdateChecker(current="1.1", opener=opener_for({u.LATEST_URL: urllib.error.URLError("x")}), folder=tmp_path)
    c.start_check()
    assert _wait(c, ("available", "none")) == "none"


def test_app_version_is_numeric():
    from appversion import APP_VERSION
    assert u.parse_version(APP_VERSION) is not None and not APP_VERSION.startswith("v")


def test_spec_bundles_appversion():
    spec = (Path(__file__).resolve().parent.parent / "tools" / "tank_formula.spec").read_text(encoding="utf-8")
    assert '"appversion"' in spec


def test_gui_update_prompt():
    """실제 Ursina 창에서 업데이트 창 흐름 (tests/gui_update_prompt.py). Linux는 xvfb-run이 있을 때만."""
    import os
    import shutil
    import subprocess
    import sys

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_update_prompt.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])
