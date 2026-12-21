# -*- coding: utf-8 -*-
"""白毛酱 · 猫酱（同一角色）：真·桌面桌宠 + 点人物弹功能面板

运行：python 白毛酱桌宠.py，或双击桌面快捷方式「白毛酱 · 猫酱」。

人物层：纯 Win32 分层窗口（UpdateLayeredWindow 画带 alpha 的 PNG 帧），
       真透明、透明区鼠标穿透、可拖动；脚下有接地阴影、站定不飘。
       预生成形变动画帧（倾身/呼吸/头发飘动/表情），状态机驱动：待机缓慢换重心、
       随机张望/转身/点头/伸展/轻跳；表情随机切换，说话时随语气变；影子固定贴地。
       衣橱 7 套按日期固定轮换，隔天自动换装；素材由 pet_art.py 生成。
       会在桌面二维漫游（上/下/左/右/斜向都走直线），走路时切到真 90° 侧身步态帧
       （两腿绕胯交替前摆、前后景深、脚底锚定），站定又转回正面；也能走过去点桌面图标开应用；
       图标坐标由 pet_desktop.py 读 Explorer 的 SysListView32 得到，启动动作交给后端线程，
       不能在窗口消息回调里直接 ShellExecuteW（会让进程退出）。
       鼠标：按住拖动搬位置、单击身体戳一下出声、双击唤面板、左键点桌面哪儿她走哪儿
       （默认开，面板可关；脚底对准点击点，x/y 同步推进所以能斜着走）。
       鼠标停在人物身上滚滚轮可缩放体型（0.55~1.75 倍），以脚底为锚、不悬空；
       缩放时先在 Python 侧把整张帧等比 resize 成目标尺寸的 DIB 再上屏；
       UpdateLayeredWindow 的 psize 只裁窗口、不会拉伸位图，直接改它会把下半身切掉。
       桌面点击由全局低级鼠标钩子捕获，回调只入队、由定时器消费，不卡系统鼠标。
       站位与动画参数见顶部「站位设置」「肢体动画」「桌面漫游」。不依赖 WebView2 / tkinter。
功能层：系统 Edge 应用窗口加载 /pet?panel=1，保留全部管家功能与在线自然语音，
       平时隐藏，点人物本人即贴着人物弹出；两个窗口由本启动器统一调度。
"""
import collections
import ctypes
from ctypes import wintypes as w
import datetime
import json
import math
import os
import random
import struct
import subprocess
import sys
import threading
import time
import urllib.request

from PIL import Image, ImageChops, ImageDraw, ImageFilter

import pet_art
import pet_desktop

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
ROOT_URL = "http://127.0.0.1:%d" % PORT
PANEL_URL = ROOT_URL + "/pet?panel=1"
BASE_TITLE = "白毛酱 · 猫酱 | 桌面管家"
FRAMES = [os.path.join(BASE, "assets", "白毛酱-睁眼.png"),
          os.path.join(BASE, "assets", "白毛酱-闭眼.png")]
SIGNAL_URL = "/api/pet/signal"

u = ctypes.windll.user32
g = ctypes.windll.gdi32

try:
    SW, SH = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
except Exception:
    SW, SH = 1920, 1080

PW, PH = 194, 540              # 人物窗口：底部 20px 是「地面带」，给脚下影子用
FRAME_W, FRAME_H = 194, 520    # 原始立绘 PNG 尺寸
PANEL_W, PANEL_H = 470, 660

# ---- 体型缩放：鼠标滚轮改变大小，以脚底为锚，脚不悬空 ----
SCALE_MIN, SCALE_MAX = 0.55, 1.75    # 与 server.py 保持一致
SCALE_STEP = 0.08                    # 一格滚轮的变化量
SCALE_EASE = 0.24                    # 每帧向目标比例靠近的系数（手感顺滑）
SCALE_FILE = os.path.join(BASE, "data", "pet_scale.json")

# ---- 站位设置：让双脚真正踩在桌面上，不再像飞起来 ----
FOOT_Y = 516                   # 立绘里鞋底所在的局部 y
GROUND_GAP = 6                 # 窗口底离工作区底边的余量：越小越贴桌面
BOB_PX = 0                     # 呼吸上下浮动：0=站定不动（原来的 2 会显得在飘）
SNAP_TO_GROUND = True          # 拖动松手后自动落回桌面（保留水平位置）
LOCK_TO_GROUND = True          # v2.44：彻底锁死脚底贴地面线——启动时、漫游、
                               # 点桌面、点图标、拖动、缩放都不再让人浮到半空
SHADOW_ON = True               # 脚下接地阴影（落地感的关键）
SHADOW_ALPHA = 130             # 阴影浓度 0~255
SHADOW_RX, SHADOW_RY = 52, 8  # 阴影椭圆半径
SHADOW_CY = 522                # 影子中心局部 y（鞋底下方 6px）
SHADOW_BLUR = 3                # 边缘柔化，避免出现硬横带
SHADOW_BREATH = 0.08           # 影子随呼吸伸缩的比例（不移动人物本体）

# ---- 肢体动画：预生成形变帧 + 状态机，像活人一样自然晃动 ----
TILT_STEPS = [-2.6, -1.3, 0.0, 1.3, 2.6]   # 倾身 / 重心角度（度）
BREATH_STEPS = (1.0, 1.012)                 # 呼吸纵向伸缩（以脚底为锚）
SWAY_STEPS = (-1.0, 0.0, 1.0)              # 头发飘动相位
EXPRS = pet_art.EXPRESSIONS                 # 表情帧顺序（normal/blink/smile/surprised/sleepy/shy）
SWAY_AMP = 4.0                 # 发梢最大横向摆幅（px）
SWAY_FREQ = 0.028              # 沿发长的波浪密度
SWAY_TOP = 540                 # 形变覆盖全高；位移在头顶和脚底都归零，所以脚不飘、无接缝
SWAY_BANDS = 10                # 分段连续斜切段数（段内仿射无条带接缝）
IDLE_PERIOD = 5.4              # 待机重心缓慢摆动周期（秒）
BREATH_PERIOD = 3.0            # 呼吸周期（秒）
ACTION_GAP = (5.0, 10.0)       # 随机小动作间隔（秒）
EXPR_GAP = (4.0, 9.0)         # 随机表情间隔（秒）
N_TILT, N_BREATH, N_SWAY, N_EXPR = len(TILT_STEPS), len(BREATH_STEPS), len(SWAY_STEPS), len(EXPRS)

# ---- 桌面漫游 & 点图标：她会自己在桌面上走动，也能走过去「点开」一个 APP ----
ROAM_ON = True                 # 开机默认自己溜达（面板「桌面」页可随时关）
ROAM_GAP = (9.0, 22.0)        # 两次散步之间的停留（秒）
ROAM_DIST = (150, 560)        # 单次散步距离（px）
ROAM_Y_RATIO = 0.62           # 纵向幅度系数（桌面纵深比横向窄，别老撞边界）
WALK_SPEED = 58                # 平时步速 px/s
TAP_SPEED = 230                # 赶去点图标的步速 px/s
STEP_PERIOD = 0.66            # 一步的周期（秒）
WALK_LIFT = 1.5                # 迈步时的上下起伏（px，脚不悬空）
TAP_HOLD = 0.85                # 抬手点按动作时长（秒）

# ---- 真·侧身行走：单独一张 90° 侧面立绘，走路时整个人转过去、两脚前后迈开 ----
SIDE_IMG = os.path.join(BASE, "assets", "白毛酱-侧面.png")
WALK_STEPS = 8                 # 一个步态周期的帧数
WALK_EXPRS = ("normal", "blink")
WALK_STRIDE = 9.0              # 前后腿绕胯摆幅（度），极限时两脚约 50px 分开
WALK_LEAN = 1.8                # 上身随步幅轻倾（度，同样绕胯，腰不断）
WALK_LEG_TOP = 356             # 胯部/裙摆下沿：腿从这里开始独立摆动
WALK_HIP = 97                  # 髋部水平位置（旋转支点）
WALK_LEG_BOX = (78, WALK_LEG_TOP, 162, FRAME_H)   # 腿部区域，避开身后猫尾
WALK_LEAD_LIFT = 3             # 前摆腿的抬脚量（px）
WALK_BACK_DARK = 0.82          # 后腿压暗，做前后景深
SIDE_EYE = (112, 52, 127, 66)  # 侧面唯一那只眼的位置（眨眼用）
SIDE_SKIN = (250, 226, 214, 255)
N_WALK, N_WALKEXPR = WALK_STEPS, len(WALK_EXPRS)
ROAM_SAVE_GAP = 12.0           # 位置记忆写入间隔（秒，避免频繁 IO）
TICK = 0.12                    # WM_TIMER 间隔（秒），与主程序 SetTimer 一致


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def work_area():
    """取工作区（不含任务栏），脚底要踩在它的底边上。"""
    r = RECT()
    if u.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
        return r.left, r.top, r.right, r.bottom
    return 0, 0, SW, SH


WA = work_area()
POS_FILE = os.path.join(BASE, "data", "pet_pos.json")
DEFAULT_X = max(0, WA[2] - PW - 90)
Y0 = max(0, WA[3] - FOOT_Y - GROUND_GAP)  # 默认比例的地面线：脚底贴工作区底边


def load_pos():
    """记住上次的二维位置，重启不把人挪走（老文件只有 x，缺 y 就落回地面）。"""
    try:
        with open(POS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        x = max(0, min(WA[2] - PW, int(d.get("x", DEFAULT_X))))
        # 这里别按默认比例裁：放大/缩小后的 y 上界不同，交给 __init__ 的 clamp_y 精确处理
        y = max(WA[1], min(WA[3], int(d.get("y", Y0))))
        return x, y
    except Exception:
        return DEFAULT_X, Y0


def save_pos(x, y):
    try:
        os.makedirs(os.path.dirname(POS_FILE), exist_ok=True)
        with open(POS_FILE, "w", encoding="utf-8") as f:
            json.dump({"x": int(x), "y": int(y)}, f)
    except Exception:
        pass


def load_scale():
    """体型比例持久化，重启不弹回默认大小。"""
    try:
        with open(SCALE_FILE, encoding="utf-8") as f:
            s = float(json.load(f).get("scale", 1.0))
        return max(SCALE_MIN, min(SCALE_MAX, s))
    except Exception:
        return 1.0


X0, START_Y = load_pos()

# ---- Win32 常量 ----
WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = 0x00080000, 0x00000080, 0x00000008
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
AC_SRC_ALPHA, ULW_ALPHA = 0x01, 0x02
WM_NCHITTEST, WM_LBUTTONDOWN, WM_MOUSEMOVE, WM_LBUTTONUP = 0x0084, 0x0201, 0x0200, 0x0202
WM_RBUTTONUP, WM_TIMER, WM_DESTROY = 0x0205, 0x0113, 0x0002
WM_MOUSEWHEEL = 0x020A
HTTRANSPARENT, HTCLIENT = -1, 1
SW_HIDE, SW_SHOW = 0, 5


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32), ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", ctypes.c_uint32), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint32),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                ("time", ctypes.c_uint32), ("pt", POINT)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_size_t, ctypes.c_ssize_t)

# ---- 全局低级鼠标钩子：捕获桌面点击，让她「走到我点的地方」 ----
# 回调只把坐标塞进队列，绝不做网络/绘图，避免拖慢系统鼠标；
# 真正的走路由 WM_TIMER 的 poll_mouse() 消费。
WH_MOUSE_LL, HC_ACTION = 14, 0
VK_CONTROL, VK_MENU = 0x11, 0x12


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                              ctypes.c_size_t, ctypes.c_ssize_t)
MOUSE_EVENTS = collections.deque()
WHEEL_EVENTS = collections.deque()   # (逻辑 x, 逻辑 y, 有符号 delta)
HOOK_HANDLE = [None]
HOOK_CB = [None]                 # ctypes 回调必须保活，否则被 GC 后钩子失效
HOOK_HITS = [0]                  # 诊断：钩子实际收到多少次左键
HOOK_LAST = [0.0]                # 上次安装/自愈时间：系统可能静默摘掉低级钩子

u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
u.CallNextHookEx.restype = ctypes.c_ssize_t
u.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
u.SetWindowsHookExW.restype = ctypes.c_void_p
u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
u.GetAsyncKeyState.argtypes = [ctypes.c_int]
u.GetAsyncKeyState.restype = ctypes.c_short


def _dpi_scale():
    """低级钩子给物理像素，窗口/裁剪用 DPI 虚拟化后的逻辑像素。
    用 EnumDisplaySettings 的真实分辨率除以 GetSystemMetrics 得缩放比（本机 150% → 1.5）。"""
    try:
        buf = ctypes.create_string_buffer(512)
        u.EnumDisplaySettingsW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
        u.EnumDisplaySettingsW.restype = ctypes.c_int
        if u.EnumDisplaySettingsW(None, 0xFFFFFFFF, ctypes.byref(buf)):
            pw = struct.unpack_from("<I", buf, 172)[0]   # DEVMODEW.dmPelsWidth
            if SW and 0.9 < pw / SW < 4.0:
                return pw / SW
    except Exception:
        pass
    return 1.0


DPI_SCALE = _dpi_scale()


def install_mouse_hook(quiet=False):
    @HOOKPROC
    def _hook(code, wp, lp):
        if code == HC_ACTION and wp == WM_LBUTTONDOWN:
            try:
                st = ctypes.cast(lp, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                mod = bool(u.GetAsyncKeyState(VK_CONTROL) & 0x8000 or
                           u.GetAsyncKeyState(VK_MENU) & 0x8000)
                # 物理 → 逻辑，否则 150% 缩放下落点会偏到右边甚至被裁到边界
                lx = int(round(st.pt.x / DPI_SCALE))
                ly = int(round(st.pt.y / DPI_SCALE))
                MOUSE_EVENTS.append((lx, ly, mod))
                HOOK_HITS[0] += 1
                if HOOK_HITS[0] <= 3 or HOOK_HITS[0] % 20 == 0:
                    err_log("hook hit #%d: (%d,%d) phys -> (%d,%d) scale=%.3f mod=%s"
                            % (HOOK_HITS[0], st.pt.x, st.pt.y, lx, ly, DPI_SCALE, mod))
            except Exception:
                err_log("hook error:\n" + __import__("traceback").format_exc())
        elif code == HC_ACTION and wp == WM_MOUSEWHEEL:
            try:
                st = ctypes.cast(lp, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                d = (st.mouseData >> 16) & 0xFFFF
                if d >= 0x8000:
                    d -= 0x10000                  # 高 16 位是有符号 wheel delta
                WHEEL_EVENTS.append((int(round(st.pt.x / DPI_SCALE)),
                                     int(round(st.pt.y / DPI_SCALE)), d))
            except Exception:
                err_log("wheel hook error:\n" + __import__("traceback").format_exc())
        return u.CallNextHookEx(HOOK_HANDLE[0], code, wp, lp)

    HOOK_CB[0] = _hook
    # WH_MOUSE_LL 由系统在安装线程上下文回调，无需 DLL 注入，hMod 传 0 即可
    h = u.SetWindowsHookExW(
        WH_MOUSE_LL, ctypes.cast(_hook, ctypes.c_void_p), 0, 0)
    HOOK_HANDLE[0] = h
    if h:
        HOOK_LAST[0] = time.time()      # 失败时不更新，下个心跳立刻重试
    if not quiet or not h:
        err_log("mouse hook: %s (dpi scale %.3f)" %
                ("ok" if h else "failed", DPI_SCALE))
    return h


def uninstall_mouse_hook():
    if HOOK_HANDLE[0]:
        try:
            u.UnhookWindowsHookEx(HOOK_HANDLE[0])
        except Exception:
            pass
        HOOK_HANDLE[0] = None

u.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t
u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
u.RegisterClassW.restype = ctypes.c_uint16
u.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
u.CreateWindowExW.restype = ctypes.c_void_p
u.UpdateLayeredWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(POINT),
                                  ctypes.POINTER(SIZE), ctypes.c_void_p, ctypes.POINTER(POINT),
                                  ctypes.c_uint32, ctypes.POINTER(BLENDFUNCTION), ctypes.c_uint32]
u.UpdateLayeredWindow.restype = ctypes.c_int
u.GetDC.restype = ctypes.c_void_p
g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
g.CreateCompatibleDC.restype = ctypes.c_void_p
g.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), ctypes.c_uint32,
                               ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32]
g.CreateDIBSection.restype = ctypes.c_void_p
g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
g.SelectObject.restype = ctypes.c_void_p
# 64 位句柄必须显式声明，否则默认按 c_int 传，DeleteDC/DeleteObject 会 OverflowError
g.DeleteDC.argtypes = [ctypes.c_void_p]
g.DeleteDC.restype = ctypes.c_int
g.DeleteObject.argtypes = [ctypes.c_void_p]
g.DeleteObject.restype = ctypes.c_int
u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
u.SetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
u.GetMessageW.argtypes = [ctypes.POINTER(MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
u.GetMessageW.restype = ctypes.c_int
u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
u.SetTimer.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint, ctypes.c_void_p]
u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
u.IsWindow.argtypes = [ctypes.c_void_p]
u.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
u.GetCursorPos.restype = ctypes.c_int
u.SetCapture.argtypes = [ctypes.c_void_p]
u.ReleaseCapture.argtypes = []
u.ReleaseCapture.restype = ctypes.c_int
ctypes.windll.kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
ctypes.windll.kernel32.GetModuleHandleW.restype = ctypes.c_void_p


# ---- 后端与面板窗口 ----
def _get(path, timeout=1.0):
    try:
        with urllib.request.urlopen(ROOT_URL + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def err_log(msg):
    """pythonw 无控制台：异常与关键事件写运行日志，方便定位。"""
    try:
        os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
        with open(os.path.join(BASE, "data", "pet_events.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S") + " " + str(msg) + "\n")
    except Exception:
        pass


def _post(path, obj, timeout=1.0):
    try:
        req = urllib.request.Request(ROOT_URL + path, data=json.dumps(obj).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def backend_alive():
    d = _get("/api/health")
    return bool(d and d.get("ok"))


def start_ear():
    """拉起本地离线中文语音识别（pet_ear.py 自带 UDP 单例，重复拉起会自动退出）。"""
    script = os.path.join(BASE, "pet_ear.py")
    if not os.path.exists(script):
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([sys.executable, script], cwd=BASE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
        err_log("ear launch")
    except Exception as e:
        err_log("ear launch fail: %s" % e)


def ensure_backend():
    if backend_alive():
        return "后端已在运行"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([sys.executable, os.path.join(BASE, "server.py")], cwd=BASE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
    except Exception as e:
        return "后端启动失败: %s" % e
    for _ in range(30):
        if backend_alive():
            try:  # 后端重启会带走 QQ 机器人子进程，顺手恢复代聊（幂等）
                req = urllib.request.Request(ROOT_URL + "/api/qq/start", data=b"{}",
                                             headers={"Content-Type": "application/json"},
                                             method="POST")
                urllib.request.urlopen(req, timeout=2).read()
            except Exception:
                pass
            return "已拉起后端"
        time.sleep(0.4)
    return "后端未就绪"


def find_edge():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe")):
        if os.path.isfile(p):
            return p
    return None


def enum_windows(title_part=None, cls=None):
    out = []
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(h, l):
        if u.IsWindowVisible(h) or title_part in ("PET_DRAG",):
            s = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, s, 512)
            c = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(h, c, 256)
            if (title_part is None or title_part in s.value) and (cls is None or c.value == cls):
                out.append(h)
        return True

    u.EnumWindows(CB(cb), None)
    return out


def start_panel():
    edge = find_edge()
    if not edge:
        return None
    args = [edge, "--app=" + PANEL_URL,
            "--window-size=%d,%d" % (PANEL_W, PANEL_H),
            "--window-position=%d,%d" % (max(0, SW - PANEL_W - 30), max(0, SH - PANEL_H - 60)),
            "--user-data-dir=" + os.path.join(BASE, ".pet-panel-profile"),
            "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--disable-background-networking",
            # 面板平时隐藏，必须关掉后台节流，否则 300ms 的"听"轮询会被降到一分钟
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-features=msEdgeSplitScreen,msWebOOUI,msPdfOOUI,msImplicitSignin,msEdgeWelcomePage"]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        hs = enum_windows(title_part="白毛酱", cls="Chrome_WidgetWin_1")
        if hs:
            h = hs[0]
            u.ShowWindow(h, SW_HIDE)
            u.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0,
                           SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
            return h
        time.sleep(0.25)
    return None


def panel_title(h):
    if not h or not u.IsWindow(h):
        return ""
    s = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(h, s, 512)
    return s.value


def tilt_scale(im, ang, sc):
    """绕脚底(97, FOOT_Y)做小角度倾身 + 纵向呼吸缩放：脚不动、肩头轻轻晃。"""
    a = math.radians(ang)
    c, s = math.cos(a), math.sin(a)
    px, py = 97, FOOT_Y
    A, B, C = c, s, px - c * px - s * py
    D, E, F = -s, c / sc, py + s * px - c * py / sc
    return im.transform(im.size, Image.Transform.AFFINE, (A, B, C, D, E, F),
                        resample=Image.Resampling.BICUBIC, fillcolor=(0, 0, 0, 0))


def ground_shadow(scale=1.0):
    sh = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
    if SHADOW_ON:
        d = ImageDraw.Draw(sh)
        rx, ry = SHADOW_RX * scale, SHADOW_RY * scale
        d.ellipse((97 - rx, SHADOW_CY - ry, 97 + rx, SHADOW_CY + ry),
                  fill=(26, 28, 40, SHADOW_ALPHA))
        sh = sh.filter(ImageFilter.GaussianBlur(SHADOW_BLUR))
    return sh


def _sway_disp(y, phase, amp):
    """水平位移随高度呈钟形：头顶/脚底为 0，长发末梢最大 → 头发飘、脚踩实。"""
    if y <= 0 or y >= SWAY_TOP:
        return 0.0
    return amp * math.sin(phase + y * SWAY_FREQ) * (math.sin(math.pi * y / SWAY_TOP) ** 0.8)


def hair_sway(im, phase, amp=SWAY_AMP):
    """分段连续斜切：每段用一次仿射把像素水平推移，段边界位移连续 → 无条带接缝。

    发丝、刘海、肩袖一起流动；相位连续推进，所以是随风摆动而不是跳帧。
    """
    out = im.copy()
    seg = SWAY_TOP / SWAY_BANDS
    for k in range(SWAY_BANDS):
        y0, y1 = int(k * seg), int((k + 1) * seg)
        if y1 <= y0:
            continue
        d0, d1 = _sway_disp(y0, phase, amp), _sway_disp(y1, phase, amp)
        slope = (d1 - d0) / (y1 - y0)
        # 目标(x,y_l) ← 源(x - d0 - slope*y_l, y_l + y0)
        part = im.transform((PW, y1 - y0), Image.Transform.AFFINE,
                            (1, -slope, -d0, 0, 1, y0),
                            resample=Image.Resampling.BICUBIC, fillcolor=(0, 0, 0, 0))
        out.paste(part, (0, y0))
    return out


def rot_about_hip(im, ang):
    """绕髋(WALK_HIP, WALK_LEG_TOP)旋转：腿从胯部摆出去，腰不断、脚不飘。"""
    if abs(ang) < 0.01:
        return im
    return im.rotate(ang, resample=Image.Resampling.BICUBIC,
                     center=(WALK_HIP, WALK_LEG_TOP))


def darken(im, k=WALK_BACK_DARK):
    r, g, b, a = im.split()
    return Image.merge("RGBA", (*Image.merge("RGB", (r, g, b)).point(lambda v: int(v * k)).split(), a))


def side_canvas(im):
    """194x520 立绘 → 194x540 桌宠画布（底部 20px 是影子带）。"""
    c = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
    c.alpha_composite(im.convert("RGBA"), (0, 0))
    return c


def side_blink(person):
    """侧脸只有一只眼：盖成肤色 + 一道柔和闭眼弧。"""
    out = person.copy()
    d = ImageDraw.Draw(out, "RGBA")
    d.ellipse(SIDE_EYE, fill=SIDE_SKIN)
    x0, y0, x1, y1 = SIDE_EYE
    d.arc((x0 + 1, y0 + 2, x1 - 1, y1 + 3), 190, 350, fill=(96, 58, 62, 255), width=2)
    return out.filter(ImageFilter.GaussianBlur(0.4))


def side_parts(person):
    """侧身立绘拆成 上半身（含脑后长发/猫尾）/ 腿 两张同尺寸画布。"""
    up = person.copy()
    ImageDraw.Draw(up, "RGBA").rectangle(WALK_LEG_BOX, fill=(0, 0, 0, 0))
    leg = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
    leg.paste(person.crop(WALK_LEG_BOX), (WALK_LEG_BOX[0], WALK_LEG_TOP))
    return up, leg


def side_walk_frame(person, wi):
    """第 wi 帧真·侧身迈步（朝右走），不含影子。

    侧视里两条腿前后重叠，所以用同一条腿贴片派生「前腿」与压暗的「后腿」，
    各自绕髋反向摆动 → 迈开 → 并拢经过 → 换腿迈开，8 帧一个周期。
    """
    ph = 2 * math.pi * wi / WALK_STEPS
    s = math.sin(ph)
    up, leg = side_parts(person)
    up = rot_about_hip(up, WALK_LEAN * s)
    front = rot_about_hip(leg, -WALK_STRIDE * s)
    back = rot_about_hip(darken(leg), WALK_STRIDE * s)
    # 腿摆动后脚会自然抬高，整体下沉补回地面
    drop = round(160 * (1 - math.cos(math.radians(WALK_STRIDE * abs(s)))))
    front = ImageChops.offset(front, 0, drop)
    back = ImageChops.offset(back, 0, drop)
    lift = int(round(WALK_LEAD_LIFT * abs(s)))
    if lift:
        front = ImageChops.offset(front, 0, -lift)   # 前摆腿抬脚，后腿贴地
    return Image.alpha_composite(Image.alpha_composite(up, back), front)


def walk_frame_index(wi, wei, di):
    """wi=步态帧 wei=表情(0平静/1眨眼) di=方向(0朝右/1朝左)"""
    return (wi * N_WALKEXPR + wei) * 2 + di


def release_frames(pet):
    pairs = list(zip(pet.hdc, pet.hbmp))
    pairs += list(zip(getattr(pet, "walk_hdc", []), getattr(pet, "walk_hbmp", [])))
    for hdc, hbmp in pairs:
        try:
            g.DeleteDC(hdc)
            g.DeleteObject(hbmp)
        except Exception:
            pass
    pet.hdc, pet.hbmp = [], []
    pet.walk_hdc, pet.walk_hbmp = [], []
    pet.frame_bytes, pet.walk_frame_bytes = [], []


def build_frames(pet, screen_dc, outfit):
    """预生成 倾身×呼吸×表情×飘发 组合帧；影子固定贴地不参与形变。"""
    release_frames(pet)
    persons = []
    for e in EXPRS:
        p = pet_art.expr_path(outfit["id"], e)
        im = Image.open(p).convert("RGBA")
        assert im.size == (FRAME_W, FRAME_H), "帧尺寸不一致: %s %s" % (p, im.size)
        c = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
        c.alpha_composite(im, (0, 0))
        persons.append(c)
    pet.alpha = persons[0].getchannel("A").tobytes()   # 命中判定只用人物本体
    shadow = ground_shadow()
    for ti, ang in enumerate(TILT_STEPS):
        for bi, bsc in enumerate(BREATH_STEPS):
            for ei, person in enumerate(persons):
                tilted = tilt_scale(person, ang, bsc)
                for si, phase in enumerate(SWAY_STEPS):
                    body = hair_sway(tilted, phase * 1.05)
                    hdc, hbmp, raw = pet.make_dc(Image.alpha_composite(shadow, body), screen_dc)
                    pet.hdc.append(hdc)
                    pet.hbmp.append(hbmp)
                    pet.frame_bytes.append(raw)
    # 走路专用帧库：真·90° 侧面立绘，按当前穿搭换色后派生步态 × 表情 × 方向
    side = side_canvas(pet_art.recolor(Image.open(SIDE_IMG).convert("RGBA"), outfit))
    # v2.44：侧身帧也要戴帽子——走路帧原本不走 accessory()，圣诞帽会一走动就消失
    acc_side = pet_art.accessory_side(outfit)
    if acc_side:
        side = Image.alpha_composite(side, side_canvas(acc_side))
    walk_persons = {"normal": side, "blink": side_blink(side)}
    for wi in range(WALK_STEPS):
        for ename in WALK_EXPRS:
            walk = side_walk_frame(walk_persons[ename], wi)
            for di, canvas in enumerate((walk, walk.transpose(Image.Transpose.FLIP_LEFT_RIGHT))):
                hdc, hbmp, raw = pet.make_dc(Image.alpha_composite(shadow, canvas), screen_dc)
                pet.walk_hdc.append(hdc)
                pet.walk_hbmp.append(hbmp)
                pet.walk_frame_bytes.append(raw)
    return len(pet.hdc) + len(pet.walk_hdc)


def frame_index(ti, bi, ei, si):
    return ((ti * N_BREATH + bi) * N_EXPR + ei) * N_SWAY + si


# ---- 人物层 ----
class Pet:
    def __init__(self):
        self.hdc = []
        self.hbmp = []
        self.walk_hdc = []
        self.walk_hbmp = []
        self.frame_bytes = []        # 原始帧的预乘 BGRA（自底向上），缩放时当源
        self.walk_frame_bytes = []
        self.scale_dc = None         # 当前缩放后尺寸的一张 DIB，随尺寸变化重建
        self.scale_hbmp = None
        self.scale_bits = None
        self.scale_size = (0, 0)
        self.alpha = None
        self.scale = load_scale()
        self.scale_target = self.scale
        self.last_scale_ts = 0
        self.x, self.y, self.base_y = X0, START_Y, START_Y
        self.frame = 0
        self.walk_frame = 0
        self.use_walk = False
        self.blink_at = time.time() + 3
        self.blink_until = 0
        self.tick = 0
        self.next_action = time.time() + 3
        self.action_until = 0
        self.action_start = 0
        self.action_tilt = 0.0
        self.action_kind = ""
        # 表情状态机
        self.expr = "normal"
        self.expr_until = 0
        self.next_expr = time.time() + 4
        self.signal_expr = ""
        self.signal_until = 0
        self.speaking = False
        self.outfit = None
        self.outfit_date = None
        self.sway_phase = 0.0
        # 漫游 / 点图标状态机
        self.roam_on = ROAM_ON
        # 按比例重算初始边界：放大后右下不能出工作区
        self.x = self.clamp_x(self.x)
        self.base_y = self.clamp_y(self.base_y)
        self.y = self.base_y
        self.foot_anchor = self.base_y + FOOT_Y * self.scale   # 脚底屏幕 y（缩放锚点）
        self.walk = {"state": "idle", "target": self.x, "ty": self.base_y,
                     "speed": 0.0, "dir": 1, "kind": ""}
        self.walk_phase = 0.0
        self.next_roam = time.time() + 5
        self.tap = None
        self.last_tap_ts = 0
        self.last_save = time.time()
        self.drag = None
        # 鼠标交互：戳一下发声 / 双击开面板 / 点桌面走过去
        self.poke_pending = False
        self.last_click = 0.0
        self.mouse_cmd_on = True          # 默认开，避免轮询到后端之前的两秒空窗
        self.last_goto = 0.0
        self.panel = None
        self.panel_visible = False
        self.panel_proc = None
        self.due_ids = set()
        self.hwnd = None

    def make_dc(self, frame, screen_dc):
        """把已合成的 RGBA 画布转成预乘 alpha 的 BGRA DIB（C 层通道运算，够快）。"""
        r, gg, b, a = frame.split()
        premul = ImageChops.multiply(Image.merge("RGB", (r, gg, b)),
                                     Image.merge("RGB", (a, a, a)))
        pr, pg, pb = premul.split()
        # DIB 自底向上、通道顺序 B,G,R,A
        bgra = Image.merge("RGBA", (pb, pg, pr, a)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        data = bgra.tobytes()
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = PW, PH
        bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount = 1, 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hdc = g.CreateCompatibleDC(screen_dc)
        hbmp = g.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        ctypes.memmove(bits, buf, len(buf))
        g.SelectObject(hdc, hbmp)
        return hdc, hbmp, data

    def ensure_scale_dc(self, w, h):
        """准备一张与当前体型同尺寸的 DIB；只有整数尺寸变了才重建。"""
        if self.scale_size == (w, h) and self.scale_dc:
            return
        if self.scale_dc:
            g.DeleteDC(self.scale_dc)
        if self.scale_hbmp:
            g.DeleteObject(self.scale_hbmp)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = w, h
        bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount = 1, 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hdc = g.CreateCompatibleDC(self.screen_dc)
        hbmp = g.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        g.SelectObject(hdc, hbmp)
        self.scale_dc, self.scale_hbmp, self.scale_bits = hdc, hbmp, bits
        self.scale_size = (w, h)

    def draw(self, x=None, y=None):
        if x is not None:
            self.x, self.y = x, y
        if not self.hwnd:
            return
        bank = self.walk_frame_bytes if self.use_walk else self.frame_bytes
        idx = self.walk_frame if self.use_walk else self.frame
        if not bank:
            return
        w, h = self.win_w(), self.win_h()
        self.ensure_scale_dc(w, h)
        # 整张帧等比缩小/放大：源是预乘 alpha 的 BGRA（自底向上），
        # 逐通道插值在预乘数据上正好等于正确的 alpha 混合，边缘不会发黑。
        im = Image.frombytes("RGBA", (PW, PH), bank[idx], "raw", "BGRA")
        im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if (w, h) != (PW, PH):
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        r, gg, b, a = im.split()
        bgra = Image.merge("RGBA", (b, gg, r, a)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        ctypes.memmove(self.scale_bits, bgra.tobytes(), w * h * 4)
        blend = BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        dst = POINT(int(self.x), int(self.y))
        src = POINT(0, 0)
        sz = SIZE(w, h)
        u.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(dst), ctypes.byref(sz),
                              self.scale_dc, ctypes.byref(src), 0,
                              ctypes.byref(blend), ULW_ALPHA)

    def win_w(self):
        return int(round(PW * self.scale))

    def win_h(self):
        return int(round(PH * self.scale))

    def clamp_x(self, x):
        return max(0, min(WA[2] - self.win_w(), int(x)))

    def _ground_raw(self):
        """地面线：脚底落在工作区底边上方 GROUND_GAP 像素。"""
        return max(WA[1], int(WA[3] - FOOT_Y * self.scale - GROUND_GAP))

    def clamp_y(self, y):
        """纵向范围：上到工作区顶，下到脚底贴地（放大后自动抬高上限）。

        LOCK_TO_GROUND 时恒返回地面线：以前启动时直接沿用 pet_pos.json 里
        上次漫游/拖动留下的 y（实测 427，脚底离地 308px），加上漫游允许
        二维散步，正面待机时就「浮在屏幕中间」。现在所有改 y 的路径统一
        走这里，脚底始终钉在工作区底边，漫游自动退化为纯横向走。
        """
        if LOCK_TO_GROUND:
            return self._ground_raw()
        top = WA[1]
        bottom = self._ground_raw()
        return max(top, min(bottom, int(y)))

    def ground_y(self):
        """贴地时的窗口 y（脚底留 GROUND_GAP 余量）。"""
        return self.clamp_y(self._ground_raw())

    def start_walk(self, target, speed, kind, target_y=None):
        """二维目标：target 是窗口 x，target_y 是窗口 y（None = 保持当前高度，纯横走）。"""
        tx = self.clamp_x(target)
        ty = self.base_y if target_y is None else self.clamp_y(target_y)
        dx = tx - self.x
        old_dir = self.walk.get("dir", 1)
        self.walk = {"state": "walk", "target": tx, "ty": ty,
                     "speed": float(speed),
                     # 纯上下走时保留上一次的侧身朝向，不要突然翻面
                     "dir": (1 if dx > 0 else -1) if abs(dx) > 1.0 else old_dir,
                     "kind": kind}

    def start_roam(self, now):
        """随机挑一个角度散步：横走、竖走、斜走都可能，落在屏幕上就是一条直线。"""
        d = random.uniform(*ROAM_DIST)
        a = random.uniform(0, 2 * math.pi)
        tx = self.clamp_x(self.x + math.cos(a) * d)
        ty = self.clamp_y(self.base_y + math.sin(a) * d * ROAM_Y_RATIO)
        if math.hypot(tx - self.x, ty - self.base_y) < 40:
            tx = self.clamp_x(self.x - math.cos(a) * d)
            ty = self.clamp_y(self.base_y - math.sin(a) * d * ROAM_Y_RATIO)
        self.start_walk(tx, WALK_SPEED, "roam", ty)
        self.next_roam = (now + random.uniform(*ROAM_GAP)
                          + math.hypot(tx - self.x, ty - self.base_y) / WALK_SPEED)

    def poll_wheel(self, now):
        """鼠标停在人物身上滚滚轮 → 改体型：上滚放大、下滚缩小，脚底不挪位。"""
        while WHEEL_EVENTS:
            x, y, d = WHEEL_EVENTS.popleft()
            if not d:
                continue
            # 只认光标在人物窗口范围内，滚网页/文档时不会误缩放
            if not (self.x <= x <= self.x + self.win_w() and
                    self.y <= y <= self.y + self.win_h()):
                continue
            ticks = max(1, min(3, abs(d) // 120 or 1))
            step = SCALE_STEP * ticks * (1 if d > 0 else -1)
            new = round(max(SCALE_MIN, min(SCALE_MAX, self.scale_target + step)), 3)
            if new == self.scale_target:
                continue
            self.scale_target = new
            _post("/api/pet/scale", {"scale": new}, timeout=0.4)
            err_log("wheel scale: delta=%+d -> %.2f" % (d, new))

    def poll_scale(self):
        """/api/pet/scale 的外部设定（面板按钮 / 脚本），按 ts 应用一次。"""
        d = _get("/api/pet/scale", timeout=0.4)
        if not d or not d.get("ok"):
            return
        ts = float(d.get("ts", 0) or 0)
        if ts <= self.last_scale_ts:
            return
        self.last_scale_ts = ts
        s = max(SCALE_MIN, min(SCALE_MAX, float(d.get("scale", 1.0))))
        if abs(s - self.scale_target) > 0.004:
            self.scale_target = s
            err_log("scale cmd: %.2f" % s)

    def poll_mouse(self, now):
        """消费全局鼠标钩子事件：Ctrl/Alt + 点桌面（或开启鼠标指挥后点桌面）→ 走过去。"""
        while MOUSE_EVENTS:
            x, y, mod = MOUSE_EVENTS.popleft()
            # 人物窗口范围内（含透明区）的点击交给 WNDPROC，不重复处理
            if self.x <= x <= self.x + self.win_w() and \
                    self.y <= y <= self.y + self.win_h():
                continue
            # 面板展开时点面板不该让她乱走
            if self.panel_visible and self.panel and u.IsWindow(self.panel):
                r = RECT()
                if u.GetWindowRect(self.panel, ctypes.byref(r)) and \
                        r.left <= x <= r.right and r.top <= y <= r.bottom:
                    continue
            if not (mod or self.mouse_cmd_on):
                continue
            if now - self.last_goto < 0.18:
                continue
            self.last_goto = now
            target = self.clamp_x(x - self.win_w() / 2)
            # 让脚底踩到你点的位置：FOOT_Y 是鞋底在原始立绘里的局部 y
            ty = self.clamp_y(y - FOOT_Y * self.scale)
            self.tap = None
            self.start_walk(target, WALK_SPEED, "mouse", ty)
            self.next_roam = now + 14
            self.signal_expr, self.signal_until = "surprised", now + 1.2
            err_log("mouse goto: (%d,%d) -> (%d,%d) dx=%d dy=%d"
                    % (x, y, target, ty, target - int(self.x), ty - int(self.base_y)))

    def poll_goto(self, now):
        """/api/pet/goto 的外部走路目标（面板或脚本也能指挥她走到指定位置）。"""
        d = _get("/api/pet/goto", timeout=0.4)
        if not d or not d.get("ok"):
            return
        ts = float(d.get("ts", 0) or 0)
        if ts <= getattr(self, "last_goto_ts", 0) or time.time() * 1000 - ts > 20000:
            return
        self.last_goto_ts = ts
        target = self.clamp_x(int(d.get("x", 0) or 0) - self.win_w() / 2)
        # 只给 x 的老脚本保持水平走；给了 y 就按脚底落点走二维
        raw_y = int(d.get("y", 0) or 0)
        ty = self.clamp_y(raw_y - FOOT_Y * self.scale) if raw_y > 0 else None
        self.tap = None
        self.start_walk(target, WALK_SPEED, "mouse", ty)
        self.next_roam = now + 14
        self.signal_expr, self.signal_until = "surprised", now + 1.2
        err_log("goto cmd: x=%d y=%s" % (target, "keep" if ty is None else ty))

    def poll_tap(self):
        """面板选了桌面 APP / 漫游开关，人物窗口每 ~2 秒来取一次。"""
        self.poll_goto(time.time())
        self.poll_scale()
        m = _get("/api/pet/mouse", timeout=0.4)
        if m and m.get("ok"):
            self.mouse_cmd_on = bool(m.get("on", False))
        d = _get("/api/pet/tap", timeout=0.5)
        if d and d.get("ok") and d.get("ts", 0) > self.last_tap_ts:
            self.last_tap_ts = d.get("ts", 0)
            if time.time() * 1000 - self.last_tap_ts < 20000 and d.get("path"):
                self.tap = {"name": d.get("name", ""), "path": d.get("path", ""),
                            "phase": "goto", "until": 0}
                # 站到图标右下方一点，别整个盖住图标
                self.start_walk(int(d.get("x", 0)) + 62, TAP_SPEED, "tap")
                print("[白毛酱] 去点「%s」，目标 x=%d"
                      % (self.tap["name"], self.walk["target"]), flush=True)
        r = _get("/api/pet/roam", timeout=0.5)
        if r and r.get("ok"):
            self.roam_on = bool(r.get("on", True))
            if not self.roam_on and self.walk["state"] == "walk" and self.walk["kind"] == "roam":
                self.walk["state"] = "idle"

    def step_walk(self, now):
        """推进走路 / 点按状态机，返回这一帧的动画增量。不阻塞消息循环。"""
        w = self.walk
        idle = {"moving": False, "tilt": 0.0, "lift": 0.0, "dir": w["dir"], "acting": False}
        if self.drag:
            return idle
        # 点按动作：抬手 → 时间到就真的打开那个 APP
        if self.tap and self.tap["phase"] == "tap":
            if now >= self.tap["until"]:
                name, path = self.tap["name"], self.tap["path"]
                # 在窗口消息回调里直接 ShellExecuteW 会令进程退出，交给后端线程启动
                r = _post("/api/pet/launch", {"path": path, "name": name}, timeout=3.0)
                ok = bool(r and r.get("ok"))
                print("[白毛酱] 点了一下「%s」→ %s" % (name, "已打开" if ok else "启动失败"), flush=True)
                err_log("tap done: %s -> %s" % (name, "已打开" if ok else "启动失败"))
                self.signal_expr, self.signal_until = "smile", now + 2.2
                self.tap = None
            else:
                p = 1 - (self.tap["until"] - now) / TAP_HOLD
                env = math.sin(math.pi * min(1.0, max(0.0, p)))
                return {"moving": False, "tilt": 2.2 * env * w["dir"],
                        "lift": 1.2 * env, "dir": w["dir"], "acting": True}
        moving = False
        if w["state"] == "walk" and w["kind"] == "roam" and not self.roam_on:
            w["state"] = "idle"          # 面板关掉漫游，当前这段也不再走
        if w["state"] == "walk":
            dx = w["target"] - self.x
            dy = w.get("ty", self.base_y) - self.base_y
            dist = math.hypot(dx, dy)
            step = w["speed"] * TICK
            if dist <= step + 1:
                self.x, self.base_y = w["target"], w.get("ty", self.base_y)
                w["state"] = "idle"
                if w["kind"] == "tap" and self.tap and self.tap["phase"] == "goto":
                    self.tap["phase"] = "tap"
                    self.tap["until"] = now + TAP_HOLD
                    err_log("tap arrive: (%d,%d) -> %s"
                            % (self.x, self.base_y, self.tap["name"]))
            else:
                # 两轴按同一比例推进 → 天然走直线，斜着走时脚步频率不变
                k = step / dist
                self.x += dx * k
                self.base_y += dy * k
                if abs(dx) > 1.0:
                    w["dir"] = 1 if dx > 0 else -1
                moving = True
                self.walk_phase += 2 * math.pi * TICK / STEP_PERIOD
        elif self.roam_on and not self.tap and not self.panel_visible and now >= self.next_roam:
            self.start_roam(now)
        if moving:
            ph = self.walk_phase
            return {"moving": True,
                    "tilt": 1.5 * math.sin(ph) + 0.7 * w["dir"],
                    "lift": WALK_LIFT * abs(math.sin(ph)),
                    "dir": w["dir"], "acting": False}
        return idle

    def choose_expr(self, now, blinking):
        """表情：外部情绪信号 > 说话口型 > 随机表情 > 眨眼 > 平静。"""
        if now < self.signal_until and self.signal_expr in EXPRS:
            return self.signal_expr
        if self.speaking:
            return "smile" if (self.tick // 3) % 3 == 0 else "normal"
        if blinking:
            return "blink"
        if now >= self.next_expr and now >= self.expr_until:
            self.expr = random.choice(("smile", "surprised", "sleepy", "shy", "normal"))
            self.expr_until = now + random.uniform(1.0, 2.8)
            self.next_expr = now + random.uniform(*EXPR_GAP)
        if now >= self.expr_until:
            self.expr = "normal"
        return self.expr

    def apply_scale(self):
        """比例缓动 + 脚底锚定：变大小时鞋底钉在同一屏幕高度，不会飘起来或陷进桌面。"""
        s, t = self.scale, self.scale_target
        if abs(t - s) <= 0.004:
            if s != t:
                self.scale = t
                self.base_y = self.clamp_y(self.foot_anchor - FOOT_Y * t)
            return
        self.scale = s + (t - s) * SCALE_EASE
        self.base_y = self.clamp_y(self.foot_anchor - FOOT_Y * self.scale)
        self.x = self.clamp_x(self.x)

    def animate(self):
        self.tick += 1
        now = time.time()
        self.poll_wheel(now)
        self.poll_mouse(now)
        if self.poke_pending:
            # 戳一下的反应音：只发一个立即返回的请求，合成/播放在后端线程做，
            # 绝不把 TTS 塞进窗口消息回调（会卡住鼠标消息循环）。
            self.poke_pending = False
            _post("/api/pet/poke", {}, timeout=0.35)
        wk = self.step_walk(now)
        self.foot_anchor = self.base_y + FOOT_Y * self.scale
        self.apply_scale()
        old_x = self.x
        # 眨眼：随机间隔，短促一次
        if now >= self.blink_at and now >= self.blink_until:
            self.blink_until = now + 0.15
            self.blink_at = now + 2.8 + random.random() * 3.6
        blinking = now < self.blink_until
        expr = self.choose_expr(now, blinking)
        lift = wk["lift"]
        breath = 0
        if wk["moving"]:
            # 走路：切到半侧身迈步帧库。脚摆开时身体略沉，鞋底始终贴地。
            wi = int(self.walk_phase / (2 * math.pi) * WALK_STEPS) % WALK_STEPS
            wei = 1 if expr == "blink" else 0
            di = 0 if wk["dir"] > 0 else 1
            self.walk_frame = walk_frame_index(wi, wei, di)
            self.use_walk = True
            lift = -1.7 * abs(math.sin(self.walk_phase))
            self.sway_phase += 0.20
        else:
            self.use_walk = False
            # 待机：缓慢换重心 + 呼吸起伏（连续量，避免机械循环感）
            tilt = 1.25 * math.sin(now * 2 * math.pi / IDLE_PERIOD) + wk["tilt"]
            breath = 1 if math.sin(now * 2 * math.pi / BREATH_PERIOD) > 0 else 0
        # 小动作：张望 / 换重心 / 踮脚 / 转身 / 点头 / 伸展 / 轻跳（走路/点按时不抢戏）
        if now >= self.next_action and not wk["moving"] and not wk["acting"]:
            kind = random.choice(("look", "sway", "tip", "turn", "nod", "stretch", "bounce"))
            self.action_kind = kind
            self.action_tilt = random.choice((-1.0, 1.0))
            self.action_until = now + {"look": 1.7, "sway": 2.1, "tip": 0.9,
                                       "turn": 1.5, "nod": 1.1, "stretch": 1.8,
                                       "bounce": 0.75}[kind]
            self.action_start = now
            self.next_action = now + random.uniform(*ACTION_GAP)
        if now < self.action_until and not wk["moving"]:
            p = (now - self.action_start) / (self.action_until - self.action_start)
            env = math.sin(math.pi * min(1.0, max(0.0, p)))   # 平滑进出
            k = self.action_kind
            if k == "look":
                tilt += self.action_tilt * 1.9 * env
            elif k == "sway":
                tilt += self.action_tilt * 2.3 * (2 * p - 1) * env
            elif k == "turn":
                tilt += self.action_tilt * 2.6 * env
                breath = 1
            elif k == "nod":
                lift = -1.3 * env          # 点头：轻微下沉再回来，脚不悬空
                tilt += self.action_tilt * 0.5 * env
            elif k == "stretch":
                breath = 1
                lift = -1.8 * env
                tilt += self.action_tilt * 0.7 * env
            elif k == "bounce":
                lift = 3.0 * env
                breath = 1
            else:
                tilt += 0.35 * env
                breath = 1
                lift = 2.2 * env        # 踮一下脚
        if not wk["moving"]:
            # 头发飘动：连续相位推进，说话时稍快
            self.sway_phase += 0.17 + (0.07 if self.speaking else 0.0)
            si = 1 + int(round(math.sin(self.sway_phase)))
            ei = EXPRS.index(expr)
            # 量化到预生成帧：((倾身, 呼吸), 表情, 飘发)
            ti = min(range(N_TILT), key=lambda i: abs(TILT_STEPS[i] - tilt))
            idx = frame_index(ti, breath, ei, si)
            if idx != self.frame:
                self.frame = idx
        off = int(round((BOB_PX if breath else 0) - lift))
        old_y = self.y
        target = self.base_y + off
        # 走路时 base_y 本身已平滑变化，直接跟随，别再叠一层缓动拖尾；
        # 只有松手吸附 / 拖动后回落才用缓动，避免瞬间跳回。
        if wk["moving"] or self.y == target:
            y = target
        else:
            diff = target - self.y
            step = max(1, (abs(diff) + 3) // 4)
            y = self.y + (step if diff > 0 else -step)
            if abs(target - y) <= 1:
                y = target
        self.draw(self.x, y)
        if self.panel_visible and (old_y != y or old_x != self.x):
            self.place_panel()
        if now - self.last_save > ROAM_SAVE_GAP:
            save_pos(self.x, self.base_y)
            self.last_save = now
        # 每 ~2 秒轮询面板信号与提醒
        if self.tick % 16 == 0:
            self.poll_panel()

    def place_panel(self):
        if not self.panel or not u.IsWindow(self.panel):
            return
        x = int(self.x) + self.win_w() + 12
        if x + PANEL_W > SW:
            x = max(0, int(self.x) - PANEL_W - 12)
        y = max(0, min(int(self.y) + 10, SH - PANEL_H))
        u.SetWindowPos(self.panel, HWND_TOPMOST, x, y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE)

    def toggle_panel(self, show=None):
        if not self.panel or not u.IsWindow(self.panel):
            self.panel = start_panel()
            self.panel_visible = False
        if not self.panel:
            return
        want = (not self.panel_visible) if show is None else show
        if want:
            self.place_panel()
            u.ShowWindow(self.panel, SW_SHOW)
            u.SetWindowPos(self.panel, HWND_TOPMOST, 0, 0, 0, 0,
                           SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        else:
            u.ShowWindow(self.panel, SW_HIDE)
        self.panel_visible = want

    def poll_signal(self):
        """面板/语音状态：说话中、情绪表情、手动试穿，都经后端信号传给人物窗口。"""
        d = _get(SIGNAL_URL, timeout=0.5)
        if not d or not d.get("ok"):
            self.speaking = False
            return
        ts = d.get("ts", 0)
        fresh = (time.time() * 1000 - ts) < 20000
        self.speaking = bool(fresh and d.get("speaking"))
        emo = str(d.get("emotion", "") or "")
        if fresh and emo:
            hit = {"happy": "smile", "alert": "surprised", "surprised": "surprised",
                   "shy": "shy", "sleepy": "sleepy", "smile": "smile"}.get(emo, "")
            if hit:
                self.signal_expr = hit
                self.signal_until = time.time() + float(d.get("hold", 2.2))

    def check_outfit(self):
        """隔天自动换装；面板手动试穿也在 ~2 秒内生效。"""
        want = pet_art.current_outfit()
        if self.outfit and want["id"] == self.outfit["id"]:
            return
        self.outfit = want
        n = build_frames(self, self.screen_dc, want)
        self.frame = 0
        self.walk_frame = 0
        self.use_walk = False
        print("[白毛酱] 换装：%s（%d 帧）" % (want["name"], n), flush=True)

    def _restart_panel(self):
        """重新拉起隐藏的 Edge 面板：页面会加载最新 HTML（比如新装的语音包通道）。"""
        try:
            h = start_panel()
            if h:
                self.panel = h
                self.panel_visible = False
                err_log("panel restarted")
            else:
                err_log("panel restart failed")
        except Exception as e:
            err_log("panel restart err: %s" % e)

    def poll_panel(self):
        # 耳朵守护：心跳停了且面板没主动关麦，就重新拉起识别进程
        now = time.time()
        # 只在句柄丢失时补装。千万不要周期性卸载一个健康的低级钩子：
        # 从定时器回调里 Unhook+SetWindowsHookEx 会让新钩子静默失效，反而「点了没动」。
        if not HOOK_HANDLE[0]:
            install_mouse_hook(quiet=True)
        if now - getattr(self, "last_hook_beat", 0) > 120:
            self.last_hook_beat = now
            sig = (HOOK_HITS[0], bool(HOOK_HANDLE[0]))
            if sig != getattr(self, "last_hook_sig", None):
                self.last_hook_sig = sig
                err_log("hook heartbeat: hits=%d handle=%s" % sig)
        if now - getattr(self, "last_ear_check", 0) > 8:
            self.last_ear_check = now
            d = _get("/api/pet/ear", timeout=0.5)
            if d and d.get("on", True) and (time.time() * 1000 - float(d.get("beat", 0))) > 15000:
                start_ear()
                err_log("ear restart: beat stale")
        if self.tap:
            err_log("state x=%d tap=%s phase=%s until=%.2f now=%.2f walk=%s"
                    % (self.x, self.tap["name"], self.tap["phase"], self.tap["until"],
                       time.time(), self.walk["state"]))
        self.poll_signal()
        self.poll_tap()
        self.check_outfit()
        if not self.panel or not u.IsWindow(self.panel):
            if self.panel_visible:
                self.panel = None
                self.panel_visible = False
            # 面板进程被关掉时自动重开（放线程里，避免 start_panel 的等待卡住消息循环）
            if now - getattr(self, "last_panel_restart", 0) > 12:
                self.last_panel_restart = now
                threading.Thread(target=self._restart_panel, daemon=True).start()
                err_log("panel restart scheduled")
            return
        t = panel_title(self.panel)
        if t == "PET_PANEL_HIDE":
            self.toggle_panel(False)
            u.SetWindowTextW(self.panel, BASE_TITLE)
        elif t == "PET_QUIT":
            u.PostMessageW(self.hwnd, WM_DESTROY, 0, 0)
            return
        # 提醒到点：把面板亮出来，让人看见气泡与播报
        d = _get("/api/pet/tasks", timeout=0.6)
        if d and d.get("ok"):
            due = [r for r in d.get("reminders", []) if r.get("at", 0) <= time.time() * 1000]
            fresh = [r for r in due if str(r.get("id")) not in self.due_ids]
            for r in due:
                self.due_ids.add(str(r.get("id")))
            if fresh and not self.panel_visible:
                self.toggle_panel(True)
            if not due:
                self.due_ids.clear()

    def hit(self, lx, ly):
        # 窗口局部坐标是拉伸后的，换算回原始帧坐标再查 alpha
        lx, ly = int(lx / self.scale), int(ly / self.scale)
        if not (0 <= lx < PW and 0 <= ly < PH):
            return False
        return self.alpha[ly * PW + lx] > 24

    def cleanup(self):
        save_pos(self.x, self.base_y)
        if self.scale_dc:
            g.DeleteDC(self.scale_dc)
            self.scale_dc = None
        if self.scale_hbmp:
            g.DeleteObject(self.scale_hbmp)
            self.scale_hbmp = None
        if self.panel and u.IsWindow(self.panel):
            u.PostMessageW(self.panel, 0x0010, 0, 0)  # WM_CLOSE


def main():
    print("[白毛酱] 后端:", ensure_backend(), flush=True)
    start_ear()                     # 本地离线中文识别：随时听、说完就答
    pet_art.build_assets()          # 服装 × 表情素材，已存在则跳过
    pet = Pet()
    screen_dc = u.GetDC(None)
    pet.screen_dc = screen_dc
    outfit = pet_art.current_outfit()
    pet.outfit = outfit
    n = build_frames(pet, screen_dc, outfit)
    print("[白毛酱] 动画帧已就绪 %d 帧 %dx%d；今日穿搭「%s」"
          % (n, PW, PH, outfit["name"]), flush=True)

    @WNDPROC
    def proc(hwnd, msg, wp, lp):
        if msg == WM_NCHITTEST:
            sx = ctypes.c_int16(lp & 0xFFFF).value
            sy = ctypes.c_int16((lp >> 16) & 0xFFFF).value
            return HTCLIENT if pet.hit(sx - pet.x, sy - pet.y) else HTTRANSPARENT
        if msg == WM_LBUTTONDOWN:
            p = POINT()
            u.GetCursorPos(ctypes.byref(p))
            pet.drag = {"sx": p.x, "sy": p.y, "x": pet.x, "y": pet.y, "moved": False}
            pet.walk["state"] = "idle"          # 手动搬动优先，别跟漫游抢位置
            pet.next_roam = time.time() + 10
            u.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE:
            if pet.drag:
                p = POINT()
                u.GetCursorPos(ctypes.byref(p))
                dx, dy = p.x - pet.drag["sx"], p.y - pet.drag["sy"]
                if abs(dx) + abs(dy) > 4:
                    pet.drag["moved"] = True
                if pet.drag["moved"]:
                    nx = max(0, min(SW - pet.win_w(), pet.drag["x"] + dx))
                    # 拖人也别把脚拖离地面：锁定时 clamp_y 恒为地面线，只横向搬
                    ny = pet.clamp_y(pet.drag["y"] + dy)
                    pet.base_y = ny
                    pet.draw(nx, ny)
                    if pet.panel_visible:
                        pet.place_panel()
            return 0
        if msg == WM_LBUTTONUP:
            u.ReleaseCapture()
            if pet.drag and not pet.drag["moved"]:
                # 单击身体 = 戳一下，她出声 + 变表情；双击 = 唤出功能面板
                now = time.time()
                double = now - pet.last_click < 0.42
                pet.last_click = now
                if double:
                    pet.toggle_panel()
                    pet.last_click = 0.0
                else:
                    pet.poke_pending = True
                    pet.signal_expr, pet.signal_until = "surprised", now + 1.0
            elif pet.drag and pet.drag["moved"]:
                save_pos(pet.x, pet.base_y)
                pet.walk["target"] = int(pet.x)
                pet.walk["ty"] = pet.base_y
                pet.next_roam = time.time() + 10
                if SNAP_TO_GROUND:
                    # 松手后落回地面线；想让她留在高处，用左键点一下那个位置即可
                    pet.base_y = pet.ground_y()
                    pet.walk["ty"] = pet.base_y
                    pet.foot_anchor = pet.base_y + FOOT_Y * pet.scale
            pet.drag = None
            return 0
        if msg == WM_RBUTTONUP:
            u.PostMessageW(hwnd, WM_DESTROY, 0, 0)
            return 0
        if msg == WM_TIMER:
            try:
                pet.animate()
            except Exception:
                import traceback
                err_log("animate:\n" + traceback.format_exc())
            return 0
        if msg == WM_DESTROY:
            uninstall_mouse_hook()
            pet.cleanup()
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(hwnd, msg, wp, lp)

    pet.proc = proc
    cls = WNDCLASS()
    cls.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
    cls.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
    cls.lpszClassName = "ShirokoPetWindow"
    u.RegisterClassW(ctypes.byref(cls))
    hwnd = u.CreateWindowExW(WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
                             "ShirokoPetWindow", BASE_TITLE, WS_POPUP,
                             X0, START_Y, pet.win_w(), pet.win_h(),
                             None, None, cls.hInstance, None)
    if not hwnd:
        print("[白毛酱] 人物窗口创建失败", flush=True)
        return
    pet.hwnd = hwnd
    pet.draw()
    u.ShowWindow(hwnd, SW_SHOW)
    # 面板页面要常驻：它负责轮询本地耳朵识别出的句子并走云端大脑/TTS 回答，
    # 因此启动时就拉起并隐藏，不能等用户点人物才开。
    pet.panel = start_panel()
    pet.panel_visible = False
    print("[白毛酱] 功能面板已常驻（隐藏），耳朵对话随时可用", flush=True)
    u.SetTimer(hwnd, 1, 120, None)
    ok_hook = install_mouse_hook()
    print("[白毛酱] 鼠标指挥：%s（默认开，点桌面任意位置她沿直线走过去：上下左右、斜着走都行）"
          % ("已就绪" if ok_hook else "钩子安装失败"), flush=True)
    u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE)
    print("[白毛酱] 人物已上桌面 hwnd=%s，体型 %.2f 倍，窗口(%d,%d) 可走区域 x[0,%d] y[%d,%d]；"
          "鼠标停在身上滚滚轮可改大小"
          % (hwnd, pet.scale, X0, START_Y, WA[2] - pet.win_w(), WA[1], pet.ground_y()),
          flush=True)

    msg = MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))
    print("[白毛酱] 已退出", flush=True)


if __name__ == "__main__":
    main()
