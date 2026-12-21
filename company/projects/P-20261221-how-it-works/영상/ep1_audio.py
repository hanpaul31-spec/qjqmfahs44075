"""「속 보이는 원리」 1편 — 음악·효과음 합성 (외부 음원 없이 numpy로 직접 만든다).

- 음악 A안: 한 곡(96 BPM, 한 마디 2.5초 × 20마디 = 50초), 시대마다 음색만 바뀜.
  지금 = 가벼운 신스 / 고대 = 나무 타악기 같은 플럭 / 1910년대 초 = 오래된 피아노 느낌 / 요즘 = 신스 플럭.
- 끝-처음 루프: 52초 분량을 만든 뒤 50초를 넘친 꼬리를 앞에 겹쳐 더한다 → 반복 재생 때 소리가 끊기지 않는다.
  (마지막 '띵'의 잔향이 0.0–0.3초에 이어짐, 타임보드 5-2)
사용: python3 ep1_audio.py 출력.wav
"""
import sys, wave
import numpy as np

SR = 48000
TOTAL = 52.0
DUR = 50.0
N = int(SR * TOTAL)
rng = np.random.default_rng(7)
mix = np.zeros((N, 2))


def tvec(d):
    return np.arange(int(SR * d)) / SR


def add(sig, at, gain=1.0, pan=0.0):
    i = int(at * SR)
    if i >= N:
        return
    sig = sig[: N - i]
    l = gain * np.sqrt((1 - pan) / 2)
    r = gain * np.sqrt((1 + pan) / 2)
    mix[i : i + len(sig), 0] += sig * l
    mix[i : i + len(sig), 1] += sig * r


def env_adsr(n, a=0.01, d=0.1, s=0.6, r=0.2, length=None):
    t = np.arange(n) / SR
    L = length if length is not None else n / SR
    e = np.where(t < a, t / a, np.where(t < a + d, 1 - (1 - s) * (t - a) / d, s))
    rel = np.clip((t - (L - r)) / r, 0, 1)
    return e * (1 - rel)


def lowpass(x, cutoff):
    # 1차 IIR 저역 통과 (단순)
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.zeros_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a) * x[i] + a * acc
        y[i] = acc
    return y


def lp_fast(x, cutoff):
    # FFT 기반 저역 통과(긴 소음용)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X *= 1 / (1 + (f / cutoff) ** 4)
    return np.fft.irfft(X, len(x))


def bp_fast(x, lo, hi):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X *= (1 / (1 + (lo / np.maximum(f, 1)) ** 4)) * (1 / (1 + (f / hi) ** 4))
    return np.fft.irfft(X, len(x))


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


# ---------- 음색 ----------
def synth(freq, d):  # 지금: 가벼운 신스(부드러운 사각+사인)
    t = tvec(d)
    x = 0.6 * np.sin(2 * np.pi * freq * t) + 0.25 * np.sin(2 * np.pi * 2 * freq * t) + 0.12 * np.sin(2 * np.pi * 3 * freq * t + 0.3)
    return x * env_adsr(len(t), 0.02, 0.2, 0.5, min(0.3, d / 2))


def pluck(freq, d):  # 요즘: 신스 플럭
    t = tvec(d)
    x = np.sin(2 * np.pi * freq * t) + 0.4 * np.sin(2 * np.pi * 2 * freq * t)
    return x * np.exp(-t * 7)


def wood(freq, d):  # 고대: 나무 타악기 같은 플럭(마림바 느낌)
    t = tvec(d)
    x = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * 3.9 * freq * t) * np.exp(-t * 30)
    return x * np.exp(-t * 6) * np.minimum(1, t / 0.003)


def piano(freq, d):  # 1910년대 초: 오래된 피아노 느낌(배음 + 살짝 어긋난 두 줄)
    t = tvec(d)
    x = np.zeros_like(t)
    for k, g in [(1, 1), (2, 0.5), (3, 0.25), (4, 0.12), (5, 0.06)]:
        x += g * (np.sin(2 * np.pi * k * freq * t) + np.sin(2 * np.pi * k * freq * 1.003 * t)) * np.exp(-t * (1.6 + k * 0.7))
    return 0.5 * x * np.minimum(1, t / 0.004)


def pad(freqs, d):
    t = tvec(d)
    x = sum(np.sin(2 * np.pi * f * t) + 0.3 * np.sin(2 * np.pi * f * 1.004 * t) for f in freqs) / len(freqs)
    return x * env_adsr(len(t), 0.4, 0.2, 0.9, 0.5)


def era(t):
    if t < 5.0 or 45.0 <= t:
        return "now"
    if t < 15.0 or 43.0 <= t < 45.0:
        return "ancient"
    if t < 19.0:
        return "riser"
    if t < 32.0:
        return "old"
    return "modern"


# ---------- 음악: 96 BPM, 20마디. 화음 C Am F G … 마지막 마디는 C (첫 마디와 같은 화음) ----------
BAR = 2.5
BEAT = BAR / 4
chords = {"C": [60, 64, 67], "Am": [57, 60, 64], "F": [53, 57, 60], "G": [55, 59, 62]}
prog = ["C", "Am", "F", "G"] * 4 + ["C", "Am", "F", "C"]
music = np.zeros((N, 2))
def addm(sig, at, gain, pan=0.0):
    i = int(at * SR)
    if i >= N: return
    sig = sig[: N - i]
    music[i:i+len(sig), 0] += sig * gain * np.sqrt((1-pan)/2)
    music[i:i+len(sig), 1] += sig * gain * np.sqrt((1+pan)/2)

for b in range(21):  # 21번째 마디(50–52.5초)는 꼬리용: 첫 마디 C와 같게 → 앞에 겹쳐짐
    ch = chords[prog[b % 20]] if b < 20 else chords["C"]
    t0 = b * BAR
    e = era(t0 + 0.01)
    # 패드(작게) — 고대·옛날 구간은 더 작게
    addm(pad([hz(m) for m in ch], BAR + 0.4), t0, 0.06 if e in ("now", "modern") else 0.035)
    # 베이스
    addm(synth(hz(ch[0] - 24), BAR * 0.9), t0, 0.10)
    # 8분음 아르페지오
    arp = [ch[0], ch[1], ch[2], ch[1] + 12, ch[2], ch[1], ch[0] + 12, ch[2]]
    for i, m in enumerate(arp):
        tt = t0 + i * BEAT / 2
        e = era(tt)
        f = hz(m + 12)
        if e == "now":
            addm(synth(f, 0.35), tt, 0.05, 0.2 * ((-1) ** i))
        elif e == "ancient":
            addm(wood(f / 2 * 2, 0.5), tt, 0.10, 0.2 * ((-1) ** i))
        elif e == "old":
            addm(piano(f / 2, 1.2), tt, 0.07, 0.15 * ((-1) ** i))
        elif e == "modern":
            addm(pluck(f, 0.4), tt, 0.07, 0.25 * ((-1) ** i))
        elif e == "riser":
            pass
# 라이저(15.0–18.4): 위로 오르는 소음 + 음
t = tvec(3.4)
riser = bp_fast(rng.standard_normal(len(t)), 300, 3000) * (t / 3.4) ** 2 * 0.25
sw = np.sin(2 * np.pi * np.cumsum(np.linspace(200, 900, len(t))) / SR) * (t / 3.4) * 0.12
addm(riser + sw, 15.0, 1.0)
# ③ 구간에도 박자감: 낮은 펄스
for i in range(6):
    addm(synth(hz(48), 0.3), 15.0 + i * BEAT, 0.06)
# ①→② 짧은 하강음(4.2–5.0)
t = tvec(0.8)
addm(np.sin(2 * np.pi * np.cumsum(np.linspace(700, 180, len(t))) / SR) * np.exp(-t * 2) * 0.10, 4.2, 1.0)
mix += music

# ---------- 효과음 ----------
def ding(modern=True):
    t = tvec(2.5)
    f = 1318.5 if modern else 1046.5
    x = np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 4) + 0.3 * np.sin(2 * np.pi * f * 0.5 * t)
    return x * np.exp(-t * 2.2) * np.minimum(1, t / 0.002)


def click():
    t = tvec(0.04)
    return bp_fast(rng.standard_normal(len(t)), 1500, 6000) * np.exp(-t * 180)


def noise_env(d, lo, hi, fade=0.3):
    t = tvec(d)
    x = bp_fast(rng.standard_normal(len(t)), lo, hi)
    e = np.minimum(1, np.minimum(t / fade, (d - t) / fade))
    return x / (np.abs(x).max() + 1e-9) * e


def hum(d, f=55):
    t = tvec(d)
    x = np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * 2 * f * t) + 0.2 * np.sin(2 * np.pi * 3 * f * t)
    return x * np.minimum(1, np.minimum(t / 0.4, (d - t) / 0.6))


def creak(d):
    t = tvec(d)
    f = 180 + 60 * np.sin(2 * np.pi * 0.7 * t)
    x = np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * 0.3
    x = bp_fast(x, 300, 2500)
    return x * (0.5 + 0.5 * np.sin(2 * np.pi * 1.1 * t)) ** 2 * np.minimum(1, np.minimum(t / 0.2, (d - t) / 0.2))


def thud(f=70, dec=18):
    t = tvec(0.4)
    return (np.sin(2 * np.pi * f * t) + 0.3 * bp_fast(rng.standard_normal(len(t)), 80, 600)) * np.exp(-t * dec)


def clank():
    t = tvec(0.7)
    x = sum(np.sin(2 * np.pi * f * t) * np.exp(-t * k) for f, k in [(523, 7), (1210, 9), (2330, 12), (3580, 16)])
    return x * 0.5 + 0.6 * click()[: len(t)].sum() * 0


def tick():
    t = tvec(0.08)
    return np.sin(2 * np.pi * 2400 * t) * np.exp(-t * 60)


def tok():
    t = tvec(0.1)
    return np.sin(2 * np.pi * 900 * t) * np.exp(-t * 45)


# 로비 공기음(①·⑥ 같은 소리, 같은 음량). 같은 원본을 0–5와 45–50(+꼬리)에 이어지는 위치로
air_full = noise_env(TOTAL, 80, 900, 0.01) * 0.02
tt_ = np.arange(N) / SR
m = np.clip((5.8 - tt_) / 0.5, 0, 1) + np.clip((tt_ - 45.0) / 0.5, 0, 1) * (tt_ < DUR)
add(air_full * m, 0, 1.0)

# ① 운행음 0.2–2.5 / ⑥ 45.0–48.7
add(hum(2.6) * 0.05, 0.2)
add(hum(3.7) * 0.05, 45.0)
# ①→② 딸깍
for tt in [4.45, 4.62, 4.8, 4.9]:
    add(click() * 0.25, tt)
add(ding(False) * 0.18, 5.0)
# ② 바람·새·나무
add(noise_env(3.3, 150, 1200, 0.6) * 0.05, 5.2)
for tt, f in [(5.9, 2600), (6.8, 3000), (7.6, 2800)]:
    t = tvec(0.25); add(np.sin(2 * np.pi * (f + 400 * np.sin(2 * np.pi * 12 * t)) * t) * np.exp(-t * 10) * 0.02, tt, pan=0.5)
add(creak(1.9) * 0.10, 8.6)
add(noise_env(2.2, 400, 2000, 0.3) * 0.04, 10.5)  # 밧줄 감기는 소리
add(creak(2.2) * 0.06, 12.6)
add(thud(90, 20) * 0.25, 14.65)
# ③ 출발음 + 딸깍
add(hum(0.8, 70) * 0.06, 15.0)
tt = 15.3
while tt < 17.4:
    add(click() * 0.18, tt); tt += 0.16
for tt in [17.45, 17.8, 18.1]:
    add(click() * 0.22, tt)
add(noise_env(2.2, 600, 4000, 0.4) * 0.03, 15.4)  # 바람 가르는 소리
add(ding(False) * 0.18, 18.4)
add(clank() * 0.10, 18.55)  # 옛 철문 철컹
# ④ 석조 실내 울림 + 시계
add(noise_env(13.0, 100, 600, 0.5) * 0.015, 19.0)
for i in range(13):
    add(tick() * 0.04, 19.2 + i * 1.0)
add(tok() * 0.12, 23.3)
add(thud(60, 14) * 0.25, 25.8)
add(clank() * 0.12, 26.85)
add(noise_env(2.4, 800, 6000, 0.4) * 0.04, 27.4)  # 물 흐르는 소리
add(clank() * 0.08, 29.8)
# ⑤
for tt in [32.12, 32.26, 32.4]:
    add(click() * 0.2, tt)
add(ding(True) * 0.16, 32.55)
add(noise_env(2.0, 200, 3000, 0.3) * 0.02, 32.8)
add(noise_env(1.0, 300, 2000, 0.3) * 0.04, 35.1)  # 문 닫히는 스르륵
add(hum(5.0, 50) * 0.04, 36.4)
t = tvec(0.25); add(bp_fast(rng.standard_normal(len(t)), 2000, 8000) * np.exp(-t * 20) * 0.04, 38.6)  # 전기 찌릿(작게)
for i in range(6):
    add(tick() * 0.06, 41.5 + i * 0.22)
# ⑥
add(creak(2.0) * 0.06, 43.0)
add(ding(True) * 0.16, 49.4)

# ---------- 끝-처음 루프 접기 ----------
out = mix[: int(DUR * SR)].copy()
tail = mix[int(DUR * SR):]
out[: len(tail)] += tail
peak = np.abs(out).max()
out = out / peak * 0.89
pcm = (out * 32767).astype(np.int16)
with wave.open(sys.argv[1], "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes(pcm.tobytes())
print("peak before norm", round(float(peak), 3), "len", len(pcm) / SR)
