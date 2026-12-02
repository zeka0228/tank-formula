"""메인 화면 흐름 스크립트 (S-028, S-029, S-030). test_menu.py의 test_gui_menu_flow가 별도 프로세스로 실행한다.

로그인 없이 시작 → 계정 화면 → 홈(로그인 안 함) → 매칭 화면(로그인 요청) → 회원가입(확인 불일치 오류,
그다음 성공: 비밀번호 없이 쓰던 alpha의 기록을 이어받음) → 프로필 → 프로필 편집(소개, 색 저장)
→ 개발자 모드로 bravo 레벨 2 → 대전 기록, 도감, 설정, 오프라인 화면 → 오프라인 대전 레벨 2 한 판
→ 결과 창 → 홈 → 다시 로컬 → Esc 나가기 → 홈 → 2대2 커스텀 방 만들고 설정 바꾸고 준비한 뒤 나가기 → 매칭 시작 → 온라인 한 판 → 홈에서 새 기록 확인
→ 로그아웃 → 로그인.
호스트(DB 포함)는 같은 프로세스의 스레드에서 돌고, 상대는 RemoteSession으로 직접 접속한다.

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
from core import obstacles  # noqa: E402

# 정해진 포물선으로 한 판을 끝까지 치는 스크립트라 공중 장애물(17)을 끈다 (conftest.no_obstacles와 같음, S-050)
obstacles.layout = lambda seed, level_id: obstacles.EMPTY
from core.protocol import Aim, Fire, FlightDone, ShotSpec  # noqa: E402

TIME_LIMIT = 120.0


def hit_texts(state, me_id: int) -> dict[str, str]:
    """me가 상대를 직격하는 x, y, z 식 (2초 비행, gui_local_match.py와 같은 계산)."""
    me, other = state.tank(me_id), state.tank(1 - me_id)
    mz = trajectory.muzzle_position(me)
    dist = math.hypot(other.pos[0] - mz[0], other.pos[2] - mz[2])
    dy = other.pos[1] + trajectory.TANK_CENTER_Y - mz[1]
    return {"x": f"{round(dist / 2)}*t", "y": f"{round(dy / 2 + 10)}*t-5*t**2", "z": "0"}


def aim_yaw(state, me_id: int) -> float:
    me, other = state.tank(me_id), state.tank(1 - me_id)
    return math.degrees(math.atan2(other.pos[2] - me.pos[2], other.pos[0] - me.pos[0]))


def main() -> int:
    from panda3d.core import Filename
    from ursina import Ursina, application

    from client import menu, menu_model as mm
    from client.app import GameClient
    from client.fonts import setup_korean_font
    from net.db import Store
    from net.host import Host
    from session import RemoteSession

    shots_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp())
    cfg_path = tmp / "client.json"
    # 설정 파일을 임시 폴더로 돌린다 (진짜 data/client.json을 건드리지 않게)
    mm.CONFIG_PATH = cfg_path
    orig_save, orig_load = mm.ClientConfig.save, mm.ClientConfig.load
    mm.ClientConfig.save = lambda self, path=cfg_path: orig_save(self, path)
    # 이전 기록과 퀵슬롯 파일도 임시 폴더로 (S-049)
    from client import formula_book as fb
    fb.HISTORY_PATH = tmp / "shot_history.json"
    fb.SLOTS_PATH = tmp / "quick_slots.json"

    # 호스트와 DB: alpha는 이미 세 판을 했다 (승, 패, 무 → 200 XP, 레벨 2)
    store = Store(str(tmp / "tank.db"))
    ids = {n: store.upsert_player(n, "x") for n in ("alpha", "bravo", "charlie", "delta")}
    for other, winner in (("charlie", "alpha"), ("delta", "delta"), ("charlie", None)):
        mid = store.start_match(7, 1, [ids["alpha"], ids[other]], "v")
        store.end_match(mid, ids[winner] if winner else None, "hp", {ids["alpha"]: 0, ids[other]: 0})
    # bravo는 레벨 2로 둔다 → 온라인 판은 레벨 2 (t**2 사용 가능)
    store.set_xp("bravo", 150)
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
            await asyncio.sleep(0.2)   # 연결 쓰기 태스크가 정리될 시간
        loop.run_until_complete(go())

    host_thread = threading.Thread(target=run_host, daemon=True)
    host_thread.start()
    ready.wait(5)
    port = holder["host"].port

    # 접속 서버는 화면에서 고칠 수 없으므로 (S-055) 테스트 호스트 주소를 설정에 미리 넣는다
    cfg = mm.ClientConfig(nickname="", xp=0, host="127.0.0.1", port=port)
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

    def wait_fetch(min_version: int, limit: float = 10.0) -> None:
        end = time.monotonic() + limit
        while time.monotonic() < end and (shell._fetching or shell.history_version < min_version):
            step(1)
            time.sleep(0.01)
        step(3)

    def button_texts() -> set[str]:
        """지금 열린 메인 화면 페이지의 버튼 글자들 (지운 페이지의 요소는 scene.entities에 남아 있을 수 있어 뺀다)."""
        from ursina import Button, scene as u_scene
        out = set()
        for e in u_scene.entities:
            if isinstance(e, Button) and getattr(e, "text_entity", None) is not None \
                    and m.page_root is not None and e.has_ancestor(m.page_root):
                out.add(e.text_entity.text)
        return out

    def wait_until(cond, limit: float = 10.0) -> None:
        end = time.monotonic() + limit
        while time.monotonic() < end and not cond():
            step(1)
            time.sleep(0.01)
        step(3)


    # 1. 로그인 없이 시작: 계정 화면 → 나중에 → 홈 → 매칭 화면은 로그인 요청
    step(10)
    m = shell.view
    assert isinstance(m, menu.MainMenu), type(m)
    assert m.page == "account", m.page
    shot("01_account_login")
    m.open("home")
    step(3)
    shot("02_home_logged_out")
    m.open("match")
    step(3)
    assert not m.match_btn.enabled, "로그인 없이 매칭 버튼이 켜져 있다"

    # 2. 회원가입: 확인 불일치 → 오류, 맞으면 가입 후 프로필 (예전 alpha 기록을 이어받음)
    m.open("account")
    step(2)
    m._set_mode("signup")
    step(2)
    assert not hasattr(m, "host_field"), "접속 서버 입력칸이 남아 있다"
    m.nick_field.text = "alpha"
    m.pw_field.text = "pw1234"
    m.pw2_field.text = "pw12"
    m.submit_account()
    step(2)
    assert m.page == "account" and "확인" in m.edit_status.text, m.edit_status.text
    m.pw2_field.text = "pw1234"
    step(2)
    shot("03_signup")
    v0 = shell.history_version
    m.submit_account()
    wait_until(lambda: m.page == "profile")
    assert m.page == "profile", (m.page, m.edit_status.text)
    saved = orig_load(cfg_path)
    assert (saved.nickname, saved.host, saved.port) == ("alpha", "127.0.0.1", port), saved
    assert len(saved.session) == 32 and "pw1234" not in cfg_path.read_text(encoding="utf-8")
    wait_until(lambda: not shell._fetching and shell.history_version >= v0 + 2 and shell.history is not None)
    h = shell.history
    assert h is not None and h.found and h.has_account, shell.history_status
    assert (h.wins, h.losses, h.draws) == (1, 1, 1) and cfg.xp == 200, (h, cfg.xp)

    # 3. 프로필 편집: 소개와 색 저장 → 프로필에 보인다
    m.open("edit")
    step(2)
    # S-064: 소개 칸은 한글 모드로 시작하고, 영문 자판 글자를 두벌식으로 조합한다 (실제 글자 이벤트 경로 app.text_input)
    assert m.hangul_on and m.hangul_button.text == "한글"
    m.intro_field.text = ""
    m.intro_field.active = True
    step(1)
    for ch in "gks" * 40 + "rk":                   # 한글 40자가 칸 안에 들어가고, 41번째 글자는 들어가지 않는다
        app.text_input(ch)
    step(2)
    assert m.intro_field.text == "한" * 40, (len(m.intro_field.text), m.intro_field.text)
    shot("04a_edit_hangul40")
    m.intro_field.text = ""
    m.hangul.set_mode(True)
    step(1)
    for ch in "gksrmf":
        app.text_input(ch)
    step(1)
    assert m.intro_field.text == "한글", m.intro_field.text
    app.input("backspace")                         # 조합 중 Backspace는 자모 하나만 지운다
    step(1)
    assert m.intro_field.text == "한그", m.intro_field.text
    app.text_input("f")
    app.text_input(" ")                            # 띄어쓰기는 조합을 끝낸다
    app.input("backspace")                         # 조합이 끝났으면 원래처럼 글자 하나를 지운다
    app.text_input(" ")
    m.toggle_hangul()                              # 영문으로 바꿔 이어서 친다
    assert not m.hangul_on and m.hangul_button.text == "영문"
    for ch in "sniper":
        app.text_input(ch)
    step(2)
    assert m.intro_field.active and m.intro_field.text == "한글 sniper", m.intro_field.text
    m._pick_color(2)
    step(3)
    shot("04_edit")
    m.save_profile()
    wait_until(lambda: m.page == "profile" and shell.history is not None and shell.history.intro == "한글 sniper")
    assert shell.history.intro == "한글 sniper" and shell.history.color == 2 and cfg.color == 2
    m._set_hangul(True, sound=False)
    shot("05_profile")

    # 4. 개발자 모드 (S-061): 개발자 표시가 꺼진 계정은 입구가 없고, 호스트도 거절한다
    assert not shell.dev
    m.open("dev")
    step(2)
    assert m.page == "home", "개발자가 아닌데 개발자 모드가 열렸다"
    store.set_dev("alpha", True)          # DB에서 켠다 (main.py dev alpha on과 같음)
    v0 = shell.history_version
    shell.refresh_history(force=True)
    wait_until(lambda: shell.dev and not shell._fetching)
    assert shell.dev, "DB에서 켰는데 개발자 모드 입구가 안 보인다"
    # 디버깅 보기 (S-062): 개발자일 때만 홈 화면에 버튼이 있고, 누르면 DB 탭이 있는 디버그 창이 열린다
    m.open("home", sound=False)
    step(2)
    assert button_texts() >= {"개발자 모드", "디버깅 보기"}, button_texts()
    shot("06a_home_dev")
    url = shell.open_debug(open_browser=False) and shell.debug_window.url
    assert url and "?key=" in url, url
    import json as _json
    import urllib.request as _rq
    base, key = url.split("?")
    info = _json.loads(_rq.urlopen(f"{base}api/info?{key}", timeout=5).read())
    db = _json.loads(_rq.urlopen(f"{base}api/db?{key}", timeout=5).read())
    assert info["db"] and info["who"] == "alpha" and db["available"], (info, db.get("reason"))
    m.open("dev")
    step(2)
    assert m.page == "dev"
    m.dev_apply(4)
    wait_until(lambda: not m.busy)
    assert "Lv 4" in m.edit_status.text and cfg.xp == 750, (m.edit_status.text, cfg.xp)
    shot("06_dev")
    assert store.history("alpha").xp == 750
    # 플레이어 조회·조정 (S-067): 다른 플레이어를 찾아 레벨과 MMR을 바꾼다
    m.dev_players_open()
    wait_until(lambda: m.page == "dev_players" and m.dp_loaded and not m.busy)
    names = {r.nickname for r in m.dp_rows}
    assert {"alpha", "bravo", "charlie", "delta"} <= names, names
    m.dev_players_pick("bravo")
    step(2)
    m.dev_players_set(level=3)
    wait_until(lambda: not m.busy)
    assert store.history("bravo").level == 3, m.edit_status.text
    m.dp_mmr_field.text = "1900"
    m.dev_players_apply_mmr()
    wait_until(lambda: not m.busy)
    assert store.history("bravo").mmr == 1900 and "MMR 1900" in m.edit_status.text, m.edit_status.text
    shot("06b_dev_players")
    m.dp_query_field.text = "char"
    m.dev_players_search()
    wait_until(lambda: m.dp_loaded and not m.busy)
    assert [r.nickname for r in m.dp_rows] == ["charlie"] and m.dp_total == 1, m.dp_rows
    shot("06c_dev_players_search")
    m.back()
    step(2)
    assert m.page == "dev"
    # 되돌린다: 아래 온라인 판은 bravo 레벨 2, MMR 1500을 가정한다
    store.dev_player_set("alpha", cfg.session, "bravo", level=2, mmr=1500)
    # 되돌린다: 아래 확인은 alpha 레벨 2(200 XP)를 가정한다
    store.set_xp("alpha", 200)
    store.set_dev("alpha", False)
    shell.refresh_history(force=True)
    wait_until(lambda: not shell.dev and not shell._fetching and cfg.xp == 200)
    assert not shell.dev and cfg.xp == 200
    # 개발자 표시를 끄면 디버그 창도 DB를 내주지 않는다 (호스트가 요청마다 확인)
    db = _json.loads(_rq.urlopen(f"{base}api/db?{key}", timeout=5).read())
    assert db["available"] is False and db["code"] == "not_dev", db
    m.open("home", sound=False)
    step(2)
    assert "디버깅 보기" not in button_texts() and "개발자 모드" not in button_texts(), button_texts()

    m.back()
    step(3)
    assert m.page == "home"
    shot("07_home")
    for page in ("history", "dex", "settings", "local"):
        m.open(page)
        step(3)
        shot(f"08_{page}")
    # 설정: 음량 한 칸 내리기 → 파일에 저장
    m.open("settings")
    step(2)
    m._step("bgm", -1)
    assert orig_load(cfg_path).bgm_volume == 0.9
    # 설정: 배경 음악 화살표 → 화면의 곡 이름과 파일의 곡이 바뀌고, 왼쪽 화살표로 처음 곡으로 돌아온다
    from client import audio as audio_mod
    names = audio_mod.bgm_names()
    first, second = names[0], names[1]
    assert m.settings_values["track"].text.startswith(audio_mod.bgm_title(first))
    m._track(1)
    step(2)
    assert shell.audio.bgm == second and orig_load(cfg_path).bgm_track == second
    assert m.settings_values["track"].text.startswith(audio_mod.bgm_title(second))
    m._track(-1)
    m._track(-1)                    # 첫 곡에서 왼쪽 → 마지막 곡
    assert shell.audio.bgm == names[-1]
    shot("08_settings_track")
    m._track(1)
    assert shell.audio.bgm == first and orig_load(cfg_path).bgm_track == first
    # ON/OFF 스위치: FPS 켜기 → 파일에 저장, 스위치가 ON
    assert m.switches["fps"].on is False and m.switches["sound"].on is True
    m._toggle("fps")
    step(10)
    assert orig_load(cfg_path).show_fps and m.switches["fps"].on
    shot("08_settings_switch")
    m._toggle("fps")
    # 백그라운드에서 소리 끄기 (B-022): 기본 ON, 끄면 파일과 소리 장치에 바로 반영
    assert m.switches["bgmute"].on is True and shell.audio.mute_in_background is True
    m._toggle("bgmute")
    step(2)
    assert orig_load(cfg_path).mute_in_background is False and m.switches["bgmute"].on is False
    assert shell.audio.mute_in_background is False
    shot("08_settings_bgmute")
    m._toggle("bgmute")
    assert orig_load(cfg_path).mute_in_background is True
    m.input("escape")
    step(2)
    assert m.page == "home"

    # 2-9. 퀵슬롯 등록 (S-049): 1번 칸에 식을 쓰고 저장 → 파일과 비용 표시
    m.open("slots")
    step(2)
    assert len(m.slot_fields) == fb.SLOT_COUNT
    m.slot_fields[0]["x"].text = "20*t"
    m.slot_fields[0]["y"].text = "15*t - 5*t**2"
    m.slot_fields[1]["x"].text = "20*t"
    m.slot_fields[1]["y"].text = "cos(t)"        # 레벨 2에서는 cos를 못 쓴다 → 저장은 되지만 빨간 안내
    m.save_slots()
    step(3)
    saved_slots = fb.QuickSlots.load(fb.SLOTS_PATH)
    assert saved_slots.get(0).y == "15*t - 5*t**2" and saved_slots.filled() == 2, saved_slots.slots
    assert m.slot_checks[0].text.startswith("비용"), m.slot_checks[0].text
    assert "비용" not in m.slot_checks[1].text and "비어" not in m.slot_checks[1].text, m.slot_checks[1].text
    # 추천 식: 넣을 칸은 첫 빈 칸(3번). 레벨 2의 '높은 포물선'을 누르면 바로 3번에 들어가고 저장된다
    assert m.slot_target == 2, m.slot_target
    high = next(p for p in fb.PRESETS if p.name == "높은 포물선")
    m._use_preset(high)
    step(2)
    assert fb.QuickSlots.load(fb.SLOTS_PATH).get(2).y == high.y and m.slot_target == 3
    locked = next(p for p in fb.PRESETS if p.level == 5)
    m._use_preset(locked)                          # 레벨 5 식은 안내만, 칸은 그대로
    assert fb.QuickSlots.load(fb.SLOTS_PATH).filled() == 3
    m._fill_presets()                              # 빈 칸을 레벨 2까지의 추천 식으로
    step(2)
    # 레벨 2까지 추천 5개 중 2개(포물선 기본, 높은 포물선)는 이미 칸에 있어 3개만 → 6칸
    assert fb.QuickSlots.load(fb.SLOTS_PATH).filled() == 6
    shot("08b_quick_slots")
    m.input("escape")
    step(2)

    # 3. 오프라인 대전 (레벨 2) 한 판
    m.open("local")
    step(2)
    assert sorted(m.level_buttons) == [1, 2, 3, 4, 5]
    assert m.level_buttons[3].disabled and not m.level_buttons[2].disabled
    # B-018: 잠긴 버튼을 눌러도 고른 레벨이 바뀌지 않아야 한다.
    # Ursina mouse.py는 disabled를 보지 않고 on_click을 부르므로, 마우스가 하는 그대로 흉내 낸다
    m._pick_local(2)
    for lv in (3, 4, 5):
        b = m.level_buttons[lv]
        if b.on_click:
            b.on_click()
        assert m.local_choice == 2, (lv, m.local_choice)
    m._pick_local(5)                                # 코드로 직접 불러도 막힌다
    assert m.local_choice == 2
    m._start_local()
    step(3)
    client = shell.view
    assert isinstance(client, GameClient), type(client)
    assert shell.session.state.level_id == 2, shell.session.state.level_id
    session = shell.session
    client.input("space")
    step(5)
    # 퀵슬롯: Q로 목록 → 1번을 고르면 입력칸에 들어간다
    client.input("q")
    step(2)
    assert client.panel.list_open() and client.panel.popup.kind == "quick"
    shot("09a_quick_popup")
    client.input("1")
    step(3)
    assert not client.panel.list_open()
    assert client.panel.texts()["y"] == "15*t - 5*t**2", client.panel.texts()
    # B-020: Del은 커서 오른쪽 글자를 지운다. 실제 키처럼 Ursina 입력 전달(app.input)로 보낸다
    yf = client.panel.fields["y"]
    client.panel.focus("y")
    yf.text_field.cursor.x, yf.text_field.cursor.y = 0, 0
    app.input("delete")
    step(1)
    assert yf.text == "5*t - 5*t**2", yf.text
    assert int(yf.text_field.cursor.x) == 0
    app.input("backspace")                         # 맨 앞 Backspace는 아무것도 안 함 (기존 동작)
    yf.text_field.cursor.x = len(yf.text)
    app.input("delete")                            # 맨 끝 Del도 아무것도 안 함
    step(1)
    assert yf.text == "5*t - 5*t**2", yf.text
    client.panel.blur()
    end = time.monotonic() + TIME_LIMIT
    while session.state.phase != "over" and time.monotonic() < end:
        st = session.state
        if st.phase == "aim" and client.flight is None:
            if st.turn_player == 0:
                session.send(Aim(0, aim_yaw(st, 0)))
                texts = hit_texts(session.state, 0)
            else:
                texts = {"x": "0", "y": "10*t", "z": "0"}
            client.panel.set_texts(texts)
            step(3)
            client.fire()
        step(1)
    step(60)
    assert session.state.phase == "over", session.state.phase
    assert client.result is not None, "결과 창이 안 떴다"
    # 쏜 식이 이전 기록 파일에 남았다 (핫시트라 두 사람 것 모두, 같은 식은 한 번만)
    hist = fb.ShotHistory.load(fb.HISTORY_PATH)
    assert hist.items and any(s.y == "10*t" for s in hist.items), hist.items
    assert hist.items[0].note.startswith(("1P", "2P")), hist.items[0]
    shot("09_local_result")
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
    client.exit_to_menu()
    step(5)
    assert isinstance(shell.view, menu.MainMenu)
    wait_fetch(0)

    # 4. 온라인: 매칭 시작 → 대기 → bravo 접속 → 한 판
    m = shell.view
    m.open("match")
    step(2)
    assert m.match_btn.enabled
    # B-019: 같은 메인 화면에서 매칭 화면을 다시 열어도 멈추지 않는다 (지워진 아군 피해 버튼 참조)
    m.open("home")
    step(1)
    m.open("match")
    step(2)
    assert m.match_btn.enabled and not hasattr(m, "ff_btn")   # 아군 피해 버튼은 대기실로 옮김 (S-073)
    # 4-1. 커스텀 방 (S-034): 2대2를 골라 방을 만들고 코드 안내를 확인한 뒤 나간다
    m._pick_mode("team")
    m.start_online(room="new")
    end = time.monotonic() + 10
    while time.monotonic() < end and (m.online_session is None or m.online_session.room_info is None):
        step(1)
    step(5)
    shot("10a_custom_room")
    info = m.online_session.room_info
    assert info is not None and info.mode == "team" and info.capacity == 4, info
    assert info.code in m.online_status.text + m.online_queue.text, m.online_status.text
    # 4-2. 대기실 판 (S-068): 방장이 화살표로 턴 시간과 체력을 바꾸고 준비 완료를 누른다
    assert m.room_root is not None and not m.match_lower.enabled, "커스텀 방 대기실 판이 안 보인다"
    m._room_step("turn_time", -1)
    m._room_step("hp", 1)
    end = time.monotonic() + 5
    while time.monotonic() < end and m.online_session.room_info.settings.turn_time != 45:
        step(1)
    m._room_step("hp", 1)
    end = time.monotonic() + 5
    while time.monotonic() < end and m.online_session.room_info.settings.hp < 150:
        step(1)
    step(3)
    info = m.online_session.room_info
    assert info.settings.turn_time == 45 and info.settings.hp >= 150 and info.ready == (False,), info
    # 방장은 준비 완료 대신 게임 시작 (S-073). 혼자라 회색이고 눌러도 시작하지 않는다
    assert m.room_ready_btn.text == "게임 시작" and m.room_ready_btn.disabled, m.room_ready_btn.text
    assert getattr(m.room_ready_btn, "on_click", None) is None
    shot("10b_custom_room_lobby")
    # 4-3. 대기실에서 모드 바꾸기 (S-073, B-029): 위쪽 모드 버튼(1대1)과 '대전 모드' 줄 화살표
    m._pick_mode("duel")
    end = time.monotonic() + 5
    while time.monotonic() < end and m.online_session.room_info.mode != "duel":
        step(1)
    step(3)
    info = m.online_session.room_info
    assert info.mode == "duel" and info.capacity == 2, info
    assert m.cfg.match_mode == "team"          # 방 모드만 바뀌고 내가 고른 매칭 모드는 그대로
    m._room_mode_step(1)                       # 1대1 → 4인 개인전
    m._room_mode_step(1)                       # → 2대2 아군 피해 켬 (답을 기다리지 않고 이어 감)
    m._room_mode_step(1)                       # → 2대2 아군 피해 끔
    end = time.monotonic() + 5
    while time.monotonic() < end and not (m.online_session.room_info.mode == "team"
                                          and not m.online_session.room_info.friendly_fire):
        step(1)
    step(3)
    info = m.online_session.room_info
    assert info.mode == "team" and info.friendly_fire is False and info.capacity == 4, info
    shot("10c_custom_room_mode_team")
    # 4-4. 게임 시작 버튼 (S-073): 1대1로 되돌리고 손님 charlie가 들어와 준비하면 방장 버튼에 색이 들어온다
    m._pick_mode("duel")
    end = time.monotonic() + 5
    while time.monotonic() < end and m.online_session.room_info.mode != "duel":
        step(1)
    guest = RemoteSession("127.0.0.1", port, "charlie", room=m.online_session.room_info.code)
    assert guest.connect()
    end = time.monotonic() + 5
    while time.monotonic() < end and len(m.online_session.room_info.members) < 2:
        guest.tick(time.monotonic())
        step(1)
    step(3)
    assert m.room_ready_btn.disabled, "손님이 준비 전인데 게임 시작에 색이 들어옴"
    guest.room_ready(True)
    end = time.monotonic() + 5
    while time.monotonic() < end and not m.online_session.room_info.ready[1:2] == (True,):
        guest.tick(time.monotonic())
        step(1)
    step(3)
    assert m.room_ready_btn.text == "게임 시작" and not m.room_ready_btn.disabled
    assert getattr(m.room_ready_btn, "on_click", None) is not None
    shot("10d_custom_room_start_ready")
    guest.close()
    end = time.monotonic() + 5
    while time.monotonic() < end and len(m.online_session.room_info.members) > 1:
        step(1)
    step(3)
    m.cancel_online()
    step(3)
    assert m.room_root is None and m.match_lower.enabled
    m._pick_mode("duel")
    assert m.match_btn.enabled
    time.sleep(0.3)          # 호스트가 나간 연결을 정리할 시간
    step(3)
    m.start_online()
    end = time.monotonic() + 10
    while time.monotonic() < end and (m.online_session is None or m.online_session.queue_status is None):
        step(1)
    step(5)
    shot("10_match_waiting")
    assert "대기 1명" in m.online_queue.text, m.online_queue.text
    other = RemoteSession("127.0.0.1", port, "bravo")
    assert other.connect()
    end = time.monotonic() + 10
    while time.monotonic() < end and not isinstance(shell.view, GameClient):
        other.tick(time.monotonic())
        step(1)
    assert isinstance(shell.view, GameClient), "게임 화면으로 안 넘어감"
    client = shell.view
    s = client.session
    step(10)
    assert s.state.level_id == 2, s.state.level_id
    fired: set[int] = set()
    done: set[int] = set()
    end = time.monotonic() + TIME_LIMIT
    while time.monotonic() < end and s.state.phase != "over":
        other.tick(time.monotonic())
        st, ot = s.state, other.state
        if st.phase == "aim" and st.turn_player == s.my_id and client.flight is None and st.turn_no not in fired:
            fired.add(st.turn_no)
            s.send(Aim(s.my_id, aim_yaw(st, s.my_id)))
            step(3)
            client.panel.set_texts(hit_texts(s.state, s.my_id))
            step(3)
            client.fire()
        if ot is not None and ot.phase == "aim" and ot.turn_player == other.my_id and ot.turn_no not in fired:
            fired.add(ot.turn_no)
            other.send(Fire(other.my_id, ShotSpec("0", "10*t"), ot.turn_no))   # bravo는 위로 쏜다 (빗나감)
        if ot is not None and ot.phase == "flying" and ot.turn_no not in done:
            done.add(ot.turn_no)
            other.send(FlightDone(other.my_id, ot.turn_no))
        step(1)
    for _ in range(60):
        other.tick(time.monotonic())
        step(1)
    assert s.state.phase == "over", s.state.phase
    assert client.result is not None, "온라인 결과 창이 안 떴다"
    shot("11_online_result")
    other.close()
    v1 = shell.history_version
    client.input("enter")
    step(5)
    m = shell.view
    assert isinstance(m, menu.MainMenu) and m.page == "home"
    wait_fetch(v1 + 2)
    h = shell.history
    assert len(h.matches) == 4 and h.matches[0].opponents == ("bravo",), h.matches
    assert h.matches[0].result == "win" and h.matches[0].shots >= 1, h.matches[0]
    assert cfg.xp == h.xp and h.xp > 200, (cfg.xp, h.xp)
    shot("12_home_after")
    m.open("profile")
    step(3)
    shot("13_profile_after")
    m.open("history")
    step(3)
    shot("14_history_after")

    # 5. 로그아웃 → 계정 화면 → 로그인
    m.logout()
    step(3)
    assert m.page == "account" and not orig_load(cfg_path).session
    m.pw_field.text = "pw1234"
    m.submit_account()
    wait_until(lambda: m.page == "profile")
    assert m.page == "profile" and len(cfg.session) == 32

    loop.call_soon_threadsafe(holder["host"].done.set)
    host_thread.join(5)
    store.close()
    print("OK", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
