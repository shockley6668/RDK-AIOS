"""一句话定规则，之后在本地执行：实时视觉看到（或不再看到）什么，就做什么。不联网也照常工作。

规则由 AI 或人写成结构化的条件和动作；添加时整条给人批准一次，之后触发不再逐次询问。
"""
import json
import logging
import os
import threading
import time

from . import config
from .caps import CAPS, describe, validate
from .lang import tr

log = logging.getLogger("aios.rules")
FILE = config.STATE + "/rules.json"
# 能放进规则里自动执行的动作：可恢复、不涉及系统和启动配置
ACTIONS = ("gpio.write", "pwm.set", "pwm.off", "speech.say", "screen.message", "can.send", "uart.exchange", "camera.snap")


def parse_actions(actions):
    """动作写成 '能力名 JSON参数'，例如 'gpio.write {"pin":11,"level":1}'。"""
    out = []
    for a in actions:
        name, _, args = a.strip().partition(" ")
        if name not in ACTIONS:
            raise ValueError(tr("规则里不能用 {}；可用：{}", name, tr('、').join(ACTIONS)))
        try:
            args = json.loads(args or "{}")
        except ValueError:
            raise ValueError(tr("动作的参数不是 JSON：{}", a)) from None
        out.append({"name": name, "args": validate(CAPS[name], args)})
    return out


class Rules(threading.Thread):
    HOLD = 0.6                             # 条件要稳定这么久才算，避免检测抖动

    def __init__(self, act, read, prepare=lambda text: None):
        """act(name, args) 执行动作；read() 返回实时视觉的当前结果。"""
        super().__init__(daemon=True, name="rules")
        self.act, self.read, self.prepare, self.lock = act, read, prepare, threading.Lock()
        try:
            with open(FILE) as f:
                self.items = json.load(f)
        except (OSError, ValueError):
            self.items = []
        self.live = {}                     # id -> {since, on, fired}

    def _save(self):
        with open(FILE + ".tmp", "w") as f:
            json.dump(self.items, f, ensure_ascii=False, indent=1)
        os.replace(FILE + ".tmp", FILE)

    def add(self, label, then, otherwise, min_count, cooldown):
        rule = {"label": label, "min": min_count, "cooldown": cooldown,
                "then": parse_actions(then), "else": parse_actions(otherwise or [])}
        if not rule["then"]:
            raise ValueError(tr("至少要有一个动作"))
        for a in rule["then"] + rule["else"]:
            if a["name"] == "speech.say":
                self.prepare(a["args"]["text"])
        with self.lock:
            rule["id"] = max((r["id"] for r in self.items), default=0) + 1
            self.items.append(rule)
            self._save()
        return self.text(rule)

    def remove(self, n):
        with self.lock:
            keep = [r for r in self.items if r["id"] != n]
            if len(keep) == len(self.items):
                raise ValueError(tr("没有规则 {}", n))
            self.items = keep
            self.live.pop(n, None)
            self._save()

    @staticmethod
    def text(r):
        show = lambda acts: tr("；").join(describe(CAPS[a["name"]], a["args"]) for a in acts)
        s = tr("#{} 看到至少 {} 个 {} → {}", r['id'], r['min'], r['label'], show(r['then']))
        return s + (tr("；看不到了 → {}", show(r['else'])) if r["else"] else "")

    def list(self):
        with self.lock:
            return [self.text(r) for r in self.items]

    def step(self, seen, now):
        """seen：{类别: 数量}，视觉没在跑时为 None。返回这一刻该执行的动作。"""
        todo = []
        with self.lock:
            for r in self.items:
                s = self.live.setdefault(r["id"], {"raw": False, "since": now, "on": False, "fired": -1e9})
                raw = seen is not None and seen.get(r["label"], 0) >= r["min"]
                if raw != s["raw"]:
                    s["raw"], s["since"] = raw, now
                if raw == s["on"] or now - s["since"] < self.HOLD:
                    continue
                if raw and now - s["fired"] < r["cooldown"]:
                    continue
                s["on"] = raw
                if raw:
                    s["fired"] = now
                todo += [(r["id"], a) for a in (r["then"] if raw else r["else"])]
        return todo

    def run(self):
        while True:
            time.sleep(0.15)
            if not self.items:
                continue
            v = self.read()
            fresh = v.get("status") == "running" and time.time() - v.get("time", 0) < 3
            for n, a in self.step(v.get("count") if fresh else None, time.monotonic()):
                try:
                    log.info(tr("规则 #%d 触发：%s"), n, a["name"])
                    self.act(a["name"], a["args"])
                except Exception as e:     # 一个动作失败不影响后面的规则
                    log.warning(tr("规则 #%d 执行失败：%s"), n, e)
