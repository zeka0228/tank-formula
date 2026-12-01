"""수식 탱크 대전을 Windows 실행 파일(exe)로 빌드한다 (S-053).

    pip install -r requirements-build.txt
    python -X utf8 tools/build_exe.py            # dist/TankFormula/ 폴더와 dist/TankFormula.zip
    python -X utf8 tools/build_exe.py --no-zip   # 폴더만

결과 폴더의 TankFormula.exe를 더블클릭하면 메인 화면이 뜬다. 폴더째로(또는 zip으로) 옮겨야 한다:
exe 혼자서는 옆의 _internal/ 없이 켜지지 않는다.

- server.json: 저장소 루트의 지금 파일을 exe 옆에 복사한다. EC2를 끈 채 배포할 거면 ec2_host를 비워 두거나
  그대로 둬도 된다 (응답이 없으면 1.5초 뒤 로컬 서버로 간다, net/endpoint.py).
- 빌드 결과(build/, dist/)는 커밋하지 않는다 (.gitignore).
"""

from __future__ import annotations

import argparse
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


def build(make_zip: bool = True) -> Path:
    """PyInstaller로 빌드하고 server.json을 exe 옆에 둔다. 결과 폴더 경로를 돌려준다."""
    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        sys.exit("PyInstaller가 없습니다: pip install -r requirements-build.txt")

    BUILD_DIR.mkdir(exist_ok=True)
    version = git_version()
    (BUILD_DIR / "build_version.txt").write_text(version, encoding="utf-8")
    print(f"빌드 버전 {version}")

    pyinstaller.run([str(SPEC), "--noconfirm", "--clean",
                     "--distpath", str(DIST_DIR), "--workpath", str(BUILD_DIR / "pyinstaller")])

    out = DIST_DIR / APP_NAME
    server_file = ROOT / "server.json"
    if server_file.exists():
        shutil.copy2(server_file, out / "server.json")
    else:   # 저장소에 없으면 빈 주소로 만든다 (바로 로컬 서버)
        (out / "server.json").write_text('{\n  "ec2_host": "",\n  "port": 7777\n}\n', encoding="utf-8")

    if make_zip:
        archive = shutil.make_archive(str(DIST_DIR / APP_NAME), "zip", root_dir=DIST_DIR, base_dir=APP_NAME)
        print(f"압축 파일: {archive}")
    print(f"완료: {out / (APP_NAME + '.exe')}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="수식 탱크 대전 exe 빌드")
    parser.add_argument("--no-zip", action="store_true", help="zip 파일을 만들지 않는다")
    args = parser.parse_args(argv)
    build(make_zip=not args.no_zip)
    return 0


if __name__ == "__main__":
    sys.exit(main())
