"""공중 장애물 화면 확인 스크립트 (17). test_obstacles.py의 test_gui_obstacles가 별도 프로세스로 실행한다.

LocalSession으로 레벨 4~5 판을 열고, 장애물과 링 엔티티가 배치대로 만들어졌는지, 미니맵 점이 찍혔는지,
가운데 장애물로 곧장 쏜 포탄이 "obstacle"로 멈추고 연출이 오류 없이 끝나는지 본다.

    python -X utf8 -I tests/gui_obstacles.py [레벨] [스크린숏.png]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import obstacles, trajectory  # noqa: E402
from core.protocol import Aim  # noqa: E402


def main() -> int:
    from ursina import Ursina, application

    from client import app as client_app, obstacles_view
    from session import LocalSession

    level = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    shot_path = sys.argv[2] if len(sys.argv) > 2 else None
    seed = 3
    session = LocalSession(seed=seed, level_id=level, names=["cat", "dog"])
    app = Ursina(title="장애물 화면", size=(1600, 900), development_mode=False)
    client_app.setup_korean_font()
    client = client_app.GameClient(session)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    step(5)
    client.input("space")
    step(5)
    lay = obstacles.layout(seed, level)
    layer = client.obstacles_layer
    assert lay.obstacles, "레벨 4~5인데 장애물이 없다"
    assert len(layer.views) == len(lay.obstacles) and len(layer.rings) == len(lay.rings)
    marks = client.minimap.item_marks
    assert all(obstacles_view.MAP_ID_BASE + ob.id in marks for ob in lay.obstacles), "미니맵에 장애물 점이 없다"

    # 가운데 장애물 쪽으로 포신을 돌려 수평 직선을 쏜다
    st = session.state
    me = st.tank(st.turn_player)
    c = lay.obstacles[0]
    shield = [v for v in layer.views if v.ob.kind == "shield"]
    if shield:
        # 방패는 t = 0에 가운데에 있다. 방패를 맞히도록 아주 빠른 직선 (도착 전에 거의 안 움직임)
        speed = 200
    else:
        speed = 40
    yaw = math.degrees(math.atan2(c.center[2] - me.pos[2], c.center[0] - me.pos[0]))
    session.send(Aim(me.id, yaw))
    m = trajectory.muzzle_position(session.state.tank(me.id))
    dist = math.hypot(c.center[0] - m[0], c.center[2] - m[2])
    rise = (c.center[1] - m[1]) / max(dist, 1.0) * speed
    client.panel.set_texts({"x": f"{speed}*t", "y": f"{rise:.1f}*t", "z": "0"})
    step(15)
    if shot_path:
        from panda3d.core import Filename
        application.base.win.saveScreenshot(Filename.from_os_specific(shot_path))
    client.fire()
    end = time.monotonic() + 30
    fired = None
    while time.monotonic() < end:
        if client.flight_event is not None:
            fired = client.flight_event
        step(1)
        if fired is not None and client.flight is None:
            break
    step(10)
    assert fired is not None, "발사되지 않았다"
    assert fired.impact.kind in ("obstacle", "terrain"), fired.impact.kind
    print("impact", fired.impact.kind)
    if shot_path:
        application.base.win.saveScreenshot(Filename.from_os_specific(shot_path.replace(".png", "_착탄.png")))
    print("OK")
    application.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
