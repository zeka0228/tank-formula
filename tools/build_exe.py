"""수식 탱크 대전을 파일 하나짜리 Windows 실행 파일(exe)로 빌드한다 (S-053, S-054).

    pip install -r requirements-build.txt
    python -X utf8 tools/build_exe.py              # dist/TankFormula.exe
    python -X utf8 tools/build_exe.py --installer  # 그리고 dist/TankFormula-Setup.exe (Inno Setup 6 필요, S-065)

dist/TankFormula.exe 하나만 옮기면 된다. 더블클릭하면 메인 화면이 뜨고,
설정(data/)과 로그(logs/)는 처음 켤 때 exe 옆에 생긴다.

- server.json: 저장소 루트의 지금 파일을 exe 안에 넣는다. 배포 후 주소를 바꾸려면 exe 옆에 server.json을 두면
  그쪽을 먼저 쓴다. EC2가 응답하지 않으면 1.5초 뒤 로컬 서버로 간다 (net/endpoint.py).
- 설치 프로그램(tools/installer.iss)은 게임을 사용자 폴더에 설치하고 바탕화면·시작 메뉴 바로가기를 만든다.
  GitHub Release에 올려 README의 원클릭 다운로드 링크로 받는다.
- net/server_cert.pem: EC2 서버의 공개 인증서. 클라이언트는 이것 하나만 믿고 TLS로 붙는다 (net/tls.py, S-056).
  없으면 EC2에 붙을 수 없으므로 빌드를 멈춘다. scripts/ec2/setup-tls.ps1이 서버에서 받아 온다.
- 배포 버전(appversion.APP_VERSION, S-072): 설치 프로그램 버전으로 쓰고, 게임은 켤 때 GitHub 최신 Release 태그와
  비교해 업데이트 창을 띄운다. 새 Release를 올리기 전에 이 값을 태그와 같게 올린다 (예: 태그 v1.2 → "1.2").
- 빌드 결과(build/, dist/)는 커밋하지 않는다 (.gitignore).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from appversion import APP_VERSION  # noqa: E402  (저장소 루트를 경로에 넣은 뒤에 읽는다)
SPEC = ROOT / "tools" / "tank_formula.spec"
ISS = ROOT / "tools" / "installer.iss"
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
APP_NAME = "TankFormula"


def git_version() -> str:
    """지금 커밋 앞 7자리. 커밋 안 된 변경(server.json 제외)이 있으면 '-dirty'를 붙인다. git이 없으면 'unknown'."""
    try:
        head = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, timeout=5).stdout.strip()
        # server.json은 EC2 IP를 적느라 늘 고쳐져 있으므로 dirty 판단에서 뺀다
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no", "--", ".", ":!server.json"],
                               cwd=ROOT,
                               capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if not head:
        return "unknown"
    return f"{head}-dirty" if dirty else head


def build() -> Path:
    """PyInstaller로 파일 하나짜리 exe를 만든다. exe 경로를 돌려준다."""
    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        sys.exit("PyInstaller가 없습니다: pip install -r requirements-build.txt")

    # EC2 공개 인증서가 없으면 만든 exe가 EC2에 붙지 못하고 늘 로컬 서버로 간다 (S-056)
    cert = ROOT / "net" / "server_cert.pem"
    if not cert.exists():
        sys.exit(f"{cert}가 없습니다. scripts/ec2/setup-tls.ps1로 EC2 인증서를 받아 오세요")

    BUILD_DIR.mkdir(exist_ok=True)
    version = git_version()
    (BUILD_DIR / "build_version.txt").write_text(version, encoding="utf-8")
    print(f"빌드 버전 v{APP_VERSION} (커밋 {version}). Release 태그는 v{APP_VERSION}으로 만든다")

    # exe 안에 넣을 server.json (spec이 build/server.json을 읽는다). 저장소에 없으면 빈 주소 (바로 로컬 서버)
    server_file = ROOT / "server.json"
    if server_file.exists():
        shutil.copy2(server_file, BUILD_DIR / "server.json")
    else:
        empty = {"ec2_host": "", "port": 7777}
        (BUILD_DIR / "server.json").write_text(json.dumps(empty, indent=2) + "\n", encoding="utf-8")

    pyinstaller.run([str(SPEC), "--noconfirm", "--clean",
                     "--distpath", str(DIST_DIR), "--workpath", str(BUILD_DIR / "pyinstaller")])

    out = DIST_DIR / f"{APP_NAME}.exe"
    print(f"완료: {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return out


def find_iscc() -> Path | None:
    """Inno Setup 컴파일러(ISCC.exe). PATH, 기본 설치 위치, 사용자 설치 위치 순서로 찾는다."""
    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return Path(found)
    import os
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base and (Path(base) / "Inno Setup 6" / "ISCC.exe").exists():
            return Path(base) / "Inno Setup 6" / "ISCC.exe"
    return None


def build_installer(exe: Path) -> Path:
    """exe를 설치 프로그램 dist/TankFormula-Setup.exe로 묶는다."""
    iscc = find_iscc()
    if iscc is None:
        sys.exit("Inno Setup 6이 없습니다: winget install JRSoftware.InnoSetup")
    # 설치 프로그램에 보이는 버전은 배포 버전 (S-072). 커밋은 exe 안 build_version.txt에 따로 있다
    subprocess.run([str(iscc), f"/DAppVersion={APP_VERSION}", f"/DSourceExe={exe}", f"/DOutputDir={DIST_DIR}",
                    "/Qp", str(ISS)], check=True)
    out = DIST_DIR / f"{APP_NAME}-Setup.exe"
    print(f"설치 프로그램: {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="수식 탱크 대전 exe 빌드 (파일 하나)")
    parser.add_argument("--installer", action="store_true", help="설치 프로그램도 만든다 (Inno Setup 6)")
    args = parser.parse_args(argv)
    exe = build()
    if args.installer:
        build_installer(exe)
    return 0


if __name__ == "__main__":
    sys.exit(main())
