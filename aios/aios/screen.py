"""屏幕和触摸，直接用内核接口：DRM 只送变化的矩形，触摸读 input 事件。不经过 X11、浏览器或桌面。"""
import ctypes
import fcntl
import glob
import mmap
import os
import select
import struct
import threading
import time

import numpy as np

from . import config
from .imu import EVENT, find_event
from .lang import tr

W, H = 480, 320                            # 横屏
_B = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], np.uint8)
_DITHER = [np.tile(_B >> s, (H // 4 + 2, W // 4 + 2)) for s in (1, 2, 1)]


def snap(r, g, b):
    """挑离得最近、屏上能准确显示的颜色，纯色块就不会出现抖动纹。"""
    def near(v, s, step):
        return min((x for x in range(256) if (x - (x >> s)) % step == 0), key=lambda x: abs(x - v))
    return near(r, 5, 8), near(g, 6, 4), near(b, 5, 8)


def rgb565(img, x=0, y=0):
    """转成屏的 16 位色。渐变用有序抖动，看不出色带；花纹跟着屏幕坐标走，局部重画接得上。"""
    a = np.asarray(img)
    h, w = a.shape[:2]
    r, g, b = (a[..., i] - (a[..., i] >> s) + _DITHER[i][y % 4:y % 4 + h, x % 4:x % 4 + w] for i, s in enumerate((5, 6, 5)))
    return (r >> 3).astype(np.uint16) << 11 | (g >> 2).astype(np.uint16) << 5 | b >> 3


def cuts(diff, gap=9000, most=8):
    """把变化的像素圈成几个矩形。每多传一次要多花约 5 毫秒，相当于 9000 像素，省不下这么多就不拆。"""
    out, todo = [], [(0, 0, diff.shape[1], diff.shape[0])]
    while todo:
        x0, y0, x1, y1 = todo.pop()
        part = diff[y0:y1, x0:x1]
        rows, cols = np.flatnonzero(part.any(1)), np.flatnonzero(part.any(0))
        if not len(rows):
            continue
        x0, x1, y0, y1 = x0 + cols[0], x0 + cols[-1] + 1, y0 + rows[0], y0 + rows[-1] + 1
        best = None
        if len(out) + len(todo) + 1 < most:
            for idx, other, axis in ((rows, x1 - x0, 1), (cols, y1 - y0, 0)):
                if len(idx) > 1:
                    d = np.diff(idx)
                    i = int(d.argmax())
                    saved = (int(d[i]) - 1) * other
                    if saved > gap and (best is None or saved > best[0]):
                        best = saved, axis, int(idx[i] - idx[0]) + 1, int(idx[i + 1] - idx[0])
        if best is None:
            out.append((int(x0), int(y0), int(x1), int(y1)))
        elif best[1]:
            todo += [(x0, y0, x1, y0 + best[2]), (x0, y0 + best[3], x1, y1)]
        else:
            todo += [(x0, y0, x0 + best[2], y1), (x0 + best[3], y0, x1, y1)]
    return out


class Drm:
    """微雪屏的 DRM 设备。push 等数据真正送到屏上才返回，不会越积越多。"""

    def __init__(self):
        for card in sorted(glob.glob(config.sys("/sys/class/drm/card[0-9]*"))):
            if os.path.basename(os.path.realpath(card + "/device/driver")).startswith("panel-mipi-dbi"):
                break
        else:
            raise OSError(tr("没有找到微雪屏（驱动没加载，或 overlay 没生效）"))
        # 屏还归桌面管的时候，画了看不见，触摸却照样收得到，会误点到看不见的按钮。所以要先确认屏是我们的
        if "ID_SEAT=seat-aios" not in config.read(config.sys(f"/run/udev/data/c{config.read(card + '/dev')}"), ""):
            raise OSError(tr("屏幕还归桌面使用；运行 sudo ./install.sh --screen 并重启后由 aios 接管"))
        self.fd = os.open(config.sys("/dev/dri/" + os.path.basename(card)), os.O_RDWR | os.O_CLOEXEC)
        try:
            self._setup()
        except Exception:
            os.close(self.fd)
            raise
        self.name = "DRM 16bpp"

    def _io(self, nr, fmt, *args):
        b = bytearray(struct.pack(fmt, *args))
        fcntl.ioctl(self.fd, 3 << 30 | len(b) << 16 | 0x64 << 8 | nr, b)
        return struct.unpack(fmt, b)

    def _setup(self):
        at = ctypes.addressof
        n = self._io(0xA0, "4Q8I", *[0] * 12)                          # GETRESOURCES：先问数量，再取编号
        crtc, conn = (ctypes.c_uint32 * n[5])(), (ctypes.c_uint32 * n[6])()
        self._io(0xA0, "4Q8I", 0, at(crtc), at(conn), 0, 0, n[5], n[6], *[0] * 5)
        n = self._io(0xA7, "4Q12I", *[0] * 8, conn[0], *[0] * 7)       # GETCONNECTOR
        modes = ctypes.create_string_buffer(68 * max(1, n[4]))
        self._io(0xA7, "4Q12I", 0, at(modes), 0, 0, n[4], 0, 0, 0, conn[0], *[0] * 7)
        w, h = struct.unpack_from("<4xH8xH", modes.raw)
        if (w, h) != (W, H):
            raise OSError(tr("屏幕是 {}x{}，需要 {}x{} 横屏", w, h, W, H))
        _, _, _, _, handle, pitch, size = self._io(0xB2, "6IQ", H, W, 16, 0, 0, 0, 0)          # CREATE_DUMB
        self.id = self._io(0xAE, "7I", 0, W, H, pitch, 16, 16, handle)[0]                       # ADDFB
        self.mem = mmap.mmap(self.fd, size, offset=self._io(0xB3, "2IQ", handle, 0, 0)[2])      # MAP_DUMB
        self.px = np.frombuffer(self.mem, np.uint16).reshape(-1, pitch // 2)[:H, :W]
        self.px[:] = 0
        self.old = np.zeros((H, W), np.uint16)
        one = (ctypes.c_uint32 * 1)(conn[0])
        self._io(0xA2, "Q7I68s", at(one), 1, crtc[0], self.id, 0, 0, 0, 1, modes.raw[:68])      # SETCRTC

    def push(self, img, box):
        """把 box 里真正变化的部分送到屏上，返回送了多少像素。"""
        x0, y0, x1, y1 = box
        new = rgb565(img.crop(box), x0, y0)
        if config.FLIP:
            new, x0, y0 = new[::-1, ::-1], W - x1, H - y1
        old, sent = self.old[y0:y0 + new.shape[0], x0:x0 + new.shape[1]], 0
        for a, b, c, d in cuts(new != old):
            self.px[y0 + b:y0 + d, x0 + a:x0 + c] = old[b:d, a:c] = new[b:d, a:c]
            clip = (ctypes.c_uint16 * 4)(x0 + a, y0 + b, x0 + c, y0 + d)
            self._io(0xB1, "4IQ", self.id, 0, 0, 1, ctypes.addressof(clip))                    # DIRTYFB
            sent += (c - a) * (d - b)
        return sent


class Touch(threading.Thread):
    """GT911：把触摸事件变成 (类型, x, y, 时间)，类型为 down / move / up，坐标是芯片原始值。"""

    def __init__(self, on_event):
        super().__init__(daemon=True, name="touch")
        self.on_event, self.present = on_event, False

    def run(self):
        while True:
            dev = find_event("Goodix Capacitive TouchScreen")
            try:
                if dev:
                    self._loop(dev)
            except OSError:
                pass
            self.present = False
            time.sleep(2)

    def _loop(self, dev):
        fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
        try:
            self.present = True
            parser = TouchParser()
            while True:
                select.select([fd], [], [])
                for e in parser.feed(EVENT.iter_unpack(os.read(fd, EVENT.size * 64))):
                    self.on_event(*e, time.monotonic())
        finally:
            os.close(fd)


def touch_map(px, py, cal):
    """触摸芯片按竖屏 320x480 报坐标，换到横屏。两个轴是否反向各板不一，由 cal 决定，校准时测出来。"""
    return W - 1 - py if cal[0] else py, H - 1 - px if cal[1] else px


def touch_match(px, py, target):
    """点了 target 附近时，返回能解释这次触摸的方向；四种方向得到的点相距很远，不会混淆。"""
    for cal in ((True, False), (False, True), (False, False), (True, True)):
        x, y = touch_map(px, py, cal)
        if abs(x - target[0]) < 45 and abs(y - target[1]) < 45:
            return cal


class TouchParser:
    def __init__(self):
        self.x = self.y = 0
        self.down = self.was = False
        self.slot = 0

    def feed(self, events):
        for _, _, etype, code, val in events:
            if etype == 3 and code == 0x2F:        # ABS_MT_SLOT
                self.slot = val
            elif etype == 3 and code == 0x35 and self.slot == 0:
                self.x = val
            elif etype == 3 and code == 0x36 and self.slot == 0:
                self.y = val
            elif etype == 1 and code == 0x14A:     # BTN_TOUCH
                self.down = bool(val)
            elif etype == 0 and code == 0:
                if self.down:
                    yield ("move" if self.was else "down"), self.x, self.y
                elif self.was:
                    yield "up", self.x, self.y
                self.was = self.down
