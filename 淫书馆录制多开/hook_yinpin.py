# -*- coding: utf-8 -*-
"""hook_yinpin.py — 启动前在游戏进程内 HOOK 音频设备选择链（通用）。

拦截三层，兼容「抓系统默认」「按设备 ID 指定」「枚举列表按索引/名字挑」的所有常见游戏
（FMOD、Unity、XAudio2、waveOut 等最终都走 MMDevice）：
  1. IMMDeviceEnumerator::GetDefaultAudioEndpoint  默认输出 → 目标声卡
  2. IMMDeviceEnumerator::GetDevice                按 ID 取设备 → 目标声卡（录音设备放过）
  3. IMMDevice::Activate                           任意输出设备上建音频客户端 → 建在目标声卡上
frida 挂起启动 → 注入装好 → 恢复运行。系统默认完全不动、不碰注册表。

依赖：pip install frida（没装时本模块可导入，调用时才报错）。
"""
import ctypes
import json

try:
    import frida
except Exception:      # 没装 frida 也不影响多开器其他功能
    frida = None


# 之前实测通过（Frida 17 / 32 位游戏）的注入脚本：
# - 兼容 Frida 17 删掉的 Module.load / Module.findExportByName / Memory.read*
# - COM 方法全部 stdcall（32 位进程必须，否则栈乱崩溃）
# - 改 vtable 槽而不是 Interceptor.replace 改代码，避免递归
_JS = r"""
const CLSID_MMDE = [0x95,0x03,0xDE,0xBC,0x2F,0xE5,0x7C,0x46,0x8E,0x3D,0xC4,0x57,0x92,0x91,0x69,0x2E];
const IID_MMDE   = [0xD2,0x64,0x56,0xA9,0x14,0x96,0x35,0x4F,0xA7,0x46,0xDE,0x8D,0xB6,0x36,0x17,0xE6];
const TARGET_ID  = %TARGET_ID%;

function bao(msg) { send(msg); }
function zhaoDaochu(moduleName, exportName) {
    if (typeof Module.findExportByName === "function") return Module.findExportByName(moduleName, exportName);
    const m = Process.findModuleByName(moduleName);
    return m === null ? null : m.findExportByName(exportName);
}
function baoZhuang(moduleName) {
    if (Process.findModuleByName(moduleName) !== null) return;
    if (typeof Module.load === "function") { Module.load(moduleName); return; }
    const pLoad = zhaoDaochu("kernel32.dll", "LoadLibraryW");
    new NativeFunction(pLoad, "pointer", ["pointer"], "stdcall")(Memory.allocUtf16String(moduleName));
}
try {
    bao("[HOOK] JS 开始执行，pid=" + Process.id);
    baoZhuang("ole32.dll");
    baoZhuang("mmdevapi.dll");
    const pInit = zhaoDaochu("ole32.dll", "CoInitializeEx");
    const pCreate = zhaoDaochu("ole32.dll", "CoCreateInstance");
    const coInit = new NativeFunction(pInit, "int", ["pointer", "uint32"], "stdcall");
    coInit(NULL, 0);
    const coCreate = new NativeFunction(pCreate,
        "int", ["pointer", "pointer", "uint32", "pointer", "pointer"], "stdcall");

    const clsid = Memory.alloc(16), iid = Memory.alloc(16), ppv = Memory.alloc(Process.pointerSize);
    clsid.writeByteArray(CLSID_MMDE);
    iid.writeByteArray(IID_MMDE);
    const hr = coCreate(clsid, NULL, 1, iid, ppv);
    if (hr !== 0) {
        bao("[HOOK][错] 建 IMMDeviceEnumerator 失败 hr=" + hr);
    } else {
        const dian = ppv.readPointer();
        const vtbl = dian.readPointer();
        const PS = Process.pointerSize;
        const gdaeSlot = vtbl.add(4 * PS);                     // GetDefaultAudioEndpoint 槽
        const gdaeAddr = gdaeSlot.readPointer();               // 原函数（不改代码，只改槽）
        const getdevSlot = vtbl.add(5 * PS);                   // GetDevice 槽
        const getdevAddr = getdevSlot.readPointer();

        const origGdae = new NativeFunction(gdaeAddr, "int", ["pointer", "int", "int", "pointer"], "stdcall");
        const origGetDev = new NativeFunction(getdevAddr, "int", ["pointer", "pointer", "pointer"], "stdcall");
        const targetId = Memory.allocUtf16String(TARGET_ID);
        let yiHit = false;   // 只报第一次，避免游戏反复查询刷屏
        function baoYiCi(msg) { if (!yiHit) { yiHit = true; bao(msg); } }

        // 先拿目标声卡的 IMMDevice（后面一直持有这个引用）
        const targetOut = Memory.alloc(PS);
        const hrT0 = origGetDev(dian, targetId, targetOut);
        const targetDev = hrT0 === 0 ? targetOut.readPointer() : NULL;
        if (hrT0 !== 0 || targetDev.isNull()) {
            bao("[HOOK][错] 取目标声卡设备失败 hr=" + hrT0);
        } else {
            // 1) GetDefaultAudioEndpoint：输出设备 → 目标（录音不动）
            const cbGdae = new NativeCallback(function (self, dataFlow, role, ppEndpoint) {
                if (dataFlow === 0) {
                    const d = origGetDev(self, targetId, ppEndpoint);
                    if (d === 0) { baoYiCi("[HOOK] 命中！默认输出已指向 " + TARGET_ID); return 0; }
                }
                return origGdae(self, dataFlow, role, ppEndpoint);
            }, "int", ["pointer", "int", "int", "pointer"], "stdcall");

            // 2) GetDevice：按任意 ID 取输出设备 → 目标（{0.0.1. 开头是录音设备，放过）
            const cbGetDev = new NativeCallback(function (self, idPtr, ppDevice) {
                let shiLuyin = false;
                if (!idPtr.isNull()) {
                    try {
                        const s = idPtr.readUtf16String();
                        if (s && s.indexOf("{0.0.1.") === 0) shiLuyin = true;
                    } catch (e) {}
                }
                if (!shiLuyin) {
                    const d = origGetDev(self, targetId, ppDevice);
                    if (d === 0) { baoYiCi("[HOOK] 命中！指定设备已指向 " + TARGET_ID); return 0; }
                }
                return origGetDev(self, idPtr, ppDevice);
            }, "int", ["pointer", "pointer", "pointer"], "stdcall");

            // 3) IMMDevice::Activate：在任意输出设备上建音频客户端（XAudio2/枚举索引等），
            //    一律改成在目标设备上建。按 EndpointId 区分输出 {0.0.0. / 录音 {0.0.1.
            const devVtbl = targetDev.readPointer();
            const actSlot = devVtbl.add(3 * PS);
            const actAddr = actSlot.readPointer();
            const origAct = new NativeFunction(actAddr, "int",
                ["pointer", "pointer", "uint32", "pointer", "pointer"], "stdcall");
            const getIdAddr = devVtbl.add(5 * PS).readPointer();
            const origGetId = new NativeFunction(getIdAddr, "int", ["pointer", "pointer"], "stdcall");
            const pFree = zhaoDaochu("ole32.dll", "CoTaskMemFree");
            const coFree = pFree ? new NativeFunction(pFree, "void", ["pointer"], "stdcall") : null;

            const cbAct = new NativeCallback(function (self, riid, clsctx, params, ppv) {
                if (self.equals(targetDev)) return origAct(self, riid, clsctx, params, ppv);
                let shiShuchu = false;
                try {
                    const pid = Memory.alloc(PS);
                    if (origGetId(self, pid) === 0) {
                        const sp = pid.readPointer();
                        if (!sp.isNull()) {
                            const s = sp.readUtf16String();
                            if (s && s.indexOf("{0.0.0.") === 0) shiShuchu = true;
                            if (coFree) coFree(sp);
                        }
                    }
                } catch (e) {}
                if (shiShuchu) {
                    baoYiCi("[HOOK] 命中！设备输出已改到 " + TARGET_ID);
                    return origAct(targetDev, riid, clsctx, params, ppv);
                }
                return origAct(self, riid, clsctx, params, ppv);
            }, "int", ["pointer", "pointer", "uint32", "pointer", "pointer"], "stdcall");

            // 改共享虚表槽（同一进程里所有枚举器/设备对象一起生效）
            if (!Memory.protect(gdaeSlot, PS, "rwx")) bao("[HOOK][错] vtable 改可写失败");
            if (!Memory.protect(getdevSlot, PS, "rwx")) bao("[HOOK][错] vtable 改可写失败");
            if (!Memory.protect(actSlot, PS, "rwx")) bao("[HOOK][错] vtable 改可写失败");
            gdaeSlot.writePointer(cbGdae);
            getdevSlot.writePointer(cbGetDev);
            actSlot.writePointer(cbAct);
            globalThis.__baoliu = {
                origGdae: origGdae, origGetDev: origGetDev, origAct: origAct,
                origGetId: origGetId, coFree: coFree, cbGdae: cbGdae,
                cbGetDev: cbGetDev, cbAct: cbAct, targetId: targetId, targetDev: targetDev
            };
            bao("[HOOK] 已装好（默认设备 + GetDevice + 设备 Activate 全指向目标声卡）");

            // 自测：从槽里取回调走一遍，确认真的返回目标设备
            const out = Memory.alloc(PS);
            const t = new NativeFunction(gdaeSlot.readPointer(), "int",
                ["pointer", "int", "int", "pointer"], "stdcall");
            const hrT = t(dian, 0, 0, out);
            if (hrT === 0) {
                const dev = out.readPointer();
                const dv = dev.readPointer();
                const pidOut = Memory.alloc(PS);
                origGetId(dev, pidOut);
                bao("[自测] 实际返回设备=" + pidOut.readPointer().readUtf16String());
            } else {
                bao("[自测] 调用失败 hr=" + hrT);
            }
        }
    }
} catch (e) {
    bao("[HOOK][JS异常] " + e);
}
"""


# ---------------------------------------------------------------- 进程句柄
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_kernel32.OpenProcess.restype = ctypes.c_void_p
_kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_kernel32.WaitForSingleObject.restype = ctypes.c_uint32
_kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
_kernel32.GetExitCodeProcess.restype = ctypes.c_int
_kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_kernel32.TerminateProcess.restype = ctypes.c_int
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
_kernel32.CloseHandle.restype = ctypes.c_int

_WAIT_TIMEOUT = 0x102
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000


class GouriProcess:
    """带 HOOK 启动的进程，接口与 subprocess.Popen / bypass.PatchedProcess 对齐。"""

    def __init__(self, pid, session, script):
        self.pid = pid
        self._session = session      # 必须一直持有：脚本卸载回调失效会崩
        self._script = script
        self._exit_code = None
        h = _kernel32.OpenProcess(
            _PROCESS_TERMINATE | _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION,
            False, pid)
        self._handle = h or None

    def poll(self):
        if self._handle is None:
            return self._exit_code
        if _kernel32.WaitForSingleObject(self._handle, 0) == _WAIT_TIMEOUT:
            return None
        code = ctypes.c_uint32(0)
        _kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        _kernel32.CloseHandle(self._handle)
        self._handle = None
        self._exit_code = code.value
        try:
            if self._session is not None:
                self._session.detach()
        except Exception:
            pass
        return self._exit_code

    def terminate(self):
        if self._handle:
            _kernel32.TerminateProcess(self._handle, 1)

    kill = terminate


def qidong_gou_zhu(argv, cwd, env, device_id, on_log=None):
    """挂起启动 argv[0] → 注入 HOOK 脚本（指向 device_id 声卡）→ 恢复运行。
    返回 GouriProcess；失败抛异常（并清理挂起的残余进程）。"""
    if frida is None:
        raise OSError("未安装 frida：请先 pip install frida，或取消勾选「启动前 HOOK 指定声卡」")
    if not device_id:
        raise OSError("没有指定目标声卡")
    js = _JS.replace("%TARGET_ID%", json.dumps(str(device_id), ensure_ascii=False))

    dev = frida.get_local_device()
    pid = dev.spawn(list(argv), envp=dict(env), cwd=cwd)
    session = None
    try:
        session = dev.attach(pid)

        def shou_xiaoxi(m, _d):
            if on_log is None:
                return
            try:
                if m.get("type") == "send":
                    on_log(str(m.get("payload", "")))
                elif m.get("type") == "error":
                    on_log("[HOOK][Frida错误] " + str(m.get("description", m)))
            except Exception:
                pass

        script = session.create_script(js)
        script.on("message", shou_xiaoxi)
        script.load()        # 同步：脚本顶层执行完（hook 装好）才返回
        dev.resume(pid)      # 装好之后才让游戏跑
        return GouriProcess(pid, session, script)
    except Exception:
        try:
            dev.kill(pid)
        except Exception:
            pass
        if session is not None:
            try:
                session.detach()
            except Exception:
                pass
        raise
