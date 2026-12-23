"""界面语言。代码里直接写中文，tr() 按当前语言换成 en.py 里对照的英文。默认英文。

选了哪种存在状态目录的 lang.json 里，aiosd、aios-hwd 和命令行各自去看，切换后都不用重启。
页面、图标、算法类别在代码里一直用中文名当标识，只在显示时翻译。
"""
import json
import os
import re
import threading
import time
from contextlib import contextmanager

from . import config
from .en import TEXT

LANGS = {"en": "English", "zh": "中文"}
CJK = re.compile("[\u4e00-\u9fff]")
_seen, _own = {"until": -1.0, "lang": "en"}, threading.local()


def refresh():
    """重新看一眼选了哪种语言。没选过时看环境变量 AIOS_LANG，都没有就是英文。"""
    try:
        with open(config.STATE + "/lang.json") as f:
            v = json.load(f)["lang"]
    except (OSError, ValueError, KeyError, TypeError):
        v = os.environ.get("AIOS_LANG")
    _seen.update(until=time.monotonic() + 1, lang=v if v in LANGS else "en")


def now():
    """当前语言。画面上每个字都要问，所以最多每秒读一次文件。"""
    if own := getattr(_own, "lang", None):
        return own
    if time.monotonic() > _seen["until"]:
        refresh()
    return _seen["lang"]


def choose(lang):
    """换语言并记住。"""
    tmp = config.STATE + "/lang.json.tmp"
    with open(tmp, "w") as f:
        json.dump({"lang": lang}, f)
    os.chmod(tmp, 0o644)                   # 命令行可能由别的用户运行，也要能读
    os.replace(tmp, config.STATE + "/lang.json")
    refresh()


@contextmanager
def using(lang):
    """这个线程里暂时用另一种语言，例如用提问的语言回答。lang 为空就不变。"""
    old, _own.lang = getattr(_own, "lang", None), lang or getattr(_own, "lang", None)
    try:
        yield
    finally:
        _own.lang = old


def spoken(text):
    """这句话是哪种语言；只有一两个缩写时看不出来，返回 None。"""
    return "zh" if CJK.search(text) else "en" if len(re.findall("[A-Za-z]+", text)) > 1 else None


def tr(text, *args):
    """中文原文换成当前语言。带参数时原文是 str.format 的模板。"""
    if now() == "en":
        text = TEXT.get(text, text)
    return text.format(*args) if args else text


_BACK = {}


def source(text):
    """tr() 反过来：英文名或中文名都换成代码里用的中文名，不分大小写；不认识的原样返回。"""
    if not _BACK:
        for zh, en in TEXT.items():
            _BACK.setdefault(en.casefold(), zh)
    return text if text in TEXT else _BACK.get(str(text).casefold(), text)
