"""只用 IMU 推算走过的路：加速度积两次分得到位置，静止时把误差清掉。

只积分的话误差随时间的平方变大，几秒就能飘出半米，所以必须走走停停：每次停稳，速度就该是零，
多出来的那部分是这一段积下的误差，按时间线性倒推回去，把整段轨迹改正。加速度里固定的那部分误差
（重力没扣干净、零偏）正好会被完全消掉。适合手里短距离比划；机器人长期定位要加轮速计或视觉。
"""
import threading
from collections import deque
from math import cos, hypot, sin, sqrt

from .lang import tr

RAD = 0.017453292519943295


def cross(a, b):
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def turn(m, r):
    """姿态 m（机体到世界）再绕机体轴 r（弧度）转一下。"""
    a = sqrt(r[0] * r[0] + r[1] * r[1] + r[2] * r[2])
    if a < 1e-9:
        return m
    x, y, z = r[0] / a, r[1] / a, r[2] / a
    c, s = cos(a), sin(a)
    t = 1 - c
    q = ((t * x * x + c, t * x * y - s * z, t * x * z + s * y), (t * x * y + s * z, t * y * y + c, t * y * z - s * x), (t * x * z - s * y, t * y * z + s * x, t * z * z + c))
    return [[sum(row[k] * q[k][j] for k in range(3)) for j in range(3)] for row in m]


class Odom:
    STEP = 0.01                            # 400 Hz 的样本合并到 100 Hz 再积分
    WINDOW, LONG = 20, 150                 # 判断静止看 0.2 秒；算出来的速度还很大时要连着 1.5 秒不动才信，免得把匀速滑动当成停下
    GYRO, ACC, CALM = 2.0 * RAD, 0.12, 0.07                # 静止时窗口里允许的波动，弧度每秒、米每二次方秒；CALM 给 1.5 秒的窗口用
    DRIFT = 0.05                           # 窗口前后两半平均加速度最多差多少，米每二次方秒

    def __init__(self):
        self.lock = threading.Lock()
        self.bias, self.g = [0.0, 0.0, 0.0], 9.81
        self.reset()

    def reset(self):
        """把现在的位置当作原点，现在的朝向当作正前方。"""
        with self.lock:
            self.m, self.still = None, False
            self.v, self.p, self.dist = [0.0] * 3, [0.0] * 3, 0.0
            self.path, self.seg, self.win = deque([(0.0, 0.0, 0.0)], maxlen=3000), [], deque(maxlen=self.LONG)
            self.now = self.t0 = self.err = 0.0
            self._sum, self._n, self._dt, self._acc, self._k = [0.0] * 3, 0, 0.0, [0.0] * 3, 0
            self._wait, self._last = [], None

    # ---- 输入：屏幕系的角速度（弧度每秒）和加速度（米每二次方秒）----
    def feed(self, gyr, acc, dt):
        """acc 为 None 表示这一次没有新的加速度。"""
        for i in range(3):
            self._sum[i] += gyr[i] * dt
        self._dt += dt
        if acc:
            self._k += 1
            for i in range(3):
                self._acc[i] += acc[i]
        if self._dt < self.STEP - 1e-4:
            return
        self._wait.append(([s / self._dt for s in self._sum], self._dt))
        new = [a / self._k for a in self._acc] if self._k else None
        self._sum, self._dt, self._acc, self._k = [0.0] * 3, 0.0, [0.0] * 3, 0
        if new is None and len(self._wait) < 60:
            return                         # 屏幕占着总线时加速度会断一小会儿，等到新的再把中间补上
        old, new, n = self._last or new, new or self._last, len(self._wait)
        if new:
            with self.lock:
                for i, (w, d) in enumerate(self._wait):
                    k = (i + 1) / n
                    self._step(w, [a + (b - a) * k for a, b in zip(old, new)], d)
        self._last, self._wait = new, []

    def _step(self, gyr, acc, dt):
        self.now += dt
        self.win.append((gyr, acc, dt))
        quiet = self._quiet(self.WINDOW)
        if self.m is None:
            if quiet:
                self._rest()
            return
        if self.still:
            if quiet and self._only_gravity(0.06):         # 慢慢推的时候没有波动，但水平方向会多出一点加速度
                self._rest()
                return
            # 开始动了。发现得晚了一点，把窗口里的样本从头补积一遍
            self.still, self.t0 = False, self.now - sum(w[2] for w in list(self.win)[-self.WINDOW:])
            self.v, self.seg = [0.0] * 3, [(self.t0, *self.p)]
            t, self.now = self.now, self.t0
            for w in list(self.win)[-self.WINDOW:]:
                self.now += w[2]
                self._integrate(*w)
            self.now = t
            return
        span = self.now - self.t0          # 动得越久，姿态和速度本身的误差越大，放宽一些
        if quiet and span > 0.4 and (hypot(*self.v) < 0.12 + 0.03 * span and self._only_gravity(0.05 + 0.03 * span) or self._only_gravity(0.1 + 0.05 * span) and self._quiet(self.LONG, self.CALM)):
            self._settle()
            self._rest()
            return
        self._integrate(gyr, acc, dt)

    def _quiet(self, n, acc=ACC):
        if len(self.win) < n:
            return False
        w = list(self.win)[-n:]
        for i, limit in ((0, self.GYRO), (1, acc)):
            for k in range(3):
                v = [s[i][k] for s in w]
                a = sum(v) / n
                if sum((x - a) ** 2 for x in v) / n > limit * limit:
                    return False
        h = n // 2                         # 前后两半的平均加速度也要一样，不然是在匀匀地加速或刹车
        if hypot(*(sum(s[1][k] for s in w[:h]) / h - sum(s[1][k] for s in w[h:]) / (n - h) for k in range(3))) > self.DRIFT:
            return False
        a = [sum(s[1][k] for s in w) / n for k in range(3)]
        r = [sum(s[0][k] for s in w) / n - self.bias[k] for k in range(3)]
        # 零偏学到以后，静止时转速应该几乎是零；慢慢转着也算静止的话，会把转动学成零偏
        return abs(hypot(*a) - self.g) < 0.25 and hypot(*r) < (0.7 if self.m else 5.0) * RAD

    def _only_gravity(self, limit):
        """真停住时，窗口里的加速度转到世界系应该只剩重力；缓慢起步或刹车时水平方向还有一块。"""
        w = list(self.win)[-self.WINDOW:]
        a = [sum(s[1][k] for s in w) / len(w) for k in range(3)]
        return hypot(*(sum(self.m[r][k] * a[k] for k in range(3)) for r in (0, 1))) < limit

    def _rest(self):
        """静止着：学零偏和重力大小，用重力摆正姿态。"""
        w = list(self.win)[-self.WINDOW:]
        a = [sum(s[1][k] for s in w) / len(w) for k in range(3)]
        k = 1.0 if self.m is None else 0.01
        for i in range(3):
            self.bias[i] += k * (sum(s[0][i] for s in w) / len(w) - self.bias[i])
        size = hypot(*a)
        self.g += k * (size - self.g)
        if self.m is None:                 # 第一次：重力定上下，屏幕的右边（或上边）定朝向
            z = [x / size for x in a]
            x = [1 - z[0] * z[0], -z[0] * z[1], -z[0] * z[2]] if abs(z[0]) < 0.9 else [-z[1] * z[0], 1 - z[1] * z[1], -z[1] * z[2]]
            n = hypot(*x)
            x = [v / n for v in x]
            self.m = [x, list(cross(z, x)), z]
        else:
            k = 0.01 if self.still else 1.0                # 刚停稳就按重力一次摆正，之后只慢慢跟，免得把缓慢起步当成歪了
            self.m = turn(self.m, [k * c / size for c in cross(a, self.m[2])])
        self.still, self.v = True, [0.0] * 3

    def _integrate(self, gyr, acc, dt):
        half = [(w - b) * dt / 2 for w, b in zip(gyr, self.bias)]
        mid = turn(self.m, half)           # 用这一步中间时刻的姿态
        self.m = turn(mid, half)
        a = [sum(row[k] * acc[k] for k in range(3)) for row in mid]
        a[2] -= self.g
        for i in range(3):
            self.p[i] += self.v[i] * dt + a[i] * dt * dt / 2
            self.v[i] += a[i] * dt
        self.seg.append((self.now, *self.p))

    def _settle(self):
        """停稳了：剩下的速度全是误差，按时间线性摊回这一段。静止判断要花 0.2 秒，这段时间其实已经停了。"""
        tail = sum(w[2] for w in list(self.win)[-self.WINDOW:])
        end = max(self.t0 + 0.05, self.now - tail)
        span, v, last = end - self.t0, self.v, None
        # 最后一段本该不动，位置停在 end 那一刻
        for t, *p in self.seg:
            if t > end + 1e-6:
                break
            k = (t - self.t0) ** 2 / (2 * span)
            q = tuple(p[i] - v[i] * k for i in range(3))
            if last:
                self.dist += hypot(*(q[i] - last[i] for i in range(3)))
            if last is None or hypot(*(q[i] - self.path[-1][i] for i in range(3))) > 0.004:
                self.path.append(q)
            last = q
        if last:
            self.p = list(last)
            self.path.append(last)
        self.err = hypot(self.err, 0.02 * span * span ** 0.5 + 0.02 * hypot(*(last[i] - self.seg[0][i + 1] for i in range(3))) if last else 0)
        self.seg, self.v = [], [0.0] * 3

    # ---- 输出 ----
    def track(self):
        """走过的点，含正在走的这一段。"""
        with self.lock:
            return list(self.path) + [s[1:] for s in self.seg[::5]] + [tuple(self.p)]

    def snapshot(self):
        with self.lock:
            t = 0.0 if self.still else self.now - self.t0
            live = sum(hypot(*(b[i] - a[i] for i in (1, 2, 3))) for a, b in zip(self.seg[::5], self.seg[5::5]))
            return {"state": tr("等待静止") if self.m is None else tr("静止") if self.still else tr("移动中"),
                    "position_m": [round(x, 3) for x in self.p], "from_start_m": round(hypot(*self.p), 3), "distance_m": round(self.dist + live, 3),
                    "speed_mps": round(hypot(*self.v), 3), "moving_seconds": round(t, 1), "error_m": round(hypot(self.err, 0.05 * t * t / 2 + 0.02 * live), 3)}
