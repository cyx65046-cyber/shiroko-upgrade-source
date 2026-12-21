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


def chain_health():
    """v2.50：主链路健康度。三层位置 + 队列积压 + 回执新鲜度，如实列降级原因。"""
    reasons = []
    layers_ok = True
    g = _read("guardian_state.json") or {}
    l = _read("launcher_state.json") or {}
    flags = {"backend": job_limit_flags(),
             "guardian": g.get("limit_flags"),
             "launcher": l.get("limit_flags")}
    for name, fl in flags.items():
        if not isinstance(fl, int) or fl == 0 or restricted(fl):
            layers_ok = False
            reasons.append("%s 在致命 Job 或位置未知 (flags=%s)" % (name, fl))
    q = os.path.join(DATA, "launch_queue.jsonl")
    backlog = 0
    if os.path.isfile(q):
        try:
            with open(q, encoding="utf-8") as f:
                backlog = sum(1 for x in f if x.strip())
        except Exception:
            pass
    if backlog:
        reasons.append("启动队列积压 %d 项" % backlog)
    rp = os.path.join(DATA, "launch_result.json")
    result_age = round(time.time() - os.path.getmtime(rp), 1) if os.path.isfile(rp) else None
    return {"primary_chain": "local_broker",
            "cloud_role": "sync_and_web_fallback_only",
            "cloud_enabled": False,
            "layers_ok": layers_ok, "queue_backlog": backlog,
            "result_age_s": result_age,
            "degraded_reasons": reasons,
            "healthy": layers_ok and backlog == 0}


def compute_profile():
    """v2.50 算力画像：如实区分「硬件算力」与「有效算力」。

    本地 CPU / 模型不会因为升级包变强，这里绝不报 hardware 提升；
    能提升的只有单位时间内完成的有效任务数：少空转、少级联、自适应选路。
    """
    st = _read("launch_stats.json") or {}
    apps = _read("app_stats.json") or {}
    recs = {k: v for k, v in apps.items()
            if isinstance(v, dict) and not k.startswith("_")}
    fast = sum(1 for r in (st.get("recent") or [])
               if any(i.get("via") == "fast" for i in (r.get("items") or [])))
    return {
        "cpu_count": os.cpu_count(),
        "hardware_changed": False,
        "local_models": ["sherpa-onnx Paraformer ASR", "Kokoro TTS",
                         "KWS / CAM++ / VAD / AEC"],
        "server_model": "ThreadingHTTPServer（每请求一线程）",
        "effective_capacity": {
            "avg_launch_s": st.get("avg_elapsed"),
            "success_rate": st.get("success_rate"),
            "fast_path_batches": fast,
            "recent_batches": len(st.get("recent") or []),
            "apps_tracked": len(recs),
            "judgeable_apps": sum(1 for r in recs.values()
                                  if r.get("class") != "protocol"),
            "protocol_apps": sum(1 for r in recs.values()
                                 if r.get("class") == "protocol"),
            "protocol_requests": st.get("protocol_requests"),
            "adaptive_routing": True,
            "backoff": "0.4/0.8/1.6s capped 3s",
        },
        "note": "算力上限由本机 CPU 与本地模型决定，不能靠升级包变强；"
                "本层只减少无效等待、避免重复级联、按历史成功率选路，"
                "提高单位时间的有效任务数（有效算力），不虚报硬件提升。",
    }


def app_stats_summary():
    """v2.53 覆盖率口径：区分「可判定应用」「协议唤起」「安全边界需人工项」。

    旧版一句「已实测 N / 索引 29 项」会把 6 个不该自动唤起的管理/UAC 脚本
    和 1 个只有协议请求、无可靠落地判定的 .url 混进同一个分母，容易误读成
    「白毛唤起成功率」。这里分类列清楚，不虚报覆盖率也不虚报成功率。
    """
    apps = _read("app_stats.json") or {}
    recs = {k: v for k, v in apps.items()
            if isinstance(v, dict) and not k.startswith("_")}
    inv = _read("app_inventory.json") or {}
    index_n = int(inv.get("index_count") or 29)
    runnable = int(inv.get("runnable_count") or len(recs))
    manual = len(inv.get("requires_user_action") or [])
    proto = sorted(k for k, v in recs.items() if v.get("class") == "protocol")
    judged = sorted(k for k, v in recs.items() if v.get("class") != "protocol")
    weak = sorted(k for k in judged if (recs[k].get("success_rate") or 0) < 1.0)
    ranked = sorted(recs.items(),
                    key=lambda kv: (-int(kv[1].get("attempts") or 0), kv[0]))
    return {"tracked": len(recs),
            "coverage": "已实测 %d / 可唤起 %d；%d 项安全边界需人工；%d 项协议唤起无可靠落地判定" %
                        (len(judged), runnable, manual, len(proto)),
            "coverage_detail": {"index": index_n, "runnable": runnable,
                                "requires_user_action": manual,
                                "judgeable_tested": len(judged),
                                "protocol_only": len(proto), "weak": len(weak)},
            "protocol_apps": proto,
            "weak_apps": weak,
            "apps": [{"target": k, "attempts": v.get("attempts"),
                      "stable": v.get("stable"),
                      "success_rate": v.get("success_rate"),
                      "best_via": v.get("best_via"),
                      "fail_streak": v.get("fail_streak"),
                      "last_evidence": v.get("last_evidence")}
                     for k, v in ranked[:15]],
            "updated": apps.get("_updated")}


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
        # v2.50：主链路地位、健康度、算力画像、分应用台账、自愈状态全部内建
        "architecture": {
            "primary_chain": "local_broker",
            "cloud_role": "sync_and_web_fallback_only",
            "declaration": "本地中介层是唯一主链路；云端只做状态同步与 Web 版兜底，"
                           "不承载本机应用唤起，断网时本地链路仍成立。",
        },
        "chain_health": chain_health(),
        "compute_profile": compute_profile(),
        "app_stats": app_stats_summary(),
        "autonomy": _read("autonomy_state.json") or {"installed": False},
    }
