# -*- coding: utf-8 -*-
"""白毛酱 · 受控本体升级（v2.41）

给白毛补上「接收新代码并升级自己」的能力，但把边界钉死：

  - 升级包只从本机投放目录 data/upgrade_packages/<包名>/ 读取，不联网、不下载、
    不提权、不碰 UAC、不改注册表、不重启任何进程；
  - 每个包必须有 manifest.json，列出文件名与 SHA-256；只允许白名单内的
    本体文件与 pet_*.py 新模块，拒绝路径穿越和任意路径写入；
  - 应用前做语法预检与哈希全量校验，先备份到 data/upgrade_backups/，
    写后逐文件复验；任何一步失败自动整体回滚，绝不谎称升级成功；
  - 支持一键回滚到升级前状态，全部动作写进 upgrade_history.json 供核对。

如实边界：这不是「AI 自己写自己」的递归自举，也没有新模型、没有沙箱、
没有自动重启。版本切换真正生效仍依赖原有守护/启动链路，本模块只负责
「安全地把新代码落到本体」这一步，并在需要时如实说明「代码已就位，
下次拉起才生效」。
"""
import hashlib
import json
import os
import re
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
PKG = os.path.join(DATA, "upgrade_packages")
BAK = os.path.join(DATA, "upgrade_backups")
HIST = os.path.join(DATA, "upgrade_history.json")
INST_MANIFEST = os.path.join(DATA, "install_manifest.json")

MAX_FILES = 40
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
NEW_MODULE_RE = re.compile(r"^pet_[a-z0-9_]+\.py$")
OK_EXT = {".py", ".html", ".json", ".cmd"}

# 本体已知文件（与 installer.py 的 ROOT_FILES 对齐，只收文本类代码/页面）
KNOWN = {
    "server.py", "pet.py", "guardian.py", "白毛酱桌宠.py", "pet_guard.py",
    "qq_bot.py", "pet_ear.py", "pet_voice.py", "pet_knowledge.py",
    "pet_knowledge_more.py", "pet_knowledge_extra.py", "pet_upload.py",
    "pet_coder.py", "pet_runner.py", "pet_upgrader.py", "pet_desktop.py",
    "pet_art.py", "pet_pron_index.py", "pet_selfcheck.py", "pet_battery.py",
    "pet_antivirus.py", "pet_anti360.py", "pet_privacy.py", "anti360_admin.py",
    "pet_aec.py", "pet_voiceprint.py", "pet_finder.py", "pet_owner.py",
    "pet_compute.py", "pet_wake.py", "pet_agent.py", "pet_launcher.py",
    "pet_bootstrap.py", "pet_broker.py", "pet_autonomy.py", "pet_github.py",
    "installer.py", "uninstall.py", "index.html", "白毛酱桌宠.html",
    "火影3000分决策速查台.html", "火影3000分语音陪练.html", "耳机定位.html",
    "admin_finish.cmd", "360防御-管理员一键收尾.cmd",
}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _history():
    h = _load_json(HIST, [])
    return h if isinstance(h, list) else []


def _record(kind, **kw):
    h = _history()
    h.append(dict(at=_now(), kind=kind, **kw))
    _save_json(HIST, h[-60:])


def current_version():
    m = _load_json(INST_MANIFEST, {})
    return str(m.get("version") or "未知")


def applied_version():
    """当前生效版本：回滚成功后回到安装清单的版本，不残留已撤销的升级号。"""
    for x in reversed(_history()):
        if x.get("kind") == "rollback" and x.get("ok"):
            return current_version()
        if x.get("kind") == "apply" and x.get("ok"):
            return str(x.get("version") or current_version())
    return current_version()


def _pkg_dir(name):
    if not name or not isinstance(name, str):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", name):
        return None
    d = os.path.join(PKG, name)
    if os.path.commonpath([os.path.abspath(d), os.path.abspath(PKG)]) != os.path.abspath(PKG):
        return None
    return d if os.path.isdir(d) else None


def _safe_name(name):
    if not isinstance(name, str) or not name or len(name) > 80:
        return False
    if "/" in name or "\\" in name or ":" in name or ".." in name:
        return False
    ext = os.path.splitext(name)[1].lower()
    if ext not in OK_EXT:
        return False
    return name in KNOWN or bool(NEW_MODULE_RE.fullmatch(name))


def _read_manifest(pkg_dir):
    mf = os.path.join(pkg_dir, "manifest.json")
    m = _load_json(mf, None)
    if not isinstance(m, dict):
        return None, "缺少 manifest.json 或格式不对"
    files = m.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        return None, "manifest.files 必须是 1~%d 项的文件→SHA256 映射" % MAX_FILES
    for n, h in files.items():
        if not _safe_name(n):
            return None, "文件名不在允许范围：%s" % n
        if not isinstance(h, str) or not SHA_RE.fullmatch(h):
            return None, "%s 的 SHA256 格式不对" % n
    return m, ""


def verify(pkg_dir, m):
    """全量静态校验：存在性、大小、哈希、Python 语法。返回 (检查明细, 错误)。"""
    rows, total = [], 0
    for name, want in m["files"].items():
        p = os.path.join(pkg_dir, name)
        if not os.path.isfile(p):
            return rows, "缺少文件：%s" % name
        b = open(p, "rb").read()
        total += len(b)
        if len(b) > MAX_FILE_BYTES:
            return rows, "%s 超过单文件上限" % name
        got = _sha(b).lower()
        if got != want.lower():
            return rows, "%s 哈希不匹配（期望 %s… 实际 %s…）" % (name, want[:12], got[:12])
        if name.endswith(".py"):
            try:
                compile(b.decode("utf-8"), name, "exec")
            except Exception as e:
                return rows, "%s 语法检查没过：%s" % (name, str(e)[:120])
        elif name.endswith(".html"):
            t = b.decode("utf-8", "replace")
            if len(t) < 200 or "<" not in t:
                return rows, "%s 不像完整的页面文件" % name
        cur = os.path.join(BASE, name)
        rows.append({"name": name, "sha": got, "bytes": len(b),
                     "exists": os.path.isfile(cur),
                     "changed": (not os.path.isfile(cur)) or _sha(open(cur, "rb").read()) != got})
    if total > MAX_TOTAL_BYTES:
        return rows, "升级包总体积超过上限"
    return rows, ""


def packages():
    """列出投放目录里可用的升级包（含是否通过校验）。"""
    out = []
    os.makedirs(PKG, exist_ok=True)
    for name in sorted(os.listdir(PKG)):
        d = _pkg_dir(name)
        if not d:
            continue
        m, err = _read_manifest(d)
        if not m:
            out.append({"name": name, "ready": False, "reason": err})
            continue
        rows, verr = verify(d, m)
        out.append({"name": name, "ready": not verr, "reason": verr,
                    "version": str(m.get("version") or "未标注"),
                    "note": str(m.get("note") or "")[:200],
                    "files": len(rows), "changed": sum(1 for r in rows if r["changed"])})
    return out


def plan(name):
    d = _pkg_dir(name)
    if not d:
        return {"ok": False, "error": "没找到这个升级包：%s" % name}
    m, err = _read_manifest(d)
    if not m:
        return {"ok": False, "error": err}
    rows, verr = verify(d, m)
    if verr:
        return {"ok": False, "error": verr}
    return {"ok": True, "pkg": name, "version": str(m.get("version") or "未标注"),
            "note": str(m.get("note") or ""), "current": applied_version(),
            "files": rows, "changed": [r["name"] for r in rows if r["changed"]],
            "policy": policy()}


def _backup(rows, tag):
    os.makedirs(BAK, exist_ok=True)
    bd = os.path.join(BAK, "%s_%s" % (time.strftime("%Y%m%d-%H%M%S"), tag))
    os.makedirs(bd, exist_ok=False)
    meta = []
    for r in rows:
        src, dst = os.path.join(BASE, r["name"]), os.path.join(bd, r["name"])
        if os.path.isfile(src):
            b = open(src, "rb").read()
            with open(dst, "wb") as f:
                f.write(b)
            meta.append({"name": r["name"], "existed": True, "sha": _sha(b)})
        else:
            meta.append({"name": r["name"], "existed": False, "sha": ""})
    _save_json(os.path.join(bd, "backup.json"), {"at": _now(), "tag": tag, "items": meta})
    return bd


def rollback(backup_dir=None):
    """回滚到某次备份；不传则用最近一次。新增文件会删掉，原有文件原样恢复。"""
    os.makedirs(BAK, exist_ok=True)
    if not backup_dir:
        ds = sorted(x for x in os.listdir(BAK)
                    if os.path.isfile(os.path.join(BAK, x, "backup.json")))
        if not ds:
            return {"ok": False, "error": "没有可回滚的备份"}
        backup_dir = os.path.join(BAK, ds[-1])
    else:
        backup_dir = os.path.join(BAK, os.path.basename(backup_dir))
    meta = _load_json(os.path.join(backup_dir, "backup.json"), None)
    if not isinstance(meta, dict) or not meta.get("items"):
        return {"ok": False, "error": "备份元数据损坏，拒绝回滚"}
    restored, failed = [], []
    for it in meta["items"]:
        n = it.get("name", "")
        if not _safe_name(n):
            failed.append(n + "(不在白名单)")
            continue
        src, dst = os.path.join(backup_dir, n), os.path.join(BASE, n)
        try:
            if it.get("existed") and os.path.isfile(src):
                b = open(src, "rb").read()
                _atomic_write(dst, b)
                if _sha(open(dst, "rb").read()) != _sha(b):
                    raise RuntimeError("写后复验不一致")
            elif os.path.isfile(dst):
                os.remove(dst)
            restored.append(n)
        except Exception as e:
            failed.append("%s(%s)" % (n, str(e)[:60]))
    ok = not failed
    _record("rollback", ok=ok, backup=os.path.basename(backup_dir),
            restored=restored, failed=failed)
    return {"ok": ok, "backup": os.path.basename(backup_dir),
            "restored": restored, "failed": failed,
            "error": "" if ok else "回滚有失败项：" + ", ".join(failed)}


def _atomic_write(dst, b):
    fd, tmp = __import__("tempfile").mkstemp(dir=os.path.dirname(dst),
                                             prefix="." + os.path.basename(dst) + ".tmp.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def apply(name, confirm=False):
    """把升级包落到本体。confirm 必须为真，防止误触；失败自动整体回滚。"""
    if not confirm:
        return {"ok": False, "error": "需要显式确认（confirm=true）才会改动本体，先用 plan 看清单"}
    p = plan(name)
    if not p.get("ok"):
        return p
    d = _pkg_dir(name)
    rows = p["files"]
    if not p["changed"]:
        _record("apply", ok=True, pkg=name, version=p["version"],
                changed=[], note="内容与本体一致，无需改动")
        return {"ok": True, "no_change": True, "version": p["version"],
                "changed": [], "message": "内容与现有一致，没有改动文件"}
    bd = _backup([r for r in rows if r["changed"]], name)
    done = []
    try:
        for r in rows:
            if not r["changed"]:
                continue
            b = open(os.path.join(d, r["name"]), "rb").read()
            _atomic_write(os.path.join(BASE, r["name"]), b)
            if _sha(open(os.path.join(BASE, r["name"]), "rb").read()).lower() != r["sha"]:
                raise RuntimeError("%s 写后复验不一致" % r["name"])
            done.append(r["name"])
    except Exception as e:
        rb = rollback(bd)
        _record("apply", ok=False, pkg=name, version=p["version"],
                changed=done, error=str(e)[:200], rollback=rb.get("ok"))
        return {"ok": False, "error": "升级中断：%s；已自动回滚=%s" %
                (str(e)[:160], rb.get("ok")), "backup": os.path.basename(bd),
                "rollback": rb}
    _record("apply", ok=True, pkg=name, version=p["version"],
            changed=done, backup=os.path.basename(bd),
            note="代码已就位，进程重启后生效")
    return {"ok": True, "pkg": name, "version": p["version"], "changed": done,
            "backup": os.path.basename(bd),
            "message": "已安全写入 %d 个文件并复验通过；运行中的进程仍用旧代码，下次拉起才生效" % len(done)}


def policy():
    # no_network 指「本模块」只读本机投放目录、不发起任何网络请求；
    # v2.42 起 GitHub 获取由独立的 pet_github 完成，且只写投放目录，不进本模块的应用链路。
    return {"no_network": True, "network_fetch_separate": "pet_github",
            "no_elevation": True, "no_process_restart": True,
            "whitelist_only": True, "sha256_required": True,
            "syntax_precheck": True, "backup_before_write": True,
            "auto_rollback_on_failure": True, "explicit_confirm": True,
            "pkg_dir": PKG, "backup_dir": BAK}


def status():
    h = _history()
    return {"ok": True, "version": applied_version(),
            "manifest_version": current_version(),
            "packages": packages(), "backups": sorted(
                x for x in os.listdir(BAK) if os.path.isfile(os.path.join(BAK, x, "backup.json"))
            )[-8:] if os.path.isdir(BAK) else [],
            "last": h[-5:], "history_count": len(h), "policy": policy()}
