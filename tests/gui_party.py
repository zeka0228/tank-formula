"""머리 줄 파티 표시와 대전 중 초대 스크립트 (S-074, S-075). test_social.py의 test_gui_party가 별도 프로세스로 실행한다.

ann(이 창)이 로그인한 상태로 시작하고, bob(친구)은 친구 연결(SocialClient)로 직접 붙는다.
1) AI 대전 중 bob의 파티 초대 → 위쪽 알림 → 수락 → 나가기 확인 창 → 취소(대전 계속) → 다시 수락 → 확인
   → 메인 화면(매칭)으로 나와 파티가 되고, 내 닉네임 밑에 bob
2) 머리 줄: bob 동그라미가 생기고 '친구' 버튼이 왼쪽으로 밀림, 파티장(ann) 칩에 왕관
3) bob 동그라미 우클릭 → 메뉴(위임, 내보내기, 나가기) → 파티장 위임 → 왕관이 bob 쪽으로
4) 파티를 다시 ann이 파티장으로 만든 뒤 내보내기 → 파티가 풀리고 '친구' 버튼이 제자리로

    python -X utf8 -I tests/gui_party.py [스크린숏 폴더]

성공하면 마지막 줄에 "OK"를 출력하고 종료 코드 0.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import obstacles  # noqa: E402

obstacles.layout = lambda seed, level_id: obstacles.EMPTY


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, menu_model as mm
    from client.app import GameClient
    from client.fonts import setup_korean_font
    from core.protocol import FriendReply, InviteReceived, InviteReply, InviteSend
    from net.db import Store
    from net.host import Host
    from net.social_client import SocialClient
    from session import RemoteSession

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    mm.CONFIG_PATH = cfg_path
    orig_save = mm.ClientConfig.save
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)
    from client import formula_book as fb
    fb.HISTORY_PATH = tmp / "shot_history.json"
    fb.SLOTS_PATH = tmp / "quick_slots.json"

    store = Store(str(tmp / "tank.db"))
    sess = {n: store.signup(n, "pass1234") for n in ("ann", "bob")}
    store.friend_request("ann", "bob")
    store.friend_reply("bob", "ann", True)
    store.update_profile("bob", sess["bob"], "bob", "2대2 같이 해요", 2)
    store.set_xp("bob", 420)
    store.flush()
    loop = asyncio.new_event_loop()
    holder = {}
    ready = threading.Event()

    def run_host():
        asyncio.set_event_loop(loop)

        async def go():
            h = Host(port=0, bind="127.0.0.1", store=store, keep=True, debug_port=None)
            await h.start()
            holder["host"] = h
            ready.set()
            await h.done.wait()
            await h.stop()
            await asyncio.sleep(0.2)
        loop.run_until_complete(go())

    threading.Thread(target=run_host, daemon=True).start()
    ready.wait(5)
    port = holder["host"].port

    cfg = mm.ClientConfig(nickname="ann", session=sess["ann"], xp=0, host="127.0.0.1", port=port)
    app = Ursina(title="파티 테스트", size=(1600, 900), development_mode=False)
    setup_korean_font()
    shell = menu.Shell(cfg)
    bob = SocialClient("127.0.0.1", port, "bob", sess["bob"]).start()
    bob_got: list = []
    others: list = []

    def step(n: int = 1) -> None:
        for _ in range(n):
            app.step()

    def shot(name: str) -> None:
        if shots_dir is not None:
            shots_dir.mkdir(parents=True, exist_ok=True)
            application.base.win.saveScreenshot(Filename.from_os_specific(str(shots_dir / f"{name}.png")))

    def wait_until(cond, limit: float = 10.0, what: str = "") -> None:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            bob_got.extend(bob.poll())
            for s in others:
                s.tick(time.monotonic())
            if cond():
                step(3)
                return
            step(1)
            time.sleep(0.01)
        raise AssertionError(f"시간 초과: {what}")

    def bob_last(kind):
        return next((x for x in reversed(bob_got) if isinstance(x, InviteReceived) and x.kind == kind), None)

    st = shell.social_state
    m = shell.view
    wait_until(lambda: st.connected and bob.connected, what="친구 연결")
    from client.party_view import party_menu_items
    from core.protocol import InviteSend, PartyInfo, PartyKick, PartyPromote

    # 1. AI 대전 중 초대
    shell.local_seed = 7
    shell.start_ai(1, "easy")
    wait_until(lambda: isinstance(shell.view, GameClient) and shell.game_invites is not None, what="AI 대전")
    step(20)
    bob.send(InviteSend("ann", "party"))
    wait_until(lambda: st.invites, what="대전 중 초대")
    step(3)
    shot("01_game_invite_banner")
    gb = shell.game_invites
    inv_id = st.invites[0][0].id
    gb.ask_leave(inv_id)
    step(3)
    assert gb.confirm is not None
    shot("02_game_invite_confirm")
    gb.cancel()
    step(5)
    assert gb.confirm is None and isinstance(shell.view, GameClient) and st.invites, "취소하면 대전 계속"
    gb.ask_leave(inv_id)
    step(2)
    shell.accept_game_invite(inv_id)
    wait_until(lambda: isinstance(shell.view, menu.MainMenu) and st.party == ("bob", "ann"), what="파티 수락 후 메뉴")
    m = shell.view
    assert m.page == "match" and shell.game_invites is None, m.page
    assert "bob" in m.party_label.text and "파티장" in m.party_label.text, m.party_label.text
    step(5)
    shot("03_after_accept_match")

    # 2. 머리 줄: bob이 파티장 (bob이 초대했으므로) → bob 동그라미에 왕관
    ph = m.party_header
    assert [i.nick for i in ph.icons] == ["bob"]
    assert party_menu_items(st, "ann", "bob") == [("파티 나가기", "leave")]
    # bob이 ann에게 파티장을 넘긴다
    bob.send(PartyPromote("ann"))
    wait_until(lambda: st.leader == "ann", what="ann이 파티장")
    step(3)
    shot("04_header_leader_me")
    assert [a for _, a in party_menu_items(st, "ann", "bob")] == ["promote", "kick", "leave"]

    # 3. 우클릭 메뉴 → 위임
    icon = ph.icons[0]
    ph.open_menu("bob")
    step(3)
    assert ph.popup is not None and len(ph.popup_buttons) == 3
    shot("05_party_menu")
    ph.do("promote", "bob")
    wait_until(lambda: st.leader == "bob", what="위임")
    step(3)
    shot("06_header_leader_bob")

    # 4. 다시 ann이 파티장 → 내보내기
    bob.send(PartyPromote("ann"))
    wait_until(lambda: st.leader == "ann", what="ann이 다시 파티장")
    friends_x_party = m.friends_btn.x
    ph.do("kick", "bob")
    wait_until(lambda: not st.in_party, what="내보내기")
    step(3)
    assert ph.icons == [] and m.friends_btn.x > friends_x_party, (m.friends_btn.x, friends_x_party)
    shot("07_after_kick")
    del icon

    bob.close()
    shell.stop_social()
    loop.call_soon_threadsafe(holder["host"].done.set)
    print("OK")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    code = main()
    import os
    os._exit(code)
