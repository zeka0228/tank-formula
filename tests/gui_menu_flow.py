"""메인 화면 흐름 스크립트 (S-028). test_menu.py의 test_gui_menu_flow가 별도 프로세스로 실행한다.

메인 화면 → 각 패널 열기 → 로컬 대전 레벨 2 시작 → 한 판 완주 → 결과 창 → 메인 화면으로
→ 다시 로컬 대전 → Esc 나가기 → 메인 화면. 한 창 안에서 화면을 두 번 오가도 오류가 없는지 본다.
온라인은 같은 프로세스에 호스트를 띄워 매칭 화면 → 게임 화면 전환까지 본다.

    python -X utf8 -I tests/gui_menu_flow.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import asyncio
import math
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import trajectory  # noqa: E402
from core.protocol import Aim  # noqa: E402

TIME_LIMIT = 120.0


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application, camera

    from client import menu, menu_model as mm
    from client.app import GameClient
    from client.fonts import setup_korean_font

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    # 설정 파일을 임시 폴더로 돌린다 (진짜 data/client.json을 건드리지 않게)
    mm.CONFIG_PATH = cfg_path
    orig_save, orig_load = mm.ClientConfig.save, mm.ClientConfig.load
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)
    cfg = mm.ClientConfig(nickname="alpha", xp=200)

    app = Ursina(title="메뉴 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg)
    shell.local_seed = 42      # gui_local_match.py와 같은 지형 (직격 식이 언덕에 막히지 않음)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    def shot(name: str) -> None:
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    step(10)
    m = shell.view
    assert isinstance(m, menu.MainMenu), type(m)
    assert m.level_text.text == "Lv 2 포물선", m.level_text.text
    shot("01_menu_help")
    for page in ("local", "online", "dex", "settings"):
        m.open(page)
        step(3)
        shot(f"02_menu_{page}")
    # 설정: 음량 한 칸 내리기 → 파일에 저장
    m._step("bgm", -1)
    assert orig_load(cfg_path).bgm_volume == 0.9

    # 로컬 대전 (레벨 2) 한 판
    m.open("local")
    step(2)
    assert sorted(m.level_buttons) == [1, 2, 3, 4, 5]
    assert m.level_buttons[3].disabled and not m.level_buttons[2].disabled
    m._pick_local(2)
    m._start_local()
    step(3)
    client = shell.view
    assert isinstance(client, GameClient), type(client)
    session = shell.session
    client.input("space")
    step(5)
    end = time.monotonic() + TIME_LIMIT
    while session.state.phase != "over" and time.monotonic() < end:
        st = session.state
        if st.phase == "aim" and client.flight is None:
            me, other = st.tank(st.turn_player), st.tank(1 - st.turn_player)
            if me.id == 0:
                yaw = math.degrees(math.atan2(other.pos[2] - me.pos[2], other.pos[0] - me.pos[0]))
                session.send(Aim(0, yaw))
                mz = trajectory.muzzle_position(session.state.tank(0))
                dist = math.hypot(other.pos[0] - mz[0], other.pos[2] - mz[2])
                dy = other.pos[1] + trajectory.TANK_CENTER_Y - mz[1]
                texts = {"x": f"{round(dist / 2)}*t", "y": f"{round(dy / 2 + 10)}*t-5*t**2", "z": "0"}
            else:
                texts = {"x": "0", "y": "10*t", "z": "0"}
            client.panel.set_texts(texts)
            step(3)
            client.fire()
        step(1)
    step(60)
    assert session.state.phase == "over", session.state.phase
    assert client.result is not None, "결과 창이 안 떴다"
    shot("03_local_result")
    client.input("enter")          # 메인 화면으로
    step(5)
    assert isinstance(shell.view, menu.MainMenu), type(shell.view)

    # 다시 로컬 → Esc → 나가기
    shell.view._practice(1)
    step(5)
    client = shell.view
    assert isinstance(client, GameClient)
    client.input("escape")
    step(2)
    assert client.confirm is not None
    shot("04_exit_confirm")
    client.exit_to_menu()
    step(5)
    assert isinstance(shell.view, menu.MainMenu)

    # 온라인: 같은 프로세스에 호스트(DB 포함)를 띄우고, 두 번째 사람은 RemoteSession으로 직접 접속
    from net.db import Store
    from net.host import Host
    from session import RemoteSession

    store = Store(str(tmp / "tank.db"))
    store.upsert_player("alpha", "x")
    store.grant_xp("alpha", 200)
    loop = asyncio.new_event_loop()
    holder = {}
    ready = threading.Event()

    def run_host():
        asyncio.set_event_loop(loop)

        async def go():
            h = Host(port=0, bind="127.0.0.1", store=store, keep=True)
            await h.start()
            holder["host"] = h
            ready.set()
            await h.done.wait()
            await h.stop()
            await asyncio.sleep(0.2)   # 연결 쓰기 태스크가 정리될 시간
        loop.run_until_complete(go())

    host_thread = threading.Thread(target=run_host, daemon=True)
    host_thread.start()
    ready.wait(5)
    port = holder["host"].port
    m = shell.view
    m.open("online")
    step(2)
    m.host_field.text = f"127.0.0.1:{port}"
    m.start_online()
    end = time.monotonic() + 10
    while time.monotonic() < end and (m.online_session is None or m.online_session.queue_status is None):
        step(1)
    step(5)
    shot("05_online_waiting")
    assert "대기 1명" in m.online_queue.text, m.online_queue.text
    other = RemoteSession("127.0.0.1", port, "bravo")
    assert other.connect()
    end = time.monotonic() + 10
    while time.monotonic() < end and not isinstance(shell.view, GameClient):
        other.tick(time.monotonic())
        step(1)
    assert isinstance(shell.view, GameClient), "게임 화면으로 안 넘어감"
    step(20)
    client = shell.view
    assert client._turn_end is not None, "매칭 화면에서 받은 turn을 다시 처리하지 않음"
    assert session_level(client) == 1, session_level(client)   # alpha Lv2, bravo Lv1 → 판 레벨은 낮은 쪽
    shot("06_online_game")
    other.close()
    loop.call_soon_threadsafe(holder["host"].done.set)
    host_thread.join(5)
    store.close()
    print("OK", flush=True)
    return 0


def session_level(client) -> int:
    return client.session.state.level_id


if __name__ == "__main__":
    sys.exit(main())
