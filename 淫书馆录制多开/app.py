"""app.py — 主窗口（无边框圆角外壳 + 卡片列表）与对话框。"""
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

import audio
import bypass
import dnd
import hook_yinpin
import store
import theme
from store import (AUDIO_SLOTS, BASE_DIR, EXITED, RUNNING, STOPPED, audio_slot,
                   instance_dir, load_audio_map, load_config, load_settings,
                   save_audio_map, save_config, save_settings)
from theme import (C, FONT, RoundButton, _round_rect, app_icon_photo,
                   dark_titlebar, exe_icon, setup_theme)

# 等游戏真正出声（建立音频会话）的最长等待秒数；超大型游戏启动慢就调大，只改这一行
zui_chang_deng_dai_miao = 120.0
# 检测到游戏出声后再缓冲几秒才还原默认声卡（秒），一般不用改
huan_yuan_huan_chong_miao = 2.0

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32")
GA_ROOT = 2
_gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
_gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p      # HRGN 是指针，不能截断
_user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
_user32.SetWindowRgn.restype = ctypes.c_int
_user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
_user32.GetAncestor.restype = ctypes.c_void_p
_user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                      ctypes.c_ssize_t]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.ShowWindow.restype = ctypes.c_int
_user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_user32.SetWindowPos.restype = ctypes.c_int


# ---------------------------------------------------------------- 主窗口
class MultiOpenApp:
    def __init__(self, root):
        self.root = root
        self.instances = load_config()
        self.procs = {}          # id -> subprocess.Popen / PatchedProcess
        self.last_exe = ""
        self._patch_cache = {}   # exe -> 互斥体补丁列表
        self._bypass_done = set()
        self.audio_map = load_audio_map()   # 序号 -> 声卡
        self.settings = load_settings()
        self.dark = bool(self.settings.get("dark", True))
        self.default_jump = bool(self.settings.get("default_jump", False))  # 启动前临时切系统默认声卡
        self.default_hook = bool(self.settings.get("default_hook", False))  # 启动前 HOOK 进程默认声卡
        try:
            self.route_delay = int(self.settings.get("route_delay", 30))
        except Exception:
            self.route_delay = 30
        self.route_delay = max(0, min(300, self.route_delay))  # 启动后等多少秒再切声卡
        self._default_jump_lock = threading.Lock()  # 保证「切默认→启动→还原」成对串行
        self._build_ui()
        self._refresh_tree()
        self.root.after(800, self._poll)

    # ---------------- UI ----------------
    def _build_ui(self):
        setup_theme(self.root, self.dark)
        self.root.title("淫书馆录制多开")
        self.root.overrideredirect(True)          # 无边框，自己画圆角外壳
        w, h = getattr(self, "_last_size", (1040, 620))
        pos = getattr(self, "_last_pos", None)
        if pos:
            self.root.geometry(f"{w}x{h}+{pos[0]}+{pos[1]}")
        else:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        self.minsize_w, self.minsize_h = 900, 460
        self.root.configure(bg=C["bg"])

        # 专属图标：全部代码生成，不落图片/ico 文件
        try:
            self.root.iconphoto(True, app_icon_photo(32))
        except Exception:
            pass
        self._icon18 = app_icon_photo(18)

        # 外圈蓝色描边：画在窗口最底层的画布上，沿圆角画一整圈
        self.border_cv = tk.Canvas(self.root, bg=C["bg"], highlightthickness=0, bd=0)
        self.border_cv.place(x=0, y=0, relwidth=1, relheight=1)
        self.shell = tk.Frame(self.root, bg=C["bg"])
        # shell 从距边 10px 起：蓝线圆角弧最内伸到距边约 9px（圆心 18、内沿半径 13），
        # margin 太小的话矩形 shell 会把四角圆弧盖掉，只剩直边、四角不包边
        self.shell.pack(fill="both", expand=True, padx=10, pady=10)

        # ---- 标题栏 ----
        tb = tk.Frame(self.shell, bg=C["bg"])
        tb.pack(fill="x", padx=14, pady=(10, 0))
        ic = tk.Label(tb, image=self._icon18, bg=C["bg"], bd=0)
        ic.pack(side="left", pady=5)
        tt = tk.Label(tb, text="淫书馆录制多开", bg=C["bg"], fg=C["text"],
                      font=(FONT, 11, "bold"))
        tt.pack(side="left", padx=(8, 0))
        for widget in (tb, ic, tt):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
        RoundButton(tb, "✕", self.on_close, kind="close", bg_key="bg",
                    font=(FONT, 10), padx=10, pady=3, radius=8).pack(side="right")
        RoundButton(tb, "—", self._minimize, kind="title", bg_key="bg",
                    font=(FONT, 10), padx=10, pady=3, radius=8).pack(
            side="right", padx=(0, 6))
        RoundButton(tb, "◐", self.toggle_theme, kind="title", bg_key="bg",
                    font=(FONT, 10), padx=10, pady=3, radius=8).pack(
            side="right", padx=(0, 2))
        self._top_btn = RoundButton(
            tb, "📌", self.toggle_topmost,
            kind="accent" if getattr(self, "_topmost", False) else "title",
            bg_key="bg", font=("Segoe UI Emoji", 10),
            padx=8, pady=3, radius=8)
        self._top_btn.pack(side="right", padx=(0, 2))

        # ---- 工具栏 ----
        bar = tk.Frame(self.shell, bg=C["bg"])
        bar.pack(fill="x", padx=16, pady=(12, 8))
        left_buttons = [
            ("新建实例", self.add_instance, "ghost"),
            ("编辑", self.edit_selected, "ghost"),
            ("启动", self.start_selected, "accent"),
            ("停止", self.stop_selected, "ghost"),
            ("全部停止", self.stop_all, "ghost"),
        ]
        right_buttons = [
            ("显示窗口", self.activate_selected, "ghost"),
            ("声卡设置", self.audio_settings, "ghost"),
            ("打开数据目录", self.open_dir, "ghost"),
            ("删除", self.remove_selected, "danger"),
            ("清空全部", self.clear_all, "danger"),
        ]
        for text, cmd, kind in left_buttons:
            RoundButton(bar, text, cmd, kind=kind).pack(side="left", padx=(0, 8))
        self.count_lbl = tk.Label(bar, text="共 0 项", bg=C["bg"], fg=C["sub"],
                                  font=(FONT, 9))
        self.count_lbl.pack(side="left", padx=(2, 0))
        for text, cmd, kind in right_buttons:
            RoundButton(bar, text, cmd, kind=kind).pack(side="right", padx=(8, 0))

        # ---- 列表（单画布绘制圆角卡片行） ----
        self.canvas = tk.Canvas(self.shell, bg=C["bg"], highlightthickness=0, bd=0)
        # 列表区固定高度：清空实例后日志区不上移，位置始终不变
        self.canvas.pack(fill="x", padx=14)
        self.canvas.configure(height=4 * 82 + 2)
        self._rows = []             # [(y0, y1, id)]
        self.selected_ids = []
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Double-1>", self._on_dblclick)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Configure>", lambda _e: self._draw_rows())
        self._f_name = tkfont.Font(family=FONT, size=12, weight="bold")
        self._f_sub = tkfont.Font(family=FONT, size=9)
        self._f_meta = tkfont.Font(family=FONT, size=9, weight="bold")
        self._f_dev = tkfont.Font(family=FONT, size=9)

        # ---- 底栏：状态+进度条 一行，下面一个日志窗口 ----
        foot = tk.Frame(self.shell, bg=C["bg"])
        foot.pack(fill="both", expand=True, padx=16, pady=(6, 8))
        self.status = tk.StringVar(value="就绪")   # 仍被多处 .set()，保留变量本身
        self.hint = tk.StringVar(value="")
        row = tk.Frame(foot, bg=C["bg"])
        row.pack(fill="x")
        self.hint_lbl = tk.Label(row, textvariable=self.hint, bg=C["bg"], fg=C["sub"],
                                 font=(FONT, 9), anchor="w")
        self.hint_lbl.pack(side="left")
        # 后台拷贝进度条（默认隐藏，启动时显示）
        self.prog = tk.Canvas(row, width=180, height=10, bg=C["bg"],
                              highlightthickness=0, bd=0)
        self._prog_draw(0.0)
        grip = tk.Canvas(row, width=14, height=14, bg=C["bg"],
                         highlightthickness=0, bd=0, cursor="size_nw_se")
        grip.create_line(2, 12, 12, 2, fill=C["faint"], width=1)
        grip.create_line(6, 12, 12, 6, fill=C["faint"], width=1)
        grip.pack(side="right")
        grip.bind("<Button-1>", self._resize_start)
        grip.bind("<B1-Motion>", self._resize_move)

        # 日志区：无边框、和界面同色、淡字，融进底部区域；滚轮可滚
        self.log_box = tk.Text(foot, height=4, bg=C["bg"], fg=C["sub"],
                               font=(FONT, 9), bd=0, highlightthickness=0,
                               wrap="none", state="disabled", padx=2, pady=2)
        self.log_box.pack(fill="both", expand=True, pady=(2, 0))
        self.log_box.bind("<MouseWheel>", lambda e: self.log_box.yview_scroll(
            -1 if e.delta > 0 else 1, "units"))

        self.root.bind("<Configure>", self._on_root_configure)
        self.root.bind("<Map>", self._on_root_map)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        dnd.enable_drop(self.root, self._on_drop, self.root)
        self.root.update_idletasks()
        self.root.after(0, self._ensure_shell)   # 映射后统一设外壳，消除未就绪时的竞态

    # ---------------- 无边框窗口辅助 ----------------
    def _hwnd(self):
        return _user32.GetAncestor(self.root.winfo_id(), GA_ROOT)

    def _on_root_map(self, event):
        """窗口映射到屏幕才设外壳（映射过程会覆盖之前设的东西）。"""
        if event.widget is self.root:
            self._ensure_shell()

    def _set_round_region(self, hwnd, w, h):
        """圆角裁剪：直径 36（半径 18），和 PyAudioRouter 的 CreateRoundRectRgn 一致。"""
        if not hwnd or w < 100 or h < 100:
            return False
        # 尺寸没变就直接返回：SetWindowRgn 会再发一次 Configure，
        # 这里拦住重复设置，避免 Configure <-> SetWindowRgn 互相触发把主线程锁死
        if (w, h) == getattr(self, "_rgn_size", None):
            return True
        rgn = _gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 36, 36)
        if rgn and _user32.SetWindowRgn(hwnd, rgn, True):
            self._rgn_size = (w, h)
            return True
        return False

    def _draw_frame(self, w, h):
        """窗口最底层画一圈沿圆角的蓝色描边（PyAudioRouter 那种 2px accent 边框）。"""
        if w < 100 or h < 100 or not hasattr(self, "border_cv"):
            return
        cv = self.border_cv
        cv.delete("all")
        _round_rect(cv, 4, 4, w - 4, h - 4, 14,
                    fill=C["bg"], outline=C["accent"], width=2)

    def _ensure_shell(self, retry=0):
        """等映射完成、尺寸就绪再设外壳；没就绪就延时重试，消除首次启动的竞态。"""
        try:
            hwnd = self._hwnd()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            if not hwnd or w < 100 or h < 100:
                if retry < 40:                  # 最多约 2 秒
                    self.root.after(50, lambda: self._ensure_shell(retry + 1))
                return
            old_ex = _user32.GetWindowLongPtrW(hwnd, -20)
            ex = (old_ex & ~0x00000080) | 0x00040000   # WS_EX_APPWINDOW：进任务栏
            if ex != old_ex:
                _user32.SetWindowLongPtrW(hwnd, -20, ex)
                # 改扩展样式后必须隐藏再显示一次，任务栏才会刷出图标；
                # 否则要等窗口被别的窗口盖住、焦点变化时才出现图标
                _user32.ShowWindow(hwnd, 0)   # SW_HIDE
                _user32.ShowWindow(hwnd, 5)   # SW_SHOW
            style = _user32.GetWindowLongPtrW(hwnd, -16)
            _user32.SetWindowLongPtrW(
                hwnd, -16, style | 0x00080000 | 0x00020000)  # SYSMENU|MINIMIZEBOX
            self._set_round_region(hwnd, w, h)
            self._draw_frame(w, h)
            theme.set_window_icon(self.root)
        except Exception:
            pass

    def _on_root_configure(self, event):
        # 只重画蓝边，绝不在这里调 SetWindowRgn：
        # SetWindowRgn 会再发 Configure，两者互相触发会把主线程锁死（窗口未响应）。
        # 圆角只在 _ensure_shell（启动时）和 _resize_move（手动缩放时）里设。
        if event.widget is self.root and event.width >= 100 and event.height >= 100:
            try:
                self._draw_frame(event.width, event.height)
            except Exception:
                pass

    def _drag_start(self, event):
        self._drag_off = (event.x_root - self.root.winfo_x(),
                          event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        off = getattr(self, "_drag_off", None)
        if off:
            self.root.geometry(
                f"+{event.x_root - off[0]}+{event.y_root - off[1]}")

    def _resize_start(self, event):
        self._rs = (event.x_root, event.y_root,
                    self.root.winfo_width(), self.root.winfo_height())

    def _resize_move(self, event):
        rs = getattr(self, "_rs", None)
        if not rs:
            return
        x0, y0, w0, h0 = rs
        w = max(self.minsize_w, w0 + event.x_root - x0)
        h = max(self.minsize_h, h0 + event.y_root - y0)
        self.root.geometry(f"{w}x{h}")
        # 手动缩放才需要重设圆角（Configure 事件里已禁止调用，避免死锁）
        try:
            self._set_round_region(self._hwnd(), w, h)
        except Exception:
            pass

    def _minimize(self):
        self._last_size = (self.root.winfo_width(), self.root.winfo_height())
        try:
            _user32.ShowWindow(self._hwnd(), 6)   # SW_MINIMIZE
        except Exception:
            pass

    def toggle_theme(self):
        """深/浅色切换，记忆到 数据\\settings.json。"""
        self.dark = not self.dark
        self.settings["dark"] = self.dark
        save_settings(self.settings)
        self._last_size = (self.root.winfo_width(), self.root.winfo_height())
        self._last_pos = (self.root.winfo_x(), self.root.winfo_y())
        for w in self.root.winfo_children():
            w.destroy()
        self._build_ui()
        self._refresh_tree()

    def toggle_topmost(self):
        """窗口置顶开关：蓝色=置顶，灰色=普通；切换主题重建后状态保留。"""
        self._topmost = not getattr(self, "_topmost", False)
        try:
            hwnd = self._hwnd()
            # HWND_TOPMOST=-1 / HWND_NOTOPMOST=-2；SWP_NOMOVE|SWP_NOSIZE=0x0003
            _user32.SetWindowPos(
                ctypes.c_void_p(hwnd),
                ctypes.c_void_p(-1 if self._topmost else -2),
                0, 0, 0, 0, 0x0003)
        except Exception:
            pass
        if hasattr(self, "_top_btn"):
            self._top_btn._kind = "accent" if self._topmost else "title"
            self._top_btn._draw()

    # ---------------- 列表（画布圆角卡片） ----------------
    def _by_id(self, iid):
        for inst in self.instances:
            if inst["id"] == iid:
                return inst
        return None

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def _hit_row(self, event):
        cy = self.canvas.canvasy(event.y)
        for y0, y1, iid in self._rows:
            if y0 <= cy <= y1:
                return iid
        return None

    def _on_click(self, event):
        iid = self._hit_row(event)
        if iid:
            self._select_row(iid)
        elif self.selected_ids:
            self.selected_ids = []
            self._draw_rows()

    def _on_dblclick(self, event):
        iid = self._hit_row(event)
        if iid:
            self._row_start(iid)

    def _select_row(self, iid):
        if self.selected_ids != [iid]:
            self.selected_ids = [iid]
            self._draw_rows()

    def _row_start(self, iid):
        self.selected_ids = [iid]
        self.start_selected()

    def _refresh_tree(self):
        self.selected_ids = [i for i in self.selected_ids
                             if self._by_id(i) is not None]
        self._draw_rows()
        running = sum(1 for i in self.instances
                      if getattr(self, "procs", {}).get(i["id"]) is not None
                      and self.procs[i["id"]].poll() is None)
        self.count_lbl.config(text=f"共 {len(self.instances)} 项 启动 {running} 项")
        self.status.set(f"共 {len(self.instances)} 个实例")

    def _draw_rows(self):
        cv = self.canvas
        for cb in getattr(self, "_card_combos", []):
            try:
                cb.destroy()
            except Exception:
                pass
        self._card_combos = []
        cv.delete("all")
        self._rows = []
        w = cv.winfo_width()
        if w <= 20:
            return
        try:
            self._audio_names = ["不设置"] + [
                n for _i, n in audio.list_output_devices()]
        except Exception:
            self._audio_names = ["不设置"]
        fixed_h = 4 * 82 + 2
        if not self.instances:
            cv.create_text(w / 2, fixed_h / 2,
                           text="把 EXE 拖到这里，一次创建 4 个实例",
                           fill=C["faint"], font=(FONT, 10))
            cv.configure(scrollregion=(0, 0, w, fixed_h))
            return
        # canvas 内缩 14 + 卡片内缩 2 = 距 shell 16，和工具栏按钮左右对齐
        x0, x1 = 2, w - 2
        y = 4
        rowh = 72
        for inst in self.instances:
            proc = self.procs.get(inst["id"])
            if proc is None:
                state, pid, color = STOPPED, "", C["sub"]
            elif proc.poll() is None:
                state, pid, color = RUNNING, proc.pid, C["ok"]
            else:
                state, pid, color = EXITED, "", C["warn"]
            sel = inst["id"] in self.selected_ids
            _round_rect(cv, x0, y, x1, y + rowh, 12,
                        fill=C["row_sel"] if sel else C["card"],
                        outline=C["accent"] if sel else C["border"],
                        width=2 if sel else 1)
            cy = y + rowh / 2
            icon = exe_icon(inst["exe"])
            if icon is not None:
                cv.create_image(x0 + 16, cy, anchor="w", image=icon)
                nx = x0 + 16 + icon.width() + 14
            else:
                nx = x0 + 64
            cv.create_text(nx, y + 25, anchor="w", text=inst["name"],
                           fill=C["text"], font=self._f_name)
            tx = nx + self._f_name.measure(inst["name"]) + 12
            args = inst.get("args", "")
            if args:
                cv.create_text(tx, y + 26, anchor="w", text=f"参数 {args}",
                               fill=C["sub"], font=self._f_dev)
            # 卡片上的声卡下拉框（选完立即保存；运行中的实例立即切声卡）
            cur = (self.audio_map.get(audio_slot(inst)) or {}).get("name") or "不设置"
            if cur not in self._audio_names:
                cur = "不设置"
            dev_var = tk.StringVar(value=cur)
            combo = ttk.Combobox(cv, textvariable=dev_var,
                                 values=self._audio_names, state="readonly",
                                 width=11, font=(FONT, 9))
            combo.bind("<<ComboboxSelected>>",
                       lambda _e, i=inst["id"], v=dev_var:
                       self._on_card_audio(i, v.get()))
            cv.create_window(x1 - 306, cy, anchor="w", window=combo, width=120)
            self._card_combos.append(combo)
            path = inst["exe"]
            maxw = (x1 - 316) - nx
            if self._f_sub.measure(path) > maxw:
                while len(path) > 4 and self._f_sub.measure("…" + path) > maxw:
                    path = path[10:] if len(path) > 10 else path[1:]
                path = "…" + path
            cv.create_text(nx, y + 50, anchor="w", text=path,
                           fill=C["sub"], font=self._f_sub)
            rx = x1 - 18
            cv.create_text(rx, cy - 10, anchor="e",
                           text=f"● {state}", fill=color, font=self._f_meta)
            cv.create_text(rx, cy + 10, anchor="e",
                           text=f"PID {pid}" if pid else "PID —",
                           fill=C["faint"], font=self._f_sub)
            self._rows.append((y, y + rowh, inst["id"]))
            y += rowh + 10
        # 列表区高度固定，卡片多时只在内部滚轮滚动，日志区位置不随条目数变化
        content_h = max(y + 2, fixed_h)
        cv.configure(scrollregion=(0, 0, w, content_h))

    def _selected(self):
        return [inst for inst in (self._by_id(i) for i in self.selected_ids)
                if inst is not None]

    # ---------------- 新建 ----------------
    DROP_COUNT = 4      # 主窗口拖入一个 EXE 直接建几份

    def _on_drop(self, paths):
        """主窗口拖入 EXE：一次创建 4 个实例，默认名 0001_程序名、0002_程序名…"""
        path = dnd.pick_exe_path(paths)
        if not path:
            return
        base = os.path.splitext(os.path.basename(path))[0]
        used = {i["name"] for i in self.instances}
        created = []
        n = 1
        while len(created) < self.DROP_COUNT:
            name = f"{n:04d}_{base}"
            n += 1
            if name in used:
                continue
            used.add(name)
            created.append({
                "id": uuid.uuid4().hex,
                "name": name,
                "exe": path,
                "args": "",
                "deep": True,
                "cwd_instance": False,
            })
        self.instances.extend(created)
        self.last_exe = path
        save_config(self.instances)
        self._refresh_tree()
        self.status.set(
            f"已新建 {len(created)} 个实例：{'、'.join(i['name'] for i in created)}")

    def add_instance(self, exe=None):
        if isinstance(exe, bool):        # 按钮 command 无参调用时防御
            exe = None
        dialog = InstanceDialog(self.root, self.last_exe, self.instances, exe=exe)
        self.root.wait_window(dialog.top)
        if not dialog.result:
            return
        data = dialog.result
        data["id"] = uuid.uuid4().hex
        self.instances.append(data)
        self.last_exe = data["exe"]
        save_config(self.instances)
        self._refresh_tree()
        self._log(f"新建实例「{data['name']}」")

    def edit_selected(self):
        """编辑选中实例的名称/程序路径/参数等（改完立即保存）。"""
        targets = self._selected()
        if not targets:
            messagebox.showinfo("提示", "请先在列表里选中要编辑的实例")
            return
        inst = targets[0]
        old_exe = inst["exe"]
        dialog = InstanceDialog(self.root, self.last_exe, self.instances,
                                initial=inst)
        self.root.wait_window(dialog.top)
        if not dialog.result:
            return
        inst.update(dialog.result)
        if inst["exe"] != old_exe:
            # 换了程序，旧程序的影子目录作废
            bypass.remove_game_mirror(old_exe, inst)
        save_config(self.instances)
        self._refresh_tree()
        self._log(f"编辑实例「{inst['name']}」")

    # ---------------- 启动 / 停止 ----------------
    def _launch(self, inst):
        exe = inst["exe"]
        if not os.path.isfile(exe):
            messagebox.showerror("找不到程序", f"文件不存在：\n{exe}")
            return False

        # 影子目录标识按实例编号写死（0001→AAA…），启动时同步，导入时不生成
        want_tag = store.tag_for_name(inst["name"])
        if inst.get("tag") != want_tag:
            inst["tag"] = want_tag
            save_config(self.instances)

        # 建影子目录要拷贝 exe 和几 GB 的资源包，放后台线程做，界面不卡死
        self._prog_active = True
        self._log_prog_step = -1
        self._log(f"启动「{inst['name']}」")
        self._set_progress(0.0, inst["name"])

        def work():
            old_default = ""
            jump_entry = None
            lock_ok = False
            try:
                self._log("  创建实例运行环境")
                os.makedirs(instance_dir(inst), exist_ok=True)
                self._log("  检查单开绕过")
                self._bypass_game(exe)
                patches = self._get_patches(exe)
                argv = bypass.build_cmd(inst)
                # 从实例专属影子目录里的 exe 启动：路径不同 = Windows 眼中的不同应用，
                # 音量合成器/多声卡工具才能给每个窗口单独指定声卡
                self._log("  建立影子目录，复制程序与资源")
                launch_exe = bypass.prepare_game_mirror(
                    exe, inst, patches=patches,
                    progress=lambda f, n, a: self._set_progress(
                        f, inst["name"], n, a))
                if bypass.LAST_MIRROR_ERROR:
                    self._log(f"  建影子失败，回退原 exe：{bypass.LAST_MIRROR_ERROR}")
                argv[0] = launch_exe
                el_args = bypass.electron_isolate_args(exe, inst)
                if el_args:
                    argv.extend(el_args)
                    self._log(f"  Electron 独立用户数据：{el_args[0]}")
                cwd = (instance_dir(inst) if inst.get("cwd_instance")
                       else os.path.dirname(launch_exe) or ".")
                self._log("  隔离运行环境，导入存档")
                env = bypass.build_env(inst)
                # 勾选「设置默认声卡跳转」：启动前把系统默认临时切到该实例所选声卡，
                # 让 FMOD/Unity 这类锁启动默认声卡的游戏抓到目标声卡，启动后再还原。
                if self.default_jump:
                    e = self.audio_map.get(audio_slot(inst))
                    if e and e.get("device"):
                        self._default_jump_lock.acquire()
                        lock_ok = True
                        old_default = audio.switch_system_default(e["device"])
                        if old_default:
                            jump_entry = e
                            self._log(f"  记录当前系统默认声卡：{self._card_name(old_default)}")
                            self._log(f"  临时切换系统默认声卡 → {e.get('name', '')}")
                        else:
                            self._log("  记录当前系统默认声卡失败，跳过默认声卡跳转")
                            self._default_jump_lock.release()
                            lock_ok = False
                self._log("  启动游戏进程")
                self._log(f"  影子 exe：{launch_exe}")
                # 勾选「启动前 HOOK 指定声卡」：挂起启动 + 进程内挂钩 GetDefaultAudioEndpoint
                # 直接返回所选声卡，系统默认不动（FMOD/Unity 抓启动默认声卡锁死的游戏专用）。
                hook_entry = None
                if self.default_hook:
                    hook_entry = self.audio_map.get(audio_slot(inst))
                    if not hook_entry or not hook_entry.get("device"):
                        self._log("  声卡：未设置，跳过 HOOK")
                        hook_entry = None
                if hook_entry:
                    self._log(f"  启动前 HOOK 指定输出声卡 → {hook_entry.get('name', '')}")
                    proc = hook_yinpin.qidong_gou_zhu(
                        argv, cwd, env, hook_entry["device"], on_log=self._log)
                else:
                    proc = subprocess.Popen(argv, cwd=cwd, env=env, close_fds=True)
            except Exception as exc:
                if lock_ok:
                    if old_default:
                        audio.set_system_default(old_default)
                        self._log(f"  已还原系统默认声卡 → {self._card_name(old_default)}（启动异常）")
                    self._default_jump_lock.release()
                self._log(f"  启动失败：{exc}")
                self.root.after(0, lambda: (
                    self._hide_progress(),
                    messagebox.showerror(
                        "启动失败", f"实例「{inst['name']}」启动失败：\n{exc}")))
                return
            self.procs[inst["id"]] = proc
            self._log(f"  已启动，PID {proc.pid}")
            if jump_entry:
                self._restore_default_async(old_default, proc.pid)
            self.root.after(0, lambda: self._after_launch(inst, proc.pid))

        threading.Thread(target=work, daemon=True).start()
        return True

    def _after_launch(self, inst, pid):
        """启动完成后回主线程更新界面、打标题、路由声卡。"""
        self._hide_progress()
        self._set_hint("")
        self._refresh_tree()
        self._log("  标记窗口标题")
        self._tag_window_async(inst["name"], pid)
        self._route_audio_async(inst, pid)

    def _set_hint(self, msg):
        """底栏提示（后台线程调用时切回主线程写）。"""
        try:
            self.root.after(0, lambda: self.hint.set(msg))
        except Exception:
            pass

    def _card_name(self, device_id):
        """把设备 ID 翻译成声卡名，找不到就原样返回。"""
        try:
            return dict(audio.list_output_devices()).get(device_id, device_id)
        except Exception:
            return device_id

    def _log(self, msg):
        """写一行日志到窗口（后台线程调用时切回主线程；带时间戳，自动滚动，限 300 行）。"""
        def put():
            box = getattr(self, "log_box", None)
            if box is None or not box.winfo_exists():
                return
            box.configure(state="normal")
            box.insert("end", f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            line = int(box.index("end-1c").split(".")[0])
            if line > 300:
                box.delete("1.0", f"{line - 300}.0")
            box.see("end")
            box.configure(state="disabled")
        try:
            self.root.after(0, put)
        except Exception:
            pass

    def _prog_draw(self, frac):
        """在进度条 Canvas 上画 0~1 的填充。"""
        self.prog.delete("all")
        w = 180
        self.prog.create_rectangle(0, 3, w, 9, fill=C["border"], outline="")
        if frac > 0:
            self.prog.create_rectangle(
                0, 3, max(2, int(w * frac)), 9, fill=C["accent"], outline="")

    def _set_progress(self, frac, name, fname="", action=""):
        """后台拷贝进度，切回主线程显示（完成/隐藏由 _after_launch 统一处理）。"""
        def draw():
            if not getattr(self, "_prog_active", False):
                return
            if not self.prog.winfo_ismapped():
                self.prog.pack(side="left", padx=(8, 0))
            self._prog_draw(frac)
            pct = int(frac * 100)
            self.hint.set(f"正在准备「{name}」 {pct}%" + (f"  {action} {fname}" if fname else ""))
            # 复制逐条写清在做什么；硬链接/已有按每 10% 汇总一条，避免刷屏
            if action == "复制":
                self._log(f"  复制 {fname}  {pct}%")
            elif action in ("硬链接", "已有"):
                step = pct // 10
                key = (action, step)
                if key != getattr(self, "_log_prog_key", None):
                    self._log_prog_key = key
                    self._log(f"  {action} {fname}  {pct}%")
            elif action == "完成":
                self._log("  影子目录就绪")
        try:
            self.root.after(0, draw)
        except Exception:
            pass

    def _hide_progress(self):
        """隐藏进度条并清空提示（回主线程）。"""
        self._prog_active = False
        try:
            self.root.after(0, lambda: (
                self.prog.pack_forget(), self.hint.set("")))
        except Exception:
            pass

    def _restore_default_async(self, old_default, pid):
        """等游戏真正出声（该进程建立 Active 音频会话，即 FMOD 已锁默认设备）后，
        把系统默认声卡还原回启动前的值。快游戏快还原，慢游戏自动等到出声。

        最多等 zui_chang_deng_dai_miao 秒（防某游戏一直不出声卡死），超时强制还原。
        """
        def work():
            try:
                end = time.time() + zui_chang_deng_dai_miao
                # 先等窗口出现，再等音频会话变成 Active；两者共用同一个超时上限
                while time.time() < end:
                    if (bypass.find_windows_by_pid(pid)
                            and audio.process_has_active_session(pid)):
                        self._log(f"  已等到游戏出声（默认声卡已锁定），缓冲 {huan_yuan_huan_chong_miao:g} 秒后还原")
                        time.sleep(huan_yuan_huan_chong_miao)
                        break
                    time.sleep(0.5)
                else:
                    self._log("  等待游戏出声超时，强制还原")
                audio.set_system_default(old_default)
                self._log(f"  已还原系统默认声卡 → {self._card_name(old_default)}（PID {pid}）")
            finally:
                self._default_jump_lock.release()

        threading.Thread(target=work, daemon=True).start()

    def _route_audio_async(self, inst, pid):
        """实例启动后，按「声卡设置」把它的输出自动切到对应声卡。"""
        entry = self.audio_map.get(audio_slot(inst))
        if not entry or not entry.get("device"):
            self._log("  声卡：未设置，跳过")
            return
        self._log(f"  声卡：切换到「{entry.get('name', '')}」")
        self._route_audio_now(inst, pid, entry["device"], entry.get("name", ""))

    def _route_audio_now(self, inst, pid, device, dev_name):
        """启动后读秒等待，然后切一次声卡，结束。"""
        def work():
            try:
                router = audio.AudioRouter()
            except Exception as exc:
                self._set_hint("声音路由失败，请手动设置")
                self._log(f"  声卡路由不可用：{exc}")
                return

            def alive():
                cur = self.procs.get(inst["id"])
                return cur is not None and cur.pid == pid and cur.poll() is None

            # 启动后固定等 self.route_delay 秒再切（这时游戏通常还没出声），日志读秒
            deng_dai_miao = self.route_delay
            if deng_dai_miao <= 0:
                self._log("  启动后立即切换声卡")
            else:
                self._log(f"  启动后等待 {deng_dai_miao} 秒再切换声卡")
                for i in range(deng_dai_miao, 0, -1):
                    self._log(f"  {i} 秒")
                    time.sleep(1.0)
                    if not alive():
                        return
            self._log(f"  准备切换声卡 → {dev_name}")
            # 游戏音频还没初始化时系统会返回 E_INVALIDARG（无害），重试到成功为止；
            # 成功一次立即结束，绝不在会话已建立后反复切。
            # Electron/Chromium 类多进程程序（子进程 exe 与主进程同一个 Game.exe）实际发声在
            # --type=utility audio.mojom.AudioService 子进程上，主进程根本没有音频会话，只给主
            # PID 设声卡不会生效：这类程序等有音频会话的子进程出现后对它设置。
            last = None
            deadline = time.time() + zui_chang_deng_dai_miao
            sub_done = set()
            main_path = (audio.process_path(pid) or "").lower()
            while time.time() < deadline:
                if not alive():
                    return
                subs = audio.descendant_pids(pid)
                same_exe_subs = [
                    sp for sp in subs
                    if main_path
                    and (audio.process_path(sp) or "").lower() == main_path]
                if same_exe_subs:
                    active_subs = [
                        sp for sp in same_exe_subs
                        if sp not in sub_done
                        and audio.process_has_active_session(sp)]
                    for sp in active_subs:
                        try:
                            router.set_device(sp, device)
                            sub_done.add(sp)
                            last = None
                        except OSError as exc:
                            last = exc
                    if sub_done:
                        ok_pid = sorted(sub_done)[0]
                        self._log(f"  声卡路由成功 → {dev_name}")
                        self._log(f"  路由进程：{audio.process_path(ok_pid)}")
                        return
                    time.sleep(0.5)
                    continue
                try:
                    router.set_device(pid, device)
                except OSError as exc:
                    last = exc
                    time.sleep(0.5)
                    continue
                self._log(f"  声卡路由成功 → {dev_name}")
                self._log(f"  路由进程：{audio.process_path(pid)}")
                return
            if not alive():
                return
            self._log(f"  声卡路由失败（{last}），请手动设置")

        threading.Thread(target=work, daemon=True).start()

    def _on_card_audio(self, iid, chosen):
        """卡片上的声卡下拉框选了设备：存进 audio_map，运行中的实例立即切过去。"""
        inst = self._by_id(iid)
        if not inst:
            return
        slot = audio_slot(inst)
        if chosen == "不设置":
            self.audio_map.pop(slot, None)
            save_audio_map(self.audio_map)
            self.status.set(f"「{inst['name']}」声卡 → 不设置")
            return
        for dev_id, name in audio.list_output_devices():
            if name == chosen:
                self.audio_map[slot] = {"device": dev_id, "name": name}
                save_audio_map(self.audio_map)
                proc = self.procs.get(iid)
                if proc is not None and proc.poll() is None:
                    self._route_audio_now(inst, proc.pid, dev_id, name)
                self.status.set(f"「{inst['name']}」声卡 → {name}")
                return

    def audio_settings(self):
        dialog = AudioMapDialog(self.root, self.audio_map, self.default_jump,
                                self.default_hook, self.route_delay)
        self.root.wait_window(dialog.top)
        if not getattr(dialog, "confirmed", False):
            return
        self.audio_map = dialog.result or {}
        save_audio_map(self.audio_map)
        self.default_jump = bool(dialog.jump_var.get())
        self.settings["default_jump"] = self.default_jump
        self.default_hook = bool(dialog.hook_var.get())
        self.settings["default_hook"] = self.default_hook
        self.route_delay = int(dialog.delay_result)
        self.settings["route_delay"] = self.route_delay
        save_settings(self.settings)
        self.status.set(f"声卡设置已保存（启动后等待 {self.route_delay} 秒）")

    def _tag_window_async(self, name, pid):
        """启动后把该实例窗口标题改成 [实例名] 开头，方便分清哪个窗口是谁。"""
        threading.Thread(
            target=bypass.tag_windows, args=(pid, name), daemon=True).start()

    def _bypass_game(self, exe):
        """首次启动某程序前，尝试清掉引擎配置文件里的单开开关。"""
        if exe in self._bypass_done:
            return
        self._bypass_done.add(exe)
        try:
            msg = bypass.prepare_artemis(os.path.dirname(exe))
        except Exception:
            msg = ""
        if msg:
            self._set_hint(msg)

    def _get_patches(self, exe):
        if exe not in self._patch_cache:
            try:
                self._patch_cache[exe] = bypass.find_mutex_patches(exe)
            except Exception:
                self._patch_cache[exe] = []
        return self._patch_cache[exe]

    def activate_selected(self):
        """把选中实例的窗口调到前台，确认它是哪个窗口。"""
        targets = self._selected()
        if not targets:
            messagebox.showinfo("提示", "请先在列表里选中实例")
            return
        inst = targets[0]
        proc = self.procs.get(inst["id"])
        if proc is None or proc.poll() is not None:
            messagebox.showinfo("提示", f"实例「{inst['name']}」没在运行")
            return
        if not bypass.activate_window(proc.pid):
            messagebox.showinfo("提示", "没找到该实例的窗口")
            return
        self._flash_border(proc.pid)

    def _flash_border(self, pid, seconds=1.5):
        """在目标窗口外围闪一圈彩色边框，快速指出是哪个窗口。鼠标穿透，到点自动消失。"""
        rect = bypass.first_window_rect(pid)
        if not rect:
            return
        left, top, w, h = rect
        pad = 6
        flash = tk.Toplevel(self.root)
        flash.overrideredirect(True)
        try:
            flash.attributes("-topmost", True)
        except tk.TclError:
            pass
        # 整个窗口透明，只画边框；画布颜色作为透明色键
        transparent = "#010203"
        try:
            flash.attributes("-transparentcolor", transparent)
        except (tk.TclError, AttributeError):
            pass
        flash.geometry(f"{w + pad * 2}x{h + pad * 2}+{left - pad}+{top - pad}")
        cv = tk.Canvas(flash, bg=transparent, highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        bw = 4
        cv.create_rectangle(bw, bw, w + pad * 2 - bw, h + pad * 2 - bw,
                            outline="#ff4d4f", width=bw)
        # 鼠标事件穿透到下面的游戏窗口
        try:
            hwnd = flash.winfo_id()
            ex = _user32.GetWindowLongPtrW(ctypes.c_void_p(hwnd), -20)
            _user32.SetWindowLongPtrW(ctypes.c_void_p(hwnd), -20,
                                      ex | 0x00000020 | 0x08000000)  # TRANSPARENT|NOACTIVATE
        except Exception:
            pass
        self.root.after(int(seconds * 1000), flash.destroy)


    def start_selected(self):
        targets = self._selected()
        if not targets:
            messagebox.showinfo("提示", "请先在列表里选中要启动的实例")
            return
        for inst in targets:
            proc = self.procs.get(inst["id"])
            if proc is not None and proc.poll() is None:
                continue
            self._launch(inst)
        self._refresh_tree()

    def start_all(self):
        if not self.instances:
            messagebox.showinfo("提示", "还没有实例，请先点「新建实例」")
            return
        for inst in self.instances:
            proc = self.procs.get(inst["id"])
            if proc is not None and proc.poll() is None:
                continue
            self._launch(inst)
        self._refresh_tree()

    def _stop(self, inst):
        proc = self.procs.get(inst["id"])
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            self._log(f"停止「{inst['name']}」 PID {proc.pid}")
        except Exception:
            return
        iid = inst["id"]

        def force_kill():
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            self._refresh_tree()

        self.root.after(2500, force_kill)

    def stop_selected(self):
        for inst in self._selected():
            self._stop(inst)
        self.root.after(400, self._refresh_tree)

    def stop_all(self):
        for inst in self.instances:
            self._stop(inst)
        self.root.after(400, self._refresh_tree)

    def remove_selected(self):
        targets = self._selected()
        if not targets:
            return
        names = "、".join(t["name"] for t in targets)
        if not messagebox.askyesno("删除实例", f"确定删除 {names}？\n（只删记录，不删数据目录）"):
            return
        removed = {t["id"] for t in targets}
        self._log(f"删除 {len(targets)} 个实例：{names}")
        for inst in targets:
            self._stop(inst)
        self.instances = [i for i in self.instances if i["id"] not in removed]
        save_config(self.instances)
        self._refresh_tree()

    def clear_all(self):
        """清空列表里的全部实例，并删除整个数据目录（含各实例隔离目录/影子目录）。"""
        if not self.instances and not os.path.isdir(BASE_DIR):
            return
        self._log(f"清空全部（{len(self.instances)} 个实例 + 数据目录）")
        targets = list(self.instances)
        had_running = False
        for inst in targets:
            p = self.procs.get(inst["id"])
            if p is not None and p.poll() is None:
                had_running = True
            self._stop(inst)
        # 列表先在界面上清掉；删几千个硬链接文件放后台，避免卡死界面
        self.instances = []
        self.procs.clear()
        self._refresh_tree()
        self.status.set("正在清空数据目录…")
        self._set_hint("正在清空数据目录…")

        def work():
            if had_running:
                # 刚关掉的游戏进程可能还短暂占着文件，等 5 秒再删，避免清空不干净
                time.sleep(5.0)
            else:
                time.sleep(0.5)
            for inst in targets:
                bypass.remove_game_mirror(inst["exe"], inst)   # 跨盘时影子目录在游戏目录旁
            if not bypass._force_rmtree(BASE_DIR):
                self.root.after(0, lambda: self._log("  部分文件仍被占用，数据目录未删净，稍后可再清一次"))
            save_config([])                    # 重建空的数据目录和 instances.json
            save_audio_map(self.audio_map)     # 声卡设置保留
            self.settings["dark"] = self.dark
            save_settings(self.settings)       # 主题与默认声卡跳转等设置保留
            self.root.after(0, lambda: (
                self._set_hint(""),
                self.status.set("已清空全部实例和数据目录"),
                self._log("  数据目录已清空")))

        threading.Thread(target=work, daemon=True).start()

    def open_dir(self):
        targets = self._selected()
        path = instance_dir(targets[0]) if targets else BASE_DIR
        os.makedirs(path, exist_ok=True)
        try:
            os.startfile(path)      # Windows
        except AttributeError:
            subprocess.Popen(["xdg-open", path])

    # ---------------- 轮询状态 ----------------
    def _poll(self):
        incoming = store.take_inbox()
        if incoming:
            try:
                self._on_drop(incoming)
            except Exception:
                pass
            _bring_to_front(self.root)   # 收到命令行路径，窗口拉回前台
        changed = False
        for inst in self.instances:
            proc = self.procs.get(inst["id"])
            if proc is not None and proc.poll() is not None:
                changed = True
        if changed:
            self._refresh_tree()
        self.root.after(800, self._poll)

    def on_close(self):
        running = [i for i in self.instances
                   if self.procs.get(i["id"]) and self.procs[i["id"]].poll() is None]
        if running and not messagebox.askyesno(
                "退出", f"还有 {len(running)} 个实例在运行，是否一并关闭？"):
            return
        for inst in running:
            self._stop(inst)
        time.sleep(0.2)
        self.root.destroy()


# ---------------------------------------------------------------- 新建对话框
class InstanceDialog:
    def __init__(self, parent, last_exe, existing, exe=None, initial=None):
        self.result = None
        self.top = tk.Toplevel(parent)
        self.top.title("编辑实例" if initial else "新建实例")
        self.top.resizable(False, False)
        self.top.configure(bg=C["bg"])
        self.top.grab_set()

        body = ttk.Frame(self.top, padding=14)
        body.pack(fill="both", expand=True)

        self.name_var = tk.StringVar(value=self._next_name(existing))
        self.exe_var = tk.StringVar(value=last_exe)
        self.args_var = tk.StringVar()
        self.deep_var = tk.BooleanVar(value=True)
        self.cwd_var = tk.BooleanVar(value=False)

        ttk.Label(body, text="实例名称").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(body, textvariable=self.name_var, width=46).grid(
            row=0, column=1, columnspan=2, sticky="ew", pady=6)

        ttk.Label(body, text="程序路径").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(body, textvariable=self.exe_var, width=38).grid(
            row=1, column=1, sticky="ew", pady=6)
        ttk.Button(body, text="浏览...", command=self._browse).grid(
            row=1, column=2, padx=(6, 0), pady=6)

        ttk.Label(body, text="启动参数").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(body, textvariable=self.args_var, width=46).grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=6)

        self.deep_check = ttk.Checkbutton(
            body, text="深度隔离（同时重定向 USERPROFILE，登录态更彻底）",
            variable=self.deep_var,
        )
        self.deep_check.grid(row=3, column=0, columnspan=3, sticky="w", pady=4)
        self.cwd_check = ttk.Checkbutton(
            body, text="以实例数据目录作为工作目录（部分程序会往当前目录写文件）",
            variable=self.cwd_var,
        )
        self.cwd_check.grid(row=4, column=0, columnspan=3, sticky="w", pady=4)

        ttk.Label(
            body, foreground=C["sub"],
            text="环境隔离：重定向 APPDATA / LOCALAPPDATA / TEMP，\n"
                 "多数程序的配置与登录态可独立。单开限制在启动时自动绕过。\n"
                 "每个实例从独立影子目录（硬链接，不占空间）启动，声卡可按实例单独路由。").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(10, 0))

        foot = ttk.Frame(body)
        foot.grid(row=6, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(foot, text="确定", command=self._ok).pack(side="right", padx=4)
        ttk.Button(foot, text="取消", command=self.top.destroy).pack(side="right")

        body.columnconfigure(1, weight=1)

        if initial:
            self.name_var.set(initial["name"])
            self.exe_var.set(initial["exe"])
            self.args_var.set(initial.get("args", ""))
            self.deep_var.set(bool(initial.get("deep", True)))
            self.cwd_var.set(bool(initial.get("cwd_instance", False)))
        elif exe:
            self._apply_exe(exe)
        dnd.enable_drop(self.top, self._on_drop, self.top)
        self.top.bind("<Destroy>", self._on_destroy, add="+")
        dark_titlebar(self.top)

    def _on_destroy(self, event):
        if event.widget is self.top:
            dnd.disable_drop(self.top)

    def _on_drop(self, paths):
        """拖入 EXE 到对话框：填入程序路径（与「浏览...」行为一致）。"""
        path = dnd.pick_exe_path(paths)
        if path:
            self._apply_exe(path)

    def _apply_exe(self, path):
        self.exe_var.set(path)
        if self.name_var.get().startswith("实例"):
            self.name_var.set(os.path.splitext(os.path.basename(path))[0])

    @staticmethod
    def _next_name(existing):
        n = len(existing) + 1
        used = {i["name"] for i in existing}
        while f"实例{n}" in used:
            n += 1
        return f"实例{n}"

    def _browse(self):
        path = filedialog.askopenfilename(
            title="选择要多开的程序",
            filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")],
        )
        if path:
            self._apply_exe(path)

    def _ok(self):
        name = self.name_var.get().strip()
        exe = self.exe_var.get().strip()
        if not name:
            messagebox.showwarning("提示", "请填写实例名称", parent=self.top)
            return
        if not exe or not os.path.isfile(exe):
            messagebox.showwarning("提示", "请选择有效的程序路径", parent=self.top)
            return
        self.result = {
            "name": name,
            "exe": exe,
            "args": self.args_var.get().strip(),
            "deep": bool(self.deep_var.get()),
            "cwd_instance": bool(self.cwd_var.get()),
        }
        self.top.destroy()


# ---------------------------------------------------------------- 声卡设置对话框
class AudioMapDialog:
    """设置 0001~0004 实例启动时自动走哪块输出声卡。"""

    def __init__(self, parent, mapping, default_jump=False, default_hook=False,
                 route_delay=30):
        self.result = None
        self.confirmed = False
        self._init_delay = max(0, min(300, int(route_delay)))
        self.delay_result = self._init_delay
        self.top = tk.Toplevel(parent)
        self.top.title("声卡设置")
        self.top.resizable(False, False)
        self.top.configure(bg=C["bg"])
        self.top.grab_set()

        body = ttk.Frame(self.top, padding=14)
        body.pack(fill="both", expand=True)

        self.devices = audio.list_output_devices()
        self.names = ["不设置"] + [name for _id, name in self.devices]
        self.vars = {}

        ttk.Label(body, text="实例序号").grid(row=0, column=0, sticky="w", padx=(0, 12))
        ttk.Label(body, text="启动时自动路由到声卡").grid(row=0, column=1, sticky="w")
        for r, slot in enumerate(AUDIO_SLOTS, start=1):
            ttk.Label(body, text=slot).grid(row=r, column=0, sticky="w", pady=5)
            var = tk.StringVar(value="不设置")
            cur = mapping.get(slot) or {}
            if cur.get("device") and cur.get("name") in self.names:
                var.set(cur["name"])
            ttk.Combobox(body, textvariable=var, values=self.names,
                         state="readonly", width=30).grid(
                row=r, column=1, sticky="ew", pady=5)
            self.vars[slot] = var

        self.jump_var = tk.BooleanVar(value=bool(default_jump))
        ttk.Checkbutton(
            body, text="设置默认声卡跳转", variable=self.jump_var).grid(
            row=len(AUDIO_SLOTS) + 1, column=0, columnspan=2, sticky="w", pady=(10, 0))

        self.hook_var = tk.BooleanVar(value=bool(default_hook))
        ttk.Checkbutton(
            body, text="启动前 HOOK 指定声卡", variable=self.hook_var).grid(
            row=len(AUDIO_SLOTS) + 2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.delay_var = tk.StringVar(value=str(self._init_delay))
        ttk.Label(body, text="启动后等待切换声卡（秒）").grid(
            row=len(AUDIO_SLOTS) + 3, column=0, sticky="w", pady=(10, 0))
        ttk.Spinbox(body, from_=0, to=300, increment=1, width=8,
                    textvariable=self.delay_var).grid(
            row=len(AUDIO_SLOTS) + 3, column=1, sticky="w", pady=(10, 0))

        ttk.Label(
            body, foreground=C["sub"],
            text="启动后等待切换声卡：游戏启动后等多少秒再切声卡，电脑慢/游戏加载慢就调大\n"
                 "设置默认声卡跳转：启动瞬间临时把系统默认声卡切到所选声卡，解决游戏启动锁声卡的问题\n"
                 "启动前 HOOK 指定声卡：启动前先 HOOK 声卡另一种方法解决游戏启动锁声卡的问题").grid(
            row=len(AUDIO_SLOTS) + 4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        foot = ttk.Frame(body)
        foot.grid(row=len(AUDIO_SLOTS) + 5, column=0, columnspan=2,
                  sticky="e", pady=(14, 0))
        ttk.Button(foot, text="确定", command=self._ok).pack(side="right", padx=4)
        ttk.Button(foot, text="取消", command=self.top.destroy).pack(side="right")
        body.columnconfigure(1, weight=1)
        dark_titlebar(self.top)
        self.top.update_idletasks()
        w, h = self.top.winfo_width(), self.top.winfo_height()
        cx = parent.winfo_rootx() + parent.winfo_width() // 2
        cy = parent.winfo_rooty() + parent.winfo_height() // 2
        self.top.geometry(f"+{cx - w // 2}+{cy - h // 2}")

    def _ok(self):
        result = {}
        for slot, var in self.vars.items():
            name = var.get()
            if not name or name == "不设置":
                continue
            for dev_id, dev_name in self.devices:
                if dev_name == name:
                    result[slot] = {"device": dev_id, "name": name}
                    break
        self.result = result
        # 销毁窗口前把等待秒数读出来，别等销毁后再读 StringVar（可能取不到值）
        try:
            val = int(str(self.delay_var.get()).strip())
        except Exception:
            val = self._init_delay
        self.delay_result = max(0, min(300, val))
        self.confirmed = True
        self.top.destroy()


_single_mutex = None      # 持有句柄，进程退出才释放；防止第二个主窗口


def _acquire_single_mutex():
    """已有主窗口返回 False；否则抢到互斥体并保持持有。"""
    global _single_mutex
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool,
                                          ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        ctypes.set_last_error(0)
        h = kernel32.CreateMutexW(None, False, store.SINGLE_MUTEX)
        if h and ctypes.get_last_error() == 183:   # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(h)
            return False
        _single_mutex = h
        return True
    except Exception:
        return True


def _bring_to_front(root):
    """把主窗口拉到前台并抢焦点（AttachThreadInput 绕开 Windows 前台锁）。"""
    try:
        root.attributes("-topmost", True)
        root.after(200, lambda: root.attributes("-topmost", False))
        root.focus_force()
        hwnd = _user32.GetAncestor(root.winfo_id(), GA_ROOT)
        kernel32 = ctypes.WinDLL("kernel32")
        _user32.GetForegroundWindow.restype = ctypes.c_void_p
        _user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p]
        fg = _user32.GetForegroundWindow()
        fg_tid = _user32.GetWindowThreadProcessId(fg, None)
        my_tid = kernel32.GetCurrentThreadId()
        if fg_tid and fg_tid != my_tid:
            _user32.AttachThreadInput(my_tid, fg_tid, True)
            try:
                _user32.BringWindowToTop(hwnd)
                _user32.SetForegroundWindow(hwnd)
            finally:
                _user32.AttachThreadInput(my_tid, fg_tid, False)
        else:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def main(paths=None):
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)   # 高分屏字体不模糊
    except Exception:
        pass

    store.enqueue_paths(paths)                    # 命令行路径先投递
    if not _acquire_single_mutex():
        return                                    # 已启动：路径已投递，本进程直接退出

    os.makedirs(BASE_DIR, exist_ok=True)
    root = tk.Tk()
    MultiOpenApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
