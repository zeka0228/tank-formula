"""수식 탱크 대전을 파일 하나짜리 Windows 실행 파일(exe)로 빌드한다 (S-053, S-054).

    pip install -r requirements-build.txt
    python -X utf8 tools/build_exe.py            # dist/TankFormula.exe

dist/TankFormula.exe 하나만 옮기면 된다. 더블클릭하면 메인 화면이 뜨고,
설정(data/)과 로그(logs/)는 처음 켤 때 exe 옆에 생긴다.

- server.json: 저장소 루트의 지금 파일을 exe 안에 넣는다. 배포 후 주소를 바꾸려면 exe 옆에 server.json을 두면
  그쪽을 먼저 쓴다. EC2가 응답하지 않으면 1.5초 뒤 로컬 서버로 간다 (net/endpoint.py).
- net/server_cert.pem: EC2 서버의 공개 인증서. 클라이언트는 이것 하나만 믿고 TLS로 붙는다 (net/tls.py, S-056).
  없으면 EC2에 붙을 수 없으므로 빌드를 멈춘다. scripts/ec2/setup-tls.ps1이 서버에서 받아 온다.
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
SPEC = ROOT / "tools" / "tank_formula.spec"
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
    print(f"빌드 버전 {version}")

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


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description="수식 탱크 대전 exe 빌드 (파일 하나)").parse_args(argv)
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
