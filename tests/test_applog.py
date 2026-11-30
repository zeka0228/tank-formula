"""로그 파일과 예외 잡기 테스트 (applog.py, main.cli, tools/event_log.py --format txt). 담당: 에이전트 F.

실제 별도 프로세스를 띄워 처리 안 된 예외가 파일에 traceback으로 남는지 확인한다.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import applog
from net.db import Store
from tools import event_log as tool

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def logdir(tmp_path):
    """같은 프로세스 안에서 setup_logging을 시험하고 반드시 되돌린다."""
    yield tmp_path / "logs"
    applog.teardown_logging()


def _run(code: str, env_dir: Path, timeout: float = 30.0) -> subprocess.CompletedProcess:
    env = dict(os.environ, TANK_LOG_DIR=str(env_dir), PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=timeout, encoding="utf-8")


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8") if p.exists() else ""


# ----------------------------------------------------------------------
# 별도 프로세스: 처리 안 된 예외
# ----------------------------------------------------------------------


def test_uncaught_exception_goes_to_error_file(tmp_path):
    r = _run("import applog; applog.setup_logging('client'); print('안녕 출력')\n"
             "import logging; logging.getLogger('tank.client').info('정보 줄')\n"
             "def f():\n    raise ValueError('펑')\nf()\n", tmp_path)
    assert r.returncode == 1
    errors = _read(tmp_path / "client-errors.txt")
    assert "CRITICAL" in errors and "Traceback" in errors and "ValueError: 펑" in errors and "in f" in errors
    full = _read(tmp_path / "client.txt")
    assert "정보 줄" in full and "ValueError: 펑" in full and "===== client 시작" in full
    assert "안녕 출력" in _read(tmp_path / "client-console.txt")


def test_thread_and_asyncio_errors(tmp_path):
    code = """
import applog, threading, asyncio
applog.setup_logging('host')
t = threading.Thread(target=lambda: 1 / 0, name='네트워크'); t.start(); t.join()
async def main():
    applog.install_asyncio_handler(asyncio.get_running_loop())
    async def bad():
        raise KeyError('태스크 오류')
    task = asyncio.get_running_loop().create_task(bad(), name='나쁜태스크')
    await asyncio.sleep(0.05)
    del task
    import gc; gc.collect()
    await asyncio.sleep(0.05)
asyncio.run(main())
"""
    r = _run(code, tmp_path)
    assert r.returncode == 0, r.stderr
    errors = _read(tmp_path / "host-errors.txt")
    assert "스레드 '네트워크'" in errors and "ZeroDivisionError" in errors
    assert "KeyError: '태스크 오류'" in errors and "나쁜태스크" in errors


def test_cli_host_writes_log_file(tmp_path):
    """main.py host를 실제로 띄우면 logs/host.txt에 시작 줄이 남고, Ctrl+C로 깨끗이 끝난다."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ, TANK_LOG_DIR=str(tmp_path / "logs"))
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-I", "main.py", "host", "--port", str(port),
                          "--bind", "127.0.0.1", "--db", str(tmp_path / "tank.db")],
                         cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        log_file = tmp_path / "logs" / "host.txt"
        end = time.time() + 20
        while time.time() < end and "호스트 시작" not in _read(log_file):
            time.sleep(0.1)
        assert "호스트 시작" in _read(log_file)
    finally:
        _stop_host(p)
    if sys.platform != "win32":
        # Ctrl+C로 끝냈을 때만 "깨끗이 끝남"을 따진다 (Windows는 강제 종료라 해당 없음)
        assert "Traceback" not in _read(tmp_path / "logs" / "host-errors.txt")


def _stop_host(p: subprocess.Popen) -> None:
    """띄운 호스트를 반드시 끝낸다 (B-015).

    Windows의 send_signal은 SIGINT(2)를 받지 않고 ValueError를 내므로, 그대로 두면
    호스트 프로세스가 남는다. Windows에서는 terminate로 끝내고, 어디서든 실패하면 kill한다.
    """
    try:
        if sys.platform == "win32":
            p.terminate()
        else:
            p.send_signal(2)   # SIGINT = Ctrl+C
        p.wait(10)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(10)
        for f in (p.stdout, p.stderr):
            if f is not None:
                f.close()


# ----------------------------------------------------------------------
# 같은 프로세스
# ----------------------------------------------------------------------


def test_setup_twice_and_teardown_restore(logdir):
    before = (sys.excepthook, threading.excepthook, sys.stdout, len(logging.getLogger().handlers))
    applog.setup_logging("x", log_dir=logdir, console=False)
    applog.setup_logging("x", log_dir=logdir, console=False)   # 두 번 불러도 중복되지 않는다
    assert sum(isinstance(h, logging.handlers.RotatingFileHandler) for h in logging.getLogger().handlers) == 2
    applog.teardown_logging()
    after = (sys.excepthook, threading.excepthook, sys.stdout, len(logging.getLogger().handlers))
    assert before == after


def test_rotation_keeps_txt_extension(logdir, monkeypatch):
    monkeypatch.setattr(applog, "MAX_BYTES", 2000)
    applog.setup_logging("rot", log_dir=logdir, console=False, tee_output=False)
    lg = logging.getLogger("tank.test")
    for i in range(200):
        lg.info("줄 %03d %s", i, "가" * 30)
    applog.teardown_logging()
    names = sorted(p.name for p in logdir.iterdir())
    assert "rot.txt" in names and "rot.1.txt" in names and "rot.5.txt" in names
    assert not any(n.endswith((".1", ".2")) for n in names)
    assert len([n for n in names if n.startswith("rot.") and n != "rot.txt"]) == applog.BACKUP_COUNT


def test_errors_also_go_to_event_log(logdir, tmp_path):
    applog.setup_logging("host", log_dir=logdir, console=False, tee_output=False)
    store = Store(str(tmp_path / "tank.db"))
    h = applog.attach_event_log(store)
    try:
        try:
            {}["없는 키"]
        except KeyError:
            logging.getLogger("tank.host").exception("방 처리 실패")
        logging.getLogger("tank.host").warning("경고는 DB에 안 간다")
        logging.getLogger("net.db").error("DB 자신의 오류는 DB에 다시 쓰지 않는다")
        store.flush()
        ev = store.query_events(kind="error")
    finally:
        applog.detach_handler(h)
        store.close()
    assert len(ev) == 1
    d = ev[0]["data"]
    assert ev[0]["level"] == "error" and d["logger"] == "tank.host" and d["message"] == "방 처리 실패"
    assert "KeyError" in d["traceback"] and "test_applog.py" in d["where"]
    assert "방 처리 실패" in _read(logdir / "host-errors.txt")


def test_attach_without_store_log():
    assert applog.attach_event_log(object()) is None


def test_run_guarded_logs_and_returns_1(logdir):
    applog.setup_logging("g", log_dir=logdir, console=False, tee_output=False)

    def boom():
        raise RuntimeError("가드")

    assert applog.run_guarded("g", boom) == 1
    assert applog.run_guarded("g", lambda: 0) == 0
    applog.teardown_logging()
    assert "RuntimeError: 가드" in _read(logdir / "g-errors.txt")


def test_panda_notify_goes_to_file(logdir):
    pytest.importorskip("panda3d")
    from panda3d.core import ConfigVariableString
    applog.configure_panda_log(Path(logdir))
    assert ConfigVariableString("notify-output").getValue().endswith("panda3d.txt")


def test_main_cli_mode_table():
    import main
    assert main.LOG_PROCESS["host"] == "host" and main.LOG_PROCESS[None] == "client"
    assert main.LOG_PROCESS["join"] == "client" and "ping" not in main.LOG_PROCESS


def test_gitignore_has_logs():
    assert "logs/" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


# ----------------------------------------------------------------------
# event_log → TXT
# ----------------------------------------------------------------------


def test_event_log_txt_export(tmp_path, capsys):
    path = str(tmp_path / "tank.db")
    with Store(path) as s:
        s.log_event("login", nickname="cat", player_id=1, peer="1.2.3.4:5", ok=False, code="wrong_password",
                    level="warn")
        s.log_event("error", level="error", logger="tank.host", message="방 처리 실패",
                    traceback="Traceback (most recent call last):\n  File \"x.py\", line 1\nKeyError: 'a'\n")
        s.log_event("turn", match_id=3, turn_no=1)
    out = tmp_path / "logs" / "event_log.txt"
    assert tool.main([path, "--format", "txt", "--limit", "0", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "WARN login player=cat(id 1) peer=1.2.3.4:5" in text and "    code: wrong_password" in text
    assert "      KeyError: 'a'" in text and "    traceback:" in text and "match=3" in text
    capsys.readouterr()
    assert tool.main([path, "--errors", "--format", "txt"]) == 0
    got = capsys.readouterr().out
    assert "login" in got and "ERROR error" in got and " turn" not in got
