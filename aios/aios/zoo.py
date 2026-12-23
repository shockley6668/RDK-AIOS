"""Model Zoo：D-Robotics 官方 X5 模型库里的算法。示例代码随 aios 装好，模型用到时再下载，装好就能用相机实时跑。"""
import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request

from . import config, lang
from .caps import P, cap
from .lang import tr

ROOT = os.path.dirname(os.path.abspath(__file__)) + "/modelzoo"
STORE = config._path("AIOS_ZOO", "/var/lib/aios-zoo")          # 只有 root 能写
BASE = "https://archive.d-robotics.cc/downloads/rdk_model_zoo/rdk_x5/"
with open(ROOT + "/catalog.json", encoding="utf-8") as _f:
    CATALOG = {m["id"]: m for m in json.load(_f)}
_lock = threading.Lock()


def about(m):
    """名字、类别、说明，按当前语言。"""
    return {k: tr(m[k]) for k in ("name", "kind", "note")}


def path(f):
    return f"{STORE}/{os.path.basename(f['path'])}"


def ready(m):
    return all(os.path.isfile(path(f)) for f in m["files"])


def command(m, out):
    """(工作目录, 脚本, 参数)。示例用相对路径找公共代码，所以工作目录必须是脚本所在的目录。"""
    here = f"{ROOT}/samples/vision/{m['sample']}/runtime/python"
    save = out if m.get("out") == "--output" and m["kind"] == "深度" else out + "/out.jpg"
    args = [m.get("image", "--test-img"), here + "/main.py", m.get("out", "--img-save-path"), save, *m["args"]]
    for flag, f in zip(m["flags"], m["files"]):
        args += [flag, path(f)]
    return here, here + "/main.py", args


def _state(**kw):
    from .live import clear, save
    save("zoo", **kw) if kw else clear("zoo")


def _fetch(f, moved):
    """下载一个文件，核对大小和校验值后才改成正式的名字。"""
    tmp, h = path(f) + ".part", hashlib.sha256()
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + f["path"], headers={"User-Agent": "aios"}), timeout=30) as r, open(tmp, "wb") as o:
            while block := r.read(1 << 18):
                o.write(block)
                h.update(block)
                moved(len(block))
        if os.path.getsize(tmp) != f["size"] or f["sha256"] and h.hexdigest() != f["sha256"]:
            raise ValueError(tr("{} 下载不完整，或和登记的不一样，没有安装", os.path.basename(f['path'])))
        os.replace(tmp, path(f))
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ValueError(tr("下载 {} 失败：{}。检查网络后重试", os.path.basename(f['path']), getattr(e, 'reason', e))) from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _install(m):
    todo = [f for f in m["files"] if not os.path.isfile(path(f))]
    size, got, last = sum(f["size"] for f in todo) or 1, 0, 0.0
    if shutil.disk_usage(STORE).free < size + (500 << 20):
        raise ValueError(tr("磁盘快满了，{} 要 {:.0f} MB", tr(m['name']), size / 1e6))

    def moved(n):
        nonlocal got, last
        got += n
        if time.monotonic() - last > 0.2:
            last = time.monotonic()
            _state(status="downloading", model=m["id"], name=tr(m["name"]), progress=round(got / size, 3))
    moved(0)
    for f in todo:
        _fetch(f, moved)


@cap("zoo.list", "read", "Model Zoo 里有哪些视觉算法、做什么用、模型多大、装了没有",
     kind=P("string", "只看这一类，例如 目标检测", optional=True))
def zoo_list(kind):
    return [{"model": m["id"], **about(m), "ready": ready(m),
             "size_mb": round(sum(f["size"] for f in m["files"]) / 1e6, 1)} for m in CATALOG.values() if kind is None or lang.source(kind) == m["kind"]]


@cap("zoo.get", "control", "从官方地址下载 Model Zoo 的模型；装好后用 vision start 就能实时跑",
     model=P("string", "算法名，见 zoo list；all 是全部装上，约 360 MB"))
def zoo_get(model):
    if model != "all" and model not in CATALOG:
        raise ValueError(tr("Model Zoo 里没有 {}；用 aios zoo list 看有哪些", model))
    want = [m for m in ([CATALOG[model]] if model != "all" else CATALOG.values()) if not ready(m)]
    if not want:
        return tr("已经装好了")
    if not _lock.acquire(blocking=False):
        raise ValueError(tr("正在下载别的模型，等它装完再试"))
    try:
        os.makedirs(STORE, exist_ok=True)
        for m in want:
            _install(m)
        return tr("已装好 {}", tr(want[0]['name'])) if len(want) == 1 else tr("已装好 {} 个模型", len(want))
    finally:
        _state()
        _lock.release()


@cap("zoo.remove", "control", "删掉一个已下载的模型，腾出空间；以后还能重新下载", model=P("string", "算法名"))
def zoo_remove(model):
    if model not in CATALOG:
        raise ValueError(tr("Model Zoo 里没有 {}", model))
    for f in CATALOG[model]["files"]:
        if os.path.isfile(path(f)):
            os.unlink(path(f))
    return tr("已删除 {}", tr(CATALOG[model]['name']))
