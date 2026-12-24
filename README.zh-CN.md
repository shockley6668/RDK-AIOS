# RDK AIOS：RDK X5 上的 AI Native 操作系统

[English](README.md) | 简体中文

整块板子收进一条 `aios` 命令：外设、系统、BPU 推理、Model Zoo、本地大模型都在里面。你在终端里敲，或者让 Claude Code、Codex、Cursor 通过 MCP 来调，用的是同一套能力。哪个 AI 连着、在做什么，随时能查；它要动硬件，先请人批准。

直接装在官方 RDK OS 上，不用重新烧录。

插上什么硬件，AI 就多一项能力：USB 相机插上，屏上弹出算法列表；麦克风和扬声器插上，就能语音对话（目前只能聊天，还不能用说话控制硬件）。
屏幕和 IMU 都是可选件，不装也能用。

## 安装

```bash
sudo ./install.sh
```

只装程序和服务，不改启动配置，不用重启。加屏幕或 IMU（重启后生效）：

```bash
sudo ./install.sh --screen --imu
```

IMU 模块的跳线帽放在 I2C 侧，可以和屏幕叠在一起用：两者共用一根片选线，由自带的内核驱动协调。
屏倒着装就再加 `--flip`；装好以后随时可以用 `aios screen rotate 180`（或 `0`）转过来，马上生效，触摸不用重新校准。第一次亮屏时依次点两个圆点，校准触摸。卸载用 `sudo ./install.sh --uninstall`，启动配置会还原。

## 屏上怎么用

- 界面默认是英文。换成中文：点 Settings 里的「Language / 语言」，或运行 `aios screen language zh`。屏幕、命令行和 AI 工具看到的说明一起换，马上生效。
- 主页两屏：第一屏是仪表盘，第二屏是 AI 工具和全部应用，左右划切换。
- 打开应用后，从底边上滑或点左上角返回；动画没播完也能直接点下一个。
- 水平仪：大字是左右倾斜，小字是前后。IMU 默认按官方转接板、屏装在板子背面计算，别的装法运行一次 `aios calibrate`。
- 轨迹：拿着板子走，画出走过的路。每次停稳会修正一次，所以要走走停停。按实测噪声模拟，每段动作不超过 3 秒、合计 2 米时，误差中位 1–2 厘米；连着动 10 秒不停，误差约 40 厘米，最差近 1 米；放在桌上很慢地匀速平推，它察觉不到。机器人长期定位要加轮速计或视觉。
- Model Zoo：官方 45 个算法，装好了的直接打开，其余点「获取」下载。

## 本地大模型

AI 页和 `aios ask` 默认由板上的模型回答，不联网。装其中一个就能用，两个都装可以在屏上换：点 AI 页左下角的模型名。

| 模型 | 放在 | 看图回答 | 占内存 | 加载 |
|---|---|---|---|---|
| [Qwen3.5-0.8B](https://github.com/shockley6668/qwen3.5-rdk-x5)（默认） | `/opt/qwen35` 或 `/root/qwen35` | 约 7 秒 | 1.4GB | 约 15 秒 |
| EdgeIn-Omni-2B，还能语音对话 | `/opt/edgein-omni` 或 `/root/edgein-omni` | 约 20 秒 | 3.1GB | 约 35 秒 |

Qwen3.5 用它仓库里的 `install.sh` 装，以 root 运行会装到 `/root/qwen35`。同一时间只加载一个，加载后常驻，`aios llm stop` 可以卸下。

在 AI 页点左边的画面打开相机，再点「看到了什么？」；离开这一页相机自动关掉。小模型会看错、会编，所以：

- 查温度、内存、外设、姿态由程序直接回答；问「为什么」「怎么办」才交给模型，并附上实测数据。
- 数人用 BPU 目标检测，约 2 秒，不靠大模型猜。
- 操作硬件只支持引脚高低电平、屏幕方向和视觉算法，执行前照样要你批准。
- 每个问题单独回答，不记得上一句。

想用 Claude，把密钥写进 `/etc/aios/aios.env`，再执行 `sudo systemctl restart aiosd`。它会联网，能操作全部外设。没有选过模型时，有密钥就默认用 Claude；用 `aios llm use --model qwen` 换回来。

## 常用命令

```bash
aios device list                              # 现在插着哪些相机、麦克风、扬声器
aios zoo list                                 # 官方 Model Zoo 算法，哪些已经装好
aios zoo get yolo26-pose                      # 下载一个
aios vision start yolo26                      # 相机实时检测，画面显示在屏上
aios vision read                              # 此刻看到了什么
aios ask "看到了什么？"                         # 本地模型看相机，不联网
aios vision count                             # 数一数画面里各有几个
aios llm use --model omni                     # 换模型：qwen、omni 或 claude
aios vlm ask "图里有什么？" --image /root/a.jpg   # 看一张图片
aios voice start                              # 本地语音对话，不联网
aios ask "让 11 脚的灯亮起来"                   # 操作硬件，先请你批准
aios gpio list                                # 40pin 每个脚的功能和占用
aios model bench /opt/hobot/model/x5/basic/yolov8_640x640_nv12.bin
aios imu odom                                 # IMU 推算的位置和路程；加 --reset 从这里重新开始
aios screen shot                              # 把屏上的画面存成图片
aios doctor                                   # 自检
```

`speech` 和 `voice` 需要 EdgeIn-Omni-2B；没有它，其他功能照常。实测速度（RDK X5 8 核）：

| 操作 | 用时 |
|---|---|
| 看图回答，Qwen3.5-0.8B | 约 7 秒 |
| 问一句话，Qwen3.5-0.8B | 2–5 秒 |
| 数画面里的人和东西 | 约 2 秒 |
| 查温度、外设、姿态 | 1 秒以内 |
| 合成一句没说过的话 | 40–80 秒；存下来后立刻能播 |

全部命令看 `aios --help`，每组再加 `--help` 看参数。

## 一句话定规则

选用 Claude 时可以直接说（本地模型只会当场操作，不会定规则）：

```bash
aios ask "看到有人就把 11 脚的灯打开，人走了关掉"
```

Claude 把它变成一条规则，你批准一次，之后在板上本地执行，断网也照常。直接写也行：

```bash
aios rule add person 'gpio.write {"pin":11,"level":1}' --otherwise 'gpio.write {"pin":11,"level":0}'
```

规则只能用可恢复的动作：GPIO、PWM、说话、屏幕提示、CAN、串口、拍照。

## 把你的算法画到屏上

```python
from aios.viz import Viz
v = Viz("我的算法")
v.plot("误差", kp=e1, ki=e2)
v.image("检测", frame, boxes)
```

C++ 用 `aios_viz.hpp`，接口相同。没有屏或服务没开时，这些调用直接返回，不影响算法。先看效果：`aios demo`。

## 让你的 AI 工具连上来

对 Claude Code、Codex、Cursor 这类能运行命令的工具说一句（屏上的 Agent 页有填好地址的整句）：

> 运行 ssh root@板子的IP aios connect，照它说的做

它会自己报到、注册 MCP。要先能免密登录，不能的话它会请你运行一次 `ssh-copy-id`。

主页往左翻一屏就能看到每个工具：蓝圈转动是在忙，黄圈是在等你，绿圈是做完了。
工具经 MCP 调用会改变硬件的能力时，屏上弹窗请你批准，并写明是谁要做。不过它能登录板子，直接敲命令就不用批准，所以这只是约定。
要真正拦住，就单独给它一把 SSH 密钥，在板子的 `~/.ssh/authorized_keys` 里把那一行写成 `restrict,command="aios mcp" ssh-ed25519 …`：这把钥匙只能走 MCP，别的命令都运行不了。

```bash
aios agent list                               # 谁连着，在做什么
aios agent report done --text "编译好了" --name "我的脚本"   # 自己的脚本也能报状态
```

## AI 能做什么，不能做什么

- 只读的能力 AI 直接用；会改变硬件或系统的，每次先请人在屏上或终端批准。
- 想让某类操作免批准，在 `aios.env` 里设 `AIOS_ALLOW=gpio,pwm`。执行 shell 命令永远要批准。
- 选用 Claude 时，`aios ask` 会把问题和用到的数据（包括拍的照片）发给 Anthropic；用本地模型时，以及 `llm`、`vlm`、`voice`、`vision`，都不联网。
- Claude Opus 5.6 要求账号允许保留数据 30 天。模型拒答时会自动换后备模型。

## 组成

| 部分 | 作用 |
|---|---|
| `aiosd` | AI、屏幕、规则、姿态解算；普通用户运行 |
| `aios-hwd` | 执行外设和推理；root 运行，只认登记过的能力 |
| `aios-exec@` | 每条已批准的 shell 命令一个沙箱 |
| `aios-vision` `aios-voice` `aios-llm` | 用到时才启动，崩了互不影响 |

分层和下一步见 [docs/kernel-first.md](docs/kernel-first.md)，内核评估见 [docs/kernel-review.md](docs/kernel-review.md)。
随附的内核模块只适配 6.1.83，其他版本用 `kernel/build.sh` 重编。

## 测试

```bash
pytest tests
```

不需要板子。安装脚本的演练见 `tests/install_test.sh` 开头。
