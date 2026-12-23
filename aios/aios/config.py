"""配置全部来自环境变量，板子上写在 /etc/aios/aios.env。"""
import json
import os


def _path(name, default):
    return os.environ.get(name, default)


ROOT = _path("AIOS_SYSROOT", "")          # 测试时指向假的 /sys、/dev 树
SOCK = _path("AIOS_SOCK", "/run/aios/aios.sock")
VIZ_SOCK = _path("AIOS_VIZ_SOCK", "/run/aios/viz.sock")
HW_SOCK = _path("AIOS_HW_SOCK", "/run/aios-hw/hw.sock")
EXEC_SOCK = _path("AIOS_EXEC_SOCK", "/run/aios-exec/exec.sock")
STATE = _path("AIOS_STATE", "/var/lib/aios")
LIVE = _path("AIOS_LIVE", "/run/aios-hw")   # 实时视觉和语音的状态，在内存盘上
MODEL = _path("AIOS_MODEL", "claude-opus-5-6")
FONT = _path("AIOS_FONT", "")               # 默认依次找思源黑体、文泉驿
SIM = os.environ.get("AIOS_SIM") == "1"   # 没有板子时用模拟 IMU 看界面


def _flip():
    """aios screen rotate 存下的方向优先，没有就看安装时的设置。"""
    try:
        with open(STATE + "/screen.json") as f:
            return json.load(f)["flip"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return os.environ.get("AIOS_FLIP") == "1"


FLIP = _flip()                            # 屏幕倒着装时，画面和触摸整体转 180 度
# 这些组的控制类命令允许 AI 不经批准直接执行，例如 "gpio,pwm"；默认都要批准
ALLOW = set(filter(None, _path("AIOS_ALLOW", "").replace(" ", "").split(",")))


def has_key():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def sys(path):
    return ROOT + path


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return default
