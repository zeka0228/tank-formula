"""게임 안 한글 조합기 (두벌식). 담당: 에이전트 D.

게임 창은 Windows 입력기를 떼어 두었다 (B-008: 입력기가 붙어 있으면 Panda3D가 글자 이벤트를 만들지 않아
수식칸이 막혔다). 그래서 한 줄 소개처럼 한글을 받아야 하는 칸은 입력기 대신 이 모듈이 영문 자판 글자
(r, k, s ...)를 두벌식 자모로 바꾸고 음절로 조합한다.

- 순수 파이썬이라 Ursina 없이 테스트할 수 있다 (tests/test_hangul.py).
- Composer는 지금 조합 중인 한 음절만 들고 있다. feed()는 (확정된 글, 조합 중인 글)을 돌려준다.
- Backspace는 Windows 입력기처럼 조합 중인 음절에서 자모 하나만 지운다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 두벌식 자판: 영문 소문자 → 한글 호환 자모. Shift가 필요한 쌍자음과 ㅒ, ㅖ는 대문자로 적는다
DUBEOLSIK = {
    "q": "ㅂ", "w": "ㅈ", "e": "ㄷ", "r": "ㄱ", "t": "ㅅ", "y": "ㅛ", "u": "ㅕ", "i": "ㅑ", "o": "ㅐ", "p": "ㅔ",
    "a": "ㅁ", "s": "ㄴ", "d": "ㅇ", "f": "ㄹ", "g": "ㅎ", "h": "ㅗ", "j": "ㅓ", "k": "ㅏ", "l": "ㅣ",
    "z": "ㅋ", "x": "ㅌ", "c": "ㅊ", "v": "ㅍ", "b": "ㅠ", "n": "ㅜ", "m": "ㅡ",
    "Q": "ㅃ", "W": "ㅉ", "E": "ㄸ", "R": "ㄲ", "T": "ㅆ", "O": "ㅒ", "P": "ㅖ",
}

# 유니코드 한글 음절 = 0xAC00 + (초성 * 21 + 중성) * 28 + 종성
CHOSEONG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNGSEONG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONGSEONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"   # 0번은 받침 없음

# 두 번 쳐서 합쳐지는 모음과 겹받침
VOWEL_PAIRS = {("ㅗ", "ㅏ"): "ㅘ", ("ㅗ", "ㅐ"): "ㅙ", ("ㅗ", "ㅣ"): "ㅚ", ("ㅜ", "ㅓ"): "ㅝ", ("ㅜ", "ㅔ"): "ㅞ",
               ("ㅜ", "ㅣ"): "ㅟ", ("ㅡ", "ㅣ"): "ㅢ"}
FINAL_PAIRS = {("ㄱ", "ㅅ"): "ㄳ", ("ㄴ", "ㅈ"): "ㄵ", ("ㄴ", "ㅎ"): "ㄶ", ("ㄹ", "ㄱ"): "ㄺ", ("ㄹ", "ㅁ"): "ㄻ",
               ("ㄹ", "ㅂ"): "ㄼ", ("ㄹ", "ㅅ"): "ㄽ", ("ㄹ", "ㅌ"): "ㄾ", ("ㄹ", "ㅍ"): "ㄿ", ("ㄹ", "ㅎ"): "ㅀ",
               ("ㅂ", "ㅅ"): "ㅄ"}
FINAL_SPLIT = {v: k for k, v in FINAL_PAIRS.items()}   # 겹받침 뒤에 모음이 오면 뒤 자음이 다음 음절로 간다

# 한 줄 소개 등에 쓸 수 있는 한글: 완성형 음절 전체와 호환 자모 (ㄱ~ㅣ)
HANGUL_CHARS = "".join(chr(c) for c in range(0xAC00, 0xD7A4)) + "".join(chr(c) for c in range(0x3131, 0x3164))


def jamo_for_key(ch: str) -> str | None:
    """영문 글자 하나를 두벌식 자모로. 쌍자음 자리가 아닌 대문자(Caps Lock)는 소문자와 같게 본다."""
    if len(ch) != 1 or not ch.isascii() or not ch.isalpha():
        return None
    return DUBEOLSIK.get(ch) or DUBEOLSIK.get(ch.lower())


def is_vowel(j: str) -> bool:
    return j in JUNGSEONG


def compose(cho: str | None, jung: str | None, jong: str | None) -> str:
    """자모 셋을 글자 하나로. 초성이나 중성 하나만 있으면 그 자모를 그대로 보인다."""
    if cho and jung:
        return chr(0xAC00 + (CHOSEONG.index(cho) * 21 + JUNGSEONG.index(jung)) * 28
                   + (JONGSEONG.index(jong) if jong else 0))
    return cho or jung or ""


@dataclass
class Composer:
    """조합 중인 한 음절. keys는 이 음절을 만든 자모들 (Backspace에서 하나씩 되돌리려고 둔다)."""

    cho: str | None = None
    jung: str | None = None
    jong: str | None = None
    keys: list[str] = field(default_factory=list)

    @property
    def preedit(self) -> str:
        """조합 중인 글 (0자 또는 1자). 입력칸에는 확정된 글 뒤에 이 글자가 이미 들어가 있다."""
        return compose(self.cho, self.jung, self.jong)

    @property
    def composing(self) -> bool:
        return bool(self.keys)

    def reset(self) -> None:
        """조합을 끝낸다 (입력칸의 글자는 그대로 확정된다)."""
        self.cho = self.jung = self.jong = None
        self.keys = []

    def _start(self, jamo: str) -> None:
        self.reset()
        self._add(jamo)

    def feed(self, jamo: str) -> tuple[str, str]:
        """자모 하나를 넣는다. (이번에 확정되어 조합에서 빠진 글, 새로 조합 중인 글)을 돌려준다.

        입력칸에서는 '지금까지 조합 중이던 글자'를 지우고 그 자리에 확정 글 + 새 조합 글을 넣으면 된다.
        """
        before = self.preedit
        if self._add(jamo):
            return "", self.preedit
        # 이 음절에 붙지 않는다: 지금 음절을 확정하고 새 음절을 시작한다
        if is_vowel(jamo) and self.jong:
            # 받침 + 모음: 받침(겹받침이면 뒤 자음)이 다음 음절의 초성으로 넘어간다 (갑 + ㅏ → 가바)
            first, moved = FINAL_SPLIT.get(self.jong, (None, self.jong))
            self.jong = first
            committed = self.preedit
            self.reset()
            self._add(moved)
            self._add(jamo)
            return committed, self.preedit
        self._start(jamo)
        return before, self.preedit

    def _add(self, jamo: str) -> bool:
        """지금 음절에 자모를 붙여 본다. 붙으면 True (상태가 바뀜), 아니면 False (상태 그대로)."""
        if is_vowel(jamo):
            if self.jong:
                return False
            if self.jung is None:
                self.jung = jamo                  # 초성 뒤 모음, 또는 모음 하나만
            elif (self.jung, jamo) in VOWEL_PAIRS:
                self.jung = VOWEL_PAIRS[(self.jung, jamo)]   # ㅗ + ㅏ → ㅘ
            else:
                return False
        else:
            if self.cho is None and self.jung is None:
                self.cho = jamo
            elif self.cho is None or self.jung is None:
                return False                      # 자음만 둘, 또는 모음 하나 뒤 자음: 새 음절
            elif self.jong is None:
                if jamo not in JONGSEONG:
                    return False                  # ㄸ, ㅃ, ㅉ은 받침이 될 수 없다
                self.jong = jamo
            elif (self.jong, jamo) in FINAL_PAIRS:
                self.jong = FINAL_PAIRS[(self.jong, jamo)]   # ㄹ + ㄱ → ㄺ
            else:
                return False
        self.keys.append(jamo)
        return True

    def backspace(self) -> str | None:
        """조합 중인 음절에서 자모 하나를 지운다. 새 조합 글을 돌려준다 (조합 중이 아니면 None)."""
        if not self.keys:
            return None
        keys = self.keys[:-1]
        self.reset()
        for j in keys:                            # 남은 자모로 처음부터 다시 조합 (한 음절 안이라 확정되지 않는다)
            self._add(j)
        return self.preedit


def type_keys(text: str) -> str:
    """영문 자판 글자열을 두벌식으로 친 결과 (테스트와 설명용). 영문이 아닌 글자는 그대로 두고 조합을 끊는다."""
    out, c = [], Composer()
    for ch in text:
        j = jamo_for_key(ch)
        if j is None:
            out.append(c.preedit)
            c.reset()
            out.append(ch)
            continue
        committed, _ = c.feed(j)
        out.append(committed)
    out.append(c.preedit)
    return "".join(out)
