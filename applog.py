"""프로세스별 텍스트 로그 파일과 처리 안 된 예외 잡기. 담당: 에이전트 F.

`main.py`가 모드마다 한 번 부른다 (`setup_logging("host")`, `"client"`, `"debug"`).
모든 파일은 UTF-8 텍스트(.txt)이고 저장소의 `logs/` 아래에 생긴다 (커밋하지 않음).

| 파일 | 내용 |
| --- | --- |
| `logs/<프로세스>.txt` | INFO 이상 전부. 2 MB마다 넘겨 `<프로세스>.1.txt` ~ `.5.txt`까지 보관 |
| `logs/<프로세스>-errors.txt` | WARNING 이상만, 예외는 traceback까지 (분석은 이 파일부터) |
| `logs/<프로세스>-console.txt` | print와 stderr에 찍힌 모든 글자 (Ursina·Panda3D 경고 포함) |
| `logs/panda3d.txt` | Panda3D 엔진 자체 메시지 (클라이언트만, notify-output) |

잡는 예외
- 메인 스레드에서 처리 안 된 예외: `sys.excepthook`
- 다른 스레드(네트워크 스레드 등): `threading.excepthook`
- 소멸자 등에서 난 예외: `sys.unraisablehook`
- asyncio 태스크 예외: asyncio가 `asyncio` 로거로 남기므로 파일에 들어간다. 호스트 루프에는
  `install_asyncio_handler`로 맥락(태스크 이름)을 붙여 남긴다
- `warnings` 경고: `logging.captureWarnings`

호스트는 `attach_event_log(store)`로 ERROR 이상을 DB `event_log`에도 남긴다 (kind `error`).
"""

from __future__ import annotations

import asyncio
import io
import logging
import logging.handlers
import os
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, TextIO

from apppaths import APP_ROOT

# 로그는 쓰기 위치에 둔다: 저장소 루트, exe로 켰으면 exe 옆 (apppaths)
ROOT = APP_ROOT
DEFAULT_LOG_DIR = ROOT / "logs"
MAX_BYTES = 2_000_000           # 파일 하나 최대 크기
BACKUP_COUNT = 5                # 넘긴 파일 보관 개수 (.1.txt ~ .5.txt)
FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s [%(process)d %(threadName)s] %(name)s: %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"

log = logging.getLogger("tank.applog")

# setup_logging이 바꾼 것을 되돌리기 위해 기억해 둔다 (테스트용)
_installed: dict[str, Any] = {}


def _file_handler(path: Path, level: int) -> logging.Handler:
    h = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
                                             encoding="utf-8", delay=False)
    h.namer = _txt_namer   # host.txt.1 → host.1.txt (메모장에서 바로 열리게 확장자를 끝에 둔다)
    h.setLevel(level)
    h.setFormatter(logging.Formatter(FORMAT, DATEFMT))
    return h


def _txt_namer(name: str) -> str:
    """RotatingFileHandler의 넘긴 파일 이름 'x.txt.N'을 'x.N.txt'로."""
    base, _, num = name.rpartition(".")
    if num.isdigit() and base.endswith(".txt"):
        return f"{base[:-4]}.{num}.txt"
    return name


class _Tee(io.TextIOBase):
    """print와 stderr 출력을 원래 화면과 콘솔 로그 파일에 같이 쓴다."""

    def __init__(self, original: TextIO | None, sink: TextIO, lock: threading.Lock):
        self.original = original
        self.sink = sink
        self.lock = lock

    def write(self, s: str) -> int:
        if self.original is not None:
            try:
                self.original.write(s)
            except Exception:
                pass   # 콘솔이 없는 창 모드(pythonw)에서도 로그 파일은 남긴다
        with self.lock:
            try:
                self.sink.write(s)
                if "\n" in s:
                    self.sink.flush()
            except Exception:
                pass
        return len(s)

    def flush(self) -> None:
        for f in (self.original, self.sink):
            try:
                if f is not None:
                    f.flush()
            except Exception:
                pass

    @property
    def encoding(self) -> str:   # 일부 라이브러리가 읽는다
        return getattr(self.original, "encoding", None) or "utf-8"

    def isatty(self) -> bool:
        return bool(self.original is not None and getattr(self.original, "isatty", lambda: False)())


def setup_logging(process: str, log_dir: str | Path | None = None, level: int = logging.INFO,
                  console: bool = True, tee_output: bool = True, panda: bool = False) -> Path:
    """process 이름으로 로그 파일을 열고 예외 훅을 건다. 로그 폴더 경로를 돌려준다.

    두 번 불러도 같은 처리를 중복해서 걸지 않는다 (먼저 건 것을 풀고 다시 건다).
    log_dir이 없으면 환경 변수 TANK_LOG_DIR, 그것도 없으면 저장소의 logs/.
    """
    teardown_logging()
    folder = Path(log_dir or os.environ.get("TANK_LOG_DIR") or DEFAULT_LOG_DIR)
    folder.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    handlers = [_file_handler(folder / f"{process}.txt", level),
                _file_handler(folder / f"{process}-errors.txt", logging.WARNING)]
    if console:
        ch = logging.StreamHandler(sys.__stderr__ or sys.stderr)
        ch.setLevel(level)
        ch.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
        handlers.append(ch)
    for h in handlers:
        root.addHandler(h)
    _installed["handlers"] = handlers
    _installed["root_level"] = root.level
    root.setLevel(min(level, logging.INFO))
    logging.captureWarnings(True)

    # 처리 안 된 예외 훅
    _installed["excepthook"] = sys.excepthook
    _installed["threading_excepthook"] = threading.excepthook
    _installed["unraisablehook"] = sys.unraisablehook
    sys.excepthook = _excepthook
    threading.excepthook = _threading_excepthook
    sys.unraisablehook = _unraisablehook

    # print, stderr도 파일로 (Ursina, Panda3D, 다른 라이브러리가 직접 찍는 경고와 오류)
    if tee_output:
        sink = open(folder / f"{process}-console.txt", "a", encoding="utf-8", buffering=1)
        lock = threading.Lock()
        _installed["stdout"], _installed["stderr"] = sys.stdout, sys.stderr
        _installed["console_file"] = sink
        sys.stdout = _Tee(sys.stdout, sink, lock)   # type: ignore[assignment]
        sys.stderr = _Tee(sys.stderr, sink, lock)   # type: ignore[assignment]

    if panda:
        configure_panda_log(folder)

    log.info("===== %s 시작 (pid %d, Python %s, 로그 폴더 %s) =====",
             process, os.getpid(), sys.version.split()[0], folder)
    return folder


def teardown_logging() -> None:
    """setup_logging이 건 처리를 모두 푼다 (테스트, 같은 프로세스에서 다시 설정할 때)."""
    root = logging.getLogger()
    for h in _installed.pop("handlers", []) + _installed.pop("extra_handlers", []):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    if "root_level" in _installed:
        root.setLevel(_installed.pop("root_level"))
    for name, setter in (("excepthook", lambda v: setattr(sys, "excepthook", v)),
                         ("threading_excepthook", lambda v: setattr(threading, "excepthook", v)),
                         ("unraisablehook", lambda v: setattr(sys, "unraisablehook", v)),
                         ("stdout", lambda v: setattr(sys, "stdout", v)),
                         ("stderr", lambda v: setattr(sys, "stderr", v))):
        if name in _installed:
            setter(_installed.pop(name))
    f = _installed.pop("console_file", None)
    if f is not None:
        try:
            f.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 예외 훅
# ---------------------------------------------------------------------------


def _excepthook(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        log.info("Ctrl+C로 끝냄")
        return
    logging.getLogger("tank.crash").critical("처리 안 된 예외로 프로그램이 멈춥니다", exc_info=(exc_type, exc, tb))
    _flush_all()


def _threading_excepthook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "?"
    logging.getLogger("tank.crash").error("스레드 '%s'에서 처리 안 된 예외", name,
                                          exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _unraisablehook(u: Any) -> None:
    logging.getLogger("tank.crash").error(
        "처리할 수 없는 예외 (%s): %s", u.err_msg or "unraisable", getattr(u, "object", None),
        exc_info=(u.exc_type, u.exc_value, u.exc_traceback) if u.exc_type else None)


def _flush_all() -> None:
    for h in logging.getLogger().handlers:
        try:
            h.flush()
        except Exception:
            pass


def install_asyncio_handler(loop: asyncio.AbstractEventLoop) -> None:
    """asyncio 루프의 예외(기다리지 않은 태스크 실패 등)를 태스크 이름과 함께 로그로 남긴다."""

    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        exc = context.get("exception")
        task = context.get("task") or context.get("future")
        where = getattr(task, "get_name", lambda: None)() if task is not None else None
        logging.getLogger("tank.asyncio").error(
            "asyncio 예외%s: %s", f" (태스크 {where})" if where else "", context.get("message", ""),
            exc_info=(type(exc), exc, exc.__traceback__) if exc is not None else None)

    loop.set_exception_handler(handler)


def configure_panda_log(folder: Path) -> None:
    """Panda3D 엔진 메시지를 logs/panda3d.txt로 보낸다. Ursina를 import하기 전에 불러야 한다."""
    try:
        from panda3d.core import loadPrcFileData
    except Exception:
        return   # panda3d가 없는 호스트
    loadPrcFileData("tank-log", f"notify-output {(folder / 'panda3d.txt').as_posix()}")


# ---------------------------------------------------------------------------
# 오류를 DB event_log에도 (호스트)
# ---------------------------------------------------------------------------


class EventLogHandler(logging.Handler):
    """ERROR 이상 로그를 store.log_event("error", ...)로 DB에도 남긴다.

    DB 모듈 자신의 오류(net.db)는 다시 DB에 쓰다 같은 오류가 반복될 수 있으므로 파일에만 남긴다.
    """

    SKIP_PREFIXES = ("net.db",)

    def __init__(self, store: Any, level: int = logging.ERROR):
        super().__init__(level)
        self.store = store

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(self.SKIP_PREFIXES):
            return
        try:
            tb = "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else None
            self.store.log_event("error", level="error",
                                 logger=record.name, message=record.getMessage(), where=f"{record.pathname}:{record.lineno}",
                                 traceback=tb, critical=record.levelno >= logging.CRITICAL)
        except Exception:
            pass   # 로그 때문에 또 오류를 내지 않는다


def attach_event_log(store: Any) -> EventLogHandler | None:
    """호스트의 Store를 받으면 ERROR 이상을 event_log에도 남긴다. log_event가 없으면 None."""
    if not hasattr(store, "log_event"):
        return None
    h = EventLogHandler(store)
    logging.getLogger().addHandler(h)
    _installed.setdefault("extra_handlers", []).append(h)
    return h


def detach_handler(h: logging.Handler | None) -> None:
    if h is None:
        return
    logging.getLogger().removeHandler(h)
    extra = _installed.get("extra_handlers", [])
    if h in extra:
        extra.remove(h)


def log_dir() -> Path:
    """지금 쓰는 로그 폴더 (설정 전이면 기본값)."""
    return Path(os.environ.get("TANK_LOG_DIR") or DEFAULT_LOG_DIR)


def run_guarded(process: str, fn: Callable[[], int]) -> int:
    """fn을 실행하다 예외가 나면 traceback을 로그에 남기고 종료 코드 1. (main.py에서 씀)"""
    try:
        return fn()
    except KeyboardInterrupt:
        log.info("Ctrl+C로 끝냄")
        return 130
    except SystemExit:
        raise
    except BaseException:
        logging.getLogger("tank.crash").critical("%s 실행 중 처리 안 된 예외", process, exc_info=True)
        _flush_all()
        return 1
