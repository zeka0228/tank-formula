"""이전 기록과 퀵슬롯 데이터 (client/formula_book.py, S-049). ursina 없이 돈다."""

from __future__ import annotations

import json

from client import formula_book as fb


def T(x: str, y: str, z: str = "") -> dict[str, str]:
    return {"x": x, "y": y, "z": z}


def test_history_newest_first_and_dedupe(tmp_path):
    p = tmp_path / "h.json"
    h = fb.ShotHistory(p)
    h.add(T("20*t", "5*t"), 1, "지형", when="2026-12-01T10:00:00")
    h.add(T("21*t", "5*t"), 1, "명중 · 피해 20", when="2026-12-01T10:01:00")
    # 공백만 다른 같은 식은 새로 쌓지 않고 맨 위로 올라가며 결과가 바뀐다
    h.add(T("20 * t", "5*t"), 2, "명중 · 피해 30", when="2026-12-01T10:02:00")
    assert [s.x for s in h.items] == ["20 * t", "21*t"]
    assert h.items[0].note == "명중 · 피해 30" and h.items[0].level == 2
    # 파일에 남고 다시 읽힌다
    again = fb.ShotHistory.load(p)
    assert again.items == h.items


def test_history_limit_and_blank(tmp_path):
    h = fb.ShotHistory(tmp_path / "h.json", limit=5)
    for i in range(8):
        h.add(T(f"{i}*t", "1"), 1)
    assert len(h.items) == 5 and h.items[0].x == "7*t" and h.items[-1].x == "3*t"
    assert h.add(T("", "", "3"), 1) is None          # x, y가 비면 남기지 않는다
    assert len(h.items) == 5
    h.clear()
    assert fb.ShotHistory.load(tmp_path / "h.json").items == []


def test_history_load_broken_files(tmp_path):
    p = tmp_path / "h.json"
    assert fb.ShotHistory.load(p).items == []                   # 파일 없음
    p.write_text("{not json", encoding="utf-8")
    assert fb.ShotHistory.load(p).items == []                   # 깨진 파일
    p.write_text(json.dumps([{"x": "t", "y": 3}, "junk", {"x": "", "y": ""},
                             {"x": "2*t", "y": "1", "level": True}]), encoding="utf-8")
    items = fb.ShotHistory.load(p).items
    # y가 숫자인 항목은 y를 빈 값("0")으로, 빈 식과 문자열은 버린다, level이 bool이면 1
    assert [(s.x, s.y, s.level) for s in items] == [("t", "0", 1), ("2*t", "1", 1)]


def test_history_without_path_does_not_write(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    h = fb.ShotHistory(path=None)
    h.add(T("t", "t"), 1)
    assert h.items and not list(tmp_path.iterdir())


def test_quick_slots_roundtrip(tmp_path):
    p = tmp_path / "q.json"
    q = fb.QuickSlots(p)
    assert q.filled() == 0 and len(q.slots) == fb.SLOT_COUNT == 7
    q.set(0, T("20*t", "15*t - 5*t**2"))
    q.set(6, T("18*t", "12*t", "2*sin(t)"))
    q.set(3, T("", ""))                              # 빈 칸
    assert q.save()
    again = fb.QuickSlots.load(p)
    assert again.filled() == 2
    assert again.get(0).texts() == {"x": "20*t", "y": "15*t - 5*t**2", "z": "0"}
    assert again.get(6).z == "2*sin(t)" and again.get(3) is None
    q.set(0, T("", ""))
    assert q.get(0) is None
    try:
        q.set(7, T("t", "t"))
    except IndexError:
        pass
    else:
        raise AssertionError("8번째 칸은 없다")


def test_quick_slots_extra_and_long(tmp_path):
    p = tmp_path / "q.json"
    long = "t+" * 60 + "t"
    p.write_text(json.dumps([{"x": long, "y": "1"}] + [None] * 9), encoding="utf-8")
    q = fb.QuickSlots.load(p)
    assert len(q.slots) == 7 and len(q.get(0).x) == fb.FORMULA_MAX


def test_load_result_z_lock():
    s = fb.SavedShot("20*t", "5*t", "3*cos(t)")
    texts, msg = fb.load_result(s, z_open=False)
    assert texts == {"x": "20*t", "y": "5*t", "z": ""} and "z는 레벨 4부터" in msg
    texts, msg = fb.load_result(s, z_open=True)
    assert texts["z"] == "3*cos(t)" and "z는" not in msg
    # z가 0이면 z가 열린 레벨에서도 빈 칸으로 (회색 예시가 보이게), 안내도 없다
    texts, msg = fb.load_result(fb.SavedShot("t", "t", "0"), z_open=False)
    assert texts["z"] == "" and msg == "식을 불러왔습니다"
    assert fb.load_result(fb.SavedShot("t", "t", "0"), z_open=True)[0]["z"] == ""


def test_lines_and_notes():
    s = fb.SavedShot("20*t", "15*t - 5*t**2", "0", 2, "명중 · 피해 23", "2026-12-01T14:39:05")
    assert fb.formula_line(s) == "x = 20*t   y = 15*t - 5*t**2"
    assert fb.formula_line(fb.SavedShot("t", "t", "sin(t)")).endswith("z = sin(t)")
    assert fb.formula_line(fb.SavedShot("t" * 100, "t"), 20) == "x = " + "t" * 15 + "…"
    assert fb.history_meta(s) == "Lv2 · 명중 · 피해 23 · 12/01 14:39"
    assert fb.history_meta(fb.SavedShot("t", "t", when="bad")) == "Lv1"
    assert fb.shot_note("tank", 23) == "명중 · 피해 23"
    assert fb.shot_note("terrain", 0) == "지형"
    assert fb.shot_note("terrain", 12) == "명중 · 피해 12"     # 폭발 범위 피해
    assert fb.shot_note("tank", 4, ricochet=True) == "도탄 · 피해 4"
    assert fb.shot_note("out", 0) == "지도 밖"


def test_pages():
    assert fb.page_count(0, 8) == 1 and fb.page_count(8, 8) == 1 and fb.page_count(9, 8) == 2
    assert fb.page_slice(30, 3, 8) == (3, 24, 30)
    assert fb.page_slice(30, 9, 8) == (3, 24, 30)      # 범위 밖 쪽은 끝 쪽으로
    assert fb.page_slice(0, -1, 8) == (0, 0, 0)


def test_presets_pass_their_level():
    """추천 식은 모두 자기 레벨의 함수와 비용 한도 안에서 통과한다."""
    from core.formula import check_component
    from core.levels import get_level
    assert len(fb.PRESETS) >= 7
    for p in fb.PRESETS:
        lv = get_level(p.level)
        total = 0
        for comp in fb.COMPONENTS:
            cost, _, errors = check_component(getattr(p, comp), comp, lv)
            assert not errors, (p.name, comp, errors)
            total += cost
        assert total <= lv.cost_cap, (p.name, total, lv.cost_cap)


def test_usable_presets_and_fill(tmp_path):
    assert all(p.level <= 2 for p in fb.usable_presets(2))
    assert fb.usable_presets(2)[0].level == 2          # 높은 레벨 것부터
    q = fb.QuickSlots(tmp_path / "q.json")
    q.set(1, fb.PRESETS[2].texts())                    # 포물선 기본은 이미 칸에 있다
    n = fb.fill_empty(q, fb.usable_presets(2))
    assert n == 4 and q.filled() == 5                  # 레벨 2까지 추천 5개 중 겹치는 1개 빼고 4개
    keys = [s.key() for s in q.slots if s is not None]
    assert len(keys) == len(set(keys))
    assert fb.fill_empty(q, fb.usable_presets(2)) == 0


def test_next_target():
    q = fb.QuickSlots(None)
    assert fb.next_target(q) == 0
    q.set(0, T("t", "t"))
    q.set(2, T("t", "2*t"))
    assert fb.next_target(q) == 1
    assert fb.next_target(q, 1) == 3                   # 넣은 칸 다음의 빈 칸
    for i in range(7):
        q.set(i, T(f"{i}*t", "t"))
    assert fb.next_target(q, 3) == 4                   # 다 찼으면 다음 칸 (덮어쓰기)
    assert fb.next_target(q, 6) == 0
