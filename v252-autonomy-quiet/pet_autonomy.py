# -*- coding: utf-8 -*-
"""白毛「受限自愈引擎」（v2.50，内建于本体）。

要解决的问题：让白毛自己发现问题、自己修、自己做代码升级，
而不是每次都由人手动调接口；同时又不能变成「任意写任意代码装进本体」——
那种做法既危险，又会把「声称做了」和「真的做了」混在一起。

答案是一个**受限闭环**：
    观测 observe -> 诊断 diagnose -> 从已签名升级包应用 apply
    -> 写后复验 verify -> 失败自动回滚 rollback -> 全程审计 audit

权限边界见 capabilities()：
  - 不生成任意代码、不改内核/驱动/安全策略、不提权、不重启进程；
  - 只能应用 pet_upgrader 全量校验过的包（白名单 + SHA256 + 语法预检 + 备份）；
  - 核心文件（server.py / guardian.py / 升级器 / 自愈引擎自身）必须人工确认；
  - 每个自主决定都写 data/autonomy_log.json，如实区分 auto / needs_human / failed。

本模块由 server.py 在启动时调用 start_thread() 内建为常驻线程，
不需要外部脚本、不需要人工触发；guardian.py 另有一层 wake 兜底。
"""
import json
import os
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
LOG = os.path.join(DATA, "autonomy_log.json")
STATE = os.path.join(DATA, "autonomy_state.json")
WAKE = os.path.join(DATA, "autonomy.wake")
QUEUE = os.path.join(DATA, "launch_queue.jsonl")
INTERVAL = 90.0

# 允许自主应用的低风险文件。核心文件必须人工 confirm，防止自毁或权限自我扩张。
AUTO_OK = {
    "pet_launcher.py", "pet_broker.py", "pet_art.py", "pet_desktop.py",
    "pet_knowledge.py", "pet_knowledge_more.py", "pet_knowledge_extra.py",
    "pet_pron_index.py", "白毛酱桌宠.py", "index.html", "白毛酱桌宠.html",
}
CORE_FILES = {
    "server.py", "guardian.py", "installer.py", "pet_upgrader.py",
    "pet_autonomy.py", "pet_github.py", "pet_bootstrap.py",
}

_thread = [None]


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except Exception:
        return default


def _atomic(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def capabilities():
    """权限边界：如实说明白毛能自己做什么、绝对不能自己做什么。"""
    return {
        "self_diagnose": True,
        "self_repair_low_risk": True,
        "self_apply_signed_package": True,
        "auto_rollback": True,
        "audit_every_action": True,
        "generate_arbitrary_code": False,
        "self_modify_core_files": False,
        "elevation_or_uac_bypass": False,
        "kernel_driver_or_firmware_write": False,
        "process_restart": False,
        "needs_human": sorted(CORE_FILES),
        "auto_ok_files": sorted(AUTO_OK),
        "rule": "只能从已全量校验的升级包装代码；核心文件与任意代码生成必须人工确认。",
    }


def _audit(entry):
    """审计日志：每次自主决定都留证据，保留最近 200 条。"""
    log = _load(LOG, [])
    entry["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    entry["ts"] = time.time()
    log.append(entry)
    _atomic(LOG, log[-200:])


def write_state(**kw):
    s = _load(STATE, {})
    s.update(kw)
    s["installed"] = True
    s["thread_alive"] = bool(_thread[0] and _thread[0].is_alive())
    s["capabilities"] = capabilities()
    _atomic(STATE, s)
    return s


def observe():
    """只读采集证据，不产生任何副作用。"""
    o = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
         "pid": os.getpid(), "backend_alive": True}
    try:
        import pet_broker
        o["broker"] = pet_broker.status()
    except Exception as e:
        o["broker_error"] = repr(e)
    try:
        import pet_upgrader
        o["upgrade"] = pet_upgrader.status()
    except Exception as e:
        o["upgrade_error"] = repr(e)
    o["app_stats"] = _load(os.path.join(DATA, "app_stats.json"), {})
    o["launch_stats"] = _load(os.path.join(DATA, "launch_stats.json"), {})
    try:
        o["queue_backlog"] = sum(1 for x in open(QUEUE, encoding="utf-8") if x.strip()) \
            if os.path.isfile(QUEUE) else 0
    except Exception:
        o["queue_backlog"] = 0
    o["wake"] = os.path.isfile(WAKE)
    # 本体关键模块只读语法体检：文件坏了要如实报，不能假装没看见
    broken = []
    for name in ("pet_launcher.py", "pet_broker.py", "pet_autonomy.py",
                 "pet_upgrader.py", "guardian.py", "server.py"):
        p = os.path.join(BASE, name)
        if os.path.isfile(p):
            try:
                compile(open(p, "rb").read().decode("utf-8"), name, "exec")
            except Exception as e:
                broken.append("%s: %s" % (name, str(e)[:90]))
    o["syntax_broken"] = broken
    return o


def diagnose(o):
    """证据 -> 已知故障模式 -> 白名单动作。不猜测、不生成任意修复代码。"""
    fs = []
    ch = ((o.get("broker") or {}).get("chain_health") or {})
    for r in ch.get("degraded_reasons") or []:
        if "致命 Job 或位置未知" in r and "launcher" in r:
            fs.append({"id": "launcher_in_restricted_job", "severity": "high",
                       "evidence": r, "action": "migrate_launcher", "risk": "low",
                       "detail": "写 launcher.stop，由正常 Job 的守护重拉"})
        elif "致命 Job 或位置未知" in r:
            fs.append({"id": "layer_in_restricted_job", "severity": "high",
                       "evidence": r, "action": "needs_human", "risk": "high",
                       "detail": "非启动代理层需要交互会话引导，自治引擎不擅自提权"})
        elif "积压" in r:
            fs.append({"id": "queue_backlog", "severity": "low",
                       "evidence": r, "action": "report_only", "risk": "low",
                       "detail": "启动代理会自行消费队列，只记录不干预"})
    def _v(s):
        try:
            return tuple(int(x) for x in str(s).strip().split("."))
        except Exception:
            return ()

    st = _load(STATE, {})
    done = set(st.get("auto_applied") or [])
    cur = _v((o.get("upgrade") or {}).get("version"))
    for p in ((o.get("upgrade") or {}).get("packages") or []):
        name = p.get("name")
        if not (p.get("ready") and p.get("changed") and name and name not in done):
            continue
        # 已应用版本之前的历史包不再每轮重复提请确认（会刷审计日志）。
        # 高于当前版本的新包仍照常进入判定，含核心文件就如实报 needs_human。
        pv = _v(p.get("version"))
        if cur and pv and pv <= cur:
            continue
        fs.append({"id": "package_ready", "severity": "normal", "pkg": name,
                   "evidence": "升级包 %s ready=true, changed=%s 文件" %
                               (name, p.get("changed")),
                   "action": "apply_package", "risk": "conditional",
                   "detail": "仅当全部变更文件在低风险白名单内才自主应用"})
    apps = {k: v for k, v in (o.get("app_stats") or {}).items()
            if isinstance(v, dict) and not k.startswith("_")}
    for k, v in apps.items():
        if int(v.get("fail_streak") or 0) >= 2:
            fs.append({"id": "app_fail_streak", "severity": "normal",
                       "evidence": "%s 连续 %s 次唤起失败" % (k, v.get("fail_streak")),
                       "action": "report_only", "risk": "low",
                       "detail": "如实记账；不擅自重装/改动用户应用"})
    for b in o.get("syntax_broken") or []:
        fs.append({"id": "syntax_broken", "severity": "critical",
                   "evidence": b, "action": "needs_human", "risk": "high",
                   "detail": "本体语法损坏，建议用已有备份 rollback，自治引擎不自我改写"})
    return fs


def _apply_package(name):
    """受控应用：plan -> 白名单判定 -> apply(confirm=True) -> 写后复验 -> 失败回滚。"""
    import pet_upgrader
    p = pet_upgrader.plan(name)
    if not p.get("ok"):
        return False, "plan 未通过：%s" % p.get("error"), "failed"
    changed = list(p.get("changed") or [])
    if not changed:
        _audit({"action": "apply_package", "pkg": name, "ok": True,
                "result": "no_change", "detail": "内容与本体一致"})
        return True, "无需改动", "no_change"
    outside = [f for f in changed if f not in AUTO_OK]
    if outside:
        _audit({"action": "apply_package", "pkg": name, "ok": False,
                "result": "needs_human",
                "detail": "含核心/未授权文件 %s，必须人工 confirm" % outside})
        return False, "需人工确认：%s" % outside, "needs_human"
    r = pet_upgrader.apply(name, confirm=True)
    if not r.get("ok"):
        _audit({"action": "apply_package", "pkg": name, "ok": False,
                "result": "failed", "detail": str(r.get("error"))[:200]})
        return False, str(r.get("error"))[:200], "failed"
    # 写后复验：升级器内部已做 SHA256 复验，这里再独立跑一次语法编译
    bad = []
    for f in r.get("changed") or []:
        fp = os.path.join(BASE, f)
        if f.endswith(".py") and os.path.isfile(fp):
            try:
                compile(open(fp, "rb").read().decode("utf-8"), f, "exec")
            except Exception as e:
                bad.append("%s: %s" % (f, str(e)[:80]))
    if bad:
        rb = pet_upgrader.rollback(r.get("backup") or "")
        _audit({"action": "apply_package", "pkg": name, "ok": False,
                "result": "rolled_back", "detail": "复验失败 %s" % bad,
                "rollback": rb.get("ok")})
        return False, "复验失败已回滚：%s" % bad, "rolled_back"
    _audit({"action": "apply_package", "pkg": name, "ok": True,
            "result": "auto", "changed": r.get("changed"),
            "backup": r.get("backup"), "version": r.get("version"),
            "detail": "白毛自主确认并应用，SHA256/语法/备份/复验全通过"})
    st = _load(STATE, {})
    done = list(st.get("auto_applied") or [])
    if name not in done:
        done.append(name)
    write_state(auto_applied=done[-30:])
    return True, "自主应用成功：%s" % (r.get("changed"),), "auto"


def run_once(auto=True):
    """跑一轮自愈闭环。返回可审计的结果字典，不抛异常。"""
    o = observe()
    fs = diagnose(o)
    results = []
    for f in fs:
        act, res, detail = f["action"], "recorded", f.get("detail") or ""
        try:
            if act == "migrate_launcher":
                with open(os.path.join(DATA, "launcher.stop"), "w"):
                    pass
                res = "auto"
                detail = "已写 launcher.stop，守护将在正常 Job 重拉启动代理"
            elif act == "apply_package" and auto:
                ok, detail, res = _apply_package(f["pkg"])
            elif act == "needs_human":
                res = "needs_human"
            elif act == "report_only":
                res = "report_only"
        except Exception as e:
            res, detail = "failed", repr(e)
        _audit({"action": act, "finding": f["id"], "result": res,
                "severity": f.get("severity"), "evidence": f.get("evidence"),
                "detail": str(detail)[:300], "pkg": f.get("pkg")})
        results.append({"finding": f["id"], "action": act, "result": res,
                        "detail": str(detail)[:200]})
    if os.path.isfile(WAKE):
        try:
            os.remove(WAKE)
        except Exception:
            pass
    st = _load(STATE, {})
    st["last_run"] = o["at"]
    st["runs"] = int(st.get("runs") or 0) + 1
    st["last_findings"] = [f["id"] for f in fs]
    st["last_results"] = results
    st["needs_confirm"] = [f.get("evidence") for f in fs if f["action"] == "needs_human"]
    write_state(**{k: v for k, v in st.items() if k != "capabilities"})
    return {"ok": True, "at": o["at"], "findings": len(fs),
            "results": results, "wake": o["wake"],
            "syntax_broken": o.get("syntax_broken")}


def _loop():
    # 等后端与守护先就绪，避免开机瞬间误判
    time.sleep(8)
    while True:
        try:
            run_once(auto=True)
        except Exception as e:
            _audit({"action": "loop", "result": "failed", "detail": repr(e)})
        wake_at = time.time()
        while time.time() - wake_at < INTERVAL:
            if os.path.isfile(WAKE):
                break
            time.sleep(1.0)


def start_thread():
    """由 server.py 调用：把自愈能力内建为本体常驻线程，无需外部触发。"""
    if _thread[0] and _thread[0].is_alive():
        write_state()
        return False
    t = threading.Thread(target=_loop, name="shiroko-autonomy", daemon=True)
    t.start()
    _thread[0] = t
    write_state(thread_started=time.strftime("%Y-%m-%d %H:%M:%S"),
                interval_s=INTERVAL)
    return True


def status():
    return {"ok": True, "installed": True,
            "thread_alive": bool(_thread[0] and _thread[0].is_alive()),
            "state": _load(STATE, {}), "capabilities": capabilities(),
            "recent": _load(LOG, [])[-10:]}
