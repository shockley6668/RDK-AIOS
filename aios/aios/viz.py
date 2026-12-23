"""把算法结果推到屏上。只依赖标准库，复制这一个文件也能用。

    from aios.viz import Viz
    v = Viz("PID 调参")
    v.plot("误差", kp=err, ki=integ)          # 每次调用追加一个点
    v.value("帧率", 28.4, "fps")
    v.path("轨迹", x, y)                      # 二维轨迹，按米画等比例坐标
    v.bars("分类", {"猫": 0.92, "狗": 0.05})
    v.image("检测", frame, boxes=[(x0, y0, x1, y1, "person 0.9")])
    v.text("状态", "已收敛")

发送走 Unix 数据报，从不阻塞：界面没开或来不及画时直接丢帧，不会拖慢你的算法。
"""
import json
import math
import os
import socket
import threading
import time
from collections import OrderedDict, deque

SOCK = os.environ.get("AIOS_VIZ_SOCK", "/run/aios/viz.sock")
MAX_W, MAX_H = 320, 240


class Viz:
    def __init__(self, app="Algorithm", sock=SOCK):
        self.app, self.addr = str(app)[:24], sock
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.s.setblocking(False)
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 19)

    def _send(self, kind, key, payload=b"", **body):
        head = json.dumps({"app": self.app, "t": kind, "k": str(key)[:24], **body},
                          ensure_ascii=False).encode()
        try:
            self.s.sendto(head + b"\n" + payload, self.addr)
            return True
        except OSError:
            return False

    def plot(self, key, value=None, **series):
        if value is not None:
            series = {str(key): value, **series}
        return self._send("plot", key, v={k: float(x) for k, x in series.items()})

    def value(self, key, value, unit=""):
        return self._send("value", key, v=float(value), u=str(unit)[:8])

    def path(self, key, x, y):
        return self._send("path", key, v=[float(x), float(y)])

    def bars(self, key, values):
        return self._send("bars", key, v={str(k): float(x) for k, x in values.items()})

    def text(self, key, text):
        return self._send("text", key, v=str(text)[:400])

    def image(self, key, array, boxes=(), bgr=False):
        """array：numpy uint8，形状 (H,W) 或 (H,W,3)。OpenCV 的图传 bgr=True。

        大图按整数步长抽样到 320x240 以内；boxes 用原图坐标。
        """
        h, w = array.shape[:2]
        step = max(1, math.ceil(w / MAX_W), math.ceil(h / MAX_H))
        small = array[::step, ::step]
        if small.ndim == 3 and bgr:
            small = small[:, :, ::-1]
        h, w = small.shape[:2]
        bx = [[float(c) / step for c in b[:4]] + [str(b[4])[:24] if len(b) > 4 else ""]
              for b in list(boxes)[:32]]
        return self._send("image", key, small.tobytes(), w=w, h=h,
                          c=1 if small.ndim == 2 else 3, boxes=bx)

    def clear(self):
        return self._send("clear", "")


# ---------------------------------------------------------------- 接收端
def _num(x):
    x = float(x)
    if not math.isfinite(x):
        raise ValueError("not a finite number")
    return x


class Store(threading.Thread):
    """aiosd 里的接收线程。推来的内容都当不可信数据校验。"""
    MAX_PANELS, MAX_SERIES, KEEP = 24, 6, 300

    def __init__(self, sock=SOCK):
        super().__init__(daemon=True, name="viz")
        self.sock, self.lock = sock, threading.Lock()
        self.panels = OrderedDict()
        self.version, self.dropped = 0, 0

    def run(self):
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        s.bind(self.sock)
        os.chmod(self.sock, 0o660)
        while True:
            data = s.recv(1 << 19)
            try:
                self.handle(data)
            except (ValueError, KeyError, TypeError, AttributeError):
                self.dropped += 1

    def handle(self, data):
        head, _, payload = data.partition(b"\n")
        m = json.loads(head)
        app, kind, key = str(m["app"])[:24], m["t"], str(m["k"])[:24]
        now = time.monotonic()
        with self.lock:
            if kind == "clear":
                for k in [k for k in self.panels if k[0] == app]:
                    del self.panels[k]
                self.version += 1
                return
            v = m.get("v")
            if kind == "plot":
                v = {str(k)[:16]: _num(x) for k, x in list(v.items())[:self.MAX_SERIES]}
            elif kind == "value":
                v = (_num(v), str(m.get("u", ""))[:8])
            elif kind == "path":
                v = (_num(v[0]), _num(v[1]))
            elif kind == "bars":
                v = {str(k)[:16]: _num(x) for k, x in list(v.items())[:8]}
            elif kind == "text":
                v = str(v)[:400]
            elif kind == "image":
                w, h, c = int(m["w"]), int(m["h"]), int(m["c"])
                if not (0 < w <= MAX_W and 0 < h <= MAX_H and c in (1, 3)
                        and len(payload) == w * h * c):
                    raise ValueError("image size does not match the data")
                boxes = [[_num(x) for x in b[:4]] + [str(b[4])[:24]]
                         for b in list(m.get("boxes", []))[:32]]
                v = (w, h, c, payload, boxes)
            else:
                raise ValueError("unknown type")
            p = self.panels.get((app, key))
            if p is None or p["type"] != kind:
                if p is None and len(self.panels) >= self.MAX_PANELS:
                    raise ValueError("too many panels")
                p = self.panels[(app, key)] = {"type": kind, "app": app, "key": key, "n": 0,
                                               "data": None, "times": deque(maxlen=60)}
                self.version += 1
            if kind == "plot":
                d = p["data"] = p["data"] or OrderedDict()
                for k, x in v.items():
                    if k in d or len(d) < self.MAX_SERIES:
                        d.setdefault(k, deque(maxlen=self.KEEP)).append(x)
            elif kind == "path":
                p["data"] = p["data"] or deque(maxlen=2000)
                p["data"].append(v)
            else:
                p["data"] = v
            p["n"] += 1
            p["times"].append(now)

    @staticmethod
    def rate(p):
        t = p["times"]
        if len(t) < 2 or t[-1] == t[0]:
            return 0.0
        if time.monotonic() - t[-1] > 2:
            return 0.0
        return (len(t) - 1) / (t[-1] - t[0])

    def summary(self, name=None, points=60):
        """给 AI 看的数值摘要：序列给统计量和抽样点，图像只给尺寸和框。"""
        out = []
        with self.lock:
            for p in self.panels.values():
                if name and name not in (p["key"], p["app"]):
                    continue
                d, e = p["data"], {"app": p["app"], "panel": p["key"], "type": p["type"],
                                   "updates": p["n"], "rate_hz": round(self.rate(p), 1)}
                if p["type"] == "plot":
                    e["series"] = {}
                    for k, s in d.items():
                        s = list(s)
                        m = sum(s) / len(s)
                        e["series"][k] = {
                            "last": s[-1], "min": min(s), "max": max(s), "mean": m,
                            "std": math.sqrt(sum((x - m) ** 2 for x in s) / len(s)),
                            "points": [round(x, 6) for x in s[::max(1, len(s) // points)]]}
                elif p["type"] == "path":
                    s = list(d)
                    e["points"] = s[::max(1, len(s) // points)]
                elif p["type"] == "image":
                    e["size"], e["boxes"] = [d[0], d[1]], d[4]
                elif p["type"] == "value":
                    e["value"], e["unit"] = d
                else:
                    e["value"] = d
                out.append(e)
        return out


def demo(seconds=60, tr=str):
    """没有自己的算法时看看效果：一个二阶系统的阶跃响应加圆形轨迹。tr 用来翻译名字。"""
    v, pos, vel, t0 = Viz(tr("示例")), 0.0, 0.0, time.monotonic()
    while time.monotonic() - t0 < seconds:
        t = time.monotonic() - t0
        ref = 1.0 if int(t / 3) % 2 else 0.0
        vel += (60 * (ref - pos) - 5 * vel) * 0.02
        pos += vel * 0.02
        v.plot(tr("阶跃响应"), **{tr("目标"): ref, tr("实际"): pos})
        v.value(tr("误差"), ref - pos)
        v.path(tr("轨迹"), math.cos(t) * (1 + pos / 4), math.sin(t) * (1 + pos / 4))
        time.sleep(0.02)


if __name__ == "__main__":
    demo()
