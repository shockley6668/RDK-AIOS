"""系统状态与日志。"""
import glob
import os
import re
import shutil
import subprocess
import time

from . import config
from .lang import tr


class CpuMeter:
    def __init__(self):
        self.last = {}

    def sample(self):
        """各核占用率（0–100），和上一次调用之间的平均。"""
        out = []
        for line in config.read(config.sys("/proc/stat"), "").splitlines():
            if not re.match(r"cpu\d", line):
                continue
            name, *v = line.split()
            v = [int(x) for x in v[:8]]
            idle, total = v[3] + v[4], sum(v)
            p = self.last.get(name)
            self.last[name] = (idle, total)
            d = total - p[1] if p else 0
            out.append(round(100 * (1 - (idle - p[0]) / d), 1) if d > 0 else 0.0)
        return out


def bpu():
    out = []
    for p in sorted(glob.glob(config.sys("/sys/devices/system/bpu/bpu[0-9]*/ratio"))):
        try:
            out.append(int(config.read(p, "")))
        except ValueError:
            pass
    return out


def temps():
    out = {}
    for d in sorted(glob.glob(config.sys("/sys/class/thermal/thermal_zone*"))):
        try:
            out[config.read(d + "/type", os.path.basename(d))] = \
                round(int(config.read(d + "/temp", "")) / 1000, 1)
        except ValueError:
            pass
    return out


def memory():
    kv = dict(re.findall(r"(\w+):\s+(\d+) kB", config.read(config.sys("/proc/meminfo"), "")))
    total, avail = int(kv.get("MemTotal", 0)), int(kv.get("MemAvailable", 0))
    return {"total_mb": total // 1024, "used_mb": (total - avail) // 1024}


def addresses():
    try:
        r = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(re.findall(r"^\d+: (\S+)\s+inet (\S+?)/", r.stdout, re.M))


def status(meter):
    d = shutil.disk_usage("/")
    return {"kernel": os.uname().release, "uptime_s": int(float(
                config.read("/proc/uptime", "0").split()[0])),
            "load": list(os.getloadavg()), "cpu_percent": meter.sample(),
            "bpu_percent": bpu(), "temperature_c": temps(), "memory": memory(),
            "disk_free_gb": round(d.free / 1e9, 1), "ip": addresses(),
            "time": time.strftime("%Y-%m-%d %H:%M:%S")}


def logs(unit=None, priority="warning", lines=60, kernel=False):
    if unit and not re.fullmatch(r"[A-Za-z0-9@._:\\-]{1,80}", unit):
        raise ValueError(tr("服务名不合法"))
    if priority not in ("err", "warning", "notice", "info", "debug"):
        raise ValueError(tr("级别不合法"))
    cmd = ["journalctl", "--no-pager", "-o", "short-iso", "-b",
           "-p", priority, "-n", str(max(1, min(200, int(lines))))]
    if kernel:
        cmd.append("-k")
    elif unit:
        cmd.append("--unit=" + unit)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, errors="replace")
    return (r.stdout or r.stderr)[-12000:]
