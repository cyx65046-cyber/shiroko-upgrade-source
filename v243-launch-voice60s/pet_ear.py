# -*- coding: utf-8 -*-
"""白毛酱的「耳朵」：本地离线中文语音识别，随时听、说完就把话递给桌宠。

链路：winmm 采集麦克风(16k/16bit/mono) → Silero VAD 切句 → Paraformer 中文识别
      → POST /api/pet/hear → 面板轮询 → /api/pet-chat 云端大脑 → 语音回答。

全部离线，不依赖 Google / Bing 在线语音服务（国内被墙，浏览器自带识别会失败）。
单独常驻进程，避免阻塞 Win32 人物窗口的消息循环；用本地 UDP 端口做单例。
"""
import ctypes
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import traceback
import urllib.request

import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, ".pydeps"))
sys.path.insert(0, BASE)
import pet_aec
import pet_voiceprint
try:
    import pet_wake          # v2.20 本地离线唤醒词（默认关闭，不改动随时听体验）
except Exception:
    pet_wake = None
DATA = os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)

API = "http://127.0.0.1:8765"
RATE, CHANNELS, BITS = 16000, 1, 16
BLOCK_BYTES = 3200                     # 0.1s：16k * 2 * 0.1
VAD_WINDOW = 512                       # silero 窗口 = 32ms
# v2.39 语音灵敏度档：由面板 /api/pet/ear 的 sensitivity 动态下发，
# 运行中只重建 VAD（不动 ASR、不重启进程），耳朵不中断。
# (语音判定阈值, 断句静音, 最短语音, 最长一句)
SENS_PRESETS = {
    # (语音阈值, 断句静音s, 起音s, 单段最长s)
    # v2.43：单段最长从 10~12s 拉到 60s。原来是「说长一点就被 VAD 强制
    # 截断」，用户一句话没说完就被切去识别；60s 足够说完一整段需求，
    # 仍保留上限防止一直不静音导致缓冲区无限涨。
    "normal": (0.50, 0.32, 0.15, 60.0),
    "high":   (0.35, 0.22, 0.10, 60.0),
    "ultra":  (0.26, 0.16, 0.08, 60.0),
}
DEFAULT_SENS = "high"
MODEL_DIR = os.path.join(BASE, ".asr", "sherpa-onnx-paraformer-zh-small-2024-03-09")
VAD_MODEL = os.path.join(BASE, ".asr", "silero_vad.onnx")
EAR_LOG = os.path.join(DATA, "pet_ear.log")
ERR_LOG = os.path.join(DATA, "pet_ear_error.log")
LOCK_PORT = 8767
VOICE_STATE_PORT = 8768          # 后端播放态 UDP 广播（<10ms 同步，取代 0.35s 轮询门控）
ECHO_TAIL = 0.45                # 播报结束后仍按自声过滤的尾音/混响窗口
BARGE_MIN_SEC = 0.60            # 打断所需最短有效语音（0.35 太灵，回声/键盘声就能过）
BARGE_MIN_CHARS = 4             # 有效插话至少 4 字，挡住「没有/嗯/对/好了/然后」
BARGE_MIN_RMS = 0.006           # 有效人声能量下限，滤掉远处风吹草动

# 实测（v2.25）：外放尾音、回声、环境声会被 ASR 幻觉成「没有 / 没没有 /
# 然后 / 好了 / 对」，旧逻辑把它们当真人插话，先停播再交给大脑，正在执行的
# 指令回执被掐掉、回答变成「好，那就停手，不开了」，看起来就是「指令被取消」。
_BARGE_NOISE = re.compile(
    r"^(?:没(?:有)*|嗯+|啊+|哦+|额+|呃+|诶+|欸+|唔+|哈+|嘿+|唉+|咦+|"
    r"对|好(?:了|吧|的|呀)?|然后|是(?:的|吧|啊)?|不(?:用|要|是|对)?|可以|行|"
    r"算了|什么|咋|这个|那个|吧|嘛|呐|呀|啦|呗)+[，,。.！!？?\s]*$")
# 普通「听到」通道（非打断）以前只要过声纹就投递，没有 _barge_ok 那道内容门槛。
# 实测外放尾音被 ASR 幻觉成「没有 / 嗯嗯嗯 / 对对嗯」，后端结合上一句
# 「一起给你开了」的上下文就答「没开起来啊，那我重新给你开一遍」或
# 「嗯，那就不开了」——重复批量启动、指令被取消，就是从这儿漏进去的。
_CHATTER_MIN_RMS = 0.004
_CHATTER_TONE = set("嗯啊哦额呃诶欸唔哈嘿唉咦对好了吧的呀是不没用要可以行算什么咋个这就那呐啦呗嘛")
_CHATTER_EN = re.compile(r"^(?:baby|ok|okay|yes|no|yeah|yep|hmm|uh|oh|wow)+[，,。.！!？?\s]*$", re.I)


def _chatter_noise(text, samples):
    """闲聊通道的语气词/ASR 幻觉过滤；只挡无内容的短语，不误伤短指令。"""
    t = str(text or "").strip()
    if not t or _BARGE_NOISE.match(t) or _CHATTER_EN.match(t):
        return True
    cs = [c for c in t if c.strip() and c not in "，,。.！!？?"]
    # 几乎全由语气词字组成（「嗯嗯嗯」「这个不的的就的没的」）。
    # 不能用 set 字数判重：那会把「微信」「谢谢」这类合法短句一起误伤。
    if cs and len(cs) <= 12 and sum(1 for c in cs if c in _CHATTER_TONE) / len(cs) >= 0.8:
        return True
    try:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if len(x) and float((x * x).mean() ** .5) < _CHATTER_MIN_RMS:
            return True
    except Exception:
        pass
    return False


# 提前切句不能把叙述/疑问句里的「打开 X」当成指令（「为什么我说完打开病」）
_PRE_BLOCK = re.compile(
    r"为什么|怎么|是不是|有没有|你说|我觉得|可能是|应该|刚才|然后|因为|"
    r"所以|我记得|问一下|想问|我以为|会不会|能不能|多少|哪里|谁")

try:
    import pet_pron_index
except Exception:
    pet_pron_index = None
ECHO_TH = getattr(pet_pron_index, "ECHO_THRESHOLD", 0.66) if pet_pron_index else 0.66

# 采集后端：winmm/MME 在部分声卡 + 音效包组合下会把「周期性状态包」当成交付数据
# （实测 50%+ 的 0、固定 32767/13344/6716 尖峰、每 24 样本一个递增计数器），
# VAD 切不出句子、ASR 一个字也认不出，表现就是「怎么说都没反应」。
# WASAPI（PortAudio）直连端点能拿到真实人声，且蓝牙耳机麦克风原生 16k/mono。
try:
    import sounddevice as _sd
except Exception:
    _sd = None

# 指令句的重复提交窗口放宽：用户第一遍没看到桌面动静，往往会立刻再喊一次
_CMD_HINT = re.compile(
    r"打开|开启|启动|运行|开一下|开个|点开|切到|切换到|杀毒|查杀|电池|电量")

_MIC_PREFER = ("耳机", "headset", "headphones", "usb", "bluetooth", "bilipods", "hands-free")
_MIC_AVOID = ("senary audio", "麦克风阵列", "声音映射器", "sound mapper", "主声音捕获")


def _wasapi_candidates():
    """列出 WASAPI/WDM-KS 输入设备，按「外接耳机优先、避开板载阵列、原生 16k 优先」排序。"""
    if not _sd:
        return []
    try:
        apis = _sd.query_hostapis()
    except Exception:
        return []
    # 蓝牙耳机在 A2DP/HFP 间切换时，端点会从 WASAPI 共享层消失、只留在
    # WDM-KS 里（或反过来），所以两类都要列，打开失败再轮换，不能只挑一类。
    ids = [i for i, a in enumerate(apis)
           if "WASAPI" in str(a.get("name", "")).upper()
           or "WDM-KS" in str(a.get("name", "")).upper()]
    out = []
    try:
        devices = _sd.query_devices()
    except Exception:
        return []
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) < 1 or d.get("hostapi") not in ids:
            continue
        name = str(d.get("name", ""))
        low = name.lower()
        sr = float(d.get("default_samplerate") or 0)
        score = 0
        if any(k in low for k in _MIC_PREFER):
            score += 10
        if any(k in low for k in _MIC_AVOID):
            score -= 10
        if abs(sr - RATE) < 1:
            score += 4          # 原生 16k，免重采样
        out.append((score, i, name, sr))
    out.sort(key=lambda x: -x[0])
    return [(i, name, sr) for _, i, name, sr in out]


def _resample_pcm(data, src, dst):
    """WDM-KS/WASAPI 端点原生 48k 时线性降到 16k；语音带宽够用，不引外部库。"""
    if src == dst:
        return data
    n = len(data) // 2
    if n < 2:
        return b""
    v = struct.unpack("<%dh" % n, data[:n * 2])
    step = float(src) / dst
    count = int((n - 1) / step)
    out = []
    for i in range(count):
        pos = i * step
        j = int(pos)
        f = pos - j
        a, b = v[j], v[j + 1]
        out.append(int(a + (b - a) * f))
    return struct.pack("<%dh" % len(out), *out) if out else b""

MM_WIM_DATA = 0x3C0
CALLBACK_FUNCTION = 0x00030000
WAVE_MAPPER = 0xFFFFFFFF
WHDR_PREPARED = 0x00000002

winmm = ctypes.WinDLL("winmm.dll", use_last_error=True)


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_ulong), ("nAvgBytesPerSec", ctypes.c_ulong),
                ("nBlockAlign", ctypes.c_ushort), ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_char_p), ("dwBufferLength", ctypes.c_ulong),
                ("dwBytesRecorded", ctypes.c_ulong), ("dwUser", ctypes.c_void_p),
                ("dwFlags", ctypes.c_ulong), ("dwLoops", ctypes.c_ulong),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


WAVEINPROC = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint,
                                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

winmm.waveInOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint,
                            ctypes.POINTER(WAVEFORMATEX), ctypes.c_void_p,
                            ctypes.c_void_p, ctypes.c_ulong]
winmm.waveInPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
winmm.waveInAddBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
winmm.waveInStart.argtypes = [ctypes.c_void_p]
winmm.waveInStop.argtypes = [ctypes.c_void_p]
winmm.waveInReset.argtypes = [ctypes.c_void_p]
winmm.waveInUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
winmm.waveInClose.argtypes = [ctypes.c_void_p]


def log(msg):
    try:
        with open(EAR_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        if os.path.getsize(EAR_LOG) > 200000:
            with open(EAR_LOG, "r", encoding="utf-8") as f:
                lines = f.readlines()[-300:]
            with open(EAR_LOG, "w", encoding="utf-8") as f:
                f.writelines(lines)
    except Exception:
        pass


def err(msg):
    log("ERR " + msg)
    try:
        with open(ERR_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def get(path, timeout=1.0):
    try:
        with urllib.request.urlopen(API + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def post(path, obj, timeout=2.0):
    try:
        req = urllib.request.Request(API + path,
                                     data=json.dumps(obj).encode("utf-8"),
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


class Ear:
    def __init__(self):
        self.hwi = None
        self.hdrs = []
        self.chunks = []
        self.lock = threading.Lock()
        self.running = True
        self.cb = WAVEINPROC(self.on_data)
        self.vad = None
        self.rec = None
        self.sens = DEFAULT_SENS        # v2.39 灵敏度档，运行中可由面板热切换
        self._vad_threads = 1
        self.voice_target = "chat"      # v2.39 代码工作台语音：听到的话交给面板，不再被聊天大脑接管
        self.speaking = False          # HTTP 兜底用的旧门控（UDP 可用时不再关麦）
        self.speaking_until = 0.0
        self.playing = False           # 精确播放态（UDP 广播）
        self.play_text = ""            # 当前播报的真实读音串，做自声语义过滤
        self.play_ts = 0.0
        self.play_off_ts = 0.0
        self.udp_seen = False
        self.ear_on = True
        self.last_state = ""
        self.last_text = ""
        self.last_text_ts = 0.0
        self.last_beat = 0.0
        self.last_status = 0.0
        self.tail = []                    # 不足一个 VAD 窗口的采样
        # 指令提前切句：Silero VAD 要等 0.32s 静音或 12s 上限才吐一段，
        # 连喊「打开微信打开微信打开微信」实测要 14s 才交付，体感就是不听使唤。
        self.pre_buf = []                 # 当前说话中的最近 3 秒样本
        self.pre_ts = 0.0                 # 上次预识别时刻
        self.pre_cooldown = 0.0           # 提前交付后的冷静期
        # 麦克风输入健康诊断：某些声卡/音效包（实测 Senary Audio + VocaEffectPack）
        # 会让 winmm 交付「周期性状态包」而不是人声——大量 0、固定尖峰、
        # 周期性满幅值。VAD 切不出句子、ASR 一个字也认不出，用户看到的
        # 就是「怎么说都没反应」。这里量化识别出来并自动重开采集。
        self.mic_chunks = []
        self.mic = {"bad": False, "zero": 0.0, "clip": 0.0,
                    "uniq": 0, "rms": 0.0, "ts": 0.0}
        self.mic_last_log = 0.0
        self.mic_last_reopen = 0.0
        self.mic_reopen_flag = False     # 重开必须交给主循环，不能在采集回调里做
        self.mic_reopening = False       # 重开期间回调不再回填缓冲，否则 waveInClose 会死锁
        self.mic_backend = ""            # "wasapi" | "winmm"
        self.mic_name = ""               # 当前真实采集设备名
        self.stream = None               # sounddevice.RawInputStream
        self.wasapi_cands = []
        self.wasapi_idx = 0
        self.wasapi_sr = RATE
        self.aec = None                    # 当前播报的外放参考抵消器
        self.aec_tail_until = 0.0
        self.aec_blocks = 0                # 已抵消块数（诊断上报）
        self.vp = pet_voiceprint
        self.locate_on = False             # 耳机定位装置借耳朵采一段回波
        self.locate_buf = []

    # ---------- 采集回调 ----------
    def on_data(self, hwi, msg, inst, p1, p2):
        if msg != MM_WIM_DATA or not p1:
            return
        try:
            hdr = ctypes.cast(p1, ctypes.POINTER(WAVEHDR)).contents
            n = hdr.dwBytesRecorded
            if n:
                data = ctypes.string_at(hdr.lpData, n)
                with self.lock:
                    self.chunks.append(data)
                    if self.locate_on:
                        self.locate_buf.append(data)
                self._mic_quality(data)
            if self.running and not self.mic_reopening:
                winmm.waveInAddBuffer(ctypes.c_void_p(hwi), ctypes.byref(hdr),
                                      ctypes.sizeof(WAVEHDR))
        except Exception as e:
            err("callback: %r" % (e,))

    # ---------- 采集：WASAPI 优先，MME 兜底 ----------
    def open_mic(self):
        if _sd:
            try:
                self._open_wasapi()
                return
            except Exception as e:
                err("WASAPI 采集不可用，回退 winmm：%r" % (e,))
                self._close_wasapi()
        self._open_winmm()

    def _wasapi_config(self):
        """可选 data/mic_device.json：{"device": 15} 或 {"name_keyword": "bilipods"}。"""
        try:
            with open(os.path.join(DATA, "mic_device.json"), encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def _open_wasapi(self):
        cands = _wasapi_candidates()
        if not cands:
            raise RuntimeError("没有 WASAPI/WDM-KS 输入设备")
        cfg = self._wasapi_config()
        forced, kw = cfg.get("device"), str(cfg.get("name_keyword") or "").lower()
        if forced not in (None, ""):
            hit = [c for c in cands if c[0] == int(forced)]
            if hit:
                cands = hit + [c for c in cands if c not in hit]
        elif kw:
            hit = [c for c in cands if kw in c[1].lower()]
            if hit:
                cands = hit + [c for c in cands if c not in hit]
        self.wasapi_cands = cands
        self.wasapi_idx = 0
        fails = []
        for i in range(len(cands)):
            self.wasapi_idx = i
            try:
                self._start_wasapi()
                return
            except Exception as e:
                fails.append("%s: %s" % (cands[i][1][:26], str(e)[:90]))
                self._close_wasapi()
        raise RuntimeError("；".join(fails))

    def _start_wasapi(self):
        idx, name, sr = self.wasapi_cands[self.wasapi_idx]
        self.stream = _sd.RawInputStream(
            device=idx, samplerate=sr, channels=CHANNELS, dtype="int16",
            blocksize=BLOCK_BYTES // 2, callback=self._on_wasapi)
        self.stream.start()
        self.wasapi_sr = sr
        self.mic_backend, self.mic_name = "wasapi", name
        log("WASAPI 麦克风已打开 [%s] 原生 %.0fHz%s，绕过 MME 状态包" %
            (name, sr, " → 降到 16k" if abs(sr - RATE) > 1 else ""))

    def _on_wasapi(self, indata, frames, time_info, status):
        try:
            data = bytes(indata)
            if getattr(self, "wasapi_sr", RATE) != RATE:
                data = _resample_pcm(data, self.wasapi_sr, RATE)
            # 外放自声抵消：TTS 波形已知，先按参考流把扬声器声从麦克风里扣掉，
            # 再喂给 VAD/ASR/声纹。全程不关麦，主人在大音量下也能插话。
            a = self.aec
            if a is not None and a.ready:
                x = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
                y = a.cancel(x)
                data = np.clip(y, -1, 1).astype(np.int16).tobytes()
                self.aec_blocks += 1
            # 回填必须在 AEC 分支之外：没播报时也要把采集数据交给 VAD/定位缓存
            with self.lock:
                self.chunks.append(data)
                if self.locate_on:
                    self.locate_buf.append(data)
            # v2.20：流式唤醒词检测（sherpa-onnx KWS，5MB int8，默认关闭）。
            # 抵消后的数据才喂，避免 TTS 自己把唤醒词喊出来。
            if pet_wake and pet_wake.status().get("enabled"):
                try:
                    wx = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
                    hit = pet_wake.feed(wx)
                    if hit:
                        log("唤醒词命中 → [%s]，开放聆听窗口" % hit)
                except Exception as we:
                    err("wake feed: %r" % (we,))
            self._mic_quality(data)
        except Exception as e:
            err("wasapi callback: %r" % (e,))

    def _close_wasapi(self):
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = None

    def _open_winmm(self):
        wfx = WAVEFORMATEX()
        wfx.wFormatTag = 1
        wfx.nChannels = CHANNELS
        wfx.nSamplesPerSec = RATE
        wfx.wBitsPerSample = BITS
        wfx.nBlockAlign = CHANNELS * BITS // 8
        wfx.nAvgBytesPerSec = RATE * wfx.nBlockAlign
        wfx.cbSize = 0
        h = ctypes.c_void_p()
        rc = winmm.waveInOpen(ctypes.byref(h), WAVE_MAPPER, ctypes.byref(wfx),
                              ctypes.cast(self.cb, ctypes.c_void_p), None,
                              CALLBACK_FUNCTION)
        if rc != 0:
            raise RuntimeError("waveInOpen 失败 code=%d（检查麦克风是否被占用/禁用）" % rc)
        self.hwi = h
        for _ in range(4):
            buf = ctypes.create_string_buffer(BLOCK_BYTES)
            hdr = WAVEHDR()
            hdr.lpData = ctypes.cast(buf, ctypes.c_char_p)
            hdr.dwBufferLength = BLOCK_BYTES
            hdr.dwFlags = 0
            self.hdrs.append((hdr, buf))
            rc = winmm.waveInPrepareHeader(h, ctypes.byref(self.hdrs[-1][0]),
                                           ctypes.sizeof(WAVEHDR))
            if rc != 0:
                raise RuntimeError("waveInPrepareHeader 失败 code=%d" % rc)
            rc = winmm.waveInAddBuffer(h, ctypes.byref(self.hdrs[-1][0]),
                                       ctypes.sizeof(WAVEHDR))
            if rc != 0:
                raise RuntimeError("waveInAddBuffer 失败 code=%d" % rc)
        rc = winmm.waveInStart(h)
        if rc != 0:
            raise RuntimeError("waveInStart 失败 code=%d" % rc)
        self.mic_backend, self.mic_name = "winmm", "WAVE_MAPPER (MME)"
        log("winmm 麦克风已打开 16k/mono，4 缓冲（兜底路径，输入质量存疑）")

    # ---------- 麦克风健康 ----------
    def _mic_quality(self, data):
        """每秒量化一次采集数据，识别「驱动交付状态包」并请求自动重连。"""
        self.mic_chunks.append(data)
        # 按字节累计而不是按块数：48k 端点降采样后每块不足 0.1s，
        # 按块数会把 1 秒窗口算成 0.33 秒，健康度数值失真。
        if sum(len(c) for c in self.mic_chunks) < BLOCK_BYTES * 10:
            return
        raw = b"".join(self.mic_chunks)
        self.mic_chunks = []
        n = len(raw) // 2 * 2
        vals = struct.unpack("<%dh" % (n // 2), raw[:n])
        if not vals:
            return
        zero = sum(1 for x in vals if x == 0) / len(vals)
        clip = sum(1 for x in vals if abs(x) >= 32000) / len(vals)
        uniq = len(set(vals))
        rms = (sum(x * x for x in vals) / len(vals)) ** 0.5
        # 正常静音 clip=0/rms≈0；正常语音 zero 低、uniq 多。
        # 异常状态包：大量 0 + 反复满幅尖峰 + 唯一值极少 + 底噪却很大。
        bad = zero > 0.35 and clip > 0.01 and uniq < 3000 and rms > 2000
        was = self.mic.get("bad", False)
        self.mic = {"bad": bad, "zero": round(zero, 3), "clip": round(clip, 3),
                    "uniq": uniq, "rms": round(rms, 1), "ts": time.time()}
        now = time.time()
        if bad:
            if now - self.mic_last_log > 30:
                self.mic_last_log = now
                log("麦克风输入异常：0占比=%.1f%% 削波=%.1f%% 唯一值=%d RMS=%.0f，请求重连" %
                    (zero * 100, clip * 100, uniq, rms))
            if now - self.mic_last_reopen > 60:
                self.mic_last_reopen = now
                self.mic_reopen_flag = True
        elif was:
            log("麦克风输入恢复正常：0占比=%.1f%% 削波=%.1f%%" % (zero * 100, clip * 100))

    def reopen_mic(self):
        """输入异常时重开采集并轮换设备；VAD/识别器/播放态/队列保持不动。"""
        self.mic_reopening = True
        try:
            if self.mic_backend == "wasapi":
                self._close_wasapi()
                self.mic_chunks = []
                with self.lock:
                    self.chunks = []
                n = len(self.wasapi_cands)
                ok = False
                for k in range(n):
                    self.wasapi_idx = (self.wasapi_idx + 1) % n
                    try:
                        self._start_wasapi()
                        log("WASAPI 麦克风已切换到 [%s]" % self.mic_name)
                        ok = True
                        break
                    except Exception as e:
                        err("WASAPI 候选不可用：%r" % (e,))
                        self._close_wasapi()
                if not ok:
                    self._open_winmm()
            else:
                self._reopen_winmm()
            self.mic["bad"] = False
            log("麦克风已重连")
        finally:
            self.mic_reopening = False

    def _reopen_winmm(self):
        if self.hwi:
            try:
                winmm.waveInStop(self.hwi)
                winmm.waveInReset(self.hwi)
                for hdr, _ in self.hdrs:
                    winmm.waveInUnprepareHeader(self.hwi, ctypes.byref(hdr),
                                                ctypes.sizeof(WAVEHDR))
                winmm.waveInClose(self.hwi)
            except Exception as e:
                err("close mic: %r" % (e,))
        self.hdrs = []
        self.hwi = None
        self.mic_chunks = []
        with self.lock:
            self.chunks = []
        self._open_winmm()

    # ---------- 识别 ----------
    def _new_vad(self):
        """按当前灵敏度档构造 Silero VAD；热切换只重建这个对象。"""
        import sherpa_onnx
        th, silence, speech, maxdur = SENS_PRESETS.get(self.sens, SENS_PRESETS[DEFAULT_SENS])
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = VAD_MODEL
        cfg.silero_vad.threshold = th
        cfg.silero_vad.min_silence_duration = silence
        cfg.silero_vad.min_speech_duration = speech
        cfg.silero_vad.max_speech_duration = maxdur
        cfg.silero_vad.window_size = VAD_WINDOW
        cfg.sample_rate = RATE
        cfg.num_threads = self._vad_threads
        return sherpa_onnx.VoiceActivityDetector(cfg)

    def apply_sens(self, s):
        """面板下发灵敏度：运行中热切换 VAD，不重启耳朵、不打断采集。"""
        s = str(s or "").strip().lower()
        if s not in SENS_PRESETS or s == self.sens:
            return
        old = self.sens
        self.sens = s
        try:
            vad = self._new_vad()
        except Exception as ex:
            self.sens = old
            err("VAD 灵敏度切换失败：%r" % (ex,))
            return
        self.vad = vad
        self.tail = []
        th, silence, speech, _ = SENS_PRESETS[s]
        log("VAD 灵敏度 → %s（阈值 %.2f / 断句 %.2fs / 起音 %.2fs）" % (s, th, silence, speech))

    def load_models(self):
        import sherpa_onnx
        # v2.19 算力升级：VAD 与 Paraformer 线程数由统一算力中心下发
        try:
            import pet_compute as _compute
            _vad_t = _compute.threads("vad", 1)
            _asr_t = _compute.threads("asr", 2)
        except Exception:
            _vad_t, _asr_t = 1, 2
        self._vad_threads = _vad_t
        self.vad = self._new_vad()
        self.rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=os.path.join(MODEL_DIR, "model.int8.onnx"),
            tokens=os.path.join(MODEL_DIR, "tokens.txt"),
            num_threads=_asr_t, sample_rate=RATE, feature_dim=80)
        log("VAD + Paraformer 中文模型已加载（vad=%s asr=%s 线程，灵敏度 %s）"
            % (_vad_t, _asr_t, self.sens))

    def recognize(self, samples):
        if len(samples) < RATE * 0.25:      # 太短，多半是咳嗽/键盘声；短应用名要留得住
            return ""
        st = self.rec.create_stream()
        st.accept_waveform(RATE, samples)
        self.rec.decode_stream(st)
        t = (st.result.text or "").strip()
        # 去掉模型偶发的语气噪声
        t = t.strip(" ，,。.、？?！!~…")
        return t

    # ---------- 播放态：UDP 实时同步 ----------
    def voice_state_listener(self):
        """后端播放线程一开口/一收声就推一个 JSON 小包过来。

        旧链路靠 0.35s 轮询 /api/pet/signal 猜「她在说话吗」：开口前的空档
        会让她自己的声音被当成指令提交，收声后还要死等 0.9s 才能被听见。
        这里改成播放态精确同步，耳朵全程开着麦，只做语义回声过滤。
        """
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("127.0.0.1", VOICE_STATE_PORT))
        except OSError as e:
            log("播放态 UDP 端口被占用，退回 HTTP 兜底：%r" % (e,))
            return
        s.settimeout(0.3)
        log("播放态监听已就绪 UDP %d" % VOICE_STATE_PORT)
        while self.running:
            try:
                data, _ = s.recvfrom(4096)
                d = json.loads(data.decode("utf-8", "ignore"))
                now = time.time()
                self.udp_seen = True
                if d.get("playing"):
                    self.playing = True
                    self.play_text = str(d.get("text") or "")
                    self.play_ts = now
                    ac = d.get("aec")
                    if ac and ac.get("t0"):
                        self.aec = pet_aec.AEC(ac.get("t0"), ac.get("n", 0))
                        log("外放抵消已装载 ref=%d 样本" %
                            (len(self.aec.ref) if self.aec.ref is not None else 0))
                    log("播放态 → 开口 [%s]" % self.play_text[:28])
                else:
                    self.playing = False
                    self.play_off_ts = now
                    # 收声后尾音窗口内继续抵消混响，窗口过了再卸载
                    if self.aec is not None:
                        self.aec_tail_until = now + ECHO_TAIL
                    # 收声后短窗口内仍拿这句做尾音/混响过滤
                    log("播放态 → 收声")
            except socket.timeout:
                continue
            except Exception as e:
                err("voice_state: %r" % (e,))
        try:
            s.close()
        except Exception:
            pass

    # ---------- 状态同步 ----------
    def sync_status(self):
        """面板开关/心跳；UDP 不可用时才退回旧的 0.35s 轮询门控。"""
        now = time.time()
        if now - self.last_status < 0.35:
            return
        self.last_status = now
        if not self.udp_seen:
            sig = get("/api/pet/signal")
            if sig and sig.get("speaking"):
                self.speaking = True
                self.speaking_until = now + 0.9
                self.playing = True
                self.play_ts = now
            elif self.speaking and now < self.speaking_until:
                pass
            else:
                if self.speaking:
                    self.play_off_ts = now
                self.speaking = False
                self.playing = False
        # 播放态卡死兜底：超过 25s 没收到任何播放/收声更新就当已经说完
        if self.playing and now - self.play_ts > 25.0:
            self.playing = False
            self.play_off_ts = now
            self.aec_tail_until = now + ECHO_TAIL
        # 尾音窗口过了就卸载参考抵消器，回归全量采集
        if self.aec is not None and not self.playing and now > self.aec_tail_until:
            self.aec = None
        e = get("/api/pet/ear")
        if e:
            self.ear_on = bool(e.get("on", True))
            # v2.39：面板灵敏度热切换（只重建 VAD，耳朵进程与采集不中断）
            if e.get("sensitivity"):
                self.apply_sens(e["sensitivity"])
            vt = str(e.get("voice_target") or "chat")
            if vt in ("chat", "coder") and vt != self.voice_target:
                self.voice_target = vt
                log("语音目标 → %s" % vt)
            # 耳机定位装置：借常驻采集链路录一段回波，不另开麦克风
            want = bool(e.get("locate"))
            if want and not self.locate_on:
                self.locate_on = True
                with self.lock:
                    self.locate_buf = []
                log("定位采集开始")
            elif not want and self.locate_on:
                self.locate_on = False
                with self.lock:
                    buf = b"".join(self.locate_buf)
                    self.locate_buf = []
                try:
                    with open(os.path.join(DATA, "_locate.pcm"), "wb") as f:
                        f.write(buf)
                    log("定位采集结束 %d 样本" % (len(buf) // 2))
                except Exception as ex:
                    err("locate pcm: %r" % (ex,))
        if now - self.last_beat > 2.0:
            self.last_beat = now
            # 把输入健康度与真实采集后端/设备一起上报：面板能显示
            # 「麦克风异常」，不再是用户说了半天却一点反馈都没有。
            post("/api/pet/ear", {"beat": 1, "mic": self.mic,
                                  "backend": self.mic_backend, "device": self.mic_name,
                                  "aec": bool(self.aec and self.aec.ready),
                                  "aec_blocks": self.aec_blocks,
                                  "voiceprint": self.vp.status(),
                                  "sens": self.sens,
                                  "wake": pet_wake.status() if pet_wake else None})

    def set_state(self, s):
        if s != self.last_state:
            self.last_state = s
            post("/api/pet/ear", {"state": s})

    def _barge_ok(self, text, samples):
        """只有「够长、有内容、够响、不是语气词」才算真人插话。"""
        t = str(text or "").strip()
        if len(t) < BARGE_MIN_CHARS or _BARGE_NOISE.match(t):
            return False
        if len(set(t)) <= 2 or len(samples) < RATE * BARGE_MIN_SEC:
            return False
        try:
            x = np.asarray(samples, dtype=np.float32).reshape(-1)
            if len(x) and float((x * x).mean() ** .5) < BARGE_MIN_RMS:
                return False
        except Exception:
            pass
        return True

    def deliver(self, text, samples, barge_in=False):
        now = time.time()
        if not text:
            return False
        # v2.20 唤醒词门控（默认关闭 → 恒放行，保持原有随时听）
        if pet_wake and not pet_wake.listening():
            log("唤醒词待命中，忽略 → [%s]" % text[:24])
            return False
        # 主人声纹闸门：所有语音（含提前切句的指令）都要先过这一关。
        # 外放 TTS、旁人说话、电视声一律拦下；未注册时自动把干净人声学成主人。
        # 播报期/尾音期内绝不拿去注册：那是混着 TTS 的脏样本，会把主人学错
        clean = (not self.playing) and (self.aec is None)
        try:
            allow, why, sc = self.vp.gate(
                np.asarray(samples, dtype=np.float32), text, clean=clean)
        except Exception as e:
            err("voiceprint gate: %r" % (e,))
            allow, why, sc = True, "gate-error", 0.0
        if not allow:
            if why.startswith("enroll:done") or why.startswith("re-enroll:done"):
                log("主人声纹已录入，之后只听你的（%s）" % why)
                post("/api/pet/voiceprint", {"op": "announce"})
            elif why in ("stranger", "locked"):
                x = np.asarray(samples, dtype=np.float32).reshape(-1)
                rms = float((x * x).mean() ** .5) if len(x) else 0.0
                log("声纹拦截 → [%s] score=%.3f dur=%.2fs rms=%.4f reason=%s" %
                    (text[:32], sc, len(samples) / RATE, rms, why))
            elif why.startswith("enroll:") or why.startswith("re-enroll:"):
                log("声纹采集中 → [%s] %s dur=%.2fs" %
                    (text[:24], why, len(samples) / RATE))
            return False
        if why == "control":
            log("声纹控制指令 → [%s] score=%.3f" % (text[:32], sc))
        if why == "unlocked":
            log("声音开 → 主人声纹解锁成功")
        if not barge_in and _chatter_noise(text, samples):
            log("弱声/语气词不算指令 → [%s] score=%.2f" % (text[:24], sc))
            return False
        # 指令类重复喊（第一遍正好卡在播报里）要能立刻再触发，别被 4s 去重吞掉；
        # 闲聊重复句仍按原窗口去重，免得一个呃/嗯被连着提交好几次。
        dedup = 1.0 if _CMD_HINT.search(text) else 4.0
        if text == self.last_text and now - self.last_text_ts < dedup:
            return False
        self.last_text, self.last_text_ts = text, now
        body = {"text": text, "ms": int(len(samples) * 1000 / RATE)}
        if self.voice_target == "coder":
            # 代码工作台在听：这句交给面板当「代码需求」，后端别再用聊天大脑答一遍
            body["no_exec"] = 1
        if barge_in:
            body["barge_in"] = 1
            # 关键：停播必须发生在「有效性 + 主人声纹」都通过之后。
            # 旧版在判定前就 post /api/pet/bargein，一句回声「没有」就能把
            # 正在播报的指令回执和待执行链一起掐掉。
            post("/api/pet/bargein", {})
        r = post("/api/pet/hear", body)
        if r and r.get("ok"):
            log("%s → [%s] (%.2fs, seq=%s)" %
                ("打断" if barge_in else "听到", text, len(samples) / RATE, r.get("seq")))
            return True
        err("提交 /api/pet/hear 失败：%s" % text)
        return False

    def is_echo(self, text):
        """播放中/刚播完：与当前播报句做音素+字面相似度，判为自声就丢掉。"""
        if not self.play_text or not pet_pron_index:
            return False, 0.0
        sc = pet_pron_index.echo_score(text, self.play_text)
        return sc >= ECHO_TH, sc

    # 说全了才提前交付，避免「打开微」这种半截音被当成指令
    _PRE_CMD = re.compile(
        r"(?:打开|开启|启动|运行|开一下|开个|点开|切到|切换到|杀毒|查杀|电池|电量).{1,}")

    def _pre_detect(self, vals, listening):
        """说话过程中预识别，命中完整指令就当场交付，不等 VAD 断句。"""
        now = time.time()
        if not listening:
            self.pre_buf = []
            return
        if now < self.pre_cooldown:
            return
        self.pre_buf.extend(vals)
        if len(self.pre_buf) > RATE * 3:
            del self.pre_buf[:-RATE * 3]
        if len(self.pre_buf) < RATE * 1.1 or now - self.pre_ts < 0.45:
            return
        self.pre_ts = now
        try:
            text = self.recognize(list(self.pre_buf))
        except Exception:
            return
        if not text or not self._PRE_CMD.search(text):
            self.pre_last, self.pre_hits = "", 0
            return
        # 叙述/疑问句里出现「打开」不算指令；半截音要连续两次识别一致才交付
        if _PRE_BLOCK.search(text) or len(text) < 5:
            self.pre_last, self.pre_hits = "", 0
            return
        if text != getattr(self, "pre_last", ""):
            self.pre_last, self.pre_hits = text, 1
            return
        self.pre_hits = getattr(self, "pre_hits", 0) + 1
        if self.pre_hits < 2:
            return
        samples = list(self.pre_buf)
        # 自己正在播报时只认「明显不是自声」的真人插话，别把播报内容当指令
        if self.playing or (now - self.play_off_ts < ECHO_TAIL):
            echo, sc = self.is_echo(text)
            if echo or not self._barge_ok(text, samples):
                return
            if not self.deliver(text, samples, barge_in=True):
                return
            self.playing = False
            self.play_off_ts = now
        else:
            self.deliver(text, samples)
        # 复位 VAD，别让 12s 上限再把整段重复吐一次
        try:
            self.vad.reset()
        except Exception:
            pass
        self.tail = []
        self.pre_buf = []
        self.pre_last, self.pre_hits = "", 0
        self.pre_cooldown = now + 3.0
        log("指令提前切句 → [%s]" % text)

    # ---------- 主循环 ----------
    def loop(self):
        while self.running:
            try:
                if self.mic_reopen_flag:
                    self.mic_reopen_flag = False
                    try:
                        self.reopen_mic()
                    except Exception as e:
                        self.mic_reopening = False   # 别让采集永久停摆
                        err("reopen_mic: %r" % (e,))
                self.sync_status()
                with self.lock:
                    raw = b"".join(self.chunks)
                    self.chunks = []
                vals = []
                if not self.ear_on:
                    # 关麦时清空缓冲，别把攒的音频在恢复后一次性吐出来。
                    # 她说话时不再关麦：真人可以随时插话（barge-in），
                    # 自己的声音改由「语义回声过滤」精确丢掉，不再靠粗门控。
                    self.tail = []
                    self.vad.reset()
                    self.set_state("")
                    time.sleep(0.08)
                    continue
                if raw:
                    vals = [v / 32768.0 for v in
                            struct.unpack("<%dh" % (len(raw) // 2), raw[:len(raw) // 2 * 2])]
                    self.tail.extend(vals)
                    while len(self.tail) >= VAD_WINDOW:
                        self.vad.accept_waveform(self.tail[:VAD_WINDOW])
                        del self.tail[:VAD_WINDOW]
                listening = bool(self.vad.is_speech_detected())
                self.set_state("listening" if listening else "")
                self._pre_detect(vals, listening)
                while not self.vad.empty():
                    seg = self.vad.front
                    samples = list(seg.samples)
                    self.vad.pop()
                    if not self.ear_on:
                        continue
                    # 播放态通道异常时退回旧粗门控，避免「无文本可比 → 她把自己停掉」
                    if not self.udp_seen and self.speaking:
                        continue
                    text = self.recognize(samples)
                    if not text:
                        continue
                    now = time.time()
                    in_play = self.playing or (now - self.play_off_ts < ECHO_TAIL)
                    if in_play:
                        echo, sc = self.is_echo(text)
                        if echo:
                            log("自声抑制 → [%s] score=%.2f（播报：%s）" %
                                (text, sc, self.play_text[:30]))
                            continue
                        # 明显不是她自己的话、且确实是有内容的真人插话才停播
                        if not self._barge_ok(text, samples):
                            log("弱声/语气词不算打断 → [%s] score=%.2f" %
                                (text, sc))
                            continue
                        log("真人打断 → [%s] score=%.2f" % (text, sc))
                        if self.deliver(text, samples, barge_in=True):
                            self.playing = False
                            self.play_off_ts = now
                    else:
                        self.deliver(text, samples)
            except Exception:
                err("loop:\n" + traceback.format_exc())
                time.sleep(0.5)
            time.sleep(0.03)

    def stop(self):
        self.running = False
        self._close_wasapi()
        try:
            if self.hwi:
                winmm.waveInReset(self.hwi)
                winmm.waveInStop(self.hwi)
                for hdr, _ in self.hdrs:
                    winmm.waveInUnprepareHeader(self.hwi, ctypes.byref(hdr),
                                                ctypes.sizeof(WAVEHDR))
                winmm.waveInClose(self.hwi)
        except Exception:
            pass


def single_instance():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return s
    except OSError:
        return None


def selftest():
    """用自带中文测试音频走一遍完整链路（不占麦克风），方便验收。"""
    import wave
    p = os.path.join(MODEL_DIR, "test_wavs", "0.wav")
    e = Ear()
    e.load_models()
    w = wave.open(p)
    raw = w.readframes(w.getnframes())
    s = [v / 32768.0 for v in struct.unpack("<%dh" % (len(raw) // 2), raw)]
    print("识别：", e.recognize(s))
    r = post("/api/pet/hear", {"text": "你好白毛酱，听到我说话了吗", "ms": 2000})
    print("提交：", r)
    return 0


def echo_selftest():
    """不占麦克风，跑一遍固化回归集里的自声/打断用例。"""
    import io
    cases = []
    try:
        with io.open(os.path.join(DATA, "voice_regression.json"), encoding="utf-8") as f:
            cases = json.load(f).get("echo_filter", [])
    except Exception as e:
        print("回归集读取失败：%r" % (e,))
    e = Ear()
    bad = 0
    for it in cases:
        e.play_text = it["spoken"]      # 模拟后端 UDP 推来的当前播报句
        echo, sc = e.is_echo(it["heard"])
        ok = echo == bool(it["echo"])
        bad += (not ok)
        print(("OK  " if ok else "FAIL"), "score=%.3f echo=%s" % (sc, echo),
              it["heard"], "|", it["spoken"][:24])
    print("echo selftest: %d/%d" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    if "--test" in sys.argv:
        sys.exit(selftest())
    if "--selftest-echo" in sys.argv:
        sys.exit(echo_selftest())
    lock = single_instance()
    if not lock:
        log("已有耳朵实例，退出")
        sys.exit(0)
    e = Ear()
    try:
        e.load_models()
        e.open_mic()
        threading.Thread(target=e.voice_state_listener, daemon=True).start()
        log("耳朵已启动：随时听着，说完一句就递给桌宠（可打断 + 自声抑制）；采集=%s [%s]" %
            (e.mic_backend, e.mic_name))
        e.loop()
    except Exception:
        err("启动失败：\n" + traceback.format_exc())
        sys.exit(1)
    finally:
        e.stop()
