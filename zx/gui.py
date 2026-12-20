"""智学网下载器 · 图形界面（tkinter）。

三个标签页对应三类批量任务：

* **考试列表**：按学年列出考试，勾选后整卷导出（成绩表 + 每科试卷 + 原卷 + 错题本）。
* **试卷库**：把所有考试的试卷摊平成一张表，挑哪份下哪份（原卷扫描 + 题目）。
* **错题本**：只导出错题（题干/我的答案/正确答案/解析 + 图片）。

顶部负责登录态：优先「从 Edge 获取」，也可以手填 token。
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import chrome as chrome_mod
from . import formats as fmt
from .htmlmd import set_math_display
from .api import AuthError, ZhixueClient, ZhixueError, jwt_expiry
from .throttle import RiskStop, Throttle, make_sync_throttle, sync_fast_enabled
from .config import Config
from .labels import (
    EXAM_TYPE_LABELS,
    exam_type_label,
    exam_year_label,
    grade_from_exam_name,
    region_label,
)
from .export import (
    ExportOptions,
    ExportResult,
    export_exam,
    export_single_paper,
    ms_to_text,
    num,
    parse_time_ms,
    safe_name,
    subject_of,
)

APP_TITLE = "智学网下载器"
FONT = ("Microsoft YaHei UI", 9)
CACHE_TTL = 6 * 3600
ALL_SUBJECTS = "全部科目"
# 下拉框里的科目顺序（不在表里的排后面）
SUBJECT_ORDER = [
    "语文", "数学", "英语", "物理", "化学", "生物",
    "政治", "历史", "地理", "道德与法治", "历史与社会",
    "科学", "技术", "信息", "音乐", "美术", "体育",
]
DPI_SCALE = 1.0
ALL_VALUE = "全部"


def report_time_ms(item: Dict[str, Any]) -> int:
    """列表项的排序/显示时间（考试是毫秒，作业可能给日期字符串）。"""
    source = item.get("_source")
    primary = item.get("generateTime") if source == "homework" else item.get("examCreateDateTime")
    return (
        parse_time_ms(primary)
        or parse_time_ms(item.get("examCreateDateTime"))
        or parse_time_ms(item.get("generateTime"))
    )


def _work_area() -> Optional[Tuple[int, int, int, int]]:
    """Windows 桌面可用区域 (left, top, right, bottom)，不含任务栏。"""
    if sys.platform != "win32":
        return None

    class _Rect(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    rect = _Rect()
    try:
        # SPI_GETWORKAREA = 48
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:  # noqa: BLE001
        pass
    return None


def enable_dpi_awareness() -> float:
    """让窗口按物理像素渲染，并返回 DPI 缩放比（96 DPI = 1.0）。

    进程若声明为 DPI 不感知，在 125%/150%/200% 缩放的屏幕上 Windows 会把整窗
    位图拉伸，汉字笔画就会发虚——这就是「界面文字模糊」的根因。
    必须在创建任何 Tk 窗口之前调用，且只生效一次。
    """
    global DPI_SCALE
    if sys.platform != "win32":
        return DPI_SCALE
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE（Win8.1+）
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            return DPI_SCALE
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if dpi and dpi > 0:
            DPI_SCALE = max(1.0, dpi / 96.0)
    except Exception:  # noqa: BLE001
        pass
    return DPI_SCALE


# ---------------------------------------------------------------- 复选表格
class CheckTree(ttk.Frame):
    """带勾选列的表格。列 = [(key, 标题, 宽度, 对齐)]。"""

    def __init__(self, master, columns: List[Tuple[str, str, int, str]], scale: float = 1.0):
        super().__init__(master)
        self.columns = columns
        self.scale = scale
        keys = [c[0] for c in columns]
        self.tree = ttk.Treeview(self, columns=keys, show="headings", selectmode="extended")
        for key, heading, width, anchor in columns:
            self.tree.heading(key, text=heading)
            self.tree.column(
                key,
                width=int(width * scale),
                minwidth=int(32 * scale),
                anchor=anchor,
                stretch=key in ("name", "paper", "exam"),
            )
        scroll = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self._values: Dict[str, Dict[str, Any]] = {}
        self._payload: Dict[str, Any] = {}
        self._hidden: set = set()
        self.tree.bind("<Button-1>", self._on_click, add="+")
        self.tree.bind("<space>", self._on_space, add="+")
        self.tree.bind("<Motion>", self._on_motion, add="+")
        self.on_change: Optional[Callable[[], None]] = None
        #: (iid, "#列号") -> True 表示已处理，别再做默认动作
        self.on_cell_click: Optional[Callable[[str, str], bool]] = None

    # -- 数据 ---------------------------------------------------------------
    def add(self, iid: str, values: Dict[str, Any], payload: Any = None, checked: bool = False) -> None:
        row = dict(values)
        row["sel"] = "☑" if checked else "☐"
        self._values[iid] = row
        self._payload[iid] = payload
        self.tree.insert("", "end", iid=iid, values=[row.get(c[0], "") for c in self.columns])

    def update_row(self, iid: str, **values: Any) -> None:
        if iid not in self._values:
            return
        self._values[iid].update(values)
        self.tree.item(iid, values=[self._values[iid].get(c[0], "") for c in self.columns])

    def clear(self) -> None:
        for iid in list(self._hidden) + list(self.tree.get_children("")):
            if self.tree.exists(iid):
                self.tree.delete(iid)
        self._hidden.clear()
        self._values.clear()
        self._payload.clear()

    def payload(self, iid: str) -> Any:
        return self._payload.get(iid)

    def checked(self) -> List[str]:
        return [i for i, v in self._values.items() if v.get("sel") == "☑"]

    def all_iids(self) -> List[str]:
        return list(self._values.keys())

    def set_visible(self, iid: str, flag: bool) -> None:
        """显示/隐藏行：用 detach/reattach，数据（勾选状态、payload）都保留。"""
        if flag:
            if iid in self._hidden:
                self._hidden.discard(iid)
                self.tree.reattach(iid, "", "end")
        elif iid not in self._hidden:
            self._hidden.add(iid)
            self.tree.detach(iid)

    def is_visible(self, iid: str) -> bool:
        return iid in self._values and iid not in self._hidden

    def visible_iids(self) -> List[str]:
        """当前真正显示在表格里的行（被筛选隐藏的不算）。"""
        return list(self.tree.get_children(""))

    def set_all(self, flag: bool, visible_only: bool = False) -> None:
        targets = self.visible_iids() if visible_only else self.all_iids()
        for iid in targets:
            self.set_checked(iid, flag)

    def invert(self, visible_only: bool = False) -> None:
        targets = self.visible_iids() if visible_only else self.all_iids()
        for iid in targets:
            self.set_checked(iid, self._values[iid].get("sel") != "☑")

    def checked_count(self) -> int:
        return sum(1 for v in self._values.values() if v.get("sel") == "☑")

    def set_checked(self, iid: str, flag: bool) -> None:
        self.update_row(iid, sel="☑" if flag else "☐")
        if self.on_change is not None:
            self.on_change()

    def is_checked(self, iid: str) -> bool:
        return self._values.get(iid, {}).get("sel") == "☑"

    def toggle_selected(self) -> int:
        """空格键：把表格里高亮选中的行整体取反，返回处理行数。"""
        iids = [i for i in self.tree.selection() if i in self._values]
        if not iids:
            return 0
        flag = not all(self.is_checked(i) for i in iids)
        for iid in iids:
            self.update_row(iid, sel="☑" if flag else "☐")
        if self.on_change is not None:
            self.on_change()
        return len(iids)

    def _on_space(self, _event):
        if self.toggle_selected():
            return "break"
        return None

    # -- 事件 ---------------------------------------------------------------
    def column_id(self, key: str) -> str:
        """列 key → Treeview 的 "#n" 标识。"""
        keys = [c[0] for c in self.columns]
        return f"#{keys.index(key) + 1}" if key in keys else ""

    def _on_click(self, event) -> Optional[str]:
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        column = self.tree.identify_column(event.x)
        if column == "#1":
            self.set_checked(iid, self._values[iid].get("sel") != "☑")
            return "break"
        if self.on_cell_click is not None and self.on_cell_click(iid, column):
            return "break"
        return None

    def _on_motion(self, event) -> None:
        """鼠标移到可点击的「导出」列时换成手型。"""
        if self.on_cell_click is None:
            return
        target = ""
        if self.tree.identify_region(event.x, event.y) == "cell":
            column = self.tree.identify_column(event.x)
            if column and column != "#1":
                target = "hand2"
        try:
            self.tree.configure(cursor=target)
        except tk.TclError:
            pass


# ---------------------------------------------------------------- 主窗口
class App(tk.Tk):
    def __init__(self, config: Optional[Config] = None):
        super().__init__()
        self.config_data = config or Config.load()
        set_math_display(bool(self.config_data.get("math_display", True)))
        self.client: Optional[ZhixueClient] = None
        self._throttle_obj: Optional[Throttle] = None
        self.exams: List[Dict[str, Any]] = []
        self.paper_rows: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self.error_state: Dict[str, Optional[int]] = {}
        self.profile: Dict[str, Any] = {}
        self._after_fill_exams: Optional[Callable[[], None]] = None
        self._queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._busy = False
        self._last_export_root: Optional[Path] = None
        self._cancel = threading.Event()
        self._stop = False
        self._login_proc = None
        self._select_pairs: List[Tuple[Any, Any, bool]] = []
        self.sync_dir_var = tk.StringVar(value=str(self.config_data.sync_dir))
        self.sync_json_var = tk.BooleanVar(value="json" in self.config_data.sync_formats)
        self.sync_md_var = tk.BooleanVar(value="md" in self.config_data.sync_formats)
        self.sync_docx_var = tk.BooleanVar(value="docx" in self.config_data.sync_formats)
        self.sync_pdf_var = tk.BooleanVar(value="pdf" in self.config_data.sync_formats)
        self.sync_refresh_var = tk.BooleanVar(value=False)
        self.sync_fast_var = tk.BooleanVar(
            value=sync_fast_enabled(self.config_data)
        )
        self.sync_fast_concurrency_var = tk.IntVar(
            value=int(self.config_data.get("sync_fast_concurrency") or 6)
        )
        self.sync_fast_image_threads_var = tk.IntVar(
            value=int(self.config_data.get("sync_fast_image_threads") or 12)
        )
        self.sync_fast_min_var = tk.DoubleVar(
            value=(
                0.0
                if self.config_data.get("sync_fast_min_delay") is None
                else float(self.config_data.get("sync_fast_min_delay"))
            )
        )
        self.sync_fast_max_var = tk.DoubleVar(
            value=(
                0.02
                if self.config_data.get("sync_fast_max_delay") is None
                else float(self.config_data.get("sync_fast_max_delay"))
            )
        )
        self.sync_info_var = tk.StringVar(value="尚未同步。点「立即同步」开始。")
        self._sync_plan = None
        self._sync_rows: Dict[str, Dict[str, Any]] = {}
        self._subject_cancel: Dict[str, threading.Event] = {}
        self._pending_sync = None
        self._draining = False
        # 最近一次向平台确认的结果：valid / invalid；None 表示只看本地 JWT。
        self._login_verified: Optional[str] = None

        self.scale = enable_dpi_awareness()
        self.title(APP_TITLE)
        try:
            ico = Path(__file__).with_name("assets") / "zx.ico"
            if ico.exists():
                self.iconbitmap(default=str(ico))
                try:
                    from tkinter import PhotoImage

                    self._icon_img = PhotoImage(file=str(ico))
                    self.iconphoto(True, self._icon_img)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - 图标失败不影响启动
            pass
        # 字体用「点」为单位，会随 tk scaling 自动放大；窗口和行高是像素，得自己乘
        try:
            self.tk.call("tk", "scaling", 96.0 * self.scale / 72.0)
        except tk.TclError:
            pass
        self._fit_window()
        self.minsize(int(940 * self.scale), int(600 * self.scale))
        self.option_add("*Font", FONT)
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=int(24 * self.scale))
        style.configure("Head.TLabel", font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("Hint.TLabel", foreground="#666")
        style.configure("AccountHint.TLabel", foreground="#666")
        style.configure("AccountInfo.TLabel", foreground="#1f5fa8")
        style.configure("AccountOk.TLabel", foreground="#18794e", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("AccountWarn.TLabel", foreground="#8a5a00", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("AccountError.TLabel", foreground="#b42318", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Section.TLabel", font=("Microsoft YaHei UI", 11, "bold"), foreground="#1f5fa8")
        style.configure("Step.TLabel", foreground="#1f5fa8")
        style.configure("Card.TLabelframe", padding=12)
        style.configure("Card.TLabelframe.Label", font=("Microsoft YaHei UI", 11, "bold"),
                        foreground="#1f5fa8")

        self.cache_file = Path.home() / ".zhixue-downloader" / "papers_cache.json"
        self._build_header()
        self._build_notebook()
        self._build_status()
        self.after(120, self._drain_queue)
        self.after(400, self.check_export_tools)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.refresh_login_state()

    def _fit_window(self) -> None:
        """按屏幕可用区域决定窗口大小并居中，避免 200% 缩放下窗口撑出屏幕。"""
        width = int(1180 * self.scale)
        height = int(760 * self.scale)
        area = _work_area()
        if not area:
            self.geometry(f"{width}x{height}")
            return
        left, top, right, bottom = area
        avail_w, avail_h = max(1, right - left), max(1, bottom - top)
        width = min(width, int(avail_w * 0.94))
        height = min(height, int(avail_h * 0.94))
        x = left + max(0, (avail_w - width) // 2)
        y = top + max(0, (avail_h - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")

    # ------------------------------------------------------------- 界面搭建
    def _build_header(self) -> None:
        frame = ttk.Frame(self, padding=(14, 10, 14, 2))
        frame.pack(fill="x")

        row1 = ttk.Frame(frame)
        row1.pack(fill="x")
        ttk.Label(row1, text="账号", style="Section.TLabel").pack(side="left", padx=(0, 10))
        self.login_label = ttk.Label(row1, text="登录态：未获取", style="Head.TLabel")
        self.login_label.pack(side="left")
        self.uid_label = ttk.Label(row1, text="", style="Hint.TLabel")
        self.uid_label.pack(side="left", padx=(10, 0))

        box = ttk.Frame(row1)
        box.pack(side="right")
        self.btn_check = ttk.Button(box, text="校验", command=self.on_check_token, width=8)
        self.btn_check.pack(side="right", padx=(8, 0))
        self.btn_sync_top = ttk.Button(box, text="立即同步", width=10, command=self.on_sync)
        self.btn_sync_top.pack(side="right", padx=(8, 0))
        self.btn_login = ttk.Button(box, text="刷新登录态 ▾", width=14, command=self._show_login_menu)
        self._login_menu = tk.Menu(self.btn_login, tearoff=False)
        self._login_menu.add_command(
            label="从 Edge 自动打开（推荐）", command=lambda: self.on_auto_login("edge")
        )
        self._login_menu.add_command(
            label="脚本启动 Edge（手动双击）", command=lambda: self.on_auto_login("edge", True)
        )
        self._login_menu.add_separator()
        self._login_menu.add_command(
            label="从 Chrome 自动打开", command=lambda: self.on_auto_login("chrome")
        )
        self._login_menu.add_command(
            label="脚本启动 Chrome（手动双击）", command=lambda: self.on_auto_login("chrome", True)
        )
        self._login_menu.add_separator()
        self._login_menu.add_command(label="手动填 Token…", command=self.on_paste_token)
        self.btn_login.pack(side="right")
        # 兼容旧代码里对这几个按钮的引用（禁用/启用时统一处理）
        self.btn_paste = self.btn_login
        self.btn_login_script = self.btn_login
        self.btn_login_chrome = self.btn_login

        row2 = ttk.Frame(frame)
        row2.pack(fill="x", pady=(2, 0))
        ttk.Label(
            row2,
            text="① 刷新登录态　→　② 到页签里点「加载」拉数据　→　③ 勾选后点「导出」",
            style="Step.TLabel",
        ).pack(side="left")

        row3 = ttk.Frame(frame)
        row3.pack(fill="x", pady=(4, 2))
        self.account_feedback_var = tk.StringVar(
            value="点「校验」可确认当前登录态；刷新时会优先检查是否仍然有效。"
        )
        self.account_feedback_label = ttk.Label(
            row3,
            textvariable=self.account_feedback_var,
            style="AccountHint.TLabel",
            justify="left",
            wraplength=int(1120 * self.scale),
        )
        self.account_feedback_label.pack(side="left", anchor="w")

    def _set_account_feedback(self, message: str, level: str = "info") -> None:
        """在顶部账号区显示持久、醒目的操作结果（不依赖底部日志）。"""
        styles = {
            "hint": "AccountHint.TLabel",
            "info": "AccountInfo.TLabel",
            "ok": "AccountOk.TLabel",
            "warn": "AccountWarn.TLabel",
            "error": "AccountError.TLabel",
        }
        self.account_feedback_var.set(str(message))
        self.account_feedback_label.configure(style=styles.get(level, styles["info"]))

    @staticmethod
    def _short_feedback_detail(detail: Any, limit: int = 84) -> str:
        text = " ".join(str(detail or "未知错误").split())
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"

    def _show_login_menu(self) -> None:
        """点「刷新登录态」弹出菜单（比 Menubutton 的小箭头干净）。"""
        self._set_account_feedback("请选择刷新方式：自动获取、脚本启动或手动填写 Token。", "info")
        button = self.btn_login
        x = button.winfo_rootx()
        y = button.winfo_rooty() + button.winfo_height()
        try:
            self._login_menu.tk_popup(x, y)
        finally:
            self._login_menu.grab_release()

    def _build_notebook(self) -> None:
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=4)
        self._build_exam_tab()
        self._build_paper_tab()
        self._build_library_tab()
        self._build_report_tab()
        self._build_report_completion_tab()
        self._build_error_tab()
        self._build_sync_tab()
        self._build_settings_tab()

    def _build_exam_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  考试列表  ")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="学年范围：").pack(side="left")
        self.year_var = tk.StringVar(value="最近 3 学年")
        self.year_box = ttk.Combobox(
            bar,
            textvariable=self.year_var,
            state="readonly",
            width=12,
            values=["最近 1 学年", "最近 2 学年", "最近 3 学年", "全部学年"],
        )
        self.year_box.pack(side="left")
        self.year_box.bind("<<ComboboxSelected>>", lambda _e: None)
        self.btn_load_exams = ttk.Button(bar, text="加载考试", command=self.on_load_exams)
        self.btn_load_exams.pack(side="left", padx=(8, 0))
        self.btn_select_exams = ttk.Button(bar, text="全选")
        self.btn_select_exams.pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="反选", command=self.exam_tree_invert).pack(side="left", padx=2)
        self.btn_export_exams = ttk.Button(
            bar, text="导出选中", command=self.on_export_exams, state="disabled"
        )
        self.btn_export_exams.pack(side="left", padx=2)
        self.exam_count = ttk.Label(bar, text="", style="Hint.TLabel")
        self.exam_count.pack(side="right")

        self.exam_tree = CheckTree(
            tab,
            [
                ("sel", "", 36, "center"),
                ("date", "考试时间", 140, "w"),
                ("name", "考试名称", 520, "w"),
                ("type", "类型", 120, "w"),
                ("score", "得分", 90, "center"),
            ],
            scale=self.scale,
        )
        self.exam_tree.pack(fill="both", expand=True)
        self.exam_tree.on_change = self.refresh_exam_counts
        self._register_select(self.btn_select_exams, self.exam_tree, False)

    def exam_tree_invert(self) -> None:
        self.exam_tree.invert()

    def _filter_box(
        self, parent: Any, label: str, variable: tk.StringVar, width: int
    ) -> ttk.Combobox:
        ttk.Label(parent, text=f"{label}：").pack(side="left", padx=(10, 2))
        box = ttk.Combobox(
            parent, textvariable=variable, state="readonly", width=width, values=[ALL_VALUE]
        )
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _e: self.apply_paper_filter())
        return box

    def _build_paper_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  我的试卷  ")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))

        row1 = ttk.Frame(bar)
        row1.pack(fill="x")
        row2 = ttk.Frame(bar)
        row2.pack(fill="x", pady=(4, 0))

        self.btn_load_papers = ttk.Button(row1, text="加载全部试卷", command=self.on_load_papers)
        self.btn_load_papers.pack(side="left")
        self.btn_load_all_years = ttk.Button(
            row1, text="全部学年加载", command=self.on_load_all_years
        )
        self.btn_load_all_years.pack(side="left", padx=(4, 0))

        self.paper_year = tk.StringVar(value=ALL_VALUE)
        self.paper_year_box = self._filter_box(row1, "年份", self.paper_year, 7)
        self.paper_grade = tk.StringVar(value=ALL_VALUE)
        self.paper_grade_box = self._filter_box(row1, "年级", self.paper_grade, 7)
        self.paper_region = tk.StringVar(value=ALL_VALUE)
        self.paper_region_box = self._filter_box(row1, "地区", self.paper_region, 7)
        self.paper_subject = tk.StringVar(value=ALL_SUBJECTS)
        self.paper_subject_box = self._filter_box(row1, "学科", self.paper_subject, 7)
        self.paper_type = tk.StringVar(value=ALL_VALUE)
        self.paper_type_box = self._filter_box(row1, "类型", self.paper_type, 7)
        self.paper_school = tk.StringVar(value=ALL_VALUE)
        self.paper_school_box = self._filter_box(row2, "学校", self.paper_school, 14)
        self.paper_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.paper_count.pack(side="right")

        self.paper_filter = tk.StringVar()
        ttk.Label(row2, text="关键词").pack(side="left", padx=(0, 2))
        entry = ttk.Entry(row2, textvariable=self.paper_filter, width=16)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self.apply_paper_filter())
        self.btn_select_papers = ttk.Button(row2, text="全选(当前筛选)")
        self.btn_select_papers.pack(side="left", padx=6)
        ttk.Button(row2, text="反选", command=lambda: self.paper_tree.invert(True)).pack(
            side="left", padx=(0, 6)
        )
        self.btn_export_papers = ttk.Button(
            row2, text="导出选中试卷", command=self.on_export_papers, state="disabled"
        )
        self.btn_export_papers.pack(side="left", padx=6)
        ttk.Label(
            row2, text="数据源：我的考试（可搭配 Chrome 登录态刷新）", style="Hint.TLabel"
        ).pack(side="right")

        self.paper_tree = CheckTree(
            tab,
            [
                ("sel", "", 36, "center"),
                ("date", "考试时间", 130, "w"),
                ("subject", "科目", 70, "center"),
                ("grade", "年级", 90, "center"),
                ("paper", "试卷", 340, "w"),
                ("score", "得分", 90, "center"),
                ("exam", "考试", 280, "w"),
                ("op", "导出", 52, "center"),
            ],
            scale=self.scale,
        )
        self.paper_tree.on_change = self.refresh_counts
        self._register_select(self.btn_select_papers, self.paper_tree, True)
        self.paper_tree.on_cell_click = self._on_paper_cell
        self.paper_tree.pack(fill="both", expand=True)

    # ------------------------------------------------------- 试卷库（全国）
    def _lib_box(
        self,
        parent: Any,
        label: str,
        variable: tk.StringVar,
        width: int,
        callback: Optional[Callable[[], None]] = None,
    ) -> ttk.Combobox:
        ttk.Label(parent, text=f"{label}：").pack(side="left", padx=(10, 2))
        box = ttk.Combobox(
            parent, textvariable=variable, state="readonly", width=width, values=[ALL_VALUE]
        )
        box.pack(side="left")
        if callback:
            box.bind("<<ComboboxSelected>>", lambda _e: callback())
        return box

    def _build_library_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  试卷库(全国)  ")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        row1 = ttk.Frame(bar)
        row1.pack(fill="x")
        row2 = ttk.Frame(bar)
        row2.pack(fill="x", pady=(4, 0))

        self.btn_lib_filters = ttk.Button(
            row1, text="加载筛选项", command=self.on_load_library_filters
        )
        self.btn_lib_filters.pack(side="left")
        self.btn_lib_query = ttk.Button(row1, text="查询试卷", command=self.on_query_library)
        self.btn_lib_query.pack(side="left", padx=(4, 0))

        self.lib_province = tk.StringVar(value=ALL_VALUE)
        self.lib_province_box = self._lib_box(
            row1, "省份", self.lib_province, 9, self.on_library_province_changed
        )
        self.lib_city = tk.StringVar(value=ALL_VALUE)
        self.lib_city_box = self._lib_box(row1, "城市", self.lib_city, 9)
        self.lib_year = tk.StringVar(value=ALL_VALUE)
        self.lib_year_box = self._lib_box(row1, "年份", self.lib_year, 8)
        self.lib_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.lib_count.pack(side="right")

        self.lib_grade = tk.StringVar(value=ALL_VALUE)
        self.lib_grade_box = self._lib_box(row2, "年级", self.lib_grade, 6)
        self.lib_subject = tk.StringVar(value=ALL_VALUE)
        self.lib_subject_box = self._lib_box(row2, "学科", self.lib_subject, 8)
        self.lib_filter = tk.StringVar()
        ttk.Label(row2, text="关键词").pack(side="left", padx=(10, 2))
        ttk.Entry(row2, textvariable=self.lib_filter, width=14).pack(side="left")
        self.btn_select_library = ttk.Button(row2, text="全选(当前筛选)")
        self.btn_select_library.pack(side="left", padx=6)
        ttk.Button(row2, text="反选", command=lambda: self.lib_tree.invert(True)).pack(
            side="left", padx=(0, 6)
        )
        self.btn_export_library = ttk.Button(
            row2, text="导出选中试卷", command=self.on_export_library, state="disabled"
        )
        self.btn_export_library.pack(side="left", padx=6)
        ttk.Label(
            row2, text="来源：App 试卷库（AT / AX-UI 见设置）", style="Hint.TLabel"
        ).pack(side="right")

        self.lib_tree = CheckTree(
            tab,
            [
                ("sel", "", 30, "center"),
                ("province", "省份", 90, "center"),
                ("grade", "年级", 80, "center"),
                ("subject", "学科", 70, "center"),
                ("title", "试卷", 460, "w"),
                ("type", "类型", 80, "center"),
                ("topics", "题数", 60, "center"),
                ("score", "总分", 70, "center"),
                ("year", "年份", 70, "center"),
                ("op", "导出", 52, "center"),
            ],
            scale=self.scale,
        )
        self.lib_tree.on_change = self.refresh_library_count
        if hasattr(self, "btn_select_library"):
            self._register_select(self.btn_select_library, self.lib_tree, True)
        self.lib_tree.on_cell_click = self._on_library_cell
        self.lib_tree.pack(fill="both", expand=True)

    # ---- 数据 -----------------------------------------------------------
    def _library_client(self) -> Any:
        from zx.secretpaper import SecretPaperClient

        token = str(self.config_data.get("axToken") or "")
        ax_id = str(self.config_data.get("axId") or "")
        if not token:
            raise ValueError(
                "还没配置试卷库 token。\n\n"
                "抓包（probe\\run_capture.cmd --decrypt）后运行：\n"
                "  python zhixue_downloader.py library --harvest \"probe\\cap\\<目录>\"\n"
                "或在「设置」里手动填 AT / AX-UI。"
            )
        return SecretPaperClient(token, ax_id, throttle=self._throttle())

    def _lib_options(self) -> Dict[str, List[Dict[str, str]]]:
        """把 conditions 归一化成 [{code,name}]。"""
        from zx.secretpaper import find_by_name  # noqa: F401 - 保持导入一致性

        cond = self.lib_conditions or {}
        return {
            "provinces": [
                {"code": str(p.get("areaId") or ""), "name": str(p.get("areaName") or "")}
                for p in cond.get("provinces") or []
            ],
            "grades": [
                {"code": str(g.get("code") or ""), "name": str(g.get("name") or "")}
                for g in cond.get("grades") or []
            ],
            "years": [
                {"code": str(y.get("code") or ""), "name": str(y.get("name") or "")}
                for y in cond.get("years") or []
            ],
            "subjects": [
                {"code": str(x.get("code") or ""), "name": str(x.get("name") or "")}
                for x in (self.lib_subjects or [])
            ],
        }

    def _fill_library_options(self) -> None:
        opts = self._lib_options()
        self.lib_province_box["values"] = [ALL_VALUE] + [o["name"] for o in opts["provinces"]]
        self.lib_grade_box["values"] = [ALL_VALUE] + [o["name"] for o in opts["grades"]]
        self.lib_year_box["values"] = [ALL_VALUE] + [o["name"] for o in opts["years"]]
        self.lib_subject_box["values"] = [ALL_VALUE] + [o["name"] for o in opts["subjects"]]

    def on_load_library_filters(self) -> None:
        def work() -> None:
            try:
                client = self._library_client()
                self.lib_subjects = client.subjects()
                self.lib_conditions = client.conditions()
            except Exception as exc:  # noqa: BLE001
                self.log(f"加载筛选项失败：{exc}")
                return
            opts = self._lib_options()
            self.log(
                "试卷库筛选项：%d 省 / %d 年级 / %d 年份 / %d 学科"
                % (len(opts["provinces"]), len(opts["grades"]), len(opts["years"]), len(opts["subjects"]))
            )
            self._queue.put(("after", self._fill_library_options))

        self.run_task(work, "加载试卷库筛选项")

    def on_library_province_changed(self) -> None:
        name = self.lib_province.get()
        if name == ALL_VALUE:
            self.lib_city_box["values"] = [ALL_VALUE]
            self.lib_city.set(ALL_VALUE)
            return
        from zx.secretpaper import find_by_name

        opts = self._lib_options()
        province_code = find_by_name(opts["provinces"], name)
        if not province_code:
            return

        def work() -> None:
            try:
                cities = self._library_client().cities(province_code)
            except Exception as exc:  # noqa: BLE001
                self.log(f"取城市失败：{exc}")
                return
            names = [ALL_VALUE] + [str(c.get("areaName") or "") for c in cities if c.get("areaName")]

            def apply() -> None:
                self.lib_city_box["values"] = names
                self.lib_city.set(ALL_VALUE)

            self._queue.put(("after", apply))

        self.run_task(work, f"加载 {name} 城市")

    def on_query_library(self) -> None:
        province_name = self.lib_province.get()
        city_name = self.lib_city.get()
        grade_name = self.lib_grade.get()
        subject_name = self.lib_subject.get()
        year_name = self.lib_year.get()
        keyword = self.lib_filter.get().strip()
        limit = 200

        def work() -> None:
            from zx.secretpaper import find_by_name

            try:
                client = self._library_client()
                if not self.lib_conditions:
                    self.lib_subjects = client.subjects()
                    self.lib_conditions = client.conditions()
                    self._queue.put(("after", self._fill_library_options))
            except Exception as exc:  # noqa: BLE001
                self.log(f"查询失败：{exc}")
                return

            opts = self._lib_options()

            def code_of(value: str, options: List[Dict[str, Any]]) -> str:
                """「全部」/空 → 空串（接口拿 '全部' 当 code 会查不到东西）。"""
                if not value or value == ALL_VALUE:
                    return ""
                return find_by_name(options, value)

            province_code = code_of(province_name, opts["provinces"])
            grade_code = code_of(grade_name, opts["grades"])
            year_code = code_of(year_name, opts["years"])
            subject_code = code_of(subject_name, opts["subjects"])
            city_code = ""
            if province_code and city_name != ALL_VALUE:
                try:
                    cities = client.cities(province_code)
                    city_code = find_by_name(
                        [{"code": str(c.get("areaId") or ""), "name": str(c.get("areaName") or "")}
                         for c in cities], city_name
                    )
                except Exception:  # noqa: BLE001
                    city_code = ""

            targets = [province_code] if province_code else [o["code"] for o in opts["provinces"]]
            self.log(
                "查询试卷库：省份=%s 城市=%s 年级=%s 学科=%s 年份=%s 关键词=%s（上限 %d 份）"
                % (province_name, city_name, grade_name, subject_name, year_name, keyword or "无", limit)
            )
            rows: List[Any] = []
            seen = set()
            for i, pv in enumerate(targets, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                if len(targets) > 1:
                    self.set_status(f"遍历省份 {i}/{len(targets)}")
                try:
                    for paper in client.iter_papers(
                        limit=limit,
                        province_id=pv,
                        city_id=city_code,
                        grade_code=grade_code,
                        subject_code=subject_code,
                        year_code=year_code,
                    ):
                        if keyword and keyword not in paper.title:
                            continue
                        if paper.id in seen:
                            continue
                        seen.add(paper.id)
                        rows.append(paper)
                        if len(rows) >= limit:
                            break
                except Exception as exc:  # noqa: BLE001
                    self.log(f"  省份 {pv} 查询失败：{exc}")
                if len(rows) >= limit:
                    self.log(f"已达上限 {limit} 份，停止继续查询")
                    break
            self.lib_rows = rows
            self.log(f"查到 {len(rows)} 份试卷")
            self._queue.put(("after", self.fill_library_tree))

        self.run_task(work, "查询试卷库")

    def fill_library_tree(self) -> None:
        self.lib_tree.clear()
        for index, paper in enumerate(self.lib_rows):
            self.lib_tree.add(
                f"L{index}",
                {
                    "province": paper.province_name,
                    "grade": paper.grade_name,
                    "subject": paper.subject_name,
                    "title": paper.title,
                    "type": paper.exam_type_txt,
                    "topics": str(paper.topic_count or ""),
                    "score": "",
                    "year": ms_to_text(paper.date_ms)[:4] if paper.date_ms else "",
                    "op": "导出",
                },
                payload=paper,
            )
        self.refresh_library_count()

    def refresh_library_count(self) -> None:
        total = len(self.lib_rows)
        selected = self.lib_tree.checked_count() if total else 0
        self.lib_count.configure(text=f"共 {total} 份 · 已选 {selected}")
        self._sync_select_buttons()
        if hasattr(self, "btn_export_library"):
            self.btn_export_library.configure(state="normal" if total else "disabled")

    def _on_library_cell(self, iid: str, column: str) -> bool:
        """点「导出」列 = 只导出这一份试卷。"""
        if column != self.lib_tree.column_id("op"):
            return False
        paper = self.lib_tree.payload(iid)
        if paper is None:
            return False
        if self._busy:
            self.log("还有任务在跑，先等它结束")
            return True
        self._export_papers([paper], "导出单份")
        return True

    def on_export_library(self) -> None:
        iids = self.lib_tree.checked()
        if not iids:
            messagebox.showinfo(APP_TITLE, "先勾选要导出的试卷")
            return
        papers = [self.lib_tree.payload(iid) for iid in iids]
        papers = [p for p in papers if p is not None]
        self._export_papers(papers, "导出试卷库")

    def _export_papers(self, papers: List[Any], task_name: str) -> None:
        if not papers:
            return
        root = self.config_data.output_dir / "paperlib"
        grade_name = self.lib_grade.get()
        province_name = self.lib_province.get()
        subject_name = self.lib_subject.get()
        year_name = self.lib_year.get()

        def work() -> None:
            from zx.paperlib import download_many, write_index

            try:
                client = self._library_client()
            except Exception as exc:  # noqa: BLE001
                self.log(f"导出失败：{exc}")
                return
            index, failed = download_many(
                client,
                papers,
                root,
                grade_label="" if grade_name == ALL_VALUE else grade_name,
                with_images=True,
                formats=tuple(self._export_options(sheets=False, errorbooks=False).formats),
                on_progress=lambda i, total, title: (
                    self.set_progress(i - 1, total),
                    self.set_status(f"下载试卷 {i}/{total}"),
                ),
                should_stop=self._cancel.is_set,
                duplicate=str(self.config_data.get("duplicate_policy") or "overwrite"),
            )
            write_index(root, index, {
                "省份": "" if province_name == ALL_VALUE else province_name,
                "年级": "" if grade_name == ALL_VALUE else grade_name,
                "学科": "" if subject_name == ALL_VALUE else subject_name,
                "年份": "" if year_name == ALL_VALUE else year_name,
            })
            for paper, reason in failed:
                self.log(f"  ✗ {paper.title}：{reason}")
            self.set_progress(len(papers), len(papers))
            pdfs = sum(1 for r in index if r.get("pdf_bytes"))
            self.log(
                f"{task_name}结束：成功 {len(index)} 份（PDF {pdfs} 个），失败 {len(failed)} 份 → {root}"
            )

        self.run_task(work, task_name)

    def _build_report_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  学情报告  ")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        row1 = ttk.Frame(bar)
        row1.pack(fill="x")
        row2 = ttk.Frame(bar)
        row2.pack(fill="x", pady=(4, 0))

        self.btn_load_reports = ttk.Button(row1, text="加载学情报告", command=self.on_load_reports)
        self.btn_load_reports.pack(side="left")
        self.report_kind = tk.StringVar(value=ALL_VALUE)
        self.report_kind_box = self._lib_box(
            row1, "类型", self.report_kind, 9, callback=self.apply_report_filter
        )
        self.report_kind_box.configure(values=[ALL_VALUE])  # 加载后按数据填充细标签
        self.report_years = tk.StringVar(value="近 1 学年")
        self.report_years_box = self._lib_box(row1, "范围", self.report_years, 9)
        self.report_years_box.configure(values=["近 1 学年", "近 2 学年", "近 3 学年"])
        self.report_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.report_count.pack(side="right")

        self.report_filter = tk.StringVar()
        ttk.Label(row2, text="关键词").pack(side="left", padx=(0, 2))
        entry = ttk.Entry(row2, textvariable=self.report_filter, width=18)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self.apply_report_filter())
        self.btn_select_reports = ttk.Button(row2, text="全选(当前筛选)")
        self.btn_select_reports.pack(side="left", padx=6)
        ttk.Button(row2, text="反选", command=lambda: self.report_tree.invert(True)).pack(
            side="left", padx=(0, 6)
        )
        self.btn_export_reports = ttk.Button(
            row2, text="导出选中报告", command=self.on_export_reports, state="disabled"
        )
        self.btn_export_reports.pack(side="left", padx=6)
        ttk.Label(row2, text="数据源：App 学情报告（与网页同一登录态）", style="Hint.TLabel").pack(
            side="right"
        )
        # 阶段2：缺漏体检、人工补录、补丁管理在工作台中完成；原导出列表保持不变。
        self.btn_report_completion = ttk.Button(
            row1, text="缺漏体检 / 人工补录…", command=self._open_report_completion
        )
        self.btn_report_completion.pack(side="right", padx=(0, 8))

        self.report_tree = CheckTree(
            tab,
            [
                ("sel", "", 36, "center"),
                ("date", "时间", 130, "w"),
                ("kind", "类型", 80, "center"),
                ("name", "报告", 520, "w"),
                ("score", "得分", 80, "center"),
                ("op", "导出", 52, "center"),
            ],
            scale=self.scale,
        )
        self.report_tree.on_change = self.refresh_report_counts
        self._register_select(self.btn_select_reports, self.report_tree, True)
        self.report_tree.on_cell_click = self._on_report_cell
        self.report_tree.pack(fill="both", expand=True)

    def _build_report_completion_tab(self) -> None:
        """阶段2：补全工作台（报告体检/人工补录 + 补丁管理）。"""
        from zx.report_completion_ui import ReportCompletionFrame

        self.report_completion = ReportCompletionFrame(self.notebook, self.config_data)
        self.notebook.add(self.report_completion, text="  报告体检与补全  ")

    def _open_report_completion(self) -> None:
        """从学情报告页一键切到补全工作台，并把刚加载的在线列表带过去。"""
        self.notebook.select(self.report_completion)
        try:
            self.report_completion.refresh(live_items=list(getattr(self, "report_rows", []) or []))
        except Exception as exc:  # noqa: BLE001 - 界面提示，不中断主程序
            messagebox.showerror(APP_TITLE, f"打开报告补全工作台失败：{exc}")

    # ------------------------------------------------------- 学情报告数据
    def on_load_reports(self) -> None:
        years_text = self.report_years.get()
        years = 3 if "3" in years_text else 2 if "2" in years_text else 1

        def work() -> None:
            import collections

            from zx import report_types as rt
            from zx.report import ReportClient

            self.set_status("拉取学情报告…")
            client = ReportClient(
                self.config_data.token,
                throttle=Throttle.from_config(self.config_data),
                student_id=str(self.config_data.get("student_id") or ""),
                school_id=str(self.config_data.get("school_id") or ""),
                clazz_id=str(self.config_data.get("clazz_id") or ""),
                app_token=str(self.config_data.get("app_token") or ""),
            )
            exams = client.list_reports("exam", years=years)
            for item in exams:
                item["_source"] = "exam"
            try:
                homeworks = client.homework_list(years=years)
            except Exception as exc:  # noqa: BLE001
                self.log(f"作业报告列表获取失败：{exc}")
                homeworks = []
            items = sorted(
                exams + homeworks,
                key=report_time_ms,
                reverse=True,
            )
            self.report_rows = items
            counter = collections.Counter(rt.badge(rt.kind_of(x)) or x.get("_source") for x in items)
            detail = "、".join(f"{k} {v}" for k, v in counter.most_common())
            self.log(f"学情报告：{len(items)} 条（近 {years} 学年）｜{detail}")
            self.fill_report_tree()

        self.run_task(work, "加载学情报告")

    @staticmethod
    def _report_is_homework(item: Dict[str, Any]) -> bool:
        return str(item.get("examType") or "") in ("homework", "limitedTimeWork")

    def fill_report_tree(self) -> None:
        self.report_tree.clear()
        for index, item in enumerate(getattr(self, "report_rows", [])):
            iid = f"r{index}"
            is_hw = self._report_is_homework(item)
            from zx import report_types as rt

            kind_label = rt.badge(rt.kind_of(item)) or ("作业报告" if is_hw else "考试报告")
            raw_time = (
                item.get("generateTime")
                if item.get("_source") == "homework"
                else item.get("examCreateDateTime")
            )
            date_text = ms_to_text(raw_time) or str(raw_time or "")[:16].replace("T", " ")
            name_text = item.get("examName") or item.get("homeworkName") or ""
            if item.get("newFlag"):
                name_text = "new  " + name_text
            self.report_tree.add(
                iid,
                {
                    "date": date_text,
                    "kind": kind_label,
                    "name": name_text,
                    "score": "" if item.get("score") in (None, "", 0, 0.0) else f"{item.get('score')}",
                    "op": "导出",
                },
                payload=item,
            )
        from zx import report_types as rt

        labels = sorted({rt.badge(rt.kind_of(x)) for x in getattr(self, "report_rows", [])} - {""})
        if hasattr(self, "report_kind_box"):
            self.report_kind_box.configure(values=[ALL_VALUE] + labels)
        self.apply_report_filter()

    def apply_report_filter(self) -> None:
        from zx import report_types as rt

        kind = self.report_kind.get() or ALL_VALUE
        keyword = (self.report_filter.get() or "").strip().lower()
        kept = 0
        for iid in self.report_tree.all_iids():
            item = self.report_tree.payload(iid) or {}
            label = rt.badge(rt.kind_of(item))
            ok_kind = kind == ALL_VALUE or kind == label
            ok_kw = not keyword or keyword in str(item.get("examName") or item.get("homeworkName") or "").lower()
            if ok_kind and ok_kw:
                self.report_tree.set_visible(iid, True)
                kept += 1
            else:
                self.report_tree.set_visible(iid, False)
        self.refresh_report_counts(kept)

    def refresh_report_counts(self, kept: Optional[int] = None) -> None:
        total = len(getattr(self, "report_rows", []))
        if kept is None:
            kept = len(self.report_tree.visible_iids())
        self.report_count.configure(
            text=f"显示 {kept} / {total} 份 · 已选 {self.report_tree.checked_count()}"
        )
        self._sync_dependency_state()
        self._sync_select_buttons()
        if hasattr(self, "btn_export_reports"):
            self.btn_export_reports.configure(state="normal" if total else "disabled")

    def _report_root(self) -> Path:
        return self.config_data.output_dir / "学情报告"

    def on_export_reports(self) -> None:
        iids = [i for i in self.report_tree.checked() if self.report_tree.is_visible(i)]
        if not iids:
            messagebox.showinfo(APP_TITLE, "先勾选要导出的学情报告")
            return
        items = [self.report_tree.payload(iid) for iid in iids]
        base = Path(self.config_data.output_dir)
        if base is None:
            return
        self._export_reports(items, "导出学情报告", base)

    def _export_reports(self, items, title: str, base: Optional[Path] = None) -> None:
        root = (base or self.config_data.output_dir) / "学情报告"
        options = self._export_options(sheets=True, errorbooks=False)

        def work() -> None:
            from zx.report import ReportClient, build_report, export_report

            total = len(items)
            ok = 0
            skipped = 0
            client = ReportClient(self.config_data.token, throttle=Throttle.from_config(self.config_data))
            for index, item in enumerate(items, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                self.set_progress(index - 1, total)
                self.set_status(f"{title} {index}/{total}")
                name = str(item.get("examName") or item.get("homeworkName") or item.get("examId") or "")
                try:
                    if item.get("_source") == "homework":
                        from zx.homework_report import build_homework_report, export_homework

                        homework = build_homework_report(
                            client, item, log=lambda m: self.log("  " + m)
                        )
                        folder, _files = export_homework(
                            homework, root, options, log=lambda m: self.log("  " + m)
                        )
                        ok += 1
                        self.log(f"  ✓ {name} → {folder}")
                        continue
                    report = build_report(client, item, log=lambda m: self.log("  " + m))
                    result = export_report(report, root, options, log=lambda m: self.log("  " + m))
                    if getattr(result, "skipped", False):
                        skipped += 1
                        continue
                    ok += 1
                    self.log(f"  ✓ {name} → {result.folder}")
                except RiskStop as exc:
                    self.log(f"  ⚠ 已停止：{exc}")
                    break
                except Exception as exc:  # noqa: BLE001
                    self.log(f"  ✗ {name}：{exc}")
            self.set_progress(total, total)
            self.log(f"{title}结束：成功 {ok}，跳过 {skipped}，共 {total}；目录 {root}")
            if ok and total > 1:
                self.after(0, self._clear_report_selection)

        self.run_task(work, title)

    def _on_report_cell(self, iid: str, column: str) -> bool:
        if self.report_tree.column_id("op") != column:
            return False
        item = self.report_tree.payload(iid)
        if item is None:
            return False
        self._export_reports([item], "导出单份报告")
        return True

    def _build_error_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  错题本  ")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        self.btn_scan = ttk.Button(bar, text="扫描哪些卷有错题", command=self.on_scan_errorbooks)
        self.btn_scan.pack(side="left")
        ttk.Label(bar, text="科目：").pack(side="left", padx=(12, 2))
        self.error_subject = tk.StringVar(value=ALL_SUBJECTS)
        self.error_subject_box = ttk.Combobox(
            bar,
            textvariable=self.error_subject,
            state="readonly",
            width=10,
            values=[ALL_SUBJECTS],
        )
        self.error_subject_box.pack(side="left")
        self.error_subject_box.bind("<<ComboboxSelected>>", lambda _e: self.apply_error_filter())
        ttk.Label(bar, text="（先加载试卷库，再扫描；扫描过的会记住结果）", style="Hint.TLabel").pack(
            side="left", padx=8
        )
        ttk.Button(bar, text="全选有错题", command=self.select_with_topics).pack(side="left", padx=6)
        ttk.Button(bar, text="反选", command=lambda: self.error_tree.invert(True)).pack(
            side="left", padx=(0, 6)
        )
        self.btn_export_errors = ttk.Button(
            bar, text="导出选中错题本", command=self.on_export_errorbooks, state="disabled"
        )
        self.btn_export_errors.pack(side="left")
        self.error_count = ttk.Label(bar, text="", style="Hint.TLabel")
        self.error_count.pack(side="right")

        self.error_tree = CheckTree(
            tab,
            [
                ("sel", "", 36, "center"),
                ("date", "考试时间", 130, "w"),
                ("subject", "科目", 70, "center"),
                ("paper", "试卷", 430, "w"),
                ("topics", "错题数", 80, "center"),
                ("exam", "考试", 300, "w"),
                ("op", "导出", 52, "center"),
            ],
            scale=self.scale,
        )
        self.error_tree.on_change = self.refresh_counts
        self.error_tree.on_cell_click = self._on_error_cell
        self.error_tree.pack(fill="both", expand=True)

    def _build_sync_tab(self) -> None:
        """用户数据单向同步页：配置同步目录 / 格式，并可一键同步。"""
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="  数据同步  ")

        ttk.Label(tab, text="用户数据单向同步（学情报告 / 错题本）", style="Section.TLabel").pack(
            anchor="w"
        )
        ttk.Label(
            tab,
            text="把当前账号自己的学情报告与错题本同步到本地：不包含全国试卷；覆盖最近 3 个学年，"
            "同步前会实际拉取列表并显示可多选的学科范围，确认后才开始。按「学科 / 学年」分类，"
            "每次只同步有变化的部分；可单独中止某个学科，其余学科继续完成。",
            style="Hint.TLabel",
            wraplength=int(980 * self.scale),
            justify="left",
        ).pack(anchor="w", pady=(4, 10))

        box = ttk.LabelFrame(tab, text="同步目录", style="Card.TLabelframe")
        box.pack(fill="x", pady=(0, 8))
        line = ttk.Frame(box)
        line.pack(fill="x")
        ttk.Entry(line, textvariable=self.sync_dir_var).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )
        ttk.Button(line, text="浏览…", width=8, command=self.choose_sync_dir).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(line, text="打开", width=6, command=self.open_sync_dir).pack(side="left")

        box2 = ttk.LabelFrame(tab, text="输出格式", style="Card.TLabelframe")
        box2.pack(fill="x", pady=(0, 8))
        line2 = ttk.Frame(box2)
        line2.pack(fill="x")
        for text, var in (
            ("JSON", self.sync_json_var),
            ("Markdown", self.sync_md_var),
            ("Word", self.sync_docx_var),
            ("PDF", self.sync_pdf_var),
        ):
            ttk.Checkbutton(line2, text=text, variable=var).pack(side="left", padx=(0, 14))

        box3 = ttk.LabelFrame(tab, text="开始同步", style="Card.TLabelframe")
        box3.pack(fill="x", pady=(0, 8))
        line3 = ttk.Frame(box3)
        line3.pack(fill="x")
        self.btn_sync = ttk.Button(line3, text="立即同步", command=self.on_sync)
        self.btn_sync.pack(side="left")
        ttk.Checkbutton(
            line3,
            text="刷新列表（忽略缓存重新拉取）",
            variable=self.sync_refresh_var,
        ).pack(side="left", padx=(10, 0))
        ttk.Checkbutton(
            line3,
            text="高效模式（默认开）",
            variable=self.sync_fast_var,
        ).pack(side="left", padx=(10, 0))
        ttk.Button(line3, text="打开同步目录", command=self.open_sync_dir).pack(
            side="left", padx=(8, 0)
        )
        ttk.Label(
            line3,
            text="点「立即同步」会先保存设置并拉取列表，再弹出学科勾选确认框；过程中可按学科中止或全局中止。",
            style="Hint.TLabel",
        ).pack(side="left", padx=(10, 0))
        ttk.Label(
            tab,
            textvariable=self.sync_info_var,
            style="Hint.TLabel",
            wraplength=int(980 * self.scale),
            justify="left",
        ).pack(anchor="w", pady=(4, 0))

        box4 = ttk.LabelFrame(tab, text="学科同步进度", style="Card.TLabelframe")
        box4.pack(fill="both", expand=True, pady=(8, 0))
        self.sync_rows_frame = ttk.Frame(box4, padding=(2, 2))
        self.sync_rows_frame.pack(fill="both", expand=True)
        ttk.Label(
            self.sync_rows_frame,
            text="确认学科后，这里会按学科显示进度条、百分比、预计剩余时间与汇总；"
            "每个学科可单独中止，其他学科不受影响。",
            style="Hint.TLabel",
            wraplength=int(960 * self.scale),
            justify="left",
        ).pack(anchor="w")

    def _scrollable(self, parent) -> ttk.Frame:
        """把内容放进可滚动区域（设置项多，小窗口也要能看全）。"""
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(wrap, highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        inner = ttk.Frame(canvas, padding=(2, 0, 10, 0))
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))

        def wheel(event) -> None:
            delta = -1 if getattr(event, "delta", 0) > 0 else 1
            canvas.yview_scroll(delta * 2, "units")

        canvas.bind_all("<MouseWheel>", lambda e: wheel(e) if wrap.winfo_ismapped() else None)
        return inner

    def _build_settings_bar(self, parent) -> None:
        """设置页底部的常驻操作条（不随内容滚动）。"""
        bar = ttk.Frame(parent, padding=(12, 6, 12, 8))
        bar.pack(side="bottom", fill="x")
        ttk.Separator(bar, orient="horizontal").pack(fill="x", pady=(0, 6))
        line = ttk.Frame(bar)
        line.pack(fill="x")
        ttk.Button(line, text="保存设置", command=self.save_settings, width=12).pack(side="left")
        ttk.Button(line, text="恢复默认", command=self.on_reset_defaults, width=10).pack(
            side="left", padx=8
        )
        ttk.Button(line, text="打开导出目录", command=self.open_output_dir).pack(side="left")
        self.btn_sync_bar = ttk.Button(line, text="立即同步", command=self.on_sync)
        self.btn_sync_bar.pack(side="left", padx=(8, 0))
        self.settings_hint = ttk.Label(line, text="导出目录选完立即生效；其余改动需要点「保存设置」", style="Hint.TLabel")
        self.settings_hint.pack(side="right")

    def _build_settings_tab(self) -> None:
        outer = ttk.Frame(self.notebook)
        self.notebook.add(outer, text="  设置  ")
        bar = ttk.Frame(outer)
        bar.pack(side="bottom", fill="x")
        self._build_settings_bar(bar)
        tab = self._scrollable(outer)

        ttk.Label(
            tab,
            text="这里的设置影响「导出」与「登录」；导出目录选完立即生效，其余改完点底部常驻条的「保存设置」。"
            "导出时直接用这里的目录，不再弹选择框。",
            style="Hint.TLabel",
            wraplength=int(980 * self.scale),
            justify="left",
        ).pack(fill="x", pady=(0, 8))

        # ---- 变量 ----
        self.dir_var = tk.StringVar(value=str(self.config_data.output_dir))
        self.json_var = tk.BooleanVar(value="json" in self.config_data.formats)
        self.md_var = tk.BooleanVar(value="md" in self.config_data.formats)
        self.docx_var = tk.BooleanVar(value="docx" in self.config_data.formats)
        self.pdf_var = tk.BooleanVar(value="pdf" in self.config_data.formats)
        self.tree_var = tk.BooleanVar(value=bool(self.config_data.get("tree_dirs", True)))
        self.math_display_var = tk.BooleanVar(value=bool(self.config_data.get("math_display", True)))
        self.images_var = tk.BooleanVar(value=bool(self.config_data["download_images"]))
        self.sheets_var = tk.BooleanVar(value=True)
        self.errorbooks_var = tk.BooleanVar(value=True)
        self.threads_var = tk.IntVar(value=int(self.config_data.get("image_threads") or 6))
        self.delay_min_var = tk.DoubleVar(value=float(self.config_data.get("throttle_min_delay") or 0.35))
        self.delay_max_var = tk.DoubleVar(value=float(self.config_data.get("throttle_max_delay") or 1.1))
        self.concurrency_var = tk.IntVar(value=int(self.config_data.get("throttle_concurrency") or 2))
        self.retries_var = tk.IntVar(value=int(self.config_data.get("throttle_retries") or 4))
        self.profile_var = tk.StringVar(
            value=str(self.config_data.get("chrome_profile") or chrome_mod.default_profile_dir())
        )
        self.ax_token_var = tk.StringVar(value=str(self.config_data.get("axToken") or ""))
        self.ax_ui_var = tk.StringVar(value=str(self.config_data.get("axId") or ""))

        def card(title: str, hint: str = "") -> ttk.Frame:
            box = ttk.LabelFrame(tab, text=title, style="Card.TLabelframe")
            box.pack(fill="x", pady=(0, 8))
            if hint:
                ttk.Label(box, text=hint, style="Hint.TLabel", justify="left").pack(
                    anchor="w", pady=(0, 6)
                )
            return box

        def row(box: ttk.Frame) -> ttk.Frame:
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            return line

        # ---- 1 导出位置 ----
        box = card("1　导出位置", "导出都写到这里；点「浏览…」选完立即生效。")
        line = row(box)
        ttk.Entry(line, textvariable=self.dir_var).pack(side="left", fill="x", expand=True)
        ttk.Button(line, text="浏览…", width=8, command=self.choose_output_dir).pack(side="left", padx=6)
        ttk.Button(line, text="打开", width=6, command=self.open_output_dir).pack(side="left")
        line2 = row(box)
        ttk.Label(line2, text="重复导出").pack(side="left")
        self.duplicate_var = tk.StringVar(value="overwrite")
        for value, text in (("overwrite", "覆盖"), ("skip", "跳过")):
            ttk.Radiobutton(
                line2, text=text, value=value, variable=self.duplicate_var
            ).pack(side="left", padx=(10, 0))
        ttk.Label(
            line2, text="同名考试/试卷/报告目录已存在时：覆盖=重下一遍，跳过=保留原样", style="Hint.TLabel"
        ).pack(side="left", padx=(12, 0))

        # ---- 2 导出格式 ----
        box = card("2　导出格式", "Word / PDF 需要本机装有 pandoc 与 Chrome，缺失时会自动降级。")
        line = row(box)
        for text, var in (("JSON", self.json_var), ("Markdown", self.md_var),
                          ("Word", self.docx_var), ("PDF", self.pdf_var)):
            ttk.Checkbutton(line, text=text, variable=var).pack(side="left", padx=(0, 16))
        line2 = row(box)
        ttk.Checkbutton(
            line2, text="复杂公式转成行间 $$…$$（关掉则全部保持行内 $…$）",
            variable=self.math_display_var,
        ).pack(side="left")

        # ---- 3 导出内容 ----
        box = card("3　导出内容", "管「要不要带哪些东西」，与上面的格式互不影响。")
        line = row(box)
        ttk.Checkbutton(line, text="下载图片", variable=self.images_var).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(line, text="包含原卷（答题卡扫描）", variable=self.sheets_var).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(line, text="包含错题本", variable=self.errorbooks_var).pack(side="left")
        line2 = row(box)
        ttk.Label(line2, text="图片并发").pack(side="left")
        ttk.Spinbox(line2, from_=1, to=16, width=5, textvariable=self.threads_var).pack(side="left", padx=(6, 4))
        ttk.Label(line2, text="（同时下载几张，默认 6）", style="Hint.TLabel").pack(side="left")

        # ---- 4 目录结构 ----
        box = card("4　目录结构", "决定文件落在磁盘上的层级。")
        line = row(box)
        ttk.Checkbutton(
            line, text="按筛选建目录树：学科 / 年级 / 年份 / 地区",
            variable=self.tree_var,
        ).pack(side="left")

        # ---- 5 网络与限速 ----
        box = card("5　网络与限速", "间隔越小越快，也越容易被平台限流；遇到 429 或 token 失效会自动停。")
        line = row(box)
        ttk.Label(line, text="请求间隔").pack(side="left")
        ttk.Spinbox(line, from_=0, to=10, increment=0.05, width=5,
                    textvariable=self.delay_min_var).pack(side="left", padx=(6, 2))
        ttk.Label(line, text="~").pack(side="left")
        ttk.Spinbox(line, from_=0, to=30, increment=0.05, width=5,
                    textvariable=self.delay_max_var).pack(side="left", padx=(2, 12))
        ttk.Label(line, text="秒　并发").pack(side="left")
        ttk.Spinbox(line, from_=1, to=8, width=4,
                    textvariable=self.concurrency_var).pack(side="left", padx=(6, 12))
        ttk.Label(line, text="重试").pack(side="left")
        ttk.Spinbox(line, from_=0, to=10, width=4,
                    textvariable=self.retries_var).pack(side="left", padx=(6, 4))
        ttk.Label(line, text="次", style="Hint.TLabel").pack(side="left")

        # ---- 6 登录与浏览器 ----
        box = card(
            "6　登录与浏览器",
            "登录态用独立的浏览器配置目录，不会动你平时的浏览器；留空 = 跟随程序目录。",
        )
        line = row(box)
        ttk.Label(line, text="配置目录").pack(side="left")
        ttk.Entry(line, textvariable=self.profile_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(line, text="浏览…", width=8, command=self.choose_profile_dir).pack(side="left")
        ttk.Label(
            box,
            text="Edge 与 Chrome 各用一份：edge-profile 与 chrome-profile 两个目录；"
            "第一次需要在弹出的窗口里登录一次，之后一键复用。",
            style="Hint.TLabel",
        ).pack(anchor="w")

        # ---- 7 试卷库 token ----
        box = card("7　试卷库 token", "「试卷库(全国)」走 App 接口，需要抓包得到的 AT / AX-UI（约 10 天过期）。")
        line = row(box)
        ttk.Label(line, text="AT").pack(side="left")
        ttk.Entry(line, textvariable=self.ax_token_var, width=54).pack(side="left", padx=(6, 10))
        ttk.Label(line, text="AX-UI").pack(side="left")
        ttk.Entry(line, textvariable=self.ax_ui_var, width=16).pack(side="left", padx=(6, 10))
        ttk.Button(line, text="从抓包提取", command=self.on_harvest_tokens).pack(side="left")
        ttk.Label(
            box,
            text="抓包：probe\\run_capture.cmd --decrypt → App 里打开试卷库点几下 → 回来 Ctrl+C → 点「从抓包提取」。",
            style="Hint.TLabel",
        ).pack(anchor="w")

        # ---- 8 数据同步 ----
        box = card(
            "8　数据同步（学情报告 / 错题本）",
            "单向同步当前账号自己的全部学情报告与错题本（不包含全国试卷，不筛选学年/学科）；"
            "按「学科 / 学年」分类，每次只同步有变化的部分。",
        )
        line = row(box)
        ttk.Label(line, text="同步目录").pack(side="left")
        ttk.Entry(line, textvariable=self.sync_dir_var).pack(
            side="left", fill="x", expand=True, padx=6
        )
        ttk.Button(
            line, text="浏览…", width=8, command=self.choose_sync_dir
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            line, text="打开", width=6, command=self.open_sync_dir
        ).pack(side="left")
        line2 = row(box)
        ttk.Label(line2, text="输出格式").pack(side="left")
        for text, var in (
            ("JSON", self.sync_json_var),
            ("Markdown", self.sync_md_var),
            ("Word", self.sync_docx_var),
            ("PDF", self.sync_pdf_var),
        ):
            ttk.Checkbutton(line2, text=text, variable=var).pack(
                side="left", padx=(10, 0)
            )
        line3 = row(box)
        self.btn_sync_settings = ttk.Button(line3, text="立即同步", command=self.on_sync)
        self.btn_sync_settings.pack(side="left")
        ttk.Label(
            line3,
            text="点「立即同步」会先保存当前设置；同步过程与结果看底部日志，可随时点「中止」。",
            style="Hint.TLabel",
        ).pack(side="left", padx=(10, 0))
        line4 = row(box)
        ttk.Checkbutton(
            line4,
            text="同步高效模式（默认开启：降低请求间隔、提高并发；遇到 429/风控仍会自动停止）",
            variable=self.sync_fast_var,
        ).pack(side="left")
        line5 = row(box)
        ttk.Label(line5, text="高效模式接口并发").pack(side="left")
        ttk.Spinbox(
            line5, from_=1, to=16, width=4,
            textvariable=self.sync_fast_concurrency_var,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(line5, text="图片线程").pack(side="left")
        ttk.Spinbox(
            line5, from_=1, to=32, width=4,
            textvariable=self.sync_fast_image_threads_var,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(line5, text="请求间隔").pack(side="left")
        ttk.Spinbox(
            line5, from_=0, to=10, increment=0.01, width=5,
            textvariable=self.sync_fast_min_var,
        ).pack(side="left", padx=(6, 2))
        ttk.Label(line5, text="~").pack(side="left")
        ttk.Spinbox(
            line5, from_=0, to=30, increment=0.01, width=5,
            textvariable=self.sync_fast_max_var,
        ).pack(side="left", padx=(2, 4))
        ttk.Label(line5, text="秒", style="Hint.TLabel").pack(side="left")


    def _build_status(self) -> None:
        frame = ttk.Frame(self, padding=(10, 4, 10, 8))
        frame.pack(fill="x")
        self.progress = ttk.Progressbar(frame, mode="determinate")
        self.progress.pack(fill="x")
        line = ttk.Frame(frame)
        line.pack(fill="x", pady=(4, 0))
        self.status_label = ttk.Label(line, text="就绪", style="Hint.TLabel")
        self.status_label.pack(side="left")
        self.btn_open = ttk.Button(line, text="打开导出目录", command=self.open_output_dir)
        self.btn_open.pack(side="right", padx=4)
        self.btn_stop = ttk.Button(line, text="中止", command=self.on_stop, state="disabled")
        self.btn_stop.pack(side="right", padx=4)

        self.log_text = tk.Text(self, height=8, wrap="none", font=("Consolas", 9))
        self.log_text.pack(fill="x", padx=10, pady=(0, 10))
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------- 消息循环
    def _drain_queue(self) -> None:
        # 确认框（wait_window）会进入 Tk 嵌套事件循环，期间定时器可能再次触发这里；
        # 加保护避免同一队列被两个循环同时消费 / 重复排定刷新。
        if getattr(self, "_draining", False):
            return
        self._draining = True
        try:
            for _ in range(200):
                try:
                    kind, payload = self._queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    if kind == "log":
                        self._append_log(str(payload))
                    elif kind == "status":
                        self.status_label.configure(text=str(payload))
                    elif kind == "account_feedback":
                        message, level = payload
                        self._set_account_feedback(str(message), str(level))
                    elif kind == "login_verified":
                        self._login_verified = str(payload) if payload else None
                        self.refresh_login_state()
                    elif kind == "progress":
                        done, total = payload
                        self.progress.configure(maximum=max(total, 1), value=done)
                    elif kind == "login":
                        token, uid, session_id = (list(payload) + ["", ""])[:3]
                        self._apply_token(token, uid, session_id)
                    elif kind == "after":
                        payload()
                    elif kind == "error":
                        self._append_log(f"✗ {payload}")
                        if (
                            hasattr(self, "sync_info_var")
                            and (
                                self.sync_info_var.get() == "同步中…"
                                or "正在" in self.sync_info_var.get()
                            )
                        ):
                            self.sync_info_var.set("同步失败，详见底部日志")
                        messagebox.showerror(APP_TITLE, str(payload))
                    elif kind == "sync_info":
                        if hasattr(self, "sync_info_var"):
                            self.sync_info_var.set(str(payload))
                    elif kind == "sync_plan":
                        self._on_sync_plan_ready(payload)
                    elif kind == "subject_progress":
                        self._update_sync_row(payload)
                except Exception as exc:  # noqa: BLE001 - 单条界面消息失败不能卡死日志刷新
                    try:
                        self._append_log(
                            f"⚠ 界面消息处理异常：{exc.__class__.__name__}: {exc}"
                        )
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            self._draining = False
            if not self._stop:
                self.after(120, self._drain_queue)

    def _append_log(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {text}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def log(self, text: str) -> None:
        self._queue.put(("log", text))

    def set_status(self, text: str) -> None:
        self._queue.put(("status", text))

    def set_progress(self, done: int, total: int) -> None:
        self._queue.put(("progress", (done, total)))

    # ------------------------------------------------------------- 任务调度
    def _busy_buttons(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for button in (
            self.btn_login,
            self.btn_export_exams,
            self.btn_export_papers,
            self.btn_export_library,
            self.btn_export_reports,
            self.btn_export_errors,
            self.btn_sync,
            self.btn_sync_settings,
            self.btn_sync_top,
            self.btn_sync_bar,
            self.btn_load_exams,
            self.btn_load_papers,
            self.btn_load_all_years,
            self.btn_scan,
            self.btn_check,
        ):
            button.configure(state=state)
        self.btn_stop.configure(state="normal" if busy else "disabled")

    def run_task(self, target: Callable[[], None], title: str) -> None:
        if self._busy:
            messagebox.showinfo(APP_TITLE, "还有任务在跑，请等它结束或点『中止』")
            return
        self._busy = True
        self._cancel.clear()
        # 上个任务可能因风控/失效熔断，开新任务前先复位（配置里的节奏保持不变）
        self._throttle().reset()
        self.client = None
        self._busy_buttons(True)
        self.set_status(title)
        self.log(f"— {title} —")

        def wrapper() -> None:
            try:
                target()
            except RiskStop as exc:
                self._cancel.set()
                self._queue.put(
                    (
                        "error",
                        f"⛔ 已自动停止：{exc}\n\n"
                        "为避免账号被限流/风控，本工具不会继续重试。\n"
                        "· token 失效 → 点『从 Edge 获取』或到「设置」重新抓包\n"
                        "· 请求过频 → 等几分钟再跑，或在「设置 → 请求限速」把间隔调大",
                    )
                )
            except AuthError as exc:
                self._queue.put(("error", f"登录态失效：{exc.message}\n请重新『从 Edge 获取』"))
            except ZhixueError as exc:
                self._queue.put(("error", f"接口错误：{exc.message}"))
            except Exception as exc:  # noqa: BLE001
                self._queue.put(("error", f"{exc.__class__.__name__}: {exc}"))
            finally:
                self._queue.put(("after", self._end_task))

        threading.Thread(target=wrapper, daemon=True).start()

    def _end_task(self) -> None:
        self._busy = False
        self._busy_buttons(False)
        self._finish_sync_rows()
        self.set_status("就绪")
        if getattr(self, "_pending_sync", None):
            self.after(50, self._start_pending_sync)

    def on_stop(self) -> None:
        self._cancel.set()
        self.log("已请求中止…")

    # ------------------------------------------------------------- 登录态
    def _throttle(self) -> Throttle:
        """全局共享的限速/熔断器。"""
        if self._throttle_obj is None:
            self._throttle_obj = Throttle.from_config(self.config_data)
        return self._throttle_obj

    def _client(self) -> ZhixueClient:
        if self.client is None:
            self.client = ZhixueClient(
                self.config_data.token,
                self.config_data.uid,
                log=self.log,
                session_id=str(self.config_data.get("tlsysSessionId") or ""),
                throttle=self._throttle(),
            )
        return self.client

    def _apply_token(self, token: str, uid: str = "", session_id: str = "") -> None:
        self.config_data.token = token
        if uid:
            self.config_data["uid"] = uid.strip()
        if session_id:
            self.config_data["tlsysSessionId"] = session_id.strip()
        self.config_data.save()
        self.client = None
        self.profile = {}          # 换账号/换会话后画像要重取
        self._login_verified = None
        self.refresh_login_state()

    def refresh_login_state(self) -> None:
        token = self.config_data.token
        verified = self._login_verified
        if not token:
            self.login_label.configure(text="登录态：未设置")
            self.uid_label.configure(text="")
            return
        expiry = jwt_expiry(token)
        if verified == "invalid":
            text = "登录态：已失效（平台校验）"
        elif expiry:
            left = expiry - time.time()
            if left <= 0:
                text = "登录态：有效（平台已确认）" if verified == "valid" else "登录态：已过期"
            else:
                hours = int(left // 3600)
                text = f"登录态：有效（剩余约 {hours} 小时，{datetime.fromtimestamp(expiry):%m-%d %H:%M} 到期）"
        elif verified == "valid":
            text = "登录态：有效（平台校验通过）"
        else:
            text = "登录态：已设置"
        self.login_label.configure(text=text)
        self.uid_label.configure(text=f"UID：{self.config_data.uid or '未知'}")

    def on_check_token(self) -> None:
        if not (self.config_data.token or "").strip():
            msg = "校验未执行：尚未设置登录态，请先点「刷新登录态」获取。"
            self.log(msg)
            self._set_account_feedback(msg, "warn")
            self.set_status("未校验：尚未设置登录态")
            return

        def work() -> None:
            client = self._client()
            self._queue.put(("account_feedback", ("正在向平台校验登录态，请稍候…", "info")))
            result = client.check_token_result()
            if result.ok:
                verified = "valid"
                msg = "校验成功：平台已确认当前登录态有效。"
                level = "ok"
            elif result.status == "expired":
                verified = "invalid"
                msg = "校验失败：登录态已失效，请点「刷新登录态」重新获取。"
                level = "error"
            else:
                verified = ""
                reason = self._short_feedback_detail(result.message)
                msg = f"校验未完成：暂时无法向平台确认（{reason}）。这不代表登录态已失效，请稍后重试。"
                level = "warn"
            self.log(msg)
            self._queue.put(("login_verified", verified))
            self._queue.put(("account_feedback", (msg, level)))

        self.run_task(work, "校验 token")

    def on_auto_login(self, browser: str = "edge", force_helper: bool = False) -> None:
        label = "Chrome" if browser == "chrome" else "Edge"
        profile_text = self.profile_var.get().strip() if hasattr(self, "profile_var") else ""
        profile = Path(profile_text) if profile_text else chrome_mod.default_profile_dir(browser)
        previous_token = (self.config_data.token or "").strip()

        def work() -> None:
            # 自动获取前先确认当前登录态是否仍有效：有效就不必启动浏览器。
            # 脚本方式是用户明确要求重新拉起浏览器登录，不做这个短路。
            if previous_token and not force_helper:
                self._queue.put(("account_feedback", ("正在检查当前登录态，确认是否需要刷新…", "info")))
                current = self._client().check_token_result()
                if current.ok:
                    msg = "无需刷新：平台已确认当前登录态仍然有效。"
                    self.log(msg)
                    self._queue.put(("login_verified", "valid"))
                    self._queue.put(("account_feedback", (msg, "ok")))
                    return
                if current.status == "error":
                    reason = self._short_feedback_detail(current.message)
                    msg = f"刷新未执行：暂时无法确认当前登录态（{reason}）。请稍后重试。"
                    self.log(msg)
                    self._queue.put(("login_verified", ""))
                    self._queue.put(("account_feedback", (msg, "warn")))
                    return
                self._queue.put(("login_verified", "invalid"))
                self._queue.put(
                    ("account_feedback", (f"当前登录态已失效，正在通过 {label} 重新获取…", "info"))
                )
            else:
                self._queue.put(
                    ("account_feedback", (f"正在通过 {label} 获取登录态，请完成浏览器里的登录（如有提示）…", "info"))
                )
            try:
                token, uid, cookies = chrome_mod.ensure_login(
                    profile,
                    log=self.log,
                    wait_seconds=600,
                    should_stop=self._cancel.is_set,
                    return_cookies=True,
                    browser=browser,
                    force_helper=force_helper,
                )
            except chrome_mod.ChromeError as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                if detail == "已取消":
                    msg = "已取消刷新：登录态没有更改。"
                    self.log(msg)
                    self._queue.put(("account_feedback", (msg, "info")))
                else:
                    short = self._short_feedback_detail(detail, 120)
                    msg = f"刷新失败：{short}。当前登录态没有更改。"
                    self.log(f"刷新登录态失败：{detail}")
                    self._queue.put(("account_feedback", (msg, "error")))
                    self._queue.put(("error", f"刷新登录态失败：{detail}"))
                return
            except Exception as exc:  # noqa: BLE001 - 保证提示停在本轮失败，而不是卡在“正在刷新”
                self._queue.put(
                    ("account_feedback", (f"刷新失败：{exc.__class__.__name__}: {self._short_feedback_detail(exc, 100)}", "error"))
                )
                raise

            # 新 token 也要经平台确认后才算刷新成功，避免把未被接受的 token 覆盖进配置。
            session_id = str(cookies.get("tlsysSessionId") or "")
            self._throttle().reset()
            verify = ZhixueClient(
                token,
                str(uid or ""),
                session_id=session_id,
                throttle=self._throttle(),
            ).check_token_result()
            if not verify.ok:
                if verify.status == "expired":
                    msg = f"刷新失败：从 {label} 获取的新登录态未被平台接受，当前登录态没有更改。请确认浏览器里登录的是正确的智学账号后重试。"
                else:
                    reason = self._short_feedback_detail(verify.message)
                    msg = f"刷新未完成：已获取新登录态，但暂时无法向平台确认（{reason}）。当前登录态没有更改，请稍后重试。"
                self.log(msg)
                self._queue.put(("account_feedback", (msg, "error" if verify.status == "expired" else "warn")))
                self._queue.put(("error", msg))
                return
            self._queue.put(
                ("login", (token, uid, session_id))
            )
            self._queue.put(("login_verified", "valid"))
            msg = f"刷新成功：已从 {label} 获取新的登录态并保存，平台校验有效。"
            self.log(msg)
            self._queue.put(("account_feedback", (msg, "ok")))

        title = f"脚本启动 {label} 获取登录态" if force_helper else f"从 {label} 获取登录态"
        self.run_task(work, title)

    def on_paste_token(self) -> None:
        dialog = tk.Toplevel(self)
        dialog.title("手动填写登录信息")
        dialog.geometry("620x300")
        dialog.transient(self)
        dialog.grab_set()

        ttk.Label(
            dialog,
            text="方式一：直接粘贴 token（浏览器 F12 → Network → 任一接口 → 请求头 XToken）",
            justify="left",
        ).pack(anchor="w", padx=12, pady=(12, 4))
        token_var = tk.StringVar(value=self.config_data.token)
        ttk.Entry(dialog, textvariable=token_var).pack(fill="x", padx=12)

        ttk.Label(
            dialog,
            text="方式二：粘贴 tlsysSessionId（Application → Cookies → www.zhixue.com），由本工具换 token",
            justify="left",
        ).pack(anchor="w", padx=12, pady=(12, 4))
        session_var = tk.StringVar(value=str(self.config_data.get("tlsysSessionId") or ""))
        ttk.Entry(dialog, textvariable=session_var).pack(fill="x", padx=12)

        uid_var = tk.StringVar(value=self.config_data.uid)
        ttk.Label(dialog, text="UID（可选，tlsysSessionId 换 token 时建议填）：").pack(
            anchor="w", padx=12, pady=(12, 4)
        )
        ttk.Entry(dialog, textvariable=uid_var).pack(fill="x", padx=12)

        result: Dict[str, str] = {}

        def confirm() -> None:
            result["token"] = token_var.get().strip()
            result["session"] = session_var.get().strip()
            result["uid"] = uid_var.get().strip()
            dialog.destroy()

        bar = ttk.Frame(dialog)
        bar.pack(fill="x", padx=12, pady=12)
        ttk.Button(bar, text="取消", command=dialog.destroy).pack(side="right")
        ttk.Button(bar, text="确定", command=confirm).pack(side="right", padx=8)
        self.wait_window(dialog)

        token = result.get("token") or ""
        session = result.get("session") or ""
        uid = result.get("uid") or ""
        if not (token or session):
            return
        if token and token != self.config_data.token:
            self.config_data["tlsysSessionId"] = session
            self._apply_token(token, uid)
            self.log("已保存 token")
            self._set_account_feedback("已保存手动填写的登录态；尚未向平台校验，可点「校验」确认。", "ok")
            return

        def work() -> None:
            from .api import fetch_xtoken

            if not session:
                self._queue.put(("error", "请填入 tlsysSessionId 或直接填 token"))
                return
            new_token = fetch_xtoken(session, uid)
            self.config_data["tlsysSessionId"] = session
            self._queue.put(("login", (new_token, uid)))
            self.log("已用 tlsysSessionId 换取 token")
            self._queue.put(
                ("account_feedback", ("已用 tlsysSessionId 换取并保存新登录态；可点「校验」再次确认。", "ok"))
            )

        self.run_task(work, "换取 token")

    # ------------------------------------------------------------- 考试列表
    def _years(self) -> List[Any]:
        from .api import AcademicYear

        label = self.year_var.get()
        try:
            years = self._client().academic_years()
        except ZhixueError as exc:
            self.log(f"学年列表获取失败：{exc.message}")
            return []
        if label == "全部学年":
            return years
        count = 1 if label.startswith("最近 1") else 2 if label.startswith("最近 2") else 3
        return years[:count]

    def on_load_exams(self) -> None:
        def work() -> None:
            self.set_progress(0, 1)
            years = self._years()
            self.exams = self._client().exams(years) if years else []
            self.log(f"共 {len(self.exams)} 场考试")
            self._queue.put(("after", self.fill_exams))

        self.run_task(work, "加载考试列表")

    def fill_exams(self) -> None:
        self.exam_tree.clear()
        for exam in self.exams:
            exam_id = str(exam.get("examId") or "")
            score = exam.get("score")
            standard = exam.get("standardTotalScore")
            score_text = f"{num(score)} / {num(standard)}" if standard else "—"
            self.exam_tree.add(
                exam_id,
                {
                    "date": ms_to_text(exam.get("examCreateDateTime")),
                    "name": exam.get("examName") or exam_id,
                    "type": exam_type_label(exam),
                    "score": score_text,
                },
                payload=exam,
            )
        self.exam_count.configure(text=f"共 {len(self.exams)} 场")
        self._sync_dependency_state()
        if hasattr(self, "btn_export_exams"):
            self.btn_export_exams.configure(state="normal" if self.exams else "disabled")
        pending, self._after_fill_exams = self._after_fill_exams, None
        if pending is not None:
            pending()

    def _export_options(self, *, sheets: bool, errorbooks: bool) -> ExportOptions:
        if hasattr(self, "math_display_var"):
            # 界面上刚改的勾选立刻生效，不必先点「保存设置」
            set_math_display(bool(self.math_display_var.get()))
        formats: List[str] = []
        if self.json_var.get():
            formats.append("json")
        if self.md_var.get():
            formats.append("md")
        if self.docx_var.get():
            formats.append("docx")
        if self.pdf_var.get():
            formats.append("pdf")
        if not formats:
            formats = ["json", "md"]
        return ExportOptions(
            formats=tuple(formats),
            images=bool(self.images_var.get()),
            sheets=sheets,
            errorbooks=errorbooks,
            threads=int(self.threads_var.get() or 6),
            tree=bool(self.tree_var.get()),
            duplicate=str(getattr(self, "duplicate_var", None).get() if hasattr(self, "duplicate_var") else self.config_data.get("duplicate_policy") or "overwrite"),
            grade=str((self.profile or {}).get("gradeName") or ""),
            region=str((self.profile or {}).get("schoolCity") or (self.profile or {}).get("areaName") or ""),
        )

    def _clear_exam_selection(self) -> None:
        self.exam_tree.set_all(False, False)
        self.refresh_exam_counts()

    def _clear_paper_selection(self) -> None:
        self.paper_tree.set_all(False, False)
        self.refresh_counts()

    def _clear_error_selection(self) -> None:
        self.error_tree.set_all(False, False)
        self.refresh_counts()

    def _clear_report_selection(self) -> None:
        self.report_tree.set_all(False, False)
        self.refresh_report_counts()

    def _clear_library_selection(self) -> None:
        self.lib_tree.set_all(False, False)
        self.refresh_library_count()

    def on_export_exams(self) -> None:
        iids = self.exam_tree.checked()
        if not iids:
            messagebox.showinfo(APP_TITLE, "先勾选要导出的考试")
            return
        exams = [self.exam_tree.payload(iid) for iid in iids]
        base = Path(self.config_data.output_dir)
        if base is None:
            return
        root = base / "考试"
        options = self._export_options(
            sheets=self.sheets_var.get(), errorbooks=self.errorbooks_var.get()
        )

        def work() -> None:
            total = len(exams)
            successes = 0
            skipped = 0
            for index, exam in enumerate(exams, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                self.set_progress(index - 1, total)
                self.set_status(f"导出考试 {index}/{total}")
                try:
                    result = export_exam(self._client(), exam, root, options, log=self.log)
                    if getattr(result, "skipped", False):
                        skipped += 1
                    else:
                        successes += 1
                        self.log(f"  ✓ {result.summary}")
                except ZhixueError as exc:
                    self.log(f"  ✗ {exam.get('examName')}：{exc.message}")
            self.set_progress(total, total)
            self.log(f"考试导出结束：成功 {successes}，跳过 {skipped}，共 {total}；目录 {root}")
            if successes:
                self.after(0, self._clear_exam_selection)

        self.run_task(work, "导出考试")

    # ------------------------------------------------------------- 试卷库
    def _load_cache(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            if time.time() - float(data.get("savedAt") or 0) < CACHE_TTL:
                return data.get("exams") or {}
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return {}

    def _save_cache(self, data: Dict[str, Any]) -> None:
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(
                json.dumps({"savedAt": time.time(), "exams": data}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    def on_load_all_years(self) -> None:
        """把学年范围切到「全部学年」再依次加载考试与试卷。"""
        self.year_var.set("全部学年")
        self._after_fill_exams = self.on_load_papers
        self.on_load_exams()

    def on_load_papers(self) -> None:
        if not self.exams:
            messagebox.showinfo(APP_TITLE, "先到『考试列表』加载考试")
            return

        def work() -> None:
            if not self.profile:
                try:
                    self.profile = self._client().account_profile()
                    self.log(
                        "账号画像：%s · %s · %s"
                        % (
                            self.profile.get("schoolName") or "?",
                            self.profile.get("gradeName") or "?",
                            region_label(str(self.profile.get("schoolCode") or "")),
                        )
                    )
                except ZhixueError as exc:
                    self.log(f"账号画像获取失败：{exc.message}（年级/学校筛选将显示未知）")
            cache = self._load_cache()
            total = len(self.exams)
            rows: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
            for index, exam in enumerate(self.exams, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                exam_id = str(exam.get("examId") or "")
                self.set_progress(index - 1, total)
                self.set_status(f"读取试卷 {index}/{total}")
                cached = cache.get(exam_id)
                if cached and cached.get("papers"):
                    papers = cached["papers"]
                else:
                    try:
                        papers = self._client().papers(exam_id)
                    except ZhixueError as exc:
                        self.log(f"  {exam.get('examName')}：{exc.message}")
                        continue
                    cache[exam_id] = {"papers": papers}
                for paper in papers:
                    rows.append((exam, paper))
            self.paper_rows = rows
            self._save_cache(cache)
            self.log(f"共 {len(rows)} 份试卷")
            self._queue.put(("after", self.fill_papers))
            self.set_progress(total, total)

        self.run_task(work, "加载试卷列表")

    def fill_papers(self) -> None:
        self.paper_tree.clear()
        for index, (exam, paper) in enumerate(self.paper_rows):
            iid = f"p{index}"
            self.paper_tree.add(
                iid,
                {
                    "date": ms_to_text(exam.get("examCreateDateTime")),
                    "subject": subject_of(paper),
                    "grade": self.paper_grade_value(exam),
                    "paper": paper.get("paperName") or paper.get("title") or "",
                    "score": f"{num(paper.get('userScore'))} / {num(paper.get('standardScore'))}",
                    "exam": exam.get("examName") or "",
                    "op": "导出",
                },
                payload=(exam, paper),
            )
        self.refresh_paper_options()
        self.apply_paper_filter()
        self.fill_error_tree()

    def paper_grade_value(self, exam: Dict[str, Any]) -> str:
        """年级：优先账号画像，其次从考试名兜底（「高三年级」这类）。"""
        profile_grade = str(self.profile.get("gradeName") or "").strip()
        if profile_grade:
            return profile_grade
        return grade_from_exam_name(str(exam.get("examName") or ""))

    def paper_region_value(self, exam: Dict[str, Any]) -> str:
        return region_label(str(self.profile.get("schoolCode") or ""))

    def paper_school_value(self, exam: Dict[str, Any]) -> str:
        return str(self.profile.get("schoolName") or "未知学校")

    def apply_paper_filter(self) -> None:
        keyword = (self.paper_filter.get() or "").strip()
        subject = self.paper_subject.get() or ALL_SUBJECTS
        year = self.paper_year.get() or ALL_VALUE
        grade = self.paper_grade.get() or ALL_VALUE
        region = self.paper_region.get() or ALL_VALUE
        school = self.paper_school.get() or ALL_VALUE
        kind = self.paper_type.get() or ALL_VALUE
        visible = 0
        for iid in self.paper_tree.all_iids():
            payload = self.paper_tree.payload(iid)
            if payload is None:
                continue
            exam, paper = payload
            name = subject_of(paper)
            text = f"{exam.get('examName')} {paper.get('paperName')} {name}"
            keep = True
            if subject != ALL_SUBJECTS and name != subject:
                keep = False
            elif year != ALL_VALUE and exam_year_label(exam) != year:
                keep = False
            elif grade != ALL_VALUE and self.paper_grade_value(exam) != grade:
                keep = False
            elif region != ALL_VALUE and self.paper_region_value(exam) != region:
                keep = False
            elif school != ALL_VALUE and self.paper_school_value(exam) != school:
                keep = False
            elif kind != ALL_VALUE and exam_type_label(exam) != kind:
                keep = False
            elif keyword and keyword not in text:
                keep = False
            if keep:
                self.paper_tree.tree.reattach(iid, "", "end")
                visible += 1
            else:
                self.paper_tree.tree.detach(iid)
        self.paper_count.configure(
            text=f"显示 {visible} / {len(self.paper_rows)} 份 · 已选 {self.paper_tree.checked_count()}"
        )
        self._sync_dependency_state()

    def _sync_dependency_state(self) -> None:
        """按「有没有数据」统一切换导出按钮，避免用户点了空导出。"""
        for name, data in (
            ("btn_export_exams", getattr(self, "exams", None)),
            ("btn_export_papers", getattr(self, "paper_rows", None)),
            ("btn_export_errors", getattr(self, "paper_rows", None)),
            ("btn_export_reports", getattr(self, "report_rows", None)),
            ("btn_export_library", getattr(self, "lib_rows", None)),
        ):
            widget = getattr(self, name, None)
            if widget is None:
                continue
            try:
                widget.configure(state="normal" if data else "disabled")
            except Exception:  # noqa: BLE001
                pass

    # -- 选区：全选/全部取消、反选、数量同步 -----------------------------
    def _register_select(self, btn, tree, visible_only: bool = True) -> None:
        self._select_pairs.append((btn, tree, visible_only))
        btn.configure(command=lambda: self._toggle_select_all(btn, tree, visible_only))

    def _toggle_select_all(self, btn, tree, visible_only: bool) -> None:
        targets = tree.visible_iids() if visible_only else tree.all_iids()
        if not targets:
            return
        all_on = all(tree.is_checked(i) for i in targets)
        tree.set_all(not all_on, visible_only)
        self._sync_select_buttons()

    def _sync_select_buttons(self) -> None:
        for btn, tree, visible_only in getattr(self, "_select_pairs", []):
            targets = tree.visible_iids() if visible_only else tree.all_iids()
            all_on = bool(targets) and all(tree.is_checked(i) for i in targets)
            text = "全部取消" if all_on else ("全选(当前筛选)" if visible_only else "全选")
            try:
                btn.configure(text=text)
            except Exception:  # noqa: BLE001
                pass

    def refresh_exam_counts(self) -> None:
        self.exam_count.configure(
            text=f"共 {len(self.exams)} 场 · 已选 {self.exam_tree.checked_count()}"
        )
        self._sync_select_buttons()

    def refresh_counts(self) -> None:
        self._sync_dependency_state()
        shown_paper = len(self.paper_tree.visible_iids())
        self.paper_count.configure(
            text=f"显示 {shown_paper} / {len(self.paper_rows)} 份 · 已选 {self.paper_tree.checked_count()}"
        )
        self._sync_select_buttons()
        shown_error = len(self.error_tree.visible_iids())
        self.error_count.configure(
            text=f"显示 {shown_error} / {len(self.paper_rows)} 份 · 已选 {self.error_tree.checked_count()}"
        )
        self._sync_select_buttons()

    def subject_values(self) -> List[str]:
        """已加载试卷里出现过的科目 + 「全部科目」，按 SUBJECT_ORDER 排序。"""
        found = {subject_of(paper) for _exam, paper in self.paper_rows}
        names = [name for name in found if name]
        names.sort(key=lambda n: (SUBJECT_ORDER.index(n) if n in SUBJECT_ORDER else 99, n))
        return [ALL_SUBJECTS] + names

    def _values_or_all(self, values: List[str], all_label: str) -> List[str]:
        unique = sorted({value for value in values if value})
        return [all_label] + unique

    def refresh_paper_options(self) -> None:
        subjects = self.subject_values()
        self.paper_subject_box.configure(values=subjects)
        if self.paper_subject.get() not in subjects:
            self.paper_subject.set(ALL_SUBJECTS)
        self.error_subject_box.configure(values=subjects)
        if self.error_subject.get() not in subjects:
            self.error_subject.set(ALL_SUBJECTS)

        specs = [
            (self.paper_year_box, self.paper_year, [exam_year_label(e) for e, _p in self.paper_rows]),
            (self.paper_grade_box, self.paper_grade, [self.paper_grade_value(e) for e, _p in self.paper_rows]),
            (self.paper_region_box, self.paper_region, [self.paper_region_value(e) for e, _p in self.paper_rows]),
            (self.paper_school_box, self.paper_school, [self.paper_school_value(e) for e, _p in self.paper_rows]),
            (self.paper_type_box, self.paper_type, [exam_type_label(e) for e, _p in self.paper_rows]),
        ]
        for box, variable, values in specs:
            options = self._values_or_all(values, ALL_VALUE)
            box.configure(values=options)
            if variable.get() not in options:
                variable.set(ALL_VALUE)

    def refresh_subject_options(self) -> None:  # 兼容旧调用
        self.refresh_paper_options()

    def paper_facets(self) -> Dict[str, List[str]]:
        """当前数据里可用的筛选值（用于自检/日志）。"""
        return {
            "年份": self._values_or_all([exam_year_label(e) for e, _p in self.paper_rows], ALL_VALUE),
            "年级": self._values_or_all([self.paper_grade_value(e) for e, _p in self.paper_rows], ALL_VALUE),
            "地区": self._values_or_all([self.paper_region_value(e) for e, _p in self.paper_rows], ALL_VALUE),
            "学校": self._values_or_all([self.paper_school_value(e) for e, _p in self.paper_rows], ALL_VALUE),
            "类型": self._values_or_all([exam_type_label(e) for e, _p in self.paper_rows], ALL_VALUE),
        }

    def on_export_papers(self) -> None:
        iids = self.paper_tree.checked()
        if not iids:
            messagebox.showinfo(APP_TITLE, "先勾选要导出的试卷")
            return
        items = [self.paper_tree.payload(iid) for iid in iids]
        base = Path(self.config_data.output_dir)
        if base is None:
            return
        root = base / "试卷库"
        options = self._export_options(sheets=True, errorbooks=False)
        self._export_items(items, root, options, "导出试卷")

    def _on_paper_cell(self, iid: str, column: str) -> bool:
        if self.paper_tree.column_id("op") != column:
            return False
        payload = self.paper_tree.payload(iid)
        if payload is None:
            return False
        root = self.config_data.output_dir / "试卷库"
        options = self._export_options(sheets=True, errorbooks=False)
        self._export_items([payload], root, options, "导出单份")
        return True

    def _on_error_cell(self, iid: str, column: str) -> bool:
        if self.error_tree.column_id("op") != column:
            return False
        payload = self.error_tree.payload(iid)
        if payload is None:
            return False
        root = self.config_data.output_dir / "错题本"
        options = self._export_options(sheets=False, errorbooks=True)
        self._export_items([payload], root, options, "导出单份错题本")
        return True

    def _export_items(self, items, root: Path, options: ExportOptions, title: str) -> None:
        single = len(items) == 1

        def work() -> None:
            total = len(items)
            ok = 0
            skipped = 0
            for index, (exam, paper) in enumerate(items, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                self.set_progress(index - 1, total)
                self.set_status(f"{title} {index}/{total}")
                label = f"{subject_of(paper)} {paper.get('paperName')}"
                try:
                    result = export_single_paper(
                        self._client(), exam, paper, root, options, log=self.log
                    )
                    if getattr(result, "skipped", False):
                        skipped += 1
                        continue
                    ok += 1
                    self.log(f"  ✓ {label}：{result.summary}")
                except ZhixueError as exc:
                    self.log(f"  ✗ {label}：{exc.message}")
            self.set_progress(total, total)
            if "错题本" in title:
                done = f"{title}结束：成功 {ok}，跳过 {skipped}，共 {total}；目录 {root}"
            else:
                done = f"{title}结束：成功 {ok}，跳过 {skipped}，共 {total}；目录 {root}"
            self.log(done)
            if ok and not single:
                if "错题本" in title:
                    self.after(0, self._clear_error_selection)
                else:
                    self.after(0, self._clear_paper_selection)

        self.run_task(work, title)

    # ------------------------------------------------------------- 错题本
    def fill_error_tree(self) -> None:
        self.error_tree.clear()
        for index, (exam, paper) in enumerate(self.paper_rows):
            iid = f"e{index}"
            key = str(paper.get("paperId") or "")
            known = self.error_state.get(key)
            topics = "?" if known is None else ("无" if known == 0 else str(known))
            self.error_tree.add(
                iid,
                {
                    "date": ms_to_text(exam.get("examCreateDateTime")),
                    "subject": subject_of(paper),
                    "paper": paper.get("paperName") or paper.get("title") or "",
                    "topics": topics,
                    "exam": exam.get("examName") or "",
                    "op": "导出",
                },
                payload=(exam, paper),
            )
        self.apply_error_filter()

    def apply_error_filter(self) -> None:
        subject = self.error_subject.get() or ALL_SUBJECTS
        visible = 0
        for iid in self.error_tree.all_iids():
            payload = self.error_tree.payload(iid)
            if payload is None:
                continue
            name = subject_of(payload[1])
            if subject != ALL_SUBJECTS and name != subject:
                self.error_tree.tree.detach(iid)
            else:
                self.error_tree.tree.reattach(iid, "", "end")
                visible += 1
        self.error_count.configure(
            text=f"显示 {visible} / {len(self.paper_rows)} 份 · 已选 {self.error_tree.checked_count()}"
        )
        self._sync_dependency_state()

    def on_scan_errorbooks(self) -> None:
        if not self.paper_rows:
            messagebox.showinfo(APP_TITLE, "先到『试卷库』加载试卷")
            return
        rows = list(self.paper_rows)

        def work() -> None:
            total = len(rows)
            have = 0
            for index, (exam, paper) in enumerate(rows, 1):
                if self._cancel.is_set():
                    self.log("已中止")
                    break
                self.set_progress(index - 1, total)
                self.set_status(f"扫描错题本 {index}/{total}")
                key = str(paper.get("paperId") or "")
                if key in self.error_state:
                    continue
                try:
                    topics = self._client().error_book(str(exam.get("examId")), key)
                    count = len(topics)
                except ZhixueError:
                    count = 0
                self.error_state[key] = count
                if count:
                    have += 1
                    self._queue.put(("after", lambda k=key, c=count: self._mark_topics(k, c)))
            self.log(f"扫描完成：{have} 份试卷有错题")
            self.set_progress(total, total)

        self.run_task(work, "扫描错题本")

    def _mark_topics(self, paper_id: str, count: int) -> None:
        for iid in self.error_tree.all_iids():
            payload = self.error_tree.payload(iid)
            if payload and str(payload[1].get("paperId")) == paper_id:
                self.error_tree.update_row(iid, topics=str(count))

    def select_with_topics(self) -> None:
        for iid in self.error_tree.visible_iids():
            payload = self.error_tree.payload(iid)
            if not payload:
                continue
            count = self.error_state.get(str(payload[1].get("paperId")))
            if count:
                self.error_tree.set_checked(iid, True)

    def on_export_errorbooks(self) -> None:
        iids = self.error_tree.checked()
        if not iids:
            messagebox.showinfo(APP_TITLE, "先勾选要导出错题本的试卷")
            return
        items = [self.error_tree.payload(iid) for iid in iids]
        base = Path(self.config_data.output_dir)
        if base is None:
            return
        root = base / "错题本"
        options = self._export_options(sheets=False, errorbooks=True)
        self._export_items(items, root, options, "导出错题本")

    # ------------------------------------------------------------- 设置
    def check_export_tools(self) -> None:
        """启动自检：Word / PDF 依赖是否齐，缺就给安装命令。"""
        try:
            tips = fmt.missing_tools()
        except Exception as exc:  # noqa: BLE001
            self.log(f"导出依赖自检失败：{exc}")
            return
        if not tips:
            tools = fmt.check_tools()
            engine = "Chrome" if tools.get("pdf_engine") == "chrome" else "WeasyPrint"
            self.log(f"导出环境就绪：Word 用 pandoc，PDF 用 pandoc + {engine}")
            return
        self.log("导出依赖不完整（JSON / Markdown 仍可用）：")
        for tip in tips:
            self.log(f"  · {tip}")

    def choose_output_dir(self) -> None:
        """选择导出目录：选完立即写进配置并保存，不需要再点「保存设置」。"""
        path = filedialog.askdirectory(initialdir=self.dir_var.get() or str(Path.home()))
        if not path:
            return
        target = Path(path)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.log(f"⚠ 目录不可用（{exc}）：{target}")
            return
        self.dir_var.set(str(target))
        self.config_data["output_dir"] = str(target)
        self._last_export_root = target
        try:
            self.config_data.save()
            self.log(f"导出目录已改为：{target}（已保存，立即生效）")
        except Exception as exc:  # noqa: BLE001 - 存不下也算生效
            self.log(f"⚠ 目录已切换但保存失败（{exc}）：{target}")

    def choose_profile_dir(self) -> None:
        path = filedialog.askdirectory(initialdir=self.profile_var.get())
        if path:
            self.profile_var.set(path)

    def choose_sync_dir(self) -> None:
        """选择同步目录：选完立即写进配置并保存，不需要再点「保存设置」。"""
        path = filedialog.askdirectory(
            initialdir=self.sync_dir_var.get() or str(self.config_data.sync_dir)
        )
        if not path:
            return
        target = Path(path)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.log(f"⚠ 目录不可用（{exc}）：{target}")
            return
        self.sync_dir_var.set(str(target))
        self.config_data["sync_dir"] = str(target)
        try:
            self.config_data.save()
            self.log(f"同步目录已改为：{target}（已保存，立即生效）")
        except Exception as exc:  # noqa: BLE001 - 存不下也算生效
            self.log(f"⚠ 同步目录已切换但保存失败（{exc}）：{target}")

    def open_sync_dir(self) -> None:
        raw = self.sync_dir_var.get().strip() if hasattr(self, "sync_dir_var") else ""
        path = Path(raw).expanduser() if raw else self.config_data.sync_dir
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # noqa: S606 - Windows 打开资源管理器
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"打不开目录：{exc}")

    def on_sync(self) -> None:
        """先实际拉取列表生成学科范围，弹出多选确认框后再开始同步。"""
        if self._busy:
            messagebox.showinfo(APP_TITLE, "还有任务在跑，请等它结束或点『中止』")
            return
        self.save_settings()
        from zx.sync import normalize_formats

        formats = normalize_formats(self.config_data.sync_formats)
        root = self.config_data.sync_dir
        refresh_list = bool(self.sync_refresh_var.get())
        self._clear_sync_rows("正在实际拉取列表，生成学科与学年范围，请稍候…")
        self.sync_info_var.set("正在拉取列表，生成同步范围（完成后请勾选学科）…")
        self.set_progress(0, 1)

        def work() -> None:
            from zx.sync import SyncCancelled, build_sync_plan

            self.set_status("扫描同步范围…")
            if refresh_list:
                self.log("已选择刷新列表：忽略缓存重新拉取范围")
            client, reporter = self._make_sync_clients()
            try:
                plan = build_sync_plan(
                    client,
                    reporter,
                    root,
                    formats,
                    log=self.log,
                    status=self.set_status,
                    should_stop=self._cancel.is_set,
                    use_cache=True,
                    refresh=refresh_list,
                )
            except SyncCancelled:
                self.log("已取消同步范围扫描")
                self._queue.put(("sync_info", "已取消同步范围扫描"))
                return
            self._queue.put(("sync_plan", plan))

        self.run_task(work, "扫描同步范围")

    def _make_sync_clients(self):
        from zx.report import ReportClient

        fast_mode = sync_fast_enabled(self.config_data)
        throttle = make_sync_throttle(self.config_data, fast=fast_mode)
        client = ZhixueClient(
            self.config_data.token,
            self.config_data.uid,
            log=self.log,
            session_id=str(self.config_data.get("tlsysSessionId") or ""),
            throttle=throttle,
        )
        reporter = ReportClient(
            self.config_data.token,
            throttle=throttle,
            student_id=str(self.config_data.get("student_id") or ""),
            school_id=str(self.config_data.get("school_id") or ""),
            clazz_id=str(self.config_data.get("clazz_id") or ""),
            app_token=str(self.config_data.get("app_token") or ""),
        )
        return client, reporter

    def _clear_sync_rows(self, text: str) -> None:
        frame = getattr(self, "sync_rows_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        self._sync_rows = {}
        self._subject_cancel = {}
        ttk.Label(
            frame,
            text=text,
            style="Hint.TLabel",
            wraplength=int(960 * self.scale),
            justify="left",
        ).pack(anchor="w")

    def _on_sync_plan_ready(self, plan) -> None:
        """后台扫描完成：在主线程显示完整范围并让用户勾选学科。"""
        from zx.sync import plan_text

        self._sync_plan = plan
        text = plan_text(plan)
        self.log(text)
        self.sync_info_var.set("请确认同步范围（在弹窗中勾选学科）…")
        selected = self._ask_subject_selection(plan)
        if selected is None:
            self.sync_info_var.set("已取消同步")
            self.log("已取消同步")
            return
        if not selected:
            message = "没有勾选任何可同步的学科（已完成的学科会自动跳过）。"
            self.sync_info_var.set("未开始同步：没有勾选可同步学科")
            self.log(message)
            messagebox.showinfo(APP_TITLE, message, parent=self)
            return
        self._pending_sync = (plan, selected)
        selected_set = set(selected)
        skipped_done = [sp.name for sp in plan.subjects if sp.status == "completed"]
        not_selected = [
            sp.name
            for sp in plan.subjects
            if sp.status != "completed" and sp.name not in selected_set
        ]
        summary = f"本次已选学科：{'、'.join(selected) if selected else '无'}"
        if not_selected:
            summary += f"；未选学科（不会同步）：{'、'.join(not_selected)}"
        if skipped_done:
            summary += f"；已完成自动跳过：{'、'.join(skipped_done)}"
        self.log(summary)
        if not self._busy:
            self.after(10, self._start_pending_sync)

    def _ask_subject_selection(self, plan) -> Optional[List[str]]:
        """多选学科确认框；取消/关闭返回 None，未勾选返回 []。"""
        if not getattr(self, "sync_rows_frame", None):
            return []
        if not plan.subjects:
            messagebox.showinfo(APP_TITLE, "没有找到可同步的学情报告或错题本。", parent=self)
            return None
        win = tk.Toplevel(self)
        win.title("确认同步范围")
        win.transient(self)
        win.resizable(True, True)
        win.geometry(f"{int(680 * self.scale)}x{int(560 * self.scale)}")
        header = ttk.Frame(win, padding=10)
        header.pack(fill="x")
        years = sorted(plan.years, key=lambda year: year.code)
        year_text = "、".join(year.code for year in years) if years else "—"
        ttk.Label(
            header,
            text=(
                f"同步目录：{plan.root}\n"
                f"输出格式：{' / '.join(plan.formats)}\n"
                f"学年范围（最近 {len(years)} 个学年）：{year_text}"
            ),
            justify="left",
        ).pack(anchor="w")
        ttk.Label(
            header,
            text="请勾选本次要同步的学科（可多选；已完成学科自动跳过，不可勾选）：",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(8, 0))

        mid = ttk.Frame(win, padding=(10, 0, 10, 0))
        mid.pack(fill="both", expand=True)
        canvas = tk.Canvas(mid, highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(mid, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))

        from zx.sync import subject_picker_rows

        picker = {name: (enabled, default) for name, enabled, default in subject_picker_rows(plan)}
        vars_by_subject: Dict[str, tk.BooleanVar] = {}
        for sp in plan.subjects:
            row = ttk.Frame(inner, padding=(2, 4))
            row.pack(fill="x")
            enabled, default = picker.get(sp.name, (sp.status != "completed", False))
            var = tk.BooleanVar(value=default)
            vars_by_subject[sp.name] = var
            state = "normal" if enabled else "disabled"
            ttk.Checkbutton(
                row,
                text=sp.name,
                variable=var,
                state=state,
                width=12,
            ).pack(side="left")
            status_text = "已完成，自动跳过" if not enabled else sp.status_label
            if enabled and sp.note:
                status_text = f"{status_text}（{sp.note}）"
            ttk.Label(
                row,
                text=(
                    f"学情报告 {sp.report_count} 份，错题本 {sp.errorbook_count} 份 · "
                    f"{status_text}"
                ),
                style="Hint.TLabel",
            ).pack(side="left", padx=(8, 0))

        bottom = ttk.Frame(win, padding=10)
        bottom.pack(fill="x")

        def set_all(value: bool) -> None:
            for sp in plan.subjects:
                if sp.status != "completed":
                    vars_by_subject[sp.name].set(value)

        ttk.Button(bottom, text="全选可同步学科", command=lambda: set_all(True)).pack(
            side="left"
        )
        ttk.Button(bottom, text="全不选", command=lambda: set_all(False)).pack(
            side="left", padx=(6, 0)
        )
        result: Dict[str, Optional[List[str]]] = {"value": None}

        def on_ok() -> None:
            result["value"] = [
                sp.name
                for sp in plan.subjects
                if sp.status != "completed" and vars_by_subject[sp.name].get()
            ]
            win.destroy()

        def on_cancel() -> None:
            result["value"] = None
            win.destroy()

        ttk.Button(bottom, text="开始同步", command=on_ok).pack(side="right")
        ttk.Button(bottom, text="取消", command=on_cancel).pack(side="right", padx=(0, 8))
        win.protocol("WM_DELETE_WINDOW", on_cancel)
        win.grab_set()
        win.wait_window()
        return result["value"]

    def _reset_sync_rows(self, plan, selected: List[str]) -> None:
        frame = getattr(self, "sync_rows_frame", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        self._sync_rows = {}
        self._subject_cancel = {name: threading.Event() for name in selected}
        for sp in plan.subjects:
            if sp.name not in self._subject_cancel:
                continue
            total = len(sp.tasks)
            row = ttk.Frame(frame, padding=(2, 3))
            row.pack(fill="x")
            line = ttk.Frame(row)
            line.pack(fill="x")
            ttk.Label(line, text=sp.name, width=10).pack(side="left")
            bar = ttk.Progressbar(
                line,
                orient="horizontal",
                length=int(190 * self.scale),
                mode="determinate",
                maximum=max(total, 1),
                value=0,
            )
            bar.pack(side="left", padx=(4, 8))
            pct = ttk.Label(line, text="0%", width=6)
            pct.pack(side="left")
            count = ttk.Label(line, text=f"0/{total}", width=8)
            count.pack(side="left")
            eta = ttk.Label(line, text="预计剩余：计算中…", width=19)
            eta.pack(side="left")
            status = ttk.Label(line, text="等待中", width=10)
            status.pack(side="left")
            button = ttk.Button(
                line,
                text="中止本学科",
                width=11,
                command=lambda name=sp.name: self.on_cancel_subject(name),
            )
            button.pack(side="left", padx=(4, 0))
            summary = ttk.Label(
                row,
                text=f"{sp.name}：等待开始（0/{total}）",
                style="Hint.TLabel",
                wraplength=int(940 * self.scale),
                justify="left",
            )
            summary.pack(anchor="w")
            self._sync_rows[sp.name] = {
                "bar": bar,
                "pct": pct,
                "count": count,
                "eta": eta,
                "status": status,
                "button": button,
                "summary": summary,
                "total": total,
            }

    def _update_sync_row(self, event: Dict[str, Any]) -> None:
        from zx.sync import STATUS_LABELS

        name = str(event.get("subject") or "")
        row = self._sync_rows.get(name)
        if row is None:
            return
        total = int(event.get("total") or row["total"] or 0)
        done = int(event.get("done") or 0)
        status = str(event.get("status") or "running")
        percent = float(event.get("percent") or 0.0)
        row["bar"].configure(maximum=max(total, 1), value=done)
        row["count"].configure(text=f"{done}/{total}")
        row["pct"].configure(text=f"{percent:.0f}%")
        row["status"].configure(text=STATUS_LABELS.get(status, status))
        if status == "running":
            row["eta"].configure(
                text=f"预计剩余：{event.get('eta_text') or '计算中…'}"
            )
        else:
            row["eta"].configure(text="已结束")
        row["summary"].configure(text=str(event.get("summary") or ""))
        if status in ("completed", "aborted", "partial", "skipped"):
            row["button"].configure(state="disabled")
            if status == "completed":
                row["bar"].configure(value=total)
        if status == "running":
            self.sync_info_var.set(f"同步中：{name} {done}/{total}（{percent:.0f}%）")

    def _finish_sync_rows(self) -> None:
        for row in getattr(self, "_sync_rows", {}).values():
            try:
                row["button"].configure(state="disabled")
            except tk.TclError:
                pass

    def on_cancel_subject(self, name: str) -> None:
        """只中止指定学科，不影响其他待同步学科。"""
        if not self._busy:
            return
        event = self._subject_cancel.get(name)
        if event is None or event.is_set():
            return
        event.set()
        row = self._sync_rows.get(name)
        if row is not None:
            row["status"].configure(text="正在中止…")
            row["button"].configure(state="disabled")
        self.log(f"已请求中止学科：{name}（其他学科继续）")
        self.sync_info_var.set(f"正在中止学科：{name}…")

    def _start_pending_sync(self) -> None:
        pending = getattr(self, "_pending_sync", None)
        if not pending or self._busy:
            return
        self._pending_sync = None
        self._start_sync_with_plan(*pending)

    def _start_sync_with_plan(self, plan, selected: List[str]) -> None:
        if self._busy:
            return
        self._reset_sync_rows(plan, selected)
        total_tasks = sum(
            len(sp.tasks) for sp in plan.subjects if sp.name in set(selected)
        )
        self.set_progress(0, total_tasks)
        self.sync_info_var.set("同步中…（过程见底部日志，可按学科单独中止）")

        def work() -> None:
            from zx.sync import sync_image_settings, sync_user_data

            client, reporter = self._make_sync_clients()
            fast_mode = sync_fast_enabled(self.config_data)
            threads, image_throttle = sync_image_settings(
                self.config_data, fast_mode=fast_mode
            )
            self.set_status("同步用户数据…")
            self.log(
                f"同步到：{plan.root}（格式：{' / '.join(plan.formats)}；不包含全国试卷）"
            )
            if fast_mode:
                self.log(
                    f"同步高效模式：接口并发 {client.throttle.concurrency}，"
                    f"请求间隔 {client.throttle.min_delay:g}~{client.throttle.max_delay:g} 秒，"
                    f"图片线程 {threads}（遇到 429/风控/登录失效会自动停止）"
                )
            else:
                self.log("同步高效模式已关闭：按普通限速执行")
            stats = sync_user_data(
                client,
                reporter,
                plan.root,
                formats=plan.formats,
                log=self.log,
                should_stop=self._cancel.is_set,
                threads=threads,
                progress=self.set_progress,
                status=self.set_status,
                plan=plan,
                selected_subjects=selected,
                subject_progress=lambda event: self._queue.put(
                    ("subject_progress", event)
                ),
                should_stop_subject=lambda name: bool(
                    self._subject_cancel.get(name)
                    and self._subject_cancel[name].is_set()
                ),
                image_throttle=image_throttle,
            )
            self._last_sync_root = str(plan.root)
            aborted = [
                name
                for name, rec in stats.subjects.items()
                if str(rec.get("status") or "") == "aborted"
            ]
            if stats.errors:
                self.log(f"同步结束，有 {len(stats.errors)} 条失败/警告，详见上方日志")
            elif aborted:
                self.log(
                    f"同步结束：已中止学科 {'、'.join(aborted)}；"
                    "其余已选学科处理完成（各学科汇总见上方日志）"
                )
            else:
                self.log("同步结束，所有已选学科处理完成")
            first_line = stats.summary().splitlines()[0]
            self._queue.put(("sync_info", first_line))
            if stats.stopped:
                self.set_status("同步已中止")
            elif aborted:
                self.set_status("同步完成（个别学科已中止）")
            else:
                self.set_status("同步完成")

        self.run_task(work, "同步用户数据")

    def _newest_capture_dir(self) -> Optional[Path]:
        root = Path(__file__).resolve().parent.parent / "probe" / "cap"
        if not root.exists():
            return None
        dirs = [d for d in root.iterdir() if d.is_dir()]
        return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None

    def on_harvest_tokens(self) -> None:
        """从最新抓包目录里提取 AT / AX-UI 并填进设置。"""
        from zx.secretpaper import harvest_tokens

        cap = self._newest_capture_dir()
        if cap is None:
            messagebox.showinfo(APP_TITLE, "没找到抓包目录 probe\\cap\\<时间戳>，先用 run_capture.cmd 抓一次")
            return
        if not messagebox.askokcancel(
            APP_TITLE, f"从最新抓包提取 token？\n\n{cap}\n\n（提取后记得点『保存设置』）"
        ):
            return
        try:
            token, ui = harvest_tokens(cap)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"提取失败：{exc}")
            return
        self.ax_token_var.set(token)
        self.ax_ui_var.set(ui)
        self.config_data["axToken"] = token
        self.config_data["axId"] = ui
        self.config_data.save()
        self.log(f"已提取试卷库 token（{token[:12]}…），AX-UI={ui}，已保存")

    def _config_to_vars(self) -> None:
        """把 config 里的值回填到设置页控件。"""
        cfg = self.config_data
        self.dir_var.set(str(cfg.output_dir))
        self.json_var.set("json" in cfg.formats)
        self.md_var.set("md" in cfg.formats)
        self.docx_var.set("docx" in cfg.formats)
        self.pdf_var.set("pdf" in cfg.formats)
        self.tree_var.set(bool(cfg.get("tree_dirs", True)))
        self.math_display_var.set(bool(cfg.get("math_display", True)))
        self.images_var.set(bool(cfg.get("download_images")))
        self.threads_var.set(int(cfg.get("image_threads") or 6))
        if hasattr(self, "duplicate_var"):
            self.duplicate_var.set(str(cfg.get("duplicate_policy") or "overwrite"))
        self.delay_min_var.set(float(cfg.get("throttle_min_delay") or 0.35))
        self.delay_max_var.set(float(cfg.get("throttle_max_delay") or 1.1))
        self.concurrency_var.set(int(cfg.get("throttle_concurrency") or 2))
        self.retries_var.set(int(cfg.get("throttle_retries") or 4))
        self.profile_var.set(str(cfg.get("chrome_profile") or chrome_mod.default_profile_dir()))
        self.ax_token_var.set(str(cfg.get("axToken") or ""))
        self.ax_ui_var.set(str(cfg.get("axId") or ""))
        if hasattr(self, "sync_dir_var"):
            self.sync_dir_var.set(str(cfg.sync_dir))
            sync_formats = cfg.sync_formats
            self.sync_json_var.set("json" in sync_formats)
            self.sync_md_var.set("md" in sync_formats)
            self.sync_docx_var.set("docx" in sync_formats)
            self.sync_pdf_var.set("pdf" in sync_formats)
        if hasattr(self, "sync_fast_var"):
            self.sync_fast_var.set(sync_fast_enabled(cfg))
            self.sync_fast_concurrency_var.set(
                int(cfg.get("sync_fast_concurrency") or 6)
            )
            self.sync_fast_image_threads_var.set(
                int(cfg.get("sync_fast_image_threads") or 12)
            )
            self.sync_fast_min_var.set(
                0.0
                if cfg.get("sync_fast_min_delay") is None
                else float(cfg.get("sync_fast_min_delay"))
            )
            self.sync_fast_max_var.set(
                0.02
                if cfg.get("sync_fast_max_delay") is None
                else float(cfg.get("sync_fast_max_delay"))
            )

    def on_reset_defaults(self) -> None:
        """把「导出/限速/浏览器」这些设置恢复默认（保留账号 token 与导出目录）。"""
        if not messagebox.askyesno(
            APP_TITLE,
            "把下面这些恢复成默认值？\n\n"
            "· 导出格式与内容（JSON+Markdown、含图片/原卷/错题本）\n"
            "· 目录结构、公式排版\n"
            "· 网络与限速（间隔 0.35~1.1、并发 2、重试 4）\n"
            "· 浏览器配置目录\n\n"
            "账号（token / UID）、导出目录、试卷库 AT 不会被清空。",
        ):
            return
        from .config import DEFAULTS

        keep = ("uid", "token", "tlsysSessionId", "output_dir", "sync_dir", "axToken", "axId")
        for key, value in DEFAULTS.items():
            if key in keep:
                continue
            self.config_data[key] = list(value) if isinstance(value, list) else value
        self._config_to_vars()
        self.log("设置已恢复默认（账号与导出目录保留），记得点「保存设置」")
        if hasattr(self, "settings_hint"):
            self.settings_hint.configure(text="已恢复默认，尚未保存")

    def save_settings(self) -> None:
        self.config_data["output_dir"] = self.dir_var.get().strip()
        formats = []
        if self.json_var.get():
            formats.append("json")
        if self.md_var.get():
            formats.append("md")
        if self.docx_var.get():
            formats.append("docx")
        if self.pdf_var.get():
            formats.append("pdf")
        self.config_data["formats"] = formats or ["json", "md"]
        self.config_data["tree_dirs"] = bool(self.tree_var.get())
        self.config_data["math_display"] = bool(self.math_display_var.get())
        set_math_display(bool(self.math_display_var.get()))
        self.config_data["download_images"] = bool(self.images_var.get())
        self.config_data["image_threads"] = int(self.threads_var.get() or 6)
        if hasattr(self, "duplicate_var"):
            self.config_data["duplicate_policy"] = str(self.duplicate_var.get() or "overwrite")
        profile_raw = self.profile_var.get().strip()
        try:
            if profile_raw and Path(profile_raw).expanduser().resolve() == Path(
                chrome_mod.default_profile_dir()
            ).resolve():
                profile_raw = ""  # 与默认一致 → 存空，继续跟随程序目录
        except OSError:
            pass
        self.config_data["chrome_profile"] = profile_raw
        if hasattr(self, "delay_min_var"):
            lo = float(self.delay_min_var.get())
            hi = max(lo, float(self.delay_max_var.get()))
            self.config_data["throttle_min_delay"] = round(lo, 2)
            self.config_data["throttle_max_delay"] = round(hi, 2)
            self.config_data["throttle_concurrency"] = max(1, int(self.concurrency_var.get()))
            self.config_data["throttle_retries"] = max(0, int(self.retries_var.get()))
            self._throttle_obj = None  # 下次请求按新参数重建
        if hasattr(self, "ax_token_var"):
            self.config_data["axToken"] = self.ax_token_var.get().strip()
            self.config_data["axId"] = self.ax_ui_var.get().strip()
        if hasattr(self, "sync_dir_var"):
            self.config_data["sync_dir"] = self.sync_dir_var.get().strip()
            sync_formats = []
            if self.sync_json_var.get():
                sync_formats.append("json")
            if self.sync_md_var.get():
                sync_formats.append("md")
            if self.sync_docx_var.get():
                sync_formats.append("docx")
            if self.sync_pdf_var.get():
                sync_formats.append("pdf")
            self.config_data["sync_formats"] = sync_formats or ["json", "md"]
        if hasattr(self, "sync_fast_var"):
            self.config_data["sync_fast_mode"] = bool(self.sync_fast_var.get())
            self.config_data["sync_fast_concurrency"] = max(
                1, int(self.sync_fast_concurrency_var.get() or 6)
            )
            self.config_data["sync_fast_image_threads"] = max(
                1, int(self.sync_fast_image_threads_var.get() or 12)
            )
            fast_lo = max(0.0, float(self.sync_fast_min_var.get() or 0.0))
            fast_hi = max(fast_lo, float(self.sync_fast_max_var.get() or 0.02))
            self.config_data["sync_fast_min_delay"] = round(fast_lo, 3)
            self.config_data["sync_fast_max_delay"] = round(fast_hi, 3)
        from datetime import datetime

        try:
            target = self.config_data.save()
        except OSError as exc:  # 只读目录 / 杀软拦截
            if hasattr(self, "settings_hint"):
                self.settings_hint.configure(text="保存失败（改动仅本次生效）")
            self.log(f"设置保存失败：{exc}")
            return
        if hasattr(self, "settings_hint"):
            self.settings_hint.configure(text="已保存 " + datetime.now().strftime("%H:%M:%S"))
        self.log(f"设置已保存：{target}")

    def open_output_dir(self) -> None:
        """优先打开最近一次导出用的目录，其次设置里的目录。"""
        candidates = []
        last = getattr(self, "_last_export_root", None)
        if last:
            candidates.append(Path(last))
        if hasattr(self, "dir_var"):
            candidates.append(Path(self.dir_var.get()))
        candidates.append(Path(self.config_data.output_dir))
        path = next((c for c in candidates if c.exists()), candidates[-1])
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # noqa: S606 - Windows 打开资源管理器
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"打不开目录：{exc}")

    # ------------------------------------------------------------- 关闭
    def _on_close(self) -> None:
        if self._busy and not messagebox.askokcancel(APP_TITLE, "任务还在跑，确定退出？"):
            return
        self._stop = True
        self._cancel.set()
        try:
            self.config_data.save()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()


def _trace(msg: str) -> None:
    """界面启动痕迹：窗口没出现时靠这个日志判断卡在哪一步。"""
    try:
        import traceback
        from .config import app_dir

        base = app_dir() / "logs"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "gui.log").open("a", encoding="utf-8") as fp:
            fp.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
            if msg.startswith("EXC"):
                fp.write(traceback.format_exc() + "\n")
    except Exception:  # noqa: BLE001
        pass


def main(config: Optional[Config] = None) -> int:
    _trace(f"start python={sys.version.split()[0]} exe={sys.executable}")
    try:
        enable_dpi_awareness()
        config = config or Config.load()
        _trace(f"config={config.path}")
        app = App(config)
        app.update_idletasks()
        _trace(
            f"window created {app.winfo_width()}x{app.winfo_height()}"
            f" tk={app.tk.call('info', 'patchlevel')}"
        )
        app.mainloop()
        _trace("mainloop exit")
        return 0
    except BaseException:  # noqa: BLE001
        _trace("EXC")
        raise


if __name__ == "__main__":
    sys.exit(main())
