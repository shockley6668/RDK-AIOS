"""屏上的各个应用。每个应用给出不变的底图 base、要定时重画的区域 regions 和能点的地方 hots，其余由 ui.py 负责。"""
import shutil
import time
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from . import __version__, config, lang
from .agents import STATES
from .draw import (AMBER, AXIS, BG, BLUE, CARD, CARD2, DIM, EDGES, GREEN, H, LINE, RED, SERIES, TEXT, W, bar, bubble, card, curves, disc,
                   fit, font, glow, halo, nice, orb, picture, put, ring, scene, stamp, window_mask, wrap)
from .lang import tr
from .ui import Hot, Scroll, Spring, center

TOP, END = 44, 304                         # 导航栏下沿、内容下沿；再往下是底部横条
_EN = ("person bicycle car motorcycle airplane bus train truck boat|traffic light|fire hydrant|stop sign|parking meter|bench bird cat dog horse sheep cow "
       "elephant bear zebra giraffe backpack umbrella handbag tie suitcase frisbee skis snowboard|sports ball|kite|baseball bat|baseball glove|skateboard "
       "surfboard|tennis racket|bottle|wine glass|cup fork knife spoon bowl banana apple sandwich orange broccoli carrot|hot dog|pizza donut cake chair couch|"
       "potted plant|bed|dining table|toilet tv laptop mouse remote keyboard|cell phone|microwave oven toaster sink refrigerator book clock vase scissors|"
       "teddy bear|hair drier|toothbrush")
_ZH = ("人 自行车 汽车 摩托车 飞机 公交车 火车 卡车 船 红绿灯 消防栓 停车标志 停车计时器 长椅 鸟 猫 狗 马 羊 牛 大象 熊 斑马 长颈鹿 背包 雨伞 手提包 领带 行李箱 "
       "飞盘 滑雪板 单板 球 风筝 球棒 棒球手套 滑板 冲浪板 网球拍 瓶子 酒杯 杯子 叉子 刀 勺子 碗 香蕉 苹果 三明治 橙子 西兰花 胡萝卜 热狗 披萨 甜甜圈 蛋糕 椅子 沙发 "
       "盆栽 床 餐桌 马桶 电视 笔记本电脑 鼠标 遥控器 键盘 手机 微波炉 烤箱 烤面包机 水槽 冰箱 书 时钟 花瓶 剪刀 泰迪熊 吹风机 牙刷")
_SPACED = {"traffic light", "fire hydrant", "stop sign", "parking meter", "sports ball", "baseball bat", "baseball glove", "tennis racket", "wine glass",
           "hot dog", "potted plant", "dining table", "cell phone", "teddy bear", "hair drier"}
_NAMES = dict(zip([w for part in _EN.split("|") for w in ([part] if part in _SPACED else part.split())], _ZH.split()))


_NAMES.update({"tvmonitor": "电视", "sofa": "沙发", "pottedplant": "盆栽", "diningtable": "餐桌", "aeroplane": "飞机", "motorbike": "摩托车"})       # 有些模型用旧叫法


def named(label):
    """模型给的英文类别名，换成当前语言。"""
    return _NAMES.get(label, label) if lang.now() == "zh" else label


def pill(img, box, text, fill=CARD2, color=TEXT, size=14):
    card(img, box, 99, fill)
    center(img, fit(text, font(size, "b"), box[2] - box[0] - 12), (box[1] + box[3]) / 2 + size * 0.36, size, color, "b", (box[0] + box[2]) / 2)


def finder(img, box, frame, v, r=0):
    """取景框：画面缩放到 box 里，再把算法找到的东西框出来。"""
    x0, y0, x1, y1 = box
    k = min((x1 - x0) / frame.width, (y1 - y0) / frame.height)
    w, h = round(frame.width * k), round(frame.height * k)
    pic = frame.copy() if k == 1 else frame.resize((w, h), Image.BILINEAR)
    d = ImageDraw.Draw(pic)
    for f in v.get("found", []):
        if not f["box"] or f.get("turned"):                # 旋转框已经画在画面里
            continue
        a, b, c, e = f["box"][0] * w, f["box"][1] * h, f["box"][2] * w, f["box"][3] * h
        if c - a < 3 or e - b < 3:
            continue
        name = named(f["label"])
        col = SERIES[sum(map(ord, f["label"])) % len(SERIES)]
        d.rounded_rectangle((a, b, c, e), min(8, (c - a) / 3, (e - b) / 3), outline=col, width=2)
        tw, ty = font(12, "b").getlength(name) + 12, max(1, b - 9)
        d.rounded_rectangle((a + 5, ty, a + 5 + tw, ty + 17), 8, fill=col)
        d.text((a + 11, ty + 13), name, font=font(12, "b"), fill=BG if sum(col) > 380 else TEXT, anchor="ls")
    img.paste(pic, (x0 + (x1 - x0 - w) // 2, y0 + (y1 - y0 - h) // 2), window_mask(w, h, r) if r else None)


class App:
    name, view = "", None                  # view：能上下滚动的那一块

    def __init__(self, ui):
        self.ui, self.scroll, self._kept = ui, Scroll(), None

    def on(self):
        """现在有没有这个应用，例如没接 IMU 就没有姿态。"""
        return True

    def enter(self, old):
        pass

    def leave(self, new):
        pass

    def swipe(self, dx, x, y):
        """在 (x, y) 处左右划。处理了就返回 True。"""
        return False

    def state(self):
        """底图跟着什么变；没变就不重画。"""
        return None

    def base(self):
        key = self.state()
        if not self._kept or self._kept[0] != key:
            img = Image.new("RGB", (W, H), BG)
            self.frame(img)
            card(img, (W / 2 - 62, H - 9, W / 2 + 62, H - 5), 2, TEXT, 0.85)       # 底部横条：上滑回主页
            self._kept = key, img
        return self._kept[1]

    def frame(self, img):
        self.back(img)
        center(img, tr(self.name), 28, 17, kind="b")

    @staticmethod
    def back(img, fill=CARD2, alpha=1.0):
        disc(img, 26, 22, 15, fill, alpha)
        ImageDraw.Draw(img).line((29, 15, 22, 22, 29, 29), fill=TEXT, width=3, joint="curve")

    def nav(self):
        return [Hot((8, 4, 44, 40), "返回", self.ui._close)]

    def regions(self):
        return []

    def hots(self):
        return []

    def slider(self, img, shown, total):
        """右边的滚动条。"""
        x0, y0, x1, y1 = self.view
        if total > shown and (self.scroll.held is not None or self.scroll.v or self.scroll.back):
            k = shown / total
            a = y0 + 3 + (shown - 6) * max(0, self.scroll.pos) / total
            card(img, (x1 - 5, a, x1 - 2, min(y1 - 3, a + max(20, (shown - 6) * k))), 2, DIM)

    def rolling(self, period, fast=0.02):
        """滚动区的刷新周期：在动就尽快画。"""
        return fast if self.scroll.held is not None and self.ui.drag == "scroll" or self.scroll.v or self.scroll.back or not 0 <= self.scroll.pos <= self.scroll.limit else period

    def roll(self, img, sheet):
        """把长图 sheet 露出来的一段贴进滚动区。"""
        x0, y0, x1, y1 = self.view
        self.scroll.limit = max(0, sheet.height - (y1 - y0))
        self.scroll.step(time.monotonic())
        top = round(self.scroll.pos)
        a, b = max(0, top), min(sheet.height, top + y1 - y0)
        if b > a:
            img.paste(sheet.crop((0, a, sheet.width, b)), (x0, y0 + a - top))
        self.slider(img, y1 - y0, sheet.height)


# ---------------------------------------------------------------- 相机
class Camera(App):
    name = "相机"
    VIEW, STRIP = (0, 0, 360, 270), (0, 272, W, 304)

    def __init__(self, ui):
        super().__init__(ui)
        self.at, self.blur = Spring(0.0, 0.4, 0.95), None

    def modes(self):
        return ["camera"] + [t["task"] for t in self.ui.tasks if t["ready"]]

    def now(self):
        v = self.ui.vision
        m = self.modes()
        return m.index(v["task"]) if v["status"] in ("running", "loading") and v.get("task") in m else 0

    def enter(self, old):
        self.at.put(self._spots()[self.now()][0])
        if self.ui.vision["status"] in ("stopped", "error") and self.ui.devices["cameras"]:
            self.pick("camera")

    def leave(self, new):
        v = self.ui.vision                 # 只看画面时，人走了就关；算法继续跑，主页上看得到结果
        if v.get("task") == "camera" and v["status"] in ("running", "loading") and new != "AI":
            self.ui.vision = {"status": "stopped"}
            self.ui.on_do("vision.stop", {})

    def pick(self, task):
        u = self.ui
        if not u.devices["cameras"] or u.vision["status"] in ("running", "loading") and u.vision.get("task") == task:
            return
        self.blur = u.live_frame() and u.live_frame().filter(ImageFilter.GaussianBlur(12))     # 和 iOS 一样，换模式时画面先变模糊
        u.vision = {"status": "loading", "task": task}
        u.on_do("vision.start", {"task": task})

    def swipe(self, dx, x, y):
        m, i = self.modes(), self.now() + (1 if dx < 0 else -1)
        if 0 <= i < len(m):
            self.pick(m[i])
        return True

    def _spots(self):
        """模式条上每个名字的中心位置，选中的在正中间。"""
        x, out = 0.0, []
        for t in self.modes():
            w = font(14, "b").getlength(self.ui.task_name(t))
            out.append((x + w / 2, w))
            x += w + 26
        return out

    def frame(self, img):
        pass

    def regions(self):
        now, want = time.monotonic(), self._spots()[self.now()][0]
        if self.at.to != want:
            self.at.go(want, now)
        return [("view", self.VIEW, 0.03 if self.ui.vision["status"] == "running" else 0.4, self._view),
                ("side", (362, 0, W, 270), 0.4, self._side),
                ("strip", self.STRIP, 1.0 if self.at.calm(now, 1) else 0.03, self._strip)]

    def hots(self):
        out, at = [], self.at.to
        for (x, w), t in zip(self._spots(), self.modes()):
            x += W / 2 - at
            if -w / 2 < x < W + w / 2:
                out.append(Hot((x - w / 2 - 12, 268, x + w / 2 + 12, 308), self.ui.task_name(t), lambda t=t: self.pick(t)))
        return out + [Hot((392, 196, 448, 252), "快门", self._shutter)]

    def _shutter(self):
        ready = self.modes()
        self.pick("camera" if self.now() else ready[1] if len(ready) > 1 else "camera")

    def _view(self, img):
        u, v = self.ui, self.ui.vision
        x0, y0, x1, y1 = self.VIEW
        text = None
        if v["status"] == "running" and (im := u.live_frame()):
            finder(img, self.VIEW, im, v)
        else:
            if v["status"] == "loading" and self.blur:
                finder(img, self.VIEW, self.blur, {})
            text = {"loading": tr("正在启动{}", u.task_name()), "running": tr("正在取图")}.get(v["status"], tr("点右边的按钮打开相机"))
            if v["status"] == "error":
                text = v.get("error", tr("相机停了"))
            if not u.devices["cameras"]:
                text = tr("插上 USB 相机就能用")
        if text:
            for i, s in enumerate(wrap(text, font(16, "b"), x1 - x0 - 60)[:3]):
                center(img, s, 140 + i * 24, 16, kind="b", x=(x0 + x1) / 2)
        self.back(img, BG, 0.45)

    def _side(self, img):
        u, v = self.ui, self.ui.vision
        put(img, (374, 28), fit(u.task_name() if v["status"] in ("running", "loading") else tr("相机"), font(15, "b"), 100), 15, kind="b")
        if v["status"] == "running":
            put(img, (374, 46), tr("{:.0f} 帧/秒", v['fps']) + (f"  {v['ms']:.0f}ms" if v["ms"] else ""), 11, DIM)
            for i, (name, n) in enumerate(u.found()[:3]):
                y = 88 + i * 40
                x = put(img, (374, y), str(n), 30 if isinstance(n, int) else 20, kind="n")
                put(img, (x + 5, y), fit(name, font(13), W - x - 8), 13, DIM)
        busy = v["status"] in ("running", "loading") and v.get("task") != "camera"
        ring(img, 420, 224, 25, 3.5, 1, TEXT)
        if busy:
            card(img, (409, 213, 431, 235), 5, RED)
        else:
            disc(img, 420, 224, 20.5, RED if len(self.modes()) > 1 else TEXT)

    def _strip(self, img):
        at, i = self.at.at(time.monotonic()), self.now()
        for j, ((x, w), t) in enumerate(zip(self._spots(), self.modes())):
            x += W / 2 - at
            if -w / 2 < x < W + w / 2:
                center(img, self.ui.task_name(t), 293, 14, (255, 214, 10) if i == j else TEXT, "b", x)


# ---------------------------------------------------------------- AI
class Ai(App):
    name = "AI"
    LOOK, MODEL, view = (14, 48, 254, 228), (14, 234, 254, 262), (264, 46, 470, 262)

    def __init__(self, ui):
        super().__init__(ui)
        self.follow, self._text = False, (None, None)

    def enter(self, old):
        u = self.ui
        if u.brain and u.brain["model"] != "claude" and u.llm["status"] == "stopped" and u.voice["status"] in ("stopped", "error"):
            u.llm = {"status": "loading", "model": u.brain["model"], "name": u.brain["name"], "progress": 0.0, "until": time.monotonic() + 8}
            u.on_do("llm.use", {})

    leave = lambda self, new: self.ui.apps["相机"].leave("AI" if new == "相机" else new)

    def glowing(self):
        return self.ui.chat["busy"]

    def regions(self):
        u = self.ui
        rolling = self.rolling(0.12 if u.llm["status"] == "loading" else 0.5)
        r = [("text", self.view, rolling, self._answer), ("look", self.LOOK, 0.12 if u.vision["status"] == "running" and not u.chat["look"] else 0.5, self._look),
             ("model", self.MODEL, 0.2 if u.llm["status"] == "loading" else 1.0, self._model), ("ask", (12, 266, 468, 302), 1.0, self._ask)]
        if self.glowing():
            r += [(f"glow{i}", b, 0.14, lambda img, b=b: glow(img, b, time.monotonic())) for i, b in enumerate(EDGES)]
        return r

    def hots(self):
        u, (x0, y, x1, y1) = self.ui, (12, 266, 468, 300)
        p = u.presets()
        w = (x1 - x0 - 8 * (len(p) - 1)) / len(p)
        out = [Hot((x0 + i * (w + 8), y, x0 + i * (w + 8) + w, y1), q, lambda q=q: u.chat["busy"] or u.on_ask(q)) for i, q in enumerate(p)]
        return out + [Hot(self.MODEL, "换模型", lambda: u.chat["busy"] or u.on_pick()), Hot(self.LOOK, "画面", self._tap_look)]

    def _tap_look(self):
        u = self.ui
        if u.chat["busy"]:
            return
        if u.chat["look"]:
            u.chat = {**u.chat, "look": None}
        else:
            u.apps["相机"].enter(None)
        u.fresh = True

    def _look(self, img):
        """左边：相机画面，或正在问的那一张。"""
        u, box = self.ui, self.LOOK
        card(img, box, 16, CARD)
        v, tip = u.vision, None
        if u.chat["look"]:
            finder(img, box, u.chat["look"], {}, 16)
            tip = None if u.chat["busy"] else tr("点一下回到实时画面")
        elif v["status"] == "running" and (im := u.live_frame()):
            finder(img, box, im, v, 16)
        else:
            s = {"loading": tr("正在打开相机"), "error": tr("相机停了，点这里重开")}.get(v["status"], tr("点这里打开相机")) if u.devices["cameras"] else tr("插上 USB 相机，就能对着画面提问")
            stamp(img, "相机", (box[0] + box[2]) / 2, 124, 44)
            center(img, s, 172, 13, DIM, x=(box[0] + box[2]) / 2)
        if tip:
            w = font(12, "b").getlength(tip) + 22
            card(img, (134 - w / 2, 200, 134 + w / 2, 222), 99, BG, 0.6)
            center(img, tip, 215, 12, kind="b", x=134)

    def _model(self, img):
        """左下：正在用的模型，点一下换；加载时整条就是进度条。"""
        (name, state, p), (x0, y0, x1, y1) = self.ui.ai_state(), self.MODEL
        card(img, self.MODEL, 99, CARD2)
        if p:
            card(img, (x0, y0, max(x0 + y1 - y0, x0 + (x1 - x0) * p), y1), 99, BLUE)
        put(img, (x0 + 14, y0 + 19), fit(name, font(13, "b"), 140), 13, kind="b")
        put(img, (x1 - 14, y0 + 19), tr("换模型") if state in (tr("就绪"), tr("点按使用")) else state, 12, TEXT if p else DIM, anchor="rs")

    def _sheet(self):
        """右边的问和答，排成一张长图。"""
        c, w = self.ui.chat, self.view[2] - self.view[0]
        key = c["q"], c["a"], c["busy"], c["note"]
        if self._text[0] != key:
            q = wrap(c["q"], font(14), w - 34) if c["q"] else []
            a = wrap(c["a"] or (c["note"] if c["busy"] else ""), font(16), w - 10)
            top = len(q) * 20 + 14 if q else 0
            img = Image.new("RGB", (w, max(1, top + len(a) * 24 + 12)), BG)
            if q:
                qw = max(font(14).getlength(s) for s in q) + 24
                card(img, (w - qw - 2, 2, w - 2, top - 2), 15, BLUE)
                for i, s in enumerate(q):
                    put(img, (w - qw + 10, 20 + i * 20), s, 14)
            for i, s in enumerate(a):
                put(img, (4, top + 20 + i * 24), s, 16, TEXT if c["a"] else DIM)
            self._text = key, img
        return self._text[1]

    def _answer(self, img):
        u, c, (x0, y0, x1, y1) = self.ui, self.ui.chat, self.view
        cx = (x0 + x1) / 2
        if not (c["q"] or c["a"]):
            self.scroll.limit = 0
            loading = u.llm["status"] == "loading"
            px, a = orb(76, time.monotonic(), 1.0)
            img.paste(picture(px), (round(cx - 38), 62), Image.fromarray((a * 255).astype("uint8")))
            if loading:
                p, left = u.llm.get("progress", 0), u.llm.get("left")
                center(img, tr("正在加载 {}", u.llm.get("name", tr("模型")).split("-")[0]), 170, 15, kind="b", x=cx)
                bar(img, (x0 + 18, 184, x1 - 18, 191), p, BLUE)
                center(img, f"{100 * p:.0f}%", 218, 20, kind="n", x=cx)
                center(img, tr("还要约 {:.0f} 秒", left) if left else tr("正在读取模型文件"), 240, 12, DIM, x=cx)
            else:
                center(img, tr("想知道什么？"), 176, 18, kind="b", x=cx)
                center(img, tr("点下面的问题，或在终端运行"), 202, 12, DIM, x=cx)
                center(img, tr('aios ask "前面有什么？"'), 222, 12, DIM, "m", x=cx)
            return
        sheet = self._sheet()
        if self.follow:
            self.follow, self.scroll.limit = False, max(0, sheet.height - (y1 - y0))
            self.scroll.to_end()
        self.roll(img, sheet)

    def _ask(self, img):
        for h in self.hots()[:-2]:
            pill(img, h.box, h.name, CARD2, DIM if self.ui.chat["busy"] else TEXT, 13)


# ---------------------------------------------------------------- Model Zoo
class Zoo(App):
    name, view = "Model Zoo", (0, TOP, W, END)
    KINDS = ("目标检测", "分割", "姿态估计", "图像分类", "深度", "文字", "一切皆可分")

    def __init__(self, ui):
        super().__init__(ui)
        self._sheet, self.want = (None, None), None

    def on(self):
        return bool(self.ui.tasks)

    @staticmethod
    def kind(t):
        k, name = lang.source(t.get("kind")), lang.source(t["name"])
        if k in Zoo.KINDS:
            return k
        return next((v for s, v in (("分割", "分割"), ("姿态", "姿态估计"), ("分类", "图像分类")) if s in name), "目标检测")

    def cells(self):
        """两列：先是装好能直接打开的，再按用途排还没下载的。返回 [(标题, y)]、[(算法, x, y)] 和总高度。"""
        heads, cells, y = [], [], 4
        groups = [("可以直接用", [t for t in self.ui.tasks if t["ready"]])]
        groups += [(k, [t for t in self.ui.tasks if not t["ready"] and self.kind(t) == k]) for k in self.KINDS]
        for name, ts in groups:
            if ts:
                heads.append((name, y))
                for i, t in enumerate(ts):
                    cells.append((t, 12 + i % 2 * 232, y + 34 + i // 2 * 56))
                y += 34 + (len(ts) + 1) // 2 * 56 + 6
        return heads, cells, y

    def button(self, t, x, y):
        return x + 170, y + 12, x + 222, y + 38

    def sheet(self):
        key = tuple((t["task"], t["ready"]) for t in self.ui.tasks)
        if self._sheet[0] != key:
            heads, cells, total = self.cells()
            img = Image.new("RGB", (W, max(1, total)), BG)
            for name, y in heads:
                put(img, (14, y + 23), tr(name), 18, kind="b")
            for t, x, y in cells:
                stamp(img, self.kind(t), x + 24, y + 25, 42)
                put(img, (x + 53, y + 23), fit(t["name"], font(14, "b"), 114), 14, kind="b")
                put(img, (x + 53, y + 40), fit(t.get("note", "") if t["ready"] else f"{t.get('size_mb', 0):.0f}MB  {t.get('note', '')}", font(11), 112), 11, DIM)
                pill(img, self.button(t, x, y), tr("打开") if t["ready"] else tr("获取"), CARD2, BLUE, 13)
            self._sheet = key, img
        return self._sheet[1]

    def regions(self):
        z = self.ui.zoo["status"] == "downloading" or self.want
        return [("list", self.view, self.rolling(0.25 if z else 1.0), self._list)]

    def _list(self, img):
        self.roll(img, self.sheet())
        z = self.ui.zoo
        busy = z.get("model") if z["status"] == "downloading" else self.want
        for t, x, y in self.cells()[1] if busy else []:
            y += TOP - round(self.scroll.pos)
            if t["task"] == busy and not t["ready"] and TOP < y < END - 40:       # 下载时按钮变成进度环
                a, b, c, d = self.button(t, x, y)
                ImageDraw.Draw(img).rectangle((a, b, c, d), fill=BG)
                ring(img, (a + c) / 2, (b + d) / 2, 11, 3, z.get("progress", 0) or 0.02, BLUE)
                disc(img, (a + c) / 2, (b + d) / 2, 3, BLUE)

    def hots(self):
        out = []
        for t, x, y in self.cells()[1]:
            y += TOP - round(self.scroll.pos)
            if TOP - 20 < y < END - 24:
                out.append(Hot((x, max(TOP, y), x + 226, min(END, y + 50)), t["name"], lambda t=t, x=x, y=y: self._tap(t, x, y)))
        return out

    def _tap(self, t, x, y):
        u = self.ui
        if t["ready"]:
            if not u.devices["cameras"]:
                return u.notice(tr("插上 USB 相机就能运行"))
            u.apps["相机"].pick(t["task"])
            from .draw import face
            u._open("相机", (x + 3, y + 4, x + 45, y + 46), face(self.kind(t)))
        elif u.zoo["status"] == "downloading" or self.want:
            u.notice(tr("正在下载别的模型，等它装完"))
        else:
            self.want = t["task"]
            u.on_do("zoo.get", {"model": t["task"]})


# ---------------------------------------------------------------- 姿态
class Attitude(App):
    name = "姿态"

    def __init__(self, ui):
        super().__init__(ui)
        self.frozen = None

    def on(self):
        return bool(self.ui.imu.source)

    def frame(self, img):
        super().frame(img)
        pill(img, (384, 8, 470, 36), tr("航向归零"), CARD2, BLUE, 13)
        card(img, (244, 46, 472, 172), 16)
        card(img, (244, 178, 472, 302), 16)

    def nav(self):
        return super().nav() + [Hot((384, 4, 472, 40), "航向归零", self.ui.imu.zero_yaw)]

    def hots(self):
        def freeze():
            self.frozen = None if self.frozen else list(self.ui.imu.plot)
        return [Hot((244, 46, 472, 302), "曲线", freeze)]

    def regions(self):
        return [("board", (4, 44, 240, 238), 0.1, self._board), ("angles", (4, 240, 240, 302), 0.2, self._angles),
                ("gyro", (250, 50, 468, 168), 0.25, lambda i: self._curve(i, 50, tr("角速度 °/s"), 0, 4.0)),
                ("acc", (250, 182, 468, 298), 0.25, lambda i: self._curve(i, 182, tr("加速度 m/s²"), 3, 1.0))]

    def _board(self, img):
        im = self.ui.imu
        fault = im.fault()
        with im.lock:
            rot, still, trust = im.filter.matrix(), im.filter.still, im.filter.trust
        if fault:
            for i, line in enumerate(wrap(fault, font(14), 200)):
                put(img, (20, 130 + i * 21), line, 14, AMBER)
            return
        view = Image.new("RGB", (236, 178), BG)
        # 模块的 Y 轴朝网口/USB 端；经安装矩阵换到屏幕系后，就知道接口在左端还是右端
        scene(view, rot, 1 if im.mount[0][1] >= 0 else -1, 1.5)
        img.paste(view, (4, 58))
        text = tr("静止，正在校零偏") if still > 1 else tr("跟踪中") if trust else tr("剧烈运动，只用陀螺仪")
        put(img, (14, 58), text, 12, DIM if trust else AMBER)
        if not im.calibrated:
            put(img, (14, 236), tr("和实物对不上？运行 aios calibrate"), 11, DIM)

    def _angles(self, img):
        im = self.ui.imu
        fault, (_, side, lean) = im.fault(), im.level()
        with im.lock:
            yaw = im.filter.euler()[2]
        for i, (name, v) in enumerate(((tr("左右"), side), (tr("前后"), lean), (tr("航向"), yaw))):
            x = 14 + i * 76
            disc(img, x + 4, 253, 4, AXIS[i])
            put(img, (x + 13, 258), name, 12, DIM)
            put(img, (x, 286), "–" if fault else f"{v:.1f}°", 21, kind="n")

    def _curve(self, img, y, title, off, floor):
        im = self.ui.imu
        rows = self.frozen or list(im.plot)
        rng = curves(img, (250, y + 24, 466, y + 114), [[r[off + i] for r in rows] for i in range(3)], AXIS, im.PLOT_LEN, floor)
        put(img, (256, y + 14), title + (tr("  已暂停") if self.frozen else ""), 12, DIM)
        if rng:
            put(img, (464, y + 14), f"{nice(rng[0])} … {nice(rng[1])}", 11, DIM, anchor="rs")


# ---------------------------------------------------------------- 系统
class System(App):
    name = "系统"
    CPU, BPU, MEM, HOT, NET = (10, 46, 236, 172), (244, 46, 470, 172), (10, 180, 158, 302), (166, 180, 314, 302), (322, 180, 470, 302)

    def frame(self, img):
        super().frame(img)
        for b, t in ((self.CPU, "CPU"), (self.BPU, "BPU"), (self.MEM, tr("内存")), (self.HOT, tr("温度")), (self.NET, tr("网络"))):
            card(img, b, 16)
            put(img, (b[0] + 14, b[1] + 22), t, 13, DIM, "b")

    def regions(self):
        return [(n, b, p, f) for n, b, p, f in (("cpu", self.CPU, 1.0, self._cpu), ("bpu", self.BPU, 1.0, self._bpu), ("mem", self.MEM, 2.0, self._mem),
                                                ("hot", self.HOT, 2.0, self._hot), ("net", self.NET, 5.0, self._net))]

    @staticmethod
    def _value(img, b, text, unit=""):
        put(img, (put(img, (b[0] + 14, b[1] + 52), text, 28, kind="n") + 3, b[1] + 52), unit, 13, DIM)

    def _cpu(self, img):
        s, b = self.ui.sample(), self.CPU
        self._value(img, b, f"{s['cpu'][-1]:.0f}", "%")
        for i, v in enumerate(s["cores"][:8]):
            x = b[2] - 14 - (len(s["cores"][:8]) - i) * 12
            card(img, (x, b[1] + 16, x + 7, b[1] + 52), 3, CARD2)
            if v >= 3:
                card(img, (x, b[1] + 52 - max(6, 36 * v / 100), x + 7, b[1] + 52), 3, RED if v > 92 else BLUE)
        curves(img, (b[0] + 10, b[1] + 62, b[2] - 10, b[3] - 10), [s["cpu"]], (BLUE,), 120, fill=True)

    def _bpu(self, img):
        s, b = self.ui.sample(), self.BPU
        self._value(img, b, f"{s['bpu'][-1]:.0f}" if s["bpu"] else "–", "%")
        v = self.ui.vision
        if v["status"] == "running" and v.get("task") != "camera":
            put(img, (b[2] - 14, b[1] + 22), fit(self.ui.task_name(), font(12), 110), 12, DIM, anchor="rs")
            put(img, (b[2] - 14, b[1] + 50), tr("{:.0f} 帧/秒", v['fps']), 14, kind="b", anchor="rs")
        curves(img, (b[0] + 10, b[1] + 62, b[2] - 10, b[3] - 10), [s["bpu"]], (GREEN,), 120, fill=True)

    def _mem(self, img):
        m, b = self.ui.sample()["mem"], self.MEM
        self._value(img, b, f"{m['used_mb'] / 1024:.1f}", f"/ {m['total_mb'] / 1024:.1f} GB")
        p = m["used_mb"] / max(1, m["total_mb"])
        bar(img, (b[0] + 14, b[1] + 66, b[2] - 14, b[1] + 73), p, RED if p > 0.9 else AMBER)
        d = shutil.disk_usage("/")
        put(img, (b[0] + 14, b[1] + 106), tr("磁盘还剩 {:.0f} GB", d.free / 1e9), 12, DIM)

    def _hot(self, img):
        t, b = sorted(self.ui.sample()["temp"].items(), key=lambda t: -t[1]), self.HOT
        self._value(img, b, f"{t[0][1]:.0f}" if t else "–", "°C")
        for i, (k, v) in enumerate(t[:2]):
            put(img, (b[0] + 14, b[1] + 82 + i * 22), fit(k.replace("thermal-", "").upper(), font(12), 80), 12, DIM)
            put(img, (b[2] - 14, b[1] + 82 + i * 22), f"{v:.0f}°", 13, RED if v > 90 else TEXT, "b", "rs")

    def _net(self, img):
        b = self.NET
        ips = sorted(self.ui.sample()["ip"].items(), key=lambda k: not k[0].startswith(("wlan", "eth")))[:3] or [(tr("没有连接"), "")]
        for i, (k, v) in enumerate(ips):
            put(img, (b[0] + 14, b[1] + 42 + i * 29), k, 11, DIM)
            put(img, (b[0] + 14, b[1] + 56 + i * 29), v, 13, kind="b")


# ---------------------------------------------------------------- 语音
class Voice(App):
    name = "语音"
    SAY = {"stopped": "可以直接用说话的方式聊天", "loading": "正在加载本地大模型，约一分钟", "listening": "请说话", "hearing": "在听…", "thinking": "思考中…", "speaking": "正在回答"}

    def on(self):
        return self.ui.can_talk

    def talking(self):
        return self.ui.voice["status"] not in ("stopped", "error")

    def regions(self):
        r = [("orb", (170, 50, 310, 172), 0.09 if self.talking() else 0.3, self._orb), ("say", (20, 176, 460, 256), 0.3, self._say), ("key", (150, 260, 330, 300), 0.5, self._key)]
        if self.ui.voice["status"] in ("thinking", "speaking", "hearing"):
            r += [(f"glow{i}", b, 0.16, lambda img, b=b: glow(img, b, time.monotonic())) for i, b in enumerate(EDGES)]
        return r

    def hots(self):
        def flip():
            self.ui.on_do("voice.stop" if self.talking() else "voice.start", {})
            if not self.talking():
                self.ui.voice = {"status": "loading"}
        return [Hot((150, 260, 330, 300), "开始", flip)]

    def _orb(self, img):
        level = {"hearing": 2.2, "speaking": 2.0, "thinking": 1.6}.get(self.ui.voice["status"], 0.6)
        px, a = orb(112, time.monotonic() * (1.6 if level > 1 else 1), level)
        img.paste(picture(px), (184, 54), Image.fromarray((a * 255).astype("uint8")))

    def _say(self, img):
        v = self.ui.voice
        center(img, tr(self.SAY[v["status"]]) if v["status"] in self.SAY else v.get("error", v["status"]), 198, 17, kind="b")
        for i, s in enumerate(wrap(v.get("reply", "") or "", font(14), 420)[-2:]):
            center(img, s, 224 + i * 21, 14, DIM)

    def _key(self, img):
        pill(img, (150, 262, 330, 298), tr("结束对话") if self.talking() else tr("开始对话"), RED if self.talking() else BLUE, size=15)


# ---------------------------------------------------------------- 数据：用户自己的程序推来的曲线、图像
class Data(App):
    name, view = "数据", (0, TOP, W, END)
    HOWTO = ("还没有数据。在自己的程序里：\n\n"
             "from aios.viz import Viz\n"
             "v = Viz(\"我的算法\")\n"
             "v.plot(\"误差\", kp=e1, ki=e2)\n"
             "v.image(\"检测\", frame, boxes)\n\n"
             "C++ 用 aios_viz.hpp，接口相同。看示例：aios demo")

    def regions(self):
        return [("body", self.view, self.rolling(0.12 if self.ui.store.panels else 2.0), self._body)]

    def layout(self):
        """两列瀑布流：[(x, y, 宽, 高, 绘制函数)] 和总高度。"""
        with self.ui.store.lock:
            panels = [dict(p) for p in self.ui.store.panels.values()]
        apps, out, y = {}, [], 0
        for p in panels:
            apps.setdefault(p["app"], []).append(p)
        for app, ps in apps.items():
            out.append((14, y, W - 28, 30, lambda img, w, h, a=app, q=ps: self._head(img, w, a, q)))
            y += 30
            vals = [p for p in ps if p["type"] == "value"]
            for i in range(0, len(vals), 4):
                out.append((10, y, W - 20, 62, lambda img, w, h, v=vals[i:i + 4]: self._values(img, w, v)))
                y += 70
            rest = [p for p in ps if p["type"] != "value"]
            wide = len(rest) == 1
            cw, cols = (W - 20 if wide else W // 2 - 14), [y, y]
            for p in rest:
                t, data = p["type"], p["data"]
                if t == "image":
                    h = 28 + min(data[1], round(data[1] * cw / data[0]))
                else:
                    h = {"plot": 124 if not wide else 190, "path": 184, "bars": 34 + 22 * len(data or ()),
                         "text": 36 + 19 * len(wrap(data, font(13), cw - 24)) if t == "text" else 0}[t]
                c = 0 if wide or cols[0] <= cols[1] else 1
                out.append((10 + c * (W // 2 - 6), cols[c], cw, h, lambda img, w, h, q=p, f=getattr(self, "_" + t): f(img, w, h, q)))
                cols[c] += h + 8
            y = max(cols)
        return out, y

    def _body(self, img):
        items, total = self.layout()
        x0, y0, x1, y1 = self.view
        self.scroll.limit = max(0, total - (y1 - y0))
        self.scroll.step(time.monotonic())
        if not items:
            for i, line in enumerate(tr(self.HOWTO).split("\n")):
                code = line.startswith(("from", "v"))
                put(img, (20, y0 + 26 + i * 26), line, 14, TEXT if code else DIM, "m" if code else "r")
            return
        s = round(self.scroll.pos)
        for x, top, w, h, fn in items:
            o = y0 + top - s
            a, b = max(y0, o), min(y1, o + h)
            if b > a:                      # 先画在自己的小图上，再贴露出来的部分
                tile = Image.new("RGB", (w, h), BG)
                fn(tile, w, h)
                img.paste(tile.crop((0, a - o, w, b - o)), (x, a))
        self.slider(img, y1 - y0, total)

    def _head(self, img, w, app, panels):
        hz = max(self.ui.store.rate(p) for p in panels)
        put(img, (0, 21), app, 17, kind="b")
        idle = time.monotonic() - max(p["times"][-1] for p in panels)
        put(img, (w, 21), f"{hz:.0f} Hz" if hz else tr("{:.0f} 秒前", idle) if idle < 100 else tr("已停止更新"), 12, DIM, anchor="rs")

    @staticmethod
    def _values(img, w, vals):
        n = (w - 8 * 3) / 4
        for i, p in enumerate(vals):
            (v, unit), x = p["data"], i * (n + 8)
            card(img, (x, 0, x + n, 62), 14)
            put(img, (x + 11, 20), fit(p["key"], font(12), n - 20), 12, DIM)
            put(img, (put(img, (x + 11, 48), nice(v), 21, kind="n") + 3, 48), unit, 12, DIM)

    @staticmethod
    def _title(img, w, h, text, right=""):
        card(img, (0, 0, w, h), 14)
        put(img, (12, 19), fit(text, font(12, "b"), w - 34 - font(11).getlength(right)), 12, DIM, "b")
        put(img, (w - 12, 19), right, 11, DIM, anchor="rs")

    def _plot(self, img, w, h, p):
        with self.ui.store.lock:
            data = [(k, list(s)) for k, s in p["data"].items()]
        vals = [v for _, s in data for v in s]
        self._title(img, w, h, p["key"], f"{nice(min(vals))} … {nice(max(vals))}" if vals else "")
        curves(img, (6, 26, w - 6, h - 24), [s for _, s in data], SERIES, self.ui.store.KEEP)
        x = 12
        for (k, s), col in zip(data, SERIES):
            disc(img, x + 4, h - 13, 4, col)
            x = put(img, (x + 12, h - 9), f"{k} {nice(s[-1])}", 12) + 12

    def _path(self, img, w, h, p):
        with self.ui.store.lock:
            pts = list(p["data"])
        tile = Image.new("RGB", (w - 16, h - 34), CARD)
        step = track(tile, (0, 0, *tile.size), pts)
        self._title(img, w, h, p["key"], tr("{}, {}   每格 {}", nice(pts[-1][0]), nice(pts[-1][1]), nice(step)))
        img.paste(tile, (8, 26))

    def _bars(self, img, w, h, p):
        self._title(img, w, h, p["key"])
        data = p["data"]
        top = max(1.0 if all(0 <= v <= 1 for v in data.values()) else 0, max(map(abs, data.values()), default=1), 1e-9)
        for i, (k, v) in enumerate(data.items()):
            y = 28 + i * 22
            put(img, (12, y + 14), fit(k, font(12), 70), 12)
            bar(img, (86, y + 5, w - 52, y + 13), abs(v) / top, SERIES[0] if v >= 0 else SERIES[3], 0.12)
            put(img, (w - 12, y + 14), nice(v), 12, kind="b", anchor="rs")

    def _text(self, img, w, h, p):
        self._title(img, w, h, p["key"])
        for i, line in enumerate(wrap(p["data"], font(13), w - 24)):
            put(img, (12, 42 + i * 19), line, 13)

    def _image(self, img, w, h, p):
        iw, ih, c, raw, boxes = p["data"]
        fps = self.ui.store.rate(p)
        self._title(img, w, h, p["key"], f"{iw}x{ih}" + (tr("  {:.0f} 帧/秒", fps) if fps else ""))
        k = min(1.0, w / iw)
        pic = Image.frombytes("L" if c == 1 else "RGB", (iw, ih), raw).convert("RGB")
        if k < 1:
            pic = pic.resize((round(iw * k), round(ih * k)))
        d = ImageDraw.Draw(pic)
        for i, (a, b, e, f, name) in enumerate(boxes):
            col = SERIES[(i + 1) % len(SERIES)]
            a, e, b, f = min(a, e) * k, max(a, e) * k, min(b, f) * k, max(b, f) * k
            d.rounded_rectangle((a, b, e, f), min(6, (e - a) / 3, (f - b) / 3), outline=col, width=2)
            if name:
                d.rounded_rectangle((a + 3, max(0, b - 8), a + 13 + font(11).getlength(name), max(0, b - 8) + 15), 7, fill=col)
                d.text((a + 8, max(0, b - 8) + 11), name, font=font(11), fill=BG, anchor="ls")
        img.paste(pic, ((w - pic.width) // 2, 27), window_mask(pic.width, pic.height, 12))


def track(img, box, pts, color=BLUE):
    """俯视的轨迹：网格、走过的线、当前位置。范围按几档变，不然每动一下整张图都要重画。返回一格代表多少。"""
    x0, y0, x1, y1 = box
    w, h = round(x1 - x0), round(y1 - y0)
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    step = 0.05
    while True:                            # 一格 5、10、20、50 厘米、1、2、5 米……；中心也按整格挪
        k = 32 / step
        mx, my = (round((max(v) + min(v)) / 2 / step / 2) * step * 2 for v in (xs, ys))
        if max(max(xs) - mx, mx - min(xs)) * k < w / 2 - 12 and max(max(ys) - my, my - min(ys)) * k < h / 2 - 12:
            break
        step = round(step * (2.5 if f"{step:e}"[0] == "2" else 2), 9)
    big = Image.new("RGB", (w * 2, h * 2), CARD)
    d, cx, cy, k = ImageDraw.Draw(big), w, h, k * 2
    for i in range(int(w / 32) + 2):
        for s in (i, -i):
            d.line((cx + s * 64, 0, cx + s * 64, h * 2), fill=CARD2, width=2)
            d.line((0, cy + s * 64, w * 2, cy + s * 64), fill=CARD2, width=2)
    q = [(cx + (a - mx) * k, cy - (b - my) * k) for a, b in pts]
    x, y = q[0]
    d.ellipse((x - 9, y - 9, x + 9, y + 9), outline=DIM, width=4)                      # 起点
    if len(q) > 1:
        d.line(q, fill=color, width=6, joint="curve")
    x, y = q[-1]
    d.ellipse((x - 14, y - 14, x + 14, y + 14), fill=TEXT)
    d.ellipse((x - 9, y - 9, x + 9, y + 9), fill=color)
    img.paste(big.reduce(2), (round(x0), round(y0)), window_mask(w, h, 16))
    return step


class Track(App):
    """IMU 积分出来的轨迹。屏幕传得多，加速度计就断得多，所以只画会变的小块。"""
    name, MAP = "轨迹", (14, 48, 300, 302)

    def on(self):
        return bool(self.ui.imu.source)

    def enter(self, old):
        self.ui.imu.watch_odom()

    def frame(self, img):
        super().frame(img)
        pill(img, (384, 8, 470, 36), tr("重新开始"), CARD2, BLUE, 13)
        card(img, (308, 48, 466, 302), 16)
        for y, name in ((76, tr("离起点")), (134, tr("一共走了")), (192, tr("高度")), (240, tr("误差大约"))):
            put(img, (322, y), name, 12, DIM)

    def nav(self):
        return super().nav() + [Hot((384, 4, 472, 40), "重新开始", lambda: self.ui.imu.watch_odom(True))]

    def regions(self):
        return [("map", self.MAP, 0.25, self._map), ("sum", (318, 80, 460, 298), 0.4, self._sum)]

    def _map(self, img):
        o = self.ui.imu.watch_odom()
        pts = [(p[0], p[1]) for p in o.track()]
        step = track(img, self.MAP, pts, GREEN if o.still else BLUE)
        put(img, (26, 292), tr("一格 {:.0f} 厘米", step * 100) if step < 1 else tr("一格 {:.0f} 米", step), 11, DIM)

    def _sum(self, img):
        s, fault = self.ui.imu.odom.snapshot(), self.ui.imu.fault()
        size = lambda v: f"{v * 100:.0f} cm" if abs(v) < 1 else f"{v:.2f} m"
        for y, v in ((102, s["from_start_m"]), (160, s["distance_m"]), (216, s["position_m"][2])):
            put(img, (322, y), size(v), 22, kind="n")
        put(img, (322, 262), "± " + size(s["error_m"]), 17, AMBER if s["error_m"] > 0.3 else TEXT, "n")
        state = lang.source(s["state"])
        say = tr("没有数据") if fault else {"等待静止": tr("先放稳一下"), "静止": tr("停稳了，已修正")}.get(state) or \
            (tr("动得太久，停一下") if s["moving_seconds"] > 5 else tr("移动中"))
        put(img, (322, 288), say, 13, GREEN if state == "静止" and not fault else AMBER, "b")


# ---------------------------------------------------------------- 设置
class Settings(App):
    name, view = "设置", (0, TOP, W, END)
    ROW = 44

    def rows(self):
        """分组的列表：(图标, 名字, 右边的值, 点了做什么)；值是 True/False 时画成开关。"""
        u = self.ui
        ip = tr("、").join(v for k, v in u.stats["ip"].items() if k.startswith(("wlan", "eth"))) or tr("没有连接")
        names = lambda k: tr("、").join(d["name"].split(": ")[0] for d in u.devices[k]) or tr("没有接")
        return [[("AI", tr("本地大模型"), (u.brain or {}).get("name", tr("没有")), u.on_pick)],
                [("旋转", tr("画面倒过来"), config.FLIP, lambda: u.on_do("screen.rotate", {"degrees": 0 if config.FLIP else 180})),
                 ("触摸", tr("重新校准触摸"), "", u.reset_touch),
                 ("语言", "Language / 语言", lang.LANGS[lang.now()], self._language)],
                [("相机", tr("相机"), names("cameras"), None), ("语音", tr("麦克风"), names("mics"), None), ("扬声器", tr("扬声器"), names("speakers"), None),
                 ("姿态", "IMU", tr("没有接") if not u.imu.source else u.imu.fault() or tr("正常"), None)],
                [("网络", tr("网络"), ip, None), ("设置", tr("版本"), f"aios {__version__}", None)]]

    def _language(self):
        """一共两种，点一下就换成另一种。"""
        self.ui.on_do("screen.language", {"lang": next(k for k in lang.LANGS if k != lang.now())})

    def spots(self):
        y, out = 6, []
        for g in self.rows():
            for i, r in enumerate(g):
                out.append((y, r, i == 0, i == len(g) - 1))
                y += self.ROW
            y += 14
        return out, y

    def _sheet(self):
        spots, total = self.spots()
        img = Image.new("RGB", (W, total), BG)
        for y, (pic, name, value, act), first, last in spots:
            card(img, (14, y, W - 14, y + self.ROW), 16, CARD)
            d = ImageDraw.Draw(img)        # 同组的行连成一块，只有最外面是圆角
            if not first:
                d.rectangle((14, y, W - 15, y + 22), fill=CARD)
                d.line((58, y, W - 28, y), fill=LINE)
            if not last:
                d.rectangle((14, y + 22, W - 15, y + self.ROW), fill=CARD)
            stamp(img, pic, 38, y + 22, 26)
            put(img, (60, y + 28), name, 16)
            if isinstance(value, bool):
                card(img, (W - 76, y + 9, W - 28, y + 35), 99, GREEN if value else LINE)
                disc(img, W - 41 if value else W - 63, y + 22, 11, TEXT)
                continue
            if act:
                d = ImageDraw.Draw(img)
                d.line((W - 34, y + 16, W - 28, y + 22, W - 34, y + 28), fill=DIM, width=2)
            put(img, (W - (42 if act else 28), y + 28), fit(value, font(14), 270), 14, DIM, anchor="rs")
        return img

    def regions(self):
        return [("rows", self.view, self.rolling(1.0), lambda img: self.roll(img, self._sheet()))]

    def hots(self):
        out = []
        for y, (_, name, _, act), _, _ in self.spots()[0]:
            y += TOP - round(self.scroll.pos)
            if act and TOP - 20 < y < END - 20:
                out.append(Hot((14, max(TOP, y), W - 14, min(END, y + self.ROW)), name, act))
        return out


# ---------------------------------------------------------------- Agent：连着的 AI 工具
class Agent(App):
    name, view, ROW = "Agent", (0, TOP, W, 248), 64

    def __init__(self, ui):
        super().__init__(ui)
        self.seen = []

    def line(self):
        """对 AI 工具说的那一句。"""
        ip = [a for k, a in sorted(self.ui.stats["ip"].items(), key=lambda q: not q[0].startswith(("wlan", "eth"))) if not k.startswith("docker")]
        return tr("运行 ssh root@{} aios connect，照它说的做", ip[0] if ip else tr('板子的地址'))

    def state(self):
        self.seen = self.ui.agents.list() if self.ui.agents else []
        return bool(self.seen), self.line()

    def frame(self, img):
        super().frame(img)
        if self.seen:
            card(img, (14, 254, W - 14, 302), 16)
            put(img, (28, 274), tr("再连一个，对它说"), 11, DIM)
            put(img, (28, 293), fit(self.line(), font(14, "b"), W - 56), 14, kind="b")
            return
        im = bubble("Agent", 64)
        img.paste(im, (round(W / 2 - im.width / 2), 48), im)
        center(img, tr("对你的 AI 工具说一句"), 162, 20, kind="b")
        card(img, (20, 178, W - 20, 226), 18, CARD2)
        center(img, fit(self.line(), font(14, "b"), W - 56), 207, 14, (170, 200, 255), "b")
        center(img, tr("Claude Code、Codex、Cursor 这类能运行命令的都行。"), 252, 13, DIM)
        center(img, tr("连上以后，主页会显示它在忙、在等你，还是做完了。"), 272, 13, DIM)

    def _sheet(self):
        from .homeview import COLORS, ago
        img = Image.new("RGB", (W, max(204, 6 + len(self.seen) * (self.ROW + 8))), BG)
        for i, a in enumerate(self.seen):
            y, col = 6 + i * (self.ROW + 8), COLORS[a["state"]]
            card(img, (14, y, W - 14, y + self.ROW), 18)
            for im in (bubble(a["name"], 42), halo(42, col, int(time.monotonic() * 14) % 24 if a["state"] == "working" else None, 0.3 if a["state"] == "idle" else 1.0)):
                img.paste(im, (48 - im.width // 2, y + 32 - im.height // 2), im)
            put(img, (84, y + 27), fit(a["name"], font(16, "b"), 210), 16, kind="b")
            put(img, (84, y + 48), fit(a["text"] or (tr("可以使用板子的能力") if a["mcp"] else tr("只报状态")), font(13), 360), 13, DIM)
            put(img, (W - 30, y + 27), f"{tr(STATES[a['state']])} · {ago(a['seconds'])}", 13, col if a["state"] != "idle" else DIM, "b", anchor="rs")
        return img

    def regions(self):
        if not self.state()[0]:
            return [("none", (0, 0, 8, 8), 1.0, lambda img: None)]
        busy = any(a["state"] == "working" for a in self.seen)
        return [("list", self.view, self.rolling(0.12 if busy else 1.0), lambda img: self.roll(img, self._sheet()))]


ALL = (Camera, Ai, Zoo, Agent, Attitude, Track, System, Voice, Data, Settings)
