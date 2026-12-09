"""给「试卷库」补上 App 的筛选维度（年级/学科/年份/地区/类型）。

一次性补丁，重复运行安全（已打过会跳过）。
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "zx" / "api.py"
GUI = ROOT / "zx" / "gui.py"


def sub(text: str, old: str, new: str, tag: str) -> str:
    if old not in text:
        if new in text:
            print(f"  · {tag} 已是新版本，跳过")
            return text
        raise SystemExit(f"补丁失败（{tag}）：找不到锚点")
    print(f"  ✓ {tag}")
    return text.replace(old, new, 1)


# ------------------------------------------------------------------ api.py
def patch_api() -> None:
    text = API.read_text(encoding="utf-8")
    if "def account_profile" in text:
        print("  · api.account_profile 已存在，跳过")
        return
    anchor = """    # ------------------------------------------------------------------ 考试
    def academic_years(self) -> List[AcademicYear]:"""
    new_method = '''    # -------------------------------------------------------------- 账号画像
    def account_profile(self) -> Dict[str, Any]:
        """学校/年级/校区等画像信息（家长端 clazzs 接口）。

        网页端拿不到独立的「年级/地区筛选项」，这些维度只能从学校信息里推。
        """
        result = self._www_get("/container/contact/parent/clazzs/") or {}
        school = result.get("school") or {}
        clazzs = result.get("clazzsInSchool") or []
        first = clazzs[0] if clazzs else {}
        division = first.get("division") or {}
        grade = division.get("grade") or {}
        return {
            "schoolId": school.get("id") or "",
            "schoolName": school.get("name") or "",
            "schoolCode": school.get("code") or "",
            "provinceId": school.get("provinceId") or "",
            "cityId": school.get("cityId") or "",
            "areaId": school.get("areaId") or "",
            "phaseName": (school.get("phase") or {}).get("name") or "",
            "gradeName": grade.get("name") or "",
            "gradeCode": grade.get("code") or "",
            "divisionName": division.get("name") or "",
            "clazzLabel": first.get("clazzLabel") or "",
            "clazzCount": len(clazzs),
        }

    # ------------------------------------------------------------------ 考试
    def academic_years(self) -> List[AcademicYear]:'''
    text = sub(text, anchor, new_method, "api.account_profile")
    API.write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ gui.py
CONSTANTS = '''DPI_SCALE = 1.0
ALL_VALUE = "全部"
# 试卷库筛选用的考试类型中文名
EXAM_TYPE_LABELS = {
    "weeklyExam": "周测",
    "monthlyExam": "月考",
    "midExam": "期中",
    "midtermExam": "期中",
    "finalExam": "期末",
    "schoolExam": "校考",
    "exercise": "练习",
    "practice": "练习",
    "exam": "考试",
    "other": "其他",
}
# 学籍号前两位＝省级区划代码，用来显示「地区」
PROVINCE_NAMES = {
    "11": "北京", "12": "天津", "13": "河北", "14": "山西", "15": "内蒙古",
    "21": "辽宁", "22": "吉林", "23": "黑龙江",
    "31": "上海", "32": "江苏", "33": "浙江", "34": "安徽", "35": "福建",
    "36": "江西", "37": "山东",
    "41": "河南", "42": "湖北", "43": "湖南", "44": "广东", "45": "广西",
    "46": "海南",
    "50": "重庆", "51": "四川", "52": "贵州", "53": "云南", "54": "西藏",
    "61": "陕西", "62": "甘肃", "63": "青海", "64": "宁夏", "65": "新疆",
}


def exam_type_label(exam: Dict[str, Any]) -> str:
    raw = str(exam.get("examType") or "").strip()
    if not raw:
        return "未标注"
    return EXAM_TYPE_LABELS.get(raw, raw)


def exam_year_label(exam: Dict[str, Any]) -> str:
    try:
        return str(datetime.fromtimestamp(int(exam.get("examCreateDateTime") or 0) / 1000).year)
    except (ValueError, OSError, TypeError):
        return "未知"


def region_label(school_code: str) -> str:
    code = "".join(ch for ch in (school_code or "") if ch.isdigit())
    if len(code) >= 2 and code[:2] in PROVINCE_NAMES:
        return PROVINCE_NAMES[code[:2]]
    return "未知地区"
'''

BAR_NEW = '''        bar = ttk.Frame(tab)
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
        self.paper_year_box = self._filter_box(row1, "年份：", self.paper_year, 8)
        self.paper_grade = tk.StringVar(value=ALL_VALUE)
        self.paper_grade_box = self._filter_box(row1, "年级：", self.paper_grade, 12)
        self.paper_region = tk.StringVar(value=ALL_VALUE)
        self.paper_region_box = self._filter_box(row1, "地区：", self.paper_region, 10)
        self.paper_school = tk.StringVar(value=ALL_VALUE)
        self.paper_school_box = self._filter_box(row1, "学校：", self.paper_school, 18)
        self.paper_subject = tk.StringVar(value=ALL_SUBJECTS)
        self.paper_subject_box = self._filter_box(row1, "学科：", self.paper_subject, 8)
        self.paper_type = tk.StringVar(value=ALL_VALUE)
        self.paper_type_box = self._filter_box(row1, "类型：", self.paper_type, 8)
        self.paper_count = ttk.Label(row1, text="", style="Hint.TLabel")
        self.paper_count.pack(side="right")

        self.paper_filter = tk.StringVar()
        ttk.Label(row2, text="关键词：").pack(side="left", padx=(0, 2))
        entry = ttk.Entry(row2, textvariable=self.paper_filter, width=22)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self.apply_paper_filter())
        ttk.Button(row2, text="全选(当前筛选)", command=lambda: self.paper_tree.set_all(True, True)).pack(
            side="left", padx=6
        )
        ttk.Button(row2, text="清空选择", command=lambda: self.paper_tree.set_all(False)).pack(side="left")
        ttk.Button(row2, text="导出选中试卷", command=self.on_export_papers).pack(side="left", padx=6)
        ttk.Label(
            row2,
            text="筛选维度对齐 App 试卷库；数据源是「我的考试」里出现过的试卷",
            style="Hint.TLabel",
        ).pack(side="right")
'''

BAR_OLD_PREFIX = '''        self.btn_load_papers = ttk.Button(bar, text="加载全部试卷", command=self.on_load_papers)
        self.btn_load_papers.pack(side="left")'''


def patch_gui() -> None:
    text = GUI.read_text(encoding="utf-8")

    # 1) 常量与工具函数
    text = sub(text, "DPI_SCALE = 1.0\n", CONSTANTS, "gui 常量")

    # 2) __init__ 字段
    text = sub(
        text,
        "        self.error_state: Dict[str, Optional[int]] = {}\n",
        "        self.error_state: Dict[str, Optional[int]] = {}\n"
        "        self.profile: Dict[str, Any] = {}\n"
        "        self._after_fill_exams: Optional[Callable[[], None]] = None\n",
        "gui __init__ 字段",
    )

    # 3) 过滤下拉框工厂方法（放在 _build_paper_tab 之前）
    helper = '''    def _filter_box(
        self, parent: Any, label: str, variable: tk.StringVar, width: int
    ) -> ttk.Combobox:
        ttk.Label(parent, text=label).pack(side="left", padx=(10, 2))
        box = ttk.Combobox(
            parent, textvariable=variable, state="readonly", width=width, values=[ALL_VALUE]
        )
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda _e: self.apply_paper_filter())
        return box

    def _build_paper_tab(self) -> None:'''
    text = sub(text, "    def _build_paper_tab(self) -> None:", helper, "gui _filter_box")

    # 4) 试卷库筛选栏
    start = text.find(BAR_OLD_PREFIX)
    if start < 0:
        if "self.paper_grade_box" in text:
            print("  · 试卷库筛选栏已是新版本，跳过")
        else:
            raise SystemExit("补丁失败：找不到试卷库筛选栏")
    else:
        end = text.find('        self.paper_count.pack(side="right")\n', start)
        if end < 0:
            raise SystemExit("补丁失败：找不到计数标签锚点")
        end += len('        self.paper_count.pack(side="right")\n')
        text = text[:start] + BAR_NEW + text[end:]
        print("  ✓ 试卷库筛选栏")

    # 5) 试卷表增加「年级」列
    text = sub(
        text,
        '                ("subject", "科目", 70, "center"),\n                ("paper", "试卷", 430, "w"),',
        '                ("subject", "科目", 70, "center"),\n'
        '                ("grade", "年级", 90, "center"),\n'
        '                ("paper", "试卷", 360, "w"),',
        "试卷表年级列",
    )
    text = sub(
        text,
        '                    "subject": subject_of(paper),\n'
        '                    "paper": paper.get("paperName") or paper.get("title") or "",\n'
        '                    "score": f"{num(paper.get(\'userScore\'))} / {num(paper.get(\'standardScore\'))}",\n'
        '                    "exam": exam.get("examName") or "",\n',
        '                    "subject": subject_of(paper),\n'
        '                    "grade": self.paper_grade_value(exam),\n'
        '                    "paper": paper.get("paperName") or paper.get("title") or "",\n'
        '                    "score": f"{num(paper.get(\'userScore\'))} / {num(paper.get(\'standardScore\'))}",\n'
        '                    "exam": exam.get("examName") or "",\n',
        "试卷行年级值",
    )

    # 6) fill_papers 刷新下拉框
    text = sub(
        text,
        "        self.refresh_subject_options()\n        self.apply_paper_filter()",
        "        self.refresh_paper_options()\n        self.apply_paper_filter()",
        "fill_papers 刷新选项",
    )

    # 7) 新的 apply_paper_filter + 选项刷新 + 全部学年加载
    old_filter = '''    def apply_paper_filter(self) -> None:
        keyword = (self.paper_filter.get() or "").strip()
        subject = self.paper_subject.get() or ALL_SUBJECTS
        visible = 0
        for iid in self.paper_tree.all_iids():
            payload = self.paper_tree.payload(iid)
            if payload is None:
                continue
            exam, paper = payload
            name = subject_of(paper)
            text = f"{exam.get('examName')} {paper.get('paperName')} {name}"
            if subject != ALL_SUBJECTS and name != subject:
                self.paper_tree.tree.detach(iid)
            elif keyword and keyword not in text:
                self.paper_tree.tree.detach(iid)
            else:
                self.paper_tree.tree.reattach(iid, "", "end")
                visible += 1
        self.paper_count.configure(
            text=f"显示 {visible} / {len(self.paper_rows)} 份 · 已选 {self.paper_tree.checked_count()}"
        )
'''
    new_filter = '''    def paper_grade_value(self, exam: Dict[str, Any]) -> str:
        """年级：优先用账号画像里的年级（App 里的「年级」维度）。"""
        return str(self.profile.get("gradeName") or "未知年级")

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
'''
    if "def paper_grade_value" not in text:
        text = sub(text, old_filter, new_filter, "apply_paper_filter 多维筛选")

    # 8) 选项刷新：从已加载数据里自动收集
    old_opts = '''    def refresh_subject_options(self) -> None:
        values = self.subject_values()
        self.paper_subject_box.configure(values=values)
        if self.paper_subject.get() not in values:
            self.paper_subject.set(ALL_SUBJECTS)
        self.error_subject_box.configure(values=values)
        if self.error_subject.get() not in values:
            self.error_subject.set(ALL_SUBJECTS)
'''
    new_opts = '''    def _values_or_all(self, values: List[str], all_label: str) -> List[str]:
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
'''
    if "def refresh_paper_options" not in text:
        text = sub(text, old_opts, new_opts, "选项刷新")

    # 9) 全部学年加载
    loader = '''    def on_load_all_years(self) -> None:
        """把学年范围切到「全部学年」再依次加载考试与试卷。"""
        self.year_var.set("全部学年")
        self._after_fill_exams = self.on_load_papers
        self.on_load_exams()

    def on_load_papers(self) -> None:'''
    text = sub(text, "    def on_load_papers(self) -> None:", loader, "on_load_all_years")

    # 10) fill_exams 末尾执行挂起回调
    text = sub(
        text,
        '        self.exam_count.configure(text=f"共 {len(self.exams)} 场")\n',
        '        self.exam_count.configure(text=f"共 {len(self.exams)} 场")\n'
        "        pending, self._after_fill_exams = self._after_fill_exams, None\n"
        "        if pending is not None:\n"
        "            pending()\n",
        "fill_exams 回调",
    )

    # 11) 加载试卷时补画像信息（学校/年级/地区）
    text = sub(
        text,
        '''        def work() -> None:
            cache = self._load_cache()
            total = len(self.exams)''',
        '''        def work() -> None:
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
            total = len(self.exams)''',
        "加载试卷时取画像",
    )

    GUI.write_text(text, encoding="utf-8")


def main() -> int:
    print("打补丁：")
    patch_api()
    patch_gui()
    print("完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
