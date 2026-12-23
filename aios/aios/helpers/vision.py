"""对着相机或视频实时跑官方示例里的算法。由 aios-hwd 用系统 Python 启动，工作目录是示例所在目录。

官方各示例的 main() 结构相同：建模型 → 读图 → 推理 → 后处理 → 画图 → 存图。这里把「建模型、读图、存图」
换成自己的，让 main() 每帧跑一遍而模型只加载一次，所以新的示例放进去就能实时跑，不用逐个适配。

Model Zoo 的示例也是这个结构，只是公共代码换了位置，参数由调用方给全。

用法：vision.py 示例脚本 视频源 输出目录 [传给示例的参数…]；示例脚本写 camera 就只送画面，不跑算法。
输出目录写 - 就只算视频源那一张图片，把找到的东西打印成一行 JSON。环境变量 AIOS_TASK 是对外显示的算法名。
"""
import contextlib
import importlib.util
import io
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import types

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../..")
from aios.lang import tr  # noqa: E402  只借这一个模块，用完把路径去掉，别让系统 Python 混进 aios 环境里的包
sys.path.pop(0)

W, H = 360, 270                            # 屏上取景框的大小，和相机一样是 4:3
script, source, out_dir, extra = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
module = os.path.splitext(os.path.basename(script))[0]
task = os.environ.get("AIOS_TASK", module)
ZOO = module == "main"                     # Model Zoo 的入口都叫 main.py，系统自带的示例各有各的名字


def put(name, data):
    """先写临时文件再改名，读的一方不会看到半帧。"""
    tmp = f"{out_dir}/.{name}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, f"{out_dir}/{name}")


def state(status, **kw):
    if out_dir == "-":
        return
    put("vision.json", json.dumps({"status": status, "task": task, "source": source, "time": time.time(), **kw},
                                  ensure_ascii=False).encode())


def fail(text):
    state("error", error=text)
    sys.exit(text)


class Source(threading.Thread):
    """一直取流，只保留最新一帧；推理慢的时候画面也不会越积越晚。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.live = source.startswith("/dev/")
        self.cap = cv2.VideoCapture(source, cv2.CAP_V4L2) if self.live else cv2.VideoCapture(source)
        if not self.cap.isOpened():
            fail(tr("打不开 {}", source))
        if self.live:
            self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.fresh, self.frame, self.dead = threading.Event(), None, False

    def run(self):
        period = 0 if self.live else 1 / (self.cap.get(cv2.CAP_PROP_FPS) or 25)
        bad = 0
        while bad < 20:
            ok, frame = self.cap.read()
            if ok:
                bad, self.frame = 0, frame
                self.fresh.set()
                time.sleep(period)
            elif self.live:
                bad += 1
                time.sleep(0.1)
            else:                          # 视频放完从头再来
                bad += 1
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        self.dead = True
        self.fresh.set()

    def next(self):
        self.fresh.wait(10)
        self.fresh.clear()
        if self.dead or self.frame is None:
            fail(tr("相机断开了") if self.live else tr("视频读不出来"))
        return self.frame.copy()


class Photo:
    def __init__(self):
        self.img = cv2.imread(source)
        if self.img is None:
            fail(tr("读不出图片 {}", source))

    def start(self):
        pass

    def next(self):
        return self.img.copy()


class Outset:
    """代替示例用到的 pyclipper：把文字框向外扩一圈。结果只拿去算最小外接矩形，所以用凸包就够。"""
    def AddPath(self, poly, *a):
        self.poly = np.asarray(poly, float)

    def Execute(self, d):
        a = np.linspace(0, 2 * np.pi, 32, endpoint=False)
        ring = d * np.stack([np.cos(a), np.sin(a)], 1)
        return [cv2.convexHull((self.poly[:, None] + ring[None]).reshape(-1, 2).round().astype(np.int32))[:, 0].tolist()]


def load():
    if ZOO:
        sys.modules.setdefault("pyclipper", types.SimpleNamespace(PyclipperOffset=Outset, JT_ROUND=1, ET_CLOSEDPOLYGON=0))
    sys.path.insert(0, os.path.dirname(script))
    name = "sample_main" if ZOO else module
    spec = importlib.util.spec_from_file_location(name, script)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def show(img):
    """缩到取景框大小写出去，返回宽高。"""
    k = min(W / img.shape[1], H / img.shape[0])
    w, h = round(img.shape[1] * k), round(img.shape[0] * k)
    put("vision.rgb", cv2.cvtColor(cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).tobytes())
    return w, h


def photo(img):
    """留一张没画框的原图，给看图问答用，不用和它抢相机。"""
    put("vision.jpg", cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes())


def camera(src):
    """只送画面。一秒 8 帧够看清，把 CPU 留给大模型。"""
    seq = 0
    while True:
        img = src.next()
        w, h = show(img)
        if seq % 3 == 0:
            photo(img)
        seq += 1
        state("running", seq=seq, w=w, h=h, fps=8, ms=0, found=[])
        time.sleep(0.12)


def main():
    signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
    state("loading")
    src = Photo() if out_dir == "-" else Source()
    src.start()
    if task == "camera":
        camera(src)
    mod = load()
    now = {"in": None, "out": None, "found": []}
    if not hasattr(mod, "main"):
        fail(tr("{} 的结构和官方示例不同，不能实时运行", task))
    models, names = {}, {}

    def once(cls):
        """main() 每帧都会新建模型，这里只在第一次真的建。"""
        def build(*a, **kw):
            if cls not in models:
                models[cls] = m = cls(*a, **kw)
                for fn in ("predict", "infer"):
                    if hasattr(m, fn):
                        setattr(m, fn, answer(getattr(m, fn)))
            return models[cls]
        return build

    def answer(fn):
        """有的示例算完只打印不画图，结果从返回值里取。"""
        def call(*a, **kw):
            r = fn(*a, **kw)
            if isinstance(r, tuple) and len(r) == 2 and len(r[1]) and isinstance(r[1][0], str):       # 文字识别：框和文字
                h, w = now["in"].shape[:2]
                now["found"] = [{"label": t, "score": 1.0, "box": rect(np.array(b).reshape(-1, 2), w, h)} for b, t in zip(*r)]
            elif isinstance(r, list) and r and isinstance(r[0], tuple) and len(r[0]) == 2 and names:   # 分类
                ranked(None, r, next(iter(names.values())))
            return r
        return call

    def rect(p, w, h):
        return [round(float(v), 4) for v in (p[:, 0].min() / w, p[:, 1].min() / h, p[:, 0].max() / w, p[:, 1].max() / h)]

    def boxes(image, xyxy, ids, scores, labels, *a, **kw):
        """框和文字由屏幕界面画，这里只记下来。"""
        h, w = image.shape[:2]
        name = lambda i: str(labels[i]) if i < len(labels) else str(i)
        now["found"] = [{"label": name(int(i)), "score": round(float(s), 3), "box": rect(np.array(b, float).reshape(2, 2), w, h)}
                        for b, i, s in zip(xyxy, ids, scores)][:60]
        return image

    def pose(image, xyxy, points, skeleton=(), limit=0.5, scores=None, *a, **kw):
        boxes(image, xyxy, np.zeros(len(xyxy), int), scores if scores is not None else np.ones(len(xyxy)), ["person"])
        for p in points:
            for i, j in np.asarray(skeleton) - 1:
                if p[i][2] >= limit and p[j][2] >= limit:
                    cv2.line(image, tuple(int(v) for v in p[i][:2]), tuple(int(v) for v in p[j][:2]), (255, 210, 100), 4, cv2.LINE_AA)
            for x, y, c in p:
                if c >= limit:
                    cv2.circle(image, (int(x), int(y)), 5, (255, 255, 255), -1, cv2.LINE_AA)
        return image

    def turned(image, rects, ids, scores, labels, *a, **kw):
        h, w = image.shape[:2]
        now["found"] = []
        for (cx, cy, bw, bh, r), i, s in zip(rects, ids, scores):
            p = cv2.boxPoints(((float(cx), float(cy)), (float(bw), float(bh)), float(r) * 57.29578))
            cv2.polylines(image, [p.astype(int)], True, (255, 210, 100), 3, cv2.LINE_AA)
            now["found"].append({"label": str(labels[int(i)]), "score": round(float(s), 3), "box": rect(p, w, h), "turned": True})
        return image

    def ranked(image, results, labels, *a, **kw):
        name = lambda i: str(labels.get(i, i) if isinstance(labels, dict) else labels[i])
        now["found"] = [{"label": name(int(i)).split(",")[0].strip(), "score": round(float(s), 3), "box": None} for i, s in results]
        return image

    def cached(fn):
        def read(path):
            if path not in names:
                names[path] = fn(path)
            return names[path]
        return read

    def write(path, img, *a):
        if not re.search("mask|overlay", os.path.basename(str(path))):
            now["out"] = img
        return True

    for k, c in list(vars(mod).items()):
        if isinstance(c, type) and any(hasattr(c, f) for f in ("predict", "infer", "forward")):
            setattr(mod, k, once(c))
    cv2.imread, cv2.imwrite, np.save = lambda *a, **k: now["in"], write, lambda *a, **k: None
    if ZOO:
        logging.disable(logging.INFO)      # 示例每帧都写日志
        sys.path.append(os.path.abspath("../../../../../"))
        import utils.py_utils.file_io as common
        import utils.py_utils.visualize as draw
        import utils.py_utils.inspect as info
        info.print_model_info = lambda *a, **k: None
        common.load_imagenet_labels = cached(common.load_imagenet_labels)
        draw.draw_pose, draw.draw_rotated_boxes, draw.draw_classification, draw.draw_cls_yolo26 = pose, turned, ranked, ranked
        if hasattr(mod, "draw_results"):   # YOLO-World 自己画，参数顺序也不同
            mod.draw_results = lambda image, xyxy, scores, ids, labels: boxes(image, xyxy, ids, scores, labels)
        if hasattr(mod, "draw_boxes_and_texts"):
            mod.draw_boxes_and_texts = lambda image, *a: image
        mod.sha256 = lambda *a: ""
        sys.argv = [script, *extra]
    else:
        import utils.common_utils as common
        import utils.draw_utils as draw
        common.print_model_info = lambda *a, **k: None
        sys.argv = [script, "--test-img", script, *extra]
    common.load_image, common.load_class_names, draw.draw_boxes = lambda *a, **k: now["in"], cached(common.load_class_names), boxes
    fps, last, seq, jpg = 0.0, None, 0, 0.0
    while True:
        now["in"], now["out"], now["found"] = src.next(), None, []
        raw = now["in"].copy()
        t0, text = time.monotonic(), io.StringIO()
        with contextlib.redirect_stdout(text):
            mod.main()
        ms = (time.monotonic() - t0) * 1000
        if not models:
            fail(text.getvalue().strip()[-300:] or tr("模型没有加载"))
        found = now["found"] or [{"label": a.split(",")[0].strip(), "score": float(b), "box": None}
                                 for a, b in re.findall(r"^(.+): (0\.\d+|1\.0+)$", text.getvalue(), re.M)]
        if out_dir == "-":
            print("\n" + json.dumps(found, ensure_ascii=False), flush=True)
            os._exit(0)
        img = now["out"] if now["out"] is not None else now["in"]
        if img.shape != raw.shape and img.ndim == 3:     # 有的示例按模型的正方形输入画图，还原成相机的比例
            img = cv2.resize(img, (raw.shape[1], raw.shape[0]))
        w, h = show(img)
        t = time.monotonic()
        if last and seq > 1:               # 第一帧含加载模型，不算进帧率
            fps = fps * 0.9 + 0.1 / (t - last) if fps else 1 / (t - last)
        last, seq = t, seq + 1
        if t - jpg > 1:
            jpg = t
            photo(raw)
        state("running", seq=seq, w=w, h=h, fps=round(fps, 1), ms=round(ms, 1), found=found)


try:
    main()
except SystemExit:
    raise
except Exception as e:
    state("error", error=f"{type(e).__name__}：{e}"[:300])
    raise
