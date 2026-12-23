"""theme.py — 深/浅色主题、圆角按钮、圆角绘制、应用图标与 EXE 图标。"""
import base64
import ctypes
import math
import os
import struct
import zlib
from ctypes import wintypes

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

_user32 = ctypes.WinDLL("user32", use_last_error=True)
GA_ROOT = 2


# ---------------------------------------------------------------- EXE 图标
_ICON_CACHE = {}


def _png_bytes(w, h, rgba):
    """RGBA 像素 -> PNG 字节（纯标准库）。"""
    raw = b"".join(b"\x00" + bytes(rgba[y * w * 4:(y + 1) * w * 4]) for y in range(h))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _default_icon_rgba(size=32):
    """没取到图标时的占位：accent 圆角块。"""
    px = bytearray(size * size * 4)
    r = size / 2 - 2
    c = size / 2
    for y in range(size):
        for x in range(size):
            if (x + 0.5 - c) ** 2 + (y + 0.5 - c) ** 2 <= r * r:
                i = (y * size + x) * 4
                px[i:i + 4] = bytes((76, 141, 255, 255))
    return bytes(px)


def _extract_icon_rgba(path, size=32):
    """从 exe 提取 size×size 图标为 RGBA 字节串；失败返回 None。"""
    if os.name != "nt" or not os.path.isfile(path):
        return None
    try:
        user32 = ctypes.WinDLL("user32")
        gdi32 = ctypes.WinDLL("gdi32")
        shell32 = ctypes.WinDLL("shell32")

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                        ("bmiColors", wintypes.DWORD * 3)]

        shell32.ExtractIconExW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint]
        shell32.ExtractIconExW.restype = ctypes.c_uint
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.DrawIconEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        user32.DrawIconEx.restype = ctypes.c_int
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]

        large = ctypes.c_void_p()
        small = ctypes.c_void_p()
        n = shell32.ExtractIconExW(path, 0, ctypes.byref(large), ctypes.byref(small), 1)
        if n <= 0 or not large.value:
            return None
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = size
        bmi.bmiHeader.biHeight = -size
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hdc = user32.GetDC(None)
        memdc = gdi32.CreateCompatibleDC(hdc)
        hbmp = gdi32.CreateDIBSection(
            memdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        old = gdi32.SelectObject(memdc, hbmp)
        ctypes.memset(bits, 0, size * size * 4)
        user32.DrawIconEx(memdc, 0, 0, large, size, size, 0, None, 3)
        raw = ctypes.string_at(bits, size * size * 4)
        gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(memdc)
        user32.ReleaseDC(None, hdc)
        user32.DestroyIcon(large)
        if small.value:
            user32.DestroyIcon(small)
        has_alpha = any(raw[3::4])
        out = bytearray(len(raw))
        for i in range(0, len(raw), 4):
            out[i] = raw[i + 2]       # R
            out[i + 1] = raw[i + 1]   # G
            out[i + 2] = raw[i]       # B
            out[i + 3] = raw[i + 3] if has_alpha else 255
        return bytes(out)
    except Exception:
        return None


def _extract_exe_icon_resource(path, size=32):
    """直接读 PE 资源里的图标（RT_GROUP_ICON / RT_ICON），返回 ("png", bytes, w, h)
    或 ("rgba", bytes, w, h)；读不到返回 None。

    ExtractIconEx/DrawIconEx 画到 DIB 上容易把 32 位 alpha 弄丢（图标发灰/变形），
    直接解析 exe 里的图标帧最稳：32bpp DIB 自己解 BGRA，PNG 帧直接拿来用。
    """
    try:
        data = open(path, "rb").read()
        if data[:2] != b"MZ" or not os.path.isfile(path):
            return None
        pe_off = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe_off:pe_off + 4] != b"PE\0\0":
            return None
        coff = pe_off + 4
        _, nsec, _, _, _, opt_size, _ = struct.unpack_from(
            "<HHIIIHH", data, coff)
        opt = coff + 20
        magic = struct.unpack_from("<H", data, opt)[0]
        dd_off = opt + (112 if magic == 0x20B else 96)
        res_rva, _ = struct.unpack_from("<II", data, dd_off + 16)
        if not res_rva:
            return None
        sections = []
        sec_off = opt + opt_size
        for i in range(nsec):
            s = data[sec_off + i * 40: sec_off + (i + 1) * 40]
            vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", s, 8)
            sections.append((vaddr, max(vsize, rawsize), rawptr))

        def r2o(rva):
            for va, vs, rp in sections:
                if va <= rva < va + vs:
                    return rp + rva - va
            return None

        def dir_entries(dir_rva):
            off = r2o(dir_rva)
            if off is None:
                return []
            n_named, n_id = struct.unpack_from("<HH", data, off + 12)
            res = []
            for i in range(n_named + n_id):
                name_or_id, offset = struct.unpack_from("<II", data, off + 16 + i * 8)
                res.append((name_or_id, offset))
            return res

        groups, icons = {}, {}
        for tid, toff in dir_entries(res_rva):
            if not (toff & 0x80000000):
                continue
            tdir = res_rva + (toff & 0x7FFFFFFF)
            for iid, ioff in dir_entries(tdir):
                if not (ioff & 0x80000000):
                    continue
                leafs = dir_entries(res_rva + (ioff & 0x7FFFFFFF))
                if not leafs:
                    continue
                doff = r2o(res_rva + (leafs[0][1] & 0x7FFFFFFF))
                if doff is None:
                    continue
                drva, dsize = struct.unpack_from("<II", data, doff)
                src = r2o(drva)
                if src is None:
                    continue
                blob = data[src:src + dsize]
                tid_low = tid & 0xFFFF
                if tid_low == 14:
                    groups[iid & 0xFFFF] = blob
                elif tid_low == 3:
                    icons[iid & 0xFFFF] = blob

        frames = []        # 所有帧：(宽, 高, blob)，先按分辨率从大到小试
        for g in groups.values():
            if len(g) < 6:
                continue
            cnt = struct.unpack_from("<H", g, 4)[0]
            for i in range(cnt):
                w, h, _, _, _, bpp, nbytes, idx = struct.unpack_from(
                    "<BBBBHHIH", g, 6 + i * 14)
                w = w or 256
                h = h or 256
                blob = icons.get(idx & 0xFFFF)
                if blob and w >= 16:
                    frames.append((w, h, blob))
        frames.sort(key=lambda f: -f[0])
        for w, h, blob in frames:          # 优先大图缩小（小尺寸帧常是简化版圆章）
            rgba = None
            if blob[:8] == b"\x89PNG\r\n\x1a\n":
                dec = _decode_png_rgba(blob)
                if dec:
                    rgba = dec
            else:
                rgba = _decode_dib32_rgba(blob)
            if not rgba:
                continue
            rw, rh, pix = rgba
            if rw == size and rh == size:
                return ("rgba", pix, rw, rh)
            return ("rgba", _downscale_rgba(pix, rw, rh, size), size, size)
        return None
    except Exception:
        return None


def _decode_dib32_rgba(blob):
    """解 32bpp DIB 图标帧 -> (w, h, RGBA bytes)。"""
    if len(blob) < 40:
        return None
    bw = struct.unpack_from("<i", blob, 4)[0]
    bh = struct.unpack_from("<i", blob, 8)[0]
    bpp = struct.unpack_from("<H", blob, 14)[0]
    if bpp != 32 or bw <= 0 or bh == 0:
        return None
    rh = abs(bh) // 2
    xor = blob[40:40 + bw * rh * 4]
    if len(xor) < bw * rh * 4:
        return None
    mask_off = 40 + bw * rh * 4
    mask_row = ((bw + 31) // 32) * 4
    mask = blob[mask_off:mask_off + mask_row * rh]
    bottom_up = bh > 0
    has_alpha = any(xor[3::4])
    out = bytearray(bw * rh * 4)
    for y in range(rh):
        sy = (rh - 1 - y) if bottom_up else y
        sr = sy * bw * 4
        dr = y * bw * 4
        mr = sy * mask_row
        for x in range(bw):
            si = sr + x * 4
            di = dr + x * 4
            b, g, r, a = xor[si], xor[si + 1], xor[si + 2], xor[si + 3]
            if not has_alpha:
                bit = (mask[mr + x // 8] >> (7 - (x % 8))) & 1 if mr + x // 8 < len(mask) else 1
                a = 0 if bit else 255
            out[di:di + 4] = bytes((r, g, b, a))
    return bw, rh, bytes(out)


def _decode_png_rgba(png):
    """最小 PNG 解码（8 位 RGB/RGBA、非隔行），返回 (w, h, RGBA bytes) 或 None。"""
    try:
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        pos, idat = 8, b""
        w = h = ctype = 0
        while pos + 8 <= len(png):
            ln, typ = struct.unpack_from(">I4s", png, pos)
            pos += 8
            data = png[pos:pos + ln]
            pos += ln + 4
            if typ == b"IHDR":
                w, h, bitd, ctype, _, _, interlace = struct.unpack(">IIBBBBB", data)
                if bitd != 8 or interlace != 0 or ctype not in (2, 6):
                    return None
            elif typ == b"IDAT":
                idat += data
            elif typ == b"IEND":
                break
        raw = zlib.decompress(idat)
        ch = 4 if ctype == 6 else 3
        stride = w * ch
        out = bytearray(w * h * 4)
        prev = bytearray(stride)
        p = 0
        for y in range(h):
            f = raw[p]
            p += 1
            line = bytearray(raw[p:p + stride])
            p += stride
            if f == 1:
                for i in range(ch, stride):
                    line[i] = (line[i] + line[i - ch]) & 255
            elif f == 2:
                for i in range(stride):
                    line[i] = (line[i] + prev[i]) & 255
            elif f == 3:
                for i in range(stride):
                    a = line[i - ch] if i >= ch else 0
                    line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
            elif f == 4:
                for i in range(stride):
                    a = line[i - ch] if i >= ch else 0
                    b = prev[i]
                    c = prev[i - ch] if i >= ch else 0
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    line[i] = (line[i] + pr) & 255
            if ch == 4:
                out[y * w * 4:(y + 1) * w * 4] = line
            else:
                # 直接写入 out：bytearray 切片是副本，写到副本上会全丢（图标全透明）
                base = y * w * 4
                for x in range(w):
                    o = base + x * 4
                    out[o:o + 3] = line[x * 3:x * 3 + 3]
                    out[o + 3] = 255
            prev = line
        return w, h, bytes(out)
    except Exception:
        return None


def _downscale_rgba(rgba, w, h, size):
    """区域平均缩小到 size×size（预乘 alpha，避免边缘发黑）。"""
    out = bytearray(size * size * 4)
    for y in range(size):
        y0, y1 = y * h // size, max(y * h // size + 1, (y + 1) * h // size)
        for x in range(size):
            x0, x1 = x * w // size, max(x * w // size + 1, (x + 1) * w // size)
            sr = sg = sb = sa = n = 0
            for yy in range(y0, min(y1, h)):
                base = yy * w * 4
                for xx in range(x0, min(x1, w)):
                    i = base + xx * 4
                    al = rgba[i + 3]
                    sr += rgba[i] * al
                    sg += rgba[i + 1] * al
                    sb += rgba[i + 2] * al
                    sa += al
                    n += 1
            di = (y * size + x) * 4
            if sa and n:
                out[di] = sr // sa
                out[di + 1] = sg // sa
                out[di + 2] = sb // sa
                out[di + 3] = sa // n
    return bytes(out)


def exe_icon(path, size=32):
    """取 exe 图标生成 tk.PhotoImage（带缓存；失败用默认图标）。"""
    key = (path, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    img = None
    try:
        frame = _extract_exe_icon_resource(path, size)
        if frame:
            kind, payload, w, h = frame
            png = payload if kind == "png" else _png_bytes(w, h, payload)
            img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
    except Exception:
        img = None
    if img is None:
        rgba = _extract_icon_rgba(path, size)   # 资源解析失败再退回 DrawIconEx
        if rgba is None:
            rgba = _default_icon_rgba(size)
        try:
            png = _png_bytes(size, size, rgba)
            img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
        except Exception:
            img = None
    _ICON_CACHE[key] = img
    return img


# ---------------------------------------------------------------- 界面主题（深/浅色）
DARK = {
    "bg": "#121417", "card": "#1B1E24", "card2": "#20242B",
    "border": "#2A2F38", "border_strong": "#363C47", "text": "#E9EBEF",
    "sub": "#949BAA", "faint": "#6E7686", "accent": "#4C8DFF",
    "accent_hover": "#6BA1FF", "hover": "#23272F", "ok": "#2FBF8F",
    "warn": "#E0A44A", "danger": "#FF7B7B", "danger_hover": "#3A2226",
    "danger_text": "#FF9A9A", "sel": "#243B63", "sel_text": "#FFFFFF",
    "row_sel": "#1C2638", "title_hover": "#23272F",
}
LIGHT = {
    "bg": "#F2F4F7", "card": "#FFFFFF", "card2": "#FFFFFF",
    "border": "#E4E7EC", "border_strong": "#D3D8E0", "text": "#14181F",
    "sub": "#6B7280", "faint": "#9AA1AC", "accent": "#2F6FED",
    "accent_hover": "#245BD0", "hover": "#F1F3F6", "ok": "#17A673",
    "warn": "#E8A33D", "danger": "#E5484D", "danger_hover": "#FBE9E9",
    "danger_text": "#C23636", "sel": "#DCE8FF", "sel_text": "#14181F",
    "row_sel": "#EEF4FF", "title_hover": "#E9ECF0",
}
C = dict(DARK)          # 当前生效的配色（setup_theme 会原地更新）
_DARK = True            # 当前是否深色（标题栏用）
FONT = "Microsoft YaHei UI"

_check_images = {}      # 复选框图片，保持引用防止被 GC
_CHECK_TICK = ((2, 7), (3, 8), (2, 8), (3, 9), (4, 9), (4, 10),
               (5, 9), (5, 10), (6, 8), (6, 9), (7, 7), (7, 8),
               (8, 6), (8, 7), (9, 5), (9, 6), (10, 4), (10, 5),
               (11, 3), (11, 4))


def _install_check_indicator(root, style):
    """clam 主题自带的选中标记是 X，换成传统对号 √。"""
    global _check_images
    if "CheckV.indicator" in style.element_names():   # 主题切换时不要重复建同名元素
        return
    _check_images = {}
    for key, on, dim in (("off", False, False), ("on", True, False),
                         ("off_dim", False, True), ("on_dim", True, True)):
        img = tk.PhotoImage(master=root, width=14, height=14)
        edge = C["faint"] if dim else C["border_strong"]
        inner = C["faint"] if dim else (C["accent"] if on else C["card2"])
        img.put(inner, (1, 1, 13, 13))
        img.put(edge, (0, 0, 14, 1))
        img.put(edge, (0, 13, 14, 14))
        img.put(edge, (0, 0, 1, 14))
        img.put(edge, (13, 0, 14, 14))
        if on:
            tick = C["card2"] if dim else "#FFFFFF"
            for x, y in _CHECK_TICK:
                img.put(tick, (x, y))
        _check_images[key] = img
    style.element_create(
        "CheckV.indicator", "image",
        _check_images["off"],                       # 未选中（默认图）
        ("selected", _check_images["on"]),          # 选中：√
        ("disabled", _check_images["off_dim"]))

    def _replace(items):
        out = []
        for name, opts in items:
            if name == "Checkbutton.indicator":
                name = "CheckV.indicator"
            children = opts.get("children")
            if children:
                opts = dict(opts)
                opts["children"] = _replace(children)
            out.append((name, opts))
        return out

    style.layout("TCheckbutton", _replace(style.layout("TCheckbutton")))


def setup_theme(root, dark=True):
    """深/浅色主题（clam 主题才允许自定义按钮/表头颜色）。"""
    global _DARK
    _DARK = bool(dark)
    C.clear()
    C.update(DARK if dark else LIGHT)
    root.configure(bg=C["bg"])
    root.option_add("*Font", (FONT, 10))
    root.option_add("*TCombobox*Listbox.background", C["card2"])
    root.option_add("*TCombobox*Listbox.foreground", C["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(".", background=C["bg"], foreground=C["text"],
                    bordercolor=C["border"], lightcolor=C["card"],
                    darkcolor=C["card"], focuscolor=C["accent"],
                    troughcolor=C["bg"])
    style.configure("TFrame", background=C["bg"])
    style.configure("TLabel", background=C["bg"], foreground=C["text"])
    style.configure("Sub.TLabel", background=C["bg"], foreground=C["sub"])
    style.configure("TButton", background=C["card2"], foreground=C["text"],
                    borderwidth=0, relief="flat", focusthickness=0, width=0,
                    padding=(9, 6), font=(FONT, 10))
    style.map("TButton",
              background=[("disabled", C["bg"]), ("pressed", C["accent_hover"]),
                          ("active", C["hover"])],
              foreground=[("disabled", C["faint"])])
    style.configure("Accent.TButton", background=C["accent"], foreground="#FFFFFF",
                    font=(FONT, 10, "bold"))
    style.map("Accent.TButton",
              background=[("disabled", C["card"]), ("pressed", C["accent_hover"]),
                          ("active", C["accent_hover"])],
              foreground=[("disabled", C["faint"]), ("active", "#FFFFFF")])
    style.configure("Danger.TButton", background=C["card2"], foreground=C["danger"])
    style.map("Danger.TButton", background=[("active", C["danger_hover"])],
              foreground=[("active", C["danger_text"])])
    style.configure("Treeview", background=C["card"], fieldbackground=C["card"],
                    foreground=C["text"], rowheight=34, borderwidth=0,
                    relief="flat", font=(FONT, 10))
    style.map("Treeview", background=[("selected", C["sel"])],
              foreground=[("selected", C["sel_text"])])
    style.configure("Treeview.Heading", background=C["card2"], foreground=C["sub"],
                    relief="flat", borderwidth=0, padding=(8, 9),
                    font=(FONT, 9, "bold"))
    style.map("Treeview.Heading", background=[("active", C["card2"])])
    style.configure("Vertical.TScrollbar", background=C["card2"], troughcolor=C["bg"],
                    bordercolor=C["bg"], arrowcolor=C["sub"], relief="flat")
    style.configure("TEntry", fieldbackground=C["card2"], foreground=C["text"],
                    bordercolor=C["border"], insertcolor=C["text"], padding=6)
    style.configure("TCombobox", fieldbackground=C["card2"], background=C["card2"],
                    foreground=C["text"], arrowcolor=C["sub"],
                    bordercolor=C["border"], padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", C["card2"])],
              foreground=[("readonly", C["text"])],
              selectbackground=[("readonly", C["card2"])],
              selectforeground=[("readonly", C["text"])],
              arrowcolor=[("active", C["accent"])])
    style.configure("TCheckbutton", background=C["bg"], foreground=C["text"],
                    indicatorcolor=C["card2"], font=(FONT, 10))
    style.map("TCheckbutton", background=[("active", C["bg"])],
              indicatorcolor=[("selected", C["accent"])])
    _install_check_indicator(root, style)
    return style


def dark_titlebar(win):
    """Win10 1809+ 标题栏跟随深浅色（DwmSetWindowAttribute 20）。"""
    try:
        win.update_idletasks()
        hwnd = _user32.GetAncestor(win.winfo_id(), GA_ROOT)
        on = ctypes.c_int(1 if _DARK else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
    except Exception:
        pass


def _app_icon_rgba(size=32):
    """自绘应用图标（仿 PyAudioRouter 的渐变圆角方块画法）：
    蓝渐变圆角方块 + 两个叠放的小窗口（多开），3 倍超采样抗锯齿。"""
    ss = 3

    def inside_rrect(x, y, x0, y0, x1, y1, r):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        cx = min(max(x, x0 + r), x1 - r)
        cy = min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    out = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            er = eg = eb = ea = 0.0
            for sy in range(ss):
                for sx in range(ss):
                    x = (px + (sx + 0.5) / ss) / size
                    y = (py + (sy + 0.5) / ss) / size
                    if not inside_rrect(x, y, 0, 0, 1, 1, 0.26):
                        continue
                    # 渐变底色：#4C8DFF（左上）→ #2F6FED（右下）
                    t = (x + y) / 2
                    r = 0x4C + (0x2F - 0x4C) * t
                    g = 0x8D + (0x6F - 0x8D) * t
                    b = 0xFF + (0xED - 0xFF) * t
                    # 后面那个窗口（白线框） + 前面那个窗口（实心白）
                    back_ring = (inside_rrect(x, y, 0.20, 0.22, 0.60, 0.58, 0.06)
                                 and not inside_rrect(x, y, 0.20 + 0.06, 0.22 + 0.06,
                                                      0.60 - 0.06, 0.58 - 0.06, 0.03))
                    front = inside_rrect(x, y, 0.42, 0.44, 0.80, 0.80, 0.06)
                    if back_ring or front:
                        r = g = b = 255.0
                    er += r
                    eg += g
                    eb += b
                    ea += 1.0
            if ea:
                cover = ea / (ss * ss)
                i = (py * size + px) * 4
                out[i] = int(round(er / ea))
                out[i + 1] = int(round(eg / ea))
                out[i + 2] = int(round(eb / ea))
                out[i + 3] = int(round(cover * 255))
    return bytes(out)


def app_icon_photo(size=32):
    key = ("__app_icon__", size)
    if key not in _ICON_CACHE:
        png = _png_bytes(size, size, _app_icon_rgba(size))
        _ICON_CACHE[key] = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
    return _ICON_CACHE[key]


def set_window_icon(win, sizes=(32, 16)):
    """用代码生成的图标设置窗口大/小图标（任务栏、Alt+Tab），不依赖任何图片/ico 文件。"""
    try:
        win.update_idletasks()
        hwnd = _user32.GetAncestor(win.winfo_id(), GA_ROOT)
        if not hwnd:
            return
        u32 = _user32
        u32.CreateIconFromResourceEx.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u32.CreateIconFromResourceEx.restype = ctypes.c_void_p
        u32.SendMessageW.argtypes = [
            ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.SendMessageW.restype = ctypes.c_ssize_t
        for size in sizes:
            png = _png_bytes(size, size, _app_icon_rgba(size))
            buf = ctypes.create_string_buffer(png, len(png))
            hicon = u32.CreateIconFromResourceEx(
                buf, len(png), True, 0x00030000, size, size, 0)
            if hicon:
                u32.SendMessageW(
                    hwnd, 0x0080, 1 if size >= 32 else 0, hicon)   # WM_SETICON
    except Exception:
        pass


def _round_rect(cv, x0, y0, x1, y1, r, **kw):
    """Canvas 画圆角矩形：四个角用真圆弧采样点（不用 smooth，避免被拉成近似直角）。"""
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    pts = []
    steps = 6
    for cx, cy, a0, a1 in (
            (x1 - r, y0 + r, -90, 0),      # 右上
            (x1 - r, y1 - r, 0, 90),       # 右下
            (x0 + r, y1 - r, 90, 180),     # 左下
            (x0 + r, y0 + r, 180, 270)):   # 左上
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            pts.extend((cx + r * math.cos(math.radians(a)),
                        cy + r * math.sin(math.radians(a))))
    return cv.create_polygon(pts, **kw)


class RoundButton(tk.Canvas):
    """圆角扁平按钮（和 PyAudioRouter 的按钮观感一致）。"""

    def __init__(self, master, text, command, kind="ghost", bg_key="bg",
                 font=None, padx=14, pady=6, radius=8):
        self._text = text
        self._command = command
        self._kind = kind
        self._font = font or (FONT, 10)
        self._bg_key = bg_key
        self._hover = False
        self._padx, self._pady, self._radius = padx, pady, radius
        super().__init__(master, highlightthickness=0, bd=0,
                         bg=C[bg_key], cursor="hand2")
        f = tkfont.Font(font=self._font)
        self._bw = f.measure(text) + padx * 2
        self._bh = f.metrics("linespace") + pady * 2
        self.configure(width=self._bw, height=self._bh)
        self.bind("<Button-1>", lambda _e: self._command())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self._draw()

    def _on_enter(self, _e):
        self._hover = True
        self._draw()

    def _on_leave(self, _e):
        self._hover = False
        self._draw()

    def _draw(self):
        self.delete("all")
        k = self._kind
        if k == "accent":
            fill = C["accent_hover"] if self._hover else C["accent"]
            fg, outline = "#FFFFFF", ""
        elif k == "danger":
            fill = C["danger_hover"] if self._hover else C["card"]
            fg = C["danger"]
            outline = C["border"]
        elif k == "title":
            fill = C["title_hover"] if self._hover else C["bg"]
            fg, outline = C["sub"], ""
        elif k == "close":
            fill = "#E5484D" if self._hover else C["bg"]
            fg = "#FFFFFF" if self._hover else C["sub"]
            outline = ""
        else:   # ghost
            fill = C["hover"] if self._hover else C["card"]
            fg = C["text"]
            outline = C["border"]
        _round_rect(self, 1, 1, self._bw - 1, self._bh - 1, self._radius,
                    fill=fill, outline=outline or fill)
        self.create_text(self._bw / 2, self._bh / 2, text=self._text,
                         fill=fg, font=self._font)

