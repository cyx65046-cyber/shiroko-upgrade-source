# -*- coding: utf-8 -*-
"""白毛酱 · GitHub 受控升级源（v2.42）

给「白毛接收新代码」补上一条真实可用的来源：从指定 GitHub 仓库把升级包
拉到本机投放目录，然后**仍然**走 v2.41 那条受控链路（计划 → 显式确认 →
SHA256 → 语法预检 → 备份 → 写后复验 → 失败自动回滚）。

边界钉死，如实说明：
  - 只访问 api.github.com 的 REST contents / git-blobs 接口（本机实测
    api.github.com 与 github.com 可达，raw.githubusercontent.com 超时，
    所以一律走 API 的 base64 内容，不依赖 raw 域名）；
  - 不 git clone、不执行任何远端代码、不读写凭据文件、不提权、不改 UAC、
    不重启进程、不自动 apply；
  - 仓库/路径/分支必须显式配置；文件名沿用 pet_upgrader 的白名单；
    必须有 manifest.json 且文件→SHA256 全量对得上，才允许落盘；
  - 拉取只写 data/upgrade_packages/<包名>/，绝不写本体目录；
    是否应用由用户点「应用升级」决定；
  - token 只从环境变量读取（GITHUB_TOKEN / PET_GITHUB_TOKEN），不落盘、
    不回显；公共仓库无需 token。
"""
import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
PKG = os.path.join(DATA, "upgrade_packages")
CONF = os.path.join(DATA, "github_source.json")
HIST = os.path.join(DATA, "github_fetch_history.json")

# 生产默认固定为 GitHub 官方 API；环境变量仅供本机回环验收使用，会在 status 里如实报告
API_BASE = (os.environ.get("PET_GITHUB_API_BASE") or "https://api.github.com").rstrip("/")
TIMEOUT = 12
UA = "shiroko-deskpet-upgrader/2.42"
MAX_API_BYTES = 8 * 1024 * 1024

REPO_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,80}/[A-Za-z0-9_.\-]{1,100}$")
REF_RE = re.compile(r"^[A-Za-z0-9_.\-/]{1,80}$")
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]{0,160}$")
PKG_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")

DEFAULT_CONF = {"repo": "", "path": "upgrade_packages", "ref": "main", "enabled": True}


class GithubError(Exception):
    pass


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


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


def _conf():
    c = _load_json(CONF, {})
    if not isinstance(c, dict):
        return dict(DEFAULT_CONF)
    out = dict(DEFAULT_CONF)
    for k in ("repo", "path", "ref", "enabled"):
        if k in c:
            out[k] = c[k]
    return out


def _check_conf(c):
    """配置校验：绝不接受 token 等凭据字段落盘。"""
    repo = str(c.get("repo") or "").strip()
    if repo and not REPO_RE.fullmatch(repo):
        return "仓库格式必须是 owner/repo"
    c["repo"] = repo  # 允许清空（= 未配置，所有网络动作会被拒绝）
    p = str(c.get("path") or "").strip("/")
    if not SAFE_PATH_RE.fullmatch(p) or ".." in p or p.startswith("/"):
        return "路径只允许字母数字 _ . - /，且不能含 .."
    c["path"] = p
    r = str(c.get("ref") or "")
    if not REF_RE.fullmatch(r) or ".." in r:
        return "分支/标签格式不对"
    c["enabled"] = bool(c.get("enabled", True))
    return ""


def save_conf(repo, path=None, ref=None, enabled=True):
    c = {"repo": str(repo or "").strip(),
         "path": str(path if path is not None else "upgrade_packages"),
         "ref": str(ref if ref is not None else "main"),
         "enabled": bool(enabled)}
    err = _check_conf(c)
    if err:
        return {"ok": False, "error": err}
    _save_json(CONF, c)
    return {"ok": True, "config": public_conf()}


def public_conf():
    """对外只暴露非敏感配置；token 是否存在用布尔值表示。"""
    c = _conf()
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("PET_GITHUB_TOKEN")
    return {"repo": c["repo"], "path": c["path"], "ref": c["ref"],
            "enabled": c["enabled"], "configured": bool(c["repo"]),
            "api_base": API_BASE, "token_from_env": bool(tok),
            "credential_on_disk": False}


# v2.54：后端进程继承的是启动时刻的代理环境，代理换端口后会被稳定卡在
# SSL UNEXPECTED_EOF（实测后端 3/3 失败、同机独立进程 7/7 成功）。
# 这里按「直连 → 进程继承代理 → curl 系统代理」三级回退，并记录实际通道，
# 让升级源不再被单一进程上下文绑死；所有通道仍然只访问 API_BASE 下的 REST。
LAST_TRANSPORT = "none"
TRANSPORTS = ("direct", "inherited", "curl")


def _curl_get(url, headers, timeout):
    """curl 回退：headers 走 --config - 从 stdin 传，token 不进命令行。"""
    import subprocess
    cfg = ["silent", "show-error", "max-time = %d" % int(timeout),
           'write-out = "\\n__SHIROKO_HTTP__%{http_code}"']
    for k, v in headers.items():
        v = str(v).replace("\\", "\\\\").replace('"', '\\"')
        cfg.append('header = "%s: %s"' % (k, v))
    cfg.append('url = "%s"' % url.replace("\\", "\\\\").replace('"', '\\"'))
    p = subprocess.run(["curl", "--config", "-"], input=("\n".join(cfg) + "\n").encode(),
                       capture_output=True, timeout=timeout + 6,
                       creationflags=0x08000000)
    if p.returncode and not p.stdout:
        raise RuntimeError("curl rc=%s %s" %
                           (p.returncode, (p.stderr or b"").decode("utf-8", "ignore")[:120]))
    out = (p.stdout or b"").decode("utf-8", "replace")
    body, _, code = out.rpartition("\n__SHIROKO_HTTP__")
    if int(code or 0) >= 400:
        raise urllib.error.HTTPError(url, int(code), body[:200], {}, None)
    return body.encode("utf-8"), {}


def _api(sub, conf=None):
    """只请求 API_BASE 下的 GitHub REST 接口，返回 (json, headers)。"""
    global LAST_TRANSPORT
    if not sub.startswith("/"):
        sub = "/" + sub
    url = API_BASE + sub
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": UA,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("PET_GITHUB_TOKEN")
    if tok:
        headers["Authorization"] = "Bearer " + tok
    last = ""
    for tr in TRANSPORTS:
        try:
            if tr == "curl":
                b, hdr = _curl_get(url, headers, TIMEOUT)
            else:
                op = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
                      if tr == "direct" else urllib.request.build_opener())
                req = urllib.request.Request(url, headers=headers)
                with op.open(req, timeout=TIMEOUT) as r:
                    b, hdr = r.read(MAX_API_BYTES), dict(r.headers)
            LAST_TRANSPORT = tr
            return json.loads(b.decode("utf-8")), hdr
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = (e.read(2048).decode("utf-8", "replace") or "")[:300]
            except Exception:
                pass
            raise GithubError("GitHub API 返回 HTTP %s：%s" % (e.code, detail or e.reason))
        except Exception as e:
            last = "%s: %s" % (tr, str(e)[:110])
            continue
    LAST_TRANSPORT = "none"
    raise GithubError("访问 GitHub API 失败（三级通道均失败）：" + last)


def _contents(conf, path):
    sub = "/repos/%s/contents/%s" % (conf["repo"], urllib.parse.quote(path, safe="/"))
    if conf.get("ref"):
        sub += "?ref=" + urllib.parse.quote(conf["ref"], safe="")
    return _api(sub, conf)[0]


def _blob(conf, sha):
    """用 git/blobs 拿 base64 内容：同样只走 api.github.com，绕开不可达的 raw 域名。"""
    obj, _ = _api("/repos/%s/git/blobs/%s" % (conf["repo"], sha), conf)
    if not isinstance(obj, dict):
        raise GithubError("blob 返回格式不对")
    if obj.get("encoding") != "base64" or not isinstance(obj.get("content"), str):
        raise GithubError("blob 缺少 base64 内容（文件可能超过 API 上限）")
    try:
        return base64.b64decode(re.sub(r"\s+", "", obj["content"]), validate=True)
    except Exception as e:
        raise GithubError("blob base64 解码失败：%s" % str(e)[:100])


def check():
    """真实联网自检：测 API 可达性、限额，以及已配置仓库是否可读。不做任何写入。"""
    c = _conf()
    out = {"ok": True, "api_base": API_BASE, "config": public_conf(),
           "checked_at": _now(), "errors": []}
    t0 = time.time()
    try:
        rate, hdr = _api("/rate_limit", c)
        core = (rate.get("resources") or {}).get("core", {}) if isinstance(rate, dict) else {}
        out["api_reachable"] = True
        out["latency_ms"] = int((time.time() - t0) * 1000)
        out["rate_limit"] = {"limit": core.get("limit"), "remaining": core.get("remaining"),
                             "reset": core.get("reset")}
    except GithubError as e:
        out["api_reachable"] = False
        out["errors"].append(str(e))
    if c["repo"]:
        try:
            repo, _ = _api("/repos/" + c["repo"], c)
            out["repo_ok"] = True
            out["default_branch"] = repo.get("default_branch")
            out["private"] = bool(repo.get("private"))
            out["repo_full_name"] = repo.get("full_name")
        except GithubError as e:
            out["repo_ok"] = False
            out["errors"].append("仓库检查：" + str(e))
        try:
            items = _contents(c, c["path"])
            out["path_ok"] = isinstance(items, list)
            out["path_items"] = len(items) if isinstance(items, list) else 0
        except GithubError as e:
            out["path_ok"] = False
            out["errors"].append("升级包目录检查：" + str(e))
    else:
        out["repo_ok"] = False
        out["path_ok"] = False
        out["errors"].append("尚未配置仓库，检查只测了 API 可达性")
    out["transport"] = LAST_TRANSPORT
    out["ok"] = bool(out.get("api_reachable")) and not [
        e for e in out["errors"] if not e.startswith("尚未配置")]
    out["policy"] = policy()
    return out


def list_packages():
    """只读列出远端升级包目录，不下载任何文件内容（manifest 版本会读一次）。"""
    c = _conf()
    if not c["enabled"]:
        return {"ok": False, "error": "升级源已停用"}
    if not c["repo"]:
        return {"ok": False, "error": "还没配置 GitHub 仓库（owner/repo）"}
    try:
        items = _contents(c, c["path"])
    except GithubError as e:
        return {"ok": False, "error": str(e)}
    if not isinstance(items, list):
        return {"ok": False, "error": "配置的路径不是目录：%s" % c["path"]}
    out = []
    for it in items[:30]:
        if not isinstance(it, dict) or it.get("type") != "dir":
            continue
        name = str(it.get("name") or "")
        row = {"name": name, "type": "dir"}
        try:
            sub = _contents(c, c["path"].strip("/") + "/" + name)
            names = [str(x.get("name")) for x in sub] if isinstance(sub, list) else []
            row["files"] = len(names)
            row["has_manifest"] = "manifest.json" in names
            mf = next((x for x in sub if isinstance(x, dict) and x.get("name") == "manifest.json"), None)
            if mf and isinstance(mf.get("content"), str) and mf.get("encoding") == "base64":
                try:
                    m = json.loads(base64.b64decode(re.sub(r"\s+", "", mf["content"])).decode("utf-8"))
                    row["version"] = str(m.get("version") or "未标注")
                    row["note"] = str(m.get("note") or "")[:160]
                except Exception:
                    pass
            elif mf and mf.get("sha"):
                try:
                    m = json.loads(_blob(c, mf["sha"]).decode("utf-8"))
                    row["version"] = str(m.get("version") or "未标注")
                    row["note"] = str(m.get("note") or "")[:160]
                except Exception as e:
                    row["manifest_error"] = str(e)[:120]
        except GithubError as e:
            row["error"] = str(e)[:160]
        out.append(row)
    return {"ok": True, "config": public_conf(), "packages": out, "count": len(out)}


def _record(kind, **kw):
    h = _load_json(HIST, [])
    if not isinstance(h, list):
        h = []
    h.append(dict(at=_now(), kind=kind, **kw))
    _save_json(HIST, h[-60:])


def _hist():
    h = _load_json(HIST, [])
    return h if isinstance(h, list) else []


def _safe_pkg(name):
    return bool(isinstance(name, str) and PKG_NAME_RE.fullmatch(name) and ".." not in name)


def fetch(name, confirm=False):
    """把远端一个升级包安全投放到本机目录；绝不动本体、绝不自动应用。"""
    if not confirm:
        return {"ok": False, "error": "需要显式确认（confirm=true）才会从 GitHub 拉取并写入投放目录"}
    if not _safe_pkg(name):
        return {"ok": False, "error": "包名不合法：%s" % name}
    c = _conf()
    if not c["enabled"]:
        return {"ok": False, "error": "升级源已停用"}
    if not c["repo"]:
        return {"ok": False, "error": "还没配置 GitHub 仓库（owner/repo）"}
    try:
        import pet_upgrader
    except Exception as e:
        return {"ok": False, "error": "升级校验模块未加载：%s" % str(e)[:120]}

    rpath = c["path"].strip("/") + "/" + name
    try:
        items = _contents(c, rpath)
    except GithubError as e:
        return {"ok": False, "error": "读取远端包目录失败：%s" % e}
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "远端不是一个有效的升级包目录：%s" % rpath}
    files = {}
    for it in items[:pet_upgrader.MAX_FILES + 1]:
        if not isinstance(it, dict) or it.get("type") != "file":
            continue
        n = str(it.get("name") or "")
        if n != "manifest.json" and not pet_upgrader._safe_name(n):
            return {"ok": False, "error": "远端含不允许的文件名，拒绝拉取：%s" % n}
        if it.get("size", 0) > pet_upgrader.MAX_FILE_BYTES:
            return {"ok": False, "error": "%s 超过单文件上限" % n}
        sha = str(it.get("sha") or "")
        if not sha:
            return {"ok": False, "error": "%s 没有 blob sha" % n}
        files[n] = sha
    if "manifest.json" not in files:
        return {"ok": False, "error": "远端缺少 manifest.json"}
    if len(files) - 1 > pet_upgrader.MAX_FILES:
        return {"ok": False, "error": "文件数量超过上限"}
    if sum(int(x.get("size", 0)) for x in items if isinstance(x, dict)) > pet_upgrader.MAX_TOTAL_BYTES:
        return {"ok": False, "error": "总体积超过上限"}

    os.makedirs(PKG, exist_ok=True)
    tmp = os.path.join(PKG, ".fetch_%s_%s" % (name, time.strftime("%Y%m%d-%H%M%S")))
    os.makedirs(tmp, exist_ok=False)
    try:
        for n, sha in files.items():
            b = _blob(c, sha)
            if len(b) > pet_upgrader.MAX_FILE_BYTES:
                raise GithubError("%s 下载后超过单文件上限" % n)
            # GitHub 的 blob sha 是 git 对象哈希，不是文件 SHA256；内容仍按 manifest 全量校验
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        m, err = pet_upgrader._read_manifest(tmp)
        if not m:
            raise GithubError("manifest 校验没过：" + err)
        listed = set(m["files"].keys())
        actual = set(files.keys()) - {"manifest.json"}
        if listed != actual:
            raise GithubError("manifest.files 与实际文件不一致（多：%s / 少：%s）" %
                              (sorted(actual - listed)[:4], sorted(listed - actual)[:4]))
        rows, verr = pet_upgrader.verify(tmp, m)
        if verr:
            raise GithubError("升级包静态校验没过：" + verr)
    except Exception as e:
        try:
            import shutil
            shutil.rmtree(tmp)
        except Exception:
            pass
        msg = str(e)[:220]
        _record("fetch", ok=False, pkg=name, repo=c["repo"], error=msg)
        return {"ok": False, "error": "拉取被拒绝（未写入任何正式升级包）：%s" % msg}

    dest = os.path.join(PKG, name)
    if os.path.isdir(dest):
        # 已有同名包：内容一致则视为无需改动；不一致则拒绝悄悄覆盖
        same = True
        for n in files:
            p = os.path.join(dest, n)
            if not os.path.isfile(p):
                same = False
                break
            if hashlib.sha256(open(p, "rb").read()).hexdigest() != \
                    hashlib.sha256(open(os.path.join(tmp, n), "rb").read()).hexdigest():
                same = False
                break
        if same:
            try:
                import shutil
                shutil.rmtree(tmp)
            except Exception:
                pass
            _record("fetch", ok=True, pkg=name, repo=c["repo"], version=str(m.get("version") or ""),
                    files=len(files) - 1, result="already_present")
            return {"ok": True, "already_present": True, "pkg": name,
                    "version": str(m.get("version") or "未标注"),
                    "message": "本机已有内容完全一致的包，没有重复写入；仍需在面板显式确认才会应用"}
        try:
            import shutil
            shutil.rmtree(tmp)
        except Exception:
            pass
        return {"ok": False, "error": "本机已有同名但内容不同的包 %s，拒绝覆盖；请先处理旧包" % name}
    try:
        os.replace(tmp, dest)
    except Exception as e:
        try:
            import shutil
            shutil.rmtree(tmp)
        except Exception:
            pass
        return {"ok": False, "error": "投放目录写入失败：%s" % str(e)[:140]}
    ver = str(m.get("version") or "未标注")
    _record("fetch", ok=True, pkg=name, repo=c["repo"], version=ver,
            files=len(files) - 1, result="fetched", api_base=API_BASE)
    return {"ok": True, "pkg": name, "version": ver, "files": len(files) - 1,
            "changed": [r["name"] for r in rows if r["changed"]],
            "message": "已从 GitHub 拉到本机投放目录并通过全部校验；尚未应用本体，"
                       "请在面板点「升级计划 / 应用升级」显式确认后才会写入"}


def policy():
    return {"api_only": API_BASE, "no_raw_domain": True, "no_git_clone": True,
            "no_remote_code_execution": True, "explicit_repo_config": True,
            "no_credential_on_disk": True, "token_from_env_only": True,
            "no_auto_apply": True, "writes_pkg_dir_only": True,
            "whitelist_only": True, "sha256_required": True,
            "syntax_precheck": True, "manifest_required": True,
            "no_elevation": True, "no_process_restart": True,
            "explicit_confirm": True, "pkg_dir": PKG}


def status():
    h = _hist()
    try:
        import pet_upgrader
        pkgs = pet_upgrader.packages()
    except Exception:
        pkgs = []
    return {"ok": True, "config": public_conf(), "policy": policy(),
            "packages": pkgs, "last": h[-5:], "history_count": len(h)}
