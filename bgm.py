# -*- coding: utf-8 -*-
"""
SNSオートパイロット: リールのBGMをその場で作る（make_reel.py から呼ばれる）
音はすべてプログラムで合成するので、著作権の心配がない（他人の曲を使わない）。
静かなパッド（和音）＋ピアノのアルペジオ＋低音＋残響。動画ごとに調・テンポ・コード進行・弾き方が変わる。
"""
import math
import random
import wave

import numpy as np

SR = 44100
MAJOR = [0, 2, 4, 5, 7, 9, 11]
# コード進行（音階の何番目の和音か。0=I 1=ii 2=iii 3=IV 4=V 5=vi）
PROGS = [
    [0, 4, 5, 3],  # I V vi IV
    [5, 3, 0, 4],  # vi IV I V
    [0, 5, 3, 4],  # I vi IV V
    [3, 0, 4, 5],  # IV I V vi
    [0, 2, 5, 3],  # I iii vi IV
    [3, 4, 2, 5],  # IV V iii vi
]
# 和音に足す音（9th＝8 / 7th＝6）。にごらない組み合わせだけ
EXTRA = {0: 8, 1: 6, 2: 6, 3: 8, 4: 8, 5: 6}
# ピアノの弾き方（8分音符ごとに、和音の何番目の音を弾くか。None＝休み）
PATTERNS = [
    [0, 2, 4, 5, 3, 4, 2, None],
    [0, None, 2, 4, None, 3, 4, None],
    [0, 2, 3, 4, 5, 4, 3, 2],
    [4, None, 3, None, 2, None, 3, None],
    [0, 3, 5, None, 4, None, 2, None],
]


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


def pad_note(m, dur, amp, phase):
    n = int((dur + 1.8) * SR)
    t = np.arange(n) / SR
    f = hz(m)
    out = np.zeros((2, n))
    for ch, dets in ((0, (0.9985, 1.0006)), (1, (1.0015, 0.9994))):  # 左右で少しずらして広がりを出す
        for d in dets:
            ph = 2 * math.pi * f * d * t + phase + ch
            out[ch] += np.sin(ph) + 0.2 * np.sin(2 * ph) + 0.06 * np.sin(3 * ph)
    env = smooth(n, 1.3 * SR, dur * SR, 1.8 * SR) * (1 + 0.07 * np.sin(2 * math.pi * 0.23 * t + phase))
    return out * env * amp / 2


def bass_note(m, dur, amp):
    n = int((dur + 0.8) * SR)
    t = np.arange(n) / SR
    ph = 2 * math.pi * hz(m) * t
    s = (np.sin(ph) + 0.25 * np.sin(2 * ph)) * smooth(n, 0.2 * SR, dur * SR, 0.8 * SR) * amp
    return np.vstack([s, s])


PIANO_HARM = [1.0, 0.45, 0.25, 0.13, 0.07, 0.035]


def piano_note(m, vel):
    n = int(2.8 * SR)
    t = np.arange(n) / SR
    f = hz(m)
    s = np.zeros(n)
    for k, a in enumerate(PIANO_HARM, start=1):
        if f * k > 9000:
            break
        s += a * np.exp(-t * (1.0 + 0.9 * (k - 1))) * np.sin(2 * math.pi * f * k * (1 + 0.0004 * k * k) * t)
    s *= smooth(n, 0.004 * SR, n - 0.35 * SR, 0.35 * SR)
    s *= vel * (1 - max(0, m - 60) / 60 * 0.45)  # 高い音は少し小さく
    pan = max(-0.6, min(0.6, (m - 72) / 30))  # 低い音は左、高い音は右へ少し
    ang = (pan + 1) * math.pi / 4
    return np.vstack([s * math.cos(ang), s * math.sin(ang)])


def reverb(x, seed):
    """ホールのような残響（ノイズを消えていく形にして畳み込む）"""
    rng = np.random.default_rng(seed)
    L = int(3.2 * SR)
    t = np.arange(L) / SR
    nfft = 1 << (x.shape[1] + L - 2).bit_length()
    fr = np.fft.rfftfreq(nfft, 1 / SR)
    lp = 1 / (1 + (fr / 3800) ** 2)  # 残響は高い音を落として柔らかく
    out = np.empty_like(x)
    for ch in range(2):
        ir = rng.standard_normal(L) * np.exp(-t / 0.6)
        ir[:int(0.03 * SR)] = 0
        ir /= np.sqrt(np.sum(ir ** 2))
        out[ch] = np.fft.irfft(np.fft.rfft(x[ch], nfft) * np.fft.rfft(ir, nfft) * lp, nfft)[:x.shape[1]]
    return out


def make(path, seconds, seed):
    rng = random.Random(seed)
    key = rng.choice([48, 50, 51, 53, 55])  # 調（C D E♭ F G）
    bpm = rng.choice([64, 68, 72, 76])
    prog = rng.choice(PROGS)
    pattern = rng.choice(PATTERNS)
    beat = 60.0 / bpm
    bar = beat * 4
    eighth = beat / 2
    buf = np.zeros((2, int((seconds + 3.5) * SR)))
    bars = int(math.ceil(seconds / bar)) + 1
    for b in range(bars):
        deg = prog[b % len(prog)]
        start = b * bar
        root = key + off(deg)
        if root > key + 5:
            root -= 12
        tones = [root + off(deg + k) - off(deg) for k in (0, 2, 4)] + [root + off(deg + EXTRA[deg]) - off(deg)]
        for m in tones:
            add(buf, start, pad_note(m, bar, 0.045, rng.uniform(0, 6.28)))
        if b >= 1:  # 低音は2小節目から
            add(buf, start, bass_note(root - 12, bar, 0.13))
        keys = sorted([m + 12 for m in tones] + [tones[0] + 24, tones[1] + 24])
        for i, idx in enumerate(pattern):
            if idx is None or rng.random() < 0.1:  # ときどき休んで機械っぽさを減らす
                continue
            vel = rng.uniform(0.6, 0.95) * (1.0 if i % 4 == 0 else 0.8) * (0.7 if b == 0 else 1.0)
            add(buf, start + i * eighth + rng.uniform(0, 0.012), piano_note(keys[idx], vel * 0.11))
    wet = reverb(buf, seed % (2 ** 32))
    y = buf + 0.5 * wet
    y = y[:, :int((seconds + 0.5) * SR)]
    rms = float(np.sqrt(np.mean(y ** 2))) or 1.0
    y *= 0.09 / rms  # 声のない動画なので、ほどよい大きさ（約 -21dBFS）にそろえる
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
    print('BGM: 自動作曲（%s / %dBPM / 進行%s / %.1f秒 / ピーク%.2f）' % (names[key % 12], bpm, prog, seconds, min(peak, 0.9)))
