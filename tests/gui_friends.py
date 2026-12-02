"""친구 창과 초대 흐름 스크립트 (19 친구와 초대, S-071). test_social.py의 test_gui_friends가 별도 프로세스로 실행한다.

ann(이 창)이 로그인한 상태로 시작한다. bob은 친구 연결(SocialClient)과 게임 연결(RemoteSession)로 직접 붙는다.
1) F키로 친구 창 → 플레이어 검색 'bo' → bob 친구 추가 → bob이 수락 → 친구 목록에 접속 중으로 보임
2) bob 프로필 보기
3) 친선전 초대: ann이 bob을 친선전에 초대 → 커스텀 방이 만들어지고 bob에게 그 방 코드의 초대가 간다
4) 초대 알림: bob이 자기 방으로 ann을 초대 → 위쪽 알림 → 수락 → ann이 bob의 방에 들어간다
5) 파티: ann이 bob을 파티에 초대 → bob 수락 → 2대2 매칭 시작 → cid, dan과 판이 열리고 ann과 bob은 같은 팀

    python -X utf8 -I tests/gui_friends.py [스크린숏 폴더]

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
    sess = {n: store.signup(n, "pass1234") for n in ("ann", "bob", "bobby", "cid", "dan")}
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
    app = Ursina(title="친구 테스트", size=(1600, 900), development_mode=False)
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
    assert isinstance(m, menu.MainMenu) and m.page == "home", m.page
    wait_until(lambda: st.connected and bob.connected, what="친구 연결")

    # 1. F키로 친구 창 → 검색 → 친구 추가 → bob 수락
    app.input("f", is_raw=True)        # 글자 키는 raw 입력으로만 entity에 간다 (Ursina main.input)
    step(3)
    fw = m.friends_win
    assert fw is not None and fw.tab == "friends"
    shot("01_friends_empty")
    fw.open_tab("search")
    step(2)
    fw.field.text = "bo"
    fw.search()
    wait_until(lambda: st.search is not None and len(st.search.players) == 2, what="검색 결과")
    assert [p.nickname for p in st.search.players] == ["bob", "bobby"], st.search
    shot("02_search")
    fw.request("bob")
    wait_until(lambda: any(p.relation == "sent" for p in st.friends), what="요청 보냄")
    bob.send(FriendReply("ann", True))
    wait_until(lambda: [(p.nickname, p.relation, p.status) for p in st.friends] == [("bob", "friend", "online")],
               what="친구 수락")
    fw.open_tab("friends")
    step(3)
    shot("03_friends_list")

    # 2. 프로필 보기
    fw.view_profile("bob")
    wait_until(lambda: fw.viewed_history is not None, what="프로필")
    assert fw.tab == "profile" and fw.viewed_history.intro == "2대2 같이 해요"
    step(3)
    shot("04_profile")

    # 3. 친선전 초대: 방을 만들고 코드가 정해지면 bob에게 초대가 간다
    m.invite_room("bob")
    wait_until(lambda: bob_last("room") is not None, what="친선전 초대")
    assert m.friends_win is None and m.page == "match"
    code = bob_last("room").room
    assert m.online_session is not None and m.online_session.room_info.code == code
    shot("05_room_invite_sent")
    bob.send(InviteReply(bob_last("room").id, False))
    wait_until(lambda: st.notice is not None and "거절" in st.notice.text, what="거절 알림")
    m.cancel_online()
    step(5)

    # 4. bob이 자기 방으로 ann을 초대 → 알림 → 수락 → ann이 그 방에 들어감
    # 2대2 방이라 두 사람만으로는 판이 시작되지 않는다 (대기실에 함께 있는 것을 확인)
    bob_game = RemoteSession("127.0.0.1", port, "bob", session=sess["bob"], mode="team", room="new")
    others.append(bob_game)
    bob_game.net.start()
    wait_until(lambda: bob_game.room_info is not None, what="bob의 방")
    bob.send(InviteSend("ann", "room", bob_game.room_info.code))
    wait_until(lambda: st.invites, what="받은 초대")
    m.open("home")
    step(5)
    shot("06_invite_banner")
    m.answer_invite(st.invites[0][0].id, True)
    wait_until(lambda: m.online_session is not None and m.online_session.room_info is not None
               and m.online_session.room_info.code == bob_game.room_info.code
               and len(m.online_session.room_info.members) == 2, what="친구 방 입장")
    assert m.page == "match"
    shot("07_joined_friend_room")
    m.cancel_online()
    bob_game.close()
    wait_until(lambda: st.friends and st.friends[0].status == "online", limit=15, what="bob 메뉴로")

    # 5. 파티 → 2대2 매칭 → 같은 팀
    # 5-1. 1대1을 고른 채로는 파티 초대가 막힌다 (S-073): 버튼은 회색, 불러도 보내지 않고 이유를 알린다
    m.open("match")
    step(2)
    m._pick_mode("duel", sound=False)
    m.open("home")
    step(2)
    m.toggle_friends()
    step(3)
    shot("08a_party_blocked")
    n_before = sum(1 for x in bob_got if isinstance(x, InviteReceived) and x.kind == "party")
    m.friends_win.invite_party("bob")
    step(3)
    assert st.notice is not None and "2대2 팀전" in st.notice.text, st.notice
    time.sleep(0.3)
    bob_got.extend(bob.poll())
    assert sum(1 for x in bob_got if isinstance(x, InviteReceived) and x.kind == "party") == n_before
    # 5-2. 2대2 팀전을 고르면 초대할 수 있다
    m.close_friends()
    m.open("match")
    step(2)
    m._pick_mode("team", sound=False)
    m.open("home")
    step(2)
    m.toggle_friends()
    step(2)
    m.friends_win.invite_party("bob")
    wait_until(lambda: bob_last("party") is not None, what="파티 초대")
    bob.send(InviteReply(bob_last("party").id, True))
    wait_until(lambda: st.party == ("ann", "bob"), what="파티 결성")
    step(3)
    shot("08_party")
    # 5-3. 매칭 화면: 내 닉네임 밑에 파티원 닉네임 (S-073)
    m.open("match")
    step(3)
    assert "bob" in m.party_label.text and m.party_label.y > m.online_status.y   # 화면 y는 위가 크다: 닉네임 밑, 접속 안내 위, m.party_label.text
    assert "파티장" in m.party_hint.text, m.party_hint.text
    shot("08b_party_on_match")
    gos: list = []
    m.party_match()
    wait_until(lambda: m.online_session is not None and m.page == "match", what="파티 매칭 시작")

    from core.protocol import PartyGo
    wait_until(lambda: any(isinstance(x, PartyGo) for x in bob_got), what="bob의 party_go")
    go = next(x for x in bob_got if isinstance(x, PartyGo))
    bob_team = RemoteSession("127.0.0.1", port, "bob", session=sess["bob"], mode="team", party=go.ticket)
    solos = [RemoteSession("127.0.0.1", port, n, session=sess[n], mode="team") for n in ("cid", "dan")]
    others.extend([bob_team] + solos)
    for s in [bob_team] + solos:
        s.net.start()
    shot("09_party_queue")
    wait_until(lambda: isinstance(shell.view, GameClient), limit=20, what="2대2 판 시작")
    game = shell.view
    wait_until(lambda: game.session.state is not None and bob_team.state is not None, what="판 상태")
    teams = game.session.state.teams
    assert teams[game.session.my_id] == teams[bob_team.my_id], (teams, game.session.my_id, bob_team.my_id)
    step(30)
    shot("10_party_match")
    del gos

    for s in others:
        s.close()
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
