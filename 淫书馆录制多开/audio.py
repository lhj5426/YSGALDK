"""audio.py — 输出声卡枚举 + 按应用路由（WinRT AudioPolicyConfig，纯 ctypes）
            + 系统默认声卡切换（IPolicyConfig，独立子进程）。"""
import ctypes
import os
import subprocess
import sys

# 和 PyAudioRouter / CheVolume 同一套原理：激活 WinRT 的
# Windows.Media.Internal.AudioPolicyConfig，调 SetPersistedDefaultAudioEndpoint
# （vtable 25）。Windows 按 exe 路径把「应用 → 输出设备」记进
# HKCU\...\Audio\PolicyConfig\PropertyStore，该路径之后启动就自动走这块声卡。
def process_path(pid):
    """返回 pid 对应进程的 exe 完整路径（诊断用：确认路由认到的是哪个 exe）。"""
    if os.name != "nt" or not pid:
        return ""
    import ctypes
    try:
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return "<进程已退出>"
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.c_ulong(len(buf))
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            k.CloseHandle(h)
            return "<查询失败>"
        k.CloseHandle(h)
        return buf.value
    except Exception as exc:
        return f"<{exc}>"


_RENDER_TAG = "{e6327cad-dcec-4949-ae8a-991e976a79d2}"
_POLICY_IIDS = ("{ab3d4648-e242-459f-b02f-541c70306324}",
                "{2a59116d-6c4f-45e0-a74f-707e3fef9258}")
_POLICY_CLASSES = ("Windows.Media.Internal.AudioPolicyConfig",
                   "Windows.Media.Devices.AudioPolicyConfig")


def list_output_devices():
    """枚举已启用的输出声卡，返回 [(设备ID, 名称)]（读注册表 MMDevices\\Render）。"""
    if os.name != "nt":
        return []
    import winreg
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return []
    devs = []
    i = 0
    while True:
        try:
            sub = winreg.EnumKey(root, i)
            i += 1
        except OSError:
            break
        try:
            k = winreg.OpenKey(root, sub)
            if winreg.QueryValueEx(k, "DeviceState")[0] != 1:
                continue
            name = ""
            try:
                pk = winreg.OpenKey(k, "Properties")
                for vn in ("{a45c254e-df1c-4efd-8020-67d146a850e0},2",
                           "{a45c254e-df1c-4efd-8020-67d146a850e0},14"):
                    try:
                        name = winreg.QueryValueEx(pk, vn)[0] or name
                    except OSError:
                        pass
            except OSError:
                pass
            devs.append(("{0.0.0.00000000}." + sub, name or sub))
        except OSError:
            continue
    devs.sort(key=lambda d: d[1])
    return devs


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    a, b, c, d, e = text.strip("{}").split("-")
    g = _GUID()
    g.Data1 = int(a, 16)
    g.Data2 = int(b, 16)
    g.Data3 = int(c, 16)
    for i in range(2):
        g.Data4[i] = int(d[2 * i:2 * i + 2], 16)
    for i in range(6):
        g.Data4[2 + i] = int(e[2 * i:2 * i + 2], 16)
    return g


class AudioRouter:
    """按应用设置输出声卡的 WinRT 接口封装（纯 ctypes，无第三方依赖）。"""

    def __init__(self):
        if os.name != "nt":
            raise OSError("仅支持 Windows")
        cb = ctypes.WinDLL("combase")
        cb.RoGetActivationFactory.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        cb.RoGetActivationFactory.restype = ctypes.c_long
        cb.WindowsCreateString.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        cb.WindowsCreateString.restype = ctypes.c_long
        cb.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        cb.RoInitialize.argtypes = [ctypes.c_int]
        cb.RoInitialize.restype = ctypes.c_long
        cb.RoInitialize(1)          # 当前线程初始化 WinRT
        self._cb = cb
        self._ptr = None
        for cls in _POLICY_CLASSES:
            hs = self._hstring(cls)
            for iid in _POLICY_IIDS:
                p = ctypes.c_void_p()
                hr = cb.RoGetActivationFactory(
                    hs, ctypes.byref(_guid(iid)), ctypes.byref(p))
                if hr >= 0 and p.value:
                    self._ptr = p
                    break
            cb.WindowsDeleteString(hs)
            if self._ptr:
                break
        if self._ptr is None:
            raise OSError("无法激活按应用音频路由接口（需要 Win10 1803+）")
        self._vtbl = ctypes.cast(
            self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

    def _hstring(self, text):
        h = ctypes.c_void_p()
        if self._cb.WindowsCreateString(text, len(text), ctypes.byref(h)) < 0:
            raise OSError("WindowsCreateString 失败")
        return h

    def set_device(self, pid, device_id):
        """把 pid 进程的输出切到 device_id（传空 = 恢复跟随系统）。"""
        hs = self._hstring(
            f"\\\\?\\SWD#MMDEVAPI#{device_id}#{_RENDER_TAG}") if device_id else None
        try:
            fn = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32,
                ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(self._vtbl[25])
            # 和 PyAudioRouter 一致：eConsole / eMultimedia 任一角色成功即算成功。
            # 有些程序只有一个角色建立了音频记录，另一角色返回 E_INVALIDARG
            # (0x80070057)，原来要求两个都成功就把这种正常情况误报成路由失败。
            ok = False
            last = 0
            for role in (0, 1):
                hr = fn(self._ptr, pid, 0, role, hs)
                if hr >= 0:
                    ok = True
                else:
                    last = hr & 0xFFFFFFFF
            if not ok:
                raise OSError(last, f"设置失败 0x{last:08X}")
        finally:
            if hs is not None:
                self._cb.WindowsDeleteString(hs)


# ---------------------------------------------------------------- 系统默认声卡切换
# 移植自 PyAudioRouter 的实测实现（IPolicyConfig::SetDefaultEndpoint）。
# 关键坑：MMDevAPI 按进程缓存「默认端点」，且只要系统里存在按应用的设备设置，
# 同进程再调 SetDefaultEndpoint 会静默失效（返回 S_OK 但默认设备不变）。
# 因此读/设都必须在独立子进程里做，用纯 ctypes + -S 启动，约 150ms，不加载第三方库。
_ZI_JINCHENG_DAIMA = r'''
import ctypes, sys
from ctypes import (POINTER, WINFUNCTYPE, Structure, byref, c_int, c_ubyte,
                    c_ulong, c_ushort, c_void_p, c_wchar_p, wstring_at)


class _GUID(Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort),
                ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


_ole32 = ctypes.WinDLL("ole32")
_ole32.CLSIDFromString.argtypes = [c_wchar_p, POINTER(_GUID)]
_ole32.CLSIDFromString.restype = ctypes.c_long
_ole32.CoCreateInstance.argtypes = [POINTER(_GUID), c_void_p, c_ulong,
                                    POINTER(_GUID), POINTER(c_void_p)]
_ole32.CoCreateInstance.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [c_void_p]
_ole32.CoInitializeEx(None, 2)


def _guid(text):
    g = _GUID()
    _ole32.CLSIDFromString(text, byref(g))
    return g


_out = sys.argv[1]
_target = sys.argv[2] if len(sys.argv) > 2 else ""
_old = ""
_penum = c_void_p()
if _ole32.CoCreateInstance(
        byref(_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
        byref(_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")),
        byref(_penum)) >= 0:
    _vt = ctypes.cast(_penum, POINTER(POINTER(c_void_p)))[0]
    _get_default = WINFUNCTYPE(ctypes.c_long, c_void_p, c_int, c_int,
                               POINTER(c_void_p))(_vt[4])
    _pdev = c_void_p()
    # flow=eRender(0), role=eConsole(0)
    if _get_default(_penum, 0, 0, byref(_pdev)) >= 0:
        _vt2 = ctypes.cast(_pdev, POINTER(POINTER(c_void_p)))[0]
        _get_id = WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(c_void_p))(_vt2[5])
        _ps = c_void_p()
        if _get_id(_pdev, byref(_ps)) >= 0 and _ps:
            _old = wstring_at(_ps)
            open(_out, "w", encoding="utf-8").write(_old)
            _ole32.CoTaskMemFree(_ps)

# 只有成功读到原默认才切到 _target，避免读失败却把默认改走且无法还原
if _target and _old:
    _ppolicy = c_void_p()
    if _ole32.CoCreateInstance(
            byref(_guid("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")), None, 23,
            byref(_guid("{f8679f50-850a-41cf-9c72-430f290290c8}")),
            byref(_ppolicy)) >= 0:
        _vtp = ctypes.cast(_ppolicy, POINTER(POINTER(c_void_p)))[0]
        _set_default = WINFUNCTYPE(ctypes.c_long, c_void_p, c_wchar_p, c_int)(_vtp[13])
        for _r in (0, 1):
            _set_default(_ppolicy, _target, _r)
'''


def _zi_jincheng_jieshiqi():
    """子进程解释器：优先 pythonw.exe（不闪控制台）。"""
    try:
        base = os.path.dirname(os.path.abspath(sys.executable))
        for name in ("pythonw.exe", "python.exe"):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    except Exception:
        pass
    return sys.executable


def _lin_shi_wenjian(ming):
    """临时文件放程序目录下，不往系统临时目录丢东西。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ming)


def _qing_li_lin_shi():
    import glob
    import time
    now = time.time()
    for f in glob.glob(_lin_shi_wenjian("duokai_def_*.txt")):
        try:
            if now - os.path.getmtime(f) > 300:
                os.remove(f)
        except OSError:
            pass


def _default_subprocess(target=""):
    """独立子进程：读当前系统默认输出设备 ID；target 非空时顺便把它设为系统默认。
    返回切换前读到的默认设备 ID（失败返回 ""）。"""
    if os.name != "nt":
        return ""
    out = _lin_shi_wenjian(f"duokai_def_{os.getpid()}.txt")
    _qing_li_lin_shi()
    try:
        try:
            os.remove(out)
        except OSError:
            pass
        args = [_zi_jincheng_jieshiqi(), "-S", "-c", _ZI_JINCHENG_DAIMA, out]
        if target:
            args.append(target)
        subprocess.run(args, timeout=20, creationflags=0x08000000,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(out, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def get_system_default():
    """读当前系统默认输出设备 ID。"""
    return _default_subprocess("")


def set_system_default(device_id):
    """把某个端点设为系统默认输出设备。"""
    _default_subprocess(device_id)


def switch_system_default(device_id):
    """读当前系统默认并切到 device_id，返回切换前的默认设备 ID（失败 ""）。"""
    return _default_subprocess(device_id)


def find_session_device(pid, prefer=""):
    """返回 pid 进程当前音频会话所在的输出设备 ID（该进程还没建会话时返回 ""）。

    prefer 非空时：若该进程在 prefer 这块声卡上也有会话，优先返回 prefer。
    用来验证「按应用路由」真的生效：Windows 对刚启动、还没建音频会话的进程调用
    SetPersistedDefaultAudioEndpoint 可能返回成功但实际没落下去，必须等会话建出来
    后再确认一次它到底挂在哪块声卡上。"""
    if os.name != "nt" or not pid:
        return ""
    try:
        from ctypes import (POINTER, WINFUNCTYPE, Structure, byref, c_int,
                            c_long, c_uint32, c_void_p, c_wchar_p, wstring_at)
        ole32 = ctypes.WinDLL("ole32")

        class _G(Structure):
            _fields_ = [("d1", c_uint32), ("d2", ctypes.c_ushort),
                        ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]

        def _g(t):
            g = _G()
            ole32.CLSIDFromString(t, byref(g))
            return g

        ole32.CLSIDFromString.argtypes = [c_wchar_p, POINTER(_G)]
        ole32.CLSIDFromString.restype = c_long
        ole32.CoCreateInstance.argtypes = [POINTER(_G), c_void_p, c_uint32,
                                           POINTER(_G), POINTER(c_void_p)]
        ole32.CoCreateInstance.restype = c_long
        ole32.CoTaskMemFree.argtypes = [c_void_p]
        ole32.CoInitializeEx(None, 2)

        def _fn(p, idx, restype, *argtypes):
            vt = ctypes.cast(p, POINTER(POINTER(c_void_p)))[0]
            return WINFUNCTYPE(restype, c_void_p, *argtypes)(vt[idx])

        penum = c_void_p()
        if ole32.CoCreateInstance(
                byref(_g("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
                byref(_g("{A95664D2-9614-4F35-A746-DE8DB63617E6}")),
                byref(penum)) < 0:
            return ""
        coll = c_void_p()
        if _fn(penum, 3, c_long, c_int, c_uint32, POINTER(c_void_p))(
                penum, 0, 1, byref(coll)) < 0:
            return ""
        n = c_uint32()
        if _fn(coll, 3, c_long, POINTER(c_uint32))(coll, byref(n)) < 0:
            return ""
        item = _fn(coll, 4, c_long, c_uint32, POINTER(c_void_p))
        first = ""
        for i in range(n.value):
            dev = c_void_p()
            if item(coll, i, byref(dev)) < 0:
                continue
            did = ""
            ps = c_void_p()
            if _fn(dev, 5, c_long, POINTER(c_void_p))(dev, byref(ps)) >= 0 and ps:
                did = wstring_at(ps) or ""
                ole32.CoTaskMemFree(ps)
            mgr = c_void_p()
            if _fn(dev, 3, c_long, POINTER(_G), c_uint32, c_void_p, POINTER(c_void_p))(
                    dev, byref(_g("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")),
                    23, None, byref(mgr)) < 0:
                continue
            se = c_void_p()
            if _fn(mgr, 5, c_long, POINTER(c_void_p))(mgr, byref(se)) < 0:
                continue
            cnt = c_int()
            if _fn(se, 3, c_long, POINTER(c_int))(se, byref(cnt)) < 0:
                continue
            se_item = _fn(se, 4, c_long, c_int, POINTER(c_void_p))
            for j in range(cnt.value):
                ctl = c_void_p()
                if se_item(se, j, byref(ctl)) < 0:
                    continue
                vt = ctypes.cast(ctl, POINTER(POINTER(c_void_p)))[0]
                qi = WINFUNCTYPE(c_long, c_void_p, POINTER(_G), POINTER(c_void_p))(vt[0])
                ctl2 = c_void_p()
                if qi(ctl, byref(_g("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")),
                      byref(ctl2)) < 0:
                    continue
                p = c_uint32()
                if _fn(ctl2, 14, c_long, POINTER(c_uint32))(ctl2, byref(p)) >= 0 \
                        and p.value == pid:
                    if prefer and did == prefer:
                        return did
                    if not first:
                        first = did
        return first
    except Exception:
        return ""


def process_has_active_session(pid):
    """该 PID 是否已建立 Active 音频会话（说明音频引擎已初始化、锁定了默认设备）。
    纯 ctypes 查询，不加载第三方库；查询异常返回 False。"""
    if os.name != "nt" or not pid:
        return False
    try:
        from ctypes import (POINTER, WINFUNCTYPE, Structure, byref, c_int,
                            c_long, c_uint32, c_void_p, c_wchar_p)
        ole32 = ctypes.WinDLL("ole32")

        class _G(Structure):
            _fields_ = [("d1", c_uint32), ("d2", ctypes.c_ushort),
                        ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]

        def _g(t):
            g = _G()
            ole32.CLSIDFromString(t, byref(g))
            return g

        ole32.CLSIDFromString.argtypes = [c_wchar_p, POINTER(_G)]
        ole32.CLSIDFromString.restype = c_long
        ole32.CoCreateInstance.argtypes = [POINTER(_G), c_void_p, c_uint32,
                                           POINTER(_G), POINTER(c_void_p)]
        ole32.CoCreateInstance.restype = c_long
        ole32.CoInitializeEx(None, 2)

        def _fn(p, idx, restype, *argtypes):
            vt = ctypes.cast(p, POINTER(POINTER(c_void_p)))[0]
            return WINFUNCTYPE(restype, c_void_p, *argtypes)(vt[idx])

        penum = c_void_p()
        if ole32.CoCreateInstance(
                byref(_g("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
                byref(_g("{A95664D2-9614-4F35-A746-DE8DB63617E6}")),
                byref(penum)) < 0:
            return False
        # IMMDeviceEnumerator::EnumAudioEndpoints(eRender=0, ACTIVE=1, &coll)
        coll = c_void_p()
        if _fn(penum, 3, c_long, c_int, c_uint32, POINTER(c_void_p))(
                penum, 0, 1, byref(coll)) < 0:
            return False
        n = c_uint32()
        if _fn(coll, 3, c_long, POINTER(c_uint32))(coll, byref(n)) < 0:
            return False
        item = _fn(coll, 4, c_long, c_uint32, POINTER(c_void_p))
        for i in range(n.value):
            dev = c_void_p()
            if item(coll, i, byref(dev)) < 0:
                continue
            # IMMDevice::Activate(IAudioSessionManager2, CLSCTX_ALL=23, None, &mgr)
            mgr = c_void_p()
            if _fn(dev, 3, c_long, POINTER(_G), c_uint32, c_void_p, POINTER(c_void_p))(
                    dev, byref(_g("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")),
                    23, None, byref(mgr)) < 0:
                continue
            se = c_void_p()
            if _fn(mgr, 5, c_long, POINTER(c_void_p))(mgr, byref(se)) < 0:
                continue
            cnt = c_int()
            if _fn(se, 3, c_long, POINTER(c_int))(se, byref(cnt)) < 0:
                continue
            se_item = _fn(se, 4, c_long, c_int, POINTER(c_void_p))
            for j in range(cnt.value):
                ctl = c_void_p()
                if se_item(se, j, byref(ctl)) < 0:
                    continue
                vt = ctypes.cast(ctl, POINTER(POINTER(c_void_p)))[0]
                qi = WINFUNCTYPE(c_long, c_void_p, POINTER(_G), POINTER(c_void_p))(vt[0])
                ctl2 = c_void_p()
                if qi(ctl, byref(_g("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")),
                      byref(ctl2)) < 0:
                    continue
                p = c_uint32()
                st = c_int()
                if _fn(ctl2, 14, c_long, POINTER(c_uint32))(ctl2, byref(p)) >= 0 \
                        and p.value == pid:
                    if _fn(ctl2, 3, c_long, POINTER(c_int))(ctl2, byref(st)) >= 0 \
                            and st.value == 1:      # eAudioSessionStateActive
                        return True
        return False
    except Exception:
        return False




def descendant_pids(root_pid):
    """返回 root_pid 的全部子孙进程 PID。

    Electron/Chromium 这类多进程程序把音频放在 --type=utility audio.mojom.AudioService
    子进程里，主进程本身没有音频会话；只对主 PID 设置声卡不会生效。"""
    if os.name != "nt" or not root_pid:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class _PE32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PE32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PE32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        snap = k32.CreateToolhelp32Snapshot(2, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        parent = {}
        entry = _PE32W()
        entry.dwSize = ctypes.sizeof(_PE32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            parent[entry.th32ProcessID] = entry.th32ParentProcessID
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
        k32.CloseHandle(snap)
        found, frontier = set(), [root_pid]
        while frontier:
            cur = frontier.pop()
            for p, pp in parent.items():
                if pp == cur and p != root_pid and p not in found:
                    found.add(p)
                    frontier.append(p)
        return sorted(found)
    except Exception:
        return []
