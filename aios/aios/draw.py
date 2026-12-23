"""画图：iOS 风格的玻璃、连续圆角、圆环、图标、壁纸，以及曲线和三维板子。

所有圆角形状都由同一个距离场算出来：边缘平滑，玻璃的折射、高光和暗边也从它来。
"""
import os
import re
from functools import lru_cache
from math import cos, pi, radians, sin

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import config
from .lang import tr
from .screen import H, W, snap

BG = (0, 0, 0)
CARD, CARD2, LINE = snap(28, 28, 30), snap(44, 44, 46), snap(56, 56, 58)
TEXT, DIM = (255, 255, 255), snap(152, 152, 159)
BLUE, GREEN, RED, AMBER, YELLOW = snap(10, 132, 255), snap(48, 209, 88), snap(255, 69, 58), snap(255, 159, 10), snap(255, 214, 10)
PURPLE, CYAN = snap(191, 90, 242), snap(100, 210, 255)
AXIS = (RED, GREEN, BLUE)                  # 机器人学惯例：XYZ = 红绿蓝
SERIES = (BLUE, AMBER, GREEN, RED, PURPLE, CYAN)

_CJK, _SANS = "/usr/share/fonts/opentype/noto/NotoSansCJK-", "/usr/share/fonts/opentype/urw-base35/NimbusSans-"
_WQY = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"
FONTS = {"r": ((_CJK + "Medium.ttc", 2), (_CJK + "Regular.ttc", 2)), "b": ((_CJK + "Bold.ttc", 2),),
         "n": ((_SANS + "Bold.otf", 0), (_CJK + "Bold.ttc", 2)), "l": ((_SANS + "Regular.otf", 0), (_CJK + "Regular.ttc", 2)),
         "m": ((_WQY, 1), (_CJK + "Regular.ttc", 7))}              # 正文、粗体、数字、细数字、等宽


@lru_cache(None)
def font(size, kind="r"):
    for path, index in ((config.FONT, 0),) if config.FONT else FONTS[kind] + ((_WQY, 0),):
        if os.path.exists(path):
            return ImageFont.truetype(path, size, index=index)
    raise OSError(tr("没有中文字体，安装 fonts-wqy-microhei"))


def put(img, xy, text, size, fill=TEXT, kind="r", anchor="ls", alpha=1.0):
    """按基线对齐写字，中文和数字混排不会高低不齐。alpha 小于 1 时透出底色。返回右边缘。"""
    f, d = font(size, kind), ImageDraw.Draw(img)
    if alpha >= 1:
        d.text(xy, text, font=f, fill=fill, anchor=anchor)
    else:
        x0, y0, x1, y1 = (round(v) for v in d.textbbox(xy, text, font=f, anchor=anchor))
        m = Image.new("L", (max(1, x1 - x0 + 2), max(1, y1 - y0 + 2)))
        ImageDraw.Draw(m).text((xy[0] - x0, xy[1] - y0), text, font=f, fill=round(255 * alpha), anchor=anchor)
        img.paste(fill, (x0, y0), m)
    return xy[0] + (f.getlength(text) if anchor[0] == "l" else 0)


def _words(text, f, width):
    """拆成折行的最小单位：汉字一个一个，西文一个词一个词；一个词就比整行长时才拆成字母。"""
    for w in re.findall(r"[^\s\u2e80-\uffff]+|.", text.replace("\t", "    ")):
        yield from w if f.getlength(w) > width else (w,)


def wrap(text, f, width):
    """按像素宽度折行，中文逐字断，英文按单词断。"""
    out = []
    for para in str(text).split("\n"):
        line = ""
        for w in _words(para, f, width):
            hang = len(w) < 3 and w[0] in "，。！？；：、）》”…,.!?;:)"                  # 标点不放在行首
            if line and not hang and f.getlength(line + w) > width:
                out.append(line.rstrip(" "))
                line = "" if w == " " else w
            else:
                line += w
        out.append(line)
    return out


def fit(text, f, width):
    text = str(text)
    if f.getlength(text) <= width:
        return text
    while text and f.getlength(text + "…") > width:
        text = text[:-1]
    return text + "…"


def nice(v):
    if v == 0:
        return "0"
    a = abs(v)
    return f"{v:.0f}" if a >= 100 else f"{v:.1f}" if a >= 10 else f"{v:.2f}" if a >= 0.1 else f"{v:.3f}" if a >= 0.001 else f"{v:.0e}"


# ---------------------------------------------------------------- 形状和玻璃
@lru_cache(300)
def field(w, h, r):
    """连续圆角矩形的距离场（里面为负）和朝外的法线。"""
    r = min(r * 1.25, min(w, h) / 2)       # 连续圆角比普通圆角收得早，半径放大一点才显得一样圆
    n = 2.0 if r >= min(w, h) / 2 - 0.5 else 2.5
    y, x = np.mgrid[:h, :w].astype(np.float32)
    x, y = x - (w - 1) / 2, y - (h - 1) / 2
    qx, qy = np.abs(x) - (w / 2 - r), np.abs(y) - (h / 2 - r)
    d = (np.maximum(qx, 0) ** n + np.maximum(qy, 0) ** n) ** (1 / n) + np.minimum(np.maximum(qx, qy), 0) - r
    gx, gy = np.where((qx > 0) & (qy > 0), np.maximum(qx, 0), qx > qy), np.where((qx > 0) & (qy > 0), np.maximum(qy, 0), qy >= qx)
    m = np.maximum(np.hypot(gx, gy), 1e-3)
    return d, gx / m * np.sign(x), gy / m * np.sign(y)


@lru_cache(300)
def mask(w, h, r):
    return Image.fromarray((np.clip(0.5 - field(w, h, r)[0], 0, 1) * 255).astype(np.uint8), "L")


@lru_cache(64)
def _corner(k, r):
    return mask(2 * k, 2 * k, r)


def window_mask(w, h, r):
    """和 mask 一样的形状，但只算四个角；给每帧大小都在变的窗口用。"""
    k = min(int(r * 1.25) + 2, w // 2, h // 2)
    if k < 2 or r < 1:
        return Image.new("L", (w, h), 255)
    m, c = Image.new("L", (w, h), 255), _corner(k, round(r))
    for sx, x in ((0, 0), (k, w - k)):
        for sy, y in ((0, 0), (k, h - k)):
            m.paste(c.crop((sx, sy, sx + k, sy + k)), (x, y))
    return m


def card(img, box, r=18, fill=CARD, alpha=1.0):
    x0, y0, x1, y1 = map(round, box)
    if x1 > x0 and y1 > y0:
        m = mask(x1 - x0, y1 - y0, r)
        img.paste(fill, (x0, y0), m if alpha >= 1 else m.point(lambda v: int(v * alpha)))


def disc(img, cx, cy, r, fill, alpha=1.0):
    card(img, (cx - r, cy - r, cx + r, cy + r), r, fill, alpha)


def glass(img, box, r=22, light=0.10, dim=0.12, tint=None, shadow=True):
    """液态玻璃：把后面的画面模糊，边缘像透镜一样折射，上下两条静止的高光，外沿一圈暗边。"""
    x0, y0, x1, y1 = map(round, box)
    w, h, pad = x1 - x0, y1 - y0, 14
    if shadow:
        s = Image.new("L", (w + 2 * pad, h + 2 * pad))
        s.paste(90, (pad, pad + 3), mask(w, h, r))
        img.paste(BG, (x0 - pad, y0 - pad), s.filter(ImageFilter.GaussianBlur(6)))
    back = img.crop((x0 - pad, y0 - pad, x1 + pad, y1 + pad))
    k = 6
    soft = back.resize((max(2, back.width // k), max(2, back.height // k)), Image.BOX).filter(ImageFilter.GaussianBlur(1.3)).resize(back.size, Image.BICUBIC)
    d, nx, ny = field(w, h, r)
    src, a = np.asarray(soft, np.float32), np.clip(1 + d / 11, 0, 1) ** 2 * 12          # 离边越近，看到的越偏外
    yy, xx = np.mgrid[:h, :w]
    ix = np.clip(xx + pad + nx * a, 0, w + 2 * pad - 1).astype(np.int32)
    iy = np.clip(yy + pad + ny * a, 0, h + 2 * pad - 1).astype(np.int32)
    px = src[iy, ix]
    px = px * (1 - dim) + 255 * light
    if tint:
        px = px * 0.35 + np.array(tint, np.float32) * 0.65
    rim = np.clip(1 - np.abs(d + 1.2) / 1.0, 0, 1) * (0.10 + 0.55 * np.abs(ny) ** 2)                 # 高光只在上下
    px = px + (255 - px) * rim[..., None]
    px = px * (1 - 0.45 * np.clip(1 - np.abs(d + 0.1) / 0.8, 0, 1)[..., None])                      # 暗边
    img.paste(Image.fromarray(np.clip(px, 0, 255).astype(np.uint8), "RGB"), (x0, y0), mask(w, h, r))


def mix(a, b, t):
    return tuple(int(p + (q - p) * t) for p, q in zip(a, b))


def ramp(stops, t):
    """多段渐变；t 是 0–1 的数组或数。"""
    x = np.linspace(0, 1, len(stops))
    return np.stack([np.interp(t, x, [s[i] for s in stops]) for i in range(3)], -1)


class Ring:
    """带圆头的圆环。位置和覆盖率只算一次，每次只重算填到哪。"""

    def __init__(self, size, r, th):
        y, x = np.mgrid[:size, :size].astype(np.float32) - (size - 1) / 2
        self.size, self.r, self.th, self.x, self.y = size, r, th, x, y
        self.edge = np.clip(th / 2 + 0.5 - np.abs(np.hypot(x, y) - r), 0, 1)
        self.a = np.mod(np.arctan2(x, -y) / (2 * pi), 1.0)        # 从 12 点顺时针走了多少圈

    def cover(self, v):
        if v <= 0:
            return self.edge * 0
        c = self.edge if v >= 1 else self.edge * np.clip((v - self.a) * 2 * pi * self.r + 0.5, 0, 1)
        for t in (0.0, min(v, 1.0)):       # 两头的圆头
            w = 2 * pi * t
            c = np.maximum(c, np.clip(self.th / 2 + 0.5 - np.hypot(self.x - self.r * sin(w), self.y + self.r * cos(w)), 0, 1))
        return c


@lru_cache(16)
def ring_of(size, r, th):
    return Ring(size, r, th)


def ring(img, cx, cy, r, th, v, color, track=0.18):
    """画一个进度环；底圈是半透明的白，在玻璃上也合适。"""
    size = int(2 * r + th) + 3
    g, at = ring_of(size, r, th), (round(cx - size / 2), round(cy - size / 2))
    img.paste(TEXT, at, Image.fromarray((g.edge * 255 * track).astype(np.uint8), "L"))
    img.paste(color, at, Image.fromarray((g.cover(min(1.0, v)) * 255).astype(np.uint8), "L"))


def bar(img, box, v, color=TEXT, track=0.2):
    """iOS 的细进度条。"""
    x0, y0, x1, y1 = map(round, box)
    card(img, box, 99, TEXT, track)
    if v > 0:
        card(img, (x0, y0, max(x0 + y1 - y0, x0 + (x1 - x0) * min(1, v)), y1), 99, color)


@lru_cache(8)
def _grid(w, h):
    y, x = np.mgrid[:h, :w].astype(np.float32)
    return x - (w - 1) / 2, y - (h - 1) / 2


def horizon(size, ux, uy, lift):
    """圆形的地平线：(ux, uy) 是画面里「上」的方向，lift 是地平线抬高多少。返回地面那一半的颜色和覆盖率。"""
    x, y = _grid(size, size)
    d = x * ux - y * uy - lift             # 地平线以上为正
    line = np.clip(1.6 - np.abs(d), 0, 1)[..., None]
    px = np.array((240, 140, 30), np.float32) * (1 - line) + 255 * line
    a = np.clip(0.5 - d + 1, 0, 1) * np.clip(size / 2 + 0.5 - np.hypot(x, y), 0, 1)
    return picture(px), Image.fromarray((a * 255).astype(np.uint8), "L")


def picture(px):
    return Image.fromarray(np.clip(px, 0, 255).astype(np.uint8), "RGB")


SIRI = ((255, 140, 60), (255, 60, 130), (190, 80, 255), (70, 110, 255), (60, 210, 255))


def orb(size, t, level=0.5):
    """Siri 光球：几片彩色的光绕着中心慢慢转，level 越大越舒展。"""
    x, y = _grid(size, size)
    x, y, px = x / size * 2, y / size * 2, np.zeros((size, size, 3), np.float32)
    for i, col in enumerate(SIRI):
        w = t * 0.9 + i * 2 * pi / 5
        cx, cy = 0.34 * cos(w), 0.34 * sin(w)
        u, v = (x - cx) * cos(w) + (y - cy) * sin(w), -(x - cx) * sin(w) + (y - cy) * cos(w)
        k = 0.46 + 0.10 * level * sin(t * 2.1 + i * 1.3)
        g = np.clip(1.15 - (u / k) ** 2 - (v / (k * 0.62)) ** 2, 0, 1) ** 0.8
        px = 255 - (255 - px) * (1 - g[..., None] * np.array(col, np.float32) / 255 * 0.85)     # 滤色叠加
    return px, np.clip(px.max(-1) / 90, 0, 1)


GLOW = 10                                  # 彩光的宽度，页面四边要留出这么多空
EDGES = ((0, 0, W, GLOW), (0, H - GLOW, W, H), (0, GLOW, GLOW, H - GLOW), (W - GLOW, GLOW, W, H - GLOW))


def glow(img, box, t, level=1.0):
    """AI 思考时屏幕四边流动的彩光；box 是四条边里的一条。"""
    x0, y0, x1, y1 = box
    x, y = np.meshgrid(np.arange(x0, x1, dtype=np.float32), np.arange(y0, y1, dtype=np.float32))
    d = np.minimum(np.minimum(x, W - 1 - x), np.minimum(y, H - 1 - y))
    a = np.arctan2((y - H / 2) * 1.5, x - W / 2) / (2 * pi) + t * 0.12
    a = np.mod(a + 0.03 * np.sin(a * 6 * pi + t * 2), 1.0)
    k = np.clip(1 - d / (GLOW * (0.76 + 0.22 * np.sin(a * 4 * pi - t * 2.4))), 0, 1) ** 1.4 * level
    under = np.asarray(img.crop(box), np.float32)
    img.paste(picture(under * (1 - k[..., None]) + ramp((*SIRI, SIRI[0]), a) * k[..., None]), (x0, y0))


def wallpaper(seed=0):
    """壁纸：几层半透明的弧面叠在深蓝底上，边缘锐利、往里渐隐。"""
    y, x = np.mgrid[:H, :W].astype(np.float32)
    x, y = x / W, y / H
    px = ramp(((10, 14, 44), (16, 30, 96), (34, 26, 104)), np.clip(0.15 + 0.7 * y + 0.35 * (x - 0.5), 0, 1))
    for cx, cy, r, col, k in ((0.10, 1.00, 0.62, (0, 130, 255), 0.75), (0.95, 0.85, 0.55, (130, 60, 255), 0.65), (0.80, 0.02, 0.45, (0, 170, 220), 0.35)):
        g = np.exp(-(((x - cx) * 1.5) ** 2 + (y - cy) ** 2) / (2 * (r / 2) ** 2))[..., None] * k
        px = px * (1 - g) + np.array(col) * g
    for a, b, c, col, k in ((0.30, 0.55, 0.9, (70, 150, 255), 0.55), (0.52, -0.42, 2.2, (150, 110, 255), 0.45), (0.74, 0.36, 3.9, (60, 220, 255), 0.42)):
        s = y - (a + 0.16 * np.sin(x * 3.1 + c) + b * (x - 0.5) * 0.55)
        g = (np.clip(s * H + 0.5, 0, 1) * np.exp(-np.maximum(s, 0) * 4.6))[..., None]
        px = px + (np.array(col) - px) * g * k
        e = (np.clip(1 - np.abs(s * H - 1) / 1.6, 0, 1) * (0.25 + 0.75 * np.sin(x * 2.4 + c) ** 2))[..., None]
        px = px + (255 - px) * e * 0.28
    return picture(px * 0.92)


def curves(img, box, columns, colors, slots, floor=None, bg=CARD, fill=False):
    """滚动曲线。columns：每条曲线的点列表；slots：横轴容纳的点数，最新的点靠右。返回纵轴范围。"""
    vals = [v for c in columns for v in c]
    if not vals:
        return None
    lo, hi = (0, 100) if fill else (min(vals), max(vals))
    if floor and hi - lo < floor:          # 静止时别把噪声放大到满屏
        lo, hi = (hi + lo - floor) / 2, (hi + lo + floor) / 2
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    x0, y0, x1, y1 = map(round, box)
    w, h = (x1 - x0) * 2, (y1 - y0) * 2
    ky, kx = (h - 8) / (hi - lo), (w - 6) / max(1, slots - 1)
    tile = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(tile)
    if lo < 0 < hi:
        d.line((0, h - 4 + lo * ky, w, h - 4 + lo * ky), fill=LINE, width=2)
    for c, col in zip(columns, colors):
        n = len(c)
        pts = [(w - 3 - (n - 1 - i) * kx, h - 4 - (v - lo) * ky) for i, v in enumerate(c)]
        if fill and n > 1:
            d.polygon([(pts[0][0], h), *pts, (pts[-1][0], h)], fill=mix(bg, col, 0.28))
        if n > 1:
            d.line(pts, fill=col, width=3, joint="curve" if n < 80 else None)
        elif n:
            d.ellipse((pts[0][0] - 3, pts[0][1] - 3, pts[0][0] + 3, pts[0][1] + 3), fill=col)
    img.paste(tile.reduce(2), (x0, y0))
    return lo, hi


# ---------------------------------------------------------------- 应用图标
N = 256                                    # 图标先按 256 像素画，再缩到用的大小


def _layer(px, m, top, bottom=None, alpha=1.0, lift=4):
    """叠一层玻璃：底下一点影子，上亮下暗，上沿一条细高光。m 是这层的形状。"""
    a = np.asarray(m, np.float32) / 255
    if lift:
        s = np.asarray(m.filter(ImageFilter.GaussianBlur(lift * 1.6)), np.float32) / 255
        px *= 1 - 0.28 * np.roll(s, lift, 0)[..., None] * (1 - a)[..., None]
    col = ramp((top, bottom or top), np.linspace(0, 1, N))[:, None, :]
    k = (a * alpha)[..., None]
    px += (col - px) * k
    edge = np.clip(a - np.roll(a, 3, 0), 0, 1) * 0.5
    px += (255 - px) * edge[..., None]


def _shape(draw):
    m = Image.new("L", (N, N))
    draw(ImageDraw.Draw(m))
    return m


def _line(d, pts, w):
    d.line(pts, fill=255, width=w, joint="curve")
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=255)


DARK, WHITE = ((58, 58, 64), (20, 20, 24)), ((255, 255, 255), (226, 228, 234))
BACK = {"相机": ((240, 241, 245), (198, 200, 208)), "AI": DARK, "Model Zoo": ((70, 185, 255), (0, 96, 250)), "姿态": DARK, "Agent": ((132, 118, 255), (66, 40, 214)),
        "轨迹": ((104, 232, 120), (18, 168, 78)), "系统": ((40, 40, 44), (8, 8, 10)), "语音": DARK, "数据": WHITE,
        "设置": ((188, 190, 198), (120, 122, 132)), "图像分类": ((255, 190, 60), (255, 120, 0)), "目标检测": ((70, 185, 255), (0, 96, 250)),
        "旋转": ((120, 230, 130), (20, 170, 90)), "触摸": ((255, 190, 60), (255, 120, 0)), "扬声器": ((255, 120, 150), (235, 40, 90)),
        "网络": ((70, 185, 255), (0, 96, 250)), "分割": ((120, 230, 130), (20, 170, 90)), "姿态估计": ((200, 120, 255), (120, 50, 240)), "深度": ((80, 90, 220), (30, 20, 110)),
        "文字": WHITE, "语言": ((110, 130, 255), (60, 60, 220)), "一切皆可分": ((255, 120, 150), (235, 40, 90))}


def _icon(name, back=None):
    """256 像素的图标。给了 back 就只在这个底色上画图案，不加边缘的高光。"""
    plain, back = back is not None, back or BACK[name]
    px = np.broadcast_to(ramp(back, np.linspace(0, 1, N))[:, None, :], (N, N, 3)).astype(np.float32).copy()
    c = N / 2
    if name == "相机":
        def body(d):
            d.rounded_rectangle((42, 84, 214, 196), 30, fill=255)
            d.rounded_rectangle((92, 62, 164, 110), 20, fill=255)
        _layer(px, _shape(body), (84, 86, 94), (44, 45, 52))
        _layer(px, _shape(lambda d: d.ellipse((86, 96, 170, 180), fill=255)), (226, 228, 234), (176, 178, 188), lift=2)
        _layer(px, _shape(lambda d: d.ellipse((98, 108, 158, 168), fill=255)), (40, 44, 60), (16, 18, 28), lift=0)
        _layer(px, _shape(lambda d: d.ellipse((112, 118, 134, 140), fill=255)), (120, 160, 255), alpha=0.7, lift=0)
        _layer(px, _shape(lambda d: d.ellipse((182, 98, 198, 114), fill=255)), (255, 204, 0), lift=0)
    elif name == "AI":
        o, a = orb(N - 28, 0.6, 0.4)
        a = a[..., None]
        px[14:-14, 14:-14] = px[14:-14, 14:-14] * (1 - a) + o * a
    elif name == "Model Zoo":
        for dy, k in ((44, 0.42), (8, 0.68), (-28, 1.0)):
            q = [(c, c - 48 + dy), (c + 88, c + dy), (c, c + 48 + dy), (c - 88, c + dy)]
            _layer(px, _shape(lambda d: (d.polygon(q, fill=255), d.line(q + q[:2], fill=255, width=16, joint="curve"))), (255, 255, 255), (225, 240, 255), k, 5)
    elif name == "姿态":
        def ticks(d):
            for i in range(36):
                a, r = i * pi / 18, 82 if i % 3 else 74
                d.line((c + r * sin(a), c - r * cos(a), c + 96 * sin(a), c - 96 * cos(a)), fill=255 if i % 3 == 0 else 130, width=5)
        _layer(px, _shape(ticks), (255, 255, 255), lift=0)
        ball = _shape(lambda d: d.ellipse((c - 60, c - 60, c + 60, c + 60), fill=255))
        _layer(px, ball, (110, 200, 255), (40, 130, 255))
        low = _shape(lambda d: d.polygon([(0, c + 24), (N, c - 24), (N, N), (0, N)], fill=255))
        _layer(px, Image.fromarray(np.minimum(np.asarray(low), np.asarray(ball))), (255, 180, 60), (240, 120, 0), lift=0)
        _layer(px, _shape(lambda d: _line(d, [(c - 34, c), (c + 34, c)], 9)), (255, 255, 255), lift=0)
    elif name == "轨迹":
        pts = [(c + 58 * sin(t / 30 * 2 * pi), 206 - t / 30 * 150) for t in range(31)]
        _layer(px, _shape(lambda d: _line(d, pts, 42)), (255, 255, 255), alpha=0.38)
        _layer(px, _shape(lambda d: _line(d, pts, 18)), (255, 255, 255), (236, 255, 240), lift=0)
        _layer(px, _shape(lambda d: d.ellipse((c - 32, 24, c + 32, 88), fill=255)), (255, 255, 255))
        _layer(px, _shape(lambda d: d.ellipse((c - 21, 35, c + 21, 77), fill=255)), (40, 150, 255), (0, 100, 240), lift=0)
    elif name == "系统":
        for r, col, v in ((86, (255, 40, 90), 0.78), (62, (170, 250, 30), 0.62), (38, (30, 220, 240), 0.86)):
            g = ring_of(N, r, 21)
            _layer(px, Image.fromarray((g.edge * 255).astype(np.uint8)), mix(BG, col, 0.28), lift=0)
            _layer(px, Image.fromarray((g.cover(v) * 255).astype(np.uint8)), col, mix(col, (255, 255, 255), 0.12), lift=0)
    elif name == "语音":
        for i, h in enumerate((14, 34, 60, 88, 50, 72, 38, 18)):
            x = c + (i - 3.5) * 23
            _layer(px, _shape(lambda d: _line(d, [(x, c - h), (x, c + h)], 11)), (255, 90, 80) if 2 <= i <= 5 else (255, 255, 255), (255, 40, 50) if 2 <= i <= 5 else (200, 200, 208), lift=0)
    elif name == "数据":
        for x, h, col in ((58, 70, BLUE), (110, 118, GREEN), (162, 160, AMBER)):
            _layer(px, _shape(lambda d: d.rounded_rectangle((x, 212 - h, x + 38, 212), 14, fill=255)), mix(col, (255, 255, 255), 0.25), col, 0.95, 3)
    elif name == "设置":
        def gear(r0, r1, n, w):
            def f(d):
                d.ellipse((c - r0, c - r0, c + r0, c + r0), fill=255)
                for i in range(n):
                    a = i * 2 * pi / n
                    d.line((c + r0 * 0.8 * cos(a), c + r0 * 0.8 * sin(a), c + r1 * cos(a), c + r1 * sin(a)), fill=255, width=w)
            return _shape(f)
        _layer(px, gear(84, 100, 16, 17), (92, 94, 104), (60, 62, 70))
        _layer(px, _shape(lambda d: d.ellipse((c - 62, c - 62, c + 62, c + 62), fill=255)), (206, 208, 216), (160, 162, 172), lift=2)
        _layer(px, gear(40, 62, 6, 14), (84, 86, 96), (58, 60, 68), lift=0)
        _layer(px, _shape(lambda d: d.ellipse((c - 18, c - 18, c + 18, c + 18), fill=255)), (206, 208, 216), lift=0)
    elif name in ("目标检测", "一切皆可分"):
        def corners(d):
            for sx in (-1, 1):
                for sy in (-1, 1):
                    _line(d, [(c + sx * 80, c + sy * 38), (c + sx * 80, c + sy * 80), (c + sx * 38, c + sy * 80)], 17)
        _layer(px, _shape(corners), (255, 255, 255))
        if name == "目标检测":
            _layer(px, _shape(lambda d: d.ellipse((c - 34, c - 34, c + 34, c + 34), fill=255)), (255, 255, 255), alpha=0.85)
        else:
            _layer(px, _shape(lambda d: d.polygon([(c + (48 if i % 2 else 32) * cos(i * pi / 6 + 0.2), c + (48 if i % 2 else 32) * sin(i * pi / 6 + 0.2)) for i in range(12)], fill=255)), (255, 255, 255), alpha=0.85)
    elif name == "图像分类":
        _layer(px, _shape(lambda d: d.rounded_rectangle((82, 48, 210, 176), 26, fill=255)), (255, 255, 255), alpha=0.45)
        _layer(px, _shape(lambda d: d.rounded_rectangle((46, 82, 174, 210), 26, fill=255)), (255, 255, 255), (255, 240, 220))
        _layer(px, _shape(lambda d: _line(d, [(80, 150), (102, 172), (142, 124)], 15)), (255, 140, 20), lift=0)
    elif name == "分割":
        for q, k in (([(40, 200), (108, 84), (176, 200)], 1.0), ([(104, 200), (164, 116), (222, 200)], 0.6)):
            _layer(px, _shape(lambda d: (d.polygon(q, fill=255), d.line(q + q[:2], fill=255, width=16, joint="curve"))), (255, 255, 255), alpha=k)
        _layer(px, _shape(lambda d: d.ellipse((168, 46, 208, 86), fill=255)), (255, 255, 255), alpha=0.9)
    elif name == "姿态估计":
        def man(d):
            d.ellipse((c - 24, 34, c + 24, 82), fill=255)
            for q in ([(c, 100), (c, 150)], [(58, 118), (c, 104), (198, 84)], [(84, 218), (c, 150), (176, 214)]):
                _line(d, q, 18)
        _layer(px, _shape(man), (255, 255, 255), (240, 225, 255))
    elif name == "深度":
        for r, k in ((92, 0.22), (66, 0.38), (40, 0.62), (17, 1.0)):
            _layer(px, _shape(lambda d: d.ellipse((c - r, c - r + (92 - r) * 0.5, c + r, c + r + (92 - r) * 0.5), fill=255)), (190, 215, 255), (255, 255, 255), k, 3)
    elif name == "旋转":
        def turn(d):
            for a in (200, 20):
                d.arc((c - 66, c - 66, c + 66, c + 66), a, a + 128, fill=255, width=20)
                x, y = c + 56 * cos(radians(a + 132)), c + 56 * sin(radians(a + 132))
                w = radians(a + 132 + 90)
                d.polygon([(x + 40 * cos(w), y + 40 * sin(w)), (x + 34 * cos(w + 1.57), y + 34 * sin(w + 1.57)), (x - 34 * cos(w + 1.57), y - 34 * sin(w + 1.57))], fill=255)
        _layer(px, _shape(turn), (255, 255, 255))
    elif name == "触摸":
        for r, k in ((80, 0.3), (54, 0.5), (28, 1.0)):
            _layer(px, _shape(lambda d: d.ellipse((c - r, c - r, c + r, c + r), fill=255)), (255, 255, 255), alpha=k, lift=2)
    elif name == "扬声器":
        def horn(d):
            d.polygon([(50, 100), (84, 100), (132, 58), (132, 198), (84, 156), (50, 156)], fill=255)
            for r in (36, 66):
                d.arc((140 - r, c - r, 140 + r, c + r), -48, 48, fill=255, width=16)
        _layer(px, _shape(horn), (255, 255, 255))
    elif name == "语言":                   # 地球：外圈、赤道、两条经线
        def globe(d):
            d.ellipse((c - 80, c - 80, c + 80, c + 80), outline=255, width=14)
            d.ellipse((c - 36, c - 80, c + 36, c + 80), outline=255, width=12)
            d.line((c - 74, c, c + 74, c), fill=255, width=12)
        _layer(px, _shape(globe), (255, 255, 255))
    elif name == "网络":
        def wave(d):
            for r in (140, 96, 52):
                d.arc((c - r, 196 - r, c + r, 196 + r), 225, 315, fill=255, width=24)
            d.ellipse((c - 17, 170, c + 17, 204), fill=255)
        _layer(px, _shape(wave), (255, 255, 255))
    elif name == "Agent":                  # 中间一个，连着外面三个
        dots = [(c + 74 * cos(radians(a)), c + 74 * sin(radians(a)), r) for a, r in ((-90, 21), (30, 21), (150, 21))]
        _layer(px, _shape(lambda d: [_line(d, [(c, c), (x, y)], 11) for x, y, _ in dots]), (255, 255, 255), alpha=0.55, lift=0)
        for x, y, r in dots + [(c, c, 36)]:
            _layer(px, _shape(lambda d: d.ellipse((x - r, y - r, x + r, y + r), fill=255)), (255, 255, 255), (226, 222, 255), lift=3)
    elif name == "文字":
        def t(d):
            _line(d, [(66, 74), (190, 74)], 24)
            _line(d, [(c, 74), (c, 196)], 24)
        _layer(px, _shape(t), (70, 72, 84), (30, 32, 40))
        _layer(px, _shape(lambda d: _line(d, [(46, 226), (210, 226)], 10)), BLUE, lift=0)
    if plain:
        return picture(px)
    d, _, ny = field(N, N, N * 0.235)      # iOS 27：上下两条静止的细高光，外沿压暗
    rim = np.clip(1 - np.abs(d + 4) / 4, 0, 1) * np.abs(ny) ** 2 * 0.5
    px += (255 - px) * rim[..., None]
    return picture(px)


@lru_cache(None)
def face(name):
    """没切圆角的大图标，放大成窗口时用。"""
    return _icon(name)


@lru_cache(60)
def icon(name, size):
    im = face(name).resize((size, size), Image.LANCZOS)
    im.putalpha(mask(size, size, size * 0.235))
    return im


def stamp(img, name, cx, cy, size):
    im = icon(name, size)
    img.paste(im, (round(cx - size / 2), round(cy - size / 2)), im)


# ---------------------------------------------------------------- 圆形图标（visionOS 那样，图案浮在底上）
EDGE = 12                                  # 圆外面留给影子和光圈的宽度


@lru_cache(None)
def _glyph(name):
    """图标里去掉底色的图案，带透明度。分别画在黑底和白底上，差多少就有多透明。"""
    b, w = (np.asarray(_icon(name, (c, c)), np.float32) for c in ((0, 0, 0), (255, 255, 255)))
    a = np.clip(1 - (w - b).mean(2) / 255, 0, 1)
    return Image.fromarray(np.dstack([np.clip(b / np.maximum(a, 1e-3)[..., None], 0, 255), a * 255]).astype(np.uint8), "RGBA")


TOOLS = {"Claude Code": (217, 119, 87), "Claude": (217, 119, 87), "Codex": (70, 74, 86), "Cursor": (52, 54, 62), "Gemini CLI": (66, 133, 244), "VS Code": (0, 122, 204)}


def _parts(name):
    """圆形图标的两层：(上下两个底色, 图案)。没有图标的 AI 工具用名字的首字母。"""
    if name in BACK:
        return BACK[name], _glyph(name)
    base = name.rstrip(" 0123456789") or name
    col = TOOLS.get(base) or SERIES[sum(map(ord, base)) % len(SERIES)]
    word = "".join(w[0] for w in base.split()[:2]).upper() if base.isascii() else base[0]
    g = Image.new("RGBA", (N, N), (255, 255, 255, 0))
    ImageDraw.Draw(g).text((N / 2, N / 2 + 40), word, font=font(112 if len(word) > 1 else 128, "n" if base.isascii() else "b"), fill=(255, 255, 255, 255), anchor="ms")
    return (mix(col, (255, 255, 255), 0.22), mix(col, BG, 0.18)), g


@lru_cache(None)
def round_face(name):
    """圆形图标铺满方块的大图，放大成窗口时用。"""
    back, g = _parts(name)
    im = picture(np.broadcast_to(ramp(back, np.linspace(0, 1, N))[:, None, :], (N, N, 3)))
    g = g.resize((214, 214), Image.LANCZOS)
    im.paste(g, (21, 21), g)
    return im


@lru_cache(400)
def bubble(name, size, dx=0, dy=0):
    """圆形图标。dx、dy 是图案相对底错开多少（半像素），两层错开就有了前后。返回带影子的图，四周多出 EDGE。"""
    d, (back, g) = size * 2, _parts(name)
    px = Image.new("RGB", (d, d))
    px.paste(picture(np.broadcast_to(ramp(back, np.linspace(0, 1, d))[:, None, :], (d, d, 3))))
    k = round(d * 0.84)
    g = g.resize((k, k), Image.LANCZOS)
    soft = Image.new("L", (d, d))
    soft.paste(g.getchannel("A").point(lambda v: v // 4), ((d - k) // 2 - dx, (d - k) // 2 - dy + 3))
    px.paste(BG, (0, 0), soft.filter(ImageFilter.GaussianBlur(3)))                     # 图案落在底上的影子，朝反方向错开
    px.paste(g, ((d - k) // 2 + dx, (d - k) // 2 + dy), g)
    q, nx, ny = field(d, d, d / 2)
    rim = np.clip(1 - np.abs(q + 2.2) / 2.2, 0, 1) * (0.16 + 0.6 * np.abs(nx * 0.45 + ny * 0.9) ** 3)
    a = np.asarray(px, np.float32)
    a = a + (255 - a) * rim[..., None]
    disk = Image.fromarray(np.dstack([np.clip(a, 0, 255), np.clip(0.5 - q, 0, 1) * 255]).astype(np.uint8), "RGBA").reduce(2)
    s = Image.new("L", (size + 2 * EDGE,) * 2)
    s.paste(120, (EDGE, EDGE + 4), mask(size, size, size / 2))
    out = Image.merge("RGBA", [Image.new("L", s.size)] * 3 + [s.filter(ImageFilter.GaussianBlur(4))])
    out.alpha_composite(disk, (EDGE, EDGE))
    return out


@lru_cache(200)
def halo(size, color, step=None, level=1.0):
    """图标外面的状态光圈。给了 step（0–23）就是一段转着的弧，尾巴渐隐。"""
    n, r = size + 2 * EDGE, size / 2 + 5
    x, y = _grid(n, n)
    a = np.clip(2.1 - np.abs(np.hypot(x, y) - r), 0, 1) * level
    if step is not None:
        a = a * (0.16 + 0.84 * np.clip(1 - ((step / 24 * 2 * pi - np.arctan2(x, -y)) % (2 * pi)) / 4.2, 0, 1))
    return Image.fromarray(np.dstack([np.broadcast_to(np.array(color, np.float32), (n, n, 3)), a * 255]).astype(np.uint8), "RGBA")


# ---------------------------------------------------------------- 三维
ELEV = radians(32)
SE, CE = sin(ELEV), cos(ELEV)
EYE = 420                                  # 相机到原点的距离，mm
LIGHT = (-0.35, -0.45, 0.82)


def project(p, cx, cy, k):
    """世界系（mm，Z 朝上）到屏幕；相机在正前方偏上。返回 x, y, 深度。"""
    depth = p[1] * CE - p[2] * SE
    s = k * EYE / (EYE + depth)
    return cx + p[0] * s, cy - (p[2] * CE + p[1] * SE) * s, depth


FACES = ((0, 1, 3, 2, (0, 0, -1)), (4, 6, 7, 5, (0, 0, 1)), (0, 4, 5, 1, (0, -1, 0)),
         (2, 3, 7, 6, (0, 1, 0)), (0, 2, 6, 4, (-1, 0, 0)), (1, 5, 7, 3, (1, 0, 0)))


def mul(m, v):
    return [r[0] * v[0] + r[1] * v[1] + r[2] * v[2] for r in m]


def board_boxes(ports):
    """RDK X5（85x56mm）加 3.5 寸屏，屏幕系：屏朝 +z。ports=±1 表示网口/USB 在哪一端。"""
    def at(a, b):
        return min(a * ports, b * ports), max(a * ports, b * ports)
    return [(at(-42, -18), (-27, 27), (-22, -19), (40, 46, 56)),               # IMU 转接板
            (at(25, 45), at(-27, -11), (-24, -9), (150, 156, 163)),            # 两组 USB 和网口
            (at(25, 45), at(-9, 7), (-24, -9), (150, 156, 163)),
            (at(24, 45), at(9, 26), (-22, -9), (120, 126, 133)),
            (at(-12, 10), at(-10, 12), (-15, -9), (70, 78, 88)),
            ((-42.5, 42.5), (-28, 28), (-9, -7.5), (24, 96, 70)),
            ((-42.5, 42.5), (-28, 28), (-1.5, 2.5), (44, 50, 58)),
            ((-36.7, 36.7), (-24.5, 24.5), (2.5, 2.9), (30, 62, 96))]


def scene(img, rot, ports, k=1.85):
    """在 img 上画地面参考圈、板子和机体坐标轴。按两倍大小画，再缩小。"""
    big = Image.new("RGB", (img.width * 2, img.height * 2), BG)
    d = ImageDraw.Draw(big)
    cx, cy, k = big.width / 2, big.height / 2 + 12, k * 2
    d.line([project((66 * cos(radians(a)), 66 * sin(radians(a)), -34), cx, cy, k)[:2] for a in range(0, 361, 6)], fill=LINE, width=3)
    for a in range(0, 360, 30):
        r0 = 60 if a % 90 else 52
        d.line([project((r * cos(radians(a)), r * sin(radians(a)), -34), cx, cy, k)[:2] for r in (r0, 66)],
               fill=LINE if a % 90 else DIM, width=3)
    boxes = []
    for xs, ys, zs, col in board_boxes(ports):
        v = [mul(rot, [xs[i & 1], ys[i >> 1 & 1], zs[i >> 2]]) for i in range(8)]
        boxes.append((v, col))
    # 各层沿板子法线叠放：看得见屏幕时从底层画起，否则反过来
    up = mul(rot, [0, 0, 1])
    for v, col in boxes if up[1] * CE - up[2] * SE < 0 else boxes[::-1]:
        for a, b, c, e, n in FACES:
            n = mul(rot, n)
            mid = [(v[a][i] + v[c][i]) / 2 for i in range(3)]
            if n[0] * mid[0] + n[1] * (mid[1] + EYE * CE) + n[2] * (mid[2] - EYE * SE) >= 0:
                continue                   # 背对相机
            lum = 0.45 + 0.55 * max(0.0, sum(p * q for p, q in zip(n, LIGHT)))
            quad = [project(v[i], cx, cy, k)[:2] for i in (a, b, c, e)]
            d.polygon(quad, fill=tuple(int(ch * lum) for ch in col))
            d.line(quad + quad[:1], fill=tuple(min(255, int(ch * lum * 1.35)) for ch in col), width=2)
    o = project((0, 0, 0), cx, cy, k)[:2]
    for i, col in enumerate(AXIS):
        e = [0, 0, 0]
        e[i] = 40
        p = project(mul(rot, e), cx, cy, k)[:2]
        d.line((o, p), fill=col, width=5)
        d.text(p, "XYZ"[i], font=font(26, "n"), fill=col, anchor="mm", stroke_width=3, stroke_fill=BG)
    img.paste(big.reduce(2))
