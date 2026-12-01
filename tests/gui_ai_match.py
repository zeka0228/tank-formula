"""AI 대전 화면 흐름 스크립트 (18 AI 대전). test_ai.py의 test_gui_ai_match가 별도 프로세스로 실행한다.

레벨 2 계정(150 XP)으로 홈 → AI 대전 화면 (레벨 3~5 잠김, 잠긴 레벨을 눌러도 안 바뀜) → 난이도 어려움
→ 게임 화면에서 사람은 직격 식을 쏘고, AI는 스스로 움직이고 쏜다 → 결과 창 → 홈.
서버(호스트)는 띄우지 않는다. AI 대전은 네트워크 없이 돈다.

    python -X utf8 -I tests/gui_ai_match.py [스크린숏 폴더]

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

from core import obstacles  # noqa: E402

# 사람 쪽은 정해진 포물선으로 쏘므로 공중 장애물(17)을 끈다 (gui_menu_flow.py와 같음)
obstacles.layout = lambda seed, level_id: obstacles.EMPTY
from core.protocol import Aim, ShotFired, Turret  # noqa: E402

TIME_LIMIT = 150.0


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, menu_model as mm
    from client.app import GameClient
    from client.fonts import setup_korean_font
    from session import AiSession
    sys.path.insert(0, str(ROOT / "tests"))
    from gui_menu_flow import aim_yaw, hit_texts

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    mm.CONFIG_PATH = cfg_path
    orig_save, orig_load = mm.ClientConfig.save, mm.ClientConfig.load
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)
    from client import formula_book as fb
    fb.HISTORY_PATH = tmp / "shot_history.json"
    fb.SLOTS_PATH = tmp / "quick_slots.json"

    cfg = mm.ClientConfig(nickname="", xp=150)       # 레벨 2 (레벨 3~5 잠김)
    app = Ursina(title="AI 대전 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg)
    shell.dev = False
    shell.local_seed = 42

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
    shot("01_home")

    # AI 대전 화면: 레벨 1, 2만 열림
    m.open("ai")
    step(3)
    assert m.page == "ai"
    assert sorted(m.ai_level_buttons) == [1, 2, 3, 4, 5]
    assert m.ai_level_buttons[3].disabled and not m.ai_level_buttons[2].disabled
    m._pick_ai(2)
    m._pick_ai(4)               # 잠긴 레벨: 눌려도 바뀌지 않는다
    assert m.ai_choice == 2
    m._pick_ai_difficulty("hard")
    step(2)
    assert "어려움" in m.ai_diff_desc.text
    # 궤적 미리보기 고르기 (S-063): Lv2여도 "없음"을 고를 수 있다
    assert sorted(m.ai_preview_buttons) == sorted(mm.PREVIEW_CHOICES)
    assert "Lv2" in m.ai_preview_desc.text          # "레벨대로" 설명
    m._pick_ai_preview("none")
    assert m.ai_preview == "none" and "전혀" in m.ai_preview_desc.text
    shot("02_ai_page")
    m.ai_choice = 4             # 어떤 경로로 잠긴 레벨이 남아 있어도 (B-018) 열린 레벨로 시작한다
    m._start_ai()
    step(3)
    assert orig_load(cfg_path).ai_difficulty == "hard" and orig_load(cfg_path).ai_level == 2
    assert orig_load(cfg_path).ai_preview == "none"

    client = shell.view
    session = shell.session
    assert isinstance(client, GameClient) and isinstance(session, AiSession)
    assert client.my_id == AiSession.HUMAN_ID and client.vs_ai
    assert session.level_id == 2 and session.difficulty == "hard"
    from client.input_panel import preview_mode
    assert client.preview_choice == "none" and preview_mode(client.level_id, client.preview_choice)[0] == "none"
    client.input("space")
    step(5)

    bot_shots = 0
    turret_moves = 0
    saw_bot_turn = False
    session.on_event(lambda ev: None)
    seen = []
    session.on_event(seen.append)
    end = time.monotonic() + TIME_LIMIT
    while session.state.phase != "over" and time.monotonic() < end:
        st = session.state
        if st.phase == "aim" and client.flight is None and st.turn_player == AiSession.HUMAN_ID:
            session.send(Aim(0, aim_yaw(st, 0)))
            client.panel.set_texts(hit_texts(session.state, 0))
            step(3)
            client.fire()
        if st.phase == "aim" and st.turn_player == AiSession.BOT_ID and not saw_bot_turn:
            saw_bot_turn = True
            shot("03_bot_thinking")
        n = sum(1 for e in seen if isinstance(e, ShotFired) and e.shooter == AiSession.BOT_ID)
        turret_moves = max(turret_moves, sum(1 for e in seen if type(e).__name__ == "TankStateUpdate"))
        if n > bot_shots:
            bot_shots = n
            if n == 1:
                step(20)
                shot("04_bot_shell")
        step(1)
    step(60)
    assert session.state.phase == "over", session.state.phase
    assert bot_shots >= 1, "AI가 한 발도 쏘지 않았다"
    assert client.result is not None, "결과 창이 안 떴다"
    shot("05_result")
    texts = " ".join(t.text for t in client.result.texts) if hasattr(client.result, "texts") else ""
    client.input("enter")
    step(5)
    assert isinstance(shell.view, menu.MainMenu), type(shell.view)
    print(f"AI 발사 {bot_shots}, 승자 {session.state.winner}, {texts}")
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
