# 수식 탱크 대전

포탄의 궤적을 수식 `x(t), y(t), z(t)`로 직접 써서 쏘는 3D 턴제 탱크 대전 (Python, Ursina).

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
python -X utf8 -I main.py                                    # 메인 화면 (로컬, 온라인 매칭, 도감, 설정)
python -X utf8 -I main.py local                              # 같은 PC 2인 대전
python -X utf8 -I main.py host --port 7777 --db data/tank.db --keep # 호스트 서버 (레벨 매칭)
python -X utf8 -I main.py join <호스트 IP> --port 7777 --name A
python -X utf8 -I main.py xp <닉네임> 300 --db data/tank.db   # 관리용: 경험치 더하기
```

## 경험치와 매칭

- 온라인 대전이 끝나면 경험치를 얻는다: 승리 100, 패배 40, 무승부 60 (연결을 끊고 나가면 0).
- 레벨 기준 누적 경험치: 2레벨 150, 3레벨 400, 4레벨 750, 5레벨 1200. 레벨마다 새 함수가 열린다.
- 호스트는 레벨 차이가 1 이하인 사람끼리 먼저 묶고, 20초 기다릴 때마다 허용 차이를 1씩 넓힌다.
  판 레벨은 두 사람 중 낮은 레벨이다. `--level N`을 주면 모든 판을 N으로 고정한다.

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
