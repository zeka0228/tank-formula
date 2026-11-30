"""3인칭 어깨 너머 카메라, 포탄 추적 (06 렌더링과 UI). 담당: 에이전트 D.

- 기본: 차례인 탱크의 뒤 왼쪽 위 (수평 거리 12 m, 높이 5 m, 왼쪽으로 1.5 m).
- 마우스 오른쪽 버튼을 누른 채 움직이면 탱크 주위를 돌려 본다 (차체 방향과 별개).
  명세는 "마우스 이동"이지만, 수식 입력칸을 마우스로 눌러야 하므로 오른쪽 버튼을 누를 때만 돌린다 (S-005).
- 휠: 카메라 거리. 가운데 버튼: 시점을 차체 정면으로 되돌림.
- 포탄이 날면 포탄 뒤를 따라가고, 착탄 후 1.5초 동안 그 자리에서 착탄점을 보다가 탱크로 돌아온다.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from core.types import Vec3
from client.scene import forward_vec, right_vec

# 기본값 (06 · camera.py 행, 추측 값)
BACK_DISTANCE = 12.0     # 탱크 뒤로 수평 거리 (m)
HEIGHT = 5.0             # 탱크 위로 높이 (m)
SHOULDER = 1.5           # 왼쪽으로 비켜 서는 거리 (m)
LOOK_AHEAD = 6.0         # 탱크보다 이만큼 앞을 본다 (탱크가 화면 아래쪽에 오도록)
ZOOM_MIN, ZOOM_MAX = 0.5, 2.5    # 휠로 조절하는 거리 배율 범위
PITCH_MIN, PITCH_MAX = 5.0, 65.0 # 내려다보는 각도 범위 (도)
HOLD_AFTER_IMPACT = 1.5  # 착탄 후 정지 시간 (초)
MOUSE_YAW_SPEED = 200.0  # 마우스 가로 이동 1(화면 높이)당 회전 각도
MOUSE_PITCH_SPEED = 120.0


@dataclass
class Orbit:
    """사용자가 마우스로 바꾸는 시점 값. 차체 방향과 별개로 저장한다."""

    view_yaw: float = 0.0                                          # 차체 정면 기준 추가 회전 (도, 반시계 +)
    pitch: float = math.degrees(math.atan2(HEIGHT, BACK_DISTANCE))  # 내려다보는 각도 (약 22.6도)
    zoom: float = 1.0                                              # 거리 배율

    def rotate(self, dx: float, dy: float) -> None:
        """마우스 이동량(화면 단위)만큼 시점을 돌린다. 위아래 각도는 범위 안으로 자른다."""
        self.view_yaw = (self.view_yaw - dx * MOUSE_YAW_SPEED) % 360.0
        self.pitch = min(PITCH_MAX, max(PITCH_MIN, self.pitch - dy * MOUSE_PITCH_SPEED))

    def zoom_by(self, steps: float) -> None:
        """휠 한 칸마다 거리를 10%씩 바꾼다. 위로 굴리면(+) 가까워진다."""
        self.zoom = min(ZOOM_MAX, max(ZOOM_MIN, self.zoom * (0.9 ** steps)))

    def reset(self) -> None:
        """가운데 버튼: 차체 정면 뒤로 되돌린다. 거리와 각도는 기본값으로."""
        self.view_yaw = 0.0
        self.pitch = Orbit.pitch
        self.zoom = 1.0


def follow_pose(target: Vec3, body_yaw: float, orbit: Orbit) -> tuple[Vec3, Vec3]:
    """탱크 위치와 차체 yaw로 카메라 (위치, 바라볼 점)을 구한다.

    카메라는 (차체 yaw + view_yaw) 방향의 뒤쪽, 위쪽, 왼쪽 어깨 너머에 선다.
    """
    yaw = body_yaw + orbit.view_yaw
    f = forward_vec(yaw)
    r = right_vec(yaw)
    dist = math.hypot(BACK_DISTANCE, HEIGHT) * orbit.zoom
    back = dist * math.cos(math.radians(orbit.pitch))
    up = dist * math.sin(math.radians(orbit.pitch))
    side = SHOULDER * orbit.zoom
    pos = (
        target[0] - f[0] * back - r[0] * side,
        target[1] + up + 1.0,
        target[2] - f[2] * back - r[2] * side,
    )
    look = (
        target[0] + f[0] * LOOK_AHEAD,
        target[1] + 1.5,
        target[2] + f[2] * LOOK_AHEAD,
    )
    return pos, look


def chase_pose(shell: Vec3, prev: Vec3) -> tuple[Vec3, Vec3]:
    """날아가는 포탄을 비스듬히 뒤에서 따라가는 카메라 (위치, 바라볼 점).

    진행 방향의 수평 성분 뒤 11 m, 오른쪽 7 m, 위 4 m에 서서 포탄보다 조금 앞을 본다.
    바로 뒤에서 보면 궤적 꼬리가 한 점으로 겹쳐 보이므로 옆으로 비켜 서서 곡선이 드러나게 한다.
    수직으로만 움직이면 방향을 못 정하므로 그때는 옆 위쪽에서 본다.
    """
    dx, dz = shell[0] - prev[0], shell[2] - prev[2]
    n = math.hypot(dx, dz)
    if n < 1e-6:
        return (shell[0] + 9.0, shell[1] + 5.0, shell[2] - 9.0), shell
    ux, uz = dx / n, dz / n
    rx, rz = uz, -ux     # 진행 방향의 오른쪽 (scene.right_vec과 같은 약속)
    pos = (shell[0] - ux * 11.0 + rx * 7.0, shell[1] + 4.0, shell[2] - uz * 11.0 + rz * 7.0)
    look = (shell[0] + ux * 3.0, shell[1], shell[2] + uz * 3.0)
    return pos, look


def look_rotation(pos: Vec3, target: Vec3) -> tuple[float, float]:
    """pos에서 target을 보는 Ursina 회전 (rotation_x, rotation_y)을 구한다. 기울기(roll)는 항상 0.

    Entity.look_at은 최단 회전 쿼터니언을 써서 화면이 옆으로 기울 수 있으므로 직접 계산한다.
    Ursina: rotation_y = θ이면 정면 (sin θ, 0, cos θ), rotation_x가 +면 아래를 본다.
    """
    dx, dy, dz = target[0] - pos[0], target[1] - pos[1], target[2] - pos[2]
    horiz = math.hypot(dx, dz)
    yaw = math.degrees(math.atan2(dx, dz)) if horiz > 1e-9 else 0.0
    pitch = math.degrees(math.atan2(-dy, horiz)) if (horiz > 1e-9 or abs(dy) > 1e-9) else 0.0
    return pitch, yaw


def shake_offset_amplitude(amplitude: float, left: float, total: float) -> float:
    """흔들림 세기: 남은 시간 비율의 제곱으로 줄어든다 (처음 세고 빠르게 잦아듦)."""
    if total <= 0 or left <= 0:
        return 0.0
    k = min(1.0, left / total)
    return amplitude * k * k


def smooth_factor(dt: float, rate: float = 6.0) -> float:
    """프레임 속도와 상관없이 일정하게 따라가도록 지수 감쇠 보간 계수를 구한다 (0~1)."""
    return 1.0 - math.exp(-rate * max(0.0, dt))


# ---------------------------------------------------------------------------
# Ursina 카메라 연결
# ---------------------------------------------------------------------------

from ursina import Entity, Vec3 as UVec3, camera, held_keys, mouse, time  # noqa: E402


class CameraRig(Entity):
    """Ursina 카메라를 움직이는 엔티티. 모드: follow(탱크) / chase(포탄) / hold(착탄점)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.orbit = Orbit()
        self.mode = "follow"
        self.target: Vec3 = (0.0, 0.0, 0.0)
        self.body_yaw = 0.0
        self._shell_prev: Vec3 | None = None
        self._shell_pos: Vec3 | None = None
        self._hold_until = 0.0
        self._clock = 0.0
        self._look = UVec3(0, 0, 0)
        self._shake_amp = 0.0       # 흔들림 세기 (m)
        self._shake_left = 0.0      # 남은 흔들림 시간 (초)
        self._shake_total = 1.0
        # 카메라를 이 엔티티에 붙이지 않고 매 프레임 world_position을 직접 정한다
        camera.fov = 70

    # 외부에서 부르는 메서드 -------------------------------------------------
    def follow(self, target: Vec3, body_yaw: float) -> None:
        """따라갈 탱크 위치와 차체 방향을 갱신한다."""
        self.target = target
        self.body_yaw = body_yaw

    def chase(self, shell: Vec3) -> None:
        """포탄 추적 모드로 바꾸거나 포탄 위치를 갱신한다."""
        if self.mode != "chase":
            self.mode = "chase"
            self._shell_prev = shell
        else:
            self._shell_prev = self._shell_pos
        self._shell_pos = shell

    def hold(self, impact: Vec3) -> None:
        """착탄점에서 1.5초 멈춘다. 그 뒤 자동으로 탱크 추적으로 돌아간다."""
        self.mode = "hold"
        self._shell_pos = impact
        self._hold_until = self._clock + HOLD_AFTER_IMPACT

    def shake(self, amplitude: float, duration: float) -> None:
        """카메라를 잠깐 흔든다 (발사, 폭발). 더 센 흔들림이 오면 그것으로 바꾼다."""
        if amplitude >= self._shake_amp * (self._shake_left / self._shake_total if self._shake_total else 0):
            self._shake_amp, self._shake_left, self._shake_total = amplitude, duration, max(1e-6, duration)

    @property
    def view_yaw_world(self) -> float:
        """지금 카메라가 바라보는 수평 방향 (게임 yaw 단위, 미니맵 부채꼴용)."""
        return self.body_yaw + self.orbit.view_yaw

    # Ursina 이벤트 ----------------------------------------------------------
    def input(self, key: str) -> None:
        """휠과 가운데 버튼을 처리한다."""
        if key == "scroll up":
            self.orbit.zoom_by(1)
        elif key == "scroll down":
            self.orbit.zoom_by(-1)
        elif key == "middle mouse down":
            self.orbit.reset()

    def update(self) -> None:
        """매 프레임 모드에 맞는 위치로 부드럽게 옮긴다."""
        self._clock += time.dt
        if held_keys["right mouse"]:
            self.orbit.rotate(mouse.velocity[0], mouse.velocity[1])
        if self.mode == "hold" and self._clock >= self._hold_until:
            self.mode = "follow"

        if self.mode == "chase" and self._shell_pos is not None:
            pos, look = chase_pose(self._shell_pos, self._shell_prev or self._shell_pos)
            k = smooth_factor(time.dt, 4.0)
        elif self.mode == "hold" and self._shell_pos is not None:
            # 착탄 후 정지: 카메라는 그 자리에 멈추고 착탄점만 바라본다
            cp = camera.world_position
            pos, look = (cp.x, cp.y, cp.z), self._shell_pos
            k = smooth_factor(time.dt, 5.0)
        else:
            pos, look = follow_pose(self.target, self.body_yaw, self.orbit)
            k = smooth_factor(time.dt, 8.0)
        camera.world_position = camera.world_position + (UVec3(*pos) - camera.world_position) * k
        self._look = self._look + (UVec3(*look) - self._look) * k
        self._aim_camera()
        if self._shake_left > 0:
            self._shake_left = max(0.0, self._shake_left - time.dt)
            amp = shake_offset_amplitude(self._shake_amp, self._shake_left, self._shake_total)
            camera.world_position += UVec3(random.uniform(-amp, amp), random.uniform(-amp, amp),
                                           random.uniform(-amp, amp))

    def _aim_camera(self) -> None:
        """카메라가 self._look을 기울기 없이 바라보게 한다."""
        cp = camera.world_position
        rx, ry = look_rotation((cp.x, cp.y, cp.z), (self._look.x, self._look.y, self._look.z))
        camera.world_rotation = UVec3(rx, ry, 0)

    def snap(self) -> None:
        """보간 없이 바로 목표 위치로 옮긴다 (판 시작 때)."""
        pos, look = follow_pose(self.target, self.body_yaw, self.orbit)
        camera.world_position = UVec3(*pos)
        self._look = UVec3(*look)
        self._aim_camera()
