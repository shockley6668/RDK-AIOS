"""连着这块板子的 AI 工具：谁连上了、在忙什么、是不是在等人。只用来显示，不授予任何权限。

两条来路：经 MCP 连上的，进程活着就每 20 秒报一次到，每次调用能力也记下来；
只用命令行的，靠 aios agent report 自己说。同一个工具两条路都走时合成一个。
"""
import re
import threading
import time
from contextlib import contextmanager

from .lang import tr

NAMES = {"claude-code": "Claude Code", "claude-ai": "Claude", "codex": "Codex", "codex-mcp-client": "Codex", "cursor": "Cursor", "cursor-vscode": "Cursor",
         "gemini-cli": "Gemini CLI", "gemini-cli-mcp-client": "Gemini CLI", "visual-studio-code": "VS Code", "windsurf": "Windsurf", "cline": "Cline"}
STATES = {"waiting": "等你", "working": "在忙", "error": "出错了", "done": "做完了", "idle": "已连接"}      # 也是显示的先后
GONE, KEEP, QUIET, MOST = 70, 3600, 900, 12


def clean(text, n):
    """别人写来的字：去掉控制字符和换行，限长。"""
    s = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(text or ""))).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def title(name):
    n = clean(name, 24)
    return NAMES.get(n.lower().replace(" ", "-"), n) or tr("AI 工具")


class Agents:
    def __init__(self, notice=lambda text: None):
        self.items, self.lock, self.notice, self.now = {}, threading.Lock(), notice, threading.local()

    def _get(self, key, name, mcp):
        """找到这个工具，没有就登记。调用时已经拿着锁。"""
        name, t = title(name), time.monotonic()
        if key not in self.items:
            twin = [k for k, a in self.items.items() if a["name"] == name and (not mcp or not a["mcp"])]
            if twin and not mcp:           # 命令行报的状态，算到已经连着的那个头上
                key = twin[0]
            else:
                if len(self.items) >= MOST:
                    raise ValueError(tr("连着的 AI 工具太多了"))
                old = self.items.pop(twin[0]) if twin else {}
                self.items[key] = {"name": name, "state": "idle", "text": "", "since": t, "seen": t, "doing": [], "asking": 0, **old, "mcp": mcp}
        self.items[key]["seen"] = t
        return self.items[key]

    def seen(self, key, name):
        with self.lock:
            new = key not in self.items
            a = self._get(key, name, True)
        if new:
            self.notice(tr("{} 连上来了", a['name']))

    def bye(self, key):
        with self.lock:
            self.items.pop(key, None)

    def report(self, state, text="", name=None):
        """工具自己说现在怎么样。经 MCP 来的认连接，不认它填的名字。"""
        who = getattr(self.now, "who", None)
        with self.lock:
            a = self._get(*(who or ("cli:" + title(name).lower(), name or "")), bool(who))
            a["state"], a["text"], a["since"] = state, clean(text, 80), time.monotonic()
        if state != "working":
            self.notice(tr("{} {}", a["name"], tr(STATES[state])) + (tr("：{}", a["text"]) if a["text"] else ""))
        return tr("屏上已显示：{}", tr("{} {}", a["name"], tr(STATES[state])))

    @contextmanager
    def doing(self, who, what):
        """这个线程正在替 who 执行 what；what 为空时只记下是谁。"""
        if not who:
            yield
            return
        who = str(who["id"])[:80], who["name"]
        with self.lock:
            a = self._get(*who, True)
            job = (what, time.monotonic())
            a["doing"] += [job] if what else []
        self.now.who = who
        try:
            yield
        finally:
            self.now.who = None
            with self.lock:
                a["doing"] = [j for j in a["doing"] if j is not job]
                a["seen"] = time.monotonic()

    @contextmanager
    def asking(self):
        """正在等人批准。返回是谁在等，不知道就是空的。"""
        who = getattr(self.now, "who", None)
        a = self.items.get(who[0]) if who else None
        if a:
            a["asking"] += 1
        try:
            yield a["name"] if a else ""
        finally:
            if a:
                a["asking"] -= 1

    def list(self):
        """给界面和命令行：等人的在最前，每个带状态、一句话和持续秒数。"""
        t, out, count = time.monotonic(), [], {}
        with self.lock:
            for k in [k for k, a in self.items.items() if t - a["seen"] > (GONE if a["mcp"] else KEEP) and not a["doing"]]:
                del self.items[k]
            for k, a in self.items.items():
                state, text, since = a["state"], a["text"], a["since"]
                if a["asking"]:
                    state, text, since = "waiting", tr("等你批准一个操作"), a["doing"][-1][1] if a["doing"] else t
                elif a["doing"]:
                    state, text = "working", text if state == "working" and text else tr("正在用 {}", a["doing"][-1][0])
                elif state == "working" and t - since > QUIET:
                    state, text = "idle", tr("有一阵没消息了")
                count[a["name"]] = n = count.get(a["name"], 0) + 1
                out.append({"id": k, "name": a["name"] + (f" {n}" if n > 1 else ""), "state": state, "text": text, "seconds": round(t - since), "mcp": a["mcp"]})
        return sorted(out, key=lambda a: list(STATES).index(a["state"]))


GUIDE = """你正在连接一块 RDK X5 开发板（系统叫 aios）。照下面做完，主人就能在板子的屏幕上看到你的状态，你也能用它的外设和推理。

1. 先报到，马上就会显示在屏上。名字写你这个工具的名字，例如 Claude Code、Codex、Cursor：
   ssh {at} "aios agent report working --text 正在连接 --name 'Claude Code'"

2. 看看免密登录通不通：
   ssh -o BatchMode=yes {at} true
   不通就请主人自己在终端里运行 ssh-copy-id {at}，不要向主人要密码。

3. 注册成 MCP 服务器，新开的会话里生效：
   Claude Code   claude mcp add --scope user rdk -- ssh -T -o BatchMode=yes {at} aios mcp
   Codex         codex mcp add rdk -- ssh -T -o BatchMode=yes {at} aios mcp
   其他工具      {json}

4. 以后干活时，开始、要等主人、做完、出错各报一次，后面跟一句 20 字以内的话。
   有 MCP 就调用 agent_report；没有就用第 1 步的命令，把 working 和那句话换掉。状态是 working、waiting、done、error 之一。

规矩：只读的能力直接用（ssh {at} aios --help 能看到全部）。会改变硬件或系统的，一律走 MCP 工具，屏上会请主人批准；
不要用 ssh 直接运行这类命令绕过批准。

都好了就报一次 done，再告诉主人连上了。"""


def guide(user, host, port=22):
    import json
    at = f"{user}@{host}" if port == 22 else f"-p {port} {user}@{host}"
    args = ["-T", "-o", "BatchMode=yes", *at.split(), "aios", "mcp"]
    return tr(GUIDE).format(at=at, json=json.dumps({"mcpServers": {"rdk": {"command": "ssh", "args": args}}}))
