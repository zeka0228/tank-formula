"""개발용 자동 업데이트: 최신 main을 받아 적용하고 게임을 다시 켠다. 담당: 에이전트 D.

개발 모드(환경 변수 TANK_DEV=1)에서만 화면에 버튼이 보인다. 제출용 실행에는 나타나지 않는다.

    PowerShell:  $env:TANK_DEV = "1"; python -X utf8 -I main.py local
    cmd:         set TANK_DEV=1 && python -X utf8 -I main.py local

순서
1. 확인: git이 있는지, 저장소인지, main 브랜치인지, 커밋 안 한 수정이 없는지
2. git fetch origin main (네트워크가 없으면 안내하고 멈춤)
3. 이미 최신이면 멈춤. 아니면 git pull --ff-only origin main (빨리 감기만, 병합 커밋을 만들지 않음)
4. requirements.txt가 바뀌었으면 python -m pip install -r requirements.txt
5. 지금 프로세스와 같은 명령으로 새 게임을 띄우고 자기 자신만 끝낸다
   (Windows에서 python.exe를 이름으로 전부 끄지 않는다. 공통 개발 규칙 1-8)

이 파일은 ursina를 import하지 않아서 실제 임시 git 저장소로 테스트한다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parent.parent
DEV_ENV = "TANK_DEV"
BRANCH = "main"
NET_TIMEOUT = 60     # fetch, pull 제한 시간 (초)
PIP_TIMEOUT = 600    # pip 설치 제한 시간 (초)


def is_dev_mode(environ: dict | None = None) -> bool:
    """개발 모드면 True. TANK_DEV가 1, true, yes, on 중 하나일 때."""
    env = os.environ if environ is None else environ
    return str(env.get(DEV_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class UpdateResult:
    """업데이트 결과. restart가 True면 새 코드로 다시 켜야 한다."""

    ok: bool
    message: str          # 화면에 보여 줄 한국어 안내
    restart: bool = False
    old_head: str = ""
    new_head: str = ""


Runner = Callable[..., subprocess.CompletedProcess]


def _run(cmd: Sequence[str], cwd: Path, timeout: float, runner: Runner) -> subprocess.CompletedProcess:
    """명령 하나를 실행한다. 출력은 UTF-8로 읽고, 콘솔 창을 새로 띄우지 않는다.

    GIT_TERMINAL_PROMPT=0: 비밀번호를 묻는 대신 바로 실패하게 해서 게임이 멈추지 않게 한다.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    kwargs = dict(cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                  timeout=timeout, env=env)
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return runner(list(cmd), **kwargs)


def _git(args: Sequence[str], cwd: Path, runner: Runner, timeout: float = 20) -> subprocess.CompletedProcess:
    """git 명령 하나."""
    env_cmd = ["git", "-c", "core.quotepath=false"] + list(args)
    return _run(env_cmd, cwd, timeout, runner)


def _first_line(text: str) -> str:
    """오류 출력의 첫 줄 (화면 안내용)."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""


def run_update(root: Path = ROOT, runner: Runner = subprocess.run, python: str = sys.executable,
               git_exists: Callable[[], bool] | None = None) -> UpdateResult:
    """최신 main을 받아 적용한다. 실패해도 예외를 던지지 않고 안내 문구를 돌려준다."""
    has_git = git_exists() if git_exists else shutil.which("git") is not None
    if not has_git:
        return UpdateResult(False, "git을 찾을 수 없어 업데이트할 수 없습니다")
    try:
        inside = _git(["rev-parse", "--is-inside-work-tree"], root, runner)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return UpdateResult(False, "git 저장소가 아니라서 업데이트할 수 없습니다 (압축본으로 실행 중)")
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], root, runner).stdout.strip()
        if branch != BRANCH:
            return UpdateResult(False, f"지금 브랜치가 {branch}입니다. main에서만 업데이트합니다")
        dirty = _git(["status", "--porcelain", "--untracked-files=no"], root, runner).stdout.strip()
        if dirty:
            n = len(dirty.splitlines())
            return UpdateResult(False, f"커밋하지 않은 수정이 {n}개 있어 업데이트하지 않았습니다")
        old = _git(["rev-parse", "HEAD"], root, runner).stdout.strip()
        fetch = _git(["fetch", "origin", BRANCH], root, runner, timeout=NET_TIMEOUT)
        if fetch.returncode != 0:
            return UpdateResult(False, "최신 코드를 받지 못했습니다 (네트워크 확인): " + _first_line(fetch.stderr),
                                old_head=old)
        remote = _git(["rev-parse", f"origin/{BRANCH}"], root, runner).stdout.strip()
        if remote == old:
            return UpdateResult(True, "이미 최신입니다", old_head=old, new_head=old)
        req_before = _git(["rev-parse", f"{old}:requirements.txt"], root, runner).stdout.strip()
        pull = _git(["pull", "--ff-only", "origin", BRANCH], root, runner, timeout=NET_TIMEOUT)
        if pull.returncode != 0:
            return UpdateResult(False, "적용하지 못했습니다 (빨리 감기 불가): " + _first_line(pull.stderr),
                                old_head=old)
        new = _git(["rev-parse", "HEAD"], root, runner).stdout.strip()
        req_after = _git(["rev-parse", f"{new}:requirements.txt"], root, runner).stdout.strip()
        note = ""
        if req_before != req_after:
            pip = _run([python, "-m", "pip", "install", "-r", "requirements.txt"], root, PIP_TIMEOUT, runner)
            if pip.returncode != 0:
                return UpdateResult(False, "코드는 받았지만 패키지 설치에 실패했습니다: " + _first_line(pip.stderr),
                                    old_head=old, new_head=new)
            note = " · 패키지 다시 설치함"
        return UpdateResult(True, f"업데이트 완료 {old[:7]} → {new[:7]}{note} · 다시 켭니다", restart=True,
                            old_head=old, new_head=new)
    except subprocess.TimeoutExpired:
        return UpdateResult(False, "시간이 너무 오래 걸려 업데이트를 멈췄습니다")
    except OSError as exc:
        return UpdateResult(False, f"업데이트 중 오류: {exc}")


def restart_command() -> list[str]:
    """지금 게임을 띄운 것과 같은 명령 (파이썬 옵션 -X utf8 -I 포함)."""
    argv = list(getattr(sys, "orig_argv", []) or [sys.executable, *sys.argv])
    if argv:
        argv[0] = sys.executable   # 상대 경로 "python"이어도 지금 쓰는 실행 파일로
    return argv


def relaunch(root: Path = ROOT, popen: Callable = subprocess.Popen) -> None:
    """같은 명령으로 새 게임 프로세스를 띄운다. 지금 프로세스 종료는 호출한 쪽이 한다."""
    popen(restart_command(), cwd=str(root))
