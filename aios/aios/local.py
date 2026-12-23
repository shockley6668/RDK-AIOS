"""本地助手：板上的多模态模型看图、答问题，不联网。

小模型会编数字，也会把好的说成坏的、没做的说成做了，所以：查数据由程序直接回答，要分析时才把数据交给模型，数字对不上就不用；
要动硬件时只让它填参数，做没做、结果怎样由程序说，执行前仍要人批准。
"""
import io
import math
import re
import time

from PIL import Image

from . import live
from .caps import CAPS, describe

SYSTEM = "你是 RDK X5 开发板上的离线助手 aios。用中文直接回答，不超过三句话。不知道就说不知道。"
LOOK = r"看到|看见|看看|看一下|画面|镜头|图里|图中|图上|图片|照片|前面|面前|眼前|桌上|手里|有人|有没有人|几个人|多少人|是谁|什么颜色|写着|写了|拍到"
ACT = r"打开|关掉|关闭|关上|关了|点亮|亮起|熄灭|灭掉|拉高|拉低|置高|置低|启动|开始|停止|停下|停掉|转正|转过来|倒过来|反过来|旋转|旋一下|输出"
OPEN = r"为什么|为何|怎么|如何|分析|建议|能不能|可不可以|够不够|适合|评价|解释|说明"   # 光念数据不够，要模型动脑子
PEOPLE = r"几个人|多少人|有人|有没有人|几位"
CAN = "本地模型能操作的：引脚高低电平（要说引脚号）、屏幕方向、开始和停止视觉算法。其他操作请用 aios 命令行，或切换到 Claude。"


def status_facts(s):
    hot, m = max(s["temperature_c"].values(), default=None), s["memory"]
    cpu, left = sum(s["cpu_percent"]) / max(1, len(s["cpu_percent"])), m["total_mb"] - m["used_mb"]
    bad = [t for t, on in (("温度过高", hot and hot >= 90), ("内存快用完了", left < 400), ("磁盘快满了", s["disk_free_gb"] < 1)) if on]
    out = ["总体：" + ("、".join(bad) if bad else "正常")]
    if hot is not None:
        out.append(f"最高温度 {hot:.0f} 度")
    out += [f"CPU 占用 {cpu:.0f}%", f"内存用了 {m['used_mb'] / 1024:.1f} GB，共 {m['total_mb'] / 1024:.1f} GB",
            f"磁盘剩 {s['disk_free_gb']:.0f} GB", f"已开机 {s['uptime_s'] // 60} 分钟"]
    return "；".join(out + [f"{k} 地址 {v}" for k, v in s["ip"].items() if k.startswith(("wlan", "eth"))])


def device_facts(s):
    return "；".join(f"{n}：{'、'.join(d['name'].split(': ')[0] + ('' if d.get('usb', True) else '（板载）') for d in s[k]) or '没有接'}"
                    for k, n in (("cameras", "相机"), ("mics", "麦克风"), ("speakers", "扬声器")))


def imu_facts(s):
    if not s.get("source"):
        return "没有接 IMU"
    if s["fault"]:
        return "IMU 不正常：" + s["fault"]
    move, at = "静止" if s["still_seconds"] > 1 else "正在动", s.get("placement") or {}
    note = "" if s["calibrated"] else "；方向按默认装法算"
    if at.get("standing") and abs(at["side_deg"]) < 45:
        side, lean = at["side_deg"], at["lean_deg"]
        return f"横着立着，左右倾斜 {abs(side):.0f} 度，{'后仰' if lean >= 0 else '前倾'} {abs(lean):.0f} 度；{move}{note}"
    r, p = s["attitude_deg"]["roll"], s["attitude_deg"]["pitch"]
    tilt = math.degrees(math.acos(max(-1, min(1, math.cos(math.radians(r)) * math.cos(math.radians(p))))))
    pose = "平放，正面朝上" if tilt < 8 else "平放，正面朝下" if tilt > 172 else f"没有放平，倾斜 {tilt:.0f} 度"
    return f"{pose}；{move}；横滚 {r:.0f} 度，俯仰 {p:.0f} 度" + note


def algo_facts(s):
    if not isinstance(s, list) or not s:
        return "数据页现在没有数据"
    out = []
    for e in s[:4]:
        for k, v in list(e.get("series", {}).items())[:4]:
            out.append(f"{e['app']} 的 {k}：现在 {v['last']:.3g}，最小 {v['min']:.3g}，最大 {v['max']:.3g}，平均 {v['mean']:.3g}，波动 {v['std']:.3g}")
        if "value" in e:
            out.append(f"{e['app']} 的 {e['panel']}：{e['value']}{e.get('unit') or ''}")
    return "；".join(out) or "数据页有图像或轨迹，没有曲线和数值"


FACTS = ((r"曲线|算法", "algo.read", algo_facts),
         (r"外设|接了|插了|插着|设备|相机|摄像头|麦克风|扬声器|喇叭|音箱", "device.list", device_facts),
         (r"姿态|倾斜|平放|放平|放歪|水平|晃|IMU|imu|加速度|陀螺|横滚|俯仰", "imu.read", imu_facts),
         (r"健康|状态|温度|多少度|发热|发烫|热不热|内存|CPU|cpu|BPU|磁盘|硬盘|空间|负载|卡不卡|IP|ip地址|地址|网络|开机|运行了", "system.status", status_facts))


def route(q):
    """这句话要做什么：act 操作硬件，look 看相机，facts 查板子的数据，chat 直接回答。"""
    if re.search(ACT, q) and not re.search(r"怎么|如何|为什么|什么是|是什么|吗[？?]?$", q):
        return "act"
    if re.search(LOOK, q):
        return "look"
    return "facts" if any(re.search(p, q) for p, _, _ in FACTS) else "chat"


def numbers(text):
    return [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]


def made_up(answer, known):
    """回答里有没有数据和问题里都找不到的数字；四舍五入过的算找得到。"""
    k = numbers(known)
    return any(all(abs(n - v) > 0.5 for v in k) for n in numbers(re.sub(r"(?m)^\s*\d+[.、]", "", answer)))


def spec(name, desc, **props):
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": props, "required": list(props)}}}


class Local:
    def __init__(self, tools, ui):
        self.tools, self.ui = tools, ui

    def do(self, name, args=None):
        """人问的，等同于人自己执行。"""
        return self.tools.call(name, args or {}, ai=False)

    def ask(self, question, model):
        """返回回答；做不到就抛 ValueError。model 是 llm.list 里的一项。"""
        kind = route(question)
        data = self.photo() if kind == "look" else None
        if data and re.search(PEOPLE, question):
            self.ui.set_chat(note="正在用 BPU 数人…")
            n = self.do("vision.count").get("person", 0)
            return f"画面里有 {n} 个人。" if n else "画面里没有人。"
        known = "；".join(fmt(self.do(name)) for p, name, fmt in FACTS if re.search(p, question)) if kind == "facts" else ""
        if known and not re.search(OPEN, question) or known == algo_facts(None):
            return known.replace("；", "\n")
        if model["status"] != "ready":
            self.ui.set_chat(note=f"正在加载 {model['name']}，约 {model['load_seconds']} 秒…")
        self.do("llm.use", {"model": model["model"]})
        self.ui.set_chat(note="正在看图…" if data else "思考中…")
        if kind == "act":
            return self.act(question)
        if data:
            return self.say([live.image_part(data), {"type": "text", "text": question + "\n用中文回答，两句话以内。没有就说没有，看不清就说看不清。"}])
        if kind == "facts":
            a = self.say(f"板子的实测数据：{known}。\n问题：{question}\n只根据实测数据回答，两句话以内。")
            known = known.replace("；", "\n")
            return known if not a or made_up(a, known + question) else f"{a}\n\n实测数据\n{known}"
        return self.say(question)

    def say(self, content):
        a = live.llm_stream([{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}], 160, self.ui.stream)
        return a or "（没有内容）"

    # ---- 看相机 ----
    def photo(self):
        """相机此刻的画面。没开相机就先打开，页面不在 AI 时看完就关。"""
        started = live.live("vision")["status"] not in ("running", "loading")
        if started:
            if not self.ui.devices["cameras"]:
                raise ValueError("没有接相机，插上 USB 相机再问")
            self.ui.set_chat(note="正在打开相机…")
            self.do("vision.start", {"task": "camera"})
        try:
            end = time.monotonic() + 20
            while True:
                v = live.live("vision")
                if v["status"] == "error":
                    raise ValueError("相机打不开：" + v.get("error", "未知原因"))
                # 刚打开的头几帧曝光还没稳定
                if v["status"] == "running" and (v["task"] != "camera" or v["seq"] > 8):
                    break
                if time.monotonic() > end or v["status"] == "stopped" and not started:
                    raise ValueError("没有取到相机画面")
                time.sleep(0.1)
            with open(live.config.LIVE + "/vision.jpg", "rb") as f:
                data = f.read()
        finally:
            if started and self.ui.page != "AI":
                self.do("vision.stop")
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.thumbnail(self.ui.LOOK)
        self.ui.set_chat(look=img)         # 屏上定格在问的这一张，免得回答和画面对不上
        return data

    # ---- 操作硬件 ----
    def act(self, q):
        if re.search(r"不要|别|不用|不许|不准|先不", q):
            return "好，没有执行任何操作。"
        if re.search(r"就|如果|要是|一旦|时候|每次|每隔|之后|以后|分钟|秒|小时", q):
            return "没有执行任何操作。带条件或定时的事本地模型做不了，请用 aios rule add，或切换到 Claude。"
        tasks = {t["name"]: t["task"] for t in self.ui.tasks if t["ready"]}
        specs = []
        if numbers(q) and re.search(r"脚|灯|pin|PIN|GPIO|gpio|电平", q):
            specs.append(spec("gpio_write", "让一个引脚输出高电平或低电平。开灯、点亮、打开是 1；关灯、熄灭、关掉是 0",
                              pin={"type": "integer", "description": "引脚号"}, level={"type": "integer", "enum": [0, 1]}))
        if re.search(r"屏", q):
            specs.append(spec("screen_rotate", "转屏幕：转正、正着放是 0；倒过来、反过来是 180", degrees={"type": "integer", "enum": [0, 180]}))
        if re.search(r"检测|识别|分割|姿态|分类|视觉|算法|相机|摄像头", q):
            specs.append(spec("vision_stop", "停止、关掉正在跑的视觉算法或相机"))
            specs.append(spec("vision_start", "打开相机，或开始用相机跑一个视觉算法",
                              task={"type": "string", "enum": ["只看画面", *tasks]}))
        if not specs:
            return "没有执行任何操作。" + CAN
        name, args = live.llm_pick([{"role": "system", "content": "你控制一块开发板。按用户的要求选一个工具，参数只能取自用户的话。"},
                                    {"role": "user", "content": q}], specs)
        name = name.replace("_", ".", 1)
        if name == "gpio.write" and args.get("pin") not in numbers(q):
            return "没有执行任何操作。请说清楚是哪个引脚，例如「把 11 脚拉高」。"
        if name == "vision.start":
            args = {"task": {"只看画面": "camera", **tasks}.get(args.get("task"))}
        c = CAPS[name]
        self.ui.set_chat(note="等你批准…")
        r = self.tools.call(name, args, ai=True, reason=f"你说：{q}"[:60])
        if isinstance(r, str) and r.startswith("没有得到批准"):
            return "你没有批准，没有执行任何操作。"
        return f"已执行：{describe(c, {k: args.get(k) for k in c['params']})}" + (f"\n{r}" if isinstance(r, str) else "")
