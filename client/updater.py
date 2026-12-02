"""게임을 켤 때 새 버전이 있는지 보고, 있으면 설치 프로그램을 받아 실행한다 (S-072). 담당: 클라이언트.

순서
1. check_latest: GitHub Releases의 '최신 Release' API(인증 없음, 저장소가 공개)를 짧은 제한 시간으로 묻는다.
   태그(v1.1)가 내 버전(appversion.APP_VERSION)보다 높고 TankFormula-Setup.exe가 붙어 있으면 UpdateInfo.
   인터넷이 없거나 GitHub가 응답하지 않거나 응답이 이상하면 None (게임은 그냥 켜진다).
2. download: 설치 프로그램을 %TEMP%에 .part로 받고, 크기가 Release에 적힌 크기와 같을 때만 이름을 바꾼다.
3. launch_installer: 설치 프로그램을 게임과 분리된 프로세스로 띄운다. 게임은 바로 끝낸다
   (설치 프로그램이 TankFormula.exe를 덮어쓰려면 게임이 꺼져 있어야 하기 때문).

확인은 설치한 exe로 켰을 때만 한다. 저장소에서 python main.py로 켜면 git으로 받으므로 묻지 않는다
(TANK_UPDATE_CHECK=1이면 저장소 실행에서도 확인, TANK_NO_UPDATE=1이면 exe에서도 안 함).
이 파일은 ursina를 import하지 않는다. 네트워크 부분은 opener를 바꿔 끼워 테스트한다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from appversion import APP_VERSION

log = logging.getLogger(__name__)

REPO = "zeka0228/tank-formula"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_NAME = "TankFormula-Setup.exe"
CHECK_TIMEOUT = 3.0        # 최신 버전 묻기 제한 시간 (초). 넘으면 업데이트 없이 그냥 켠다
DOWNLOAD_TIMEOUT = 20.0    # 받는 중 소켓 하나가 멈춰 있어도 되는 시간 (초)
CHUNK = 256 * 1024         # 한 번에 읽는 크기 (진행률을 이만큼마다 갱신)
USER_AGENT = f"TankFormula-updater/{APP_VERSION}"   # GitHub API는 User-Agent가 없으면 거절한다


@dataclass
class UpdateInfo:
    """새 버전 하나. url은 설치 프로그램을 바로 받는 주소, page는 Release 웹 페이지."""

    version: str         # "1.2" (태그에서 v를 뗀 것)
    tag: str             # "v1.2"
    name: str            # Release 제목
    url: str
    size: int            # 바이트 (0이면 모름)
    page: str = ""


def parse_version(text: str) -> tuple[int, ...] | None:
    """'v1.2.3', '1.2', 'V2' → (1, 2, 3), (1, 2), (2,). 숫자로 시작하지 않으면 None.

    '1.2-beta'처럼 뒤에 붙은 말은 무시하고 앞의 숫자만 본다.
    """
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+)*)", text or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


def is_newer(latest: str, current: str) -> bool:
    """latest가 current보다 높은 버전이면 True. 자릿수가 다르면 0으로 채워 비교한다 (1.1 == 1.1.0)."""
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def should_check(frozen: bool | None = None, env: dict | None = None) -> bool:
    """이번 실행에서 업데이트를 확인할지. 기본은 설치한 exe로 켰을 때만."""
    env = os.environ if env is None else env
    if env.get("TANK_NO_UPDATE") == "1":
        return False
    if env.get("TANK_UPDATE_CHECK") == "1":
        return True
    if frozen is None:
        from apppaths import FROZEN
        frozen = FROZEN
    return bool(frozen)


def _open(url: str, timeout: float, accept: str = "application/vnd.github+json"):
    """HTTP GET 하나. 테스트에서는 opener 인자로 이 함수를 바꿔 끼운다."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)


def parse_release(data: dict, current: str = APP_VERSION) -> UpdateInfo | None:
    """최신 Release API의 JSON → 업데이트할 것이 있으면 UpdateInfo. 초안과 사전 공개 Release는 건너뛴다."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    if not is_newer(tag, current):
        return None
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == ASSET_NAME and asset.get("browser_download_url"):
            ver = ".".join(str(p) for p in parse_version(tag) or ())
            size = asset.get("size") if isinstance(asset.get("size"), int) else 0
            return UpdateInfo(version=ver, tag=tag, name=str(data.get("name") or tag),
                              url=str(asset["browser_download_url"]), size=size,
                              page=str(data.get("html_url") or ""))
    log.info("Release %s에 %s가 없어 업데이트를 건너뜀", tag, ASSET_NAME)
    return None


def check_latest(current: str = APP_VERSION, timeout: float = CHECK_TIMEOUT,
                 opener: Callable = _open) -> UpdateInfo | None:
    """GitHub에 최신 Release를 묻는다. 어떤 실패든 예외 없이 None (오프라인이어도 게임은 켜진다)."""
    try:
        with opener(LATEST_URL, timeout) as resp:
            data = json.loads(resp.read(1_000_000).decode("utf-8"))
    except Exception as e:           # 인터넷 없음, DNS 실패, 시간 초과, 404(Release 없음), 이상한 JSON 등
        log.info("업데이트 확인 실패 (그냥 진행): %s", e)
        return None
    info = parse_release(data, current)
    log.info("업데이트 확인: 내 버전 %s, 최신 %s → %s", current, data.get("tag_name") if isinstance(data, dict) else "?",
             info.tag if info else "업데이트 없음")
    return info


def installer_path(info: UpdateInfo, folder: Path | None = None) -> Path:
    """받은 설치 프로그램을 둘 곳: %TEMP%/TankFormula-Setup-v1.2.exe."""
    folder = Path(tempfile.gettempdir()) if folder is None else folder
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", info.tag) or "new"
    return folder / f"TankFormula-Setup-{safe}.exe"


def download(info: UpdateInfo, dest: Path, progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None, opener: Callable = _open,
             timeout: float = DOWNLOAD_TIMEOUT) -> Path:
    """설치 프로그램을 dest로 받는다. 실패하면 RuntimeError(한국어 안내)를 던지고 반쯤 받은 파일은 지운다.

    progress(받은 바이트, 전체 바이트)는 받는 스레드에서 불린다. 전체를 모르면 0.
    """
    part = dest.with_name(dest.name + ".part")
    done = 0
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with opener(info.url, timeout, "application/octet-stream") as resp, open(part, "wb") as f:
            total = info.size or int(resp.headers.get("Content-Length") or 0)
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("받기를 취소했습니다")
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if info.size and done != info.size:
            raise RuntimeError(f"받은 크기가 다릅니다 ({done} / {info.size} 바이트). 다시 시도해 주세요")
        os.replace(part, dest)        # 다 받은 뒤에만 .exe 이름이 된다 (반쯤 받은 파일을 실행하지 않음)
        return dest
    except RuntimeError:
        _remove(part)
        raise
    except Exception as e:
        _remove(part)
        raise RuntimeError(f"설치 프로그램을 받지 못했습니다: {e}") from e


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def clean_env(env: dict | None = None) -> dict:
    """게임(파일 하나짜리 exe) 밖으로 띄우는 프로그램에 넘길 환경 변수 (B-031).

    PyInstaller 실행기는 자식에게 `_PYI_*`(압축을 푼 임시 폴더 _MEIxxxx 위치 등)를 남긴다.
    설치 프로그램이 이를 물려받아 끝에 새 게임을 띄우면, 새 게임이 자기를 그 자식으로 착각해
    이미 지워진 옛 임시 폴더의 python311.dll을 찾다가 "Failed to load Python DLL"로 멈춘다.
    `_PYI_*`를 빼고 PYINSTALLER_RESET_ENVIRONMENT=1을 넣어 새로 시작하는 프로그램으로 다루게 한다.
    """
    env = dict(os.environ if env is None else env)
    for key in [k for k in env if k.upper().startswith("_PYI_") or k.upper() == "_MEIPASS2"]:
        del env[key]
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def launch_installer(path: Path, popen: Callable = subprocess.Popen) -> None:
    """설치 프로그램을 게임과 분리해 띄운다. 게임이 끝나도 설치 프로그램은 계속 돈다.

    설치 마법사를 그대로 보여 준다 (설치 끝 화면의 '지금 게임 실행'으로 새 버전이 켜진다).
    """
    kwargs: dict = {"close_fds": True, "env": clean_env()}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    log.info("설치 프로그램 실행: %s", path)
    popen([str(path)], **kwargs)


class UpdateChecker:
    """메인 화면이 쓰는 상태 묶음. 확인과 받기는 다른 스레드에서 하고, 화면은 매 프레임 상태만 읽는다.

    state: "idle" → "checking" → "none" | "available" → "downloading" → "ready" | "error"
    """

    def __init__(self, current: str = APP_VERSION, opener: Callable = _open, folder: Path | None = None):
        self.current = current
        self.opener = opener
        self.folder = folder
        self.state = "idle"
        self.info: UpdateInfo | None = None
        self.done = 0                 # 받은 바이트
        self.total = 0
        self.error = ""
        self.path: Path | None = None
        self.cancel = threading.Event()

    def start_check(self) -> None:
        """확인을 시작한다 (바로 돌아온다)."""
        self.state = "checking"

        def work():
            self.info = check_latest(self.current, opener=self.opener)
            self.state = "available" if self.info else "none"
        threading.Thread(target=work, name="update-check", daemon=True).start()

    def start_download(self) -> None:
        """설치 프로그램 받기를 시작한다 (바로 돌아온다). 끝나면 state가 ready 또는 error."""
        if self.info is None or self.state == "downloading":
            return
        self.state, self.done, self.error = "downloading", 0, ""
        self.total = self.info.size
        self.cancel.clear()
        info = self.info

        def progress(done, total):
            self.done, self.total = done, total

        def work():
            try:
                self.path = download(info, installer_path(info, self.folder), progress, self.cancel, self.opener)
                self.state = "ready"
            except RuntimeError as e:
                log.warning("업데이트 받기 실패: %s", e)
                self.error = str(e)
                self.state = "error"
        threading.Thread(target=work, name="update-download", daemon=True).start()

    def progress_text(self) -> str:
        """'받는 중 45% (42 / 94 MB)'."""
        mb = 1024 * 1024
        if self.total:
            pct = int(self.done * 100 / self.total)
            return f"받는 중 {pct}% ({self.done / mb:.0f} / {self.total / mb:.0f} MB)"
        return f"받는 중 {self.done / mb:.0f} MB"

    def ratio(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0


def open_page(url: str) -> None:
    """Release 웹 페이지를 기본 브라우저로 연다 (자동 받기가 안 될 때 직접 받는 길)."""
    import webbrowser
    try:
        webbrowser.open(url or f"https://github.com/{REPO}/releases/latest")
    except Exception:
        log.exception("브라우저 열기 실패")


if __name__ == "__main__":       # 손으로 확인: python -X utf8 -m client.updater
    logging.basicConfig(level=logging.INFO)
    print(check_latest(sys.argv[1] if len(sys.argv) > 1 else APP_VERSION))
