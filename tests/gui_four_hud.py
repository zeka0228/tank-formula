"""4인 개인전, 2대2 팀전 화면 확인 스크립트 (S-038). test_client.py의 test_gui_four_hud가 별도 프로세스로 실행한다.

LocalSession으로 4명 판을 열고, 0번 탱크가 가장 가까운 적을 한 번 맞힌 뒤 상단 HP 카드 4장,
팀 색, 차례 카드, 아군 이름표를 확인한다. 마지막으로 판 종료를 넣어 결과 창 순위표를 확인한다 (S-048).

    python -X utf8 -I tests/gui_four_hud.py ffa|team [스크린숏.png]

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

from core import trajectory  # noqa: E402
from core import obstacles  # noqa: E402

# 정해진 포물선으로 가장 가까운 적을 직격하는 스크립트라 공중 장애물(17)을 끈다 (conftest.no_obstacles와 같음, S-050)
obstacles.layout = lambda seed, level_id: obstacles.EMPTY
from core.protocol import Aim  # noqa: E402

NAMES = ["cat", "dog", "fox", "owl"]


def main() -> int:
    from ursina import Ursina, application

    from client import app as client_app, theme
    from session import LocalSession

    mode = sys.argv[1] if len(sys.argv) > 1 else "ffa"
    teams = (0, 1, 0, 1) if mode == "team" else None
    session = LocalSession(seed=7, level_id=2, names=list(NAMES), teams=teams)
    app = Ursina(title="4인 화면", size=(1600, 900), development_mode=False)
    client_app.setup_korean_font()
    client = client_app.GameClient(session)

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    step(5)
    client.input("space")
    step(5)
    st = session.state
    assert st.phase == "aim", st.phase
    assert len(client.hud.cards) == 4, client.hud.cards

    # 차례인 탱크가 가장 가까운 적을 직격한다 (2초 비행 포물선)
    me = st.tank(st.turn_player)
    enemies = [t for t in st.tanks if t.id != me.id and st.team_of(t.id) != st.team_of(me.id)]
    target = min(enemies, key=lambda t: math.hypot(t.pos[0] - me.pos[0], t.pos[2] - me.pos[2]))
    yaw = math.degrees(math.atan2(target.pos[2] - me.pos[2], target.pos[0] - me.pos[0]))
    session.send(Aim(me.id, yaw))
    m = trajectory.muzzle_position(session.state.tank(me.id))
    dist = math.hypot(target.pos[0] - m[0], target.pos[2] - m[2])
    dy = target.pos[1] + trajectory.TANK_CENTER_Y - m[1]
    client.panel.set_texts({"x": f"{round(dist / 2)}*t", "y": f"{round(dy / 2 + 10)}*t-5*t**2", "z": "0"})
    step(3)
    client.fire()
    end = time.monotonic() + 30
    while (client.flight is not None or session.state.turn_player == me.id) and time.monotonic() < end:
        step(1)
    step(20)

    st = session.state
    assert st.tank(target.id).hp < 100, "직격하지 못했다"
    hud = client.hud
    turn_card = hud.cards[st.turn_player]["root"].body
    assert turn_card.color == theme.TURN_CARD, "차례 카드 바탕이 크림색이 아니다"
    if teams:
        # 같은 팀은 같은 탱크 색, 아군 이름표는 민트 막대
        assert hud.cards[0]["hp"].color == hud.cards[2]["hp"].color != hud.cards[1]["hp"].color
        assert "A · cat" in hud.cards[0]["name"].text and "B · dog" in hud.cards[1]["name"].text
        ctl = st.tank(client.control_id(st))
        mate = next(t for t in st.tanks if t.id != ctl.id and st.team_of(t.id) == st.team_of(ctl.id))
        assert client.tank_views[mate.id]._label_text.text.startswith("아군 ")
    else:
        assert len({str(c["hp"].color) for c in hud.cards.values()}) == 4, "개인전 탱크 색이 겹친다"

    if len(sys.argv) > 2:
        from panda3d.core import Filename
        application.base.win.saveScreenshot(Filename.from_os_specific(sys.argv[2]))

    # 결과 창 순위표 (S-048): 위 직격 한 발이 발사 1, 명중 1, 준 피해로 잡히고, 4줄이 순위 순서로 나온다.
    # 판을 끝까지 하면 오래 걸려서, 호스트가 보낼 MatchOver를 직접 넣는다 (맞은 쪽이 꼴찌, 쏜 쪽이 1등)
    from core.protocol import MatchOver
    shooter, victim = me.id, target.id
    if teams:
        places = tuple(1 if st.team_of(i) == st.team_of(shooter) else 2 for i in range(4))
    else:
        places = tuple(1 if i == shooter else (4 if i == victim else 2) for i in range(4))
    client.on_exit = lambda: None
    client.on_event(MatchOver(shooter, st.team_of(shooter), places))
    client._show_result()
    step(5)
    rows = client.rank_rows()
    assert len(rows) == 4 and len(client.result.table) == 5, (rows, len(client.result.table))
    assert [r.place for r in rows] == sorted(places), rows
    top = next(r for r in rows if r.id == shooter)
    assert top.shots == 1 and top.hits == 1 and top.damage == 100 - st.tank(victim).hp, top
    assert all(r.shots == 0 for r in rows if r.id != shooter)
    first = client.result.table[1]
    assert first[0].text.endswith("1등") and NAMES[rows[0].id] in first[1].text, [t.text for t in first]
    if teams:
        assert first[0].text == "1등" and first[1].text.startswith("A팀 · "), first[1].text
    if len(sys.argv) > 2:
        application.base.win.saveScreenshot(Filename.from_os_specific(sys.argv[2].replace(".png", "_결과.png")))
    print("OK")
    application.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
