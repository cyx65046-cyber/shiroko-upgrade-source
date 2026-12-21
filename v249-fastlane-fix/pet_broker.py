# -*- coding: utf-8 -*-
"""白毛「中介层」状态自检（只读）。

架构说明：白毛不去取代 Windows 的任何底层程序，也不改内核/驱动/安全策略。
它做的是**中介**：登录会话里的常驻守护、后端、启动代理三者站在 Job 之外，
面板/语音/代码/应用启动的请求都由它们代执行，再把真实落地结果写回。
Job 是内核对象，用户态程序不能取消它；中介唯一有效的条件是「自己不在
那个致命 Job 里」。本模块把这三层的位置与最近一次落地结果如实暴露出来。
"""
import ctypes
import json
import os
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")


def job_limit_flags():
    """只读查询本进程所属 Job 的 LimitFlags（NULL 句柄 = 当前进程的 Job）。"""
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                        ("WriteOperationCount", ctypes.c_ulonglong),
                        ("OtherOperationCount", ctypes.c_ulonglong),
                        ("ReadTransferCount", ctypes.c_ulonglong),
                        ("WriteTransferCount", ctypes.c_ulonglong),
                        ("OtherTransferCount", ctypes.c_ulonglong)]

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD,
                                                ctypes.POINTER(wintypes.DWORD)]
        k.QueryInformationJobObject.restype = wintypes.BOOL
        info = EXT()
        ret = wintypes.DWORD(0)
        if not k.QueryInformationJobObject(None, 9, ctypes.byref(info),
                                           ctypes.sizeof(info), ctypes.byref(ret)):
            return 0
        return int(info.BasicLimitInformation.LimitFlags)
    except Exception:
        return 0


def restricted(flags):
    """0x2000 KILL_ON_JOB_CLOSE 且不允许 breakaway 才算致命 Job。"""
    return bool(flags & 0x2000) and not bool(flags & 0x0800) and not bool(flags & 0x1000)


def _read(name):
    p = os.path.join(DATA, name)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _mutex_alive(name):
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.OpenMutexW.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenMutexW(0x00100000, 0, name)
    if h:
        k.CloseHandle(h)
        return True
    return False


def status():
    """三层中介的实时位置 + 最近一次启动落地结果。只读，不改任何状态。"""
    f = job_limit_flags()
    g = _read("guardian_state.json") or {}
    l = _read("launcher_state.json") or {}
    res = _read("launch_result.json") or {}
    layers = {
        "backend": {"pid": os.getpid(), "limit_flags": f,
                    "restricted": restricted(f)},
        "guardian": {"pid": g.get("pid"), "limit_flags": g.get("limit_flags"),
                     "restricted": g.get("restricted"),
                     "mutex_alive": _mutex_alive("Local\\ShirokoGuardian")},
        "launcher": {"pid": l.get("pid"), "limit_flags": l.get("limit_flags"),
                     "restricted": l.get("restricted"),
                     "mutex_alive": _mutex_alive("Local\\ShirokoLauncher"),
                     "state_age_s": round(time.time() - os.path.getmtime(
                         os.path.join(DATA, "launcher_state.json")), 1)
                     if os.path.isfile(os.path.join(DATA, "launcher_state.json"))
                     else None},
    }
    healthy = all(v.get("restricted") is False for v in layers.values())
    return {
        "ok": True,
        "model": "白毛中介层：登录会话常驻守护/后端/启动代理代执行请求，不改系统底层",
        "note": "Job 是内核对象，用户态无法取消；中介必须自己站在 Job 外。"
                "中介不再需要用户干预，掉进致命 Job 会自动迁出。",
        "healthy": healthy,
        "layers": layers,
        "last_launch": {"time": res.get("time"), "total": res.get("total"),
                        "stable": res.get("stable"),
                        "items": res.get("items")},
        # v2.48：管家自评——累计唤起次数、成功率、平均耗时与最近 10 次明细
        "launch_stats": _read("launch_stats.json") or {"runs": 0},
    }
