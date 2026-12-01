"""판 설정 (S-068): 고를 수 있는 값, 맞추기, 화살표 한 칸, 글자."""

from core import match_settings as ms
from core.match_settings import MatchSettings


def test_clamp_snaps_to_choices_and_level_cap():
    s = ms.clamp(MatchSettings(level=5, turn_time=1, cost_cap=1000, fuel=-3, hp=120), max_level=3)
    assert s == MatchSettings(level=3, turn_time=20, cost_cap=80, fuel=0, hp=100)
    # 자동(0)은 레벨 상한과 상관없이 그대로
    assert ms.clamp(MatchSettings(level=0), max_level=1).level == 0


def test_step_moves_one_choice_and_stops_at_ends():
    s = MatchSettings()
    assert ms.step(s, "turn_time", 1).turn_time == 90
    assert ms.step(s, "turn_time", -1).turn_time == 45
    assert ms.step(MatchSettings(hp=300), "hp", 1).hp == 300
    assert ms.step(MatchSettings(fuel=0), "fuel", -1).fuel == 0
    # 레벨은 모두가 연 레벨까지만
    assert ms.step(MatchSettings(level=2), "level", 1, max_level=2).level == 2
    assert ms.step(MatchSettings(level=0), "level", 1, max_level=2).level == 1


def test_resolve_level_and_texts():
    assert ms.resolve_level(MatchSettings(), 3) == 3
    assert ms.resolve_level(MatchSettings(level=2), 3) == 2
    assert ms.value_text("level", 0, 2) == "자동 (Lv 2)"
    assert ms.value_text("cost_cap", 0, 3) == "레벨 기본 (22)"
    assert ms.value_text("turn_time", 45) == "45초"
    assert ms.value_text("fuel", 0) == "0 (이동 없음)"
