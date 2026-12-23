"""aios doctor：从接线到界面逐项检查，指出下一步该做什么。不需要 aiosd 在运行。"""
import glob
import math
import os
import re
import subprocess
import time

from . import config, imu, live, rpc
from .lang import tr

OK, BAD, WARN = "\033[32m✓\033[0m", "\033[31m✗\033[0m", "\033[33m!\033[0m"
class Doctor:
    def __init__(self):
        self.failed = 0

    def say(self, mark, text, hint=""):
        self.failed += mark == BAD
        print(f" {mark} {text}" + (f"\n     → {hint}" if hint else ""))

    def run(self):
        text = config.read(config.sys("/boot/config.txt"), "")
        enabled = re.findall(r"^\s*dtoverlay=(\S+)", text, re.M)
        print(tr("服务"))
        self.service()
        print(tr("本地大模型"))
        self.llm()
        has_imu, has_lcd = "aios-bmi088-i2c" in enabled, any(e in enabled for e in ("aios-lcd35f", "overlay-st7796s"))
        bad = [e for e in enabled if e.startswith("dtoverlay_imu_bmi088")]
        if bad and has_lcd:
            print(tr("启动配置"))
            self.say(BAD, tr("{} 会关掉屏幕用的 SPI1", bad[0]), tr("换成 aios 的驱动：sudo ./install.sh --imu，然后重启"))
        print("IMU")
        if has_imu or bad:
            self.imu()
        else:
            self.say(WARN, tr("没有启用（可选件）"), tr("接了 BMI088 就运行 sudo ./install.sh --imu"))
        print(tr("屏幕和触摸"))
        if has_lcd:
            self.screen()
        else:
            self.say(WARN, tr("没有启用（可选件）"), tr("接了微雪 3.5 寸屏就运行 sudo ./install.sh --screen"))
        print(tr("\n没有发现问题。") if not self.failed else tr("\n有 {} 项不正常，先处理最上面的一项。", self.failed))
        return 1 if self.failed else 0

    def llm(self):
        here = {m["name"]: live.llm_dir(k) for k, m in live.MODELS.items()}
        for name, d in here.items():
            if d:
                self.say(OK, tr("{}：{}", name, d))
        if not any(here.values()):
            self.say(WARN, tr("没有安装（可选件）"), tr("装了才能不联网看图、问答，装法见 README 的「本地大模型」"))

    def imu(self):
        d = config.sys("/sys/bus/i2c/devices/5-0019")
        if not os.path.isdir(config.sys("/sys/module/aios_bmi088")):
            return self.say(BAD, tr("内核模块 aios_bmi088 没有加载"), tr("当前内核 {}，随附模块只适用于 6.1.83；"
                            "刚装好就重启一次，其他内核用 kernel/build.sh 重新编译", os.uname().release))
        if not os.path.islink(d + "/driver"):
            return self.say(BAD, tr("驱动没有绑定到 BMI088"), tr("看 dmesg | grep bmi088；aios i2c scan 5 里有陀螺仪的地址 0x69" if self.answers(0x69) else
                            "看 dmesg | grep bmi088；aios i2c scan 5 里没有陀螺仪的地址 0x69：断电后检查模块有没有压到底、跳线帽是不是在 I2C 侧"))
        self.say(OK, tr("驱动 aios_bmi088 已绑定"))
        iio = imu.find_iio()
        if not iio:
            return self.say(BAD, tr("没有 IIO 设备，读不到数据"), tr("看 dmesg | grep bmi088"))
        acc_g, dps = imu.read_ranges(*iio)
        rows = []
        for _ in range(20):
            v = [config.read(f"{iio[i // 3]}/in_{('accel', 'anglvel')[i // 3]}_{'xyz'[i % 3]}_raw") for i in range(6)]
            if None not in v:
                rows.append([int(x) for x in v])
        if len(rows) < 10 or not acc_g or not dps:
            return self.say(BAD, tr("加速度计或陀螺仪读不出来"), tr("看 dmesg | grep bmi088"))
        mean = [sum(r[i] for r in rows) / len(rows) for i in range(6)]
        if len({tuple(r) for r in rows}) == 1:
            return self.say(BAD, tr("IMU 数值一直不变"), tr("传感器可能没在采样，看 dmesg | grep bmi088"))
        norm = math.sqrt(sum(v * v for v in mean[:3])) * acc_g * imu.G / 32768
        rate = math.sqrt(sum(v * v for v in mean[3:])) * dps / 32768
        self.say(OK if 9.3 < norm < 10.3 else BAD,
                 tr("静止加速度 {:.2f} m/s²（应约 9.8），量程 ±{} g", norm, acc_g),
                 "" if 9.3 < norm < 10.3 else tr("检查时板子要放稳；仍不对说明量程或数据有问题"))
        self.say(OK if rate < 3 else WARN, tr("静止角速度 {:.2f} °/s，量程 ±{} °/s", rate, dps),
                 "" if rate < 3 else tr("板子在动，或零偏偏大"))
        try:
            fault = rpc.call(config.SOCK, "status", 10)["imu"]["fault"]
            self.say(BAD if fault else OK, tr("aiosd 收到数据{}", tr('：') + fault if fault else ''), tr("看 journalctl -u aiosd -b") if fault else "")
        except (OSError, rpc.Remote) as e:
            self.say(WARN, tr("问不到 aiosd 有没有收到数据：{}", e))
        lost = config.read(iio[1] + "/samples_lost", "0")
        self.say(OK if lost == "0" else WARN, tr("开机以来：屏幕把加速度计踢出总线后拉回 {} 次，"
                 "陀螺仪丢 {} 帧", config.read(iio[0] + '/csb1_recoveries', '?'), lost), "" if lost == "0" else tr("少量可以忽略；一直在涨就看 dmesg | grep bmi088"))
        if not os.path.exists(config.STATE + "/mount.json"):
            self.say(OK, tr("IMU 方向按默认装法（官方转接板，屏在背面）；角度不对就运行 aios calibrate"))

    @staticmethod
    def answers(addr):
        try:
            found = rpc.call(config.HW_SOCK, "do", 20, name="i2c.scan", args={"bus": 5})["found"]
            return any(int(f["addr"], 16) == addr for f in found)
        except (OSError, rpc.Remote):
            return False

    def screen(self):
        rel = os.uname().release
        for m in ("panel_mipi_dbi",):
            if not os.path.isdir(config.sys("/sys/module/" + m)):
                self.say(BAD, tr("内核模块 {} 没有加载", m), tr("当前内核 {}，随附模块只适用于 6.1.83；"
                         "其他内核用 kernel/build.sh 重新编译", rel))
        if not os.path.exists(config.sys("/lib/firmware/st7796s.bin")):
            self.say(BAD, tr("缺少 /lib/firmware/st7796s.bin"), tr("重新运行 install.sh"))
        fbs = [d for d in glob.glob(config.sys("/sys/class/graphics/fb[0-9]*"))
               if "mipi-dbi" in config.read(d + "/name", "")]
        self.say(OK if fbs else BAD, tr("屏幕帧缓冲 {}", os.path.basename(fbs[0])) if fbs else tr("没有微雪屏的帧缓冲"),
                 "" if fbs else tr("看 dmesg | grep -iE 'mipi|st7796|spi'"))
        for card in glob.glob(fbs[0] + "/device/drm/card[0-9]") if fbs else []:
            r = subprocess.run(["udevadm", "info", "-q", "property", "-n", "/dev/dri/" + os.path.basename(card)],
                               capture_output=True, text=True)
            if "ID_SEAT=seat-aios" not in r.stdout:
                self.say(BAD, tr("桌面还占着这块屏，aios 的画面显示不出来"), tr("sudo ./install.sh --screen，然后重启"))
        t = imu.find_event("Goodix Capacitive TouchScreen")
        self.say(OK if t else BAD, tr("触摸 GT911") if t else tr("没有触摸设备（GT911，i2c5 0x5d）"),
                 "" if t else tr("TP_RST 没有引到走针，地址由上电时 INT 电平决定；aios i2c scan 5 若显示 0x14，把 overlay 里的地址改成 0x14"))

    def service(self):
        for unit in ("aiosd.service", "aios-hwd.service", "aios-exec.socket"):
            r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
            s = r.stdout.strip() or tr("未知")
            self.say(OK if s == "active" else BAD, tr("{}：{}", unit, s),
                     "" if s == "active" else tr("看 journalctl -u {} -b", unit))
        if os.path.exists(config.SOCK) and not os.access(config.SOCK, os.R_OK | os.W_OK):
            self.say(WARN, tr("当前用户不在 aios 组"), tr("sudo usermod -aG aios $USER，然后重新登录"))
