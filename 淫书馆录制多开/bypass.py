"""bypass.py — 单开限制绕过、影子目录、带补丁启动、窗口识别/激活、启动环境。"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import time
from ctypes import wintypes

from store import instance_dir


# ------------------------------------------------------------ Win32 基础
try:
    import ctypes
    from ctypes import wintypes

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", wintypes.LPBYTE),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
except Exception:      # 非 Windows 或缺少 WinDLL
    pass

WAIT_TIMEOUT = 0x00000102

# ---------------------------------------------------------------- 单开限制绕过
# GAL/SLG 常见的单开手段就两类：
# 1. 配置文件开关（Artemis 引擎：system.ini 的 PREVENT_MULTIPLE_PROCESS 填互斥体名，
#    引擎优先读游戏目录下的松散 system.ini，没有才从 *.pfs(pf8) 里取）。
#    这里把松散 system.ini 里的该键清空，引擎就不创建互斥体。
# 2. 代码里 CreateMutex + GetLastError==183 判重。启动时挂起进程，在内存里
#    把 call CreateMutexA/W 改成 xor eax,eax（返回 NULL），不碰磁盘上的 exe。
_MUTEX_KEY_RE = re.compile(
    rb"(?im)^([ \t]*PREVENT_MULTIPLE_PROCESS[ \t]*=[ \t]*)\S[^\r\n]*")


def _blank_mutex_key(data):
    return _MUTEX_KEY_RE.sub(rb"\1", data)


def _xor_bytes(buf, key):
    k = (key * (len(buf) // len(key) + 1))[:len(buf)]
    return (int.from_bytes(buf, "little") ^
            int.from_bytes(k, "little")).to_bytes(len(buf), "little")


def _pfs_entry(path, target):
    """从 pf8 包里取一个条目，返回 (offset, size, xor_key)，没有则 None。"""
    with open(path, "rb") as f:
        head = f.read(11)
        if head[:3] != b"pf8":
            return None
        index_size, index_count = struct.unpack("<II", head[3:11])
        f.seek(0)
        idx = f.read(7 + index_size)
    key = hashlib.sha1(idx[7:7 + index_size]).digest()
    cur = 11
    for _ in range(index_count):
        if cur + 4 > len(idx):
            break
        nlen = struct.unpack_from("<I", idx, cur)[0]
        name = idx[cur + 4:cur + 4 + nlen].decode("utf-8", "replace")
        cur += nlen + 8          # 4 字节长度 + 名字 + 4 字节占位
        if cur + 8 > len(idx):
            break
        offset, size = struct.unpack_from("<II", idx, cur)
        cur += 8
        if name == target:
            return offset, size, key
    return None


def prepare_artemis(game_dir):
    """Artemis 引擎：清空 PREVENT_MULTIPLE_PROCESS。返回提示文本或空串。"""
    loose = os.path.join(game_dir, "system.ini")
    if os.path.isfile(loose):
        data = open(loose, "rb").read()
        new = _blank_mutex_key(data)
        if new != data:
            open(loose, "wb").write(new)
            return "Artemis：已清空 system.ini 的 PREVENT_MULTIPLE_PROCESS"
        return ""
    for fn in sorted(os.listdir(game_dir)):
        if not fn.lower().endswith(".pfs"):
            continue
        pfs = os.path.join(game_dir, fn)
        entry = _pfs_entry(pfs, "system.ini")
        if not entry:
            continue
        offset, size, key = entry
        with open(pfs, "rb") as f:
            f.seek(offset)
            plain = _xor_bytes(f.read(size), key)
        if b"PREVENT_MULTIPLE_PROCESS" not in plain:
            continue
        open(loose, "wb").write(_blank_mutex_key(plain))
        return "Artemis：已生成 system.ini（PREVENT_MULTIPLE_PROCESS 置空）"
    return ""


def _pe_parse(path):
    """只用标准库解析 PE：返回 (image_base, sections, imports)。
    sections: [(vaddr, vsize, raw_ptr, raw_size)]，imports: {函数名: IAT 的 VA}。"""
    data = open(path, "rb").read()
    if data[:2] != b"MZ":
        return 0, [], {}
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off:pe_off + 4] != b"PE\0\0":
        return 0, [], {}
    coff = pe_off + 4
    machine, nsec, _, _, _, opt_size, _ = struct.unpack_from(
        "<HHIIIHH", data, coff)
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x20B:                     # PE32+
        image_base = struct.unpack_from("<Q", data, opt + 24)[0]
        dd_off = opt + 112
        thunk_size = 8
    elif magic == 0x10B:                   # PE32
        image_base = struct.unpack_from("<I", data, opt + 28)[0]
        dd_off = opt + 96
        thunk_size = 4
    else:
        return 0, [], {}

    sections = []
    sec_off = opt + opt_size
    for i in range(nsec):
        s = data[sec_off + i * 40: sec_off + (i + 1) * 40]
        vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", s, 8)
        sections.append((vaddr, vsize, rawptr, rawsize))

    def rva2off(rva):
        for vaddr, vsize, rawptr, rawsize in sections:
            if vaddr <= rva < vaddr + max(vsize, rawsize):
                return rawptr + (rva - vaddr)
        return None

    imports = {}
    imp_rva, _ = struct.unpack_from("<II", data, dd_off + 8)
    if imp_rva:
        off = rva2off(imp_rva)
        while off is not None and off + 20 <= len(data):
            oft, _, _, name_rva, first_thunk = struct.unpack_from(
                "<IIIII", data, off)
            if not (oft or name_rva or first_thunk):
                break
            thunk_rva = first_thunk
            i = 0
            while True:
                toff = rva2off(thunk_rva + i * thunk_size)
                if toff is None or toff + thunk_size > len(data):
                    break
                val = int.from_bytes(
                    data[toff:toff + thunk_size], "little")
                if val == 0:
                    break
                if not (val >> (thunk_size * 8 - 1)):
                    noff = rva2off(val)
                    if noff is not None and noff + 2 < len(data):
                        end = data.find(b"\0", noff + 2)
                        fname = data[noff + 2:end].decode("ascii", "replace")
                        imports[fname] = image_base + first_thunk + i * thunk_size
                i += 1
            off += 20
    return image_base, sections, imports


def _is_pe64(path):
    """看 PE 可选头 magic：0x10B=32位，0x20B=64位。"""
    try:
        with open(path, "rb") as f:
            d = f.read(0x100)
        if d[:2] != b"MZ":
            return False
        off = struct.unpack_from("<I", d, 0x3C)[0]
        return d[off:off + 4] == b"PE\0\0" and struct.unpack_from(
            "<H", d, off + 24)[0] == 0x20B
    except Exception:
        return False


def find_mutex_patches(path):
    """找单开检测并返回 [(RVA, 补丁字节)]，把判定调用改成固定返回值。

    两种模式：
    1. 64 位：call CreateMutexA/W → test rax,rax → GetLastError → cmp 183 → je
    2. 32 位：call OpenMutexA/W → test eax,eax → je/jne（多数日式游戏，
       检测到已有互斥体就直接退出；改成 eax=0 让它走「没有旧实例」分支）
    """
    image_base, sections, imports = _pe_parse(path)
    if not sections:
        return []
    mutex_vas = {va for name, va in imports.items()
                 if name in ("CreateMutexA", "CreateMutexW",
                             "CreateMutexExA", "CreateMutexExW",
                             "CreateSemaphoreA", "CreateSemaphoreW")}
    open_vas = {va for name, va in imports.items()
                if name in ("OpenMutexA", "OpenMutexW")}
    fw_vas = {va for name, va in imports.items()
              if name in ("FindWindowA", "FindWindowW")}
    gle_vas = {va for name, va in imports.items() if name == "GetLastError"}
    if not (mutex_vas or open_vas or fw_vas):
        return []

    data = open(path, "rb").read()
    patches = []
    is64 = _is_pe64(path)
    for vaddr, vsize, rawptr, rawsize in sections:
        if rawptr == 0 or rawsize == 0:
            continue
        sec = data[rawptr:rawptr + rawsize]
        base_va = image_base + vaddr
        for i in range(0, len(sec) - 48):
            if sec[i] != 0xFF or sec[i + 1] != 0x15:
                continue
            disp = struct.unpack_from("<i", sec, i + 2)[0]
            # 64 位 FF 15 是 RIP 相对；32 位 FF 15 disp32 是绝对 VA
            tgt = base_va + i + 6 + disp if is64 else (disp & 0xFFFFFFFF)
            # 32 位 OpenMutex + test eax,eax + je/jne → 补成 eax=0 / eax=-1
            if tgt in open_vas:
                window = sec[i + 6:i + 20]
                if b"\x85\xc0\x74" in window:        # je：没有旧实例时继续
                    patch = b"\x31\xc0\x90\x90\x90\x90"   # xor eax,eax; nop*4
                elif b"\x85\xc0\x75" in window:      # jne：反过来
                    patch = b"\x83\xc8\xff\x90\x90\x90"   # or eax,-1; nop*3
                else:
                    continue
                if (vaddr + i, patch) not in patches:
                    patches.append((vaddr + i, patch))
                continue
            # 32 位单开检测（WillPlus/AdvHD 这类）：FindWindowW(窗口类) 找到旧实例就
            # 发消息并退出。把 call 后紧跟的 mov reg,eax; test reg,reg; je 里的
            # mov 改成 xor reg,reg，永远当没找到旧窗口。
            if tgt in fw_vas and not is64:
                for mov_b, test_b, xor_b in (
                        (b"\x8b\xf0", b"\x85\xf6", b"\x31\xf6"),
                        (b"\x8b\xf8", b"\x85\xff", b"\x31\xff"),
                        (b"\x8b\xd8", b"\x85\xdb", b"\x31\xdb"),
                        (b"\x8b\xc8", b"\x85\xc9", b"\x31\xc9"),
                        (b"\x8b\xd0", b"\x85\xd2", b"\x31\xd2"),
                        (b"\x8b\xe8", b"\x85\xed", b"\x31\xed"),
                        (b"\x8b\xc0", b"\x85\xc0", b"\x31\xc0")):
                    if (sec[i + 6:i + 8] == mov_b and sec[i + 8:i + 10] == test_b
                            and sec[i + 10:i + 12] in (b"\x0f\x84", b"\x0f\x85")):
                        rva = vaddr + i + 6
                        if (rva, xor_b) not in patches:
                            patches.append((rva, xor_b))
                        break
                continue
            # 32 位单开检测：call CreateMutexW → call GetLastError → cmp eax,0xB7
            # (ERROR_ALREADY_EXISTS) → jcc。把 jcc 补成固定走「新实例」分支。
            if tgt in mutex_vas and not is64:
                win = sec[i + 6:i + 48]
                for j in range(0, len(win) - 6):
                    if win[j] != 0xFF or win[j + 1] != 0x15:
                        continue
                    d2 = struct.unpack_from("<i", win, j + 2)[0] & 0xFFFFFFFF
                    if d2 not in gle_vas:
                        continue
                    ci = win.find(b"\x3d\xb7\x00\x00\x00", j + 6)
                    if ci >= 0 and ci + 7 <= len(win):
                        jc = ci + 5
                        rva = vaddr + i + 6 + jc
                        if win[jc:jc + 2] == b"\x0f\x85":      # jne 正常分支 → 无条件跳
                            rel = struct.unpack_from("<i", win, jc + 2)[0]
                            patch = b"\xe9" + struct.pack("<i", rel + 1) + b"\x90"
                        elif win[jc:jc + 2] == b"\x0f\x84":    # je 已存在退出分支 → 抹掉
                            patch = b"\x90" * 6
                        elif win[jc] == 0x75:                  # 短 jne → 短 jmp（位移不变）
                            patch = b"\xeb" + win[jc + 1:jc + 2]
                        elif win[jc] == 0x74:                  # 短 je → 抹掉
                            patch = b"\x90\x90"
                        else:
                            break
                        if (rva, patch) not in patches:
                            patches.append((rva, patch))
                    break
                if not is64:
                    continue
            if tgt not in mutex_vas:
                continue
            window = sec[i + 6:i + 44]
            if b"\x48\x85\xc0" not in window:          # test rax,rax
                continue
            if b"\x3d\xb7\x00\x00\x00" not in window:  # cmp eax, 0xB7
                continue
            hit_gle = False
            for j in range(0, len(window) - 6):
                if window[j] == 0xFF and window[j + 1] == 0x15:
                    d2 = struct.unpack_from("<i", window, j + 2)[0]
                    tgt2 = base_va + i + 6 + j + 6 + d2
                    if tgt2 in gle_vas:
                        hit_gle = True
                        break
            if hit_gle:
                patches.append((vaddr + i, b"\x31\xc0\x90\x90\x90\x90"))
    return patches


CREATE_SUSPENDED = 0x4
CREATE_UNICODE_ENVIRONMENT = 0x400
PAGE_EXECUTE_READWRITE = 0x40

try:
    class _PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_void_p),
            ("Reserved3", ctypes.c_void_p),
        ]

    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
        wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID,
        wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION)]
    _kernel32.CreateProcessW.restype = wintypes.BOOL
    _kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    _kernel32.ResumeThread.restype = wintypes.DWORD
    _kernel32.VirtualProtectEx.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.VirtualProtectEx.restype = wintypes.BOOL
    _kernel32.WriteProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCVOID,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _kernel32.WriteProcessMemory.restype = wintypes.BOOL
    _kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.LPVOID,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _kernel32.ReadProcessMemory.restype = wintypes.BOOL
    HAS_MUTEX_PATCH = True
except Exception:
    HAS_MUTEX_PATCH = False


class PatchedProcess:
    """带内存补丁启动的进程，接口与 subprocess.Popen 对齐。"""

    def __init__(self, pid, handle):
        self.pid = pid
        self._handle = handle
        self._exit_code = None

    def poll(self):
        if self._handle is None:
            return self._exit_code
        if _kernel32.WaitForSingleObject(self._handle, 0) == WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD(0)
        _kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        _kernel32.CloseHandle(self._handle)
        self._handle = None
        self._exit_code = code.value
        return self._exit_code

    def terminate(self):
        if self._handle:
            _kernel32.TerminateProcess(self._handle, 1)

    kill = terminate


def launch_patched(argv, cwd, env, patches):
    """挂起启动 exe，往内存里写补丁，再恢复运行。"""
    if not HAS_MUTEX_PATCH:
        raise OSError("当前环境不支持内存补丁启动")
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    env_block = ctypes.create_unicode_buffer(
        "".join(f"{k}={v}\0" for k, v in items) + "\0")
    cmd_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = _PROCESS_INFORMATION()
    ok = _kernel32.CreateProcessW(
        argv[0], cmd_buf, None, None, False,
        CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT,
        ctypes.cast(env_block, ctypes.c_void_p), cwd,
        ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err))

    try:
        # 进程还挂着没跑起来，Toolhelp 快照拿不到模块，直接读 PEB 里的 ImageBase
        pbi = _PROCESS_BASIC_INFORMATION()
        ret_len = wintypes.ULONG(0)
        status = _ntdll.NtQueryInformationProcess(
            pi.hProcess, 0, ctypes.byref(pbi), ctypes.sizeof(pbi),
            ctypes.byref(ret_len))
        peb = pbi.PebBaseAddress or 0
        if status != 0 or not peb:
            raise OSError("取不到 PEB 地址")
        ptr_size = ctypes.sizeof(ctypes.c_void_p)
        image_base = ctypes.c_void_p(0)
        read = ctypes.c_size_t(0)
        if not _kernel32.ReadProcessMemory(
                pi.hProcess, peb + (0x10 if ptr_size == 8 else 0x08),
                ctypes.byref(image_base), ptr_size, ctypes.byref(read)):
            raise OSError("读取进程镜像基址失败")
        base = image_base.value or 0
        if not base:
            raise OSError("取不到进程基址")

        for rva, patch in patches:
            addr = base + rva
            old_prot = wintypes.DWORD(0)
            _kernel32.VirtualProtectEx(
                pi.hProcess, addr, len(patch),
                PAGE_EXECUTE_READWRITE, ctypes.byref(old_prot))
            written = ctypes.c_size_t(0)
            buf = ctypes.create_string_buffer(patch, len(patch))
            if not _kernel32.WriteProcessMemory(
                    pi.hProcess, addr, buf, len(patch),
                    ctypes.byref(written)) or written.value != len(patch):
                raise OSError("写进程内存失败")
            _kernel32.VirtualProtectEx(
                pi.hProcess, addr, len(patch), old_prot.value,
                ctypes.byref(old_prot))
        _kernel32.ResumeThread(pi.hThread)
    except Exception:
        _kernel32.TerminateProcess(pi.hProcess, 1)
        _kernel32.CloseHandle(pi.hThread)
        _kernel32.CloseHandle(pi.hProcess)
        raise

    _kernel32.CloseHandle(pi.hThread)
    return PatchedProcess(pi.dwProcessId, pi.hProcess)



_user32 = ctypes.WinDLL("user32", use_last_error=True)


# ---------------------------------------------------------------- 窗口识别
_WIN_ENUM_PROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


try:
    _user32.EnumWindows.argtypes = [_WIN_ENUM_PROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    _user32.SetWindowTextW.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    HAS_WIN_FIND = True
except Exception:
    HAS_WIN_FIND = False


def find_windows_by_pid(pid):
    """该进程的可见顶层窗口：[(hwnd, 标题)]。"""
    if not HAS_WIN_FIND:
        return []
    found = []

    def cb(hwnd, _lparam):
        p = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and _user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            _user32.GetWindowTextW(hwnd, buf, 512)
            if buf.value:
                found.append((hwnd, buf.value))
        return True

    _user32.EnumWindows(_WIN_ENUM_PROC(cb), 0)
    return found


def tag_windows(pid, tag, timeout=90.0):
    """给进程窗口标题加 [实例名] 前缀，方便区分是哪个实例。

    游戏是分步启动的：先弹 Initializing 之类的临时窗口，几秒后引擎才重写正式
    标题或新建真正的游戏主窗，而且引擎在启动期会反复重写标题。所以必须在整个
    启动窗口内持续跟踪——每次重新枚举该进程的可见窗口，标题没前缀就补上。
    原来的做法（打一次前缀、盯 0.8 秒就 return）跟不上引擎后续的标题更新，
    结果标题就卡在 Initializing。
    """
    if not HAS_WIN_FIND:
        return
    prefix = f"[{tag}] "
    end = time.time() + timeout
    while time.time() < end:
        for hwnd, title in find_windows_by_pid(pid):
            if not title.startswith(prefix):
                _user32.SetWindowTextW(hwnd, prefix + title)
        time.sleep(0.3)


def activate_window(pid):
    """把该进程的窗口恢复到前台。"""
    if not HAS_WIN_FIND:
        return False
    wins = find_windows_by_pid(pid)
    if not wins:
        return False
    hwnd = wins[0][0]
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)      # SW_RESTORE
    _user32.SetForegroundWindow(hwnd)
    return True


def first_window_rect(pid):
    """该进程第一个可见窗口的屏幕矩形 (left, top, width, height)，找不到返回 None。"""
    if not HAS_WIN_FIND:
        return None
    wins = find_windows_by_pid(pid)
    if not wins:
        return None
    r = _RECT()
    if not _user32.GetWindowRect(wins[0][0], ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)



MIRROR_DIR_NAME = "多开临时"


def _mirror_path(exe, inst):
    """实例影子目录统一放游戏目录下 多开临时 里的 tag 子目录（AAA/BBB/CCC/DDD）。
    镜像和原游戏必然同盘，硬链接一定可用；路径短、直观，不再用 数据/instances 里的长 id。"""
    return os.path.join(os.path.dirname(exe), MIRROR_DIR_NAME,
                        inst.get("tag") or inst["id"])


# 运行时会被改写的配置/存档/锁文件通常很小（几 KB ~ 几百 KB），资源包则几百 MB。
# 小文件若用硬链接，所有实例共享同一份数据，一个实例写了锁文件其它实例就被单开
# 检测挡住退出。所以小文件独立拷贝，大文件才硬链接（共享只读层 + 独立可写层，
# 等同沙盘原理，但无驱动、几乎不占额外空间）。
_MIRROR_COPY_MAX = 5 * 1024 * 1024      # 小于 5MB 的文件每个实例独立一份

# 只读资源：音频/图片/视频/字体/打包资源，运行时不会被改写，一律硬链接（零开销不占空间）。
# 不认识的扩展名（配置/存档/锁等）仍按大小独立拷贝，宁可多拷几个小文件也更保险。
_LINK_EXT = {
    ".wav", ".wcg", ".mp3", ".ogg", ".flac", ".wma", ".aac", ".acm", ".m4a",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tga", ".psd",
    ".mpg", ".mpeg", ".avi", ".mp4", ".mkv", ".wmv", ".webm",
    ".ttf", ".otf", ".ttc",
    ".pfs", ".arc", ".pak", ".xp3", ".tsc", ".lwg", ".msk", ".int",
    ".dll",   # Unity/引擎程序集只读，运行时不会写回（exe 仍独立拷贝，不走这里）
}

# 只读资源目录：Unity 的数据目录（*_Data）和 MonoBleedingEdge 运行库运行时不写回，
# 整目录硬链接省空间。存档/配置一般在数据目录之外（如独立的"解锁"目录），不受影响。
_LINK_DIR_MARKS = ("streamingassets", "monobleedingedge")
_DATA_SUFFIX = "_data"   # Landmine Girl_Data 这类 Unity 数据目录

def _in_readonly_dir(root, game_dir):
    """root（含自身）是否位于只读资源目录内。"""
    parts = os.path.relpath(root, game_dir).replace("\\", "/").lower().split("/")
    if parts[0] == ".":
        return False
    if any(m in parts for m in _LINK_DIR_MARKS):
        return True
    # 数据目录本身及其子目录：Landmine Girl_Data/...
    return bool(parts[0].endswith(_DATA_SUFFIX))

# BGI（Buriko General Interpreter）引擎把单开互斥体名和共享内存名硬编码在 exe 里，
# 所有副本用同一个全局对象，第二个实例就被挡掉。影子副本里等长改写成实例专属名字。
_BGI_MUTEX_RE = re.compile(rb"(Buriko General Interpreter for )(.+?)( is executing\.)", re.S)
_BGI_FMO_RE = re.compile(rb"(FMO%\.8x)(ForBGI)")


def _inst_token(inst_id, n):
    """用实例编号生成长度恰为 n 的 ASCII 标识（等长替换用）。"""
    digits = "".join(c for c in str(inst_id) if c.isdigit()) or str(inst_id) or "1"
    return (digits * (n // len(digits) + 1)).encode("ascii", "ignore")[:n]


def patch_bgi_names(path, inst_id):
    """BGI 引擎影子 exe 里按实例改单开互斥体/共享内存名（等长，不改文件大小）。
    非 BGI 引擎不动。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
        if b"Buriko General Interpreter" not in data and b"ForBGI" not in data:
            return False
        changed = [False]

        def mutex_sub(m):
            old = m.group(2)
            new = _inst_token(inst_id, len(old))
            if new == old:
                return m.group(0)
            changed[0] = True
            return m.group(1) + new + m.group(3)

        data = _BGI_MUTEX_RE.sub(mutex_sub, data)

        def fmo_sub(m):
            old = m.group(2)
            new = _inst_token(inst_id, len(old))
            if new == old:
                return m.group(0)
            changed[0] = True
            return m.group(1) + new

        data = _BGI_FMO_RE.sub(fmo_sub, data)
        if changed[0]:
            with open(path, "wb") as f:
                f.write(data)
        return changed[0]
    except OSError:
        return False


def apply_file_patches(path, patches):
    """把 [(RVA, 补丁字节)] 写进影子 exe 文件（影子是独立副本，不碰原游戏）。
    已是目标字节就跳过，幂等。返回实际改写处数。"""
    if not patches:
        return 0
    try:
        _ib, sections, _imps = _pe_parse(path)
        data = bytearray(open(path, "rb").read())
        changed = 0
        for rva, patch in patches:
            off = None
            for vaddr, vsize, rawptr, rawsize in sections:
                if vaddr <= rva < vaddr + max(vsize, rawsize):
                    off = rawptr + (rva - vaddr)
                    break
            if off is None or off + len(patch) > len(data):
                continue
            if data[off:off + len(patch)] == patch:
                continue
            data[off:off + len(patch)] = patch
            changed += 1
        if changed:
            with open(path, "wb") as f:
                f.write(data)
        return changed
    except (OSError, ValueError):
        return 0


def _boot_has_single_instance(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return any(ln.strip().lower().startswith("single-instance")
                       for ln in f)
    except OSError:
        return False


def _strip_single_instance_config(path):
    """Unity 2018.4 的 boot.config 只要存在 single-instance 键就强制单开
    （空值也算），第二个实例启动即退出。影子副本里删掉该行。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        keep = [ln for ln in lines
                if not ln.strip().lower().startswith("single-instance")]
        if len(keep) != len(lines):
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.writelines(keep)
            return True
    except OSError:
        pass
    return False


def _ensure_boot_shadow(src, dst):
    """保证影子里的 boot.config 是独立副本并去掉 single-instance 行。"""
    if not _boot_has_single_instance(src):
        return
    try:
        if os.path.exists(dst) and os.path.samefile(src, dst):
            os.remove(dst)
        if not os.path.exists(dst):
            shutil.copy2(_long_path(src), _long_path(dst))
        _strip_single_instance_config(dst)
    except OSError:
        pass


def _mirror_ready_ok(mirror, exe, inst):
    """影子目录已建好且游戏主 exe 没变 → 直接复用，不再逐个文件重扫。"""
    launch = os.path.join(mirror, os.path.basename(exe))
    marker = os.path.join(mirror, ".mirror_ready")
    if not os.path.isfile(launch) or not os.path.isfile(marker):
        return False
    try:
        st = os.stat(exe)
        sig = "|".join((os.path.basename(exe), str(st.st_size),
                        str(int(st.st_mtime)), str(inst["id"])))
        with open(marker, "r", encoding="utf-8") as f:
            return f.read().strip() == sig
    except OSError:
        return False


LAST_MIRROR_ERROR = ""   # 建影子失败时记录原因，供界面日志显示


def _long_path(p):
    """给绝对路径加 \\\\?\\ 前缀，绕过 Windows 260 字符路径上限。
    游戏资源名很长（打包的 .bundle），影子目录再套一层就会超限导致复制失败。"""
    if os.name != "nt" or not p:
        return p
    p = os.path.abspath(p)
    if p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\" + p


def prepare_game_mirror(exe, inst, progress=None, patches=None):
    """给实例建一份「影子游戏目录」，返回其中 exe 的路径（失败回退原 exe）。

    Windows 的「按应用音频路由」是按 exe 完整路径存策略的，同一个 exe 的所有实例
    共用一条策略，没法分别指定声卡。这里按原结构建一份镜像，每个实例从自己的路径
    启动 = Windows 眼中的不同应用，声卡就能各配各的。音频/图片/视频/字体/资源包
    这类只读资源一律硬链接（零开销不占空间）；配置/存档/锁和 exe 独立拷贝，避免
    多实例共享同一份导致单开检测误判或存档串档。

    progress(fraction, name, action)：可选进度回调，fraction 0~1，
    name 当前文件名，action 为「复制」「硬链接」「已有」或空。
    """
    global LAST_MIRROR_ERROR
    LAST_MIRROR_ERROR = ""
    game_dir = os.path.dirname(exe)
    mirror = _mirror_path(exe, inst)
    launch_exe = os.path.join(mirror, os.path.basename(exe))
    if _mirror_ready_ok(mirror, exe, inst):
        for root, dirs, files in os.walk(mirror):
            if "boot.config" in files:
                rel = os.path.relpath(root, mirror)
                _ensure_boot_shadow(os.path.join(game_dir, rel, "boot.config"),
                                    os.path.join(root, "boot.config"))
        apply_file_patches(launch_exe, patches or [])
        if progress:
            progress(1.0, "影子目录已就绪，直接复用", "复用")
        return launch_exe
    try:
        # 先收集全部条目，按扩展名决定独立拷贝还是硬链接
        items = []
        for root, dirs, files in os.walk(game_dir):
            dirs[:] = [d for d in dirs if d != MIRROR_DIR_NAME]
            rel = os.path.relpath(root, game_dir)
            dst_root = mirror if rel == "." else os.path.join(mirror, rel)
            for fn in files:
                src = os.path.join(root, fn)
                is_exe = (os.path.normcase(src) == os.path.normcase(exe))
                ext = os.path.splitext(fn)[1].lower()
                # exe 必须独立一份（BGI 要改互斥体名）；只读资源一律硬链接；
                # 其余小文件（配置/存档/锁）独立拷贝，大文件硬链接
                # .ini 一律独立复制：多为用户配置/锁定状态，硬链接会多实例串配置
                readonly = (ext != ".ini"
                            and (ext in _LINK_EXT or _in_readonly_dir(root, game_dir)))
                is_boot = fn.lower() == "boot.config"
                need_copy = is_exe or (
                    is_boot and _boot_has_single_instance(src)) or (
                    not readonly and os.path.getsize(src) < _MIRROR_COPY_MAX)
                items.append((src, os.path.join(dst_root, fn), need_copy, is_boot))
        total = len(items) or 1
        done = 0
        if progress:
            progress(0.0, "", "")
        for src, dst, need_copy, is_boot in items:
            # 超长路径用 \\?\ 前缀，否则长资源名复制会 WinError 3 失败
            src_l, dst_l = _long_path(src), _long_path(dst)
            os.makedirs(os.path.dirname(dst_l), exist_ok=True)
            action = "已有"
            if need_copy:
                # 已存在但与源是同一份（旧版硬链接留下的）→ 换成独立拷贝
                if os.path.exists(dst_l) and os.path.samefile(src_l, dst_l):
                    os.remove(dst_l)
                if not os.path.exists(dst_l):
                    shutil.copy2(src_l, dst_l)
                    action = "复制"
                if is_boot:
                    _strip_single_instance_config(dst_l)
            else:
                # 已存在但不是硬链接（旧版独立拷贝留下的）→ 删掉换成硬链接
                if os.path.exists(dst_l) and not os.path.samefile(src_l, dst_l):
                    os.remove(dst_l)
                if not os.path.exists(dst_l):
                    os.link(src_l, dst_l)
                    action = "硬链接"
            done += 1
            if progress:
                progress(done / total, os.path.basename(src), action)
        patch_bgi_names(launch_exe, inst["id"])
        apply_file_patches(launch_exe, patches or [])
        try:
            st = os.stat(exe)
            sig = "|".join((os.path.basename(exe), str(st.st_size),
                            str(int(st.st_mtime)), str(inst["id"])))
            with open(os.path.join(mirror, ".mirror_ready"), "w",
                      encoding="utf-8") as f:
                f.write(sig)
        except OSError:
            pass
        if progress:
            progress(1.0, "完成", "完成")
        return launch_exe
    except OSError as exc:
        LAST_MIRROR_ERROR = f"{type(exc).__name__}: {exc}"
        return exe
    except Exception as exc:
        LAST_MIRROR_ERROR = f"{type(exc).__name__}: {exc}"
        return exe


def _force_rmtree(path, tries=8):
    r"""彻底删除目录：超长路径加 \\?\ 前缀、去掉只读属性、被刚退出的进程短暂占用时重试。
    返回 True 表示目录已不存在。"""
    if not os.path.isdir(_long_path(path)):
        return True

    def _onerr(func, p, exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    for _ in range(tries):
        try:
            shutil.rmtree(_long_path(path), onerror=_onerr)
        except OSError:
            pass
        if not os.path.isdir(_long_path(path)):
            return True
        time.sleep(0.5)
    return False


def remove_game_mirror(exe, inst):
    """删掉实例的影子目录（硬链接只删链接，原游戏文件不受影响）。"""
    tag = inst.get("tag") or inst["id"]
    for path in (os.path.join(instance_dir(inst), "game"),
                 os.path.join(os.path.dirname(exe), MIRROR_DIR_NAME, tag)):
        if os.path.isdir(path):
            _force_rmtree(path)
    outer = os.path.join(os.path.dirname(exe), MIRROR_DIR_NAME)
    for _ in range(3):
        try:
            if os.path.isdir(outer) and not os.listdir(outer):
                os.rmdir(outer)
            break
        except OSError:
            time.sleep(0.3)



# ---------------------------------------------------------------- 环境隔离
def _seed_godot_save(exe, roaming):
    """把真实 APPDATA 下所有 Godot 游戏的存档复制进实例隔离环境（一次性）。

    Godot 的 user:// 有的在 %APPDATA%\\Godot\\app_userdata\\<游戏名>，有的游戏
    自定义成 %APPDATA%\\<游戏名>。环境隔离后实例看到的是空目录，满存档游戏就被
    当成新档。以「目录里有 logs/godot*.log」为信号扫描全部 user 目录（不靠 exe
    名猜，exe 名和目录名经常对不上），把存档类文件按相对 APPDATA 的路径复制过去；
    排除 shader_cache/cache/logs/vulkan 这类可重建数据；单个文件已存在就不覆盖，
    保留实例自己玩出来的进度。
    """
    appdata = os.environ.get("APPDATA", "")
    if not appdata or not os.path.isdir(appdata):
        return

    # 找所有 Godot user 目录：其 logs/ 下有 godot*.log
    user_dirs = []
    for root, dirs, files in os.walk(appdata):
        depth = root[len(appdata):].count(os.sep)
        if depth > 5:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs
                   if d.lower() not in ("shader_cache", "cache", "vulkan")]
        if os.path.basename(root).lower() == "logs" and any(
                f.startswith("godot") and f.endswith(".log") for f in files):
            user_dirs.append(os.path.dirname(root))

    skip_dirs = {"logs", "shader_cache", "cache", "vulkan"}
    for src in user_dirs:
        rel = os.path.relpath(src, appdata)
        dst = os.path.join(roaming, rel)
        for sroot, sdirs, sfiles in os.walk(src):
            sdirs[:] = [d for d in sdirs if d.lower() not in skip_dirs]
            droot = os.path.join(dst, os.path.relpath(sroot, src))
            os.makedirs(droot, exist_ok=True)
            for fn in sfiles:
                sp = os.path.join(sroot, fn)
                dp = os.path.join(droot, fn)
                if os.path.exists(dp):
                    continue          # 实例已有该文件（自己玩出来的）就不覆盖
                try:
                    shutil.copy2(sp, dp)
                except OSError:
                    pass


def build_env(inst):
    """把与用户数据相关的环境变量指向实例专属目录。"""
    root = instance_dir(inst)
    roaming = os.path.join(root, "AppData", "Roaming")
    local = os.path.join(root, "AppData", "Local")
    temp = os.path.join(root, "Temp")
    home = os.path.join(root, "Home")
    for p in (roaming, local, temp, home):
        os.makedirs(p, exist_ok=True)
    _seed_godot_save(inst.get("exe"), roaming)

    env = os.environ.copy()
    env["APPDATA"] = roaming
    env["LOCALAPPDATA"] = local
    env["TEMP"] = temp
    env["TMP"] = temp
    if inst.get("deep"):
        # 深度隔离：连用户主目录一起重定向，适合把登录态存别处的程序。
        env["USERPROFILE"] = home
        env["HOME"] = home
        if "HOMEDRIVE" in env:
            env["HOMEDRIVE"] = os.path.splitdrive(home)[0] or "C:"
        if "HOMEPATH" in env:
            env["HOMEPATH"] = os.path.splitdrive(home)[1] or "\\"
    return env


def split_args(argstr):
    """按空格拆分参数，支持用双引号包裹带空格的参数。"""
    return re.findall(r'"([^"]*)"|(\S+)', argstr or "")


def build_cmd(inst):
    argv = [inst["exe"]]
    for quoted, plain in split_args(inst.get("args", "")):
        argv.append(quoted if quoted else plain)
    return argv


# ---------------------------------------------------------------- Electron 多开隔离
def _read_asar_app_name(game_dir):
    """从 Electron 的 resources/app.asar 里读 package.json 的 name（决定真实 userData 目录名）。"""
    asar = os.path.join(game_dir, "resources", "app.asar")
    if not os.path.isfile(asar):
        return ""
    try:
        with open(asar, "rb") as f:
            raw = f.read(16)
            if len(raw) < 16:
                return ""
            _a, _b, json_size, _d = struct.unpack("<IIII", raw)
            f.seek(16)
            txt = f.read(json_size).decode("utf-8", "ignore")
            hdr, _ = json.JSONDecoder().raw_decode(txt)
            meta = hdr.get("files", {}).get("package.json") or {}
            if "files" in meta or not meta.get("size"):
                return ""
            f.seek(8 + 4 + json_size + int(meta["offset"]))
            pkg = json.loads(f.read(int(meta["size"])).decode("utf-8", "ignore"))
            return str(pkg.get("productName") or pkg.get("name") or "")
    except Exception:
        return ""


_ELECTRON_SKIP_DIRS = {"cache", "gpucache", "code cache", "shadercache",
                       "grshadercache", "dawncache", "dawngraphitecache",
                       "dawnwebgpucache", "crashpad", "logs"}


def _seed_electron_userdata(real, dst):
    """把真实 userData 里的存档/配置补进实例目录（不覆盖实例已有进度、不拷缓存与锁文件）。"""
    if not os.path.isdir(real):
        return
    for root, dirs, files in os.walk(real):
        dirs[:] = [d for d in dirs if d.lower() not in _ELECTRON_SKIP_DIRS]
        rel = os.path.relpath(root, real)
        droot = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(droot, exist_ok=True)
        for fn in files:
            if fn.lower().startswith("singleton"):
                continue
            sp = os.path.join(root, fn)
            dp = os.path.join(droot, fn)
            if os.path.exists(dp):
                continue
            try:
                shutil.copy2(sp, dp)
            except OSError:
                pass


def electron_isolate_args(exe, inst):
    """Electron 游戏多开：Chromium 的 userData 用系统真实 %APPDATA% 拼出来，APPDATA
    环境变量重定向对它无效，多实例共用同一 userData 会被 app.requestSingleInstanceLock()
    判成单开（第二个直接退出）。给每个实例指定独立的 --user-data-dir，并把真实 userData
    里的存档一次性补进去继承存档。非 Electron 游戏返回空列表，不影响其他游戏。"""
    game_dir = os.path.dirname(exe)
    has_asar = os.path.isfile(os.path.join(game_dir, "resources", "app.asar"))
    has_app = os.path.isdir(os.path.join(game_dir, "resources", "app"))
    if not (has_asar or has_app):
        return []
    ud = os.path.join(instance_dir(inst), "userdata")
    os.makedirs(ud, exist_ok=True)
    appdata = os.environ.get("APPDATA", "")
    cands = []
    name = _read_asar_app_name(game_dir)
    if name:
        cands.append(name)
    base = os.path.splitext(os.path.basename(exe))[0]
    if base:
        cands.append(base)
    for cand in cands:
        real = os.path.join(appdata, cand) if appdata else ""
        if real and os.path.isdir(real):
            _seed_electron_userdata(real, ud)
            break
    return [f"--user-data-dir={ud}"]

