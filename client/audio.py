"""BGM과 효과음 재생 (06 렌더링과 UI · 소리).

소리 파일은 assets/audio/의 OGG이고, 전부 tools/make_audio.py가 합성해 만든 것이다 (외부 음원 없음).
이 모듈은 "어떤 일에 어떤 소리를 어떤 크기로 내는가"만 정하고, 실제 재생은 Panda3D의 loader에 맡긴다.

- 소리 장치가 없거나 파일을 못 읽어도 게임은 그대로 돌아가야 하므로 모든 재생은 실패해도 조용히 넘어간다.
- BGM은 여러 곡이고(BGM_TRACKS) 설정 화면에서 바꾼다. 고른 곡은 설정 파일에 남는다.
- 환경 변수 TANK_MUTE=1이면 처음부터 소리를 끈 채 시작한다. 게임 중에는 M 키로 켜고 끈다.
- 위쪽 표와 함수는 ursina 없이 테스트한다. AudioPlayer는 소리를 읽는 함수(load)를 바꿔 끼울 수 있다.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

AUDIO_DIR = Path(__file__).resolve().parent.parent / "assets" / "audio"

# BGM 목록: (파일 이름, 화면에 보이는 곡 이름). 설정 화면의 "바꾸기"로 차례대로 돈다.
BGM_TRACKS: list[tuple[str, str]] = [
    ("bgm_sports_day", "맑은 날 운동회"),
    ("bgm_after_school", "방과 후 소다"),
    ("bgm_fireworks", "한밤의 불꽃놀이"),
]
BGM = BGM_TRACKS[0][0]     # 기본 곡
BGM_VOLUME = 0.52          # BGM은 효과음과 말소리를 가리지 않게 작게 깐다

# 효과음 이름 → 음량 (0~1). 파일 이름은 <이름>.ogg
SFX_VOLUME: dict[str, float] = {
    "fire": 0.9,            # 발사
    "explosion": 0.85,      # 지형 착탄 등 보통 폭발
    "explosion_big": 1.0,   # 탱크 직격
    "hit": 0.7,             # 명중 알림 벨
    "fizzle": 0.6,          # 불발, 지도 밖
    "click": 0.5,           # 버튼, 미리보기 전환
    "error": 0.6,           # 발사 거부, 오류
    "turn": 0.55,           # 차례 바뀜
    "start": 0.7,           # 판 시작
    "win": 0.85,            # 판 종료
}

# 반복 재생하는 소리 → 음량
LOOP_VOLUME: dict[str, float] = {
    "shell_fly": 0.35,      # 포탄이 나는 동안
    "engine": 0.3,          # 탱크가 움직이는 동안
}


def bgm_names() -> list[str]:
    """BGM 파일 이름 목록."""
    return [name for name, _ in BGM_TRACKS]


def bgm_title(name: str) -> str:
    """BGM의 곡 이름. 모르는 이름이면 기본 곡의 이름."""
    return dict(BGM_TRACKS).get(name, BGM_TRACKS[0][1])


def next_bgm_name(name: str) -> str:
    """목록에서 name 다음 곡 (끝이면 처음으로). 모르는 이름이면 기본 곡."""
    names = bgm_names()
    return names[(names.index(name) + 1) % len(names)] if name in names else BGM


def sound_path(name: str) -> Path:
    """소리 이름의 파일 경로."""
    return AUDIO_DIR / f"{name}.ogg"


def impact_sounds(kind: str) -> list[str]:
    """착탄 종류(ImpactKind)에 맞는 효과음 이름들.

    탱크 직격은 큰 폭발 + 명중 벨, 지형·시간 초과·궤적 끊김은 보통 폭발,
    지도 밖과 불발은 폭발 없이 바람 빠지는 소리.
    """
    if kind == "tank":
        return ["explosion_big", "hit"]
    if kind in ("terrain", "timeout", "broken", "obstacle"):   # obstacle: 공중 장애물 (17)
        return ["explosion"]
    return ["fizzle"]


def muted_by_env(env: dict | None = None) -> bool:
    """환경 변수 TANK_MUTE가 켜져 있으면 True ("", "0"은 꺼짐)."""
    value = (env if env is not None else os.environ).get("TANK_MUTE", "")
    return value not in ("", "0")


def _panda_loader() -> tuple[Callable[[Path], object], Callable[[Path], object]]:
    """Panda3D loader로 (효과음 읽기, 음악 읽기) 함수를 만든다. 음악은 따로 관리되는 채널을 쓴다."""
    from panda3d.core import Filename
    from ursina import application

    loader = application.base.loader

    def load_sfx(path: Path):
        return loader.loadSfx(Filename.from_os_specific(str(path)))

    def load_music(path: Path):
        return loader.loadMusic(Filename.from_os_specific(str(path)))

    return load_sfx, load_music


class AudioPlayer:
    """게임 소리 전체를 맡는다. 소리 객체는 처음 쓸 때 한 번 읽어 두고 다시 쓴다.

    load_sfx, load_music은 경로를 받아 Panda3D AudioSound 같은 객체
    (play, stop, setVolume, setLoop, status)를 돌려주는 함수. 주지 않으면 Panda3D loader를 쓴다.
    """

    def __init__(self, load_sfx: Callable[[Path], object] | None = None,
                 load_music: Callable[[Path], object] | None = None, muted: bool | None = None):
        self.muted = muted_by_env() if muted is None else muted
        self._load_sfx = load_sfx
        self._load_music = load_music if load_music is not None else load_sfx
        self._sounds: dict[str, object | None] = {}
        self._looping: set[str] = set()     # 지금 울리고 있어야 하는 반복 소리
        self._bgm_on = False
        self.bgm = BGM                      # 지금 고른 BGM (설정 화면에서 바꾼다)
        self.background = False             # 창이 백그라운드면 True: 효과음을 내지 않고 반복 소리 음량을 0으로
        self.mute_in_background = True      # 설정 "백그라운드에서 소리 끄기" (B-022). False면 창이 뒤에 있어도 소리가 난다
        self.music_scale = 1.0              # 설정 화면의 BGM 음량 (기본 음량에 곱함)
        self.sfx_scale = 1.0                # 설정 화면의 효과음 음량 (반복 효과음 포함)

    # 읽기 ---------------------------------------------------------------------
    def _get(self, name: str, music: bool = False):
        """소리 객체를 읽거나(처음) 꺼낸다. 실패하면 None을 기억해 두고 다시 시도하지 않는다."""
        if name in self._sounds:
            return self._sounds[name]
        sound = None
        try:
            if self._load_sfx is None:
                self._load_sfx, self._load_music = _panda_loader()
            path = sound_path(name)
            if path.exists():
                sound = (self._load_music if music else self._load_sfx)(path)
        except Exception:
            sound = None
        self._sounds[name] = sound
        return sound

    @staticmethod
    def _safe(action: Callable[[], object]) -> None:
        """소리 장치 문제로 예외가 나도 게임이 멈추지 않게 감싼다."""
        try:
            action()
        except Exception:
            pass

    # 효과음 --------------------------------------------------------------------
    def play(self, name: str, volume: float = 1.0) -> None:
        """효과음을 한 번 낸다. volume은 표의 기본 음량에 곱해진다."""
        if self.muted or self.background or name not in SFX_VOLUME:
            return
        sound = self._get(name)
        if sound is None:
            return
        self._safe(lambda: (sound.setVolume(SFX_VOLUME[name] * volume * self.sfx_scale), sound.play()))

    def play_impact(self, kind: str) -> None:
        """착탄 종류에 맞는 효과음들을 낸다."""
        for name in impact_sounds(kind):
            self.play(name)

    # 반복 소리 -----------------------------------------------------------------
    def set_loop(self, name: str, on: bool) -> None:
        """반복 소리를 켜거나 끈다. 매 프레임 불러도 상태가 바뀔 때만 실제로 재생/정지한다."""
        if name not in LOOP_VOLUME or (name in self._looping) == on:
            return
        if on:
            self._looping.add(name)
            if not self.muted:
                self._start_loop(name, self._loop_volume(name))
        else:
            self._looping.discard(name)
            sound = self._get(name)
            if sound is not None:
                self._safe(sound.stop)

    def _start_loop(self, name: str, volume: float, music: bool = False) -> None:
        """소리 하나를 반복으로 틀기 시작한다."""
        sound = self._get(name, music)
        if sound is not None:
            vol = 0.0 if self.background else volume
            self._safe(lambda: (sound.setLoop(True), sound.setVolume(vol), sound.play()))

    def _loop_volume(self, name: str) -> float:
        """반복 소리의 실제 음량 (기본 음량 × 설정 음량)."""
        if name in bgm_names():
            return BGM_VOLUME * self.music_scale
        return LOOP_VOLUME[name] * self.sfx_scale

    def set_volumes(self, music: float, sfx: float) -> None:
        """설정 화면의 음량(0~1)을 바꾸고, 울리고 있는 반복 소리에 바로 반영한다."""
        self.music_scale = min(1.0, max(0.0, music))
        self.sfx_scale = min(1.0, max(0.0, sfx))
        if self.muted or self.background:
            return
        playing = ([self.bgm] if self._bgm_on else []) + list(self._looping)
        for name in playing:
            sound = self._sounds.get(name)
            if sound is not None:
                self._safe(lambda snd=sound, v=self._loop_volume(name): snd.setVolume(v))

    def stop_loops(self) -> None:
        """BGM을 뺀 반복 소리(엔진, 포탄 비행음)를 모두 끈다. 화면을 바꿀 때 쓴다."""
        for name in list(self._looping):
            self.set_loop(name, False)

    # BGM ----------------------------------------------------------------------
    def start_bgm(self) -> None:
        """BGM을 반복 재생한다. 이미 틀었으면 아무 일도 하지 않는다."""
        if self._bgm_on:
            return
        self._bgm_on = True
        if not self.muted:
            self._start_loop(self.bgm, self._loop_volume(self.bgm), music=True)

    def set_bgm(self, name: str) -> str:
        """BGM을 name으로 바꾼다. 틀고 있었다면 앞 곡을 멈추고 새 곡을 처음부터 튼다. 고른 곡 이름을 돌려준다.

        모르는 이름이면 기본 곡으로 둔다 (설정 파일이 옛 것이거나 손으로 고친 경우).
        """
        if name not in bgm_names():
            name = BGM
        if name == self.bgm:
            return name
        old = self._sounds.get(self.bgm)
        if old is not None:
            self._safe(old.stop)
        self.bgm = name
        if self._bgm_on and not self.muted:
            self._start_loop(name, self._loop_volume(name), music=True)
        return name

    def next_bgm(self) -> str:
        """다음 BGM으로 넘긴다. 바뀐 곡의 파일 이름을 돌려준다."""
        return self.set_bgm(next_bgm_name(self.bgm))

    # 음소거 --------------------------------------------------------------------
    def toggle_mute(self) -> bool:
        """M 키: 전체 소리를 끄거나 켠다. 바뀐 뒤의 음소거 상태를 돌려준다."""
        self.muted = not self.muted
        if self.muted:
            for name in [self.bgm, *LOOP_VOLUME]:
                sound = self._sounds.get(name)
                if sound is not None:
                    self._safe(sound.stop)
        else:
            if self._bgm_on:
                self._start_loop(self.bgm, self._loop_volume(self.bgm), music=True)
            for name in self._looping:
                self._start_loop(name, self._loop_volume(name))
        return self.muted

    # 백그라운드 -----------------------------------------------------------------
    def set_mute_in_background(self, on: bool) -> None:
        """설정 "백그라운드에서 소리 끄기"를 바꾼다 (B-022).

        끄는 순간 이미 백그라운드라서 줄여 둔 소리가 있으면 바로 되살린다.
        """
        self.mute_in_background = on
        if not on:
            self.set_background(False)

    def set_background(self, background: bool) -> None:
        """창이 포커스를 잃으면 소리를 줄이고, 돌아오면 되살린다. 매 프레임 불러도 바뀔 때만 동작한다.

        반복 소리는 멈추지 않고 음량만 0으로 둔다. 그래서 돌아왔을 때 BGM이 처음부터 다시 시작하지 않는다.
        M 키 음소거와는 따로 기억한다 (백그라운드에서 돌아와도 M으로 끈 소리는 꺼진 채로).
        """
        background = background and self.mute_in_background   # 설정이 꺼져 있으면 뒤에 있어도 앞에 있는 것처럼
        if background == self.background:
            return
        self.background = background
        if self.muted:
            return
        playing = [(self.bgm, self._loop_volume(self.bgm))] if self._bgm_on else []
        playing += [(n, self._loop_volume(n)) for n in self._looping]
        for name, volume in playing:
            sound = self._sounds.get(name)
            if sound is not None:
                vol = 0.0 if background else volume
                self._safe(lambda snd=sound, v=vol: snd.setVolume(v))
