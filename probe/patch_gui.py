"""一次性补丁：给 GUI 加 DPI 感知缩放 + 科目切换。

用法：python probe/patch_gui.py   （重复运行安全，改完会提示未匹配的片段）
"""

from __future__ import annotations

import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "zx" / "gui.py"

PATCHES: list[tuple[str, str]] = []

# A 导入 ctypes
PATCHES.append(
    (
        "import json\nimport os\nimport queue",
        "import ctypes\nimport json\nimport os\nimport queue",
    )
)

# B DPI 常量与函数
PATCHES.append(
    (
        'APP_TITLE = "智学网下载器"\nFONT = ("Microsoft YaHei UI", 9)\nCACHE_TTL = 6 * 3600\n',
        'APP_TITLE = "智学网下载器"\nFONT = ("Microsoft YaHei UI", 9)\nCACHE_TTL = 6 * 3600\n'
        'ALL_SUBJECTS = "全部科目"\n'
        '# 下拉框里的科目顺序（不在表里的排后面）\n'
        'SUBJECT_ORDER = [\n'
        '    "语文", "数学", "英语", "物理", "化学", "生物",\n'
        '    "政治", "历史", "地理", "道德与法治", "历史与社会",\n'
        '    "科学", "技术", "信息", "音乐", "美术", "体育",\n'
        ']\n'
        'DPI_SCALE = 1.0\n'
        '\n'
        '\n'
        'def enable_dpi_awareness() -> float:\n'
        '    """让窗口按物理像素渲染，并返回 DPI 缩放比（96 DPI = 1.0）。\n'
        '\n'
        '    进程若声明为 DPI 不感知，在 125%/150%/200% 缩放的屏幕上 Windows 会把整窗\n'
        '    位图拉伸，汉字笔画就会发虚——这就是「界面文字模糊」的根因。\n'
        '    必须在创建任何 Tk 窗口之前调用，且只生效一次。\n'
        '    """\n'
        '    global DPI_SCALE\n'
        '    if sys.platform != "win32":\n'
        '        return DPI_SCALE\n'
        '    try:\n'
        '        # 2 = PROCESS_PER_MONITOR_DPI_AWARE（Win8.1+）\n'
        '        ctypes.windll.shcore.SetProcessDpiAwareness(2)\n'
        '    except Exception:  # noqa: BLE001\n'
        '        try:\n'
        '            ctypes.windll.user32.SetProcessDPIAware()\n'
        '        except Exception:  # noqa: BLE001\n'
        '            return DPI_SCALE\n'
        '    try:\n'
        '        hdc = ctypes.windll.user32.GetDC(0)\n'
        '        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX\n'
        '        ctypes.windll.user32.ReleaseDC(0, hdc)\n'
        '        if dpi and dpi > 0:\n'
        '            DPI_SCALE = max(1.0, dpi / 96.0)\n'
        '    except Exception:  # noqa: BLE001\n'
        '        pass\n'
        '    return DPI_SCALE\n',
    )
)

# C CheckTree：列宽按缩放比放大
PATCHES.append(
    (
        '    def __init__(self, master, columns: List[Tuple[str, str, int, str]]):\n'
        '        super().__init__(master)\n'
        '        self.columns = columns\n'
        '        keys = [c[0] for c in columns]\n'
        '        self.tree = ttk.Treeview(self, columns=keys, show="headings", selectmode="extended")\n'
        '        for key, heading, width, anchor in columns:\n'
        '            self.tree.heading(key, text=heading)\n'
        '            self.tree.column(key, width=width, anchor=anchor, stretch=key in ("name", "paper", "exam"))\n',
        '    def __init__(self, master, columns: List[Tuple[str, str, int, str]], scale: float = 1.0):\n'
        '        super().__init__(master)\n'
        '        self.columns = columns\n'
        '        self.scale = scale\n'
        '        keys = [c[0] for c in columns]\n'
        '        self.tree = ttk.Treeview(self, columns=keys, show="headings", selectmode="extended")\n'
        '        for key, heading, width, anchor in columns:\n'
        '            self.tree.heading(key, text=heading)\n'
        '            self.tree.column(\n'
        '                key,\n'
        '                width=int(width * scale),\n'
        '                minwidth=int(32 * scale),\n'
        '                anchor=anchor,\n'
        '                stretch=key in ("name", "paper", "exam"),\n'
        '            )\n',
    )
)

# D App.__init__：几何尺寸与行高按缩放比放大
PATCHES.append(
    (
        '        self.title(APP_TITLE)\n'
        '        self.geometry("1180x760")\n'
        '        self.minsize(940, 600)\n'
        '        self.option_add("*Font", FONT)\n'
        '        style = ttk.Style(self)\n'
        '        try:\n'
        '            style.theme_use("vista")\n'
        '        except tk.TclError:\n'
        '            pass\n'
        '        style.configure("Treeview", rowheight=24)\n',
        '        self.scale = enable_dpi_awareness()\n'
        '        self.title(APP_TITLE)\n'
        '        # 字体用「点」为单位，会随 tk scaling 自动放大；窗口和行高是像素，得自己乘\n'
        '        try:\n'
        '            self.tk.call("tk", "scaling", 96.0 * self.scale / 72.0)\n'
        '        except tk.TclError:\n'
        '            pass\n'
        '        self.geometry(f"{int(1180 * self.scale)}x{int(760 * self.scale)}")\n'
        '        self.minsize(int(940 * self.scale), int(600 * self.scale))\n'
        '        self.option_add("*Font", FONT)\n'
        '        style = ttk.Style(self)\n'
        '        try:\n'
        '            style.theme_use("vista")\n'
        '        except tk.TclError:\n'
        '            pass\n'
        '        style.configure("Treeview", rowheight=int(24 * self.scale))\n',
    )
)

# D2 考试表格传 scale
PATCHES.append(
    (
        '        self.exam_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 140, "w"),\n'
        '                ("name", "考试名称", 520, "w"),\n'
        '                ("type", "类型", 120, "w"),\n'
        '                ("score", "得分", 90, "center"),\n'
        '            ],\n'
        '        )\n',
        '        self.exam_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 140, "w"),\n'
        '                ("name", "考试名称", 520, "w"),\n'
        '                ("type", "类型", 120, "w"),\n'
        '                ("score", "得分", 90, "center"),\n'
        '            ],\n'
        '            scale=self.scale,\n'
        '        )\n',
    )
)

# E 试卷库工具条：加科目下拉
PATCHES.append(
    (
        '        self.paper_filter = tk.StringVar()\n'
        '        ttk.Label(bar, text="筛选：").pack(side="left", padx=(12, 2))\n',
        '        ttk.Label(bar, text="科目：").pack(side="left", padx=(12, 2))\n'
        '        self.paper_subject = tk.StringVar(value=ALL_SUBJECTS)\n'
        '        self.paper_subject_box = ttk.Combobox(\n'
        '            bar,\n'
        '            textvariable=self.paper_subject,\n'
        '            state="readonly",\n'
        '            width=10,\n'
        '            values=[ALL_SUBJECTS],\n'
        '        )\n'
        '        self.paper_subject_box.pack(side="left")\n'
        '        self.paper_subject_box.bind("<<ComboboxSelected>>", lambda _e: self.apply_paper_filter())\n'
        '        self.paper_filter = tk.StringVar()\n'
        '        ttk.Label(bar, text="筛选：").pack(side="left", padx=(10, 2))\n',
    )
)

# E2 试卷表格传 scale
PATCHES.append(
    (
        '        self.paper_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 130, "w"),\n'
        '                ("subject", "科目", 70, "center"),\n'
        '                ("paper", "试卷", 430, "w"),\n'
        '                ("score", "得分", 90, "center"),\n'
        '                ("exam", "考试", 300, "w"),\n'
        '            ],\n'
        '        )\n',
        '        self.paper_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 130, "w"),\n'
        '                ("subject", "科目", 70, "center"),\n'
        '                ("paper", "试卷", 430, "w"),\n'
        '                ("score", "得分", 90, "center"),\n'
        '                ("exam", "考试", 300, "w"),\n'
        '            ],\n'
        '            scale=self.scale,\n'
        '        )\n',
    )
)

# F 错题本工具条：加科目下拉
PATCHES.append(
    (
        '        self.btn_scan = ttk.Button(bar, text="扫描哪些卷有错题", command=self.on_scan_errorbooks)\n'
        '        self.btn_scan.pack(side="left")\n'
        '        ttk.Label(bar, text="（先加载试卷库，再扫描；扫描过的会记住结果）", style="Hint.TLabel").pack(\n'
        '            side="left", padx=8\n'
        '        )\n',
        '        self.btn_scan = ttk.Button(bar, text="扫描哪些卷有错题", command=self.on_scan_errorbooks)\n'
        '        self.btn_scan.pack(side="left")\n'
        '        ttk.Label(bar, text="科目：").pack(side="left", padx=(12, 2))\n'
        '        self.error_subject = tk.StringVar(value=ALL_SUBJECTS)\n'
        '        self.error_subject_box = ttk.Combobox(\n'
        '            bar,\n'
        '            textvariable=self.error_subject,\n'
        '            state="readonly",\n'
        '            width=10,\n'
        '            values=[ALL_SUBJECTS],\n'
        '        )\n'
        '        self.error_subject_box.pack(side="left")\n'
        '        self.error_subject_box.bind("<<ComboboxSelected>>", lambda _e: self.apply_error_filter())\n'
        '        ttk.Label(bar, text="（先加载试卷库，再扫描；扫描过的会记住结果）", style="Hint.TLabel").pack(\n'
        '            side="left", padx=8\n'
        '        )\n',
    )
)

# F2 错题表格传 scale
PATCHES.append(
    (
        '        self.error_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 130, "w"),\n'
        '                ("subject", "科目", 70, "center"),\n'
        '                ("paper", "试卷", 430, "w"),\n'
        '                ("topics", "错题数", 80, "center"),\n'
        '                ("exam", "考试", 300, "w"),\n'
        '            ],\n'
        '        )\n',
        '        self.error_tree = CheckTree(\n'
        '            tab,\n'
        '            [\n'
        '                ("sel", "", 36, "center"),\n'
        '                ("date", "考试时间", 130, "w"),\n'
        '                ("subject", "科目", 70, "center"),\n'
        '                ("paper", "试卷", 430, "w"),\n'
        '                ("topics", "错题数", 80, "center"),\n'
        '                ("exam", "考试", 300, "w"),\n'
        '            ],\n'
        '            scale=self.scale,\n'
        '        )\n',
    )
)

# G 填充试卷后刷新科目下拉
PATCHES.append(
    (
        '        self.apply_paper_filter()\n        self.fill_error_tree()\n',
        '        self.refresh_subject_options()\n        self.apply_paper_filter()\n        self.fill_error_tree()\n',
    )
)

# H 试卷筛选加上科目条件
PATCHES.append(
    (
        '    def apply_paper_filter(self) -> None:\n'
        '        keyword = (self.paper_filter.get() or "").strip()\n'
        '        visible = 0\n'
        '        for iid in self.paper_tree.all_iids():\n'
        '            payload = self.paper_tree.payload(iid)\n'
        '            if payload is None:\n'
        '                continue\n'
        '            exam, paper = payload\n'
        '            text = f"{exam.get(\'examName\')} {paper.get(\'paperName\')} {subject_of(paper)}"\n'
        '            if keyword and keyword not in text:\n'
        '                self.paper_tree.tree.detach(iid)\n'
        '            else:\n'
        '                self.paper_tree.tree.reattach(iid, "", "end")\n'
        '                visible += 1\n'
        '        self.paper_count.configure(text=f"显示 {visible} / {len(self.paper_rows)} 份")\n',
        '    def apply_paper_filter(self) -> None:\n'
        '        keyword = (self.paper_filter.get() or "").strip()\n'
        '        subject = self.paper_subject.get() or ALL_SUBJECTS\n'
        '        visible = 0\n'
        '        for iid in self.paper_tree.all_iids():\n'
        '            payload = self.paper_tree.payload(iid)\n'
        '            if payload is None:\n'
        '                continue\n'
        '            exam, paper = payload\n'
        '            name = subject_of(paper)\n'
        '            text = f"{exam.get(\'examName\')} {paper.get(\'paperName\')} {name}"\n'
        '            if subject != ALL_SUBJECTS and name != subject:\n'
        '                self.paper_tree.tree.detach(iid)\n'
        '            elif keyword and keyword not in text:\n'
        '                self.paper_tree.tree.detach(iid)\n'
        '            else:\n'
        '                self.paper_tree.tree.reattach(iid, "", "end")\n'
        '                visible += 1\n'
        '        self.paper_count.configure(text=f"显示 {visible} / {len(self.paper_rows)} 份")\n'
        '\n'
        '    def subject_values(self) -> List[str]:\n'
        '        """已加载试卷里出现过的科目 + 「全部科目」，按 SUBJECT_ORDER 排序。"""\n'
        '        found = {subject_of(paper) for _exam, paper in self.paper_rows}\n'
        '        names = [name for name in found if name]\n'
        '        names.sort(key=lambda n: (SUBJECT_ORDER.index(n) if n in SUBJECT_ORDER else 99, n))\n'
        '        return [ALL_SUBJECTS] + names\n'
        '\n'
        '    def refresh_subject_options(self) -> None:\n'
        '        values = self.subject_values()\n'
        '        self.paper_subject_box.configure(values=values)\n'
        '        if self.paper_subject.get() not in values:\n'
        '            self.paper_subject.set(ALL_SUBJECTS)\n'
        '        self.error_subject_box.configure(values=values)\n'
        '        if self.error_subject.get() not in values:\n'
        '            self.error_subject.set(ALL_SUBJECTS)\n',
    )
)

# I 错题本：填充后按科目过滤 + 计数
PATCHES.append(
    (
        '        self.error_count.configure(text=f"共 {len(self.paper_rows)} 份试卷")\n',
        '        self.apply_error_filter()\n'
        '\n'
        '    def apply_error_filter(self) -> None:\n'
        '        subject = self.error_subject.get() or ALL_SUBJECTS\n'
        '        visible = 0\n'
        '        for iid in self.error_tree.all_iids():\n'
        '            payload = self.error_tree.payload(iid)\n'
        '            if payload is None:\n'
        '                continue\n'
        '            name = subject_of(payload[1])\n'
        '            if subject != ALL_SUBJECTS and name != subject:\n'
        '                self.error_tree.tree.detach(iid)\n'
        '            else:\n'
        '                self.error_tree.tree.reattach(iid, "", "end")\n'
        '                visible += 1\n'
        '        self.error_count.configure(text=f"显示 {visible} / {len(self.paper_rows)} 份试卷")\n',
    )
)

# J main：主程序入口前先声明 DPI 感知
PATCHES.append(
    (
        'def main(config: Optional[Config] = None) -> int:\n'
        '    config = config or Config.load()\n',
        'def main(config: Optional[Config] = None) -> int:\n'
        '    enable_dpi_awareness()\n'
        '    config = config or Config.load()\n',
    )
)


def main() -> int:
    text = TARGET.read_text(encoding="utf-8")
    missed = []
    for old, new in PATCHES:
        if new in text:
            continue
        if old not in text:
            missed.append(old.splitlines()[0] if old else "<空>")
            continue
        text = text.replace(old, new, 1)
    TARGET.write_text(text, encoding="utf-8")
    if missed:
        print("✗ 未匹配的片段：")
        for item in missed:
            print("   ", item)
        return 1
    print(f"✓ 补丁应用完成：{TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
