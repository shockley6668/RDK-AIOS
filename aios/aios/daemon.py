"""aiosd：AI、屏幕界面、姿态解算、算法数据接收。没有屏幕和 IMU 时其余功能照常。"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, devices, lang, live, rpc
from .agent import Agent
from .draw import CARD2
from .fusion import mount_from_gravity
from .imu import Imu
from .lang import tr
from .local import Local
from .rpc import Server
from .system import CpuMeter
from .tools import Tools
from .ui import UI, Modal
from .viz import Store

log = logging.getLogger("aios")


class App:
    def __init__(self, fb=None, client=None):
        self.imu, self.store = Imu(), Store(config.VIZ_SOCK)
        self.ui = UI(self.imu, self.store, CpuMeter(), self.ask_async, fb, self.do_async, self.pick_async)
        self.tools = Tools(self.imu, self.store, self.ui)
        self.agent, self.local = Agent(self.tools, client), Local(self.tools, self.ui)
        self.poses, self.line, self.said = {}, ThreadPoolExecutor(1), None      # 开关相机要排队，先点的先做

    def start(self):
        for t in (self.imu, self.store, self.ui, self.tools.rules):
            t.start()
        threading.Thread(target=self.watch, daemon=True, name="watch").start()

    # ---- 插拔设备和后台任务 ----
    def do_async(self, name, args):
        """人在屏上点的操作，等同于人在命令行执行。"""
        def run():
            try:
                self.tools.call(name, args, ai=False)
            except (ValueError, OSError, rpc.Remote) as e:
                log.warning(tr("%s 失败：%s"), name, e)
                self.ui.notice(str(e))
                if name == "vision.start":
                    self.ui.vision = {"status": "error", "error": str(e)}
                if name == "llm.use":
                    self.ui.llm = {"status": "stopped"}
            if name == "zoo.get":
                self.ui.apps["Model Zoo"].want = None
                self.survey()
        if name.startswith("vision."):
            self.line.submit(run)
        else:
            threading.Thread(target=run, daemon=True).start()

    def plugged(self, old, new):
        """设备插拔后更新界面；相机插上就打开相机。"""
        ui = self.ui
        ui.devices = new
        kinds = {"cameras": tr("相机"), "mics": tr("麦克风"), "speakers": tr("扬声器")}
        for kind, on, d in devices.changes(old, new):
            text = tr("已接上{}：{}" if on else "已断开{}：{}", kinds[kind], d["name"])
            log.info("%s %s", text, d["dev"])
            ui.notice(text)
            if kind == "cameras" and on and ui.page not in ("AI", "相机"):
                ui.goto("相机")

    def survey(self):
        """看看有哪些算法和模型能用。名字和说明按当前语言给，所以换了语言要重新看。"""
        self.said = lang.now()
        try:
            self.ui.tasks = self.tools.call("vision.list", {}, ai=False)
            self.ui.can_talk = bool(self.find_omni())
            self.ui.brain = self.brain()
            self.ui.apps["Model Zoo"].sheet()              # 列表长，提前排好
            return True
        except (OSError, ValueError, rpc.Remote) as e:
            log.warning(tr("读取视觉算法失败：%s"), e)

    def watch(self):
        seen, tick = devices.snapshot(), 0
        self.ui.devices = seen
        while True:
            if (tick % 200 == 0 or self.said != lang.now()) and not self.survey():        # 算法和模型很少变，隔一阵看一次
                tick = 190                 # 多半是 aios-hwd 还没起来，很快再试
            if tick % 20 == 0:
                now = devices.snapshot()
                if now != seen:
                    self.plugged(seen, now)
                    seen = now
            v = live.live("vision")
            if self.ui.vision["status"] != "loading" or v["status"] in ("running", "error"):
                self.ui.vision = v
            m = live.live("llm")           # 屏上刚点了加载，服务还没起来的那几秒，先当作在加载
            if m["status"] != "stopped" or time.monotonic() > self.ui.llm.get("until", 0):
                self.ui.llm = m
            self.ui.voice, self.ui.zoo = live.live("voice"), live.live("zoo")
            tick += 1
            time.sleep(0.06)

    def find_omni(self):
        return self.tools.call("voice.engine", {}, ai=False)["path"] and self.ui.devices["mics"] and self.ui.devices["speakers"]

    # ---- 用哪个模型回答 ----
    def brain(self, models=None):
        """选中的那个；没选过就看有没有配 Claude 密钥，没有就用本地的。都没有时返回 None。"""
        models = models or self.tools.call("llm.list", {}, ai=False)
        key, here = models["chosen"], [m for m in models["models"] if m["path"]]
        if key == "claude" or key is None and config.has_key() or not here and config.has_key():
            return {"model": "claude", "name": "Claude", "note": tr("联网，能力最强"), "status": "ready"}
        return next((m for m in here if m["model"] == key), here[0] if here else None)

    def pick_async(self):
        threading.Thread(target=self.pick_model, daemon=True).start()

    def pick_model(self):
        """在屏上换模型。"""
        ui = self.ui
        try:
            models = self.tools.call("llm.list", {}, ai=False)
            opts = [m for m in models["models"] if m["path"]]
            if config.has_key():
                opts.append(self.brain({"chosen": "claude", "models": []}))
            if len(opts) < 2:
                return ui.notice(tr("本机只有 {}", opts[0]['name']) if opts else tr("本机没有本地大模型，装法见 README"))
            m = Modal(False, tr("换一个模型"), "\n".join(tr("{}：{}", o['name'], o['note']) + (tr("，占 {:.1f}GB 内存", o['memory_mb'] / 1024) if "memory_mb" in o else "")
                                                  for o in opts), [(o["name"], o, CARD2) for o in opts], 60)
            ui.open(m)
            m.done.wait(60)
            m.done.set()
            ui.poke()
            if m.result:
                ui.brain = m.result
                self.tools.call("llm.use", {"model": m.result["model"]}, ai=False)
        except (ValueError, OSError, rpc.Remote) as e:
            log.warning(tr("换模型失败：%s"), e)
            ui.notice(str(e))
        try:
            ui.brain = self.brain()
        except (ValueError, OSError, rpc.Remote):
            pass

    def methods(self):
        return {n[2:]: getattr(self, n) for n in dir(self) if n.startswith("m_")}

    def ask_async(self, question):
        threading.Thread(target=self.ask, args=(question,), daemon=True).start()

    def ask(self, question):
        if self.ui.chat["busy"]:
            return tr("上一个问题还没答完"), True
        self.ui.set_chat(q=question, a="", busy=True, note=tr("思考中…"), look=None)
        answer, failed = tr("内部错误，看 journalctl -u aiosd"), True
        try:
            self.ui.brain = b = self.brain()
            if b is None:
                answer = tr("还没有能用的模型。装一个本地大模型（见 README），或在 /etc/aios/aios.env 里写上 Claude 密钥。")
            elif b["model"] == "claude":
                answer, failed = self.agent.ask(question)
            else:
                answer, failed = self.local.ask(question, b), False
        except (ValueError, OSError, rpc.Remote) as e:
            log.warning(tr("本地模型没有答上来：%s"), e)
            answer = str(e) or type(e).__name__
        finally:
            self.ui.set_chat(q=question, a=answer, busy=False)
        return answer, failed

    # ---- socket 方法，第一个参数是对方 uid ----
    def m_status(self, uid):
        ui = self.ui
        return {"screen": ui.fb.name if ui.fb else ui.fb_error, "touch": ui.touchable(),
                "imu": self.imu.snapshot(), "panels": len(self.store.panels),
                "bad_packets": self.store.dropped, "model": (self.ui.brain or {}).get("name"),
                "auto_allowed": sorted(config.ALLOW)}

    def m_ask(self, uid, question):
        answer, failed = self.ask(str(question)[:4000])
        if failed:
            raise ValueError(answer)
        return answer

    def m_do(self, uid, name, args):
        """人在命令行执行的 app 类能力。"""
        return self.tools.call(name, args, ai=False)

    def m_ai(self, uid, name, args, reason="", who=None):
        """MCP 客户端（另一个 AI）发起的调用，要过批准。who 是它的编号和名字，只用来显示。"""
        with self.tools.agents.doing(who, None if str(name).startswith("agent.") else str(name)):
            return self.tools.call(name, args, ai=True, reason=str(reason)[:200])

    def m_agent(self, uid, id, name, event):
        """MCP 客户端报到或离开。"""
        a = self.tools.agents
        return a.bye(str(id)[:80]) if event == "bye" else a.seen(str(id)[:80], name)

    def m_pending(self, uid):
        return self.tools.approvals.pending()

    def m_decide(self, uid, id, ok):
        self.tools.approvals.decide(id, ok)
        log.info("uid=%s %s #%s", uid, tr("批准") if ok is True else tr("拒绝"), id)

    def m_page(self, uid, name):
        self.ui.goto(name)

    def m_touch_reset(self, uid):
        self.ui.reset_touch()
        return tr("请在屏幕上依次点两个圆点")

    def m_calibrate(self, uid, pose):
        """pose 依次为 flat、upright；各取 1.5 秒静止平均。"""
        if pose not in ("flat", "upright"):
            raise ValueError(tr("未知姿势"))
        acc, t0 = [], time.monotonic()
        while time.monotonic() - t0 < 1.5:
            if fault := self.imu.fault():
                raise ValueError(fault)
            acc.append(self.imu.raw_acc)
            time.sleep(0.02)
        if max(max(a[i] for a in acc) - min(a[i] for a in acc) for i in range(3)) > 1.5:
            raise ValueError(tr("板子在动，放稳后重试"))
        self.poses[pose] = [sum(a[i] for a in acc) / len(acc) for i in range(3)]
        if pose == "upright":
            if "flat" not in self.poses:
                raise ValueError(tr("请先做平放这一步"))
            m = mount_from_gravity(self.poses["flat"], self.poses["upright"])
            self.imu.set_mount(m)
            return m


def main():
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    for n in ("httpx", "httpx2"):
        logging.getLogger(n).setLevel(logging.WARNING)
    app = App()
    app.start()
    log.info(tr("启动完成"))
    Server(config.SOCK, app.methods()).serve_forever()
