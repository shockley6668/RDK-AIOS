"""实时视觉、语音对话、本地大模型。长时间运行的部分各是一个 systemd 临时服务，崩了不影响别的。"""
import base64
import glob
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from . import config, devices, zoo
from .caps import P, cap
from .hw import HELPERS, SAMPLES, SYS_PY, MODEL_EXT, default_model, existing, out_file, run, samples
from .lang import CJK, tr

VISION, VOICE, LLM = "aios-vision.service", "aios-voice.service", "aios-llm.service"
LLM_URL = "http://127.0.0.1:18088"          # 只在本机监听
NAMES = {"ultralytics_yolo11": "目标检测", "ultralytics_yolo11_seg": "实例分割", "ultralytics_yolo11_pose": "人体姿态",
         "yoloworld": "开放词汇", "resnet18": "图像分类", "mobilenetv2": "分类 轻量", "unet_mobilenet": "语义分割",
         "mobilenet_unet": "语义分割 2", "ultralytics_yolov5x": "检测 YOLOv5", "ultralytics_yolov8": "检测 YOLOv8",
         "ultralytics_yolo10": "检测 YOLOv10"}


def live(name):
    """后台服务写在内存盘上的状态。"""
    try:
        v = json.loads(config.read(f"{config.LIVE}/{name}.json", ""))
    except ValueError:
        return {"status": "stopped"}
    if name == "vision" and v["status"] == "running" and time.time() - v["time"] > 5:
        v.update(status="error", error=tr("算法没有响应，可能是相机断开或内存不足"))     # 别把旧画面当成现在的
    return v


def clear(name):
    for f in glob.glob(f"{config.LIVE}/{name}.*"):
        os.unlink(f)


def save(service, **state):
    """写后台服务的状态。先写临时文件再改名，读的一方不会看到一半。"""
    tmp = f"{config.LIVE}/.{service}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, f"{config.LIVE}/{service}.json")


def unit(name, cwd, cmd, env=(), props=()):
    run(["systemctl", "stop", name], 30, check=False)
    clear(name[5:-8])
    run(["systemd-run", "--unit=" + name, "--collect", "--quiet", "--property=Group=aios", "--property=UMask=0027",
         "--property=WorkingDirectory=" + cwd, "--property=TimeoutStopSec=5", "--setenv=PYTHONDONTWRITEBYTECODE=1",
         *(f"--property={p}" for p in props),
         *(f"--setenv={e}" for e in env), *cmd])


def pick_mic(dev):
    mics = devices.sound()["mics"]
    if dev:
        return dev
    if not mics:
        raise ValueError(tr("没有找到麦克风"))
    return mics[0]["dev"]


def pick_speaker(dev):
    out = devices.sound()["speakers"]
    if dev:
        return dev
    if not out:
        raise ValueError(tr("没有找到扬声器"))
    return out[0]["dev"]


@cap("device.list", "read", "现在接着的相机、麦克风、扬声器；每类第一个是默认使用的")
def device_list():
    return devices.snapshot()


# ---------------------------------------------------------------- 实时视觉
@cap("vision.list", "read", "能实时运行的视觉算法，以及模型在不在本机；没有的用 zoo get 下载")
def vision_list():
    out = [{"task": m["id"], **zoo.about(m), "ready": zoo.ready(m), "prompts": bool(m.get("prompts")),
            "size_mb": round(sum(f["size"] for f in m["files"]) / 1e6, 1)} for m in zoo.CATALOG.values()]
    for name, f in samples().items():
        m = default_model(f)
        if m and os.path.isfile(m):
            out.append({"task": name, "name": tr(NAMES.get(name, name)), "kind": tr("系统自带"), "note": os.path.basename(m), "ready": True,
                        "prompts": "--prompts" in (config.read(f) or ""), "size_mb": round(os.path.getsize(m) / 1e6, 1)})
    return out


def sample(task, model=None):
    """一个算法怎么跑：(工作目录, 脚本, 参数, 环境变量)。"""
    if task in zoo.CATALOG:
        m = zoo.CATALOG[task]
        if not zoo.ready(m):
            raise ValueError(tr("{} 还没有下载；先执行 aios zoo get {}", tr(m['name']), task))
        here, script, args = zoo.command(m, config.LIVE + "/zoo")
        if model:
            args[args.index(m["flags"][0]) + 1] = existing(model, MODEL_EXT)
        return here, script, args, (f"AIOS_TASK={task}",)
    s = samples()
    if task not in s:
        raise ValueError(tr("没有算法 {}；用 aios vision list 看有哪些", task))
    m = existing(model, MODEL_EXT) if model else default_model(s[task])
    if not m or not os.path.isfile(m):
        raise ValueError(tr("{} 的模型不在本机：{}", task, m))
    return os.path.dirname(s[task]), s[task], ["--model-path", m], ()


@cap("vision.start", "control", "用相机实时跑一个视觉算法，画面和结果显示在相机页；同一时间只跑一个",
     task=P("string", "算法名，见 vision list；camera 是只看画面，不跑算法"),
     source=P("string", "相机节点或视频文件；不填用第一个 USB 相机", optional=True),
     prompts=P("string", "开放词汇检测要找的东西，英文逗号分隔，仅 yoloworld", optional=True),
     score=P("number", "置信度阈值", optional=True, min=0, max=1),
     model=P("string", "换用别的模型文件", optional=True))
def vision_start(task, source, prompts, score, model):
    how = sample(task, model) if task != "camera" else None
    if not source:
        cams = devices.cameras()
        if not cams:
            raise ValueError(tr("没有找到 USB 相机"))
        source = cams[0]["dev"]
    elif not re.fullmatch(r"/dev/video\d+", source):
        source = existing(source, (".mp4", ".avi", ".mkv", ".mov"))
    if not how:
        unit(VISION, config.LIVE, [SYS_PY, HELPERS + "/vision.py", "camera", source, config.LIVE])
        return tr("相机画面已打开，来源 {}", source)
    cwd, script, extra, env = how
    text = config.read(script) or ""
    for flags, v in (("--prompts",), prompts), (("--score-thres", "--conf-thres"), score):
        if v is not None:
            flag = next((f for f in flags if f in text), None)
            if not flag:
                raise ValueError(tr("{} 不支持 {}", task, flags[0]))
            extra += [flag, str(v)]        # 重复的参数以后面的为准
    unit(VISION, cwd, [SYS_PY, HELPERS + "/vision.py", script, source, config.LIVE, *extra], env)
    return tr("{} 已启动，来源 {}", tr(zoo.CATALOG[task]['name'] if task in zoo.CATALOG else NAMES.get(task, task)), source)


@cap("vision.stop", "control", "停止实时视觉")
def vision_stop():
    run(["systemctl", "stop", VISION], 30, check=False)
    clear("vision")
    return tr("已停止")


@cap("vision.read", "read", "实时视觉此刻看到了什么：各类目标的数量和明细")
def vision_read():
    v = live("vision")
    count = {}
    for f in v.get("found", []):
        count[f["label"]] = count.get(f["label"], 0) + 1
    return {**v, "count": count}


DETECT = ("yolo26", "yolo11", "ultralytics_yolo11", "ultralytics_yolov8", "ultralytics_yolo10", "ultralytics_yolov5x")


@cap("vision.count", "read", "用 BPU 目标检测数一张图里各类东西各有几个，比大模型数得准；不给图片就用相机的当前画面",
     image=P("string", "图片路径", optional=True))
def vision_count(image):
    img = existing(image, (".jpg", ".jpeg", ".png")) if image else config.LIVE + "/vision.jpg"
    if not os.path.exists(img):
        raise ValueError(tr("相机没有打开；先执行 aios vision start camera，或用 --image 给一张图片"))
    for task in DETECT:
        try:
            cwd, script, extra, env = sample(task)
        except ValueError:
            continue
        out = run(["env", *env, SYS_PY, HELPERS + "/vision.py", script, img, "-", *extra], 60, cwd=cwd)
        count = {}
        for f in json.loads(out.strip().splitlines()[-1]):
            count[f["label"]] = count.get(f["label"], 0) + 1
        return count
    raise ValueError(tr("本机没有目标检测的模型；用 aios zoo get yolo26 下载一个"))


# ---------------------------------------------------------------- 本地多模态大模型
def omni():
    """EdgeIn-Omni：文字、图像、语音都能进，文字和语音都能出，视觉和听觉编码器跑在 BPU 上。"""
    for d in ("/opt/edgein-omni", "/root/edgein-omni"):
        if os.path.exists(d + "/edgein_omni_x5.py"):
            return d
    raise ValueError(tr("本机没有本地大模型 EdgeIn-Omni（找过 /opt/edgein-omni 和 /root/edgein-omni）"))


def omni_run(*args, timeout=300):
    if live("voice")["status"] not in ("stopped", "error"):
        raise ValueError(tr("语音对话正在用本地大模型，先执行 aios voice stop"))
    llm_stop()
    log = run([SYS_PY, omni() + "/edgein_omni_x5.py", *args], timeout, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    keep = [x for x in log.replace("\r", "\n").splitlines()
            if x.strip(" .") and not re.match(r"\[(BPU_PLAT|HBRT|DNN|A|W|C|I|audio|speech|talker)\b", x)]
    return re.sub(r"\[prefill: .*?\]\s*$", "", "\n".join(keep)).strip()


def llm_post(path, body=None, timeout=5):
    req = urllib.request.Request(LLM_URL + path, json.dumps(body).encode() if body else None, {"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ValueError(tr("本地大模型返回 {}：{}", e.code, e.read()[:200].decode(errors='replace'))) from None


# 能换着用的本地模型，都能看图，图片走 BPU。排在前面的先用
MODELS = {
    "qwen": {"name": "Qwen3.5-0.8B", "note": "快：看图约 7 秒", "mb": 1450, "seconds": 15,
             "dirs": ("/opt/qwen35", "/root/qwen35"), "bin": "bin/a55/llama-server",
             "model": "models/qwen3.5-0.8b-x5-s8.gguf", "mmproj": "models/mmproj-F16.gguf",
             "vit": ("models/qwen35_vit_x5_448x448.bin", "models/qwen35_vit_x5_576x352.bin")},
    "omni": {"name": "EdgeIn-Omni-2B", "note": "更细：看图约 15 秒，还能语音对话", "mb": 3150, "seconds": 45,
             "dirs": ("/opt/edgein-omni", "/root/edgein-omni"), "bin": "bin/llama-server",
             "model": "models/edgein-omni-2b-thinker-x5-s8.gguf", "mmproj": "models/mmproj-edgein-vision-f16.gguf",
             "vit": ("models/edgein_vit_x5_448x448.bin",)}}
llm_lock = threading.Lock()


def llm_dir(key):
    m = MODELS[key]
    return next((d for d in m["dirs"] if all(os.path.isfile(f"{d}/{f}") for f in (m["bin"], m["model"], m["mmproj"]))), None)


def llm_saved():
    try:
        with open(config.STATE + "/ai.json") as f:
            return json.load(f)["model"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def llm_ready():
    try:
        return llm_post("/health").get("status") == "ok"
    except (OSError, ValueError):
        return False


def llm_progress(total, t, seconds):
    """加载到哪了：八成看进程实际读进了多少模型文件，两成看时间（读完文件后还要在 BPU 上准备一会儿）。"""
    pid = run(["systemctl", "show", LLM, "-p", "MainPID", "--value"], check=False).strip()
    got = re.search(r"rchar: (\d+)", config.read(f"/proc/{pid}/io") or "")
    return min(0.99, 0.8 * min(1, int(got[1]) / total if got else 0) + 0.2 * min(1, t / seconds))


def llm_up(key=None):
    """没在运行就启动并等它加载完；之后常驻，再问就不用重新加载。"""
    key = key or llm_saved()
    if key not in MODELS or not llm_dir(key):
        key = next((k for k in MODELS if llm_dir(k)), None)
    if not key:
        raise ValueError(tr("本机没有本地大模型；怎么装见 README 的「本地大模型」"))
    with llm_lock:
        now = live("llm")
        if now["status"] == "ready" and now["model"] == key and llm_ready():
            return key
        if live("voice")["status"] not in ("stopped", "error"):
            raise ValueError(tr("语音对话正在占用内存，先结束对话"))
        m, d = MODELS[key], llm_dir(key)
        llm_stop()
        free = int(re.search(r"MemAvailable:\s+(\d+)", config.read("/proc/meminfo"))[1]) // 1024
        if free < m["mb"] + 200:
            raise ValueError(tr("内存不够：{} 要 {} MB，现在只剩 {} MB", m['name'], m['mb'], free))
        vit = ",".join(f"{d}/{v}" for v in m["vit"] if os.path.isfile(f"{d}/{v}"))
        # 6 个线程最快：占满 8 个核反而会和界面抢，慢一半
        unit(LLM, d, [f"{d}/{m['bin']}", "-m", f"{d}/{m['model']}", "--mmproj", f"{d}/{m['mmproj']}", "-t", "6", "-c", "4096",
                      "-np", "1", "--jinja", "--no-warmup", "--cache-ram", "256", "--host", "127.0.0.1", "--port", LLM_URL.rsplit(":", 1)[1]],
             (f"MTMD_BPU_VIT={vit}",) if vit else (), (f"ExecStopPost=/bin/rm -f {config.LIVE}/llm.json",))
        total = sum(os.path.getsize(f) for f in (f"{d}/{m['model']}", f"{d}/{m['mmproj']}", *vit.split(",")[:1]) if f)
        t0, n, done = time.monotonic(), 0, 0.0
        while not llm_ready():
            t = time.monotonic() - t0
            if n % 4 == 0 and (t > 120 or run(["systemctl", "is-active", LLM], check=False).strip() not in ("active", "activating")):
                llm_stop()
                raise ValueError(tr("{} 没有启动起来：journalctl -u {} -n 30", m['name'], LLM))
            done = max(done, llm_progress(total, t, m["seconds"]))
            save("llm", status="loading", model=key, name=m["name"], progress=round(done, 3), left=round(m["seconds"] - t) if t < m["seconds"] - 1 else None)
            n += 1
            time.sleep(0.25)
        save("llm", status="ready", model=key, name=m["name"])
        return key


def answer_of(text, cut=False):
    """去掉小屏上没用的 Markdown 记号；没写完的，停在最后一个完整的句子。"""
    text = re.sub(r"\*\*|^#+\s*|`", "", text.strip(), flags=re.M)
    return (re.match(r"(?s).*(?:[。！？!?]|\.(?=\s|$))", text) or [text])[0] if cut else text


def llm_body(content, max_tokens, **more):
    messages = content if isinstance(content, list) and content and "role" in content[0] else [{"role": "user", "content": content}]
    return {"messages": messages, "max_tokens": max_tokens, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False}, **more}


def llm_chat(content, max_tokens):
    llm_up()
    t = time.monotonic()
    c = llm_post("/v1/chat/completions", llm_body(content, max_tokens), 300)["choices"][0]
    return {"answer": answer_of(c["message"]["content"], c.get("finish_reason") == "length"), "seconds": round(time.monotonic() - t, 1)}


def llm_stream(messages, max_tokens, show):
    """边生成边把已有的文字交给 show。模型要已经在运行。"""
    req = urllib.request.Request(LLM_URL + "/v1/chat/completions", json.dumps(llm_body(messages, max_tokens, stream=True)).encode(),
                                 {"content-type": "application/json"})
    text, end = "", None
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            for line in r:
                if not line.startswith(b"data: {"):
                    continue
                e = json.loads(line[6:])
                if "error" in e:
                    raise ValueError(tr("本地大模型出错：{}", str(e['error'])[:200]))
                for c in e.get("choices", []):
                    end = c.get("finish_reason") or end
                    if new := c["delta"].get("content"):
                        text += new
                        show(answer_of(text))
    except urllib.error.HTTPError as e:
        raise ValueError(tr("本地大模型返回 {}：{}", e.code, e.read()[:200].decode(errors='replace'))) from None
    if not end:
        raise ValueError(tr("本地大模型中途停了，多半是内存不够"))
    return answer_of(text, end == "length")


def llm_pick(messages, specs):
    """让模型从给定的工具里必选一个，返回 (名字, 参数)。"""
    r = llm_post("/v1/chat/completions", llm_body(messages, 80, tools=specs, tool_choice="required"), 120)
    try:
        f = r["choices"][0]["message"]["tool_calls"][0]["function"]
        args = json.loads(f["arguments"] or "{}")
    except (LookupError, TypeError, ValueError):
        args = None
    if not isinstance(args, dict) or f["name"] not in [s["function"]["name"] for s in specs]:
        raise ValueError(tr("没听懂要做什么，没有执行任何操作"))
    return f["name"], args


def image_part(data, kind="jpeg"):
    return {"type": "image_url", "image_url": {"url": f"data:image/{kind};base64,{base64.b64encode(data).decode()}"}}


@cap("llm.list", "read", "本机有哪些大模型、选中了哪个、现在加载着哪个")
def llm_list():
    now = live("llm")
    return {"chosen": llm_saved(), "models": [
        {"model": k, "name": m["name"], "note": tr(m["note"]), "memory_mb": m["mb"], "load_seconds": m["seconds"], "path": llm_dir(k),
         "status": now["status"] if now.get("model") == k else "stopped"} for k, m in MODELS.items()]}


@cap("llm.use", "control", "选定 AI 页和 aios ask 用的模型；本地模型会马上加载，换掉原来的，以后一直用它",
     model=P("string", "qwen 和 omni 在板上运行，claude 要联网和密钥；不填就加载上次选的", optional=True, enum=[*MODELS, "claude"]))
def llm_use(model):
    if model in MODELS and not llm_dir(model):
        raise ValueError(tr("本机没有 {}，找过 {}", MODELS[model]['name'], tr('、').join(MODELS[model]['dirs'])))
    if model != "claude":
        key = llm_up(model)
    if model:                              # 能用起来才记住
        tmp = config.STATE + "/ai.json.tmp"
        with open(tmp, "w") as f:
            json.dump({"model": model}, f)
        os.replace(tmp, config.STATE + "/ai.json")
    return tr("以后用 Claude 回答，会联网") if model == "claude" else tr("{} 已就绪", MODELS[key]['name'])


@cap("llm.ask", "read", "问本地大模型一个问题，不联网；小模型，适合简单问答，事实不一定可靠。第一次要加载，之后常驻",
     prompt=P("string", "问题"), max_tokens=P("integer", "最多生成多少词", 128, min=8, max=512))
def llm_ask(prompt, max_tokens):
    return llm_chat(prompt, max_tokens)


@cap("llm.stop", "control", "卸下本地大模型，腾出 1.4 到 3.1GB 内存；下次提问时再加载")
def llm_stop():
    run(["systemctl", "stop", LLM], 30, check=False)
    clear("llm")
    return tr("已停止")


@cap("vlm.ask", "read", "让本地大模型看图回答，不联网；不给图片就看实时视觉的当前画面",
     question=P("string", "问题"), image=P("string", "图片路径", optional=True))
def vlm_ask(question, image):
    img = existing(image, (".jpg", ".jpeg", ".png")) if image else config.LIVE + "/vision.jpg"
    if not os.path.exists(img):
        raise ValueError(tr("实时视觉没有在运行；先执行 aios vision start camera 打开相机，或用 --image 给一张图片"))
    with open(img, "rb") as f:
        data = f.read()
    kind = "png" if img.lower().endswith(".png") else "jpeg"
    if not image:                          # 实时画面随时会被换掉，留一份对得上回答的
        img = out_file(".jpg")
        with open(img, "wb") as f:
            f.write(data)
    return {**llm_chat([image_part(data, kind), {"type": "text", "text": question}], 128), "image": img}


# ---------------------------------------------------------------- 语音
SAY = config.STATE + "/say"


def say_file(text):
    return f"{SAY}/{hashlib.sha1(text.encode()).hexdigest()[:16]}.wav"


@cap("speech.prepare", "read", "先把一句话合成好存下来，之后 speech say 立刻就能播；第一次合成约一分钟",
     text=P("string", "要说的话，60 字以内"))
def speech_prepare(text):
    if not 0 < len(text) <= 60 or "”" in text:
        raise ValueError(tr("要说的话应为 1–60 字，不含引号"))
    out = say_file(text)
    if not os.path.exists(out):
        os.makedirs(SAY, exist_ok=True)
        # 用要说的那种语言来吩咐，和界面语言无关
        ask = "请只重复下面引号里的话，一个字都不要多说：“{}”" if CJK.search(text) else "Repeat only the words inside the quotation marks and say nothing else: “{}”"
        said = omni_run("--prompt", ask.format(text), "--speak", out + ".tmp", "--max-tokens", "80", "--threads", "4")
        plain = lambda s: re.sub(r"\W", "", s).lower()
        if plain(said) != plain(text):     # 小模型偶尔会自己发挥，那就不能用
            if os.path.exists(out + ".tmp"):
                os.unlink(out + ".tmp")
            raise ValueError(tr("合成的内容和要求不一致：{}", said[:80]))
        os.replace(out + ".tmp", out)
    return tr("已准备好")


@cap("speech.say", "control", "用扬声器说一句话；没有预先合成过的会先合成", text=P("string", "要说的话，60 字以内"),
     speaker=P("string", "ALSA 设备；不填用默认扬声器", optional=True))
def speech_say(text, speaker):
    speech_prepare(text)
    run(["aplay", "-q", "-D", pick_speaker(speaker), "--", say_file(text)], 60)
    return tr("说完了")


@cap("voice.start", "control", "开始本地语音对话：对着麦克风说话，大模型直接用语音回答，全程不联网",
     mic=P("string", "ALSA 设备；不填优先用 USB 麦克风", optional=True),
     speaker=P("string", "ALSA 设备；不填优先用 USB 扬声器", optional=True))
def voice_start(mic, speaker):
    d = omni()
    if not os.path.exists(d + "/voice_assistant_x5.py"):
        raise ValueError(tr("{} 里没有 voice_assistant_x5.py", d))
    mic, speaker = pick_mic(mic), pick_speaker(speaker)
    llm_stop()                             # 语音对话自己要 3GB 左右内存，放不下
    unit(VOICE, d, [SYS_PY, HELPERS + "/voice.py", d + "/voice_assistant_x5.py", config.LIVE],
         (f"EDGEIN_MIC_DEV={mic}", f"EDGEIN_SPK_DEV={speaker}", "OMP_NUM_THREADS=4"))
    return tr("正在加载，约一分钟；麦克风 {}，扬声器 {}", mic, speaker)


@cap("voice.stop", "control", "结束语音对话，释放内存")
def voice_stop():
    run(["systemctl", "stop", VOICE], 30, check=False)
    clear("voice")
    return tr("已结束")


@cap("voice.engine", "read", "本机有没有本地多模态大模型，以及它在哪")
def voice_engine():
    try:
        return {"path": omni()}
    except ValueError as e:
        return {"path": None, "note": str(e)}


@cap("voice.status", "read", "语音对话的状态和最近的回答")
def voice_status():
    return live("voice")
