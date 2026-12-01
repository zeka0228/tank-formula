"""Ursina 입력칸에 게임 안 한글 조합기를 붙인다 (S-064). 담당: 에이전트 D.

게임 창에는 Windows 입력기가 없으므로 (B-008) 한글 모드에서는 이 클래스가 영문 글자 이벤트를 가로채
client/hangul.py의 두벌식 조합기로 바꾼 뒤 입력칸 글을 직접 고친다.

- 한글 모드가 꺼져 있으면 원래 입력칸과 똑같이 동작한다.
- 조합 중인 음절은 입력칸에 이미 들어가 있고, 다음 자모가 오면 그 글자를 바꿔 쓴다.
- Backspace는 조합 중이면 자모 하나만 지운다. 화살표, Home/End, 클릭, 숫자, 기호, 띄어쓰기는 조합을 끝낸다.
- Ursina 입력칸의 기본 글꼴(VeraMono)에는 한글이 없어 네모로 보인다. 그래서 이 칸만 한글 글꼴(기본 글꼴)로
  그리고, 글자 폭이 일정하지 않으므로 커서를 실제 글 폭에 맞춰 따로 그린다 (Ursina 커서는 고정 폭 가정).
"""

from __future__ import annotations

import copy

from client.hangul import Composer, jamo_for_key

# 조합 중인 음절을 확정시키는 키 (이 키들은 원래 입력칸 동작도 그대로 한다)
END_KEYS = {"left arrow", "right arrow", "up arrow", "down arrow", "home", "end", "delete", "enter", "tab",
            "escape", "left mouse down"}
BACKSPACE_KEYS = ("backspace", "backspace hold")


class HangulField:
    """InputField 하나에 붙는 한글 입력. on이 True면 영문 글자를 두벌식 한글로 조합한다."""

    def __init__(self, field, limit: int, text_scale: float = 1.0) -> None:
        from ursina import Entity, Text

        self.field = field
        self.tf = field.text_field
        tf = self.tf
        # 한글이 있는 기본 글꼴로 그린다 (setup_korean_font가 Text.default_font를 한글 글꼴로 바꿔 둔다)
        self.font_name = Text.default_font
        tf.text_entity.font = self.font_name
        tf.text_entity.scale *= text_scale
        self.text_scale = text_scale
        # Ursina 커서는 '글자 수 × 고정 폭' 자리에 그려지므로 숨기고, 실제 글 폭 자리에 새 커서를 그린다
        self.caret = Entity(parent=tf.cursor_parent, model="cube", color=tf.cursor.color, origin=(-0.5, -0.5),
                            scale=(0.1, 1, 0), enabled=False)
        field.caret_entity = self.caret   # textfit.follow_cursor가 이 커서를 따라 글을 민다
        tf.cursor.scale_x = 0          # 색만 투명하게 하면 흐린 선이 남아서 폭을 0으로 한다
        self._caret_key = None
        self._watch = Entity(parent=field)
        self._watch.update = self._update_caret
        self.limit = limit                 # 입력칸 글자 수 상한 (조합 결과가 넘치면 그 자모는 버린다)
        self.on = False
        self.comp = Composer()
        self._orig_text_input = self.tf.text_input
        self._orig_input = self.tf.input
        self.tf.text_input = self._text_input
        self.tf.input = self._input

    def text_width(self, s: str) -> float:
        """s를 이 칸 글꼴로 그렸을 때 폭 (Ursina 커서 단위 = 고정 폭 글자 하나).

        앞뒤 띄어쓰기도 폭에 넣으려고 양쪽에 '|'를 붙여 재고 '||' 폭을 뺀다.
        """
        from ursina import Text

        if not s:
            return 0.0
        font = self.font_name
        w = Text.get_width("|" + s + "|", font=font) - Text.get_width("||", font=font)
        return w * self.text_scale / self.tf.character_width

    def _update_caret(self) -> None:
        """매 프레임: 원래 커서가 보일 때만 새 커서를 글 폭 자리에 보인다. 글이나 커서가 바뀔 때만 다시 잰다."""
        tf = self.tf
        self.caret.enabled = bool(tf.cursor.enabled and tf.active)
        if not self.caret.enabled:
            return
        x, y = int(tf.cursor.x), int(tf.cursor.y)
        lines = tf.text.split("\n")
        line = lines[y] if y < len(lines) else ""
        key = (line, x, y)
        if key != self._caret_key:
            self._caret_key = key
            self.caret.x = self.text_width(line[:x])
            self.caret.y = y

    def set_mode(self, on: bool) -> None:
        """한글/영문 모드를 바꾼다. 조합 중이던 음절은 그대로 확정한다."""
        self.comp.reset()
        self.on = bool(on)

    # 글자 이벤트 ---------------------------------------------------------------
    def _text_input(self, key: str) -> None:
        tf = self.tf
        if not tf.active:
            return
        jamo = jamo_for_key(key) if self.on else None
        if jamo is None:
            self.comp.reset()             # 숫자, 기호, 띄어쓰기: 조합을 끝내고 원래대로 넣는다
            self._orig_text_input(key)
            return
        if tf.selection and tf.selection[0] != tf.selection[1]:
            tf.delete_selected()          # 고른 글이 있으면 지우고 새로 시작 (원래 입력칸과 같음)
            self.comp.reset()
        before = copy.deepcopy(self.comp)
        old = self.comp.preedit if self.comp.composing else ""
        committed, pre = self.comp.feed(jamo)
        if not self._replace(len(old), committed + pre):
            self.comp = before            # 글자 수 상한을 넘으면 이 자모는 없던 일로 한다

    # 키 이벤트 -----------------------------------------------------------------
    def _input(self, key: str):
        tf = self.tf
        if tf.active and self.comp.composing and key in BACKSPACE_KEYS \
                and not (tf.selection and tf.selection[0] != tf.selection[1]):
            old = self.comp.preedit
            new = self.comp.backspace() or ""
            self._replace(len(old), new)
            if not new:
                self.comp.reset()
            return True                   # 원래 Backspace(글자 하나 지우기)는 하지 않는다
        if key in END_KEYS:
            self.comp.reset()
        return self._orig_input(key)

    def _replace(self, n_before: int, s: str) -> bool:
        """커서 바로 앞 n_before 글자를 s로 바꾸고 커서를 s 뒤로 옮긴다. 상한을 넘으면 바꾸지 않고 False."""
        tf = self.tf
        x, y = int(tf.cursor.x), int(tf.cursor.y)
        lines = tf.text.split("\n")
        line = lines[y] if y < len(lines) else ""
        start = max(0, x - n_before)
        new_line = line[:start] + s + line[x:]
        if len(new_line) > self.limit and len(new_line) > len(line):
            return False
        lines[y] = new_line
        tf.text = "\n".join(lines)
        tf.cursor.x, tf.cursor.y = start + len(s), y
        tf.render()
        return True
