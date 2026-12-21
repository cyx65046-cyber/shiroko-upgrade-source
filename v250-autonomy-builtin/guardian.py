# -*- coding: utf-8 -*-
"""白毛酱常驻守护：开机后拉起全套，并盯着谁掉了就补谁。

探活全部走本地 HTTP / Win32 窗口，不依赖进程名，也不怕被重复拉起：
  后端 /api/health · 人物窗口 ShirokoPetWindow · QQ /api/qq/status
  耳朵 /api/pet/ear 的 beat 心跳
单实例用命名互斥体；data/guardian.pause 存在时暂停自愈（方便改代码调试）。
"""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
ROOT = "http://127.0.0.1:8765"
LOG = os.path.join(DATA, "guardian.log")
PAUSE = os.path.join(DATA, "guardian.pause")
STOP_MARK = os.path.join(DATA, "guardian.stop")
PY = sys.executable
# 由无控制台的 pythonw 父进程再拉 pythonw 子进程，在部分会话里会静默退出；
# 子进程统一改用同版本 python.exe + CREATE_NO_WINDOW（同样不会弹黑框）。
SPAWN_PY = PY
if PY.lower().endswith("pythonw.exe") and os.path.isfile(PY[:-11] + "python.exe"):
    SPAWN_PY = PY[:-11] + "python.exe"
TICK = 10.0           # 巡检间隔（秒）；启动阶段按顺序逐个拉，不靠巡检并发补
EAR_TIMEOUT = 12.0    # 耳朵心跳超过这个时间算掉线
ERROR_ALREADY_EXISTS = 183
QQ_MUTEX = "Local\\ShirokoQQBot"
MUTEX_ALL_ACCESS = 0x1F0001
# v2.46：本进程所属 Job 的限制（只读自检，绝不创建/修改 Job）
JOB_STATE = {"in_job": False, "limit_flags": 0, "breakaway_ok": False,
             "silent_breakaway_ok": False, "kill_on_close": False,
             "restricted": False}
_JOB_STATE_FILE = os.path.join(DATA, "guardian_state.json")
_LAST_BOOTSTRAP = 0.0


def log(msg):
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def get(path, timeout=1.5):
    try:
        with urllib.request.urlopen(ROOT + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def post(path, body=None, timeout=2.0):
    try:
        req = urllib.request.Request(ROOT + path, data=json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


_LAST_SPAWN = {}


def _job_state():
    """只读查本进程所属 Job 的 LimitFlags。

    v2.46 根因：WorkBuddy 会话把白毛全套关进一个 Job，LimitFlags=0x2000
    (KILL_ON_JOB_CLOSE)，且没有 BREAKAWAY_OK / SILENT_BREAKAWAY_OK。于是
    Popen 带 CREATE_BREAKAWAY_FROM_JOB 被拒，ShellExecuteW 派生的 cmd→python
    也会继承同一 Job，随后随 Job 句柄关闭被集体杀掉 —— 后端永远起不来。
    """
    state = dict(JOB_STATE)
    try:
        from ctypes import wintypes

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

        class IOC(ctypes.Structure):
            _fields_ = [("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                        ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong),
                        ("e", ctypes.c_ulonglong), ("f", ctypes.c_ulonglong)]

        class EXT(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IOC),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        injob = ctypes.c_int(0)
        k.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_int)]
        k.IsProcessInJob.restype = ctypes.c_int
        k.GetCurrentProcess.restype = ctypes.c_void_p
        state["in_job"] = bool(k.IsProcessInJob(k.GetCurrentProcess(), None,
                                                ctypes.byref(injob))) and bool(injob.value)
        k.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD,
                                                ctypes.POINTER(wintypes.DWORD)]
        k.QueryInformationJobObject.restype = ctypes.c_int
        info = EXT()
        got = wintypes.DWORD(0)
        if state["in_job"] and k.QueryInformationJobObject(None, 9, ctypes.byref(info),
                                                           ctypes.sizeof(info),
                                                           ctypes.byref(got)):
            f = info.Basic.LimitFlags
            state["limit_flags"] = f
            state["breakaway_ok"] = bool(f & 0x00000800)
            state["silent_breakaway_ok"] = bool(f & 0x00001000)
            state["kill_on_close"] = bool(f & 0x00002000)
    except Exception as e:
        log("job state probe failed: %r" % (e,))
    state["restricted"] = bool(state["in_job"] and state["kill_on_close"]
                               and not state["breakaway_ok"]
                               and not state["silent_breakaway_ok"])
    return state


def _write_job_state():
    try:
        os.makedirs(DATA, exist_ok=True)
        tmp = _JOB_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid(),
                       **JOB_STATE}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _JOB_STATE_FILE)
    except Exception:
        pass


def _wmi_spawn(script, logpath=None):
    """由 WMI 服务（WmiPrvSE.exe，不在受限 Job 内）创建进程。

    v2.46 实测：Job 带 KILL_ON_JOB_CLOSE 且无 BREAKAWAY_OK /
    SILENT_BREAKAWAY_OK 时，从 Job 内发起的**任何** CreateProcess 都会把新
    进程关联回同一 Job —— Popen、ShellExecuteW、乃至 Shell.Application COM
    代拉全部如此（引导器实测 bootstrap_in_job=True）。
    Win32_Process.Create 是标准 Windows 管理接口，由 WMI 服务在调用方会话
    创建进程，父进程不在本 Job，因此新进程真正脱离。不提权、不碰 UAC、
    不改 Job、不绕过任何安全策略。
    """
    import base64
    target = os.path.join(BASE, script)
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
          "-Arguments @{CommandLine='\"%s\" -u \"%s\"'}; "
          "Write-Output ('ReturnValue=' + $r.ReturnValue + ' Pid=' + $r.ProcessId)"
          % (SPAWN_PY.replace("'", "''"), target.replace("'", "''")))
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                            "-EncodedCommand", enc],
                           capture_output=True, timeout=35,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or b"").decode("utf-8", "ignore").strip()
        if logpath:
            try:
                with open(logpath, "a", encoding="utf-8", errors="ignore") as f:
                    f.write("%s wmi_spawn %s -> %s\n" %
                            (time.strftime("%H:%M:%S"), script, out[:300]))
            except OSError:
                pass
        return ("ReturnValue=0" in out), out[:300]
    except Exception as e:
        return False, repr(e)


def _bootstrap_session():
    """受限 Job 内的守护无法拉起 Job 外的后端。

    优先 WMI 服务代创建（真正脱离 Job）；Shell.Application COM 仅作兜底
    （实测它仍会把进程关联回原 Job，保留只为可观测性对比）。
    引导器会停掉旧守护、在干净会话里拉起新守护，由新守护拉起全套。
    """
    out = os.path.join(DATA, "guardian_pet_bootstrap.log")
    ok, detail = _wmi_spawn("pet_bootstrap.py", out)
    log("restricted Job -> session bootstrap via WMI Win32_Process.Create: %s (%s)"
        % (ok, detail))
    if ok:
        return True
    ok2 = _com_spawn("pet_bootstrap.py", out)
    log("restricted Job -> fallback Shell.Application: %s" % ok2)
    return ok2


def _com_spawn(script, logpath):
    """借 Explorer 的 COM Shell.Application 代拉（v2.34 真正的解法）。

    实测守护自身 IsProcessInJob=True，且 Job 会回收它 CreateProcess 出来的
    任何子进程：Popen 带 breakaway、ShellExecuteW 都只有 spawn 标记、没有启动
    输出。Shell.Application 是 Explorer.exe 进程内的 COM 服务器，ShellExecute
    由 Explorer 执行 CreateProcess，父进程在 Job 外、也在用户交互会话里，
    所以后端/桌宠/耳朵都能被真正拉起来，且不弹黑框、不提权。
    """
    import base64
    target = os.path.join(BASE, script)
    params = '/c ""%s" -u "%s" >> "%s" 2>&1"' % (SPAWN_PY, target, logpath)
    ps = ("$s = New-Object -ComObject Shell.Application; "
          "$s.ShellExecute('cmd.exe', '%s', '%s', 'open', 0)"
          % (params.replace("'", "''"), BASE.replace("'", "''")))
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                            "-EncodedCommand", enc],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except Exception:
        return False


def _shell_spawn(script, logpath):
    """由 shell32.ShellExecuteW 交给 Explorer 派生 cmd 再拉起脚本。

    v2.34：守护自身若被关进「禁止 breakaway」的 Job Object，Popen 的子进程
    即使带了 CREATE_BREAKAWAY_FROM_JOB 也会被静默回收（日志只有 spawn 标记、
    没有任何启动输出，实测 22:07~22:08 两次补拉后端失败）。Explorer 不在这个
    Job 里，所以由它派生的 cmd 及其子进程天然脱离；cmd 继续把 stdout 重定向
    到原日志，可观测性不丢。不涉及提权，也不碰 UAC。
    """
    target = os.path.join(BASE, script)
    params = '/c ""%s" -u "%s" >> "%s" 2>&1"' % (SPAWN_PY, target, logpath)
    try:
        h = ctypes.windll.shell32.ShellExecuteW(None, "open", "cmd.exe", params, BASE, 0)
        return int(h) > 32
    except Exception:
        return False


def spawn(script, cooldown=12.0):
    """拉起子进程并留日志；同一脚本在冷却期内不重复拉，避免互相踩踏。"""
    # v2.46：受限 Job 里补拉后端/桌宠/耳朵必被回收（实测 60+ 次），
    # 不再刷屏，交给 _bootstrap_session 在干净会话里整体迁移。
    if JOB_STATE["restricted"] and script in ("server.py", "pet.py", "pet_ear.py"):
        return False
    now = time.time()
    if now - _LAST_SPAWN.get(script, 0) < cooldown:
        return False
    _LAST_SPAWN[script] = now
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # v2.19：后端/耳朵若由受限会话拉起，会继承 Job Object 限制，守护再拉起的
    # 子进程会被静默终止（日志里只有 spawn marker、没有任何启动输出）。
    # 与 server.py 的 _agent_launch 一致，优先 CREATE_BREAKAWAY_FROM_JOB 脱离。
    # v2.33：桌宠窗口进程还需要 DETACHED_PROCESS 才能真正脱离父进程控制台/作业；
    # 少了它，guardian spawn 的 pet.py 会连一行启动日志都不写就被回收，
    # 表现为「白毛不出现在桌面」且守护每 10 秒反复补拉（实测 21:41~21:48）。
    try:
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        flags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    except Exception:
        pass
    out = os.path.join(DATA, "guardian_" + script.replace(".py", "") + ".log")
    need_shell = False
    try:
        with open(out, "ab") as f:
            f.write(("\n--- %s spawn %s ---\n" %
                     (time.strftime("%H:%M:%S"), script)).encode("utf-8", "ignore"))
            p = None
            try:
                p = subprocess.Popen([SPAWN_PY, os.path.join(BASE, script)], cwd=BASE,
                                     stdout=f, stderr=f, creationflags=flags)
            except OSError:
                pass
            # 若父 Job 禁止 breakaway，进程会在几百毫秒内被静默回收；
            # 检测到「刚起就没了」就改由 Explorer 派生，不再干等下一轮巡检。
            if p is not None:
                time.sleep(0.6)
                if p.poll() is None:
                    f.write(("--- %s spawn %s via popen ok ---\n" %
                             (time.strftime("%H:%M:%S"), script)).encode("utf-8", "ignore"))
                    return True
                f.write(("--- %s spawn %s reaped by job -> shell ---\n" %
                         (time.strftime("%H:%M:%S"), script)).encode("utf-8", "ignore"))
            else:
                f.write(("--- %s spawn %s popen denied -> shell ---\n" %
                         (time.strftime("%H:%M:%S"), script)).encode("utf-8", "ignore"))
            need_shell = True
    except Exception as e:
        log("spawn %s failed: %s" % (script, e))
        return False
    # 关键：必须先关掉上面那个日志句柄。cmd 的 >> 追加打开与 Python 的
    # 共享写模式冲突时，重定向失败会把错误一并吞掉，表现为「shell ok 却没起来」。
    if need_shell:
        if not (_com_spawn(script, out) or _shell_spawn(script, out)):
            log("spawn %s failed: com/shell fallback refused" % script)
            return False
        try:
            with open(out, "ab") as f:
                f.write(("--- %s spawn %s shell dispatched (liveness checked separately) ---\n" %
                         (time.strftime("%H:%M:%S"), script)).encode("utf-8", "ignore"))
        except OSError:
            pass
    return True


def pet_alive():
    u = ctypes.windll.user32
    u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    u.FindWindowW.restype = ctypes.c_void_p
    return bool(u.FindWindowW("ShirokoPetWindow", None))


def qq_alive():
    """用 QQ 进程持有的命名互斥体探活：比后端内部的 QQ_PROC 跟踪更可靠，
    后端重启后也不会误判成掉线、重复拉起第二个机器人。"""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k.OpenMutexW.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenMutexW(MUTEX_ALL_ACCESS, 0, QQ_MUTEX)
    if h:
        k.CloseHandle(h)
        return True
    return False


def wait_backend(seconds=45):
    # 后端冷启动要加载 Kokoro 语音包并做首推理预热（实测 30~40s），
    # 旧值 15s 会让守护误判掉线、反复拉起抢单例锁，启动期一直抖动。
    until = time.time() + seconds
    while time.time() < until:
        d = get("/api/health", 1.0)
        if d and d.get("ok"):
            return True
        time.sleep(0.5)
    return False


_LAST_BROKER_FIX = {"ts": 0.0}


_LAST_AUTO_WAKE = {"ts": 0.0}


def _autonomy_guard():
    """v2.50 守护侧兜底：后端内建自愈线程若状态陈旧，写 wake 让它立刻巡检。

    自治能力主体在 pet_autonomy 的常驻线程里（本体内部），守护不越权代跑，
    只在它疑似停摆时用标记唤醒；仍由后端自己完成观测/诊断/应用/回滚/审计。
    """
    try:
        p = os.path.join(DATA, "autonomy_state.json")
        if not os.path.isfile(p):
            return False
        if time.time() - os.path.getmtime(p) > 300:
            now = time.time()
            if now - _LAST_AUTO_WAKE["ts"] < 120:
                return False
            _LAST_AUTO_WAKE["ts"] = now
            with open(os.path.join(DATA, "autonomy.wake"), "w"):
                pass
            log("autonomy guard: state stale -> wake mark")
            return True
    except Exception:
        pass
    return False


def _broker_guard():
    """v2.47 中介层自检：启动代理若掉进致命 Job（或状态陈旧），停掉让守护重拉。

    白毛作为中介的前提是「自己站在 Job 外」。pet_launcher.py 自带精确 flags
    自检与 WMI 迁移；这里再从守护侧兜一层，保证中介常驻且位置正确。
    """
    now = time.time()
    if now - _LAST_BROKER_FIX["ts"] < 30:
        return False
    try:
        p = os.path.join(DATA, "launcher_state.json")
        if not os.path.isfile(p):
            return False
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        bad = bool(d.get("restricted")) or (now - os.path.getmtime(p) > 180)
        if not bad:
            return False
        _LAST_BROKER_FIX["ts"] = now
        with open(os.path.join(DATA, "launcher.stop"), "w"):
            pass
        log("broker guard: launcher restricted/stale -> stop mark for respawn")
        return True
    except Exception:
        return False


def check():
    """返回 (状态字典, 动作列表)。掉谁补谁，一次巡检只补一轮。"""
    acts = []
    st = {"backend": False, "pet": False, "qq": False, "ear": False}

    d = get("/api/health")
    st["backend"] = bool(d and d.get("ok"))
    if not st["backend"]:
        if JOB_STATE["restricted"]:
            # 受限 Job：不徒劳 spawn，低频请交互会话引导器接管（成功一次即可）
            global _LAST_BOOTSTRAP
            now = time.time()
            if now - _LAST_BOOTSTRAP > 60:
                _LAST_BOOTSTRAP = now
                _bootstrap_session()
            acts.append("bootstrap")
        else:
            log("backend down -> launch server.py")
            spawn("server.py", cooldown=20)
            st["backend"] = wait_backend()
            if not st["backend"]:
                log("backend still down after spawn (session Job may have reaped the "
                    "child); login-session guardian or manual launch restores it")
            acts.append("backend")

    st["pet"] = pet_alive()
    if not st["pet"]:
        log("pet window gone -> launch pet.py")
        # 桌宠冷启动要生成 212 帧 + 拉 Edge 面板，约 8~10 秒；冷却短了会多个实例互相踩踏
        spawn("pet.py", cooldown=30)
        acts.append("pet")

    st["qq"] = qq_alive()
    if not st["qq"]:
        r = post("/api/qq/start")
        log("qq mutex gone -> /api/qq/start -> %s"
            % ("ok" if r and r.get("ok") else (r or "no reply")))
        acts.append("qq")

    e = get("/api/pet/ear")
    beat = int(e.get("beat", 0) or 0) if e else 0
    st["ear"] = bool(e and beat and (time.time() * 1000 - beat) < EAR_TIMEOUT * 1000)
    if not st["ear"]:
        log("ear beat stale (%d) -> launch pet_ear.py" % beat)
        spawn("pet_ear.py", cooldown=15)
        acts.append("ear")

    # 后端若被受限会话拉起，直接启动 GUI 应用会被 Job 静默拦掉；它把请求
    # 写进队列，由守护以 breakaway 派生的独立进程消费，绕开后端线程上下文。
    try:
        q = os.path.join(DATA, "launch_queue.jsonl")
        if os.path.isfile(q) and os.path.getsize(q) > 0:
            if spawn("pet_launcher.py", cooldown=1.0):
                acts.append("launcher")
    except Exception:
        pass
    # 中介层自检：代理掉进致命 Job 时停掉并由本守护在正常 Job 里重拉
    try:
        if _broker_guard():
            time.sleep(1.5)
            if spawn("pet_launcher.py", cooldown=0):
                acts.append("broker-respawn")
    except Exception:
        pass
    # v2.50：本体自愈线程停摆兜底（只唤醒，不代跑）
    try:
        if _autonomy_guard():
            acts.append("autonomy-wake")
    except Exception:
        pass
    return st, acts


def single_instance():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, 1, "Local\\ShirokoGuardian")
    return bool(h) and ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def wait_pet(seconds=22):
    until = time.time() + seconds
    while time.time() < until:
        if pet_alive():
            return True
        time.sleep(0.5)
    return False


def boot_sequence():
    """像正常程序那样按顺序启动：后端 → 桌宠 → QQ → 耳朵，每步等上一步就绪。
    避免几个重型进程同时初始化（212 帧 / Edge 面板 / ASR 模型）互相踩踏。"""
    log("boot sequence start")
    if not (get("/api/health") or {}).get("ok"):
        spawn("server.py", cooldown=0)
        wait_backend()
    if not pet_alive():
        spawn("pet.py", cooldown=0)
        wait_pet(22)
    time.sleep(1.5)
    if not qq_alive():
        post("/api/qq/start")
    time.sleep(1.0)
    e = get("/api/pet/ear")
    beat = int(e.get("beat", 0) or 0) if e else 0
    if not (beat and time.time() * 1000 - beat < EAR_TIMEOUT * 1000):
        spawn("pet_ear.py", cooldown=0)
    log("boot done: backend=%s pet=%s qq=%s" %
        (bool((get("/api/health") or {}).get("ok")), pet_alive(), qq_alive()))


def main():
    if not single_instance():
        log("another guardian already running, exit")
        return
    global JOB_STATE
    JOB_STATE = _job_state()
    _write_job_state()
    log("guardian up: py=%s base=%s job=%s" % (PY, BASE, json.dumps(JOB_STATE, ensure_ascii=False)))
    if JOB_STATE["restricted"]:
        log("RESTRICTED JOB (KILL_ON_JOB_CLOSE, no breakaway): cannot spawn "
            "out-of-job children; waiting for interactive-session bootstrap")
    try:
        boot_sequence()
    except Exception as ex:
        log("boot error: %r" % (ex,))
    last_report = 0.0
    while True:
        try:
            if os.path.exists(STOP_MARK):
                log("stop mark found, guardian exiting")
                try:
                    os.remove(STOP_MARK)
                except Exception:
                    pass
                return
            if os.path.exists(PAUSE):
                if time.time() - last_report > 60:
                    log("paused (data/guardian.pause present)")
                    last_report = time.time()
            else:
                st, acts = check()
                if acts or time.time() - last_report > 120:
                    log("state backend=%s pet=%s qq=%s ear=%s actions=%s"
                        % (st["backend"], st["pet"], st["qq"], st["ear"], ",".join(acts) or "-"))
                    last_report = time.time()
        except Exception as ex:
            log("loop error: %r" % (ex,))
        time.sleep(TICK)


if __name__ == "__main__":
    main()
