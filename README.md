# 수식 탱크 대전

포탄의 궤적을 수식 `x(t), y(t), z(t)`로 직접 써서 쏘는 3D 턴제 탱크 대전 (Python, Ursina).

### ⬇ [게임 다운로드 (Windows 설치 프로그램)](https://github.com/zeka0228/tank-formula/releases/latest/download/TankFormula-Setup.exe)

받은 `TankFormula-Setup.exe`를 실행하면 설치되고 바탕화면에 "수식 탱크 대전" 바로가기가 생긴다. 파이썬 설치는 필요 없다.
서버(EC2)가 꺼져 있으면 게임이 이 PC 안에 로컬 서버를 띄워 혼자서도 모든 기능을 쓸 수 있다.
Windows가 "PC 보호" 창을 띄우면 "추가 정보 → 실행"을 누른다 (서명하지 않은 프로그램이라서).

## 설치

```powershell
cd C:\Projects\tank-formula
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

호스트 서버(EC2)는 화면이 없으므로 `pip install -r requirements-host.txt`만 하면 된다.

pip은 requirements 파일을 시스템 기본 인코딩(한국어 Windows는 cp949)으로 읽기 때문에 이 파일들은 ASCII만 쓴다 (B-006). 다른 파일 때문에 설치 중 `UnicodeDecodeError`가 나면 `$env:PYTHONUTF8=1`을 먼저 실행한 뒤 다시 설치한다.

## 실행

```powershell
python -X utf8 -I main.py                                    # 메인 화면 (EC2가 꺼져 있으면 로컬 서버로)
python -X utf8 -I main.py local                              # 같은 PC 2인 대전
python -X utf8 -I main.py host --port 7777 --db data/tank.db --keep # 호스트 서버 (레벨 매칭)
python -X utf8 -I main.py join <호스트 IP> --port 7777 --name A
python -X utf8 -I main.py xp <닉네임> 300 --db data/tank.db   # 관리용: 경험치 더하기
```

## 실행 파일(exe)로 배포

파이썬 설치 없이 더블클릭으로 켜는 Windows 실행 파일을 만든다 (PyInstaller).

```powershell
pip install -r requirements-build.txt
python -X utf8 tools/build_exe.py      # dist/TankFormula.exe 파일 하나 (약 94 MB)
python -X utf8 tools/build_exe.py --installer   # 그리고 설치 프로그램 dist/TankFormula-Setup.exe (Inno Setup 6 필요)
```

- `dist/TankFormula.exe` 하나만 옮기면 된다. 더블클릭하면 메인 화면이 뜬다 (`python -X utf8 -I main.py`와 같다).
  켤 때 임시 폴더에 풀어서 실행하므로 메인 화면까지 몇 초 걸린다 (PC에서 약 4초, EC2 확인 1.5초 포함).
- 빌드할 때 저장소의 `server.json`이 exe 안에 들어간다. 배포 후 주소를 바꾸려면 exe 옆에 `server.json`을 두면 그쪽을 먼저 쓴다.
  EC2가 꺼져 있으면 1.5초 뒤 로컬 서버로 가므로 검증용으로도 그대로 쓰면 된다.
- 설정(`data/`)과 로그(`logs/`)는 exe 옆에 생긴다. 오류가 나면 `logs/client-errors.txt`부터 본다.
- 빌드 결과(`build/`, `dist/`)는 커밋하지 않는다.

## EC2 서버와 로컬 서버 (자동 전환)

평소에는 EC2 서버에 붙고, **EC2가 응답하지 않으면 게임 안에서 로컬 서버를 띄워** 이 PC만으로 모든 기능을 쓸 수 있다.
과제를 검증하는 쪽에서는 EC2가 꺼져 있으므로 아무 설정 없이 `python -X utf8 -I main.py`만 실행하면 된다.

- EC2 주소는 저장소 루트 `server.json`의 `ec2_host`에 적는다. 비어 있으면 바로 로컬 서버로 간다.
  EC2는 켤 때마다 공인 IP가 바뀌지만, 서버가 부팅할 때 DuckDNS에 새 IP를 등록하므로
  `ec2_host`에는 고정 이름(`<이름>.duckdns.org`)을 적어 두면 된다 (`scripts/ec2/setup-duckdns.ps1`).
  게임 화면에는 서버 종류만 보이고 주소는 고칠 수 없다 (개발자 계정으로 로그인했을 때만 주소 표시).
- 게임을 켜면 EC2에 ping을 보내 1.5초 안에 답이 오면 EC2, 아니면 로컬 서버(127.0.0.1:7777, `data/local.db`)를 쓴다.
  오른쪽 위 칩 아래에 지금 대상("● 온라인 서버 (EC2)" 또는 "● 로컬 서버 (이 PC)")이 보인다.
- 로컬 서버에서도 회원가입, 경험치, MMR, 대전 기록, DB가 모두 동작한다. 온라인 매칭을 확인하려면 같은 PC에서 게임을 하나 더 켜면
  두 번째 창은 첫 창의 로컬 서버를 같이 쓴다 (계정은 다른 닉네임으로).
- EC2 계정과 로컬 계정은 DB가 달라 서로 다르다. 이 PC는 둘의 로그인 상태를 따로 기억한다 (`data/client.json`의 `profiles`).

```powershell
python -X utf8 -I main.py                          # EC2가 응답하면 EC2, 아니면 로컬 서버
python -X utf8 -I main.py menu --offline           # EC2를 찾지 않고 바로 로컬 서버
python -X utf8 -I main.py menu --server 3.35.10.20 # 이번만 이 EC2 주소로 (server.json 대신)
$env:TANK_OFFLINE=1                                # 환경 변수로도 같은 일 (TANK_SERVER=주소[:포트])
```

## 연결 암호화 (TLS)

EC2와 주고받는 게임 통신(가입, 로그인 비밀번호 포함)은 TLS로 암호화된다 (S-056, `net/tls.py`).

- EC2 서버에서 자체 서명 인증서를 만들고, 개인 키는 서버(`~/tank/data/tls/`)에만 둔다. 저장소에는 올리지 않는다.
- 공개 인증서만 `net/server_cert.pem`으로 저장소와 exe에 넣는다. 클라이언트는 이 인증서 하나만 믿는다 (인증서 고정).
  다른 인증서를 내미는 서버와는 연결하지 않으므로, 중간에서 가로채는 서버에 비밀번호가 가지 않는다.
- 같은 PC 주소(127.0.0.1, 로컬 서버)는 평문이다. 같은 네트워크의 다른 PC에서 인증서 없이 띄운 호스트에 붙을 때는
  `$env:TANK_TLS=0`으로 끈다.
- 새 EC2에 처음 배포했거나 인증서를 바꿀 때 (`-Renew`): 아래를 실행한 뒤 바뀐 `net/server_cert.pem`을 커밋하고 exe를 다시 빌드한다.
  인증서를 바꾸면 예전 exe는 EC2에 붙지 못하고 로컬 서버로 간다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\ec2\setup-tls.ps1 -Ip unicustank.duckdns.org
```

## 계정과 개발자 모드

- 메인 화면을 처음 열면 계정 화면이 나온다. 닉네임과 비밀번호로 회원가입하거나 로그인한다.
  계정, 경험치, 대전 기록은 호스트의 `data/tank.db`에 저장된다. 비밀번호는 소금을 친 scrypt 해시로만 저장된다.
  EC2와의 연결은 TLS로 암호화된다 (아래 "연결 암호화"). 같은 PC 안의 로컬 서버는 평문이지만 PC 밖으로 나가지 않는다.
- 전에 비밀번호 없이 쓰던 닉네임으로 가입하면 그 기록을 이어받는다.
- 프로필 편집: 닉네임, 한 줄 소개(영문), 프로필 색, 새 비밀번호. 저장하면 호스트 DB에 바로 쓴다.
- 개발자 모드 (S-061): **DB에서 개발자 표시(`players.role = 'dev'`)가 켜진 계정**으로 로그인했을 때만
  메인 화면 아래에 "개발자 모드" 버튼이 생긴다. 그 화면에서 내 레벨을 Lv1~Lv5로 바로 정한다
  (그 레벨이 시작되는 경험치로 맞춘다). 게임 화면의 자동 업데이트 버튼과 접속 주소 표시도 개발자 계정에서만 보인다.
  호스트는 클라이언트를 믿지 않고 요청마다 DB에서 세션과 역할을 확인한다. 매칭이나 판 중에는 바꿀 수 없다.
- 개발자 계정 `UNICUS`는 DB를 처음 열 때 심긴다 (EC2의 `data/tank.db`, 로컬 서버의 `data/local.db` 모두).
  비밀번호는 저장소에 해시로만 있다 (`net/db.py`의 `DEV_ACCOUNTS`). 이미 있는 계정은 다시 열어도 건드리지 않는다.
- 개발자 계정이 낀 판은 MMR을 바꾸지 않는다 (경험치와 승패는 그대로).
- 예전 방식(호스트 `--dev-key`, 클라이언트 `TANK_DEV=1`, `TANK_DEV_KEY`)은 없앴다.

```powershell
python -X utf8 -I main.py dev 닉네임                      # 개발자 표시 보기
python -X utf8 -I main.py dev 닉네임 on --db data/tank.db  # 켜기 (off로 끄기). 호스트를 끈 상태에서
```

## 경험치와 매칭

- 온라인 대전이 끝나면 경험치를 얻는다: 승리 100, 패배 40, 무승부 60 (연결을 끊고 나가면 0).
- 레벨 기준 누적 경험치: 2레벨 150, 3레벨 400, 4레벨 750, 5레벨 1200. 레벨마다 새 함수가 열린다.
- 호스트는 레벨 차이가 1 이하인 사람끼리 먼저 묶고, 20초 기다릴 때마다 허용 차이를 1씩 넓힌다.
  판 레벨은 두 사람 중 낮은 레벨이다. `--level N`을 주면 모든 판을 N으로 고정한다.

## 디버그 창 (개발용)

로그, DB 현황, 네트워크 현황을 브라우저 창 하나에서 1~3초마다 새로 본다. 게임 루프는 기다리지 않는다
(네트워크 현황은 메모리 값만 읽고, DB와 로그는 DB 전용 스레드에서 읽는다).

```powershell
python -X utf8 -I main.py host --port 7777 --db data/tank.db --keep --debug-port 7780   # 호스트와 함께 연다
python -X utf8 -I main.py debug                          # 브라우저로 http://127.0.0.1:7780 열기
python -X utf8 -I main.py debug --db data/tank.db        # 호스트 없이 DB 파일만 보기 (읽기 전용, 포트 7781)
python -X utf8 -I tools/event_log.py data/tank.db --match 3 --limit 0   # 로그를 터미널에서 보기
python -X utf8 -I tools/event_log.py data/tank.db --format csv --out out/log.csv   # 엑셀용 내보내기
```

- 탭: **네트워크** (연결, 왕복 지연, 초당 메시지, 루프 지연, 진행 중인 방, 모드별 대기열, 커스텀 방),
  **DB** (테이블별 줄 수, 최근 판, MMR 순 플레이어, 로그 종류별 수), **로그** (종류, 닉네임, 판, 수준으로 거르기, 실시간).
- **DB 탭은 개발자 모드 전용** (S-062). 개발자 계정으로 로그인한 게임의 홈 화면 **디버깅 보기** 버튼으로 연 창에서만 보인다.
  그 창은 이 PC(127.0.0.1)에 열쇠 달린 주소로 열리고, 자료는 게임이 접속한 호스트(EC2 또는 로컬 서버)에서
  게임 연결(`debug_request`)로 받아 오므로 SSH 터널이 필요 없다. 호스트는 요청마다 DB에서 세션과 `players.role = 'dev'`를 확인한다.
  아래 `main.py host --debug-port`, `main.py debug`, `main.py debug --db`로 연 창에는 네트워크와 로그 탭만 보인다.
- 디버그 창은 기본으로 127.0.0.1에만 열린다. EC2 호스트는 SSH 터널로 본다:
  `ssh -L 7780:127.0.0.1:7780 ec2-user@<IP>` 뒤 `main.py debug`. 보안 그룹에 7780을 열지 않는다.
- 다른 주소로 열려면(`--debug-bind 0.0.0.0`) `--debug-key`(또는 환경 변수 `TANK_DEBUG_KEY`)가 꼭 있어야 하고, 주소 끝에 `?key=열쇠`를 붙여 연다.
- 왕복 지연(TCP)은 Linux 호스트에서만 나온다. Windows 호스트에서는 `-`로 보인다.

## 로그 파일 (오류 분석용)

`main.py`로 실행하면 프로세스마다 UTF-8 텍스트 로그가 `logs/` 폴더에 남는다 (커밋하지 않음).
처리 안 된 예외(메인 스레드, 다른 스레드, asyncio 태스크, 경고)는 모두 traceback까지 적힌다.

| 파일 | 내용 |
| --- | --- |
| `logs/host.txt`, `logs/client.txt`, `logs/debug.txt` | 모든 로그 (2 MB마다 `.1.txt` ~ `.5.txt`로 넘김) |
| `logs/host-errors.txt`, `logs/client-errors.txt` | 경고와 오류만, traceback 포함 (분석은 여기부터) |
| `logs/host-console.txt`, `logs/client-console.txt` | 화면(print, stderr)에 찍힌 그대로 |
| `logs/panda3d.txt` | Panda3D 엔진 메시지 (클라이언트) |

- 호스트의 오류는 DB `event_log`에도 `error` 종류로 남는다 (디버그 창 로그 탭에서 보임).
- DB 이벤트 로그를 텍스트로 꺼내기:

```powershell
python -X utf8 -I tools/event_log.py data/tank.db --format txt --limit 0 --out logs/event_log.txt
python -X utf8 -I tools/event_log.py data/tank.db --errors --format txt --limit 0 --out logs/errors_db.txt
```

- 로그 폴더를 바꾸려면 환경 변수 `TANK_LOG_DIR`. 분석을 맡길 때는 `logs/` 폴더를 통째로 넘긴다.

## DB 구조 그림 (ERD)

마이그레이션(`net/migrations/`)을 실제로 적용해 테이블, 열, 외래 키를 읽고, 테이블마다 열을 한 줄씩 그린 뒤
외래 키 열에서 가리키는 기본 키 열로 선을 잇는 SVG를 만든다 (외부 프로그램 필요 없음).
스키마를 바꾸는 PR에서는 다시 만들어 옵시디언 `명세서/DB ERD.md`와 `DB ERD.svg`를 바꾼다.

```powershell
python -X utf8 -I tools/erd.py --svg out/erd.svg                    # 그림만
python -X utf8 -I tools/erd.py --note "<볼트>/명세서/DB ERD.md"     # 노트와 같은 폴더의 DB ERD.svg까지
```

## 테스트

```powershell
python -X utf8 -I -m pytest
```

## 폴더 구조

| 폴더 | 내용 |
| --- | --- |
| `core/` | 수식, 지형, 궤적, 규칙, 프로토콜. Ursina 없이 동작한다 |
| `net/` | 줄 단위 JSON 전송, 호스트, 클라이언트, SQLite 저장소 |
| `client/` | Ursina 화면과 입력 |
| `session.py` | 화면과 게임 사이의 창구 (로컬 / 원격) |
| `tests/` | pytest |

계약 파일 `core/types.py`, `core/protocol.py`는 모든 모듈이 의존하므로 함부로 바꾸지 않는다.
