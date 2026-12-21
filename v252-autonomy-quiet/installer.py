# -*- coding: utf-8 -*-
"""白毛酱 · 桌面管家 安装器（用户级安装，不需要管理员权限）

安装的产物：
  %LOCALAPPDATA%\\Shiroko\\app\\      完整程序与素材（保持原目录结构，data/ 也在其中）
  %LOCALAPPDATA%\\Shiroko\\app\\installer.py / uninstall.py
  注册表 HKCU\\...\\Run\\ShirokoGuardian                 开机自启
  注册表 HKCU\\...\\Uninstall\\Shiroko                    「应用和功能」里可卸载
  开始菜单 Programs\\白毛酱\\白毛酱.lnk                   正常程序的快捷方式
  data/install_manifest.json                             安装清单

可重复运行（覆盖式升级）：用户数据 data/*.json 只在目标不存在时复制，不覆盖已有配置。
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
import winreg

SRC = os.path.dirname(os.path.abspath(__file__))
INSTALL_ROOT = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local")), "Shiroko")
APP = os.path.join(INSTALL_ROOT, "app")
PY = sys.executable
# 开机自启/快捷方式必须用无控制台的 pythonw，否则登录时会弹黑框
if PY.lower().endswith("python.exe"):
    _pw = os.path.join(os.path.dirname(PY), "pythonw.exe")
    if os.path.isfile(_pw):
        PY = _pw
VERSION = "2.52"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Shiroko"
NAME = "ShirokoGuardian"

ROOT_FILES = ("server.py", "pet.py", "guardian.py", "白毛酱桌宠.py", "pet_guard.py",
              "qq_bot.py", "pet_ear.py", "pet_voice.py", "pet_knowledge.py",
              "pet_knowledge_more.py", "pet_knowledge_extra.py", "pet_upload.py", "pet_coder.py", "pet_runner.py", "pet_upgrader.py", "pet_github.py",
              "pet_desktop.py", "pet_art.py", "pet_pron_index.py", "pet_selfcheck.py",
              "pet_battery.py", "pet_antivirus.py", "pet_anti360.py", "pet_privacy.py",
              "anti360_admin.py", "admin_finish.cmd", "360防御-管理员一键收尾.cmd",
              "pet_aec.py", "pet_voiceprint.py", "pet_finder.py", "pet_owner.py",
              "pet_compute.py", "pet_wake.py", "pet_agent.py", "pet_launcher.py",
              "pet_bootstrap.py", "bootstrap.cmd", "pet_broker.py",
              "pet_autonomy.py",
              "installer.py", "uninstall.py",
              "index.html", "白毛酱桌宠.html", "火影3000分决策速查台.html",
              "火影3000分语音陪练.html", "耳机定位.html")
ROOT_DIRS = ("assets", "generated-images", "coach-app", "pet_plugins",
             ".pydeps", ".asr", ".tts")   # 后三个是离线语音识别 / 语音包的依赖与模型
EXCLUDE_DIRS = {".workbuddy", "__pycache__", ".pet-panel-profile", "data"}
EXCLUDE_FILE_SUFFIX = (".pyc", ".log", ".tmp")
EXCLUDE_FILE_PREFIX = ("_",)


def log(msg):
    print("[安装] " + msg, flush=True)


def _copy_payload_file(s, t):
    """覆盖式升级时，运行中的耳朵会锁住 onnxruntime.dll / _sherpa_onnx.pyd。
    这些 DLL 内容没变就不需要覆盖，跳过去比让整个安装失败更合理。"""
    try:
        shutil.copy2(s, t)
    except OSError as e:
        if getattr(e, "winerror", None) in (32, 33):   # ERROR_SHARING_VIOLATION / LOCK_VIOLATION
            log("占用中，跳过覆盖：%s" % os.path.basename(t))
            return
        raise


def copy_payload():
    os.makedirs(APP, exist_ok=True)
    n = 0
    for fn in ROOT_FILES:
        s = os.path.join(SRC, fn)
        if os.path.isfile(s):
            shutil.copy2(s, os.path.join(APP, fn))
            n += 1
    for d in ROOT_DIRS:
        s = os.path.join(SRC, d)
        if not os.path.isdir(s):
            continue
        t = os.path.join(APP, d)
        # 必须递归：assets/looks/<色系>/ 里是帧素材，只复制顶层文件会让人物起不来
        shutil.copytree(s, t, dirs_exist_ok=True, copy_function=_copy_payload_file,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.log", "*.tmp"))
        n += sum(len(fs) for _, _, fs in os.walk(t))
    # 用户数据：只补缺，绝不覆盖已有配置
    sd, td = os.path.join(SRC, "data"), os.path.join(APP, "data")
    os.makedirs(td, exist_ok=True)
    if os.path.isdir(sd):
        for fn in os.listdir(sd):
            if fn.startswith(EXCLUDE_FILE_PREFIX) or fn.endswith((".log", ".tmp", ".png")):
                continue
            sp, tp = os.path.join(sd, fn), os.path.join(td, fn)
            if os.path.isfile(sp) and not os.path.exists(tp):
                shutil.copy2(sp, tp)
                n += 1
    log("已复制 %d 个文件到 %s" % (n, APP))
    return n


def reg_set_string(root, key, name, value):
    k = winreg.CreateKeyEx(root, key, 0, winreg.KEY_WRITE)
    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    winreg.CloseKey(k)


def reg_set_dword(root, key, name, value):
    k = winreg.CreateKeyEx(root, key, 0, winreg.KEY_WRITE)
    winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, value)
    winreg.CloseKey(k)


def set_autostart():
    val = '"%s" "%s"' % (PY, os.path.join(APP, "guardian.py"))
    reg_set_string(winreg.HKEY_CURRENT_USER, RUN_KEY, NAME, val)
    log("开机自启：" + val)


def set_uninstall():
    icon = os.path.join(APP, "assets", "shiroko.ico")
    if not os.path.isfile(icon):
        icons = [f for f in os.listdir(os.path.join(APP, "assets")) if f.endswith(".ico")] \
            if os.path.isdir(os.path.join(APP, "assets")) else []
        icon = os.path.join(APP, "assets", icons[0]) if icons else ""
    vals = {
        "DisplayName": "白毛酱 · 桌面管家",
        "DisplayVersion": VERSION,
        "Publisher": "Shiroko",
        "InstallLocation": APP,
        "UninstallString": '"%s" "%s"' % (PY, os.path.join(APP, "uninstall.py")),
        "DisplayIcon": icon,
        "HelpLink": "http://127.0.0.1:8765/",
    }
    for k, v in vals.items():
        reg_set_string(winreg.HKEY_CURRENT_USER, UNINST_KEY, k, v)
    for k, v in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", 20480)):
        reg_set_dword(winreg.HKEY_CURRENT_USER, UNINST_KEY, k, v)
    log("已登记卸载信息（可在「应用和功能」里看到）")


# ---- 开始菜单快捷方式：纯 ctypes COM，不依赖 powershell/wscript ----
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


def _guid(a, b, c, d):
    return GUID(a, b, c, (ctypes.c_ubyte * 8)(*d))


def make_shortcut():
    """用 IShellLinkW + IPersistFile 创建 .lnk；失败不阻断安装。"""
    try:
        ole = ctypes.windll.ole32
        ole.CoInitialize(None)

        def guid(a, b, c, tail):
            return GUID(a, b, c, (ctypes.c_ubyte * 8)(*tail))

        clsid = guid(0x00021401, 0, 0, [0xC0, 0, 0, 0, 0, 0, 0, 0x46])
        iid_link = guid(0x000214F9, 0, 0, [0xC0, 0, 0, 0, 0, 0, 0, 0x46])
        iid_pf = guid(0x0000010B, 0, 0, [0xC0, 0, 0, 0, 0, 0, 0, 0x46])
        ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint32,
                                         ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        ole.CoCreateInstance.restype = ctypes.c_long
        p = ctypes.c_void_p()
        hr = ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid_link), ctypes.byref(p))
        if hr != 0 or not p:
            raise RuntimeError("CoCreateInstance hr=%d" % hr)

        def vfunc(obj, idx, restype, *args):
            vt = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *args)
            return proto(vt[idx])

        hresult = ctypes.c_long
        # IShellLinkW: SetPath=20, SetArguments=11, SetWorkingDirectory=9,
        #              SetIconLocation=17, SetDescription=7, QueryInterface=0
        vfunc(p, 20, hresult, ctypes.c_wchar_p)(p, PY)
        vfunc(p, 11, hresult, ctypes.c_wchar_p)(p, '"%s"' % os.path.join(APP, "guardian.py"))
        vfunc(p, 9, hresult, ctypes.c_wchar_p)(p, APP)
        ico = os.path.join(APP, "assets", "shiroko.ico")
        if os.path.isfile(ico):
            vfunc(p, 17, hresult, ctypes.c_wchar_p, ctypes.c_int)(p, ico, 0)
        vfunc(p, 7, hresult, ctypes.c_wchar_p)(p, "白毛酱 · 桌面管家")
        pf = ctypes.c_void_p()
        hr = vfunc(p, 0, hresult, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            p, ctypes.byref(iid_pf), ctypes.byref(pf))
        if hr != 0 or not pf:
            raise RuntimeError("QueryInterface hr=%d" % hr)
        folder = os.path.join(os.environ.get("APPDATA", ""),
                              r"Microsoft\Windows\Start Menu\Programs")
        os.makedirs(folder, exist_ok=True)
        lnk = os.path.join(folder, "白毛酱 · 桌面管家.lnk")
        # IPersistFile::Save = 6
        hr = vfunc(pf, 6, hresult, ctypes.c_wchar_p, ctypes.c_int)(pf, lnk, 1)
        if hr != 0:
            raise RuntimeError("Save hr=%d" % hr)
        log("开始菜单快捷方式：" + lnk)
        return lnk
    except Exception as e:
        log("快捷方式创建跳过（%s），不影响安装" % e)
        return None


def stop_old_instances():
    """若旧实例还在跑，先请旧守护退出（否则它会把旧版本重新拉起来），再停后端与桌宠。"""
    import urllib.request
    # 请旧守护自行退出（新守护带此检查；老实例由安装流程单独结束）
    for p in (os.path.join(SRC, "data", "guardian.stop"),
              os.path.join(APP, "data", "guardian.stop")):
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write("install")
        except Exception:
            pass
    for _ in range(16):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        k.OpenMutexW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.OpenMutexW(0x1F0001, 0, "Local\\ShirokoGuardian")
        if not h:
            break
        k.CloseHandle(h)
        time.sleep(0.5)
    try:
        # /api/shutdown 是 GET 接口
        try:
            urllib.request.urlopen("http://127.0.0.1:8765/api/shutdown", timeout=2).read()
        except Exception:
            pass          # 后端可能先关连接导致读响应失败，请求本身已送达
        log("已请求旧后端退出")
    except Exception:
        pass
    try:
        u = ctypes.windll.user32
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.FindWindowW.restype = ctypes.c_void_p
        u.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_ssize_t]
        h = u.FindWindowW("ShirokoPetWindow", None)
        if h:
            u.PostMessageW(h, 0x0002, 0, 0)  # WM_DESTROY
            log("已请求旧桌宠退出")
    except Exception:
        pass
    time.sleep(1.2)


def launch():
    # 退出标记只用于请旧守护让位，别留给刚启动的新守护（否则它会立刻退出）
    for p in (os.path.join(APP, "data", "guardian.stop"),
              os.path.join(SRC, "data", "guardian.stop")):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    # v2.33：安装器若由受限会话运行，守护会继承 Job Object，之后它再拉起的
    # 后端/桌宠会被静默终止（表现为升级后「白毛不出现在桌面」）。
    # 安装器自己先用 BREAKAWAY 脱离，守护及子进程才拿得到独立的作业。
    try:
        flags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    except Exception:
        pass
    try:
        subprocess.Popen([PY, os.path.join(APP, "guardian.py")], cwd=APP,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
        log("已启动安装版守护")
    except Exception as e:
        log("启动失败：%s" % e)


def write_manifest():
    m = {"name": "白毛酱 · 桌面管家", "version": VERSION, "install_root": INSTALL_ROOT,
         "app": APP, "python": PY, "installed_at": int(time.time() * 1000),
         "source": SRC, "files": sum(len(fs) for _, _, fs in os.walk(APP))}
    with open(os.path.join(APP, "data", "install_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    return m


def main():
    log("白毛酱 · 桌面管家 %s 安装开始" % VERSION)
    log("源目录 %s → 安装目录 %s" % (SRC, APP))
    copy_payload()
    set_autostart()
    set_uninstall()
    make_shortcut()
    m = write_manifest()
    stop_old_instances()
    launch()
    log("安装完成：共 %d 个文件，下次登录自动启动，现在也已拉起。" % m["files"])


if __name__ == "__main__":
    main()
