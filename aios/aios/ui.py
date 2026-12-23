"""480x320 横屏界面的框架：主页、应用窗口的放大缩小、手势、弹窗和提示。各应用的页面在 apps.py。

一个线程负责全部绘制，直接提交给 DRM；没接屏幕时这个线程只是待命。动画按时钟算位置而不是数帧，
屏刷得慢时少画几帧，但快慢节奏不变。
"""
import json
import logging
import os
import queue
import threading
import time
from collections import namedtuple
from math import cos, exp, pi, radians, sin, sqrt

from PIL import Image, ImageChops, ImageFilter

from . import config, lang, system
from .draw import (AMBER, BG, BLUE, CARD, CARD2, DIM, GREEN, H, RED, TEXT, W, YELLOW, bar, card, disc, face, fit, font, glass,
                   bubble, horizon, orb, round_face, picture, put, ring, stamp, wallpaper, window_mask, wrap)
from .lang import tr
from .screen import Drm, Touch, touch_map, touch_match

log = logging.getLogger("aios.ui")
HOME = "主页"
ALIAS = {"视觉": "相机", "算法": "数据"}   # 以前的页面名
APPS = "应用"                              # 主页的第二屏
DOCK = (82, 248, 398, 312)
ISLAND = (50, 0, 430, 42)                  # 灵动岛最大时占的地方
Hot = namedtuple("Hot", "box name act app", defaults=(None,))      # 能点的一块；app 表示点了会打开哪个应用


class Modal:
    """等人决定的一件事：批准一条命令，或回答一个问题。屏上和终端都能处理，先到先算。"""
    LINES = 7

    def __init__(self, warn, title, text, options, timeout, note=""):
        self.warn, self.title, self.text, self.note, self.options = warn, title, text, note, options
        self.deadline, self.shown = time.monotonic() + timeout, None
        self.done, self.result, self.back = threading.Event(), None, None

    @classmethod
    def approve(cls, command, reason, timeout):
        opts = [(tr("拒绝"), False, CARD2), (tr("批准"), True, BLUE)]
        if len(command_lines(command)) > cls.LINES:
            opts = opts[:1]                # 屏上显示不全就不给批准按钮，只能去终端看完整的
        return cls(True, tr("AI 请求执行"), command, opts, timeout, reason)

    @classmethod
    def choose(cls, question, options, timeout):
        return cls(False, tr("AI 想问你"), question, [(o, o, CARD2) for o in options], timeout)

    def buttons(self):
        n = len(self.options)
        w = (W - 44 - 10 * (n - 1)) / n
        return [(22 + i * (w + 10), 258, 22 + i * (w + 10) + w, 302, o) for i, o in enumerate(self.options)]


def command_lines(cmd):
    """逐字显示命令：每个真正的换行以 $ 开头，自动折行的续行缩进，不会混淆。"""
    f, out = font(14, "m"), []
    for real in cmd.split("\n"):
        line = "$ "
        for ch in real:
            if f.getlength(line + ch) > W - 64:
                out.append(line)
                line = "  "
            line += ch
        out.append(line)
    return out


# ---------------------------------------------------------------- 动画
PIXELS_PER_S = 1.32e6                      # 屏的 SPI 总线实测每秒能送多少像素


class Spring:
    """iOS 那样的弹簧：response 越小越快，damping 小于 1 会轻轻冲过头再回来。随时能改目标，速度接得上。"""

    def __init__(self, x, response=0.42, damping=0.95):
        self.x0, self.to, self.v0, self.t0 = x, x, 0.0, 0.0
        self.tune(response, damping)

    def tune(self, response, damping):
        self.a, self.b = 2 * pi / response * damping, 2 * pi / response * sqrt(1 - damping ** 2)

    def _state(self, now):
        t, y = max(0.0, now - self.t0), self.x0 - self.to
        k, c, s, e = (self.v0 + self.a * y) / self.b, cos(self.b * t), sin(self.b * t), exp(-self.a * t)
        return e * (y * c + k * s), e * ((k * self.b - self.a * y) * c - (y * self.b + self.a * k) * s)

    def at(self, now):
        return self.to + self._state(now)[0]

    def go(self, to, now, speed=None):
        y, v = self._state(now)
        self.x0, self.v0, self.to, self.t0 = self.to + y, v if speed is None else speed, to, now

    def put(self, x):
        """跟着手指走：直接放到 x。"""
        self.x0 = self.to = x
        self.v0 = 0.0

    def calm(self, now, near):
        y, v = self._state(now)
        return abs(y) < near and abs(v) < near * 12


class Scroll:
    """iOS 那样的滚动：跟手，松开后按惯性滑，拉过头有阻力并弹回来。"""
    TAU = 0.4                              # 惯性衰减的时间常数，秒

    def __init__(self):
        self.pos, self.limit, self.v, self.t = 0.0, 0, 0.0, 0.0
        self.held, self.back = None, None

    def down(self):
        self.held, self.v, self.back = self.pos, 0.0, None

    def drag(self, dy):
        p = self.held - dy
        over = p if p < 0 else p - self.limit if p > self.limit else 0
        self.pos = p - over + over / (1 + abs(over) / 140) * 0.55

    def up(self, speed, now):
        self.held, self.v, self.t = None, -speed if self.limit else 0.0, now

    def to_end(self):
        self.pos = self.limit

    def step(self, now):
        """往前走一步，返回是不是还在动。"""
        if self.held is not None:
            return True
        if self.back is None and not 0 <= self.pos <= self.limit:
            self.back = Spring(self.pos, 0.4, 0.99)
            self.back.go(min(max(self.pos, 0), self.limit), now, self.v)
        if self.back:
            self.pos = self.back.at(now)
            if self.back.calm(now, 0.6):
                self.pos, self.back, self.v = self.back.to, None, 0.0
                return False
            return True
        if abs(self.v) < 12:
            self.v = 0.0
            return False
        k = exp(-(now - self.t) / self.TAU)
        self.pos, self.v, self.t = self.pos + self.v * self.TAU * (1 - k), self.v * k, now
        return True


class Fly:
    """正在图标和全屏之间变化的应用窗口。s 是张开的程度：0 是图标，1 是全屏。"""

    def __init__(self, box, look, shot, under, opened, round_):
        self.box, self.look, self.shot, self.under = box, look, shot, under
        # 屏上现在是什么：全屏的应用，或者图标（组件外面还有一圈影子）。第一帧要把这一整块都换掉
        self.last = (0, 0, W, H) if opened else (max(0, round(box[0]) - 8), max(0, round(box[1]) - 8), min(W, round(box[2]) + 8), min(H, round(box[3]) + 8))
        self.s = Spring(1.0 if opened else 0.0)
        self.x = Spring(W / 2 if opened else (box[0] + box[2]) / 2)
        self.y = Spring(H / 2 if opened else (box[1] + box[3]) / 2)
        self.round = round_                # 还是图标时的圆角

    def go(self, opened, now, speed=(None, None, None)):
        for q, to, v in zip((self.s, self.x, self.y), (1.0, W / 2, H / 2) if opened else
                            (0.0, (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2), speed):
            q.tune(0.40 if opened else 0.50, 0.96 if opened else 0.84)
            q.go(to, now, v)

    def _where(self, now):
        s = min(1.0, max(-0.25, self.s.at(now)))
        bw, bh = self.box[2] - self.box[0], self.box[3] - self.box[1]
        w, h = max(8, round(bw + (W - bw) * s)), max(8, round(bh + (H - bh) * s))
        return s, w, h, round(self.x.at(now) - w / 2), round(self.y.at(now) - h / 2)

    def frame(self, now):
        """下一帧的整屏画面，以及变化了的范围。整屏要传 0.12 秒，所以画的是传完那一刻窗口该在的位置。"""
        t = now
        for _ in range(2):
            _, w, h, x, y = self._where(t)
            a, b, c, d = min(self.last[0], x), min(self.last[1], y), max(self.last[2], x + w), max(self.last[3], y + h)
            t = now + 0.012 + (min(W, c) - max(0, a)) * (min(H, d) - max(0, b)) / PIXELS_PER_S
        s, w, h, x, y = self._where(t)
        k = min(1.0, max(0.0, (s - 0.04) / 0.36))          # 刚离开图标时还是图标，很快换成应用的画面
        win = None
        if k > 0:                          # 画面按窗口的宽度铺满，多出来的裁掉
            z = max(w / W, h / H)
            a, b = max(0.0, (W - w / z) / 2), max(0.0, (H - h / z) / 2)   # 浮点误差会算出 -1e-14，Pillow 不收
            win = self.shot.resize((w, h), Image.BILINEAR, (a, b, W - a, H - b))
        if k < 1:
            pic = self.look.resize((w, h), Image.BILINEAR)
            win = Image.blend(pic, win, k) if win else pic
        img = self.under.copy()
        img.paste(win, (x, y), window_mask(w, h, self.round + (18 - self.round) * max(0, s) if s < 0.97 else 0))
        now_box = (max(0, x), max(0, y), min(W, x + w), min(H, y + h))
        old, self.last = self.last, now_box
        return img, (min(old[0], now_box[0]), min(old[1], now_box[1]), max(old[2], now_box[2]), max(old[3], now_box[3]))


def today():
    t = time.localtime()
    return time.strftime("%A, %B %-d", t) if lang.now() == "en" else time.strftime("%-m月%-d日 星期", t) + "一二三四五六日"[t.tm_wday]


def inside(box, x, y, grow=0):
    return box[0] - grow <= x < box[2] + grow and box[1] - grow <= y < box[3] + grow


def center(img, text, y, size, fill=TEXT, kind="r", x=W / 2, alpha=1.0):
    put(img, (x, y), text, size, fill, kind, "ms", alpha)


class UI(threading.Thread):
    MIN_LOOK = 0.7                         # 弹出后至少看这么久才接受点按，防误触
    DOTS = ((60, 70), (420, 70))           # 触摸校准时要点的两个位置
    LOOK = (240, 180)                      # AI 页里相机画面的大小

    def __init__(self, imu, store, meter, on_ask, fb=None, on_do=None, on_pick=None):
        super().__init__(daemon=True, name="ui")
        self.imu, self.store, self.meter, self.on_ask = imu, store, meter, on_ask
        self.fb, self.fb_error = fb, None if fb else tr("没有接屏幕")
        self.img = Image.new("RGB", (W, H), BG)
        self.events, self.touch = queue.Queue(), None
        self.page, self.desk, self.fresh = HOME, 0, True      # desk：主页的第几屏；fresh：整页要重画
        self.last, self.modals = {}, []
        self.fly, self.slide, self.sheets = None, None, None  # 应用窗口、左右翻页的动画
        self.press, self.drag, self.trail, self.ready = None, None, [], None
        self.toast, self.island = None, Spring(0.0, 0.42, 0.78)
        self.chat = {"q": "", "a": "", "busy": False, "note": "", "look": None}
        self.brain, self.llm, self.on_pick = None, {"status": "stopped"}, on_pick or (lambda: None)
        self.on_do = on_do or (lambda name, args: None)     # 人在屏上点的硬件操作，交给别的线程执行
        self.devices = {"cameras": [], "mics": [], "speakers": []}
        self.tasks, self.vision, self.voice, self.can_talk = [], {"status": "stopped"}, {"status": "stopped"}, False
        self.zoo = {"status": "stopped"}   # 正在下载的模型
        self.stats, self._slow = {"cpu": [], "bpu": [], "cores": [], "mem": {}, "temp": {}, "ip": {}}, (0.0, 0.0)
        self._frame, self.shots, self.origin, self.lifted = (None, None), {}, {}, None
        self.cal, self._cal_first, self._cal_bad = self._load_cal(), None, False
        from .apps import ALL
        from .homeview import HomeView
        self.agents, self.view = None, HomeView(self)          # 连着的 AI 工具；主页第二屏
        self.apps = {c.name: c(self) for c in ALL}

    # ---- 给其他线程用 ----
    def pages(self):
        return [HOME] + [n for n, a in self.apps.items() if a.on()]

    @staticmethod
    def beat():
        """转圈、闪烁用的时钟，秒。"""
        return time.monotonic()

    def presets(self):
        see = bool(self.devices["cameras"]) or self.vision["status"] == "running"
        return [tr("看到了什么？"), tr("有几个人？"), tr("系统健康吗？")] if see else [tr("系统健康吗？"), tr("接了哪些外设？"), tr("板子放平了吗？")]

    def touchable(self):
        return bool(self.fb and self.touch and self.touch.present and self.cal)

    def show_message(self, text):
        self.toast = (text, time.monotonic() + 10)
        self.chat = {**self.chat, "q": "", "a": text, "look": None}
        self.apps["AI"].scroll.pos = 0
        self.poke()

    def notice(self, text):
        """灵动岛上的短提示，不打断当前页面。"""
        self.toast = (text, time.monotonic() + 5)
        self.events.put(("wake", 0, 0, 0))

    def set_chat(self, **kw):
        self.chat = {**self.chat, **kw}
        self.apps["AI"].scroll.pos = 0
        self.poke()

    def stream(self, text):
        """回答写到哪显示到哪，始终露出最新的一行。"""
        self.chat = {**self.chat, "a": text}
        self.apps["AI"].follow = True
        self.events.put(("body", 0, 0, 0))

    def goto(self, page):
        page = ALIAS.get(page, lang.source(page))          # 中文名、英文名都认
        if page not in [APPS, *self.pages()]:
            raise ValueError(tr("页面只有：{}", tr("、").join(map(tr, [HOME, APPS, *self.pages()[1:]]))))
        self.events.put(("page", page, 0, 0))

    def poke(self):
        self.events.put(("redraw", 0, 0, 0))

    def open(self, modal):
        self.modals.append(modal)
        self.poke()

    def modal(self):
        self.modals = [m for m in self.modals if not m.done.is_set() and time.monotonic() < m.deadline]
        return self.modals[0] if self.modals else None

    # ---- 触摸方向 ----
    @staticmethod
    def _load_cal():
        try:
            with open(config.STATE + "/touch.json") as f:
                c = json.load(f)
            turned = bool(c["flip"]) != config.FLIP      # 校准之后画面转过 180 度：两个轴都反过来
            return bool(c["x"]) != turned, bool(c["y"]) != turned
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def rotate(self, flip):
        """画面转到 flip 指定的方向，不用重启，也不用重新校准触摸。"""
        tmp = config.STATE + "/screen.json.tmp"
        with open(tmp, "w") as f:
            json.dump({"flip": flip}, f)
        os.replace(tmp, config.STATE + "/screen.json")
        self.events.put(("rotate", flip, 0, 0))

    def _rotate(self, flip):
        if flip == config.FLIP:
            return
        config.FLIP = flip
        if self.cal:
            self.cal = not self.cal[0], not self.cal[1]
        self._cal_first = self.press = self.drag = None
        for m in self.modals:              # 按钮换了位置，重新给人看清楚的时间
            m.shown = None
        self.fresh = True

    def speak(self, to):
        """换界面语言，不用重启。画好存着的图上都有字，要全部重画。"""
        lang.choose(to)
        self.events.put(("lang", 0, 0, 0))

    def _speak(self):
        self.__dict__.pop("_shelves", None)
        self.shots.clear()
        for a in self.apps.values():
            a._kept = None
        self.sheets = self.lifted = self.ready = None
        self.fresh = True

    def reset_touch(self):
        self.cal = self._cal_first = None
        self.poke()

    def _on_touch(self, kind, px, py, t):
        if self.cal:
            self.events.put((kind, *touch_map(px, py, self.cal), t))
        elif kind == "up":
            self.events.put(("cal", px, py, t))

    def _calibrate(self, px, py):
        """两个点得出同一个方向才算数；方向认错的话，批准和拒绝可能会点反。"""
        got = touch_match(px, py, self.DOTS[1 if self._cal_first else 0])
        self._cal_bad = not got or bool(self._cal_first and got != self._cal_first)
        if self._cal_bad:
            self._cal_first = None
        elif not self._cal_first:
            self._cal_first = got
        else:
            tmp = config.STATE + "/touch.json.tmp"
            with open(tmp, "w") as f:
                json.dump({"x": got[0], "y": got[1], "flip": config.FLIP}, f)
            os.replace(tmp, config.STATE + "/touch.json")
            self.cal, self._cal_first = got, None

    def _cal_page(self, img):
        x, y = self.DOTS[1 if self._cal_first else 0]
        disc(img, x, y, 18, BLUE, 0.3)
        disc(img, x, y, 7, BLUE)
        center(img, tr("触摸校准"), 160, 24, kind="b")
        center(img, tr("点一下圆点的中心，第 {} 个，共 2 个", 2 if self._cal_first else 1), 190, 15, DIM)
        if self._cal_bad:
            center(img, tr("没有认出来，从第一个点重新开始"), 222, 14, AMBER)

    # ---- 主循环 ----
    def run(self):
        while self.fb is None:
            try:
                self.fb = Drm()
            except (OSError, ValueError, AttributeError) as e:
                self.fb_error = str(e)
                time.sleep(5)
        log.info(tr("屏幕已就绪"))
        self.touch = Touch(self._on_touch)
        self.touch.start()
        threading.Thread(target=self._warm, daemon=True).start()
        while True:
            try:
                self.step()
            except Exception:              # 一个面板画错不能让整块屏停住
                log.exception(tr("绘制出错"))
                self.fly = self.slide = self.drag = None
                time.sleep(0.5)

    def _warm(self):
        """图标和玻璃算一次要几十毫秒，开机后先在后台算好，第一次点开就不用等。"""
        for name in (*self.apps, "目标检测", "分割", "姿态估计", "图像分类", "深度", "文字", "一切皆可分"):
            face(name)
        for name in self.pages()[1:]:
            bubble(name, self.view.SMALL), round_face(name)
        for desk, skip in ((0, None), (1, None), *((0, k) for k in self._widgets())):
            self._shelf(desk, skip)

    def step(self):
        """画一样最该更新的东西，然后等输入或下一次该画的时间。"""
        wait = self._draw()
        try:
            self._event(*self.events.get(timeout=max(0.001, wait)))
            while True:
                self._event(*self.events.get_nowait())
        except queue.Empty:
            pass

    def _draw(self):
        now = time.monotonic()
        if self.touch and self.touch.present and not self.cal:
            return self._still("cal", self._cal_page, 1.0, now)
        if m := self.modal():
            if m.shown is None:
                self.fly = self.slide = self.sheets = self.drag = self.press = None
                self.trail = []
                m.back = self.img.filter(ImageFilter.GaussianBlur(9)).point(lambda v: v * 2 // 5)
                self.fresh = True
            wait = self._still("modal", lambda img: self._modal(img, m), 0.5, now)
            m.shown = m.shown or time.monotonic()          # 画到屏上了才开始计时
            return wait
        if self.fly:
            return self._fly(now)
        if self.slide:
            return self._slide(now)
        if self.page not in self.pages():  # 例如拔掉了语音要用的麦克风
            self.page, self.fresh = HOME, True
        if self.fresh:
            self.fresh, self.last = False, {}
            self.img = self.render(self.page)
            self.last = {k: now for k, *_ in self._regions()}
            self._send((0, 0, W, H))
            return 0
        if self._island(now):
            return 0.01
        return self._region(now)

    def _still(self, key, fn, period, now):
        """整页画一样东西：触摸校准、弹窗。"""
        if self.fresh or now - self.last.get(key, -1e9) >= period:
            self.fresh, self.last[key] = False, now
            self.img = Image.new("RGB", (W, H), BG)
            fn(self.img)
            self.fb.push(self.img, (0, 0, W, H))
        return 0.1

    def _regions(self):
        return self._home_regions() if self.page == HOME else self.apps[self.page].regions()

    def _region(self, now):
        regs = self._regions()
        due = [(now - self.last.get(r[0], -1e9)) / r[2] for r in regs]
        i = max(range(len(regs)), key=lambda j: due[j])
        if due[i] < 1:
            return min(0.05, min((1 - d) * r[2] for d, r in zip(due, regs)))
        key, box, _, fn = regs[i]
        self.last[key] = now
        img = self.img.copy()              # 画好了再换上，别的线程截屏时不会截到一半
        img.paste(self._base().crop(box), box)
        fn(img)
        self.img = img
        self._send(box)
        return 0

    def _base(self):
        return self._shelf(self.desk) if self.page == HOME else self.apps[self.page].base()

    def _send(self, box):
        """送到屏上。灵动岛浮在所有东西上面，这时才叠上去，不弄脏页面本身。"""
        img, now = self.img, time.monotonic()
        if self.toast and self.island.at(now) > 0.02 and box[1] < ISLAND[3] and box[0] < ISLAND[2] and box[2] > ISLAND[0]:
            img = img.copy()
            self._draw_island(img, now)
        self.fb.push(img, box)

    def render(self, page):
        """画好一整页，返回图片。"""
        if page == HOME:
            img, regs = self._shelf(self.desk).copy(), self._home_regions()
        else:
            img, regs = self.apps[page].base().copy(), self.apps[page].regions()
        for _, _, _, fn in regs:
            fn(img)
        return img

    def settle(self):
        """让动画立刻结束（测试和截图用）。"""
        if self.slide:
            self.desk = round(-self.slide.to / W)
        self.fly = self.slide = self.sheets = self.drag = None
        self.img = self.render(self.page)
        return self.img

    # ---- 灵动岛 ----
    def _island(self, now):
        """提示出现、停留、收回；在动的时候返回 True。"""
        s = self.island
        if not self.toast:
            return False
        if now < self.toast[1] and s.to == 0:
            s.go(1.0, now)
        elif now >= self.toast[1] and s.to == 1:
            s.go(0.0, now)
        moving = not s.calm(now, 0.01)
        if moving or self.last.get("island") != self.toast[0]:
            self.last["island"] = self.toast[0]
            self._send(ISLAND)
        if not moving and s.to == 0:
            self.toast = None
            self._send(ISLAND)
        return moving

    def _draw_island(self, img, now):
        s = max(0.0, self.island.at(now))
        text = fit(self.toast[0].replace("\n", " "), font(14, "b"), 330)
        full = font(14, "b").getlength(text) + 36
        w, h = 60 + (full - 60) * s, 12 + 20 * min(1.1, s)
        card(img, (W / 2 - w / 2, 5, W / 2 + w / 2, 5 + h), 99, BG)
        if s > 0.7:
            center(img, text, 26, 14, kind="b", alpha=min(1.0, (s - 0.7) / 0.25))

    # ---- 应用窗口 ----
    def _place(self, name):
        """应用的图标在主页上的位置；不在当前这一屏就翻过去。"""
        if self.desk == 0:
            for h in self._dock_icons():
                if h.app == name:
                    return h.box
        self.desk = 1
        return next(h.box for h in self.view.hots() if h.app == name)

    def _under(self, box, home):
        """窗口飞起来以后底下露出来的画面：主页 home 上，图标或组件原来的位置空着。"""
        if self.desk:
            return self.view.under(self._shelf(1).copy(), box)
        img, bare = home.copy(), self._bare()
        skip = next((k for k, b in self._widgets().items() if b == box), None)
        if skip:                           # 组件的玻璃外面还有一圈影子，一起去掉
            bare, box = self._shelf(0, skip), (max(0, box[0] - 8), max(0, box[1] - 8), min(W, box[2] + 8), box[3] + 8)
        box = tuple(round(v) for v in box)
        img.paste(bare.crop(box), box)
        return img

    def _look(self, box, home):
        """box 那个图标或组件放大时的样子：(图, 圆角)。"""
        hot = next((h for h in self._home_hots() if h.box == box), None)
        if hot and self.desk and (look := self.view.look(hot)):
            return look
        if hot and box[2] - box[0] < 62:
            return face(hot.app), (box[2] - box[0]) * 0.235
        return home.crop(tuple(round(v) for v in box)), 22

    def _open(self, name, box=None, pic=None):
        """从 box 放大成应用。pic 是从别的应用里打开时，那个小图标的样子。"""
        old = self.page
        if name == old:
            return
        home = old == HOME
        if self.ready and self.ready[:2] == (name, box):   # 按下去的时候已经准备好了
            _, _, under, look = self.ready
        elif home:
            box = box or self._place(name)
            under, look = self._under(box, self.img), self._look(box, self.img)
        else:
            box, look = box or (W // 2 - 23, H // 2 - 23, W // 2 + 23, H // 2 + 23), (pic or face(name), 11)
            under = self.img.copy()
        self.ready = None
        if home:
            self.origin[name] = self.desk, next((h.name for h in self._home_hots() if h.box == box), None)
        else:
            self.origin.pop(name, None)
        self._switch(name)
        # 和 iOS 一样，动画里先用上次离开时的样子，落定后再换成现在的
        self.fly = Fly(box, look[0], self.shots.get(name) or self.render(name), under, False, look[1])
        self.fly.go(True, time.monotonic())                # 画面都备好了才开始计时，不然第一帧就跳一大截

    def _close(self, speed=(None, None, None)):
        """回主页：窗口缩回打开它的那个图标或组件。"""
        name = self.page
        if name == HOME:
            return
        if not self.fly:
            self.fly = self.lifted[1] if self.lifted and self.lifted[0] == name else self._lift(name)
        self.lifted = None
        self._switch(HOME)
        self.fly.go(False, time.monotonic(), speed)

    def _lift(self, name):
        self.shots[name] = self.img.copy()
        self.desk, was = self.origin.get(name, (self.desk, None))
        box = next((h.box for h in self._home_hots() if h.name == was), None) or self._place(name)     # 那个图标可能挪了地方，或者没有了
        home = self.render(HOME)
        look = self._look(box, home)
        return Fly(box, look[0], self.shots[name], self._under(box, home), True, look[1])

    def _switch(self, page):
        """换当前页面。动画还没播完就已经算换了，该加载的先加载。"""
        old, self.page = self.page, page
        if old != page:
            if old != HOME:
                self.apps[old].leave(page)
            if page != HOME:
                self.apps[page].enter(old)

    def _fly(self, now):
        f = self.fly
        self.img, box = f.frame(now)
        self._send(box)
        if self.drag == "lift":
            return 0.05                    # 等手指动
        if all(q.calm(now, e) for q, e in ((f.s, 0.012), (f.x, 1.5), (f.y, 1.5))) or f.s.to == 1 and f.s.at(now) > 0.97:
            self.fly, self.fresh = None, True
        return 0

    # ---- 主页左右翻 ----
    def _slide(self, now):
        """两屏的东西跟着手指走，壁纸不动。"""
        if self.sheets is None:
            bare, keep, self.sheets = self._bare(False), self.desk, []
            for self.desk in (0, 1):
                sheet = self.img if self.desk == keep and self.page == HOME else self.render(HOME)
                diff = ImageChops.difference(sheet, bare).convert("L").point(lambda v: 255 if v > 3 else 0)
                self.sheets.append((sheet, diff))
            self.desk = keep
        x, img = round(self.slide.at(now)), self._bare(False).copy()
        for i, (sheet, diff) in enumerate(self.sheets):
            if abs(x + i * W) < W:
                img.paste(sheet, (x + i * W, 0), diff)
        self.img = img
        self._send((0, 0, W, H))
        if self.drag == "slide":
            return 0.05
        if self.slide.calm(now, 1.0):
            self.desk, self.slide, self.sheets, self.fresh = round(-self.slide.to / W), None, None, True
        return 0

    # ---- 输入 ----
    def _event(self, kind, x, y, t):
        if kind == "redraw":
            self.fresh = True
        elif kind == "page":
            if self.fly:
                self.fly, self.fresh = None, True
                self.img = self.render(self.page)
            if x not in (HOME, APPS):
                self._open(x)
            elif self.page != HOME:
                self.origin[self.page] = int(x == APPS), None
                self._close()
            elif self.desk != (x == APPS) and not self.slide:
                self.slide = Spring(-self.desk * W, 0.42, 0.99)
                self.slide.go(-W if x == APPS else 0, time.monotonic())
        elif kind == "body":
            self.last.pop("text", None)
        elif kind == "rotate":
            self._rotate(x)
        elif kind == "lang":
            self._speak()
        elif kind == "cal":
            if not self.cal:
                self._calibrate(x, y)
                self.fresh = True
        elif kind in ("down", "move", "up"):
            if m := self.modal():
                self._modal_touch(m, kind, x, y, t)
            else:
                getattr(self, "_" + kind)(x, y, t)

    def _speed(self):
        """松手前 0.1 秒的平均速度，像素每秒。"""
        t1, x1, y1 = self.trail[-1]
        t0, x0, y0 = next(p for p in self.trail if p[0] >= t1 - 0.1)
        dt = t1 - t0
        return ((x1 - x0) / dt, (y1 - y0) / dt) if dt > 0.01 else (0.0, 0.0)

    def hots(self):
        return self._home_hots() if self.page == HOME else self.apps[self.page].nav() + self.apps[self.page].hots()

    def _down(self, x, y, t):
        self.trail, self.drag, self.press, self.ready, self.lifted = [(t, x, y)], None, None, None, None
        if self.fly:                       # 动画还没完又点了：放大途中可以从底边抓住往回拖，其余直接落定
            if self.fly.s.to == 1 and y >= H - 40:
                self.drag = "edge"
                return
            self.fly, self.fresh = None, True
            self.img = self.render(self.page)
        if self.slide:
            self.drag = "slide"
            self._grab = self.slide.at(time.monotonic())
            return
        app = self.apps.get(self.page)
        if app and y >= H - 28:
            self.drag = "edge"             # 也许是上滑回主页，也许只是点底边的按钮
        hot = next((h for h in self.hots() if inside(h.box, x, y)), None)
        if app and app.view and inside(app.view, x, y):
            app.scroll.down()
        if hot:
            self.press = hot
            box = tuple(round(v) for v in hot.box)
            if self.page == HOME and self.desk and hot.name != "怎么连":
                up = self.img.copy()
                self.fb.push(up, self.view.pressed(up, hot))
            elif (box[2] - box[0]) * (box[3] - box[1]) < 30000:                  # 按下变暗
                dim = self.img.copy()
                dim.paste(dim.crop(box).point(lambda v: v * 3 // 5), box, window_mask(box[2] - box[0], box[3] - box[1], 11))
                self.fb.push(dim, box)
            if hot.name == "返回":          # 趁手指还没抬起，备好动画要用的画面
                self.lifted = self.page, self._lift(self.page)
            if hot.app and self.page == HOME:
                self.ready = hot.app, hot.box, self._under(hot.box, self.img), self._look(hot.box, self.img)
                if hot.app not in self.shots:
                    self.shots[hot.app] = self.render(hot.app)

    def _unpress(self):
        if self.press:
            box, self.press = tuple(round(v) for v in self.press.box), None
            g = 20 if self.page == HOME and self.desk else 0                 # 主视图的图标按下时会浮大一圈
            self._send((max(0, box[0] - g), max(0, box[1] - g), min(W, box[2] + g), min(H, box[3] + g)))

    def _move(self, x, y, t):
        if not self.trail:
            return
        self.trail = self.trail[-12:] + [(t, x, y)] if len(self.trail) > 12 else self.trail + [(t, x, y)]
        x0, y0 = getattr(self, "_from", (0, 0)) if self.drag in ("lift", "slide", "scroll") else self.trail[0][1:]
        dx, dy = x - x0, y - y0
        app = self.apps.get(self.page)
        if self.drag == "edge" and dy < -8:
            self._unpress()
            self.drag, self._from = "lift", (x0, y0)
            self.fly = self.fly or self._lift(self.page)
        if self.drag == "lift":            # 窗口跟着手指缩小、移动
            s = max(0.30, 1 - max(0, -dy) / (H * 1.15))
            h = 46 + (H - 46) * s
            self.fly.s.put(s)
            self.fly.x.put(W / 2 + dx * 0.7)
            self.fly.y.put(min(H / 2, H + min(0, dy) * 0.85 - h / 2))
        elif self.drag == "slide":
            p = self._grab + dx
            self.slide.put(p * 0.4 if p > 0 else -W + (p + W) * 0.4 if p < -W else p)
        elif self.drag == "scroll":
            app.scroll.drag(dy)
        elif self.drag in (None, "edge"):
            if self.page == HOME and abs(dx) > 10 and abs(dx) > abs(dy):
                self._unpress()
                self.drag, self._from, self._grab = "slide", (x, y), -self.desk * W
                self.slide = Spring(self._grab, 0.42, 0.99)
            elif app and app.view and app.scroll.held is not None and abs(dy) > 8 and abs(dy) > abs(dx):
                self._unpress()
                self.drag, self._from = "scroll", (x, y)
            elif app and abs(dx) > 24 and abs(dx) > abs(dy) * 1.5 and app.swipe(dx, x0, y0):
                self._unpress()
                self.trail = []

    def _up(self, x, y, t):
        if not self.trail:
            return
        self.trail.append((t, x, y))
        (vx, vy), now, drag, hot = self._speed(), time.monotonic(), self.drag, self.press
        t0, x0, y0 = self.trail[0]
        self.drag = None
        app = self.apps.get(self.page)
        if app and app.scroll.held is not None:
            app.scroll.up(vy if drag == "scroll" else 0.0, now)
        if drag == "lift":
            if vy < -250 or vy < 250 and self.fly.s.at(now) < 0.8:
                self._close((vy / (H * 1.15), vx * 0.7, vy * 0.85))
            else:
                self.fly.go(True, now)
        elif drag == "slide":
            p = self.slide.at(now) + vx * 0.18             # 按惯性会停在哪边就翻到哪边
            self.slide.go(-W if p < -W / 2 else 0, now, vx)
        elif abs(x - x0) < 14 and abs(y - y0) < 14 and t - t0 < 1.0:
            self._unpress()
            if app and y >= H - 13 and not (hot and hot.box[3] > H - 8):
                self._close()
            elif hot and inside(hot.box, x, y, 6):
                hot.act()
        else:
            self._unpress()

    def _modal_touch(self, m, kind, x, y, t):
        if kind == "down":
            self.press = (x, y, t)
        elif kind == "up" and self.press:
            press, self.press = self.press, None
            if not isinstance(press, tuple) or isinstance(press, Hot):
                return                     # 手指是在弹窗出现之前按下的
            px, py, pt = press
            # 按下必须发生在弹窗显示一会儿之后，且按下和抬起在同一个按钮内
            if m.shown is None or pt - m.shown < self.MIN_LOOK:
                return
            for x0, y0, x1, y1, opt in m.buttons():
                if x0 <= x <= x1 and y0 <= y <= y1 and x0 <= px <= x1 and y0 <= py <= y1:
                    m.result = opt[1]
                    m.done.set()
                    self.fresh = True

    # ---- 主页的样子 ----
    def _bare(self, dock=True):
        """壁纸；第一屏的还带着程序坞的玻璃。"""
        if not hasattr(self, "_wall"):
            self._wall = wallpaper(), wallpaper()
            glass(self._wall[1], DOCK, 24)
        return self._wall[dock]

    def _widgets(self):
        """第一屏各个小组件的位置。没有 IMU 时少一个，其余的放宽。"""
        w = {"live": (262, 14, 468, 116), "rings": (12, 126, 238, 236), "tilt": (248, 126, 354, 236), "ai": (364, 126, 468, 236)}
        if not self.imu.source:
            del w["tilt"]
            w["rings"] = (12, 126, 354, 236)
        return w

    def _dock_names(self):
        return [n for n in ("相机", "AI", "Model Zoo", "姿态", "系统", "数据", "设置") if n in self.pages()][:5]

    def _dock_icons(self):
        n = self._dock_names()
        x0 = W / 2 - (len(n) - 1) * 30
        return [Hot((x0 + i * 60 - 23, 257, x0 + i * 60 + 23, 303), a, lambda a=a, i=i: self._open(a, (x0 + i * 60 - 23, 257, x0 + i * 60 + 23, 303)), a)
                for i, a in enumerate(n)]

    def _shelf(self, desk, skip=None):
        """主页里不随时间变的部分。skip 是正飞在空中、不该画的那个组件。"""
        key = desk, skip, tuple(self.pages()), bool(self.imu.source)
        cache = self.__dict__.setdefault("_shelves", {})
        if key not in cache:
            if len(cache) > 24:
                cache.clear()
            img = self._bare(not desk).copy()
            if desk:
                self.view.shelf(img)
            else:
                for k, b in self._widgets().items():
                    if k != skip:
                        glass(img, b)
                for h in self._dock_icons():
                    stamp(img, h.app, (h.box[0] + h.box[2]) / 2, 280, 46)
                for i in (0, 1):
                    disc(img, W / 2 - 6 + i * 12, 242, 2.5, TEXT, 0.35 if i else 1.0)
            cache[key] = img
        return cache[key]

    def _home_hots(self):
        if self.desk:
            return self.view.hots()
        w = self._widgets()
        go = {"live": self._live()["app"], "rings": "系统", "tilt": "姿态", "ai": "AI"}
        return self._dock_icons() + [Hot(b, k, lambda k=k, b=b: self._open(go[k], b), go[k]) for k, b in w.items() if go[k] in self.pages()]

    def _home_regions(self):
        if self.desk:
            return self.view.regions()
        w = self._widgets()
        busy = self.chat["busy"] or self.llm["status"] == "loading" or self.voice["status"] not in ("stopped", "error")
        r = [("clock", (8, 8, 256, 122), 1.0, self._clock), ("live", w["live"], 0.5, self._live_card),
             ("rings", w["rings"], 1.5, self._rings), ("ai", w["ai"], 0.12 if busy else 1.0, self._ai_widget)]
        return r + ([("tilt", w["tilt"], 0.2, self._tilt)] if "tilt" in w else [])

    def _clock(self, img):
        put(img, (20, 34), today(), 15, kind="b", alpha=0.85)
        x = put(img, (16, 108), time.strftime("%H"), 88, kind="n")
        for y in (62, 94):                 # 冒号自己画：字体里的偏低，iOS 的是居中的
            disc(img, x + 11, y, 6, TEXT)
        put(img, (x + 21, 108), time.strftime("%M"), 88, kind="n")

    def sample(self):
        """系统负载，最多每秒看一次；网络地址每 10 秒看一次。"""
        s, now = self.stats, time.monotonic()
        if now - self._slow[0] >= 0.9:
            cores, b = self.meter.sample(), system.bpu()
            s["cores"], s["mem"], s["temp"] = cores, system.memory(), system.temps()
            s["cpu"] = (s["cpu"] + [sum(cores) / max(1, len(cores))])[-120:]
            s["bpu"] = (s["bpu"] + [sum(b) / len(b)])[-120:] if b else s["bpu"]
            if now - self._slow[1] > 10:
                s["ip"], self._slow = system.addresses(), (now, now)
            self._slow = now, self._slow[1]
        return s

    def _rings(self, img):
        s, (x0, _, x1, _) = self.sample(), self._widgets()["rings"]
        mem = 100 * s["mem"].get("used_mb", 0) / max(1, s["mem"].get("total_mb", 1))
        hot = max(s["temp"].values(), default=None)
        for i, (name, v, text, hi) in enumerate((("CPU", s["cpu"][-1], f"{s['cpu'][-1]:.0f}%", 85),
                                                 ("BPU", s["bpu"][-1] if s["bpu"] else 0, f"{s['bpu'][-1]:.0f}%" if s["bpu"] else "–", 101),
                                                 (tr("内存"), mem, f"{mem:.0f}%", 85), (tr("温度"), hot or 0, f"{hot:.0f}°" if hot else "–", 80))):
            w = (x1 - x0 - 12) / 4
            x = x0 + 6 + w * (i + 0.5)
            ring(img, x, 166, 19, 5, v / 100, RED if v > hi + 8 else YELLOW if v > hi else GREEN)
            center(img, name, 170, 11, kind="b", x=x)
            center(img, text, 216, 16, kind="n", x=x)

    def _tilt(self, img):
        """水平仪：立着看地平线，平放看气泡。大字是左右倾斜，小字是前后。"""
        x0, y0, x1, _ = self._widgets()["tilt"]
        cx, cy, fault, (stand, side, lean) = (x0 + x1) // 2, y0 + 44, self.imu.fault(), self.imu.level()
        disc(img, cx, cy, 31, BLUE)
        if not stand:                      # 气泡偏向高的一侧
            ring(img, cx, cy, 11, 1.6, 0, TEXT, 0.6)
            disc(img, cx + sin(radians(side)) * 42, cy - sin(radians(lean)) * 42, 9, TEXT)
        elif not fault:
            px, a = horizon(62, sin(radians(side)), cos(radians(side)), sin(radians(lean)) * 40)
            img.paste(px, (cx - 31, cy - 31), a)
            card(img, (cx - 11, cy - 2, cx + 11, cy + 1), 1, YELLOW)
        ring(img, cx, cy, 33, 2, 0, TEXT, 0.35)
        if fault:
            center(img, tr("没有数据"), y0 + 98, 13, AMBER, "b", cx)
            return
        big, small = f"{abs(side):.1f}°", f"{(tr('后仰') if lean >= 0 else tr('前倾')) if stand else tr('前后')} {abs(lean):.0f}°"
        w, w2 = font(17, "n").getlength(big), font(11).getlength(small)
        put(img, (cx - (w + 6 + w2) / 2, y0 + 97), big, 17, kind="n")
        put(img, (cx - (w + 6 + w2) / 2 + w + 6, y0 + 96), small, 11, DIM)

    def ai_state(self):
        """AI 现在的样子：(名字, 状态, 进度或 None)。"""
        v, m = self.voice["status"], self.llm
        if v not in ("stopped", "error"):
            return "EdgeIn-Omni", {"loading": tr("加载中"), "hearing": tr("在听"), "thinking": tr("思考中"), "speaking": tr("在说")}.get(v, tr("请说话")), self.voice.get("progress")
        name = (m.get("name") if m["status"] != "stopped" else None) or (self.brain or {}).get("name", tr("没有模型"))
        if m["status"] == "loading":
            return name, tr("加载 {:.0f}%", 100 * m.get('progress', 0)), m.get("progress", 0)
        return name, tr("思考中") if self.chat["busy"] else tr("就绪") if m["status"] == "ready" or name == "Claude" else tr("点按使用"), None

    def _ai_widget(self, img):
        x0, y0, x1, _ = self._widgets()["ai"]
        (name, state, p), cx = self.ai_state(), (x0 + x1) / 2
        px, a = orb(52, time.monotonic(), 1.0)
        img.paste(picture(px), (round(cx - 26), y0 + 12), Image.fromarray((a * 255).astype("uint8")))
        if p is not None:
            ring(img, cx, y0 + 38, 29, 4, p, BLUE)
        center(img, fit(name.split("-")[0], font(13, "b"), x1 - x0 - 14), y0 + 86, 13, kind="b", x=cx)
        center(img, state, y0 + 101, 11, x=cx, alpha=0.65)

    def _live(self):
        """实时活动：现在最值得看的一件事。"""
        v, z, m = self.vision, self.zoo, self.llm
        if m["status"] == "loading":
            left = m.get("left")
            return {"app": "AI", "icon": "AI", "title": tr("正在加载模型"), "sub": m.get("name", ""), "bar": m.get("progress", 0),
                    "text": f"{100 * m.get('progress', 0):.0f}%" + (tr("，还要约 {:.0f} 秒", left) if left else "")}
        if z["status"] == "downloading":
            return {"app": "Model Zoo", "icon": "Model Zoo", "title": tr("正在下载"), "sub": z["name"], "bar": z["progress"], "text": f"{100 * z['progress']:.0f}%"}
        if self.chat["busy"]:
            return {"app": "AI", "icon": "AI", "title": self.chat["note"] or tr("正在回答"), "sub": self.chat["q"], "body": self.chat["a"]}
        if v["status"] in ("running", "loading") and v.get("task") != "camera":
            sub = tr("{:.0f} 帧/秒，每帧 {:.0f} 毫秒", v['fps'], v['ms']) if v["status"] == "running" else tr("正在启动…")
            return {"app": "相机", "icon": "相机", "title": self.task_name(), "sub": sub, "count": self.found() if v["status"] == "running" else []}
        for a in self.agents.list() if self.agents else []:
            if a["state"] in ("waiting", "working") or a["state"] in ("done", "error") and a["seconds"] < 120:
                return {"app": "Agent", "icon": "Agent", "title": a["name"], "sub": {"waiting": tr("在等你"), "working": tr("在忙"), "done": tr("做完了"), "error": tr("出错了")}[a["state"]], "body": a["text"] or "…"}
        ip = next((a for k, a in self.stats["ip"].items() if k.startswith(("wlan", "eth"))), None)
        return {"app": "系统", "icon": "系统", "title": "RDK X5", "sub": tr("一切正常") if ip else tr("没有联网"), "body": ip or tr("运行中")}

    def task_name(self, task=None):
        task = task or self.vision.get("task")
        return tr("画面") if task == "camera" else next((t["name"] for t in self.tasks if t["task"] == task), task or "")

    def found(self):
        """看到了什么：[(名字, 个数)]，多的在前；分类算法给的是 [(名字, 百分比)]。"""
        from .apps import named
        f, n = self.vision.get("found", []), {}
        if f and f[0]["box"] is None:
            return [(named(x["label"]), f"{100 * x['score']:.0f}%") for x in f[:4]]
        for x in f:
            n[named(x["label"])] = n.get(named(x["label"]), 0) + 1
        return sorted(n.items(), key=lambda c: -c[1])

    def _live_card(self, img):
        x0, y0, x1, y1 = self._widgets()["live"]
        a = self._live()
        stamp(img, a["icon"], x0 + 27, y0 + 27, 30)
        put(img, (x0 + 49, y0 + 25), fit(a["title"], font(14, "b"), 145), 14, kind="b")
        put(img, (x0 + 49, y0 + 40), fit(a["sub"], font(11), 145), 11, alpha=0.65)
        if "bar" in a:
            put(img, (x0 + 14, y0 + 70), a["text"], 14, kind="b")
            bar(img, (x0 + 14, y0 + 80, x1 - 14, y0 + 86), a["bar"])
        elif "count" in a:
            x = x0 + 14
            for name, n in a["count"]:
                w = font(28, "n").getlength(str(n)) + font(13).getlength(name) + 4
                if x + w > x1 - 8:
                    break
                x = put(img, (put(img, (x, y0 + 82), str(n), 28, kind="n") + 4, y0 + 82), name, 13, alpha=0.75) + 14
            if not a["count"]:
                put(img, (x, y0 + 78), tr("还没有看到东西"), 14, alpha=0.65)
        else:
            lines = wrap(a["body"].replace("\n", " "), font(20 if a["app"] == "系统" else 14, "b"), x1 - x0 - 28)
            for i, s in enumerate(lines[-2:]):
                put(img, (x0 + 14, y0 + (76 if len(lines) == 1 else 66) + i * 20), s, 20 if a["app"] == "系统" else 14, kind="b")

    def live_frame(self):
        """相机或算法输出的最新一帧，没有新的就还是上一帧。"""
        v = self.vision
        if v["status"] == "running" and self._frame[0] != v["seq"]:
            try:
                with open(config.LIVE + "/vision.rgb", "rb") as f:
                    self._frame = (v["seq"], Image.frombytes("RGB", (v["w"], v["h"]), f.read()))
            except (OSError, ValueError):
                pass                       # 正好赶上换帧，下一次再画
        return self._frame[1]

    # ---- 批准 / 选择 ----
    def _modal(self, img, m):
        if m.back:
            img.paste(m.back)
        card(img, (10, 8, W - 10, H - 8), 26, CARD)
        put(img, (24, 36), m.title, 18, AMBER if m.warn else TEXT, "b")
        put(img, (W - 24, 35), tr("{:.0f} 秒", max(0, m.deadline - time.monotonic())), 14, DIM, anchor="rs")
        if m.warn:
            for i, line in enumerate(wrap(tr("理由：") + (m.note or tr("（没有给出）")), font(13), W - 48)[:2]):
                put(img, (24, 57 + i * 17), line, 13, DIM)
            lines = command_lines(m.text)
            card(img, (20, 84, W - 20, 92 + min(len(lines), m.LINES) * 20), 12, BG)
            for i, line in enumerate(lines[:m.LINES]):
                put(img, (30, 102 + i * 20), line, 14, kind="m")
            tip = tr("不点就是拒绝；也可以在终端运行 aios approve")
            if len(m.options) == 1:
                tip = tr("内容太长显示不全，请在终端运行 aios approve 查看并决定")
            put(img, (24, 249), tip, 12, DIM if len(m.options) > 1 else AMBER)
        else:
            for i, line in enumerate(wrap(m.text, font(16), W - 48)[:7]):
                put(img, (24, 66 + i * 26), line, 16)
        for x0, y0, x1, y1, (name, _, col) in m.buttons():
            card(img, (x0, y0, x1, y1), 99, col)
            center(img, fit(name, font(16, "b"), x1 - x0 - 16), (y0 + y1) / 2 + 6, 16, kind="b", x=(x0 + x1) / 2)
