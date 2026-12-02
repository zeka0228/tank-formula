"""메인 화면 데이터와 문구 테스트 (client/menu_model, 명세 변경 S-028). ursina 없이 돈다."""

from __future__ import annotations

import json

import pytest

from client import menu_model as mm
from core import formula
from core.levels import get_level
from core.types import ShotSpec


def test_config_roundtrip(tmp_path):
    path = tmp_path / "data" / "client.json"
    cfg = mm.ClientConfig(nickname="alpha", host="1.2.3.4", port=9000, xp=420, muted=True,
                          bgm_volume=0.5, sfx_volume=0.3, show_fps=True, local_level=3)
    assert cfg.save(path)
    back = mm.ClientConfig.load(path)
    assert back == cfg and back.level == 3


def test_config_missing_or_broken_file_gives_defaults(tmp_path):
    assert mm.ClientConfig.load(tmp_path / "none.json") == mm.ClientConfig()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert mm.ClientConfig.load(bad) == mm.ClientConfig()
    bad.write_text("[1, 2]", encoding="utf-8")
    assert mm.ClientConfig.load(bad) == mm.ClientConfig()


def test_config_ignores_wrong_types_and_clamps(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"nickname": 5, "xp": -50, "muted": 1, "bgm_volume": 3, "port": 0,
                             "local_level": 9, "unknown": "x"}), encoding="utf-8")
    cfg = mm.ClientConfig.load(p)
    assert cfg.nickname == "" and cfg.xp == 0 and cfg.muted is False
    assert cfg.bgm_volume == 1.0 and cfg.port == 7777 and cfg.local_level == 5


def test_nickname_rules():
    assert mm.nickname_error("alpha_1") is None
    assert "2~16" in mm.nickname_error("a")
    assert "2~16" in mm.nickname_error("a" * 17)
    assert "영문" in mm.nickname_error("에이에이")


def test_parse_address():
    assert mm.parse_address("3.35.10.20") == ("3.35.10.20", 7777)
    assert mm.parse_address(" host.example:9000 ") == ("host.example", 9000)
    assert mm.parse_address("1.2.3.4:70000") is None
    assert mm.parse_address("bad host") is None


def test_local_levels_follow_xp():
    assert mm.local_levels(0) == [1]
    assert mm.local_levels(400) == [1, 2, 3]
    assert mm.local_levels(0, dev=True) == [1, 2, 3, 4, 5]


def test_allowed_local_level_blocks_locked_levels():
    """B-018: 1레벨이 잠긴 레벨(예: 5)을 골라도 연 레벨로만 시작한다."""
    assert mm.allowed_local_level(5, 0) == 1
    assert mm.allowed_local_level(4, 400) == 3          # 3레벨까지 연 사람은 4를 못 씀 → 3
    assert mm.allowed_local_level(2, 400) == 2          # 연 레벨은 그대로
    assert mm.allowed_local_level(1, 0) == 1
    assert mm.allowed_local_level(5, 0, dev=True) == 5  # 개발 모드는 전부


def test_profile_texts():
    assert mm.level_title(2) == "Lv 2 포물선"
    assert mm.xp_text(200) == "50 / 250 XP"
    assert mm.xp_text(1300) == "1300 XP · 최고 레벨"
    assert mm.next_unlock_text(0) == "다음 레벨까지 150 XP · 포물선: ** 거듭제곱 (3차식까지)"
    assert mm.next_unlock_text(5000) == "모든 함수가 열렸습니다"
    assert mm.unlocked_text(1) == "+ - * / t"
    assert "sin" in mm.unlocked_text(3) and "**" in mm.unlocked_text(3)
    assert mm.unlocked_text(5).endswith("z(t) if-else")


def test_reward_lines():
    lines = mm.reward_lines(100, 160, 2, 1, "승리")
    assert lines[0] == "+100 XP (승리)"
    assert lines[1] == "레벨 업! Lv 1 직선 → Lv 2 포물선"
    assert lines[2].startswith("새로 열림: **")
    same = mm.reward_lines(40, 40, 1, 1, "패배")
    assert same == ["+40 XP (패배)", "Lv 1 직선 · 40 / 150 XP"]


def test_outcome_for():
    assert mm.outcome_for(None, 0) == "무승부"
    assert mm.outcome_for(1, 1) == "승리"
    assert mm.outcome_for(0, 1) == "패배"
    assert mm.outcome_for(0, None) == "판 종료"


@pytest.mark.parametrize("entry", mm.ENCYCLOPEDIA, ids=lambda e: f"L{e.level}")
def test_encyclopedia_examples_pass_at_their_level(entry):
    """도감 예시 식은 그 레벨에서 통과하고 비용 한도 안이다. 바로 아래 레벨에서는 막힌다 (새로 열린 것을 씀)."""
    spec = ShotSpec(entry.example.get("x", "0"), entry.example.get("y", "0"), entry.example.get("z", "0"))
    compiled = formula.compile_shot(spec, get_level(entry.level))
    assert not isinstance(compiled, list), compiled
    if entry.level > 1:
        assert isinstance(formula.compile_shot(spec, get_level(entry.level - 1)), list)


def test_wrap():
    assert mm.wrap("가나 다라 마바", 5) == "가나 다라\n마바"
    assert mm.wrap("짧음", 10) == "짧음"
    assert mm.wrap("아주긴단어하나 끝", 3) == "아주긴단어하나\n끝"


def test_gui_menu_flow():
    """실제 Ursina 창에서 메인 화면 ↔ 오프라인 대전 ↔ 온라인 매칭 화면 전환 (tests/gui_menu_flow.py).

    Linux는 xvfb-run이 있을 때, 다른 OS는 TANK_GUI_TEST=1일 때만 돈다.
    """
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    pytest.importorskip("ursina")
    root = Path(__file__).resolve().parent.parent
    script = [sys.executable, "-X", "utf8", "-I", str(root / "tests" / "gui_menu_flow.py")]
    if os.environ.get("TANK_GUI_TEST") == "1":
        cmd = script
    elif sys.platform.startswith("linux") and shutil.which("xvfb-run"):
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24", *script]
    else:
        pytest.skip("화면 테스트 환경 없음 (Linux는 xvfb-run, 그 밖은 TANK_GUI_TEST=1)")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=280, cwd=root)
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    assert proc.returncode == 0 and "OK" in lines, (lines[-8:], proc.stderr[-2000:])


def _rec(**kw):
    from core.protocol import MatchRecord
    base = dict(match_id=1, ended_at="2026-11-30T09:05:00Z", level_id=2, result="win", reason="hp",
                opponents=("bravo",), xp_gain=100, shots=3, hits=2, damage=70)
    base.update(kw)
    return MatchRecord(**base)


def test_match_row_text():
    row = mm.match_row(_rec())
    assert (row.badge, row.tone, row.opponent, row.xp) == ("승리", "win", "vs bravo", "+100 XP")
    assert row.detail == "Lv2 포물선 · 명중 2/3 · 피해 70"
    assert "·" not in row.when                          # 일반 종료는 사유를 붙이지 않는다
    lost = mm.match_row(_rec(result="loss", reason="disconnect", opponents=()))
    assert lost.badge == "패배" and lost.when.endswith("연결 끊김") and lost.opponent == "vs 알 수 없음"


def test_profile_stats_and_percent():
    from core.protocol import History
    h = History("alpha", True, 2, 200, 3, 1, 1, 10, 4, "", (), ())
    stats = dict(mm.profile_stats(h))
    assert stats["전적"] == "3승 1패 1무" and stats["승률"] == "60%" and stats["명중률"] == "40%"
    assert mm.percent(0, 0) == "-"


def test_local_time_format():
    assert len(mm.local_time("2026-11-30T09:05:00Z")) == len("11/30 18:05")
    assert mm.local_time("garbage") == "garbage"


def test_account_input_checks():
    """회원가입·프로필 편집 입력 검사 (S-030)."""
    assert mm.password_error("pw1234") is None
    assert mm.password_error("pw") and mm.password_error("a b c d")
    assert mm.password_error("pw1234", "pw1235") == "비밀번호 확인이 다릅니다"
    assert mm.password_error("pw1234", "pw1234") is None
    assert mm.intro_error("formula sniper") is None
    assert mm.intro_error("x" * 41) and mm.intro_error("\t탭") and mm.intro_error("한" * 41)
    assert mm.intro_error("포물선 장인 lv.3 ㅋㅋ") is None     # S-064: 한글도 받는다
    assert mm.parse_xp("400") == 400 and mm.parse_xp("") is None and mm.parse_xp("-1") is None
    assert mm.parse_xp("123456") is None
    assert mm.initial("alpha") == "A" and mm.initial("") == "?"


def test_config_keeps_session_and_color(tmp_path):
    p = tmp_path / "client.json"
    cfg = mm.ClientConfig(nickname="alpha", session="s" * 32, color=3)
    cfg.save(p)
    back = mm.ClientConfig.load(p)
    assert (back.session, back.color) == ("s" * 32, 3)


# ---------------------------------------------------------------------------
# 모드, MMR, 커스텀 방 문구 (S-032, S-034)
# ---------------------------------------------------------------------------


def test_outcome_for_modes():
    # 1대1
    assert mm.outcome_for(0, 0) == "승리" and mm.outcome_for(0, 1) == "패배"
    assert mm.outcome_for(None, 0) == "무승부" and mm.outcome_for(1, None) == "판 종료"
    # 4인 개인전은 순위
    places = (3, 1, 4, 2)
    assert mm.outcome_for(1, 1, places) == "1등 승리"
    assert mm.outcome_for(1, 0, places) == "3등"
    # 2대2 팀전은 내 팀 기준
    teams = (0, 1, 0, 1)
    assert mm.outcome_for(2, 0, (), teams) == "승리"
    assert mm.outcome_for(2, 3, (), teams) == "패배"


def test_winner_title_and_reward_mmr():
    names = ["cat", "dog", "fox", "owl"]
    assert mm.winner_title(1, names) == "dog 승리!"
    assert mm.winner_title(2, names, (0, 1, 0, 1)) == "A팀 승리! (cat, fox)"
    assert mm.winner_title(None, names) == "무승부"
    lines = mm.reward_lines(100, 300, 2, 2, "승리", mmr=1532, mmr_delta=32)
    assert lines[0] == "+100 XP (승리)" and "MMR 1532 (+32)" in lines
    custom = mm.reward_lines(0, 300, 2, 2, "승리", ranked=False)
    assert "커스텀" in custom[0] and len(custom) == 2


def test_queue_and_room_lines():
    from core.protocol import QueueStatus, RoomInfo
    q = QueueStatus(waiting=3, level=2, gap=1, mode="team", mmr=1600, mmr_gap=-1)
    line = mm.queue_line(q)
    assert "2대2 팀전" in line and "MMR 1600" in line and "제한 없음" in line
    assert "약 ±380" in mm.queue_line(QueueStatus(waiting=1, level=2, gap=1, mode="duel", mmr=1500, mmr_gap=380))
    assert "같은 레벨만" in mm.queue_line(QueueStatus(waiting=1, level=2, gap=0, mode="duel", mmr=1500, mmr_gap=380))
    info = RoomInfo(code="AB3K", mode="team", members=("cat", "dog"), capacity=4, owner="cat",
                    friendly_fire=False)
    text = mm.room_line(info)
    assert "AB3K" in text and "2/4명" in text and "아군 피해 끔" in text
    assert "아군 피해" not in mm.room_line(RoomInfo(code="ZZ22", mode="duel", members=("cat",),
                                                    capacity=2, owner="cat", friendly_fire=True))


def test_room_lobby_rows():
    """커스텀 방 대기실 (S-068): 설정 줄, 참가자 줄(빈 자리, 팀, 준비), 안내 글."""
    from core.match_settings import MatchSettings
    from core.protocol import RoomInfo
    info = RoomInfo(code="AB3K", mode="team", members=("cat", "dog", "fox"), capacity=4, owner="cat",
                    ready=(True, False, True), settings=MatchSettings(turn_time=30, hp=200), auto_level=2,
                    max_level=2)
    rows = mm.room_settings_rows(info)
    assert [r[0] for r in rows] == ["level", "turn_time", "cost_cap", "fuel", "hp"]
    assert rows[0][2] == "자동 (Lv 2)" and rows[1][2] == "30초" and rows[2][2] == "레벨 기본 (14)"
    assert rows[4][2] == "200"
    seats = mm.room_seats(info, "dog")
    assert [s.team for s in seats] == ["A팀", "B팀", "A팀", "B팀"]
    assert seats[0].owner and seats[0].ready and seats[1].me and not seats[1].ready
    assert seats[3].name == ""
    assert mm.my_ready(info, "fox") and not mm.my_ready(info, "dog") and not mm.my_ready(info, "nobody")
    text = mm.room_status(info, "dog")
    # 방장(cat)의 준비는 세지 않는다 (S-076): 손님 dog, fox 중 fox만 준비
    assert "3/4명" in text and "준비 1/2명" in text and "1명 더 들어오고" in text and "방장만" in text
    assert not mm.room_can_start(info)
    full = RoomInfo(code="AB3K", mode="duel", members=("cat", "dog"), capacity=2, owner="cat", ready=(True, False))
    assert "1명이 더 준비하면" in mm.room_status(full, "cat") and not mm.room_can_start(full)
    go = RoomInfo(code="AB3K", mode="duel", members=("cat", "dog"), capacity=2, owner="cat", ready=(False, True))
    assert mm.room_can_start(go)
    assert "게임 시작을 눌러" in mm.room_status(go, "cat") and "기다립니다" in mm.room_status(go, "dog")
    assert mm.room_seats(full, "cat")[0].team == ""


def test_room_mode_row_and_team_colors():
    """S-076: 대기실 '대전 모드' 줄 글자와 화살표 이동 (인원보다 정원이 적은 모드는 건너뜀), 팀 색."""
    from client import theme
    from core.protocol import RoomInfo
    one = RoomInfo(code="AB3K", mode="duel", members=("cat",), capacity=2, owner="cat")
    assert mm.room_mode_text(one) == "1대1"
    assert mm.room_mode_step(one, 1) == ("ffa", True)
    assert mm.room_mode_step(one, -1) is None                       # 맨 앞
    assert mm.room_mode_step(one, 1, ("team", True)) == ("team", False)   # 답을 기다리는 값에서 이어 감
    team = RoomInfo(code="AB3K", mode="team", members=("a", "b", "c"), capacity=4, owner="a",
                    friendly_fire=False)
    assert mm.room_mode_text(team) == "2대2 팀전 · 아군 피해 끔"
    assert mm.room_mode_step(team, 1) is None
    assert mm.room_mode_step(team, -1) == ("team", True)
    # 3명이면 1대1(2명)은 건너뛰고 4인 개인전에서 멈춘다
    ffa = RoomInfo(code="AB3K", mode="ffa", members=("a", "b", "c"), capacity=4, owner="a")
    assert mm.room_mode_step(ffa, -1) is None
    two = RoomInfo(code="AB3K", mode="ffa", members=("a", "b"), capacity=4, owner="a")
    assert mm.room_mode_step(two, -1) == ("duel", True)
    assert mm.room_team_colors("A팀") == (theme.TEAM_A, theme.TEAM_A_SOFT)
    assert mm.room_team_colors("B팀") == (theme.TEAM_B, theme.TEAM_B_SOFT)
    assert mm.room_team_colors("")[1] is None


def test_mmr_text_and_mode_rows():
    assert mm.mmr_text(1500) == "MMR 1500"
    assert mm.mmr_text(1500, 450).endswith("(배치 중)")
    row = mm.match_row(_rec(mode="ffa", place=2, mmr_delta=-12))
    assert row.detail.startswith("4인 개인전 2등 · ") and row.xp.endswith("MMR -12")
    custom = mm.match_row(_rec(mode="team", ranked=False))
    assert custom.detail.startswith("2대2 팀전 커스텀 · ")


def test_config_bgm_track_roundtrip_and_fallback(tmp_path):
    """고른 BGM이 설정 파일에 남고, 모르는 곡 이름은 기본 곡으로 돌아간다."""
    from client import audio
    p = tmp_path / "client.json"
    second = audio.bgm_names()[1]
    cfg = mm.ClientConfig(bgm_track=second)
    assert cfg.save(p)
    assert mm.ClientConfig.load(p).bgm_track == second
    p.write_text(json.dumps({"bgm_track": "없는 곡"}), encoding="utf-8")
    assert mm.ClientConfig.load(p).bgm_track == audio.BGM
    assert mm.ClientConfig().bgm_track == audio.BGM


def test_step_track_wraps_and_follows_list():
    """설정 화면 배경 음악 화살표: 곡 목록이 늘어나도 그대로 돈다."""
    names = ["a", "b", "c"]
    assert mm.step_track(names, "a", 1) == "b"
    assert mm.step_track(names, "c", 1) == "a"
    assert mm.step_track(names, "a", -1) == "c"
    assert mm.step_track(names, "zzz", 1) == "a"
    assert mm.step_track([], "a", 1) == "a"


def test_server_text_hides_address():
    """S-055: 플레이어 화면에는 서버 종류만, IP와 포트는 개발 모드에서만."""
    cfg = mm.ClientConfig(host="43.201.115.25", port=7777, target="ec2")
    assert mm.server_text(cfg) == "온라인 서버 (EC2)"
    assert "43.201.115.25" not in mm.server_text(cfg)
    assert mm.server_text(cfg, dev=True).endswith("43.201.115.25:7777")
    local = mm.ClientConfig(host="127.0.0.1", port=7777, target="local")
    assert mm.server_text(local) == "로컬 서버 (이 PC)"
    old = mm.ClientConfig(host="127.0.0.1", port=7777)      # target 없는 예전 설정 파일
    assert mm.server_text(old) == "로컬 서버 (이 PC)"


def test_config_ai_choice_roundtrip_and_clamp(tmp_path):
    """AI 대전에서 고른 레벨과 난이도를 기억한다 (18). 틀린 값은 기본값으로."""
    path = tmp_path / "client.json"
    cfg = mm.ClientConfig(ai_level=3, ai_difficulty="hard")
    cfg.save(path)
    back = mm.ClientConfig.load(path)
    assert (back.ai_level, back.ai_difficulty) == (3, "hard")
    path.write_text(json.dumps({"ai_level": 9, "ai_difficulty": "impossible"}), encoding="utf-8")
    back = mm.ClientConfig.load(path)
    assert (back.ai_level, back.ai_difficulty) == (5, "normal")


def test_ai_difficulty_names_match_core():
    """메뉴의 난이도 목록과 core.ai의 목록이 같다 (메뉴는 core.ai를 import하지 않으므로 따로 확인)."""
    from core import ai
    assert mm.AI_DIFFICULTIES == ai.DIFFICULTIES
    assert mm.AI_DIFFICULTY_NAMES == ai.DIFFICULTY_NAMES
    for key in mm.AI_DIFFICULTIES:
        for level in range(1, 6):
            assert mm.ai_difficulty_text(key, level).startswith(mm.AI_DIFFICULTY_NAMES[key])
    assert "휘는" not in mm.ai_difficulty_text("hard", 2) and "휘는" in mm.ai_difficulty_text("hard", 4)


def test_preview_choice_roundtrip_and_text(tmp_path):
    """오프라인·AI 대전 궤적 미리보기 방식 (S-063): 기억하고, 틀린 값은 "auto"로, 설명은 레벨을 따른다."""
    from client import input_panel
    path = tmp_path / "client.json"
    mm.ClientConfig(local_preview="none", ai_preview="topdown").save(path)
    back = mm.ClientConfig.load(path)
    assert (back.local_preview, back.ai_preview) == ("none", "topdown")
    path.write_text(json.dumps({"local_preview": "x", "ai_preview": 3}), encoding="utf-8")
    back = mm.ClientConfig.load(path)
    assert (back.local_preview, back.ai_preview) == ("auto", "auto")
    # 메뉴 키와 게임 화면의 방식 표가 같다 ("auto" 빼고)
    assert set(mm.PREVIEW_CHOICES) - {"auto"} == set(input_panel.PREVIEW_RATIOS)
    assert set(mm.PREVIEW_NAMES) == set(mm.PREVIEW_CHOICES)
    for level in range(1, 6):
        real = input_panel.preview_mode(level)[0]
        assert mm.PREVIEW_NAMES[real] in mm.preview_text("auto", level)
        for key in mm.PREVIEW_CHOICES[1:]:
            assert mm.preview_text(key, level)


def test_config_keeps_mute_in_background(tmp_path):
    """"백그라운드에서 소리 끄기"는 기본 켜짐이고, 끈 값은 파일에 저장돼 다음 실행에도 남는다 (B-022).
    예전 파일(키 없음)은 기본값 켜짐으로 읽는다."""
    p = tmp_path / "c.json"
    assert mm.ClientConfig().mute_in_background is True
    cfg = mm.ClientConfig(nickname="a", mute_in_background=False)
    cfg.save(p)
    assert mm.ClientConfig.load(p).mute_in_background is False
    p.write_text('{"nickname": "a"}', encoding="utf-8")
    assert mm.ClientConfig.load(p).mute_in_background is True


def test_dev_players_model():
    """플레이어 조회·조정 화면 (S-067): 표 한 줄 글, MMR 입력 검사, 쪽 안내."""
    from client import menu_model as m
    from core.protocol import DevPlayerRow
    from net import db
    assert m.DEV_MMR_MAX == db.MMR_MAX                    # 클라이언트 검사와 호스트 검사가 같은 범위
    row = DevPlayerRow("alpha", 3, 400, 1800, 420, False, True, 7, "2026-12-01T00:00:00Z")
    assert m.dev_row_cols(row) == ("alpha", "Lv3", "400", "1800*", "7", "계정")   # *: 배치 중
    row = DevPlayerRow("UNICUS", 5, 1200, 1500, 200, True, True, 0, "")
    assert m.dev_row_cols(row)[3:] == ("1500", "0", "개발자")
    assert m.dev_row_cols(DevPlayerRow("g1", 1, 0, 1500, 500, False, False, 0, ""))[-1] == "손님"
    assert m.dev_mmr_value(" 2100 ") == 2100 and m.dev_mmr_value("0") == 0
    for bad in ("", "-5", "12.5", "abc", str(m.DEV_MMR_MAX + 1)):
        assert isinstance(m.dev_mmr_value(bad), str), bad
    assert m.dev_page_text(0, 10, 41) == "1~10 / 전체 41명"
    assert m.dev_page_text(40, 1, 41) == "41~41 / 전체 41명"
    assert m.dev_page_text(0, 0, 0) == "찾은 플레이어 없음"


def test_leave_reason():
    """상대가 나가서 끝난 판의 결과 창 사유 (S-077)."""
    # 1대1: 상대(1)가 나가 내가(0) 이김
    assert mm.leave_reason({1}, 0, 0) == "상대방이 나갔습니다"
    # 나간 사람이 없거나, 무승부거나, 핫시트(my_id None)면 사유 없음
    assert mm.leave_reason(set(), 0, 0) == ""
    assert mm.leave_reason({1}, None, 0) == ""
    assert mm.leave_reason({1}, 0, None) == ""
    # 4인 개인전: 마지막 남은 상대가 나가 1등
    assert mm.leave_reason({3}, 2, 2) == "상대방이 나갔습니다"
    # 4인 개인전: 내가 진 판에서 남이 나간 것은 내 사유가 아님
    assert mm.leave_reason({3}, 2, 0) == ""
    # 2대2: 팀 (0,0,1,1). 상대 팀 마지막 사람이 나가 우리 팀 승리
    teams = (0, 0, 1, 1)
    assert mm.leave_reason({3}, 0, 1, teams) == "상대 팀이 나갔습니다"
    # 2대2: 내 팀원이 나가 우리 팀 패배
    assert mm.leave_reason({1}, 2, 0, teams) == "팀원이 나갔습니다"
    # 2대2: 진 팀의 다른 사람(3) 입장에서도 팀원(2)이 나간 것
    assert mm.leave_reason({2}, 0, 3, teams) == "팀원이 나갔습니다"
    # 2대2: 나 자신이 나간 기록은 팀원 탓이 아님 (나간 사람은 결과 창을 보지 않지만 안전하게)
    assert mm.leave_reason({3}, 0, 3, teams) == ""
