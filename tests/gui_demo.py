"""시연 게임 화면 흐름 스크립트 (S-078). test_demo.py의 test_gui_demo가 별도 프로세스로 실행한다.

개발자 계정 홈 화면 → '시연 게임' 버튼(디버깅 보기 위) → 게임 화면에서 라운드마다
대본 이동이 끝나면 회색 예시 식이 뜨는지 보고, Tab(포커스 없이) 한 번으로 세 칸이 다 채워지는지,
Enter로 쏘면 상대에 명중하는지 확인한다. 라운드 4에는 R로 수리한다. 다섯 번째 발에 이기고 결과 창 → 홈.

    python -X utf8 -I tests/gui_demo.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.protocol import ShotFired  # noqa: E402

TIME_LIMIT = 240.0


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, menu_model as mm
    from client.app import GameClient
    from client.fonts import setup_korean_font
    from core import demo
    from session import DemoSession

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    mm.CONFIG_PATH = cfg_path
    orig_save = mm.ClientConfig.save
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)
    from client import formula_book as fb
    fb.HISTORY_PATH = tmp / "shot_history.json"
    fb.SLOTS_PATH = tmp / "quick_slots.json"

    cfg = mm.ClientConfig(nickname="", xp=1200)
    app = Ursina(title="시연 게임 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg)
    shell.dev = True                  # 개발자 계정 (호스트가 history에 dev=True를 준 것과 같음)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    def shot(name: str) -> None:
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    step(5)
    m = shell.view
    assert isinstance(m, menu.MainMenu)
    m.open("home")
    step(3)
    shot("01_home_dev")
    m.start_demo()
    step(3)

    client = shell.view
    session = shell.session
    assert isinstance(client, GameClient) and isinstance(session, DemoSession) and client.demo
    assert client.preview_choice == "full"
    seen = []
    session.on_event(seen.append)
    client.input("space")
    step(5)

    fired_rounds = 0
    end = time.monotonic() + TIME_LIMIT
    while session.state.phase != "over" and time.monotonic() < end:
        st = session.state
        if (st.phase == "aim" and st.turn_player == demo.HUMAN_ID and client.flight is None
                and session.demo_hint() is not None and client._demo_turn == st.turn_no):
            k = session.demo_round()
            step(3)
            panel = client.panel
            assert all(f.text == "" for f in panel.fields.values()), "지난 식이 남아 있음"
            assert panel.placeholders["x"].text.endswith(demo.SCRIPT.me[k - 1].shot.x), panel.placeholders["x"].text
            if k == 1:
                shot("02_round1_hint")
            if k == demo.REPAIR_ROUND:
                assert "barrel" in client.turn_effects
                shot("04_round4_barrel_broken")
                client.input("r")
                step(5)
                assert not client.turn_effects, client.turn_effects
            client.input("tab")              # 포커스 없이 Tab 한 번 → 세 칸 모두
            step(2)
            want = demo.hint_texts(demo.SCRIPT.me[k - 1])
            got = {c: panel.fields[c].text for c in "xyz"}
            assert got == want, (got, want)
            step(20)                         # 검사(디바운스)와 미리보기
            if k in (3, 4, 5):
                shot(f"0{k + 2}_round{k}_filled")
            n = sum(1 for e in seen if isinstance(e, ShotFired))
            client.input("enter")
            step(2)
            mine = [e for e in seen if isinstance(e, ShotFired)][n:]
            assert mine and mine[0].shooter == demo.HUMAN_ID, f"라운드 {k} 발사 안 됨"
            assert mine[0].impact.tank_id == demo.BOT_ID, (k, mine[0].impact)
            fired_rounds += 1
            if k == 2:
                step(40)
                shot("03_round2_flight")
        step(1)
    step(90)
    assert session.state.phase == "over" and session.state.winner == demo.HUMAN_ID, session.state.phase
    assert fired_rounds == demo.ROUNDS, fired_rounds
    assert client.result is not None, "결과 창이 안 떴다"
    shot("08_result")
    client.input("enter")
    step(5)
    assert isinstance(shell.view, menu.MainMenu), type(shell.view)
    print(f"발사 {fired_rounds}, 승자 {session.state.winner}")
    print("OK")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    import os
    os._exit(code)
