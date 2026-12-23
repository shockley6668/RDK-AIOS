"""aios-hwd：以 root 执行硬件能力。只认注册表里的能力和校验过的参数，不接受任意命令。

能连上 socket 的只有 root 和 aios 组。AI 的批准流程在 aiosd 里，不在这里。
"""
import logging
import os
import shutil

from . import config
from . import hw, lang, live, zoo  # noqa: F401  注册能力
from .caps import CAPS, describe, validate
from .lang import tr
from .rpc import Server

log = logging.getLogger("aios.hw")


def do(uid, name, args):
    lang.refresh()                         # 刚换过语言，这次就要用上
    c = CAPS.get(name)
    if c is None or c["where"] != "hw":
        raise ValueError(tr("没有这个能力：{}", name))
    args = validate(c, args)
    if c["risk"] != "read":
        safe = {k: "***" if k == "password" and v else v for k, v in args.items()}
        log.info("uid=%s %s", uid, describe(c, safe))
    return c["fn"](**args)


def main():
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    s = Server(config.HW_SOCK, {"do": do})
    shutil.chown(config.HW_SOCK, group="aios")
    os.umask(0o022)
    log.info(tr("就绪，%d 项能力"), sum(c["where"] == "hw" for c in CAPS.values()))
    s.serve_forever()
