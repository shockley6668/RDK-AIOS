"""能力注册表：CLI 子命令、AI 工具、MCP 工具都由这里生成，三者永远一致。

risk:
  read     只读，AI 可直接调用
  control  会改变硬件或系统状态；人在命令行直接执行，AI 调用要先经人批准
  human    只给人用，AI 看不到（例如涉及密码）
where:
  hw   由 aios-hwd（root）执行        app  由 aiosd 执行（屏幕、姿态、算法数据）
"""
import re

from .lang import tr

CAPS = {}
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list}


def P(type, desc, default=None, enum=None, min=None, max=None, optional=False):
    return {"type": type, "description": desc, "default": default, "enum": enum,
            "min": min, "max": max, "optional": optional or default is not None}


def cap(cap_name, risk, desc, /, where="hw", **params):
    def deco(fn):
        CAPS[cap_name] = {"name": cap_name, "risk": risk, "desc": desc, "where": where,
                      "params": params, "fn": fn}
        return fn
    return deco


def schema(c):
    props = {}
    for k, p in c["params"].items():
        s = {"type": p["type"], "description": tr(p["description"])}
        if p["type"] == "array":
            s["items"] = {"type": "string"}
        if p["enum"]:
            s["enum"] = p["enum"]
        props[k] = s
    return {"type": "object", "properties": props, "additionalProperties": False,
            "required": [k for k, p in c["params"].items() if not p["optional"]]}


def signature(c):
    """给模型看的一行说明，例如 gpio.write(pin:int, level:0|1) [需批准] …"""
    parts = []
    for k, p in c["params"].items():
        t = "|".join(map(str, p["enum"])) if p["enum"] else p["type"]
        parts.append(f"{k}{'?' if p['optional'] else ''}:{t}")
    return f"{c['name']}({', '.join(parts)}){tr(' [需批准]') if c['risk'] == 'control' else ''} {tr(c['desc'])}"


def validate(c, args):
    """校验并补默认值。来自 AI、MCP 或 socket 的参数一律先过这里。"""
    if not isinstance(args, dict):
        raise ValueError(tr("参数必须是对象"))
    out = {}
    for k in args:
        if k not in c["params"]:
            raise ValueError(tr("{} 没有参数 {}；可用：{}", c['name'], k, ', '.join(c['params']) or tr('无')))
    for k, p in c["params"].items():
        if args.get(k) is None:
            if not p["optional"]:
                raise ValueError(tr("缺少参数 {}：{}", k, tr(p['description'])))
            out[k] = p["default"]
            continue
        v = args[k]
        if not isinstance(v, TYPES[p["type"]]) or (isinstance(v, bool) and p["type"] != "boolean"):
            raise ValueError(tr("参数 {} 应为 {}", k, p['type']))
        if p["type"] == "array" and not all(isinstance(x, str) for x in v):
            raise ValueError(tr("参数 {} 的元素应为字符串", k))
        if p["type"] == "string" and "\0" in v:
            raise ValueError(tr("参数 {} 含有非法字符", k))
        if p["enum"] and v not in p["enum"]:
            raise ValueError(tr("参数 {} 只能是 {}", k, ' / '.join(map(str, p['enum']))))
        if (p["min"] is not None and v < p["min"]) or (p["max"] is not None and v > p["max"]):
            raise ValueError(tr("参数 {} 超出范围 {}–{}", k, p['min'], p['max']))
        out[k] = v
    return out


def describe(c, args):
    """批准时给人看的一行命令，和命令行写法一致。"""
    s = "aios " + c["name"].replace(".", " ")
    for k, p in c["params"].items():
        if args.get(k) is None or (p["optional"] and args[k] == p["default"]):
            continue
        flag = f" --{k.replace('_', '-')}"
        if p["type"] == "boolean":
            s += flag
            continue
        v = " ".join(quote(str(x)) for x in (args[k] if isinstance(args[k], list) else [args[k]]))
        s += f"{flag} {v}" if p["optional"] else f" {v}"
    return s


def quote(v):
    """和 shlex.quote 一样，只是不给中文加引号，读着清楚。"""
    return v if re.fullmatch(r"[\w./:@%+=,-]+", v) else "'" + v.replace("'", "'\\''") + "'"
