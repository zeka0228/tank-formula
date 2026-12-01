"""긴 글자가 칸 밖으로 넘치지 않는지 확인하는 화면 스크립트 (B-021). test_textfit.py가 별도 프로세스로 실행한다.

가장 긴 닉네임(16자)으로 로그인한 메인 화면에서
- 오른쪽 위 칩: 닉네임 오른쪽 끝이 레벨 이름보다 왼쪽, 모든 글이 칩 안
- 홈 내 정보 카드와 프로필 카드의 닉네임이 카드 안
- 퀵슬롯 등록: 80자 식이 입력칸 밖으로 그려지지 않고(scissor), 끝으로 가면 커서가 칸 안에 보이고,
  오류 글이 비용 칸 안
을 확인한다. 퀵슬롯 파일은 임시 폴더에 쓴다.

    python -X utf8 -I tests/gui_long_text.py [스크린숏 접두사]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LONG_NICK = "W" * 16
LONG_FORMULA = "20*t+15*t-5*t**2+3*sin(2*t)+4*cos(3*t)+abs(t-2)*7+sqrt(t+1)*9-2*t**3+1"


def main() -> int:
    from client import formula_book as fb
    tmp = Path(tempfile.mkdtemp())
    fb.SLOTS_PATH = tmp / "quick_slots.json"
    qs = fb.QuickSlots(fb.SLOTS_PATH)
    qs.set(0, {"x": LONG_FORMULA, "y": LONG_FORMULA, "z": LONG_FORMULA})
    qs.set(1, {"x": "20*t", "y": "15*t - 5*t**2 + zzz(t) + qqq(t)", "z": "0"})
    qs.save()

    from panda3d.core import Filename, ScissorEffect
    from ursina import Ursina, application, camera

    from client import menu, menu_model as mm, textfit
    from client.fonts import setup_korean_font

    app = Ursina(title="긴 글자", size=(1600, 900), development_mode=False)
    setup_korean_font()
    cfg = mm.ClientConfig(nickname=LONG_NICK, session="s", xp=1300)
    cfg.save = lambda *a, **k: None          # 이 PC의 설정 파일을 건드리지 않는다
    shell = menu.Shell(cfg)
    PX = menu.PX
    shot = sys.argv[1] if len(sys.argv) > 1 else ""

    def step(n: int = 3) -> None:
        for _ in range(n):
            app.step()

    def left_right(t) -> tuple[float, float]:
        """왼쪽 맞춤 Text의 화면 왼쪽/오른쪽 끝 (UI 좌표)."""
        x = t.get_position(relative_to=camera.ui).x
        w = textfit.ui_width(t)
        ox = t.origin[0]
        return x - (ox + 0.5) * w, x + (0.5 - ox) * w

    step(5)
    view = shell.view
    W = menu.screen_w_px()
    chip_left, chip_right = menu.ux(W - 48 - view.CHIP_W), menu.ux(W - 48)
    nl, nr = left_right(view.chip_name)
    ll, lr = left_right(view.chip_level)
    xl, xr = left_right(view.chip_xp)
    assert view.chip_name.text.endswith(textfit.ELLIPSIS), view.chip_name.text
    assert nr < ll, ("칩 닉네임이 레벨 이름과 겹친다", nr, ll)
    assert chip_left < nl and max(nr, lr, xr) < chip_right, "칩 글이 칩 밖으로 나간다"
    if shot:
        application.base.win.saveScreenshot(Filename.from_os_specific(shot + "_home.png"))

    view.open("profile", sound=False)
    step()
    if shot:
        application.base.win.saveScreenshot(Filename.from_os_specific(shot + "_profile.png"))

    view.open("slots", sound=False)
    step()
    f = view.slot_fields[0]["x"]
    assert f.text == LONG_FORMULA
    assert f.text_field.node().getEffect(ScissorEffect.getClassType()) is not None, "입력칸 글자를 잘라 내지 않는다"
    # 오류 글은 비용 칸(SLOT_CHECK_W) 안
    for lab in view.slot_checks:
        l, r = left_right(lab)
        assert r - l <= (view.SLOT_CHECK_W - 12) * PX + 1e-6, (lab.text, r - l)
    # 끝으로 가면 글을 밀어 커서가 칸 안에 보인다. 칸을 나가면 처음으로 돌아온다
    f.active = True
    f.text_field.cursor.x = len(f.text)
    step()
    cx = f.text_field.cursor.get_position(relative_to=f).x
    assert -0.5 <= cx <= 0.5 and f.text_field.scroll_parent.x < 0, ("커서가 칸 밖", cx)
    if shot:
        application.base.win.saveScreenshot(Filename.from_os_specific(shot + "_slots.png"))
    f.active = False
    step()
    assert f.text_field.scroll_parent.x == 0
    print("OK")
    application.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
