"""Ursina 앱 생성, session 연결, Event 분배 (06 렌더링과 UI). 담당: 에이전트 D.

클라이언트는 session.state(GameState)와 Event를 그리기만 하고, 플레이어 입력은 전부
Command로 바꿔 session.send()로 보낸다 (02 아키텍처 · 의존 규칙).

- my_id가 None이면 핫시트(같은 PC 2인): 지금 차례인 탱크를 조작하고, 각자의 수식을 따로 기억한다.
- my_id가 있으면 온라인 또는 AI 대전: 그 탱크만 조작하고 카메라도 그 탱크를 따라간다.

실행 예 (main.py local 연결은 통합 담당이 한다):

    from session import LocalSession
    from client.app import run_app
    run_app(LocalSession(seed=7, level_id=1, names=["A", "B"]))
"""

from __future__ import annotations

import math
import time as _time
from typing import Sequence

from core import armor, curve, formula, items, levels, obstacles, trajectory
from core.protocol import (
    Drive, ErrorMsg, Fire, FlightDone, ItemsUpdate, MatchOver, MatchStart, ModuleState, PlayerLeft, QueueStatus,
    Ready, Repair, Reward, ShotFired, ShotRejected, TankStateUpdate, Turn, Turret,
)
from core.rules import GameState, clamp_turret, fuel_per_turn, max_hp
from core.terrain import Terrain
from dataclasses import replace

from core.types import LevelSpec, ShotSpec, TankState, Vec3
from session import Session

from client import audio, effects, formula_book, items_view, obstacles_view, scene, theme, winime

DRIVE_HZ = 20.0            # drive 전송 주기 (06 · 입력 규칙)
PREVIEW_INTERVAL = 0.1     # 탱크가 움직일 때 미리보기를 다시 계산하는 최소 간격 (초)
TURRET_SPEED = 60.0        # 방향키 좌우: 포탑 회전 속도 (도/초, S-041)
ELEV_SPEED = 25.0          # 방향키 위아래: 포신 높낮이 속도 (도/초)
CURVE_COLOR = (0.66, 0.52, 1.0)    # 곡선 보너스 글자: 연보라 (도탄 하늘색, 치명타 분홍, 파손 주황과 구별, 16)
CARRY_COLOR = (0.47, 0.84, 0.70)   # 비용 이월 안내 글자: 민트 (17)


# ---------------------------------------------------------------------------
# 순수 계산 (ursina 없이 테스트)
# ---------------------------------------------------------------------------

MIN_FLIGHT_SECONDS = 0.5   # 이보다 빨리 끝나는 비행은 슬로모션으로 늘려 최소 이만큼 보여 준다 (QA, S-066)


def playback_rate(impact_t: float, min_seconds: float = MIN_FLIGHT_SECONDS) -> float:
    """재생 배속 (게임 시간 t / 실제 초). 보통은 1 (t 1 = 1초, 04).

    x = 999*t 처럼 아주 빠른 식은 착탄까지 0.5초도 안 걸려 포탄이 안 보인다.
    착탄 시각 impact_t는 호스트가 발사 전에 이미 끝까지 시뮬레이션한 값이므로,
    그게 min_seconds보다 짧으면 배속을 impact_t / min_seconds로 낮춰 화면에서 딱 min_seconds 동안 날게 한다.
    impact_t가 0이면 (발사 즉시 착탄) 늘릴 비행이 없으므로 1 그대로 둔다.
    """
    if 0.0 < impact_t < min_seconds:
        return impact_t / min_seconds
    return 1.0



class FlightPlayback:
    """shot_fired 한 번의 재생 상태 (06 · 비행 연출).

    샘플을 실제 시간에 맞춰 보간하며 진행하고, 호스트가 알려 준 impact.t에서 멈춘다.
    """

    def __init__(self, samples: Sequence[tuple[float, Vec3]], impact_t: float, impact_pos: Vec3):
        self.impact_t = max(0.0, impact_t)
        self.impact_pos = impact_pos
        clipped = scene.clip_samples(list(samples), self.impact_t) if samples else []
        # 마지막 점은 호스트의 착탄 위치로 맞춘다 (로컬 재계산과 아주 조금 달라도 결과는 호스트 기준)
        if clipped:
            clipped[-1] = (self.impact_t, impact_pos)
        else:
            clipped = [(0.0, impact_pos), (self.impact_t, impact_pos)]
        self.samples = clipped
        self.t = 0.0
        self.done = False
        # 너무 빠른 포탄은 느리게 재생한다. 피해, 착탄 위치, 판정은 그대로이고 화면 속도만 바뀐다
        self.rate = playback_rate(self.impact_t)

    @property
    def slow_motion(self) -> bool:
        """슬로모션으로 재생 중이면 True."""
        return self.rate < 1.0

    def step(self, dt: float) -> Vec3:
        """실제 dt초 진행하고 포탄 위치를 돌려준다. impact_t에 닿으면 done이 True가 된다.

        게임 시간은 dt * rate만큼 흐른다 (슬로모션이면 rate < 1).
        """
        self.t = min(self.impact_t, self.t + max(0.0, dt) * self.rate)
        if self.t >= self.impact_t:
            self.done = True
            return self.impact_pos
        return scene.sample_at(self.samples, self.t)


def playback_samples(ev: ShotFired, level: LevelSpec | None, terrain: Terrain,
                     tanks: Sequence[TankState],
                     layout: obstacles.Layout = obstacles.EMPTY) -> list[tuple[float, Vec3]]:
    """shot_fired와 같은 ShotSpec으로 로컬에서 simulate_shot을 돌려 재생 샘플을 만든다.

    수식 모듈이 아직 없거나 로컬 계산이 실패하면 출발점에서 착탄점까지 직선으로 대신한다.
    피해와 착탄 위치는 항상 Event(호스트) 값을 쓰므로 재생 모양만 달라진다.
    layout은 공중 장애물(17)이다. 호스트와 같은 장애물로 계산해야 재생이 장애물 앞에서 멈춘다.
    """
    try:
        if level is None:
            raise NotImplementedError
        # 재생은 호스트가 이미 승인한 식이라 한도 검사가 필요 없다. 포신 파손, 이월로 늘거나 준 한도에
        # 걸려 재생만 직선이 되지 않게 넉넉히 연다
        level = replace(level, cost_cap=level.cost_cap + 1000)
        compiled = formula.compile_shot(ev.shot, level)
        if isinstance(compiled, list):
            raise ValueError("수식 오류")
        result = trajectory.simulate_shot(compiled, ev.muzzle, ev.yaw, terrain, list(tanks), ev.shooter,
                                          elev_deg=ev.elev, obstacles=layout.obstacles)
        return list(result.samples)
    except Exception:
        return scene.straight_samples(ev.muzzle, ev.impact.pos, ev.impact.t)


def turret_axes(held: dict) -> tuple[float, float]:
    """눌린 방향키로 (좌우, 위아래)를 구한다. 왼쪽 화살표 +(반시계), 위 화살표 +."""
    side = float(held.get("left arrow", 0)) - float(held.get("right arrow", 0))
    tilt = float(held.get("up arrow", 0)) - float(held.get("down arrow", 0))
    return side, tilt


def next_turret(turret: float, elev: float, side: float, tilt: float, dt: float) -> tuple[float, float]:
    """방향키를 dt초 누른 뒤의 (포탑 각, 높낮이). 범위는 호스트와 같은 rules.clamp_turret으로 자른다."""
    return clamp_turret(turret + side * TURRET_SPEED * dt, elev + tilt * ELEV_SPEED * dt)


def drive_axes(held: dict) -> tuple[float, float]:
    """눌린 키로 (throttle, steer)를 구한다. W 전진 +, A 왼쪽(반시계) +."""
    throttle = float(held.get("w", 0)) - float(held.get("s", 0))
    steer = float(held.get("a", 0)) - float(held.get("d", 0))
    return throttle, steer


def drive_chunks(elapsed: float, max_dt: float = 0.1, max_total: float = 0.5) -> list[float]:
    """지난 drive 전송 뒤 흐른 시간을 규칙이 받는 dt(0.1초 이하) 조각들로 나눈다.

    프레임이 길게 멈췄을 때(예: 창을 끌 때) 이동을 잃지 않으려고 나누되,
    한 번에 max_total초까지만 보내서 갑자기 멀리 튀지 않게 한다.
    """
    total = min(max(0.0, elapsed), max_total)
    if total <= 0:
        return []
    n = math.ceil(total / max_dt - 1e-9)
    return [total / n] * n


def impact_message(kind: str, hit_name: str | None) -> str:
    """착탄 결과 한 줄 안내."""
    return {
        "tank": f"명중! {hit_name or ''}".strip(),
        "terrain": "지형에 맞았습니다",
        "out": "지도 밖으로 나갔습니다",
        "timeout": "10초 동안 아무것도 맞히지 못했습니다",
        "broken": "궤적이 끊겼습니다 (값이 너무 급하게 변함)",
        "fizzle": "수식 값이 계산되지 않아 불발입니다",
        "obstacle": "공중 장애물에 막혔습니다",
    }.get(kind, kind)


def turn_level(level: LevelSpec | None, effects: Sequence[str], carry: int = 0) -> LevelSpec | None:
    """이번 턴에 쓸 레벨. 포신 파손이면 비용 한도가 줄어든다 (14 도탄과 부위 파손 · 6절).
    비용 이월(17)이 있으면 줄어든 뒤에 더한다.

    호스트도 같은 계산으로 fire를 검사하므로 화면의 비용 막대와 실제 거부가 어긋나지 않는다.
    """
    if level is None:
        return level
    cap = armor.damaged_cost_cap(level.cost_cap) if "barrel" in effects else level.cost_cap
    cap += max(0, carry)
    return level if cap == level.cost_cap else replace(level, cost_cap=cap)


def mine_hit(ev: ShotFired, layout: obstacles.Layout) -> obstacles.Obstacle | None:
    """착탄이 공중 기뢰면 그 기뢰 (큰 폭발 연출용). 아니면 None. 호스트와 같은 obstacle_at으로 찾는다."""
    if ev.impact.kind != "obstacle":
        return None
    ob = obstacles.obstacle_at(layout, ev.impact.pos, ev.impact.t)
    return ob if ob is not None and ob.kind == "mine" else None


def broken_part(hit: armor.ArmorHit, tank: TankState) -> str:
    """부위 파손을 그릴 모형 부위 이름 (client.scene.PARTS). 궤도는 맞은 쪽만."""
    if hit.module == "tracks":
        return "track_r" if armor.to_local(tank, hit.point)[2] > 0 else "track_l"
    return hit.module


def armor_effect_applies(ev: ShotFired, hp_after: dict[int, int]) -> bool:
    """호스트와 같은 조건으로 부위 파손이 붙었는지: 관통, 피해 > 0, 맞은 탱크가 살아 있음."""
    hit, tid = ev.armor, ev.impact.tank_id
    if hit is None or tid is None or not hit.module or hit.ricochet:
        return False
    return any(d.id == tid and d.amount > 0 for d in ev.damages) and hp_after.get(tid, 0) > 0


def parts_for(modules: Sequence[str], shown: set[str]) -> set[str]:
    """부서진 부위(module 이름) → 그릴 모형 부위 이름. 궤도는 이미 그린 쪽(track_l/track_r)을 지킨다.

    맞은 쪽을 모르는 궤도 파손(재접속 등)은 "tracks"로 양쪽을 그린다 (scene.TankView.set_broken).
    """
    out = {m for m in modules if m != "tracks"}
    if "tracks" in modules:
        sides = {p for p in shown if p in ("track_l", "track_r", "tracks")}
        out |= sides or {"tracks"}
    return out


# ---------------------------------------------------------------------------
# Ursina 화면
# ---------------------------------------------------------------------------

from ursina import Entity, Text, Ursina, Vec3 as UVec3, application, camera, color, held_keys, time, window  # noqa: E402

from client.camera import CameraRig  # noqa: E402
from client.fonts import setup_korean_font  # noqa: E402
from client.hud import (Banner, FuelPanel, TopHud, TurnCallout, center_line, color_index, level_line,  # noqa: E402
                        turn_callout_text)
from client.input_panel import FormulaPanel, preview_mode  # noqa: E402
from client.menu_model import ShotStats as mm_ShotStats  # noqa: E402
from client.minimap import Minimap, distance_line  # noqa: E402


def get_level_or_none(level_id: int) -> LevelSpec | None:
    """levels.get_level을 부르되, 수식 모듈(에이전트 A)이 아직 없으면 None."""
    try:
        return levels.get_level(level_id)
    except NotImplementedError:
        return None


class DevUpdatePanel(Entity):
    """개발 모드에서만 보이는 '업데이트' 버튼 (왼쪽, 수식 패널 위). F5로도 누를 수 있다.

    git 작업은 화면이 멈추지 않게 별도 스레드에서 하고, 결과는 매 프레임 확인한다.
    새 코드가 적용되면 1.5초 뒤 같은 명령으로 새 게임을 띄우고 이 프로세스만 끝낸다.
    """

    def __init__(self, **kwargs):
        from ursina import Button
        from ursina.models.procedural.quad import Quad
        from client import theme

        super().__init__(parent=camera.ui, **kwargs)
        PX = theme.PX
        x = -window.aspect_ratio / 2 + 16 * PX
        y = 0.5 - 650 * PX
        self.button = Button(text="업데이트 (개발용 · F5)", parent=self, model=Quad(radius=0.3, aspect=210 / 34),
                             position=(x + 105 * PX, y), scale=(210 * PX, 34 * PX), color=theme.rgb(255, 236, 200))
        self.button.text_color = theme.TEXT
        self.button.text_entity.scale *= 0.75
        self.button.on_click = self.start
        self.status = Text("", parent=self, position=(x + 220 * PX, y, -0.01), origin=(-0.5, 0), scale=0.6,
                           color=theme.TEXT)
        self._thread = None
        self._result = None
        self._restart_at: float | None = None

    def start(self) -> None:
        """업데이트를 시작한다. 이미 하는 중이면 무시한다."""
        import threading
        from client import dev_update

        if self._thread is not None or self._restart_at is not None:
            return
        self.status.text = "최신 main 받는 중…"
        self._result = None

        def work():
            self._result = dev_update.run_update()

        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()

    def input(self, key: str) -> None:
        """F5: 업데이트."""
        if key == "f5":
            self.start()

    def update(self) -> None:
        """스레드가 끝났으면 결과를 보여 주고, 필요하면 다시 켠다."""
        from client import dev_update

        if self._thread is not None and not self._thread.is_alive():
            self._thread = None
            res = self._result
            self.status.text = res.message if res else "업데이트 결과를 알 수 없습니다"
            if res and res.restart:
                self._restart_at = _time.monotonic() + 1.5
        if self._restart_at is not None and _time.monotonic() >= self._restart_at:
            self._restart_at = None
            try:
                dev_update.relaunch()
            except OSError as exc:
                self.status.text = f"다시 켜지 못했습니다: {exc} · 직접 다시 실행하세요"
                return
            application.quit()   # 자기 프로세스만 끝낸다


class ResultPanel(Entity):
    """판이 끝난 뒤 가운데 결과 창: 승패, (온라인) 얻은 경험치와 레벨 업, 버튼.

    rows(menu_model.RankRow 목록)를 주면 3명 이상 판의 순위표를 경험치 막대 아래에 더 그린다 (S-048).
    창은 표 높이만큼 위아래로 늘어나고, 위쪽 글과 아래 버튼은 창 가장자리에서 같은 거리를 지킨다.
    """

    ROW_H = 34                                  # 순위표 한 줄 높이 (px)
    COLS = (-262, -200, 70, 160, 250)           # 순위표 칸 가운데/왼쪽 x (px, 창 가운데 기준)

    def __init__(self, on_menu, on_again=None, rows=None, reason: str = "", **kwargs):
        from ursina import Button
        from ursina.models.procedural.quad import Quad
        from client import theme

        super().__init__(parent=camera.ui, z=-0.2, **kwargs)
        PX = theme.PX
        self.PX = PX
        rows = list(rows or [])
        table_h = (40 + self.ROW_H * len(rows)) if rows else 0
        reason_h = 34 if reason else 0          # 사유 줄(S-077)이 있으면 제목 아래에 그만큼 자리를 낸다
        top = (table_h + reason_h) / 2          # 창 위·아래 가장자리가 늘어나는 양 (제목과 버튼이 따라 움직인다)
        lift = table_h / 2 - reason_h / 2       # 글 줄과 막대를 옮기는 양 (사유 줄만큼 아래로)
        w, h = (680 if rows else 620), 330 + table_h + reason_h
        # 화면 전체를 옅게 덮어 결과 창에 눈이 가게 한다
        Entity(parent=self, model="quad", scale=(window.aspect_ratio + 0.1, 1.1), color=theme.rgb(30, 60, 110, 70),
               z=0.01)
        theme.panel(self, (0, 0), (w * PX, h * PX), origin=(0, 0))
        self.text_w = (w - 60) * PX             # 제목과 글 줄의 최대 너비 (창 양옆 30 px 여백)
        self.title = Text("", parent=self, position=(0, (100 + top) * PX, -0.02), origin=(0, 0),
                          scale=2.0, color=theme.ACCENT_DARK)
        # 승리/패배 사유: 제목과 경험치 줄 사이 (예: "상대방이 나갔습니다", S-077)
        self.reason = Text(reason, parent=self, position=(0, (50 + top) * PX, -0.02), origin=(0, 0),
                           scale=0.9, color=theme.TEXT_SUB, use_tags=False, enabled=bool(reason))
        self.lines = [Text("", parent=self, position=(0, (40 - i * 36 + lift) * PX, -0.02), origin=(0, 0),
                           scale=0.85, color=theme.TEXT, use_tags=False) for i in range(3)]
        bar_y = -78 + lift
        self.bar_w = 420 * PX
        self.bar_bg = Entity(parent=self, model=Quad(radius=0.5, aspect=420 / 12), position=(0, bar_y * PX, -0.015),
                             scale=(self.bar_w, 12 * PX), color=theme.BAR_BG)
        self.bar = Entity(parent=self, model="quad", origin=(-0.5, 0), position=(-self.bar_w / 2, bar_y * PX, -0.02),
                          scale=(0.0001, 12 * PX), color=theme.ACCENT)
        self.bar_parts = [self.bar_bg, self.bar]
        self.table: list[list[Text]] = []
        if rows:
            self._build_table(rows, bar_y - 36, w)
        buttons = [("메인 화면으로 (Enter)", on_menu, True)]
        if on_again is not None:
            buttons.insert(0, ("다시 하기", on_again, False))
        n = len(buttons)
        for i, (text, cb, primary) in enumerate(buttons):
            bw = 250
            x = (i - (n - 1) / 2) * (bw + 20) * PX
            b = Button(text=text, parent=self, position=(x, (-128 - top) * PX, -0.03), scale=(bw * PX, 52 * PX),
                       model=Quad(radius=0.3, aspect=bw / 52),
                       color=theme.ACCENT if primary else theme.rgb(226, 240, 255))
            b.text_color = theme.TEXT_ON_ACCENT if primary else theme.ACCENT_DARK
            b.text_entity.scale *= 0.85
            b.on_click = cb
        self.show_bar(None)

    def _build_table(self, rows, top_y: float, w: float) -> None:
        """순위표: 머리 줄 + 탱크마다 한 줄. 내 줄은 옅은 크림 바탕, 1등 순위 글자는 강조색.

        top_y는 머리 줄 가운데 y (px, 창 가운데 기준). 이름 칸만 왼쪽 맞춤, 나머지는 가운데 맞춤.
        """
        from ursina.models.procedural.quad import Quad
        from client import menu_model as mm, textfit, theme
        PX = self.PX

        def cell(text: str, i: int, y: float, col, scale: float) -> Text:
            left = i == 1
            t = Text(text, parent=self, position=(self.COLS[i] * PX, y * PX, -0.03),
                     origin=(-0.5, 0) if left else (0, 0), scale=scale, color=col, use_tags=False)
            if left:   # 이름 칸: 다음 칸(가운데 맞춤 숫자) 앞까지만 (긴 닉네임, B-021)
                textfit.fit_text(t, (self.COLS[2] - self.COLS[1] - 40) * PX)
            return t

        self.table.append([cell(t, i, top_y, theme.TEXT_SUB, 0.68) for i, t in enumerate(mm.RANK_HEADERS)])
        Entity(parent=self, model="quad", position=(0, (top_y - 18) * PX, -0.02), scale=((w - 60) * PX, 1.5 * PX),
               color=theme.BAR_BG)
        for k, row in enumerate(rows):
            y = top_y - self.ROW_H * (k + 1)
            if row.me:
                Entity(parent=self, model=Quad(radius=0.3, aspect=(w - 60) / (self.ROW_H - 4)),
                       position=(0, y * PX, -0.025), scale=((w - 60) * PX, (self.ROW_H - 4) * PX),
                       color=theme.TURN_CARD)
            texts = []
            for i, t in enumerate(mm.rank_cells(row)):
                col = theme.TEXT
                if i == 0 and row.place == 1:
                    col = theme.ACCENT_DARK
                elif i == 2 and row.hp <= 0:
                    col = theme.TEXT_SUB
                texts.append(cell(t, i, y, col, 0.8))
            self.table.append(texts)

    def show_bar(self, ratio: float | None) -> None:
        """경험치 막대. None이면 숨긴다."""
        for e in self.bar_parts:
            e.enabled = ratio is not None
        if ratio is not None:
            self.bar.scale_x = max(0.0001, self.bar_w * min(1.0, max(0.0, ratio)))

    def set_text(self, title: str, lines: list[str]) -> None:
        """제목과 아래 글 줄. 팀전 제목에는 팀원 닉네임이 들어가 길어질 수 있어 창 너비에 맞춘다 (B-021)."""
        from client import textfit
        textfit.fit_text(self.title, self.text_w, min_ratio=0.6, text=title)
        for i, t in enumerate(self.lines):
            textfit.fit_text(t, self.text_w, text=lines[i] if i < len(lines) else "")


class ExitConfirm(Entity):
    """Esc: 메인 화면으로 나갈지 묻는 작은 창."""

    def __init__(self, online: bool, on_yes, on_no, **kwargs):
        from ursina import Button
        from ursina.models.procedural.quad import Quad
        from client import theme

        super().__init__(parent=camera.ui, z=-0.2, **kwargs)
        PX = theme.PX
        theme.panel(self, (0, 0), (560 * PX, 200 * PX), origin=(0, 0))
        Text("메인 화면으로 나갈까요?", parent=self, position=(0, 50 * PX, -0.02), origin=(0, 0), scale=1.2,
             color=theme.TEXT)
        sub = "지금 나가면 이 판은 연결 끊김 패배가 됩니다 (경험치 0)" if online else "이 판은 저장되지 않습니다"
        Text(sub, parent=self, position=(0, 8 * PX, -0.02), origin=(0, 0), scale=0.7, color=theme.TEXT_SUB)
        for i, (text, cb, primary) in enumerate((("나가기", on_yes, True), ("계속하기 (Esc)", on_no, False))):
            x = (i - 0.5) * 230 * PX
            b = Button(text=text, parent=self, position=(x, -52 * PX, -0.03), scale=(210 * PX, 50 * PX),
                       model=Quad(radius=0.3, aspect=210 / 50),
                       color=theme.ACCENT if primary else theme.rgb(226, 240, 255))
            b.text_color = theme.TEXT_ON_ACCENT if primary else theme.ACCENT_DARK
            b.text_entity.scale *= 0.85
            b.on_click = cb


class GameClient(Entity):
    """session과 화면 요소를 잇는 컨트롤러. 매 프레임 update에서 상태를 읽어 그린다.

    메인 화면(client/menu.py)에서 띄울 때는 audio_player(공용 소리), on_exit(메인 화면으로),
    on_again(오프라인·AI 대전 다시 하기), replay(화면을 만들기 전에 받은 Event), on_reward(경험치 반영)를 넘긴다.
    on_exit가 없으면 예전처럼 결과 창 없이 판 종료 안내만 띄운다 (main.py local/join 직접 실행).
    """

    def __init__(self, session: Session, my_id: int | None = None, show_fps: bool = False,
                 audio_player=None, on_exit=None, on_again=None, replay: Sequence = (), on_reward=None,
                 save_formulas: bool = False, dev_tools: bool = False, preview_choice: str = "auto"):
        super().__init__()
        self.session = session
        self.my_id = my_id
        self.vs_ai = bool(getattr(session, "is_ai", False))   # AI 대전 (18): 서버 없음, 경험치 없음
        # 시연 게임 (S-078): 대본 AI 대전. 내 차례마다 대본 식을 회색 예시로 띄우고 Tab 한 번에 채운다
        self.demo = bool(getattr(session, "is_demo", False))
        self._demo_turn = 0                          # 대본 식을 마지막으로 띄운 턴 번호
        self.seed: int | None = None
        self.level: LevelSpec | None = None
        self.level_id = 1
        self.terrain: Terrain | None = None
        self.terrain_view: Entity | None = None
        self.tank_views: dict[int, scene.TankView] = {}
        self.shown_hp: dict[int, int] = {}          # 화면에 보이는 HP (비행 중에는 착탄 전 값 유지)
        self.formulas: dict[int, dict[str, str]] = {}  # 핫시트: 플레이어별 입력해 둔 식
        self.ghosts: dict[int, list[Vec3]] = {}     # 플레이어별 지난 발 궤적
        self.flight: FlightPlayback | None = None
        self.flight_event: ShotFired | None = None
        self.shell: effects.ShellView | None = None
        self.preview_on = True
        # 궤적 미리보기 방식 (S-063): 오프라인·AI 대전 설정창에서 고른 값. 온라인은 늘 "auto"(레벨대로)
        self.preview_choice = preview_choice
        self.preview_points: list[Vec3] = []
        self.compiled = None                        # 지금 입력된 식의 CompiledShot (포신 방향, 미리보기용)
        self._preview_dirty = True
        self._preview_clock = 0.0
        self._last_pose: tuple | None = None
        self._drive_accum = 0.0
        self._drive_seq = 0
        self._turn_end: float | None = None         # 이번 턴이 끝나는 시각 (time.monotonic 기준)
        self.turn_effects: tuple[str, ...] = ()      # 이번 턴 차례인 탱크의 부위 파손 효과 (14)
        self.turn_carry = 0                          # 이번 턴 차례인 탱크의 비용 이월 (17)
        self.layout = obstacles.EMPTY                # 이 판의 공중 장애물과 링 (17)
        self._shell_prev: Vec3 | None = None         # 링 통과 번쩍임용 직전 포탄 위치
        self.broken: dict[int, set[str]] = {}       # 탱크별 부서진 모습으로 그린 부위 (고칠 때까지 유지, S-044)
        self.modules: dict[int, tuple[str, ...]] = {}  # 탱크별 부서진 부위 (호스트 ModuleState 그대로)
        self.kits: dict[int, int] = {}              # 탱크별 남은 수리 키트
        self._last_turn_player: int | None = None
        self.message: str | None = None
        self.on_exit = on_exit
        self.on_again = on_again
        self.on_reward = on_reward
        self.reward: Reward | None = None
        self.stats = mm_ShotStats()                 # 탱크별 발사, 명중, 준 피해 (결과 창 순위표, S-048)
        self.places: tuple[int, ...] = ()       # 판 종료 때 받은 탱크별 순위 (4인 개인전 결과 문구)
        self.left_recent: set[int] = set()       # 마지막 발사 뒤에 나간 탱크 (판이 나가서 끝났는지 보기, S-077)
        self.reason: str = ""                    # 결과 창 승리/패배 사유 ("상대방이 나갔습니다" 등)
        self.result: ResultPanel | None = None
        self.confirm: ExitConfirm | None = None

        # 화면 요소
        self.cam = CameraRig()
        self.hud = TopHud()
        self.fuel = FuelPanel()
        self.minimap = Minimap()
        self.panel = FormulaPanel(check=formula.check_component)
        self.panel.on_fire = self.fire
        self.panel.on_preview_toggle = self.toggle_preview
        self.panel.on_formula_changed = self._formula_changed
        self.preview_line = scene.PathLine(scene.PREVIEW_COLOR)
        self.ghost_line = scene.PathLine(scene.GHOST_COLOR, spacing=1.0, thickness=3)
        self.banner = Banner(y=0.12)
        self.turn_callout = TurnCallout(y=0.3)      # 차례가 바뀔 때 잠깐 크게 뜨는 글 (Q-029)
        # 내 탱크의 부서진 부위와 수리 키트 (연료 패널 아래, 고칠 때까지 계속 보인다)
        self.status_text = Text("", parent=camera.ui, position=(-window.aspect_ratio / 2 + 0.03, 0.05),
                                origin=(-0.5, 0.5), scale=0.75, color=theme.DANGER)
        # 맵 위 아이템 (15 아이템 드롭). 호스트가 보낸 items 메시지에 맞춘다
        self.items_layer = items_view.ItemsLayer()
        # 공중 장애물과 링 (17). seed와 레벨로 호스트와 똑같이 만든다
        self.obstacles_layer = obstacles_view.ObstaclesLayer()
        # 소리: BGM은 창이 뜨면 바로 깔고, 효과음은 Event와 조작에 맞춰 낸다
        self.audio = audio_player if audio_player is not None else audio.AudioPlayer()
        self.audio.start_bgm()
        # 이전 기록과 퀵슬롯 (S-049). save_formulas면 data/의 파일을 읽고 쏠 때마다 기록에 쓴다.
        # 테스트 스크립트처럼 False면 빈 목록으로 시작하고 아무 파일도 건드리지 않는다
        if save_formulas:
            self.panel.history = formula_book.ShotHistory.load(formula_book.HISTORY_PATH)
            self.panel.slots = formula_book.QuickSlots.load(formula_book.SLOTS_PATH)
        self.panel.on_sound = self.audio.play
        self.fps_text = Text("", parent=camera.ui, position=(window.aspect_ratio / 2 - 0.3, -0.22), scale=0.6,
                             enabled=show_fps)

        # 개발자 계정(S-061)으로 들어왔을 때만 자동 업데이트 버튼 (dev_tools는 메인 화면이 넘긴다)
        self.dev_panel = DevUpdatePanel() if dev_tools else None

        session.on_event(self.on_event)
        state = self._state()
        if state is not None:
            self._ensure_world(state)
            self.cam.snap()
        # 화면을 만들기 전에 받은 Event (온라인: 매칭 화면에서 받은 match_start, turn)를 다시 처리한다
        for ev in replay:
            self.on_event(ev)

    # session 읽기 -------------------------------------------------------------
    def _state(self) -> GameState | None:
        """session.state를 읽는다. 규칙 모듈이 아직 없으면 None과 안내 문구."""
        try:
            return self.session.state
        except NotImplementedError:
            self.message = "게임 규칙 모듈이 아직 준비되지 않았습니다"
            return None

    def control_id(self, state: GameState) -> int:
        """지금 이 화면이 조작하는 탱크 id. 핫시트면 차례인 탱크."""
        return self.my_id if self.my_id is not None else state.turn_player

    def is_my_turn(self, state: GameState) -> bool:
        """이 화면이 지금 조작할 수 있는 차례이면 True."""
        return state.phase == "aim" and self.control_id(state) == state.turn_player

    # 판 준비 ------------------------------------------------------------------
    def _ensure_world(self, state: GameState) -> None:
        """seed가 바뀌었으면 지형, 탱크, 미니맵을 새로 만든다. 판 시작 때 한 번만 무겁다."""
        if self.seed == state.seed and self.terrain is not None:
            return
        self.seed = state.seed
        self.level_id = state.level_id
        self.level = get_level_or_none(state.level_id)
        cap = getattr(getattr(state, "settings", None), "cost_cap", 0)
        if self.level is not None and cap:
            self.level = replace(self.level, cost_cap=cap)   # 커스텀 방에서 바꾼 비용 한도 (S-068)
        self.terrain = Terrain.for_level(state.seed, state.level_id)
        grid = self.terrain.grid()
        if self.terrain_view is not None:
            from ursina import destroy
            destroy(self.terrain_view)
        self.terrain_view = scene.TerrainView(grid, self.terrain.size)
        if getattr(self, "backdrop", None) is None:
            self.backdrop = scene.Backdrop(state.seed, self.terrain.size)
        self.minimap.set_terrain(grid, self.terrain.size)
        for view in self.tank_views.values():
            from ursina import destroy
            destroy(view)
        self.tank_views = {
            # 팀전은 같은 팀이 같은 색, 개인전은 탱크마다 다른 색 (S-038)
            t.id: scene.TankView(t.id, t.name, color_index(t.id, state.teams)) for t in state.tanks
        }
        self.shown_hp = {t.id: t.hp for t in state.tanks}
        self.items_layer.clear()
        self.layout = obstacles.layout(state.seed, state.level_id)
        self.obstacles_layer.build(self.layout)
        self.items_layer.sync(getattr(state, "items", ()))
        self.panel.set_level(self.level, state.level_id)
        self._preview_dirty = True

    # Event 처리 ----------------------------------------------------------------
    def on_event(self, ev) -> None:
        """session이 넘겨주는 Event를 종류별로 처리한다."""
        state = self._state()
        if isinstance(ev, MatchStart):
            if state is not None:
                self._ensure_world(state)
            self.shown_hp = {t.id: t.hp for t in ev.tanks}
            self.modules, self.kits = {}, {}        # 새 판: 부위 파손과 수리 키트를 처음으로
            self.stats = mm_ShotStats()
            self.message = None
            self.left_recent, self.reason = set(), ""
            self.audio.play("start")
        elif isinstance(ev, Turn):
            self._turn_end = _time.monotonic() + ev.deadline
            self._on_turn_effects(ev)
            # 첫 턴은 시작 팡파르와 겹치므로 차례가 실제로 바뀔 때만 알림음을 낸다
            if self._last_turn_player is not None and self._last_turn_player != ev.player:
                self.audio.play("turn")
            if state is not None and self._last_turn_player != ev.player and 0 <= ev.player < len(state.tanks):
                # 누구 차례인지 화면 가운데에 크게 (Q-029). 핫시트는 모두 "내" 차례라 이름으로 알린다
                mine = self.my_id is not None and ev.player == self.my_id
                self.turn_callout.show(turn_callout_text(state.tanks[ev.player].name, mine), mine)
            self._switch_turn(ev.player)
        elif isinstance(ev, ShotRejected):
            first = ev.errors[0] if ev.errors else None
            self.panel.flash(f"발사 거부: {first.message}" if first else "발사가 거부되었습니다")
            self.audio.play("error")
        elif isinstance(ev, ErrorMsg):
            if state is not None and state.phase == "over" and ev.code in ("disconnected", "failed"):
                return   # 판이 끝나 호스트가 연결을 닫은 것은 오류가 아니다
            self.panel.flash(ev.message)
            self.audio.play("error")
        elif isinstance(ev, Reward):
            self.reward = ev
            if self.on_reward is not None:
                self.on_reward(ev)
            self._fill_result()
        elif isinstance(ev, QueueStatus):
            pass
        elif isinstance(ev, PlayerLeft):
            # 재접속 시간(10초) 넘게 돌아오지 않았거나 나간 플레이어는 격파 처리되고 판은 계속된다 (S-034)
            self.shown_hp[ev.id] = 0
            self.left_recent.add(ev.id)          # 이 뒤에 바로 MatchOver가 오면 나가서 끝난 판이다
            if state is not None:
                self.panel.flash(f"{state.tanks[ev.id].name} 님이 나가 격파 처리되었습니다")
        elif isinstance(ev, ShotFired):
            # 발사가 있었으면 그 전에 나간 사람은 판을 끝낸 이유가 아니다 (4인에서 한 명 나가고 계속한 경우)
            self.left_recent.clear()
            self._record_shot(ev, state)
            self.stats.add(ev.shooter, ev.damages, tuple(state.teams) if state is not None else ())
            self._start_flight(ev, state)
        elif isinstance(ev, ModuleState):
            # 맞아서 부서진 것은 착탄 연출 때(_show_armor) 그리고, 여기서는 상태만 맞춘다
            if ev.reason == "hit":
                self.modules[ev.id] = tuple(ev.broken)
                self.kits[ev.id] = ev.kits
            else:
                self._on_module_state(ev)
        elif isinstance(ev, MatchOver):
            self._finish_match(ev, state)
        elif isinstance(ev, TankStateUpdate):
            self._preview_dirty = True
        elif isinstance(ev, ItemsUpdate):
            self._on_items(ev, state)

    def _on_items(self, ev: ItemsUpdate, state: GameState | None) -> None:
        """아이템 드롭 (15): 상자를 맞추고, 새로 떨어지면 알림, 누가 주우면 연출과 안내."""
        self.items_layer.sync(ev.items, ev.dropped)
        if ev.dropped:
            kinds = ", ".join(items.ITEM_NAMES.get(it.kind, it.kind) for it in ev.items if it.id in ev.dropped)
            self.panel.flash(f"아이템이 떨어졌습니다: {kinds}")
            self.audio.play("turn")
        p = ev.picked
        if p is None:
            return
        self.items_layer.picked(p.kind, p.pos)
        if p.kind == "heal":
            self.shown_hp[p.tank_id] = p.hp
        mine = state is not None and p.tank_id == self.control_id(state)
        name = state.tanks[p.tank_id].name if state is not None and p.tank_id < len(state.tanks) else None
        self.panel.flash(items.pickup_message(p.kind, name, mine, self.kits.get(p.tank_id)))
        self.audio.play("click")

    def _on_turn_effects(self, ev: Turn) -> None:
        """부위 파손 (14): 이번 턴 효과를 패널과 안내에 반영한다. 부서진 모습은 고칠 때까지 그대로 둔다.
        비용 이월 (17)도 여기서 한도에 더한다."""
        self.turn_carry = getattr(ev, "carry", 0)
        self._set_turn_effects(tuple(ev.effects))
        state = self._state()
        mine = state is not None and self.control_id(state) == ev.player
        if self.turn_carry > 0 and mine and not ev.effects:
            self.panel.flash(f"비용 이월 +{self.turn_carry}: 이번 한 발은 한도가 늘었습니다")
        if ev.effects and mine:
            self.panel.flash(armor.effects_message(ev.effects, self.level.cost_cap if self.level else None,
                                                   self.kits.get(ev.player, armor.REPAIR_KITS)))
            self.audio.play("error")

    def _set_turn_effects(self, effects: tuple[str, ...]) -> None:
        """이번 턴 효과를 바꾼다. 포신 파손이면 비용 한도를 줄여 패널에 보여 준다 (아니면 원래 한도로)."""
        self.turn_effects = effects
        self.panel.set_level(turn_level(self.level, self.turn_effects, self.turn_carry), self.level_id)
        self._preview_dirty = True

    def _on_module_state(self, ev: ModuleState) -> None:
        """부위 상태 변화 (S-044): 부서진 모습을 상태에 맞추고, 수리면 연출과 안내를 낸다."""
        self.modules[ev.id] = tuple(ev.broken)
        self.kits[ev.id] = ev.kits
        shown = self.broken.get(ev.id, set())
        want = parts_for(ev.broken, shown)
        view = self.tank_views.get(ev.id)
        if view is not None:
            for part in shown - want:
                view.set_broken(part, False)
        self.broken[ev.id] = want
        state = self._state()
        if ev.reason == "kit" and state is not None and ev.id == self.control_id(state):
            self.panel.flash(f"수리 키트를 얻었습니다 (지금 {ev.kits}개)")
        if ev.reason == "repair":
            name = state.tanks[ev.id].name if state is not None else None
            self.panel.flash(armor.repair_message(ev.changed, name))
            self.audio.play("click")
            if state is not None:
                pos = state.tank(ev.id).pos
                # 민트색 반짝임과 "<부위> 수리" 글자 (그래픽 스레드, PR #61)
                effects.repair_fx((pos[0], pos[1] + 2.0, pos[2]), ", ".join(armor.MODULE_LABEL[m][:-3] for m in ev.changed))
            # 지금 차례인 탱크가 고쳤으면 이번 턴 효과도 바로 풀린다 (호스트와 같음)
            if state is not None and state.turn_player == ev.id:
                self._set_turn_effects(())

    def repair(self) -> None:
        """R: 수리 키트로 부서진 부위를 모두 고친다 (자기 차례, 발사 전)."""
        state = self._state()
        if state is None or not self.is_my_turn(state) or self.flight is not None:
            return
        pid = self.control_id(state)
        if not self.modules.get(pid):
            self.panel.flash("고칠 부위가 없습니다")
            return
        self.session.send(Repair(pid))

    def preview_blocked(self) -> bool:
        """조준경 파손 턴이면 미리보기를 그리지 않는다 (14 · 6절)."""
        return "turret" in self.turn_effects

    def _switch_turn(self, player: int) -> None:
        """차례가 바뀌면 핫시트에서는 각자의 식으로 입력칸을 바꾼다."""
        if self.my_id is None and self._last_turn_player is not None and self._last_turn_player != player:
            self.formulas[self._last_turn_player] = self.panel.texts()
            self.panel.set_texts(self.formulas.get(player, {}))
        self._last_turn_player = player
        self._preview_dirty = True

    def _record_shot(self, ev: ShotFired, state: GameState | None) -> None:
        """내가 쏜 식을 이전 기록에 남긴다 (S-049). 핫시트는 이 PC의 모든 발을 남긴다.

        ShotFired에 결과(피해, 도탄)가 이미 들어 있어서 착탄을 기다리지 않고 바로 적는다.
        예전 판을 다시 받는 replay 중에도 불리지만, 같은 식은 맨 위로 올라갈 뿐 겹쳐 쌓이지 않는다.
        """
        if self.my_id is not None and ev.shooter != self.my_id:
            return
        dealt = sum(d.amount for d in ev.damages if d.id != ev.shooter)
        ricochet = ev.armor is not None and ev.armor.ricochet
        note = formula_book.shot_note(ev.impact.kind, dealt, ricochet)
        if self.my_id is None and state is not None:
            note = f"{state.tanks[ev.shooter].name} · {note}"
        shot = ev.shot
        self.panel.record_shot({"x": shot.x, "y": shot.y, "z": shot.z}, self.level_id, note)

    def _drop_mine(self, mine: obstacles.Obstacle | None) -> None:
        """터진 기뢰를 판에서 지운다 (S-070). 호스트도 gone_mines로 다음 발부터 뺀다.

        미리보기 궤적과 포탄 재생도 self.layout을 쓰므로 화면 모형과 함께 지운다. 이미 지웠으면 아무 일도 없다.
        """
        if mine is None:
            return
        self.layout = obstacles.without(self.layout, {mine.id})
        self.obstacles_layer.remove(mine.id)
        self._preview_dirty = True

    def _start_flight(self, ev: ShotFired, state: GameState | None) -> None:
        """포탄 재생을 시작한다. 피해는 착탄 순간까지 화면에 반영하지 않는다."""
        if self.flight is not None and self.flight_event is not None:
            # 앞 발의 착탄 연출이 끝나기 전에 다음 발이 왔으면, 앞 발이 터뜨린 기뢰부터 지운다 (호스트와 맞춤)
            self._drop_mine(mine_hit(self.flight_event, self.layout))
        tanks = state.tanks if state is not None else ()
        samples = playback_samples(ev, self.level, self.terrain, tanks, self.layout)
        self._shell_prev = ev.muzzle
        self.flight = FlightPlayback(samples, ev.impact.t, ev.impact.pos)
        self.flight_event = ev
        if self.shell is not None:
            self.shell.remove()
        self.shell = effects.ShellView(position=scene.to_u(ev.muzzle))
        # 포구 화염과 반동, 카메라 살짝 흔들기
        s = self.flight.samples
        direction = tuple(s[1][1][c] - s[0][1][c] for c in range(3)) if len(s) > 1 else (0.0, 1.0, 0.0)
        effects.muzzle_flash(ev.muzzle, direction)
        view = self.tank_views.get(ev.shooter)
        if view is not None:
            view.recoil()
        self.cam.shake(0.25, 0.25)
        if self.flight.slow_motion:
            # 0.5초도 안 걸리는 빠른 포탄이라 느리게 보여 준다는 걸 알린다
            effects.TextPopup(ev.muzzle, "슬로모션", (0.75, 0.85, 1.0), size=26, height=1.4, life=0.9)
        self.audio.play("fire")
        self.audio.set_loop("shell_fly", True)
        self.preview_line.clear()
        self.panel.blur()

    def _impact(self) -> None:
        """착탄: 폭발, HP 반영, 유령 궤적 저장, flight_done 전송."""
        ev = self.flight_event
        assert ev is not None and self.flight is not None
        exploding = ev.impact.kind in ("tank", "terrain", "timeout", "broken", "obstacle")
        mine = mine_hit(ev, self.layout)
        ricochet = ev.armor is not None and ev.armor.ricochet
        self.audio.set_loop("shell_fly", False)
        self.audio.play_impact("fizzle" if ricochet else ev.impact.kind)
        if ricochet:
            # 도탄: 폭발 없이 장갑 착탄점에서 불꽃이 튕겨 나간다
            s = self.flight.samples
            v = tuple(s[-1][1][c] - s[-2][1][c] for c in range(3)) if len(s) > 1 else (0.0, -1.0, 0.0)
            effects.ricochet(ev.armor.point, armor.ricochet_direction(v, ev.armor.normal))
        elif exploding:
            big = ev.impact.kind == "tank" or mine is not None
            # 기뢰는 기뢰 중심에서 크게 터진다 (17). 호스트도 기뢰 중심으로 범위 피해를 계산한다
            effects.Explosion(mine.center if mine is not None else ev.impact.pos, big=big)
            self.cam.shake(0.9 if big else 0.55, 0.5)
            if mine is not None:
                effects.TextPopup(mine.center, "기뢰 폭발!", (1.0, 0.45, 0.5), size=34, height=1.6)
                self._drop_mine(mine)
        else:
            effects.fizzle_puff(ev.impact.pos)
        state = self._state()
        for d in ev.damages:
            self.shown_hp[d.id] = d.hp
            # 맞은 탱크 위에 피해량 숫자를 띄운다
            if state is not None and d.amount > 0:
                effects.DamagePopup(state.tank(d.id).pos, d.amount)
        self.ghosts[ev.shooter] = scene.make_points(self.flight.samples)
        hit_name = None
        if state is not None and ev.impact.tank_id is not None:
            hit_name = state.tanks[ev.impact.tank_id].name
        if ev.armor is not None:
            self._show_armor(ev, state)
            text = armor.hit_message(ev.armor, hit_name)
            # 곡선 보너스 (16): 안내 줄은 좁아서 합계 한 마디만 붙이고 ("곡선 +30%"), 착탄점 위에도 크게 띄운다
            pop = curve.popup_text(ev.curve)
            self.panel.flash(f"{text} · {pop}" if pop else text)
            if pop:
                effects.TextPopup(ev.impact.pos, pop, CURVE_COLOR, size=30, height=2.2, life=2.0)
        else:
            # 레벨 1~2 직격도 장애물 보상(아슬아슬, 링, 17)이 붙을 수 있다
            text = impact_message(ev.impact.kind, hit_name)
            pop = curve.popup_text(ev.curve)
            self.panel.flash(f"{text} · {pop}" if pop else text)
            if pop:
                effects.TextPopup(ev.impact.pos, pop, CURVE_COLOR, size=30, height=2.2, life=2.0)
        self._shell_prev = None
        self.cam.hold(ev.impact.pos)
        if self.shell is not None:
            self.shell.remove()
            self.shell = None
        self.flight = None
        self.flight_event = None
        # 비행 연출 끝 알림. 핫시트는 LocalSession이 모든 플레이어 몫으로 처리한다.
        pid = self.my_id if self.my_id is not None else ev.shooter
        turn_no = state.turn_no if state is not None else 0
        self.session.send(FlightDone(pid, turn_no))

    def _show_armor(self, ev: ShotFired, state: GameState | None) -> None:
        """치명타, 부위 파손 연출과 부서진 부위 표시 (14). 도탄 불꽃은 _impact에서 이미 냈다."""
        hit, tid = ev.armor, ev.impact.tank_id
        if hit is None or hit.ricochet or tid is None or state is None:
            return   # 도탄은 피해 숫자만 (작은 피해, 폭발 없음)
        if hit.crit:
            effects.crit_burst(hit.point)
        if armor_effect_applies(ev, dict(self.shown_hp)):
            part = broken_part(hit, state.tank(tid))
            # 포탑 효과는 미리보기를 끄는 조준경 파손이라 글자도 HUD 안내와 맞춘다
            effects.module_hit(hit.point, "조준경" if part == "turret" else scene.part_label(part))
            self.broken.setdefault(tid, set()).add(part)
            view = self.tank_views.get(tid)
            if view is not None:
                view.set_broken(part)

    def _finish_match(self, ev: MatchOver, state: GameState | None) -> None:
        """판 종료 안내."""
        self.audio.play("win")
        from client import menu_model as mm

        self.places = tuple(ev.places)
        if ev.winner is None:
            self.message = "무승부"
        elif state is not None:
            # 팀전이면 팀 이름과 팀원을, 개인전이면 승자 이름을 띄운다 (S-032)
            self.message = mm.winner_title(ev.winner, [t.name for t in state.tanks], tuple(state.teams))
        else:
            self.message = "판이 끝났습니다"
        # 상대가 나가서(나가기 버튼, 끊김) 끝난 판이면 사유를 결과 창 제목 아래에 띄운다 (S-077)
        teams = tuple(state.teams) if state is not None else ()
        self.reason = mm.leave_reason(self.left_recent, ev.winner, self.my_id, teams)

    # 결과 창과 나가기 ------------------------------------------------------------
    def _fill_result(self) -> None:
        """결과 창의 글과 경험치 막대를 채운다 (reward가 늦게 와도 다시 부른다)."""
        if self.result is None:
            return
        from client import menu_model as mm
        from core import progression

        state = self._state()
        winner = state.winner if state is not None else None
        title = self.message or "판이 끝났습니다"
        if self.reward is not None:
            r = self.reward
            teams = tuple(state.teams) if state is not None else ()
            outcome = mm.outcome_for(winner, self.my_id, self.places, teams)
            self.result.set_text(title, mm.reward_lines(r.xp_gain, r.xp, r.level, r.prev_level, outcome,
                                                        r.mmr, r.mmr_delta, r.ranked))
            self.result.show_bar(progression.xp_bar(r.xp).ratio)
        elif self.vs_ai:
            self.result.set_text(title, ["AI 대전은 경험치가 쌓이지 않습니다", "다시 하기로 같은 레벨과 난이도를 한 판 더"])
        elif self.my_id is not None:
            self.result.set_text(title, ["경험치를 받는 중…", "(호스트에 DB가 없으면 경험치가 쌓이지 않습니다)"])
        else:
            self.result.set_text(title, ["오프라인 대전은 경험치가 쌓이지 않습니다", "온라인 매칭에서 레벨을 올려 보세요"])

    def _show_result(self) -> None:
        """판이 끝나고 마지막 포탄 연출이 끝나면 결과 창을 띄운다."""
        if self.result is not None or self.on_exit is None:
            return
        self._close_confirm()
        self.panel.blur()
        self.result = ResultPanel(on_menu=self.exit_to_menu, on_again=self.on_again, rows=self.rank_rows(),
                                  reason=self.reason)
        self._fill_result()

    def rank_rows(self) -> list:
        """3명 이상 판이면 결과 창 순위표 줄 (S-048). 1대1은 승패 문구로 충분해 표를 그리지 않는다."""
        from client import menu_model as mm

        state = self._state()
        if state is None or len(state.tanks) <= 2:
            return []
        names = [t.name for t in state.tanks]
        hp = [t.hp for t in state.tanks]
        return mm.rank_rows(names, self.places, hp, self.stats, tuple(state.teams), self.my_id)

    def exit_to_menu(self) -> None:
        """메인 화면으로 돌아간다 (실제 전환은 메인 화면 관리자가 다음 프레임에 한다)."""
        if self.on_exit is not None:
            self.audio.play("click")
            self.on_exit()

    def _toggle_confirm(self) -> None:
        """Esc: 나가기 확인 창을 열거나 닫는다."""
        if self.confirm is not None:
            self._close_confirm()
            return
        # AI 대전은 내 탱크만 조작하지만 서버가 없으니 나가도 연결 끊김 패배가 아니다
        self.confirm = ExitConfirm(self.my_id is not None and not self.vs_ai, on_yes=self.exit_to_menu, on_no=self._close_confirm)

    def _close_confirm(self) -> None:
        if self.confirm is not None:
            from ursina import destroy
            destroy(self.confirm)
            self.confirm = None

    # 조작 ----------------------------------------------------------------------
    def fire(self) -> None:
        """입력한 식으로 발사 Command를 보낸다."""
        state = self._state()
        if state is None or not self.is_my_turn(state) or self.flight is not None:
            return
        texts = self.panel.texts()
        shot = ShotSpec(texts["x"] or "0", texts["y"] or "0", texts["z"] or "0")
        self.session.send(Fire(self.control_id(state), shot, state.turn_no))

    def toggle_preview(self) -> None:
        """P: 미리보기 켜고 끄기."""
        self.preview_on = not self.preview_on
        self.audio.play("click")
        self._preview_dirty = True

    def _formula_changed(self) -> None:
        """수식 패널이 새로 검사했다: 포신 방향과 미리보기를 다시 계산한다."""
        self._preview_dirty = True

    def input(self, key: str) -> None:
        """단축키. 입력칸에 포커스가 있으면 글자 키는 조작으로 쓰지 않는다."""
        typing = self.panel.any_active()
        state = self._state()
        if self.result is not None:
            # 결과 창이 떠 있으면 Enter만 받는다 (메인 화면으로)
            if key == "enter":
                self.exit_to_menu()
            return
        if key == "space" and not typing and state is not None and state.phase == "lobby":
            ids = [t.id for t in state.tanks] if self.my_id is None else [self.my_id]
            for pid in ids:
                self.session.send(Ready(pid))
        elif key == "escape" and self.panel.list_open():
            # 퀵슬롯·이전 기록 목록이 열려 있으면 Esc는 목록만 닫는다
            self.panel.close_list()
        elif key in ("q", "h") and not typing:
            self.panel.toggle_list("quick" if key == "q" else "history")
        elif len(key) == 1 and key in "12345678" and not typing and self.panel.list_open():
            self.panel.pick_number(int(key))
        elif key == "p" and not typing:
            self.toggle_preview()
        elif key == "r" and not typing:
            self.repair()
        elif key == "m" and not typing:
            self.panel.flash("소리를 껐습니다" if self.audio.toggle_mute() else "소리를 켰습니다")
        elif key == "enter" and not typing:
            self.panel._submit()
        elif key == "tab" and not typing:
            self.panel.tab_focus()
        elif key == "escape":
            if typing or self.on_exit is None:
                self.panel.blur()
            elif self.result is None:
                self._toggle_confirm()


    def _drive(self, state: GameState) -> None:
        """WASD를 20 Hz drive Command로 보낸다. 입력칸 포커스 중에는 무시한다."""
        self._drive_accum += time.dt
        if self._drive_accum < 1.0 / DRIVE_HZ:
            return
        elapsed = self._drive_accum
        self._drive_accum = 0.0
        if self.panel.any_active() or not self.is_my_turn(state) or self.flight is not None:
            return
        self._turn_barrel(state, elapsed)
        throttle, steer = drive_axes({k: held_keys[k] for k in "wasd"})
        if throttle == 0 and steer == 0:
            return
        for dt in drive_chunks(elapsed):
            self._drive_seq += 1
            self.session.send(Drive(self.control_id(state), throttle, steer, dt, self._drive_seq))
        self._preview_dirty = True

    def _turn_barrel(self, state: GameState, elapsed: float) -> None:
        """방향키로 포탑과 포신을 돌린다 (S-041). drive와 같은 20 Hz로, 값이 바뀔 때만 보낸다."""
        side, tilt = turret_axes({k: held_keys[k] for k in ("left arrow", "right arrow", "up arrow", "down arrow")})
        if side == 0 and tilt == 0:
            return
        me = state.tank(self.control_id(state))
        turret, elev = next_turret(me.turret, me.elev, side, tilt, min(elapsed, 0.5))
        if (turret, elev) != (me.turret, me.elev):
            self.session.send(Turret(me.id, turret, elev))
            self._preview_dirty = True

    def _demo_update(self, state: GameState) -> None:
        """시연 게임 (S-078): 대본 이동이 끝나 식이 준비되면 입력칸을 비우고 그 식을 회색 예시로 띄운다.

        예시는 session.demo_hint()가 준다 (내 차례이고 대본 이동을 마쳤을 때만). 그 밖에는 예시를 비워
        움직이는 중이나 AI 차례에 Tab으로 엉뚱한 식이 채워지지 않게 한다.
        """
        hint = self.session.demo_hint()
        if hint is not None and self._demo_turn != state.turn_no:
            self._demo_turn = state.turn_no
            self.panel.set_texts({})            # 지난 라운드 식을 지워야 회색 예시가 보인다
            k = self.session.demo_round()
            if "barrel" in self.turn_effects or "turret" in self.turn_effects or "tracks" in self.turn_effects:
                self.panel.flash(f"부위 파손: R로 수리 → Tab → Enter (Lv{k} 식)", 8.0)
            else:
                self.panel.flash(f"시연 {k}라운드: Lv{k} 식 준비 · Tab → Enter", 6.0)
        self.panel.example_override = hint if hint is not None else {}

    # 미리보기 ------------------------------------------------------------------
    def _recompute_preview(self, state: GameState, tank: TankState) -> None:
        """지금 식을 컴파일해 포신 방향과 미리보기 궤적을 다시 구한다."""
        self.compiled = None
        self.preview_points = []
        if self.level is None:
            return
        texts = self.panel.texts()
        try:
            # 비용 이월(17)로 늘어난 한도까지는 미리보기를 그린다 (포신 파손은 예전처럼 미리보기에선 무시)
            compiled = formula.compile_shot(ShotSpec(texts["x"] or "0", texts["y"] or "0", texts["z"] or "0"),
                                            turn_level(self.level, (), self.turn_carry))
        except NotImplementedError:
            return
        if isinstance(compiled, list):
            return
        self.compiled = compiled
        if not self.preview_on or preview_mode(self.level_id, self.preview_choice)[0] == "none" or self.preview_blocked():
            return
        result = trajectory.simulate_shot(compiled, trajectory.muzzle_position(tank), trajectory.aim_yaw(tank),
                                          self.terrain, list(state.tanks), tank.id, elev_deg=tank.elev,
                                          obstacles=self.layout.obstacles)
        self.preview_points = scene.make_points(result.samples)

    def _draw_preview(self, tank: TankState) -> None:
        """미리보기 점선과 유령 궤적을 레벨 규칙에 맞게 그린다."""
        mode, ratio = preview_mode(self.level_id, self.preview_choice)
        show = self.preview_on and self.preview_points and self.flight is None
        if show and mode in ("full", "partial"):
            self.preview_line.set_points(self.preview_points, bright_ratio=ratio)
        else:
            self.preview_line.clear()
        self.minimap.set_preview(self.preview_points if show and mode != "none" else None)
        ghost = self.ghosts.get(tank.id)
        if ghost and self.flight is None:
            self.ghost_line.set_points(ghost, mark_end=True)
        else:
            self.ghost_line.clear()

    def _watch_focus(self) -> None:
        """창이 백그라운드로 가면 소리를 줄이고, 돌아오면 되살린다.
        돌아올 때 입력기도 다시 떼어 낸다 (B-008, 다른 창에서 입력기를 바꿨을 수 있어서)."""
        fg = window_in_foreground()
        if fg is None:
            return
        # 돌아온 순간을 소리 상태가 아니라 지난 프레임의 포커스로 안다
        # (설정 "백그라운드에서 소리 끄기"가 꺼져 있으면 audio.background는 늘 False라서, B-030)
        if fg and getattr(self, "_was_foreground", True) is False:
            winime.disable_ime(winime.game_window_handle())
        self._was_foreground = fg
        self.audio.set_background(not fg)

    # 매 프레임 -------------------------------------------------------------------
    def update(self) -> None:
        """session 시간 처리 → 상태 읽기 → 조작 → 그리기."""
        now = _time.monotonic()
        self._watch_focus()
        try:
            self.session.tick(now)
        except NotImplementedError:
            pass
        state = self._state()
        if self.show_fps_enabled():
            self.fps_text.text = f"{1 / time.dt_unscaled:.0f} FPS" if time.dt_unscaled > 0 else ""
        if state is None:
            self.banner.show(self.message or "상대를 기다리는 중…")
            return
        self._ensure_world(state)
        if self._last_turn_player is None:
            self._last_turn_player = state.turn_player

        # 탱크 위치
        for t in state.tanks:
            view = self.tank_views.get(t.id)
            if view is not None:
                view.set_pose(t.pos, t.yaw)
                view.enabled = t.hp > 0 or self.shown_hp.get(t.id, 0) > 0
        if self.flight is None:
            # 비행이 아닐 때는 상태의 HP를 그대로 보여 준다
            self.shown_hp = {t.id: t.hp for t in state.tanks}

        me = state.tank(self.control_id(state))
        if state.phase == "aim":
            self._drive(state)
        # 엔진 소리: 내 차례에 연료가 남아 있고 이동 키를 누르고 있는 동안만
        driving = (self.is_my_turn(state) and self.flight is None and not self.panel.any_active()
                   and me.fuel > 0 and any(held_keys[k] for k in "wasd"))
        self.audio.set_loop("engine", driving)

        # 미리보기와 포신 방향 (식이 바뀌었거나 탱크가 움직였을 때만, 최대 10 Hz)
        self._preview_clock += time.dt
        pose = (me.pos, me.yaw, me.turret, me.elev, state.turn_player)
        if pose != self._last_pose:
            self._preview_dirty = True
            self._last_pose = pose
        if self._preview_dirty and self._preview_clock >= PREVIEW_INTERVAL and not self.panel.debouncer.waiting:
            self._preview_dirty = False
            self._preview_clock = 0.0
            self._recompute_preview(state, me)
        self._draw_preview(me)
        self._aim_barrels(state, me)

        # 비행 재생
        self.obstacles_layer.tick(time.dt, self.flight.t if self.flight is not None else None)
        if self.flight is not None:
            pos = self.flight.step(time.dt)
            # 링을 지나가는 순간 번쩍인다 (17). 보너스 판정은 호스트가 하고 여기선 연출만
            if self._shell_prev is not None and self.obstacles_layer.shell_moved(self._shell_prev, pos):
                self.audio.play("click")
            self._shell_prev = pos
            if self.shell is not None:
                ground = self.terrain.height(pos[0], pos[2]) if self.terrain is not None else None
                self.shell.move_to(pos, ground)
            self.cam.chase(pos)
            if self.flight.done:
                self._impact()
        elif self.cam.mode != "hold":
            self.cam.mode = "follow"
        self.cam.follow(me.pos, trajectory.aim_yaw(me))   # 카메라는 포신이 가리키는 쪽 뒤에 선다 (S-041)

        # 좌표축과 이름표
        for t in state.tanks:
            view = self.tank_views[t.id]
            view.show_axes(t.id == me.id and state.phase == "aim")
            # 차례 표시 화살표는 내가 조작하지 않는 탱크의 차례일 때만 (내 탱크 위에 띄우면 시야를 가림).
            # 내 차례는 가운데 큰 글(turn_callout)과 HUD 카드 아래 화살표로 알린다
            view.set_marker(t.id == state.turn_player and t.id != me.id and state.phase in ("aim", "flying")
                            and t.hp > 0)
            if t.id != me.id:
                dist = math.hypot(t.pos[0] - me.pos[0], t.pos[2] - me.pos[2])
                ally = bool(state.teams) and state.team_of(t.id) == state.team_of(me.id)
                label = f"아군 {t.name} · {round(dist)} m" if ally else f"{t.name} · {round(dist)} m"
                view.set_label(label, self.shown_hp.get(t.id, t.hp) / max_hp(state), theme.ALLY if ally else None)
            else:
                view.set_label(None)

        # HUD
        remaining = None
        if state.phase == "aim" and self._turn_end is not None and not self.demo:   # 시연 게임은 시간 표시 없음
            remaining = max(0.0, self._turn_end - now)
        turn_name = state.tank(state.turn_player).name
        winner_name = state.tank(state.winner).name if state.winner is not None else None
        if state.teams and state.winner is not None:
            winner_name = "AB"[state.team_of(state.winner)] + "팀"     # 팀전은 이긴 팀 이름
        boosts = getattr(state, "boosts", ()) or (0,) * len(state.tanks)
        # 공격력 증가가 남은 탱크는 카드 이름 뒤에 "공격↑n" (15)
        hud_names = [t.name + (f" · {items.boost_tag(boosts[t.id])}" if boosts[t.id] > 0 else "") for t in state.tanks]
        self.hud.set_values([(t.id, hud_names[t.id], self.shown_hp.get(t.id, t.hp)) for t in state.tanks], max_hp(state),
                            center_line(state.phase, state.turn_no, turn_name, winner_name), remaining,
                            level_line(state.level_id, self.level.name if self.level else None,
                                       cap.cost_cap if (cap := turn_level(self.level, self.turn_effects,
                                                                          self.turn_carry)) else None),
                            self.my_id, state.teams,
                            state.turn_player if state.phase in ("aim", "flying") else None)
        self.fuel.set_values(me.fuel, fuel_per_turn(state), me.pos, me.yaw, me.turret, me.elev)
        self.status_text.text = armor.status_line(self.modules.get(me.id, ()), self.kits.get(me.id, armor.REPAIR_KITS))
        self.panel.set_enabled_input(self.is_my_turn(state) and self.flight is None)
        if self.demo:
            self._demo_update(state)

        # 미니맵
        self.minimap.set_tanks([(t.id, color_index(t.id, state.teams), t.pos, t.yaw) for t in state.tanks
                                if t.hp > 0 or self.shown_hp.get(t.id, 0) > 0])
        self.minimap.set_view(me.pos, self.cam.view_yaw_world)
        self.minimap.set_items([(iid, items_view.item_rgb(kind), x, z)
                                for iid, kind, x, z in items_view.map_dots(getattr(state, "items", ()))]
                               + obstacles_view.map_dots(self.layout))
        # 거리 안내는 가장 가까운 적 (팀전에서 아군은 빼고)
        others = [t for t in state.tanks if t.id != me.id and t.hp > 0
                  and not (state.teams and state.team_of(t.id) == state.team_of(me.id))]
        others.sort(key=lambda t: math.hypot(t.pos[0] - me.pos[0], t.pos[2] - me.pos[2]))
        self.minimap.set_footer(distance_line(me.pos, others[0].pos, others[0].name) if others else "")

        # 가운데 안내
        if state.phase == "lobby":
            self.banner.show("Space를 누르면 시작합니다")
        elif state.phase == "over":
            if self.on_exit is not None and self.flight is None:
                self.banner.show(None)
                self._show_result()
            elif self.result is None:
                self.banner.show(self.message or "판이 끝났습니다")
        else:
            self.banner.show(None)

    def _aim_barrels(self, state: GameState, me: TankState) -> None:
        """모든 탱크의 포신을 포탑 각과 높낮이대로 돌린다 (S-041). 수식 좌표축도 포신을 따라 돈다.

        예전에는 포신이 수식의 t = 0 접선을 가리켰지만, 이제는 포신 방향이 수식 좌표계(x = 포신 방향)를 정한다.
        """
        for t in state.tanks:
            view = self.tank_views.get(t.id)
            if view is not None:
                view.set_aim(-t.turret, t.elev)   # 게임 각은 왼쪽 +, 화면 회전은 오른쪽 +

    def show_fps_enabled(self) -> bool:
        """FPS 표시가 켜져 있으면 True."""
        return self.fps_text.enabled


def window_in_foreground() -> bool | None:
    """게임 창이 앞에 있어 키보드 포커스를 가지면 True, 아니면 False. 창 정보를 못 읽으면 None.

    Windows에서는 Win32로 맨 앞 창을 직접 비교한다 (B-030). Panda3D 창 속성만 보면
    설치본에서 창이 뒤로 가도 소리가 꺼지지 않았다. 그 밖의 OS는 Panda3D 속성을 쓴다.
    """
    fg = winime.is_foreground(winime.game_window_handle())
    if fg is not None:
        return fg
    try:
        win = application.base.win
        props = win.getProperties()
        if not props.hasForeground():
            return None
        return bool(props.getForeground())
    except Exception:
        return None


def run_app(session: Session, my_id: int | None = None, size: tuple[int, int] = (1600, 900),
            show_fps: bool = False) -> None:
    """창을 열고 session과 연결해 게임 화면을 돈다. 창을 닫으면 돌아온다."""
    app = Ursina(title="수식 탱크 대전", size=size, borderless=False, development_mode=False)
    setup_korean_font()
    winime.disable_ime(winime.game_window_handle())   # B-008: 한/영 키 뒤에도 입력칸에 글자가 들어가게
    window.color = color.rgb32(*scene.theme.SKY_HORIZON)
    GameClient(session, my_id, show_fps=show_fps, save_formulas=True)
    app.run()
