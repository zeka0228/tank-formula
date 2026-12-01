"""소리 모듈 테스트 (client/audio.py). 실제 소리 장치 없이 가짜 소리 객체로 확인한다."""

from __future__ import annotations

import pytest

from client import audio


class FakeSound:
    """Panda3D AudioSound 흉내: 불린 일을 기록한다."""

    def __init__(self, path):
        self.path = path
        self.calls: list = []
        self.playing = False
        self.loop = False
        self.volume = 1.0

    def play(self):
        self.calls.append("play")
        self.playing = True

    def stop(self):
        self.calls.append("stop")
        self.playing = False

    def setVolume(self, v):
        self.volume = v

    def setLoop(self, on):
        self.loop = on


def make_player(muted=False):
    """가짜 loader를 끼운 AudioPlayer와, 읽은 소리 목록."""
    loaded: dict[str, FakeSound] = {}

    def load(path):
        loaded[path.stem] = FakeSound(path)
        return loaded[path.stem]

    return audio.AudioPlayer(load_sfx=load, load_music=load, muted=muted), loaded


def test_all_sound_files_exist_and_are_ogg():
    """표에 있는 모든 소리의 파일이 저장소에 있고 OGG 형식이다."""
    names = [*audio.bgm_names(), *audio.SFX_VOLUME, *audio.LOOP_VOLUME]
    for name in names:
        path = audio.sound_path(name)
        assert path.exists(), name
        assert path.read_bytes()[:4] == b"OggS", name
    assert all(0 < v <= 1 for v in [audio.BGM_VOLUME, *audio.SFX_VOLUME.values(), *audio.LOOP_VOLUME.values()])


@pytest.mark.parametrize("kind, expected", [
    ("tank", ["explosion_big", "hit"]),
    ("terrain", ["explosion"]),
    ("timeout", ["explosion"]),
    ("broken", ["explosion"]),
    ("out", ["fizzle"]),
    ("fizzle", ["fizzle"]),
])
def test_impact_sounds(kind, expected):
    """착탄 종류마다 정해진 효과음이 난다. 폭발하는 종류는 app의 폭발 효과와 같다."""
    assert audio.impact_sounds(kind) == expected


def test_muted_by_env():
    """TANK_MUTE가 비었거나 0이면 소리 켬, 그 밖의 값이면 끔."""
    assert not audio.muted_by_env({})
    assert not audio.muted_by_env({"TANK_MUTE": "0"})
    assert audio.muted_by_env({"TANK_MUTE": "1"})


def test_play_uses_table_volume_and_caches():
    """효과음은 표의 음량으로 재생되고, 같은 소리는 한 번만 읽는다. 모르는 이름은 무시."""
    player, loaded = make_player()
    player.play("fire")
    player.play("fire", 0.5)
    assert loaded["fire"].calls == ["play", "play"]
    assert loaded["fire"].volume == pytest.approx(audio.SFX_VOLUME["fire"] * 0.5)
    player.play("no_such_sound")
    assert "no_such_sound" not in loaded


def test_loop_only_changes_on_state_change():
    """반복 소리는 매 프레임 불러도 켜질 때 한 번, 꺼질 때 한 번만 동작한다."""
    player, loaded = make_player()
    for _ in range(3):
        player.set_loop("engine", True)
    assert loaded["engine"].calls == ["play"] and loaded["engine"].loop
    for _ in range(3):
        player.set_loop("engine", False)
    assert loaded["engine"].calls == ["play", "stop"]


def test_bgm_and_mute_toggle():
    """BGM은 한 번만 시작한다. 음소거하면 BGM과 반복 소리가 멈추고, 풀면 다시 난다."""
    player, loaded = make_player()
    player.start_bgm()
    player.start_bgm()
    bgm = loaded[audio.BGM]
    assert bgm.calls == ["play"] and bgm.loop and bgm.volume == pytest.approx(audio.BGM_VOLUME)
    player.set_loop("shell_fly", True)
    assert player.toggle_mute() is True
    assert not bgm.playing and not loaded["shell_fly"].playing
    player.play("fire")
    assert "fire" not in loaded            # 음소거 중에는 효과음을 읽지도 않는다
    assert player.toggle_mute() is False
    assert bgm.playing and loaded["shell_fly"].playing


def test_starts_muted_and_survives_broken_loader():
    """처음부터 음소거면 아무것도 재생하지 않는다. 소리를 못 읽어도 예외가 밖으로 나오지 않는다."""
    player, loaded = make_player(muted=True)
    player.start_bgm()
    player.play("fire")
    assert loaded == {}

    def broken(path):
        raise OSError("소리 장치 없음")

    bad = audio.AudioPlayer(load_sfx=broken, load_music=broken, muted=False)
    bad.start_bgm()
    bad.play("fire")
    bad.set_loop("engine", True)
    bad.set_loop("engine", False)
    assert bad.toggle_mute() is True


def test_background_silences_and_restores_without_restart():
    """창이 백그라운드로 가면 BGM과 반복 소리 음량이 0이 되고 효과음은 나지 않는다.
    돌아오면 원래 음량으로 되살리고, BGM을 처음부터 다시 틀지 않는다."""
    player, loaded = make_player()
    player.start_bgm()
    loop_name = next(iter(audio.LOOP_VOLUME))
    player.set_loop(loop_name, True)
    bgm = loaded[audio.BGM]
    player.set_background(True)
    assert bgm.volume == 0.0 and loaded[loop_name].volume == 0.0
    assert bgm.calls == ["play"]                 # 멈추지 않는다
    sfx = next(iter(audio.SFX_VOLUME))
    player.play(sfx)
    assert sfx not in loaded                     # 백그라운드에서는 효과음을 내지 않는다
    player.set_background(False)
    assert bgm.volume == audio.BGM_VOLUME and loaded[loop_name].volume == audio.LOOP_VOLUME[loop_name]
    assert bgm.calls == ["play"]


def test_background_keeps_user_mute():
    """M으로 끈 상태에서는 포커스가 돌아와도 소리가 켜지지 않는다."""
    player, loaded = make_player()
    player.start_bgm()
    player.toggle_mute()
    player.set_background(True)
    player.set_background(False)
    assert loaded[audio.BGM].playing is False


def test_loop_started_in_background_is_silent():
    """백그라운드 중에 켜진 반복 소리는 음량 0으로 시작하고, 돌아오면 들린다."""
    player, loaded = make_player()
    player.set_background(True)
    loop_name = next(iter(audio.LOOP_VOLUME))
    player.set_loop(loop_name, True)
    assert loaded[loop_name].volume == 0.0
    player.set_background(False)
    assert loaded[loop_name].volume == audio.LOOP_VOLUME[loop_name]


def test_bgm_track_list():
    """BGM이 두 곡 이상이고, 다음 곡 넘기기가 목록을 한 바퀴 돈다."""
    names = audio.bgm_names()
    assert len(names) >= 2 and names[0] == audio.BGM and len(set(names)) == len(names)
    assert all(audio.bgm_title(n) for n in names)
    name = audio.BGM
    seen = []
    for _ in names:
        name = audio.next_bgm_name(name)
        seen.append(name)
    assert sorted(seen) == sorted(names) and seen[-1] == audio.BGM
    assert audio.next_bgm_name("없는 곡") == audio.BGM
    assert audio.bgm_title("없는 곡") == audio.BGM_TRACKS[0][1]


def test_next_bgm_stops_old_and_plays_new():
    """BGM을 바꾸면 앞 곡이 멈추고 새 곡이 반복으로 나온다. 음량은 설정 음량을 따른다."""
    player, loaded = make_player()
    player.set_volumes(0.5, 1.0)
    player.start_bgm()
    first = audio.BGM
    second = player.next_bgm()
    assert second == audio.bgm_names()[1] and player.bgm == second
    assert not loaded[first].playing
    assert loaded[second].playing and loaded[second].loop
    assert loaded[second].volume == pytest.approx(audio.BGM_VOLUME * 0.5)
    # 한 바퀴 돌면 첫 곡으로 돌아온다
    for _ in range(len(audio.bgm_names()) - 1):
        player.next_bgm()
    assert player.bgm == first and loaded[first].playing and not loaded[second].playing


def test_set_bgm_before_start_and_while_muted():
    """틀기 전에 고르면 start_bgm이 그 곡을 틀고, 음소거 중에 바꾸면 소리를 켤 때 새 곡이 나온다."""
    player, loaded = make_player()
    second = audio.bgm_names()[1]
    assert player.set_bgm(second) == second
    assert loaded == {}                       # 아직 아무것도 틀지 않았다
    player.start_bgm()
    assert loaded[second].playing and audio.BGM not in loaded
    assert player.set_bgm("없는 곡") == audio.BGM and loaded[audio.BGM].playing

    muted, loaded2 = make_player(muted=True)
    muted.start_bgm()
    muted.next_bgm()
    assert not any(s.playing for s in loaded2.values())
    muted.toggle_mute()
    assert loaded2[second].playing and not loaded2.get(audio.BGM, FakeSound(None)).playing


def test_mute_in_background_off_keeps_sound():
    """설정 "백그라운드에서 소리 끄기"를 끄면 창이 뒤로 가도 소리가 그대로 난다 (B-022)."""
    player, loaded = make_player()
    player.set_mute_in_background(False)
    player.start_bgm()
    player.set_background(True)
    assert player.background is False
    assert loaded[audio.BGM].volume == audio.BGM_VOLUME
    sfx = next(iter(audio.SFX_VOLUME))
    player.play(sfx)
    assert sfx in loaded                         # 효과음도 낸다


def test_turning_setting_off_in_background_restores_sound():
    """이미 백그라운드라 줄여 둔 상태에서 설정을 끄면 바로 원래 음량으로 돌아온다 (B-022)."""
    player, loaded = make_player()
    player.start_bgm()
    player.set_background(True)
    assert loaded[audio.BGM].volume == 0.0
    player.set_mute_in_background(False)
    assert player.background is False and loaded[audio.BGM].volume == audio.BGM_VOLUME
