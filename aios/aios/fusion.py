"""六轴姿态解算：Mahony 互补滤波 + 静止时的陀螺零偏估计。

没有磁力计，航向角只是相对上电时刻的角度，会慢慢漂；静止零偏估计能压住大部分漂移。
坐标：q 把机体系转到世界系，世界系 Z 朝上；静止时加速度计读数指向上方。
"""
from math import asin, atan2, cos, degrees, hypot, pi, sin, sqrt

from .lang import tr

G = 9.80665
RAD = pi / 180


class Mahony:
    def __init__(self, kp=1.0, ki=0.02):
        self.kp, self.ki = kp, ki
        self.reset()

    def reset(self):
        self.q = None
        self.bias = [0.0, 0.0, 0.0]        # rad/s
        self.mean = [0.0, 0.0, 0.0]
        self.var = 0.0
        self.still = 0.0                   # 已连续静止的秒数
        self.trust = True                  # 最近一次加速度是否可信
        self.since = 0.0                   # 距上一个加速度样本多久，秒
        self.err = 0.0                     # 重力方向残差，度

    def _init(self, a):
        roll = atan2(a[1], a[2])
        pitch = atan2(-a[0], hypot(a[1], a[2]))
        cr, sr, cp, sp = cos(roll / 2), sin(roll / 2), cos(pitch / 2), sin(pitch / 2)
        self.q = [cr * cp, sr * cp, cr * sp, -sr * sp]

    def _track_bias(self, g, norm, dt):
        k = min(1.0, dt / 0.5)
        dev = 0.0
        for i in range(3):
            d = g[i] - self.mean[i]
            self.mean[i] += k * d
            dev += d * d
        self.var += k * (dev - self.var)
        quiet = (self.var < (0.6 * RAD) ** 2 and abs(norm - G) < 0.6
                 and max(map(abs, self.mean)) < 2.0 * RAD)
        self.still = self.still + dt if quiet else 0.0
        if self.still > 1.0:
            for i in range(3):
                self.bias[i] += min(1.0, dt / 1.0) * (self.mean[i] - self.bias[i])

    def update(self, g, a, dt):
        """g: rad/s，a: m/s²（没有新数据时为 None，只积分角速度），dt: 秒。"""
        norm = sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2) if a else 0.0
        if self.q is None:
            if norm < 1.0:
                return
            self._init(a)
        # 屏幕刷新时加速度计每秒只有几个样本，每个样本要按它代表的时长来修正，否则倾角收敛会慢上百倍
        t = self.since = min(self.since + dt, 0.25)
        if a:
            self.since = 0.0
            self._track_bias(g, norm, t)
        q0, q1, q2, q3 = self.q
        w = [g[i] - self.bias[i] for i in range(3)]
        # 晃动或撞击时加速度不等于重力，这时只靠陀螺仪
        if a:
            self.trust = abs(norm - G) < 0.15 * G
        if a and self.trust:
            ax, ay, az = a[0] / norm, a[1] / norm, a[2] / norm
            vx = 2 * (q1 * q3 - q0 * q2)
            vy = 2 * (q0 * q1 + q2 * q3)
            vz = q0 * q0 - q1 * q1 - q2 * q2 + q3 * q3
            e = (ay * vz - az * vy, az * vx - ax * vz, ax * vy - ay * vx)
            self.err = degrees(asin(min(1.0, sqrt(e[0] ** 2 + e[1] ** 2 + e[2] ** 2))))
            for i in range(3):
                self.bias[i] -= self.ki * e[i] * t
                w[i] += self.kp * e[i] * t / dt
        h = dt / 2
        n0 = q0 + h * (-q1 * w[0] - q2 * w[1] - q3 * w[2])
        n1 = q1 + h * (q0 * w[0] + q2 * w[2] - q3 * w[1])
        n2 = q2 + h * (q0 * w[1] - q1 * w[2] + q3 * w[0])
        n3 = q3 + h * (q0 * w[2] + q1 * w[1] - q2 * w[0])
        n = sqrt(n0 * n0 + n1 * n1 + n2 * n2 + n3 * n3)
        self.q = [n0 / n, n1 / n, n2 / n, n3 / n]

    def euler(self):
        """返回 roll, pitch, yaw（度，ZYX 顺序）。"""
        if self.q is None:
            return 0.0, 0.0, 0.0
        q0, q1, q2, q3 = self.q
        return (degrees(atan2(2 * (q0 * q1 + q2 * q3), 1 - 2 * (q1 * q1 + q2 * q2))),
                degrees(asin(max(-1.0, min(1.0, 2 * (q0 * q2 - q3 * q1))))),
                degrees(atan2(2 * (q0 * q3 + q1 * q2), 1 - 2 * (q2 * q2 + q3 * q3))))

    def matrix(self):
        if self.q is None:
            return [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
        w, x, y, z = self.q
        return [[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]]


def mount_from_gravity(flat, upright):
    """由两个静止姿势求安装矩阵（传感器系 -> 屏幕系：x 向右，y 向上，z 朝向人）。

    flat：屏幕朝天平放时的加速度；upright：屏幕竖直、顶边朝上时的加速度。
    """
    def unit(v):
        n = sqrt(sum(c * c for c in v))
        if n < 1.0:
            raise ValueError(tr("加速度几乎为零，IMU 没有正常输出"))
        return [c / n for c in v]

    z = unit(flat)
    u = unit(upright)
    d = sum(a * b for a, b in zip(z, u))
    if abs(d) > 0.35:                      # 两次夹角应接近 90°，容差约 20°
        raise ValueError(tr("两次姿势的夹角不对：应先平放、再竖直立起来"))
    y = unit([10 * (u[i] - d * z[i]) for i in range(3)])
    x = [y[1] * z[2] - y[2] * z[1], y[2] * z[0] - y[0] * z[2], y[0] * z[1] - y[1] * z[0]]
    return [x, y, z]
