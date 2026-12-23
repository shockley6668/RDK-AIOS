"""本地助手：板上的多模态模型看图、答问题，不联网。

小模型会编数字，也会把好的说成坏的、没做的说成做了，所以：查数据由程序直接回答，要分析时才把数据交给模型，数字对不上就不用；
要动硬件时只让它填参数，做没做、结果怎样由程序说，执行前仍要人批准。
"""
import io
import math
import re
import time

from PIL import Image

from . import lang, live
from .caps import CAPS, describe
from .lang import tr
from .tools import DENIED

SYSTEM = "你是 RDK X5 开发板上的离线助手 aios。用中文直接回答，不超过三句话。不知道就说不知道。"
# 认问题用的词，中英文都认，不管界面是哪种语言
LOOK = r"看到|看见|看看|看一下|画面|镜头|图里|图中|图上|图片|照片|前面|面前|眼前|桌上|手里|有人|有没有人|几个人|多少人|是谁|什么颜色|写着|写了|拍到"\
       r"|\b(see|look(ing)? at|picture|image|photo|in front|on the (desk|table)|holding|in my hands?|who is|what colou?r|written|how many (people|persons)|any(one|body)|some(one|body))\b"
ACT = r"打开|关掉|关闭|关上|关了|点亮|亮起|熄灭|灭掉|拉高|拉低|置高|置低|启动|开始|停止|停下|停掉|转正|转过来|倒过来|反过来|旋转|旋一下|输出"\
      r"|\b((turn|switch|power)\b.*\b(on|off)|light up|pull (up|down|high|low)|set\b.*\b(high|low)|start|stop|open|close|run|rotate|flip|turn)\b"
OPEN = r"为什么|为何|怎么|如何|分析|建议|能不能|可不可以|够不够|适合|评价|解释|说明"\
       r"|\b(why|how (do|does|can|should|to|come)|analy[sz]e|suggest|advice|should|enough|explain)\b"   # 光念数据不够，要模型动脑子
PEOPLE = r"几个人|多少人|有人|有没有人|几位|\bhow many (people|persons)\b|\b(any|some)(one|body)\b"
ASKING = r"怎么|如何|为什么|什么是|是什么|吗[？?]?$|^\W*(how|why|what|which|where|who|is|are|was|were|does|do|did|has|have|when (is|are|was|were|do|does|did|will|should|can))\b"
CAN = "本地模型能操作的：引脚高低电平（要说引脚号）、屏幕方向、开始和停止视觉算法。其他操作请用 aios 命令行，或切换到 Claude。"


def status_facts(s):
    hot, m = max(s["temperature_c"].values(), default=None), s["memory"]
    cpu, left = sum(s["cpu_percent"]) / max(1, len(s["cpu_percent"])), m["total_mb"] - m["used_mb"]
    bad = [t for t, on in ((tr("温度过高"), hot and hot >= 90), (tr("内存快用完了"), left < 400), (tr("磁盘快满了"), s["disk_free_gb"] < 1)) if on]
    out = [tr("总体：") + (tr("、").join(bad) if bad else tr("正常"))]
    if hot is not None:
        out.append(tr("最高温度 {:.0f} 度", hot))
    out += [tr("CPU 占用 {:.0f}%", cpu), tr("内存用了 {:.1f} GB，共 {:.1f} GB", m['used_mb'] / 1024, m['total_mb'] / 1024),
            tr("磁盘剩 {:.0f} GB", s['disk_free_gb']), tr("已开机 {} 分钟", s['uptime_s'] // 60)]
    return tr("；").join(out + [tr("{} 地址 {}", k, v) for k, v in s["ip"].items() if k.startswith(("wlan", "eth"))])


def device_facts(s):
    return tr("；").join(tr("{}：{}", n, tr('、').join(d['name'].split(': ')[0] + ('' if d.get('usb', True) else tr('（板载）')) for d in s[k]) or tr('没有接'))
                    for k, n in (("cameras", tr("相机")), ("mics", tr("麦克风")), ("speakers", tr("扬声器"))))


def imu_facts(s):
    if not s.get("source"):
        return tr("没有接 IMU")
    if s["fault"]:
        return tr("IMU 不正常：") + s["fault"]
    move, at = tr("静止") if s["still_seconds"] > 1 else tr("正在动"), s.get("placement") or {}
    note = "" if s["calibrated"] else tr("；方向按默认装法算")
    if at.get("standing") and abs(at["side_deg"]) < 45:
        side, lean = at["side_deg"], at["lean_deg"]
        return tr("横着立着，左右倾斜 {:.0f} 度，后仰 {:.0f} 度；{}{}" if lean >= 0 else "横着立着，左右倾斜 {:.0f} 度，前倾 {:.0f} 度；{}{}", abs(side), abs(lean), move, note)
    r, p = s["attitude_deg"]["roll"], s["attitude_deg"]["pitch"]
    tilt = math.degrees(math.acos(max(-1, min(1, math.cos(math.radians(r)) * math.cos(math.radians(p))))))
    pose = tr("平放，正面朝上") if tilt < 8 else tr("平放，正面朝下") if tilt > 172 else tr("没有放平，倾斜 {:.0f} 度", tilt)
    return tr("{}；{}；横滚 {:.0f} 度，俯仰 {:.0f} 度", pose, move, r, p) + note


def algo_facts(s):
    if not isinstance(s, list) or not s:
        return tr("数据页现在没有数据")
    out = []
    for e in s[:4]:
        for k, v in list(e.get("series", {}).items())[:4]:
            out.append(tr("{} 的 {}：现在 {:.3g}，最小 {:.3g}，最大 {:.3g}，平均 {:.3g}，波动 {:.3g}", e['app'], k, v['last'], v['min'], v['max'], v['mean'], v['std']))
        if "value" in e:
            out.append(tr("{} 的 {}：{}{}", e['app'], e['panel'], e['value'], e.get('unit') or ''))
    return tr("；").join(out) or tr("数据页有图像或轨迹，没有曲线和数值")


FACTS = ((r"曲线|算法|\b(curves?|plots?|algorithms?)\b", "algo.read", algo_facts),
         (r"外设|接了|插了|插着|设备|相机|摄像头|麦克风|扬声器|喇叭|音箱|\b(peripherals?|plugged|devices?|cameras?|microphones?|mics?|speakers?)\b|what('s| is) connected", "device.list", device_facts),
         (r"姿态|倾斜|平放|放平|放歪|水平|晃|IMU|加速度|陀螺|横滚|俯仰|\b(tilt(ed)?|level|flat|upright|orientation|acceleromet\w+|gyro\w*|roll|pitch)\b", "imu.read", imu_facts),
         (r"健康|状态|温度|多少度|发热|发烫|热不热|内存|CPU|BPU|磁盘|硬盘|空间|负载|卡不卡|\bIP|地址|网络|开机|运行了"
          r"|\b(health\w*|status|temperature|hot|heat\w*|warm|memory|ram|disk|storage|space|load|address|network|uptime|slow|running)\b", "system.status", status_facts))


def has(pattern, q):
    return re.search(pattern, q, re.I)


def route(q):
    """这句话要做什么：act 操作硬件，look 看相机，facts 查板子的数据，chat 直接回答。"""
    if has(ACT, q) and not has(ASKING, q):
        return "act"
    if has(LOOK, q):
        return "look"
    return "facts" if any(has(p, q) for p, _, _ in FACTS) else "chat"


def numbers(text):
    """文字里的数字；X5、wlan0 这种跟在字母后面的是名字，不算。"""
    return [float(n) for n in re.findall(r"(?<![A-Za-z\d.])\d+(?:\.\d+)?", text)]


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
        """返回回答，用提问的语言；做不到就抛 ValueError。model 是 llm.list 里的一项。"""
        with lang.using(lang.spoken(question)):
            return self._ask(question, model)

    def _ask(self, question, model):
        kind = route(question)
        data = self.photo() if kind == "look" else None
        if data and has(PEOPLE, question):
            self.ui.set_chat(note=tr("正在用 BPU 数人…"))
            n = self.do("vision.count").get("person", 0)
            return tr("画面里有 {} 个人。", n) if n > 1 else tr("画面里有 1 个人。") if n else tr("画面里没有人。")
        known = tr("；").join(fmt(self.do(name)) for p, name, fmt in FACTS if has(p, question)) if kind == "facts" else ""
        if known and not has(OPEN, question) or known == algo_facts(None):
            return known.replace(tr("；"), "\n")
        if model["status"] != "ready":
            self.ui.set_chat(note=tr("正在加载 {}，约 {} 秒…", model['name'], model['load_seconds']))
        self.do("llm.use", {"model": model["model"]})
        self.ui.set_chat(note=tr("正在看图…") if data else tr("思考中…"))
        if kind == "act":
            return self.act(question)
        if data:
            return self.say([live.image_part(data), {"type": "text", "text": question + tr("\n用中文回答，两句话以内。没有就说没有，看不清就说看不清。")}])
        if kind == "facts":
            a = self.say(tr("板子的实测数据：{}。\n问题：{}\n只根据实测数据回答，两句话以内。", known, question))
            known = known.replace(tr("；"), "\n")
            return known if not a or made_up(a, known + question) else tr("{}\n\n实测数据\n{}", a, known)
        return self.say(question)

    def say(self, content):
        a = live.llm_stream([{"role": "system", "content": tr(SYSTEM)}, {"role": "user", "content": content}], 160, self.ui.stream)
        return a or tr("（没有内容）")

    # ---- 看相机 ----
    def photo(self):
        """相机此刻的画面。没开相机就先打开，页面不在 AI 时看完就关。"""
        started = live.live("vision")["status"] not in ("running", "loading")
        if started:
            if not self.ui.devices["cameras"]:
                raise ValueError(tr("没有接相机，插上 USB 相机再问"))
            self.ui.set_chat(note=tr("正在打开相机…"))
            self.do("vision.start", {"task": "camera"})
        try:
            end = time.monotonic() + 20
            while True:
                v = live.live("vision")
                if v["status"] == "error":
                    raise ValueError(tr("相机打不开：") + v.get("error", tr("未知原因")))
                # 刚打开的头几帧曝光还没稳定
                if v["status"] == "running" and (v["task"] != "camera" or v["seq"] > 8):
                    break
                if time.monotonic() > end or v["status"] == "stopped" and not started:
                    raise ValueError(tr("没有取到相机画面"))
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
        if has(r"不要|别|不用|不许|不准|先不|\b(don'?t|do not|never|not)\b", q):
            return tr("好，没有执行任何操作。")
        if has(r"就|如果|要是|一旦|时候|每次|每隔|之后|以后|分钟|秒|小时|\b(if|when\w*|once|every|after|before|later|until|then|minutes?|seconds?|hours?)\b", q):
            return tr("没有执行任何操作。带条件或定时的事本地模型做不了，请用 aios rule add，或切换到 Claude。")
        tasks = {tr(lang.source(t["name"])): t["task"] for t in self.ui.tasks if t["ready"]}
        specs = []
        if numbers(q) and has(r"脚|灯|pin|GPIO|电平|\b(led|lights?)\b", q):
            specs.append(spec("gpio_write", tr("让一个引脚输出高电平或低电平。开灯、点亮、打开是 1；关灯、熄灭、关掉是 0"),
                              pin={"type": "integer", "description": tr("引脚号")}, level={"type": "integer", "enum": [0, 1]}))
        if has(r"屏|\b(screen|display)\b", q):
            specs.append(spec("screen_rotate", tr("转屏幕：转正、正着放是 0；倒过来、反过来是 180"), degrees={"type": "integer", "enum": [0, 180]}))
        if has(r"检测|识别|分割|姿态|分类|视觉|算法|相机|摄像头|detect|recogni|segment|\bpose|classif|vision|algorithm|camera", q):
            specs.append(spec("vision_stop", tr("停止、关掉正在跑的视觉算法或相机")))
            specs.append(spec("vision_start", tr("打开相机，或开始用相机跑一个视觉算法"),
                              task={"type": "string", "enum": [tr("只看画面"), *tasks]}))
        if not specs:
            return tr("没有执行任何操作。") + tr(CAN)
        name, args = live.llm_pick([{"role": "system", "content": tr("你控制一块开发板。按用户的要求选一个工具，参数只能取自用户的话。")},
                                    {"role": "user", "content": q}], specs)
        name = name.replace("_", ".", 1)
        if name == "gpio.write" and args.get("pin") not in numbers(q):
            return tr("没有执行任何操作。请说清楚是哪个引脚，例如「把 11 脚拉高」。")
        if name == "vision.start":
            args = {"task": {tr("只看画面"): "camera", **tasks}.get(args.get("task"))}
        c = CAPS[name]
        self.ui.set_chat(note=tr("等你批准…"))
        r = self.tools.call(name, args, ai=True, reason=tr("你说：{}", q)[:60])
        if isinstance(r, str) and lang.source(r) == DENIED:
            return tr("你没有批准，没有执行任何操作。")
        return tr("已执行：{}", describe(c, {k: args.get(k) for k in c['params']})) + (f"\n{r}" if isinstance(r, str) else "")
