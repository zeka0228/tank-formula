"""BGM과 효과음을 직접 합성해 assets/audio/에 OGG로 저장하는 스크립트.

모든 소리는 이 파일의 코드(사인파, 톱니파, 사각파, 잡음과 필터)만으로 만든다.
외부 음원, 샘플, 다른 곡의 선율은 쓰지 않는다. 그래서 결과물도 이 저장소의 것이다.

    python -X utf8 tools/make_audio.py            # 전부 다시 만든다
    python -X utf8 tools/make_audio.py bgm        # BGM만
    python -X utf8 tools/make_audio.py sfx        # 효과음만

필요한 것 (게임 실행에는 필요 없고, 소리를 다시 만들 때만): numpy, scipy, ffmpeg(libvorbis).
난수는 고정 seed라 같은 환경에서 다시 돌리면 같은 파형이 나온다.

BGM "맑은 날 운동회" (가제): D장조, 164 BPM, 44마디(약 64초) 반복. 신스 중심 편곡
(유니즌 톱니파 리드와 화음, 8분음표로 끊는 화음, 펌핑, 칩튠 아르페지오, 반짝이는 고음).
  전주 4 → 절 8 → 빌드업 4 → 드롭 8 → 쉬어 가기 8 → 빌드업 4 → 드롭 8 → (처음으로)
  빌드업은 스네어 연타 두 마디 뒤, 응원 박수 "짝 짝 / 짝짝짝 / 짝짝짝 짝 / (쉬고) 짝 짝"만 남는 두 마디
  (누구나 쓰는 응원 리듬, `CHEER`. 곡에서 여기에만 나온다), 짧은 정적, 그리고 드롭.
BGM 2 "방과 후 소다" (가제): F장조, 138 BPM, 40마디(약 70초) 반복. 엇박 베이스의 하우스풍 (bgm2)
BGM 3 "한밤의 불꽃놀이" (가제): G단조, 128 BPM, 44마디(82.5초) 반복. 조용한 구간과 드롭의 낙차가 큰 빅룸 하우스풍 (bgm3)
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
from scipy import signal

SR = 44100                      # 표본화 주파수 (Hz)
OUT_DIR = Path(__file__).resolve().parent.parent / "assets" / "audio"
RNG = np.random.default_rng(20261130)


# ---------------------------------------------------------------------------
# 기본 도구: 파형, 포락선, 필터
# ---------------------------------------------------------------------------


def hz(midi: float) -> float:
    """MIDI 음 번호를 주파수로 (69 = A4 = 440 Hz)."""
    return 440.0 * 2 ** ((midi - 69) / 12)


def _polyblep(phase: np.ndarray, dt: np.ndarray | float) -> np.ndarray:
    """톱니파의 꺾이는 곳을 부드럽게 다듬는 보정값 (PolyBLEP).

    그냥 톱니파는 급하게 꺾이는 곳에서 가청 대역 밖 성분이 접혀 들어와 거친 잡음이 난다.
    꺾이는 앞뒤 한 표본씩만 2차 다항식으로 눌러 주면 훨씬 깨끗해진다.
    """
    out = np.zeros_like(phase)
    lo = phase < dt
    t = phase[lo] / (dt[lo] if isinstance(dt, np.ndarray) else dt)
    out[lo] = 2 * t - t * t - 1
    hi = phase > 1 - dt
    t = (phase[hi] - 1) / (dt[hi] if isinstance(dt, np.ndarray) else dt)
    out[hi] = t * t + 2 * t + 1
    return out


def saw(freq, n: int, phase0: float = 0.0) -> np.ndarray:
    """톱니파 n표본. freq는 숫자 또는 표본별 주파수 배열."""
    dt = np.broadcast_to(np.asarray(freq, dtype=float) / SR, (n,))
    phase = (phase0 + np.concatenate(([0.0], np.cumsum(dt)[:-1]))) % 1.0
    return 2 * phase - 1 - _polyblep(phase, dt.copy())


def square(freq, n: int, width: float = 0.5, phase0: float = 0.0) -> np.ndarray:
    """사각파: 위상이 width만큼 어긋난 톱니파 둘의 차."""
    return (saw(freq, n, phase0) - saw(freq, n, phase0 + width)) * 0.5


def sine(freq, n: int, phase0: float = 0.0) -> np.ndarray:
    """사인파. freq가 배열이면 주파수가 변하는 소리 (누적 위상)."""
    dt = np.broadcast_to(np.asarray(freq, dtype=float) / SR, (n,))
    phase = phase0 + np.concatenate(([0.0], np.cumsum(dt)[:-1]))
    return np.sin(2 * np.pi * phase)


def noise(n: int) -> np.ndarray:
    """흰 잡음 (-1 ~ 1)."""
    return RNG.uniform(-1.0, 1.0, n)


def adsr(n: int, a: float, d: float, s: float, r: float) -> np.ndarray:
    """ADSR 포락선 (초 단위 어택, 디케이, 서스테인 높이, 릴리스). 길이 n표본에 맞춘다."""
    na, nd, nr = int(a * SR), int(d * SR), int(r * SR)
    ns = max(0, n - na - nd - nr)
    env = np.concatenate([
        np.linspace(0, 1, na, endpoint=False),
        np.linspace(1, s, nd, endpoint=False),
        np.full(ns, s),
        np.linspace(s, 0, nr),
    ])
    if len(env) < n:
        env = np.concatenate([env, np.zeros(n - len(env))])
    return env[:n]


def decay(n: int, tau: float) -> np.ndarray:
    """지수 감쇠 포락선. tau초마다 약 37%로 줄어든다."""
    return np.exp(-np.arange(n) / (tau * SR))


def lowpass(x: np.ndarray, cutoff: float, order: int = 2) -> np.ndarray:
    """저역 통과 필터 (버터워스)."""
    sos = signal.butter(order, min(cutoff, SR * 0.45), "lowpass", fs=SR, output="sos")
    return signal.sosfilt(sos, x, axis=0)


def highpass(x: np.ndarray, cutoff: float, order: int = 2) -> np.ndarray:
    """고역 통과 필터."""
    sos = signal.butter(order, cutoff, "highpass", fs=SR, output="sos")
    return signal.sosfilt(sos, x, axis=0)


def bandpass(x: np.ndarray, lo: float, hi: float, order: int = 2) -> np.ndarray:
    """대역 통과 필터."""
    sos = signal.butter(order, [lo, min(hi, SR * 0.45)], "bandpass", fs=SR, output="sos")
    return signal.sosfilt(sos, x, axis=0)


def fade_edges(x: np.ndarray, ms: float = 3.0) -> np.ndarray:
    """앞뒤 몇 ms를 부드럽게 여닫아 '틱' 소리를 막는다."""
    n = min(len(x) // 2, int(ms / 1000 * SR))
    if n > 0:
        ramp = np.linspace(0, 1, n)
        x = x.copy()
        x[:n] *= ramp
        x[-n:] *= ramp[::-1]
    return x


class Mix:
    """스테레오 합성 버퍼. 반복 재생용으로, 끝을 넘어간 잔향은 처음으로 접어 넣는다."""

    def __init__(self, seconds: float, tail: float = 4.0):
        self.n = int(round(seconds * SR))
        self.buf = np.zeros((self.n + int(tail * SR), 2))

    def add(self, t: float, mono: np.ndarray, gain: float = 1.0, pan: float = 0.0) -> None:
        """t초 위치에 모노 소리를 더한다. pan은 -1(왼쪽) ~ 1(오른쪽), 일정 출력 방식."""
        i = int(round(t * SR))
        if i >= len(self.buf):
            return
        mono = mono[: len(self.buf) - i]
        ang = (pan + 1) * np.pi / 4
        self.buf[i:i + len(mono), 0] += mono * gain * np.cos(ang)
        self.buf[i:i + len(mono), 1] += mono * gain * np.sin(ang)

    def add_stereo(self, t: float, st: np.ndarray, gain: float = 1.0) -> None:
        """t초 위치에 스테레오 소리를 더한다."""
        i = int(round(t * SR))
        st = st[: len(self.buf) - i]
        self.buf[i:i + len(st)] += st * gain

    def looped(self) -> np.ndarray:
        """끝을 넘어간 꼬리를 처음에 더해 이음매 없이 반복되는 버퍼를 돌려준다."""
        out = self.buf[: self.n].copy()
        tail = self.buf[self.n:]
        out[: len(tail)] += tail[: self.n]
        return out


def reverb(x: np.ndarray, seconds: float = 1.3, bright: float = 5000.0) -> np.ndarray:
    """간단한 잔향: 지수 감쇠하는 잡음(가짜 공간 응답)과 합성곱한다. 스테레오 입력, 스테레오 출력."""
    n = int(seconds * SR)
    out = np.zeros((len(x) + n - 1, 2))
    for ch in range(2):
        ir = lowpass(noise(n) * decay(n, seconds / 5), bright)
        ir[: int(0.012 * SR)] = 0          # 처음 12 ms는 비워 원음과 겹치지 않게
        ir /= np.sqrt(np.sum(ir ** 2))
        out[:, ch] = signal.fftconvolve(x[:, ch], ir)
    return out


def master(x: np.ndarray, peak_db: float = -1.0, drive: float = 1.4) -> np.ndarray:
    """마무리: 초저역 제거 → 부드러운 클리핑(tanh)으로 소리를 단단하게 → 최대값 맞추기."""
    x = highpass(x, 28.0)
    x = x / (np.sqrt(np.mean(x ** 2)) + 1e-12) * 0.2    # RMS를 먼저 맞추고
    x = np.tanh(x * drive)                               # 큰 봉우리만 눌러 준다
    return x / np.max(np.abs(x)) * 10 ** (peak_db / 20)


def save_ogg(name: str, x: np.ndarray, quality: int = 5) -> Path:
    """-1~1 실수 배열을 16비트 WAV로 쓴 뒤 ffmpeg으로 OGG Vorbis로 바꿔 저장한다."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    channels = 1 if pcm.ndim == 1 else pcm.shape[1]
    out = OUT_DIR / f"{name}.ogg"
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm.tobytes())
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "libvorbis",
                        "-q:a", str(quality), "-map_metadata", "-1", "-bitexact", str(out)], check=True)
    print(f"{out.name}: {len(x) / SR:.2f}초, {out.stat().st_size / 1024:.0f} KB")
    return out


# ---------------------------------------------------------------------------
# 악기
# ---------------------------------------------------------------------------


def kick(length: float = 0.32) -> np.ndarray:
    """킥 드럼: 높은 음에서 빠르게 떨어지는 사인파 + 짧은 '딱' 소리."""
    n = int(length * SR)
    t = np.arange(n) / SR
    f = 48 + 150 * np.exp(-t / 0.028)
    body = sine(f, n) * decay(n, 0.11)
    click = highpass(noise(n), 3000) * decay(n, 0.004) * 0.35
    return fade_edges(np.tanh((body + click) * 1.6), 2)


def clap(length: float = 0.28) -> np.ndarray:
    """손뼉 + 스네어: 대역 통과 잡음을 살짝 어긋나게 세 번 겹치고, 낮은 통 소리를 섞는다."""
    n = int(length * SR)
    out = np.zeros(n)
    for delay, g in ((0.0, 0.7), (0.011, 0.6), (0.023, 1.0)):
        k = int(delay * SR)
        out[k:] += bandpass(noise(n - k), 900, 5500) * decay(n - k, 0.07) * g
    tone = sine(np.linspace(230, 170, n), n) * decay(n, 0.05) * 0.6
    return fade_edges(out * 0.6 + tone, 1)


def hat(open_: bool = False) -> np.ndarray:
    """하이햇: 고역 잡음. 닫힌 것은 아주 짧게, 열린 것은 길게."""
    n = int((0.22 if open_ else 0.05) * SR)
    return fade_edges(highpass(noise(n), 7500) * decay(n, 0.07 if open_ else 0.014), 0.5)


def crash(length: float = 2.2) -> np.ndarray:
    """크래시 심벌: 긴 고역 잡음."""
    n = int(length * SR)
    return highpass(noise(n), 4500) * decay(n, 0.55)


def riser(length: float) -> np.ndarray:
    """고조부의 '쉬이이익' 올라가는 잡음: 통과 대역과 음량이 함께 커진다."""
    n = int(length * SR)
    x = noise(n)
    k = np.linspace(0, 1, n)
    # 필터 주파수를 시간에 따라 바꾸는 대신, 어두운 잡음에서 밝은 잡음으로 서서히 섞는다
    return (lowpass(x, 900) * (1 - k) + bandpass(x, 2500, 9000) * k) * k ** 2


def bass_note(midi: float, length: float) -> np.ndarray:
    """베이스: 톱니파 + 한 옥타브 아래 사각파를 저역 통과시킨 통통 튀는 소리."""
    n = int(length * SR)
    f = hz(midi)
    x = saw(f, n) * 0.7 + square(f / 2, n) * 0.5 + sine(f, n) * 0.5
    x = lowpass(x, 900) * 0.6 + lowpass(x, 2600) * 0.4 * decay(n, 0.05)
    return fade_edges(x * adsr(n, 0.004, 0.08, 0.7, 0.03), 1)


def supersaw_chord(midis, length: float, voices: int = 7, spread: float = 0.18) -> np.ndarray:
    """슈퍼소우 화음 (스테레오): 음마다 조금씩 어긋난 톱니파 여러 개를 좌우로 펼친다."""
    n = int(length * SR)
    out = np.zeros((n, 2))
    for m in midis:
        for v in range(voices):
            k = v / (voices - 1) - 0.5                       # -0.5 ~ 0.5
            x = saw(hz(m + k * 2 * spread), n, RNG.uniform())
            ang = (k * 1.6 + 1) * np.pi / 4
            out[:, 0] += x * np.cos(ang)
            out[:, 1] += x * np.sin(ang)
    out /= len(midis) * np.sqrt(voices)
    out = lowpass(out, 5200) * 0.75 + highpass(out, 5200) * 0.25
    return out * adsr(n, 0.006, 0.09, 0.75, 0.05)[:, None]


def pad_chord(midis, length: float) -> np.ndarray:
    """부드러운 패드 화음 (스테레오): 어두운 톱니파 + 사인파, 느린 어택."""
    n = int(length * SR)
    out = np.zeros((n, 2))
    for i, m in enumerate(midis):
        for det, pan in ((-0.07, -0.6), (0.07, 0.6)):
            x = saw(hz(m + det), n, RNG.uniform()) * 0.5 + sine(hz(m), n) * 0.6
            ang = (pan + 1) * np.pi / 4
            out[:, 0] += x * np.cos(ang)
            out[:, 1] += x * np.sin(ang)
    out = lowpass(out / len(midis), 1800)
    return out * adsr(n, 0.05, 0.2, 0.8, 0.12)[:, None]


def pluck(midi: float, length: float = 0.22, bright: float = 1.0) -> np.ndarray:
    """플럭 (튕기는 신스): 사각파가 밝게 시작해 금방 어두워지며 줄어든다."""
    n = int(length * SR)
    f = hz(midi)
    x = square(f, n, 0.35) * 0.7 + saw(f * 2, n) * 0.2
    dark = lowpass(x, 1400)
    env_f = decay(n, 0.035) * bright
    return fade_edges((dark * (1 - env_f) + x * env_f) * decay(n, 0.09), 1)


def lead_note(midi: float, length: float) -> np.ndarray:
    """리드: 사각파 + 톱니파, 길게 끄는 음에는 떨림(비브라토)이 서서히 들어간다."""
    n = int(length * SR)
    t = np.arange(n) / SR
    vib = 1 + 0.006 * np.sin(2 * np.pi * 6.2 * t) * np.clip((t - 0.14) / 0.15, 0, 1)
    f = hz(midi) * vib
    # 음 머리에 아주 짧게 아래에서 미끄러져 올라오는 꾸밈 (통통 튀는 느낌)
    f = f * (1 - 0.03 * np.exp(-t / 0.012))
    x = square(f, n, 0.5) * 0.55 + saw(f, n) * 0.35 + sine(f * 2, n) * 0.12
    x = lowpass(x, 6500)
    return fade_edges(x * adsr(n, 0.006, 0.07, 0.72, 0.045), 1)


def bell(midi: float, length: float = 0.6) -> np.ndarray:
    """벨 (FM 합성): 사인파의 위상을 다른 사인파로 흔들어 맑은 종소리를 만든다."""
    n = int(length * SR)
    t = np.arange(n) / SR
    f = hz(midi)
    mod = np.sin(2 * np.pi * f * 3.5 * t) * 1.6 * np.exp(-t / 0.09)
    x = np.sin(2 * np.pi * f * t + mod) + 0.3 * np.sin(2 * np.pi * f * 2 * t)
    return fade_edges(x * decay(n, length / 4) * adsr(n, 0.002, 0.01, 1.0, 0.02), 1)


# ---------------------------------------------------------------------------
# BGM 전용 신스 악기
# ---------------------------------------------------------------------------


def unison_saw(freq, n: int, voices: int = 7, spread: float = 0.22) -> np.ndarray:
    """유니즌 톱니파 (스테레오): 조금씩 음이 어긋난 톱니파 여러 개를 좌우로 펼친다.

    freq는 숫자 또는 표본별 주파수 배열. spread는 가장 바깥 목소리가 어긋나는 정도 (반음 단위).
    신스 특유의 두껍고 넓게 퍼지는 소리가 여기서 나온다.
    """
    out = np.zeros((n, 2))
    f = np.asarray(freq, dtype=float)
    for v in range(voices):
        k = v / (voices - 1) - 0.5                        # -0.5 ~ 0.5
        x = saw(f * 2 ** (k * 2 * spread / 12), n, RNG.uniform())
        ang = (k * 1.7 + 1) * np.pi / 4
        out[:, 0] += x * np.cos(ang)
        out[:, 1] += x * np.sin(ang)
    return out / np.sqrt(voices)


def synth_chord(midis, length: float, bright: float = 1.0) -> np.ndarray:
    """신스 화음 (스테레오): 음마다 유니즌 톱니파 + 한 옥타브 위를 얇게 겹친다.

    bright가 클수록 고음이 많이 열린다 (0~1). 음 머리에서 밝았다가 살짝 닫히는 필터 느낌을 섞는다.
    """
    n = int(length * SR)
    out = np.zeros((n, 2))
    for m in midis:
        out += unison_saw(hz(m), n, 7, 0.24)
        out += unison_saw(hz(m + 12), n, 3, 0.16) * 0.35
    out /= len(midis)
    dark = lowpass(out, 1500 + 3500 * bright)
    open_env = (0.35 + 0.65 * decay(n, 0.12))[:, None] * bright
    out = dark * (1 - open_env) + out * open_env
    return out * adsr(n, 0.005, 0.1, 0.8, 0.05)[:, None]


def gate_wobble(n: int, step: float, floor: float = 0.12) -> np.ndarray:
    """화음을 step초마다 '왑-왑' 끊어 주는 음량 곡선: 매 칸 처음에 크게 열렸다가 톱니 모양으로 줄어든다."""
    t = (np.arange(n) / SR) % step / step
    attack = np.clip(t / 0.06, 0, 1)                      # 칸 머리의 '틱'을 막는 짧은 어택
    return attack * (floor + (1 - floor) * (1 - t) ** 1.6)


def synth_lead(midi: float, length: float, prev: float | None = None, bite: float = 1.0) -> np.ndarray:
    """신스 리드 (스테레오): 전기가 흐르는 듯한 전자음 리드.

    유니즌 톱니파에 세 가지를 겹쳐 "찌릿한" 느낌을 낸다.
      - FM 층: 사인파의 위상을 두 배 빠른 사인파로 흔든다. 음 머리에서 세게 흔들려 "쨍" 하고 튄다
      - 펄스 폭이 흔들리는 사각파 (PWM): 소리가 계속 꿈틀거린다
      - 필터 훑기: 음 머리에서 밝게 열렸다가 닫히고, 그 자리에 좁은 대역을 세워 "와우" 하는 공명을 만든다
    마지막에 tanh로 눌러 찌그러뜨려 거친 배음을 더한다. bite는 이 전기 느낌의 세기 (0이면 부드럽다).
    prev(바로 앞 음)가 있으면 그 음에서 미끄러져 들어온다 (포르타멘토). 길게 끄는 음에는 비브라토.
    """
    n = int(length * SR)
    t = np.arange(n) / SR
    start = prev if prev is not None else midi - 0.5
    glide = midi + (start - midi) * np.exp(-t / 0.022)    # 음 높이가 0.02초쯤에 걸쳐 목표 음으로 붙는다
    vib = 0.16 * np.sin(2 * np.pi * 6.0 * t) * np.clip((t - 0.16) / 0.12, 0, 1)
    f = hz(glide + vib)
    phase = 2 * np.pi * np.cumsum(f) / SR
    body = unison_saw(f, n, 5, 0.17)
    # FM 층: 흔드는 세기가 음 머리에서 크고 금방 줄어든다
    index = bite * (1.2 + 3.2 * np.exp(-t / 0.05))
    fm = np.sin(phase + index * np.sin(2 * phase))
    # PWM 층: 펄스 폭이 0.2~0.5 사이를 오간다 (톱니파 둘의 차로 만든다)
    width = 0.35 + 0.15 * np.sin(2 * np.pi * 3.1 * t)
    frac = (phase / (2 * np.pi)) % 1.0
    pwm = lowpass(np.where(frac < width, 1.0, -1.0), 11000)
    mono_layer = (fm * 0.5 * bite + pwm * 0.32)[:, None]
    raw = body + mono_layer
    # 필터 훑기: 어두운 소리와 밝은 소리를 포락선으로 섞고, 2.4 kHz 언저리 공명을 음 머리에 얹는다
    sweep = np.exp(-t / 0.09)[:, None]
    dark = lowpass(raw, 2600)
    bright = lowpass(raw, 12000)
    reso = bandpass(raw, 1900, 3000) * 1.6 * bite
    out = dark * (1 - 0.75 * sweep) + bright * (0.45 + 0.55 * sweep) * 0.75 + reso * (0.35 + 0.65 * sweep)
    out = np.tanh(out * (1.0 + 0.9 * bite)) / np.tanh(1.0 + 0.9 * bite)   # 찌그러뜨려 거친 배음을 더한다
    return out * fade_edges(adsr(n, 0.003, 0.06, 0.8, 0.04), 1)[:, None]


def chip(midi: float, length: float, width: float = 0.25) -> np.ndarray:
    """칩튠 음: 좁은 사각파(펄스파) 그대로. 옛 게임기 같은 또랑또랑한 소리."""
    n = int(length * SR)
    return fade_edges(square(hz(midi), n, width) * adsr(n, 0.002, 0.03, 0.65, 0.02), 1)


def sparkle(midi: float, length: float = 0.3) -> np.ndarray:
    """반짝이는 높은 음: 사인파 + 한 옥타브 위, 아주 빨리 줄어든다."""
    n = int(length * SR)
    f = hz(midi)
    return fade_edges((sine(f, n) + 0.4 * sine(f * 2, n) + 0.15 * sine(f * 3, n)) * decay(n, 0.07), 1)


def synth_bass(midi: float, length: float) -> np.ndarray:
    """신스 베이스: 어긋난 톱니파 둘(으르렁거림) + 한 옥타브 아래 사인파(무게), 필터가 열렸다 닫힌다."""
    n = int(length * SR)
    f = hz(midi)
    x = saw(f * 1.006, n) + saw(f * 0.994, n, 0.3) + square(f, n) * 0.6
    growl = lowpass(x, 700) * 0.55 + lowpass(x, 3200) * 0.6 * decay(n, 0.06)[:n]
    sub = sine(f / 2 if midi >= 43 else f, n) * 0.7
    return fade_edges((growl + sub) * adsr(n, 0.004, 0.08, 0.75, 0.03), 1)


def pitch_riser(length: float) -> np.ndarray:
    """후렴 직전 '피유우웅' 올라가는 음: 주파수가 두 옥타브 넘게 올라가는 사각파 + 사인파."""
    n = int(length * SR)
    k = np.linspace(0, 1, n)
    f = 220 * 2 ** (k ** 1.5 * 2.6)
    return lowpass(square(f, n, 0.3) * 0.5 + sine(f, n), 8000) * k ** 1.5


def roll_snare(k: float) -> np.ndarray:
    """빌드업 연타용 스네어. k(0~1)가 커질수록 통 소리가 높아지고 잡음이 밝아져 조여 오는 느낌을 낸다."""
    n = int(0.16 * SR)
    f0 = 170 + 230 * k
    tone = sine(np.linspace(f0 * 1.3, f0, n), n) * decay(n, 0.045)
    snap = bandpass(noise(n), 1200 + 1500 * k, 7000 + 3000 * k) * decay(n, 0.05)
    return fade_edges(tone * 0.7 + snap * 0.8, 1)


def cheer_clap(strong: float = 1.0) -> np.ndarray:
    """응원 박수 '팡!': 여러 사람이 조금씩 어긋나게 치는 손뼉 + 북 같은 낮은 울림.

    손뼉 여섯 번을 0~25 ms 사이에 흩뿌려 겹치면 한 사람이 아니라 응원석이 치는 것처럼 들린다.
    """
    n = int(0.34 * SR)
    out = np.zeros(n)
    for _ in range(6):
        k = int(RNG.uniform(0, 0.025) * SR)
        lo = RNG.uniform(700, 1100)
        out[k:] += bandpass(noise(n - k), lo, lo * 6) * decay(n - k, RNG.uniform(0.04, 0.075)) * RNG.uniform(0.6, 1.0)
    t = np.arange(n) / SR
    drum = sine(75 + 90 * np.exp(-t / 0.03), n) * decay(n, 0.09) * 1.1     # 큰북
    return fade_edges(np.tanh((out * 0.5 + drum * strong) * 1.4), 1)


def drop_impact() -> np.ndarray:
    """드롭 첫 박의 '팡!': 뚝 떨어지는 긴 저음 + 터지는 잡음 + 길게 퍼지는 고음. 정적 뒤에 와서 크게 들린다."""
    n = int(2.4 * SR)
    t = np.arange(n) / SR
    boom = sine(32 + 150 * np.exp(-t / 0.06), n) * decay(n, 0.6)
    punch = sine(90 + 260 * np.exp(-t / 0.02), n) * decay(n, 0.05)        # 맨 앞의 단단한 타격
    burst = bandpass(noise(n), 600, 14000) * decay(n, 0.11) * 1.1
    wash = highpass(noise(n), 4500) * decay(n, 0.75) * 0.45
    return fade_edges(np.tanh((boom * 1.3 + punch + burst) * 1.5) + wash, 2)


def downlifter(length: float = 1.4) -> np.ndarray:
    """후렴 첫 박의 '쉬이이' 내려가는 잡음: 밝은 잡음에서 어두운 잡음으로 넘어가며 사라진다."""
    n = int(length * SR)
    x = noise(n)
    k = np.linspace(0, 1, n)
    return (bandpass(x, 3000, 11000) * (1 - k) + lowpass(x, 1200) * k) * (1 - k) ** 2


# ---------------------------------------------------------------------------
# BGM
# ---------------------------------------------------------------------------

BPM = 164
BEAT = 60 / BPM
S16 = BEAT / 4              # 16분음표 길이 (초)
BAR = BEAT * 4

# 화음: (베이스 음, 화음 구성음). D장조. 7음·9음을 얹어 맑고 달콤한 색을 낸다
CH = {
    "D": (38, [62, 66, 69, 76]),      # Dadd9
    "Em": (40, [59, 62, 64, 67]),     # Em7
    "F#m": (42, [61, 64, 66, 69]),    # F#m7
    "G": (43, [62, 66, 69, 71]),      # Gmaj9 (근음 없이)
    "A": (45, [61, 64, 69, 71]),      # Aadd9
    "Bm": (47, [62, 66, 69, 74]),     # Bm7
}

# 구성: (구간 이름, 마디별 화음)
# pre = 드럼 빌드업 (끝 한 박은 정적), chorus = 드롭. 빌드업 → 드롭이 두 번 나온다
SECTIONS = [
    ("intro", ["G", "A", "F#m", "Bm"]),
    ("verse", ["D", "A", "Bm", "F#m", "G", "D", "Em", "A"]),
    ("pre", ["G", "A", "Bm", "A"]),
    ("chorus", ["G", "A", "F#m", "Bm", "G", "A", "D", "D"]),
    ("break", ["D", "A", "D", "Bm", "G", "A", "F#m", "Bm"]),
    ("pre", ["G", "A", "Bm", "A"]),
    ("chorus2", ["G", "A", "F#m", "Bm", "G", "A", "D", "D"]),
]

# 선율: 마디마다 (시작 16분 위치, 길이(16분), MIDI 음). 직접 지은 가락이다.
# 음 수는 마디에 다섯 개쯤 (참고로 들은 곡들의 선율 음 밀도가 초당 3개 안팎이라 거기에 맞췄다).
# 후렴: 화음 찍기와 같은 3-3-2 엇박으로 "짧게, 짧게, 길게" 세 음을 놓고, 마디 끝에 두 음으로 대답한다.
CHORUS_MELODY = [
    [(0, 3, 83), (3, 3, 81), (6, 4, 78), (10, 2, 81), (12, 4, 83)],
    [(0, 3, 81), (3, 3, 78), (6, 4, 76), (12, 2, 78), (14, 2, 81)],
    [(0, 3, 85), (3, 3, 83), (6, 4, 81), (10, 2, 83), (12, 4, 85)],
    [(0, 4, 78), (4, 2, 74), (6, 2, 78), (8, 6, 83), (14, 2, 81)],
    [(0, 3, 83), (3, 3, 81), (6, 4, 86), (10, 2, 83), (12, 4, 86)],
    [(0, 3, 85), (3, 3, 83), (6, 4, 88), (10, 2, 85), (12, 2, 88), (14, 2, 90)],
    [(0, 4, 90), (4, 2, 88), (6, 2, 86), (8, 4, 81), (12, 2, 86), (14, 2, 88)],
    [(0, 3, 90), (3, 3, 88), (6, 8, 86)],
]
# 절: 같은 음 둘 "통통"으로 시작해 8분음표로 이어 가고, 마디 뒤쪽은 긴 음으로 받는다.
# 첫 마디와 다섯째 마디의 머리 네 음은 전주의 종소리 동기를 8분음표로 빠르게 되풀이한 것이다.
VERSE_MELODY = [
    [(0, 2, 78), (2, 2, 74), (4, 2, 76), (6, 2, 69), (8, 4, 74), (12, 2, 76), (14, 2, 78)],
    [(0, 2, 76), (2, 2, 76), (4, 2, 73), (6, 2, 76), (8, 6, 81)],
    [(0, 2, 74), (2, 2, 74), (4, 2, 78), (6, 2, 81), (8, 4, 83), (12, 2, 81), (14, 2, 78)],
    [(0, 4, 81), (4, 2, 78), (6, 2, 76), (8, 6, 73), (14, 2, 76)],
    [(0, 2, 81), (2, 2, 76), (4, 2, 78), (6, 2, 74), (8, 4, 79), (12, 2, 79), (14, 2, 83)],
    [(0, 2, 78), (2, 2, 78), (4, 2, 74), (6, 2, 78), (8, 6, 81)],
    [(0, 2, 79), (2, 2, 76), (4, 2, 79), (6, 2, 83), (8, 4, 81), (12, 2, 79), (14, 2, 76)],
    [(0, 4, 85), (4, 2, 81), (6, 2, 85), (8, 2, 88), (10, 2, 85), (12, 4, 85)],
]
# 전주: 학교 종소리 "띵 동 댕 동 / 동 댕 띵 동" (웨스트민스터 종, 저작권이 끝난 옛 가락)과 같은 음 자리.
# 계이름으로 미 도 레 솔(낮은) / 솔(낮은) 레 미 도. D장조로 옮기면 파# 레 미 라 / 라 미 파# 레. 한 음이 2분음표.
INTRO_MELODY = [
    [(0, 8, 78), (8, 8, 74)],
    [(0, 8, 76), (8, 8, 69)],
    [(0, 8, 69), (8, 8, 76)],
    [(0, 8, 78), (8, 8, 74)],
]
# 쉬어 가는 구간: 학교 종소리 전체 (웨스트민스터 종의 정각 가락, 네 구절 열여섯 음)를 한 옥타브 위에서 울린다.
# 계이름으로 도 미 레 솔 / 도 레 미 도 / 미 도 레 솔 / 솔 레 미 도 (솔은 낮은 솔). 뒤 두 구절이 전주와 같다.
BREAK_MELODY = [
    [(0, 8, 86), (8, 8, 90)],
    [(0, 8, 88), (8, 8, 81)],
    [(0, 8, 86), (8, 8, 88)],
    [(0, 8, 90), (8, 8, 86)],
    [(0, 8, 90), (8, 8, 86)],
    [(0, 8, 88), (8, 8, 81)],
    [(0, 8, 81), (8, 8, 88)],
    [(0, 8, 90), (8, 8, 86)],
]
# 응원 박수 리듬 (경기장에서 누구나 치는 "짝 짝 / 짝짝짝 / 짝짝짝 짝 / (쉬고) 짝  짝" 박수). 빌드업 끝 두 마디에만 나온다.
# 4/4 두 마디, (16분 위치, 강세). 악보로는
#   첫 마디:  ♩  ♩>  ♪>♪  ♩>          (4분, 4분, 8분 둘, 4분)
#   둘째 마디: ♪>♪♪  ♪>  (쉼)  ♪ ♩>   (8분 넷, 셋째 박은 쉬고, 셋째 박 뒤 반 박과 넷째 박이 "렛츠 고" 자리)
CHEER = [
    [(0, False), (4, True), (8, True), (10, False), (12, True)],
    [(0, True), (2, False), (4, False), (6, True), (10, False), (12, True)],
]
STAB_STEPS = [0, 3, 6, 8, 11, 14]      # 화음을 찍는 16분 위치 (3-3-2 엇박)
ARP_ORDER = [0, 1, 2, 3, 2, 1, 0, 2]   # 아르페지오가 화음 구성음을 도는 순서
SPARKLE_ORDER = [3, 1, 2, 0, 3, 2, 1, 2, 0, 3, 1, 2, 3, 0, 2, 1]   # 반짝이 음이 화음 구성음을 도는 순서


def sidechain(n: int, depth: float = 0.8, release: float = 0.24) -> np.ndarray:
    """킥이 칠 때마다 음량이 푹 꺼졌다 돌아오는 펌핑 포락선 (한 박 주기)."""
    t = (np.arange(n) / SR) % BEAT
    return 1 - depth * np.clip(1 - t / release, 0, 1) ** 2


def render_bgm() -> np.ndarray:
    """BGM 전체를 합성해 반복 가능한 스테레오 배열로 돌려준다."""
    bars = [(name, i, chord) for name, chords in SECTIONS for i, chord in enumerate(chords)]
    total = len(bars) * BAR
    drums, bassbus, music, wet = Mix(total), Mix(total), Mix(total), Mix(total)
    # lead는 펌핑을 덜 받게 따로 모은다 (선율이 킥에 묻혀 출렁이지 않게)
    lead = Mix(total)
    k_snd, c_snd, h_snd, oh_snd = kick(), clap(), hat(), hat(True)
    cheer_snd = [cheer_clap() for _ in range(4)]     # 조금씩 다른 박수 네 가지를 돌려 쓴다

    def add_cheer(t0: float, idx: int, gain: float) -> None:
        """한 마디 분량의 응원 박수를 넣는다. 소리는 모두 같은 큰 박수이고 강세 있는 박만 조금 더 세다."""
        for j, (st, accent) in enumerate(CHEER[idx % 2]):
            snd = cheer_snd[(j + idx) % 4]
            g = gain * (1.0 if accent else 0.82)
            drums.add(t0 + st * S16, snd, g, pan=0.25 * np.sin(j * 2.1 + idx))
            wet.add(t0 + st * S16, snd, g * 0.5)

    def add_lead(t: float, note: np.ndarray, gain: float, echo: bool = True) -> None:
        """리드 음 하나를 넣고, 잔향과 점8분 메아리(왼쪽 → 오른쪽)를 붙인다."""
        lead.add_stereo(t, note, gain)
        wet.add_stereo(t, note, gain * 0.45)
        if echo:
            mono = note.mean(axis=1)
            lead.add(t + 3 * S16, mono, gain * 0.24, -0.75)
            lead.add(t + 6 * S16, mono, gain * 0.11, 0.75)

    for b, (sec, idx, chord) in enumerate(bars):
        t0 = b * BAR
        root, tones = CH[chord]
        chorus = sec.startswith("chorus")
        pre = sec == "pre"
        last_pre = pre and idx >= 2
        brk = sec == "break"
        # 빌드업 뒤 두 마디는 악기가 모두 빠지고 응원 박수만 남는다 (드롭 직전에 비워야 터진다)
        steps16 = 0 if last_pre else 16

        # 드럼 ---------------------------------------------------------------
        for beat in range(4):
            tb = t0 + beat * BEAT
            # 킥: 전주 앞 두 마디와 쉬어 가는 구간, 빌드업 뒤 두 마디에는 없다 (드롭에서 다시 들어와야 터진다)
            if not (sec == "intro" and idx < 2) and not brk and not last_pre:
                drums.add(tb, k_snd, 1.0 if chorus or pre else 0.8)
            if beat in (1, 3) and sec not in ("intro", "pre", "break"):
                drums.add(tb, c_snd, 0.75 if chorus else 0.5)
                wet.add(tb, c_snd, 0.25)
            # 엇박 열린 하이햇 ('쿵-치-쿵-치')
            if not (sec == "intro" and idx < 1) and not last_pre:
                drums.add(tb + BEAT / 2, oh_snd, 0.34 if chorus else (0.14 if brk else 0.24), pan=0.2)
        # 후렴은 짝수 마디 끝에 킥을 한 번 더 넣어 앞으로 쏠리는 느낌을 준다
        if chorus and idx % 2 == 1:
            drums.add(t0 + 14 * S16, k_snd, 0.75)
        for s in range(16):
            if chorus or (pre and idx < 2) or (sec == "verse" and s % 2 == 0) or (sec == "intro" and idx >= 2):
                accent = 0.2 if s % 4 == 0 else (0.13 if s % 2 == 0 else 0.08)
                drums.add(t0 + s * S16, h_snd, accent, pan=-0.25)
        # 후렴 넷째 마디마다 끝 박에 32분음표 하이햇 연타
        if chorus and idx % 4 == 3:
            for j in range(8):
                drums.add(t0 + 12 * S16 + j * S16 / 2, h_snd, 0.1 + 0.02 * j, pan=0.3)
        # 빌드업 앞 두 마디: 스네어 연타가 8분 → 16분으로 빨라지고, 커지고, 음이 높아진다
        if pre and idx < 2:
            hits = [j * 2.0 for j in range(8)] if idx == 0 else [float(j) for j in range(16)]
            for h16 in hits:
                k = (idx * 16 + h16) / 31                 # 연타 구간에서의 진행도 (0~1)
                sn = roll_snare(k)
                drums.add(t0 + h16 * S16, sn, 0.3 + 0.6 * k, pan=0.15 * np.sin(h16))
                wet.add(t0 + h16 * S16, sn, 0.1 + 0.15 * k)
        # 빌드업 뒤 두 마디: 다른 악기는 모두 멈추고 응원 박수만 남는다
        # 마지막 "렛츠 고" 자리의 두 번을 치고 바로 다음 박에 드롭이 터진다
        if last_pre:
            add_cheer(t0, idx, 1.0)
        # 후렴 직전 한 박: 짧은 필인 (마디 끝 16분 3개)
        if (sec == "intro" and idx == 3) or (sec == "verse" and idx == 7):
            for j, s in enumerate((13, 14, 15)):
                drums.add(t0 + s * S16, c_snd, 0.4 + 0.15 * j)
        if sec == "intro" and idx == 3:
            # 전주 → 절 이음새: 종소리가 끝나고 절이 불쑥 들어오지 않도록
            # 마지막 마디에 올라가는 잡음을 깔고, 끝 박에 절 첫 음(파#)으로 걸어 올라가는 세 음을 놓는다
            music.add(t0, riser(BAR), 0.16)
            wet.add(t0, riser(BAR), 0.1)
            for j, m in enumerate((71, 74, 76)):
                c = chip(m, S16 * 0.9)
                lead.add(t0 + (13 + j) * S16, c, 0.1 + 0.03 * j, -0.2 + 0.2 * j)
                wet.add(t0 + (13 + j) * S16, c, 0.05)
        if idx == 0 and sec == "verse":
            drums.add(t0, crash(), 0.25)
        if idx == 0 and chorus:
            # 드롭: 크래시 + 충격음 + 내려가는 잡음이 한꺼번에 터진다
            drums.add(t0, crash(3.2), 0.6)
            drums.add(t0, drop_impact(), 1.3)
            wet.add(t0, cheer_snd[0], 0.8)
            music.add(t0, downlifter(2.0), 0.5)

        # 베이스 -------------------------------------------------------------
        if sec == "intro" and idx < 2:
            pass
        elif brk:
            # 쉬어 가는 구간: 마디 첫 박에 긴 음 하나
            bassbus.add(t0, synth_bass(root + 12, BAR * 0.9), 0.5)
        elif last_pre:
            pass             # 빌드업 뒤 두 마디는 저음을 비워 드롭의 무게를 살린다
        elif chorus or pre:
            # 8분음표로 낮은 음과 옥타브 위를 번갈아 치는 통통 튀는 베이스
            for e in range(8):
                m = root + (12 if e % 2 else 0)
                bassbus.add(t0 + e * BEAT / 2, synth_bass(m, BEAT / 2 * 0.85), 0.9 if e % 2 == 0 else 0.7)
        else:
            # 절: 첫 박과 엇박에만 쳐서 가볍게
            for beat in range(4):
                bassbus.add(t0 + beat * BEAT + BEAT / 2, synth_bass(root + 12, BEAT / 2 * 0.8), 0.65)
            bassbus.add(t0, synth_bass(root, BEAT / 2 * 0.9), 0.7)

        # 화음 ---------------------------------------------------------------
        if chorus:
            # 한 마디 내내 깔리는 신스 화음을 8분음표로 '왑-왑' 끊는다. 2마디째 끝 박은 16분으로 잘게
            ch = synth_chord(tones, BAR * 1.0)
            n = len(ch)
            gate = gate_wobble(n, BEAT / 2)
            if idx % 2 == 1:
                cut = int(3 * BEAT * SR)
                gate[cut:] = gate_wobble(n - cut, S16)
            music.add_stereo(t0, ch * gate[:, None], 0.62)
            # 그 위에 3-3-2 엇박으로 한 옥타브 위 화음을 짧게 찍는다
            for s in STAB_STEPS:
                music.add_stereo(t0 + s * S16, synth_chord([m + 12 for m in tones[:3]], S16 * 1.8), 0.2)
        elif brk:
            music.add_stereo(t0, pad_chord(tones, BAR * 1.02), 0.4)
        elif pre:
            # 8분음표로 계속 찍으며 점점 밝아지고 커진다
            for e in range(steps16 // 2):
                k = (idx * 8 + e) / 16
                music.add_stereo(t0 + e * BEAT / 2, synth_chord(tones, BEAT / 2 * 0.8, bright=0.3 + 0.7 * k),
                                 0.3 + 0.3 * k)
        elif sec == "verse":
            # 절: 엇박('응-짝')에만 짧은 신스 화음
            for beat in range(4):
                music.add_stereo(t0 + beat * BEAT + BEAT / 2, synth_chord(tones, BEAT / 2 * 0.7, bright=0.55), 0.3)
        else:
            # 전주: 필터가 닫힌 어두운 화음이 마디마다 조금씩 열린다
            music.add_stereo(t0, synth_chord(tones, BAR, bright=0.1 + 0.2 * idx) * gate_wobble(int(BAR * SR), BEAT / 2)[:, None],
                             0.4)

        # 아르페지오 (16분음표 플럭, 좌우로 번갈아) ---------------------------
        arp_gain = {"intro": 0.36, "chorus": 0.12, "verse": 0.26, "pre": 0.26, "chorus2": 0.12, "break": 0.2}[sec]
        for s in range(steps16):
            if sec == "verse" and s % 4 == 3:
                continue     # 절에서는 군데군데 쉬어 리듬에 숨을 준다
            m = tones[ARP_ORDER[s % 8]] + (12 if (s // 8) % 2 else 0)
            bright = 0.5 + 0.5 * (b * 16 + s) / 64 if sec == "intro" else 1.0   # 전주는 점점 밝아진다
            p = pluck(m, bright=bright)
            pan = 0.55 if s % 2 else -0.55
            music.add(t0 + s * S16, p, arp_gain, pan)
            wet.add(t0 + s * S16, p, arp_gain * 0.35, -pan)

        # 반짝이 (아주 높은 16분음표, 후렴과 고조부) ---------------------------
        if chorus:
            for s in range(16):
                m = tones[SPARKLE_ORDER[(s + 5 * idx) % 16]] + 24
                sp = sparkle(m)
                pan = 0.8 * np.sin(s * 1.9 + idx)
                music.add(t0 + s * S16, sp, 0.085, pan)
                wet.add(t0 + s * S16, sp, 0.06, -pan)

        # 선율 ---------------------------------------------------------------
        if chorus:
            prev = None
            for s, ln, m in CHORUS_MELODY[idx]:
                add_lead(t0 + s * S16, synth_lead(m, ln * S16 * 0.94, prev), 0.36)
                if sec == "chorus2":
                    # 두 번째 후렴은 한 옥타브 위 칩튠 소리를 겹쳐 더 화려하게
                    lead.add(t0 + s * S16, chip(m + 12, ln * S16 * 0.9), 0.07, 0.3)
                prev = m
            # 2마디째마다 마지막 박에 32분음표 칩튠 아르페지오가 위로 솟구친다
            if idx % 4 == 3:
                run = [tones[j % 4] + 12 * (1 + j // 4) for j in range(8)]
                for j, m in enumerate(run):
                    c = chip(m, S16 / 2 * 0.95, 0.5)
                    lead.add(t0 + 12 * S16 + j * S16 / 2, c, 0.13, -0.5 + j / 7)
                    wet.add(t0 + 12 * S16 + j * S16 / 2, c, 0.05)
        elif sec == "verse":
            # 절: 칩튠 리드 + 전자음 리드 + 한 옥타브 위 벨을 얇게
            vprev = None
            for s, ln, m in VERSE_MELODY[idx]:
                c = chip(m, ln * S16 * 0.9)
                lead.add(t0 + s * S16, c, 0.2, -0.1)
                lead.add(t0 + (s + 3) * S16, c, 0.05, 0.7)
                wet.add(t0 + s * S16, c, 0.07)
                bl = bell(m + 12, max(0.3, ln * S16 * 1.4))
                lead.add(t0 + s * S16, bl, 0.06, 0.2)
                wet.add(t0 + s * S16, bl, 0.08)
                # 같은 가락을 전자음 리드로 얇게 겹친다 (절에서도 신스 느낌이 나도록)
                add_lead(t0 + s * S16, synth_lead(m, ln * S16 * 0.9, vprev, bite=0.7), 0.12, echo=False)
                vprev = m
        elif sec == "intro":
            # 전주: 종소리 가락, 뒤 두 마디에는 칩튠을 얇게 겹친다
            for s, ln, m in INTRO_MELODY[idx]:
                # 종소리: 제 음과 한 옥타브 위 벨을 함께 울린다
                bl = bell(m, ln * S16 * 1.6) + 0.5 * bell(m + 12, ln * S16 * 1.6)
                lead.add(t0 + s * S16, bl, 0.26, 0.1)
                wet.add(t0 + s * S16, bl, 0.26)
                if idx >= 2:
                    c = chip(m + 12, ln * S16 * 0.5)
                    lead.add(t0 + s * S16, c, 0.08, -0.15)
                    wet.add(t0 + s * S16, c, 0.05)
        elif brk:
            # 쉬어 가는 구간: 벨이 긴 음으로 천천히 노래한다
            for s, ln, m in BREAK_MELODY[idx]:
                bl = bell(m, ln * S16 * 1.5)
                lead.add(t0 + s * S16, bl, 0.3)
                wet.add(t0 + s * S16, bl, 0.3)
        elif pre:
            # 화음 구성음을 8분음표로 타고 올라가는 리드
            prev = None
            for e in range(steps16 // 2):
                m = tones[e % 4] + 12 + (12 if e >= 4 else 0)
                add_lead(t0 + e * BEAT / 2, synth_lead(m, BEAT / 2 * 0.85, prev), 0.2 + 0.1 * idx, echo=False)
                prev = m

    # 올라가는 효과음: 빌드업 네 마디에 걸쳐 커지다가 마지막 "짝짝" 직후에 뚝 끊긴다
    for b, (sec, idx, _) in enumerate(bars):
        if sec == "pre" and idx == 0:
            t_build = b * BAR
            # 올라가는 소리는 "렛츠 고" 두 번 앞에서 끊어, 마지막 두 박수가 빈 자리에서 또렷하게 들리게 한다
            cut = 4 * BAR - 5 * S16
            music.add(t_build, fade_edges(riser(cut), 6), 0.45)
            lead.add(t_build + 2 * BAR, fade_edges(pitch_riser(cut - 2 * BAR), 6), 0.14)
    music.add(3 * BAR, riser(BAR), 0.2)

    # 킥에 맞춰 베이스와 화음을 눌러 주는 펌핑 (전자음악 특유의 출렁임). 리드는 조금만
    n = drums.n
    duck = sidechain(n)
    for b, (sec, idx, _) in enumerate(bars):
        if sec == "break" or (sec == "pre" and idx >= 2) or (sec == "intro" and idx < 2):
            duck[int(b * BAR * SR):int((b + 1) * BAR * SR)] = 1.0
    duck = duck[:, None]
    body = (bassbus.looped() * 0.55 * (duck ** 1.2) + music.looped() * 1.3 * (0.25 + 0.75 * duck)
            + lead.looped() * 1.3 * (0.7 + 0.3 * duck))
    # 잔향은 반복 길이에 맞춰 접어 넣는다
    rv = reverb(wet.looped(), 1.5, 7000)
    rv_loop = rv[:n].copy()
    rv_loop[: len(rv) - n] += rv[n:]
    bass_mono = bassbus.looped().mean(axis=1, keepdims=True)
    out = drums.looped() * 0.8 + body + rv_loop * 1.1 * (0.5 + 0.5 * duck)
    # 베이스 저역은 가운데로 모은다 (스피커에서 힘이 빠지지 않게)
    out += np.repeat(lowpass(bass_mono, 140) * 0.1, 2, axis=1)
    # 고음을 조금 올려 신스의 반짝임을 살린다
    out += highpass(out, 6000) * 0.3
    # 구간별 음량: 드롭만 가득 채우고 나머지는 낮춰서 드롭이 확 커지게 한다 (경계는 20 ms에 걸쳐 바꿈)
    level = {"intro": 0.7, "verse": 0.74, "pre": 0.76, "break": 0.66, "chorus": 1.0, "chorus2": 1.0}
    env = np.concatenate([np.full(int(round((b + 1) * BAR * SR)) - int(round(b * BAR * SR)), level[sec])
                          for b, (sec, _, _) in enumerate(bars)])[:n]
    env = np.pad(env, (0, n - len(env)), mode="edge")
    smooth = int(0.02 * SR)
    env = np.convolve(np.pad(env, smooth, mode="wrap"), np.ones(smooth) / smooth, mode="same")[smooth:-smooth]
    out = out * env[:, None]
    # 음색 균형: 참고로 들은 곡들에 견주어 중음(500~2000Hz)이 두껍고 6kHz 위가 모자라서,
    # 중음을 조금 덜고 2~6kHz(또렷함)와 그 위(공기감)를 올린다
    out = out - bandpass(out, 600, 1800) * 0.3 + bandpass(out, 2200, 5500) * 0.6 + highpass(out, 6000) * 1.5
    return master(out, peak_db=-5.0, drive=1.15)   # 고음이 많으면 OGG 압축 뒤 꼭대기가 넘치므로 여유를 더 둔다


# ---------------------------------------------------------------------------
# 효과음

# ---------------------------------------------------------------------------
# 두 번째 BGM "방과 후 소다" (가제)
# ---------------------------------------------------------------------------
# 첫 곡과 일부러 다르게 잡았다: F장조, 138 BPM, 엇박 베이스가 통통 튀는 하우스풍 전자음악.
# 종소리 가락과 응원 박수는 첫 곡만의 것이라 여기에는 없다. 가락은 직접 지었다 (거의 F장조 5음 음계: 파 솔 라 도 레).

B2_BPM = 138
B2_CH = {
    "F": (41, [57, 60, 65, 67]),      # Fadd9
    "C": (36, [55, 60, 64, 67]),      # C
    "Dm": (38, [57, 60, 62, 65]),     # Dm7
    "Bb": (34, [58, 62, 65, 69]),     # Bbmaj7
    "Gm": (43, [58, 62, 65, 67]),     # Gm7 (근음은 베이스가 맡는다)
    "Am": (45, [57, 60, 64, 67]),     # Am7
}
B2_SECTIONS = [
    ("intro", ["F", "C", "Dm", "Bb"]),
    ("verse", ["F", "C", "Dm", "Bb", "F", "C", "Dm", "Bb"]),
    ("build", ["Gm", "Am", "Bb", "C"]),
    ("drop", ["Dm", "Bb", "F", "C", "Dm", "Bb", "F", "C"]),
    ("bridge", ["Gm", "Am", "Bb", "C"]),
    ("build", ["Gm", "Am", "Bb", "C"]),
    ("drop2", ["Dm", "Bb", "F", "C", "Dm", "Bb", "F", "C"]),
]
# 드롭 가락: "짧게 짧게 길~게" 올라갔다가 대답하듯 내려온다. 다섯째 마디부터 한 층 위에서 되풀이.
B2_DROP_MELODY = [
    [(0, 2, 81), (2, 2, 84), (4, 4, 86), (8, 2, 84), (10, 2, 81), (12, 4, 84)],
    [(0, 2, 81), (2, 2, 79), (4, 4, 77), (10, 2, 74), (12, 2, 77), (14, 2, 79)],
    [(0, 2, 81), (2, 2, 84), (4, 4, 89), (8, 2, 86), (10, 2, 84), (12, 4, 81)],
    [(0, 4, 79), (4, 2, 76), (6, 2, 79), (8, 6, 84), (14, 2, 86)],
    [(0, 2, 89), (2, 2, 86), (4, 4, 84), (8, 2, 81), (10, 2, 84), (12, 4, 86)],
    [(0, 2, 84), (2, 2, 86), (4, 4, 89), (10, 2, 86), (12, 2, 84), (14, 2, 81)],
    [(0, 3, 84), (3, 3, 81), (6, 2, 77), (8, 2, 81), (10, 2, 84), (12, 4, 89)],
    [(0, 4, 88), (4, 4, 84), (8, 8, 88)],
]
# 절 가락: 낮은 도에서 톡 뛰어올라 쉼표를 두고 통통 이어 간다.
B2_VERSE_MELODY = [
    [(0, 2, 72), (2, 2, 77), (6, 2, 81), (8, 2, 79), (10, 2, 77), (14, 2, 79)],
    [(0, 4, 79), (4, 2, 76), (6, 2, 72), (8, 6, 76)],
    [(0, 2, 74), (2, 2, 77), (6, 2, 81), (8, 2, 79), (10, 2, 77), (14, 2, 74)],
    [(0, 4, 77), (4, 2, 74), (6, 2, 77), (8, 4, 82), (12, 4, 81)],
    [(0, 2, 72), (2, 2, 77), (6, 2, 81), (8, 2, 84), (10, 2, 81), (14, 2, 79)],
    [(0, 4, 79), (4, 2, 84), (6, 2, 79), (8, 6, 76)],
    [(0, 2, 77), (2, 2, 81), (4, 2, 86), (6, 4, 84), (10, 2, 81), (12, 4, 77)],
    [(0, 2, 82), (2, 2, 81), (4, 2, 77), (6, 6, 79), (12, 2, 81), (14, 2, 84)],
]
# 다리 구간 가락: 같은 음을 "따닥" 두 번 끊어 치고 한 음 튀어 오르는 짧은 동기를 주고받는다.
# (첫 곡의 쉬어 가는 구간은 긴 음이 울리는 종소리라서, 여기는 일부러 정반대로 잘게 끊는 가락으로 했다)
B2_BRIDGE_MELODY = [
    [(0, 1, 79), (1, 1, 79), (2, 2, 82), (6, 2, 79), (8, 1, 77), (9, 1, 77), (10, 2, 79), (14, 2, 74)],
    [(0, 1, 81), (1, 1, 81), (2, 2, 84), (6, 2, 81), (8, 1, 79), (9, 1, 79), (10, 2, 81), (14, 2, 76)],
    [(0, 1, 82), (1, 1, 82), (2, 2, 86), (6, 2, 82), (8, 1, 81), (9, 1, 81), (10, 2, 82), (14, 2, 77)],
    [(0, 2, 84), (2, 2, 88), (4, 2, 84), (6, 2, 88), (8, 2, 91), (10, 2, 88), (12, 4, 91)],
]
B2_CHOP = [(0, 3), (3, 3), (6, 2), (8, 3), (11, 3), (14, 2)]   # 드롭 화음을 끊는 자리 (시작, 길이; 16분 단위)
B2_ARP = [0, 2, 1, 3, 2, 1, 3, 2]


def render_bgm2() -> np.ndarray:
    """두 번째 BGM을 합성해 반복 가능한 스테레오 배열로 돌려준다."""
    beat = 60 / B2_BPM
    s16 = beat / 4
    bar = beat * 4
    bars = [(name, i, chord) for name, chords in B2_SECTIONS for i, chord in enumerate(chords)]
    total = len(bars) * bar
    drums, bassbus, music, wet, lead = Mix(total), Mix(total), Mix(total), Mix(total), Mix(total)
    k_snd, c_snd, h_snd, oh_snd = kick(), clap(), hat(), hat(True)

    def add_lead(t: float, note: np.ndarray, gain: float, pan: float = 0.0, echo: bool = True) -> None:
        """리드 음 하나를 넣고 잔향과 점8분 메아리를 붙인다. note는 모노."""
        lead.add(t, note, gain, pan)
        wet.add(t, note, gain * 0.4)
        if echo:
            lead.add(t + 3 * s16, note, gain * 0.22, -0.7)
            lead.add(t + 6 * s16, note, gain * 0.1, 0.7)

    for b, (sec, idx, chord) in enumerate(bars):
        t0 = b * bar
        root, tones = B2_CH[chord]
        drop = sec in ("drop", "drop2")
        build = sec == "build"
        hush = build and idx == 3          # 빌드업 마지막 마디: 끝 한 박을 비운다
        steps = 12 if hush else 16

        # 드럼 ---------------------------------------------------------------
        for bt in range(4):
            tb = t0 + bt * beat
            if hush and bt == 3:
                continue
            if drop or build or (sec == "verse" and bt in (0, 2)) or (sec == "intro" and idx >= 2 and bt in (0, 2)):
                drums.add(tb, k_snd, 1.0 if drop else 0.8)
            if sec == "bridge" and bt == 0:
                drums.add(tb, k_snd, 0.7)
            if sec == "bridge" and bt == 2:
                drums.add(tb, c_snd, 0.5)
                wet.add(tb, c_snd, 0.3)
            if bt in (1, 3) and (drop or sec == "verse"):
                drums.add(tb, c_snd, 0.7 if drop else 0.45)
                wet.add(tb, c_snd, 0.22)
            if sec != "bridge" and not (sec == "intro" and idx == 0):
                drums.add(tb + beat / 2, oh_snd, 0.32 if drop else 0.2, pan=0.2)
        for s in range(steps):
            if drop or (sec == "verse" and s % 2 == 0) or (sec == "intro" and idx >= 1 and s % 2 == 0):
                drums.add(t0 + s * s16, h_snd, 0.19 if s % 4 == 0 else (0.12 if s % 2 == 0 else 0.07), pan=-0.25)
        if drop and idx % 4 == 3:
            # 넷째 마디 끝: 킥 두 번과 박수 연타로 다음 줄로 넘긴다
            drums.add(t0 + 14 * s16, k_snd, 0.7)
            for j, s in enumerate((13, 14, 15)):
                drums.add(t0 + s * s16, c_snd, 0.3 + 0.12 * j)
        if build:
            # 스네어 연타: 4분 → 8분 → 16분으로 빨라지며 커진다
            hits = {0: [0, 4, 8, 12], 1: range(0, 16, 2), 2: range(0, 16, 2), 3: range(0, 12)}[idx]
            for h16 in hits:
                k = (idx * 16 + h16) / 60
                sn = roll_snare(k)
                drums.add(t0 + h16 * s16, sn, 0.28 + 0.6 * k, pan=0.15 * np.sin(h16))
                wet.add(t0 + h16 * s16, sn, 0.08 + 0.15 * k)
        if idx == 0 and drop:
            drums.add(t0, crash(3.0), 0.55)
            drums.add(t0, drop_impact(), 1.15)
            music.add(t0, downlifter(1.8), 0.45)
        if idx == 0 and sec == "verse":
            drums.add(t0, crash(), 0.22)
        if sec == "verse" and idx == 7:
            for j, s in enumerate((13, 14, 15)):
                drums.add(t0 + s * s16, c_snd, 0.35 + 0.12 * j)

        # 베이스 -------------------------------------------------------------
        if drop:
            # 엇박마다 통통 튀는 베이스 (박 머리는 킥에게 비워 준다), 마디 끝은 한 옥타브 위로 튄다
            for bt in range(4):
                m = root + 12 + (12 if bt == 3 else 0)
                bassbus.add(t0 + bt * beat + beat / 2, synth_bass(m, beat / 2 * 0.85), 0.62)
            bassbus.add(t0, synth_bass(root + 12, s16 * 1.6), 0.5)
        elif sec == "verse":
            for s, ln in ((0, 3), (6, 2), (8, 3), (14, 2)):
                bassbus.add(t0 + s * s16, synth_bass(root + 12, ln * s16 * 0.9), 0.5)
        elif build and not hush:
            for e in range(8):
                bassbus.add(t0 + e * beat / 2, synth_bass(root + 12, beat / 2 * 0.8), 0.36 + 0.03 * idx)
        elif sec == "bridge" or (sec == "intro" and idx >= 2):
            bassbus.add(t0, synth_bass(root + 12, bar * 0.9), 0.42)

        # 화음 ---------------------------------------------------------------
        if drop:
            # 두꺼운 신스 화음을 엇박 자리에서 끊어 친다 (끊는 자리마다 밝게 열렸다 닫힌다)
            for s, ln in B2_CHOP:
                music.add_stereo(t0 + s * s16, synth_chord([m + 12 for m in tones], ln * s16 * 0.92), 0.5)
                music.add_stereo(t0 + s * s16, synth_chord(tones[1:], ln * s16 * 0.92, bright=0.6), 0.22)
            music.add_stereo(t0, synth_chord([m + 12 for m in tones[:3]], bar) * gate_wobble(int(bar * SR), beat / 2)[:, None], 0.16)
        elif sec == "verse":
            for bt in range(4):
                music.add_stereo(t0 + bt * beat + beat / 2, synth_chord([m + 12 for m in tones], beat / 2 * 0.6, bright=0.5), 0.3)
        elif build:
            for e in range(steps // 2):
                k = (idx * 8 + e) / 32
                music.add_stereo(t0 + e * beat / 2, synth_chord([m + 12 for m in tones], beat / 2 * 0.8, bright=0.25 + 0.75 * k), 0.28 + 0.3 * k)
        elif sec == "bridge":
            music.add_stereo(t0, pad_chord(tones, bar * 1.02), 0.42)
        else:
            music.add_stereo(t0, synth_chord(tones, bar, bright=0.12 + 0.18 * idx) * gate_wobble(int(bar * SR), beat)[:, None], 0.42)

        # 아르페지오 플럭 ------------------------------------------------------
        arp_gain = {"intro": 0.34, "verse": 0.22, "build": 0.2, "drop": 0.1, "drop2": 0.1, "bridge": 0.2}[sec]
        for s in range(steps):
            if sec in ("verse", "bridge") and s % 4 == 1:
                continue
            m = tones[B2_ARP[s % 8]] + 12 + (12 if (s // 8) % 2 else 0)
            p = pluck(m, bright=(0.4 + 0.6 * (b * 16 + s) / 64) if sec == "intro" else 1.0)
            pan = 0.5 if s % 2 else -0.5
            music.add(t0 + s * s16, p, arp_gain, pan)
            wet.add(t0 + s * s16, p, arp_gain * 0.35, -pan)
        if drop:
            for s in range(0, 16, 2):
                sp = sparkle(tones[(s // 2 + idx) % 4] + 36)
                music.add(t0 + s * s16 + s16, sp, 0.07, 0.8 * np.sin(s * 1.3 + idx))
                wet.add(t0 + s * s16 + s16, sp, 0.05)

        # 선율 ---------------------------------------------------------------
        if drop:
            prev = None
            for s, ln, m in B2_DROP_MELODY[idx]:
                # 장난감 같은 리드: 사각파+톱니파 리드에 벨을 얹고, 전자음 리드를 얇게 겹친다
                note = lead_note(m, ln * s16 * 0.92)
                add_lead(t0 + s * s16, note, 0.3)
                bl = bell(m + 12, max(0.25, ln * s16 * 1.2))
                lead.add(t0 + s * s16, bl, 0.1, 0.25)
                lead.add_stereo(t0 + s * s16, synth_lead(m, ln * s16 * 0.92, prev, bite=0.6), 0.14)
                if sec == "drop2":
                    lead.add(t0 + s * s16, chip(m + 12, ln * s16 * 0.85), 0.06, -0.3)
                prev = m
        elif sec == "verse":
            for s, ln, m in B2_VERSE_MELODY[idx]:
                c = chip(m, ln * s16 * 0.85, 0.3)
                add_lead(t0 + s * s16, c, 0.19, -0.1, echo=False)
                lead.add(t0 + (s + 3) * s16, c, 0.05, 0.6)
                bl = bell(m + 12, max(0.25, ln * s16 * 1.3))
                lead.add(t0 + s * s16, bl, 0.09, 0.2)
                wet.add(t0 + s * s16, bl, 0.08)
        elif sec == "bridge":
            for s, ln, m in B2_BRIDGE_MELODY[idx]:
                # 짧게 끊는 사각파 리드 + 한 옥타브 위 칩튠, 메아리를 달아 빈 자리를 채운다
                add_lead(t0 + s * s16, lead_note(m, ln * s16 * 0.8), 0.24)
                lead.add(t0 + s * s16, chip(m + 12, ln * s16 * 0.6, 0.4), 0.06, 0.3)
        elif build:
            # 화음 구성음을 8분음표로 타고 오르는 칩튠, 마디마다 한 층씩 높아진다
            for e in range(steps // 2):
                m = tones[e % 4] + 12 + (12 if (e + idx) % 8 >= 4 else 0)
                add_lead(t0 + e * beat / 2, chip(m, beat / 2 * 0.8, 0.4), 0.1 + 0.04 * idx, echo=False)

    # 빌드업마다 올라가는 잡음과 올라가는 음, 끝 한 박은 비운다
    t = 0.0
    for name, chords in B2_SECTIONS:
        if name == "build":
            cut = 4 * bar - beat
            music.add(t, fade_edges(riser(cut), 6), 0.42)
            lead.add(t + 2 * bar, fade_edges(pitch_riser(cut - 2 * bar), 6), 0.13)
        if name == "bridge":
            music.add(t + 3 * bar, riser(bar), 0.14)
        t += len(chords) * bar
    music.add(3 * bar, riser(bar), 0.18)

    # 킥에 맞춘 펌핑 (한 박 주기), 다리 구간과 빌드업 끝 박은 뺀다
    n = drums.n
    tt = (np.arange(n) / SR) % beat
    duck = 1 - 0.8 * np.clip(1 - tt / 0.24, 0, 1) ** 2
    for b, (sec, idx, _) in enumerate(bars):
        if sec == "bridge" or (sec == "intro" and idx < 2):
            duck[int(b * bar * SR):int((b + 1) * bar * SR)] = 1.0
    duck = duck[:, None]
    body = (bassbus.looped() * 0.4 * (duck ** 1.2) + music.looped() * 1.3 * (0.25 + 0.75 * duck)
            + lead.looped() * 1.6 * (0.7 + 0.3 * duck))
    rv = reverb(wet.looped(), 1.5, 7000)
    rv_loop = rv[:n].copy()
    rv_loop[: len(rv) - n] += rv[n:]
    bass_mono = bassbus.looped().mean(axis=1, keepdims=True)
    out = drums.looped() * 0.72 + body + rv_loop * 1.1 * (0.5 + 0.5 * duck)
    out += np.repeat(lowpass(bass_mono, 140) * 0.1, 2, axis=1)
    out += highpass(out, 6000) * 0.3
    # 구간별 음량: 드롭만 가득 채운다
    level = {"intro": 0.7, "verse": 0.76, "build": 0.78, "bridge": 0.68, "drop": 1.0, "drop2": 1.0}
    env = np.concatenate([np.full(int(round((b + 1) * bar * SR)) - int(round(b * bar * SR)), level[sec])
                          for b, (sec, _, _) in enumerate(bars)])[:n]
    env = np.pad(env, (0, n - len(env)), mode="edge")
    smooth = int(0.02 * SR)
    env = np.convolve(np.pad(env, smooth, mode="wrap"), np.ones(smooth) / smooth, mode="same")[smooth:-smooth]
    out = out * env[:, None]
    # 음색 균형은 첫 곡과 같게 (중음을 덜고 2~6kHz와 그 위를 올린다)
    out = out - bandpass(out, 600, 1800) * 0.3 + bandpass(out, 2200, 5500) * 0.6 + highpass(out, 6000) * 1.5
    return master(out, peak_db=-5.0, drive=1.15)


# ---------------------------------------------------------------------------
# 세 번째 BGM "한밤의 불꽃놀이"
# ---------------------------------------------------------------------------
# 빅룸 하우스풍: G단조, 128 BPM. 조용한 쉬어 가는 구간 → 길게 조이는 빌드업 → 한 박 정적 →
# 묵직한 킥과 굵은 리드 한 줄이 치고 나오는 드롭. 앞의 두 곡과 겹치지 않게 종소리 가락, 응원 박수,
# 3-3-2 화음 끊기는 쓰지 않았다. 가락은 직접 지었다 (G 자연 단음계: 솔 라 시♭ 도 레 미♭ 파).

B3_BPM = 128
B3_CH = {
    "Gm": (31, [55, 58, 62, 65]),     # Gm7
    "Eb": (27, [55, 58, 63, 67]),     # Eb
    "Bb": (34, [53, 58, 62, 65]),     # Bb
    "F": (29, [53, 57, 60, 65]),      # F
    "Dm": (26, [53, 57, 62, 65]),     # Dm
}
B3_SECTIONS = [
    ("intro", ["Gm", "Gm", "Eb", "F"]),
    ("break", ["Eb", "Bb", "F", "Gm", "Eb", "Bb", "F", "Dm"]),
    ("build", ["Eb", "Eb", "F", "F"]),
    ("drop", ["Gm", "Gm", "Eb", "F", "Gm", "Gm", "Eb", "F"]),
    ("groove", ["Gm", "Gm", "Eb", "F"]),
    ("break2", ["Eb", "Bb", "F", "Dm"]),
    ("build", ["Eb", "Eb", "F", "F"]),
    ("drop2", ["Gm", "Gm", "Eb", "F", "Gm", "Gm", "Eb", "F"]),
]
# 드롭 가락: 8분음표 셋을 또박또박 찍고 엇박으로 받는다. 음은 몇 개만 쓰고 낮게, 굵게.
B3_DROP_MELODY = [
    [(0, 2, 67), (2, 2, 67), (4, 2, 70), (7, 3, 72), (10, 2, 70), (12, 4, 67)],
    [(0, 2, 65), (2, 2, 65), (4, 2, 67), (7, 3, 70), (10, 2, 67), (12, 4, 65)],
    [(0, 2, 67), (2, 2, 67), (4, 2, 70), (7, 3, 72), (10, 2, 74), (12, 4, 75)],
    [(0, 2, 74), (2, 2, 72), (4, 2, 70), (7, 3, 72), (10, 2, 69), (12, 4, 65)],
    [(0, 2, 67), (2, 2, 67), (4, 2, 70), (7, 3, 72), (10, 2, 74), (12, 4, 77)],
    [(0, 2, 79), (2, 2, 77), (4, 2, 74), (7, 3, 72), (10, 2, 70), (12, 4, 74)],
    [(0, 2, 75), (2, 2, 74), (4, 2, 70), (7, 3, 72), (10, 2, 70), (12, 4, 67)],
    [(0, 2, 65), (2, 2, 69), (4, 2, 72), (7, 5, 69), (12, 4, 67)],
]
# 쉬어 가는 구간 가락: 높은 데서 천천히 노래하듯. 둘째 줄에서 한 번 더 올라간다.
B3_BREAK_MELODY = [
    [(0, 4, 79), (4, 2, 82), (6, 6, 86), (12, 4, 84)],
    [(0, 6, 82), (6, 2, 77), (8, 4, 79), (12, 4, 82)],
    [(0, 4, 81), (4, 2, 79), (6, 6, 77), (12, 4, 81)],
    [(0, 6, 82), (6, 2, 81), (8, 8, 79)],
    [(0, 4, 79), (4, 2, 82), (6, 6, 86), (12, 2, 87), (14, 2, 86)],
    [(0, 6, 89), (6, 2, 86), (8, 4, 82), (12, 4, 86)],
    [(0, 4, 84), (4, 2, 81), (6, 6, 84), (12, 4, 86)],
    [(0, 6, 86), (6, 2, 84), (8, 8, 81)],
]
B3_ARP = [0, 1, 2, 3, 2, 3, 1, 2]


def big_kick(length: float = 0.44) -> np.ndarray:
    """빅룸 킥: 단단한 타격 뒤로 49 Hz(솔) 저음이 한 박 가까이 길게 끌린다. 드롭의 저음을 혼자 채운다."""
    n = int(length * SR)
    t = np.arange(n) / SR
    f = 49 + 190 * np.exp(-t / 0.022)
    body = sine(f, n) * (0.55 * decay(n, 0.05) + 0.6 * decay(n, 0.2))
    click = highpass(noise(n), 2500) * decay(n, 0.005) * 0.4
    return fade_edges(np.tanh((body + click) * 2.2), 3)


def bigroom_lead(midi: float, length: float) -> np.ndarray:
    """빅룸 리드 (스테레오): 넓게 펼친 톱니파 + 한 옥타브 아래 사각파. 음 머리가 위에서 툭 떨어지며 붙는다."""
    n = int(length * SR)
    t = np.arange(n) / SR
    f = hz(midi + 0.9 * np.exp(-t / 0.018))
    x = unison_saw(f, n, 7, 0.32) + unison_saw(f * 2, n, 3, 0.2) * 0.3
    low = (square(f / 2, n, 0.45) * 0.5 + sine(f / 2, n) * 0.4)[:, None]
    x = lowpass(x + low, 7500)
    x = np.tanh(x * 1.5) / np.tanh(1.5)
    return x * fade_edges(adsr(n, 0.004, 0.09, 0.7, 0.05), 1)[:, None]


def render_bgm3() -> np.ndarray:
    """세 번째 BGM을 합성해 반복 가능한 스테레오 배열로 돌려준다."""
    beat = 60 / B3_BPM
    s16 = beat / 4
    bar = beat * 4
    bars = [(name, i, chord) for name, chords in B3_SECTIONS for i, chord in enumerate(chords)]
    total = len(bars) * bar
    drums, bassbus, music, wet, lead = Mix(total), Mix(total), Mix(total), Mix(total), Mix(total)
    bk_snd, k_snd, c_snd, h_snd, oh_snd = big_kick(), kick(), clap(), hat(), hat(True)

    for b, (sec, idx, chord) in enumerate(bars):
        t0 = b * bar
        root, tones = B3_CH[chord]
        drop = sec in ("drop", "drop2")
        brk = sec in ("break", "break2")
        build = sec == "build"
        hush = build and idx == 3          # 빌드업 마지막 마디: 끝 한 박을 비운다
        steps = 12 if hush else 16

        # 드럼 ---------------------------------------------------------------
        for bt in range(4):
            tb = t0 + bt * beat
            if hush and bt == 3:
                continue
            if drop:
                drums.add(tb, bk_snd, 1.0)
            elif sec in ("groove", "intro") or (build and idx < 2):
                drums.add(tb, k_snd, 0.85 if sec == "groove" else 0.7)
            if bt in (1, 3) and (drop or sec == "groove"):
                drums.add(tb, c_snd, 0.62 if drop else 0.45)
                wet.add(tb, c_snd, 0.3)
            if sec == "break" and idx >= 4 and bt == 2:
                # 쉬어 가는 구간 둘째 줄: 셋째 박에만 멀리서 울리는 손뼉
                wet.add(tb, c_snd, 0.3)
            if drop or sec == "groove" or (sec == "intro" and idx >= 2):
                drums.add(tb + beat / 2, oh_snd, 0.34 if drop else 0.22, pan=0.2)
        if sec == "drop2" or sec == "groove":
            for s in range(16):
                drums.add(t0 + s * s16, h_snd, 0.15 if s % 4 == 0 else (0.1 if s % 2 == 0 else 0.06), pan=-0.25)
        if drop and idx % 4 == 3:
            # 넷째 마디 끝: 스네어 연타로 다음 줄로 넘긴다
            for j, s in enumerate((12, 13, 14, 15)):
                drums.add(t0 + s * s16, roll_snare(0.5 + 0.12 * j), 0.3 + 0.1 * j)
        if build:
            # 스네어 연타: 4분 → 8분 → 16분으로 빨라지며 커진다
            hits = {0: [0, 4, 8, 12], 1: range(0, 16, 2), 2: range(0, 16), 3: range(0, 12)}[idx]
            for h16 in hits:
                k = (idx * 16 + h16) / 60
                sn = roll_snare(k)
                drums.add(t0 + h16 * s16, sn, 0.25 + 0.6 * k, pan=0.15 * np.sin(h16))
                wet.add(t0 + h16 * s16, sn, 0.08 + 0.15 * k)
        if idx == 0 and drop:
            drums.add(t0, crash(3.0), 0.6)
            drums.add(t0, drop_impact(), 1.2)
            music.add(t0, downlifter(1.8), 0.45)
        if idx == 4 and drop:
            drums.add(t0, crash(), 0.35)
        if idx == 0 and brk:
            # 쉬어 가는 구간 첫 박: 멀리서 '쿵' 하고 가라앉는다
            wet.add(t0, k_snd, 0.8)
            music.add(t0, downlifter(2.4), 0.3)

        # 베이스 -------------------------------------------------------------
        if drop:
            # 박 머리는 킥의 긴 저음이 맡고, 엇박에만 베이스가 받쳐 "쿵-웅 쿵-웅" 출렁이게 한다
            for bt in range(4):
                bassbus.add(t0 + bt * beat + beat / 2, synth_bass(root + 12, beat / 2 * 0.9), 0.6)
        elif sec == "groove":
            for bt in range(4):
                bassbus.add(t0 + bt * beat + beat / 2, synth_bass(root + 12 + (12 if bt == 3 else 0), beat / 2 * 0.7), 0.5)
        elif brk:
            bassbus.add(t0, synth_bass(root + 12, bar * 0.95), 0.3)
        elif build and not hush:
            for e in range(8):
                bassbus.add(t0 + e * beat / 2, synth_bass(root + 12, beat / 2 * 0.8), 0.3 + 0.04 * idx)
        elif sec == "intro" and idx >= 2:
            for bt in range(4):
                bassbus.add(t0 + bt * beat + beat / 2, synth_bass(root + 12, beat / 2 * 0.7), 0.4)

        # 화음 ---------------------------------------------------------------
        if brk:
            # 넓은 패드 위에, 둘째 줄부터 박마다 출렁이는 신스 화음이 점점 밝아진다
            music.add_stereo(t0, pad_chord(tones + [tones[0] + 12], bar * 1.02), 0.5)
            if sec == "break2" or idx >= 4:
                k = (idx % 4) / 4
                music.add_stereo(t0, synth_chord([m + 12 for m in tones], bar, bright=0.15 + 0.3 * k)
                                 * gate_wobble(int(bar * SR), beat, 0.2)[:, None], 0.26 + 0.1 * k)
        elif build:
            for e in range(steps // 2):
                k = (idx * 8 + e) / 32
                music.add_stereo(t0 + e * beat / 2, synth_chord([m + 12 for m in tones], beat / 2 * 0.8, bright=0.2 + 0.8 * k), 0.26 + 0.3 * k)
        elif drop:
            # 드롭은 화음을 거의 비운다: 엇박에만 짧은 화음을 찍어 리드 뒤를 받친다
            for bt in range(4):
                music.add_stereo(t0 + bt * beat + beat / 2, synth_chord([m + 12 for m in tones[:3]], beat / 2 * 0.55, bright=0.7), 0.2)
        elif sec == "groove":
            for bt in range(4):
                music.add_stereo(t0 + bt * beat + beat / 2, synth_chord([m + 12 for m in tones], beat / 2 * 0.5, bright=0.45), 0.3)

        # 플럭 ---------------------------------------------------------------
        if brk:
            # 8분음표로 화음 구성음을 오르내리는 플럭 (피아노 반주 자리)
            for e in range(8):
                m = tones[B3_ARP[e]] + 12
                p = pluck(m, 0.3, bright=0.55)
                music.add(t0 + e * beat / 2, p, 0.22, 0.4 if e % 2 else -0.4)
                wet.add(t0 + e * beat / 2, p, 0.14)
        if sec in ("intro", "groove"):
            # 드롭 가락을 한 옥타브 위 플럭으로 미리(또는 다시) 들려준다. 전주에서는 점점 밝아진다
            for s, ln, m in B3_DROP_MELODY[idx]:
                p = pluck(m + 12, 0.26, bright=(0.25 + 0.2 * idx) if sec == "intro" else 0.9)
                music.add(t0 + s * s16, p, 0.4 if sec == "intro" else 0.34, 0.0)
                music.add(t0 + (s + 3) * s16, p, 0.1, 0.6)
                wet.add(t0 + s * s16, p, 0.16)

        # 선율 ---------------------------------------------------------------
        if drop:
            for s, ln, m in B3_DROP_MELODY[idx]:
                # 굵은 리드 한 줄: 잔향을 넉넉히 줘서 큰 공연장처럼 울리게 한다
                note = bigroom_lead(m, ln * s16 * 0.86)
                lead.add_stereo(t0 + s * s16, note, 0.42)
                wet.add_stereo(t0 + s * s16, note, 0.3)
                if sec == "drop2":
                    lead.add_stereo(t0 + s * s16, synth_lead(m + 12, ln * s16 * 0.86, None, bite=0.5), 0.1)
        elif brk:
            mel = B3_BREAK_MELODY[idx + (4 if sec == "break2" else 0)]
            prev = None
            for s, ln, m in mel:
                note = synth_lead(m - 12, ln * s16 * 0.95, prev, bite=0.15)
                lead.add_stereo(t0 + s * s16, note, 0.2)
                wet.add_stereo(t0 + s * s16, note, 0.2)
                sp = sparkle(m, max(0.3, ln * s16))
                lead.add(t0 + s * s16, sp, 0.1, 0.2)
                wet.add(t0 + s * s16, sp, 0.1)
                prev = m - 12
        elif build:
            # 드롭 가락의 첫 음(솔)을 8분 → 16분으로 두드리며 한 옥타브씩 올라간다
            div = 2 if idx < 2 else 1
            for s in range(0, steps, div):
                k = (idx * 16 + s) / 60
                note = bigroom_lead(67 + (12 if idx >= 2 else 0), s16 * div * 0.7)
                lead.add_stereo(t0 + s * s16, note * (0.3 + 0.7 * k), 0.26)

    # 빌드업마다 올라가는 잡음과 올라가는 음, 끝 한 박은 비운다
    t = 0.0
    for name, chords in B3_SECTIONS:
        if name == "build":
            cut = 4 * bar - beat
            music.add(t, fade_edges(riser(cut), 6), 0.5)
            lead.add(t + 2 * bar, fade_edges(pitch_riser(cut - 2 * bar), 6), 0.14)
        if name in ("break", "break2"):
            music.add(t + (len(chords) - 1) * bar, riser(bar), 0.16)
        t += len(chords) * bar
    music.add(3 * bar, riser(bar), 0.16)

    # 킥에 맞춘 펌핑 (한 박 주기). 킥이 없는 쉬어 가는 구간은 뺀다
    n = drums.n
    tt = (np.arange(n) / SR) % beat
    duck = 1 - 0.85 * np.clip(1 - tt / 0.26, 0, 1) ** 2
    for b, (sec, idx, _) in enumerate(bars):
        if sec in ("break", "break2") or (sec == "build" and idx >= 2):
            duck[int(b * bar * SR):int((b + 1) * bar * SR)] = 1.0
    duck = duck[:, None]
    body = (bassbus.looped() * 0.42 * (duck ** 1.3) + music.looped() * 1.3 * (0.25 + 0.75 * duck)
            + lead.looped() * 1.6 * (0.55 + 0.45 * duck))
    rv = reverb(wet.looped(), 2.2, 6000)
    rv_loop = rv[:n].copy()
    rv_loop[: len(rv) - n] += rv[n:]
    out = drums.looped() * 1.1 + body + rv_loop * 1.2 * (0.45 + 0.55 * duck)
    # 구간별 음량: 쉬어 가는 구간은 확 낮추고 드롭을 가득 채워 낙차를 크게 둔다 (악기가 적은 전주와 중간 구간은 올려 맞춘다)
    level = {"intro": 1.15, "break": 0.5, "break2": 0.52, "build": 1.0, "groove": 1.5, "drop": 1.0, "drop2": 1.0}
    env = np.concatenate([np.full(int(round((b + 1) * bar * SR)) - int(round(b * bar * SR)), level[sec])
                          for b, (sec, _, _) in enumerate(bars)])[:n]
    env = np.pad(env, (0, n - len(env)), mode="edge")
    smooth = int(0.02 * SR)
    env = np.convolve(np.pad(env, smooth, mode="wrap"), np.ones(smooth) / smooth, mode="same")[smooth:-smooth]
    out = out * env[:, None]
    # 음색 균형: 참고한 빅룸 곡처럼 저음이 절반을 차지하게, 고음은 앞의 두 곡보다 덜 올린다
    out = out - bandpass(out, 170, 520) * 0.35 - bandpass(out, 600, 1800) * 0.2 + bandpass(out, 2200, 5500) * 1.1 + highpass(out, 6000) * 1.5
    return master(out, peak_db=-5.0, drive=1.15)

# ---------------------------------------------------------------------------


def periodic_noise(n: int, lo: float, hi: float) -> np.ndarray:
    """이음매 없이 반복되는 대역 잡음: 주파수 영역에서 무작위 위상으로 만들어 길이 n으로 딱 떨어지게 한다."""
    freqs = np.fft.rfftfreq(n, 1 / SR)
    spec = np.where((freqs >= lo) & (freqs <= hi), 1.0, 0.0) * np.exp(1j * RNG.uniform(0, 2 * np.pi, len(freqs)))
    x = np.fft.irfft(spec, n)
    return x / np.max(np.abs(x))


def sfx_fire() -> np.ndarray:
    """발사 '퐁!': 뚝 떨어지는 낮은 음 + 밝게 튀는 음 + 짧은 바람 소리."""
    n = int(0.42 * SR)
    t = np.arange(n) / SR
    thump = sine(55 + 190 * np.exp(-t / 0.045), n) * decay(n, 0.11)
    pop = square(260 + 900 * np.exp(-t / 0.02), n) * decay(n, 0.035) * 0.45
    air = bandpass(noise(n), 500, 6000) * decay(n, 0.06) * 0.5
    return fade_edges(np.tanh((thump + pop + air) * 1.3) * 0.9)


def sfx_explosion(big: bool) -> np.ndarray:
    """폭발 '콰앙': 밝은 잡음이 금방 어두워지며 길게 울리고, 아래에서 묵직한 저음이 받친다."""
    length = 1.5 if big else 1.0
    n = int(length * SR)
    t = np.arange(n) / SR
    x = noise(n)
    rumble = lowpass(x, 420) * decay(n, length / 3.2) * 1.5
    crack = bandpass(x, 700, 7000) * decay(n, 0.07) * 1.1
    sub = sine(38 + 70 * np.exp(-t / 0.09), n) * decay(n, length / 4) * 1.2
    out = rumble + crack + sub
    if big:
        # 큰 폭발은 뒤따르는 파편 소리를 흩뿌린다
        for _ in range(9):
            k = int(RNG.uniform(0.12, 0.7) * SR)
            m = int(0.05 * SR)
            out[k:k + m] += bandpass(noise(m), 1500, 8000) * decay(m, 0.012) * RNG.uniform(0.15, 0.4)
    return fade_edges(np.tanh(out * 1.2) * 0.9, 4)


def sfx_hit() -> np.ndarray:
    """명중 '띠링': 위로 올라가는 벨 세 음."""
    out = np.zeros(int(0.9 * SR))
    for i, m in enumerate((86, 90, 93)):
        b = bell(m, 0.6) * 0.5
        k = int(i * 0.07 * SR)
        out[k:k + len(b)] += b
    return fade_edges(out)


def sfx_fizzle() -> np.ndarray:
    """불발, 지도 밖 '피융~': 내려가는 휘파람 + 바람 빠지는 소리."""
    n = int(0.6 * SR)
    t = np.arange(n) / SR
    whistle = sine(1300 * np.exp(-t / 0.22) + 180, n) * adsr(n, 0.01, 0.1, 0.6, 0.3) * 0.5
    puff = bandpass(noise(n), 300, 2500) * adsr(n, 0.15, 0.1, 0.5, 0.3) * 0.25
    return fade_edges(whistle + puff)


def sfx_shell_fly() -> np.ndarray:
    """포탄이 나는 동안 반복되는 '슈우우': 바람 잡음 + 가늘게 떨리는 휘파람. 1초, 이음매 없음."""
    n = SR
    t = np.arange(n) / SR
    wind = periodic_noise(n, 600, 3800) * (0.75 + 0.25 * np.sin(2 * np.pi * 3 * t))
    whistle = np.sin(2 * np.pi * 1500 * t + 2.0 * np.sin(2 * np.pi * 5 * t)) * 0.16   # 주기가 1초에 딱 맞는다
    return (wind * 0.5 + whistle) * 0.7


def sfx_engine() -> np.ndarray:
    """탱크가 움직일 때 반복되는 '두두두': 낮은 톱니파를 초당 18번 끊는다. 0.5초, 이음매 없음."""
    n = SR // 2
    t = np.arange(n) / SR
    tone = sum(np.sin(2 * np.pi * 54 * h * t) / h for h in range(1, 9))     # 54 Hz × 0.5초 = 27주기로 딱 맞는다
    chug = 0.55 + 0.45 * np.sign(np.sin(2 * np.pi * 18 * t)) * np.abs(np.sin(2 * np.pi * 18 * t)) ** 0.5
    grit = periodic_noise(n, 80, 900) * 0.25
    x = (tone * 0.5 + grit) * chug
    return x / np.max(np.abs(x)) * 0.7


def sfx_click() -> np.ndarray:
    """버튼 '톡'."""
    n = int(0.07 * SR)
    return fade_edges(sine(np.linspace(1900, 1300, n), n) * decay(n, 0.015) * 0.7, 1)


def sfx_error() -> np.ndarray:
    """거부 '뿌-뿌': 낮은 사각파 두 번."""
    out = np.zeros(int(0.34 * SR))
    for i, m in enumerate((58, 54)):
        n = int(0.13 * SR)
        x = lowpass(square(hz(m), n), 2200) * adsr(n, 0.005, 0.03, 0.7, 0.03) * 0.55
        k = int(i * 0.16 * SR)
        out[k:k + n] += x
    return out


def sfx_turn() -> np.ndarray:
    """차례 알림 '딩동': 벨 두 음 (라 → 레)."""
    out = np.zeros(int(0.8 * SR))
    for i, m in enumerate((81, 86)):
        b = bell(m, 0.55) * 0.5
        k = int(i * 0.13 * SR)
        out[k:k + len(b)] += b
    return fade_edges(out)


def sfx_jingle(notes, step: float, final: list[int], hold: float) -> np.ndarray:
    """짧은 팡파르: 음들을 차례로 친 뒤 마지막 화음을 길게 울린다."""
    total = len(notes) * step + hold + 0.4
    out = np.zeros(int(total * SR))
    for i, m in enumerate(notes):
        x = lead_note(m, step * 0.9) * 0.4 + bell(m + 12, 0.4)[: int(step * 0.9 * SR)] * 0.25
        k = int(i * step * SR)
        out[k:k + len(x)] += x
    k = int(len(notes) * step * SR)
    for m in final:
        x = lead_note(m, hold) * 0.22
        out[k:k + len(x)] += x
        b = bell(m + 12, hold + 0.3) * 0.18
        out[k:k + len(b)] += b[: len(out) - k]
    return fade_edges(np.tanh(out * 1.2) * 0.85, 4)


SFX = {
    "fire": sfx_fire,
    "explosion": lambda: sfx_explosion(False),
    "explosion_big": lambda: sfx_explosion(True),
    "hit": sfx_hit,
    "fizzle": sfx_fizzle,
    "shell_fly": sfx_shell_fly,
    "engine": sfx_engine,
    "click": sfx_click,
    "error": sfx_error,
    "turn": sfx_turn,
    # 판 시작: 레-파#-라 올라가 높은 레로. 승리: 더 길게 올라가 D장조 화음으로 마무리
    "start": lambda: sfx_jingle([74, 78, 81], 0.11, [86], 0.35),
    "win": lambda: sfx_jingle([74, 78, 81, 86, 85, 86, 90], 0.14, [86, 90, 93], 1.1),
}


def main(argv: list[str]) -> int:
    """명령줄 인자에 따라 BGM, 효과음을 만든다."""
    what = argv[1] if len(argv) > 1 else "all"
    if what in ("all", "bgm"):
        save_ogg("bgm_sports_day", render_bgm(), quality=5)
    if what in ("all", "bgm2"):
        save_ogg("bgm_after_school", render_bgm2(), quality=5)
    if what in ("all", "bgm3"):
        save_ogg("bgm_fireworks", render_bgm3(), quality=5)
    if what in ("all", "sfx"):
        for name, make in SFX.items():
            x = make()
            save_ogg(name, x / max(1.0, np.max(np.abs(x))), quality=4)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
