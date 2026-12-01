"""게임 안 두벌식 한글 조합기 (S-064, client/hangul.py) 테스트."""

import pytest

from client import hangul, winime
from client.hangul import Composer, jamo_for_key, type_keys


@pytest.mark.parametrize("keys, want", [
    ("dkssudgktpdy", "안녕하세요"),
    ("gksrmf", "한글"),
    ("dhkswjs", "완전"),          # ㅗ + ㅏ → ㅘ
    ("dmlwk", "의자"),            # ㅡ + ㅣ → ㅢ
    ("qkfqrl", "밟기"),           # 겹받침 ㄼ 뒤 모음: ㄱ이 다음 음절로
    ("rkqtsk", "값나"),           # ㅂ + ㅅ → ㅄ, 그다음 ㄴ은 새 음절
    ("ekfr dlf", "닭 일"),        # 띄어쓰기는 조합을 끝낸다
    ("Rhcl", "꼬치"),             # Shift + r → ㄲ
    ("EOrk", "떄가"),             # ㄸ + ㅒ
    ("tkfka", "사람"),            # 받침 ㅁ + ㅏ → 다음 음절 초성
    ("abc123", "뮻123"),          # 숫자는 그대로
    ("zzz", "ㅋㅋㅋ"),            # 자음만 치면 자모 그대로
    ("SKGK", "나하"),             # Caps Lock 대문자는 소문자와 같다 (쌍자음 자리 제외)
])
def test_type_keys(keys, want):
    assert type_keys(keys) == want


def test_double_consonant_cannot_be_final():
    # ㄸ, ㅃ, ㅉ은 받침이 될 수 없어서 새 음절이 된다
    assert type_keys("rkE") == "가ㄸ"
    assert type_keys("rkR") == "갂"


def test_feed_returns_committed_and_preedit():
    c = Composer()
    assert c.feed("ㄱ") == ("", "ㄱ")
    assert c.feed("ㅏ") == ("", "가")
    assert c.feed("ㅂ") == ("", "갑")
    assert c.feed("ㅏ") == ("가", "바")   # 받침이 다음 음절로 넘어가며 '가'가 확정
    assert c.feed("ㄱ") == ("", "박")
    assert c.feed("ㄱ") == ("박", "ㄱ")   # ㄱㄱ은 겹받침이 아니다


def test_backspace_removes_one_jamo():
    c = Composer()
    for j in "ㄷㅗㅏㄹㄱ":
        c.feed(j)
    assert c.preedit == "돩"
    assert c.backspace() == "돨"
    assert c.backspace() == "돠"
    assert c.backspace() == "도"
    assert c.backspace() == "ㄷ"
    assert c.backspace() == ""
    assert c.backspace() is None and not c.composing


def test_jamo_for_key_ignores_non_letters():
    assert jamo_for_key("r") == "ㄱ" and jamo_for_key("R") == "ㄲ" and jamo_for_key("K") == "ㅏ"
    for ch in ("1", " ", ".", "가", "", "rk"):
        assert jamo_for_key(ch) is None


def test_hangul_chars_cover_syllables_and_jamo():
    s = set(hangul.HANGUL_CHARS)
    assert {"가", "힣", "ㄱ", "ㅣ", "ㅄ"} <= s and "a" not in s and len(s) == 11172 + 51


def test_hangul_key_down_reads_key_state():
    class FakeUser32:
        def __init__(self, state):
            self.state, self.asked = state, []

        def GetAsyncKeyState(self, vk):
            self.asked.append(vk)
            return self.state

    u = FakeUser32(-32768 & 0xFFFF)          # 최상위 비트 = 눌려 있음
    assert winime.hangul_key_down(user32=u) is True and u.asked == [0x15]
    assert winime.hangul_key_down(user32=FakeUser32(1)) is False     # 지난번 이후 눌린 적만 있음

    class Broken:
        def GetAsyncKeyState(self, vk):
            raise OSError("x")
    assert winime.hangul_key_down(user32=Broken()) is False
