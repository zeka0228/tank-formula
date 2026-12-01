"""게임 배포 버전 (S-072, 자동 업데이트).

GitHub Release의 태그(v1.0, v1.1 …)와 같은 숫자를 적는다. 게임은 켤 때 최신 Release 태그와 이 값을 비교해
태그가 더 높으면 업데이트 버튼을 띄운다 (client/updater.py).

새 Release를 올리는 순서
1. 이 값을 올린다 (예: "1.1" → "1.2")
2. python -X utf8 tools/build_exe.py --installer
3. GitHub에 태그 v1.2로 Release를 만들고 dist/TankFormula-Setup.exe를 올린다

값을 안 올리고 Release만 올리면, 새로 받은 게임도 자기가 옛 버전이라고 여겨 계속 업데이트를 띄운다.
커밋 해시(build_version.txt)는 이것과 별개로 서버와 맞춰 보는 코드 버전이다 (net/host.code_version).
"""

APP_VERSION = "1.1"
