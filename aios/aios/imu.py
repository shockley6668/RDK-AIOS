"""BMI088 数据源：内核驱动 aios_bmi088 的两个 IIO 缓冲区。

每个样本带内核在中断里记下的时间。陀螺仪一帧不丢；屏幕整屏连续刷新时，
加速度计会断续（两者共用片选线），这期间姿态靠陀螺仪积分。
"""
import glob
import json
import math
import os
import random
import select
import struct
import threading
import time
from collections import deque

from . import config
from .fusion import G, RAD, Mahony
from .lang import tr
from .odom import Odom

EVENT = struct.Struct("=qqHHi")                 # input_event，触摸用
FRAME = struct.Struct("<3h2xq")                 # 三轴原始值，时间戳 ns
FRESH_NS = 20_000_000                           # 比这更旧的加速度不再用来修正姿态
# 官方转接板 + 屏装在板子背面：丝印 X 指向充电口那条长边，Y 指向网口，芯片背对屏幕。
# 屏幕系是右、上、朝外；这里是画面没倒过来（充电口在下）时的矩阵。别的装法用 aios calibrate 量。
DEFAULT = [[0, -1, 0], [-1, 0, 0], [0, 0, -1]]


def find_iio():
    """(加速度计目录, 陀螺仪目录)；驱动没有工作时为 None。"""
    dirs = {config.read(d + "/name"): d for d in glob.glob(config.sys("/sys/bus/iio/devices/iio:device*"))}
    pair = dirs.get("bmi088-accel"), dirs.get("bmi088-gyro")
    return pair if all(pair) else None


def read_ranges(acc, gyr):
    """由驱动给的比例换算满量程：(g, °/s)。"""
    a = float(config.read(acc + "/in_accel_scale", 0)) * 32768 / G
    return round(a), round(float(config.read(gyr + "/in_anglvel_scale", 0)) * 32768 / RAD)


def read_temp(acc):
    try:
        return round((int(config.read(acc + "/in_temp_raw")) + 184) / 8, 1)
    except (TypeError, ValueError):
        return None


def merge(accs, gyrs, cur=None):
    """给每帧陀螺仪配上当时最近的加速度：产出 (时间, 六个原始值, 加速度是否够新)，返回最后用到的加速度。"""
    accs = deque(accs)
    for *g, ts in gyrs:
        while accs and (accs[0][3] <= ts or cur is None):
            cur = accs.popleft()
        if cur:
            yield ts, [*cur[:3], *g], ts - cur[3] < FRESH_NS
    return cur


def find_event(name):
    for p in glob.glob(config.sys("/sys/class/input/event*/device/name")):
        if config.read(p) == name:
            return config.sys("/dev/input/" + p.split("/")[-3])


def turned(m, flip):
    """屏幕系绕垂直屏幕的轴转 180 度：X、Y 反向，Z 不变。"""
    return [[-v for v in m[0]], [-v for v in m[1]], m[2]] if flip else m


class Imu(threading.Thread):
    PLOT_HZ = 50
    PLOT_LEN = 300                         # 6 秒

    def __init__(self):
        super().__init__(daemon=True, name="imu")
        self.lock = threading.Lock()
        self.filter = Mahony()
        self.plot = deque(maxlen=self.PLOT_LEN)
        self.source = None                 # iio / sim / None
        self.error = tr("IMU 还没有数据")
        self.rate = 0.0
        self.sample = None                 # (gyro dps, acc m/s²)，已转到屏幕系
        self.raw_acc = None                # 传感器系，标定用
        self.temp = None
        self.acc_g, self.gyr_dps = None, None
        self._base, self.calibrated = self._load_mount()     # 画面没倒过来时的安装矩阵
        self.mount = turned(self._base, config.FLIP)
        self._acc, self._n = [0.0] * 6, 0
        self._same, self._last_raw = 0, None
        self.odom, self._odom_until = Odom(), 0.0          # 推算走过的路，有人看时才算
        self._count, self._t_rate = 0, time.monotonic()
        self._seen = 0.0

    # ---- 安装方向 ----
    @staticmethod
    def _load_mount():
        try:
            with open(config.STATE + "/mount.json") as f:
                m = json.load(f)
            assert len(m) == 3 and all(len(r) == 3 for r in m)
            return m, True
        except (OSError, ValueError, AssertionError, TypeError):
            return DEFAULT, False

    def rotate(self, flip):
        """屏幕画面转了 180 度，屏幕系跟着转。"""
        with self.lock:
            self.mount = turned(self._base, flip)
            self.filter.reset()

    def set_mount(self, m):
        base = turned(m, config.FLIP)
        tmp = config.STATE + "/mount.json.tmp"
        with open(tmp, "w") as f:
            json.dump(base, f)
        os.replace(tmp, config.STATE + "/mount.json")
        with self.lock:
            self._base, self.mount, self.calibrated = base, m, True
            self.filter.reset()
            self.odom.reset()

    def zero_yaw(self):
        with self.lock:
            if self.filter.q:
                h = -math.radians(self.filter.euler()[2]) / 2
                c, s, (a, b, d, e) = math.cos(h), math.sin(h), self.filter.q
                self.filter.q = [c * a - s * e, c * b - s * d, c * d + s * b, c * e + s * a]

    def _rot(self, v):
        return [r[0] * v[0] + r[1] * v[1] + r[2] * v[2] for r in self.mount]

    # ---- 数据处理 ----
    def feed(self, raw, dt, fresh=True):
        """raw: ax ay az gx gy gz 的原始计数；fresh：加速度是不是刚采到的。"""
        # 数据长时间一字不差，说明传感器其实没在采样
        self._same = self._same + 1 if raw == self._last_raw else 0
        self._last_raw = list(raw)
        ka = self.acc_g * G / 32768
        kg = self.gyr_dps / 32768
        acc_s = [raw[0] * ka, raw[1] * ka, raw[2] * ka]
        acc, gyr = self._rot(acc_s), self._rot([raw[3] * kg, raw[4] * kg, raw[5] * kg])
        now = time.monotonic()
        with self.lock:
            self.filter.update([c * RAD for c in gyr], acc if fresh else None, dt)
            self.sample, self.raw_acc = (gyr, acc), acc_s
            self._seen = now
            for i, v in enumerate(gyr + acc):
                self._acc[i] += v
            self._n += 1
            if self._n >= max(1, round((self.rate or 100) / self.PLOT_HZ)):
                self.plot.append(tuple(v / self._n for v in self._acc))
                self._acc, self._n = [0.0] * 6, 0
            self._count += 1
            if now < self._odom_until:
                self.odom.feed([c * RAD for c in gyr], acc if fresh else None, dt)
            if now - self._t_rate >= 1.0:
                self.rate = self._count / (now - self._t_rate)
                self._count, self._t_rate = 0, now
            self.error = tr("IMU 数据一直不变，传感器可能没在采样") if self._same > 200 else None

    def fault(self):
        """当前的问题描述；正常时为 None。"""
        if self.error is None and time.monotonic() - self._seen > 1.0:
            return tr("IMU 停止输出")
        return self.error

    def watch_odom(self, reset=False):
        """要看轨迹：接下来一分钟里一直算。隔了更久没人看，就从现在的位置重新开始。"""
        now = time.monotonic()
        with self.lock:
            if reset or now > self._odom_until:
                self.odom.reset()
            self._odom_until = now + 60
        return self.odom

    def level(self):
        """板子怎么放着：(立着还是平放, 左右倾斜, 前后倾斜)，单位度。

        立着时左右 0 度是画面正好水平，前后 0 度是屏幕正好竖直，后仰为正；平放时两个都是 0 就是放平了，
        右边高、上边高为正。直接用重力方向算，不会像欧拉角那样在某些姿态乱跳。
        """
        with self.lock:
            x, y, z = self.filter.matrix()[2]              # 屏幕系里「上」朝哪边
        deg = lambda v: math.degrees(math.asin(max(-1.0, min(1.0, v))))
        if math.hypot(x, y) < 0.5:
            return False, deg(x), deg(y)
        return True, math.degrees(math.atan2(x, y)), deg(z)

    def snapshot(self):
        fault, (stand, side, lean) = self.fault(), self.level()
        with self.lock:
            out = {"source": self.source, "rate_hz": round(self.rate, 1), "fault": fault,
                   "calibrated": self.calibrated, "temperature_c": self.temp,
                   "range": {"acc_g": self.acc_g, "gyro_dps": self.gyr_dps}}
            if self.sample and not fault:
                g, a = self.sample
                r, p, y = self.filter.euler()
                out.update(
                    gyro_dps=[round(v, 3) for v in g], acc_ms2=[round(v, 3) for v in a],
                    acc_norm=round(math.sqrt(sum(v * v for v in a)), 3),
                    attitude_deg={"roll": round(r, 2), "pitch": round(p, 2),
                                  "yaw_relative": round(y, 2)},
                    placement={"standing": stand, "side_deg": round(side, 1), "lean_deg": round(lean, 1)},
                    gyro_bias_dps=[round(b / RAD, 4) for b in self.filter.bias],
                    gravity_residual_deg=round(self.filter.err, 2),
                    still_seconds=round(self.filter.still, 1))
                rows = list(self.plot)
                if len(rows) > 10:
                    names = ("gx", "gy", "gz", "ax", "ay", "az")
                    stat = {}
                    for i, n in enumerate(names):
                        col = [r[i] for r in rows]
                        m = sum(col) / len(col)
                        sd = math.sqrt(sum((c - m) ** 2 for c in col) / len(col))
                        stat[n] = {"mean": round(m, 4), "std": round(sd, 4)}
                    out["last_6s"] = stat
            return out

    # ---- 线程 ----
    def run(self):
        while True:
            try:
                if config.SIM:
                    self._run_sim()
                iio = find_iio()
                if not iio:
                    raise OSError(tr("没有找到 BMI088（运行 aios doctor 看原因）"))
                self.acc_g, self.gyr_dps = read_ranges(*iio)
                self._run_iio(*iio)
            except (OSError, ValueError) as e:
                self.error, self.source = str(e), None
                time.sleep(2)

    @staticmethod
    def _open(d):
        """打开一个 IIO 缓冲区。通道、权限和开关由 71-aios-imu.rules 设好。"""
        if config.read(d + "/buffer/enable") != "1":
            raise OSError(tr("IMU 的内核缓冲区没有打开，检查 /etc/udev/rules.d/71-aios-imu.rules"))
        return os.open(config.sys("/dev/" + os.path.basename(d)), os.O_RDONLY | os.O_NONBLOCK)

    @staticmethod
    def _frames(fd):
        try:
            return list(FRAME.iter_unpack(os.read(fd, FRAME.size * 256)))
        except BlockingIOError:
            return []

    def _run_iio(self, acc, gyr):
        fa = self._open(acc)
        fg = None
        try:
            fg = self._open(gyr)
            cur = last = None
            t_temp = t_acc = time.monotonic()
            self.temp = read_temp(acc)
            while True:
                if not select.select([fg], [], [], 1.0)[0]:
                    raise OSError(tr("陀螺仪停止输出（看 dmesg | grep bmi088）"))
                accs, now = self._frames(fa), time.monotonic()
                if accs:
                    t_acc = now
                elif now - t_acc > 3:
                    raise OSError(tr("加速度计没有数据（看 dmesg | grep bmi088）"))
                it = merge(accs, self._frames(fg), cur)
                while True:
                    try:
                        ts, raw, fresh = next(it)
                    except StopIteration as e:
                        cur = e.value
                        break
                    dt = (ts - last) / 1e9 if last else 0.0025
                    last = ts
                    self.source = "iio"
                    self.feed(raw, dt if 0 < dt < 0.5 else 0.0025, fresh)
                if now - t_temp > 5:
                    self.temp, t_temp = read_temp(acc), now
        finally:
            for fd in (fa, fg):
                if fd is not None:
                    os.close(fd)

    def _run_sim(self):
        self.source, self.acc_g, self.gyr_dps, self.temp = "sim", 12, 1000, 36.4
        t0 = last = time.monotonic()
        while True:
            now = time.monotonic()
            raw = sim_raw(now - t0)        # 模拟的是屏幕系，换回芯片自己的方向再送进去
            self.feed([round(sum(self.mount[k][i % 3] * raw[i // 3 * 3 + k] for k in range(3))) for i in range(6)], min(0.1, max(1e-4, now - last)))
            last = now
            time.sleep(0.0025)


def sim_raw(t, acc_g=12, dps=1000):
    """模拟手持晃动：给定欧拉角轨迹，反推陀螺仪和加速度计读数。"""
    def ang(t):
        return (0.42 * math.sin(1.1 * t), 0.30 * math.sin(0.7 * t + 1), 0.5 * math.sin(0.4 * t))
    r, p, _ = ang(t)
    dr, dp, dy = [(a - b) / 2e-3 for a, b in zip(ang(t + 1e-3), ang(t - 1e-3))]
    w = (dr - math.sin(p) * dy,
         math.cos(r) * dp + math.sin(r) * math.cos(p) * dy,
         -math.sin(r) * dp + math.cos(r) * math.cos(p) * dy)
    a = (-math.sin(p) * G, math.sin(r) * math.cos(p) * G, math.cos(r) * math.cos(p) * G)
    n = random.gauss
    return [int((v + n(0, 0.06)) / (acc_g * G) * 32768) for v in a] + \
           [int((v / RAD + n(0, 0.12)) / dps * 32768) for v in w]
