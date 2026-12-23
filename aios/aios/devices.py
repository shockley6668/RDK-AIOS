"""插拔设备的枚举：相机、麦克风、扬声器。只读 /sys 和 /proc，谁都能调用。"""
import glob
import os
import re

from . import config
from .lang import tr


def cameras():
    """USB 相机。一台相机会有多个 video 节点，index 为 0 的那个才出图。"""
    out = []
    for d in glob.glob(config.sys("/sys/class/video4linux/video*")):
        if config.read(d + "/index") == "0" and "/usb" in os.path.realpath(d + "/device"):
            out.append({"dev": "/dev/" + os.path.basename(d), "name": config.read(d + "/name", tr("USB 相机"))})
    return sorted(out, key=lambda c: int(re.sub(r"\D", "", c["dev"])))


def sound():
    """声卡。返回 {"mics": [...], "speakers": [...]}，USB 的排在前面，第一个就是默认用的。"""
    mics, speakers = [], []
    text = config.read(config.sys("/proc/asound/cards"), "")
    for n, name in re.findall(r"^\s*(\d+) \[[^\]]*\]: [^\n]*? - ([^\n]*)", text, re.M):
        base = config.sys(f"/proc/asound/card{n}")
        usb = os.path.exists(base + "/usbid")
        for kind, out in (("c", mics), ("p", speakers)):
            for p in sorted(glob.glob(f"{base}/pcm*{kind}")):
                out.append({"dev": f"plughw:{n},{os.path.basename(p)[3:-1]}", "name": name.strip(), "usb": usb})
    key = lambda d: not d["usb"]
    return {"mics": sorted(mics, key=key), "speakers": sorted(speakers, key=key)}


def snapshot():
    return {"cameras": cameras(), **sound()}


def changes(old, new):
    """两次枚举之间插上和拔掉了什么：[(种类, 是否插上, 设备)]。"""
    out = []
    for kind in ("cameras", "mics", "speakers"):
        a, b = ({(d["dev"], d["name"]): d for d in s[kind]} for s in (old, new))
        out += [(kind, True, b[k]) for k in b.keys() - a.keys()] + [(kind, False, a[k]) for k in a.keys() - b.keys()]
    return out
