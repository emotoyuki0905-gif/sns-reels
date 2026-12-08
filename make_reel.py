# -*- coding: utf-8 -*-
"""
SNSオートパイロット: 文字だけのリール動画を作る（GitHub Actions で動く）

型（style）:
  story … 明朝ストーリー型。暗くした背景写真がゆっくり動き、縦書きの表紙 → 短い文が1つずつフェードで出る（文ごとに写真が変わる）
  box   … 白箱タイトル型。黒い背景の上に白い箱の太字タイトル、その下の写真の上で文が1つずつ切り替わる（文ごとに写真が変わる）
入力（環境変数）:
  REEL_FILE   出力ファイル名（英数字・-・_）。reels/<REEL_FILE>.mp4 に保存
  REEL_SCRIPT 台本のJSON {"style":"story|box","title":["1行目","2行目"],"beats":["文1","文2",...],
              "footer":"@name（空なら出さない）","ending":"最後の言葉（／で改行。空なら出さない）","music":true}
背景写真: backgrounds/ に jpg/png があればそれを使う。無ければ無料写真（Unsplashライセンス、picsum.photos 経由）を取ってくる。
          取れなければ暗いグラデーションにする
BGM:      music/ に mp3/m4a/wav があればランダムに1曲付ける。無ければ bgm.py がその場で明るいピアノ曲を作る
"""
import glob
import hashlib
import io
import itertools
import json
import math
import os
import random
import re
import subprocess
import sys
import time
import urllib.request

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

W, H, FPS = 1080, 1920, 30
KEEP_DAYS = 120  # これより古い動画は消す（リポジトリが大きくなりすぎないように）

name = os.environ.get('REEL_FILE', '')
if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', name):
    sys.exit('ファイル名が正しくありません: ' + name)
spec = json.loads(os.environ.get('REEL_SCRIPT', '{}'))
style = 'box' if spec.get('style') == 'box' else 'story'
title = [str(t).strip() for t in spec.get('title', []) if str(t).strip()][:3]
beats = [str(b).strip() for b in spec.get('beats', []) if str(b).strip()][:16]
if not beats:
    sys.exit('台本に文がありません')
footer = str(spec.get('footer', '') or '')[:40]
ending = [s.strip() for s in re.split(r'[／/\n]', str(spec.get('ending', '') or '')) if s.strip()][:3]
seed = int(hashlib.md5(name.encode()).hexdigest(), 16)
rnd = random.Random(seed)
work = os.path.join(os.environ.get('RUNNER_TEMP', '/tmp'), 'reel_' + name)
os.makedirs(work, exist_ok=True)


# ---------- フォント ----------
FONT_FILES = sorted(glob.glob('/usr/share/fonts/**/*CJK*.tt[cf]', recursive=True) + glob.glob('/usr/share/fonts/**/*CJK*.otf', recursive=True))


def find_font(family, weights):
    for w in weights:
        for f in FONT_FILES:
            b = os.path.basename(f)
            if family in b and w in b:
                return f
    for f in FONT_FILES:
        if family in os.path.basename(f):
            return f
    if FONT_FILES:
        return FONT_FILES[0]
    sys.exit('日本語フォントが見つかりません')


SANS = find_font('Sans', ['Black', 'Bold'])
SERIF = find_font('Serif', ['Medium', 'SemiBold', 'Regular', 'Bold'])
print('フォント:', SANS, SERIF)


def font(path, size):
    return ImageFont.truetype(path, size, index=0)  # index 0 = 日本語（JP）


# ---------- 折り返し ----------
NO_START = set('、。，．・：；？！ー～…‥」』）】〉》〕’”ゃゅょっぁぃぅぇぉャュョッァィゥェォ!?),.')
BREAK_AFTER = set('、。，！？!?」』）')
OPEN = set('「『（【')
JOINS = ('ように', 'ために', 'ので', 'けど', 'のに', 'ても', 'れば', 'たら', 'ながら', 'くらい', 'ぐらい', 'ほど', 'まで', 'より')  # この後ろは切ってよい


def is_hira(c):
    return 'ぁ' <= c <= 'ゟ'


def word_start(c):
    """ことばの始まりになりやすい字（漢字・カタカナ・かぎかっこ・数字・英字）"""
    return ('一' <= c <= '鿿') or c in '々〆' or ('ァ' <= c <= 'ヺ') or c in OPEN or c.isdigit() or c.isascii() and c.isalpha()


def wrap_greedy(para, f, max_w):
    lines, cur = [], ''
    for ch in para:
        if cur and f.getlength(cur + ch) > max_w and ch not in NO_START:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def cut_points(para):
    """折り返してよい位置と、その切れ目の悪さ（0=句読点の後ろ、1=ひらがな→漢字などのことばの切れ目）"""
    pts, depth = {}, 0
    for i, ch in enumerate(para):
        if i > 0 and para[i] not in NO_START and para[i - 1] not in OPEN:
            prev = para[i - 1]
            if prev in '」』）' and is_hira(ch):  # 「〜」を／「〜」が のように助詞が行頭に来るのは切らない
                pass
            elif prev in BREAK_AFTER:
                pts[i] = 0
            elif depth == 0 and is_hira(prev) and word_start(ch):
                pts[i] = 1
            elif depth == 0 and any(para[:i].endswith(s) for s in JOINS) and not para[i:].startswith(('じゃ', 'です', 'だ', 'では', 'ない')):
                pts[i] = 1
        if ch in OPEN:
            depth += 1
        elif ch in '」』）】' and depth:
            depth -= 1
    return pts


def wrap_para(para, f, max_w):
    """1段落を折り返す。句読点の後ろ → ことばの切れ目の順に、行の長さがそろう所で切る（「〜だ／と感じる」のような切れ方を防ぐ）"""
    if f.getlength(para) <= max_w:
        return [para]
    pts = cut_points(para)
    cands = sorted(pts)
    n = len(wrap_greedy(para, f, max_w))
    best = None
    for extra, lines_n in enumerate((n, n + 1)):  # 句読点で切れるなら、1行増えてもそちらを選ぶことがある
        k = lines_n - 1
        if k > 3 or k > len(cands):
            break
        for combo in itertools.combinations(cands, k):
            parts = [para[a:b] for a, b in zip((0,) + combo, combo + (len(para),))]
            ws = [f.getlength(p) for p in parts]
            if max(ws) > max_w:
                continue
            score = (max(ws) - min(ws)) + sum(pts[c] for c in combo) * max_w * 0.18 + extra * max_w * 0.12
            if best is None or score < best[0]:
                best = (score, parts)
    if best:
        return best[1]
    # だめなら、行数はそのままで1行の幅をそろえて折り返す
    target = f.getlength(para) / n
    for w in range(int(target) + 1, int(max_w) + 1, 8):
        lines = wrap_greedy(para, f, w)
        if len(lines) <= n:
            return lines
    return wrap_greedy(para, f, max_w)


def wrap(text, f, max_w):
    lines = []
    for para in str(text).split('\n'):
        lines += wrap_para(para, f, max_w) if para else []
    return lines or ['']


def chars(text):
    return len(re.sub(r'\s', '', text))


# ---------- 文字の描き方 ----------
def draw_shadowed(layer, draw_fn, strength=210):
    """文字の下にぼかした影を敷いて、どんな写真の上でも読めるようにする"""
    shadow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(shadow), (0, 0, 0, strength))
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    layer.alpha_composite(shadow)
    layer.alpha_composite(shadow)
    draw_fn(ImageDraw.Draw(layer), (255, 255, 255, 255))


VERT = {'ー': '｜', '－': '｜', '—': '｜', '…': '︙', '‥': '︰', '「': '﹁', '」': '﹂', '『': '﹃', '』': '﹄',
        '（': '︵', '）': '︶', '(': '︵', ')': '︶', '〜': '｜', '～': '｜', '【': '︻', '】': '︼'}
SMALL = set('、。，．')
SMALL_KANA = set('ゃゅょっぁぃぅぇぉャュョッァィゥェォ')


def vertical_layer(text, size, center_y=880):
    """縦書き（右の列から左へ）。改行・スペースで列を分ける"""
    cols = [c for c in re.split(r'[\n 　]+', text) if c]
    step_k, gap_k = 1.08, 1.55
    max_len = max(len(c) for c in cols)
    while (max_len * size * step_k > 1150 or size * gap_k * len(cols) > 900) and size > 44:  # 長すぎる・列が多すぎるときは文字を小さく
        size -= 4
    f, step, col_gap = font(SERIF, size), int(size * step_k), int(size * gap_k)
    total_w = col_gap * (len(cols) - 1)
    x0 = W / 2 + total_w / 2
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))

    def draw(d, fill):
        for ci, col in enumerate(cols):
            x = x0 - ci * col_gap
            y = center_y - (len(col) * step) / 2 + ci * size * 0.9  # 左の列を少し下げる
            for ch in col:
                g = VERT.get(ch, ch)
                cy = y + step / 2
                if ch in SMALL:  # 句読点は字のマスの右上へ
                    d.text((x + size * 0.6, cy - size * 0.6), g, font=f, fill=fill, anchor='mm')
                elif ch in SMALL_KANA:  # 小さい「っ」などは少し右上へ
                    d.text((x + size * 0.1, cy - size * 0.1), g, font=f, fill=fill, anchor='mm')
                else:
                    d.text((x, cy), g, font=f, fill=fill, anchor='mm')
                y += step
    draw_shadowed(layer, draw)
    return layer


def horizontal_layer(text, size, family, center_y=960, max_w=900):
    f = font(family, size)
    lines = wrap(text, f, max_w)
    while len(lines) > 5 and size > 44:
        size -= 4
        f = font(family, size)
        lines = wrap(text, f, max_w)
    lh = int(size * 1.62)
    top = center_y - lh * len(lines) / 2
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))

    def draw(d, fill):
        for i, t in enumerate(lines):
            d.text((W / 2, top + i * lh + lh / 2), t, font=f, fill=fill, anchor='mm')
    draw_shadowed(layer, draw)
    return layer


def ending_layer(lines, center_y=900):
    """最後の言葉: 1行目を大きく、2行目からは小さめ。あいだに短い線"""
    fs = []
    for i, t in enumerate(lines):
        s = 100 if i == 0 else 66
        while font(SERIF, s).getlength(t) > 940 and s > 36:
            s -= 4
        fs.append(font(SERIF, s))
    rule = 70 if len(lines) > 1 else 0  # 線のぶんの高さ
    heights = [f.size * 1.5 for f in fs]
    top = center_y - (sum(heights) + rule) / 2
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))

    def draw(d, fill):
        y = top
        for i, (t, f) in enumerate(zip(lines, fs)):
            d.text((W / 2, y + heights[i] / 2), t, font=f, fill=fill, anchor='mm')
            y += heights[i]
            if i == 0 and rule:
                d.line([(W / 2 - 40, y + rule / 2), (W / 2 + 40, y + rule / 2)], fill=fill, width=3)
                y += rule
    draw_shadowed(layer, draw)
    return layer


# ---------- 背景写真 ----------
# 無料で使える写真（Unsplashライセンス）。picsum.photos のID。人の顔・文字・商品が目立たない、風景・空・海・道などを選んだ
PHOTO_IDS = [10, 11, 12, 13, 14, 15, 16, 17, 18, 27, 28, 29, 37, 38, 43, 46, 47, 51, 52, 53, 54, 57, 58, 61, 62,
             66, 67, 68, 70, 74, 77, 79, 81, 83, 84, 87, 88, 93, 94, 95, 100, 107, 108, 109, 110, 112, 114, 116,
             118, 120, 121, 122, 124, 125, 128, 130, 135, 140, 141, 147, 149, 151, 154, 155, 165, 166, 170, 172,
             173, 176, 177, 182, 184, 185, 187, 190, 191, 194, 196, 197, 198, 203, 204, 206, 213, 215, 216, 218,
             227, 228, 229, 230, 231, 235, 242, 244, 249, 251]


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'sns-reels/1.0'})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            print('写真の取得に失敗（%d回目）: %s %s' % (i + 1, url, e))
            time.sleep(2)
    return None


def photo_list(n):
    """n枚の写真（PIL.Image）。手持ち（backgrounds/）があれば優先、足りなければ無料写真を取ってくる。重ならないように選ぶ"""
    local = sorted(glob.glob('backgrounds/*.jpg') + glob.glob('backgrounds/*.jpeg') + glob.glob('backgrounds/*.png'))
    out = []
    for p in rnd.sample(local, min(n, len(local))):
        out.append(Image.open(p).convert('RGB'))
    ids = rnd.sample(PHOTO_IDS, min(len(PHOTO_IDS), max(0, n - len(out)) + 4))
    for pid in ids:
        if len(out) >= n:
            break
        data = fetch('https://picsum.photos/id/%d/1210/2150.jpg' % pid)
        if data:
            try:
                out.append(Image.open(io.BytesIO(data)).convert('RGB'))
                print('写真:', pid)
            except Exception as e:  # noqa: BLE001
                print('写真が読めません:', pid, e)
    got = list(out)
    while got and len(out) < n:  # 足りなければ使い回す
        out.append(got[len(out) % len(got)])
    return out


def gradient(bw, bh):
    top = rnd.choice([(28, 34, 46), (34, 30, 28), (24, 32, 30), (30, 30, 36)])
    img = Image.new('RGB', (bw, bh))
    px = img.load()
    lx, ly = rnd.uniform(0.25, 0.75) * bw, rnd.uniform(0.2, 0.45) * bh
    for y in range(0, bh, 2):
        for x in range(0, bw, 2):
            k = max(0.0, 1.0 - math.hypot(x - lx, y - ly) / bh * 1.6)
            c = tuple(int(top[i] * (1 - y / bh * 0.6) + 38 * k * k) for i in range(3))
            for dx in (0, 1):
                for dy in (0, 1):
                    if x + dx < bw and y + dy < bh:
                        px[x + dx, y + dy] = c
    return img


def mood(img, bw, bh, color=0.55, bright=0.5):
    """写真を落ち着いた色・暗さにして、まわりも暗くする（文字を読みやすく）"""
    img = ImageOps.fit(img, (bw, bh), Image.LANCZOS)
    img = ImageEnhance.Color(img).enhance(color)
    img = ImageEnhance.Brightness(img).enhance(bright)
    mask = Image.new('L', (bw, bh), 0)
    ImageDraw.Draw(mask).ellipse([-bw * 0.25, -bh * 0.1, bw * 1.25, bh * 1.1], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(bw // 6))
    return Image.composite(img, ImageEnhance.Brightness(img).enhance(0.45), mask)


# 白箱型のレイアウト
BOX_TITLE_Y = 330          # タイトルの真ん中
BAND = (600, 1560)         # 写真を置く帯（上端・下端）
BOX_TEXT_Y = (BAND[0] + BAND[1]) // 2


def box_title(img):
    """黒い背景に白い箱のタイトル（箱どうしが重ならないよう、字の高さから箱の大きさを決める）"""
    if not title:
        return
    d = ImageDraw.Draw(img)
    for s in range(84, 52, -2):
        f = font(SANS, s)
        lines = []
        for t in title:
            lines += wrap(t, f, 940)
        if len(lines) <= 3:
            break
    size = f.size
    lh = int(size * 1.42)
    half = int(size * 0.66)
    pad_x = int(size * 0.3)
    top = BOX_TITLE_Y - lh * (len(lines) - 1) / 2
    for i, t in enumerate(lines):
        cy = top + i * lh
        tw = f.getlength(t)
        d.rectangle([W / 2 - tw / 2 - pad_x, cy - half, W / 2 + tw / 2 + pad_x, cy + half], fill='#FFFFFF')
        d.text((W / 2, cy), t, font=f, fill='#111111', anchor='mm')


# ---------- 組み立て ----------
def seconds(text):
    return max(2.4, min(6.0, 1.4 + chars(text) * 0.12))


texts = []   # (png, start, dur, fade_in)
segs = []    # 文ごとの区切り (start, dur, 種類)
t = 0.0
hold = 0 if ending else 1  # 最後の言葉が無いときは、最後の文を長めに出す
if style == 'story':
    if title:  # 表紙: 縦書きのタイトル（最初のフレーム＝サムネイルになる）
        p = os.path.join(work, 'cover.png')
        vertical_layer('\n'.join(title), 100).save(p)
        texts.append((p, 0.0, 3.2, False))
        segs.append((0.0, 3.2, 'cover'))
        t = 3.2
    for i, b in enumerate(beats):
        p = os.path.join(work, 'b%02d.png' % i)
        horizontal_layer(b, 72 if chars(b) <= 40 else 62, SERIF, center_y=930, max_w=920).save(p)
        d = seconds(b) + (1.2 * hold if i == len(beats) - 1 else 0)
        texts.append((p, t, d, True))
        segs.append((t, d, 'beat'))
        t += d + 0.15
else:
    for i, b in enumerate(beats):
        p = os.path.join(work, 'b%02d.png' % i)
        size = 70 if chars(b) <= 40 else 60 if chars(b) <= 70 else 50
        horizontal_layer(b, size, SANS, center_y=BOX_TEXT_Y, max_w=920).save(p)
        d = seconds(b) + (1.0 * hold if i == len(beats) - 1 else 0)
        texts.append((p, t, d, i > 0))
        segs.append((t, d, 'beat'))
        t += d
if ending:  # 最後の言葉: 画面いっぱいの写真の上に（どちらの型でも同じ）
    d = 4.8
    p = os.path.join(work, 'ending.png')
    ending_layer(ending).save(p)
    texts.append((p, t + 0.4, d - 0.4, True))  # 写真が切り替わってから文字を出す
    segs.append((t, d, 'end'))
    t += d
total = round(t, 2)

# 背景: 文ごとに写真を変える（前の写真の上に次の写真がふわっと重なる）
photos = photo_list(len(segs))
bgs = []  # (jpg, start, dur, fade_in, pan)
for k, (s, d, kind) in enumerate(segs):
    end = segs[k + 1][0] + 0.6 if k + 1 < len(segs) else total
    p = os.path.join(work, 'bg%02d.jpg' % k)
    if style == 'story' or kind == 'end':
        bw, bh = int(W * 1.12), int(H * 1.12)
        src = photos[k] if photos else gradient(bw, bh)
        if kind == 'end':  # 最後は色を少し残して、前向きな印象に
            mood(src, bw, bh, color=0.7, bright=0.5).save(p, quality=92)
        else:
            mood(src, bw, bh).save(p, quality=92)
        bgs.append((p, s, end - s, k > 0, k % 2))
    else:
        frame = Image.new('RGB', (W, H), '#000000')
        bh = BAND[1] - BAND[0]
        src = photos[k] if photos else gradient(W, bh)
        frame.paste(mood(src, W, bh, color=0.7, bright=0.62), (0, BAND[0]))
        box_title(frame)
        frame.save(p, quality=92)
        bgs.append((p, s, end - s, k > 0, None))
    print('背景 %d: %.2f〜%.2f秒' % (k, s, end))

overlays = texts[:]
if footer:  # 下に小さくアカウント名（空なら出さない）
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((W / 2, 1560), footer, font=font(SANS, 30), fill=(190, 190, 190, 255), anchor='mm')
    p = os.path.join(work, 'footer.png')
    layer.save(p)
    overlays.append((p, 0.0, total, False))

base = os.path.join(work, 'base.png')
Image.new('RGB', (W, H), '#000000').save(base)

cmd = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
       '-loop', '1', '-framerate', str(FPS), '-t', '%.2f' % total, '-i', base]
for p, start, dur, *_ in bgs + overlays:
    cmd += ['-loop', '1', '-framerate', str(FPS), '-t', '%.2f' % dur, '-i', p]

songs = sorted(glob.glob('music/*.mp3') + glob.glob('music/*.m4a') + glob.glob('music/*.wav'))
song, song_vol = None, 1.0
if spec.get('music', True):
    if songs:  # 自分で入れた曲があればそれを使う
        song, song_vol = rnd.choice(songs), 0.7
        print('BGM:', song)
    else:  # 無ければその場で作曲する
        try:
            import bgm
            song = os.path.join(work, 'bgm.wav')
            bgm.make(song, total + 0.5, seed)
        except Exception as e:  # noqa: BLE001
            print('BGMを作れませんでした（無音にします）:', e)
            song = None
use_music = song is not None
if use_music:
    cmd += ['-stream_loop', '-1', '-i', song]
else:
    cmd += ['-f', 'lavfi', '-t', '%.2f' % total, '-i', 'anullsrc=channel_layout=stereo:sample_rate=44100']
audio_idx = len(bgs) + len(overlays) + 1

parts = ['[0:v]setsar=1[b0]']
last = 'b0'
idx = 0
for p, start, dur, fade_in, pan in bgs:
    idx += 1
    fx = []
    if pan is not None:  # 写真をゆっくり上下に動かす（交互に向きを変える）
        y = "(ih-oh)*(1-t/%.2f)" % dur if pan == 0 else "(ih-oh)*(t/%.2f)" % dur
        fx.append("crop=%d:%d:x='(iw-ow)/2':y='%s'" % (W, H, y))
    fx.append('setsar=1,format=rgba')
    if fade_in:
        fx.append('fade=t=in:st=0:d=0.6:alpha=1')
    parts.append('[%d:v]%s,setpts=PTS-STARTPTS+%.2f/TB[o%d]' % (idx, ','.join(fx), start, idx))
    parts.append('[%s][o%d]overlay=0:0:eof_action=pass[b%d]' % (last, idx, idx))
    last = 'b%d' % idx
for p, start, dur, fade_in in overlays:
    idx += 1
    fx = 'format=rgba'
    if fade_in:
        fx += ',fade=t=in:st=0:d=0.5:alpha=1'
    if start + dur < total - 0.05:  # 最後まで出ている文字は消さない
        fx += ',fade=t=out:st=%.2f:d=0.45:alpha=1' % max(0.1, dur - 0.45)
    parts.append('[%d:v]%s,setpts=PTS-STARTPTS+%.2f/TB[o%d]' % (idx, fx, start, idx))
    parts.append('[%s][o%d]overlay=0:0:eof_action=pass[b%d]' % (last, idx, idx))
    last = 'b%d' % idx
parts.append('[%s]format=yuv420p[vout]' % last)
if use_music:
    parts.append('[%d:a]atrim=0:%.2f,asetpts=PTS-STARTPTS,volume=%.2f,afade=t=in:d=0.8,afade=t=out:st=%.2f:d=2.5[aout]'
                 % (audio_idx, total, song_vol, max(0, total - 2.5)))
    amap = '[aout]'
else:
    amap = '%d:a' % audio_idx

os.makedirs('reels', exist_ok=True)
dest = os.path.join('reels', name + '.mp4')
cmd += ['-filter_complex', ';'.join(parts), '-map', '[vout]', '-map', amap,
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '23', '-maxrate', '3M', '-bufsize', '6M', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
        '-r', str(FPS), '-g', str(FPS * 2),
        '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', '-ac', '2',
        '-t', '%.2f' % total, '-movflags', '+faststart', dest]
subprocess.run(cmd, check=True)
# LINEの動画メッセージ用のサムネイル（幅480のJPEG。1MB以下）
try:
    subprocess.run(['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-ss', '1.5', '-i', dest,
                    '-frames:v', '1', '-vf', 'scale=480:-2', '-q:v', '5', os.path.join('reels', name + '.jpg')], check=True)
except Exception as e:  # noqa: BLE001
    print('サムネイルを作れませんでした:', e)
print('作成:%s（%s型 / %.1f秒 / 文%d個 / 写真%d枚 / %d bytes）' % (dest, style, total, len(beats), len(photos), os.path.getsize(dest)))

# 古い動画を消す（ファイル名の最後の「-36進数のミリ秒」で判定）
#  ・同じ投稿の前のバージョン（作り直す前の動画）はすぐ消す
#  ・それ以外は KEEP_DAYS 日たったら消す
limit = time.time() * 1000 - KEEP_DAYS * 86400 * 1000
me = re.match(r'(.+)-([0-9a-z]{8,9})$', name)
for f in glob.glob('reels/*.mp4'):
    m = re.search(r'([^/\\]+)-([0-9a-z]{8,9})\.mp4$', f)
    if not m or os.path.basename(f) == name + '.mp4':
        continue
    older_version = me and m.group(1) == me.group(1) and int(m.group(2), 36) < int(me.group(2), 36)
    if older_version or int(m.group(2), 36) < limit:
        os.remove(f)
        print('削除:', f)
        if os.path.exists(f[:-4] + '.jpg'):
            os.remove(f[:-4] + '.jpg')
