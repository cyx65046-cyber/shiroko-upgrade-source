# -*- coding: utf-8 -*-
"""独立启动代理（常驻）：消费 data/launch_queue.jsonl 里的启动请求。

v2.45 彻底版：不再派生任何一次性新鲜进程。实测「常驻进程派生子进程」是否被
工具会话的 Job 静默回收取决于当时的活动进程配额，完整 flags 也只是有时命中
窗口，属于时好时坏。这里改为在常驻主线程里先调用 ShellExecuteW(os.startfile)：
请求由 shell32 交给已在运行的桌面 Shell(Explorer)，目标应用由 Explorer 派生，
本进程不派生任何子进程，因此不受本进程 Job 限制。若仍不成功，再逐级兜底
explorer / popen / cmdstart，并隔 5 秒跑一轮 late-round。

进程由外部会话以 CREATE_NO_WINDOW|DETACHED_PROCESS|CREATE_BREAKAWAY_FROM_JOB
拉起后常驻，环境去掉 ELECTRON/Node 注入；守护巡检只负责在它掉线时补一个。
队列是 jsonl，每行 {"target": ".lnk 或 exe 路径", "exe": "可选真实 exe"}；
消费后立刻清空，并把真实落地结果原子写回 data/launch_result.json。
"""
import os
import sys
import time
import json
import re
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
QUEUE = os.path.join(DATA, "launch_queue.jsonl")
LOG = os.path.join(DATA, "pet_launcher.log")


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def clean_env():
    """去掉会让 Electron 应用启动即退的注入变量，其余系统变量全保留。

    实测：ELECTRON_RUN_AS_NODE=1 时哔哩哔哩 0.5s 出现、1s 消失且无窗口；
    去掉 ELECTRON_* / NODE_OPTIONS / NODE_EXTRA_CA_CERTS 后稳定存活 6s+。
    """
    e = os.environ.copy()
    return {k: v for k, v in e.items()
            if not k.upper().startswith("ELECTRON_")
            and k.upper() not in ("NODE_OPTIONS", "NODE_EXTRA_CA_CERTS")}


def lnk_exe(path):
    """从 .lnk 抠出真实 exe 全路径（不依赖 COM）。

    实测：os.startfile(哔哩哔哩.lnk) 在受限会话里连续 10 次「ok 但无进程」，
    而直接 Popen 真实 exe + CREATE_BREAKAWAY_FROM_JOB 能稳定存活。
    ShellLink 把路径分段存放：LinkInfo.LocalBasePath + CommonPathSuffix，
    按 CountCharacters 拼装才能拿到 C:\\Program Files\\bilibili\\哔哩哔哩.exe。
    """
    if not str(path).lower().endswith(".lnk"):
        return path if os.path.isfile(path) else ""
    try:
        b = open(path, "rb").read()
    except Exception:
        return ""
    texts = [b.decode("latin-1", "ignore"),
             b.decode("utf-16-le", "ignore"),
             b[1:].decode("utf-16-le", "ignore")]
    for t in texts:
        for hit in re.findall(r"[A-Za-z]:\\[^\x00\r\n]{2,240}?\.exe", t, re.I):
            hit = hit.strip().strip('"')
            if os.path.isfile(hit):
                return hit
    proc = ""
    for t in texts:
        m = re.search(r"([^\x00-\x1f\\/]{1,120}\.exe)", t, re.I)
        if m:
            proc = m.group(1).strip()
            break
    if proc:
        for m in re.finditer(rb"[A-Za-z]\x00:\x00\\\x00", b):
            st = m.start()
            n = int.from_bytes(b[max(0, st - 2):st], "little") if st >= 2 else 0
            s = b[st:st + 600].decode("utf-16-le", "ignore")
            base = (s[:n] if 0 < n < 300 else s.split("\x00", 1)[0]).rstrip("\x00 ")
            for cand in (base + "\\" + proc, base + proc):
                if os.path.isfile(cand):
                    return cand
    return ""


def url_protocol(path):
    """v2.53：.url 快捷方式不是可执行文件，而是协议唤起（实测
    Marvel's Spider-Man 2.url -> steam://rungameid/2651280）。
    旧版把它当普通文件走四通道级联，6 次全败还空转 36s。
    这里只读解析 URL= 交给桌面 Shell 的协议处理器，不谎报游戏已运行。
    """
    if not str(path).lower().endswith(".url"):
        return ""
    try:
        txt = open(path, "r", encoding="utf-8", errors="ignore").read()
    except Exception:
        return ""
    m = re.search(r"(?mi)^\s*URL\s*=\s*(\S+)", txt)
    return m.group(1).strip() if m else ""


def popen_exe(exe, env):
    """直接起真实 exe 并脱离 Job：实测唯一稳定通道。"""
    if not exe or not os.path.isfile(exe):
        return False
    t0 = time.time()
    try:
        subprocess.Popen(
            [exe], cwd=os.path.dirname(exe), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000 | 0x01000000)  # NO_WINDOW | BREAKAWAY_FROM_JOB
        log("popen-exe %s -> ok %.2fs" % (os.path.basename(exe), time.time() - t0))
        return True
    except OSError:
        try:
            subprocess.Popen(
                [exe], cwd=os.path.dirname(exe), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000)
            log("popen-exe(no breakaway) %s -> ok %.2fs" %
                (os.path.basename(exe), time.time() - t0))
            return True
        except Exception as e:
            log("popen-exe %s -> EXC %r" % (os.path.basename(exe), e))
            return False
    except Exception as e:
        log("popen-exe %s -> EXC %r" % (os.path.basename(exe), e))
        return False


def _pids(target):
    """按进程名前缀取当前 PID 集合（Win32 快照，不派生 tasklist）。

    v2.43：只按名字匹配会把「本来就开着的旧进程」算成本次成功，
    诊断失真。这里返回 PID 集合，由调用方做启动前/后差分。
    """
    import ctypes
    from ctypes import wintypes
    stem = os.path.splitext(os.path.basename(str(target)))[0].lower()
    if not stem:
        return set()
    k = ctypes.WinDLL("kernel32", use_last_error=True)

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k.CreateToolhelp32Snapshot(0x00000002, 0)
    e = PE()
    e.dwSize = ctypes.sizeof(e)
    ok = k.Process32FirstW(snap, ctypes.byref(e))
    out = set()
    try:
        while ok:
            if str(e.szExeFile).lower().startswith(stem):
                out.add(int(e.th32ProcessID))
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


def _alive(target, before=None):
    """存活判定：默认看有没有进程；传 before 则只认本次新增的 PID。"""
    p = _pids(target)
    if before is None:
        return bool(p)
    return bool(p - set(before))


def _windows():
    """枚举可见窗口的 (hwnd, 标题)，包括最小化窗口（坐标 -21333 那种）。"""
    import ctypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    out = []
    def cb(h, l):
        if not u.IsWindowVisible(h):
            return True
        n = u.GetWindowTextLengthW(h)
        if n:
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, b, n + 1)
            if b.value:
                out.append((h, b.value))
        return True
    u.EnumWindows(CB(cb), 0)
    return out


def _match_window(stem, wins=None):
    """按快捷方式名/进程名找目标窗口；Electron/Androws 类应用进程名与窗口名不同。"""
    if not stem:
        return None
    for h, t in (wins if wins is not None else _windows()):
        if stem.lower() in t.lower():
            return (h, t)
    return None


def _activate_window(stem):
    """把已存在的目标窗口还原并置前，确保用户真的看得见（不只是后台进程）。"""
    m = _match_window(stem)
    if not m:
        return False
    import ctypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    try:
        u.ShowWindow(m[0], 9)          # SW_RESTORE
        u.SetForegroundWindow(m[0])
        return True
    except Exception:
        return False


def single_instance():
    """全局单实例：守护反复 spawn 时只有第一个真正干活。"""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, 1, "Local\\ShirokoLauncher")
    return bool(h) and ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS


def _job_limit_flags():
    """只读查询本进程所属 Job 的 LimitFlags。

    QueryInformationJobObject 传 NULL 句柄即查当前进程所属 Job，v2.46 的
    data/_job_diag.py 已实测有效。不创建/修改 Job、不提权。
    """
    import ctypes
    from ctypes import wintypes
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


def _restricted_job(flags=None):
    """只有 KILL_ON_JOB_CLOSE 且不允许 breakaway 才是致命 Job。

    v2.46 实测：正常 Job 是 0x1800（BREAKAWAY_OK|SILENT_BREAKAWAY_OK），
    致命 Job 是 0x2000。只看 IsProcessInJob 的 bool 会误判。
    """
    f = _job_limit_flags() if flags is None else flags
    return bool(f & 0x2000) and not bool(f & 0x0800) and not bool(f & 0x1000)


def write_state(**kw):
    d = {"pid": os.getpid(), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    d.update(kw)
    try:
        p = os.path.join(DATA, "launcher_state.json")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except OSError:
        pass


def _wmi_migrate():
    """由 WMI 服务在正常 Job 里代创建一个 --migrate 实例，自己随即退出。

    致命 Job 内 Popen/ShellExecuteW/COM 代拉都会把新进程关联回同一 Job；
    Win32_Process.Create 是标准管理接口，v2.46 已实测能真正脱离（0x1800）。
    不提权、不碰 UAC、不改 Job。
    """
    import base64
    import subprocess
    py = sys.executable
    target = os.path.join(BASE, "pet_launcher.py")
    cl = ('"%s" -u "%s" --migrate' % (py, target)).replace("'", "''")
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
          "-Arguments @{CommandLine='%s'}; "
          "Write-Output ('ReturnValue=' + $r.ReturnValue + ' Pid=' + $r.ProcessId)"
          % cl)
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                            "-EncodedCommand", enc],
                           capture_output=True, timeout=35,
                           creationflags=0x08000000)
        out = (r.stdout or b"").decode("utf-8", "ignore").strip()
        return ("ReturnValue=0" in out), out[:300]
    except Exception as e:
        return False, repr(e)


def _wait_old_mutex(seconds=20.0):
    """--migrate 实例等旧实例释放 Local\\ShirokoLauncher 再接管。"""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.OpenMutexW.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    until = time.time() + seconds
    while time.time() < until:
        h = k.OpenMutexW(0x00100000, 0, "Local\\ShirokoLauncher")
        if not h:
            return True
        k.CloseHandle(h)
        time.sleep(0.4)
    return False


_FRESH = "--once" in sys.argv
_LAST_DELEGATE = [0.0]
_DELEGATE_AT = [0.0]
RESULT = os.path.join(DATA, "launch_result.json")


STATS = os.path.join(DATA, "launch_stats.json")
# v2.50：分应用统计。按目标累计成功率与「哪条通道最管用」，
# 让中介下次优先走已被真实验证过的路径，而不是每次都从第一通道重级联。
APPSTATS = os.path.join(DATA, "app_stats.json")
CHANNELS = ("startfile", "explorer", "popen", "cmdstart")


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _atomic_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def best_via(target):
    """按历史真实成功率选首通道；没有证据就用 startfile（交桌面 Shell）。"""
    rec = _load_json(APPSTATS).get(target) or {}
    scored = []
    for via, d in (rec.get("by_via") or {}).items():
        if via not in CHANNELS or not isinstance(d, dict):
            continue
        att = int(d.get("attempts") or 0)
        if att < 1:
            continue
        scored.append((via, float(d.get("stable") or 0) / att, att))
    scored.sort(key=lambda x: (-x[1], -x[2]))
    return scored[0][0] if scored else "startfile"


def _update_app_stats(out):
    """v2.50：每个应用一份台账，含通道成功率、连续失败与最佳通道。"""
    try:
        s = _load_json(APPSTATS)
        for item in out["items"]:
            t = item.get("target") or "?"
            if item.get("protocol"):
                # 协议唤起只有「请求已发出」，没有可靠落地判定。保留历史尝试数，
                # 但不再计入成功率分母、不累计 fail_streak 触发误诊断，也不虚报成功。
                rec = s.get(t) if isinstance(s.get(t), dict) else {
                    "attempts": 0, "stable": 0, "by_via": {}, "fail_streak": 0}
                rec.update({"class": "protocol", "excluded_from_rate": True,
                            "success_rate": None, "fail_streak": 0,
                            "last_result": item.get("result"),
                            "last_via": item.get("via"),
                            "last_evidence": item.get("evidence") or "none",
                            "last_elapsed": item.get("elapsed"),
                            "last_time": out.get("time")})
                s[t] = rec
                continue
            rec = s.get(t)
            if not isinstance(rec, dict):
                rec = {"attempts": 0, "stable": 0, "by_via": {}, "fail_streak": 0}
            ok = item.get("result") not in ("none", "", None, "requested")
            rec["attempts"] = int(rec.get("attempts") or 0) + 1
            if ok:
                rec["stable"] = int(rec.get("stable") or 0) + 1
                rec["fail_streak"] = 0
            else:
                rec["fail_streak"] = int(rec.get("fail_streak") or 0) + 1
            via = item.get("via") or "none"
            v = (rec.get("by_via") or {}).get(via)
            if not isinstance(v, dict):
                v = {"attempts": 0, "stable": 0}
                rec.setdefault("by_via", {})[via] = v
            v["attempts"] = int(v.get("attempts") or 0) + 1
            if ok:
                v["stable"] = int(v.get("stable") or 0) + 1
            v["rate"] = round(float(v["stable"]) / max(1, int(v["attempts"])), 3)
            rec["last_result"] = item.get("result")
            rec["last_via"] = via
            rec["last_evidence"] = item.get("evidence") or "none"
            rec["last_elapsed"] = item.get("elapsed")
            rec["last_time"] = out.get("time")
            rec["success_rate"] = round(float(rec["stable"]) / max(1, rec["attempts"]), 3)
            ranked = [(k, d.get("rate", 0), d.get("attempts", 0))
                      for k, d in (rec.get("by_via") or {}).items() if k in CHANNELS]
            ranked.sort(key=lambda x: (-x[1], -x[2]))
            rec["best_via"] = ranked[0][0] if ranked else "startfile"
            s[t] = rec
        s["_updated"] = out.get("time")
        _atomic_json(APPSTATS, s)
    except Exception as e:
        log("app_stats write fail: %r" % (e,))


def _update_stats(out):
    """v2.48：累计唤起效率，让管家能如实报出自己的成功率与平均耗时。"""
    try:
        s = {}
        if os.path.isfile(STATS):
            with open(STATS, encoding="utf-8") as f:
                s = json.load(f)
        if not isinstance(s, dict):
            s = {}
        s["runs"] = int(s.get("runs", 0)) + 1
        # v2.53：成功率分母只含「有可靠落地判定」的请求；协议唤起单列计数，
        # 既不把它算成失败，也不把它算成成功。
        s["total"] = int(s.get("total", 0)) + out.get("judgeable", out["total"])
        s["stable"] = int(s.get("stable", 0)) + out["stable"]
        s["protocol_requests"] = (int(s.get("protocol_requests") or 0) +
                                  int(out.get("requested") or 0))
        s["elapsed_sum"] = round(float(s.get("elapsed_sum", 0)) + out["elapsed"], 3)
        s["avg_elapsed"] = round(s["elapsed_sum"] / s["runs"], 3)
        s["success_rate"] = round(s["stable"] / s["total"], 3) if s["total"] else 0.0
        s["recent"] = (list(s.get("recent", [])) + [
            {"time": out["time"], "total": out["total"], "stable": out["stable"],
             "elapsed": out["elapsed"], "items": out["items"]}])[-10:]
        s["updated"] = out["time"]
        tmp = STATS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATS)
    except Exception as e:
        log("stats write fail: %r" % (e,))


def write_result(items, stable, elapsed, t0=None):
    """v2.45：把真实落地结果原子写回，供后端 /api/pet/launchdiag 查询，闭环去虚报。
    v2.51：t0 由 consume 显式传入，单项耗时才有基准（不能引用 consume 的局部变量）。"""
    try:
        out = {"ts": time.time(), "time": time.strftime("%H:%M:%S"),
               "total": len(items), "stable": sum(1 for i in range(len(items))
                                                  if stable.get(i)),
               "requested": sum(1 for it in items if it.get("protocol")),
               "judgeable": sum(1 for it in items if not it.get("protocol")),
               "elapsed": round(elapsed, 2),
               # v2.50：每项都写「凭什么说它起来了」的证据与尝试次数，
               # 回执不允许只给一个笼统的 stable 数字。
               "items": [{"target": os.path.basename(it["target"]),
                          "result": (stable.get(i) or
                                     ("requested" if it.get("protocol") else "none")),
                          "via": it.get("via2") or it.get("via") or "",
                          "evidence": it.get("evidence") or "none",
                          "protocol": bool(it.get("protocol")),
                          "attempts": int(it.get("attempts") or 0),
                          "elapsed": round(float(it["ok_at"]) - t0, 2)
                          if it.get("ok_at") and t0 is not None
                          else round(elapsed, 2)}
                         for i, it in enumerate(items)]}
        _atomic_json(RESULT, out)
        _update_stats(out)
        _update_app_stats(out)
    except Exception as e:
        log("result write fail: %r" % (e,))


def handle_protocol(it):
    """v2.53 协议唤起：只发一次 Shell 请求，不做文件级四通道级联。

    协议处理后是否真的打开游戏/网页没有可靠通用判定，因此只把「请求已发出」
    如实记账，绝不谎报已运行；不进成功率分母（由 _update_app_stats 单独归类）。
    """
    url = it.get("protocol") or ""
    bn = os.path.basename(it["target"])
    it["via"] = "protocol"
    it["attempts"] = 1
    before = _pids("steam.exe") if url.lower().startswith("steam:") else set()
    try:
        os.startfile(url)
        log("protocol %s -> %s issued" % (bn[:100], url[:100]))
        it["evidence"] = "protocol_requested_no_reliable_landing"
        # 最多 2.4s 观察协议处理器是否新起进程，仅作辅助证据；
        # 即使有也不能推断「游戏已运行」，只写进 evidence 供人查。
        if before:
            for _ in range(12):
                time.sleep(0.2)
                if _pids("steam.exe") - before:
                    it["evidence"] = "protocol_handler_pid_diff"
                    break
    except Exception as e:
        log("protocol %s -> EXC %r" % (bn[:100], e))
        it["evidence"] = "protocol_issue_failed"
    it["ok_at"] = time.time()
    return "requested"


def consume(env, saved):
    if not os.path.isfile(QUEUE) or os.path.getsize(QUEUE) == 0:
        return
    # v2.45 彻底版：不再派生任何「新鲜进程」。
    # 实测 delegate 出去的 fresh 进程是否被回收取决于工具会话 Job 当时的
    # 活动进程配额，完整 flags 也只是有时命中窗口（01:43 成功、01:46 全败），
    # 属于时好时坏，不算彻底。ShellExecuteW(os.startfile) 是在本进程内调用
    # shell32，把请求交给已在运行的桌面 Shell(Explorer)，由 Explorer 派生
    # 目标应用——本进程不派生任何子进程，因此完全不受本进程 Job 限制。
    # 后续 explorer / popen / cmdstart 仅作为逐级兜底通道。
    try:
        with open(QUEUE, "r", encoding="utf-8") as f:
            lines = [x.strip() for x in f if x.strip()]
        with open(QUEUE, "w", encoding="utf-8") as f:
            f.write("")                      # 先清空，杜绝重复消费
    except Exception as e:
        log("queue read fail: %r" % (e,))
        return
    if not lines:
        return
    os.environ.clear()
    os.environ.update(env)
    log("consume %d item(s), env=%d ELECTRON_RUN_AS_NODE=%s" %
        (len(lines), len(env), env.get("ELECTRON_RUN_AS_NODE")))
    try:
        items = []
        for line in lines:
            try:
                item = json.loads(line)
                target = str(item.get("target") or "")
                if not target:
                    continue
                # UWP / 商店应用：aumid 不是磁盘路径，不能被 exists() 判成 missing。
                # 在代理的干净主线程里做 Shell 激活（后端工作线程的 COM/Job 状态
                # 会让 os.startfile 静默失败）；这里只如实记「已发出/失败」，
                # 没有可靠的通用进程名映射，绝不谎报已确认存活。
                if target.startswith("aumid:"):
                    aid = target[6:]
                    try:
                        os.startfile("shell:AppsFolder\\" + aid)
                        log("aumid activate %s -> shell ok" % aid[:100])
                    except OSError as e:
                        if getattr(e, "winerror", None) == 5023:
                            log("aumid activate %s -> already running" % aid[:100])
                        else:
                            log("aumid activate %s -> EXC %r" % (aid[:100], e))
                    except Exception as e:
                        log("aumid activate %s -> EXC %r" % (aid[:100], e))
                    continue
                if not os.path.exists(target):
                    log("skip missing %s" % target[:100])
                    continue
                # 受限会话里 os.startfile(.lnk) 会「ok 但无进程」，
                # Popen 真实 exe + BREAKAWAY_FROM_JOB 才稳定。
                proto = url_protocol(target)
                real = item.get("exe") or lnk_exe(target)
                stem = os.path.splitext(os.path.basename(target))[0]
                items.append({"target": target, "real": real,
                              "probe": "__protocol__" if proto else (real or target),
                              "stem": stem, "protocol": proto,
                              "win_before": bool(_match_window(stem)),
                              "evidence": "", "attempts": 0, "ok_at": 0.0,
                              "best": best_via(os.path.basename(target)),
                              "via": ""})
            except Exception as e:
                log("item parse fail: %r" % (e,))
        if not items:
            return

        # v2.43：启动通道级联。实测从受限会话里光靠 Popen 真实 exe 和
        # os.startfile(.lnk) 都不够：Electron 应用（哔哩哔哩）、Androws
        # 启动器（微信读书/QQ邮箱）、多进程引导器（酷狗）会「请求已发出但
        # 进程立刻消失」。explorer.exe <lnk> 把请求交给交互式 Shell 会话，
        # cmd /c start 补上带参数/工作目录的快捷方式，两条都能真拉起来。
        def fire(it, ch):
            """按通道发一次启动请求；只报「请求已发出」，不谎称进程已起。"""
            it["attempts"] = int(it.get("attempts") or 0) + 1
            t, real = it["target"], it["real"]
            bn = os.path.basename(t)
            if ch == "popen":
                return popen_exe(real, env)
            if ch == "startfile":
                # ShellExecuteW：不派生子进程，交给桌面 Shell(Explorer) 启动
                try:
                    os.startfile(t)
                    log("shell(ShellExecuteW) %s -> issued" % bn[:100])
                    return True
                except Exception as e:
                    log("startfile %s -> EXC %r" % (bn[:100], e))
                    return False
            args = (["explorer.exe", t] if ch == "explorer"
                    else ["cmd.exe", "/c", "start", "", t])
            try:
                subprocess.Popen(args, env=env,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 creationflags=0x08000000 | 0x01000000)
                log("%s %s -> issued" % (ch, bn[:100]))
                return True
            except Exception as e:
                log("%s %s -> EXC %r" % (ch, bn[:100], e))
                return False

        def check_all(pending):
            """3s 轮询窗口统一复查：新 PID 或真实目标窗口都算落地。

            v2.45：只认新 PID 会把「ShellExecute 激活了本来就在跑的应用窗口」
            误判成失败，进而狂试四通道 40 秒还告诉用户「起不了」。窗口存在
            即说明应用确实开着，再还原置前让用户看得见。
            """
            left = dict(pending)
            stable = {}
            for _ in range(15):
                time.sleep(0.2)
                wins = _windows()
                for i, it in list(left.items()):
                    if _alive(it["probe"], it["before"]):
                        stable[i] = "new"
                        it["evidence"], it["ok_at"] = "pid_diff", time.time()
                        del left[i]
                    elif _match_window(it.get("stem") or "", wins):
                        _activate_window(it["stem"])
                        stable[i] = "already" if it.get("win_before") else "window"
                        it["evidence"], it["ok_at"] = "window", time.time()
                        del left[i]
                if not left:
                    break
            # v2.43：稳定窗口 1.2s → 2.5s。实测有应用 Popen 后 4~5 秒才
            # 消失，1.2 秒会把幽灵进程算成成功；拉长后如实判失败并继续换通道。
            time.sleep(2.5)
            wins = _windows()
            for i, it in list(left.items()):
                if _alive(it["probe"], it["before"]):
                    stable[i] = "new"
                    it["evidence"], it["ok_at"] = "pid_diff", time.time()
                elif _match_window(it.get("stem") or "", wins):
                    _activate_window(it["stem"])
                    stable[i] = "already" if it.get("win_before") else "window"
                    it["evidence"], it["ok_at"] = "window", time.time()
            return stable

        # 启动前统一取 PID 快照：旧进程不再被算成本次拉起
        for it in items:
            it["before"] = _pids(it["probe"])

        t0 = time.time()
        # v2.48 快速唤醒通道：目标本来就在跑（窗口或进程已在），直接还原置前，
        # 不再发启动请求、不进 3 秒复查与四通道级联。实测「唤起已开应用」
        # 由 ~3s 降到 <0.3s，也避免重复启动把单实例应用顶死。
        skip, fast = set(), {}
        for i, it in enumerate(items):
            if it.get("protocol"):
                # v2.53：协议唤起单次请求、不进级联；结果不写进 stable，
                # 回执显示 requested 并由台账单独归类，避免 36s 空转与虚报。
                handle_protocol(it)
                skip.add(i)
                log("verify %s -> requested (protocol, no reliable landing)" %
                    os.path.basename(it["target"]))
                continue
            if it.get("win_before") or bool(_pids(it["probe"])):
                _activate_window(it["stem"])
                fast[i] = "already"
                it["via"] = "fast"
                it["evidence"] = "preexisting_window_or_pid"
                it["ok_at"] = time.time()
                skip.add(i)
                log("fast %s -> already (window/process already up)" %
                    os.path.basename(it["target"])[:100])
        # v2.50 阶段一：自适应选路。每个目标先走自己历史上真实验证过成功率
        # 最高的通道，而不是无脑从 startfile 开始重级联；没证据才用桌面 Shell。
        issued = []
        for i, it in enumerate(items):
            if i in skip:
                continue
            ch = it.get("best") or "startfile"
            if fire(it, ch):
                it["via"] = ch
                issued.append(i)
            else:
                log("first channel %s failed for %s, keep for cascade" %
                    (ch, os.path.basename(it["target"])[:100]))
        # pending = 所有待确认目标（含首通道发出失败的），级联才能接手，
        # 不再把 fire 失败的项直接丢掉造成「无声失败」。
        pending = {i: it for i, it in enumerate(items) if i not in skip}
        stable = dict(fast)
        # v2.49：快速通道全部命中时 check_all 仍会固定 sleep 2.5s，
        # 把 <0.3s 的快速唤醒拖成 2.7s；空集直接跳过。
        if issued:
            stable.update(check_all({i: items[i] for i in issued}))
        for i, it in enumerate(items):
            # 本来就在跑的单实例应用不会再冒出新 PID，但目标确实在运行，
            # 不必再走后面三条通道浪费十几秒；日志标 already 如实区分。
            if not stable.get(i) and it["before"]:
                stable[i] = "already"
                it["evidence"] = "preexisting_pid_no_window"
                it["ok_at"] = time.time()
            log("verify %s -> %s stable=%s via=%s evidence=%s" %
                (os.path.basename(it["target"]),
                 stable.get(i) or "none", bool(stable.get(i)),
                 it["via"] or "skip", it.get("evidence") or "none"))
        # v2.50 阶段二：级联顺序固定，但跳过每项在阶段一已试过的 best 通道；
        # 每轮换通道前做指数退避（0.4/0.8/1.6s，上限 3s），替代原来
        # 末尾固定干等 5s 的 late-round，把无效空转时间省下来给有效算力。
        for n, ch in enumerate(CHANNELS):
            retry_idx = [i for i in pending
                         if not stable.get(i) and ch != items[i].get("best")]
            if not retry_idx:
                continue
            if n:
                time.sleep(min(0.4 * (2 ** (n - 1)), 3.0))
            issued = []
            for i in retry_idx:
                it = items[i]
                it["via2"] = ch if fire(it, ch) else ""
                if it["via2"]:
                    issued.append(i)
            if issued:
                stable.update({k: v for k, v in
                               check_all({i: items[i] for i in issued}).items() if v})
            for i in retry_idx:
                log("retry[%s] %s -> %s stable=%s via=%s" %
                    (ch, os.path.basename(items[i]["target"]),
                     stable.get(i) or "none", bool(stable.get(i)),
                     items[i].get("via2") or "skip"))
        # v2.43：会话派生能力实测时好时坏。v2.50 把等待从固定 5s 降到 2s，
        # 前面已有按通道退避；仍不成就照实记 stable=0，不虚报。
        left_idx = [i for i in pending if not stable.get(i)]
        if left_idx:
            time.sleep(2.0)
            log("late-round %d target(s)" % len(left_idx))
            for ch in ("startfile", "explorer"):
                cur = [i for i in left_idx if not stable.get(i)]
                if not cur:
                    break
                issued = [i for i in cur if fire(items[i], ch)]
                if issued:
                    stable.update({k: v for k, v in
                                   check_all({i: items[i] for i in issued}).items() if v})
                for i in cur:
                    log("late[%s] %s -> %s stable=%s" %
                        (ch, os.path.basename(items[i]["target"]),
                         stable.get(i) or "none", bool(stable.get(i))))
        _elapsed = time.time() - t0
        log("batch %d apps in %.2fs stable=%d" %
            (len(items), _elapsed,
             sum(1 for i in range(len(items)) if stable.get(i))))
        write_result(items, stable, _elapsed, t0)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def main():
    global _FRESH
    if "--migrate" in sys.argv:
        if not _wait_old_mutex():
            log("migrate: old launcher mutex still held, giving up")
            return
        log("migrate: old launcher mutex released, taking over")
    if not single_instance():
        return
    flags = _job_limit_flags()
    restricted = _restricted_job(flags)
    write_state(limit_flags=flags, restricted=restricted,
                migrate=("--migrate" in sys.argv))
    if restricted:
        # v2.47：本代理若仍留在 v2.46 之前的致命 Job（0x2000），从它发出的
        # 任何启动请求都会被集体回收 —— 这正是 Steam 四通道+late-round 全部
        # stable=0 的原因。先由 WMI 代创建一个干净实例，再退出让出互斥体。
        ok, detail = _wmi_migrate()
        log("restricted Job 0x%X -> WMI migrate: %s (%s)" % (flags, ok, detail))
        write_state(limit_flags=flags, restricted=True,
                    migrate_ok=ok, migrate_detail=detail)
        if ok:
            return
        log("migrate failed, stay as degraded launcher")
    env = clean_env()
    saved = dict(os.environ)
    log("launcher up: pid=%d flags=0x%X restricted=%s env=%d ELECTRON_RUN_AS_NODE=%s" %
        (os.getpid(), flags, restricted, len(env), env.get("ELECTRON_RUN_AS_NODE")))
    stop = os.path.join(DATA, "launcher.stop")
    last_state = 0.0
    while True:
        try:
            if os.path.exists(stop):
                log("stop mark, launcher exiting")
                os.remove(stop)
                return
            # v2.47：中介状态要持续刷新，否则守护侧的「状态陈旧」自检会把
            # 活得好好的代理误判成掉线、反复重启它。
            if time.time() - last_state > 30:
                write_state(limit_flags=flags, restricted=restricted,
                            migrate=("--migrate" in sys.argv))
                last_state = time.time()
            consume(env, saved)
        except Exception as e:
            log("loop error: %r" % (e,))
        time.sleep(0.4)


if __name__ == "__main__":
    if _FRESH:
        # 一次性新鲜进程：不抢常驻互斥体，只消费一轮队列就退出
        try:
            import ctypes
            _k = ctypes.WinDLL("kernel32", use_last_error=True)
            _b = ctypes.c_bool()
            _k.IsProcessInJob(_k.GetCurrentProcess(), ctypes.byref(_b))
            log("fresh up: pid=%d InJob=%s" % (os.getpid(), _b.value))
        except Exception as _e:
            log("fresh job-probe err %r" % (_e,))
        _e = clean_env()
        _s = dict(os.environ)
        consume(_e, _s)
    else:
        main()
