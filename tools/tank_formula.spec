# PyInstaller 설정: 수식 탱크 대전 실행 파일 (S-053, 파일 하나로 S-054). 직접 부르지 말고 tools/build_exe.py로 빌드한다.
#
# 결과는 파일 하나 dist/TankFormula.exe. 더블클릭하면 메인 화면 (python -X utf8 -I main.py와 같다).
#   - 안에 파이썬, Panda3D, Ursina, sympy, assets, net/migrations, server.json이 들어 있다.
#     켤 때 임시 폴더(%TEMP%\_MEI…)에 풀고 실행하며, 창을 닫으면 지워진다.
#   - exe 옆에 server.json을 두면 안에 든 것 대신 그것을 쓴다 (net/endpoint.py). EC2가 꺼져 있으면 로컬 서버로
#   - data/, logs/는 처음 실행할 때 exe 옆에 생긴다 (apppaths.APP_ROOT)
#
# 폴더형보다 켤 때 몇 초 느리다 (약 190 MB를 풀기 때문). 사용자가 파일 하나를 원해서 이쪽을 골랐다.
# ruff: noqa
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent          # 저장소 루트 (SPECPATH는 이 파일이 있는 tools/)
BUILD_VERSION = ROOT / "build" / "build_version.txt"   # build_exe.py가 git 커밋으로 채운다

datas = [
    (str(ROOT / "assets"), "assets"),                       # 소리, 한글 폰트 (client/audio.py, client/fonts.py)
    (str(ROOT / "net" / "migrations"), "net/migrations"),   # DB 스키마 (net/db.py)
    (str(ROOT / "net" / "debug_page.html"), "net"),         # 디버그 창 페이지 (net/debug.py)
    (str(ROOT / "net" / "server_cert.pem"), "net"),         # EC2 공개 인증서, TLS 고정용 (net/tls.py, S-056)
]
SERVER_FILE = ROOT / "build" / "server.json"           # build_exe.py가 저장소 server.json을 복사해 둔다
if SERVER_FILE.exists():
    datas.append((str(SERVER_FILE), "."))                   # exe 옆에 server.json이 없을 때 쓰는 기본값
if BUILD_VERSION.exists():
    datas.append((str(BUILD_VERSION), "."))                 # net/host.code_version이 읽는다
binaries = []
hiddenimports = []

# Panda3D는 표시·소리 플러그인 DLL과 etc/Config.prc를 실행 중에 찾으므로 패키지를 통째로 넣는다.
# Ursina도 기본 모델, 텍스처, 셰이더, 폰트 파일을 패키지 폴더에서 읽는다.
for package in ("panda3d", "direct", "ursina", "panda3d_gltf", "simplepbr", "screeninfo"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h

# sympy는 함수 안에서 나중에 import하는 모듈이 있어 정적 분석이 놓칠 수 있다. 테스트 모듈만 뺀다.
hiddenimports += collect_submodules("sympy", filter=lambda name: ".tests" not in name and ".benchmarks" not in name)

# 게임 모듈은 main.py가 모드별로 함수 안에서 import하므로 명시한다
for package in ("core", "client", "net"):
    hiddenimports += collect_submodules(package)
hiddenimports += ["session", "applog", "apppaths", "singleton", "appversion"]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tkinter", "matplotlib", "IPython", "numpy.tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,             # 파일 하나: DLL과 데이터를 exe 안에 같이 넣는다
    a.datas,
    # -X utf8 (UTF-8 모드): 소스와 로그를 UTF-8로 읽고 쓴다. 저장소 실행 방법과 같게 맞춘다
    [("X utf8", None, "OPTION")],
    name="TankFormula",
    console=False,          # 게임 창만 띄운다. print와 오류는 exe 옆 logs/에 남는다 (applog)
    upx=False,
    runtime_tmpdir=None,    # 기본 임시 폴더에 푼다
)
