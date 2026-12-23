"""不需要板子的测试：用假的 /sys 树、假的屏幕和本地假 API。运行：pytest tests"""
import json
import math
import os
import re
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE + "/../aios")
from aios import agents, apps, caps, config, devices, draw, en, fusion, hw, hwd, imu, lang, live as live_mod, local, odom, rpc, rules, screen, tools, ui, viz, zoo  # noqa: E402
from aios.agent import Agent  # noqa: E402
from aios.daemon import App  # noqa: E402


def put(root, path, text=""):
    p = root / path.lstrip("/")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(text))
    return p


@pytest.fixture(autouse=True)
def chinese(monkeypatch):
    """下面的测试大多对照中文原文；英文界面的测试在最后，用 english 换过去。"""
    monkeypatch.setenv("AIOS_LANG", "zh")
    lang.refresh()


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    put(tmp_path, "/sys/class/socinfo/soc_name", "X5")
    put(tmp_path, "/sys/class/socinfo/board_id", "302")
    put(tmp_path, "/usr/lib/python3/dist-packages/Hobot/GPIO/gpio_pin_data.py", '''
P = "soc/34000000.a55_apb0/34170000.pwm"
RDK_X5_PIN = [["g", 390, 3, 2, "SDA", "I2C5_SDA", None, None], ["g", 380, 11, 17, "GPIO17", "UART7_TXD", None, None],
              ["g", 357, 33, 13, "PWM", "PWM7", P, 1]]
ALL_BOARD_DATA_X5 = [{"board_name": "RDK_X5", "pin_info": RDK_X5_PIN, "board_id": 0x302}]
ALL_BOARD_DATA_X3 = []''')
    return tmp_path


# ---------------------------------------------------------------- 姿态
def rot(m, v):
    return [sum(a * b for a, b in zip(r, v)) for r in m]


def test_fusion_tracks_motion():
    f, errs = fusion.Mahony(), []
    def truth(t):
        return 40 * math.sin(1.1 * t), 25 * math.sin(0.7 * t), 30 * math.sin(0.4 * t)
    for i in range(400 * 20):
        t, h = i / 400, 1e-4
        r, p, _ = (math.radians(v) for v in truth(t))
        dr, dp, dy = (math.radians(a - b) / (2 * h) for a, b in zip(truth(t + h), truth(t - h)))
        w = (dr - math.sin(p) * dy, math.cos(r) * dp + math.sin(r) * math.cos(p) * dy,
             -math.sin(r) * dp + math.cos(r) * math.cos(p) * dy)
        a = (-math.sin(p) * fusion.G, math.sin(r) * math.cos(p) * fusion.G, math.cos(r) * math.cos(p) * fusion.G)
        f.update(w, a, 1 / 400)
        errs.append(max(abs(x - y) for x, y in zip(f.euler(), truth(t + 1 / 400))))
    assert max(errs) < 1.5


def test_fusion_removes_bias_when_still():
    f = fusion.Mahony()
    for _ in range(400 * 30):
        f.update((0.01, -0.008, 0.012), (0, 0, fusion.G), 1 / 400)
    assert abs(f.euler()[2]) < 2.5         # 不校零偏会漂 20 度
    assert abs(f.bias[2] - 0.012) < 1e-3


def test_fusion_with_sparse_accelerometer():
    """屏幕刷新时加速度约 4 Hz、陀螺仪 400 Hz：不能误报剧烈运动，倾角和零偏照样收敛。"""
    f, tilt = fusion.Mahony(), math.radians(20)
    f.update([0, 0, 0], [0, 0, 9.8], 0.0025)
    bias = [0.01, -0.005, 0.003]
    for i in range(400 * 20):
        f.update(bias, [0, 9.8 * math.sin(tilt), 9.8 * math.cos(tilt)] if i % 100 == 0 else None, 0.0025)
        assert f.trust
    assert abs(f.euler()[0] - 20) < 0.3 and f.still > 5
    assert all(abs(b - c) < 1e-3 for b, c in zip(f.bias, bias))
    f.update(bias, [0, 0, 20], 0.0025)
    f.update(bias, None, 0.0025)
    assert not f.trust                                     # 真的剧烈运动要保持到下一个样本


def test_mount_calibration():
    truth = [[0, 1, 0], [0, 0, 1], [1, 0, 0]]              # 传感器系 -> 屏幕系
    inv = [list(c) for c in zip(*truth)]
    m = fusion.mount_from_gravity(rot(inv, [0, 0, 9.8]), rot(inv, [0, 9.8, 0]))
    assert all(abs(a - b) < 1e-9 for r, s in zip(m, truth) for a, b in zip(r, s))
    with pytest.raises(ValueError):
        fusion.mount_from_gravity([0, 0, 9.8], [0, 0.5, 9.7])


def test_fusion_without_fresh_acceleration():
    f = fusion.Mahony()
    f.update((0, 0, 0), (0, 0, fusion.G), 1 / 400)
    for _ in range(400):
        f.update((math.radians(30), 0, 0), None, 1 / 400)
    assert abs(f.euler()[0] - 30) < 0.1


def test_merge_pairs_each_gyro_sample_with_latest_acceleration():
    ms = 1_000_000
    out = list(imu.merge([(1, 1, 1, 10 * ms), (2, 2, 2, 12 * ms)],
                         [(7, 7, 7, 9 * ms), (8, 8, 8, 11 * ms), (9, 9, 9, 40 * ms)]))
    assert out == [(9 * ms, [1, 1, 1, 7, 7, 7], True), (11 * ms, [1, 1, 1, 8, 8, 8], True),
                   (40 * ms, [2, 2, 2, 9, 9, 9], False)]


def fake_iio(root, n, name, attrs):
    d = f"/sys/bus/iio/devices/iio:device{n}/"
    for k, v in {"name": name, "buffer/enable": "1", "buffer/watermark": "1", **attrs}.items():
        put(root, d + k, v)


def test_imu_reads_iio_buffers_and_detects_stuck_data(root, monkeypatch):
    monkeypatch.setattr(config, "STATE", str(root))
    assert imu.find_iio() is None
    fake_iio(root, 1, "bmi088-accel", {"in_accel_scale": "0.003591309", "in_temp_raw": "-7"})
    fake_iio(root, 2, "bmi088-gyro", {"in_anglvel_scale": "0.000532632"})
    m, (acc, gyr) = imu.Imu(), imu.find_iio()
    assert imu.read_ranges(acc, gyr) == (12, 1000) and imu.read_temp(acc) == 22.1
    (root / "dev").mkdir(exist_ok=True)
    for n, v in ((1, (0, 0, 2730)), (2, (1, 2, 3))):
        (root / f"dev/iio:device{n}").write_bytes(b"".join(imu.FRAME.pack(*v, i * 2_500_000) for i in range(1, 100)))
    m.acc_g, m.gyr_dps = 12, 1000
    monkeypatch.setattr(m, "feed", lambda *a, feed=m.feed: feed(*a) if m._count < 90 else (_ for _ in ()).throw(EOFError))
    with pytest.raises(EOFError):
        m._run_iio(acc, gyr)
    assert abs(m.sample[1][2] + 9.8) < 0.01 and m.fault() is None and m.source == "iio"     # 芯片背对屏幕
    put(root, "/sys/bus/iio/devices/iio:device2/buffer/enable", "0")
    with pytest.raises(OSError, match="71-aios-imu"):
        m._run_iio(acc, gyr)
    monkeypatch.undo()
    for _ in range(300):
        m.feed([0, 0, 2730, 1, 2, 3], 0.01)
    assert "不变" in m.fault()


# ---------------------------------------------------------------- 外设
def test_gpio_refuses_bus_pins_and_writes(root):
    put(root, "/sys/bus/i2c/devices/i2c-5/name", "x")
    with pytest.raises(ValueError, match="I2C5"):
        hw.gpio_write(3, 1)
    g = "/sys/class/gpio/"
    put(root, g + "export"), put(root, g + "gpio380/direction", "in"), put(root, g + "gpio380/value", "1")
    hw.gpio_write(11, 1)
    assert (root / "sys/class/gpio/gpio380/direction").read_text() == "high"
    with pytest.raises(ValueError, match="电源"):
        hw.gpio_write(1, 1)
    assert [p["used_by"] for p in hw.gpio_list()] == ["I2C5", None, None]
    put(root, "/sys/kernel/debug/gpio", "gpiochip0: GPIOs 379-395\n gpio-380 (                    |reset               ) out hi \n")
    assert [p["used_by"] for p in hw.gpio_list()] == ["I2C5", "reset", None]


def test_pwm_values(root):
    d = "/sys/devices/platform/soc/34000000.a55_apb0/34170000.pwm/pwm/pwmchip4/"
    for f, v in (("export", ""), ("pwm1/period", 0), ("pwm1/duty_cycle", 0), ("pwm1/enable", 0)):
        put(root, d + f, v)
    hw.pwm_set(33, 50, 7.5)
    p = root / (d.lstrip("/") + "pwm1")
    assert [(p / n).read_text() for n in ("period", "duty_cycle", "enable")] == ["20000000", "1500000", "1"]
    with pytest.raises(ValueError, match="没有硬件 PWM"):
        hw.pwm_set(11, 50, 5)


def test_config_txt_edit_is_backed_up(root):
    p = put(root, "/boot/config.txt", "# 注释\ndtoverlay=overlay-st7796s\ndtparam=uart3=on\nion=ion_cma_size=0x1\n")
    put(root, "/boot/overlays/dtoverlay_pwm3.dtbo")
    old = p.read_text()
    hw.overlay_enable("dtoverlay_pwm3"), hw.bus_set("uart3", "off")
    assert p.read_text() == old.replace("dtparam=uart3=on\n", "") + "dtoverlay=dtoverlay_pwm3\ndtparam=uart3=off\n"
    assert any(b.read_text() == old for b in p.parent.glob("config.txt.aios-*"))
    hw.overlay_disable("dtoverlay_pwm3")
    assert "pwm3" not in p.read_text() and "overlay-st7796s" in p.read_text()
    for bad in ("../../etc/x", "none"):
        with pytest.raises(ValueError):
            hw.overlay_enable(bad)


def test_i2c_write_protects_bound_devices(root):
    put(root, "/sys/bus/i2c/devices/5-005d/name", "gt911")
    os.symlink("/sys/bus/i2c/drivers/Goodix-TS", root / "sys/bus/i2c/devices/5-005d/driver")
    (root / "sys/bus/i2c/devices/5-005d/driver").unlink()
    (root / "drv/Goodix-TS").mkdir(parents=True)
    os.symlink(root / "drv/Goodix-TS", root / "sys/bus/i2c/devices/5-005d/driver")
    with pytest.raises(ValueError, match="Goodix-TS"):
        hw.i2c_write(5, "0x5d", "0", "00")


@pytest.mark.parametrize("fn,args", [
    (hw.service_status, ("--now",)), (hw.can_status, ("can0; reboot",)), (hw.tros_launch, ("a;b", "x.launch.py", [])),
    (hw.uart_exchange, ("/dev/mem", 115200, "", None, 1)), (hw.camera_snap, ("/etc/passwd", 640, 480)),
    (hw.model_info, ("/etc/passwd",)), (hw.audio_play, ("/etc/shadow", "default")), (hw.system_logs, ("a b", "err", 5, False))])
def test_bad_arguments_rejected(fn, args):
    with pytest.raises(ValueError):
        fn(*args)


def test_every_cap_has_valid_schema_and_cli():
    from aios import cli
    p = cli.parser()
    for c in caps.CAPS.values():
        s = caps.schema(c)
        assert set(s["required"]) <= set(s["properties"]) and caps.signature(c)
        if c["where"] == "app":
            assert hasattr(tools.Tools, "t_" + c["name"].replace(".", "_"))
    o = p.parse_args(["pwm", "set", "33", "50", "7.5"])
    assert (o.pin, o.freq, o.duty) == (33, 50.0, 7.5)
    c = caps.CAPS["pwm.set"]
    assert caps.describe(c, {"pin": 33, "freq": 50, "duty": 7.5}) == "aios pwm set 33 50 7.5"
    for bad in ({}, {"pin": True, "freq": 1, "duty": 1}, {"pin": 33, "freq": 50, "duty": 101}, {"pin": 1, "freq": 1, "duty": 1, "x": 1}):
        with pytest.raises(ValueError):
            caps.validate(c, bad)


def test_infer_refuses_when_sample_would_download(root, monkeypatch):
    ran = []
    monkeypatch.setattr(hw, "run", lambda cmd, *a, **k: ran.append(cmd) or "[BPU_PLAT]banner\n\x1b[33mwarn\nkite 0.9\n")
    monkeypatch.setattr(hw, "OUT", str(root / "out"))
    img = put(root, "/a.jpg", "x")
    f = put(root, hw.SAMPLES + "/02_detection_sample/01_x/det.py", """p.add_argument('--model-path', type=str,
        # default='/old.bin',
        default='m.bin', help='(x)')\np.add_argument('--test-img')\np.add_argument('--img-save-path')""")
    assert hw.infer_list()["det"]["ready"] is False
    with pytest.raises(ValueError, match="默认模型不在本机"):
        hw.infer_run("det", str(img), None, None)
    assert not ran
    (f.parent / "m.bin").write_text("m")
    assert hw.infer_run("det", str(img), None, None)["result"] == "kite 0.9" and "--img-save-path" in ran[0]


def test_bench_output_is_structured(root, monkeypatch):
    m = put(root, "/m.bin", "x")
    monkeypatch.setattr(hw, "run", lambda *a, **k: "Frame count: 100,  Thread Average: 7.165290 ms,  thread max latency: 8.380000 ms,"
                        "  thread min latency: 5.798000 ms,  FPS: 139.180786\n")
    r = hw.model_bench(str(m), 100, 1)
    assert r["fps"] == 139.18 and r["latency_ms"] == {"avg": 7.17, "min": 5.8, "max": 8.38}


def test_hwd_only_runs_registered_hw_caps():
    for name in ("shell.run", "imu.read", "os.system", ""):
        with pytest.raises(ValueError):
            hwd.do(0, name, {})


# ---------------------------------------------------------------- 屏幕
class Panel(screen.Drm):
    """不碰内核的 DRM：px 就是屏上看到的，sent 是送过的矩形。"""
    def _setup(self):
        import numpy as np
        self.px, self.old, self.id, self.sent = np.zeros((320, 480), np.uint16), np.zeros((320, 480), np.uint16), 1, []

    def _io(self, nr, fmt, *args):
        import ctypes
        self.sent.append(tuple((ctypes.c_uint16 * 4).from_address(args[4])))


def panel(root):
    put(root, "/sys/class/drm/card0/dev", "226:0"), put(root, "/dev/dri/card0")
    (root / "sys/bus/panel-mipi-dbi-spi").mkdir(parents=True, exist_ok=True), (root / "sys/class/drm/card0/device").mkdir()
    os.symlink(root / "sys/bus/panel-mipi-dbi-spi", root / "sys/class/drm/card0/device/driver")


def test_only_changed_rectangles_are_sent(root):
    from PIL import Image
    panel(root)
    with pytest.raises(OSError, match="归桌面"):
        Panel()                            # 没拿到屏就不能画，也就不会收触摸
    put(root, "/run/udev/data/c226:0", "E:ID_SEAT=seat-aios\n")
    fb, full = Panel(), (0, 0, 480, 320)
    img = Image.new("RGB", (480, 320), (255, 0, 0))
    assert fb.push(img, full) == 480 * 320 and (fb.px == 0xF800).all()
    assert fb.push(img, full) == 0 and len(fb.sent) == 1                                 # 没变化就不传
    img.paste((0, 0, 255), (10, 100, 20, 103)), img.paste((0, 0, 255), (400, 300, 410, 310))
    assert fb.push(img, full) == 130 and sorted(fb.sent[1:]) == [(10, 100, 20, 103), (400, 300, 410, 310)]
    assert fb.px[101, 15] == fb.px[305, 405] == 0x1F and (fb.px == 0x1F).sum() == 130
    img.paste((0, 255, 0), (0, 0, 480, 320))
    fb.push(img, (100, 50, 200, 90))
    assert (fb.px == 0x7E0).sum() == 4000 and fb.px[50, 100] == 0x7E0                    # 只看指定的那一块


def test_cuts_cover_every_change():
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(1)
    for n in (1, 5, 40):
        diff = np.zeros((320, 480), bool)
        for y, x in zip(rng.integers(0, 310, n), rng.integers(0, 470, n)):
            diff[y:y + 9, x:x + 7] = True
        left, boxes = diff.copy(), screen.cuts(diff)
        for x0, y0, x1, y1 in boxes:
            left[y0:y1, x0:x1] = False
        assert not left.any() and 1 <= len(boxes) <= 8


def test_touch_parser_and_flip(root, monkeypatch):
    ev = [(0, 0, 3, 0x35, 30), (0, 0, 3, 0x36, 100), (0, 0, 1, 0x14A, 1), (0, 0, 0, 0, 0), (0, 0, 1, 0x14A, 0), (0, 0, 0, 0, 0)]
    assert list(screen.TouchParser().feed(ev)) == [("down", 30, 100), ("up", 30, 100)]
    from PIL import Image
    panel(root), put(root, "/run/udev/data/c226:0", "E:ID_SEAT=seat-aios\n")
    monkeypatch.setattr(config, "FLIP", True)
    fb, img = Panel(), Image.new("RGB", (480, 320))
    img.putpixel((3, 0), (255, 0, 0))
    assert fb.push(img, (0, 0, 480, 24)) == 1 and fb.px[319, 476] == 0xF800 and fb.sent == [(476, 319, 477, 320)]


def test_rotate(app, monkeypatch):
    monkeypatch.setattr(config, "FLIP", False)
    u, im = app.ui, app.imu
    before = u.cal
    im.set_mount([[0, 1, 0], [-1, 0, 0], [0, 0, 1]])
    x, y = screen.touch_map(100, 50, before)
    m = ui.Modal.choose("？", ["甲", "乙"], 60)
    m.shown = 1.0
    u.open(m)
    app.tools.t_screen_rotate(180)
    while not u.events.empty():
        u._event(*u.events.get())
    assert config.FLIP and m.shown is None                 # 弹窗按钮换了位置，要重新给人看清楚的时间
    assert screen.touch_map(100, 50, u.cal) == (screen.W - 1 - x, screen.H - 1 - y)
    assert im.mount == [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    # 重启后：校准文件是转之前存的，也能换算；方向和安装矩阵都记得
    with open(config.STATE + "/touch.json", "w") as f:
        json.dump({"x": before[0], "y": before[1], "flip": False}, f)
    assert ui.UI._load_cal() == u.cal and config._flip() is True
    assert type(im)().mount == im.mount
    im.set_mount(im.mount)                                 # 倒着时标定，存的仍是正着的矩阵
    app.tools.t_screen_rotate(0)
    while not u.events.empty():
        u._event(*u.events.get())
    assert not config.FLIP and u.cal == before and im.mount == [[0, 1, 0], [-1, 0, 0], [0, 0, 1]]
    with pytest.raises(ValueError):
        caps.validate(caps.CAPS["screen.rotate"], {"degrees": 90})


class FakeFb:
    name = "DRM 16bpp"

    def push(self, img, box):
        assert 0 <= box[0] < box[2] <= 480 and 0 <= box[1] < box[3] <= 320, box
        return 0


class FakeTouch:
    present = True


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k, v in (("SOCK", "a.sock"), ("VIZ_SOCK", "v.sock"), ("HW_SOCK", "h.sock"), ("EXEC_SOCK", "e.sock")):
        monkeypatch.setattr(config, k, str(tmp_path / v))
    monkeypatch.setattr(config, "STATE", str(tmp_path))
    monkeypatch.setattr(config, "ALLOW", set())
    a = App(fb=FakeFb())
    a.ui.touch, a.ui.cal = FakeTouch(), (True, False)
    return a


@pytest.mark.parametrize("cal", [(True, False), (False, True), (False, False), (True, True)])
def test_touch_calibration(app, cal):
    u = app.ui
    u.cal = None
    def press(x, y):                       # 屏幕坐标 -> 这种方向的芯片会报的原始值
        u._on_touch("up", 319 - y if cal[1] else y, 479 - x if cal[0] else x, 1.0)
        u._event(*u.events.get_nowait())
    u._draw()
    assert "cal" in u.last and not u.touchable()
    press(240, 200)                        # 没点准
    assert u._cal_bad and not u.cal
    press(66, 75), press(66, 75)           # 第二次应点右边，却又点了左边
    assert not u.cal
    press(66, 75), press(410, 64)
    assert u.cal == cal and u._load_cal() == cal and u.touchable()
    u._on_touch("down", 319 - 20 if cal[1] else 20, 479 - 30 if cal[0] else 30, 2.0)
    assert u.events.get_nowait() == ("down", 30, 20, 2.0)


def tap(u, x, y, wait=0.8):
    u._draw()                              # 触发显示，记下弹出时间
    t = time.monotonic() + wait
    u._event("down", x, y, t), u._event("up", x, y, t + 0.1)


def press(u, name):
    """像手指一样点一下叫这个名字的按钮，等动画播完。"""
    x0, y0, x1, y1 = next(h.box for h in u.hots() if h.name == name)
    tap(u, (x0 + x1) / 2, (y0 + y1) / 2)
    return u.settle()


def drag(u, points, dt=0.02):
    """手指沿着这些点划过去。"""
    t = time.monotonic()
    for i, (x, y) in enumerate(points):
        u._event("move" if i else "down", x, y, t + i * dt)
        u._draw()
    u._event("up", *points[-1], t + len(points) * dt)


def see(u, page):
    u.goto(page)
    while not u.events.empty():
        u._event(*u.events.get_nowait())
    return u.settle()


def in_thread(fn):
    out = []
    def run():
        try:
            out.append(fn())
        except Exception as e:
            out.append(e)
    t = threading.Thread(target=run)
    t.start()
    time.sleep(0.1)
    return t, out


def test_approval_by_touch_and_guard(app):
    app.tools.t_shell_run = lambda command: "ran " + command
    def req():
        return app.tools.call("shell.run", {"command": "uptime"}, reason="看负载")
    t, out = in_thread(req)
    tap(app.ui, 400, 290, wait=0.1)        # 刚弹出就点，不算
    assert not out
    tap(app.ui, 400, 290)
    t.join(2)
    assert out == ["ran uptime"]
    t, out = in_thread(req)
    tap(app.ui, 60, 290)
    t.join(2)
    assert "没有得到批准" in out[0]


def test_approval_from_terminal_without_screen(app, monkeypatch):
    app.ui.fb = app.ui.touch = None
    calls = []
    monkeypatch.setattr(tools.rpc, "call", lambda path, m, timeout=0, **kw: calls.append(kw) or "ok")
    t, out = in_thread(lambda: app.tools.call("gpio.write", {"pin": 11, "level": 1}, reason="点灯"))
    p = app.m_pending(0)
    assert p[0]["command"] == "aios gpio write 11 1" and not calls
    app.m_decide(0, p[0]["id"], True)
    t.join(2)
    assert out == ["ok"] and calls[0]["args"] == {"pin": 11, "level": 1}
    with pytest.raises(ValueError):
        app.m_decide(0, p[0]["id"], True)
    monkeypatch.setattr(config, "ALLOW", {"gpio", "shell"})
    assert app.tools.call("gpio.write", {"pin": 11, "level": 0}) == "ok"
    t, out = in_thread(lambda: app.tools.call("shell.run", {"command": "id"}))
    app.m_decide(0, app.m_pending(0)[0]["id"], False)      # shell 不能被免批准
    t.join(2)
    assert "没有得到批准" in out[0]


def test_unattended_request_times_out(app, monkeypatch):
    monkeypatch.setattr(tools, "APPROVE_SECONDS", 0.2)
    assert "没有得到批准" in app.tools.call("system.reboot", {})
    assert app.m_pending(0) == []


def test_ai_limits(app):
    for name, args in (("wifi.connect", {"ssid": "x"}), ("nope", {}), ("shell.run", {"command": "ls \u202e/"}), ("shell.run", {"command": " "})):
        with pytest.raises(ValueError):
            app.tools.call(name, args)
    with pytest.raises(ValueError):
        app.tools.call("shell.run", {"command": "id"}, ai=False)
    long = ui.Modal.approve("echo " + "x" * 600, "", 9)
    assert [o[0] for o in long.options] == ["拒绝"]


def test_screen_ask(app):
    t, out = in_thread(lambda: app.tools.call("screen.ask", {"question": "放平了吗？", "options": ["好了", "取消"]}))
    tap(app.ui, 100, 290)
    t.join(2)
    assert out == ["用户选择了：好了"]


# ---------------------------------------------------------------- 算法数据
def test_viz_roundtrip_and_validation(tmp_path):
    s = viz.Store(str(tmp_path / "v.sock"))
    s.start()
    time.sleep(0.1)
    v = viz.Viz("t", s.sock)
    np = pytest.importorskip("numpy")
    assert v.plot("a", x=1, y=2) and v.value("f", 3, "fps") and v.path("p", 1, 2) and v.bars("b", {"k": 0.5})
    big = np.zeros((720, 1280, 3), np.uint8)
    big[..., 0] = 200
    assert v.image("img", big, boxes=[(0, 0, 640, 360, "猫")], bgr=True)
    for junk in (b"", b"[]", b"{}\n", b'{"app":"t","t":"image","k":"i","w":9999,"h":2,"c":1}\nxx',
                 b'{"app":"t","t":"plot","k":"a","v":{"x":NaN}}\n', b'{"app":"t","t":"zz","k":"a"}\n'):
        v.s.sendto(junk, s.sock)
    time.sleep(0.2)
    w, h, c, raw, boxes = s.panels[("t", "img")]["data"]
    assert (w, h, c, raw[:3], boxes) == (320, 180, 3, b"\0\0\xc8", [[0, 0, 160, 90, "猫"]])
    assert s.dropped == 6 and s.summary("a")[0]["series"]["y"]["last"] == 2
    v.clear()
    time.sleep(0.1)
    assert not s.panels
    assert viz.Viz("t", str(tmp_path / "none")).plot("a", 1) is False


def test_cpp_header(tmp_path):
    if subprocess.run(["which", "g++"], capture_output=True).returncode:
        pytest.skip("没有 g++")
    src = tmp_path / "a.cpp"
    src.write_text('#include "aios_viz.hpp"\nint main(int,char**v){aios::Viz z("C++ \\"q\\"",v[1]);unsigned char g[12]={9};'
                   'bool ok=z.plot("e",{{"kp",1.5},{"ki",-2}})&&z.value("v",3,"ms")&&z.path("p",1,2)&&z.text("s","a\\nb")'
                   '&&z.image("i",g,4,3,1,{{0,0,2,2,"box"}});return ok?0:1;}\n')
    subprocess.run(["g++", "-std=c++11", "-Wall", "-Wextra", "-Werror", "-I" + HERE + "/../include", str(src), "-o", str(tmp_path / "a")], check=True)
    s = viz.Store(str(tmp_path / "v.sock"))
    s.start()
    time.sleep(0.1)
    subprocess.run([str(tmp_path / "a"), s.sock], check=True)
    time.sleep(0.1)
    assert s.dropped == 0 and s.panels[('C++ "q"', "e")]["data"]["ki"][-1] == -2
    assert s.panels[('C++ "q"', "i")]["data"][4] == [[0, 0, 2, 2, "box"]]


# ---------------------------------------------------------------- AI 循环：真 SDK 对着本地假服务器
class FakeApi:
    def __init__(self, replies):
        self.requests, api = [], self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                api.requests.append((dict(self.headers), body))
                status, r = replies.pop(0)
                data = json.dumps(r).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.http = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        import anthropic
        self.client = anthropic.Anthropic(api_key="test", base_url=f"http://127.0.0.1:{self.http.server_port}", max_retries=0)


def msg(stop, *content):
    return 200, {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": list(content),
                 "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


def use(i, name, args, reason=""):
    return {"type": "tool_use", "id": i, "name": "rdk", "input": {"name": name, "args": json.dumps(args), "reason": reason}}


def test_agent_loop(app):
    api = FakeApi([msg("tool_use", {"type": "text", "text": "看一下"}, use("a", "algo.read", {}), use("b", "gpio.write", {"pin": 99, "level": 1})),
                   msg("end_turn", {"type": "text", "text": "没有数据"}),
                   msg("schema_enforcement_failed"), msg("end_turn", {"type": "text", "text": "第二次"}),
                   msg("refusal"), (401, {"type": "error", "error": {"type": "authentication_error", "message": "bad"}})])
    a = Agent(app.tools, api.client)
    assert a.ask("曲线怎么样") == ("没有数据", False)
    head, body = api.requests[0]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default" and body["tools"][0]["strict"] is True
    assert "server-side-fallback-2026-07-01" in {k.lower(): v for k, v in head.items()}["anthropic-beta"]
    assert not {"temperature", "thinking", "tool_choice"} & set(body)
    res = api.requests[1][1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in res] == ["a", "b"] and [r["is_error"] for r in res] == [False, True]
    assert a.ask("再看看") == ("第二次", False)
    assert api.requests[3][1]["messages"] == api.requests[2][1]["messages"]
    n = len(a.messages)
    assert a.ask("x")[1] and "密钥无效" in a.ask("y")[0] and len(a.messages) == n


def test_tool_images_are_attached(app, tmp_path, monkeypatch):
    from PIL import Image
    f = tmp_path / "x.jpg"
    Image.new("RGB", (640, 480), (9, 9, 9)).save(f)
    monkeypatch.setattr(tools.rpc, "call", lambda *a, **k: {"image": str(f), "result": "1 person"})
    content, err = tools.run_for_ai(app.tools, {"name": "infer.run", "args": json.dumps({"task": "t", "image": "/a.jpg"}), "reason": ""})
    assert not err and content[1]["source"]["media_type"] == "image/jpeg"
    assert app.store.panels[("aios", "infer.run")]["data"][:3] == (320, 240, 3)


def test_missing_key_message(app, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(app.store.sock))        # 不读本机的登录信息
    text, failed = Agent(app.tools).ask("hi")
    assert failed and "密钥" in text


# ---------------------------------------------------------------- 端到端：真 socket、CLI、MCP、命令执行
@pytest.fixture
def live(app, tmp_path):
    s1 = rpc.Server(config.SOCK, app.methods())
    s2 = rpc.Server(config.HW_SOCK, {"do": hwd.do})
    ex = socket.socket(socket.AF_UNIX)
    ex.bind(config.EXEC_SOCK)
    ex.listen()

    def exec_loop():                       # 代替 systemd 的 Accept=yes
        while True:
            c = ex.accept()[0]
            subprocess.Popen([sys.executable, HERE + "/../aios/exec.py"], stdin=c, stdout=c, env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
            c.close()
    for f in (s1.serve_forever, s2.serve_forever, exec_loop):
        threading.Thread(target=f, daemon=True).start()
    env = {**os.environ, "PYTHONPATH": HERE + "/../aios", "AIOS_SOCK": config.SOCK, "AIOS_HW_SOCK": config.HW_SOCK, "AIOS_VIZ_SOCK": config.VIZ_SOCK}
    yield app, env
    s1.shutdown(), s2.shutdown()


def cli(env, *args):
    return subprocess.run([sys.executable, "-m", "aios.cli", *args], env=env, capture_output=True, text=True, timeout=30)


def test_cli_end_to_end(live):
    app, env = live
    r = cli(env, "system", "status")
    assert r.returncode == 0 and "cpu_percent" in json.loads(r.stdout)
    r = cli(env, "gpio", "write", "11", "2")
    assert r.returncode == 2
    r = cli(env, "i2c", "scan", "31")
    assert r.returncode == 1 and "没有 I2C31" in r.stderr
    assert json.loads(cli(env, "status").stdout)["model"] is None       # 没选过模型
    assert "gpio.write(pin:integer, level:0|1) [需批准]" in cli(env, "tools").stdout
    assert "交互终端" in cli(env, "approve").stderr


def test_exec_runs_after_approval(live):
    app, _ = live
    t, out = in_thread(lambda: app.tools.call("shell.run", {"command": "echo 你好; exit 3"}, reason="r"))
    app.m_decide(0, app.m_pending(0)[0]["id"], True)
    t.join(5)
    assert out[0]["exit_code"] == 3 and out[0]["output"] == "你好\n"


def test_mcp_client(live):
    app, env = live
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "aios.cli", "mcp"], env=env)) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                listed = (await s.list_tools()).tools
                ok = await s.call_tool("algo_read", {})
                bad = await s.call_tool("i2c_scan", {"bus": 77})
                return listed, ok, bad
    listed, ok, bad = anyio.run(go)
    names = {t.name: t for t in listed}
    assert "wifi_connect" not in names and "reason" in names["gpio_write"].input_schema["properties"]
    assert names["i2c_scan"].annotations.read_only_hint and "没有数据" in ok.content[0].text and bad.is_error


def test_mcp_client_shows_up_on_screen(live):
    """连上就出现，等批准时显示在等人，断开就消失；名字用握手时对方报的。"""
    app, env = live
    import anyio
    from mcp import ClientSession, StdioServerParameters, types
    from mcp.client.stdio import stdio_client
    seen, asked = {}, []

    async def go():
        async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "aios.cli", "mcp"], env=env)) as (r, w):
            async with ClientSession(r, w, client_info=types.Implementation(name="claude-code", version="9")) as s:
                hello = await s.initialize()
                await s.list_tools()
                await anyio.sleep(0.3)
                seen["connected"] = app.tools.agents.list()
                await s.call_tool("agent_report", {"state": "working", "text": "在写\x1b[31m测试\n第二行", "name": "冒充别人"})
                seen["working"] = app.tools.agents.list()
                async with anyio.create_task_group() as g:
                    g.start_soon(s.call_tool, "gpio_write", {"pin": 11, "level": 1, "reason": "点灯"})
                    with anyio.fail_after(5):
                        while not app.tools.approvals.pending():
                            await anyio.sleep(0.02)
                    seen["waiting"], ask = app.tools.agents.list(), app.tools.approvals.pending()[0]
                    asked.append(ask["reason"])
                    app.tools.approvals.decide(ask["id"], False)
                seen["after"] = app.tools.agents.list()
                return hello.instructions
    assert "agent_report" in anyio.run(go)
    assert [(k, a["name"], a["state"], a["text"]) for k, (a,) in seen.items()] == [
        ("connected", "Claude Code", "idle", ""), ("working", "Claude Code", "working", "在写 [31m测试 第二行"),
        ("waiting", "Claude Code", "waiting", "等你批准一个操作"), ("after", "Claude Code", "working", "在写 [31m测试 第二行")]
    assert asked == ["（Claude Code）点灯"]
    end = time.monotonic() + 3
    while app.tools.agents.list() and time.monotonic() < end:
        time.sleep(0.02)
    assert not app.tools.agents.list()


def test_agents_merge_expire_and_limit(monkeypatch):
    said, t = [], [1000.0]
    monkeypatch.setattr(agents.time, "monotonic", lambda: t[0])
    g = agents.Agents(said.append)
    assert "Codex 在忙" in g.report("working", "先用命令行报到", "codex") and not said
    g.seen("mcp:1", "codex-mcp-client")                                                   # 同一个工具后来经 MCP 连上：合成一个，状态留着
    assert [(a["id"], a["state"], a["mcp"]) for a in g.list()] == [("mcp:1", "working", True)] and said == ["Codex 连上来了"]
    g.report("done", "好了", "Codex")
    assert len(g.list()) == 1 and g.list()[0]["state"] == "done" and said[-1] == "Codex 做完了：好了"
    g.seen("mcp:2", "codex")
    assert {a["name"] for a in g.list()} == {"Codex", "Codex 2"}                          # 开了两个会话，各算各的
    t[0] += 60
    g.seen("mcp:2", "codex")
    t[0] += 60
    assert [a["id"] for a in g.list()] == ["mcp:2"]                                       # 进程被杀掉、没来得及告别的
    g.report("working", "很久", "Gemini CLI")
    t[0] += 1000
    g.seen("mcp:2", "codex")
    assert [a["state"] for a in g.list()] == ["idle", "idle"]                             # 很久没消息，不再说它在忙
    t[0] += 3000
    assert not g.list()
    for i in range(agents.MOST):
        g.seen(f"mcp:{i}", "x")
    with pytest.raises(ValueError):
        g.seen("mcp:99", "x")
    assert len(agents.clean("字" * 500, 80)) == 80


def test_connect_guide(monkeypatch, capsys):
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.5 50000 10.0.0.9 22")
    from aios import cli
    monkeypatch.setattr(sys, "argv", ["aios", "connect"])
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "claude mcp add --scope user rdk -- ssh -T -o BatchMode=yes root@10.0.0.9 aios mcp" in out.replace(cli.getpass.getuser() + "@", "root@")
    shown = next(x for x in out.split("\n") if "mcpServers" in x)
    assert json.loads(shown[shown.index("{"):])["mcpServers"]["rdk"]["args"][-2:] == ["aios", "mcp"]
    assert "-p 2222" in agents.guide("root", "h", 2222)
    import shlex                           # 指南里的命令要真的能用
    cmd = shlex.split(shlex.split(next(x for x in out.split("\n") if "agent report" in x))[-1])
    o = cli.parser().parse_args(cmd[1:])
    assert (o.cmd, o.action, o.state, o.text, o.name) == ("agent", "report", "working", "正在连接", "Claude Code")


def test_home_view_shows_agents(app):
    u, g = app.ui, app.tools.agents
    u.beat = lambda: 0.0                   # 光圈停在最亮的时候
    see(u, "应用")
    assert u.page == "主页" and u.desk == 1 and u.hots()[-1].name == "怎么连"
    press(u, "怎么连")
    assert u.page == "Agent" and "aios connect" in u.apps["Agent"].line()
    see(u, "应用")
    for i, n in enumerate(("claude-code", "codex", "cursor", "别的", "第五个")):
        g.seen(f"mcp:{i}", n)
    g.report("waiting", "要不要合并？", "Codex"), g.report("done", "", "Cursor")
    img, hots = u.settle(), u.hots()
    tops = [h for h in hots if h.name.startswith("agent:")]
    assert [h.name for h in tops] == ["agent:mcp:1", "agent:mcp:2", "agent:mcp:0", "agent:mcp:3"]      # 等人的排第一
    for a in hots:
        for b in hots:
            assert a is b or a.box[2] <= b.box[0] or b.box[2] <= a.box[0] or a.box[3] <= b.box[1] or b.box[3] <= a.box[1]
    x, y = (tops[0].box[0] + tops[0].box[2]) / 2, 42
    assert img.getpixel((round(x), round(y - 36)))[0] > 150                               # 琥珀色的光圈
    tap(u, x, y)
    assert u.page == "Agent" and u.fly.box == tops[0].box
    u.settle()
    g.bye("mcp:1")                                                                        # 点开的那个断开了：缩回 Agent 图标
    press(u, "返回")
    assert u.page == "主页" and u.desk == 1
    assert u._live()["app"] == "Agent" and u._live()["title"] == "Cursor"
    see(u, "主页")
    assert u.desk == 0

# ---------------------------------------------------------------- 插拔、实时视觉、规则
CARDS = " 0 [duplexaudio    ]: simple-card - duplex-audio\n                      duplex-audio\n"


def test_devices_hotplug(root, app):
    put(root, "/proc/asound/cards", CARDS)
    for p in ("pcm0c", "pcm0p"):
        put(root, f"/proc/asound/card0/{p}/info")
    old = devices.snapshot()
    assert old["mics"] == [{"dev": "plughw:0,0", "name": "duplex-audio", "usb": False}] and not old["cameras"]
    put(root, "/proc/asound/cards", CARDS + " 1 [UACDemo        ]: USB-Audio - UACDemoV1.0\n                      Jieli\n")
    put(root, "/proc/asound/card1/usbid", "4c4a:4155"), put(root, "/proc/asound/card1/pcm0p/info")
    (root / "sys/devices/usb1/1-1").mkdir(parents=True)
    for n in (0, 1):
        put(root, f"/sys/class/video4linux/video{n}/index", n), put(root, f"/sys/class/video4linux/video{n}/name", "HD Cam")
        os.symlink(root / "sys/devices/usb1/1-1", root / f"sys/class/video4linux/video{n}/device")
    new = devices.snapshot()
    assert new["cameras"] == [{"dev": "/dev/video0", "name": "HD Cam"}]
    assert new["speakers"][0]["dev"] == "plughw:1,0" and new["mics"][0]["dev"] == "plughw:0,0"
    app.ui.tasks = [{"task": "ultralytics_yolo11", "name": "目标检测", "ready": True, "prompts": False}]
    app.ui.on_do = lambda *a: None
    app.plugged(old, new)
    while not app.ui.events.empty():
        app.ui._event(*app.ui.events.get_nowait())
    assert app.ui.page == "相机" and "已接上" in app.ui.toast[0]


CAM = [{"dev": "/dev/video0", "name": "x"}]
TASKS = [{"task": "a", "name": "甲", "ready": True, "prompts": False, "kind": "分割"}, {"task": "b", "name": "乙", "ready": False, "prompts": False, "kind": "目标检测"}]


def test_pick_algorithm_by_touch(app):
    did, u = [], app.ui
    u.on_do, u.tasks = lambda *a: did.append(a), TASKS
    see(u, "Model Zoo"), press(u, "甲")
    assert not did and "插上" in u.toast[0]                                              # 没有相机时点了没用
    u.devices["cameras"] = CAM
    press(u, "乙"), press(u, "乙")                                                        # 没装的先下载，不会重复下
    assert did == [("zoo.get", {"model": "b"})] and u.page == "Model Zoo"
    press(u, "甲")
    assert did[1:] == [("vision.start", {"task": "a"})] and u.vision["status"] == "loading" and u.page == "相机"
    u.vision = {"status": "running", "task": "a", "seq": 1, "w": 4, "h": 2, "fps": 9, "ms": 5, "found": [{"label": "person", "score": 1, "box": [0, 0, 1, 1]}] * 2}
    assert u.found() == [("人", 2)]
    press(u, "快门")                                                                      # 停掉算法，只看画面
    assert did[-1] == ("vision.start", {"task": "camera"})
    u.vision = {**u.vision, "task": "camera", "found": []}
    press(u, "甲")
    assert did[-1] == ("vision.start", {"task": "a"}) and len(did) == 4
    u.vision = {**u.vision, "status": "running", "task": "camera"}
    press(u, "返回")
    assert u.page == "主页" and did[-1] == ("vision.stop", {})


def test_spring_is_continuous():
    q = ui.Spring(0.0, 0.42, 0.8)
    q.go(1.0, 0.0)
    xs = [q.at(i / 100) for i in range(100)]
    assert xs[0] == 0 and 1.0 < max(xs) < 1.05 and abs(xs[-1] - 1) < 0.001 and max(b - a for a, b in zip(xs, xs[1:])) < 0.09
    q.go(1.0, 0.0), q.go(0.0, 0.1)         # 半路改主意：位置和速度都接得上
    assert abs(q.at(0.1001) - xs[10]) < 0.01 and q.at(0.11) > xs[10] and abs(q.at(2.0)) < 0.001 and q.calm(2.0, 0.01)


def test_windows_open_close_and_follow_finger(app):
    u, sizes = app.ui, []
    u.tasks = TASKS
    see(u, "主页")
    x0, y0, x1, y1 = next(h.box for h in u.hots() if h.app == "Model Zoo")
    tap(u, (x0 + x1) / 2, (y0 + y1) / 2)
    assert u.fly and u.page == "Model Zoo"                                               # 动画还在播，点击已经生效
    end = time.monotonic() + 3
    while u.fly and time.monotonic() < end:
        u._draw()
        if u.fly:
            sizes.append(u.fly.last[2] - u.fly.last[0])
    assert not u.fly and sizes == sorted(sizes) and sizes[0] < 200 < sizes[-1]
    u._draw()
    drag(u, [(240, 312), (240, 300), (240, 285), (240, 278), (240, 279)] + [(240, 280)] * 5)
    assert u.page == "Model Zoo" and u.fly.s.to == 1                                      # 只拉起一点就松手，弹回去
    u.settle()
    drag(u, [(240, 312), (240, 280), (240, 220), (240, 140)])
    assert u.page == "主页" and u.fly.s.to == 0                                          # 往上一甩，回主页
    u.settle(), see(u, "Model Zoo")
    tap(u, 240, 314)                       # 点底部横条也能回去
    assert u.page == "主页"
    u.settle(), drag(u, [(400, 150), (380, 150), (250, 152), (120, 155)])
    end = time.monotonic() + 3
    while u.slide and time.monotonic() < end:
        u._draw()
    assert u.desk == 1 and [h.name for h in u.hots()][:2] == ["相机", "AI"]
    drag(u, [(100, 150), (120, 150), (130, 150)] + [(130, 150)] * 6)
    while u.slide:
        u._draw()
    assert u.desk == 1                                                                   # 划得不够就留在原地


def test_back_leaves_no_trace_of_the_app(root, app):
    """缩回去的时候，窗口外面必须已经是主页；以前第一帧只送窗口那一块，旧画面一直留到最后。"""
    import numpy as np
    panel(root), put(root, "/run/udev/data/c226:0", "E:ID_SEAT=seat-aios\n")
    u = app.ui
    u.fb, u.tasks = Panel(), TASKS
    for name, wide in (("Model Zoo", False), ("系统", True)):                            # 一个从图标打开，一个从圆环组件打开
        see(u, "主页")
        u.desk = 0
        u.settle(), u._draw()
        box = next(h.box for h in u.hots() if h.app == name and (h.box[2] - h.box[0] > 100) == wide)
        tap(u, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        u.settle(), u._draw()
        t = time.monotonic()
        u._event("down", 26, 22, t), u._event("up", 26, 22, t + 0.08)
        assert u.page == "主页" and u.fly.box == box                                      # 从哪里打开就缩回哪里
        under, n, end = screen.rgb565(u.fly.under, 0, 0), 0, time.monotonic() + 3
        while u.fly and time.monotonic() < end:
            f = u.fly
            u._draw()
            x0, y0, x1, y1 = f.last
            same = u.fb.px == under
            same[y0:y1, x0:x1] = True
            assert same.all(), (name, n, f.last)
            n += 1
        assert not u.fly and n > 3


def test_window_can_be_any_size():
    from PIL import Image
    pic = Image.new("RGB", (480, 320))
    for box in ((97, 257, 143, 303), (14, 128, 236, 234)):
        f = ui.Fly(box, pic.resize((46, 46)), pic, pic, True, 11)
        for i in range(700):                                                             # 有些宽度会算出 -1e-14 的裁剪位置
            f.s.put(i / 700), f.frame(0.0)


def test_dialog_interrupts_gesture(app):
    u = app.ui
    see(u, "系统"), u._draw()
    u._event("down", 240, 312, 1.0), u._event("move", 240, 200, 1.1)
    assert u.fly
    m = ui.Modal.choose("？", ["甲", "乙"], 60)
    u.open(m), u._draw()
    u._event("up", 100, 290, time.monotonic() + 5)                                       # 弹窗出现之前按下的手指不算
    assert not u.fly and not m.done.is_set() and u.page == "系统"
    tap(u, 100, 290)
    assert m.result == "甲"


@pytest.mark.parametrize("imu_on", [False, True])
def test_every_page_draws(app, imu_on):
    u = app.ui
    u.tasks, u.can_talk, u.brain, u.devices = TASKS, True, QWEN, {"cameras": CAM, "mics": CAM, "speakers": CAM}
    app.imu.source = "sim" if imu_on else None
    assert ("姿态" in u.pages()) == imu_on
    for llm in ({"status": "stopped"}, {"status": "loading", "name": "Qwen", "progress": 0.4, "left": 5}):
        u.llm = llm
        for desk in (0, 1):
            u.desk = desk
            for p in u.pages():
                img, u.last = see(u, p), {}
                assert img.size == (480, 320) and len(set(img.resize((48, 32)).getdata())) > 4, p
                for h in u.hots():
                    assert h.box[0] < h.box[2] and h.box[1] < h.box[3], (p, h)
                for _ in range(8):
                    u._draw()              # 每个区域都能单独重画，且不出屏幕
    u.goto("视觉")                          # 以前的名字还认
    with pytest.raises(ValueError):
        u.goto("没有这页")


def test_zoo_catalog_and_download(monkeypatch, tmp_path):
    for m in zoo.CATALOG.values():
        here, script, args = zoo.command(m, "/tmp/x")
        assert os.path.isfile(script) and len(m["flags"]) == len(m["files"]) and all(f["size"] > 1e6 for f in m["files"])
        code = open(script).read()
        assert all(a in code for a in args if a.startswith("--")), m["id"]
    sent = {"good": b"x" * 5000, "bad": b"y" * 5000}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200), self.end_headers(), self.wfile.write(sent[self.path[1:]])

        def log_message(self, *a):
            pass
    http = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    import hashlib
    m = lambda k: {"id": k, "name": k, "kind": "分割", "note": "", "sample": "unet", "flags": ["--model-path"], "args": [],
                   "files": [{"path": k, "size": 5000, "sha256": hashlib.sha256(sent["good"]).hexdigest()}]}
    monkeypatch.setattr(zoo, "CATALOG", {"good": m("good"), "bad": m("bad")})
    monkeypatch.setattr(zoo, "BASE", f"http://127.0.0.1:{http.server_port}/")
    monkeypatch.setattr(zoo, "STORE", str(tmp_path / "zoo")), monkeypatch.setattr(config, "LIVE", str(tmp_path))
    assert "已装好" in zoo.zoo_get("good") and zoo.zoo_get("good") == "已经装好了" and not (tmp_path / "zoo.json").exists()
    with pytest.raises(ValueError, match="没有安装"):                                     # 内容对不上就不装，也不留下残片
        zoo.zoo_get("bad")
    assert os.listdir(tmp_path / "zoo") == ["good"] and [x["ready"] for x in zoo.zoo_list(None)] == [True, False]
    with pytest.raises(ValueError, match="还没有下载"):
        live_mod.sample("bad")
    zoo.zoo_remove("good")
    assert not zoo.ready(zoo.CATALOG["good"])


def test_model_loading_progress(monkeypatch):
    monkeypatch.setattr(live_mod, "run", lambda *a, **k: "77\n")
    at = {"rchar": 0}
    monkeypatch.setattr(config, "read", lambda p, d=None: f"rchar: {at['rchar']}\nwchar: 1" if p == "/proc/77/io" else d)
    got = []
    for at["rchar"], t in ((0, 0), (400, 5), (1000, 12), (1100, 40)):
        got.append(round(live_mod.llm_progress(1000, t, 15), 2))
    assert got == [0.0, 0.39, 0.96, 0.99]


def test_rules_fire_once_and_recover(tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "FILE", str(tmp_path / "rules.json"))
    said = []
    r = rules.Rules(None, None, said.append)
    text = r.add("person", ['gpio.write {"pin":11,"level":1}', 'speech.say {"text":"你好"}'], ['gpio.write {"pin":11,"level":0}'], 1, 5.0)
    assert "aios gpio write 11 1" in text and said == ["你好"]
    names = lambda todo: [(a["name"], a["args"].get("level")) for _, a in todo]
    assert r.step({"person": 1}, 0.0) == [] and r.step({"person": 1}, 0.3) == []       # 还没稳定
    assert names(r.step({"person": 2}, 0.7)) == [("gpio.write", 1), ("speech.say", None)]
    assert r.step({"person": 1}, 9.0) == []                                            # 一直在，不重复触发
    assert r.step({}, 9.1) == [] and r.step({"person": 1}, 9.3) == [] and r.step({"person": 1}, 20) == []   # 闪断不算离开
    r.step(None, 21.0)                                                                 # 视觉停了也算看不到
    assert names(r.step(None, 22.0)) == [("gpio.write", 0)]
    assert len(rules.Rules(None, None).items) == 1                                     # 重启后还在
    for bad in ('system.reboot {}', 'gpio.write {"pin":99,"level":1}', 'gpio.write 11', 'shell.run {"command":"id"}'):
        with pytest.raises(ValueError):
            r.add("person", [bad], None, 1, 1)
    r.remove(1)
    assert r.list() == []


def test_rule_from_ai_needs_one_approval(app, tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "FILE", str(tmp_path / "rules.json"))
    args = {"label": "person", "then": ['gpio.write {"pin":11,"level":1}']}
    with pytest.raises(ValueError):        # 加不进去的规则不该去打扰人
        app.tools.call("rule.add", {"label": "person", "then": ["system.reboot {}"]})
    t, out = in_thread(lambda: app.tools.call("rule.add", args, reason="有人就亮灯"))
    p = app.m_pending(0)[0]
    assert "gpio.write" in p["command"] and "person" in p["command"]
    app.m_decide(0, p["id"], True)
    t.join(2)
    assert out[0].startswith("已添加")


def test_local_model_answers_about_live_frame(root, monkeypatch, tmp_path):
    api = FakeApi([(200, {"choices": [{"message": {"content": " 图里有两个人。 "}}]})])
    monkeypatch.setattr(live_mod, "LLM_URL", f"http://127.0.0.1:{api.http.server_port}")
    monkeypatch.setattr(live_mod, "llm_up", lambda: None)
    monkeypatch.setattr(config, "LIVE", str(tmp_path))
    monkeypatch.setattr(hw, "OUT", str(tmp_path / "out"))
    with pytest.raises(ValueError, match="实时视觉没有在运行"):
        live_mod.vlm_ask("几个人？", None)
    (tmp_path / "vision.jpg").write_bytes(b"jpg")
    r = live_mod.vlm_ask("几个人？", None)
    assert r["answer"] == "图里有两个人。" and open(r["image"], "rb").read() == b"jpg"
    assert api.requests[0][1]["chat_template_kwargs"] == {"enable_thinking": False}


def test_voice_helper_translates_log(tmp_path):
    fake = tmp_path / "va.py"
    fake.write_text("import os\nprint('[READY] x')\nprint('[vad] Speech detected (rms=1)')\nprint('[audio] 1.1s')\n"
                    "print('[TTFA] First audio playing in 5.41s (prebuf)')\nprint('[done] total=8s | 29f | DONE 1 2 | 你好 | 呀')\n")
    subprocess.run([sys.executable, HERE + "/../aios/aios/helpers/voice.py", str(fake), str(tmp_path)], check=True, stdout=subprocess.DEVNULL)
    v = json.loads((tmp_path / "voice.json").read_text())
    assert v["status"] == "listening" and v["reply"] == "你好 | 呀" and v["latency_s"] == 5.41


def test_every_documented_command_parses():
    """README 里的命令，以及批准时显示给人看的命令，都要能原样粘贴执行。"""
    from aios.cli import parser
    p = parser()
    for name in ("README.md", "README.zh-CN.md"):
        text = open(HERE + "/../" + name).read()
        cmds = [x.split("  #")[0].strip() for x in text.splitlines() if x.startswith("aios ")]
        assert len(cmds) > 9
        for c in cmds:
            p.parse_args(shlex.split(c)[1:])
    sample = {"string": "a b", "integer": 1, "number": 1.5, "boolean": True, "array": ['x.y {"k": 1}', "z"]}
    for c in caps.CAPS.values():
        if c["where"] == "ai":
            continue
        args = {k: s["enum"][-1] if s["enum"] else sample[s["type"]] for k, s in c["params"].items()}
        o = p.parse_args(shlex.split(caps.describe(c, args))[1:])
        for k, v in args.items():
            assert getattr(o, k) == v, (c["name"], k)


def test_dead_vision_is_not_shown_as_live(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "LIVE", str(tmp_path))
    assert live_mod.vision_read()["status"] == "stopped"
    for age, want in ((0, "running"), (30, "error")):
        (tmp_path / "vision.json").write_text(json.dumps({"status": "running", "time": time.time() - age, "found": [{"label": "cup"}] * 2}))
        v = live_mod.vision_read()
        assert v["status"] == want and v["count"] == {"cup": 2}


# ---------------------------------------------------------------- 本地模型和 AI 页
QWEN = {"model": "qwen", "name": "Qwen3.5-0.8B", "note": "快", "memory_mb": 1450, "load_seconds": 15, "path": "/opt/qwen35", "status": "ready"}
OMNI = {**QWEN, "model": "omni", "name": "EdgeIn-Omni-2B"}


def test_route_questions():
    for q, want in {"看到了什么？": "look", "有几个人？": "look", "前面有什么": "look", "系统健康吗？": "facts", "接了哪些外设？": "facts",
                    "板子放平了吗？": "facts", "分析算法曲线": "facts", "让 11 脚的灯亮起来": "act", "把屏幕倒过来": "act", "停止检测": "act",
                    "怎么打开相机？": "facts", "什么是PID控制？": "chat", "你好": "chat"}.items():
        assert local.route(q) == want, q


def test_invented_numbers_are_caught():
    known = "最高温度 57 度；内存用了 0.7 GB，共 5.2 GB"
    assert not local.made_up("温度 56.8 度，正常。", known) and not local.made_up("1. 温度正常\n2. 内存充足", known)
    assert local.made_up("温度 85 度", known) and local.made_up("内存 16 GB", known) and local.made_up("用了 3 GB", "没有数据")


def test_level_matches_how_the_board_really_sits(root, monkeypatch):
    """实测：充电口朝上、横着立在桌上时，芯片读到的重力是 X +9.68、Y +0.26、Z -0.86。"""
    monkeypatch.setattr(config, "FLIP", True)
    im = imu.Imu()
    im.acc_g, im.gyr_dps = 6, 1000
    def rest(*acc):
        im.filter.reset()
        for _ in range(400):
            im.feed([*(int(v / (6 * 9.80665) * 32768) for v in acc), 0, 0, 0], 0.0025)
        return im.level()
    stand, side, lean = rest(9.68, 0.26, -0.86)
    assert stand and abs(side - 1.5) < 0.2 and abs(lean - 5.1) < 0.2                     # 画面基本水平，稍微后仰
    facts = local.imu_facts({"source": "iio", "fault": None, "still_seconds": 9, "calibrated": True, "attitude_deg": {"roll": 0, "pitch": 0},
                             "placement": {"standing": stand, "side_deg": side, "lean_deg": lean}})
    assert facts.startswith("横着立着，左右倾斜 2 度，后仰 5 度")
    stand, side, lean = rest(0, 0, -9.8)                                                 # 屏幕朝天花板
    assert not stand and abs(side) < 0.1 and abs(lean) < 0.1
    assert rest(8.4, 0, 4.9)[2] < -25                                                    # 往前趴
    assert abs(rest(8.4, 4.9, 0)[1] - 30) < 0.5                                          # 网口那头高


def walk(legs, seed, drop=0, bias=0.05):
    """按实测噪声模拟手持移动：每段 (dx, dy, dz, 秒, 停多久)，一边走一边晃几度。返回 Odom。"""
    import random
    r, o, m, t, dt = random.Random(seed), odom.Odom(), [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 0, 0.0025
    gb, ab = [r.uniform(-0.007, 0.007) for _ in range(3)], [r.uniform(-bias, bias) for _ in range(3)]
    for dx, dy, dz, T, rest in [(0, 0, 0, 0, 1.2), *legs]:
        n = int(T / dt)
        for i in range(n + int(rest / dt)):
            s, t = (i + 0.5) / n if i < n else 1, t + 1
            a = 60 * s * (1 - s) * (1 - 2 * s) / T ** 2 if i < n else 0
            w = [0.14 * 6.28 / T * math.sin(6.28 * s + k) * math.sin(3.14 * s) ** 2 if i < n else 0 for k in (0, 2, 4)]
            m = odom.turn(m, [x * dt for x in w])
            f = (dx * a, dy * a, dz * a + 9.8)
            acc = [sum(m[j][k] * f[j] for j in range(3)) + ab[k] + r.gauss(0, 0.035) for k in range(3)]
            o.feed([w[k] + gb[k] + r.gauss(0, 0.006) for k in range(3)], None if drop and t % drop < drop / 2 else acc, dt)
    return o


@pytest.mark.parametrize("drop", [0, 20])
def test_odometry_between_stops(drop):
    """走走停停：每段位移、回到原点都要准；屏幕占总线、加速度断一半时也一样。"""
    square = [(0.5, 0, 0, 0.9, 0.6), (0, 0.5, 0, 0.9, 0.6), (-0.5, 0, 0, 0.9, 0.6), (0, -0.5, 0, 0.9, 0.6)]
    for seed in (1, 2):
        s = walk(square[:2] + [(0, 0, 0.3, 0.9, 0.6)], seed, drop).snapshot()
        assert s["state"] == "静止" and abs(s["from_start_m"] - math.hypot(0.5, 0.5, 0.3)) < 0.04 and abs(s["position_m"][2] - 0.3) < 0.04
        s = walk(square, seed, drop).snapshot()
        assert s["from_start_m"] < 0.05 and abs(s["distance_m"] - 2) < 0.06 and s["from_start_m"] < s["error_m"] < 0.2
    s = walk([(2, 0, 0, 3, 1.2)], 3, drop).snapshot()
    assert abs(s["from_start_m"] - 2) < 0.08


def test_odometry_does_not_creep_when_still():
    o = walk([(0, 0, 0, 0, 8)], 5)
    assert o.still and o.snapshot()["distance_m"] == 0 and o.track()[-1] == (0, 0, 0)
    o.reset()
    assert o.snapshot()["state"] == "等待静止"


def test_facts_for_small_model():
    st = {"temperature_c": {"cpu": 57.2}, "memory": {"total_mb": 5320, "used_mb": 700}, "cpu_percent": [10, 0], "disk_free_gb": 32.8, "uptime_s": 600,
          "ip": {"wlan0": "10.0.0.2", "usb0": "1.1.1.1"}}
    t = local.status_facts(st)
    assert t.startswith("总体：正常；最高温度 57 度；CPU 占用 5%") and "10.0.0.2" in t and "1.1.1.1" not in t
    assert "温度过高、内存快用完了" in local.status_facts({**st, "temperature_c": {"cpu": 96}, "memory": {"total_mb": 5320, "used_mb": 5200}})
    im = {"source": "iio", "fault": None, "attitude_deg": {"roll": 1.0, "pitch": -2.0}, "still_seconds": 9, "calibrated": True}
    assert local.imu_facts(im).startswith("平放，正面朝上；静止")
    assert "倾斜 50 度" in local.imu_facts({**im, "attitude_deg": {"roll": 0, "pitch": 50}}) and local.imu_facts({"source": None}) == "没有接 IMU"
    assert local.device_facts({"cameras": [{"name": "USB 2.0 Camera: USB 2.0 Camera"}], "mics": [], "speakers": [{"name": "duplex", "usb": False}]}) \
        == "相机：USB 2.0 Camera；麦克风：没有接；扬声器：duplex（板载）"
    assert local.algo_facts([]) == "数据页现在没有数据"


@pytest.fixture
def small(app, monkeypatch, tmp_path):
    """选中 Qwen3.5 的 aiosd；硬件那一侧和模型的回答由测试给。"""
    monkeypatch.setattr(config, "LIVE", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app.did, app.said, app.seen = [], [], []
    st = {"temperature_c": {"cpu": 57}, "memory": {"total_mb": 5320, "used_mb": 700}, "cpu_percent": [5], "disk_free_gb": 32.8, "uptime_s": 600, "ip": {}}

    def hwcall(path, method, timeout=0, name="", args=None):
        app.did.append((name, args))
        if name == "vision.start":
            (tmp_path / "vision.json").write_text(json.dumps({"status": "running", "task": "camera", "seq": 9, "time": time.time(), "w": 4, "h": 2, "fps": 8, "ms": 0, "found": []}))
            from PIL import Image
            Image.new("RGB", (640, 480), (200, 40, 40)).save(tmp_path / "vision.jpg")
        return {"llm.list": {"chosen": None, "models": [QWEN, OMNI]}, "device.list": {**app.ui.devices}, "system.status": st, "vision.count": {"person": 2, "bus": 1}}.get(name, "好")

    def stream(messages, n, show):
        app.seen.append(messages)
        for i in range(len(app.said[0])):
            show(app.said[0][:i + 1])
        return app.said.pop(0)
    monkeypatch.setattr(tools.rpc, "call", hwcall)
    monkeypatch.setattr(live_mod, "llm_stream", stream)
    return app


def test_local_model_sees_camera(small):
    small.ui.page, small.said = "AI", ["一个红色的方块。"]
    assert small.ask("看到了什么？") == ("没有接相机，插上 USB 相机再问", True)
    small.ui.devices["cameras"] = [{"dev": "/dev/video0", "name": "x"}]
    assert small.ask("看到了什么？") == ("一个红色的方块。", False)
    names = [n for n, _ in small.did]
    assert "vision.start" in names and "vision.stop" not in names                    # 在 AI 页，相机留着
    part = small.seen[0][1]["content"][0]
    assert part["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
    assert small.ui.chat["look"].size == (240, 180) and small.ui.chat["a"] == "一个红色的方块。"
    n = len(small.seen)
    assert small.ask("有几个人？") == ("画面里有 2 个人。", False) and len(small.seen) == n      # 数人用检测，不靠大模型猜
    small.ui.page, small.said = "系统", ["红色。"]
    os.unlink(config.LIVE + "/vision.json")
    small.ask("前面是什么？")
    assert "vision.stop" in [n for n, _ in small.did]                                    # 人不在看，用完就关
    assert small.ask("接了哪些外设？") == ("相机：x\n麦克风：没有接\n扬声器：没有接", False)


def test_local_model_answers_from_real_data(small):
    a, failed = small.ask("系统健康吗？")
    assert not failed and a.startswith("总体：正常\n最高温度 57 度") and not small.seen      # 查数据不经过模型
    small.said = ["温度 57 度，不用管。", "温度 85 度，很危险。"]
    a = small.ask("为什么发热？")[0]
    assert a.startswith("温度 57 度，不用管。\n\n实测数据\n总体：正常") and "最高温度 57 度" in small.seen[0][1]["content"]
    assert small.ask("为什么发热？")[0].startswith("总体：正常")                           # 编出来的数字不给人看


def test_local_model_never_acts_without_approval(small, monkeypatch):
    picks = []
    monkeypatch.setattr(live_mod, "llm_pick", lambda m, specs: picks.pop(0))
    acted = lambda: [d for d in small.did if d[0] == "gpio.write"]
    for q in ("把空调打开", "看到有人就把 11 脚的灯打开", "10 秒后关掉 11 脚", "不要打开 11 脚的灯"):
        assert "没有执行任何操作" in small.ask(q)[0]                                      # 做不到的不去问模型
    picks.append(("gpio_write", {"pin": 1, "level": 1}))
    assert "哪个引脚" in small.ask("让 11 脚的灯亮起来")[0] and not acted()                  # 引脚必须是人说过的
    for ok, want in ((False, "你没有批准"), (True, "已执行：aios gpio write 11 1")):
        picks.append(("gpio_write", {"pin": 11, "level": 1}))
        t, out = in_thread(lambda: small.ask("让 11 脚的灯亮起来"))
        p = small.m_pending(0)[0]
        assert p["command"] == "aios gpio write 11 1" and "11 脚" in p["reason"]
        small.m_decide(0, p["id"], ok)
        t.join(3)
        assert out[0][0].startswith(want)
    assert len(acted()) == 1


def test_stream_and_pick_parse_server_replies(monkeypatch):
    def serve(body, kind):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["content-length"]))
                self.send_response(200), self.send_header("content-type", kind), self.end_headers()
                self.wfile.write(body.encode())
            log_message = lambda *a: None
        h = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=h.serve_forever, daemon=True).start()
        monkeypatch.setattr(live_mod, "LLM_URL", f"http://127.0.0.1:{h.server_port}")
    ev = lambda t, end=None: "data: " + json.dumps({"choices": [{"delta": {"content": t} if t else {}, "finish_reason": end}]}) + "\n\n"
    got = []
    serve(ev("**一只**猫。") + ev("还有半") + ev(None, "length") + "data: [DONE]\n\n", "text/event-stream")
    assert live_mod.llm_stream([], 9, got.append) == "一只猫。" and got == ["一只猫。", "一只猫。还有半"]
    serve(ev("一只"), "text/event-stream")
    with pytest.raises(ValueError, match="中途停了"):
        live_mod.llm_stream([], 9, got.append)
    call = {"choices": [{"message": {"tool_calls": [{"function": {"name": "gpio_write", "arguments": '{"pin":11}'}}]}}]}
    serve(json.dumps(call), "application/json")
    assert live_mod.llm_pick([], [local.spec("gpio_write", "")]) == ("gpio_write", {"pin": 11})
    with pytest.raises(ValueError, match="没听懂"):
        live_mod.llm_pick([], [local.spec("vision_stop", "")])


def test_model_choice_is_remembered(root, monkeypatch, tmp_path):
    (tmp_path / "st").mkdir()
    monkeypatch.setattr(config, "STATE", str(tmp_path / "st"))
    monkeypatch.setattr(config, "LIVE", str(tmp_path))
    for k, m in live_mod.MODELS.items():
        monkeypatch.setitem(m, "dirs", (str(tmp_path / k),))
    with pytest.raises(ValueError, match="没有本地大模型"):
        live_mod.llm_up()
    for f in ("bin", "model", "mmproj"):
        put(tmp_path / "omni", live_mod.MODELS["omni"][f])
    with pytest.raises(ValueError, match="没有 Qwen"):
        live_mod.llm_use("qwen")
    ran = []
    monkeypatch.setattr(live_mod, "run", lambda cmd, *a, **k: ran.append(cmd) or "active")
    monkeypatch.setattr(live_mod, "llm_ready", lambda: len(ran) > 3)
    monkeypatch.setattr(config, "read", lambda p, d=None, r=config.read: "MemAvailable: 9999999 kB" if p == "/proc/meminfo" else r(p, d))
    assert live_mod.llm_use("omni") == "EdgeIn-Omni-2B 已就绪"
    r = live_mod.llm_list()
    assert r["chosen"] == "omni" and [m["status"] for m in r["models"]] == ["stopped", "ready"]
    n = len(ran)
    assert live_mod.llm_up() == "omni" and len(ran) == n                                 # 已在运行就不重启
    live_mod.llm_use("claude")
    assert live_mod.llm_saved() == "claude" and live_mod.llm_up() == "omni"               # llm ask 仍用本地的
    monkeypatch.setattr(config, "read", lambda p, d=None: "MemAvailable: 100000 kB" if p == "/proc/meminfo" else d)
    live_mod.clear("llm")
    with pytest.raises(ValueError, match="内存不够"):
        live_mod.llm_up()


def test_ai_page_camera_and_model_picker(small):
    u, did = small.ui, []
    u.on_do, u.brain = lambda *a: did.append(a), QWEN
    see(u, "AI")
    assert did == [("llm.use", {})] and u.llm["status"] == "loading"                     # 进页面就开始加载
    press(u, "画面")
    assert len(did) == 1                                                                 # 没有相机，点了没用
    u.devices["cameras"] = CAM
    assert u.presets()[0] == "看到了什么？"
    press(u, "画面")
    assert did[-1] == ("vision.start", {"task": "camera"}) and u.vision["status"] == "loading"
    t = threading.Thread(target=small.pick_model)
    u.on_pick = t.start
    press(u, "换模型")
    end = time.monotonic() + 3
    while not u.modal() and time.monotonic() < end:
        time.sleep(0.01)
    m = u.modal()
    assert [b[4][0] for b in m.buttons()] == ["Qwen3.5-0.8B", "EdgeIn-Omni-2B"]
    m.result = m.options[1][1]
    m.done.set(), t.join(3)
    assert ("llm.use", {"model": "omni"}) in small.did
    u.stream("很长的回答。" * 60), u.settle()
    s = u.apps["AI"].scroll
    assert s.pos == s.limit > 0                                                          # 跟着最新的一行
    u.vision = {"status": "running", "task": "camera", "seq": 1, "w": 4, "h": 2, "fps": 8, "ms": 0, "found": []}
    see(u, "系统")
    assert did[-1] == ("vision.stop", {})                                                # 离开就关相机


# ---------------------------------------------------------------- 界面语言
@pytest.fixture
def english(chinese, monkeypatch):
    monkeypatch.delenv("AIOS_LANG")
    monkeypatch.setattr(config, "STATE", "/nonexistent")
    lang.refresh()                         # 什么都没选过，就是英文


def source_strings():
    """代码里每一处写着中文、又不是说明文字的字符串。"""
    import ast
    top = HERE + "/../aios/aios/"
    for f in sorted(os.listdir(top)) + ["helpers/" + f for f in os.listdir(top + "helpers")]:
        if f.endswith(".py") and f not in ("lang.py", "en.py"):
            tree = ast.parse(open(top + f).read())
            docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and lang.CJK.search(n.value):
                    yield f, n.lineno, n.value


def test_every_text_has_english():
    import string
    known = {"apps.py": 7, "cli.py": 1, "live.py": 1, "ui.py": 4}      # 类别中文名、认人输入的「是」、合成用的吩咐、旧页名和日期
    missing = [x for x in source_strings() if x[2] not in en.TEXT and "|" not in x[2]]
    count = {f: sum(x[0] == f for x in missing) for f in {x[0] for x in missing}}
    assert count == known, [x for x in missing if x[0] not in known or count[x[0]] != known[x[0]]]
    assert not [m[k] for m in zoo.CATALOG.values() for k in ("name", "kind", "note") if lang.CJK.search(m[k]) and m[k] not in en.TEXT]
    holes = lambda t: sorted(f or "" for _, k, f, _ in string.Formatter().parse(t) if k is not None)
    for zh, e in en.TEXT.items():
        assert not lang.CJK.search(e) or zh == e, e
        assert re.findall("%[sd]", zh) == re.findall("%[sd]", e), e
        if '{"' not in zh and '"{' not in zh and "{json}" not in zh:
            assert holes(zh) == holes(e), e


def test_english_is_default_and_choice_is_remembered(english, app, monkeypatch):
    lang.refresh()
    assert lang.now() == "en" and lang.tr("相机") == "Camera" and lang.tr("{} 分钟", 3) == "3 min"
    r = app.tools.call("screen.language", {"lang": "zh"}, ai=False)
    assert r == "界面语言已换成中文" and lang.now() == "zh"
    lang._seen["lang"] = "en"
    lang.refresh()                         # 重启后还是选过的那种，环境变量也盖不过它
    monkeypatch.setenv("AIOS_LANG", "en")
    lang.refresh()
    assert lang.now() == "zh" and lang.tr("相机") == "相机"
    assert "English" in app.tools.call("screen.language", {"lang": "en"}, ai=False)
    with pytest.raises(ValueError):
        app.tools.call("screen.language", {"lang": "fr"}, ai=False)
    with open(config.STATE + "/lang.json", "w") as f:
        f.write("坏的")
    lang.refresh()
    assert lang.now() == "en"
    with lang.using("zh"):
        assert lang.tr("相机") == "相机"
    assert lang.tr("相机") == "Camera"


def test_switch_language_in_settings(app, monkeypatch):
    monkeypatch.delenv("AIOS_LANG")
    lang.refresh()
    u, s = app.ui, app.ui.apps["设置"]
    u.on_do = lambda name, args: app.tools.call(name, args, ai=False)
    before = see(u, "Settings").copy()
    assert u.page == "设置"
    for want in ("zh", "en"):
        y = next(y for y, r, _, _ in s.spots()[0] if r[0] == "语言")
        tap(u, 240, apps.TOP + y - s.scroll.pos + 22)
        while not u.events.empty():
            u._event(*u.events.get_nowait())
        now = u.settle().copy()
        assert lang.now() == want
        assert (now.tobytes() == before.tobytes()) == (want == "en")        # 换过去整页都变，换回来和原来一样


def test_english_pages_have_no_chinese(english, app, monkeypatch):
    from PIL import ImageDraw
    lang.refresh()
    seen, real = [], ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda d, xy, t, *a, **k: (seen.append(str(t)), real(d, xy, t, *a, **k))[1])
    u = app.ui
    u.tasks = [{"task": m["id"], **zoo.about(m), "ready": m["id"] == "yolo26", "prompts": False, "size_mb": 4} for m in zoo.CATALOG.values()]
    u.can_talk, u.brain, app.imu.source = True, QWEN, "sim"
    for dev in ({"cameras": [], "mics": [], "speakers": []}, {"cameras": CAM, "mics": CAM, "speakers": CAM}):
        u.devices = dev
        for desk in (0, 1):
            u.desk = desk
            for p in u.pages():
                see(u, p)
                assert u.page == p and see(u, lang.tr(p)) and u.page == p       # 英文页名也能打开
    u.agents.report("waiting", "", "Codex")
    see(u, "Agent")
    u.open(ui.Modal.approve("aios gpio write 11 1", "", 60))
    u._draw()
    left = {t for t in seen if lang.CJK.search(t)}
    assert left <= {"Language / 语言"} and {"Settings", "Approve", "Deny", "Get"} <= set(seen), left
    assert any(t.startswith("Needs you") for t in seen)


def test_english_wraps_by_word():
    f = draw.font(16)
    text = "A blue bus is parked by the road, and three people are standing next to it."
    lines = draw.wrap(text, f, 150)
    assert " ".join(lines) == text and len(lines) > 2 and all(f.getlength(x) <= 156 for x in lines)
    assert all(f.getlength(x) <= 150 for x in draw.wrap("x" * 80, f, 150))        # 一个词比一行还长才拆开
    assert "".join(draw.wrap("停在路边的公交车旁边站着三个人", f, 100)) == "停在路边的公交车旁边站着三个人"


def test_route_english_questions():
    for q, want in {"What do you see?": "look", "How many people?": "look", "What is in front of me?": "look", "System healthy?": "facts", "Is the system healthy?": "facts",
                    "What's plugged in?": "facts", "What devices are connected?": "facts", "Is the board level?": "facts", "Turn on the LED on pin 11": "act",
                    "Set pin 11 high": "act", "Flip the screen": "act", "Stop the camera": "act", "How do I open the camera?": "facts", "When a person appears set pin 11 high": "act", "When should I stop the camera?": "facts", "What is a PID controller?": "chat", "Hello": "chat"}.items():
        assert local.route(q) == want, q


def test_local_model_speaks_the_language_of_the_question(english, small, monkeypatch):
    lang.refresh()
    assert small.ask("System healthy?")[0].startswith("Overall: OK\nHottest sensor 57 °C")
    assert small.ask("系统健康吗？")[0].startswith("总体：正常\n最高温度 57 度")          # 用中文问就用中文答
    small.ui.devices["cameras"] = [{"dev": "/dev/video0", "name": "x"}]
    assert small.ask("How many people?")[0] == "There are 2 people in view."
    assert "Camera: x" in small.ask("What's plugged in?")[0]
    small.ui.page, small.said = "AI", ["A red square."]
    assert small.ask("What do you see?") == ("A red square.", False) and "Answer in English" in json.dumps(small.seen[-1])
    small.said = ["The board is at 57 °C, nothing to worry about."]
    a = small.ask("Why is the board hot?")[0]
    assert a.startswith("The board is at 57 °C") and "Measured\nOverall: OK" in a


def test_english_commands_still_need_approval(english, small, monkeypatch):
    lang.refresh()
    picks, acted = [], lambda: [d for d in small.did if d[0] == "gpio.write"]
    monkeypatch.setattr(live_mod, "llm_pick", lambda m, specs: picks.pop(0))
    for q in ("Turn on the air conditioner", "If you see someone, turn on the LED on pin 11", "Turn off pin 11 after 10 seconds", "Don't turn on pin 11", "When a person appears set pin 11 high"):
        assert "nothing was done" in small.ask(q)[0].lower() and not acted(), q
    picks.append(("gpio_write", {"pin": 5, "level": 1}))
    assert "which pin" in small.ask("Turn on the LED on pin 11")[0] and not acted()          # X5 里的 5 不算引脚号
    for ok, want in ((False, "You did not approve it"), (True, "Done: aios gpio write 11 1")):
        picks.append(("gpio_write", {"pin": 11, "level": 1}))
        t, out = in_thread(lambda: small.ask("Turn on the LED on pin 11"))
        p = small.m_pending(0)[0]
        assert p["command"] == "aios gpio write 11 1" and p["reason"] == "You said: Turn on the LED on pin 11"
        small.m_decide(0, p["id"], ok)
        t.join(3)
        assert out[0][0].startswith(want)
    assert len(acted()) == 1


def test_cli_and_mcp_in_english(live):
    app, env = live
    env = {k: v for k, v in env.items() if k != "AIOS_LANG"} | {"AIOS_STATE": config.STATE}
    for args in (["--help"], ["tools"], ["screen", "--help"], ["infer", "run", "--help"], ["connect"]):
        r = cli(env, *args)
        assert r.returncode == 0 and not lang.CJK.search(r.stdout + r.stderr), (args, r.stdout[-400:], r.stderr[-400:])
    assert "[needs approval]" in cli(env, "tools").stdout
    assert cli(env, "screen", "language", "zh").stdout.strip().strip('"') == "界面语言已换成中文"
    assert "没有 I2C31" in cli(env, "i2c", "scan", "31").stderr and "[需批准]" in cli(env, "tools").stdout        # 三个进程一起换
    cli(env, "screen", "language", "en")
    assert "There is no I2C31" in cli(env, "i2c", "scan", "31").stderr
