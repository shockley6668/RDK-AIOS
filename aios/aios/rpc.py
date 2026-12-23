"""守护进程共用的协议：Unix socket 上每行一个 JSON 请求，每行一个 JSON 应答。"""
import json
import logging
import os
import socket
import socketserver
import struct

from .lang import tr

log = logging.getLogger("aios.rpc")


class Remote(Exception):
    """对方明确返回的错误。"""


def call(path, method, timeout=1800, **params):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
        line = s.makefile("rb").readline()
    if not line:
        raise Remote(tr("守护进程中断了连接，看 journalctl -u aiosd -u aios-hwd"))
    r = json.loads(line)
    if not r["ok"]:
        raise Remote(r["error"])
    return r["result"]


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        cred = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        self.uid = struct.unpack("3i", cred)[1]
        for line in self.rfile:
            try:
                req = json.loads(line)
                fn = self.server.methods.get(req.get("method"))
                if fn is None:
                    raise ValueError(tr("未知方法"))
                out = {"ok": True, "result": fn(self.uid, **req.get("params", {}))}
            except Remote as e:
                out = {"ok": False, "error": str(e)}
            except (ValueError, TypeError, KeyError, AttributeError, OSError) as e:
                if not isinstance(e, ValueError):
                    log.exception(tr("请求失败"))
                out = {"ok": False, "error": str(e) or type(e).__name__}
            try:
                self.wfile.write(json.dumps(out, ensure_ascii=False).encode() + b"\n")
            except (BrokenPipeError, ConnectionResetError):
                return


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, methods):
        self.methods = methods
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        super().__init__(path, Handler)
        os.chmod(path, 0o660)
