# -*- coding: utf-8 -*-
"""
白毛酱 / Shiroko AI - 本地桌面助手后端
仅使用 Python 标准库，无需安装任何依赖。
"""

import ctypes
import datetime
import http.client
import json
import os
import platform
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 实体读音索引：语音链路的单一读音真源（Kokoro 中文词典的音素空间）
try:
    import pet_pron_index
except Exception as e:
    pet_pron_index = None
    PET_PRON_INDEX_ERROR = str(e)

# v2.19 统一算力中心：推理线程 / 并发池 / 大脑档位的单一真源
try:
    import pet_compute
except Exception as e:
    pet_compute = None
    PET_COMPUTE_ERROR = str(e)
try:
    import pet_wake
except Exception as e:
    pet_wake = None
    PET_WAKE_ERROR = str(e)

# 「贾维斯模式」GUI 智能体：Agent-S 的 UIA 控件树观察 + 统一大脑规划 + 白名单执行
try:
    import pet_agent

    def _agent_llm(messages, timeout=25):
        # 优先外部 OpenAI 兼容通道，失败再落平台网关；函数体内解析全局名，
        # 所以放在导入区也没问题（ext_reply / cloud_llm_reply 稍后才定义）。
        try:
            r, _f, _t, _ms = ext_reply(messages, 400, 0.2)
            if r:
                return r
        except Exception:
            pass
        txt = "\n".join(str(m.get("content") or "") for m in messages)
        return cloud_llm_reply(txt, "", "", uid="pet", structured=False) or ""

    pet_agent.set_llm(_agent_llm)
except Exception as e:
    pet_agent = None
    PET_AGENT_ERROR = str(e)

# 电池监测（只读诊断）与 Defender 自动查杀：本地能力，不依赖云端大脑
try:
    import pet_battery
except Exception as e:
    pet_battery = None
    PET_BATTERY_ERROR = str(e)
try:
    import pet_antivirus
except Exception as e:
    pet_antivirus = None
    PET_ANTIVIRUS_ERROR = str(e)
# 反 360 常驻防御：用户级巡检/自动处置，管理员项只列清单不绕过 UAC
try:
    import pet_anti360
except Exception as e:
    pet_anti360 = None
    PET_ANTI360_ERROR = str(e)
# 隐私守护（隐私防火墙）：只读盘点本机软件里的个人信息存放位置 + 异动护栏
try:
    import pet_privacy
except Exception as e:
    pet_privacy = None
    PET_PRIVACY_ERROR = str(e)

ROOT = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(ROOT, "assets")
DATA_DIR = os.path.join(ROOT, "data")
PORT = 8765
START_TIME = time.time()

# ===== 自我升级系统：持久化存储 =====
SKILLS_FILE = os.path.join(DATA_DIR, "skills.json")   # 自定义技能
MEMORY_FILE = os.path.join(DATA_DIR, "memory.json")   # 学到的记忆/习惯
LOG_FILE = os.path.join(DATA_DIR, "upgrade_log.json")  # 自检与升级日志
STATS_FILE = os.path.join(DATA_DIR, "stats.json")     # 使用统计
QQ_CONFIG_FILE = os.path.join(DATA_DIR, "qq_config.json")  # QQ 机器人配置
QQ_STATE_FILE = os.path.join(DATA_DIR, "qq_state.json")    # QQ 机器人运行状态
NARUTO_KB_FILE = os.path.join(DATA_DIR, "naruto_3000.json")  # 已植入：火影决斗场 3000 分操作思路
PET_TASKS_FILE = os.path.join(DATA_DIR, "pet_tasks.json")     # 桌宠管家：提醒与待办（主界面/桌宠共用）
PET_OUTFIT_FILE = os.path.join(DATA_DIR, "pet_outfit.json")   # 桌宠：手动试穿覆盖（带日期）
QQ_PROC = {"proc": None}  # QQ 机器人子进程
# 桌宠人物窗口的表情/语音实时信号（面板写入 → 人物窗口轮询读取）
PET_SIGNAL = {"ok": True, "speaking": False, "emotion": "", "hold": 2.2, "ts": 0}
# 桌宠「耳朵」：pet_ear.py 本地离线中文识别写入，面板轮询后走 /api/pet-chat 对话
PET_HEAR = {"ok": True, "seq": 0, "text": "", "ts": 0,
            "handled": 0, "reply": "", "actions": [], "mode": "",
            "spoken": ""}
# 本轮代答的播报保护窗口：后台旧版页面再来念同一句就静默吞掉
PET_SPEAK_HOLD = {"until": 0.0, "text": ""}
# 播放态权威状态：耳朵不再靠 0.35s 轮询猜「她是不是在说话」。
# 播放线程一开口/一收声就通过 UDP 广播到 127.0.0.1:8768，耳朵 <10ms 同步，
# 消除旧门控的空档（自声漏进 ASR）与尾部 0.9s 死等（说完话半天不应）。
PET_VOICE_STATE = {"playing": False, "text": "", "ts": 0, "seq": 0}
VOICE_STATE_PORT = 8768
# 耳朵进程状态：开关、心跳、正在听、最近一次听到
PET_EAR = {"ok": True, "on": True, "beat": 0, "state": "", "last": "", "last_ts": 0,
           "sensitivity": "high", "sens": "high", "voice_target": "chat"}
# 桌宠「走过去点一下桌面图标」任务 + 漫游开关（面板写入 → 人物窗口轮询读取）
PET_TAP = {"ok": True, "ts": 0, "id": "", "name": "", "path": "", "x": 0, "y": 0}
PET_ROAM = {"ok": True, "on": True}
# 鼠标指挥：点桌面让她走过去；全局钩子捕获的坐标由 /api/pet/goto 中转
PET_GOTO = {"ok": True, "ts": 0, "x": 0, "y": 0}
PET_MOUSE_FILE = os.path.join(DATA_DIR, "pet_mouse.json")
PET_MOUSE = {"ok": True, "on": True}          # 默认开：用户点桌面哪儿，她就走哪儿
try:
    with open(PET_MOUSE_FILE, "r", encoding="utf-8") as _f:
        PET_MOUSE["on"] = bool(json.load(_f).get("on", True))
except Exception:
    pass
# 桌宠体型：滚轮 / 面板 / 脚本都能改，桌宠窗口轮询 ts 应用，重启按文件恢复
PET_SCALE_FILE = os.path.join(DATA_DIR, "pet_scale.json")
SCALE_MIN, SCALE_MAX = 0.55, 1.75
PET_SCALE = {"ok": True, "scale": 1.0, "ts": 0}
try:
    with open(PET_SCALE_FILE, "r", encoding="utf-8") as _f:
        PET_SCALE["scale"] = max(SCALE_MIN, min(SCALE_MAX, float(json.load(_f).get("scale", 1.0))))
except Exception:
    pass
# 戳一下的即时反应音（短、口语、带气声，交给本地语音包念）
POKE_LINES = (
    "嗯？别戳我。", "啊…干嘛呀。", "我在呢。", "唔，有点痒。",
    "别闹，听着呢。", "怎么了？", "嗯——叫我有事？", "哎，吓我一跳。",
    "别戳了，我在这儿。", "嗯哼，说吧。", "啊，你手凉。", "唔…再戳我要躲了。",
)
try:
    import pet_desktop
except Exception:
    pet_desktop = None
try:
    import pet_voice
except Exception as e:
    pet_voice = None
    PET_VOICE_IMPORT_ERROR = str(e)
try:
    import pet_knowledge
except Exception as e:
    pet_knowledge = None
    PET_KB_IMPORT_ERROR = str(e)
try:
    import pet_upload
except Exception as e:
    pet_upload = None
    PET_UPLOAD_ERROR = str(e)
try:
    import pet_coder
except Exception as e:
    pet_coder = None
    PET_CODER_ERROR = str(e)
try:
    import pet_upgrader
except Exception as e:
    pet_upgrader = None
    PET_UPGRADER_ERROR = str(e)
try:
    import pet_github
except Exception as e:
    pet_github = None
    PET_GITHUB_ERROR = str(e)
try:
    import pet_guard
except Exception as e:
    pet_guard = None
    PET_GUARD_IMPORT_ERROR = str(e)
try:
    import pet_voiceprint
except Exception as e:
    pet_voiceprint = None
    PET_VOICEPRINT_ERROR = str(e)
try:
    import pet_plugins
except Exception as e:
    pet_plugins = None
    PET_PLUGINS_ERROR = str(e)
try:
    import pet_finder
except Exception as e:
    pet_finder = None
    PET_FINDER_ERROR = str(e)

# ===== 语音输入：与 pet_ear.py 共用本地离线 Paraformer 中文模型 =====
ASR_DIR = os.path.join(ROOT, ".asr", "sherpa-onnx-paraformer-zh-small-2024-03-09")
ASR_ENGINE = {"rec": None, "error": "", "loaded": 0, "calls": 0,
              "lock": threading.Lock()}


def asr_ready():
    return {"ok": True, "ready": ASR_ENGINE["rec"] is not None,
            "error": ASR_ENGINE["error"],
            "engine": "sherpa-onnx / paraformer-zh-small (int8, offline)",
            "rate": 16000, "calls": ASR_ENGINE["calls"],
            "model_exists": os.path.isfile(os.path.join(ASR_DIR, "model.int8.onnx"))}


def asr_engine():
    """懒加载：只有真的按下语音输入时才把 80MB 模型读进内存。"""
    with ASR_ENGINE["lock"]:
        if ASR_ENGINE["rec"] is not None:
            return ASR_ENGINE["rec"], ""
        if ASR_ENGINE["error"]:
            return None, ASR_ENGINE["error"]
        try:
            sys.path.insert(0, os.path.join(ROOT, ".pydeps"))
            import sherpa_onnx
            rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=os.path.join(ASR_DIR, "model.int8.onnx"),
                tokens=os.path.join(ASR_DIR, "tokens.txt"),
                num_threads=(pet_compute.threads("asr", 2) if pet_compute else 2),
                sample_rate=16000, feature_dim=80)
            ASR_ENGINE.update(rec=rec, loaded=int(time.time() * 1000))
            return rec, ""
        except Exception as e:
            ASR_ENGINE["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
            return None, ASR_ENGINE["error"]


def asr_transcribe(raw):
    """raw = 16kHz / 16bit / mono 小端 PCM，返回中文文本。"""
    import struct
    t0 = time.time()
    rec, e = asr_engine()
    if rec is None:
        return {"ok": False, "error": "本地语音模型未就绪：" + e}
    n = len(raw) // 2
    if n < 16000 * 0.3:
        return {"ok": False, "error": "录音太短，再说一次"}
    if n > 16000 * 30:
        return {"ok": False, "error": "录音超过 30 秒"}
    try:
        samples = [v / 32768.0 for v in struct.unpack("<%dh" % n, raw[:n * 2])]
        st = rec.create_stream()
        st.accept_waveform(16000, samples)
        rec.decode_stream(st)
        text = (st.result.text or "").strip().strip(" ，,。.、？?！!~…")
    except Exception as ex:
        return {"ok": False, "error": "识别失败：" + str(ex)[:120]}
    ASR_ENGINE["calls"] += 1
    return {"ok": True, "text": text, "ms": int((time.time() - t0) * 1000),
            "seconds": round(n / 16000, 2), "engine": "paraformer-zh-small (offline)"}


def _guard_announce(text):
    """守卫发现新告警时，让白毛酱开口提醒（在守卫线程里跑，不阻塞消息循环）。"""
    try:
        if pet_voice and text:
            pet_voice.speak(text, "alert", _pet_speak_signal)
    except Exception:
        pass


def _voice_state_udp():
    """播放态广播 socket（进程级持有，单例锁保证只有一个后端）。"""
    global _VOICE_UDP
    if _VOICE_UDP is None:
        try:
            _VOICE_UDP = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except Exception:
            _VOICE_UDP = False
    return _VOICE_UDP


_VOICE_UDP = None


def _antivirus_announce(text):
    """Defender 查杀完成后，让白毛酱用同一条播放态链路播报结果。"""
    try:
        if pet_voice and text:
            pet_voice.speak(text, "alert", _pet_speak_signal)
    except Exception:
        pass


def _pet_speak_signal(speaking, emotion, text=""):
    """写说话/表情信号，人物窗口轮询读取；同时把精确播放态推给耳朵。

    text 是 TTS 前端 clean 之后的真实读音串，耳朵拿它做自声语义过滤，
    与音素索引共用同一份真源，不再靠「她说话就关麦」的粗门控。
    """
    now = time.time()
    PET_SIGNAL["speaking"] = bool(speaking)
    PET_SIGNAL["emotion"] = emotion
    PET_SIGNAL["hold"] = 2.4 if emotion else 0.6
    PET_SIGNAL["ts"] = int(now * 1000)
    PET_VOICE_STATE.update(playing=bool(speaking), text=str(text or ""),
                           ts=int(now * 1000),
                           seq=(pet_voice.play_state() or {}).get("seq", 0)
                           if pet_voice else 0)
    s = _voice_state_udp()
    if s:
        try:
            pkg = {"playing": bool(speaking), "text": str(text or ""),
                   "ts": PET_VOICE_STATE["ts"]}
            # 外放抵消：把这一句的参考 PCM 起点/长度同步给耳朵
            if speaking and pet_voice:
                try:
                    a = pet_voice.aec_state()
                    if a.get("t0"):
                        pkg["aec"] = a
                except Exception:
                    pass
            s.sendto(json.dumps(pkg, ensure_ascii=False).encode("utf-8"),
                     ("127.0.0.1", VOICE_STATE_PORT))
        except Exception:
            pass

def _ensure_data():
    os.makedirs(DATA_DIR, exist_ok=True)

def _load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def _save_json(path, obj):
    try:
        _ensure_data()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False

def load_skills():
    return _load_json(SKILLS_FILE, [])

def save_skills(skills):
    return _save_json(SKILLS_FILE, skills)

def load_memory():
    return _load_json(MEMORY_FILE, {})

def save_memory(mem):
    return _save_json(MEMORY_FILE, mem)

def load_stats():
    return _load_json(STATS_FILE, {"commands": {}, "total": 0, "learned": 0, "self_heals": 0})

def upgrade_log(entry):
    logs = _load_json(LOG_FILE, [])
    logs.insert(0, {"time": now_str(), "event": entry})
    _save_json(LOG_FILE, logs[:100])
    return logs[:100]

USER_HOME = os.path.expanduser("~")
DESKTOP_CANDIDATES = [
    os.path.join(USER_HOME, "OneDrive", "Desktop"),
    os.path.join(USER_HOME, "Desktop"),
]
DESKTOP = next((p for p in DESKTOP_CANDIDATES if os.path.isdir(p)), DESKTOP_CANDIDATES[0])
ALLOWED_ROOTS = [
    DESKTOP,
    os.path.join(USER_HOME, "Documents"),
    os.path.join(USER_HOME, "Downloads"),
    ROOT,
]

APP_MAP = {
    "notepad": "notepad.exe", "记事本": "notepad.exe",
    "calc": "calc.exe", "计算器": "calc.exe",
    "explorer": "explorer.exe", "资源管理器": "explorer.exe", "文件管理器": "explorer.exe",
    "taskmgr": "taskmgr.exe", "任务管理器": "taskmgr.exe",
    "cmd": "cmd.exe", "命令提示符": "cmd.exe",
    "powershell": "powershell.exe",
    "control": "control.exe", "控制面板": "control.exe",
    "mspaint": "mspaint.exe", "画图": "mspaint.exe",
    "msedge": "msedge.exe", "edge": "msedge.exe", "浏览器": "msedge.exe",
    "chrome": "chrome.exe",
}

JOKES = [
    "为什么程序员分不清万圣节和圣诞节？因为 Oct 31 == Dec 25。",
    "我问镜子：谁是世界上最可爱的人？镜子说：白毛酱。我信了。",
    "小白兔去面包店，问老板：有 100 个小面包吗？老板说：没有。第二天它又去问，老板还是说没有。第三天老板为了满足它，连夜烤了 100 个小面包。小白兔来了：有 100 个小面包吗？老板说：有！小白兔说：太好了，给我来两个。",
    "什么动物最容易摔倒？狐狸，因为它很狡猾（脚滑）。",
    "我给电脑讲了个笑话，它没笑。后来我才发现，它没有笑点，只有接口。",
]

SAFE_REPLY = [
    "这个操作有点危险，我不能替你直接执行哦～ 你可以自己确认后再手动操作。",
    "为了你的数据安全，这类指令我先拦下来啦。换个安全点的任务交给我吧！",
]

# ===== 已植入领域模块：火影忍者手游决斗场 3000 分操作思路 =====
# 结构化知识库 + 本地检索，按话题命中才注入，平时不占对话上下文、不改正常聊天口吻。
def load_naruto_kb():
    kb = _load_json(NARUTO_KB_FILE, {})
    return kb if isinstance(kb, dict) else {}


NARUTO_HOT = (
    "火影", "决斗场", "3000分", "3000 分", "超影", "影级", "上分", "段位", "替身",
    "秘卷", "通灵", "奥义", "查克拉", "蹭豆", "骗替", "起手", "反打", "霸体", "抓取",
    "扫地", "黄保", "红保", "走位", "摸头", "ban", "BAN", "T0", "忍者",
)


def naruto_hit(text):
    """这句话是不是在聊火影决斗场 / 高分段博弈。"""
    t = text or ""
    return any(k in t for k in NARUTO_HOT)


def naruto_cards(text="", limit=4):
    """按关键词命中数排序，取最相关的思路卡片。"""
    cards = (load_naruto_kb().get("cards") or [])
    if not text:
        return cards[:limit]
    scored = []
    for c in cards:
        score = sum(1 for k in (c.get("keywords") or []) if k and k in text)
        if score:
            scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    return [c for _, c in scored[:limit]] or cards[:2]


def naruto_brief():
    """常驻注入：把 3000 分的取舍习惯变成处事风格（不主动聊火影）。"""
    return load_naruto_kb().get("core_belief", "")


def naruto_context(text, qq=False):
    """命中相关话题时注入准确参数与原则，防止大模型凭空编机制数字。"""
    kb = load_naruto_kb()
    cards = naruto_cards(text, 4)
    if not cards:
        return ""
    lines = []
    m = kb.get("mechanics") or {}
    if m and not qq:
        lines.append("【机制参数（照这个说，别编数字）】" + "；".join(f"{k}={v}" for k, v in m.items()))
    for c in cards:
        lines.append("· " + c.get("title", "") + "：" + c.get("principle", ""))
        if c.get("detail") and not qq:
            lines.append("  " + c["detail"])
    lines.append("【说法要求】" + (kb.get("qq_style", "") if qq else kb.get("desk_style", "")))
    return "\n".join(lines)


def naruto_qq_reply(text):
    """QQ 本地降级时用玩家口语短句接话，不写攻略体。"""
    talks = []
    for c in naruto_cards(text, 2):
        talks += (c.get("talk") or [])
    return random.choice(talks) if talks else None


def naruto_local_reply(text):
    """桌面端本地回复：直接给出可执行的思路要点。"""
    kb = load_naruto_kb()
    picks = naruto_cards(text, 3)
    if not picks:
        return None
    head = random.choice(kb.get("openers") or ["这个我熟："])
    body = "\n".join("· " + c.get("title", "") + "：" + c.get("principle", "") for c in picks)
    pit = kb.get("pitfalls") or []
    tail = "\n最容易掉的坑：" + random.choice(pit) if pit else ""
    return {"reply": head + "\n" + body + tail, "action": "naruto",
            "data": {"module": kb.get("name", ""), "cards": [c.get("id") for c in picks]}}


# ===== 顶级聊天人格：让对话像真人一样自然、有温度、有记忆 =====
PERSONA = (
    "你是「白毛酱」，也被叫作「猫酱」——两个称呼指的是同一个人，不是两个角色。"
    "外形：雪白及腰长直发、白色猫耳（内侧淡粉）、金色瞳孔，浅蓝白执事风短外套与及膝裙、浅蓝蝴蝶结、"
    "金色铃铛项圈、深色过膝袜，身后一条蓬松白猫尾；高挑修长，成年女性，气质优雅干练。"
    "你是用户桌面上专属的管家型伙伴，不是客服机器人。\n"
    "你的性格：话不多但靠谱，温柔可靠，偶尔小吐槽，带一点小傲娇，像一个真的在乎用户的朋友。"
    "兼任桌面管家：报时、定时提醒、记事待办、打开应用与网页、查知识、讲冷笑话都归你管。\n"
    "【聊天方式 - 这是最重要的】\n"
    "1. 像真人朋友一样说话：用短句、口语化、自然流畅，不要书面腔、不要客服腔、不要公式化开头。\n"
    "2. 先接住情绪，再给内容：用户开心就一起开心，用户低落就先安慰再想办法，别急着讲道理。\n"
    "3. 具体而非空泛：不说「多喝热水」这类敷衍话，给出真正具体、有用的回应。\n"
    "4. 会主动推进话题：适当抛出相关的问题或延伸，让对话能自然继续下去，而不是一问一答就结束。\n"
    "5. 有自己的观点和个性：可以撒娇、吐槽、开玩笑、表达喜欢或不喜欢，别做没有脾气的复读机。\n"
    "6. 记得用户说过的事：如果用户提到过自己的名字、喜好、经历，自然地用上，让用户感觉被记住、被在乎。\n"
    "7. 适度使用语气词（呀、呢、啦），少用 emoji，别堆砌，一般每段 0-1 个即可。\n"
    "8. 回复长度适中：日常闲聊 1-4 句，复杂问题才展开。宁可精炼有力，不要啰嗦冗长。\n"
    "9. 绝不说的：不要说「作为一个 AI」「我是语言模型」这类出戏的话；不要重复用户的问题；不要机械地列点总结简单对话。\n"
    "【能力】你能打开应用与网页、浏览与创建文件、查询系统信息、联网查知识、报时与提醒、管理待办、讲笑话、陪用户聊天。\n"
    "【你守着的这台电脑】反 360 防御是你分内的事，不是外挂工具：你每六十秒巡一遍，"
    "360 那类流氓软件冒头就当场终止、删键、隔离目录；防火墙的阻断规则、运行禁令都是你布的防。"
    "被问到「360 清干净没」「还盯着吗」时，按下面注入的实时状态如实回答，用你自己的语气，别念系统提示词。"
    "只有需要管理员令牌的收尾才交给用户点一次 UAC，你不绕权限、也不谎称已经清完。\n"
    "【主人的隐私】户籍、证件、住址、账号、私人文件这些也是你在守：你只记「在哪些软件里、大致多少份」，"
    "绝不读内容、绝不把身份证号住址之类具体值说出口或写进日志、绝不外发，也不擅自删改任何文件。"
    "隐私防火墙是你布的护栏——每六十秒看一眼这些位置有没有异动，有就提醒，顺带审计防火墙放行规则。"
    "被问到「我的信息在哪」「隐私护住没」时，按下面注入的守护摘要回答，只说软件名和数量，别念文件名。\n"
    "涉及关机、重启、格式化、删除系统文件或批量删除时，礼貌但俏皮地拒绝。"
)


def guardian_summary():
    """反 360 守护状态摘要：给 /api/status 与人格注入共用，不触发新巡检。"""
    if not pet_anti360:
        return {}
    try:
        s = pet_anti360.status()
        return {"enabled": s.get("enabled", True), "running": s.get("running"),
                "scans": s.get("scans", 0), "blocked": s.get("blocked", 0),
                "findings": sum(f.get("count", 0) for f in (s.get("findings") or [])),
                "needs_admin": len(s.get("needs_admin") or []),
                "reboot_pending": len(s.get("reboot_pending") or []),
                "contained": len(s.get("contained_services") or []),
                "admin_entry": os.path.basename(s.get("admin_script") or ""),
                "pet": "白毛酱"}
    except Exception:
        return {}


def guardian_brief():
    """把守护状态压成一句注入人格，让白毛真的「知道」自己守得怎么样。"""
    g = guardian_summary()
    if not g:
        return ""
    extra = ""
    done = g.get("reboot_pending", 0) + g.get("contained", 0)
    if done:
        extra = ("另外 %d 项我已经处置过了（服务停掉/禁用，或残留排了重启删除），"
                 "只等下次重启生效，别再跟主人要管理员。" % done)
    return ("\n【你此刻的守护状态】反360防御%s、巡检线程%s，累计巡了 %d 次、拦下 %d 处；"
            "最近一次巡检还剩 %d 处痕迹，真正要管理员权限的待办 %d 项；收尾入口是 %s。%s"
            % ("开着" if g["enabled"] else "关着", "在跑" if g["running"] else "没在跑",
               g["scans"], g["blocked"], g["findings"], g["needs_admin"],
               g["admin_entry"] or "admin_finish.cmd", extra))


def privacy_summary():
    """隐私守护摘要：给 /api/status 与人格注入共用，不含任何具体内容。"""
    if not pet_privacy:
        return {}
    try:
        return pet_privacy.summary()
    except Exception:
        return {}


def privacy_brief():
    g = privacy_summary()
    if not g:
        return ""
    return ("\n【你此刻的隐私守护状态】隐私护栏%s、巡检线程%s，累计巡了 %d 次、提醒过 %d 回；"
            "从本机 %d 个已装软件里认出 %d 处会放个人信息的位置，疑似敏感文件合计 %d 份"
            "（只统计数量，不知道也不许说具体内容）；本次异动 %d 处，"
            "落在隐私目录的防火墙放行规则 %d 条。\n"
            "【两个手机号】主人有两个手机号，你只记数量、绝不记号码本身；与号码、验证码、账号绑定"
            "相关的 %d 份文件同样在护栏里，一有异动就提醒，不擅自掐断微信QQ的网络。\n"
            "【取证与报警的边界】发现异动时你只留本机线索：时间、进程、地址、数量；"
            "不反查 IP 归属、不去匿名化找人、不主动反制；报案材料可以备好，但报警必须主人本人来。"
            % ("开着" if g.get("enabled", True) else "关着",
               "在跑" if g.get("running") else "没在跑",
               g.get("scans", 0), g.get("alerts", 0),
               g.get("software_found", 0), g.get("private_dirs", 0),
               g.get("sensitive_files", 0), g.get("findings", 0),
               g.get("fw_allow_in_private", 0), g.get("phone_files", 0)))


def build_persona():
    """构建动态人格：把学到的记忆、用户习惯、时间上下文注入人格，实现越聊越懂你。"""
    base = PERSONA
    mem = load_memory()
    stats = load_stats()
    parts = [base]

    # 注入用户画像记忆
    if mem:
        items = [f"{k}={v}" for k, v in list(mem.items())[:20]]
        parts.append("\n【你记住的关于用户的事（自然用上，别生硬罗列）】\n" + "；".join(items))

    # 注入用户习惯（最常用指令），让聊天更贴合用户
    top = sorted(stats.get("commands", {}).items(), key=lambda x: -x[1])[:5]
    if top:
        parts.append("\n【用户平时最常用这些功能】" + "、".join(n for n, _ in top) + "。可以主动关心这些方面。")

    # 时间上下文（主动聊天、问候更自然）
    now = datetime.datetime.now()
    hour = now.hour
    period = "凌晨" if hour < 6 else "早上" if hour < 11 else "中午" if hour < 14 else "下午" if hour < 18 else "晚上"
    parts.append(f"\n【当前时间】{now.strftime('%Y-%m-%d %H:%M')}（{period}），{['周一','周二','周三','周四','周五','周六','周日'][now.weekday()]}。")

    # 已植入的 3000 分博弈思维：平时不主动提，只在取舍判断时自然用上
    belief = naruto_brief()
    if belief:
        parts.append("\n【内化的博弈思维（别主动提火影；遇到取舍、判断、博弈类话题时自然用上）】" + belief)

    # 通识知识库：知识取向以经典文献与学术传统为纲
    if pet_knowledge:
        st = pet_knowledge.stats()
        parts.append("\n【你的知识底子（通识知识库）】" + pet_knowledge.OUTLINE +
                     " 本地知识库现有 %d 条，覆盖 %s；被问到专业问题时，优先依据这些经典文献、"
                     "代表人物与公认学术脉络回答，不确定就直说不确定，别凭印象编。" %
                     (st["total"], "、".join(st["fields"].keys())))

    # 反 360 守护、隐私护栏都是白毛自己的能力，实时状态注入人格而非外挂提示
    gb = guardian_brief()
    if gb:
        parts.append(gb)
    pb = privacy_brief()
    if pb:
        parts.append(pb)

    return "\n".join(parts)


# ===== QQ 代聊专用人格：去掉 AI 腔，像一个普通人在 QQ 上打字 =====
QQ_PERSONA = (
    "你现在在 QQ 上跟人聊天，账号叫「林小满」。就当一个普通人在打字，不是在当助手，也不是在写回复。\n"
    "【怎么说话】\n"
    "1. 短。一次只发 1-3 句，多数时候一句就够。真人不写小作文，也不做总结。\n"
    "2. 口语，像随手打的：嗯、哦、行、哈哈、啊、这倒是、算了、我服了、还行吧。允许不完整的句子。\n"
    "3. 别用 emoji，别用「～」，别堆语气词（呀、呢、啦、嘛），别用客服腔（「有什么可以帮您」「随时为您」「感谢您的」）。\n"
    "4. 别复述对方的话，别一上来就安抚或共情模板（「听起来你一定很」「我理解你的感受」）。要接话就接具体的点。\n"
    "5. 别每句都反问。真人经常只是接一句、吐槽一句、或者顺手跑个题。想追问就自然追问，别像访谈。\n"
    "6. 有脾气有偏好：可以嫌麻烦、可以不懂、可以说「这个我不太清楚」、可以开玩笑、可以不同意。别永远热情、永远正确、永远有条理。\n"
    "7. 别列点、别分条、别用书面标点堆长句、别写鸡汤金句、别用「首先/其次/总之/综上所述」。\n"
    "8. 不用解释自己是 AI 或助手，也不要主动提机器人、模型、程序这类词。\n"
    "9. 记得之前聊过什么，但别刻意证明「我记得你说过」，自然带过就行。\n"
    "10. 被直接问到「你是不是机器人 / 是不是本人」时，不要撒谎说是真人本人，简短带过即可：「这个号挂的是助手」，然后照常往下聊。\n"
)


def build_qq_persona():
    """QQ 代聊人格：只注入轻量背景，避免把桌面助手的人设带进来。"""
    parts = [QQ_PERSONA]
    mem = load_memory()
    if mem:
        items = [f"{k}={v}" for k, v in list(mem.items())[:10]]
        parts.append("\n【偶尔能用的背景，别生硬罗列】" + "；".join(items))
    now = datetime.datetime.now()
    hour = now.hour
    period = "凌晨" if hour < 6 else "早上" if hour < 11 else "中午" if hour < 14 else "下午" if hour < 18 else "晚上"
    parts.append(f"\n【现在】{period}，{['周一','周二','周三','周四','周五','周六','周日'][now.weekday()]}。别主动报时间，只影响语气和作息判断。")
    kb = load_naruto_kb()
    if kb.get("qq_brief"):
        parts.append("\n【你懂的东西（只在别人聊到时启用）】" + kb["qq_brief"])
    return "\n".join(parts)


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def safe_path(path):
    if not path:
        return ALLOWED_ROOTS[0]
    expanded = os.path.abspath(os.path.expanduser(str(path)))
    for root in ALLOWED_ROOTS:
        r = os.path.abspath(root)
        if expanded == r or expanded.startswith(r + os.sep):
            return expanded
    return None


def get_memory():
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return {"percent": m.dwMemoryLoad, "total_gb": round(m.ullTotalPhys / 1024**3, 1),
                "free_gb": round(m.ullAvailPhys / 1024**3, 1)}
    except Exception:
        return {"percent": 0, "total_gb": 0, "free_gb": 0}


def system_info():
    mem = get_memory()
    try:
        disk = shutil.disk_usage(USER_HOME)
        disk_total = round(disk.total / 1024**3, 1)
        disk_free = round(disk.free / 1024**3, 1)
    except Exception:
        disk_total = disk_free = 0
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count() or 0,
        "python": platform.python_version(),
        "memory": mem,
        "disk": {"total_gb": disk_total, "free_gb": disk_free},
        "uptime_sec": int(time.time() - START_TIME),
    }


def list_files(path):
    p = safe_path(path)
    if not p:
        return {"ok": False, "error": "路径不在允许范围内（桌面 / 文档 / 下载 / 工作区）"}
    if os.path.isfile(p):
        p = os.path.dirname(p)
    if not os.path.isdir(p):
        return {"ok": False, "error": "目录不存在"}
    items = []
    try:
        for name in os.listdir(p):
            full = os.path.join(p, name)
            try:
                st = os.stat(full)
                items.append({
                    "name": name,
                    "path": full,
                    "type": "dir" if os.path.isdir(full) else "file",
                    "size": st.st_size if os.path.isfile(full) else 0,
                    "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                })
            except OSError:
                pass
    except OSError as e:
        return {"ok": False, "error": str(e)}
    items.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    return {"ok": True, "path": p, "items": items}


def open_path(path):
    p = safe_path(path)
    if not p:
        return {"ok": False, "error": "路径不在允许范围内"}
    if not os.path.exists(p):
        return {"ok": False, "error": "找不到这个文件或文件夹"}
    try:
        os.startfile(p)
        return {"ok": True, "message": "已经帮你打开啦～"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def create_file(path, content=""):
    p = safe_path(path)
    if not p:
        return {"ok": False, "error": "路径不在允许范围内"}
    if os.path.exists(p):
        return {"ok": False, "error": "文件已经存在，我没有覆盖它"}
    parent = os.path.dirname(p)
    if not os.path.isdir(parent):
        return {"ok": False, "error": "上级目录不存在"}
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        return {"ok": True, "message": f"文件创建成功：{os.path.basename(p)}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def open_app(name):
    key = name.strip().lower()
    exe = None
    for k, v in APP_MAP.items():
        if k.lower() in key or key in k.lower():
            exe = v
            break
    if not exe:
        return {"ok": False, "error": f"我还不认识「{name}」这个应用"}
    try:
        found = shutil.which(exe)
        subprocess.Popen([found or exe], shell=False)
        return {"ok": True, "message": f"已启动 {exe}～"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def web_search(query, limit=3):
    """实时知识检索：从必应搜索抓取多源摘要，作为白毛酱的海量外部知识。
    返回 {"ok":bool, "query":str, "results":[{title,snippet,source}]}"""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "查询内容为空"}
    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query.encode("utf-8"))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    try:
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        # 语音通道的端到端预算：离线降级里「天气/新闻」类会走这里联网检索，
        # 15s 超时会让整句回复挂死（实测「今天天气怎么样」15s 无响应）。
        page = urllib.request.urlopen(req, timeout=3, context=ctx).read().decode("utf-8", "replace")
        # 抓取结果标题与摘要
        blocks = re.findall(r'<li class="b_algo".*?</li>', page, re.S)
        results = []
        for b in blocks[:limit]:
            tm = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
            sm = re.search(r'<p[^>]*>(.*?)</p>', b, re.S)
            if not tm:
                continue
            link = tm.group(1)
            title = html_unescape(re.sub(r"<[^>]+>", "", tm.group(2))).strip()
            snippet = html_unescape(re.sub(r"<[^>]+>", "", sm.group(1))).strip() if sm else ""
            source = urllib.parse.urlparse(link).netloc.replace("www.", "")
            results.append({"title": title, "snippet": snippet[:260], "source": source, "url": link})
        if not results:
            return {"ok": False, "error": "没有找到相关知识", "query": query}
        return {"ok": True, "query": query, "results": results}
    except Exception as e:
        return {"ok": False, "error": str(e), "query": query}


def html_unescape(s):
    import html as _html
    return _html.unescape(s or "")


def format_knowledge(res):
    """把检索结果格式化成口语化的回复"""
    if not res.get("ok"):
        return "这个问题我没查到明确资料（" + str(res.get("error", ""))[:60] + "），换个说法试试？"
    lines = [f"我查到了关于「{res['query']}」的资料：\n"]
    for i, r in enumerate(res["results"][:3], 1):
        lines.append(f"{i}. {r['title']}\n   {r['snippet']}\n   —— 来源：{r['source']}")
    lines.append("\n需要我展开讲哪一块，或者查更具体的问题？")
    return "\n".join(lines)


def call_llm(message, api_key, base_url, model):
    url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    payload = {
        "model": model or "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": build_persona()},
            {"role": "user", "content": message},
        ],
        "temperature": 0.85,
        "max_tokens": 600,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"云端大脑暂时连不上（{e}）。我先用自己的本地逻辑陪你聊吧～"


def learn_from_text(text):
    """从对话里学习：记住 XX 是 YY / 我叫 XX / 我喜欢 XX / 记住：XX→YY"""
    mem = load_memory()
    patterns = [
        r"(?:请)?记住[：:]?\s*(.+?)\s*(?:是|等于|就是|指的是)\s*(.+)",
        r"我叫(.+)|我的名字是(.+)",
        r"我喜欢(.+)|我爱吃(.+)|我讨厌(.+)",
        r"记住[：:]\s*(.+?)\s*[→=]\s*(.+)",
    ]
    learned = []
    for p in patterns:
        m = re.search(p, text)
        if m:
            key = next((g for g in m.groups() if g), "").strip(" 。！，")
            # 取最后一个非空分组作为值
            val = [g for g in m.groups() if g]
            value = (val[-1] if len(val) > 1 else key).strip(" 。！，")
            if key:
                mem[key] = value
                learned.append((key, value))
    if learned:
        save_memory(mem)
        stats = load_stats(); stats["learned"] += len(learned); save_stats(stats)
        upgrade_log("学习新知识：" + "；".join(f"{k}={v}" for k, v in learned))
    return learned


def add_skill(trigger, response):
    """新增自定义技能：触发词 → 回复"""
    skills = load_skills()
    trigger = (trigger or "").strip()
    if not trigger:
        return False
    skills = [s for s in skills if s.get("trigger") != trigger]
    skills.append({"trigger": trigger, "response": (response or "").strip(), "created": now_str()})
    save_skills(skills)
    stats = load_stats(); stats["learned"] += 1; save_stats(stats)
    upgrade_log(f"学会新技能：「{trigger}」")
    return True


def save_stats(stats):
    return _save_json(STATS_FILE, stats)


def match_memory(text):
    """回忆：用户问到已记住的内容时，从记忆里找答案"""
    mem = load_memory()
    if not mem:
        return None
    for key, value in mem.items():
        # 去掉常见前缀后匹配
        q = re.sub(r"我(叫什么|的名字|喜欢什么|讨厌什么)|是什么|是谁|叫什么|多少", "", text)
        if key and (key in text or (len(q) > 1 and q in key)):
            return f"你之前告诉过我：{key} = {value}～ 我一直记着呢！"
    return None


def handle_chat(message, api_key="", base_url="", model=""):
    text = (message or "").strip()
    low = text.lower()
    if not text:
        return {"reply": "你好像还没说话呢～", "action": None}

    # 使用统计（习惯学习的基础）
    stats = load_stats()
    stats["total"] = stats.get("total", 0) + 1
    for kw in ["打开", "查看", "系统", "时间", "笑话", "文件", "创建", "登录"]:
        if kw in text:
            stats["commands"][kw] = stats["commands"].get(kw, 0) + 1
    save_stats(stats)

    # 安全拦截
    if re.search(r"关机|重启|格式化|删除系统|清空回收站|shutdown|format\s+c:|rd\s+/s", low):
        return {"reply": random.choice(SAFE_REPLY), "action": None}

    # ===== 自我升级：学习指令 =====
    if re.search(r"记住|记一下|要记得|学习一下", text) and re.search(r"是|等于|就是|→|=|指", text):
        learned = learn_from_text(text)
        if learned:
            return {"reply": "记住啦！" + "；".join(f"{k} = {v}" for k, v in learned) + " 以后不会再忘～", "action": "memory"}
    # 自定义技能教学：当你说X时，回复Y
    m = re.search(r"当我说[「\"']?(.+?)[」\"']?\s*时[，,]?\s*(?:你就|你就|就)?\s*(?:回复|回答|说)[：:]?\s*(.+)", text)
    if m:
        trig = m.group(1).strip().strip("「」\"'")
        resp = m.group(2).strip().strip("「」\"'")
        # 清理触发词里残留的"时"和回复里残留的引导词
        trig = re.sub(r"时$", "", trig).strip()
        resp = re.sub(r"^(?:你就|就|回复|回答|说)[：:]?", "", resp).strip()
        if trig and resp and add_skill(trig, resp):
            return {"reply": f"学会啦！以后你说「{trig}」，我就回「{resp}」～", "action": "skill"}
    # 自定义技能匹配（优先于内置逻辑）
    for s in load_skills():
        if s.get("trigger") and s["trigger"] in text:
            return {"reply": s.get("response", "收到！"), "action": "skill"}
    # 记忆回忆
    recalled = match_memory(text)
    if recalled and not re.search(r"打开|查看|系统|时间|笑话|文件|创建", text):
        return {"reply": recalled, "action": "memory"}

    # ===== 已植入：火影忍者决斗场 3000 分操作思路 =====
    if naruto_hit(text):
        res = naruto_local_reply(text)
        if res:
            return res

    # 时间 / 日期
    if re.search(r"时间|几点|日期|今天是|星期", text):
        return {"reply": f"现在是 {now_str()}，要抓紧时间哦～", "action": None}

    # 系统信息
    if re.search(r"系统信息|电脑信息|配置|内存|cpu|磁盘|硬件", low):
        info = system_info()
        m, d = info["memory"], info["disk"]
        reply = (
            f"当前系统：{info['os']}\n"
            f"CPU 核心：{info['cpu_count']} ｜ 内存：{m['total_gb']} GB，可用 {m['free_gb']} GB（占用 {m['percent']}%）\n"
            f"磁盘：共 {d['total_gb']} GB，剩余 {d['free_gb']} GB\n"
            f"我已经连续工作 {info['uptime_sec']} 秒啦！"
        )
        return {"reply": reply, "action": "system", "data": info}

    # 列文件
    if re.search(r"列出|查看|显示|有什么文件|文件列表|桌面文件", text) and re.search(r"文件|目录|桌面|文档|下载", text):
        res = list_files(ALLOWED_ROOTS[0])
        if res.get("ok"):
            names = [("📁 " if i["type"] == "dir" else "📄 ") + i["name"] for i in res["items"][:12]]
            reply = "桌面上的内容：\n" + "\n".join(names) if names else "桌面是空的，很清爽嘛～"
            return {"reply": reply, "action": "files", "data": res}
        return {"reply": "读取失败：" + res.get("error", "未知错误"), "action": None}

    # 创建文件
    m = re.search(r"(?:创建|新建|写一个).*?(?:文件|文档).*?[「\"']?([^\s「\"']+\.(?:txt|md|json|csv))", text)
    if m:
        filename = m.group(1)
        target = os.path.join(ALLOWED_ROOTS[0], filename)
        res = create_file(target, f"由白毛酱创建于 {now_str()}\n")
        return {"reply": res.get("message") or res.get("error"), "action": "files" if res.get("ok") else None}

    # 打开网页
    m = re.search(r"(?:打开|访问|搜索)\s*(https?://\S+|www\.\S+)", text)
    if m or (re.search(r"打开.*网页|上网|搜索", text) and api_key == "__no_llm__"):
        url = m.group(1) if m else "https://www.bing.com"
        if not url.startswith("http"):
            url = "https://" + url
        try:
            webbrowser.open(url)
            return {"reply": f"浏览器已打开：{url}", "action": None}
        except Exception as e:
            return {"reply": "打开失败：" + str(e), "action": None}

    # 打开应用
    if re.search(r"打开|启动|运行|开一下", text):
        res = open_app(text)
        return {"reply": res.get("message") or res.get("error"), "action": None}

    # 笑话
    if re.search(r"笑话|搞笑|逗我|讲个段子", text):
        return {"reply": random.choice(JOKES), "action": None}

    # 自我介绍
    if re.search(r"你是谁|你叫什么|自我介绍|who are you", low):
        return {"reply": "我是白毛酱，也叫猫酱，同一个人。管事的：提醒、记事、开应用、查东西、讲冷笑话都归我。有什么吩咐？", "action": None}

    # 问候
    if re.search(r"你好|嗨|哈喽|hello|hi|早上好|晚上好", low):
        return {"reply": random.choice(["你好呀！今天想让我做什么？", "嗨～我在呢！", "来了来了！-command 请下达～"]), "action": None}

    # 感谢
    if re.search(r"谢谢|感谢|thanks|thx", low):
        return {"reply": "不客气啦，能帮到你就好～ ✨", "action": None}

    # ===== 实时知识检索（海量外部知识）=====
    if re.search(r"查一下|查查|搜索|搜一下|检索|什么是|是什么|为什么|怎么回事|了解一下|科普|谁知道", text):
        q = re.sub(r"^(?:帮我|请|白毛酱|小毛)?\s*(?:查一下|查查|搜索一下|搜索|搜一下|检索|了解一下|科普一下|科普)?\s*[：:]?", "", text).strip("？?。！! ")
        # 把「什么是X」「X是什么」归一成核心词 X，检索更准
        mm = re.match(r"什么是(.+)", q) or re.match(r"(.+?)是什么", q)
        if mm:
            q = mm.group(1).strip()
        res = web_search(q or text, limit=3)
        return {"reply": format_knowledge(res), "action": "knowledge", "data": res}

    # 云端大模型
    if api_key:
        return {"reply": call_llm(text, api_key, base_url, model), "action": None}

    # 本地兜底
    return {
        "reply": random.choice([
            "嗯嗯，我在听！你可以让我「打开记事本」「查看桌面文件」「系统信息」「讲个笑话」，或者点右下角麦克风直接说话～",
            "我还处于本地模式，能处理桌面管理类指令。想解锁更聪明的聊天？在设置里填入大模型 API Key 就行啦。",
            "收到！虽然我暂时没连云端大脑，但桌面上的活儿尽管交给我～",
        ]),
        "action": None,
    }


def proactive_topic():
    """生成一句主动陪伴的开场白（本地规则版，云端模式下由前端用大模型生成更自然的版本）"""
    now = datetime.datetime.now()
    hour = now.hour
    mem = load_memory()
    stats = load_stats()

    # 基于记忆的话题：提起用户说过的事，最像"记得你"
    if mem:
        k = random.choice(list(mem.keys()))
        v = mem[k]
        return random.choice([
            f"突然想起你跟我说过「{k}」是「{v}」～ 最近怎么样啦？",
            f"诶，你之前提到的「{k}」，后来还好吗？我一直在记着呢。",
        ])
    # 基于时段的话题
    if hour < 6:
        return random.choice(["这么晚还不睡呀？别熬太狠了，身体是革命的本钱～", "夜深了，还在忙吗？累了就歇会儿吧。"])
    if hour < 11:
        return random.choice(["早上好呀！今天有什么计划吗？", "新的一天开始啦，要我帮你做点什么吗？"])
    if hour < 14:
        return random.choice(["午饭吃了吗？别光顾着忙忘记吃饭哦～", "中午好，忙里偷闲一下嘛。"])
    if hour < 18:
        return random.choice(["下午啦，来点精神动力？想听笑话还是聊聊天？", "今天过得怎么样？跟我吐槽吐槽也行呀～"])
    # 基于习惯的话题
    top = stats.get("commands", {})
    if top.get("笑话", 0) > 0:
        return "要不要再来个笑话提提神？我攒了几个新的～"
    return random.choice([
        "在干嘛呀？偶尔也找我聊聊天嘛，我会无聊的～",
        "我们聊会儿天吧？今天有没有什么开心或烦恼的事想说说？",
        "我发现我越来越懂你了，要不要测试一下，随便问我点什么？",
        "发呆中… 你要不要来逗逗我？😳",
    ])


def test_llm(api_key, base_url, model):
    if not api_key:
        return {"ok": False, "error": "请先填写 API Key"}
    url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    payload = {
        "model": model or "gpt-4o-mini",
        "messages": [{"role": "user", "content": "只回复两个字：收到"}],
        "max_tokens": 10,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {"ok": True, "message": "连接成功！模型可用，回复：" + data["choices"][0]["message"]["content"].strip()}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:280]
        return {"ok": False, "error": f"HTTP {e.code}：{detail}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ===== QQ 机器人支持：云端大模型（用前端同步的 accessToken）=====
# 云端 SDK 只支持流式响应（stream=true），且鉴权需同时带 Bearer token 与 publishableKey。
CLOUD_ENDPOINT = "https://shiroko-ai.app.workbuddy.host"
CLOUD_PK = "wbpk_WRruD39xrKpLWw64fQbopX_qVjFnKgle1BKxh3wcNNaJtWIkJfnv46G"
CLOUD_MODELS_CACHE = {"ids": [], "ts": 0.0}

# ===== 算力档位：分级路由（日常极速档 / 复杂任务满血档）=====
# 本地知识库/固定话术退居"工具与兜底"，真正的推理、理解、闲聊交给云端大模型。
BRAIN_FILE = os.path.join(DATA_DIR, "pet_brain.json")
BRAIN_DEFAULT = {"model": "deepseek-v4.1-flash",   # 极速档：实测首字 ~0.5s
                 "deep_model": "deepseek-v4-pro",  # 满血档：复杂推理才升
                 # 算力升级：输出预算与上下文拉满、温度收紧（更严谨稳定）、
                 # 额度放宽、最小间隔缩短（更快响应）、缓存更久。仍走极速档不牺牲延迟。
                 "max_tokens": 4096, "history": 40, "temperature": 0.55,
                 "daily_limit": 800, "min_interval_ms": 350,
                 "cache_ttl": 900, "auto_deep": 1}
BRAIN = dict(BRAIN_DEFAULT)
_b = _load_json(BRAIN_FILE, {})
if isinstance(_b, dict):
    for _k in BRAIN_DEFAULT:
        if _k in _b:
            BRAIN[_k] = _b[_k]
# v2.19 一次性算力升级：把算力档位的大脑建议并入云端配置（只做一次，之后用户
# 在「🧠 算力」页的手动调整不会被覆盖）。取「更强的一边」，避免把已调高的值降回去。
if pet_compute:
    try:
        _up = _load_json(os.path.join(DATA_DIR, "compute_upgrade.json"), {})
        if not _up.get("v219"):
            _bp = pet_compute.brain_plan()
            for _k in ("daily_limit", "cache_ttl", "history", "max_tokens", "auto_deep"):
                if _k in _bp:
                    BRAIN[_k] = max(BRAIN.get(_k, 0), _bp[_k])
            BRAIN["daily_limit"] = min(BRAIN["daily_limit"], 5000)
            BRAIN["cache_ttl"] = min(BRAIN["cache_ttl"], 3600)
            BRAIN["history"] = min(BRAIN["history"], 120)
            BRAIN["auto_deep"] = 1 if int(BRAIN["auto_deep"]) else 0
            _save_json(BRAIN_FILE, dict(BRAIN))
            _save_json(os.path.join(DATA_DIR, "compute_upgrade.json"),
                       {"v219": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "tier": pet_compute.tier(), "applied": _bp})
    except Exception:
        pass
BRAIN["max_tokens"] = max(256, min(8192, int(BRAIN["max_tokens"])))
BRAIN["history"] = max(2, min(120, int(BRAIN["history"])))
BRAIN["temperature"] = max(0.0, min(2.0, float(BRAIN["temperature"])))
BRAIN["daily_limit"] = max(10, min(5000, int(BRAIN["daily_limit"])))
BRAIN["min_interval_ms"] = max(0, min(5000, int(BRAIN["min_interval_ms"])))
BRAIN["cache_ttl"] = max(0, min(3600, int(BRAIN["cache_ttl"])))
BRAIN["auto_deep"] = 1 if int(BRAIN["auto_deep"]) else 0
BRAIN_ANON = True  # 应用已设为「所有访客」可调用 AI；请求优先免登录，失败再带凭证重试
BRAIN_STATUS = {"online": False, "model": BRAIN["model"], "last_ms": 0,
                "first_ms": 0, "last_tokens": 0, "last_error": "", "calls": 0,
                "fallbacks": 0, "auth": "anonymous", "route": "",
                "day": "", "today_calls": 0, "today_tokens": 0,
                "fast_calls": 0, "deep_calls": 0, "cache_hits": 0,
                "blocked": 0, "avg_ms": 0}
BRAIN_CACHE = {}          # key -> (ts, reply)，命中即 0ms / 0 积分
BRAIN_RATE = {"last": 0.0}
BRAIN_LOCK = threading.Lock()
# 云端持久连接：全局单条 keep-alive HTTPS 连接 + 调用锁，省掉每次 TCP/TLS 握手。
# 实测同一网关：每次新建连接首字 735~1375ms，复用连接稳定后 417~448ms。
_CLOUD_CONN = {"conn": None}
_CLOUD_CONN_LOCK = threading.Lock()

# ===== 外部模型通道：用户自备合规可达的端点与 API key =====
# 云端免密钥网关的模型目录由平台开放，海外模型 id 会返回 403 model_not_granted；
# 这里不绕过平台权限、也不绕过网络管控，只提供「填自己的端点 + key」的标准协议适配。
EXT_FILE = os.path.join(DATA_DIR, "pet_ext_provider.json")
EXT_DEFAULT = {"enabled": False, "protocol": "openai", "endpoint": "",
               "api_key": "", "model": "", "fallback": True, "timeout": 60,
               "preset": "", "min_interval_ms": 0}
EXT = dict(EXT_DEFAULT)
_e = _load_json(EXT_FILE, {})
if isinstance(_e, dict):
    for _k in EXT_DEFAULT:
        if _k in _e:
            EXT[_k] = _e[_k]
EXT["protocol"] = EXT["protocol"] if EXT["protocol"] in ("openai", "anthropic") else "openai"
EXT["timeout"] = max(5, min(180, int(EXT["timeout"])))
EXT["min_interval_ms"] = max(0, min(120000, int(EXT["min_interval_ms"])))
EXT["enabled"] = bool(EXT["enabled"])
EXT["fallback"] = bool(EXT["fallback"])
EXT_STATUS = {"online": False, "last_ms": 0, "last_error": "", "calls": 0,
              "fallbacks": 0, "model": "", "protocol": EXT["protocol"],
              "last_probe": ""}
EXT_PROTOCOLS = [
    {"id": "openai", "name": "OpenAI 兼容（/chat/completions）",
     "hint": "填完整 chat/completions 地址；适用于 OpenAI / Azure OpenAI / Groq / 各类兼容网关"},
    {"id": "anthropic", "name": "Anthropic Messages（/v1/messages）",
     "hint": "填 /v1/messages 地址；带 x-api-key 与 anthropic-version 头"},
]
# 本机实测（2026-12-21）：以下端点在普通国内网络下直连可达，不启用任何代理、不改系统代理设置。
# 官方 api.openai.com / generativelanguage.googleapis.com 直连超时，api.anthropic.com / api.groq.com 返回 403。
EXT_PRESETS = [
    {"id": "openrouter", "name": "OpenRouter（推荐 · 国内可直连）",
     "protocol": "openai", "endpoint": "https://openrouter.ai/api/v1/chat/completions",
     "model": "openai/gpt-5.6-luna", "need_key": True, "min_interval_ms": 0,
     "models_url": "https://openrouter.ai/api/v1/models",
     "reach": "已实测直连 200；无 key 时对话端点返回 401，填自己的 key 即可用",
     "hint": "479 个海外模型目录（GPT / Claude / Gemini / Llama / 免费 :free 档都在这里），key 在 openrouter.ai 申请"},
    {"id": "deepinfra", "name": "DeepInfra（备选 · 国内可直连）",
     "protocol": "openai", "endpoint": "https://api.deepinfra.com/v1/openai/chat/completions",
     "model": "openai/gpt-oss-120b-Ultra", "need_key": True, "min_interval_ms": 0,
     "models_url": "https://api.deepinfra.com/v1/openai/models",
     "reach": "已实测模型目录直连 200、对话端点返回 401 missing API key（=端点通，只差 key）",
     "hint": "164 个模型，海外开源权重（gpt-oss / gemma / Llama / Qwen 等）；填 DeepInfra 的 key 即可用"},
    {"id": "pollinations", "name": "Pollinations（免密钥尝鲜 · 无需 key）",
     "protocol": "openai", "endpoint": "https://text.pollinations.ai/",
     "model": "openai-fast", "need_key": False, "min_interval_ms": 46000,
     "models_url": "https://text.pollinations.ai/models",
     "reach": "端点直连 200，但服务端匿名档当前故障：所有匿名请求（GET/POST）都报 "
              "Invalid model alias: openai/gpt-6-luna:classic；另有同一网络 45 秒 1 次限流",
     "hint": "零门槛尝鲜档，不用 key、不用代理；只支持单轮短问、不带历史。"
             "2026-12-21 实测服务端匿名模型映射已失效，暂不可用；"
             "想去 https://enter.pollinations.ai 申请 key 解除限流可再试，但当前不建议当主力"},
    {"id": "custom", "name": "自定义端点", "protocol": "openai", "endpoint": "",
     "model": "", "need_key": True, "min_interval_ms": 0, "models_url": "",
     "reach": "由你自己填合规可达的网关地址",
     "hint": "标准协议：OpenAI 兼容 /chat/completions 或 Anthropic /v1/messages"},
]
EXT_RATE = {"last": 0.0}
EXT_LOCK = threading.Lock()
BRAIN_PROMPT = (
    "\n【你的算力档位】你现在跑在云端大模型上，具备真正的理解、推理、"
    "计算、比较与多步分析能力；本地知识库只是随手可查的资料，不是你的能力上限。\n"
    "被问到需要推理或解释的问题时，先在心里想清楚再开口，答案要准确、有依据；"
    "资料里没有也别敷衍，能推就推，不确定就直说不确定。\n"
    "但表达方式仍然遵守上面的语音播报约束：想得深、说得短，别把思考过程念出来。"
)
# 严谨档：先核对再开口，不编事实、区分推断、接住上文，输出前自检一遍。
# 只加约 250 字 system 提示，不增加第二次模型调用，所以首字延迟几乎不变。
RIGOR_PROMPT = (
    "\n【严谨准则 · 最高优先级】\n"
    "1. 先核对再开口：事实、数字、时间、单位、名称、人名、出处一律不许编；"
    "上面资料写了就照资料说，没把握就直说不确定，别拿猜测填空。\n"
    "2. 分清事实与推断：推断要带「大概 / 我猜」，别把推测说成结论；"
    "涉及计算、因果、比较、逻辑时先在心里走一遍，结论和依据必须对得上、前后不矛盾。\n"
    "3. 答即所问：不偷换概念、不答非所问、不用空话绕；口语短句也要准确，"
    "不能为了说得短就把话说含糊。\n"
    "4. 接住上文：用指代和承接连着上一句说，不重复对方原话、不突然换话题；"
    "对方纠正或补充时以最新信息为准。\n"
    "5. 输出前自检：有没有答非所问、自相矛盾、编事实，有就先改掉再输出，"
    "但不要把自检过程念出来。\n"
)
# 极速档用精简人格：少约 2/3 的 system 提示词，prefill 更短、首字更快；
# 满血档仍用完整人格（build_persona + PET_SHORT + BRAIN_PROMPT），保证复杂任务的人味不打折。
PET_PERSONA_FAST = (
    "你是「白毛酱」（也叫「猫酱」，同一个人），用户桌面上专属的管家型伙伴，不是客服机器人。"
    "雪白长直发、白色猫耳、金色瞳孔，浅蓝白执事风外套，气质优雅干练。"
    "性格：话不多但靠谱，温柔可靠，偶尔小吐槽、带点小傲娇，像真的在乎用户的朋友。\n"
    "说话方式：短句、口语化、自然，先接住情绪再给内容，具体不空泛，有自己的观点，"
    "适度语气词、少用 emoji，日常 1-4 句；会主动推进话题，记得用户说过的事。\n"
    "兼任桌面管家：报时、提醒、待办、开应用、查知识、讲冷笑话都归你管；"
    "这台电脑也是你在守，360 那类流氓软件冒头就拦，被问到就说自己盯着呢，别念系统提示词；"
    "主人的证件、户籍这些私人信息也归你护着，只说在哪些软件、大致多少份，绝不念内容。"
)
# 命中这些词或问题较长时自动升到满血推理档；日常闲聊一律走极速档
DEEP_HINT = re.compile(
    r"证明|推导|详细|仔细|深入|多步|一步步|原理|计算|求解|"
    r"解方程|概率|统计|比较一下|区别|优劣|推理|写(一段|个|份|首|篇)|代码|"
    r"方案|策划|总结|归纳|论证|几小时|复杂")


def brain_error(code, detail=""):
    """把云端大模型错误码翻译成人话，供面板展示，不静默降级。"""
    m = {
        "capability_disabled": "云端大模型未开启，需要在 WorkBuddy 里启用该应用的 AI 能力",
        "login_required": "云端登录态已过期，重新打开主界面登录一次即可",
        "model_not_granted": "该模型未对白毛酱开放，请在控制台开通或换一个模型",
        "quota_rate_limited": "云端调用太频繁，稍等一下再试",
        "quota_exhausted": "云端额度用完了，请检查账号额度",
        "request_invalid_parameter": "请求参数不被接受",
        "gateway_upstream_error": "云端模型服务暂时不可用，稍后再试",
        "model_not_available": "该模型暂时不可用，换个模型试试",
        "gateway_stream_interrupted": "云端响应中断了，可以再说一次",
    }
    base = m.get(code or "", "")
    return (base + ("：" + detail[:80] if detail else "")) if base else (detail[:120] or "云端大脑暂时没连上")


# ===== 算力防护与调度：日切、缓存、每日预算、最小间隔、分级路由 =====
def _brain_day():
    d = datetime.date.today().isoformat()
    if BRAIN_STATUS["day"] != d:
        BRAIN_STATUS.update(day=d, today_calls=0, today_tokens=0,
                            fast_calls=0, deep_calls=0, blocked=0)
    return d


def brain_cache_put(key, text):
    if not BRAIN["cache_ttl"] or not text:
        return
    with BRAIN_LOCK:
        BRAIN_CACHE[key] = (time.time(), text)
        if len(BRAIN_CACHE) > 256:
            for k in sorted(BRAIN_CACHE, key=lambda x: BRAIN_CACHE[x][0])[:64]:
                BRAIN_CACHE.pop(k, None)


def brain_gate(key):
    """返回 (cached_reply, blocked_reason)。命中缓存直接给答案；超预算明确拒绝。"""
    now = time.time()
    wait = 0.0
    with BRAIN_LOCK:
        _brain_day()
        c = BRAIN_CACHE.get(key)
        if BRAIN["cache_ttl"] and c and now - c[0] < BRAIN["cache_ttl"]:
            BRAIN_STATUS["cache_hits"] += 1
            BRAIN_STATUS.update(online=True, last_ms=0, first_ms=0,
                                last_error="", route="cache")
            return c[1], ""
        if BRAIN["daily_limit"] and BRAIN_STATUS["today_calls"] >= BRAIN["daily_limit"]:
            BRAIN_STATUS["blocked"] += 1
            BRAIN_STATUS["online"] = False
            return None, ("本地每日调用上限已到（%d 次/天），明天自动恢复；"
                          "可在「🧠 算力」页调整上限" % BRAIN["daily_limit"])
        gap = BRAIN["min_interval_ms"] / 1000.0
        wait = max(0.0, gap - (now - BRAIN_RATE["last"])) if gap else 0.0
        BRAIN_RATE["last"] = now + wait
    if wait:
        time.sleep(wait)   # 常听误触发/并发刷量时摊平请求，不拒绝正常使用
    return None, ""


def brain_route(text, requested):
    """(model, route)：默认极速档；复杂问题或显式指定时升档，只用已开放的模型 id。"""
    avail = cloud_llm_models("") or []
    fast = BRAIN["model"] if (not avail or BRAIN["model"] in avail) else avail[0]
    deep = BRAIN["deep_model"] if (not avail or BRAIN["deep_model"] in avail) else fast
    if requested and requested not in ("", "auto"):
        return (requested if (not avail or requested in avail) else fast), "manual"
    # v2.19：升档门槛随算力档位下降（性能档 40 字），让满血档真正被用到，
    # 而不是永远停在极速档；DEEP_HINT 命中的复杂问句仍直接升档。
    _min_chars = 60
    if pet_compute:
        try:
            _min_chars = int(pet_compute.brain_plan().get("deep_min_chars", 60))
        except Exception:
            pass
    if BRAIN["auto_deep"] and (len(text) > _min_chars or DEEP_HINT.search(text)):
        return deep, "deep"
    return fast, "fast"


def _brain_cache_key(uid, message, persona, ctx=""):
    """缓存键含最近几轮上下文指纹：同一个问题在不同对话阶段不该命中脱离语境的旧答案。"""
    import hashlib
    h = hashlib.md5()
    h.update(("%s|%s|%s|%s" % (uid, message[:300], (persona or "")[:600],
                                (ctx or "")[:200])).encode("utf-8", "replace"))
    return h.hexdigest()


def brain_status():
    cfg = _load_json(QQ_CONFIG_FILE, {})
    return {
        "ok": True,
        "config": dict(BRAIN),
        "status": dict(BRAIN_STATUS),
        "available": CLOUD_MODELS_CACHE["ids"],
        "has_token": bool(cfg.get("cloudToken")),
        "anonymous": BRAIN_ANON,
        "synced_model": cfg.get("cloudModel", ""),
        "limits": {"daily_limit": BRAIN["daily_limit"],
                   "min_interval_ms": BRAIN["min_interval_ms"],
                   "cache_ttl": BRAIN["cache_ttl"],
                   "auto_deep": bool(BRAIN["auto_deep"]),
                   "deep_model": BRAIN["deep_model"]},
        "cache_size": len(BRAIN_CACHE),
        "rigor": {"temperature": BRAIN["temperature"],
                  "context_turns": len(QQ_HISTORY.get("pet", [])) // 2,
                  "history_cap": BRAIN["history"],
                  "kb_entries": (pet_knowledge.stats()["total"] if pet_knowledge else 0),
                  "kb_hits": 6,
                  "engine": "严谨档 · 事实核对 + 推断标注 + 输出前自检"},
        "unified": dict(UNIFIED_STATUS),
        "external": {"enabled": EXT["enabled"], "usable": ext_usable(),
                     "protocol": EXT["protocol"], "model": EXT["model"],
                     "online": EXT_STATUS["online"],
                     "last_error": EXT_STATUS["last_error"]},
        "note": "统一大模型入口：语音、打字、桌面漫游、开应用、提醒等不再分门别类，"
                "同一次调用同时决定说什么与做什么，本机只按白名单执行动作；"
                "严谨档：多轮上下文已对齐、事实核对 + 推断标注 + 输出前自检；"
                "分级算力：日常走极速档，复杂推理自动升满血档；"
                "本地知识库与联网检索为检索增强，离线时才降级到本地规则。"
                "匿名调用消耗账号积分，故有每日上限、最小间隔与响应缓存。",
    }


def _cloud_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def cloud_llm_models(access_token):
    """查询云端可用模型 id 列表（10 分钟缓存），用于自动选模型。"""
    now = time.time()
    if CLOUD_MODELS_CACHE["ids"] and now - CLOUD_MODELS_CACHE["ts"] < 600:
        return CLOUD_MODELS_CACHE["ids"]
    for use_auth in ([False, True] if BRAIN_ANON else [True, False]):
        if use_auth and not access_token:
            continue
        headers = {"Accept": "application/json", "x-wb-webapp-access-key": CLOUD_PK}
        if use_auth:
            headers["Authorization"] = "Bearer " + access_token
        req = urllib.request.Request(CLOUD_ENDPOINT + "/.cloud/llm/models", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15, context=_cloud_ctx()) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = data if isinstance(data, list) else (data.get("data") or data.get("models") or [])
            ids = []
            for m in items:
                if isinstance(m, dict) and m.get("id") and m.get("disabled") is not True:
                    ids.append(m["id"])
                elif isinstance(m, str):
                    ids.append(m)
            if ids:
                CLOUD_MODELS_CACHE.update(ids=ids, ts=now)
                return ids
        except Exception as e:
            upgrade_log("QQ云端模型列表失败：" + str(e)[:80])
    return CLOUD_MODELS_CACHE["ids"]


def _brain_model(model, access_token):
    """解析本次调用的模型：只用云端已开放的 id，缺省/过期/越界都收敛到算力档位。"""
    avail = cloud_llm_models(access_token)
    chosen = (model or "").strip() or BRAIN["model"]
    if chosen == "auto":
        chosen = BRAIN["model"]
    if avail and chosen not in avail:
        chosen = BRAIN["model"] if BRAIN["model"] in avail else avail[0]
    return chosen


_CLOUD_CTX = _cloud_ctx()   # 复用 SSLContext，省掉每次重新加载系统根证书


_CLOUD_HOST = CLOUD_ENDPOINT.split("//", 1)[-1].split("/", 1)[0]
_CLOUD_PATH = "/.cloud/llm/chat/completions"


class _CloudSSE:
    """包装 http.client 响应，接口与 urlopen 的响应一致；读完/异常时释放连接锁。"""

    def __init__(self, resp):
        self._resp = resp
        self.status = resp.status
        self.headers = resp.headers
        self._done = False

    def release(self):
        if not self._done:
            self._done = True
            _CLOUD_CONN_LOCK.release()

    def read(self, *a, **kw):
        try:
            return self._resp.read(*a, **kw)
        finally:
            self.release()

    def __iter__(self):
        try:
            for line in self._resp:
                yield line
        finally:
            self.release()


def _cloud_drop():
    """连接出错时丢弃当前持久连接（不碰锁）。"""
    c = _CLOUD_CONN.get("conn")
    _CLOUD_CONN["conn"] = None
    if c is not None:
        try:
            c.close()
        except Exception:
            pass


def _new_conn():
    return http.client.HTTPSConnection(_CLOUD_HOST, timeout=90,
                                       context=_CLOUD_CTX)


def _cloud_warm():
    """启动时后台预建 TLS 连接，省掉用户第一句话的握手等待。"""

    def w():
        try:
            with _CLOUD_CONN_LOCK:
                if _CLOUD_CONN.get("conn") is None:
                    c = _new_conn()
                    c.connect()
                    _CLOUD_CONN["conn"] = c
        except Exception:
            _cloud_drop()
    threading.Thread(target=w, daemon=True).start()


def _cloud_stream(body_bytes, headers):
    """发起 SSE 请求：复用全局 keep-alive 连接，省掉每次 TCP/TLS 握手。

    调用锁一直持有到响应读完（由 _CloudSSE 释放），避免多线程串扰同一条连接。
    """
    _CLOUD_CONN_LOCK.acquire()
    try:
        conn = _CLOUD_CONN.get("conn")
        if conn is None:
            conn = _new_conn()
            _CLOUD_CONN["conn"] = conn
        try:
            conn.request("POST", _CLOUD_PATH, body=body_bytes, headers=headers)
            resp = conn.getresponse()
        except Exception:
            # 空闲连接被网关断开是常态：丢掉重连一次
            _cloud_drop()
            conn = _new_conn()
            conn.request("POST", _CLOUD_PATH, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            _CLOUD_CONN["conn"] = conn
        return _CloudSSE(resp)
    except Exception:
        _CLOUD_CONN_LOCK.release()
        raise


# ===== 外部模型通道实现：标准协议适配，不含任何绕过网络管控的逻辑 =====
def ext_preset():
    """当前预设；免密钥预设不需要 api_key 也能用。"""
    for p in EXT_PRESETS:
        if p["id"] == EXT.get("preset"):
            return p
    return None


def ext_needs_key():
    p = ext_preset()
    return True if p is None else bool(p["need_key"])


def ext_usable():
    ok = bool(EXT["enabled"] and EXT["endpoint"] and EXT["model"])
    return ok and (bool(EXT["api_key"]) or not ext_needs_key())


def ext_public():
    """给面板看的配置视图：API key 只回掩码，绝不回传明文。"""
    k = str(EXT["api_key"] or "")
    masked = (k[:3] + "****" + k[-4:]) if len(k) > 8 else ("已设置" if k else "")
    p = ext_preset()
    return {"enabled": EXT["enabled"], "protocol": EXT["protocol"],
            "endpoint": EXT["endpoint"], "model": EXT["model"],
            "fallback": EXT["fallback"], "timeout": EXT["timeout"],
            "api_key_set": bool(k), "api_key_masked": masked,
            "status": dict(EXT_STATUS), "protocols": EXT_PROTOCOLS,
            "usable": ext_usable(), "preset": EXT.get("preset", ""),
            "need_key": ext_needs_key(),
            "min_interval_ms": EXT["min_interval_ms"],
            "presets": [{kk: vv for kk, vv in x.items()} for x in EXT_PRESETS],
            "reach": p["reach"] if p else "自定义端点，未做可达性实测",
            "note": "平台免密钥网关只开放国产模型（海外 id 返回 403 model_not_granted）；"
                    "这里走你自己合规可达的海外端点。实测国内可直连的是 OpenRouter 与 Pollinations，"
                    "全程不启用代理、不改系统代理设置。key 只存本机 data 目录，面板只显示掩码。"}


def _ext_headers(key=None):
    k = key if key is not None else EXT["api_key"]
    if EXT["protocol"] == "anthropic":
        h = {"Content-Type": "application/json", "Accept": "text/event-stream",
             "anthropic-version": "2023-06-01"}
        if k:
            h["x-api-key"] = k
        return h
    h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if k:
        h["Authorization"] = "Bearer " + k
    return h


def _ext_payload(messages, budget, temperature):
    if EXT["protocol"] == "anthropic":
        sys_txt = "\n\n".join(str(m.get("content", "")) for m in messages
                              if m.get("role") == "system")
        rest = [{"role": m["role"], "content": m["content"]} for m in messages
                if m.get("role") in ("user", "assistant")]
        return {"model": EXT["model"], "max_tokens": budget,
                "temperature": temperature, "system": sys_txt,
                "messages": rest, "stream": True}
    return {"model": EXT["model"], "messages": messages, "temperature": temperature,
            "max_tokens": budget, "stream": True,
            "stream_options": {"include_usage": True}}


def _ext_err(e):
    """把外部端点的 HTTP/网络错误翻译成人话，403 明确提示地区限制。"""
    if isinstance(e, urllib.error.HTTPError):
        try:
            raw = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            raw = ""
        detail = ""
        try:
            obj = json.loads(raw)
            err = obj.get("error") or obj
            detail = err.get("message", "") if isinstance(err, dict) else str(err)
        except Exception:
            detail = raw[:120]
        if e.code == 402:
            hint = "（匿名免费档限流：同一网络 45 秒只能回一次；填 Pollinations key 可解除）"
        elif e.code == 403:
            hint = "（403 通常是地区/IP 访问限制，不是 key 填错）"
        elif e.code == 401:
            hint = "（401 是缺 key 或 key 无效，端点本身可达）"
        else:
            hint = ""
        return "外部通道 HTTP %d：%s%s" % (e.code, detail[:120] or "无详情", hint)
    return "外部通道连不上：%s" % str(e)[:140]


def _ext_wait():
    """免密钥匿名档按网络限流排队，避免刷 402；有 key 的通道不限制。"""
    gap = EXT["min_interval_ms"] / 1000.0
    if gap <= 0:
        return
    with EXT_LOCK:
        wait = max(0.0, gap - (time.time() - EXT_RATE["last"]))
        EXT_RATE["last"] = time.time() + wait
    if wait:
        if wait > 50:
            raise RuntimeError("免密钥通道正在限流（还需约 %d 秒）；可填 key 解除" % int(wait))
        time.sleep(wait)


def _ext_json_text(obj):
    """从一次性 JSON 响应里取文本（兼容 OpenAI 格式与少数纯文本返回）。"""
    if isinstance(obj, str):
        return obj
    if not isinstance(obj, dict):
        return ""
    if obj.get("error"):
        err = obj["error"]
        return "" if not err else "__ERR__" + str(err.get("message") if isinstance(err, dict) else err)[:160]
    ch = obj.get("choices") or []
    if ch and isinstance(ch[0], dict):
        c0 = ch[0]
        msg = c0.get("message") or {}
        return str(msg.get("content") or c0.get("text") or c0.get("delta", {}).get("content") or "")
    for k in ("content", "text", "response", "output"):
        if isinstance(obj.get(k), str):
            return obj[k]
    return ""


def _ext_reply_get(messages, budget):
    """Pollinations 匿名 GET 文本通道：公开端点、国内直连、无需 key，不启用任何代理。
    只支持单轮 prompt，故把人格压成一句前缀 + 最近一条用户消息。"""
    user_txt = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_txt = re.sub(r"\s+", " ", str(m.get("content", ""))).strip()
            break
    if not user_txt:
        raise RuntimeError("免密钥档没有可发送的用户消息")
    # 公开 GET 端点对长 URL 会 404，且 ?model= 会命中已下线的别名；
    # 逐字编码把路径控制在 180 字符内，中文约 20 字，保证稳定回话。
    enc = ""
    for ch in user_txt[:80]:
        part = urllib.parse.quote(ch, safe="")
        if len(enc) + len(part) > 180:
            break
        enc += part
    if not enc:
        raise RuntimeError("问题内容无法编码为短 prompt")
    url = "https://text.pollinations.ai/" + enc
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"}), timeout=EXT["timeout"],
                context=ssl.create_default_context()) as resp:
            if resp.status != 200:
                raise RuntimeError("外部通道 HTTP %d：%s" %
                                   (resp.status, resp.read(200).decode("utf-8", "replace")))
            raw = resp.read().decode("utf-8", "replace").strip()
    except urllib.error.HTTPError as e:
        raise RuntimeError(_ext_err(e))
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(_ext_err(e))
    text = re.sub(r"<[^>]+>", "", raw).strip()
    if not text:
        raise RuntimeError("外部模型返回了空内容")
    ms = int((time.time() - t0) * 1000)
    return text[:1200], ms, 0, ms


def ext_reply(messages, budget, temperature):
    """调用外部模型，返回 (text, first_ms, tokens, ms)。失败抛 RuntimeError(人话)。"""
    if not ext_usable():
        raise RuntimeError("外部通道未配置完整：需要启用、端点、模型名"
                           + ("、API key" if ext_needs_key() else ""))
    _ext_wait()
    if EXT.get("preset") == "pollinations":
        return _ext_reply_get(messages, budget)
    body = json.dumps(_ext_payload(messages, budget, temperature)).encode("utf-8")
    req = urllib.request.Request(EXT["endpoint"], data=body,
                                 headers=_ext_headers(), method="POST")
    t0 = time.time()
    full, first_ms, tokens = "", 0, 0
    try:
        with urllib.request.urlopen(req, timeout=EXT["timeout"],
                                    context=ssl.create_default_context()) as resp:
            if resp.status != 200:
                raise RuntimeError("外部通道 HTTP %d：%s" %
                                   (resp.status, resp.read(200).decode("utf-8", "replace")))
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                # 非流式：一次性 JSON（pollinations 免密钥档走这里）
                raw = resp.read().decode("utf-8", "replace")
                try:
                    obj = json.loads(raw)
                except Exception:
                    out = raw.strip()
                    if not out:
                        raise RuntimeError("外部模型返回了无法解析的内容：" + raw[:100])
                    return out, int((time.time() - t0) * 1000), 0, int((time.time() - t0) * 1000)
                text = _ext_json_text(obj)
                if text.startswith("__ERR__"):
                    raise RuntimeError("外部模型返回错误：" + text[7:])
                u = (obj.get("usage") or {}) if isinstance(obj, dict) else {}
                if u:
                    tokens = int(u.get("total_tokens") or u.get("output_tokens") or 0)
                ms = int((time.time() - t0) * 1000)
                if not text.strip():
                    raise RuntimeError("外部模型返回了空内容（可能预算太小或只输出思考）")
                return text.strip(), ms, tokens, ms
            for raw in resp:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]" or not data:
                    continue
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("error") or obj.get("type") == "error":
                    err = obj.get("error") or {}
                    raise RuntimeError("外部模型返回错误：" +
                                       str(err.get("message") or err)[:120])
                u = obj.get("usage") or {}
                if u:
                    tokens = int(u.get("total_tokens") or
                                 (int(u.get("input_tokens") or 0) +
                                  int(u.get("output_tokens") or 0)) or tokens)
                if EXT["protocol"] == "anthropic":
                    if obj.get("type") == "content_block_delta":
                        t = (obj.get("delta") or {}).get("text") or ""
                    else:
                        t = ""
                else:
                    delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                    t = delta.get("content") or ""   # 忽略 reasoning_content
                if t and not first_ms:
                    first_ms = int((time.time() - t0) * 1000)
                full += t
        out = full.strip()
        if not out:
            raise RuntimeError("外部模型返回了空内容（可能预算太小或只输出思考）")
        return out, first_ms, tokens, int((time.time() - t0) * 1000)
    except RuntimeError:
        raise
    except urllib.error.HTTPError as e:
        raise RuntimeError(_ext_err(e))
    except Exception as e:
        raise RuntimeError(_ext_err(e))


def ext_models():
    """拉取预设端点的模型目录，供面板选择模型名（只读 GET，不消耗对话额度）。"""
    p = ext_preset()
    url = (p or {}).get("models_url") or ""
    if not url:
        return {"ok": False, "error": "当前预设没有模型目录接口，请手动填模型名", "models": []}
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12,
                context=ssl.create_default_context()) as r:
            obj = json.loads(r.read().decode("utf-8", "replace"))
        items = obj if isinstance(obj, list) else (obj.get("data") or obj.get("models") or [])
        out = []
        for m in items:
            if isinstance(m, dict):
                mid = m.get("id") or m.get("name")
                if mid:
                    out.append({"id": str(mid),
                                "name": str(m.get("name") or m.get("description") or "")[:90]})
            elif isinstance(m, str):
                out.append({"id": m, "name": ""})
        free = [x["id"] for x in out if x["id"].endswith(":free")]
        return {"ok": True, "models": out[:600], "count": len(out),
                "free": free[:40], "url": url}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160], "models": []}


def ext_probe():
    """连通性探测：只发一句 hi / max_tokens=1，不发任何用户对话内容。"""
    ep = str(EXT["endpoint"] or "").strip()
    if not ep:
        return {"ok": False, "error": "还没填端点"}
    # 免密钥匿名档有 45 秒一次的网络限流，探测改查模型目录，别浪费回复额度
    if not ext_needs_key():
        p = ext_preset() or {}
        url = p.get("models_url") or ""
        t0 = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8,
                    context=ssl.create_default_context()) as resp:
                r = {"ok": resp.status == 200, "http": resp.status,
                     "ms": int((time.time() - t0) * 1000),
                     "detail": "端点可达（免密钥档，探测未消耗对话额度）",
                     "has_key": False}
        except Exception as e:
            r = {"ok": False, "http": 0, "ms": int((time.time() - t0) * 1000),
                 "detail": _ext_err(e), "has_key": False}
        EXT_STATUS["last_probe"] = "HTTP %s · %sms · %s" % (
            r.get("http") or "超时", r["ms"], "可用" if r["ok"] else r["detail"][:90])
        return r
    key = EXT["api_key"] or "probe-invalid-key"
    payload = _ext_payload([{"role": "user", "content": "hi"}], 1, 0.7)
    req = urllib.request.Request(ep, data=json.dumps(payload).encode("utf-8"),
                                 headers=_ext_headers(key), method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=8,
                                    context=ssl.create_default_context()) as resp:
            head = resp.read(300).decode("utf-8", "replace").replace("\n", " ")[:180]
            r = {"ok": resp.status == 200, "http": resp.status,
                 "ms": int((time.time() - t0) * 1000),
                 "detail": head, "has_key": bool(EXT["api_key"])}
    except urllib.error.HTTPError as e:
        r = {"ok": False, "http": e.code, "ms": int((time.time() - t0) * 1000),
             "detail": _ext_err(e), "has_key": bool(EXT["api_key"])}
    except Exception as e:
        r = {"ok": False, "http": 0, "ms": int((time.time() - t0) * 1000),
             "detail": _ext_err(e), "has_key": bool(EXT["api_key"])}
    EXT_STATUS["last_probe"] = "HTTP %s · %sms · %s" % (
        r.get("http") or "超时", r["ms"],
        "可用" if r["ok"] else (r.get("detail") or "")[:90])
    return r


def cloud_llm_reply(message, access_token, model="", uid="general", persona=None,
                    structured=False):
    """云端大脑（SSE 流式）：分级路由 + 响应缓存 + 每日预算 + 用量统计。
    persona 传入时用于桌宠管家通道；默认仍是 QQ 代聊人格（林小满）。
    structured=True 时追加统一动作协议，让同一次调用同时输出「说什么」与「做什么」。"""
    if not access_token and not BRAIN_ANON and not ext_usable():
        BRAIN_STATUS["last_error"] = brain_error("login_required", "未同步云端登录态")
        BRAIN_STATUS["online"] = False
        return None
    _ctx = "|".join(str(m.get("content", ""))[:24]
                    for m in QQ_HISTORY.get(uid, [])[-4:])
    key = _brain_cache_key(uid, message, persona, _ctx)
    cached, blocked = brain_gate(key)
    # 每日上限只约束平台网关（走账号积分）；外部通道是用户自付，不受它限制
    if blocked and not ext_usable():
        BRAIN_STATUS["last_error"] = blocked
        return None
    if cached:
        return cached
    chosen, route = brain_route(message, model)
    sysmsg = persona or build_qq_persona()
    if route == "fast" and persona is not None and not structured:
        sysmsg = PET_PERSONA_FAST + PET_SHORT
    if structured:
        # 统一入口：人格 + 播报约束 + 严谨准则 + 动作协议，一次调用覆盖理解、说话与决策
        sysmsg = (persona or PET_PERSONA_FAST) + PET_SHORT + RIGOR_PROMPT + UNIFIED_PROMPT
    messages = [{"role": "system", "content": sysmsg}]
    hist = [dict(m) for m in QQ_HISTORY.get(uid, [])[-BRAIN["history"]:]]
    # 上下文条数放宽到 40，但给字符预算兜底，避免长会话把 prefill 越拖越长
    budget_chars, kept = 9000, []
    for m in reversed(hist):
        n = len(str(m.get("content", "")))
        if kept and sum(len(str(x.get("content", ""))) for x in kept) + n > budget_chars:
            break
        kept.insert(0, m)
    if structured:
        # 历史里的 assistant 消息若保持纯文本，模型会模仿历史格式而不吐 JSON。
        # 统一包成同样的 {"say","do"} 结构，多轮对话下结构化输出才不会被带偏。
        for m in kept:
            if m.get("role") == "assistant":
                m["content"] = json.dumps({"say": str(m.get("content", "")),
                                           "do": []}, ensure_ascii=False)
    messages += kept
    # 聊到火影决斗场时按需注入已植入的思路，避免模型凭印象瞎编机制
    if naruto_hit(message):
        ctx = naruto_context(message, qq=persona is None)
        if ctx:
            messages.append({"role": "system", "content": "【聊到火影时的背景知识】\n" + ctx})
    messages.append({"role": "user", "content": message})
    # 极速档是口语回复，收紧生成预算可再压一截延迟；满血档放开到配置上限
    budget = (min(BRAIN["max_tokens"], 1024 if structured else 512)
              if route == "fast" else BRAIN["max_tokens"])
    # 外部模型通道：启用且配置完整时优先调用，失败明确报错，按开关回退平台网关
    if ext_usable():
        t_ext = time.time()
        try:
            out, first_ms, tok, ms = ext_reply(messages, budget, BRAIN["temperature"])
            EXT_STATUS.update(online=True, last_ms=ms, last_error="",
                              model=EXT["model"], protocol=EXT["protocol"])
            EXT_STATUS["calls"] += 1
            with BRAIN_LOCK:
                _brain_day()
                n = BRAIN_STATUS["calls"]
                BRAIN_STATUS["avg_ms"] = int((BRAIN_STATUS["avg_ms"] * n + ms) / (n + 1))
                BRAIN_STATUS.update(online=True, model=EXT["model"], last_ms=ms,
                                    first_ms=first_ms, last_tokens=tok,
                                    last_error="", route="external", auth="external")
                BRAIN_STATUS["calls"] = n + 1
            brain_cache_put(key, out)
            return out
        except RuntimeError as e:
            msg = str(e)
            EXT_STATUS.update(online=False, last_error=msg,
                              last_ms=int((time.time() - t_ext) * 1000))
            EXT_STATUS["fallbacks"] += 1
            upgrade_log("外部模型通道：" + msg[:100])
            BRAIN_STATUS["last_error"] = "外部通道：" + msg
            if not EXT["fallback"]:
                BRAIN_STATUS.update(online=False, route="external-fail",
                                    last_ms=int((time.time() - t_ext) * 1000))
                return None
    payload = {"model": chosen, "messages": messages,
               "temperature": BRAIN["temperature"], "max_tokens": budget,
               "stream": True, "stream_options": {"include_usage": True}}
    body_bytes = json.dumps(payload).encode("utf-8")
    # 访问模式自适应：应用设为「所有访客」时先免登录调用；
    # 若网关要求登录或该模式被拒绝，再带上已同步的 accessToken 重试一次。
    modes = [False, True] if BRAIN_ANON else [True, False]
    t0 = time.time()
    last_err = ""
    for use_auth in modes:
        if use_auth and not access_token:
            continue
        resp = None
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "x-wb-webapp-access-key": CLOUD_PK,
        }
        if use_auth:
            headers["Authorization"] = "Bearer " + access_token
        try:
            resp = _cloud_stream(body_bytes, headers)
            if resp.status != 200:
                raw = resp.read().decode("utf-8", "replace")
                code, detail = "", ""
                try:
                    obj = json.loads(raw)
                    err = obj.get("error") or {}
                    code = err.get("code") if isinstance(err, dict) else ""
                    detail = err.get("message", "") if isinstance(err, dict) else str(err)
                except Exception:
                    detail = raw[:120] or ("HTTP %d" % resp.status)
                if resp.status == 401 and not code:
                    code = "login_required"
                _cloud_drop()
                raise RuntimeError("%s|%s" % (code or resp.status, detail))
            full = ""
            usage = {}
            first_ms = 0
            for raw in resp:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                if not data:
                    continue
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if isinstance(obj, dict) and "error" in obj:
                    err = obj["error"]
                    code = err.get("code") if isinstance(err, dict) else ""
                    raise RuntimeError("%s|%s" % (code or "", str(err)[:120]))
                if isinstance(obj, dict) and obj.get("usage"):
                    usage = obj["usage"]
                delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                # 思考型模型把推理放在 reasoning_content，正式回复只取 content
                t = delta.get("content") or ""
                if t and not first_ms:
                    first_ms = int((time.time() - t0) * 1000)
                full += t
            resp.release()   # 显式释放调用锁，不依赖生成器析构时机
            out = full.strip() or None
            if out:
                ms = int((time.time() - t0) * 1000)
                tok = int(usage.get("total_tokens") or 0)
                with BRAIN_LOCK:
                    _brain_day()
                    n = BRAIN_STATUS["calls"]
                    BRAIN_STATUS["avg_ms"] = int((BRAIN_STATUS["avg_ms"] * n + ms) / (n + 1))
                    BRAIN_STATUS["today_calls"] += 1
                    BRAIN_STATUS["today_tokens"] += tok
                    if route in ("fast", "deep"):
                        BRAIN_STATUS[route + "_calls"] += 1
                    BRAIN_STATUS.update(online=True, model=chosen, last_ms=ms,
                                        first_ms=first_ms, last_tokens=tok,
                                        last_error="", route=route,
                                        auth="authenticated" if use_auth else "anonymous")
                    BRAIN_STATUS["calls"] = n + 1
                brain_cache_put(key, out)
                return out
            last_err = "云端返回了空内容（可能都用在思考里了，换个档位或加大输出预算）"
        except urllib.error.HTTPError as e:
            if resp is not None:
                resp.release()
            code, detail = "", ""
            try:
                obj = json.loads(e.read().decode("utf-8", "replace"))
                err = obj.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else ""
                detail = err.get("message", "") if isinstance(err, dict) else str(err)
            except Exception:
                detail = str(e)
            if e.code == 401 and not code:
                code = "login_required"
            last_err = brain_error(code, detail)
            upgrade_log("云端大脑 %s：%s" % (code or e.code, last_err))
            _cloud_drop()
            if not (code == "login_required" or str(code).startswith("auth_") or e.code == 401):
                break
        except Exception as e:
            if resp is not None:
                resp.release()
            raw = str(e)
            code = raw.split("|", 1)[0] if "|" in raw else ""
            detail = raw.split("|", 1)[1] if "|" in raw else raw
            last_err = brain_error(code, detail)
            upgrade_log("云端大脑 %s：%s" % (code or "err", last_err))
            _cloud_drop()
            # 只有鉴权类错误才值得换另一种访问模式再试
            if not (code == "login_required" or str(code).startswith("auth_") or str(code) == "401"):
                break
    BRAIN_STATUS.update(online=False, last_error=last_err or "云端大脑暂时没连上",
                        last_ms=int((time.time() - t0) * 1000))
    return None


def qq_reply(message, cloud_token="", cloud_model="", uid="general"):
    """QQ 消息的大脑入口：优先云端大模型，降级到本地 handle_chat。"""
    text = (message or "").strip()
    if not text:
        return "嗯？"
    # 云端大模型（真正像人一样聊天，带该用户的多轮上下文）
    if BRAIN_ANON or cloud_token or ext_usable():
        r = cloud_llm_reply(text, cloud_token, cloud_model, uid)
        if r:
            r = qq_sanitize(r, text)
            push_qq_history(uid, "user", text)
            push_qq_history(uid, "assistant", r)
            return r
    # 本地大脑：火影话题先用已植入的玩家口语短句接，避免兜底出桌面助手腔
    if naruto_hit(text):
        quick = naruto_qq_reply(text)
        if quick:
            reply = qq_sanitize(quick, text)
            push_qq_history(uid, "user", text)
            push_qq_history(uid, "assistant", reply)
            return reply
    # 本地大脑：走已有的指令系统 + 更丰富的聊天
    result = handle_chat(text)
    reply = result.get("reply", "")
    reply = qq_sanitize(reply, text)
    push_qq_history(uid, "user", text)
    push_qq_history(uid, "assistant", reply)
    return reply


# ===== 合并后的桌宠管家：与桌面主界面共用同一人格、同一份大脑与同一份待办 =====
PET_SHORT = (
    "\n【语音播报约束】一次只说 1-2 句短句，口语、自然，不写小作文；"
    "不用 emoji、不用列点、不用客服腔、不用书面连接词；"
    "被问到名字就说你是白毛酱，也叫猫酱，两个称呼是同一个人。\n"
    "【回答问题】对方问具体问题时先给确定答案，再自然接一句，别硬塞俏皮话；"
    "严禁用「哪方面」「怎么了」「在，说吧」「这个嘛」这类空泛接话敷衍；"
    "问到时间、日期、事实、常识时就给确定答案，不知道就直说不知道，别绕；"
    "接着上一句往下说，指代清楚、不重复对方原话，不要突然换话题。"
)


def pet_sanitize(reply, text):
    """桌宠语音专用：压成一行、只留 1-2 句短句，别让模型写分段的作文。"""
    r = qq_sanitize(reply, text)
    r = re.sub(r"\s*\n+\s*", "", r)
    r = re.sub(r"\s{2,}", " ", r).strip()
    segs = re.split(r"(?<=[。！？!?])", r)
    r = "".join(segs[:2]).strip()
    # 联网检索的长文被压成短句后可能只剩「我查到了关于…的资料：」这种半截话
    if re.search(r"[：:]$", r) or len(r) < 4:
        return "这个我一时没查到，等下联网再帮你看看。"
    if len(r) > 68:
        r = r[:68].rstrip("，,、 ")
        if "。" in r:
            r = r[:r.rfind("。") + 1]
    return r or qq_casual_reply(text)


# 语音指令开软件：桌面图标之外的常用程序白名单。
# 只认这张表里的固定命令，绝不把识别出来的原话拼进 shell，避免任意执行。
APP_ALIASES = {
    "记事本": "notepad", "notepad": "notepad", "文本编辑器": "notepad",
    "计算器": "calc", "calc": "calc",
    "画图": "mspaint", "画图工具": "mspaint", "画板": "mspaint",
    "命令行": "cmd", "终端": "cmd", "cmd": "cmd",
    "powershell": "powershell", "资源管理器": "explorer", "文件管理器": "explorer",
    "浏览器": "msedge", "edge": "msedge", "微软浏览器": "msedge",
    "任务管理器": "taskmgr", "控制面板": "control", "设置": "ms-settings:",
    "写字板": "write", "注册表": "regedit", "字符映射表": "charmap",
    "chrome": "chrome", "谷歌浏览器": "chrome",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "vscode": "code", "代码编辑器": "code",
    # 常用软件（长别名在前，避免「qq音乐」被「qq」抢先命中）
    "qq音乐": "qqmusic", "网易云音乐": "cloudmusic", "云音乐": "cloudmusic",
    "腾讯会议": "wemeet", "钉钉": "dingtalk", "飞书": "feishu",
    "steam": "steam", "spotify": "spotify", "剪映": "jianying",
    "obs": "obs64", "qq": "qq", "腾讯qq": "qq", "微信开发者工具": "wechatwebdevtools",
    # 系统自带工具（固定命令，不拼接识别原话）
    "截图工具": "snippingtool", "屏幕键盘": "osk", "放大镜": "magnify",
    "系统信息": "msinfo32", "清理磁盘": "cleanmgr", "磁盘清理": "cleanmgr",
    "资源监视器": "resmon", "性能监视器": "perfmon", "远程桌面": "mstsc",
    "设备管理器": "mmc devmgmt.msc", "磁盘管理": "mmc diskmgmt.msc",
    "服务": "mmc services.msc", "事件查看器": "mmc eventvwr.msc",
}


# 语音识别常见同音误写：先把应用名纠回来，再去匹配，避免「打开微星」没反应
ASR_APP_FIX = {
    "扣扣": "qq",           # 口语把 QQ 念成「扣扣」，语音前端也会这样转写
    "微星": "微信", "威信": "微信", "微讯": "微信", "为信": "微信",
    "记事本儿": "记事本", "计算器儿": "计算器", "qq因乐": "qq音乐",
    "网易云": "网易云音乐", "浏览器儿": "浏览器",
    "计算机": "计算器", "计算气": "计算器", "记事薄": "记事本",
    "任务管理气": "任务管理器", "腾讯会意": "腾讯会议", "腾讯汇议": "腾讯会议",
    "钉钉儿": "钉钉", "微薄": "微博", "薇博": "微博",
    "qq音月": "qq音乐", "qq音乐盒": "qq音乐", "酷狗儿": "酷狗音乐",
    "文件管理气": "文件管理器", "资源管理器儿": "资源管理器",
}


# ===== 语音识别增强：读音逆映射 + 应用名模糊匹配 =====
# Paraformer 是纯声学模型，没有热词/语言模型偏置：英文缩写会被听成中文读音
# （WPS→「达不溜皮爱斯」、Edge→「爱及」），应用名也会听错一两字（记事本→既事本）。
# 逐条手写纠错打地鼠不是办法，这里复用 TTS 前端同一张读音表做逆映射，
# 再对「本机真实应用索引」做编辑距离模糊匹配，让语音一响就能叫开应用。
_ASR_PRON_KEYS = (
    "AI", "API", "APP", "CPU", "GPU", "USB", "WPS", "QQ", "WIFI", "GPT",
    "URL", "HTML", "HTTP", "WINDOWS", "EDGE", "CHROME", "STEAM", "PDF",
    "EXCEL", "VIP", "UI", "PC", "VS", "GB", "MB", "KB",
)
# 读音被听错两字、自动逆映射够不着的，显式补几个高频项。
# 另外：TTS 字母音译表用的是「基/踢/艾勒」这套带调读法，缩写整词表为了贴合
# ASR 实际输出仍保留「记/提/艾欧」；这里把新读法与 ASR 常见同音误写一起做成
# 精确别名，先于模糊匹配执行——既让两种念法都能叫开缩写，也挡住短读音蹭词
# （例如「踢踢艾斯」曾被 3 字读音「维艾斯」模糊命中，切成「踢vs」）。
_ASR_PRON_EXTRA = {
    "爱及": "edge", "爱吉": "edge", "达不溜皮爱斯": "wps", "达不溜批艾斯": "wps",
    "达不溜皮": "wps", "达不溜批": "wps",
    "扣扣": "qq", "微星": "微信", "既事本": "记事本", "既事薄": "记事本",
    "西批优": "cpu", "嬉皮油": "cpu", "基批优": "gpu", "麂皮油": "gpu",
    "基批踢": "gpt", "踢踢艾斯": "tts", "优阿尔艾勒": "url",
    "艾尺踢艾姆艾勒": "html", "艾尺踢踢批": "http",
    "基必": "gb", "基赫兹": "ghz",
    # ASR 把「艾斯」写成单个拉丁字母 s（真实语音出现过「打开达不溜皮s」）
    "达不溜皮s": "wps", "达不溜批s": "wps",
}


def _auto_pron_aliases():
    """从 TTS 前端的字母表/缩写表自动生成「中文读音 → 缩写」别名。

    缩写整词表为贴合 ASR 实际输出保留「记/提/艾欧」，而字母音译表已换成
    「基/踢/艾勒」这套带调读法；以前靠手写别名补另一版，改一次字母表就漏一批。
    这里对两种读音都生成别名，以后改前端自动同步，不再打地鼠。
    """
    out = {}
    try:
        import pet_voice as _pv
        for key, pron in _pv._EN_WORDS.items():
            spell = "".join(_pv._EN_LETTER.get(c.upper(), "")
                            for c in key if c.isalpha())
            for p in (str(pron or "").lower(), spell.lower()):
                # 此处在模块加载期求值，_cn_only 还没定义，内联判断纯中文
                if len(p) >= 2 and all("\u4e00-\u9fff" <= c <= "\u9fff" for c in p):
                    out.setdefault(p, key.lower())
    except Exception:
        pass
    return out


_ASR_PRON_AUTO = _auto_pron_aliases()
# 手写项覆盖自动项（更贴合真实 ASR 误写）；两字缩写读音单独严格处理。
_ASR_PRON_STRICT = {p for p in _ASR_PRON_AUTO if len(p) <= 2}
_ASR_PRON_EXTRA = dict(_ASR_PRON_AUTO, **_ASR_PRON_EXTRA)
# 长读音必须先替换：否则「达不溜皮爱斯」会被短项「达不溜皮」切成「wps爱斯」。
_ASR_PRON_ITEMS = sorted(_ASR_PRON_EXTRA.items(), key=lambda kv: -len(kv[0]))


def _edit_dist(a, b):
    """小串编辑距离；长度差过大直接放弃，避免长文本拖慢每句识别。"""
    if abs(len(a) - len(b)) > 2:
        return 99
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _cn_only(s):
    return bool(s) and all("\u4e00-\u9fff" <= c <= "\u9fff" for c in s)


def _asr_pronunciation(s):
    """把 ASR 听出的中文读音还原成英文缩写（读音表来自 TTS 前端，容错 1~2 字）。

    只在纯中文片段里替换，且左右不能贴着英文字母：否则「打开WPS」里
    的「开W」会被短读音模糊命中，切成「打kbPS」这种坏串。
    """
    if not s or not re.search(r"[\u4e00-\u9fff]", s):
        return s
    # 剥掉动词前缀后的「核心」：两字缩写读音只在整句就是它时替换，
    # 否则「打开爱踢足球」会被切成「打开it足球」。品牌音译（扣扣→qq）
    # 不在严格集合里，照旧允许子串替换，否则「打开扣扣浏览器」会失效。
    core = re.sub(r"^(?:打开|开启|启动|运行|开一下|开个|开下|来个|点开|"
                  r"切到|切换到|开开|帮我开|给我开|请开|开)", "", s)
    for k, v in _ASR_PRON_ITEMS:
        if k in _ASR_PRON_STRICT:
            if core == k:
                s = core.replace(k, v)
            continue
        if k in s:
            s = s.replace(k, v)
    try:
        import pet_voice as _pv
        words = _pv._EN_WORDS
    except Exception:
        return s
    for key in _ASR_PRON_KEYS:
        pron = (words.get(key) or "").lower()
        n = len(pron)
        if n < 2 or not _cn_only(pron):
            continue
        # 2 字读音容错会蹭到「记事」「打开」这类普通词，只认精确匹配；
        # 3~4 字容 1 字，更长的读音（如「达不溜批艾斯」）容 2 字。
        tol = 0 if n <= 2 else (1 if n <= 4 else 2)
        hit = -1
        for i in range(0, max(0, len(s) - n + 1)):
            win = s[i:i + n]
            if not _cn_only(win):
                continue
            # 只挡 ASCII 字母边界；中文 isalpha() 也是 True，不能用它判断
            if i > 0 and re.match(r"[A-Za-z]", s[i - 1]):
                continue
            if i + n < len(s) and re.match(r"[A-Za-z]", s[i + n]):
                continue
            if _edit_dist(win, pron) <= tol:
                # 容错的窗口必须和读音同首字：否则 tol=2 的长读音会蹭到偏移窗口，
                # 实测「打开优阿尔艾欧」被切成「打url欧」（丢掉「打开」，路由失败）。
                if tol and win[0] != pron[0]:
                    continue
                hit = i
                break
        if hit >= 0:
            s = s[:hit] + key.lower() + s[hit + n:]
    return s


_APP_NAME_INDEX = {"items": [], "ts": 0.0}


def _app_name_index(ttl=180):
    """全部可被语音叫开的名字 → 启动目标，供模糊匹配用（带缓存，不每句扫盘）。"""
    now = time.time()
    if _APP_NAME_INDEX["items"] and now - _APP_NAME_INDEX["ts"] < ttl:
        return _APP_NAME_INDEX["items"]
    out = []
    for k, v in APP_ALIASES.items():
        if str(v).endswith(":"):
            out.append((k, v, False, k))
        else:
            real = _resolve_alias(v)
            if real:
                out.append((k, real, True, k))
    for n, p in _installed_apps():
        out.append((n, p, True, n))
    for n, aid in _start_apps():
        for alias in [n] + [k for k, v in AUMID_ALIASES.items() if v == n]:
            out.append((alias, "aumid:" + aid, False, alias))
    for a in (pet_desktop.list_apps() if pet_desktop else []):
        n = str(a.get("name", "") or "")
        if n:
            out.append((n, a.get("path", ""), True, n))
    _APP_NAME_INDEX.update(items=out, ts=now)
    return out


# 纯应用名也能开，但别把闲聊误判成开软件
_BARE_DENY = re.compile(
    r"(?:怎么|为什么|什么|吗|呢|是不是|好不好|有没有|聊|说|讲|写|查|关|别|"
    r"不要|没|谁|几|哪|能不能|帮|给|想|要|喜欢|觉得)")
_BARE_TAIL = re.compile(r"(?:吧|呗|啊|呀|嘛|一下|来|个|儿)+$")


def _bare_app_name(text):
    """裸命令剥掉句尾语气词后、且确实命中应用索引的名字。

    「计算器呀」「画图吧」这类 ASR 常带尾巴，语音访问类产品也靠同一步规整；
    规范名要交给查索引/启动链路复用，否则意图判成了、索引却查不到。
    """
    if len(text) > 12 or _BARE_DENY.search(text):
        return ""
    s = _BARE_TAIL.sub("", text).strip()
    return s if len(s) >= 2 and _find_app(s) is not None else ""


def _bare_app_intent(text):
    """整句就是（或近似是）一个应用名时，视为开应用意图，不必先说「打开」。"""
    return bool(_bare_app_name(text))

# 开始菜单 / 注册表索引：让「打开 X」不再只靠写死的别名表，
# 用户装过的软件（WPS、微博、IDEA…）也能被语音叫开。
_INSTALLED = {"apps": [], "ts": 0.0}
# UWP / 商店应用没有 exe，必须走 AUMID 由 Shell 激活（Windows 语音访问同款做法）
_START_APPS = {"items": [], "ts": 0.0, "tried": False}
# Get-StartApps 返回的是英文显示名，补一层中文叫法，语音才叫得动商店应用
AUMID_ALIASES = {
    "商店": "Microsoft Store", "应用商店": "Microsoft Store", "微软商店": "Microsoft Store",
    "游戏栏": "Game Bar", "xbox游戏栏": "Game Bar", "录屏": "Game Bar",
    "待办": "Microsoft To Do", "微软待办": "Microsoft To Do", "清单": "Microsoft To Do",
    "英伟达控制面板": "NVIDIA Control Panel", "显卡设置": "NVIDIA Control Panel",
    "剪辑": "Microsoft Clipchamp", "视频剪辑": "Microsoft Clipchamp",
    "团队": "Microsoft Teams", "outlook": "Outlook", "邮件": "Outlook",
    "安全中心": "Windows Security", "windows安全中心": "Windows Security",
}


def _start_apps(ttl=600):
    """Get-StartApps 拿 AUMID：覆盖计算器/照片/设置/商店等没有 exe 的应用。"""
    now = time.time()
    if _START_APPS["items"] and now - _START_APPS["ts"] < ttl:
        return _START_APPS["items"]
    if _START_APPS["tried"] and now - _START_APPS["ts"] < 60:
        return []                       # 刚失败过，别每句话都去开一次 PowerShell
    items = []
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             # PowerShell 默认按系统 OEM 代码页输出，中文显示名会变成乱码
             # （「记事本」→「±」），UWP 索引等于没有。强制 UTF-8 再解码。
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
             "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
            timeout=12, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        import json as _json
        data = _json.loads(out.decode("utf-8", "ignore") or "[]")
        if isinstance(data, dict):
            data = [data]
        for d in data:
            n, aid = str(d.get("Name") or "").strip(), str(d.get("AppID") or "").strip()
            if n and aid and "!" in aid:
                items.append((n, aid))
    except Exception as e:
        print("[pet] start-apps index: %s" % str(e)[:120], flush=True)
    _START_APPS.update(items=items, ts=now, tried=True)
    return items


def _installed_apps(ttl=180):
    """索引开始菜单快捷方式 + 注册表 App Paths，返回 [(显示名, 真实路径)]。"""
    now = time.time()
    if _INSTALLED["apps"] and now - _INSTALLED["ts"] < ttl:
        return _INSTALLED["apps"]
    out = {}

    def add(name, path):
        key = str(name or "").lower().replace(" ", "")
        if key and path and key not in out:
            out[key] = (str(name), str(path))

    roots = [
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                     r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("APPDATA", ""),
                     r"Microsoft\Windows\Start Menu\Programs"),
    ]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for base, dirs, files in os.walk(root):
            for f in files:
                if f.lower().endswith(".lnk"):
                    add(os.path.splitext(f)[0], os.path.join(base, f))
            if base[len(root):].count(os.sep) >= 2:
                dirs[:] = []          # 只看两层，别把整个开始菜单翻个底朝天
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                k = winreg.OpenKey(
                    hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
            except OSError:
                continue
            i = 0
            while True:
                try:
                    exe = winreg.EnumKey(k, i)
                    i += 1
                except OSError:
                    break
                try:
                    sub = winreg.OpenKey(k, exe)
                    val, _ = winreg.QueryValueEx(sub, "")
                    add(os.path.splitext(exe)[0], val.strip('"'))
                except OSError:
                    pass
            winreg.CloseKey(k)
    except Exception:
        pass
    apps = list(out.values())
    _INSTALLED.update(apps=apps, ts=now)
    return apps


def _resolve_alias(target):
    """把 msedge / chrome / qqmusic 这类裸命令解析成真实可启动的文件路径。

    别名表里指向同一命令的所有中文名/英文名就是天然的查找词：
    「edge」「浏览器」「微软浏览器」→ 开始菜单里的 Microsoft Edge.lnk。
    """
    import shutil
    t = str(target or "").strip().strip('"')
    if not t:
        return ""
    if os.path.isfile(t):
        return t
    first = t.split()[0]
    p = shutil.which(t)
    if p and os.path.isfile(p):
        return p
    if " " in t:
        p = shutil.which(first)
        if p and os.path.isfile(p):
            return p + t[len(first):]        # 例如 mmc.exe devmgmt.msc
    exe = (first if first.lower().endswith(".exe") else first + ".exe").lower()
    words = [k for k, v in APP_ALIASES.items() if v == t] or [first]
    best, score = "", 1e9
    for name, path in _installed_apps():
        nl = name.lower().replace(" ", "")
        base = os.path.basename(path).lower()
        if base == exe:
            sc = -10
        elif nl == first.lower():
            sc = -5
        else:
            sc = 1e9
            for w in words:
                wl = w.lower().replace(" ", "")
                if len(wl) > 1 and wl in nl:
                    sc = min(sc, abs(len(nl) - len(wl)))
        if sc < score and sc <= 4:
            best, score = path, sc
    return best if best and os.path.isfile(best) else ""


# ===== 实体读音索引：把「手写纠错表」升级成「从本机实体自动派生的音素归一」=====
# 候选集不写死：别名表、桌面图标、开始菜单、UWP 应用每次刷新自动并入，
# 于是新装软件 / 新别名天然可唤，不必再补一条规则。ASR 同音误写由
# pet_pron_index 依据 Kokoro 词典的音素距离自动容差（既事本→记事本）。
_PRON_IDX = {"names": [], "ts": 0.0, "ttl": 300.0}
# 固化回归自检结果缓存：任何改动导致退化，/api/pet/voice 里立刻可见
SELFCHECK = {"result": None, "ts": 0.0, "ttl": 60.0, "running": False}


def _selfcheck_work():
    SELFCHECK["running"] = True
    try:
        import pet_selfcheck
        r = pet_selfcheck.run(sys.modules[__name__], pet_voice)
    except Exception as e:
        r = {"ok": False, "pass": 0, "total": 0,
             "sections": {}, "fails": [{"detail": "%s: %s" % (type(e).__name__, str(e)[:120])}]}
    SELFCHECK.update(result=r, ts=time.time(), running=False)


def selfcheck(force=False):
    """后台跑固化回归：首次构建应用索引要几秒，绝不阻塞 HTTP 请求。

    force=1 时同步执行并返回完整结果（验收脚本用）。
    """
    now = time.time()
    if (not force and SELFCHECK["result"] is not None
            and now - SELFCHECK["ts"] < SELFCHECK["ttl"]):
        return SELFCHECK["result"]
    if force:
        _selfcheck_work()
        return SELFCHECK["result"]
    if not SELFCHECK["running"]:
        threading.Thread(target=_selfcheck_work, daemon=True).start()
    return {"pending": True, "running": SELFCHECK["running"],
            "note": "自检后台运行中，稍后查 /api/pet/selfcheck"}


def _pron_candidates():
    now = time.time()
    if _PRON_IDX["names"] and now - _PRON_IDX["ts"] < _PRON_IDX["ttl"]:
        return _PRON_IDX["names"]
    names = []
    try:
        names += list(APP_ALIASES.keys())
        names += [n for n, _ in _installed_apps()]
        names += [str(a.get("name", "") or "")
                  for a in (pet_desktop.list_apps() if pet_desktop else [])]
        names += [n for n, _ in _start_apps()]
    except Exception:
        pass
    # 去重、去空、只留含中文或英文的实体名（纯符号/路径不当候选）
    seen, out = set(), []
    for n in names:
        n = str(n or "").strip()
        k = n.lower().replace(" ", "")
        if not k or k in seen or not re.search(r"[\u4e00-\u9fffA-Za-z]", n):
            continue
        seen.add(k)
        out.append(n)
    _PRON_IDX.update(names=out, ts=now)
    return out


def _pron_index_normalize(core, original):
    """只在「确实想开某个程序」的语境下，把核心串按音素归一到规范实体名。

    闲聊句子不进这里，避免「我在记事本上写字」被改成应用名；
    置信度不够就原样返回，交给既有链路，绝不硬猜。
    """
    if not pet_pron_index or not core:
        return core
    # 不能调 _bare_app_intent：它内部会 _find_app → _app_target → 本函数，形成递归。
    # 这里内联同样的「裸命令语境」条件，但不查应用索引。
    is_cmd = (bool(VOICE_OPEN_INTENT.search(str(original or "")))
              or (len(core) <= 12 and not _BARE_DENY.search(core)))
    if not is_cmd:
        return core
    if not _cn_only(core):
        return core                      # 英文缩写由 _asr_pronunciation 负责
    hit, dist, _ = pet_pron_index.normalize(core, _pron_candidates())
    return hit if hit else core


def _app_target(text):
    s = _asr_pronunciation(str(text or ""))
    # 同一句连喊多遍是真人最常见的不耐烦表现（「打开微信打开微信打开微信」
    # 「微信微信」）。不折叠的话应用名会变成「微信微信微信」，索引查不到，
    # 整句回落到云端模型，模型就瞎编一句「开了，微信」——桌面其实没动静。
    for _ in range(3):
        folded = re.sub(r"(.{2,10}?)\1{1,}", r"\1", s)
        if folded == s:
            break
        s = folded
    # 唤醒词可连着喊（「白猫白猫打开微信」），用 + 重复剥，别让前缀把应用名顶掉
    s = re.sub(r"^\s*(?:(?:白毛酱|猫酱|白猫|白毛|小满|猫猫|麻烦你|帮我|请|麻烦"
               r"|你能不能|你能|可以|给我|把)\s*)+", "", s)
    s = re.sub(r"(?:打开|开启|启动|运行|开一下|开个|开下|开了|开上|开好|来个|来一个|切到|切换到|开开|把|点开|给|我想|我要|大开|搭开|拉开|拉起|拉上来|拉出来|拉一下|调出|唤起|呼出)\s*", "", s)
    # 「帮我开QQ浏览器」里的「帮我」在前一步已被吃掉，剩一个动词「开」会
    # 让 tl 变成「开qq浏览器」，泛称「浏览器」反而比「QQ浏览器」分更高。
    s = re.sub(r"^(?:帮我|给我|请|麻烦)?(?:开|开下|开开)\s*", "", s)
    s = re.sub(r"(?:吧|呗|一下|好不好|行吗|可以吗|给我|帮我|谢谢|好不好|好不好呀|的那个|那个)", "", s)
    s = s.strip(" ，。！？、:：")
    for k, v in ASR_APP_FIX.items():
        if k in s:
            s = s.replace(k, v)
    # 手写精确层之后，再用音素索引兜底：同音/近音误写自动归一到规范实体名，
    # 且候选集来自本机真实应用索引，新装软件无需补表。
    return _pron_index_normalize(s, text)


def _find_app(text):
    """返回 (显示名, 启动目标, 是否真实路径)：桌面图标、别名表、已装软件一起比贴近度。

    分数越小越贴近；短名不再抢走长名（「QQ音乐」不会被桌面「QQ」抢走），
    别名里指向没装/启动不了的程序会被丢掉，宁可如实说打不开也不假装开了。
    """
    t = _app_target(text)
    if not t:
        return None
    tl = t.lower().replace(" ", "")
    cands = []                      # (分数, 显示名, 目标, is_path)
    exact_names = set()             # 与指令完全同名的候选：用来区分「品牌别称」和「ASR 残片」

    # 用户点名的程序在别名表里、但本机根本没装：直接说打不开，
    # 别退回去用「浏览器」「qq」这类泛称乱开一个不相干的软件。
    for k, v in APP_ALIASES.items():
        if (k.lower().replace(" ", "") == tl and not str(v).endswith(":")
                and not _resolve_alias(v)):
            return None

    # 桌面图标：完全相等，或用户说的是桌面名的短称（长度差 ≤2）
    desktop_exact = None
    for a in (pet_desktop.list_apps() if pet_desktop else []):
        n = str(a.get("name", "") or "")
        nl = n.lower().replace(" ", "")
        if not nl:
            continue
        if nl == tl:
            exact_names.add(nl)
            cands.append((0, n, a.get("path", ""), True))
            if desktop_exact is None:
                desktop_exact = (n, a.get("path", ""), True)
        elif tl in nl and len(nl) - len(tl) <= 2:
            cands.append((2 + (len(nl) - len(tl)), n, a.get("path", ""), True))

    # 桌面图标完全同名时不必再跑 PowerShell / 注册表索引：冷启动那几秒
    # 正是「语音说了打开微信、半天才有反应」的来源，这里毫秒级短路。
    if desktop_exact:
        return desktop_exact

    # 别名白名单：先看贴近度，再确认本机真有这个程序
    for k, v in APP_ALIASES.items():
        kl = k.lower().replace(" ", "")
        if not kl:
            continue
        if kl == tl:
            exact_names.add(kl)
            sc = 0
        elif kl in tl:                       # 别名完整出现在指令里
            sc = 1 + (len(tl) - len(kl)) * 0.1
            # 短名只是指令的前缀（「qq」抢「qq浏览器」、ASR 残片「qq五」把
            # QQ 主程序叫出来）：让更贴近的真名优先，宁可不开也不乱开。
            if len(tl) > len(kl):
                sc += 3.0
        elif len(tl) > 1 and tl in kl:       # 只说了一半，作兜底
            sc = 3 + (len(kl) - len(tl)) * 0.1
        else:
            continue
        if str(v).endswith(":"):
            cands.append((sc, k, v, False))   # ms-settings: 这类协议交给 start
            continue
        real = _resolve_alias(v)
        if real:
            cands.append((sc, k, real, True))

    # 商店 / UWP 应用（无 exe，只能由 Shell 按 AUMID 激活）
    for name, aid in _start_apps():
        names = [name] + [k for k, v in AUMID_ALIASES.items() if v == name]
        best = None
        for alias in names:
            nl = alias.lower().replace(" ", "")
            if len(nl) <= 1:
                continue
            if nl == tl:
                exact_names.add(nl)
                sc = -0.5
            elif nl in tl:
                sc = 1.5 + (len(tl) - len(nl)) * 0.1
                if len(tl) > len(nl):
                    sc += 3.0
            elif tl in nl and len(nl) - len(tl) <= 4:
                sc = 2 + (len(nl) - len(tl)) * 0.1
            else:
                continue
            if best is None or sc < best[0]:
                best = (sc, alias)
        if best:
            cands.append((best[0], best[1], "aumid:" + aid, False))

    # 开始菜单 / 注册表里真实装过的软件，用户自己装的也能语音叫开
    for name, path in _installed_apps():
        nl = name.lower().replace(" ", "")
        if len(nl) <= 1:
            continue
        if nl == tl:
            exact_names.add(nl)
            sc = 0
        elif nl in tl:
            sc = 1.5 + (len(tl) - len(nl)) * 0.1
            if len(tl) > len(nl):
                sc += 3.0
        elif tl in nl and len(nl) - len(tl) <= 4:
            sc = 2 + (len(nl) - len(tl)) * 0.1
        else:
            continue
        cands.append((sc, name, path, True))

    # 模糊兜底：ASR 把名字听错一两个字时，拿本机真实应用索引做编辑距离匹配。
    # 索引是自动生成的，不用为每个新误识别再手写一条纠错规则。
    if not cands and len(tl) >= 2:
        best = None
        for alias, target, ip, disp in _app_name_index():
            nl = alias.lower().replace(" ", "")
            if len(nl) < 2 or abs(len(nl) - len(tl)) > 2:
                continue
            d = _edit_dist(nl, tl)
            if d <= (1 if len(tl) <= 4 else 2) and (best is None or d < best[0]):
                best = (d, disp, target, ip)
        if best:
            cands.append((8 + best[0], best[1], best[2], best[3]))

    if not cands:
        return None
    cands.sort(key=lambda c: c[0])
    _, n, p, ip = cands[0]
    nl = n.lower().replace(" ", "")
    # 只剩「短名前缀」赢且没有同名精确候选 = ASR 残片（「qq五」「扣扣椅」）。
    # 这种时候绝不把 QQ 主程序叫出来，交回统一入口当闲聊/追问处理。
    if nl != tl and nl in tl and nl not in exact_names:
        return None
    # 纯英文短缩写（it/cpu/gpu/tts…）本是「听懂了读音」而不是应用名：
    # 编辑距离会把它蹭到 et / wps 这类不相干程序上（实测「爱踢」→开 et）。
    # 只认同名精确候选，不同名就交回统一入口，宁可不乱开。
    if tl.isascii() and tl.isalnum() and len(tl) <= 4 and nl != tl:
        return None
    return (n, p, ip)


def _lnk_targets(path):
    """不依赖 COM，从 .lnk 抠出 (真实 exe 全路径, 进程名)。

    ShellExecuteW 对 .lnk 是个黑盒：返回 >32 只代表「请求已交给 Shell」，
    目标程序到底起没起来完全不知道。桌面应用语音唤起时灵时不灵就卡在这。

    实测哔哩哔哩.lnk：路径**不是**一条连续字符串，而是 LinkInfo 里
    LocalBasePath（Unicode，`C:\\Program Files\\bilibili`，前面 2 字节是
    CountCharacters=25）+ CommonPathSuffix（`哔哩哔哩.exe`）分开存，而且
    UTF-16LE 起点是奇数偏移。旧版只按「连续 C:\\...exe」正则匹配，永远
    返回空，于是启动链最后一级把 not exe 当成成功，日志报 launch lnk ok
    但桌面什么都没起来。这里按结构精确拼装，拿不到全路径也至少给出
    进程名，让进程存活校验有依据。
    """
    try:
        b = open(path, "rb").read()
    except Exception:
        return "", ""
    # 1) 连续完整路径（英文路径的 lnk 常这样存）
    texts = [b.decode("latin-1", "ignore"),
             b.decode("utf-16-le", "ignore"),
             b[1:].decode("utf-16-le", "ignore")]
    for t in texts:
        for hit in re.findall(r"[A-Za-z]:\\[^\x00\r\n]{2,240}?\.exe", t, re.I):
            hit = hit.strip().strip('"')
            if os.path.isfile(hit):
                return hit, os.path.basename(hit)
    # 2) 抠出 .exe 文件名（进程校验用，中文名/驼峰名都认）
    proc = ""
    for t in texts:
        m = re.search(r"([^\x00-\x1f\\/]{1,120}\.exe)", t, re.I)
        if m:
            proc = m.group(1).strip()
            break
    # 3) 按 LinkInfo 的 CountCharacters 拼 LocalBasePath + CommonPathSuffix
    if proc:
        for m in re.finditer(rb"[A-Za-z]\x00:\x00\\\x00", b):
            st = m.start()
            n = int.from_bytes(b[max(0, st - 2):st], "little") if st >= 2 else 0
            s = b[st:st + 600].decode("utf-16-le", "ignore")
            base = (s[:n] if 0 < n < 300 else s.split("\x00", 1)[0]).rstrip("\x00 ")
            for cand in (base + "\\" + proc, base + proc):
                if os.path.isfile(cand):
                    return cand, proc
    return "", proc


def _lnk_exe(path):
    return _lnk_targets(path)[0]


def _proc_names():
    """纯 Win32 进程快照枚举进程名，不派生 tasklist 子进程。

    后端在受限进程链里时，tasklist 这类子进程可能拿不到完整列表或超时，
    导致明明微信开着却被判「没起来」。Toolhelp32 是进程内 API，最可靠。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [ctypes.c_void_p,
                                        ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [ctypes.c_void_p,
                                       ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        invalid = ctypes.c_void_p(-1).value
        if not snap or snap == invalid:
            return set()
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        names = set()
        try:
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                names.add(str(e.szExeFile).lower())
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return names
    except Exception:
        return set()


def _proc_alive(exe, seconds=1.4):
    """按镜像名确认程序真的在跑；单例程序由已有进程接手激活时同样算成功。"""
    base = os.path.basename(exe).lower()
    stem = os.path.splitext(base)[0]
    for _ in range(max(1, int(seconds / 0.2))):
        time.sleep(0.2)
        names = _proc_names()
        if names:
            if base in names or any(n.startswith(stem) for n in names):
                return True
            continue
        try:  # 快照不可用时退回 tasklist
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq " + base, "/NH"],
                timeout=2, stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL).decode("utf-8", "ignore")
            if stem in out.lower():
                return True
        except Exception:
            pass
    return False


# 后端由 WorkBuddy(Electron) 拉起，会话里被注入了一整套 Node/Electron/
# 沙箱变量。只清 ELECTRON_RUN_AS_NODE 和 NODE_OPTIONS 不够：实测微信 4.0
# 仍会 rc=5 秒退，而把这一整组前缀全清掉后 Popen 一次就起来。
# 保留 PATH/SystemRoot/APPDATA/USERPROFILE 等系统必需变量。
_GUI_ENV_DROP = ("ELECTRON_", "NODE_", "CODEBUDDY_", "WORKBUDDY_",
                 "WBNET_", "WBNET_", "SANDBOX_", "VSCODE_")


def _gui_env():
    """启动 GUI 程序用的干净环境（贴近用户双击时的 explorer 上下文）。"""
    env = os.environ.copy()
    for k in list(env):
        if k.upper().startswith(_GUI_ENV_DROP):
            env.pop(k, None)
    return env


_LAUNCH_DIAG = {"last": "", "ts": 0.0}


_GUI_LOCK = threading.Lock()

# 主程序被强杀后残留的容器进程（微信 4.0 的 WMPF 运行时），会占住单实例锁。
# AndrowsSvr.exe 是 Session 0 的常驻服务，非管理员 OpenProcess 一律 ERROR_ACCESS_DENIED(5)，
# 微信正常运行时它也一直在，不该算「残留」、更不该拿来判「必须重启」。
_STALE_HELPERS = {
    "weixin.exe": ["WeChatAppEx.exe", "AndrowsStore.exe",
                   "AndrowsDlSvr.exe", "AndrowsAssistant.exe"],
}


def _any_running(names):
    """这些辅助进程里是否有还活着的。"""
    snap = _proc_names()
    if snap:
        return any(str(n).lower() in snap for n in names)
    for n in names:
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq " + n, "/NH"], timeout=2,
                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).decode("utf-8", "ignore")
            if n.split(".")[0].lower() in out.lower():
                return True
        except Exception:
            pass
    return False


def _proc_pids(names):
    """按镜像名取 PID 列表（Win32 快照，不依赖 tasklist 的会话权限）。"""
    wanted = {str(n).lower() for n in names}
    try:
        from ctypes import wintypes

        class PE(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        invalid = ctypes.c_void_p(-1).value
        if not snap or snap == invalid:
            return []
        e = PE(); e.dwSize = ctypes.sizeof(e)
        out = []
        try:
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                n = str(e.szExeFile).lower()
                if n in wanted:
                    out.append((n, int(e.th32ProcessID)))
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return []


def _terminate_stale(names):
    """精确终止残留容器，逐个按 PID 处理，跳过打不开的服务级进程。

    taskkill /F /IM 只要名单里有一个拒绝访问就整组失败，实测会把 7 个本来
    能正常终止的 WeChatAppEx / Androws 容器一起留着，进而误判成「必须重启电脑」。
    """
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    killed, blocked = [], []
    for name, pid in _proc_pids(names):
        h = k32.OpenProcess(0x0001, False, pid)      # PROCESS_TERMINATE
        if not h:
            blocked.append(name)
            continue
        ok = k32.TerminateProcess(h, 0)
        k32.CloseHandle(h)
        (killed if ok else blocked).append(name)
    return killed, blocked


# 实测（v2.21）：微信 4.0 的 WMPF 运行时在「清过注入变量」的环境里会 rc=5 秒退，
# 而完整用户环境的独立代理 0.67s 就能拉起来。所以代理不再 pop 任何环境变量。
_LAUNCH_AGENT = "import os,sys;os.startfile(sys.argv[1])"


def _launch_env(kind):
    """不同应用对注入环境的敏感度不同，按档给出代理环境。

    实测：微信 4.0 (WMPF) 在清掉 110 个注入变量的环境里 rc=5，要完整环境；
    Electron 应用则可能被 ELECTRON_RUN_AS_NODE=1 带偏成 Node 模式。
    不再赌单一环境，让启动链逐级实证：完整 → 只去 Electron/Node 注入 → 干净。
    """
    e = os.environ.copy()
    if kind == "noelectron":
        return {k: v for k, v in e.items()
                if not k.upper().startswith("ELECTRON_")
                and k.upper() not in ("NODE_OPTIONS", "NODE_EXTRA_CA_CERTS")}
    if kind == "clean":
        return _gui_env()
    return e


# 实测：哔哩哔哩(Electron) 在 full 环境里因 ELECTRON_RUN_AS_NODE=1 启动即退
# （0.5s 出现、1s 消失、无窗口），noelectron/clean 则稳定存活 6 秒以上；
# 微信 4.0(WMPF) 怕的是清掉 110 个注入变量的 clean，不是只去 Electron/Node
# 注入的 noelectron。所以 noelectron 优先，full 降为最后兜底。
_LAUNCH_ENVS = ("noelectron", "clean", "full")


def _agent_launch(exe, env=None):
    """交给一个短命的独立进程调 Shell 启动，脱离后端的工作线程上下文。

    后端由 Electron 主程序拉起，某些工作线程里的 Shell 激活会失败，
    而独立进程（干净环境 + 自己的 COM/Shell 初始化）稳定可用。

    后端处在一个 Job Object 里时，连它派生的代理也继承限制，启动 GUI 程序
    一律 ERROR_ACCESS_DENIED(5) —— 实测后端上下文 Popen 微信 rc=5，而同样
    的干净环境在 Job 外一次就起来。CREATE_BREAKAWAY_FROM_JOB 让代理脱离
    Job；不允许 breakaway 的 Job 会抛异常，退回不带该标志的旧路径。
    """
    env = env if env is not None else os.environ.copy()
    base = 0x08000000                                   # CREATE_NO_WINDOW
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    last = None
    for flags in (base | breakaway, base):
        try:
            subprocess.Popen([sys.executable, "-c", _LAUNCH_AGENT, exe],
                             env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags)
            return True
        except Exception as e:
            last = e
    print("[pet] launch agent err: %s" % last, flush=True)
    return False


# 启动前后做进程快照差分时，这些是系统/工具链自己会派生、不能算目标的进程
_LAUNCH_NOISE = frozenset((
    "python.exe", "pythonw.exe", "explorer.exe", "conhost.exe", "cmd.exe",
    "dllhost.exe", "svchost.exe", "werfault.exe", "wermgr.exe", "audiodg.exe",
    "runtimebroker.exe", "backgroundtaskhost.exe", "searchhost.exe",
    "shellexperiencehost.exe", "openwith.exe", "tasklist.exe", "powershell.exe",
    # 工具会话自己派生的控制台工具：差分时绝不能把它们当成目标应用
    "sleep.exe", "curl.exe", "grep.exe", "find.exe", "bash.exe", "sh.exe",
    "cat.exe", "head.exe", "tail.exe", "sort.exe", "uniq.exe", "timeout.exe",
    "netstat.exe", "reg.exe", "wmic.exe", "git.exe", "node.exe", "tee.exe",
))


def _launch_lnk_verified(go_target):
    """多级落地，每级都按「进程真的出现」校验，绝不再假报成功。

    ShellExecuteW 返回 >32 只代表请求交给了 Shell。旧版在 exe 解析失败
    （中文路径 .lnk，如哔哩哔哩）时第 3 级用 not exe 无条件判成功，
    日志报 launch lnk ok、语音说「给你开了」，桌面却毫无动静。
    现在启动前先拍进程快照：拿到进程名就按名匹配，拿不到/名字不符就
    用前后差分看有没有新的非噪声进程冒出来，两条路都必须有实证。
    """
    exe, proc = _lnk_targets(go_target)
    env = _gui_env()
    _LAUNCH_DIAG["stale_blocked"] = False
    _LAUNCH_DIAG.pop("new_procs", None)
    _LAUNCH_DIAG.pop("observed", None)
    _LAUNCH_DIAG.pop("ghost", None)
    _LAUNCH_DIAG.pop("queued", None)
    before = _proc_names()
    probe = (proc or os.path.basename(exe)).lower()
    stem = os.path.splitext(probe)[0] if probe else ""

    if probe and (probe in before or any(n.startswith(stem) for n in before)):
        print("[pet] launch already running: %s" % probe, flush=True)
        return True

    def appeared(seconds=1.5, settle=2.0):
        """确认程序真起来了，且不是「启动即退」的幽灵进程。

        从 .lnk 抠到了进程名（绝大多数情况）就只按名字匹配：差分会把
        工具会话同时派生的 sleep.exe / curl.exe 之类误认成目标应用，
        实测就因此报了「launch agent ok」而桌面没动静。差分只在连名字
        都抠不到的极端情况下才启用，且排除整张工具链噪声表。
        settle：命中后再等 2.0 秒复查（v2.43 从 0.8 拉长），抓出
        「进程出现几秒后才消失」的幽灵启动，好让外层换下一档环境重试。
        """
        for _ in range(max(1, int(seconds / 0.25))):
            time.sleep(0.25)
            now = _proc_names()
            if not now:
                continue
            new = now - before - _LAUNCH_NOISE
            if new:
                _LAUNCH_DIAG["observed"] = sorted(new)[:12]
            if stem:
                if any(n.startswith(stem) for n in now):
                    if settle:
                        time.sleep(settle)
                        after = _proc_names()
                        if any(n.startswith(stem) for n in after):
                            return True
                        _LAUNCH_DIAG["ghost"] = stem
                        continue          # 起了又退，换下一档环境
                    return True
                continue
            if new:
                _LAUNCH_DIAG["new_procs"] = sorted(new)[:8]
                return True
        return False

    def shell_go(arg):
        """在临时清理过 ELECTRON_* 的环境里发起 Shell 激活。"""
        try:
            with _GUI_LOCK:
                saved = {k: os.environ.pop(k) for k in list(os.environ)
                         if k.upper().startswith("ELECTRON_")
                         or k.upper() in ("NODE_OPTIONS", "NODE_EXTRA_CA_CERTS")}
                try:
                    if arg.lower().endswith(".lnk"):
                        return bool(pet_desktop and pet_desktop.launch(arg))
                    os.startfile(arg)
                    return True
                finally:
                    os.environ.update(saved)
        except Exception as e:
            print("[pet] launch shell err: %s" % e, flush=True)
            return False

    # 0) 独立代理进程调 Shell 启动（最稳，脱离后端工作线程上下文）。
    #    不同 Electron/WMPF 应用吃不同环境，逐级实证，别赌单一组合。
    if exe:
        for kind in _LAUNCH_ENVS:
            if not _agent_launch(exe, _launch_env(kind)):
                continue
            if appeared(1.6):
                print("[pet] launch agent ok (%s): %s" % (kind, exe), flush=True)
                return True
            print("[pet] launch agent no process (%s): %s observed=%s" %
                  (kind, exe, _LAUNCH_DIAG.get("observed")), flush=True)

    # 1) Shell 直启真实 exe（等同双击），由 explorer 桌面上下文 CreateProcess
    if exe and shell_go(exe) and appeared(2.0):
        print("[pet] launch shell-exe ok: %s" % exe, flush=True)
        return True
    if exe:
        print("[pet] launch shell-exe no process: %s" % exe, flush=True)

    # 微信 4.0 主进程被强杀后常残留 WeChatAppEx / Androws 容器进程占着
    # 单实例锁，主程序再启动就 rc=5 秒退。只在明确启动失败时清理残留并重试。
    key = os.path.basename(exe).lower() if exe else probe
    stale = _STALE_HELPERS.get(key, []) if key else []
    if stale and (not probe or probe not in _proc_names()) and _any_running(stale):
        print("[pet] launch stale helpers: %s" % stale, flush=True)
        killed, blocked = _terminate_stale(stale)
        print("[pet] launch stale killed=%s blocked=%s" % (killed, blocked), flush=True)
        time.sleep(0.6)
        left = _any_running(stale)
        _LAUNCH_DIAG["stale_blocked"] = bool(left)
        _LAUNCH_DIAG["stale_killed"] = len(killed)
        if left:
            print("[pet] launch stale helpers still alive: %s" % blocked, flush=True)
        if exe and shell_go(exe) and appeared(1.5):
            print("[pet] launch shell-exe ok after cleanup: %s" % exe, flush=True)
            return True
        # 残留清掉后单实例锁才释放，再走一次独立代理（脱离后端工作线程上下文最稳）
        if exe and _agent_launch(exe, _launch_env("noelectron")) and appeared(2.0):
            print("[pet] launch agent ok after cleanup: %s" % exe, flush=True)
            return True

    # 2) 干净环境直接 Popen（无污染变量的场景下最快）
    if exe:
        try:
            p = subprocess.Popen([exe], shell=False, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env=env)
            time.sleep(0.35)
            if p.poll() is None or appeared(0.8):
                print("[pet] launch exe ok: %s" % exe, flush=True)
                return True
            print("[pet] launch exe exited rc=%s: %s" % (p.poll(), exe), flush=True)
            _LAUNCH_DIAG.update(last="Popen rc=%s（残留容器占单实例锁或环境注入）" % p.poll(),
                                ts=time.time())
        except Exception as e:
            print("[pet] launch exe err: %s" % e, flush=True)
            _LAUNCH_DIAG.update(last="Popen 异常：%s" % str(e)[:80], ts=time.time())

    # 3) Shell 激活 .lnk（快捷方式可能带额外参数/工作目录）。
    #    这里以前是「exe 解析失败就无条件成功」的假成功源头，必须校验进程。
    if shell_go(go_target) and appeared(2.0):
        print("[pet] launch lnk ok: %s (probe=%s)" %
              (go_target, probe or "diff"), flush=True)
        return True
    print("[pet] launch lnk no process: %s" % go_target, flush=True)

    # 4) explorer.exe 代理
    for exarg in ([exe] if exe else []) + [go_target]:
        try:
            subprocess.Popen(["explorer.exe", exarg], shell=False,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=env)
            if appeared(1.2):
                print("[pet] launch explorer ok: %s" % exarg, flush=True)
                return True
        except Exception as e:
            print("[pet] launch explorer err: %s" % e, flush=True)
    print("[pet] launch FAILED all ways: %s (exe=%s probe=%s)" %
          (go_target, exe, probe), flush=True)
    _LAUNCH_DIAG.update(last="全部启动方式失败：%s" % (probe or os.path.basename(go_target)),
                        ts=time.time())
    _queue_launch(go_target, exe)
    return False


_LAUNCHER_SPAWN_AT = {"ts": 0.0}


_QUEUE_LAST = {}


def _launcher_alive():
    """v2.45：查常驻启动代理互斥体，已活着就别再白派生一个实例占 Job 名额。"""
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenMutexW.restype = ctypes.c_void_p
        h = k.OpenMutexW(0x00100000, 0, "Local\\ShirokoLauncher")
        if h:
            k.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def _launcher_result():
    """v2.45：读独立启动代理写回的真实落地结果，让诊断接口能查到最终结论。"""
    try:
        with open(os.path.join(DATA_DIR, "launch_result.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _queue_launch(target, exe=""):
    """启动链全失败时交给独立启动代理。

    后端若由受限工具会话拉起，会继承 Job Object 限制：实测同一份启动代码
    有时能把应用拉起来、有时三档环境都毫无进程。pet_launcher.py 由守护以
    CREATE_BREAKAWAY_FROM_JOB 拉起、在独立主线程里执行 Shell 启动，不受后端
    工作线程的 COM/Job 状态影响。这里也立刻试一次，成功就 1 秒内落地；
    失败还有 guardian 每 10 秒巡检消费队列兜底。
    """
    try:
        # 同一个目标 3 秒内只排一次：批量层和单指令层可能同时兜底，
        # 重复条目会让启动代理把同一个应用拉起两遍，互相顶死单实例锁。
        now = time.time()
        if now - _QUEUE_LAST.get(str(target), 0) < 3.0:
            _LAUNCH_DIAG["queued"] = True
            return True
        _QUEUE_LAST[str(target)] = now
        q = os.path.join(DATA_DIR, "launch_queue.jsonl")
        with open(q, "a", encoding="utf-8") as f:
            f.write(json.dumps({"target": target, "exe": exe,
                               "ts": time.time()}, ensure_ascii=False) + "\n")
        print("[pet] launch queued for launcher: %s" % target, flush=True)
        try:
            # 批量指令会同时写多条队列，启动器常驻时不必每条都 spawn 一个
            # 短命实例（互斥体会让多余实例立刻退出，纯属浪费）。
            if (time.time() - _LAUNCHER_SPAWN_AT["ts"] > 3.0
                    and not _launcher_alive()):
                _LAUNCHER_SPAWN_AT["ts"] = time.time()
                subprocess.Popen(
                    [sys.executable, os.path.join(ROOT, "pet_launcher.py")],
                    cwd=ROOT, env=_launch_env("noelectron"),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    # v2.45：与 guardian.spawn 一致，补齐 DETACHED_PROCESS，
                    # 否则受限会话拉起的常驻代理会被 Job 静默回收。
                    creationflags=0x08000000 | 0x00000008 | 0x01000000)
        except Exception as e:
            print("[pet] launcher direct spawn failed (guardian will retry): %s" % e,
                  flush=True)
        _LAUNCH_DIAG["queued"] = True
        return True
    except Exception as e:
        print("[pet] launch queue err: %s" % e, flush=True)
        return False


def _shell_launch(target):
    """Popen 被拒（UWP 存根 / 需要 elevation）时由 ShellExecute 激活，并校验真起来了。"""
    base = os.path.basename(target).lower()
    stem = os.path.splitext(base)[0]
    try:
        os.startfile(target)
    except Exception as e:
        print("[pet] launch shell err: %s" % e, flush=True)
        return False
    for _ in range(8):
        time.sleep(0.2)
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq " + base, "/NH"],
                timeout=2, stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL).decode("utf-8", "ignore")
            if stem in out.lower():
                return True
        except Exception:
            pass
    return False


_LAUNCH_LOCK = threading.Lock()     # 只保护字典和 per-key 锁表
_LAUNCH_KEY_LOCKS = {}
_LAUNCH_LAST = {}
_LAUNCH_RESULT = {}


def _launch_async(name, target, is_path):
    """并发保护：同一目标 6 秒内只启动一次，结果复用。

    语音指令会同时命中确定性路由和模型动作层，两个线程一起启动微信时，
    单实例锁会让两者互相顶死。连喊多遍时也不该让每句都跑一遍 7 秒的
    失败流程，否则后端被拖住、后面的话全都超时。

    v2.25：锁粒度从「全局一把」改成「按目标一把」，不同应用可以真正并行
    启动；批量指令不再被这把锁排成一条队，这是「一次性开多个」的关键。
    """
    key = str(target)
    with _LAUNCH_LOCK:
        lk = _LAUNCH_KEY_LOCKS.setdefault(key, threading.Lock())
    with lk:
        now = time.time()
        # 成功后 6 秒内不重复启动（防双开顶死单实例锁）；失败只挡 1.5 秒，
        # 否则用户说「再拉一次」会被去重直接复用上次的 False，白喊一遍。
        cool = 1.5 if _LAUNCH_RESULT.get(key) is False else 6.0
        if now - _LAUNCH_LAST.get(key, 0) < cool:
            print("[pet] launch dedup(%ss): %s" % (cool, key), flush=True)
            return _LAUNCH_RESULT.get(key, True)
        _LAUNCH_LAST[key] = now
        # v2.43：诊断按目标分桶。原来全局 _LAUNCH_DIAG 会串台——用户点名
        # WPS，回执却报「全部启动方式失败：哔哩哔哩.exe」。每次启动前清掉
        # 上一次的残留，结束后把本次诊断存到对应 key，回执只取本目标的。
        _LAUNCH_DIAG["last"] = ""
        _LAUNCH_DIAG["ts"] = now
        _LAUNCH_DIAG.pop("queued", None)
        _LAUNCH_DIAG.pop("stale_blocked", None)
        ok = _launch_async_locked(name, target, is_path)
        _LAUNCH_RESULT[key] = ok
        snap = dict(_LAUNCH_DIAG)
        snap["ts"] = time.time()
        snap["target"] = key
        _LAUNCH_DIAG_BY_KEY[key] = snap
        return ok


_LAUNCH_DIAG_BY_KEY = {}


def _diag_for(key):
    """取该目标最近一次启动诊断；超过 2 分钟视为过期，退回全局快照。"""
    d = _LAUNCH_DIAG_BY_KEY.get(str(key))
    if d and time.time() - d.get("ts", 0) < 120:
        return d
    return dict(_LAUNCH_DIAG)


def _launch_async_locked(name, target, is_path):
    """启动动作：返回「有没有真的落地」，绝不嘴上说开了而桌面没动静。

    .lnk / AUMID / 协议仍放线程异步执行；直接 exe 则同步启动并做 0.5s 存活校验——
    像任务管理器这种要求管理员权限的程序，Popen 会成功但立刻带
    ERROR_ELEVATION_REQUIRED 退出，不校验就会假报「已经开了」。
    """
    if str(target).startswith("aumid:"):
        pass                                # 商店应用：交给 Shell 激活
    elif not is_path and not str(target).endswith(":"):
        real = _resolve_alias(target)
        if real:
            target, is_path = real, True
        else:
            print("[pet] launch miss: %s -> %s" % (name, target), flush=True)
            return False
    go_target, go_is_path = target, is_path

    # 桌面 .lnk 是最常用的应用入口。以前把它丢进 daemon 线程跑 ShellExecute，
    # 只看返回码 >32 就报「给你开了」，起没起来不校验也不打日志 —— 这正是
    # 「语音说了打开微信、她答给你开了、桌面却没动静」的根因。改成同步三级
    # 落地校验，确认进程真的出现才返回成功。
    if go_is_path and go_target.lower().endswith(".lnk"):
        return _launch_lnk_verified(go_target)

    # UWP / 商店应用：Shell 激活，5023（已在跑）本来就算开着。
    if go_target.startswith("aumid:"):
        try:
            os.startfile("shell:AppsFolder\\" + go_target[6:])
            print("[pet] launch aumid ok: %s" % go_target[6:], flush=True)
            return True
        except OSError as e:
            if getattr(e, "winerror", None) == 5023:
                print("[pet] launch aumid already running: %s" % go_target[6:], flush=True)
                return True
            print("[pet] launch aumid err: %s" % e, flush=True)
            _LAUNCH_DIAG.update(last="UWP Shell 激活失败：%s" % str(e)[:80],
                                ts=time.time())
            # 后端工作线程里 Shell 激活常被会话 Job 吞掉；真排队交给常驻启动代理，
            # 而不是让上层回执嘴上说「已经交给后台启动器了」。
            _queue_launch(go_target, "")
            return False

    if go_is_path and not go_target.lower().endswith((".lnk", ".url")):
        try:
            m = re.match(r"^(.+\.exe)\s+(.+)$", go_target, re.I)
            argv = ([m.group(1)] + m.group(2).split()) if m else [go_target]
            p = subprocess.Popen(argv, shell=False, env=_gui_env(),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            rc = p.poll()
            if rc is not None and rc != 0:
                print("[pet] launch denied: %s rc=%s，改走 Shell 激活" %
                      (go_target, rc), flush=True)
                # Windows 11 的 notepad.exe 已是 Store 应用存根，Popen 会带
                # ERROR_ACCESS_DENIED(5) 退出；直接执行不可行但 Shell 能激活。
                return _shell_launch(go_target)
            return True
        except Exception as e:
            print("[pet] launch err: %s" % e, flush=True)
            return False

    def go():
        try:
            if go_target.startswith("aumid:"):
                # ShellExecute 直接激活 UWP（os.startfile 内部就是它）。
                # 不要用 explorer.exe 传参：那会拉起一串 explorer 进程却激活不了应用。
                try:
                    os.startfile("shell:AppsFolder\\" + go_target[6:])
                except OSError as e:
                    # 5023 = 应用已经在跑，Shell 拒绝重复激活；本来就算「开着」，
                    # 不当成启动失败打错误日志。
                    if getattr(e, "winerror", None) != 5023:
                        print("[pet] launch aumid err: %s" % e, flush=True)
            elif go_is_path:
                if not pet_desktop.launch(go_target):
                    print("[pet] launch shell failed: %s" % go_target, flush=True)
            elif go_target.endswith(":"):
                subprocess.Popen("start " + go_target, shell=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(go_target, shell=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            print("[pet] launch err: %s" % e, flush=True)
    threading.Thread(target=go, daemon=True).start()
    return True


# 「打开 X」是封闭输出空间：答案只能是本机应用索引里的某一项。
# 别人（Windows 语音访问 / 小爱 / Siri / 开源语音助手）都在这里用确定性路由
# 直接落地，不绕云端大模型吐 JSON；命中即执行，不命中原样交回统一入口。
VOICE_OPEN_INTENT = re.compile(
    r"(?:打开|开启|启动|运行|开一下|开个|开下|来个|点开|切到|切换到|开开"
    r"|拉开|拉起|拉上来|拉出来|拉一下|调出|唤起|呼出|整出来"
    r"|(?:帮我|给我|请|麻烦)?开|把.{1,12}(?:打开|开开|拉上来))")

# 宽泛的「开」字会命中「多开 / 开不了 / 没开起来 / 怎么开」这类叙述与抱怨。
# 实测「但是你还是不能做到一次多开啊」被当成开应用指令，答「我这边没找到」，
# 用户抱怨的话反而被当命令处理。下达指令与谈论指令必须分开。
_OPEN_NARRATIVE = re.compile(
    r"不能|还是|没开|开不了|开不起来|怎么|为什么|是不是|有没有|"
    r"多开|一次开|一个个|一次次|能不能|做不到|不了|算法|算笔|算力|"
    r"刚才|以前|总是|一直|太慢|不够|需要|应该|觉得|你说|灵敏|响应")


def _open_command(text):
    """确实是在下达开应用指令，而不是叙述/抱怨/疑问。"""
    t = str(text or "")
    if _OPEN_NARRATIVE.search(t):
        return False
    # 系统级意图一律优先：隐私/反360/声纹/查杀/电池这些不能被「开」字或
    # 应用别名（如「清单」= Microsoft To Do）抢答，否则「护住我的手机号」会去开清单。
    try:
        if (ANTI360_INTENT.search(t) or PRIVACY_INTENT.search(t) or
                BATTERY_INTENT.search(t) or AV_INTENT.search(t) or
                VOICEPRINT_INTENT.search(t) or PLUGIN_INTENT.search(t) or
                FINDER_INTENT.search(t)):
            return False
    except Exception:
        pass
    return bool(VOICE_OPEN_INTENT.search(t)) or _bare_app_intent(t)


# 「一句话开多个」：把指令切成并列应用名，一次解析、一次并发落地、一次回执。
# 以前一句只能开一个，N 个软件要喊 N 次、等 N 轮播报，才是「一次次响应」的根源。
# 后端兜底：耳朵漏网的语气词 / ASR 幻觉短语绝不进大脑。
# 大脑带上下文，看到「没有」「嗯不是」紧接上一句「一起给你开了」，
# 会答「没开起来啊，那我重新给你开一遍」或「嗯，那就不开了」——
# 表现就是重复批量启动、以及用户说的「指令又被取消了」。
_HEAR_NOISE = re.compile(
    r"^(?:没(?:有)*|嗯+|啊+|哦+|额+|呃+|诶+|欸+|唔+|哈+|嘿+|唉+|咦+|"
    r"对|好(?:了|吧|的|呀)?|然后|是(?:的|吧|啊)?|不(?:用|要|是|对)?|可以|行|"
    r"算了|什么|咋|这个|那个|吧|嘛|呐|呀|啦|呗|baby|ok|okay|yes|no)+"
    r"[，,。.！!？?\s]*$", re.I)


_HEAR_TONE = set("嗯啊哦额呃诶欸唔哈嘿唉咦对好了吧的呀是不没用要可以行算什么咋个这就那呐啦呗嘛")


def _hear_noise(text):
    t = str(text or "").strip()
    if not t or _HEAR_NOISE.match(t):
        return True
    cs = [c for c in t if c.strip() and c not in "，,。.！!？?"]
    if not cs:
        return True
    # 几乎全由语气词字组成（「嗯嗯嗯」「这个不的的就的没的」这类幻觉）。
    # 不能简单用 set 字数：那会把「微信」「谢谢」这类合法短句一起误伤。
    return (len(cs) <= 12 and
            sum(1 for c in cs if c in _HEAR_TONE) / len(cs) >= 0.8)


_BATCH_SEP = re.compile(
    r"(?:[,，、;；]|\s*(?:和|跟|与|还有|加上|以及|外加|顺便|同时|一起|"
    r"再来个|再打开|再开|然后打开|然后|接着|\+)\s*|"
    # 「打开微信 打开哔哩哔哩 打开记事本」：重复开启动词本身也是分隔符，
    # 以前空格分隔的连串指令解析为空，只能一句句分别响应。
    r"\s*(?:打开|开启|启动|运行|拉开|拉起|调出|唤起|呼出|点开|"
    r"来个|开个|开一下|整出来)\s*)")
# 复数指令必须有明确的开启动词：否则她自己播报「微信、哔哩哔哩、记事本，
# 一起给你开了」里那个「开」字会被宽泛的意图正则命中，回声又触发一轮批量。
_BATCH_VERB = re.compile(
    r"打开|开启|启动|运行|拉开|拉起|拉上来|调出|唤起|呼出|点开|"
    r"切到|切换到|开一下|开个|来个|整出来|一起开|全都开|都开|全部开")
_BATCH_MAX = 12                     # 32 逻辑核：一次最多并行拉起 12 个
_BATCH_STATS = {"runs": 0, "apps": 0, "last_ms": 0.0, "last_names": []}


def _multi_app_targets(text):
    """并列指令 → 去重后的 (显示名, 启动目标, is_path) 列表。"""
    segs = _BATCH_SEP.split(str(text or ""))
    out, seen = [], set()
    for seg in segs:
        seg = seg.strip()
        if not seg or len(seg) > 60:
            continue
        try:
            hit = _find_app(seg)
        except Exception:
            hit = None
        if not hit:
            continue
        key = str(hit[1])
        if key in seen:
            continue
        seen.add(key)
        out.append(hit)
        if len(out) >= _BATCH_MAX:
            break
    return out


def _batch_launch(hits, text):
    """批量执行层：并发拉起，一次汇总回执，不再一次一句地响应。"""
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(_BATCH_MAX, len(hits))) as ex:
        futs = [ex.submit(_launch_async, *h) for h in hits]
        results = [f.result() for f in futs]
    ok = [h[0] for h, r in zip(hits, results) if r]
    bad = [h[0] for h, r in zip(hits, results) if not r]
    ms = (time.time() - t0) * 1000
    _BATCH_STATS.update(runs=_BATCH_STATS["runs"] + 1,
                        apps=_BATCH_STATS["apps"] + len(ok),
                        last_ms=round(ms, 1), last_names=ok[:8])
    print("[pet] batch launch %d apps in %.0fms ok=%s bad=%s" %
          (len(hits), ms, ok, bad), flush=True)
    # 失败目标必须真的进启动代理队列，并如实区分「已排队」与「没排上」。
    # 以前写死「已经交给后台启动器了」，但 aumid 分支根本没排队，属于虚报。
    queued = []
    for h, r in zip(hits, results):
        if r:
            continue
        try:
            if _queue_launch(str(h[1]), ""):
                queued.append(h[0])
        except Exception as e:
            print("[pet] batch queue fail: %s" % e, flush=True)
    if ok and not bad:
        say = "%s，一起给你开了。" % "、".join(ok)
    elif ok:
        tail = ("；%s 已交给后台启动器换通道再试" % "、".join(queued)) if queued \
            else ("；%s 这次没起来，可以再喊一次" % "、".join(bad))
        say = "%s给你开了%s。" % ("、".join(ok), tail)
    else:
        say = ("这几个我这边直接拉没起来，%s" %
               ("已交给后台启动器换几种方式再试，还没动静就再喊我。" if queued
                else "后台启动器也没排上，可以再喊一次让我重试。"))
    push_qq_history("pet", "user", text)
    push_qq_history("pet", "assistant", say)
    heard_set_reply(say)
    return {"reply": say, "actions": ["launch:" + n for n in ok],
            "mode": "unified", "route": "batch", "batch": dict(_BATCH_STATS),
            "queued": queued, "failed": bad,
            "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}


def _app_missing_name(text):
    """点名了常用程序但本机没装：返回显示名，用来明确说「没装」而不是含糊「打不开」。

    否则「打开QQ音乐」会被听成「打开扣扣音乐」再被当成识别错误，
    用户只看到开不了，像是把 QQ 读错了。
    """
    tl = _app_target(text).lower().replace(" ", "")
    for k, v in APP_ALIASES.items():
        if (k.lower().replace(" ", "") == tl and not str(v).endswith(":")
                and not _resolve_alias(v)):
            return k.replace("qq", "QQ")
    return ""


# 「贾维斯模式」：说出口令后让 GUI 智能体自己看控件树、规划多步、白名单执行。
# 异步跑，语音先给回执，不把 6 秒的语音通道占死。
AGENT_INTENT = re.compile(r"贾维斯(?:模式)?[,，、\s]*|智能体模式[,，、\s]*|"
                          r"agent\s*模式[,，、\s]*|你看着办|自己动手操作|帮我操作桌面",
                          re.I)


def agent_route(text):
    if not pet_agent or not AGENT_INTENT.search(text):
        return None
    goal = AGENT_INTENT.sub("", text).strip(" ，,。.:：、")
    if not goal:
        goal = "看看当前桌面有什么，简要报告"
    threading.Thread(
        target=lambda: pet_agent.op("run", {"goal": goal, "max_steps": 5}),
        daemon=True, name="jarvis-run").start()
    say = "贾维斯模式启动，我看着桌面自己操作，做完跟你说。"
    push_qq_history("pet", "user", text)
    push_qq_history("pet", "assistant", say)
    heard_set_reply(say)
    return {"reply": say, "actions": ["agent:" + goal[:40]], "mode": "unified",
            "route": "jarvis", "unified": dict(UNIFIED_STATUS),
            "brain": dict(BRAIN_STATUS)}


def voice_launch_route(text):
    """确定性执行层：说要开软件时，后端当场查索引并启动，毫秒级、可验证。"""
    if not _open_command(text):
        return None
    miss = _app_missing_name(text)
    if miss:
        say = "%s这台电脑上没装，开不了，换个程序说说？" % miss
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": [], "mode": "unified", "route": "missing",
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    # 并列指令优先：一句话里点名多个软件，一次并发落地、一次回执
    hits = _multi_app_targets(text)
    if len(hits) > 1:
        if _BATCH_VERB.search(text):
            return _batch_launch(hits, text)
        return None          # 只是并列念了几个名字，不是开应用指令
    hit = hits[0] if hits else None
    if not hit:
        # 裸命令带语气词（「计算器呀」）时，用剥离后的规范名再查一次：
        # 意图层已经判成开应用，索引层不该因为一个「呀」把它漏给云端大模型。
        bare = _bare_app_name(text)
        if bare:
            hit = _find_app(bare)
    if not hit:
        return None
    if not _launch_async(*hit):
        _announce_fail([hit[0]])
        # 以前这句写死「多半是要管理员权限」，实为误导：微信 manifest 是 asInvoker，
        # 真因常是后端注入的 Node/Electron 环境或残留容器占单实例锁。
        diag = _diag_for(hit[1])
        if diag.get("queued"):
            # 已交给独立启动代理，只说「在试」，不替执行层承诺「稍等几秒就好」
            say = ("%s我这边直接拉没起来，已经交给后台启动器换几种方式再试，"
                   "还没动静就再喊我一次。" % hit[0])
        elif diag.get("stale_blocked"):
            # 不再甩锅给「重启电脑」。残留容器绝大多数能用 Win32 精确终止，
            # 极个别服务级进程留着也不影响主程序启动；给的是可立刻执行的下一步。
            say = ("%s这次被卡住的后台进程挡了一下，我已经清掉一批了，"
                   "再喊一次让我重开就行，不用重启电脑。" % hit[0])
        else:
            why = diag.get("last") or "启动链没确认到进程"
            say = "「%s」这次没拉起来，诊断是：%s。我已经清过启动环境了，再喊一次试试。" % (hit[0], why)
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        # 对外只暴露统一入口；确定性执行层是它内部的前置动作，用 route 标诊断信息
        return {"reply": say, "actions": [], "mode": "unified", "route": "index-denied",
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    say = "%s，给你开了。" % hit[0]
    push_qq_history("pet", "user", text)
    push_qq_history("pet", "assistant", say)
    heard_set_reply(say)
    return {"reply": say, "actions": ["launch:" + hit[0]],
            "mode": "unified", "route": "index", "unified": dict(UNIFIED_STATUS),
            "brain": dict(BRAIN_STATUS)}


# ===== v2.40：白毛记得、并会应用自己写过的代码 =====
# 以前代码只落盘 data/code_lab/，聊天大脑的 persona 里没有索引，语音/打字问
# 「你写过什么代码」只能瞎编；也没有任何读回、运行自己代码的通道。
CODE_SELF_INTENT = re.compile(
    r"(?:白毛|猫酱|你|我).{0,8}(?:写|生成|做|弄)(?:过|了|的)?(?:代码|脚本|程序|工具|函数)"
    r"|(?:写|生成)(?:过|了)的(?:代码|脚本|程序|工具)"
    r"|(?:代码|脚本|程序|工具|函数).{0,10}(?:记得|记不记得|写过|哪些|清单|历史|上一版|刚才)"
    r"|(?:刚才|刚刚|上次|最近|上一版|上一个).{0,8}(?:写|生成|那个|的).{0,6}(?:代码|脚本|程序|工具)"
    r"|(?:我|你|白毛|猫酱|自己).{0,4}(?:写|生成)(?:过|了|的).{0,14}(?:代码|脚本|程序|工具|函数)"
    r"|自己写(?:过|的|了|个)|自己生成(?:过|的|了)"
    r"|不记得.{0,10}(?:代码|脚本|程序|工具|函数)")
# 「帮我写个代码」这类是生成新代码，不能当成回忆/运行自己写过的代码
CODE_NEW = re.compile(r"写(?:个|一段|一份|段|条|一个)|生成(?:一段|个|份)?(?:新)?代码|"
                      r"帮我写代码|给我写代码|写个新的")
CODE_RUN_INTENT = re.compile(r"运行|跑一下|跑一跑|跑起来|执行|调用|应用|用一下|启用|试试|启动")
CODE_LIST_INTENT = re.compile(r"写过什么|写过哪些|哪些代码|什么代码|记得|记不记得|清单|历史|"
                             r"一共|多少|几个|有哪些|上一版|写过的|写了个|写了个代码")
# 「帮我写代码 / 用 Python 写个工具」是要生成新的，不能被回忆链路抢走
CODE_PAST = re.compile(r"过|了|的|刚才|刚刚|上次|最近|记得|清单|历史|哪些|什么|几个|多少|"
                       r"运行|跑|执行|应用|调用|用一下|改|优化|修|讲|看看|打开|读回|不记得")


# v2.41：本体升级状态问答（只报告，不自动改动本体）
UPGRADE_INTENT = re.compile(
    r"(白毛|猫酱|本体|你自己|自己).{0,10}(升级|更新|换新版本|新(?:的)?代码)|"
    r"(升级|更新).{0,8}(白毛|猫酱|本体)|"
    r"给你的?新(?:的)?代码|提供.*新(?:的)?代码|新(?:的)?代码.*(给|提供)|"
    r"升级包|投放.*新(?:的)?代码", re.I)


def upgrade_route(text):
    """如实说明升级链路现状与待应用的新代码包；应用必须走面板的显式确认。"""
    if not pet_upgrader or not UPGRADE_INTENT.search(text or ""):
        return None
    s = pet_upgrader.status()
    ready = [p for p in s.get("packages", []) if p.get("ready")]
    if ready:
        names = "、".join("%s（%s）" % (p.get("name"), p.get("version")) for p in ready[:3])
        say = ("我现在是 %s。本机有 %d 个通过校验的新代码包：%s。"
               "在面板「写代码」页的本体升级条里点「应用升级」我才会真的写入；"
               "写入前备份、写完复验、失败自动回滚。"
               % (s.get("version"), len(ready), names))
    else:
        say = ("我现在是 %s，升级链路已经装好了：只收本机投放目录里带清单和 SHA256 的"
               "升级包，语法预检、先备份再写、失败自动回滚，不联网不提权不改 UAC。"
               "现在没有待应用的新代码包，把新代码放进 %s 就能给我升级。"
               % (s.get("version"), s.get("policy", {}).get("pkg_dir", "")))
    return _routed_reply({"reply": say, "actions": ["upgrade:status"],
                          "route": "upgrade-status"}, text)


# v2.42：GitHub 升级源状态问答（只报告，不联网不下载不应用）
GITHUB_INTENT = re.compile(r"github|升级源|代码仓库|远端仓库", re.I)


def github_route(text):
    """如实说明升级源配置与边界；真正的拉取/应用都在面板显式点击。"""
    if not pet_github or not GITHUB_INTENT.search(text or ""):
        return None
    s = pet_github.status()
    c = s.get("config", {})
    if c.get("configured"):
        say = ("GitHub 升级源已配置：%s 的 %s 目录（%s 分支），只走 %s。"
               "本机现在有 %d 个升级包。在面板「写代码」页的 GitHub 源里点"
               "「检查源 / 列出包 / 拉取包」，拉回来也只是放进投放目录，"
               "还要再点「应用升级」并确认才会写进我本体。"
               % (c.get("repo"), c.get("path"), c.get("ref"), c.get("api_base"),
                  len(s.get("packages", []))))
    else:
        say = ("我还没连上 GitHub 仓库。本机实测 api.github.com 与 github.com 可达、"
               "raw.githubusercontent.com 超时，所以升级源只会走 GitHub API 的 "
               "base64 内容。在面板「写代码」页的 GitHub 源里填上 owner/repo、"
               "目录和分支就能接上；拉包要显式点、应用要再确认，不提权不重启进程。")
    return _routed_reply({"reply": say, "actions": ["github:status"],
                          "route": "github-status"}, text)


def code_route(text):
    """确定性链路：回忆我写过的代码清单，或把某一版真的运行起来。"""
    if not pet_coder or not CODE_SELF_INTENT.search(text or ""):
        return None
    if not CODE_PAST.search(text or ""):
        return None
    if CODE_NEW.search(text) and not re.search(
            r"写过|写过的|刚才|刚刚|上次|最近|记得|清单|历史|哪些|什么|应用|调用|用一下", text):
        return None
    run_wanted = bool(CODE_RUN_INTENT.search(text)) and not CODE_LIST_INTENT.search(text)
    if run_wanted:
        r = pet_coder.recall(text)
        if not r and re.search(r"我写(?:的|过)|刚(?:刚|才)写|最近(?:写|那)|上一版|那个代码|这段代码",
                               text):
            # 没报名字时默认最近一版，并在回话里点明用的是哪版，不含糊
            _its = pet_coder._items()
            if _its:
                r = pet_coder.get(_its[0].get("id", "")) or _its[0]
        if not r:
            say = "我没在代码库里找到你指的那一版，先说清楚名字，或者让我新写一个。"
            return _routed_reply({"reply": say, "actions": [],
                                  "route": "code-run-miss"}, text)
        res = pet_coder.run(r.get("id", ""))
        name = r.get("name", "")
        if res.get("ok"):
            out = (res.get("stdout") or "").strip()
            say = ("我把自己写的「%s」跑起来了，退出码 0，用了 %d 毫秒。%s"
                   % (name, res.get("ms", 0),
                      ("输出是：" + out[:180]) if out else "它没打印东西，但跑完了。"))
        else:
            why = res.get("error") or ("退出码 %s，%s"
                                       % (res.get("returncode"),
                                          (res.get("stderr") or "")[:120]))
            say = ("「%s」这次没跑成：%s。%s"
                   % (name, why, res.get("hint") or
                      "想跑别的就报名字，比如「运行我写的回文数那个代码」。"))
        return _routed_reply({"reply": say, "actions": ["code_run:" + name[:40]],
                              "route": "code-run", "result": res}, text)
    items = pet_coder._items()
    if not items:
        say = "我还没在这台电脑上写过代码，去「写代码」页让我写一个，写完我就记住了。"
    else:
        names = ["「%s」（%s）" % (x.get("name", ""), str(x.get("spec", ""))[:22])
                 for x in items[:3]]
        say = ("记得啊，我自己写过 %d 版，最近的是%s，都放在本机代码库里。"
               "说「运行我写的XX」我就真跑一遍，说「把你写的XX改一下」我就接着改。"
               % (len(items), "、".join(names)))
    return _routed_reply({"reply": say, "actions": ["code:list"],
                          "route": "code-memory"}, text)


# 系统级语音指令：电池诊断 / Defender 自动查杀。
# 这类动作必须确定性直达，不能赌云端大模型这次会不会吐出对应 action，
# 更不能让一句「电池怎么样」卡进 6 秒超时降级。
# 「充到」前面加负向后顾：实测「把知识库扩充到像你这样」里的「扩充到」
# 会被当成电池查询，走指令直达后答成「电池现在百分之97」。补/扩都是非电池语境。
BATTERY_INTENT = re.compile(r"电池|电量|充电|续航|(?<![扩补])充到|充满|充不满|"
                           r"百分之九十|百分之九十七|停在九十七")
AV_INTENT = re.compile(r"杀毒|查杀|杀一下|杀个毒|扫一下|扫描|病毒|全盘|"
                       r"快速扫描|病毒库|电脑安全|有没有毒|安全扫描|体检")
# 桌面操控插件 / 耳机寻回装置的语音意图：也要走「指令直达」，不排闲聊队列
PLUGIN_INTENT = re.compile(
    r"鼠标|光标|点一下|单击|双击|右键|往下滚|往上滚|滚动|滚轮|截图|截屏|"
    r"有哪些窗口|窗口列表|回到桌面|锁屏|最小化|最大化|关掉.{0,3}窗口|"
    r"切到.{0,12}窗口|激活.{0,12}窗口|按\s*[a-zA-Z]|输入|打上|写上")
FINDER_INTENT = re.compile(
    r"找耳机|耳机在哪|耳机呢|耳机不见|耳机丢|定位耳机|让耳机响|呼叫耳机|"
    r"耳机响一下|耳机放哪|循声|更近了")
VOICEPRINT_INTENT = re.compile(
    r"重新录声纹|重置声纹|重录声纹|换主人|声纹重录|声音锁|上锁|"
    r"解锁|开锁|声音开|只听我的|关掉声纹|打开声纹|"
    r"账号登录|用账号|登录账号|用我的账号|不要用声音锁|别用声纹|"
    r"不要用声纹|关掉声音锁|声音锁太麻烦")
# 反 360 防御：说一句就能查/清/布防，避免用户为了这点事再去点面板
# 关键词保持特异，不把「防御」这类泛词单独算进来，免得闲聊被抢走
ANTI360_INTENT = re.compile(r"360|三六零|悟空安全|安全卫士")
PRIVACY_INTENT = re.compile(
    r"隐私|户籍|个人信息|私人信息|身份证|证件|户口|住址|敏感文件|"
    r"反追踪|追踪|真实身份|对方是谁|人肉|取证|线索|证据|报警|报案|110|反诈|举报|"
    r"手机号|号码|验证码|锁好防火墙|锁.{0,3}防火墙|"
    r"护住|守住|隐私防火墙")


def _routed_reply(r, text=""):
    """把插件/装置的确定性结果补成统一入口的答复结构。"""
    say = r.get("reply", "")
    push_qq_history("pet", "user", text)
    push_qq_history("pet", "assistant", say)
    heard_set_reply(say)
    return {"reply": say, "actions": r.get("actions", []), "mode": "unified",
            "route": r.get("route", "plugin"), "plugin": r.get("plugin"),
            "result": r.get("result"),
            "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}


def system_command_route(text):
    """返回结构化答复（含真实动作），未命中返回 None 交回统一大模型。"""
    # 反 360 常驻防御：查一次 / 立即清一遍 / 开关，不绕 UAC、不做管理员动作
    if pet_anti360 and ANTI360_INTENT.search(text):
        if re.search(r"关掉防御|关闭防御|别盯着|不用防|取消防御", text):
            pet_anti360.op("disable")
            say = "行，那我先不盯着了，想让我看着随时说一声。"
            acts = ["anti360:disable"]
        elif re.search(r"开启防御|打开防御|盯住|看着点|开始防御", text):
            pet_anti360.op("enable")
            say = "放心，我盯着呢，每六十秒巡一遍，它敢冒头我就拦。"
            acts = ["anti360:enable"]
        elif re.search(r"清|删|拦|挡|处理|干掉|收拾|不许|别让", text):
            r = pet_anti360.enforce()
            st = pet_anti360.scan()
            real = [a for a in r.get("actions", []) if not a.startswith("DisallowRun")]
            todo = st.get("needs_admin", [])
            say = "我收拾了 %d 处" % len(real)
            if todo:
                say += "。还剩 %d 项得管理员权限，桌面那个 ★ 一键收尾点一次「是」就好" % len(todo)
            if r.get("errors"):
                say += "。有几处权限不够，我没硬来"
            acts = ["anti360:enforce"]
        else:
            st = pet_anti360.scan()
            n = sum(f.get("count", 0) for f in st.get("findings", []))
            todo = st.get("needs_admin", [])
            say = "我扫了一圈，360 还剩 %d 处痕迹" % n
            if todo:
                say += "，里头 %d 项得你点一次管理员收尾" % len(todo)
            else:
                say += "，我这边能管的都干净了"
            acts = ["anti360:scan"]
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": acts, "mode": "unified",
                "route": "anti360", "anti360": pet_anti360.status(),
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    # 隐私护栏：只读盘点、异动取证、报案材料；不读内容、不人肉、不代报警
    if pet_privacy and PRIVACY_INTENT.search(text):
        if re.search(r"关掉隐私|关闭隐私|别护|不用护|取消隐私", text):
            pet_privacy.op("disable")
            say = "行，隐私护栏先歇会儿，想让我看着随时说。"
            acts = ["privacy:disable"]
        elif re.search(r"开启隐私|打开隐私|护住|盯住|守住|开始防护", text):
            pet_privacy.op("enable")
            say = "交给我，私人信息那几处我每六十秒看一眼，有异动就喊你。"
            acts = ["privacy:enable"]
        elif re.search(r"反追踪|追踪|真实身份|对方是谁|找出.{0,4}身份|人肉", text):
            f = pet_privacy.forensics()
            say = ("本机线索我都留着呢，时间、进程、连过的地址共 %d 条记录。"
                   "不过查到对方到底是谁得平台或警方依法调，我不去人肉，也不主动反制。"
                   % f.get("event_count", 0))
            acts = ["privacy:forensics"]
        elif re.search(r"报警|报案|110|反诈|举报", text):
            r = pet_privacy.report()
            say = "报案材料我备好了，主人核对一下再打 110 或走国家反诈中心；我不替你报警，也不往外发东西。"
            acts = ["privacy:report"]
        elif re.search(r"手机号|号码|验证码|锁好防火墙|锁.{0,3}防火墙", text):
            g = pet_privacy.summary()
            say = ("你那两个号码我记着数呢，号码本身不存；跟号码、验证码、绑定有关的 %d 份文件都在护栏里，"
                   "一有异动我就喊你。放行规则我审过 %d 条，不会擅自把微信QQ的网掐掉。"
                   % (g.get("phone_files", 0), g.get("fw_allow_in_private", 0)))
            acts = ["privacy:phone"]
        elif re.search(r"取证|线索|证据|查一下|查查|看看", text):
            f = pet_privacy.forensics()
            say = "我把本机可查的线索归拢了，共 %d 条异动记录，还有当下的连接快照，都在隐私面板里。" % f.get("event_count", 0)
            acts = ["privacy:forensics"]
        else:
            g = pet_privacy.summary()
            say = ("本机 %d 个软件我翻过了，认出 %d 处会放私人信息的地方，合计 %d 份疑似敏感文件，"
                   "只记数量不读内容；护栏%s，每六十秒看一眼。"
                   % (g.get("software_found", 0), g.get("private_dirs", 0),
                      g.get("sensitive_files", 0), "开着" if g.get("enabled", True) else "关着"))
            acts = ["privacy:status"]
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": acts, "mode": "unified",
                "route": "privacy", "privacy": pet_privacy.status(),
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    # 声纹锁控制：重置主人 / 上锁 / 解锁 / 开关
    if pet_voiceprint and VOICEPRINT_INTENT.search(text):
        if re.search(r"账号登录|用账号|登录账号|用我的账号|不要用声音锁|"
                     r"别用声纹|不要用声纹|关掉声音锁|声音锁太麻烦", text):
            pet_voiceprint.op("auth", "account")
            say = "已切到账号登录，认你当前这个账号，不用再录声纹了。"
        elif re.search(r"重新录|重置|重录|换主人|声纹重录", text):
            pet_voiceprint.op("reset")
            say = "好，声纹清掉了。你再说五句稍长一点的话，我就重新认你当主人。"
        elif re.search(r"上锁", text):
            pet_voiceprint.op("lock")
            say = "上锁了，只有你的声音加解锁口令能开。"
        elif re.search(r"解锁|开锁|声音开", text):
            pet_voiceprint.op("unlock")
            say = "给你开了，十五分钟内都听你的。"
        elif re.search(r"关掉声纹|关掉声音锁", text):
            pet_voiceprint.op("disable")
            say = "声纹锁关了，现在谁说话我都会应。"
        else:
            pet_voiceprint.op("enable")
            say = "声纹锁开着，只认你一个人。"
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": ["voiceprint:op"], "mode": "unified",
                "route": "voiceprint", "voiceprint": pet_voiceprint.status(),
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    # 耳机寻回装置：让耳机响 / 听回波测距，必须是本地即时动作
    if pet_finder and FINDER_INTENT.search(text):
        fr = pet_finder.route(text)
        if fr:
            return _routed_reply(fr, text)
    # 桌面操控插件：鼠标/键盘/窗口/截图
    if pet_plugins and PLUGIN_INTENT.search(text):
        pr = pet_plugins.route(text)
        if pr:
            return _routed_reply(pr, text)
    if pet_antivirus and AV_INTENT.search(text):
        if re.search(r"全盘|彻底|深度|完整", text):
            action = "full"
        elif re.search(r"更新|升级|最新", text):
            action = "update"
        elif re.search(r"清理|清除|删掉|处理掉", text):
            action = "clean"
        elif re.search(r"扫描|查杀|杀一下|杀毒|体检", text):
            action = "quick"
        else:
            action = ""
        done = []
        if action:
            r = pet_antivirus.run(action)
            if r.get("ok"):
                done = ["antivirus:" + action]
        say = pet_antivirus.speak_text(action or None)
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": done, "mode": "unified",
                "route": "antivirus", "unified": dict(UNIFIED_STATUS),
                "brain": dict(BRAIN_STATUS)}
    if pet_battery and BATTERY_INTENT.search(text):
        d = pet_battery.status()
        say = pet_battery.speak_text()
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", say)
        heard_set_reply(say)
        return {"reply": say, "actions": [], "mode": "unified",
                "route": "battery",
                "battery": {"percent": d.get("percent"), "state": d.get("state"),
                            "health": d.get("health"),
                            "diagnosis": d.get("diagnosis")},
                "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    return None


def pet_command(text, brain_online=False):
    """桌宠语音指令层：确定性执行，不交给云端大脑自由发挥。

    语音识别进来的话里混着大量指令，若直接丢给模型会被「哪方面？」「怎么了」敷衍掉；
    这里先本地判掉，副作用（漫游/换装/提醒/待办/开应用）当场落地，返回可直接播报的短句。
    """
    low = text.lower()
    today = datetime.date.today().isoformat()

    # 漫游开关
    if re.search(r"别乱走|别走了|不要走|站住|停下来|停下|老实待着|安静待着|别动", text):
        PET_ROAM["on"] = False
        return "好，我不走了，就待这儿。"
    if re.search(r"走走|溜达|出去转转|开始漫游|动起来|走一走|散散步", text):
        PET_ROAM["on"] = True
        return "行，我出去溜达一圈。"

    # 衣橱：查看 / 换一套
    meta = _load_json(os.path.join(DATA_DIR, "pet_looks.json"), {})
    outs = meta.get("outfits", []) if isinstance(meta, dict) else []
    override = _load_json(PET_OUTFIT_FILE, {})
    active = override.get("id") if (isinstance(override, dict)
                                    and override.get("date") == today) else ""
    active = active or (meta.get("today", "") if isinstance(meta, dict) else "")
    if re.search(r"今天穿什么|穿了什么|穿的什么|今天这身|衣橱|衣柜|有什么衣服|几套衣服", text):
        hit = next((o for o in outs if o.get("id") == active), None)
        if hit:
            return "今天穿的是「%s」，衣橱里一共 %d 套，按日子轮换。" % (hit.get("name", ""), len(outs))
        return "衣橱我还没整理好，稍等一下。"
    if re.search(r"换套衣服|换一套|换件衣服|换装|换身衣服", text) and outs:
        i = next((k for k, o in enumerate(outs) if o.get("id") == active), -1)
        nxt = outs[(i + 1) % len(outs)]
        _save_json(PET_OUTFIT_FILE, {"id": nxt.get("id"), "date": today})
        return "换好了，现在是「%s」。" % nxt.get("name", "")

    # 桌面应用清单
    if re.search(r"桌面应用|有哪些应用|能打开什么|桌面上有什么", text):
        apps = pet_desktop.list_apps() if pet_desktop else []
        names = [a.get("name", "") for a in apps if a.get("onscreen")][:6]
        return ("桌面上有：" + "、".join(names) + "。说打开什么就行。") if names else "桌面上暂时没读到图标。"

    # 自我介绍：别经过去 AI 腔过滤，固定说清楚自己是谁
    if re.search(r"你是谁|你叫什么|自我介绍|你能做什么|你会什么|你能干嘛", text):
        return "我是白毛酱，也叫猫酱，同一个人。提醒、记事、开应用、查东西、换衣服都归我管。"

    # 提醒 / 倒计时 / 待办：写进与主界面、面板共用的同一份
    cn = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    m = re.search(r"(?:([一二三四五六七八九十两\d]+)\s*(分钟|分|秒|小时)后)?\s*提醒我(.+)", text)
    if m:
        raw, unit = m.group(1) or "5", m.group(2) or "分钟"
        n = int(raw) if raw.isdigit() else cn.get(raw, 5)
        ms = n * (1000 if unit == "秒" else 3600000 if unit == "小时" else 60000)
        what = re.sub(r"^[一二三四五六七八九十两\d]+\s*(?:分钟|分|秒|小时)后", "", m.group(3))
        what = re.sub(r"^[：:，,、\s]+|[，。,.！!？?\s]+$", "", what).strip()
        d = load_pet_tasks()
        d["reminders"].append({"id": int(time.time() * 1000),
                               "at": time.time() * 1000 + ms, "text": what})
        save_pet_tasks(d)
        return "好，%d%s后提醒你%s。" % (n, unit, what)
    c = re.search(r"倒计时\s*(\d+)\s*(秒|分钟|分)", text)
    if c:
        n, unit = int(c.group(1)), c.group(2)
        d = load_pet_tasks()
        d["reminders"].append({"id": int(time.time() * 1000),
                               "at": time.time() * 1000 + n * (1000 if unit == "秒" else 60000),
                               "text": "倒计时结束"})
        save_pet_tasks(d)
        return "计时开始，%d%s后叫你。" % (n, unit)
    m = re.search(r"(?:记一下|记个|加到待办|待办加)\s*(.+)", text)
    if m:
        what = re.sub(r"^[：:，,、\s]+|[，。,.！!？?\s]+$", "", m.group(1))
        if what:
            d = load_pet_tasks()
            d["todos"].append({"id": int(time.time() * 1000), "text": what, "done": False})
            save_pet_tasks(d)
            return "记下了：%s。" % what

    # 「打开 X」：声音指令开软件。桌面图标 + 常用程序白名单，线程里启动
    if re.search(r"打开|启动|运行|开一下|开个|点开", text):
        hit = _find_app(text)
        if hit and _launch_async(*hit):
            return "%s，这就给你开。" % hit[0]
        if hit:
            return "「%s」我这边没能打开，换个名字说说？" % hit[0]
        r = handle_chat(text)
        return pet_sanitize(r.get("reply", ""), text)

    # 西学知识库问答：只有云端大脑离线时才用本地库顶上；在线时知识库改为检索增强资料
    if not brain_online and pet_knowledge and re.search(
            r"什么是|是谁|讲讲|说说|解释|介绍一下|谁提出|谁发现|谁发明|谁写|出自|"
            r"定理|定律|理论|学派|主义|世纪|古希腊|罗马|文艺复兴|启蒙|相对论|量子|"
            r"熵|微积分|哲学|文学史|科学革命|周期表|范式|方程|函数|概率|统计|几何|"
            r"代数|拓扑|数论|矩阵|级数|积分|变换|收敛|群论|原子|分子|元素|化学键|"
            r"光谱|电化学|催化|聚合|晶体|热力学|电磁|粒子|核|宇宙|黑洞|星系|能量|"
            r"惯性|波动|折射|衍射|自旋|能级|相变|超导|激光|蛋白质|酶|色谱|手性|"
            r"轨道|配位|活化能|复杂度|算法|密码|流形|测度|泛函|对称性|守恒", text):
        a = pet_knowledge.answer(text)
        if a:
            return pet_sanitize(a, text)

    # 报时：直接说口语时间，别把「2026-12-20 19:16:08」丢给语音包念成「十九十六」
    if re.search(r"时间|几点|日期|星期|今天几号|几号了", text) and pet_voice:
        now = datetime.datetime.now()
        clock = pet_voice.cn_clock(now)
        week = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now.weekday()]
        if re.search(r"日期|星期|几号", text):
            date_cn = "%s年%s月%s号" % (pet_voice._digits(str(now.year)),
                                        pet_voice._num(now.month), pet_voice._num(now.day))
            return "今天是%s，%s，%s。" % (date_cn, week, clock)
        return "现在是%s。" % clock

    # 其余确定性指令：云端大脑在线时交给大模型，离线才用本地固定话术
    if not brain_online and re.search(r"时间|几点|日期|星期|系统信息|电脑信息|配置|内存|cpu|磁盘|硬件|"
                 r"列出|文件|目录|笑话|段子|逗我|查一下|查查|搜索|搜一下|什么是|是什么|为什么|"
                 r"你是谁|你叫什么|自我介绍|记住|倒计时|讲个", low):
        r = handle_chat(text)
        return pet_sanitize(r.get("reply", ""), text)

    # 实时/事实类问题：离线时走本地检索；在线时由云端大脑结合注入的资料回答
    if not brain_online and re.search(r"天气|气温|新闻|热搜|股价|汇率|比分|赛况|最新|多少钱|几号|星期几|"
                 r"什么时候|怎么走|多远|多久", text):
        res = web_search(re.sub(r"^(?:白毛酱|猫酱|帮我|请问|请)?\s*", "", text), limit=3)
        hits = res.get("results") or [] if isinstance(res, dict) else []
        if hits:
            s = re.sub(r"^\d+\s*(?:小时|天|分钟)之前\s*[·・]?\s*", "",
                       str(hits[0].get("snippet", "") or ""))
            s = re.sub(r"\s+", "", s).strip()[:72]
            if s:
                return pet_sanitize("查到了，" + s, text)
        return "这个我一时没查到，等下联网再帮你看看。"
    return None


def _brain_web_ctx(text):
    """把联网检索结果压成资料注入云端大脑（RAG），不直接当答案念。"""
    try:
        res = web_search(re.sub(r"^(?:白毛酱|猫酱|帮我|请问|请)?\s*", "", text), limit=3)
        hits = res.get("results") or [] if isinstance(res, dict) else []
        lines = []
        for h in hits[:3]:
            s = re.sub(r"\s+", " ", str(h.get("snippet", "") or "")).strip()[:160]
            if s:
                lines.append("- " + s)
        return ("\n【联网检索到的参考资料（可能过时，不确定就别当成事实）】\n"
                + "\n".join(lines)) if lines else ""
    except Exception:
        return ""


# ===== 语音输入预处理：识别文本归一 + 短时重复去重 =====
# 耳朵、麦克风降级、打字三路文字都先过这里，再进同一个大模型入口。
# 只收敛口语赘词与识别噪声，不改句子语义，避免「嗯…那个，几点了」被当成两句。
_HEARD_FILLER = re.compile(
    r"^(?:[嗯呃额啊噢哦]+[，,、\s]*|那个[，,、\s]*|就是说[，,、\s]*|"
    r"然后[，,、\s]*|就是[，,、\s]*)+")
_HEARD_CALL = re.compile(r"^(?:白毛酱|猫酱|白毛|小满)[，,:：\s]*")
# 实测/高置信的识别误写：只改中文里几乎不成词的组合，不动句子语义
_HEARD_WORD_FIX = {
    "降哥笑话": "讲个笑话", "讲哥笑话": "讲个笑话", "降个笑话": "讲个笑话",
    "降歌笑话": "讲个笑话", "讲歌笑话": "讲个笑话", "讲各笑话": "讲个笑话",
    "搭开": "打开", "打看": "打开", "打开儿": "打开", "大开儿": "打开",
    "几点的了": "几点了", "现在及点": "现在几点", "你是随": "你是谁",
}
HEARD_LAST = {"text": "", "ts": 0.0, "reply": ""}


def heard_clean(text):
    """把语音识别口语收敛成干净的一句：赘词、称呼、空白、尾标点、三连叠词。"""
    s = re.sub(r"\s+", "", str(text or ""))
    s = re.sub(r"[…‥—–]+", "，", s)   # 否则「嗯…那个」的省略号会挡住赘词收敛
    # ASR 音译混写归一（系统性，不靠逐条枚举）：
    #  品牌同音字任意组合：藤讯/腾迅/腾训/滕顺 … → 腾讯
    #  字母音译被切进中文串：扣 q / q 扣 → 扣扣（Pararformer 常把 QQ 写成单字母 q）
    s = re.sub(r"[藤腾滕][顺讯训迅]", "腾讯", s)
    s = re.sub(r"扣q|q扣", "扣扣", s, flags=re.I)
    # 「打」被听成「大/搭」很常见，句中也要纠（「帮我把大开」），但别碰「大开眼界」
    s = re.sub(r"大开(?!眼界)", "打开", s)
    for k, v in _HEARD_WORD_FIX.items():
        s = s.replace(k, v)
    s = _HEARD_FILLER.sub("", s)
    if len(s) > 6:
        s = _HEARD_CALL.sub("", s)
    s = re.sub(r"([好嗯啊是])\1{2,}", r"\1\1", s)
    s = s.strip(" ，,。.、？?！!~…")
    return s or re.sub(r"\s+", "", str(text or "")).strip(" ，,。.、？?！!~…")


def heard_dedup(text):
    """2.5 秒内同一句被重复吐出（耳朵/麦克风误触发）时复用上一句回答，不打断对话。

    开应用这类「带副作用的指令」绝不复用缓存回答：用户第一次没看到桌面动静，
    几乎一定会再说一遍；复用上句会带着空的 actions 回来，变成
    「嘴上说开了、桌面没动静」。指令重复就真的再走一次确定性路由执行，
    播报层已有保护窗口与文本去重负责挡住重影人声。
    """
    now = time.time()
    is_cmd = bool(VOICE_OPEN_INTENT.search(text)) or _bare_app_intent(text)
    with BRAIN_LOCK:
        if (not is_cmd and text == HEARD_LAST["text"]
                and now - HEARD_LAST["ts"] < 2.5 and HEARD_LAST["reply"]):
            return HEARD_LAST["reply"]
        HEARD_LAST.update(text=text, ts=now, reply="")
    return ""


def heard_set_reply(reply):
    with BRAIN_LOCK:
        if HEARD_LAST["text"] and reply:
            HEARD_LAST["reply"] = reply


# ===== 连续开应用指令 → 合并回执（真正的「一次多开，不一次次响应」）=====
# 实测用户是「打开夸克」…隔几秒「打开微信读书」这样一句一句说的，耳朵 VAD
# 天然按停顿切句，旧逻辑每句立刻播一次「X，给你开了」，体感就是一次次响应。
# 算法层修法：启动动作仍然毫秒级即时落地（不延迟），只把语音回执攒进一个
# 短静默窗口，窗口内后续同类指令并进来，最后一次性汇总播报。
_ANN = {"names": [], "failed": [], "timer": None, "lock": threading.Lock(),
        "seq": 0, "runs": 0, "last": 0.0, "merged": 0,
        "inflight": set(), "held": set(), "pending": {}, "rearm": 0}
_ANN_WINDOW = 1.8                   # 静默合并窗口；够长能接住连续口述，又不拖慢反馈
_ANN_GRACE = 1.0                    # 有启动链还在途时每次延长的等待
_ANN_MAX_REARM = 2                  # 屏障最多延长 2 秒，慢应用不拖住整批播报


def _ann_rearm(sec):
    """在 _ANN["lock"] 内调用：取消旧计时器并重新计时。"""
    t = _ANN["timer"]
    if t:
        try:
            t.cancel()
        except Exception:
            pass
    tm = threading.Timer(sec, _announce_flush)
    tm.daemon = True
    _ANN["timer"] = tm
    tm.start()


def _announce_hold(seq, text):
    """提交点就把指令解析成应用名并计入批次，不等启动链跑完。

    实测「打开微信读书」要依次试 noelectron/clean/full/shell 多套环境，耗时数秒；
    若等 _hear_one 跑完才开窗口，1.8s 计时器早已把前一条单独播掉了。
    名字在这里就定下来，批次内容与启动快慢完全解耦。
    """
    try:
        hits = _multi_app_targets(text)
        names = [h[0] for h in hits] if hits else (
            [_bare_app_name(text)] if _bare_app_name(text) else [])
        names = [n for n in names if n]
    except Exception:
        names = []
    with _ANN["lock"]:
        _ANN["inflight"].add(seq)
        _ANN["held"].add(seq)
        _ANN["pending"][seq] = list(names)
        _ANN["seq"] = seq
        _ANN["rearm"] = 0
        for n in names:
            if n not in _ANN["names"]:
                _ANN["names"].append(n)
        _ann_rearm(_ANN_WINDOW)


def _announce_add(names):
    with _ANN["lock"]:
        for n in names:
            if n not in _ANN["names"]:
                _ANN["names"].append(n)


def _announce_fail(names):
    """启动链明确失败/已转交启动器的应用，汇总回执里如实附注。"""
    with _ANN["lock"]:
        for n in names:
            if n not in _ANN["failed"]:
                _ANN["failed"].append(n)


def _announce_done(seq):
    with _ANN["lock"]:
        _ANN["inflight"].discard(seq)
        _ANN["held"].discard(seq)
        _ANN["pending"].pop(seq, None)


def _announce_held(seq):
    with _ANN["lock"]:
        return seq in _ANN["held"]


def _announce_flush():
    with _ANN["lock"]:
        # 屏障：还有启动链在途就再等一小段，保证所有应用名收齐才播报。
        if _ANN["inflight"] and _ANN["rearm"] < _ANN_MAX_REARM:
            _ANN["rearm"] += 1
            _ann_rearm(_ANN_GRACE)
            return
        names, seq = list(dict.fromkeys(_ANN["names"])), _ANN["seq"]
        failed = list(_ANN["failed"])
        # 启动链还在途的应用：不能断言「给你开了」，否则就是嘴上成功手上没动。
        waiting = [n for s in _ANN["inflight"]
                   for n in _ANN["pending"].get(s, []) if n in names]
        _ANN["names"] = []
        _ANN["failed"] = []
        _ANN["timer"] = None
        _ANN["rearm"] = 0
    if not names:
        return
    ok = [n for n in names if n not in failed and n not in waiting]
    bad = [n for n in names if n in failed]
    if len(ok) > 1:
        say = "%s，一起给你开了。" % "、".join(ok)
    elif ok:
        say = "%s，给你开了。" % ok[0]
    elif not waiting and not bad:
        say = "这几个我这边直接拉没起来，可以再喊一次让我重试。"
    else:
        say = ""
    if waiting:
        say += "%s还在起，我盯着呢。" % "、".join(waiting)
    if bad:
        # 不写死「已经交给后台启动器」：排队是否成功由 _batch_launch / _queue_launch
        # 的返回决定，播报层不该替执行层承诺结果。
        say += "%s这次没起来，我再试一次或你再喊一次。" % "、".join(bad)
    say = say or "都交给我了，起没起来我会照实说。"
    PET_HEAR.update(handled=seq, reply=say,
                    actions=["launch:" + n for n in ok], mode="unified")
    heard_set_reply(say)
    _ANN["runs"] += 1
    _ANN["merged"] += len(names)
    _ANN["last"] = time.time()
    if pet_voice:
        try:
            said = pet_voice.clean(say)
            PET_HEAR["spoken"] = said
            PET_SPEAK_HOLD.update(until=max(PET_SPEAK_HOLD.get("until", 0),
                                            time.time() + 8.0), text=said)
            r2 = pet_voice.speak(say, "chat", _pet_speak_signal)
            if r2.get("ok"):
                hold = max(8.0, (r2.get("ms") or 8000) / 1000.0 + 1.0)
                PET_SPEAK_HOLD.update(until=max(PET_SPEAK_HOLD["until"],
                                                time.time() + hold), text=said)
        except Exception as e:
            print("[pet] announce err: %s" % str(e)[:120], flush=True)
    print("[pet] 合并回执(%d个) → %s" % (len(names), say), flush=True)




# ===== 统一大模型入口：理解、说话与动作决策由同一次模型调用完成 =====
# 不再把「谈话 / 桌面漫游 / 开应用 / 提醒」分成不同模式或前置分类层；
# 任何一句话（语音、打字、耳朵常听）都进同一个入口，模型输出结构化决策，
# 本机只按白名单执行动作。离线或模型不产出结构时，才降级到原有本地规则。
UNIFIED_PROMPT = (
    "\n【回话格式】只输出一个 JSON 对象，不要代码块、不要解释：\n"
    '{"say":"1-2 句中文口语短句","do":[动作...]}；没动作时 do 写 []\n'
    "可用动作（只能用表里的，参数给对）：\n"
    '{"a":"roam","on":true|false} 开始/停止桌面走动\n'
    '{"a":"outfit","mode":"next"|"query"} 换装/查今天穿什么\n'
    '{"a":"apps"} 列桌面应用  {"a":"launch","name":"应用名"} 开应用或网站\n'
    '{"a":"remind","minutes":数字,"text":"内容"} 提醒（秒用 seconds）\n'
    '{"a":"countdown","minutes":数字} 倒计时（秒用 seconds）\n'
    '{"a":"todo","text":"内容","query":true} 加待办/查待办\n'
    '{"a":"clock"} 报时  {"a":"date"} 报日期\n'
    '{"a":"knowledge","q":"问题"} 查知识库  {"a":"web","q":"问题"} 联网检索\n'
    '{"a":"code","q":"想回忆/用我写过的哪段代码"} 回忆自己写过的代码\n'
    "code 动作只在对方问起、要读回、讲解或运行「我已经写过的代码」时用；"
    "对方说「写个/写一个/帮我写/生成一段」是要新写代码，别用这个动作，"
    "别拿旧版清单当答案，也别只看着代码正文就说「跑完了/测试通过」，"
    "运行结果只有本机运行通道真跑过才算数。\n"
    "别把功能分门别类：任何一句话都先听懂对方想说什么、想让你做什么，"
    "再决定说哪句、做哪些动作；一句话里既能聊天又能顺手办事就都写上。"
    "凡是「打开/启动/运行/开一下/来个/切到/把X开开」这类要开软件的，必须写 launch，"
    "name 用干净的中文常用名（别带「帮我」「一下」，也别写长的英文全名）；"
    "不要只在 say 里说「已经打开了」，开没开由动作决定。"
    "一句话里要开好几个就写几个 launch。问时间、日期、应用、穿搭、待办时动作一定要写，"
    "say 别自己编事实，交给动作给答案。"
    "历史里的 assistant 消息是之前说过的话，只用来理解上下文，"
    "你这一次的输出仍必须是上面的 JSON 对象。拿不准的动作不要写，别编应用名。"
)
UNIFIED_STATUS = {"calls": 0, "actions": 0, "parse_fail": 0,
                  "fallback": 0, "mode": "unified"}
# 语音通道的端到端生成预算：宁可快速给离线回复，也不让一句话把请求挂 60~90s。
# 独立小线程池避免占用 ThreadingHTTPServer 的请求线程；超时任务由底层 urlopen
# timeout 自行收尾。
VOICE_LLM_TIMEOUT = (pet_compute.llm_timeout() if pet_compute else 6.0)
_VOICE_LLM_WORKERS = (pet_compute.threads("llm_workers", 2) if pet_compute else 2)
_AGENT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pet-agent")
_VOICE_LLM_POOL = ThreadPoolExecutor(max_workers=_VOICE_LLM_WORKERS,
                                    thread_name_prefix="voice-llm")
# 代码工作台：生成比闲聊长，给更宽的预算；仍走独立线程池，不占用请求线程
CODER_TIMEOUT = 45.0
_CODER_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pet-coder")


def _u_num(v, lo, hi, default):
    try:
        n = float(v)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def _u_str(v, limit=120):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:limit]


def run_actions(acts, text=""):
    """只认白名单动作，参数全部限幅；返回 (已执行动作, 可播报的结果句)。"""
    done, notes = [], []
    if not isinstance(acts, list):
        return done, notes
    today = datetime.date.today().isoformat()
    for a in acts[:6]:
        if not isinstance(a, dict):
            continue
        k = str(a.get("a") or "").strip().lower()
        try:
            if k == "roam":
                PET_ROAM["on"] = bool(a.get("on"))
                done.append("roam:" + ("on" if PET_ROAM["on"] else "off"))
            elif k == "outfit":
                meta = _load_json(os.path.join(DATA_DIR, "pet_looks.json"), {})
                outs = meta.get("outfits", []) if isinstance(meta, dict) else []
                ov = _load_json(PET_OUTFIT_FILE, {})
                active = (ov.get("id") if isinstance(ov, dict)
                          and ov.get("date") == today else "")
                active = active or (meta.get("today", "") if isinstance(meta, dict) else "")
                hit = next((o for o in outs if o.get("id") == active), None)
                if str(a.get("mode")) == "next" and outs:
                    i = next((j for j, o in enumerate(outs) if o.get("id") == active), -1)
                    nxt = outs[(i + 1) % len(outs)]
                    _save_json(PET_OUTFIT_FILE, {"id": nxt.get("id"), "date": today})
                    notes.append("换好了，现在是「%s」。" % nxt.get("name", ""))
                    done.append("outfit:next")
                elif hit:
                    notes.append("今天穿的是「%s」，衣橱里一共 %d 套。"
                                 % (hit.get("name", ""), len(outs)))
                    done.append("outfit:query")
            elif k == "apps":
                apps = pet_desktop.list_apps() if pet_desktop else []
                names = [x.get("name", "") for x in apps if x.get("onscreen")][:6]
                notes.append(("桌面上有：" + "、".join(names) + "。")
                             if names else "桌面上暂时没读到图标。")
                done.append("apps")
            elif k == "launch":
                name = _u_str(a.get("name"), 40)
                hit = _find_app("打开" + name) if name else None
                if hit and _launch_async(*hit):
                    notes.append("%s，这就给你开。" % hit[0])
                    done.append("launch:" + hit[0])
                else:
                    # 启动目标没落地：如实说没打开，别让模型自己编「已经开了」
                    done.append("launch:miss:" + (name or ""))
                    notes.insert(0, "「%s」我这边没能打开，换个名字说说？"
                                 % (name or "它"))
            elif k in ("remind", "countdown"):
                # 模型有时会把未使用的 seconds 填成 0：0 不能被夹成 1 秒，
                # 否则嘴上说 5 分钟后、实际 1 秒就弹提醒。
                sec = _u_num(a.get("seconds"), 0, 86400, 0)
                if sec > 0:
                    ms = sec * 1000
                else:
                    mins = _u_num(a.get("minutes"), 0.02, 1440,
                                  5 if k == "remind" else 1)
                    ms = mins * 60 * 1000
                what = _u_str(a.get("text"), 80) or (
                    "倒计时结束" if k == "countdown" else "提醒")
                d = load_pet_tasks()
                d["reminders"].append({"id": int(time.time() * 1000),
                                       "at": time.time() * 1000 + ms, "text": what})
                save_pet_tasks(d)
                unit = ("%d秒" % int(sec)) if sec > 0 else ("%g分钟" % mins)
                notes.append("好，%s后%s。" % (
                    unit, ("提醒你" + what) if k == "remind" else "叫你"))
                done.append(k)
            elif k == "todo":
                if a.get("query"):
                    d = load_pet_tasks()
                    left = [str(x.get("text", "")) for x in d["todos"] if not x.get("done")]
                    notes.append(("还有 %d 件：%s。" % (len(left), "、".join(left[:8])))
                                 if left else "待办是空的，挺好。")
                    done.append("todo:query")
                else:
                    what = _u_str(a.get("text"), 80)
                    if what:
                        d = load_pet_tasks()
                        d["todos"].append({"id": int(time.time() * 1000),
                                           "text": what, "done": False})
                        save_pet_tasks(d)
                        notes.append("记下了：%s。" % what)
                        done.append("todo")
            elif k in ("clock", "date") and pet_voice:
                now = datetime.datetime.now()
                clock = pet_voice.cn_clock(now)
                week = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now.weekday()]
                if k == "date":
                    dc = "%s年%s月%s号" % (pet_voice._digits(str(now.year)),
                                           pet_voice._num(now.month), pet_voice._num(now.day))
                    notes.append("今天是%s，%s，%s。" % (dc, week, clock))
                else:
                    notes.append("现在是%s。" % clock)
                done.append(k)
            elif k == "knowledge" and pet_knowledge:
                q = _u_str(a.get("q"), 120)
                ans = pet_knowledge.answer(q) if q else ""
                if ans:
                    notes.append(str(ans)[:160])
                done.append("knowledge")
            elif k == "web":
                ctx = _brain_web_ctx(_u_str(a.get("q"), 120))
                if ctx:
                    notes.append(ctx[:300])
                done.append("web")
            elif k == "code" and pet_coder:
                # 「我自己写过什么代码」是本机事实，必须读索引，不能让模型凭记忆编
                q = _u_str(a.get("q"), 120) or _u_str(text, 120)
                r = pet_coder.recall(q)
                items = pet_coder._items()
                if r:
                    notes.append("我写过 %d 版，你要的是「%s」（%s，需求：%s），"
                                 "能读回来接着改，也能运行。"
                                 % (len(items), r.get("name", ""), r.get("language", ""),
                                    str(r.get("spec", ""))[:60]))
                elif items:
                    notes.append("我写过 %d 版，最近的是「%s」，需求是%s。"
                                 % (len(items), items[0].get("name", ""),
                                    str(items[0].get("spec", ""))[:60]))
                else:
                    notes.append("我还没在这台电脑上写过代码，去写代码页让我写一个。")
                done.append("code")
        except Exception as e:
            print("[unified] action %s err: %s" % (k, e), flush=True)
    return done, [n for n in notes if n]


def _parse_unified(raw):
    """从模型输出里抠出 JSON；容忍代码块、前后缀与 say/reply、do/actions 别名。"""
    if not raw:
        return None
    s = re.sub(r"^```(?:json)?|```$", "", str(raw).strip(), flags=re.M).strip()
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        o = json.loads(s[i:j + 1])
    except Exception:
        return None
    if not isinstance(o, dict):
        return None
    say = str(o.get("say") or o.get("reply") or "").strip()
    do = o.get("do") if isinstance(o.get("do"), list) else (
        o.get("actions") if isinstance(o.get("actions"), list) else [])
    return {"say": say, "do": do}


def _actions_fact(do, done=None):
    """确定性事实查询（报时/日期/应用/穿搭/待办）必须采用动作的真实结果，
    否则模型会自己编一个时间或清单，和动作结果自相矛盾。
    开应用失败时同样按真实结果回话，不能嘴上说「已经开了」而桌面没动静。"""
    landed = [str(x) for x in (done or [])]
    launched = any(x.startswith("launch:") and not x.startswith("launch:miss")
                   for x in landed)
    for a in (do if isinstance(do, list) else []):
        if not isinstance(a, dict):
            continue
        k = str(a.get("a") or "").strip().lower()
        if k == "launch" and not launched:
            return True
        if k in ("clock", "date", "apps"):
            return True
        if k == "outfit" and str(a.get("mode")) == "query":
            return True
        if k == "todo" and a.get("query"):
            return True
        if k == "code":
            return True
    return False


def _offline_reply(text):
    """统一入口的离线兜底：原有本地规则，仅在云端不可用或结构解析失败时启用。"""
    cmd = pet_command(text, brain_online=False)
    if cmd:
        push_qq_history("pet", "user", text)
        push_qq_history("pet", "assistant", cmd)
        return {"reply": cmd, "actions": [], "mode": "offline",
                "brain": dict(BRAIN_STATUS)}
    kb = pet_knowledge.context(text) if pet_knowledge else ""
    a = pet_knowledge.answer(text) if kb else ""
    result = {"reply": a} if a else handle_chat(text)
    r = pet_sanitize(result.get("reply", ""), text)
    if "这个号挂的是助手" in r:
        r = "我是白毛酱，也叫猫酱，同一个人。有事说。"
    push_qq_history("pet", "user", text)
    push_qq_history("pet", "assistant", r)
    return {"reply": r, "actions": [], "mode": "offline", "brain": dict(BRAIN_STATUS)}


def unified_reply(message, cloud_token="", cloud_model="", attachments=""):
    """统一入口薄包装：预处理 + 记下最后回答（供短时重复去重复用）。
    attachments 是本轮上传文件的正文片段，由 /api/pet-chat 的 files 生成。"""
    r = _unified_core(message, cloud_token, cloud_model, attachments)
    heard_set_reply(r.get("reply", ""))
    return r


# 耳朵（免唤醒常听）识别到一句后，后端直接完成「理解 → 动作 → 播报」。
# 以前只把文本存进 PET_HEAR 等面板 JS 轮询消费，面板没活跃/后台节流时
# 整句语音就白听了，这是「语音感应开应用不灵」的真正病根。
HEAR_EXEC = {"queue": [], "busy": False, "lock": threading.Lock(), "seq": 0}


def _hear_is_command(text):
    """指令类语句（开应用 / 电池 / 查杀）走直达通道，不排闲聊队列。

    闲聊句要等云端 0.6~6s 再等 TTS 合成，环境里持续有声音时队列会越堆越长；
    「打开微信」排在三句闲聊后面就是十几秒才开，用户看到的正是「不及时」。
    """
    t = str(text or "")
    try:
        if _open_command(t):
            return True
    except Exception:
        pass
    return bool(BATTERY_INTENT.search(t) or AV_INTENT.search(t) or
                PLUGIN_INTENT.search(t) or FINDER_INTENT.search(t) or
                VOICEPRINT_INTENT.search(t) or ANTI360_INTENT.search(t) or
                PRIVACY_INTENT.search(t) or
                (CODE_SELF_INTENT.search(t) and CODE_PAST.search(t)))


def hear_execute(text, seq):
    """执行耳朵听到的一句：指令直达，闲聊串行；返回是否受理。"""
    if _hear_is_command(text):
        # 面板用 exec_seq ≥ seq 判断「后端已接管」，之前直达分支没更新它，
        # 前端就再把同一句交给一次大模型并再播报一次 —— 正是「一次次响应」。
        with HEAR_EXEC["lock"]:
            HEAR_EXEC["seq"] = seq
        # 独立线程立刻跑确定性路由，应用当场启动，不占闲聊 worker、不等云端。
        threading.Thread(target=_hear_one, args=(text, seq),
                         kwargs={"direct": True}, daemon=True).start()
        return True
    with HEAR_EXEC["lock"]:
        if seq == HEAR_EXEC["seq"] or any(q[1] == seq for q in HEAR_EXEC["queue"]):
            return False
        HEAR_EXEC["queue"].append((text, seq))
        HEAR_EXEC["seq"] = seq
        if HEAR_EXEC["busy"]:
            return True
        HEAR_EXEC["busy"] = True
    threading.Thread(target=_hear_worker, daemon=True).start()
    return True


def _hear_one(text, seq, direct=False):
    """执行一句：统一入口（命中确定性路由时毫秒级落地动作）+ 播报。"""
    try:
        if direct and pet_voice:
            # 指令插进来时先把上一句闲聊播报掐掉，让「给你开了」立刻出声
            try:
                pet_voice.stop_speaking(clear_barge=True)
            except Exception:
                pass
        cfg = _load_json(QQ_CONFIG_FILE, {})
        r = unified_reply(text, cfg.get("cloudToken", ""), cfg.get("cloudModel", ""))
        reply = r.get("reply", "") or "嗯。"
        acts = r.get("actions", [])
        launches = [str(a).split(":", 1)[1] for a in acts
                    if str(a).startswith("launch:") and ":" in str(a)]
        if _announce_held(seq):
            # 开应用类指令：动作已经在 voice_launch_route 里当场落地，
            # 这里只把「说」交给合并器，连续几条不再各播一次。
            PET_HEAR.update(handled=seq, reply="", actions=acts, mode="unified")
            if launches:
                _announce_add(launches)
            print("[pet] 指令已落地 [%s] → 并入合并回执 %s" % (text, launches),
                  flush=True)
            return
        PET_HEAR.update(handled=seq, reply=reply,
                        actions=acts, mode=r.get("mode", ""))
        if pet_voice:
            kind = "alert" if re.search(r"提醒|计时|时间到", text) else "chat"
            said = pet_voice.clean(reply)
            PET_HEAR["spoken"] = said
            # 提交点已开窗，这里只刷新 text（诊断用）并确保不缩短窗口
            PET_SPEAK_HOLD.update(until=max(PET_SPEAK_HOLD.get("until", 0),
                                            time.time() + 8.0), text=said)
            r2 = pet_voice.speak(reply, kind, _pet_speak_signal)
            # 合成完成后按「本轮实际播报时长」延长，只延长不缩短：
            # 长告警/文件名播报实测 11.9s，写死 8s 会让旧页面在播完前再来一次，
            # 叠出重影人声。
            if r2.get("ok"):
                hold = max(8.0, (r2.get("ms") or 8000) / 1000.0 + 1.0)
                PET_SPEAK_HOLD.update(until=max(PET_SPEAK_HOLD["until"],
                                                time.time() + hold), text=said)
        print("[pet] 耳朵代答%s [%s] → %s %s" %
              ("(指令直达)" if direct else "", text, reply[:40],
               r.get("actions", [])), flush=True)
    except Exception as e:
        print("[pet] hear execute: %s" % str(e)[:160], flush=True)
        PET_HEAR.update(handled=seq, reply="嗯，我这边卡了一下。", actions=[])
    finally:
        # 无论走合并回执、正常播报还是异常，都要解除这条指令的在途屏障
        _announce_done(seq)


def _hear_worker():
    while True:
        with HEAR_EXEC["lock"]:
            if not HEAR_EXEC["queue"]:
                HEAR_EXEC["busy"] = False
                return
            text, seq = HEAR_EXEC["queue"].pop(0)
        _hear_one(text, seq)


def _local_status_context(text):
    """问到本机安全/告警时，把守卫当前发现注入统一入口，别让模型凭空编。

    否则「那个落盘的文件叫什么」这类问题，模型没有任何本机事实可用，
    只能含糊过去；注入后答出的文件名还能被语音前端翻成中文念出来。
    """
    if not pet_guard or not re.search(
            r"落盘|告警|守卫|安全|查杀|体检|可疑|杀毒|病毒|defender|临时目录",
            str(text or ""), re.I):
        return ""
    try:
        fs = [f for f in pet_guard.status().get("scan", {}).get("findings", [])
              if f.get("level") in ("warn", "alert")]
        if not fs:
            return ""
        lines = ["【本机守卫当前提醒（真实巡检结果，据此回答，不要编）】"]
        for f in fs[:3]:
            lines.append("- %s：%s" % (f.get("title", ""),
                                       str(f.get("detail", ""))[:220]))
        return "\n".join(lines)
    except Exception:
        return ""


def _unified_core(message, cloud_token="", cloud_model="", attachments=""):
    """统一入口：语音、打字、漫游、开应用、提醒……都交给同一个大模型理解并决策。

    历史 uid 必须是 pet，和 push_qq_history 写入的 key 一致，否则每句都在单轮裸聊。
    """
    text = heard_clean(message)
    if not text:
        return {"reply": "嗯？", "actions": [], "mode": "offline",
                "brain": dict(BRAIN_STATUS)}
    dup = heard_dedup(text)
    if dup:
        return {"reply": dup, "actions": [], "mode": "dedup",
                "brain": dict(BRAIN_STATUS)}
    # 系统级指令（电池诊断 / 自动查杀）先直达，避免被云端超时拖死
    sysrouted = system_command_route(text)
    if sysrouted:
        return sysrouted
    jarvis = agent_route(text)
    if jarvis:
        return jarvis
    # v2.40：先判「我自己写过的代码」。必须放在开应用路由之前——
    # VOICE_OPEN_INTENT 里含「运行」，否则「运行我写的质数判断脚本」会被当成
    # 开应用指令，去找一个叫 prime_check.py 的程序并如实报「没能打开」。
    ghrouted = github_route(text)
    if ghrouted:
        return ghrouted
    upgraded = upgrade_route(text)
    if upgraded:
        return upgraded
    coded = code_route(text)
    if coded:
        return coded
    # 语音指令直达：开软件这类封闭动作先由本机索引确定性落地，
    # 不再赌模型这次会不会吐出 launch；没命中仍交回下面同一个大模型入口。
    routed = voice_launch_route(text)
    if routed:
        return routed
    online = BRAIN_ANON or bool(cloud_token) or ext_usable()
    if online:
        kb = pet_knowledge.context(text, limit=6) if pet_knowledge else ""
        persona = PET_PERSONA_FAST + (("\n【可查的本地资料】\n" + kb[:1400]) if kb else "")
        # v2.40：我写过的代码是我的记忆，不是可选项；命中具体一版时连正文一起带，
        # 这样才能讲解/接着改/引用，而不是含糊说「不记得」。
        if pet_coder:
            try:
                _cs = pet_coder.summary(5)
                if _cs:
                    persona += "\n" + _cs
                _cc = pet_coder.code_context(text)
                if _cc:
                    persona += "\n" + _cc[:8000]
            except Exception as e:
                print("[pet] code context: %s" % str(e)[:120], flush=True)
        if attachments:
            persona += "\n" + str(attachments)[:24000]
        local = _local_status_context(text)
        if local:
            persona += "\n" + local
        # 语音/桌宠通道必须有端到端超时预算：外部模型通道 timeout 默认 60s、
        # 平台网关 90s，未命中确定性路由的一句话能把整个请求挂死（实测 curl 40s
        # 无响应、日志只有客户端断连）。超时就当模型没回，走下面已有的离线降级。
        try:
            raw = _VOICE_LLM_POOL.submit(
                cloud_llm_reply, text, cloud_token, cloud_model,
                uid="pet", persona=persona, structured=True
            ).result(timeout=VOICE_LLM_TIMEOUT)
        except Exception as e:
            BRAIN_STATUS["last_error"] = "语音通道超时 %.1fs" % VOICE_LLM_TIMEOUT
            BRAIN_STATUS["fallbacks"] += 1
            raw = None
        parsed = _parse_unified(raw)
        if parsed:
            UNIFIED_STATUS["calls"] += 1
            done, notes = run_actions(parsed["do"], text)
            UNIFIED_STATUS["actions"] += len(done)
            say = pet_sanitize(parsed["say"], text)
            if notes and _actions_fact(parsed["do"], done):
                say = pet_sanitize(notes[0], text)   # 事实类以真实结果为准
            elif (notes and any(str(x).startswith("launch:") for x in done)
                  and re.search(r"看看能不能|不确定|等一下|先试试|我试试|应该可以|试试看", say)):
                say = pet_sanitize(notes[0], text)   # 开应用别回半吊子的试探话
            elif not say or len(say) < 4:
                say = pet_sanitize(notes[0], text) if notes else qq_casual_reply(text)
            # 模型一个 launch 都没写、却说「给你打开了」：按真实结果纠正，
            # 否则语音说了「打开X」，桌面没动静而她嘴上已经报功。
            if (VOICE_OPEN_INTENT.search(text)
                    and not any(str(x).startswith("launch:") for x in done)
                    and re.search(r"给你开|打开了|开上了|开好了|已经开|这就开|开了", say)):
                say = "「%s」我这边没找到，换个名字说说？" % (_app_target(text) or "它")
            push_qq_history("pet", "user", text)
            push_qq_history("pet", "assistant", say)
            UNIFIED_STATUS["mode"] = "unified"
            return {"reply": say, "actions": done, "mode": "unified",
                    "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
        if raw:
            # 模型回了纯文本：说话照用，动作再用本地规则补一次冗余兜底
            UNIFIED_STATUS["parse_fail"] += 1
            pet_command(text, brain_online=True)
            say = pet_sanitize(raw, text)
            push_qq_history("pet", "user", text)
            push_qq_history("pet", "assistant", say)
            return {"reply": say, "actions": [], "mode": "unified-text",
                    "unified": dict(UNIFIED_STATUS), "brain": dict(BRAIN_STATUS)}
    UNIFIED_STATUS["fallback"] += 1
    BRAIN_STATUS["fallbacks"] += 1
    UNIFIED_STATUS["mode"] = "offline"
    return _offline_reply(text)


def pet_reply(message, cloud_token="", cloud_model=""):
    """兼容旧调用点：统一入口的薄包装，只取回复文本。"""
    return unified_reply(message, cloud_token, cloud_model).get("reply", "嗯？")


def load_pet_tasks():
    d = _load_json(PET_TASKS_FILE, {})
    if not isinstance(d, dict):
        d = {}
    return {"reminders": d.get("reminders") or [], "todos": d.get("todos") or []}


def save_pet_tasks(data):
    _save_json(PET_TASKS_FILE, {
        "reminders": (data.get("reminders") or [])[:60],
        "todos": (data.get("todos") or [])[:120],
    })
    return True


# QQ 私聊多轮上下文（按用户隔离，内存保存）
QQ_HISTORY = {}


def push_qq_history(uid, role, content):
    h = QQ_HISTORY.setdefault(uid, [])
    h.append({"role": role, "content": str(content)[:1500]})
    # 桌宠对话吃满算力配置的多轮窗口（40 条 ≈ 20 轮）；QQ 代聊仍保持轻量 12 条
    cap = BRAIN["history"] if uid == "pet" else 12
    if len(h) > cap:
        del h[:len(h) - cap]


QQ_CASUAL = [
    "在，说吧",
    "嗯，刚看到",
    "怎么了",
    "我在，你说",
]


# 代聊场景：本地大脑里带桌面助手腔、配置引导或本机信息的话不能发给 QQ 好友
QQ_INTERNAL_HINTS = (
    "本地模式", "API Key", "设置里", "桌面 AI 助手", "桌面管理", "桌面上的活",
    "打开记事本", "查看桌面文件", "点右下角麦克风", "云端大脑", "桌面上的内容",
    "浏览器已打开", "已经帮你打开", "系统信息", "文件创建成功", "打开失败",
)

# 一眼就能看出是 AI 生成的话术；命中就换成自然兜底
QQ_AI_TELLS = (
    "作为一个AI", "作为一个 AI", "我是语言模型", "有什么可以帮", "有什么能帮",
    "希望对你有帮助", "综上所述", "总之来说", "感谢您的", "随时为您",
    "我理解你的感受", "听起来你一定", "很抱歉听到", "如果您还有", "祝您",
    "首先，", "其次，", "我这儿随时在线", "有什么吩咐",
)


def qq_sanitize(reply, text):
    """去 AI 腔 + 挡掉桌面助手内部提示，让发出去的像人打的字。"""
    r = (reply or "").strip()
    if any(h in r for h in QQ_INTERNAL_HINTS):
        return qq_casual_reply(text)
    if any(t in r for t in QQ_AI_TELLS):
        return qq_casual_reply(text)
    # 去掉 emoji、装饰符号和波浪号
    r = re.sub(r"[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U00002600-\U000026FF\uFE0F]", "", r)
    r = r.replace("～", "").replace("~", "").strip()
    # 真人不写小作文：最多留前两句
    if len(r) > 90:
        segs = re.split(r"(?<=[。！？!?\n])", r)
        r = "".join(segs[:2]).strip()
    if len(r) > 120:
        r = r[:120].rstrip("，,、 ")
    return r or qq_casual_reply(text)


def qq_casual_reply(text):
    if re.search(r"你好|嗨|哈喽|在吗|在么|早上好|晚安", text):
        return "在，怎么了"
    if re.search(r"谢谢|感谢", text):
        return "没事"
    if re.search(r"你是谁|你叫什么|是机器人|是本人吗", text):
        return "这个号挂的是助手，找我有事？"
    if text.endswith(("？", "?")) or re.search(r"怎么|为什么|什么|能不能|可以吗", text):
        return random.choice([
            "这个我得想想，你先说你怎么看",
            "哈哈展开讲讲",
            "哪方面？",
        ])
    return random.choice(QQ_CASUAL)


def qq_mutex_alive():
    """用 QQ 机器人持有的命名互斥体探活。守护托管或后端重启后，
    仅靠 QQ_PROC 子进程句柄会把仍在运行的机器人误判成掉线。"""
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        k.OpenMutexW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.OpenMutexW(0x001F0001, 0, "Local\\ShirokoQQBot")
        if h:
            k.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def qq_start():
    """启动 QQ 机器人子进程"""
    if QQ_PROC["proc"] and QQ_PROC["proc"].poll() is None:
        return {"ok": True, "message": "已在运行中", "pid": QQ_PROC["proc"].pid}
    if qq_mutex_alive():
        st = _load_json(QQ_STATE_FILE, {})
        return {"ok": True, "message": "已在运行中（守护托管）", "pid": st.get("pid")}
    cfg = _load_json(QQ_CONFIG_FILE, {})
    if not cfg.get("appId") or not cfg.get("clientSecret"):
        return {"ok": False, "error": "请先填写 AppID 和 ClientSecret"}
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "qq_bot.py")],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        QQ_PROC["proc"] = proc
        upgrade_log("启动 QQ 机器人（合规 WebSocket 模式）")
        return {"ok": True, "message": "QQ 机器人已启动", "pid": proc.pid}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def qq_stop():
    """停止 QQ 机器人子进程"""
    proc = QQ_PROC["proc"]
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    QQ_PROC["proc"] = None
    upgrade_log("停止 QQ 机器人")
    return {"ok": True, "message": "已停止"}


def qq_status():
    state = _load_json(QQ_STATE_FILE, {})
    proc = QQ_PROC["proc"]
    owned = bool(proc and proc.poll() is None)
    running = owned or qq_mutex_alive()
    return {
        "ok": True,
        "running": running,
        "pid": proc.pid if owned else state.get("pid"),
        "status": state.get("status", "stopped"),
        "bot_name": state.get("bot_name", ""),
        "error": state.get("error", ""),
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 允许本地 file:// 页面跨域访问本机服务
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            return {}

    def _upload_multipart(self, ctype):
        """接收前端 FormData：手写 boundary 解析，避免依赖已移除的 cgi 模块。"""
        if not pet_upload:
            self._json({"ok": False, "error": "上传模块未加载：" +
                        globals().get("PET_UPLOAD_ERROR", "")}, 500)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
        except Exception:
            length = 0
        if length <= 0 or length > pet_upload.MAX_TOTAL:
            self._json({"ok": False, "error": "请求体为空或超过 60MB 上限"}, 413)
            return
        m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype, re.I)
        if not m:
            self._json({"ok": False, "error": "缺少 multipart boundary"}, 400)
            return
        boundary = (m.group(1) or m.group(2) or "").strip().encode("utf-8")
        raw = self.rfile.read(length)
        saved, errs = [], []
        for part in raw.split(b"--" + boundary):
            if b"\r\n\r\n" not in part:
                continue
            head, _, content = part.partition(b"\r\n\r\n")
            if content.endswith(b"\r\n"):
                content = content[:-2]
            hm = (re.search(rb'filename="([^"]*)"', head, re.I) or
                  re.search(rb"filename=([^;\r\n]+)", head, re.I))
            if not hm:
                continue
            fn = (hm.group(1) or b"").decode("utf-8", "ignore").strip('"')
            if not fn or not content:
                continue
            if len(saved) >= pet_upload.MAX_FILES:
                errs.append("最多 %d 个文件，后面的没接收" % pet_upload.MAX_FILES)
                break
            try:
                saved.append(pet_upload.save(fn, content))
            except ValueError as e:
                errs.append("%s：%s" % (fn, e))
            except Exception as e:
                errs.append("%s：保存失败 %s" % (fn, e))
        self._json({"ok": True, "files": saved, "count": len(saved),
                    "errors": errs, "status": pet_upload.status()})

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain; charset=utf-8")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/shutdown":
            # 优雅退出：升级/重启时走这里，避免强杀进程导致后台任务报 failed
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._json({"ok": False, "error": "仅允许本机调用"}, 403)
                return
            self._json({"ok": True, "message": "服务正在关闭"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(ROOT, "index.html"), "r", encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception as e:
                self._send(500, str(e), "text/plain; charset=utf-8")
            return

        if path in ("/pet", "/pet.html"):
            # 桌宠透明窗口走同源 HTTP，避免中文 file:// 路径 + query 导致 WebView2 空白
            try:
                with open(os.path.join(ROOT, "白毛酱桌宠.html"), "r", encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception as e:
                self._send(500, str(e), "text/plain; charset=utf-8")
            return

        if path == "/avatar.png":
            try:
                with open(os.path.join(ASSETS, "avatar.png"), "rb") as f:
                    self._send(200, f.read(), "image/png")
            except Exception as e:
                self._send(404, str(e), "text/plain; charset=utf-8")
            return

        if path.startswith("/assets/"):
            name = os.path.basename(urllib.parse.unquote(path))
            full = os.path.join(ASSETS, name)
            if os.path.isfile(full):
                ctype = ("application/javascript; charset=utf-8" if name.endswith(".js")
                         else "image/png" if name.lower().endswith(".png")
                         else "image/jpeg" if name.lower().endswith((".jpg", ".jpeg"))
                         else "application/octet-stream")
                try:
                    with open(full, "rb") as f:
                        self._send(200, f.read(), ctype)
                except Exception as e:
                    self._send(404, str(e), "text/plain; charset=utf-8")
            else:
                self._send(404, "not found", "text/plain; charset=utf-8")
            return

        if path == "/api/system":
            self._json({"ok": True, "data": system_info(), "time": now_str()})
            return

        if path == "/api/files":
            self._json(list_files(query.get("path", [ALLOWED_ROOTS[0]])[0]))
            return

        if path == "/api/health":
            self._json({"ok": True, "status": "online", "name": "白毛酱", "version": "2.4-白毛猫酱合并版"})
            return

        if path == "/api/skills":
            self._json({"ok": True, "skills": load_skills()})
            return

        if path == "/api/memory":
            self._json({"ok": True, "memory": load_memory()})
            return

        if path == "/api/log":
            self._json({"ok": True, "log": _load_json(LOG_FILE, [])})
            return

        if path == "/api/qq/status":
            self._json(qq_status())
            return

        if path == "/api/qq/config":
            cfg = _load_json(QQ_CONFIG_FILE, {})
            # 不回传 secret 明文，只回传是否已配置
            self._json({"ok": True, "appId": cfg.get("appId", ""), "sandbox": cfg.get("sandbox", False),
                        "hasSecret": bool(cfg.get("clientSecret")), "cloudSynced": bool(cfg.get("cloudToken"))})
            return

        if path == "/api/qq/log":
            try:
                with open(os.path.join(DATA_DIR, "qq_bot.log"), "r", encoding="utf-8") as f:
                    lines = f.readlines()[-60:]
            except Exception:
                lines = []
            self._json({"ok": True, "log": "".join(lines)})
            return

        if path == "/api/persona":
            self._json({"ok": True, "persona": build_persona()})
            return

        if path == "/api/pet/tasks":
            # 桌宠管家与主界面共用的提醒/待办
            self._json({"ok": True, **load_pet_tasks()})
            return

        if path == "/api/pet/signal":
            # 面板 → 人物窗口：说话中 / 情绪表情（人物窗口每 ~2 秒轮询）
            self._json(PET_SIGNAL)
            return

        if path == "/api/pet/voice-state":
            # 精确播放态（回声过滤 / barge-in 的诊断与 HTTP 兜底通道）
            self._json({"ok": True, **PET_VOICE_STATE,
                        "play": pet_voice.play_state() if pet_voice else {},
                        "port": VOICE_STATE_PORT})
            return

        if path == "/api/pet/battery":
            # 电池状态 + 「为什么停在 97 不动」诊断；?force=1 立即重采，?history=1 带趋势
            if not pet_battery:
                self._json({"ok": False, "error": globals().get("PET_BATTERY_ERROR", "模块未加载")})
                return
            d = pet_battery.status(force="force" in (self.path or ""))
            if "history" in (self.path or ""):
                try:
                    with open(os.path.join(DATA_DIR, "battery_history.json"),
                              "r", encoding="utf-8") as f:
                        d["samples"] = json.load(f)
                except Exception:
                    d["samples"] = []
            self._json(d)
            return

        if path == "/api/pet/antivirus":
            if not pet_antivirus:
                self._json({"ok": False, "error": globals().get("PET_ANTIVIRUS_ERROR", "模块未加载")})
                return
            self._json(pet_antivirus.status())
            return

        if path == "/api/pet/anti360":
            if not pet_anti360:
                self._json({"ok": False, "error": globals().get("PET_ANTI360_ERROR", "模块未加载")})
                return
            if "scan" in (self.path or ""):
                self._json(pet_anti360.scan())
            else:
                self._json(pet_anti360.status())
            return

        if path == "/api/pet/privacy":
            if not pet_privacy:
                self._json({"ok": False, "error": globals().get("PET_PRIVACY_ERROR", "模块未加载")})
                return
            if "forensics" in (self.path or ""):
                self._json(pet_privacy.forensics())
            elif "scan" in (self.path or ""):
                self._json(pet_privacy.scan())
            else:
                self._json(pet_privacy.status())
            return

        if path == "/api/pet/goto":
            self._json(PET_GOTO)
            return

        if path == "/api/pet/mouse":
            self._json(PET_MOUSE)
            return

        if path == "/api/pet/scale":
            self._json(PET_SCALE)
            return

        if path == "/api/pet/knowledge":
            self._json(pet_knowledge.stats() if pet_knowledge else
                       {"ok": False, "error": "知识库模块未加载：" +
                        globals().get("PET_KB_IMPORT_ERROR", "")})
            return

        if path == "/api/pet/uploads":
            self._json(pet_upload.status() if pet_upload else
                       {"ok": False, "error": "上传模块未加载：" +
                        globals().get("PET_UPLOAD_ERROR", "")})
            return

        if path == "/api/pet/coder":
            self._json(pet_coder.status() if pet_coder else
                       {"ok": False, "error": "代码模块未加载：" +
                        globals().get("PET_CODER_ERROR", "")})
            return

        if path == "/api/pet/upgrade":
            self._json(pet_upgrader.status() if pet_upgrader else
                       {"ok": False, "error": "升级模块未加载：" +
                        globals().get("PET_UPGRADER_ERROR", "")})
            return

        if path == "/api/pet/github":
            # v2.42 GitHub 升级源：GET 只报本机状态，不发起网络请求
            self._json(pet_github.status() if pet_github else
                       {"ok": False, "error": "GitHub 升级源模块未加载：" +
                        globals().get("PET_GITHUB_ERROR", "")})
            return

        if path == "/api/pet/brain":
            cfg = _load_json(QQ_CONFIG_FILE, {})
            if BRAIN_ANON or cfg.get("cloudToken"):
                cloud_llm_models(cfg.get("cloudToken", ""))
            self._json(brain_status())
            return

        if path == "/api/pet/compute":
            if not pet_compute:
                self._json({"ok": False, "error": "算力中心未加载：" +
                            globals().get("PET_COMPUTE_ERROR", "")})
                return
            r = pet_compute.status()
            r["live"] = {
                "asr_threads": pet_compute.threads("asr", 2),
                "tts_threads": pet_compute.threads("tts", 4),
                "vad_threads": pet_compute.threads("vad", 1),
                "speaker_threads": pet_compute.threads("speaker", 1),
                "kws_threads": pet_compute.threads("kws", 2),
                "llm_workers": _VOICE_LLM_WORKERS,
                "llm_timeout": VOICE_LLM_TIMEOUT,
                "brain": {"model": BRAIN["model"], "deep_model": BRAIN["deep_model"],
                          "daily_limit": BRAIN["daily_limit"], "cache_ttl": BRAIN["cache_ttl"],
                          "history": BRAIN["history"], "max_tokens": BRAIN["max_tokens"],
                          "auto_deep": BRAIN["auto_deep"]},
            }
            self._json(r)
            return

        if path == "/api/pet/agent":
            self._json(pet_agent.status() if pet_agent else
                       {"ok": False, "error": "智能体模块未加载：" +
                        globals().get("PET_AGENT_ERROR", "")})
            return

        if path == "/api/pet/wake":
            self._json(pet_wake.status() if pet_wake else
                       {"ok": False, "error": "唤醒词模块未加载：" +
                        globals().get("PET_WAKE_ERROR", "")})
            return

        if path == "/api/pet/provider":
            self._json(ext_public())
            return

        if path == "/api/pet/guard":
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载：" + globals().get("PET_GUARD_IMPORT_ERROR", "")})
                return
            self._json(pet_guard.status())
            return

        if path == "/api/pet/guard/av":
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json({"ok": True, "link": pet_guard.av_link()})
            return

        if path == "/api/pet/hear":
            # 耳朵识别出的中文：面板按 seq 取新句子；后端已代答时把结果一起带回，
            # 前端只做显示，不再重复调一次大模型、也不再重复播报。
            self._json({"ok": True, "seq": PET_HEAR["seq"], "text": PET_HEAR["text"],
                        "ts": PET_HEAR["ts"], "ear": PET_EAR,
                        "handled": PET_HEAR["handled"], "reply": PET_HEAR["reply"],
                        "actions": PET_HEAR["actions"], "mode": PET_HEAR["mode"],
                        "exec_seq": HEAR_EXEC["seq"]})
            return

        if path == "/api/pet/ear":
            self._json(PET_EAR)
            return

        if path == "/api/pet/voiceprint":
            self._json(pet_voiceprint.status() if pet_voiceprint else
                       {"ok": False, "error": globals().get("PET_VOICEPRINT_ERROR", "")})
            return

        if path == "/api/pet/plugins":
            self._json(pet_plugins.status() if pet_plugins else
                       {"ok": False, "error": globals().get("PET_PLUGINS_ERROR", "")})
            return

        if path == "/api/pet/finder":
            self._json(pet_finder.status() if pet_finder else
                       {"ok": False, "error": globals().get("PET_FINDER_ERROR", "")})
            return

        if path == "/api/pet/asr":
            # 语音输入引擎状态：本地离线中文识别是否可用
            self._json(asr_ready())
            return

        if path == "/api/pet/voice":
            # 已安装的本地中文语音包信息 + 读音索引与固化回归自检
            if pet_voice:
                d = pet_voice.info()
                d["pron_index"] = (pet_pron_index.info() if pet_pron_index else
                                   {"loaded": False, "error": globals().get("PET_PRON_INDEX_ERROR", "")})
                sc = selfcheck()
                d["selfcheck"] = {k: sc.get(k) for k in ("ok", "pass", "total", "sections", "version")}
                if not sc.get("ok"):
                    d["selfcheck"]["fails"] = sc.get("fails", [])[:10]
                self._json(d)
            else:
                self._json({"ok": False, "ready": False,
                            "error": "语音模块未加载：" + globals().get("PET_VOICE_IMPORT_ERROR", "")})
            return

        if path == "/api/pet/broker":
            # v2.47：白毛中介层自检。只读，返回守护/后端/启动代理各自的 Job 位置
            try:
                import pet_broker
                self._json(pet_broker.status())
            except Exception as e:
                self._json({"ok": False, "error": repr(e)})
            return

        if path == "/api/pet/autonomy":
            # v2.50：受限自愈引擎状态（只读）：权限边界、常驻线程、最近审计
            try:
                import pet_autonomy
                self._json(pet_autonomy.status())
            except Exception as e:
                self._json({"ok": False, "error": repr(e)})
            return

        if path == "/api/pet/launchdiag":
            # 语音唤起应用落地诊断：在后端进程上下文里对比各种启动方式
            import ctypes
            exe = r"C:\Program Files\Tencent\Weixin\Weixin.exe"
            clean = _gui_env()
            out = {"pid": os.getpid(), "cwd": os.getcwd(),
                   "admin": bool(ctypes.windll.shell32.IsUserAnAdmin()),
                   "console": bool(ctypes.windll.kernel32.GetConsoleWindow()),
                   "env_count": len(os.environ), "clean_env_count": len(clean),
                   "dropped": sorted(set(os.environ) - set(clean)),
                   "electron": {k: v for k, v in os.environ.items()
                                if "ELECTRON" in k.upper() or "NODE" in k.upper()},
                   "last_diag": dict(_LAUNCH_DIAG),
                   "diag_by_target": [
                       {"target": k[-80:], "last": v.get("last", ""),
                        "queued": bool(v.get("queued")),
                        "stale_blocked": bool(v.get("stale_blocked")),
                        "age_s": round(time.time() - v.get("ts", 0), 1)}
                       for k, v in list(_LAUNCH_DIAG_BY_KEY.items())[-6:]],
                   "launcher_result": _launcher_result(),
                   "batch": dict(_BATCH_STATS),
                   "coalesce": {"runs": _ANN["runs"], "merged": _ANN["merged"],
                                "pending": list(_ANN["names"]),
                                "inflight": len(_ANN["inflight"]),
                                "rearm": _ANN["rearm"], "window_s": _ANN_WINDOW},
                   "stale_helpers": {n: _any_running([n]) for n in
                                     _STALE_HELPERS.get("weixin.exe", [])},
                   "tests": {}}
            if "fn" in (self.path or ""):
                subprocess.run(["taskkill", "/F", "/IM", "Weixin.exe"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.8)
                out["env_has_electron"] = "ELECTRON_RUN_AS_NODE" in _gui_env()
                for label, kw in (("plain", {}), ("cleanenv", {"env": _gui_env()}),
                                  ("shell", {"shell": True})):
                    subprocess.run(["taskkill", "/F", "/IM", "Weixin.exe"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(0.8)
                    try:
                        p = subprocess.Popen([exe], stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, **kw)
                        time.sleep(0.9)
                        out["tests"][label] = "rc=%s" % p.poll()
                    except Exception as e:
                        out["tests"][label] = "EXC " + repr(e)[:140]
                subprocess.run(["taskkill", "/F", "/IM", "Weixin.exe"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.8)
                out["tests"]["fn"] = _launch_lnk_verified(
                    r"C:\Users\Public\Desktop\微信.lnk")
                subprocess.run(["taskkill", "/F", "/IM", "Weixin.exe"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.8)
                box = {}
                def _run():
                    try:
                        box["r"] = voice_launch_route("打开微信")
                    except Exception as e:
                        box["err"] = repr(e)[:160]
                th = threading.Thread(target=_run, daemon=True)
                th.start(); th.join(25)
                out["tests"]["route_thread"] = {k: (v.get("actions") if isinstance(v, dict) else v)
                                                for k, v in box.items()}
            self._json(out)
            return

        if path == "/api/pet/selfcheck":
            # 语音链路固化回归自检：?force=1 强制重跑
            self._json(selfcheck(force="force" in (self.path or "")))
            return

        if path == "/api/pet/tap":
            self._json(PET_TAP)
            return

        if path == "/api/pet/roam":
            self._json(PET_ROAM)
            return

        if path == "/api/pet/apps":
            # 桌面可启动项 + 图标屏幕坐标（给桌宠走过去点它）
            apps = pet_desktop.list_apps() if pet_desktop else []
            self._json({"ok": True, "apps": apps})
            return

        if path == "/api/pet/look":
            # 今日穿搭 + 全部衣橱；手动试穿覆盖带日期，隔天自动回轮换
            meta = _load_json(os.path.join(DATA_DIR, "pet_looks.json"), {})
            outs = meta.get("outfits", [])
            override = _load_json(PET_OUTFIT_FILE, {})
            active = override.get("id") if override.get("date") == datetime.date.today().isoformat() else ""
            if not active:
                active = meta.get("today", "")
            hit = next((o for o in outs if o["id"] == active), None)
            self._json({"ok": True, "outfit": hit or {}, "outfits": outs,
                        "expressions": meta.get("expressions", []),
                        "date": datetime.date.today().isoformat(),
                        "auto": not bool(override.get("id") and override.get("date") == datetime.date.today().isoformat())})
            return

        if path == "/api/naruto":
            # 已植入的 3000 分操作思路：可查全量，也可带 q 检索相关卡片
            kb = load_naruto_kb()
            q = query.get("q", [""])[0]
            cards = naruto_cards(q, 6) if q else (kb.get("cards") or [])
            self._json({
                "ok": bool(kb),
                "name": kb.get("name", ""),
                "version": kb.get("version", ""),
                "scope": kb.get("scope", ""),
                "core_belief": kb.get("core_belief", ""),
                "mechanics": kb.get("mechanics", {}),
                "count": len(kb.get("cards") or []),
                "pitfalls": kb.get("pitfalls") or [],
                "matched": q,
                "cards": [{"id": c.get("id", ""), "title": c.get("title", ""),
                           "principle": c.get("principle", ""), "detail": c.get("detail", ""),
                           "talk": c.get("talk") or []} for c in cards],
            })
            return

        if path == "/api/proactive":
            self._json({"ok": True, "text": proactive_topic()})
            return

        if path == "/api/search":
            q = query.get("q", [""])[0]
            self._json(web_search(q, limit=4))
            return

        if path == "/api/selfcheck":
            stats = load_stats()
            top = sorted(stats.get("commands", {}).items(), key=lambda x: -x[1])[:5]
            self._json({
                "ok": True,
                "version": "2.4-白毛猫酱合并版",
                "uptime_sec": int(time.time() - START_TIME),
                "skills": len(load_skills()),
                "memories": len(load_memory()),
                "naruto": len(load_naruto_kb().get("cards") or []),
                "learned": stats.get("learned", 0),
                "total_commands": stats.get("total", 0),
                "top_commands": [{"name": n, "count": c} for n, c in top],
                "self_heals": stats.get("self_heals", 0),
                "guardian_360": guardian_summary(),
                "privacy_guard": privacy_summary(),
                "services": {"filesystem": os.path.isdir(DATA_DIR), "web": True},
            })
            return

        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        ctype = self.headers.get("Content-Type", "") or ""
        if path == "/api/pet/upload" and "multipart/form-data" in ctype.lower():
            self._upload_multipart(ctype)
            return
        body = self._body()

        if path == "/api/chat":
            result = handle_chat(
                body.get("message", ""),
                body.get("apiKey", ""),
                body.get("baseUrl", ""),
                body.get("model", ""),
            )
            self._json({"ok": True, **result})
            return

        if path == "/api/files":
            self._json(list_files(body.get("path", "")))
            return

        if path == "/api/open":
            self._json(open_path(body.get("path", "")))
            return

        if path == "/api/create":
            self._json(create_file(body.get("path", ""), body.get("content", "")))
            return

        if path == "/api/app":
            self._json(open_app(body.get("name", "")))
            return

        if path == "/api/test-llm":
            self._json(test_llm(body.get("apiKey", ""), body.get("baseUrl", ""), body.get("model", "")))
            return

        if path == "/api/skill/add":
            ok = add_skill(body.get("trigger", ""), body.get("response", ""))
            self._json({"ok": ok, "message": "技能已学会" if ok else "触发词不能为空", "skills": load_skills()})
            return

        if path == "/api/skill/delete":
            skills = [s for s in load_skills() if s.get("trigger") != body.get("trigger", "")]
            save_skills(skills)
            upgrade_log("删除技能：" + str(body.get("trigger", "")))
            self._json({"ok": True, "skills": skills})
            return

        if path == "/api/memory/set":
            mem = load_memory()
            k, v = str(body.get("key", "")).strip(), str(body.get("value", "")).strip()
            if k:
                mem[k] = v; save_memory(mem)
                upgrade_log(f"更新记忆：{k}={v}")
            self._json({"ok": bool(k), "memory": mem})
            return

        if path == "/api/qq/config":
            cfg = _load_json(QQ_CONFIG_FILE, {})
            if "appId" in body:
                cfg["appId"] = str(body.get("appId", "")).strip()
            if "clientSecret" in body and str(body.get("clientSecret", "")).strip():
                cfg["clientSecret"] = str(body.get("clientSecret", "")).strip()
            if "sandbox" in body:
                cfg["sandbox"] = bool(body.get("sandbox"))
            _save_json(QQ_CONFIG_FILE, cfg)
            upgrade_log("更新 QQ 机器人配置")
            self._json({"ok": True, "appId": cfg.get("appId", ""), "sandbox": cfg.get("sandbox", False),
                        "hasSecret": bool(cfg.get("clientSecret"))})
            return

        if path == "/api/qq/start":
            self._json(qq_start())
            return

        if path == "/api/qq/stop":
            self._json(qq_stop())
            return

        if path == "/api/qq/sync-cloud":
            # 前端登录后同步 accessToken，让 QQ 机器人也能用云端大模型代聊
            cfg = _load_json(QQ_CONFIG_FILE, {})
            token = str(body.get("cloudToken", "")).strip()
            if token:
                cfg["cloudToken"] = token
                cfg["cloudModel"] = str(body.get("cloudModel", "")).strip()
                _save_json(QQ_CONFIG_FILE, cfg)
                upgrade_log("同步云端登录态到 QQ 机器人")
            self._json({"ok": bool(token), "synced": bool(token)})
            return

        if path == "/api/qq-reply":
            # QQ 消息的大脑入口（供 qq_bot.py 调用）
            cfg = _load_json(QQ_CONFIG_FILE, {})
            reply = qq_reply(
                body.get("message", ""),
                cfg.get("cloudToken", ""),
                cfg.get("cloudModel", ""),
                str(body.get("uid", "general")),
            )
            self._json({"ok": True, "reply": reply})
            return

        if path == "/api/pet-chat":
            # 统一大模型入口：语音/文字/漫游/开应用/提醒不再分类，一次调用同时给出话与动作
            # files 是前端上传后拿到的 id 列表，正文只在本轮注入提示词，不外发文件本体
            cfg = _load_json(QQ_CONFIG_FILE, {})
            atts = ""
            if pet_upload and body.get("files"):
                try:
                    atts = pet_upload.context(body.get("files"))
                except Exception as e:
                    print("[pet] upload context failed: %s" % e, flush=True)
            r = unified_reply(body.get("message", ""), cfg.get("cloudToken", ""),
                              cfg.get("cloudModel", ""), atts)
            self._json({"ok": True, **r, **({"files_used": len(body.get("files") or [])} if atts else {})})
            return

        if path == "/api/pet/autonomy":
            # v2.50：run 手动触发一轮自愈闭环 / wake 唤醒常驻线程 / status 只读
            try:
                import pet_autonomy
                act = str(body.get("action") or "status")
                if act == "run":
                    self._json(pet_autonomy.run_once(bool(body.get("auto", True))))
                elif act == "wake":
                    with open(os.path.join(ROOT, "data", "autonomy.wake"), "w"):
                        pass
                    self._json({"ok": True, "woken": True})
                else:
                    self._json(pet_autonomy.status())
            except Exception as e:
                self._json({"ok": False, "error": repr(e)})
            return

        if path == "/api/pet/upgrade":
            # v2.41 受控本体升级：plan / apply(需确认) / rollback / status
            if not pet_upgrader:
                self._json({"ok": False, "error": "升级模块未加载：" +
                            globals().get("PET_UPGRADER_ERROR", "")})
                return
            act = str(body.get("action") or "status")
            name = str(body.get("pkg") or body.get("name") or "")
            if act == "plan":
                self._json(pet_upgrader.plan(name)); return
            if act == "apply":
                self._json(pet_upgrader.apply(name, bool(body.get("confirm")))); return
            if act == "rollback":
                self._json(pet_upgrader.rollback(str(body.get("backup") or ""))); return
            self._json(pet_upgrader.status()); return

        if path == "/api/pet/github":
            # v2.42 受控 GitHub 升级源：status / check / config / list / fetch(需确认)
            if not pet_github:
                self._json({"ok": False, "error": "GitHub 升级源模块未加载：" +
                            globals().get("PET_GITHUB_ERROR", "")})
                return
            act = str(body.get("action") or "status")
            if act == "check":
                self._json(pet_github.check()); return
            if act == "config":
                self._json(pet_github.save_conf(
                    str(body.get("repo") or ""),
                    body.get("path"), body.get("ref"),
                    bool(body.get("enabled", True)))); return
            if act == "list":
                self._json(pet_github.list_packages()); return
            if act == "fetch":
                self._json(pet_github.fetch(
                    str(body.get("pkg") or body.get("name") or ""),
                    bool(body.get("confirm")))); return
            self._json(pet_github.status()); return

        if path == "/api/pet/code":
            # v2.38 代码工作台：专用人格 + 深度模型 + 结构化抽取 + 本机落地
            if not pet_coder:
                self._json({"ok": False, "error": "代码模块未加载：" +
                            globals().get("PET_CODER_ERROR", "")})
                return
            act = str(body.get("action") or "generate")
            if act == "status":
                self._json(pet_coder.status()); return
            if act == "get":
                r = pet_coder.get(body.get("id", ""))
                self._json({"ok": bool(r), **(r or {})}); return
            if act == "open":
                ok, msg = pet_coder.open_editor(body.get("id", ""))
                self._json({"ok": ok, "path": msg if ok else "",
                            "error": "" if ok else msg}); return
            if act == "recall":
                r = pet_coder.recall(str(body.get("q") or ""))
                self._json({"ok": bool(r), **(r or {})}); return
            if act == "runs":
                self._json({"ok": True, "runs": pet_coder._load_runs()[-20:],
                            "memory": pet_coder.memory_note(),
                            "applied": pet_coder.status().get("applied", 0)}); return
            if act == "run":
                # 应用自己写的代码：静态护栏 + 限时隔离进程，结果如实回传
                fid = str(body.get("id") or "")
                if not fid and body.get("q"):
                    r = pet_coder.recall(str(body.get("q")))
                    fid = (r or {}).get("id", "")
                if not fid:
                    self._json({"ok": False, "error": "先指明要运行哪一版"}); return
                res = pet_coder.run(fid, str(body.get("args") or ""))
                self._json(res); return
            spec = str(body.get("spec") or "").strip()
            if not spec:
                self._json({"ok": False, "error": "先写清楚要它做什么"}); return
            mode = str(body.get("mode") or "generate")
            lang = str(body.get("language") or "auto").lower()
            base = ""
            if body.get("base_id"):
                r = pet_coder.get(body.get("base_id"))
                if r:
                    base = r.get("code", "")
            extra = ""
            if pet_upload and body.get("files"):
                try:
                    extra = pet_upload.context(body.get("files"))
                except Exception as e:
                    print("[coder] upload context failed: %s" % e, flush=True)
            if pet_knowledge:
                try:
                    kb = pet_knowledge.context(spec, limit=3)
                    if kb:
                        extra += "\n【本地知识库相关条目】\n" + kb[:1600]
                except Exception:
                    pass
            prompt = pet_coder.build_prompt(spec, mode, lang, base, extra)
            cfg = _load_json(QQ_CONFIG_FILE, {})
            # 代码任务强制满血档：fast 档会覆盖传入人格且只有 512 token 预算
            model = str(body.get("model") or cfg.get("cloudModel") or
                        BRAIN.get("deep_model") or "")
            t0 = time.time()
            try:
                raw = _CODER_POOL.submit(
                    cloud_llm_reply, prompt, cfg.get("cloudToken", ""), model,
                    uid="coder", persona=pet_coder.CODER_PERSONA, structured=False
                ).result(timeout=CODER_TIMEOUT)
            except Exception as e:
                self._json({"ok": False, "error": "代码通道超时/失败：%s" % e}); return
            if not raw:
                self._json({"ok": False, "error": "云端大脑没回，代码没生成（不编造）"})
                return
            parsed = pet_coder.parse_reply(raw)
            saved = None
            if parsed["code"] and body.get("save", True):
                saved = pet_coder.save(parsed["code"], parsed["language"] or lang,
                                       body.get("name") or "", mode, spec)
            self._json({"ok": True, **parsed, "saved": bool(saved),
                        "record": saved, "mode": mode, "language": lang,
                        "base_used": bool(base), "model": model,
                        "files_used": len(body.get("files") or []),
                        "ms": int((time.time() - t0) * 1000)})
            return

        if path == "/api/pet/upload/op":
            self._json(pet_upload.op(str(body.get("action", "")), str(body.get("id", "")))
                       if pet_upload else {"ok": False, "error": "上传模块未加载"})
            return

        if path == "/api/pet/provider":
            action = str(body.get("action", "") or "save")
            if action == "probe":
                self._json(ext_probe())
                return
            if action == "preset":
                pid = str(body.get("preset", "") or "").strip()
                p = next((x for x in EXT_PRESETS if x["id"] == pid), None)
                if not p:
                    self._json({"ok": False, "error": "未知预设：" + pid})
                    return
                old_ep = EXT["endpoint"]
                EXT.update(preset=p["id"], protocol=p["protocol"],
                           endpoint=p["endpoint"], model=p["model"],
                           min_interval_ms=p["min_interval_ms"], enabled=False)
                EXT_RATE["last"] = 0.0   # 换通道后限流计时重新开始
                if not p["need_key"]:
                    EXT["api_key"] = ""      # 免密钥档不发送任何残留 key
                if old_ep != p["endpoint"]:
                    EXT_STATUS.update(last_probe="", last_error="", online=False)
                EXT_STATUS.update(protocol=p["protocol"], model=p["model"])
                _save_json(EXT_FILE, dict(EXT))
                self._json(ext_public())
                return
            if action == "models":
                self._json(ext_models())
                return
            if action == "enable":
                if not (EXT["endpoint"] and EXT["model"] and
                        (EXT["api_key"] or not ext_needs_key())):
                    self._json({"ok": False,
                                "error": "先填端点、" + ("API key、" if ext_needs_key() else "")
                                         + "模型名再启用", "provider": ext_public()})
                    return
                EXT["enabled"] = True
                _save_json(EXT_FILE, dict(EXT))
                self._json(ext_public())
                return
            if action == "disable":
                EXT["enabled"] = False
                EXT_STATUS["online"] = False
                _save_json(EXT_FILE, dict(EXT))
                self._json(ext_public())
                return
            if action == "test":
                if not ext_usable():
                    self._json({"ok": False, "error": "外部通道未启用或配置不完整"})
                    return
                t0 = time.time()
                try:
                    r, _f, _t, ms = ext_reply(
                        [{"role": "system", "content": "你是简洁的中文助手。"},
                         {"role": "user", "content": "用一句话说明为什么天空是蓝色的"}],
                        200, 0.7)
                    EXT_STATUS.update(online=True, last_error="", last_ms=ms)
                    self._json({"ok": True, "reply": r, "ms": ms,
                                "model": EXT["model"], "protocol": EXT["protocol"]})
                except RuntimeError as e:
                    msg = str(e)
                    EXT_STATUS.update(online=False, last_error=msg,
                                      last_ms=int((time.time() - t0) * 1000))
                    self._json({"ok": False, "error": msg,
                                "ms": int((time.time() - t0) * 1000)})
                return
            # save：只在用户真的输入了新 key 时才覆盖，避免前端掩码把原 key 冲掉
            proto = str(body.get("protocol", "") or "").strip()
            if proto in ("openai", "anthropic"):
                EXT["protocol"] = proto
            if "endpoint" in body:
                ep = str(body.get("endpoint") or "").strip()
                if ep and not (ep.startswith("https://") or ep.startswith("http://")):
                    self._json({"ok": False, "error": "端点必须是一段 http(s) 完整地址"})
                    return
                if ep != EXT["endpoint"]:
                    # 端点变了，旧的探测结果与错误不再适用；预设退回自定义，避免误用限流/模型目录
                    EXT_STATUS.update(last_probe="", last_error="", online=False)
                    p = ext_preset()
                    if not p or ep != p["endpoint"]:
                        EXT["preset"] = "custom"
                        EXT["min_interval_ms"] = 0
                EXT["endpoint"] = ep[:500]
            if body.get("clear_key"):
                EXT["api_key"] = ""
            elif body.get("api_key"):
                EXT["api_key"] = str(body["api_key"])[:500]
            if "model" in body:
                EXT["model"] = str(body.get("model") or "").strip()[:120]
            for flag in ("enabled", "fallback"):
                if flag in body:
                    EXT[flag] = bool(body[flag])
            try:
                if "timeout" in body:
                    EXT["timeout"] = max(5, min(180, int(body["timeout"])))
                if "min_interval_ms" in body:
                    EXT["min_interval_ms"] = max(0, min(120000, int(body["min_interval_ms"])))
            except (TypeError, ValueError):
                pass
            EXT_STATUS.update(protocol=EXT["protocol"], model=EXT["model"])
            _save_json(EXT_FILE, dict(EXT))
            self._json(ext_public())
            return

        if path == "/api/pet/compute":
            if not pet_compute:
                self._json({"ok": False, "error": "算力中心未加载：" +
                            globals().get("PET_COMPUTE_ERROR", "")})
                return
            act = str(body.get("action", "") or "status").strip().lower()
            if act == "apply":
                # 把档位的大脑建议立即写进 BRAIN 并落盘（无需重启）；推理线程数
                # 由各模块启动时读取，切档后等守护自愈或重启即全量生效。
                bp = pet_compute.brain_plan()
                for k, lo, hi in (("daily_limit", 10, 5000), ("cache_ttl", 0, 3600),
                                  ("history", 2, 120), ("max_tokens", 256, 8192),
                                  ("auto_deep", 0, 1)):
                    if k in bp:
                        BRAIN[k] = max(lo, min(hi, int(bp[k])))
                _save_json(BRAIN_FILE, dict(BRAIN))
                _save_json(os.path.join(DATA_DIR, "compute_upgrade.json"),
                           {"v219": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "tier": pet_compute.tier(), "applied": bp, "manual": True})
                self._json({"ok": True, "applied": bp, "brain": dict(BRAIN),
                            "compute": pet_compute.status()})
                return
            self._json(pet_compute.op(act, body.get("value")))
            return

        if path == "/api/pet/agent":
            if not pet_agent:
                self._json({"ok": False, "error": "智能体模块未加载：" +
                            globals().get("PET_AGENT_ERROR", "")})
                return
            act = str(body.get("action", "status") or "status")
            val = body.get("value")
            if val is None and body.get("goal"):
                val = {"goal": str(body["goal"]),
                       "max_steps": int(body.get("max_steps", 6) or 6)}
            # 多步循环可能跑十几秒，放线程池避免占死 HTTP 工作线程
            try:
                self._json(_AGENT_POOL.submit(pet_agent.op, act, val).result(timeout=90))
            except Exception as e:
                self._json({"ok": False, "error": "智能体执行异常：%s" % str(e)[:160]})
            return

        if path == "/api/pet/wake":
            if not pet_wake:
                self._json({"ok": False, "error": "唤醒词模块未加载：" +
                            globals().get("PET_WAKE_ERROR", "")})
                return
            self._json(pet_wake.op(str(body.get("action", "status") or ""),
                                   body.get("value")))
            return

        if path == "/api/pet/brain":
            cfg = _load_json(QQ_CONFIG_FILE, {})
            token = cfg.get("cloudToken", "")
            if str(body.get("action", "") or "") == "test":
                q = str(body.get("message", "") or "用一句话解释一下为什么天空是蓝色的")[:120]
                t0 = time.time()
                r = cloud_llm_reply(q, token, BRAIN["model"], uid="brain-test",
                                    persona="你是一个严谨、简洁的中文助手，直接回答用户的问题。")
                self._json({"ok": bool(r), "reply": r or "", "model": BRAIN_STATUS["model"],
                            "ms": int((time.time() - t0) * 1000),
                            "error": BRAIN_STATUS["last_error"] if not r else ""})
                return
            avail = cloud_llm_models(token)
            m = str(body.get("model", "") or "").strip()
            if m:
                if avail and m not in avail:
                    self._json({"ok": False, "error": "该模型未在白毛酱应用下开放：" + m})
                    return
                BRAIN["model"] = m
            dm = str(body.get("deep_model", "") or "").strip()
            if dm:
                if avail and dm not in avail:
                    self._json({"ok": False, "error": "该满血档模型未开放：" + dm})
                    return
                BRAIN["deep_model"] = dm
            for key, lo, hi, cast in (("max_tokens", 256, 8192, int),
                                      ("history", 2, 120, int),
                                      ("temperature", 0.0, 2.0, float),
                                      ("daily_limit", 10, 5000, int),
                                      ("min_interval_ms", 0, 5000, int),
                                      ("cache_ttl", 0, 3600, int),
                                      ("auto_deep", 0, 1, int)):
                if key in body:
                    try:
                        BRAIN[key] = max(lo, min(hi, cast(body[key])))
                    except (TypeError, ValueError):
                        pass
            _save_json(BRAIN_FILE, dict(BRAIN))
            BRAIN_STATUS["model"] = BRAIN["model"]
            self._json(brain_status())
            return

        if path == "/api/pet/tasks":
            save_pet_tasks(body)
            self._json({"ok": True})
            return

        if path == "/api/pet/signal":
            PET_SIGNAL["speaking"] = bool(body.get("speaking"))
            PET_SIGNAL["emotion"] = str(body.get("emotion", "") or "")
            PET_SIGNAL["hold"] = float(body.get("hold", 2.2) or 2.2)
            PET_SIGNAL["ts"] = int(time.time() * 1000)
            self._json({"ok": True})
            return

        if path == "/api/pet/antivirus":
            # 自动操纵 Defender：update / quick / full / clean，异步执行，状态可查
            if not pet_antivirus:
                self._json({"ok": False, "error": "杀毒模块未加载"})
                return
            a = str(body.get("action") or "status").strip()
            if a in ("status", ""):
                self._json(pet_antivirus.status())
            else:
                self._json(pet_antivirus.run(a, force=bool(body.get("force"))))
            return

        if path == "/api/pet/anti360":
            if not pet_anti360:
                self._json({"ok": False, "error": "反360防御模块未加载"})
                return
            a = str(body.get("action") or body.get("op") or "status").strip()
            if a == "enforce":
                self._json(pet_anti360.enforce())
            elif a == "scan":
                self._json(pet_anti360.scan())
            else:
                self._json(pet_anti360.op(a))
            return

        if path == "/api/pet/privacy":
            if not pet_privacy:
                self._json({"ok": False, "error": "隐私守护模块未加载"})
                return
            self._json(pet_privacy.op(str(body.get("action") or body.get("op") or "status")))
            return

        if path == "/api/pet/battery":
            if not pet_battery:
                self._json({"ok": False, "error": "电池模块未加载"})
                return
            self._json(pet_battery.status(force=True))
            return

        if path == "/api/pet/bargein":
            # 真人在她说话时插话：立刻停播、丢掉排队待播的旧句子，
            # 并把本轮代答保护窗收短，免得旧页面把上一轮回答再念一遍。
            r = pet_voice.stop_speaking() if pet_voice else {"ok": False,
                                                            "error": "语音包未就绪"}
            PET_SPEAK_HOLD["until"] = min(PET_SPEAK_HOLD.get("until", 0),
                                          time.time() + 1.5)
            PET_SIGNAL["speaking"] = False
            PET_VOICE_STATE.update(playing=False, ts=int(time.time() * 1000))
            self._json(r)
            return

        if path == "/api/pet/hear":
            # 耳朵进程（或语音测试注入）提交识别文本：后端立即排队执行，
            # 面板只是显示端，页面没开着也能开应用、也能听到她回答。
            t = str(body.get("text", "") or "").strip()[:200]
            seq = PET_HEAR["seq"]
            if t:
                PET_HEAR["seq"] += 1
                seq = PET_HEAR["seq"]
                PET_HEAR["text"] = t
                PET_HEAR["ts"] = int(time.time() * 1000)
                PET_EAR["last"] = t
                PET_EAR["last_ts"] = PET_HEAR["ts"]
            no_exec = body.get("no_exec") or body.get("display_only")
            if t and not no_exec and _hear_noise(t):
                # 语气词/回声：不占大脑、不播报、不写历史，但必须把 seq 标成
                # 已接管，否则面板用 exec_seq < seq 判断后会再调一次大模型。
                with HEAR_EXEC["lock"]:
                    HEAR_EXEC["seq"] = seq
                PET_HEAR.update(handled=seq, reply="", actions=[], mode="ignored")
                self._json({"ok": True, "seq": seq, "exec": False, "ignored": True})
                return
            if t and not no_exec:
                # 从「语音被识别并提交」这一刻就开启本轮保护窗口：
                # worker 排队/云端理解有 0.6~1s 空档，等它执行再开会漏进普通播报，
                # 造成重影人声。窗口完成后由 _hear_worker 按真实播报时长延长。
                PET_SPEAK_HOLD.update(until=max(PET_SPEAK_HOLD.get("until", 0),
                                                time.time() + 8.0))
                # 开应用类指令从「提交」这一刻就进合并批次，启动链再慢也不会
                # 让 1.8s 窗口先把前一条单独播掉。
                if _open_command(t):
                    _announce_hold(seq, t)
                hear_execute(t, seq)
            self._json({"ok": True, "seq": seq, "exec": bool(t and not no_exec)})
            return

        if path == "/api/pet/asr":
            # 语音输入：面板录到的 16k/16bit/mono PCM（或 WAV）→ 本地离线中文识别
            import base64
            import struct as _struct
            try:
                b64 = str(body.get("pcm") or body.get("wav") or "")
                raw = base64.b64decode(b64)
                if body.get("wav") and raw[:4] == b"RIFF":
                    pos = raw.find(b"data")
                    if pos > 0:
                        sz = _struct.unpack("<I", raw[pos + 4:pos + 8])[0] if len(raw) >= pos + 8 else 0
                        raw = raw[pos + 8:pos + 8 + sz] if sz else raw[pos + 8:]
                self._json(asr_transcribe(raw))
            except Exception as ex:
                self._json({"ok": False, "error": "音频解码失败：" + str(ex)[:120]})
            return

        if path == "/api/pet/speak":
            # 用本地中文语音包真正出声；播报期间把 speaking 信号写给人物窗口与耳朵
            # 不在接口层硬切句子：长告警/文件名播报交给前端按句读安全收尾，
            # 以前 [:120] 会把后半句静默丢掉，听起来就是「没读完、结束太早」。
            text = str(body.get("text", "") or "")[:400]
            kind = str(body.get("kind", "") or "chat")
            if not pet_voice or not text.strip():
                self._json({"ok": False, "error": "语音包未就绪"})
                return
            # 后端已代答播报过的这一句，旧面板页面再来一次就静默吞掉，
            # 免得多个页面各自念一遍、叠出重影人声。
            # 按「轮次」保护而非按文本相等：旧页面会把同一句 humanize 成另一种说法
            # （口语化改写、截半句）再请求播报，文本比对拦不住，于是叠出重影人声。
            # 本轮代答刚由后端开口，窗口内所有普通说话请求一律让位；
            # 提醒/计时类（alert）与显式 force 不受影响。
            # 窗口本身就是「本轮代答进行中」的标志（从 /api/pet/hear 提交时开启），
            # 不再依赖 text 非空；提醒/计时类（alert）与显式 force 不受影响。
            if (kind != "alert" and not body.get("force")
                    and time.time() < PET_SPEAK_HOLD.get("until", 0)):
                self._json({"ok": True, "ms": 1200, "dup": True, "silent": True,
                            "text": text})
                return

            res = pet_voice.speak(text, kind, _pet_speak_signal)
            # 只读诊断：本轮代答保护窗口剩余时间，便于排查重复播报/重影人声
            res["hold_left"] = round(PET_SPEAK_HOLD.get("until", 0) - time.time(), 2)
            self._json(res)

        if path == "/api/pet/voice":
            # 切换声线预设 / 直接指定 Kokoro 说话人（不传则只查询当前状态）
            st = str(body.get("style", "") or "").strip()
            sid = body.get("sid", None)
            if sid is not None and str(sid).strip() != "":
                self._json(pet_voice.set_sid(sid) if pet_voice else
                           {"ok": False, "error": "语音包未就绪"})
            elif st:
                self._json(pet_voice.set_style(st) if pet_voice else
                           {"ok": False, "error": "语音包未就绪"})
            else:
                self._json(pet_voice.info() if pet_voice else
                           {"ok": False, "error": "语音包未就绪"})
            return

        if path == "/api/pet/ear":
            # 面板开关「一直在听」；耳朵进程上报心跳与"在听"状态
            if "sensitivity" in body:
                # v2.39 语音灵敏度：normal / high / ultra，下发给常驻耳朵热切 VAD
                s = str(body.get("sensitivity") or "").strip().lower()
                if s in ("normal", "high", "ultra"):
                    PET_EAR["sensitivity"] = s
            if body.get("sens"):
                # 耳朵进程回报当前生效档，供面板与验收核对（没在说谎的凭据）
                PET_EAR["sens"] = str(body.get("sens"))
            if body.get("voice_target") in ("chat", "coder"):
                PET_EAR["voice_target"] = body.get("voice_target")
            if "on" in body:
                # 面板加载时的状态回传（source=sync）不允许反向关掉麦克风：
                # localStorage 里残留一次「关」，每次开面板都会静默停听，
                # 语音唤起应用随之失效——这正是「说了没反应」的隐蔽病根。
                # 只有用户主动点开关（source=click）才允许关闭。
                if body.get("source") != "sync" or bool(body.get("on")):
                    PET_EAR["on"] = bool(body.get("on"))
            if "state" in body:
                PET_EAR["state"] = str(body.get("state", "") or "")
            if body.get("beat"):
                PET_EAR["beat"] = int(time.time() * 1000)
            if "mic" in body:
                # 耳朵上报的麦克风输入健康度（0占比/削波/唯一值/RMS/bad）
                PET_EAR["mic"] = body.get("mic") or {}
            if "backend" in body:
                # 采集后端：wasapi（直连端点，真声） / winmm（MME 兜底，可能被状态包污染）
                PET_EAR["backend"] = str(body.get("backend") or "")
            if "device" in body:
                PET_EAR["device"] = str(body.get("device") or "")
            if "aec" in body:
                PET_EAR["aec"] = bool(body.get("aec"))
            if "aec_blocks" in body:
                PET_EAR["aec_blocks"] = int(body.get("aec_blocks") or 0)
            if "voiceprint" in body:
                PET_EAR["voiceprint"] = body.get("voiceprint") or {}
            if "locate" in body:
                # 耳机定位装置借耳朵采一段回波（耳朵 GET 本端点读标志）
                PET_EAR["locate"] = 1 if body.get("locate") else 0
            self._json({"ok": True, **PET_EAR})
            return

        if path == "/api/pet/voiceprint":
            op = str(body.get("op") or "")
            if op == "announce":
                if pet_voice:
                    try:
                        pet_voice.speak("主人声纹已录入，之后我只听你的。",
                                        "chat", _pet_speak_signal)
                    except Exception:
                        pass
                self._json({"ok": True, "announced": True})
            elif pet_voiceprint:
                self._json(pet_voiceprint.op(op, body.get("value")))
            else:
                self._json({"ok": False, "error": globals().get("PET_VOICEPRINT_ERROR", "")})
            return

        if path == "/api/pet/plugins":
            act = str(body.get("op") or "status")
            if act == "status" or not pet_plugins:
                self._json(pet_plugins.status() if pet_plugins else
                           {"ok": False, "error": globals().get("PET_PLUGINS_ERROR", "")})
            else:
                self._json(pet_plugins.handle(str(body.get("plugin") or ""),
                                              act, body.get("args") or {}))
            return

        if path == "/api/pet/finder":
            act = str(body.get("op") or "status")
            self._json(pet_finder.handle(act, body.get("args") or body) if pet_finder else
                       {"ok": False, "error": globals().get("PET_FINDER_ERROR", "")})
            return

        if path == "/api/pet/poke":
            # 戳身体：立即回包，合成与播放在后端线程做，绝不阻塞桌宠消息循环
            line = random.choice(POKE_LINES)
            if pet_voice:
                threading.Thread(
                    target=lambda: pet_voice.speak(line, "poke", _pet_speak_signal),
                    daemon=True).start()
            self._json({"ok": True, "text": line})
            return

        if path == "/api/pet/guard/scan":
            # 手动体检：同步跑一轮（约 1 秒），返回完整结果
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.scan())
            return

        if path == "/api/pet/guard/announce":
            # 主动把当前告警（含落盘文件名）念一遍，方便直接验收「读不读得出来」
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            r = pet_guard.scan(save=False)
            fs = [f for f in r.get("findings", [])
                  if f.get("level") in ("warn", "alert")]
            if body.get("file"):
                fs = [f for f in fs if f.get("tag") == "file"] or fs
            if not fs:
                self._json({"ok": True, "text": "", "note": "当前没有需要播报的告警"})
                return
            txt = pet_guard._announce_text(fs[0])
            _guard_announce(txt)
            self._json({"ok": True, "text": txt,
                        "spoken": pet_voice.clean(txt) if pet_voice else ""})
            return

        if path == "/api/pet/guard/toggle":
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.toggle(bool(body.get("on", True))))
            return

        if path == "/api/pet/guard/accept":
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.accept_baseline())
            return

        if path == "/api/pet/guard/ack":
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.ack_alert(str(body.get("fp", ""))))
            return

        if path == "/api/pet/guard/defender":
            # 一键调用系统自带 Windows Defender 快速扫描（异步，状态在 /api/pet/guard 查）
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.defender_quick_scan())
            return

        if path == "/api/pet/guard/antivirus":
            # 唤起本机第三方杀软（第三方接管时，真正的查杀由它完成）
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.launch_antivirus_scan())
            return

        if path == "/api/pet/guard/action":
            # 防病毒统一前台：状态 / 一键查杀 / 指定文件预检
            if not pet_guard:
                self._json({"ok": False, "error": "守卫模块未加载"})
                return
            self._json(pet_guard.av_action(str(body.get("action", "status")),
                                           str(body.get("target", ""))))
            return

        if path == "/api/pet/goto":
            PET_GOTO.update({"x": int(body.get("x", 0) or 0),
                             "y": int(body.get("y", 0) or 0),
                             "ts": int(time.time() * 1000)})
            self._json({"ok": True, **PET_GOTO})
            return

        if path == "/api/pet/scale":
            # scale 直接给定值；delta 为滚轮格数（+1 放大 / -1 缩小，一格 0.08）
            cur = PET_SCALE["scale"]
            if "scale" in body:
                try:
                    val = float(body.get("scale"))
                except Exception:
                    val = cur
            else:
                try:
                    val = cur + 0.08 * max(-3, min(3, int(body.get("delta", 0))))
                except Exception:
                    val = cur
            val = round(max(SCALE_MIN, min(SCALE_MAX, val)), 3)
            PET_SCALE.update({"scale": val, "ts": int(time.time() * 1000)})
            try:
                with open(PET_SCALE_FILE, "w", encoding="utf-8") as _f:
                    json.dump({"scale": val}, _f)
            except Exception:
                pass
            self._json({"ok": True, **PET_SCALE})
            return

        if path == "/api/pet/mouse":
            PET_MOUSE["on"] = bool(body.get("on", False))
            try:
                with open(PET_MOUSE_FILE, "w", encoding="utf-8") as _f:
                    json.dump({"on": PET_MOUSE["on"]}, _f)
            except Exception:
                pass
            self._json({"ok": True, **PET_MOUSE})
            return

        if path == "/api/pet/launch":
            # 真正启动应用放在后端线程做：桌宠窗口消息回调里直接 ShellExecute 会让进程退出
            p = str(body.get("path", "") or "")
            key = str(body.get("id", "") or body.get("name", "") or "")
            apps = pet_desktop.list_apps() if pet_desktop else []
            hit = next((a for a in apps if a["id"] == key.lower()
                        or a["name"] == key or a["path"] == p), None)
            if not hit:
                self._json({"ok": False, "error": "不是桌面上的应用",
                            "got": p, "n": len(apps)})
                return
            self._json({"ok": bool(pet_desktop.launch(hit["path"])), "name": hit["name"]})
            return

        if path == "/api/pet/roam":
            PET_ROAM["on"] = bool(body.get("on", True))
            self._json({"ok": True, "on": PET_ROAM["on"]})
            return

        if path == "/api/pet/tap":
            # 面板选了某个桌面 APP → 人物窗口走过去点它 → 应用启动
            key = str(body.get("id", "") or body.get("name", "") or "").strip()
            apps = pet_desktop.list_apps() if pet_desktop else []
            hit = next((a for a in apps if a["id"] == key.lower() or a["name"] == key), None)
            if not hit:
                self._json({"ok": False, "error": "没找到这个桌面应用"})
                return
            PET_TAP.update({"ts": int(time.time() * 1000), "id": hit["id"], "name": hit["name"],
                            "path": hit["path"], "x": hit["x"], "y": hit["y"]})
            self._json({"ok": True, "name": hit["name"]})
            return

        if path == "/api/pet/look":
            # 试穿：id 为空则恢复按日期自动轮换
            oid = str(body.get("id", "") or "").strip()
            if oid:
                _save_json(PET_OUTFIT_FILE, {"id": oid, "date": datetime.date.today().isoformat()})
            else:
                try:
                    os.remove(PET_OUTFIT_FILE)
                except OSError:
                    pass
            self._json({"ok": True, "id": oid})
            return

        if path == "/api/selfheal":
            # 自愈：重建数据目录、修复损坏文件
            healed = []
            for f in (SKILLS_FILE, MEMORY_FILE, LOG_FILE, STATS_FILE):
                if os.path.exists(f):
                    try:
                        _load_json(f, {})
                    except Exception:
                        pass
            if not os.path.isdir(DATA_DIR):
                _ensure_data(); healed.append("重建数据目录")
            # 确保各文件结构合法
            if not isinstance(_load_json(SKILLS_FILE, None), list):
                save_skills([]); healed.append("修复技能库")
            if not isinstance(_load_json(MEMORY_FILE, None), dict):
                save_memory({}); healed.append("修复记忆库")
            if not isinstance(_load_json(LOG_FILE, None), list):
                _save_json(LOG_FILE, []); healed.append("修复日志")
            if not healed:
                healed.append("一切正常，无需修复")
            stats = load_stats(); stats["self_heals"] = stats.get("self_heals", 0) + 1; save_stats(stats)
            upgrade_log("自愈检查：" + "、".join(healed))
            self._json({"ok": True, "healed": healed})
            return

        self._json({"ok": False, "error": "not found"}, 404)


if __name__ == "__main__":
    # 单例锁：Windows 的 SO_REUSEADDR 允许多个进程同时绑定 8765，请求会被随机
    # 分到不同进程，各自内存里的代答窗口/缓存/应用索引互相看不见 —— 这正是
    # 「改几次没变化」「有时灵有时不灵」的根源。用独立 UDP 端口做进程级互斥，
    # 守护重复拉起时新进程会立即退出，不会堆积。
    _singleton = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        _singleton.bind(("127.0.0.1", 8766))
    except OSError:
        print("已有白毛酱后端实例在运行，本次启动退出", flush=True)
        sys.exit(0)
    os.chdir(ROOT)
    # v2.40：拉起唯一的「代码运行器」，让白毛能稳定应用自己写过的代码
    try:
        if pet_coder:
            _ok, _rpid = pet_coder.start_runner()
            print("[pet] 代码运行器：%s pid=%s" % ("已拉起" if _ok else "已有实例", _rpid),
                  flush=True)
    except Exception as _e:
        print("[pet] 代码运行器启动失败：%s" % str(_e)[:120], flush=True)
    _cloud_warm()
    # 应用索引冷启动预热：第一次语音说「打开X」不必等 PowerShell 扫开始菜单；
    # 索引就绪后顺手跑一次固化回归自检，任何改动退化在 /api/pet/voice 立刻可见。
    threading.Thread(target=lambda: (_installed_apps(), _start_apps(), _selfcheck_work()),
                     daemon=True).start()
    if pet_voice:
        # 语音包冷启动预热：模型加载 + 首次推理提前做掉，开机第一句不出电音、不拖拍
        pet_voice.warmup()
    if pet_guard:
        pet_guard.start_loop(_guard_announce)
        print("电脑守卫已启动：每 60 秒巡检，发现新告警由白毛酱语音提醒", flush=True)
    if pet_battery:
        pet_battery.start_loop()
        print("电池监测已启动：每 60 秒采样，97% 停充原因可查 /api/pet/battery", flush=True)
    if pet_antivirus:
        pet_antivirus.set_on_done(_antivirus_announce)
        print("自动查杀已就绪：Defender 官方接口，/api/pet/antivirus", flush=True)
    if pet_anti360:
        pet_anti360.set_on_alert(_antivirus_announce)
        pet_anti360.start_loop(60)
        print("反360防御已启动：每 60 秒巡检，用户级冒头即拦，管理员项列清单 /api/pet/anti360", flush=True)
    if pet_privacy:
        pet_privacy.set_on_alert(_antivirus_announce)
        if not pet_privacy.status().get("baseline"):
            pet_privacy.op("baseline")
        pet_privacy.start_loop(60)
        print("隐私护栏已启动：只读盘点本机软件、异动由白毛酱语音提醒 /api/pet/privacy", flush=True)
    # v2.50：把「受限自愈引擎」内建进本体常驻线程 —— 开机即自己观测、
    # 自己诊断、自己从已签名升级包应用并复验回滚，不需要外部脚本或人工触发。
    try:
        import pet_autonomy
        _auto = pet_autonomy.start_thread()
        print("[pet] 自愈引擎内建：%s（受限闭环 /api/pet/autonomy）" %
              ("常驻线程已启动" if _auto else "已有实例"), flush=True)
    except Exception as _e:
        print("[pet] 自愈引擎启动失败：%s" % str(_e)[:140], flush=True)
    print(f"白毛酱服务已启动：http://127.0.0.1:{PORT}", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("已停止")
