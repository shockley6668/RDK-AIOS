"""把全部能力以 MCP（stdio）提供给电脑上的 Claude Code 等客户端：ssh 板子 aios mcp"""
import asyncio
import json
import os
import threading
import uuid

import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import __version__
from .caps import CAPS, schema
from .lang import tr
from .rpc import Remote
from .tools import visible

SAY = """这是一块 RDK X5 开发板，屏幕上会显示每个连着的 AI 工具在做什么。
在当前任务里（不管是不是跟板子有关），开始干活、要等人、做完、出错时各调用一次 agent_report，text 写一句 20 字以内的话。
会改变硬件或系统的工具要等人在屏上批准；没有批准就不要换个写法重试。"""


def tool(c):
    s = schema(c)
    desc = tr(c["desc"])
    if c["risk"] == "control":
        s["properties"]["reason"] = {"type": "string", "description": tr("给批准的人看的理由")}
        desc += tr("。需要人在触摸屏或终端（aios approve）批准，最长等 2 分钟。")
    return types.Tool(name=c["name"].replace(".", "_"), description=desc, input_schema=s,
                      annotations=types.ToolAnnotations(read_only_hint=c["risk"] == "read",
                                                        destructive_hint=c["risk"] == "control"))


class Presence:
    """告诉 aiosd 这个客户端还连着。aiosd 重启过也会重新登记。"""

    def __init__(self, call):
        self.call, self.who, self.stop = call, {"id": f"mcp:{os.getpid()}:{uuid.uuid4().hex[:8]}", "name": ""}, threading.Event()

    def meet(self, ctx):
        """第一次收到请求时才知道对方叫什么。"""
        if not self.who["name"]:
            info = getattr(ctx.session.client_params, "client_info", None)
            self.who["name"] = getattr(info, "title", None) or getattr(info, "name", None) or tr("AI 工具")
            threading.Thread(target=self.beat, daemon=True).start()

    def tell(self, event):
        try:
            self.call("agent", timeout=5, event=event, **self.who)
        except (OSError, Remote):
            pass                           # aiosd 没在跑，下次再说

    def beat(self):
        while not self.stop.is_set():
            self.tell("seen")
            self.stop.wait(20)

    def leave(self):
        self.stop.set()
        if self.who["name"]:
            self.tell("bye")


def build(call, here):
    names = {c["name"].replace(".", "_"): c["name"] for c in visible()}

    async def list_tools(ctx, params):
        here.meet(ctx)
        return types.ListToolsResult(tools=[tool(CAPS[n]) for n in names.values()])

    async def call_tool(ctx, params):
        here.meet(ctx)
        args = dict(params.arguments or {})
        reason = args.pop("reason", "")
        try:
            if params.name not in names:
                raise Remote(tr("没有这个工具：{}", params.name))
            r = await asyncio.to_thread(call, "ai", name=names[params.name], args=args, reason=reason, who=here.who)
            text, err = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False), False
        except (OSError, Remote) as e:
            text, err = f"{e}", True
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=err)

    return Server("aios-rdk", version=__version__, instructions=tr(SAY), on_list_tools=list_tools, on_call_tool=call_tool)


def main(call):
    here = Presence(call)

    async def run():
        server = build(call, here)
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())
    try:
        asyncio.run(run())
    finally:
        here.leave()
