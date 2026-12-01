"""슬라이더 연습장 화면 확인 스크립트 (S-047). test_lab.py의 test_gui_lab이 별도 프로세스로 실행한다.

도감 → 레벨마다 "슬라이더" → 연습장을 열고, 슬라이더를 실제 마우스처럼 끌어 값과 궤적이 바뀌는지,
-/+ 버튼, 과녁 거리, 겹쳐 보기 스위치, 잠긴 레벨, Esc로 도감에 돌아가기를 확인한다.

    python -X utf8 -I tests/gui_lab.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application, mouse

    from client import lab_model as lm, menu, menu_model as mm
    from client.fonts import setup_korean_font

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    mm.CONFIG_PATH = cfg_path
    orig_save = mm.ClientConfig.save
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)

    # 레벨 3 (400 XP): 레벨 4, 5는 잠겨 있어야 한다
    cfg = mm.ClientConfig(nickname="alpha", session="s", xp=400)
    app = Ursina(title="연습장 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg)
    shell.dev = False
    shell.refresh_history = lambda *a, **k: None    # 호스트 없이 (기록 요청을 보내지 않음)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    def shot(name: str) -> None:
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    step(10)
    m = shell.view
    assert cfg.level == 3, cfg.level
    m.open("dex")
    step(3)
    shot("01_도감")

    # 1. 레벨 2 연습장: 처음 값 그대로 그래프가 그려진다
    m.open_lab(2)
    step(5)
    lab = m.lab
    assert m.page == "lab" and lab is not None and lab.lab.level == 2
    assert not lab.dirty and len(lab.shots) == 3, (lab.dirty, len(lab.shots))   # 지금 + 0.5배 + 2배
    first = lab.shots[0]
    assert first.ok and first.points, first
    shot("02_레벨2")

    # 2. 슬라이더 b를 실제 마우스로 끈다: 손잡이를 잡고 막대 오른쪽 끝 너머까지
    s = lab.sliders["b"]
    mouse.position = (s.knob.x, s.knob.y, 0)
    step(2)
    assert mouse.hovered_entity is s.hit, mouse.hovered_entity
    mouse.left = True
    for k in range(1, 6):
        mouse.position = (s.knob.x + k * 0.1, s.knob.y, 0)
        step(2)
    mouse.left = False
    step(5)
    assert s.value == s.param.hi, s.value
    assert lab.values["b"] == s.param.hi and lab.focus == "b"
    far = lab.shots[0]
    assert far.land[0] > first.land[0], (far.land, first.land)     # 더 높이 쏘면 더 멀리 간다
    assert "30" in lab.formula_text.text, lab.formula_text.text
    shot("03_b끝까지")

    # 3. -/+ 버튼과 과녁 거리, 겹쳐 보기 끄기
    s.nudge(-1)
    step(5)
    assert s.value == s.param.hi - s.param.step
    t0 = lab.target
    lab._move_target(+1)
    step(5)
    assert lab.target == t0 + lm.TARGET_STEP
    lab._toggle_overlay()
    step(5)
    assert not lab.overlay and len(lab.shots) == 1
    lab._toggle_overlay()
    step(5)
    assert len(lab.shots) == 3

    # 4. 레벨마다 처음 값이 쏠 수 있는 식이고, 레벨 1·3은 처음 값으로 과녁을 맞힌다
    for lv in (1, 3):
        m.open_lab(lv)
        step(5)
        assert m.lab.lab.level == lv and m.lab.shots[0].ok, m.lab.shots[0]
        assert m.lab.shots[0].hit, lm.result_line(m.lab.shots[0], m.lab.target)
        shot(f"04_레벨{lv}")

    # 5. 잠긴 레벨(4)은 열지 않고 레벨 1로 연다
    m.open_lab(4)
    step(5)
    assert m.lab.lab.level == 1

    # 6. 개발자 모드면 잠긴 레벨도 열린다 (3D 궤적과 구간 함수 그림 확인)
    shell.dev = True
    for lv in (4, 5):
        m.open_lab(lv)
        step(5)
        assert m.lab.lab.level == lv and m.lab.shots[0].ok
        shot(f"05_레벨{lv}")
    assert any(abs(p[2]) > 1 for p in m.lab.shots[0].points) is False   # 레벨 5 식에는 z가 없다
    m.open_lab(4)
    step(5)
    assert any(abs(p[2]) > 1 for p in m.lab.shots[0].points)            # 레벨 4는 옆으로 휜다

    # 7. Esc는 도감으로
    m.input("escape")
    step(3)
    assert m.page == "dex" and m.lab is None, m.page
    print("OK")
    application.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
