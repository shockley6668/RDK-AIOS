"""主页第二屏：仿 visionOS 的主视图。圆形图标错开排，图案浮在底上，板子一歪前后两层就错开。

最上面一排是连着的 AI 工具，外圈的光说明它在忙、在等人还是做完了；下面是应用。
"""
from PIL import ImageDraw

from .draw import AMBER, BLUE, GREEN, RED, TEXT, W, bubble, disc, fit, font, glass, halo, mix, round_face
from .lang import tr
from .ui import Hot, center

AGENTS = (0, 0, W, 114)                    # 一排 AI 工具占的地方
APPS = (0, 114, W, 296)
HINT = (74, 22, 406, 82)
COLORS = {"waiting": AMBER, "working": BLUE, "error": RED, "done": GREEN, "idle": TEXT}


def ago(s):
    return tr("刚刚") if s < 60 else tr("{} 分钟", s // 60) if s < 3600 else tr("{} 小时", s // 3600)


def rows(n):
    """n 个图标排成一行或两行，行与行错开半格。返回每个的中心 x 和第几行。"""
    if n <= 5:
        return [(W / 2 + (i - (n - 1) / 2) * 92, 0) for i in range(n)]
    top = (n + 1) // 2
    pitch = min(92, (W - 14) / (top + (0.5 if n % 2 == 0 else 0)))
    shift = pitch / 4 if n % 2 == 0 else 0                 # 两行一样多时，各往一边挪四分之一格
    return [(W / 2 + (i - (top - 1) / 2) * pitch - shift, 0) for i in range(top)] + \
           [(W / 2 + (i - (n - top - 1) / 2) * pitch + shift, 1) for i in range(n - top)]


class HomeView:
    BIG, SMALL = 62, 58                    # AI 工具和应用图标的直径

    def __init__(self, ui):
        self.ui, self.rest, self.shift = ui, None, (0, 0)

    def agents(self):
        return self.ui.agents.list() if self.ui.agents else []

    # ---- 放在哪里 ----
    def _apps(self):
        names, r = self.ui.pages()[1:], self.SMALL / 2
        spots = rows(len(names))
        two = spots[-1][1]
        out = []
        for a, (x, row) in zip(names, spots):
            y = (152 if two else 196) + row * 90
            out.append(Hot((x - r, y - r, x + r, y + r), a, self._go(a, (x - r, y - r, x + r, y + r)), a))
        return out

    def _tools(self, found):
        r, n = self.BIG / 2, min(4, len(found))
        return [Hot((x - r, 11, x + r, 11 + 2 * r), "agent:" + a["id"], self._go("Agent", (x - r, 11, x + r, 11 + 2 * r)), "Agent")
                for a, x in zip(found, (W / 2 + (i - (n - 1) / 2) * 114 for i in range(n)))]

    def _go(self, name, box):
        return lambda: self.ui._open(name, box)

    def hots(self):
        found = self.agents()
        return self._apps() + (self._tools(found) or [Hot(HINT, "怎么连", self._go("Agent", HINT), "Agent")])

    def look(self, hot):
        """放大成窗口时用的图：(方图, 圆角)；没有的话返回 None，由界面从画面上截。"""
        if hot.name == "怎么连":
            return None
        a = next((a for a in self.agents() if "agent:" + a["id"] == hot.name), None)
        return round_face(a["name"] if a else hot.app), (hot.box[2] - hot.box[0]) / 2

    # ---- 画 ----
    def _tip(self):
        """板子比刚才歪了多少，换成图案错开几个半像素。慢慢把现在的角度当成正的。"""
        im = self.ui.imu
        if not im.source or im.fault():
            return 0, 0
        _, side, lean = im.level()
        if self.rest is None or abs(side - self.rest[0]) + abs(lean - self.rest[1]) > 90:
            self.rest = side, lean
        a, b = side - self.rest[0], lean - self.rest[1]
        self.rest = self.rest[0] + a * 0.06, self.rest[1] + b * 0.06
        return tuple(max(-9, min(9, round(v * 0.7))) if abs(v) > 0.8 else 0 for v in (-a, b))

    def regions(self):
        busy = any(a["state"] in ("working", "waiting") for a in self.agents())
        tip = self._tip()
        moved, self.shift = tip != self.shift, tip
        return [("agents", AGENTS, 0.1 if busy else 1.0, self._draw_agents), ("apps", APPS, 0.0001 if moved else 5.0, self._draw_apps)]

    def _draw_apps(self, img, skip=None):
        u = self.ui
        for h in self._apps():
            x, y = (h.box[0] + h.box[2]) / 2, (h.box[1] + h.box[3]) / 2
            if h.box != skip:
                self.put(img, bubble(h.app, self.SMALL, *self.shift), x, y)
                if h.app == "AI" and u.chat["busy"]:
                    self.put(img, halo(self.SMALL, BLUE, int(u.beat() * 14) % 24), x, y)
            center(img, tr(h.name), y + self.SMALL / 2 + 14, 12, kind="b", x=x)

    def _draw_agents(self, img, skip=None):
        found = self.agents()
        if not found:
            glass(img, HINT, 30)
            center(img, tr("还没有 AI 工具连上来"), 48, 15, kind="b")
            center(img, tr("点这里，看看对它说哪句话"), 68, 12, alpha=0.7)
            return
        for a, h in zip(found, self._tools(found)):
            x, y, col = (h.box[0] + h.box[2]) / 2, (h.box[1] + h.box[3]) / 2, COLORS[a["state"]]
            if h.box != skip:
                self.put(img, bubble(a["name"], self.BIG, *self.shift), x, y)
                t = self.ui.beat()
                ring = {"working": lambda: halo(self.BIG, col, int(t * 14) % 24), "waiting": lambda: halo(self.BIG, col, None, (1.0, 0.8, 0.55, 0.35, 0.55, 0.8)[int(t * 7) % 6]),
                        "idle": lambda: halo(self.BIG, col, None, 0.3)}.get(a["state"], lambda: halo(self.BIG, col))()
                self.put(img, ring, x, y)
                if a["state"] in ("waiting", "done", "error"):
                    self.badge(img, x + 24, y + 24, a["state"])
            more = f" +{len(found) - 4}" if len(found) > 4 and h.box[2] > 400 else ""
            center(img, fit(a["name"], font(12, "b"), 104) + more, 95, 12, kind="b", x=x)
            line = {"working": a["text"] or tr("在忙"), "waiting": a["text"] or tr("在等你"), "done": tr("做完了 · {}", ago(a['seconds'])), "error": a["text"] or tr("出错了"), "idle": a["text"] or tr("已连接")}[a["state"]]
            center(img, fit(line, font(11, "b"), 110), 110, 11, mix(col, TEXT, 0.5), "b", x, 0.65 if a["state"] == "idle" else 1.0)

    @staticmethod
    def put(img, im, x, y):
        img.paste(im, (round(x - im.width / 2), round(y - im.height / 2)), im)

    @staticmethod
    def badge(img, x, y, state):
        disc(img, x, y, 10, (0, 0, 0))
        disc(img, x, y, 8.5, COLORS[state])
        if state == "done":
            ImageDraw.Draw(img).line((x - 4, y, x - 1, y + 3, x + 4, y - 3), fill=(0, 0, 0), width=2, joint="curve")
        else:
            center(img, "!", y + 5, 14, (0, 0, 0), "n", x)

    def pressed(self, img, hot):
        """按住时图标往前浮：变大，两层错得更开。返回要送的范围。"""
        x, y = (hot.box[0] + hot.box[2]) / 2, (hot.box[1] + hot.box[3]) / 2
        a = next((a for a in self.agents() if "agent:" + a["id"] == hot.name), None)
        size = round((hot.box[2] - hot.box[0]) * 1.1)
        im = bubble(a["name"] if a else hot.app, size, 0, -5)
        self.put(img, im, x, y)
        return max(0, round(x - im.width / 2)), max(0, round(y - im.height / 2)), min(W, round(x + im.width / 2)), round(y + im.height / 2)

    def shelf(self, wall):
        for i in (0, 1):
            disc(wall, W / 2 - 6 + i * 12, 308, 2.5, TEXT, 1.0 if i else 0.35)
        return wall

    def under(self, wall, box):
        """有一个图标飞走以后剩下的画面。"""
        self._draw_agents(wall, box) if box[1] < APPS[1] and box != HINT else self.agents() and self._draw_agents(wall)
        self._draw_apps(wall, box)
        return wall
