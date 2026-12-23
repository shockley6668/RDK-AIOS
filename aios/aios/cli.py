"""aios 命令行。外设命令由能力注册表生成：aios <组> <动作> [参数]，结果是 JSON 或文本。"""
import argparse
import getpass
import json
import os
import sys
import threading

from . import __version__, config, rpc
from . import tools as _tools  # noqa: F401  注册全部能力
from .caps import CAPS, signature
from .lang import tr

GROUPS = {"system": "系统信息、日志、重启", "service": "systemd 服务", "cpu": "CPU 调频", "gpio": "40pin GPIO",
          "pwm": "硬件 PWM", "i2c": "I2C 总线", "spi": "SPI 总线", "uart": "串口", "can": "CAN / CAN FD",
          "overlay": "设备树 overlay", "bus": "40pin 总线开关", "net": "网络", "wifi": "WiFi", "camera": "MIPI / USB 相机",
          "audio": "录音和播放", "bpu": "BPU 状态", "model": "BPU 模型", "infer": "图片推理", "tros": "TogetheROS 算法",
          "device": "插着的相机、麦克风、扬声器", "vision": "实时视觉", "zoo": "官方 Model Zoo 算法", "llm": "本地大模型", "vlm": "本地看图问答",
          "speech": "语音合成", "voice": "本地语音对话", "rule": "看到什么就做什么的自动规则",
          "agent": "连着的 AI 工具在做什么", "imu": "BMI088 姿态（可选件）", "algo": "屏上的算法数据", "screen": "屏幕（可选件）"}


def call(method, **kw):
    return rpc.call(config.SOCK, method, **kw)


def add_caps(sub):
    groups = {}
    for name, c in CAPS.items():
        if c["where"] == "ai":
            continue
        g, action = name.split(".")
        if g not in groups:
            groups[g] = sub.add_parser(g, help=tr(GROUPS.get(g, g))).add_subparsers(dest="action", required=True, metavar=tr("动作"))
        p = groups[g].add_parser(action, help=tr(c["desc"]), description=tr(c["desc"]))
        for k, s in c["params"].items():
            kw = {"help": tr(s["description"]) + (tr("（默认 {}）", s['default']) if s["default"] not in (None, False) else "")}
            if s["type"] == "boolean":
                p.add_argument("--" + k.replace("_", "-"), action="store_true", **kw)
                continue
            kw["type"] = {"integer": lambda v: int(v, 0), "number": float}.get(s["type"], str)
            kw["choices"] = s["enum"]
            if s["type"] == "array":
                kw["nargs"] = "+"
            if s["optional"]:
                p.add_argument("--" + k.replace("_", "-"), default=s["default"], **kw)
            else:
                p.add_argument(k, **kw)


def confirm(item):
    print(tr("\n[需要批准 #{}] {}\n", item['id'], item['reason']) + "\n".join("    " + x for x in item["command"].split("\n")), file=sys.stderr)
    try:
        with open("/dev/tty") as tty:
            print(tr("执行吗？[y/N] "), end="", file=sys.stderr, flush=True)
            ok = tty.readline().strip().lower() in ("y", "yes", "是")
    except OSError:
        return
    try:
        call("decide", id=item["id"], ok=ok)
    except rpc.Remote as e:
        print(e, file=sys.stderr)


def ask(question):
    """在终端提问时，批准请求直接在这个终端里确认（触摸屏上点也行，先到先算）。"""
    done = threading.Event()

    def watch():
        seen = {i["id"] for i in call("pending")}   # 只处理这次提问引出的请求
        while not done.wait(0.5):
            for i in call("pending"):
                if i["id"] not in seen:
                    seen.add(i["id"])
                    confirm(i)
    if sys.stdin.isatty():
        threading.Thread(target=watch, daemon=True).start()
    try:
        return call("ask", question=question)
    finally:
        done.set()


def approve():
    if not sys.stdin.isatty():
        raise rpc.Remote(tr("批准必须在交互终端里进行"))
    items = call("pending")
    for i in items:
        confirm(i)
    return None if items else tr("没有等待批准的请求")


def calibrate():
    print(tr("标定 IMU 相对屏幕的安装方向，两步，每步放稳后按回车。"))
    input(tr("1/2  屏幕朝天花板，平放在桌上 … "))
    call("calibrate", pose="flat")
    input(tr("2/2  把屏幕竖起来，底部横条在下、标题在上，扶稳 … "))
    call("calibrate", pose="upright")
    return tr("完成，姿态页上的板子应该和手里的一致了。")


def connect():
    """步骤里的地址用对方连进来时用的那个。"""
    from .agents import guide
    from .system import addresses
    me = os.environ.get("SSH_CONNECTION", "").split()
    ip = me[2] if len(me) == 4 else next((a for k, a in addresses().items() if k.startswith(("wlan", "eth"))), tr("板子的地址"))
    return guide(getpass.getuser(), ip, int(me[3]) if len(me) == 4 else 22)


def parser():
    p = argparse.ArgumentParser(prog="aios", description=tr("RDK 的 AI Native 命令行：外设、系统、BPU 推理和 AI 助手"))
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True, metavar=tr("命令"))
    a = sub.add_parser("ask", help=tr("用自然语言问 AI、看相机或操作板子；默认由板上的模型回答，不联网"))
    a.add_argument("question", nargs="+")
    sub.add_parser("approve", help=tr("处理 AI 正在等待批准的操作"))
    sub.add_parser("tools", help=tr("列出 AI 能用的全部能力"))
    sub.add_parser("connect", help=tr("给 AI 工具看的连接步骤：对它说「运行 ssh 板子 aios connect，照它说的做」"))
    sub.add_parser("mcp", help=tr("以 MCP 服务器运行，供 Claude Code 等客户端使用"))
    sub.add_parser("status", help=tr("aios 自身状态"))
    sub.add_parser("doctor", help=tr("检查安装，以及屏幕、触摸和 IMU（接了才查）"))
    a = sub.add_parser("calibrate", help=tr("标定 IMU 安装方向，或重新校准触摸"))
    a.add_argument("what", nargs="?", choices=["imu", "touch"], default="imu")
    a = sub.add_parser("page", help=tr("切换屏幕页面"))
    a.add_argument("name", help=" / ".join(map(tr, ("主页", "应用", "相机", "AI", "Agent", "Model Zoo", "姿态", "轨迹", "系统", "语音", "数据", "设置"))))
    a = sub.add_parser("demo", help=tr("往数据页推示例数据"))
    a.add_argument("seconds", nargs="?", type=float, default=60)
    add_caps(sub)
    return p


def dispatch(o):
    if o.cmd == "ask":
        return ask(" ".join(o.question))
    if o.cmd == "approve":
        return approve()
    if o.cmd == "tools":
        return "\n".join(signature(c) for c in _tools.visible())
    if o.cmd == "status":
        return call("status")
    if o.cmd == "page":
        return call("page", name=o.name)
    if o.cmd == "calibrate":
        return call("touch_reset") if o.what == "touch" else calibrate()
    if o.cmd == "demo":
        from .viz import demo
        return demo(o.seconds, tr)
    if o.cmd == "connect":
        return connect()
    if o.cmd == "mcp":
        from .mcp_server import main as mcp_main
        return mcp_main(call)
    c = CAPS[f"{o.cmd}.{o.action}"]
    args = {k: getattr(o, k) for k in c["params"] if getattr(o, k) is not None}
    if c["name"] == "wifi.connect" and "password" not in args:
        args["password"] = getpass.getpass(tr("WiFi 密码（开放网络直接回车）：")) or None
    if c["where"] == "hw":
        return rpc.call(config.HW_SOCK, "do", name=c["name"], args=args)
    return call("do", name=c["name"], args=args)


def main():
    o = parser().parse_args()
    if o.cmd == "doctor":
        from .doctor import Doctor
        return Doctor().run()
    try:
        r = dispatch(o)
        if r is not None:
            print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=2))
    except (FileNotFoundError, ConnectionRefusedError):
        print(tr("aios 服务没有运行：systemctl status aiosd aios-hwd"), file=sys.stderr)
        return 1
    except PermissionError:
        print(tr("没有权限：sudo usermod -aG aios $USER，然后重新登录"), file=sys.stderr)
        return 1
    except rpc.Remote as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
