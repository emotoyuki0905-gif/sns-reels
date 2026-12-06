# -*- coding: utf-8 -*-
"""
SNSオートパイロット: リールのBGMをその場で作る（make_reel.py から呼ばれる）
音はすべてプログラムで合成するので、著作権の心配がない（他人の曲を使わない）。
明るいポップ寄り: はずむピアノ＋鈴のようなメロディ＋はねる低音＋軽いリズム＋うすいパッド。
動画ごとに調・テンポ・コード進行・弾き方が変わる。
"""
import math
import random
import wave

import numpy as np

SR = 44100
MAJOR = [0, 2, 4, 5, 7, 9, 11]
# コード進行（音階の何番目の和音か。0=I 1=ii 2=iii 3=IV 4=V 5=vi）。明るく聞こえるよう I や IV から始める
PROGS = [
    [0, 4, 5, 3],  # I V vi IV
    [0, 3, 4, 3],  # I IV V IV
    [0, 5, 3, 4],  # I vi IV V
    [3, 4, 0, 0],  # IV V I I
    [0, 2, 3, 4],  # I iii IV V
    [0, 4, 3, 4],  # I V IV V
]
# 和音に足す音（9th＝8 / 6th＝5 / 7th＝6）。にごらない組み合わせだけ
EXTRA = {0: 8, 1: 6, 2: 6, 3: 8, 4: 8, 5: 6}
# ピアノの弾き方（8分音符ごとに、和音の何番目の音を弾くか。None＝休み）。はずむ形
PATTERNS = [
    [0, 3, 5, 3, 4, 3, 5, 3],
    [0, 2, 4, 5, 4, 2, 4, 5],
    [0, None, 3, 5, None, 3, 4, 5],
    [0, 4, None, 4, 2, 4, None, 5],
    [0, 3, 4, None, 5, 4, 3, None],
]
# 鈴のメロディを鳴らす位置（8分音符の何番目か）
MELODY_RHYTHMS = [[0, 3, 6], [0, 2, 4, 6], [0, 3, 4, 7], [1, 3, 6]]


def off(n):
    """音階のn番目（7以上は1オクターブ上）が根音から何半音か"""
    return MAJOR[n % 7] + 12 * (n // 7)


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def add(buf, start, sig):
    i = int(start * SR)
    if i >= buf.shape[1]:
        return
    j = min(buf.shape[1], i + sig.shape[1])
    buf[:, i:j] += sig[:, :j - i]


def smooth(n, a, rel_start, r):
    """なめらかに立ち上がって、なめらかに消える音量カーブ"""
    e = np.ones(n)
    a, rel_start, r = int(a), int(rel_start), int(r)
    if a > 0:
        e[:a] = (1 - np.cos(np.linspace(0, math.pi, a))) / 2
    if rel_start < n:
        k = min(r, n - rel_start)
        e[rel_start:rel_start + k] *= (1 + np.cos(np.linspace(0, math.pi, r)[:k])) / 2
        e[rel_start + k:] = 0
    return e


def stereo(s, pan):
    ang = (max(-1.0, min(1.0, pan)) + 1) * math.pi / 4
    return np.vstack([s * math.cos(ang), s * math.sin(ang)])


def pad_note(m, dur, amp, phase):
    n = int((dur + 1.2) * SR)
    t = np.arange(n) / SR
    f = hz(m)
    out = np.zeros((2, n))
    for ch, dets in ((0, (0.9988, 1.0005)), (1, (1.0012, 0.9995))):  # 左右で少しずらして広がりを出す
        for d in dets:
            ph = 2 * math.pi * f * d * t + phase + ch
            out[ch] += np.sin(ph) + 0.3 * np.sin(2 * ph) + 0.1 * np.sin(3 * ph)
    env = smooth(n, 0.6 * SR, dur * SR, 1.2 * SR)
    return out * env * amp / 2


def bass_note(m, amp):
    """はねる低音（短めに切る）"""
    n = int(0.5 * SR)
    t = np.arange(n) / SR
    ph = 2 * math.pi * hz(m) * t
    s = (np.sin(ph) + 0.35 * np.sin(2 * ph) + 0.1 * np.sin(3 * ph)) * np.exp(-t * 4.5)
    s *= smooth(n, 0.006 * SR, n - 0.08 * SR, 0.08 * SR) * amp
    return np.vstack([s, s])


PIANO_HARM = [1.0, 0.6, 0.38, 0.24, 0.14, 0.08, 0.04]


def piano_note(m, vel):
    """明るめのピアノ（倍音を多めに、粒立ちよく）"""
    n = int(1.8 * SR)
    t = np.arange(n) / SR
    f = hz(m)
    s = np.zeros(n)
    for k, a in enumerate(PIANO_HARM, start=1):
        if f * k > 11000:
            break
        s += a * np.exp(-t * (1.8 + 1.0 * (k - 1))) * np.sin(2 * math.pi * f * k * (1 + 0.0003 * k * k) * t)
    s *= smooth(n, 0.003 * SR, n - 0.25 * SR, 0.25 * SR)
    s *= vel * (1 - max(0, m - 72) / 48 * 0.4)  # 高すぎる音は少し小さく
    return stereo(s, (m - 72) / 30 * 0.6)


def bell_note(m, vel):
    """鈴（グロッケン）のような音。メロディ用"""
    n = int(1.6 * SR)
    t = np.arange(n) / SR
    f = hz(m)
    s = (np.sin(2 * math.pi * f * t) * np.exp(-t * 2.6)
         + 0.35 * np.sin(2 * math.pi * f * 2.76 * t) * np.exp(-t * 6)
         + 0.15 * np.sin(2 * math.pi * f * 5.4 * t) * np.exp(-t * 11))
    s *= smooth(n, 0.002 * SR, n - 0.2 * SR, 0.2 * SR) * vel
    return stereo(s, 0.25)


def kick(amp):
    n = int(0.3 * SR)
    t = np.arange(n) / SR
    f = 48 + 75 * np.exp(-t / 0.035)
    s = np.sin(2 * math.pi * np.cumsum(f) / SR) * np.exp(-t / 0.09) * amp
    return np.vstack([s, s])


def clap(rng, amp):
    n = int(0.22 * SR)
    t = np.arange(n) / SR
    noise = np.convolve(rng.standard_normal(n + 4), np.ones(4) / 4, 'valid')
    s = np.diff(noise)[:n] * np.exp(-t / 0.045) * amp
    return np.vstack([s * 0.9, s])


def shaker(rng, amp):
    n = int(0.08 * SR)
    t = np.arange(n) / SR
    s = np.diff(rng.standard_normal(n + 1)) * np.exp(-t / 0.014) * amp
    return np.vstack([s, s * 0.8])


def reverb(x, seed):
    """部屋のような軽い残響（ノイズを消えていく形にして畳み込む）"""
    rng = np.random.default_rng(seed)
    L = int(2.2 * SR)
    t = np.arange(L) / SR
    nfft = 1 << (x.shape[1] + L - 2).bit_length()
    fr = np.fft.rfftfreq(nfft, 1 / SR)
    lp = 1 / (1 + (fr / 6000) ** 2)
    out = np.empty_like(x)
    for ch in range(2):
        ir = rng.standard_normal(L) * np.exp(-t / 0.4)
        ir[:int(0.02 * SR)] = 0
        ir /= np.sqrt(np.sum(ir ** 2))
        out[ch] = np.fft.irfft(np.fft.rfft(x[ch], nfft) * np.fft.rfft(ir, nfft) * lp, nfft)[:x.shape[1]]
    return out


def make(path, seconds, seed):
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed % (2 ** 32))
    key = rng.choice([48, 50, 52, 53, 55])  # 調（C D E F G のメジャー）
    bpm = rng.choice([92, 96, 100, 104])
    prog = rng.choice(PROGS)
    pattern = rng.choice(PATTERNS)
    rhythm = rng.choice(MELODY_RHYTHMS)
    beat = 60.0 / bpm
    bar = beat * 4
    eighth = beat / 2
    dry = np.zeros((2, int((seconds + 3) * SR)))   # 残響をかける音
    drums = np.zeros_like(dry)                      # 残響をかけない音（リズム・低音）
    bars = int(math.ceil(seconds / bar)) + 1
    for b in range(bars):
        deg = prog[b % len(prog)]
        start = b * bar
        root = key + off(deg)
        if root > key + 5:
            root -= 12
        tones = [root + off(deg + k) - off(deg) for k in (0, 2, 4)] + [root + off(deg + EXTRA[deg]) - off(deg)]
        for m in tones:  # うすいパッド
            add(dry, start, pad_note(m + 12, bar, 0.022, rng.uniform(0, 6.28)))
        # ピアノ（1オクターブ高めで明るく）
        keys = sorted([m + 12 for m in tones] + [tones[0] + 24, tones[1] + 24])
        for i, idx in enumerate(pattern):
            if idx is None or rng.random() < 0.06:
                continue
            vel = rng.uniform(0.75, 1.0) * (1.0 if i % 2 == 0 else 0.82) * (0.75 if b == 0 else 1.0)
            add(dry, start + i * eighth + rng.uniform(0, 0.008), piano_note(keys[idx], vel * 0.1))
        # 鈴のメロディ（2小節目から。和音の音を上の方で鳴らす）
        if b >= 1:
            high = sorted([m + 24 for m in tones] + [tones[0] + 36])
            prev = None
            for pos in rhythm:
                choices = [m for m in high if m != prev]
                m = rng.choice(choices)
                prev = m
                add(dry, start + pos * eighth, bell_note(m, rng.uniform(0.7, 1.0) * 0.06))
        # 低音とリズム（2小節目から）
        if b >= 1:
            for pos, note in ((0, root), (3, root), (4, root + 7), (6, root + 12)):
                add(drums, start + pos * eighth, bass_note(note - 12, 0.13))
            for q in range(4):
                if q % 2 == 0:
                    add(drums, start + q * beat, kick(0.22))
                else:
                    add(drums, start + q * beat, clap(nrng, 0.07))
                add(drums, start + q * beat + eighth, shaker(nrng, 0.035))
    y = dry + 0.3 * reverb(dry, seed % (2 ** 32)) + drums
    y = y[:, :int((seconds + 0.5) * SR)]
    rms = float(np.sqrt(np.mean(y ** 2))) or 1.0
    y *= 0.12 / rms  # 声のない動画なので、ほどよい大きさ（約 -18dBFS）にそろえる
    peak = float(np.abs(y).max())
    if peak > 0.9:
        y *= 0.9 / peak
    data = (np.clip(y, -1, 1).T * 32767).astype('<i2').tobytes()
    with wave.open(path, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data)
    names = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B']
    print('BGM: 自動作曲・明るめ（%s / %dBPM / 進行%s / %.1f秒 / ピーク%.2f）' % (names[key % 12], bpm, prog, seconds, min(peak, 0.9)))
