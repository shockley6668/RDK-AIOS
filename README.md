# RDK AIOS

**AI-native software for the D-Robotics RDK X5, built around an Agent View.**

English | [简体中文](README.zh-CN.md)

RDK AIOS turns a development board into hardware that AI agents can use and people can supervise. Cameras, GPIO, the BPU, local language models and sensors become one set of capabilities. You can call them from a terminal, let Claude Code, Codex or Cursor call them over MCP, or tap them on a small touchscreen. The Agent View on that screen shows which agents are connected and what each one is doing.

It installs on top of the official RDK OS. There is nothing to reflash.

| Home | Agent View |
|---|---|
| ![Dashboard with clock, live detection, system rings, level and model status](docs/images/home.png) | ![Agent View with one agent finished, above the app grid](docs/images/agent-view.png) |

*Captured from the 480×320 screen of a running board.*

## Design philosophy

Most boards were designed for a person at a keyboard, and AI was added later as one more demo. RDK AIOS starts from a different question: what should an operating environment look like when many of its users are agents?

**1. One capability, every interface.**
Each thing the board can do is registered once, with a name, typed parameters and a risk level. The CLI command, the MCP tool and the tool given to the on-board assistant are all generated from that one entry. An agent never gets a second-class API, and a person can always run by hand what an agent ran.

**2. Agents should be visible.**
An agent working over SSH is normally invisible to whoever is standing next to the machine. In the Agent View, every connected agent has a face and a state: working, waiting for you, done, or failed. You can see what your hardware is being used for without opening a laptop.

**3. Reading is free, changing the physical world needs a person.**
Read-only capabilities run immediately. When an AI wants to change hardware or system state, a person first sees the exact action, and which agent asked for it, and approves or rejects it. You can exempt groups you trust, for example `AIOS_ALLOW=gpio,pwm` in `/etc/aios/aios.env`. Shell commands always need approval.

**4. Local first.**
Vision, chat and voice run on the board and work offline. A cloud model is something you opt into by adding a key.

**5. Measure, don't guess.**
Small models make things up. Temperatures, attached devices and orientation are answered by programs that read the real value. Counting people uses object detection on the BPU. The language model is left with the questions that need language, and it is given the measurements.

**6. Hardware is optional and discovered.**
Plug in a USB camera and the vision algorithms appear. Plug in a microphone and speaker and voice becomes available. The screen and the IMU are optional too, and everything else works without them.

**7. Start at the kernel, and stay on standard interfaces.**
Anything that depends on hardware timing belongs in a driver. The IMU driver is written in C, timestamps samples in the interrupt handler, and shares a chip-select line with the display. It exposes standard Linux IIO, so C, Python or ROS programs can use it without RDK AIOS. Models and networking stay out of the kernel. More in [docs/kernel-first.md](docs/kernel-first.md) (Chinese).

**8. Easy to add, easy to remove.**
The installer leaves the boot configuration alone unless you ask for the screen or IMU, and uninstalling restores it. Vision, voice and language models run as separate services, so one crashing does not take the others down.

## Install

Developed and tested on an RDK X5 V1.0 with RDK OS 3.5.0 and kernel 6.1.83.

```bash
git clone https://github.com/shockley6668/RDK-AIOS.git
cd RDK-AIOS
sudo ./install.sh
```

This installs the programs and services only, and needs no reboot. To add the Waveshare 3.5" screen (ST7796S) or the BMI088 IMU module, run this and reboot:

```bash
sudo ./install.sh --screen --imu
```

- Put the IMU module's jumpers on the I2C side. It can then be stacked with the screen.
- Add `--flip` if the screen is mounted upside down, or change it later with `aios screen rotate 180`.
- `sudo ./install.sh --uninstall` removes everything and restores the boot configuration.
- The bundled kernel modules are for 6.1.83 only. For other versions, rebuild them with `kernel/build.sh`.

The screen, the CLI and what AI tools read are in English by default. To switch to Chinese, tap **Settings → Language / 语言** or run `aios screen language zh`. It takes effect at once.

## Connect an agent with one sentence

Tell any AI tool that can run commands:

> Run `ssh root@BOARD_IP aios connect` and follow what it says.

The board replies with instructions written for the agent. It checks in, appears in the Agent View, and registers the board as an MCP server for its next session. This needs passwordless SSH. If that is not set up, the agent will ask you to run `ssh-copy-id` yourself.

| Ring | Meaning |
|---|---|
| Blue, turning | Working |
| Amber | Waiting for you |
| Green with a check mark | Done |
| Red | Error |

Your own scripts can report too:

```bash
aios agent list
aios agent report done --text "Build finished" --name "my-script"
```

**About the approval step.** Approval covers calls made over MCP. An agent that can also open a shell on the board can run commands directly and skip it. To enforce it, give the agent its own SSH key and limit that key in `~/.ssh/authorized_keys`:

```text
restrict,command="aios mcp" ssh-ed25519 AAAA... agent
```

## Everyday commands

```bash
aios device list                              # cameras, microphones and speakers attached now
aios zoo list                                 # Model Zoo algorithms, and which are installed
aios zoo get yolo26-pose                      # download one
aios vision start yolo26                      # live detection, shown on the screen
aios vision read                              # what it sees right now
aios vision count                             # how many of each thing are in view
aios vlm ask "What is in this picture?" --image /root/a.jpg
aios llm use --model omni                     # switch model: qwen, omni or claude
aios voice start                              # offline voice chat
aios gpio list                                # function and owner of each 40-pin header pin
aios imu odom                                 # position estimated from the IMU
aios screen shot                              # save what is on the screen
aios doctor                                   # self-check
```

Run `aios --help` for everything, and add `--help` to any group for its parameters.

`aios ask` takes plain language, for example `aios ask "What do you see?"` or `aios ask "Turn on the LED on pin 11"`. It understands English and Chinese, and answers in the language of the question.

## Local models

Install either one. If you have both, you can switch between them on the screen.

| Model | Location | Answer about a picture | Memory | Load time |
|---|---|---|---|---|
| [Qwen3.5-0.8B](https://github.com/shockley6668/qwen3.5-rdk-x5) (default) | `/opt/qwen35` or `/root/qwen35` | about 7 s | 1.4 GB | about 15 s |
| [EdgeIn-Omni-2B](https://github.com/shockley6668/EdgeIn-Omni-2B-RDK-X5), adds voice | `/opt/edgein-omni` or `/root/edgein-omni` | about 20 s | 3.1 GB | about 35 s |

To use Claude instead, put a key in `/etc/aios/aios.env` and run `sudo systemctl restart aiosd`. Your questions and the data they need, including photos, are then sent to Anthropic. Local models send nothing.

## Rules

A rule is approved once and then runs on the board, even offline:

```bash
aios rule add person 'gpio.write {"pin":11,"level":1}' --otherwise 'gpio.write {"pin":11,"level":0}'
```

This turns pin 11 on while a person is in view. Rules can only use actions that are easy to undo, such as GPIO, PWM, speech, on-screen messages, CAN, serial and photos.

## Show your own algorithm on the screen

```python
from aios.viz import Viz
v = Viz("My algorithm")
v.plot("error", kp=e1, ki=e2)
v.image("detections", frame, boxes)
```

C++ has the same interface in `aios_viz.hpp`. If there is no screen or the service is not running, the calls return immediately and your program carries on.

## How it fits together

| Part | Role |
|---|---|
| `aiosd` | AI, screen, rules and orientation. Runs as an ordinary user |
| `aios-hwd` | Peripherals and inference. Runs as root and accepts registered capabilities only |
| `aios-exec@` | One sandbox for each approved shell command |
| `aios-vision`, `aios-voice`, `aios-llm` | Started when needed, isolated from each other |

## Known limits

- **IMU odometry** is for short moves with pauses, because each stop corrects the drift. In simulation with measured sensor noise, the median error was 1–2 cm over 2 m, made of moves up to 3 s long. After 10 s of continuous motion it was about 40 cm, and up to 1 m at worst. A slow, steady push is not detected. Long-term localisation needs wheel odometry or vision.
- **Small models** still misread pictures. Treat their answers as hints.
- **Voice** is chat only. It cannot control hardware yet.

## Tests

```bash
pytest tests
```

No board is needed. `tests/install_test.sh` rehearses installing and uninstalling inside a container.

## Third-party code

- `kernel/drivers` and the modules in `modules/` are GPL-2.0. The display modules are built from [D-Robotics/x5-kernel](https://github.com/D-Robotics/x5-kernel) at `b2edb450`, using `kernel/build.sh`.
- `aios/aios/modelzoo` contains samples from [D-Robotics/rdk_model_zoo](https://github.com/D-Robotics/rdk_model_zoo) under Apache-2.0. See its [SOURCE.md](aios/aios/modelzoo/SOURCE.md).
