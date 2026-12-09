"""重排试卷库筛选栏，避免在 1180 逻辑宽度下溢出。"""

from pathlib import Path

GUI = Path(__file__).resolve().parent.parent / "zx" / "gui.py"
text = GUI.read_text(encoding="utf-8")

START = '        bar = ttk.Frame(tab)\n        bar.pack(fill="x", pady=(0, 6))\n'
END = "        self.paper_tree = CheckTree(\n"

start = text.find(START)
if start < 0:
    raise SystemExit("找不到筛选栏起点")
end = text.find(END, start)
if end < 0:
    raise SystemExit("找不到 paper_tree 起点")

NEW = '''        bar = ttk.Frame(tab)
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
        self.paper_school_box = self._filter_box(row1, "学校", self.paper_school, 14)
        self.paper_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.paper_count.pack(side="right")

        self.paper_filter = tk.StringVar()
        ttk.Label(row2, text="关键词").pack(side="left", padx=(0, 2))
        entry = ttk.Entry(row2, textvariable=self.paper_filter, width=16)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self.apply_paper_filter())
        ttk.Button(row2, text="全选(当前筛选)", command=lambda: self.paper_tree.set_all(True, True)).pack(
            side="left", padx=6
        )
        ttk.Button(row2, text="清空选择", command=lambda: self.paper_tree.set_all(False)).pack(side="left")
        ttk.Button(row2, text="导出选中试卷", command=self.on_export_papers).pack(side="left", padx=6)
        ttk.Label(row2, text="数据源：我的考试", style="Hint.TLabel").pack(side="right")

'''

text = text[:start] + NEW + text[end:]
GUI.write_text(text, encoding="utf-8")
print("筛选栏已重排")
