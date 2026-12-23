"""把能力注册表交给 AI，并在这里把住批准这一关。

批准可以来自触摸屏，也可以来自终端（aios approve，或正在运行的 aios ask）。
AI 执行的 shell 命令跑在另一个用户的沙箱里，连不上这些 socket，所以没法替自己批准。
"""
import base64
import json
import logging
import os
import socket
import threading
import time

from . import config, hw, lang, live, rpc  # noqa: F401  hw、live 注册能力
from .agents import Agents
from .caps import CAPS, P, cap, describe, signature, validate
from .lang import tr
from .rules import Rules, parse_actions
from .ui import Modal

log = logging.getLogger("aios.tools")
APPROVE_SECONDS = 120
DENIED = "没有得到批准，未执行。不要换个写法重试，先问用户想怎么做。"


# ---- 由 aiosd 自己执行的能力，实现见 Tools.t_* ----
@cap("imu.read", "read", "BMI088 角速度、加速度、姿态解算、零偏、最近 6 秒统计；航向是相对值，没有磁力计参考", where="app")
@cap("imu.odom", "read", "只用 IMU 推算走过的路：位置、路程、速度和误差估计。走走停停才准，连续不停地动几秒就会飘；一分钟没人看会重新开始", where="app",
     reset=P("boolean", "把现在的位置当原点重新开始", False))
@cap("algo.read", "read", "用户算法推到屏上的数据：曲线统计和抽样点、数值、轨迹、检测框", where="app",
     name=P("string", "只看这个面板或算法", optional=True))
@cap("screen.message", "read", "在屏上显示一段话", where="app", text=P("string", "文字，300 字以内"))
@cap("screen.ask", "read", "在触摸屏上让人从 2–4 个选项里点一个，最长等 60 秒", where="app",
     question=P("string", "问题"), options=P("array", "选项，每个 12 字以内"))
@cap("screen.rotate", "control", "把屏幕画面和触摸一起转到正着（0）或倒着（180），马上生效并记住", where="app",
     degrees=P("integer", "角度", enum=[0, 180]))
@cap("screen.language", "control", "切换界面语言：en 英文，zh 中文；屏幕、命令行和 AI 工具看到的说明一起换，马上生效并记住", where="app",
     lang=P("string", "语言", enum=[*lang.LANGS]))
@cap("agent.report", "read", "说一声你（AI 工具）现在怎么样，会显示在板子的屏幕上：开始干活、要等人、做完、出错时各报一次", where="app",
     state=P("string", "状态", enum=["working", "waiting", "done", "error"]), text=P("string", "一句话，20 字以内", optional=True),
     name=P("string", "你的名字，例如 Claude Code；走 MCP 时不用填", optional=True))
@cap("agent.list", "read", "哪些 AI 工具连着这块板子，各自在做什么", where="app")
@cap("screen.shot", "read", "把屏上现在的画面存成 PNG 图片，返回文件位置", where="app")
@cap("shell.run", "control", "执行一条 shell 命令：无特权用户、只读文件系统、最长 60 秒；别的能力能做到就不要用它",
     where="ai", command=P("string", "命令，要短、要能看懂"))
@cap("rule.add", "control", "定一条在本地自动执行的规则：实时视觉看到某类目标就做某事。批准一次，之后触发不再询问", where="app",
     label=P("string", "目标类别，用模型的英文类别名，例如 person"),
     then=P("array", "看到时的动作，每条写成 能力名 加 JSON 参数，例如 gpio.write {\"pin\":11,\"level\":1}；"
            "可用 gpio.write pwm.set pwm.off speech.say screen.message can.send uart.exchange camera.snap"),
     otherwise=P("array", "不再看到时的动作", optional=True),
     min_count=P("integer", "至少几个才算", 1, min=1, max=50),
     cooldown=P("number", "两次触发至少隔几秒", 5.0, min=0, max=86400))
@cap("rule.list", "read", "已有的自动规则", where="app")
@cap("rule.remove", "control", "删除一条规则", where="app", id=P("integer", "规则编号"))
def _app():
    raise NotImplementedError


class Approvals:
    def __init__(self, ui, agents):
        self.ui, self.agents, self.items, self.lock, self.next = ui, agents, {}, threading.Lock(), 1

    def request(self, command, reason):
        with self.agents.asking() as name:
            return self._request(command, tr("（{}）{}", name, reason) if name else reason)

    def _request(self, command, reason):
        m = Modal.approve(command, reason, APPROVE_SECONDS)
        with self.lock:
            n, self.next = self.next, self.next + 1
            self.items[n] = m
        self.ui.open(m)
        log.info(tr("等待批准 #%d：%s"), n, command)
        try:
            m.done.wait(APPROVE_SECONDS)
            m.done.set()
            log.info("#%d %s", n, tr("已批准") if m.result is True else tr("未批准"))
            return m.result is True
        finally:
            with self.lock:
                del self.items[n]
            self.ui.poke()

    def pending(self):
        now = time.monotonic()
        with self.lock:
            return [{"id": n, "command": m.text, "reason": m.note, "seconds_left": round(m.deadline - now)}
                    for n, m in self.items.items() if not m.done.is_set()]

    def decide(self, n, ok):
        with self.lock:
            m = self.items.get(n)
            if m is None or m.done.is_set():
                raise ValueError(tr("#{} 不存在或已经处理过", n))
            m.result = ok is True
            m.done.set()


class Tools:
    def __init__(self, imu, store, ui):
        self.imu, self.store, self.ui = imu, store, ui
        self.agents = ui.agents = Agents(ui.notice)
        self.approvals = Approvals(ui, self.agents)
        # 规则在添加时已由人批准过，触发时直接执行
        self.rules = Rules(lambda name, args: self.call(name, args, ai=False), live.vision_read,
                           lambda text: self.call("speech.prepare", {"text": text}, ai=False))

    def call(self, name, args, ai=True, reason=""):
        """执行一项能力。ai=True 时控制类能力要先经人批准。失败抛 ValueError / Remote。"""
        c = CAPS.get(name)
        if c is None or (ai and c["risk"] == "human") or (not ai and c["where"] == "ai"):
            raise ValueError(tr("没有这个能力：{}", name))
        args = validate(c, args)
        if name == "shell.run" and not (args["command"].strip() and all(
                ch.isprintable() or ch == "\n" for ch in args["command"])):
            raise ValueError(tr("命令为空，或含有不可见字符"))   # 否则看到的和执行的可能不一样
        if name == "rule.add":             # 先检查再请人批准，别让人批准一条加不进去的规则
            parse_actions(args["then"] + (args["otherwise"] or []))
        group = name.split(".")[0]
        if ai and c["risk"] == "control" and (group == "shell" or group not in config.ALLOW):
            shown = args["command"] if name == "shell.run" else describe(c, args)
            if not all(ch.isprintable() or ch == "\n" for ch in shown):
                raise ValueError(tr("参数里有不可见字符"))
            if not self.approvals.request(shown, reason):
                return tr(DENIED)
        if c["where"] == "hw":
            r = rpc.call(config.HW_SOCK, "do", 600, name=name, args=args)
        else:
            r = getattr(self, "t_" + name.replace(".", "_"))(**args)
        if isinstance(r, dict) and r.get("image"):
            self.show_image(name, r["image"])
        return r

    def show_image(self, name, path):
        """拍照和推理结果顺手显示到数据页。"""
        try:
            from PIL import Image
            img = Image.open(path).convert("RGB")
            img.thumbnail((320, 240))
            head = {"app": "aios", "t": "image", "k": name, "w": img.width, "h": img.height, "c": 3, "boxes": []}
            self.store.handle(json.dumps(head).encode() + b"\n" + img.tobytes())
        except (OSError, ValueError) as e:
            log.warning(tr("图片显示失败：%s"), e)

    def t_imu_read(self):
        return self.imu.snapshot()

    def t_imu_odom(self, reset):
        if not self.imu.source or self.imu.fault():
            raise ValueError(self.imu.fault() or tr("没有接 IMU"))
        return self.imu.watch_odom(reset).snapshot()

    def t_algo_read(self, name):
        return self.store.summary(name) or tr("数据页现在没有数据")

    def t_screen_message(self, text):
        self.ui.show_message(text[:300])
        return tr("已显示") if self.ui.fb else tr("没有接屏幕")

    def t_agent_report(self, state, text, name):
        return self.agents.report(state, text, name)

    def t_agent_list(self):
        return self.agents.list() or tr("还没有 AI 工具连着，连法：aios connect")

    def t_screen_shot(self):
        path = os.path.dirname(config.SOCK) + "/screen.png"
        self.ui.img.save(path)
        return path

    def t_screen_rotate(self, degrees):
        self.ui.rotate(degrees == 180)
        self.imu.rotate(degrees == 180)
        return tr("画面已转到 {} 度，触摸跟着转，不用重新校准", degrees)

    def t_screen_language(self, lang):
        self.ui.speak(lang)
        return tr("界面语言已换成中文")      # 这时已经是新语言了，英文对照写的是换成了英文

    def t_screen_ask(self, question, options):
        if not 2 <= len(options) <= 4 or len(set(options)) != len(options):
            raise ValueError(tr("需要 2 到 4 个互不相同的选项"))
        if not self.ui.touchable():
            raise ValueError(tr("没有触摸屏，直接在回答里问用户"))
        m = Modal.choose(question[:120], [o[:32] for o in options], 60)
        self.ui.open(m)
        m.done.wait(60)
        m.done.set()
        self.ui.poke()
        return tr("用户选择了：{}", m.result) if m.result else tr("没有人回答（超时）")

    def t_rule_add(self, label, then, otherwise, min_count, cooldown):
        return tr("已添加：") + self.rules.add(label, then, otherwise, min_count, cooldown)

    def t_rule_list(self):
        return self.rules.list() or tr("还没有规则")

    def t_rule_remove(self, id):
        self.rules.remove(id)
        return tr("已删除")

    def t_shell_run(self, command):
        """交给 aios-exec（另一个无特权用户、独立沙箱）执行。"""
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(75)
            s.connect(config.EXEC_SOCK)
            s.sendall(json.dumps({"command": command}).encode() + b"\n")
            buf = b""
            while chunk := s.recv(65536):
                buf += chunk
        r = json.loads(buf)
        note = [tr("超过 {} 秒，已终止", r["timeout"])] if r["timeout"] else []
        note += [tr("输出共 {} 字节，只保留最后 {} 字节", r["size"], r["limit"])] if r["size"] > r["limit"] else []
        return {"exit_code": r["exit_code"], "output": r["output"], "note": " ".join(note)}


def visible():
    return [c for c in CAPS.values() if c["risk"] != "human"]


def claude_tool():
    """给 Claude 的单个工具：目录写在说明里，比几十个工具省 token，也不受 strict 工具数量限制。"""
    mine = [c for c in visible() if not c["name"].startswith("agent.")]        # 那几个是给外面连进来的工具用的
    return {
        "name": "rdk", "strict": True,
        "description": tr("调用板子上的一项能力。args 是 JSON 对象字符串，参数名见下；没有参数就传 \"{}\"。"
                       "标了 [需批准] 的会先请人批准，reason 要写清楚为什么。带 ? 的参数可省略。\n")
                       + "\n".join(signature(c) for c in mine),
        "input_schema": {
            "type": "object", "additionalProperties": False, "required": ["name", "args", "reason"],
            "properties": {"name": {"type": "string", "enum": [c["name"] for c in mine]},
                           "args": {"type": "string", "description": tr("JSON 对象，例如 {\"pin\": 11, \"level\": 1}")},
                           "reason": {"type": "string", "description": tr("给批准的人看的理由，60 字以内；只读能力传空字符串")}}}}


def run_for_ai(tools, block_input):
    """返回 (content 列表, 是否出错)。"""
    try:
        args = json.loads(block_input["args"] or "{}")
        r = tools.call(block_input["name"], args, reason=block_input["reason"])
    except (ValueError, KeyError, OSError, rpc.Remote) as e:
        return [{"type": "text", "text": str(e) or type(e).__name__}], True
    out = [{"type": "text", "text": r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}]
    img = isinstance(r, dict) and r.get("image")
    if img and os.path.getsize(img) < 3_500_000:
        with open(img, "rb") as f:
            out.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(f.read()).decode()}})
    return out, False
