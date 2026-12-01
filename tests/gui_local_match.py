"""화면 있는 로컬 대전 한 판 완주 스크립트 (통합, 에이전트 C).

test_local_match.py가 별도 프로세스로 실행한다 (Ursina 앱은 한 프로세스에 하나만 만들 수 있어서).
키보드 대신 GameClient의 입력 함수를 직접 불러서 main.py local과 같은 경로로 한 판을 끝까지 진행한다.

    python -X utf8 -I tests/gui_local_match.py [스크린숏.png]

성공하면 마지막 줄에 "OK winner=<id>"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as entry  # noqa: E402
from core import trajectory  # noqa: E402
from core import obstacles  # noqa: E402

# 정해진 포물선으로 한 판을 끝까지 치는 스크립트라 공중 장애물(17)을 끈다 (conftest.no_obstacles와 같음, S-050)
obstacles.layout = lambda seed, level_id: obstacles.EMPTY
from core.protocol import Aim  # noqa: E402

TIME_LIMIT = 120.0   # 이 시간 안에 판이 안 끝나면 실패


def main() -> int:
    from ursina import Ursina, application
    from client import app as client_app

    session = entry.make_local_session(42, 2)
    events = []
    session.on_event(events.append)
    app = Ursina(title="통합 테스트", size=(1280, 720), development_mode=False)
    client_app.setup_korean_font()
    client = client_app.GameClient(session)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    step(5)
    client.input("space")    # 로비: Space로 시작
    step(5)
    if session.state.phase != "aim":
        print(f"FAIL 시작 안 됨: {session.state.phase}")
        return 1

    shots = 0
    end = time.monotonic() + TIME_LIMIT
    while session.state.phase != "over" and time.monotonic() < end:
        st = session.state
        if st.phase == "aim" and client.flight is None:
            me = st.tank(st.turn_player)
            other = st.tank(1 - st.turn_player)
            if me.id == 0:
                yaw = math.degrees(math.atan2(other.pos[2] - me.pos[2], other.pos[0] - me.pos[0]))
                session.send(Aim(0, yaw))
                m = trajectory.muzzle_position(session.state.tank(0))
                dist = math.hypot(other.pos[0] - m[0], other.pos[2] - m[2])
                dy = other.pos[1] + trajectory.TANK_CENTER_Y - m[1]
                # t = 2에 B 충돌 구 중심에 닿는 포물선 (계수는 정수로 반올림)
                texts = {"x": f"{round(dist / 2)}*t", "y": f"{round(dy / 2 + 10)}*t-5*t**2", "z": "0"}
            else:
                texts = {"x": "0", "y": "10*t", "z": "0"}
            client.panel.set_texts(texts)
            step(3)
            client.fire()
            shots += 1
        step(1)
    step(30)

    if len(sys.argv) > 1:
        from panda3d.core import Filename
        application.base.win.saveScreenshot(Filename.from_os_specific(sys.argv[1]))

    types = [e.type for e in events if e.type != "tank_state"]
    print("events", types)
    print("hp", [t.hp for t in session.state.tanks], "shots", shots, "message", client.message)
    if session.state.phase != "over" or client.message is None:
        print(f"FAIL 판이 끝나지 않음: {session.state.phase}")
        return 1
    print(f"OK winner={session.state.winner}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
