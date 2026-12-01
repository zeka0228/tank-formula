"""긴 글자가 칸 밖으로 넘치지 않게 하는 도우미 (B-021).

닉네임(16자), 소개(40자), 퀵슬롯 식(80자)처럼 길이가 사람마다 다른 글은 정해 둔 칸보다 길어질 수 있다.
그대로 두면 옆 글자나 버튼 위로 넘쳐 겹친다. 여기서는 세 가지 방법을 쓴다.

- fit_text: 글 한 줄을 칸 너비에 맞춘다. 먼저 글자 크기를 조금 줄이고 (최소 min_ratio배까지),
  그래도 길면 뒤를 잘라 "…"를 붙인다. 이름처럼 짧은 글은 줄이기만으로 대개 다 보인다.
- clip_field: 입력칸 글자가 입력칸 상자 밖으로 그려지지 않게 잘라 낸다 (Panda3D scissor).
- follow_cursor: 입력 중인 칸은 커서가 보이도록 글을 왼쪽으로 민다 (가로 스크롤).
  입력을 마치면 다시 처음부터 보인다.

shorten은 Ursina 없이 돌아가는 순수 함수라 tests/test_textfit.py가 바로 검사한다.
"""

from __future__ import annotations

from typing import Callable

ELLIPSIS = "…"


def shorten(text: str, fits: Callable[[str], bool]) -> str:
    """fits(글)이 True가 되는 가장 긴 '앞부분 + …'를 돌려준다. 원래 글이 맞으면 그대로.

    fits는 글 하나를 받아 칸에 들어가는지 알려 주는 함수 (화면에서는 글자 폭을 재고, 테스트에서는 글자 수).
    한 글자 + …도 안 맞으면 …만 돌려준다. 여러 줄 글은 줄마다 따로 자른다.
    """
    if "\n" in text:
        return "\n".join(shorten(line, fits) for line in text.split("\n"))
    if fits(text):
        return text
    # 앞에서부터 몇 글자를 남길지 이분 탐색 (글자 폭은 글자 수에 따라 늘기만 한다)
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(text[:mid].rstrip() + ELLIPSIS):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ELLIPSIS


# ---------------------------------------------------------------------------
# Ursina 화면 요소 (ursina는 함수 안에서 불러, shorten만 쓰는 테스트는 ursina 없이 돈다)
# ---------------------------------------------------------------------------


def ui_width(t, text: str | None = None) -> float:
    """Text가 화면(UI 좌표)에서 차지하는 너비. text를 주면 그 글로 바꿨을 때의 너비.

    Ursina의 Text.width는 글자 크기(scale)를 곱하지 않은 값이라 실제 크기 비율을 곱한다.
    """
    from ursina import camera
    if text is not None and text != t.text:
        old = t.text
        t.text = text
        w = t.width
        t.text = old
    else:
        w = t.width
    return w * t.world_scale_x / camera.ui.world_scale_x


def fit_text(t, max_w: float, min_ratio: float = 0.75, text: str | None = None):
    """Text 한 줄(또는 여러 줄)을 너비 max_w(UI 단위) 안에 넣는다.

    1) 원래 크기로 맞으면 그대로. 2) 아니면 크기를 min_ratio배까지 줄인다.
    3) 그래도 길면 줄인 크기에서 뒤를 잘라 "…"를 붙인다.
    text를 주면 그 글로 바꾼 뒤 맞춘다. 원래 크기는 t.fit_base_scale에 기억해 두어,
    글이 바뀌어 다시 맞출 때 점점 작아지지 않는다.
    """
    if text is None:
        text = getattr(t, "fit_full_text", None)
        if text is None or not t.text.endswith(ELLIPSIS):
            text = t.text
    base = getattr(t, "fit_base_scale", None)
    if base is None:
        base = (t.scale_x, t.scale_y)
        t.fit_base_scale = base
    t.fit_full_text = text            # 잘리기 전 글 (테스트와 다시 맞출 때 쓴다)
    t.scale = (base[0], base[1], 1)
    t.text = text
    if not text or max_w <= 0:
        return t
    w = ui_width(t)
    if w <= max_w:
        return t
    ratio = max(min_ratio, max_w / w)
    t.scale = (base[0] * ratio, base[1] * ratio, 1)
    if ui_width(t) <= max_w:
        return t
    t.text = shorten(text, lambda s: ui_width(t, s) <= max_w)
    return t


def clip_field(field) -> None:
    """InputField의 글자가 입력칸 상자(가운데 기준 -0.5~0.5) 밖으로 그려지지 않게 잘라 낸다.

    Panda3D의 scissor는 화면에 그릴 때 사각형 밖을 버린다. 상자 좌표를 입력칸 기준으로 주므로
    입력칸이 움직여도 같이 따라간다. 커서와 선택 표시도 text_field 아래라 같이 잘린다.
    """
    from panda3d.core import Point3
    field.text_field.setScissor(field, Point3(-0.5, -0.5, 0), Point3(0.5, 0.5, 0))


def follow_cursor(field, margin: float = 0.04) -> None:
    """입력 중인 칸이면 커서가 상자 안에 보이도록 글을 가로로 민다. 입력 중이 아니면 처음으로 되돌린다.

    margin은 상자 양 끝에서 남겨 둘 여유 (입력칸 너비 1 기준). 매 프레임 불러도 가볍다.
    마우스로 누른 자리 계산은 Ursina가 text_entity 위치 기준으로 하므로 밀어도 맞게 동작한다.
    """
    tf = field.text_field
    sp = tf.scroll_parent
    if not field.active:
        if sp.x != 0:
            sp.x = 0
        return
    if tf.cursor.x == 0:                                 # 맨 앞이면 밀린 것 없이 처음부터
        sp.x = 0
        return
    # 한글 입력칸(client/hangul_field.py)은 글 폭에 맞춘 커서를 따로 그리므로 그 커서를 따라간다 (S-064)
    cursor = getattr(field, "caret_entity", None) or tf.cursor
    cx = cursor.get_position(relative_to=field).x      # 입력칸 기준 커서 x (상자는 -0.5~0.5)
    k = field.world_scale_x / tf.world_scale_x           # 입력칸 단위 → text_field 단위
    right, left = 0.5 - margin, -0.5 + margin
    if cx > right:
        sp.x -= (cx - right) * k
    elif cx < left and sp.x < 0:
        sp.x = min(0.0, sp.x + (left - cx) * k)
