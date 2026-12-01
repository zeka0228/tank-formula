"""켤 때 뜨는 업데이트 창 (S-070). test_updater.py의 test_gui_update_prompt가 별도 프로세스로 실행한다.

GitHub 대신 가짜 opener를 끼워 '최신 Release v9.0'이 있다고 치고 실제 Ursina 창에서 흐름을 따라 한다.
1. 메인 화면이 뜬 뒤 업데이트 창이 뜬다
2. 화면이 바뀌어도(scene.clear) 창이 남는다
3. [업데이트] → 받기 → 설치 프로그램 실행(가짜) → 게임 끝내기 호출
4. 받기 실패 → 오류 안내와 [다시 시도] → 성공
5. 새로 켠 게임에서 [나중에] → 창이 사라지고 메뉴로 돌아간다

    python -X utf8 -I tests/gui_update_prompt.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK".
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, updater
    from client import menu_model as mm
    from client.fonts import setup_korean_font

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    orig_save = mm.ClientConfig.save
    mm.ClientConfig.save = lambda self, path=tmp / "client.json": orig_save(self, path)

    setup = "https://example.invalid/TankFormula-Setup.exe"
    body = b"x" * (updater.CHUNK * 3)
    fail = {"n": 1}            # 처음 한 번은 받기 실패

    def opener(url, timeout, accept=""):
        import io

        class R(io.BytesIO):
            headers = {}
        if url == updater.LATEST_URL:
            return R(json.dumps({"tag_name": "v9.0", "name": "v9.0", "html_url": "",
                                 "assets": [{"name": updater.ASSET_NAME, "browser_download_url": setup,
                                             "size": len(body)}]}).encode())
        if fail["n"] > 0:
            fail["n"] -= 1
            raise urllib.error.URLError("연결이 끊겼습니다")
        time.sleep(1.5)      # 받는 중 화면을 찍을 틈
        return R(body)

    real = updater.UpdateChecker
    updater.UpdateChecker = lambda: real(current="1.1", opener=opener, folder=tmp)
    updater.should_check = lambda: True
    launched = []

    app = Ursina(title="업데이트 창 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()

    def step(n=1):
        for _ in range(n):
            app.step()

    def wait_until(cond, limit=10.0):
        end = time.monotonic() + limit
        while time.monotonic() < end and not cond():
            step(1)
            time.sleep(0.01)
        step(3)
        return cond()

    def shot(name):
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    cfg = mm.ClientConfig(nickname="탱크", session="s")
    shell = menu.Shell(cfg)
    quits = []
    shell.quit = lambda: quits.append(1)
    assert wait_until(lambda: shell.update_prompt is not None), shell.updater.state
    p = shell.update_prompt
    p.launch = lambda path: launched.append(path)
    shot("1 업데이트 창")

    # 화면이 바뀌어도 창이 남는다 (eternal)
    shell.show_menu("settings")
    step(3)
    assert shell.update_prompt is p and p.enabled
    assert p.buttons is not None and len(p.buttons.children) == 2

    # 업데이트 → 첫 받기 실패 → 오류 안내
    p.start()
    assert wait_until(lambda: shell.updater.state == "error"), shell.updater.state
    assert "받지 못했습니다" in p.status.text, p.status.text
    assert len(p.buttons.children) == 3 and len([c for c in p.children if c.enabled]) <= 7   # 지난 버튼 줄은 지워짐
    shot("2 받기 실패")
    # 다시 시도 → 받는 중 → 설치 프로그램 실행 → 게임 끝내기
    p.start()
    assert wait_until(lambda: shell.updater.state == "downloading", 2)
    step(2)
    shot("3 받는 중")
    assert wait_until(lambda: quits, 10), shell.updater.state
    assert launched and Path(launched[0]).read_bytes() == body, launched

    # 새로 켠 게임: 나중에 → 창이 사라지고 다시 뜨지 않는다
    p.close()
    shell2 = menu.Shell(cfg)
    assert wait_until(lambda: shell2.update_prompt is not None)
    p2 = shell2.update_prompt
    p2.close()
    step(5)
    from ursina import scene as u_scene
    assert p2 not in u_scene.entities and p2.buttons not in u_scene.entities   # 창이 실제로 지워짐
    assert shell2.updater.state == "dismissed"
    step(5)
    shot("4 나중에 뒤 홈")
    print("OK")
    application.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
