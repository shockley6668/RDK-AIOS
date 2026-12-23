"""运行本地语音助手，把它的日志翻译成状态给屏幕用。助手本身不改动。

用法：voice.py voice_assistant_x5.py 状态目录
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../..")
from aios.lang import tr  # noqa: E402  只借这一个模块，用完把路径去掉，别让系统 Python 混进 aios 环境里的包
sys.path.pop(0)

script, out_dir = sys.argv[1], sys.argv[2]
now = {"status": "loading", "reply": "", "history": []}


def put(status, **kw):
    now.update(status=status, time=time.time(), **kw)
    tmp = out_dir + "/.voice.tmp"
    with open(tmp, "w") as f:
        json.dump(now, f, ensure_ascii=False)
    os.replace(tmp, out_dir + "/voice.json")


put("loading")
p = subprocess.Popen([sys.executable, "-u", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
signal.signal(signal.SIGTERM, lambda *a: p.terminate())
tail = []
for line in p.stdout:
    line = line.strip()
    tail = (tail + [line])[-5:]
    print(line, flush=True)
    if "[READY]" in line:
        put("listening")
    elif "Speech detected" in line:
        put("hearing")
    elif line.startswith("[audio]"):
        put("thinking")
    elif m := re.match(r"\[TTFA\].*? in ([\d.]+)s", line):
        put("speaking", latency_s=float(m[1]))
    elif line.startswith("[done]"):
        reply = line.split(" | ", 3)[-1]
        put("listening", reply=reply, history=(now["history"] + [reply])[-6:])
    elif line.startswith("[error]"):
        put("listening", reply=tr("出错：") + line[7:].strip()[:120])
code = p.wait()
if code not in (0, -signal.SIGTERM):
    put("error", error=" ".join(tail)[-300:])
    sys.exit(1)
