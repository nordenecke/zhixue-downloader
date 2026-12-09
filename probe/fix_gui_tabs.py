"""修复被误删的考试列表/试卷库搭建代码（重建整段）。"""

from pathlib import Path

GUI = Path(__file__).resolve().parent.parent / "zx" / "gui.py"
text = GUI.read_text(encoding="utf-8")

START = "    def _build_exam_tab(self) -> None:\n"
END = "    def _build_error_tab(self) -> None:\n"

start = text.find(START)
end = text.find(END, start)
if start < 0 or end < 0:
    raise SystemExit("找不到锚点")

NEW = '''    def _build_exam_tab(self) -> None:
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
        ttk.Button(bar, text="全选", command=lambda: self.exam_tree.set_all(True)).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(bar, text="反选", command=self.exam_tree_invert).pack(side="left", padx=2)
        ttk.Button(bar, text="导出选中", command=self.on_export_exams).pack(side="left", padx=2)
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
        self.notebook.add(tab, text="  试卷库  ")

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
        self.paper_school_box = self._filter_box(row1, "学校", self.paper_school, 14)
        self.paper_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.paper_count.pack(side="right")

        self.paper_filter = tk.StringVar()
        ttk.Label(row2, text="关键词").pack(side="left", padx=(0, 2))
        entry = ttk.Entry(row2, textvariable=self.paper_filter, width=16)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self.apply_paper_filter())
        ttk.Button(
            row2, text="全选(当前筛选)", command=lambda: self.paper_tree.set_all(True, True)
        ).pack(side="left", padx=6)
        ttk.Button(row2, text="清空选择", command=lambda: self.paper_tree.set_all(False)).pack(side="left")
        ttk.Button(row2, text="导出选中试卷", command=self.on_export_papers).pack(side="left", padx=6)
        ttk.Label(row2, text="数据源：我的考试", style="Hint.TLabel").pack(side="right")

'''

text = text[:start] + NEW + text[end:]

# 忙碌时也禁用「全部学年加载」
text = text.replace(
    "            self.btn_load_papers,\n            self.btn_scan,",
    "            self.btn_load_papers,\n            self.btn_load_all_years,\n            self.btn_scan,",
    1,
)
GUI.write_text(text, encoding="utf-8")
print("已重建考试列表/试卷库界面")
