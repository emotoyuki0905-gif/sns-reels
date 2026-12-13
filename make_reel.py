# -*- coding: utf-8 -*-
"""
SNSオートパイロット: 文字だけのリール動画を作る（GitHub Actions で動く）

型（style）:
  story … 明朝ストーリー型。暗くした背景写真がゆっくり動き、縦書きの表紙 → 短い文が1つずつフェードで出る（文ごとに写真が変わる）
  box   … 白箱タイトル型。黒い背景の上に白い箱の太字タイトル、その下の写真の上で文が1つずつ切り替わる（文ごとに写真が変わる）
  compare … 比較型。「コーチングを受けた人（藍色）」と「コーチングを受けていない人（グレー）」の平らな人物を、同じ場面で交互に見せる（25〜35秒）。
            台本の beats は 1行1場面で「種類｜項目1｜項目2｜項目3」: 共｜時刻｜字幕｜表情 / 受｜時刻｜字幕｜表情 / 未｜時刻｜字幕｜表情 / 差｜受けた人の結果｜受けてない人の結果 / 正｜用語｜やさしい言い換え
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
style = spec.get('style') if spec.get('style') in ('box', 'compare') else 'story'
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


# ---------- 比較型（受けた人 vs 受けてない人） ----------
# 平らなオリジナルの人物（丸い頭と体、目と口だけの表情）を描く。受けた人＝藍色、受けてない人＝グレー。
INDIGO = (36, 62, 128)
GRAYC = (140, 145, 153)
INK = (31, 36, 48)
WALL = (244, 241, 234)
FLOOR = (226, 219, 207)
FLOOR_Y = 1440
SS = 2  # 人物は2倍の大きさで描いて縮小する（縁をなめらかにする）
DISCLAIMER = '※考え方の違いを表したイメージです'
MOODS = {'笑顔': 'smile', 'ふつう': 'flat', '不安': 'sad', '考える': 'think', '元気': 'up'}


def emph_runs(text):
    """【キーワード】の印をはずし、(文字列, 強調する文字の位置の集合) を返す"""
    plain, mark, on = '', set(), False
    for ch in text:
        if ch == '【':
            on = True
            continue
        if ch == '】':
            on = False
            continue
        if on:
            mark.add(len(plain))
        plain += ch
    return plain, mark


def draw_caption(d, text, cx, cy, size=62, max_w=940, color=INK, accent=INDIGO, max_lines=3):
    """太いゴシックの字幕。【〜】の中だけ色を変える。長いときは文字を小さくする"""
    while True:
        f = font(SANS, size)
        items = []
        for para in str(text).replace('／', '\n').split('\n'):  # 台本の「／」は改行の指定
            plain, mark = emph_runs(para)
            if not plain:
                continue
            pos = 0
            for ln in wrap(plain, f, max_w):
                items.append((ln, {i - pos for i in mark if pos <= i < pos + len(ln)}))
                pos += len(ln)
        if len(items) <= max_lines or size <= 40:
            break
        size -= 4
    lh = int(size * 1.5)
    top = cy - lh * len(items) / 2
    for i, (ln, mk) in enumerate(items):
        x = cx - f.getlength(ln) / 2
        for j, ch in enumerate(ln):
            if j in mk:  # 強調は藍色の太字（縁取りで太く見せる）
                d.text((x, top + i * lh + lh / 2), ch, font=f, fill=accent, anchor='lm', stroke_width=max(2, size // 22), stroke_fill=accent)
            else:
                d.text((x, top + i * lh + lh / 2), ch, font=f, fill=color, anchor='lm')
            x += f.getlength(ch)


def pill(d, cx, cy, text, size, fill, color=(255, 255, 255), pad_x=36, pad_y=16):
    f = font(SANS, size)
    tw = f.getlength(text)
    h = size + pad_y * 2
    d.rounded_rectangle([cx - tw / 2 - pad_x, cy - h / 2, cx + tw / 2 + pad_x, cy + h / 2], radius=h / 2, fill=fill)
    d.text((cx, cy), text, font=f, fill=color, anchor='mm')


def name_tag(d, cx, cy, who):
    """名札（2行）: コーチングを／受けた人、コーチングを／受けていない人"""
    lines, fill = (('コーチングを', '受けた人'), INDIGO) if who == 'a' else (('コーチングを', '受けていない人'), GRAYC)
    f = font(SANS, 38)
    tw = max(f.getlength(x) for x in lines)
    lh = 52
    h = lh * 2 + 28
    d.rounded_rectangle([cx - tw / 2 - 34, cy - h / 2, cx + tw / 2 + 34, cy + h / 2], radius=42, fill=fill)
    for i, x in enumerate(lines):
        d.text((cx, cy - lh / 2 + i * lh), x, font=f, fill=(255, 255, 255), anchor='mm')


def hour_of(chip):
    m = re.search(r'(\d{1,2}):\d\d', chip or '')
    return int(m.group(1)) if m else None


def cmp_room(hour=None, floor_y=FLOOR_Y, window=True):
    """明るい単色の部屋。時刻つきの場面では、窓の外で昼か夜かを見せる"""
    img = Image.new('RGB', (W, H), WALL)
    d = ImageDraw.Draw(img)
    if floor_y < H:
        d.rectangle([0, floor_y, W, H], fill=FLOOR)
        d.rectangle([0, floor_y - 12, W, floor_y], fill=(214, 206, 192))
    if window and hour is not None:
        night = hour >= 18 or hour < 5
        d.rectangle([40, 440, 240, 780], fill=(255, 255, 255))
        d.rectangle([52, 452, 228, 768], fill=(44, 56, 96) if night else (204, 228, 245))
        d.line([(140, 452), (140, 768)], fill=(255, 255, 255), width=8)
        d.line([(52, 610), (228, 610)], fill=(255, 255, 255), width=8)
        if night:
            d.ellipse([160, 478, 206, 524], fill=(246, 240, 205))
        else:
            d.ellipse([76, 478, 122, 524], fill=(255, 236, 160))
    return img


def figure(img, cx, ground, s, color, mood='flat', pose='stand', u=0.0, phase=0.0, wave=False):
    """平らな人物（動く）。mood: smile/flat/sad/think/up、pose: stand/sit。u＝場面が始まってからの秒数。
    動き: 下からせり上がる登場、息づかい（上下）、まばたき、腕のゆれ・手を振る、座っているときは書く手"""
    e = min(1.0, max(0.0, u / 0.45))
    ground0 = ground
    ground = ground0 + (1 - e) ** 3 * 90 * s       # 登場: 下からせり上がる
    ph = u + phase
    bob = math.sin(ph * 2 * math.pi / 2.6) * 5 * s  # 息づかい
    swing = math.sin(ph * 2 * math.pi / 2.6) * 6 * s
    sway = math.sin(ph * 2 * math.pi / 3.4)
    blink = (u + phase * 1.3) % 3.4 < 0.13
    wide = 620 if pose == 'sit' else 330
    ox, oy = int(cx - 300 * s), int(ground - 800 * s)
    lw_, lh_ = int((300 + wide) * s) + 4, int(840 * s) + 4
    L = Image.new('RGBA', (lw_ * SS, lh_ * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(L)
    c = tuple(color) + (255,)
    white = (255, 255, 255, 255)

    def X(x):
        return (x - ox) * SS

    def Y(y):
        return (y - oy) * SS

    def rr(x0, y0, x1, y1, r, fill=c):
        d.rounded_rectangle([X(x0), Y(y0), X(x1), Y(y1)], radius=r * SS, fill=fill)

    def disc(x, y, r, fill=c):
        d.ellipse([X(x - r), Y(y - r), X(x + r), Y(y + r)], fill=fill)

    def limb(pts, wd, fill=c):
        sp = [(X(x), Y(y)) for x, y in pts]
        d.line(sp, fill=fill, width=int(wd * SS), joint='curve')
        for x, y in (sp[0], sp[-1]):
            d.ellipse([x - wd * SS / 2, y - wd * SS / 2, x + wd * SS / 2, y + wd * SS / 2], fill=fill)

    def box(x0, y0, x1, y1):
        return [X(x0), Y(y0), X(x1), Y(y1)]

    tw, th, hr = 200 * s, 260 * s, 92 * s
    hip = ground - (230 if pose == 'stand' else 210) * s
    top = hip - th + bob
    sy = top + 56 * s
    lx, rx = cx - tw / 2 + 18 * s, cx + tw / 2 - 18 * s
    hx = cx + (sway * 6 * s if mood in ('think', 'sad') else 0)
    hy = top - hr - 6 * s + (16 * s if mood == 'sad' else 0)
    dy = hip - 60 * s  # 机の天板の高さ（座るとき）
    ImageDraw.Draw(img).ellipse([cx - 130 * s, ground0 - 12 * s, cx + (270 if pose == 'sit' else 130) * s, ground0 + 20 * s], fill=(207, 199, 185))
    if pose == 'stand':
        for k in (-50, 50):
            rr(cx + (k - 31) * s, hip - 10 * s, cx + (k + 31) * s, ground, 28 * s)
    else:
        chair, desk = (196, 186, 170, 255), (150, 134, 112, 255)
        rr(cx - 150 * s, hip - 210 * s, cx - 118 * s, hip + 40 * s, 10 * s, chair)
        rr(cx - 150 * s, hip + 26 * s, cx + 40 * s, hip + 52 * s, 10 * s, chair)
        rr(cx - 60 * s, hip + 52 * s, cx - 36 * s, ground, 6 * s, chair)
        limb([(cx, hip + 5 * s), (cx + 150 * s, hip + 5 * s), (cx + 150 * s, ground - 12 * s)], 60 * s)
        rr(cx + 90 * s, dy, cx + 520 * s, dy + 26 * s, 8 * s, desk)
        rr(cx + 470 * s, dy + 26 * s, cx + 500 * s, ground, 6 * s, desk)
        rr(cx + 220 * s, dy - 12 * s, cx + 380 * s, dy, 4 * s, (255, 255, 255, 255))
    rr(cx - tw / 2, top, cx + tw / 2, hip + 30 * s, 70 * s)
    if pose == 'sit':
        limb([(lx, sy), (lx + 10 * s, sy + 110 * s), (cx + 60 * s, hip - 12 * s)], 46 * s)
        pen = cx + 250 * s + math.sin(u * 2 * math.pi / 0.8) * 28 * s  # 書く手
        limb([(rx, sy), (rx + 50 * s, sy + 90 * s), (pen, dy - 14 * s)], 46 * s)
    else:
        limb([(lx, sy), (lx - 30 * s, sy + 100 * s), (lx - 24 * s + swing, sy + 195 * s)], 46 * s)
        if wave or mood == 'up':
            hand = rx + 95 * s + math.sin(u * 2 * math.pi * 1.7 + phase) * 38 * s  # 手を振る
            limb([(rx, sy), (rx + 70 * s, sy - 50 * s), (hand, sy - 170 * s)], 46 * s)
        elif mood == 'think':
            limb([(rx, sy), (rx + 50 * s, sy + 70 * s), (hx + 46 * s, hy + hr - 6 * s)], 46 * s)
        else:
            limb([(rx, sy), (rx + 30 * s, sy + 100 * s), (rx + 24 * s - swing, sy + 195 * s)], 46 * s)
    rr(cx - 26 * s, top - 16 * s, cx + 26 * s, top + 12 * s, 8 * s)
    disc(hx, hy, hr)
    ex = 34 * s
    lk = (7 * s, -7 * s) if mood == 'think' else (0, 0)
    wd = max(4, int(8 * s * SS))
    for sg in (-1, 1):
        px, py = hx + sg * ex + lk[0], hy - 4 * s + lk[1]
        if blink:
            d.line([(X(px - 10 * s), Y(py)), (X(px + 10 * s), Y(py))], fill=white, width=wd)
        else:
            disc(px, py, 10 * s, white)
    if mood == 'smile':
        d.arc(box(hx - 32 * s, hy + 4 * s, hx + 32 * s, hy + 52 * s), 20, 160, fill=white, width=wd)
    elif mood == 'up':
        d.pieslice(box(hx - 36 * s, hy + 6 * s, hx + 36 * s, hy + 60 * s), 0, 180, fill=white)
    elif mood == 'sad':
        d.arc(box(hx - 26 * s, hy + 34 * s, hx + 26 * s, hy + 78 * s), 200, 340, fill=white, width=wd)
        for sg in (-1, 1):
            d.line([(X(hx + sg * (ex + 16 * s)), Y(hy - 20 * s)), (X(hx + sg * (ex - 16 * s)), Y(hy - 36 * s))], fill=white, width=wd)
    else:
        off = 10 * s if mood == 'think' else 0
        d.line([(X(hx - 22 * s + off), Y(hy + 38 * s)), (X(hx + 22 * s + off), Y(hy + 38 * s))], fill=white, width=wd)
    small = L.resize((lw_, lh_), Image.LANCZOS)
    img.paste(small, (ox, oy), small)


def new_ui():
    return Image.new('RGBA', (W, H), (0, 0, 0, 0))


def disclaimer_line(d, y=1845):
    return  # 「イメージです」の注記は出さない（本人の指示 2026-12-13）


def cmp_seconds(kind, text):
    if kind in ('差', '正'):
        return 4.6
    return max(2.8, min(4.2, 1.2 + chars(str(text).replace('／', '')) * 0.1))


def cmp_cover():
    """表紙: 上に問い、下に2人（名札つき）。受けた人は手を振る"""
    ui = new_ui()
    d = ImageDraw.Draw(ui)
    draw_caption(d, '\n'.join(title) if title else '同じ場面で、\nどれだけ差がつく？', W / 2, 470, size=92, max_w=960, max_lines=3)
    name_tag(d, 300, 785, 'a')
    name_tag(d, 780, 785, 'b')
    disclaimer_line(d)
    return {'bg': cmp_room(None, window=False), 'ui': ui, 'dur': 3.2,
            'figs': [dict(cx=300, ground=FLOOR_Y, s=0.82, color=INDIGO, mood='smile', wave=True, phase=0.0),
                     dict(cx=780, ground=FLOOR_Y, s=0.82, color=GRAYC, mood='flat', phase=1.1)]}


def cmp_scene(kind, chip, text, tokens):
    """共通の場面（2人）または、受けた人／受けてない人の場面（1人）"""
    ui = new_ui()
    d = ImageDraw.Draw(ui)
    toks = [x.strip() for x in re.split(r'[,、 ]+', tokens or '') if x.strip()]
    pose = 'sit' if '座る' in toks else 'stand'
    md = next((MOODS[x] for x in toks if x in MOODS), None)
    if chip:
        pill(d, W / 2, 250, chip, 54, INK)
    if kind == '共':
        figs = [dict(cx=300, ground=FLOOR_Y, s=0.82, color=INDIGO, mood=md or 'flat', phase=0.0),
                dict(cx=780, ground=FLOOR_Y, s=0.82, color=GRAYC, mood=md or 'flat', phase=1.1)]
        name_tag(d, 300, 785, 'a')
        name_tag(d, 780, 785, 'b')
    else:
        who = 'a' if kind == '受' else 'b'
        cx = 430 if pose == 'sit' else 540
        figs = [dict(cx=cx, ground=FLOOR_Y, s=1.0, color=INDIGO if who == 'a' else GRAYC,
                     mood=md or ('smile' if who == 'a' else 'flat'), pose=pose, phase=0.0)]
        name_tag(d, cx, 665, who)
    draw_caption(d, text, W / 2, 1650, size=62, max_w=940, max_lines=3)
    disclaimer_line(d)
    return {'bg': cmp_room(hour_of(chip)), 'ui': ui, 'figs': figs, 'dur': cmp_seconds(kind, text)}


def cmp_diff(left, right):
    """差: 2人を左右に並べ、結果を一言ずつ"""
    ui = new_ui()
    d = ImageDraw.Draw(ui)
    pill(d, W / 2, 260, '2人の違い', 54, INK)
    for cx, who, txt in ((290, 'a', left), (790, 'b', right)):
        name_tag(d, cx, 465, who)
        draw_caption(d, txt, cx, 1290, size=50, max_w=470, max_lines=5)
    disclaimer_line(d)
    return {'bg': cmp_room(None, floor_y=1030, window=False), 'ui': ui, 'dur': 4.6,
            'figs': [dict(cx=290, ground=1030, s=0.7, color=INDIGO, mood='smile', phase=0.0),
                     dict(cx=790, ground=1030, s=0.7, color=GRAYC, mood='flat', phase=1.1)]}


def cmp_term(term, plain):
    """違いの正体: 認知科学の言葉を1つ、やさしい言い換えで"""
    bg = Image.new('RGB', (W, H), WALL)
    ImageDraw.Draw(bg).rounded_rectangle([80, 420, 1000, 1500], radius=56, fill=(255, 255, 255), outline=(225, 220, 210), width=4)
    ui = new_ui()
    d = ImageDraw.Draw(ui)
    pill(d, W / 2, 570, '違いの正体', 48, INDIGO)
    draw_caption(d, term, W / 2, 800, size=100, max_w=900, color=INDIGO, accent=INDIGO, max_lines=1)
    d.line([(W / 2 - 60, 920), (W / 2 + 60, 920)], fill=INDIGO, width=6)
    draw_caption(d, plain, W / 2, 1170, size=52, max_w=820, max_lines=6)
    disclaimer_line(d)
    return {'bg': bg, 'ui': ui, 'figs': [], 'dur': 4.6}


def parse_cmp(line):
    """比較型の1行: 種類｜項目1｜項目2｜項目3。種類は 共/受/未/差/正"""
    parts = [p.strip() for p in re.split(r'[｜|]', line)]
    if len(parts) < 2 or parts[0] not in ('共', '受', '未', '差', '正'):
        return '共', '', line.strip(), ''
    parts += [''] * (4 - len(parts))
    return parts[0], parts[1], parts[2], parts[3]


def cmp_build(line):
    kind, p1, p2, p3 = parse_cmp(line)
    if kind == '差':
        return cmp_diff(p1, p2)
    if kind == '正':
        return cmp_term(p1, p2)
    return cmp_scene(kind, p1, p2, p3)


def render_scenes(path, scenes, tail=0.6):
    """比較型: 場面ごとに人物を動かして、1本の無音動画に書き出す。最後の絵を tail 秒だけ長く止める"""
    cmd = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
           '-s', '%dx%d' % (W, H), '-r', str(FPS), '-i', '-', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
           '-pix_fmt', 'yuv420p', path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    last = None
    for sc in scenes:
        n = int(round(sc['dur'] * FPS))
        for i in range(n):
            u = i / FPS
            fr = sc['bg'].copy()
            for f in sc['figs']:
                figure(fr, f['cx'], f['ground'], f['s'], f['color'], f.get('mood', 'flat'), f.get('pose', 'stand'),
                       u=u, phase=f.get('phase', 0.0), wave=f.get('wave', False))
            ui = sc['ui']
            a = min(1.0, u / 0.35)  # 字幕・名札はふわっと出る
            if a < 1.0:
                ui = ui.copy()
                ui.putalpha(ui.getchannel('A').point(lambda v, a=a: int(v * a)))
            fr.paste(ui, (0, 0), ui)
            if last is not None and u < 0.4:  # 前の場面からなめらかに切り替える
                k = u / 0.4
                fr = Image.blend(last, fr, k * k * (3 - 2 * k))
            proc.stdin.write(fr.tobytes())
        last = fr
    for _ in range(int(round(tail * FPS))):
        proc.stdin.write(last.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        sys.exit('比較型の場面動画を作れませんでした')


# ---------- 読み上げ（比較型） ----------
VOICE = os.environ.get('REEL_VOICE', 'ja-JP-NanamiNeural')
VOICE_RATE = os.environ.get('REEL_VOICE_RATE', '+8%')


def narr_clean(s):
    return re.sub(r'[【】／\n]', '', str(s or '')).strip()


def cmp_narr(line):
    """比較型の1行を、読み上げる文にする（誰の話かが分かるように前置きする）"""
    kind, p1, p2, p3 = parse_cmp(line)
    if kind == '受':
        return 'コーチングを受けた人は、' + narr_clean(p2)
    if kind == '未':
        return 'コーチングを受けていない人は、' + narr_clean(p2)
    if kind == '差':
        return 'コーチングを受けた人。' + narr_clean(p1) + 'コーチングを受けていない人。' + narr_clean(p2)
    if kind == '正':
        return '違いの正体は、' + narr_clean(p1) + '。' + narr_clean(p2)
    return narr_clean(p2)


def audio_len(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path])
    return float(out.decode().strip())


def tts(text, path):
    """日本語の声で読み上げた音声を作る。作れなかったら 0 を返す（その場面は無音）"""
    if not text:
        return 0.0
    try:
        subprocess.run([sys.executable, '-m', 'edge_tts', '--voice', VOICE, '--rate=' + VOICE_RATE, '--text', text,
                        '--write-media', path], check=True, timeout=90)
        return audio_len(path)
    except Exception as e:  # noqa: BLE001
        print('読み上げを作れませんでした（この場面は無音）:', e)
        return 0.0


narr_clips = []  # (mp3, 開始秒)

# ---------- 組み立て ----------
def seconds(text):
    return max(2.4, min(6.0, 1.4 + chars(text) * 0.12))


texts = []   # (png, start, dur, fade_in)
segs = []    # 文ごとの区切り (start, dur, 種類)
frames = []  # 比較型: 場面ごとの全画面の絵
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
elif style == 'compare':
    # 比較型: 場面ごとに1枚の絵（部屋・人物・字幕まで入った全画面）を作って、順に切り替える
    scenes = [cmp_cover()] + [cmp_build(b) for b in beats]
    texts_n = ['\n'.join(title) if title else ''] + [cmp_narr(b) for b in beats]
    t = 0.0
    voice_on = spec.get('voice', True)
    for i, (sc, tx) in enumerate(zip(scenes, texts_n)):
        if voice_on:
            mp = os.path.join(work, 'n%02d.mp3' % i)
            n = tts(narr_clean(tx), mp)
            if n > 0:
                sc['dur'] = max(sc['dur'], round(n + 0.9, 2))  # 話し終わるまで場面を延ばす（前0.3秒・後0.6秒）
                narr_clips.append((mp, t + 0.3))
        t += sc['dur']
    t = round(t, 2)
    segs.append((0.0, t, 'scene'))  # 場面は全部で1本の動画にする（人物が動く）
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
    if style == 'compare' and spec.get('voice', True):
        mp = os.path.join(work, 'n_end.mp3')
        n = tts(narr_clean(' '.join(ending)), mp)
        if n > 0:
            d = max(d, round(n + 1.0, 2))
            narr_clips.append((mp, t + 0.4))
    p = os.path.join(work, 'ending.png')
    ending_layer(ending).save(p)
    texts.append((p, t + 0.4, d - 0.4, True))  # 写真が切り替わってから文字を出す
    segs.append((t, d, 'end'))
    t += d
total = round(t, 2)

# 背景: 文ごとに写真を変える（前の写真の上に次の写真がふわっと重なる）
photos = photo_list(1 if style == 'compare' else len(segs))  # 比較型は最後の写真1枚だけ
bgs = []  # (jpg, start, dur, fade_in, pan)
for k, (s, d, kind) in enumerate(segs):
    end = segs[k + 1][0] + 0.6 if k + 1 < len(segs) else total
    p = os.path.join(work, 'bg%02d.jpg' % k)
    if style == 'compare' and kind != 'end':
        p = os.path.join(work, 'scenes.mp4')
        render_scenes(p, scenes)
        bgs.append((p, s, end - s, False, None))
    elif style == 'story' or kind == 'end':
        bw, bh = int(W * 1.12), int(H * 1.12)
        src = photos[min(k, len(photos) - 1)] if photos else gradient(bw, bh)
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
    if p.endswith('.mp4'):  # 比較型の場面動画
        cmd += ['-t', '%.2f' % dur, '-i', p]
    else:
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

# 読み上げの音声を1本にまとめる（場面ごとの開始位置に置く）
narr_wav = None
if narr_clips:
    narr_wav = os.path.join(work, 'narr.wav')
    ncmd = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'error']
    nparts = []
    for i, (mp, st) in enumerate(narr_clips):
        ncmd += ['-i', mp]
        ms = int(st * 1000)
        nparts.append('[%d:a]aresample=44100,aformat=channel_layouts=stereo,adelay=%d|%d[a%d]' % (i, ms, ms, i))
    nparts.append('%samix=inputs=%d:normalize=0:dropout_transition=0,apad,atrim=0:%.2f,volume=1.6[n]'
                  % (''.join('[a%d]' % i for i in range(len(narr_clips))), len(narr_clips), total))
    ncmd += ['-filter_complex', ';'.join(nparts), '-map', '[n]', '-ar', '44100', '-ac', '2', narr_wav]
    subprocess.run(ncmd, check=True)

if use_music:
    cmd += ['-stream_loop', '-1', '-i', song]
    if narr_wav:
        cmd += ['-i', narr_wav]
elif narr_wav:
    cmd += ['-i', narr_wav]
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
    if narr_wav:  # 曲に読み上げを重ねる
        parts.append('[aout][%d:a]amix=inputs=2:normalize=0:duration=first[amixed]' % (audio_idx + 1))
        amap = '[amixed]'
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
