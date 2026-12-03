# -*- coding: utf-8 -*-
"""
SNSオートパイロット: 文字だけのリール動画を作る（GitHub Actions で動く）

型（style）:
  story … 明朝ストーリー型。暗くした背景写真がゆっくり動き、縦書きの表紙 → 短い文が1つずつフェードで出る
  box   … 白箱タイトル型。黒い背景の上に白い箱の太字タイトル2行、真ん中の文が1つずつ切り替わる
入力（環境変数）:
  REEL_FILE   出力ファイル名（英数字・-・_）。reels/<REEL_FILE>.mp4 に保存
  REEL_SCRIPT 台本のJSON {"style":"story|box","title":["1行目","2行目"],"beats":["文1","文2",...],
              "footer":"@name","music":true}
背景写真: backgrounds/ に jpg/png を入れると story 型でランダムに使う（無ければ暗いグラデーションを作る）
BGM:      music/ に mp3/m4a/wav を入れるとランダムに1曲付ける（無ければ無音）
"""
import glob
import hashlib
import itertools
import json
import math
import os
import random
import re
import subprocess
import sys
import time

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
footer = str(spec.get('footer', ''))[:40]
rnd = random.Random(int(hashlib.md5(name.encode()).hexdigest(), 16))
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


NO_START = set('、。，．・：；？！ー～…‥」』）】〉》〕’”ゃゅょっぁぃぅぇぉャュョッァィゥェォ!?),.')


BREAK_AFTER = set('、。，！？!?」』）')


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


def wrap_para(para, f, max_w):
    """1段落を折り返す。①句読点の後ろで切れればそこで切る ②だめなら行の長さをそろえて切る（「〜いき／ます。」のような泣き別れを防ぐ）"""
    if f.getlength(para) <= max_w:
        return [para]
    # ① 句読点の後ろで切る（できるだけ行の長さがそろう組み合わせ）
    cuts = [i + 1 for i, ch in enumerate(para[:-1]) if ch in BREAK_AFTER]
    best = None
    for n in range(1, min(3, len(cuts)) + 1):
        for combo in itertools.combinations(cuts, n):
            parts = [para[a:b] for a, b in zip((0,) + combo, combo + (len(para),))]
            if all(p and f.getlength(p) <= max_w for p in parts):
                score = (len(parts), max(f.getlength(p) for p in parts) - min(f.getlength(p) for p in parts))
                if best is None or score < best[0]:
                    best = (score, parts)
        if best:
            return best[1]
    # ② 行数はそのままで、1行の幅をそろえて折り返す
    n = len(wrap_greedy(para, f, max_w))
    target = f.getlength(para) / n
    for w in range(int(target) + 1, int(max_w) + 1, 8):
        lines = wrap_greedy(para, f, w)
        if len(lines) <= n:
            return lines
    return wrap_greedy(para, f, max_w)


def wrap(text, f, max_w):
    """日本語を幅で折り返す（句読点が行頭に来ないようにする）"""
    lines = []
    for para in str(text).split('\n'):
        lines += wrap_para(para, f, max_w) if para else []
    return lines or ['']


def chars(text):
    return len(re.sub(r'\s', '', text))


# ---------- 文字の描き方 ----------
def draw_shadowed(layer, draw_fn):
    """文字の下にぼかした影を敷いて、どんな背景でも読めるようにする"""
    shadow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(shadow), (0, 0, 0, 200))
    shadow = shadow.filter(ImageFilter.GaussianBlur(8))
    layer.alpha_composite(shadow)
    draw_fn(ImageDraw.Draw(layer), (255, 255, 255, 255))


VERT = {'ー': '｜', '－': '｜', '—': '｜', '…': '︙', '‥': '︰', '「': '﹁', '」': '﹂', '『': '﹃', '』': '﹄',
        '（': '︵', '）': '︶', '(': '︵', ')': '︶', '〜': '｜', '～': '｜', '【': '︻', '】': '︼'}
SMALL = set('、。，．')


def vertical_layer(text, size, center_y=900):
    """縦書き（右の列から左へ）。改行・スペースで列を分ける"""
    cols = [c for c in re.split(r'[\n 　]+', text) if c]
    f = font(SERIF, size)
    step = int(size * 1.08)
    col_gap = int(size * 1.55)
    max_len = max(len(c) for c in cols)
    while max_len * step > 1250 and size > 44:  # 長すぎる列は文字を小さく
        size -= 4
        f, step, col_gap = font(SERIF, size), int(size * 1.08), int(size * 1.55)
    total_w = col_gap * (len(cols) - 1)
    x0 = W / 2 + total_w / 2
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))

    def draw(d, fill):
        for ci, col in enumerate(cols):
            x = x0 - ci * col_gap
            y = center_y - (len(col) * step) / 2 + ci * size * 0.9  # 左の列を少し下げる
            for ch in col:
                g = VERT.get(ch, ch)
                if ch in SMALL:  # 句読点は右上に寄せる
                    d.text((x + size * 0.55, y - size * 0.55), g, font=f, fill=fill, anchor='mm')
                else:
                    d.text((x, y + size / 2), g, font=f, fill=fill, anchor='mm')
                y += step
    draw_shadowed(layer, draw)
    return layer


def horizontal_layer(text, size, family, center_y=960, max_w=880):
    f = font(family, size)
    lines = wrap(text, f, max_w)
    lh = int(size * 1.6)
    top = center_y - lh * len(lines) / 2
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))

    def draw(d, fill):
        for i, t in enumerate(lines):
            d.text((W / 2, top + i * lh + lh / 2), t, font=f, fill=fill, anchor='mm')
    draw_shadowed(layer, draw)
    return layer


# ---------- 背景 ----------
def story_background():
    """暗くて色の薄い背景（写真があれば写真、無ければグラデーション）。少し大きく作って、動画でゆっくり動かす"""
    bw, bh = int(W * 1.12), int(H * 1.12)
    photos = sorted(glob.glob('backgrounds/*.jpg') + glob.glob('backgrounds/*.jpeg') + glob.glob('backgrounds/*.png'))
    if photos:
        p = rnd.choice(photos)
        print('背景:', p)
        img = ImageOps.fit(Image.open(p).convert('RGB'), (bw, bh), Image.LANCZOS)
        img = ImageEnhance.Color(img).enhance(0.25)
        img = ImageEnhance.Brightness(img).enhance(0.55)
    else:
        top = rnd.choice([(28, 34, 46), (34, 30, 28), (24, 32, 30), (30, 30, 36)])
        img = Image.new('RGB', (bw, bh))
        px = img.load()
        lx, ly = rnd.uniform(0.25, 0.75) * bw, rnd.uniform(0.2, 0.45) * bh
        for y in range(bh):
            for x in range(0, bw, 2):
                dist = math.hypot(x - lx, y - ly) / bh
                k = max(0.0, 1.0 - dist * 1.6)
                c = tuple(int(top[i] * (1 - y / bh * 0.6) + 38 * k * k) for i in range(3))
                px[x, y] = c
                if x + 1 < bw:
                    px[x + 1, y] = c
        noise = Image.effect_noise((bw, bh), 18).convert('RGB')
        img = Image.blend(img, noise, 0.05)
    # 周辺を暗くする（ビネット）
    mask = Image.new('L', (bw, bh), 0)
    ImageDraw.Draw(mask).ellipse([-bw * 0.25, -bh * 0.1, bw * 1.25, bh * 1.1], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(bw // 6))
    img = Image.composite(img, ImageEnhance.Brightness(img).enhance(0.35), mask)
    return img


def box_background():
    img = Image.new('RGB', (W, H), '#000000')
    d = ImageDraw.Draw(img)
    if title:
        for s in range(78, 52, -2):
            f = font(SANS, s)
            if all(f.getlength(t) <= 940 for t in title):
                break
        lines = []
        for t in title:
            lines += wrap(t, f, 940)
        lh = int(f.size * 1.32)
        pad_x, pad_y = 18, int(f.size * 0.12)
        top = 470 - (lh * len(lines)) // 2
        for i, t in enumerate(lines):
            tw = f.getlength(t)
            x, y = (W - tw) / 2, top + i * lh
            d.rectangle([x - pad_x, y - pad_y, x + tw + pad_x, y + f.size + pad_y + 4], fill='#FFFFFF')
            d.text((x, y), t, font=f, fill='#111111')
    return img


# ---------- 組み立て ----------
def seconds(text):
    return max(2.4, min(6.0, 1.4 + chars(text) * 0.12))


overlays = []  # (png, start, dur, fade_in)
t = 0.0
if style == 'story':
    bg = story_background()
    if title:  # 表紙: 縦書きのタイトル（最初のフレーム＝サムネイルになる）
        p = os.path.join(work, 'cover.png')
        vertical_layer('\n'.join(title), 96).save(p)
        overlays.append((p, 0.0, 3.2, False))
        t = 3.2
    for i, b in enumerate(beats):
        p = os.path.join(work, 'b%02d.png' % i)
        short = chars(b) <= 14 and '\n' not in b
        (vertical_layer(b, 76) if short and i % 3 == 2 else horizontal_layer(b, 64, SERIF, max_w=900)).save(p)
        d = seconds(b) + (1.2 if i == len(beats) - 1 else 0)
        overlays.append((p, t, d, True))
        t += d + 0.15
else:
    bg = box_background()
    for i, b in enumerate(beats):
        p = os.path.join(work, 'b%02d.png' % i)
        size = 68 if chars(b) <= 40 else 58 if chars(b) <= 70 else 48
        horizontal_layer(b, size, SANS, center_y=1010, max_w=900).save(p)
        d = seconds(b) + (1.0 if i == len(beats) - 1 else 0)
        overlays.append((p, t, d, i > 0))
        t += d
total = round(t, 2)

if footer:  # 下に小さくアカウント名（背景が動いても位置が変わらないよう、別の層で最初から最後まで重ねる）
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((W / 2, 1460), footer, font=font(SANS, 30), fill=(170, 170, 170, 255), anchor='mm')
    p = os.path.join(work, 'footer.png')
    layer.save(p)
    overlays.insert(0, (p, 0.0, total, False))
bg_path = os.path.join(work, 'bg.png')
bg.save(bg_path)

cmd = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
       '-loop', '1', '-framerate', str(FPS), '-t', '%.2f' % total, '-i', bg_path]
for p, start, dur, _ in overlays:
    cmd += ['-loop', '1', '-framerate', str(FPS), '-t', '%.2f' % dur, '-i', p]

songs = sorted(glob.glob('music/*.mp3') + glob.glob('music/*.m4a') + glob.glob('music/*.wav'))
use_music = bool(spec.get('music', True)) and bool(songs)
if use_music:
    song = rnd.choice(songs)
    print('BGM:', song)
    cmd += ['-stream_loop', '-1', '-i', song]
else:
    cmd += ['-f', 'lavfi', '-t', '%.2f' % total, '-i', 'anullsrc=channel_layout=stereo:sample_rate=44100']
audio_idx = len(overlays) + 1

if style == 'story':  # 背景をゆっくり上へ動かす
    parts = ["[0:v]crop=%d:%d:x='(iw-ow)/2':y='(ih-oh)*(1-t/%.2f)',setsar=1[b0]" % (W, H, total)]
else:
    parts = ['[0:v]setsar=1[b0]']
last = 'b0'
for i, (p, start, dur, fade_in) in enumerate(overlays, 1):
    fx = 'format=rgba'
    if fade_in:
        fx += ',fade=t=in:st=0:d=0.5:alpha=1'
    fx += ',fade=t=out:st=%.2f:d=0.45:alpha=1' % max(0.1, dur - 0.45)
    parts.append('[%d:v]%s,setpts=PTS-STARTPTS+%.2f/TB[o%d]' % (i, fx, start, i))
    parts.append('[%s][o%d]overlay=0:0:eof_action=pass[b%d]' % (last, i, i))
    last = 'b%d' % i
parts.append('[%s]format=yuv420p[vout]' % last)
if use_music:
    parts.append('[%d:a]atrim=0:%.2f,asetpts=PTS-STARTPTS,volume=0.7,afade=t=in:d=0.8,afade=t=out:st=%.2f:d=2[aout]'
                 % (audio_idx, total, max(0, total - 2)))
    amap = '[aout]'
else:
    amap = '%d:a' % audio_idx

os.makedirs('reels', exist_ok=True)
dest = os.path.join('reels', name + '.mp4')
cmd += ['-filter_complex', ';'.join(parts), '-map', '[vout]', '-map', amap,
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '20', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
        '-r', str(FPS), '-g', str(FPS * 2),
        '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', '-ac', '2',
        '-t', '%.2f' % total, '-movflags', '+faststart', dest]
subprocess.run(cmd, check=True)
print('作成: %s（%s型 / %.1f秒 / 文%d個 / %d bytes）' % (dest, style, total, len(beats), os.path.getsize(dest)))

# 古い動画を消す（ファイル名の最後の「-36進数のミリ秒」で判定）
limit = time.time() * 1000 - KEEP_DAYS * 86400 * 1000
for f in glob.glob('reels/*.mp4'):
    m = re.search(r'-([0-9a-z]{8,9})\.mp4$', f)
    if m and int(m.group(1), 36) < limit:
        os.remove(f)
        print('削除:', f)
