"""dnd.py — tkinter 窗口拖拽文件支持（子类化窗口过程拦截 WM_DROPFILES）。"""
import ctypes
import os
from ctypes import wintypes

# ---------------------------------------------------------------- 拖拽 EXE
# tkinter 原生不支持文件拖放，这里用 ctypes 给窗口挂上 WS_EX_ACCEPTFILES
# 并子类化窗口过程，拦截 WM_DROPFILES 拿到拖入的文件路径。
WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
GA_ROOT = 2

_dnd_registry = {}      # hwnd -> {"old": 旧窗口过程, "proc": 回调引用防 GC}

if os.name == "nt":
    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        _LONG_PTR = ctypes.c_ssize_t
        _WNDPROC = ctypes.WINFUNCTYPE(
            _LONG_PTR, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        if ctypes.sizeof(ctypes.c_void_p) == 8:
            _SetWindowLongPtr = _user32.SetWindowLongPtrW
        else:
            _SetWindowLongPtr = _user32.SetWindowLongW
        _SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
        _SetWindowLongPtr.restype = _LONG_PTR

        _user32.CallWindowProcW.argtypes = [
            _LONG_PTR, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM]
        _user32.CallWindowProcW.restype = _LONG_PTR
        _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        _user32.GetAncestor.restype = wintypes.HWND

        _shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        _shell32.DragQueryFileW.argtypes = [
            wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        _shell32.DragQueryFileW.restype = wintypes.UINT
        _shell32.DragFinish.argtypes = [wintypes.HANDLE]
        HAS_DND = True
    except Exception:
        HAS_DND = False
else:
    HAS_DND = False


def _root_hwnd(widget):
    child = widget.winfo_id()
    return _user32.GetAncestor(child, GA_ROOT) or child


def enable_drop(widget, callback, tk_root):
    """让窗口接受拖入的文件；callback(paths) 在事件循环里被调用。

    注意：wndproc 是 ctypes 回调，运行在 Tcl 主循环释放 GIL 的上下文中，
    里面只能做纯 Python 操作（记下路径），不能调 Tk 的 after/after_idle，
    否则会触发 PyEval_RestoreThread 崩溃。所以用 widget.after 定时轮询。
    """
    if not HAS_DND:
        return False
    try:
        hwnd = _root_hwnd(widget)
    except Exception:
        return False

    # 同一窗口重复挂载：先把旧的窗口过程恢复回去
    old_state = _dnd_registry.pop(hwnd, None)
    if old_state and old_state.get("old"):
        try:
            _SetWindowLongPtr(hwnd, GWLP_WNDPROC, old_state["old"])
        except Exception:
            pass

    state = {"old": 0, "proc": None, "pending": []}

    def wndproc(h, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                paths = []
                try:
                    count = _shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                    for i in range(count):
                        n = _shell32.DragQueryFileW(wparam, i, None, 0)
                        buf = ctypes.create_unicode_buffer(n + 1)
                        _shell32.DragQueryFileW(wparam, i, buf, n + 1)
                        if buf.value:
                            paths.append(buf.value)
                finally:
                    _shell32.DragFinish(wparam)
                if paths:
                    state["pending"].extend(paths)
            except Exception:
                pass
            return 0
        old = state.get("old")
        if old:
            return _user32.CallWindowProcW(old, h, msg, wparam, lparam)
        return 0

    proc = _WNDPROC(wndproc)
    old = _SetWindowLongPtr(
        hwnd, GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p).value)
    if not old:
        return False
    state["old"] = old
    state["proc"] = proc
    _dnd_registry[hwnd] = state
    _shell32.DragAcceptFiles(hwnd, True)

    def poll():
        try:
            if not widget.winfo_exists():
                return
        except Exception:
            return
        if state["pending"]:
            paths = list(state["pending"])
            state["pending"].clear()
            try:
                callback(paths)
            except Exception:
                pass
        try:
            widget.after(120, poll)
        except Exception:
            pass

    widget.after(120, poll)
    return True


def disable_drop(widget):
    if not HAS_DND:
        return
    try:
        hwnd = _root_hwnd(widget)
    except Exception:
        return
    state = _dnd_registry.pop(hwnd, None)
    if state and state.get("old"):
        try:
            _SetWindowLongPtr(hwnd, GWLP_WNDPROC, state["old"])
        except Exception:
            pass


def pick_exe_path(paths):
    """从拖入的路径里挑一个文件：优先 .exe，忽略文件夹。"""
    files = [p for p in paths if os.path.isfile(p)]
    for p in files:
        if p.lower().endswith(".exe"):
            return p
    return files[0] if files else ""

