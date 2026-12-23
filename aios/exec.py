"""由 systemd 按连接启动（aios-exec@.service），标准输入输出就是那条连接。

沙箱全部由 systemd 单元提供；这里只负责执行、限时、限输出。
"""
import json
import os
import signal
import subprocess
import sys
import tempfile

LIMIT, TIMEOUT = 20000, 60


def main():
    cmd = json.loads(sys.stdin.buffer.readline(65536))["command"]
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(["/bin/bash", "-c", cmd], stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, start_new_session=True,
                             cwd=os.environ.get("HOME", "/"))
        try:
            code, note = p.wait(TIMEOUT), ""
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            code, note = p.wait(), f"超过 {TIMEOUT} 秒，已终止"
        size = out.seek(0, os.SEEK_END)
        out.seek(max(0, size - LIMIT))
        text = out.read().decode(errors="replace")
    if size > LIMIT:
        note += f" 输出共 {size} 字节，只保留最后 {LIMIT} 字节"
    json.dump({"exit_code": code, "output": text, "note": note.strip()}, sys.stdout,
              ensure_ascii=False)


if __name__ == "__main__":
    main()
