"""화면 전체의 색과 패널 모양 (06 렌더링과 UI · 그래픽 스타일). 담당: 에이전트 D.

밝은 하늘색과 흰색을 바탕으로 한 파스텔 톤, 셀 셰이딩(명암을 몇 단계로만 나눔), 둥근 흰 패널에
하늘색 강조선을 쓰는 맑은 애니메이션풍 스타일이다. 특정 게임의 그림, 로고, 글꼴, UI 그림은 쓰지 않는다.
색 값은 모두 여기서만 정하고 다른 파일은 이름으로 가져다 쓴다.
"""

from __future__ import annotations

from ursina import Entity, color
from ursina.models.procedural.quad import Quad

PX = 1 / 900   # UI 좌표 1 = 화면 높이, 목업 기준 1 px


def rgb(r: int, g: int, b: int, a: int = 255):
    """0~255 정수로 Ursina 색을 만든다."""
    return color.rgba32(r, g, b, a)


# 하늘과 대기 -----------------------------------------------------------------
SKY_TOP = (74, 160, 255)        # 하늘 꼭대기 (진한 하늘색)
SKY_MID = (140, 200, 255)
SKY_HORIZON = (226, 243, 255)   # 지평선 (거의 흰 하늘색)
FOG = rgb(214, 236, 255)        # 먼 곳을 흐리게 덮는 안개 색
SEA = rgb(150, 205, 245)        # 지도 밖 바닥 (옅은 호수색)
CLOUD = rgb(255, 255, 255, 235)
CLOUD_SHADE = rgb(222, 236, 252, 235)

# 지형 (셀 셰이딩 단계별 색은 scene.terrain_mesh_data가 계산) ----------------
GRASS_LOW = (150, 222, 172)     # 낮은 곳 풀색
GRASS_HIGH = (226, 246, 184)    # 높은 곳 연두
ROCK = (232, 222, 190)          # 아주 가파른 곳 (모래빛)
CONTOUR = (255, 255, 255)       # 등고선 (흰색, 반투명으로 섞음)

# 탱크: 0번 하늘색, 1번 분홍, 2번 민트, 3번 라벤더 -------------------------------
# 파스텔 톤: 흰색을 많이 섞은 몸 색, 궤도와 리본은 몸 색과 어울리는 다른 파스텔.
# 1대1과 4인 개인전은 탱크 번호, 2대2 팀전은 팀 번호(A팀 하늘색, B팀 분홍)로 고른다 (hud.color_index, S-038)
TANK_MAIN = [(150, 208, 255), (255, 170, 200), (150, 222, 190), (205, 190, 255)]
TANK_LIGHT = [(222, 241, 255), (255, 226, 236), (226, 248, 238), (240, 234, 255)]
TANK_DARK = [(186, 178, 242), (255, 226, 160), (255, 214, 150), (168, 220, 255)]  # 궤도 색 (이름은 예전 그대로)
TANK_BOW = [(255, 236, 150), (168, 232, 208), (255, 190, 210), (255, 236, 150)]   # 귀 옆 리본
TANK_EYE = rgb(78, 66, 110)                         # 눈 (검정 대신 짙은 보라)
BLUSH = rgb(255, 158, 186)                          # 볼 터치
OUTLINE = rgb(112, 98, 156)     # 만화풍 외곽선 (짙은 남색 대신 부드러운 보라)
# 장갑판과 약점 (S-039). 장갑은 차갑고 단단해 보이는 은빛, 약점은 따뜻하고 말랑해 보이는 살구색으로 갈라
# 색만 봐도 "여긴 튕기고 여긴 아프다"가 읽히게 한다.
ARMOR = rgb(214, 224, 246)        # 장갑판
ARMOR_SHINE = rgb(255, 255, 255)  # 장갑판의 반짝이는 줄 (매끈해서 튕긴다는 느낌)
ARMOR_RIVET = rgb(150, 162, 208)  # 리벳
WEAK = rgb(255, 196, 170)         # 약점 (뒤 엔진 그릴, 위 해치)
WEAK_DARK = rgb(232, 138, 128)    # 약점의 틈과 테두리
BROKEN = rgb(150, 150, 168)       # 부서진 부위
BANDAGE = rgb(255, 250, 240)      # 부서진 부위에 붙는 반창고

# UI ------------------------------------------------------------------------
PANEL = rgb(255, 255, 255, 236)
PANEL_SOFT = rgb(240, 247, 255, 240)
FIELD = rgb(246, 250, 255, 255)
FIELD_ACTIVE = rgb(232, 244, 255, 255)
FIELD_LOCKED = rgb(228, 233, 240, 255)
ACCENT = rgb(32, 150, 255)       # 강조 하늘색
ACCENT_DARK = rgb(22, 104, 200)
PINK = rgb(255, 112, 150)        # 보조 강조 (상대, 경고 배지)
TEXT = rgb(36, 54, 84)           # 기본 글자 (짙은 남색)
TEXT_SUB = rgb(108, 126, 154)    # 보조 글자
TEXT_ON_ACCENT = rgb(255, 255, 255)
OK = rgb(48, 196, 150)
WARN = rgb(255, 184, 48)
DANGER = rgb(255, 88, 104)
BAR_BG = rgb(36, 54, 84, 28)
HP_COLORS = [rgb(64, 156, 255), rgb(255, 102, 124), rgb(40, 184, 136), rgb(140, 116, 230)]  # 탱크 색 순서
TURN_CARD = rgb(255, 247, 222, 248)   # 지금 차례인 탱크의 HP 카드 바탕 (옅은 크림)
ALLY = rgb(48, 196, 150)              # 2대2에서 아군 이름표 HP 막대
# 커스텀 방 대기실의 팀 색 (S-076): A팀 빨강, B팀 파랑. 글자는 진한 색, 자리 바탕은 옅은 색
TEAM_A = rgb(220, 60, 70)
TEAM_B = rgb(40, 100, 220)
TEAM_A_SOFT = rgb(255, 226, 228)       # 불투명: 반투명이면 뒤 판과 그리는 순서에 따라 하얗게 덮인다
TEAM_B_SOFT = rgb(216, 230, 255)
FUEL = rgb(255, 176, 64)
CANON = rgb(30, 160, 130)        # 정규화 식 글자색

# 메인 화면 파스텔 보조색 (PR #23의 탱크 색과 맞춘다: 라벤더 궤도, 크림 노랑, 민트 리본, 분홍)
TOGGLE_ON = rgb(28, 170, 124)     # 켬/끔 버튼: 켬 (진한 민트)
TOGGLE_OFF = rgb(120, 132, 156)   # 켬/끔 버튼: 끔 (진한 회색)
BUTTON_SOFT = rgb(226, 240, 255)  # 보조 버튼 바탕 (옅은 하늘색)
LAVENDER = rgb(186, 178, 242)
LAVENDER_SOFT = rgb(240, 236, 255, 240)
CREAM = rgb(255, 214, 120)
CREAM_SOFT = rgb(255, 247, 222, 240)
MINT = rgb(120, 214, 178)
MINT_SOFT = rgb(232, 250, 242, 240)
PINK_SOFT = rgb(255, 236, 243, 240)
SKY_SOFT = rgb(234, 245, 255, 240)
PURPLE_TEXT = rgb(112, 98, 156)   # 외곽선과 같은 부드러운 보라 (제목 글자)
# 프로필 색 (S-030): 프로필 동그라미 바탕. 흰 글자가 보이도록 파스텔보다 조금 진하게
PROFILE_COLORS = [rgb(96, 176, 255), rgb(255, 128, 170), rgb(72, 196, 150), rgb(150, 136, 232),
                  rgb(250, 180, 60), rgb(255, 140, 110)]
PROFILE_COLOR_NAMES = ["하늘", "분홍", "민트", "라벤더", "크림", "복숭아"]

# 궤적과 효과 -------------------------------------------------------------------
PREVIEW = rgb(255, 128, 64)
GHOST = rgb(120, 140, 175, 170)
AXIS = {"x": rgb(255, 92, 104), "y": rgb(48, 196, 120), "z": rgb(40, 140, 255)}


def panel(parent, position, size, origin=(-0.5, 0.5), col=None, radius_px: float = 14,
          accent: bool = True, shadow: bool = True) -> Entity:
    """둥근 모서리 패널을 만든다. size는 UI 단위 (w, h). accent면 위쪽에 하늘색 강조선을 긋는다.

    그림자는 아래로 4 px 내린 반투명 남색 패널을 뒤에 깐다.
    """
    w, h = size
    col = col if col is not None else PANEL
    radius = min(0.5, radius_px * PX / h)
    model = Quad(radius=radius, aspect=w / h)
    root = Entity(parent=parent, position=position)
    if shadow:
        Entity(parent=root, model=Quad(radius=radius, aspect=w / h), origin=origin, scale=(w, h),
               position=(0, -4 * PX, 0.002), color=rgb(30, 60, 110, 40))
    body = Entity(parent=root, model=model, origin=origin, scale=(w, h), color=col)
    if accent:
        # 위 테두리 안쪽의 짧은 강조선 (왼쪽 위에서 시작)
        ox = -(origin[0] + 0.5) * w
        oy = -(origin[1] - 0.5) * h
        Entity(parent=root, model=Quad(radius=0.5, aspect=12), origin=(-0.5, 0.5),
               position=(ox + 14 * PX, oy - 5 * PX, -0.002), scale=(36 * PX, 3 * PX), color=ACCENT)
    root.body = body
    return root
