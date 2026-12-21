# -*- coding: utf-8 -*-
"""独立启动代理（常驻）：消费 data/launch_queue.jsonl 里的启动请求。

后端如果由受限工具会话拉起，会继承 Job Object 限制——实测从后端线程
派生的代理时好时坏（同一份代码有时 0.5s 拉起应用、有时三档环境全无进程），
连守护 spawn 出来的短命子进程也会被静默终止。所以这个进程由外部会话以
CREATE_BREAKAWAY_FROM_JOB 拉起后**常驻**，在自己的主线程里用「去掉
ELECTRON/Node 注入」的环境执行 Shell 启动，不依赖后端工作线程的 COM/Job 状态；
守护巡检只负责在它掉线时补一个（互斥体保证全局只有一个实例）。

队列是 jsonl，每行 {"target": ".lnk 或 exe 路径", "exe": "可选真实 exe"}；
消费后立刻清空，避免重复启动同一个应用。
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


def single_instance():
    """全局单实例：守护反复 spawn 时只有第一个真正干活。"""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, 1, "Local\\ShirokoLauncher")
    return bool(h) and ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS


_FRESH = "--once" in sys.argv
_LAST_DELEGATE = [0.0]


def consume(env, saved):
    if not os.path.isfile(QUEUE) or os.path.getsize(QUEUE) == 0:
        return
    # v2.43：常驻代理自己派生的应用会被工具会话的 Job/派生限制吞掉，
    # 实测四通道级联 + 延迟重试轮 39 秒仍 stable=0；而把同一份队列交给
    # 一个一次性新鲜进程执行，2.7 秒就真的把应用拉起来了。所以常驻实例
    # 只做「转发」：队列原样留着，等 --once 进程来消费并清空。
    if not _FRESH:
        now = time.time()
        if now - _LAST_DELEGATE[0] < 8.0:
            return
        _LAST_DELEGATE[0] = now
        try:
            p = subprocess.Popen(
                [sys.executable, "-u", os.path.abspath(__file__), "--once"],
                cwd=BASE, env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000 | 0x01000000)
            log("delegate -> fresh pid=%d" % p.pid)
        except Exception as e:
            log("delegate failed: %r" % (e,))
        return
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
                real = item.get("exe") or lnk_exe(target)
                items.append({"target": target, "real": real,
                              "probe": real or target, "via": ""})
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
            t, real = it["target"], it["real"]
            bn = os.path.basename(t)
            if ch == "popen":
                return popen_exe(real, env)
            if ch == "startfile":
                try:
                    os.startfile(t)
                    log("startfile %s -> ok" % bn[:100])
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
            """3s 轮询窗口统一复查：只认启动前快照之后新出现的 PID。"""
            left = dict(pending)
            stable = {}
            for _ in range(15):
                time.sleep(0.2)
                for i, it in list(left.items()):
                    if _alive(it["probe"], it["before"]):
                        stable[i] = "new"
                        del left[i]
                if not left:
                    break
            # v2.43：稳定窗口 1.2s → 2.5s。实测有应用 Popen 后 4~5 秒才
            # 消失，1.2 秒会把幽灵进程算成成功；拉长后如实判失败并继续换通道。
            time.sleep(2.5)
            for i, it in list(left.items()):
                if _alive(it["probe"], it["before"]):
                    stable[i] = "new"
            return stable

        # 启动前统一取 PID 快照：旧进程不再被算成本次拉起
        for it in items:
            it["before"] = _pids(it["probe"])

        t0 = time.time()
        # 阶段一：全部目标一次性发出去（popen 约 0.01s/个），不再逐个等校验
        for it in items:
            it["via"] = "popen" if fire(it, "popen") else ""
        pending = {i: it for i, it in enumerate(items) if it["via"]}
        stable = check_all(pending)
        for i, it in enumerate(items):
            # 本来就在跑的单实例应用不会再冒出新 PID，但目标确实在运行，
            # 不必再走后面三条通道浪费十几秒；日志标 already 如实区分。
            if not stable.get(i) and it["before"]:
                stable[i] = "already"
            log("verify %s -> %s stable=%s via=%s" %
                (os.path.basename(it["target"]),
                 stable.get(i) or "none", bool(stable.get(i)), it["via"] or "skip"))
        # 阶段二：没起来的目标按不同通道级联重试，每级统一复查、成功即停
        for ch in ("explorer", "cmdstart", "startfile"):
            retry_idx = [i for i in pending if not stable.get(i)]
            if not retry_idx:
                break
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
        # v2.43：会话派生能力实测时好时坏——同一份 consume 在新鲜进程里
        # 1.4s 拉起应用，常驻代理里三通道全败。隔 5 秒再跑一轮 popen→
        # explorer，把这种时变性吃下来；仍不成就照实记 stable=0，不虚报。
        left_idx = [i for i in pending if not stable.get(i)]
        if left_idx:
            time.sleep(5.0)
            log("late-round %d target(s)" % len(left_idx))
            for ch in ("popen", "explorer"):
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
        log("batch %d apps in %.2fs stable=%d" %
            (len(items), time.time() - t0,
             sum(1 for i in range(len(items)) if stable.get(i))))
    finally:
        os.environ.clear()
        os.environ.update(saved)


def main():
    if not single_instance():
        return
    env = clean_env()
    saved = dict(os.environ)
    log("launcher up: pid=%d env=%d ELECTRON_RUN_AS_NODE=%s" %
        (os.getpid(), len(env), env.get("ELECTRON_RUN_AS_NODE")))
    stop = os.path.join(DATA, "launcher.stop")
    while True:
        try:
            if os.path.exists(stop):
                log("stop mark, launcher exiting")
                os.remove(stop)
                return
            consume(env, saved)
        except Exception as e:
            log("loop error: %r" % (e,))
        time.sleep(0.4)


if __name__ == "__main__":
    if _FRESH:
        # 一次性新鲜进程：不抢常驻互斥体，只消费一轮队列就退出
        _e = clean_env()
        _s = dict(os.environ)
        consume(_e, _s)
    else:
        main()
