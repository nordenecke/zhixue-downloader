"""用户数据单向同步（zx.sync）的自动化测试。

全部脱网：用假的 ZhixueClient / ReportClient 提供数据，真实走
build_report / build_homework_report / export_report / export_homework /
export_paper 与文件落盘流程（仅导出 json / md，避免依赖 Word/PDF 转换器）。
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from zx.api import AcademicYear, AuthError, NoTopicData
from zx.config import Config
from zx.schoolyear import CST, bounds
from zx.sync import (
    SyncPlan,
    SubjectPlan,
    academic_year_of_ms,
    build_sync_plan,
    estimate_eta,
    format_eta,
    normalize_formats,
    plan_text,
    select_subjects,
    sync_user_data,
)


def make_ms(year: int, month: int, day: int, hour: int = 10) -> int:
    return int(datetime(year, month, day, hour, tzinfo=CST).timestamp() * 1000)


def make_topic(number: int = 1) -> dict:
    return {
        "topicNumber": number,
        "score": 0,
        "standardScore": 2,
        "contentHtml": f"<p>第 {number} 题题干</p>",
        "analysisHtml": f"<p>第 {number} 题解析</p>",
    }


class FakeReportClient:
    """报告接口假实现。list_reports / homework_list 不按学年过滤，
    测试只关注同步层是否把「全部学年窗口」传进来；list_reports 支持
    按 subject_code 过滤（模拟服务端 subjectCode 参数）。"""

    def __init__(self):
        self.exam_items = []
        self.homework_items = []
        self.papers_map = {}
        self.topics_map = {}
        self.homework_info_map = {}
        self.homework_detail_map = {}
        self.list_calls = []
        self.homework_list_calls = []
        self.papers_calls = []
        self.fail_papers_for = {}
        self.subjects_value = [
            {"code": "01", "name": "语文"},
            {"code": "02", "name": "数学"},
            {"code": "03", "name": "英语"},
            {"code": "05", "name": "物理"},
        ]
        self.subjects_calls = 0

    def subjects(self):
        self.subjects_calls += 1
        return [dict(item) for item in self.subjects_value]

    def list_reports(
        self,
        report_type="exam",
        years=3,
        keyword="",
        subject="",
        limit=0,
        year_bounds=None,
        progress=None,
        subject_code="",
    ):
        self.list_calls.append(
            {
                "report_type": report_type,
                "years": years,
                "keyword": keyword,
                "subject": subject,
                "limit": limit,
                "year_bounds": list(year_bounds or []),
                "subject_code": subject_code,
            }
        )
        if progress:
            progress("考试报告列表：测试进度")
        items = []
        for item in self.exam_items:
            item_type = item.get("_reportType") or "exam"
            if report_type not in ("all", item_type):
                continue
            if subject_code:
                code = str(subject_code).strip()
                papers = self.papers_map.get(item.get("examId"), [])
                if not any(str(p.get("subjectCode") or "") == code for p in papers):
                    continue
            items.append(dict(item))
        return items

    def homework_list(self, years=1, year_bounds=None, progress=None):
        self.homework_list_calls.append({"years": years, "year_bounds": list(year_bounds or [])})
        if progress:
            progress("作业报告列表：测试进度")
        return [dict(item) for item in self.homework_items]

    # build_report 用到的接口
    def papers(self, exam_id):
        self.papers_calls.append(exam_id)
        if exam_id in self.fail_papers_for:
            raise self.fail_papers_for[exam_id]
        return {"paperList": [dict(p) for p in self.papers_map.get(exam_id, [])]}

    def topics(self, exam_id, paper_id):
        return [dict(t) for t in self.topics_map.get((exam_id, paper_id), [])]

    def answer_info(self, exam_id, paper_id):
        return {}

    def knowledge(self, exam_id, paper_id):
        return {}

    def sheets(self, exam_id, paper_id):
        return []

    # build_homework_report 用到的接口
    def homework_info(self, homework_id):
        return dict(self.homework_info_map.get(homework_id, {}))

    def homework_detail(self, homework_id):
        return dict(self.homework_detail_map.get(homework_id, {}))


class FakeZhixueClient:
    """用户接口假实现。"""

    def __init__(self):
        self.years = []
        self.exam_list = []
        self.papers_map = {}
        self.errorbooks = {}
        self.academic_years_calls = 0
        self.exams_calls = []
        self.papers_calls = []
        self.error_book_calls = []
        self.academic_years_error = None
        self.exams_error = None
        self.error_book_failures = {}
        self.papers_failures = {}

    def academic_years(self):
        self.academic_years_calls += 1
        if self.academic_years_error is not None:
            raise self.academic_years_error
        return list(self.years)

    def exams(self, years=None):
        self.exams_calls.append([y.code for y in (years or [])])
        if self.exams_error is not None:
            raise self.exams_error
        return [dict(e) for e in self.exam_list]

    def papers(self, exam_id):
        self.papers_calls.append(exam_id)
        if exam_id in self.papers_failures:
            raise self.papers_failures[exam_id]
        return [dict(p) for p in self.papers_map.get(exam_id, [])]

    def error_book(self, exam_id, paper_id):
        self.error_book_calls.append((exam_id, paper_id))
        if (exam_id, paper_id) in self.error_book_failures:
            raise self.error_book_failures[(exam_id, paper_id)]
        value = self.errorbooks.get((exam_id, paper_id), [])
        if isinstance(value, Exception):
            raise value
        return [dict(t) for t in value]


def build_fixture():
    years = [
        AcademicYear("2026-2027", "2026-2027 学年", *bounds(2026)),
        AcademicYear("2025-2026", "2025-2026 学年", *bounds(2025)),
        AcademicYear("2024-2025", "2024-2025 学年", *bounds(2024)),
    ]

    exam1 = {
        "examId": "e1a2b3c4d5e6f708",
        "examName": "高二上期中考试",
        "examCreateDateTime": make_ms(2025, 11, 1),
        "examType": "1",
        "examTypeName": "期中考试",
        "score": 180,
        "standardTotalScore": 250,
        "_reportType": "exam",
    }
    exam2 = {
        "examId": "e2a2b3c4d5e6f708",
        "examName": "高三联考",
        "examCreateDateTime": make_ms(2026, 10, 1),
        "examType": "2",
        "examTypeName": "月考",
        "score": 90,
        "standardTotalScore": 100,
        "_reportType": "exam",
    }
    exam3 = {
        "examId": "e3a2b3c4d5e6f708",
        "examName": "高一期末考试",
        "examCreateDateTime": make_ms(2024, 12, 20),
        "examType": "1",
        "examTypeName": "期末考试",
        "score": 80,
        "standardTotalScore": 100,
        "_reportType": "exam",
    }
    homework1 = {
        "homeworkId": "hw00000001",
        "homeworkName": "数学作业一",
        "generateTime": "2026-09-13",
        "subjectCode": "02",
        "hwQueryType": "",
        "_source": "homework",
    }

    report_client = FakeReportClient()
    # 两个客户端各自持有一份列表项拷贝（真实接口也是两次独立请求）
    report_client.exam_items = [dict(exam1), dict(exam2), dict(exam3)]
    report_client.homework_items = [dict(homework1)]
    report_client.papers_map = {
        exam1["examId"]: [
            {
                "paperId": "p1000000001",
                "subjectCode": "02",
                "subjectName": "数学",
                "paperName": "数学试卷",
                "userScore": 120,
                "standardScore": 150,
                "showKnowledge": False,
            },
            {
                "paperId": "p1000000002",
                "subjectCode": "05",
                "subjectName": "物理",
                "paperName": "物理试卷",
                "userScore": 60,
                "standardScore": 100,
                "showKnowledge": False,
            },
        ],
        exam2["examId"]: [
            {
                "paperId": "p2000000001",
                "subjectCode": "03",
                "subjectName": "英语",
                "paperName": "英语试卷",
                "userScore": 90,
                "standardScore": 100,
                "showKnowledge": False,
            }
        ],
        exam3["examId"]: [
            {
                "paperId": "p3000000001",
                "subjectCode": "01",
                "subjectName": "语文",
                "paperName": "语文试卷",
                "userScore": 80,
                "standardScore": 100,
                "showKnowledge": False,
            }
        ],
    }
    for exam_id, papers in report_client.papers_map.items():
        for paper in papers:
            report_client.topics_map[(exam_id, paper["paperId"])] = [make_topic(1)]
    report_client.homework_info_map["hw00000001"] = {
        "title": "数学作业一",
        "myMasterRate": 0.8,
        "submitTime": make_ms(2026, 9, 13),
    }
    report_client.homework_detail_map["hw00000001"] = {
        "subjectName": "数学",
        "score": 8,
        "standardScore": 10,
        "userHomeworkTopicDetailList": [
            {
                "topicNo": 1,
                "myAnswer": "A",
                "studentScore": 1,
                "standardScore": 1,
                "scoreStatus": "2",
            }
        ],
    }

    client = FakeZhixueClient()
    client.years = years
    client.exam_list = [dict(exam1), dict(exam2), dict(exam3)]
    client.papers_map = {
        exam_id: [dict(p) for p in papers]
        for exam_id, papers in report_client.papers_map.items()
    }
    client.errorbooks = {
        (exam1["examId"], "p1000000001"): [make_topic(1), make_topic(2)],
        (exam1["examId"], "p1000000002"): NoTopicData(40217, "没有错题数据", "/x"),
        (exam2["examId"], "p2000000001"): [make_topic(1)],
        (exam3["examId"], "p3000000001"): [],
    }
    return client, report_client, years


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "同步目录"
        self.client, self.report_client, self.years = build_fixture()
        self.logs = []

    def tearDown(self):
        self._tmp.cleanup()

    def sync(self, formats=("json", "md"), **kwargs):
        return sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=formats,
            log=self.logs.append,
            **kwargs,
        )

    def files(self):
        return sorted(
            p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()
        )

    def find(self, prefix, filename):
        for p in self.root.rglob(filename):
            if p.relative_to(self.root).as_posix().startswith(prefix):
                return p
        raise AssertionError(f"找不到 {prefix} 下的 {filename}；现有文件：{self.files()}")

    # ------------------------------------------------------------ 分类与范围
    def test_organizes_by_subject_then_year_and_syncs_all_years(self):
        stats = self.sync()
        self.assertFalse(stats.errors, stats.errors)
        self.assertFalse(stats.stopped)
        # 3 场考试共 4 科 + 1 份作业，按学科拆分后为 5 份报告
        self.assertEqual(stats.reports_total, 5)
        self.assertEqual(stats.reports_new, 5)
        self.assertEqual(stats.reports_failed, 0)
        # 4 份试卷：数学错题、物理无错题、英语错题、语文错题（空）
        self.assertEqual(stats.errorbooks_total, 4)
        self.assertEqual(stats.errorbooks_new, 2)
        self.assertEqual(stats.errorbooks_empty, 2)
        self.assertEqual(stats.errorbooks_failed, 0)

        paths = self.files()
        # 学情报告按「学科 / 学年」分层；多科考试按学科拆分
        math_2025 = [p for p in paths if p.startswith("学情报告/数学/2025-2026/")]
        physics_2025 = [p for p in paths if p.startswith("学情报告/物理/2025-2026/")]
        english_2026 = [p for p in paths if p.startswith("学情报告/英语/2026-2027/")]
        chinese_2024 = [p for p in paths if p.startswith("学情报告/语文/2024-2025/")]
        homework_2026 = [p for p in paths if p.startswith("学情报告/数学/2026-2027/作业报告/")]
        self.assertTrue(math_2025, paths)
        self.assertTrue(physics_2025, paths)
        self.assertTrue(english_2026, paths)
        self.assertTrue(chinese_2024, paths)
        self.assertTrue(homework_2026, paths)
        self.assertIn("report.json", " ".join(math_2025))
        self.assertIn("report.md", " ".join(physics_2025))
        # 学情报告里不该出现全国试卷/试卷库目录
        self.assertFalse(any("全国试卷" in p or "试卷库" in p for p in paths))

        # 多科考试拆分后每科只保留自己的试卷
        math_json = next(
            self.root / p for p in math_2025 if p.endswith("report.json")
        )
        physics_json = next(
            self.root / p for p in physics_2025 if p.endswith("report.json")
        )
        math_data = json.loads(math_json.read_text(encoding="utf-8"))
        physics_data = json.loads(physics_json.read_text(encoding="utf-8"))
        self.assertEqual(len(math_data["papers"]), 1)
        self.assertEqual(math_data["papers"][0]["subjectName"], "数学")
        self.assertEqual(math_data["syncSubject"], "数学")
        self.assertEqual(math_data["syncYear"], "2025-2026")
        self.assertEqual(math_data["score"], 120)
        self.assertEqual(math_data["standardTotalScore"], 150)
        self.assertEqual(len(physics_data["papers"]), 1)
        self.assertEqual(physics_data["papers"][0]["subjectName"], "物理")
        self.assertEqual(physics_data["score"], 60)
        self.assertEqual(physics_data["standardTotalScore"], 100)

        # 作业报告归到 数学 / 2026-2027 / 作业报告
        self.assertTrue(any(p.endswith("report.md") for p in homework_2026))

        # 错题本按 学科 / 学年；无错题的试卷不生成目录
        error_math = [p for p in paths if p.startswith("错题本/数学/2025-2026/")]
        error_english = [p for p in paths if p.startswith("错题本/英语/2026-2027/")]
        self.assertTrue(error_math, paths)
        self.assertTrue(error_english, paths)
        self.assertTrue(any(p.endswith("paper.json") for p in error_math))
        self.assertTrue(any(p.endswith("paper.md") for p in error_english))
        self.assertFalse(any(p.startswith("错题本/物理/") for p in paths))
        self.assertFalse(any(p.startswith("错题本/语文/") for p in paths))

        # 顶层只有两大块 + 状态文件
        top = {p.split("/")[0] for p in paths}
        self.assertEqual(top, {"学情报告", "错题本", ".sync_state.json"})
        self.assertEqual(
            list(stats.subjects.keys()), ["语文", "数学", "英语", "物理"]
        )
        self.assertIn("数学", stats.summary())
        self.assertEqual(stats.subjects["数学"]["percent"], 100.0)

    def test_queries_all_years_without_filters(self):
        self.sync()
        self.assertGreaterEqual(len(self.report_client.list_calls), 4)
        expect_windows = sorted((y.begin_ms, y.end_ms) for y in self.years)
        for call in self.report_client.list_calls:
            self.assertEqual(call["report_type"], "exam")
            self.assertEqual(call["keyword"], "")
            self.assertEqual(call["subject"], "")
            self.assertEqual(sorted(call["year_bounds"]), expect_windows)
        self.assertEqual(
            {call["subject_code"] for call in self.report_client.list_calls},
            {"01", "02", "03", "05"},
        )
        self.assertEqual(
            sorted(self.report_client.homework_list_calls[-1]["year_bounds"]),
            sorted(expect_windows),
        )
        self.assertEqual(self.client.exams_calls[-1], [y.code for y in self.years])

    # ------------------------------------------------------------ 增量
    def test_second_run_is_noop(self):
        first = self.sync()
        self.assertEqual(first.reports_new, 5)
        # 记录首次之后各接口调用次数
        report_paper_calls = len(self.report_client.papers_calls)
        error_calls = len(self.client.error_book_calls)
        client_paper_calls = len(self.client.papers_calls)
        state_text = (self.root / ".sync_state.json").read_text(encoding="utf-8")
        snapshot = {p: (self.root / p).stat().st_mtime_ns for p in self.files()}

        second = self.sync()
        # 已完成的学科整体跳过，不重新抓取或计数
        self.assertEqual(second.reports_total, 0)
        self.assertEqual(second.reports_new, 0)
        self.assertEqual(second.reports_updated, 0)
        self.assertEqual(second.reports_unchanged, 0)
        self.assertEqual(second.errorbooks_total, 0)
        self.assertEqual(second.errorbooks_new, 0)
        self.assertEqual(second.errorbooks_updated, 0)
        self.assertEqual(second.errorbooks_unchanged, 0)
        self.assertEqual(second.errorbooks_empty, 0)
        self.assertEqual(second.reports_failed + second.errorbooks_failed, 0)
        self.assertEqual(
            {rec["status"] for rec in second.subjects.values()}, {"skipped"}
        )
        state0 = json.loads(state_text)
        self.assertEqual(
            {rec["status"] for rec in state0["subjects"].values()}, {"completed"}
        )
        # 没有重新抓取报告详情 / 错题本
        self.assertEqual(len(self.report_client.papers_calls), report_paper_calls)
        self.assertEqual(len(self.client.error_book_calls), error_calls)
        # 试卷列表仍然需要拉取用于枚举错题本（但不会重导）
        self.assertGreaterEqual(len(self.client.papers_calls), client_paper_calls)
        # 状态文件没有变化时不会重写，已有文件也不会被重写
        self.assertEqual(
            (self.root / ".sync_state.json").read_text(encoding="utf-8"), state_text
        )
        for rel, mtime in snapshot.items():
            if rel == ".sync_state.json":
                continue
            self.assertEqual((self.root / rel).stat().st_mtime_ns, mtime, rel)

    def test_changed_report_only_refetches_changed_item(self):
        self.sync()
        report_papers_before = list(self.report_client.papers_calls)
        # 修改第二场考试列表项（分数变化）→ 只应重跑这一条
        self.report_client.exam_items[1]["score"] = 95
        self.report_client.papers_map["e2a2b3c4d5e6f708"][0]["userScore"] = 96

        stats = self.sync()
        self.assertEqual(stats.reports_total, 1)
        self.assertEqual(stats.reports_updated, 1)
        self.assertEqual(stats.reports_unchanged, 0)
        self.assertEqual(stats.reports_new, 0)
        self.assertEqual(stats.reports_failed, 0)
        new_paper_calls = self.report_client.papers_calls[len(report_papers_before):]
        self.assertEqual(new_paper_calls, ["e2a2b3c4d5e6f708"])
        # 只有英语学科被选中；其错题本列表项没变，跳过
        self.assertEqual(stats.errorbooks_total, 1)
        self.assertEqual(stats.errorbooks_unchanged, 1)
        self.assertEqual(stats.errorbooks_updated, 0)
        self.assertEqual(stats.errorbooks_new, 0)

        # 学情报告 json 已更新；其他报告文件未改动
        updated = self.find("学情报告/英语/2026-2027/", "report.json")
        self.assertEqual(json.loads(updated.read_text(encoding="utf-8"))["score"], 96)

    def test_changed_errorbook_paper_only_refetches_that_paper(self):
        self.sync()
        error_calls_before = list(self.client.error_book_calls)
        # 修改数学试卷的元数据 → 只重跑这份试卷的错题本
        self.client.papers_map["e1a2b3c4d5e6f708"][0]["paperName"] = "数学试卷（修订）"
        stats = self.sync()
        self.assertEqual(stats.errorbooks_total, 1)
        self.assertEqual(stats.errorbooks_updated, 1)
        self.assertEqual(stats.errorbooks_unchanged, 0)
        self.assertEqual(stats.errorbooks_failed, 0)
        new_calls = self.client.error_book_calls[len(error_calls_before):]
        self.assertEqual(new_calls, [("e1a2b3c4d5e6f708", "p1000000001")])
        # 报告未变化，不重抓详情
        self.assertEqual(stats.reports_new + stats.reports_updated, 0)
        self.assertEqual(stats.reports_total, 2)
        self.assertEqual(stats.reports_unchanged, 2)

    def test_format_change_reexports_and_prunes_old_formats(self):
        self.sync(formats=("json", "md"))
        stats = self.sync(formats=("json",))
        # 格式变化触发全部重导
        self.assertEqual(stats.reports_updated, 5)
        self.assertEqual(stats.errorbooks_updated, 2)
        self.assertEqual(stats.errorbooks_empty, 2)
        paths = self.files()
        self.assertTrue(any(p.endswith("report.json") for p in paths))
        self.assertTrue(any(p.endswith("paper.json") for p in paths))
        self.assertFalse(any(p.endswith("report.md") for p in paths))
        self.assertFalse(any(p.endswith("paper.md") for p in paths))

    def test_missing_local_file_triggers_resync(self):
        self.sync()
        target = self.find("学情报告/数学/2025-2026/", "report.json")
        target.unlink()
        error_json = self.find("错题本/数学/2025-2026/", "paper.json")
        error_json.unlink()

        stats = self.sync()
        self.assertEqual(stats.reports_updated, 1)
        self.assertEqual(stats.reports_unchanged, 1)
        self.assertEqual(stats.reports_total, 2)
        self.assertEqual(stats.errorbooks_updated, 1)
        self.assertEqual(stats.errorbooks_unchanged, 0)
        self.assertEqual(stats.errorbooks_total, 1)
        self.assertTrue(target.is_file())
        self.assertTrue(error_json.is_file())

    # ------------------------------------------------------------ 错题本空数据 / 更新
    def test_errorbook_becoming_empty_removes_old_output(self):
        self.sync()
        old_folder = next((self.root / "错题本/英语/2026-2027").iterdir())
        self.assertTrue(old_folder.is_dir())
        # 让英语试卷的错题变空，同时改一下列表元数据让指纹变化
        self.client.errorbooks[("e2a2b3c4d5e6f708", "p2000000001")] = []
        self.client.exam_list[1]["examName"] = "高三联考（修订）"

        stats = self.sync()
        self.assertEqual(stats.errorbooks_total, 1)
        self.assertEqual(stats.errorbooks_empty, 1)  # 英语本次变为空
        self.assertEqual(stats.errorbooks_updated, 0)
        self.assertEqual(stats.errorbooks_unchanged, 0)
        self.assertEqual(stats.reports_unchanged, 1)
        self.assertFalse(old_folder.exists())
        self.assertFalse(any((self.root / "错题本/英语/2026-2027").iterdir()))
        state = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        entry = state["items"]["errorbook:e2a2b3c4d5e6f708:p2000000001"]
        self.assertEqual(entry["status"], "empty")
        self.assertEqual(entry["folder"], "")

    # ------------------------------------------------------------ 容错 / 恢复
    def test_corrupted_state_is_rebuilt(self):
        self.sync()
        state_file = self.root / ".sync_state.json"
        state_file.write_text("{not valid json", encoding="utf-8")
        stats = self.sync()
        self.assertEqual(stats.reports_new, 5)
        self.assertEqual(stats.errorbooks_new, 2)
        self.assertFalse(stats.errors)
        rebuilt = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(rebuilt["version"], 2)
        self.assertIn("report:exam:e1a2b3c4d5e6f708:数学", rebuilt["items"])
        self.assertIn("subjects", rebuilt)
        self.assertTrue(any("损坏" in line for line in self.logs))

    def test_failed_item_keeps_old_state_and_output(self):
        self.sync()
        old_report = self.find("学情报告/英语/2026-2027/", "report.json")
        old_text = old_report.read_text(encoding="utf-8")
        old_error = self.find("错题本/数学/2025-2026/", "paper.json")
        old_error_text = old_error.read_text(encoding="utf-8")
        state0 = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        old_error_fp = state0["items"][
            "errorbook:e1a2b3c4d5e6f708:p1000000001"
        ]["fingerprint"]

        # 触发变化，但让抓取失败
        self.report_client.exam_items[1]["score"] = 95
        self.report_client.papers_map["e2a2b3c4d5e6f708"][0]["userScore"] = 96
        self.report_client.fail_papers_for["e2a2b3c4d5e6f708"] = RuntimeError("模拟网络错误")
        self.client.papers_map["e1a2b3c4d5e6f708"][0]["paperName"] = "数学试卷（修订）"
        self.client.error_book_failures[("e1a2b3c4d5e6f708", "p1000000001")] = RuntimeError(
            "模拟接口错误"
        )

        stats = self.sync()
        self.assertEqual(stats.reports_failed, 1)
        self.assertEqual(stats.errorbooks_failed, 1)
        self.assertTrue(stats.errors)
        # 旧文件与旧状态都保留，下次还能重试
        self.assertEqual(old_report.read_text(encoding="utf-8"), old_text)
        self.assertEqual(old_error.read_text(encoding="utf-8"), old_error_text)
        state = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        self.assertEqual(
            state["items"]["errorbook:e1a2b3c4d5e6f708:p1000000001"]["fingerprint"],
            old_error_fp,
        )
        old_fp = state["items"]["report:exam:e2a2b3c4d5e6f708:英语"]["fingerprint"]

        # 恢复接口后再同步：只重试失败的两项
        del self.report_client.fail_papers_for["e2a2b3c4d5e6f708"]
        del self.client.error_book_failures[("e1a2b3c4d5e6f708", "p1000000001")]
        stats2 = self.sync()
        self.assertEqual(stats2.reports_failed, 0)
        self.assertEqual(stats2.errorbooks_failed, 0)
        self.assertEqual(stats2.reports_updated, 1)
        self.assertEqual(stats2.errorbooks_updated, 1)
        new_fp = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))[
            "items"
        ]["report:exam:e2a2b3c4d5e6f708:英语"]["fingerprint"]
        self.assertNotEqual(new_fp, old_fp)
        self.assertEqual(
            json.loads(old_report.read_text(encoding="utf-8"))["score"], 96
        )

    def test_auth_error_aborts_and_persists_progress(self):
        # 报告先同步成功，然后错题本接口抛 AuthError，已完成的进度必须写盘
        self.client.errorbooks[("e1a2b3c4d5e6f708", "p1000000001")] = AuthError(
            401, "登录失效"
        )
        with self.assertRaises(AuthError):
            self.sync()
        state = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        self.assertIn("report:exam:e1a2b3c4d5e6f708:数学", state["items"])
        self.assertTrue(any(p.startswith("学情报告/") for p in self.files()))

    def test_stop_callback_halts_and_saves_state(self):
        plan = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        calls = {"n": 0}

        def should_stop():
            calls["n"] += 1
            # 让第一份报告写完，第二份开始前全局停
            return calls["n"] > 2

        stats = self.sync(plan=plan, should_stop=should_stop)
        self.assertTrue(stats.stopped)
        state = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(state["items"]), 1)
        self.assertTrue(any(p.startswith("学情报告/") for p in self.files()))
        done = sum(int(rec["done"]) for rec in stats.subjects.values())
        self.assertLess(done, plan.total_tasks)
        self.assertTrue(
            any(rec["status"] == "aborted" for rec in stats.subjects.values())
        )

    def test_unsafe_state_paths_are_not_touched(self):
        self.sync()
        outside = self.root.parent / "不要删我.txt"
        outside.write_text("keep", encoding="utf-8")
        state_file = self.root / ".sync_state.json"
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["items"]["report:exam:e1a2b3c4d5e6f708:数学"]["outputs"] = [
            {"folder": "../不要删我.txt", "formats": ["json", "md"]}
        ]
        state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

        stats = self.sync()
        self.assertFalse(stats.errors, stats.errors)
        self.assertTrue(outside.exists())
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")

    def test_sync_reports_permission_fallback(self):
        # 根目录不可写时 resolve_root 会回退并写日志
        alt = Path(self._tmp.name) / "回退目录"
        alt.mkdir()
        client, report_client, _years = build_fixture()
        with patch("zx.sync.resolve_root", return_value=(alt, "模拟回退")):
            stats = sync_user_data(
                client,
                report_client,
                self.root,
                formats=("json",),
                log=self.logs.append,
            )
        self.assertEqual(Path(stats.root), alt)
        self.assertTrue((alt / "学情报告").is_dir())

    def test_progress_status_and_phase_logs_are_reported(self):
        progress = []
        status = []
        stats = self.sync(
            progress=lambda done, total: progress.append((done, total)),
            status=status.append,
        )
        self.assertEqual(stats.stopped, False)
        self.assertTrue(progress)
        dones = [done for done, _total in progress]
        self.assertEqual(dones, sorted(dones), "进度不应回退")
        self.assertEqual(progress[-1][0], progress[-1][1])
        self.assertEqual(
            progress[-1][1], stats.reports_total + stats.errorbooks_total
        )
        self.assertTrue(any(item.startswith("拉取考试报告列表：") for item in status))
        self.assertIn("拉取作业报告列表…", status)
        self.assertTrue(any("拉取考试报告列表" in line for line in self.logs))
        self.assertTrue(any("拉取作业报告列表" in line for line in self.logs))
        self.assertTrue(any("拉取考试列表（错题本）" in line for line in self.logs))
        self.assertTrue(any("开始同步学科：" in line for line in self.logs))
        self.assertTrue(any("错题本：" in line for line in self.logs))


class SyncConfigAndHelpersTestCase(unittest.TestCase):
    def test_normalize_formats(self):
        self.assertEqual(normalize_formats(None), ("json", "md"))
        self.assertEqual(normalize_formats([]), ("json", "md"))
        self.assertEqual(normalize_formats("md"), ("md",))
        self.assertEqual(
            normalize_formats(["PDF", "json", "json", "xls"]), ("pdf", "json")
        )

    def test_academic_year_boundary(self):
        # 8 月 1 日切学年（北京时间）
        self.assertEqual(academic_year_of_ms(make_ms(2026, 7, 31, 23)), "2025-2026")
        self.assertEqual(academic_year_of_ms(make_ms(2026, 8, 1, 0)), "2026-2027")
        self.assertEqual(academic_year_of_ms(0), "")
        self.assertEqual(academic_year_of_ms(None), "")

    def test_config_defaults(self):
        cfg = Config()
        self.assertEqual(cfg.sync_formats, ["json", "md"])
        self.assertTrue(str(cfg.sync_dir).endswith("sync"))
        cfg["sync_formats"] = ["pdf", "bogus"]
        self.assertEqual(cfg.sync_formats, ["pdf"])

    def test_config_roundtrip_sync_fields(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "zhixue_config.json"
            cfg = Config(path=path)
            cfg["sync_dir"] = str(Path(td) / "my_sync")
            cfg["sync_formats"] = ["md", "pdf"]
            cfg.save()
            loaded = Config.load(path)
            self.assertEqual(loaded.sync_formats, ["md", "pdf"])
            self.assertEqual(str(loaded.sync_dir), cfg["sync_dir"])

    def test_cmd_sync_passes_config_and_args(self):
        import zhixue_downloader as zd
        from zx.sync import SyncPlan

        class FakeStats:
            stopped = False
            errors = []

            def as_dict(self):
                return {"ok": True}

        with TemporaryDirectory() as td:
            cfg = Config({"token": "x", "sync_formats": ["json", "md"]})
            fake_client = SimpleNamespace(throttle=object())
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=None,
                full=True,
                json=True,
                json_raw=True,
                threads=3,
                subjects=None,
                yes=True,
            )
            fake_plan = SyncPlan(
                root=Path(args.root),
                formats=("json", "md"),
                years=[],
                subjects=[],
                errors=[],
            )
            with patch.object(zd, "ensure_client", return_value=fake_client), patch(
                "zx.report.ReportClient", return_value=object()
            ), patch(
                "zx.sync.build_sync_plan", return_value=fake_plan
            ) as plan_mocked, patch(
                "zx.sync.sync_user_data", return_value=FakeStats()
            ) as mocked:
                rc = zd.cmd_sync(cfg, args)
            self.assertEqual(rc, 0)
            self.assertTrue(plan_mocked.called)
            call = mocked.call_args
            self.assertIs(call.args[0], fake_client)
            self.assertEqual(str(call.args[2]), args.root)
            self.assertEqual(call.kwargs["formats"], ("json", "md"))
            self.assertTrue(call.kwargs["full"])
            self.assertEqual(call.kwargs["threads"], 3)
            self.assertIs(call.kwargs["plan"], fake_plan)
            self.assertEqual(call.kwargs["selected_subjects"], [])

        # 有错误时返回非零
        bad_stats = FakeStats()
        bad_stats.errors = ["boom"]
        with TemporaryDirectory() as td:
            cfg = Config({"token": "x"})
            fake_client = SimpleNamespace(throttle=object())
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=["md"],
                full=False,
                json=False,
                json_raw=False,
                threads=None,
                subjects=["数学"],
                yes=True,
            )
            fake_plan = SyncPlan(
                root=Path(args.root),
                formats=("md",),
                years=[],
                subjects=[
                    SubjectPlan(
                        name="数学",
                        code="02",
                        tasks=[
                            SimpleNamespace(
                                kind="report",
                                label="数学报告",
                                key="report:exam:e:数学",
                            )
                        ],
                    )
                ],
            )
            with patch.object(zd, "ensure_client", return_value=fake_client), patch(
                "zx.report.ReportClient", return_value=object()
            ), patch(
                "zx.sync.build_sync_plan", return_value=fake_plan
            ), patch("zx.sync.sync_user_data", return_value=bad_stats) as mocked2:
                self.assertEqual(zd.cmd_sync(cfg, args), 1)
            self.assertEqual(mocked2.call_args.kwargs["selected_subjects"], ["数学"])

    def test_cli_parser_sync(self):
        import zhixue_downloader as zd

        args = zd.build_parser().parse_args(
            [
                "sync",
                "--root",
                "D:/tmp/out",
                "--formats",
                "json",
                "md",
                "--full",
                "--subjects",
                "数学",
                "02",
                "--yes",
            ]
        )
        self.assertEqual(args.command, "sync")
        self.assertEqual(args.root, "D:/tmp/out")
        self.assertEqual(args.formats, ["json", "md"])
        self.assertTrue(args.full)
        self.assertEqual(args.subjects, ["数学", "02"])
        self.assertTrue(args.yes)

    def test_cmd_sync_noninteractive_cancels_without_yes(self):
        import zhixue_downloader as zd
        from zx.sync import SyncPlan

        with TemporaryDirectory() as td:
            cfg = Config({"token": "x"})
            fake_client = SimpleNamespace(throttle=object())
            args = SimpleNamespace(
                root=str(Path(td) / "out"),
                formats=None,
                full=False,
                json=False,
                json_raw=False,
                threads=None,
                subjects=None,
                yes=False,
            )
            fake_plan = SyncPlan(
                root=Path(args.root),
                formats=("json", "md"),
                years=[],
                subjects=[],
            )
            with patch.object(zd, "ensure_client", return_value=fake_client), patch(
                "zx.report.ReportClient", return_value=object()
            ), patch("zx.sync.build_sync_plan", return_value=fake_plan), patch.object(
                zd.sys, "stdin", None
            ), patch("zx.sync.sync_user_data") as sync_mocked:
                rc = zd.cmd_sync(cfg, args)
            self.assertEqual(rc, 0)
            self.assertFalse(sync_mocked.called)
        args2 = zd.build_parser().parse_args(["sync"])
        self.assertEqual(args2.command, "sync")
        self.assertIsNone(args2.root)
        self.assertFalse(args2.full)
        self.assertIsNone(args2.subjects)
        self.assertFalse(args2.yes)


class ReportTimeAndGuiRegressionTestCase(unittest.TestCase):
    """回归：学情报告列表混有「毫秒时间戳」与「日期字符串」时不能崩。"""

    def test_parse_time_accepts_date_strings(self):
        from zx.export import ms_to_text, parse_time_ms

        self.assertEqual(parse_time_ms("2026-09-13"), make_ms(2026, 9, 13, 0))
        self.assertEqual(parse_time_ms("2026-09-13 12:30"), make_ms(2026, 9, 13, 12) + 30 * 60 * 1000)
        self.assertEqual(parse_time_ms(make_ms(2026, 10, 1)), make_ms(2026, 10, 1))
        self.assertEqual(parse_time_ms(""), 0)
        self.assertEqual(ms_to_text("2026-09-13"), "2026-09-13 00:00")
        self.assertEqual(ms_to_text(make_ms(2026, 10, 1)), "2026-10-01 10:00")

    def test_cli_format_time_accepts_date_strings(self):
        import zhixue_downloader as zd

        self.assertTrue(zd.format_time("2026-09-13").startswith("2026-09-13"))
        self.assertNotEqual(zd.format_time(make_ms(2026, 10, 1)), "-")
        self.assertEqual(zd.format_time(""), "-")

    def test_report_sort_key_mixed_sources(self):
        from zx.gui import report_time_ms

        items = [
            {"_source": "exam", "examCreateDateTime": make_ms(2025, 11, 1)},
            {"_source": "homework", "generateTime": "2026-09-13"},
        ]
        ordered = sorted(items, key=report_time_ms, reverse=True)
        self.assertEqual(ordered[0]["_source"], "homework")
        self.assertEqual(ordered[1]["_source"], "exam")
        self.assertGreater(report_time_ms(items[1]), 0)

    def test_sync_tab_and_button_exist(self):
        import tkinter as tk

        try:
            from zx.gui import App

            with TemporaryDirectory() as td:
                cfg = Config(
                    {
                        "token": "",
                        "sync_dir": str(Path(td) / "sync"),
                        "sync_formats": ["json", "md"],
                    }
                )
                try:
                    app = App(cfg)
                except tk.TclError as exc:
                    self.skipTest(f"无图形环境：{exc}")
                try:
                    app.withdraw()
                    app.update_idletasks()
                    tabs = [
                        str(app.notebook.tab(tab, "text")).strip()
                        for tab in app.notebook.tabs()
                    ]
                    self.assertIn("数据同步", tabs)
                    self.assertTrue(app.btn_sync.winfo_exists())
                    self.assertTrue(app.btn_sync_top.winfo_exists())
                    self.assertEqual(str(app.sync_dir_var.get()), str(Path(td) / "sync"))
                    self.assertTrue(app.sync_json_var.get())
                    self.assertTrue(app.sync_md_var.get())
                    self.assertFalse(app.sync_pdf_var.get())
                finally:
                    app._stop = True
                    app.destroy()
        except ImportError as exc:
            self.skipTest(str(exc))

    def test_drain_queue_survives_bad_event(self):
        import tkinter as tk

        try:
            from zx.gui import App

            with TemporaryDirectory() as td:
                cfg = Config(
                    {
                        "token": "",
                        "sync_dir": str(Path(td) / "sync"),
                        "sync_formats": ["json", "md"],
                    }
                )
                try:
                    app = App(cfg)
                except tk.TclError as exc:
                    self.skipTest(f"无图形环境：{exc}")
                try:
                    app.withdraw()
                    app._stop = True
                    app._queue.put(("progress", None))
                    app._queue.put(("log", "队列仍然继续"))
                    app._drain_queue()
                    text = app.log_text.get("1.0", "end")
                    self.assertIn("界面消息处理异常", text)
                    self.assertIn("队列仍然继续", text)
                finally:
                    app._stop = True
                    app.destroy()
        except ImportError as exc:
            self.skipTest(str(exc))


class SyncScopeAndPerformanceTestCase(unittest.TestCase):
    """最近 3 学年范围、同步前确认提示、并行拉取与分页完整性。"""

    def test_resolve_years_keeps_latest_three(self):
        from zx.sync import _resolve_years

        client = FakeZhixueClient()
        client.years = [
            AcademicYear(f"{start}-{start + 1}", f"{start}-{start + 1} 学年", *bounds(start))
            for start in range(2017, 2027)
        ]
        years = _resolve_years(client, lambda *_: None)
        self.assertEqual(
            [year.code for year in years],
            ["2026-2027", "2025-2026", "2024-2025"],
        )

    def test_resolve_years_fallback_is_three_years(self):
        from zx.sync import _resolve_years, recent_year_codes

        client = FakeZhixueClient()
        client.academic_years_error = RuntimeError("接口不可用")
        years = _resolve_years(client, lambda *_: None)
        self.assertEqual([year.code for year in years], recent_year_codes())
        self.assertEqual(len(years), 3)

    def test_scope_text_contains_years_and_subjects(self):
        from zx.sync import recent_year_codes, sync_scope_text

        text = sync_scope_text()
        self.assertIn("最近 3 个学年", text)
        self.assertIn("全部学科", text)
        self.assertIn("数学", text)
        self.assertIn("物理", text)
        for code in recent_year_codes():
            self.assertIn(code, text)

    def test_sync_passes_only_three_year_windows(self):
        client = FakeZhixueClient()
        client.years = [
            AcademicYear(f"{start}-{start + 1}", f"{start}-{start + 1} 学年", *bounds(start))
            for start in range(2017, 2027)
        ]
        report_client = FakeReportClient()
        with TemporaryDirectory() as td:
            stats = sync_user_data(
                client, report_client, Path(td) / "sync", log=lambda *_: None
            )
        self.assertFalse(stats.errors, stats.errors)
        self.assertEqual(len(report_client.list_calls[0]["year_bounds"]), 3)
        self.assertEqual(len(report_client.homework_list_calls[0]["year_bounds"]), 3)
        self.assertEqual(len(client.exams_calls[0]), 3)
        self.assertEqual(
            client.exams_calls[0],
            ["2026-2027", "2025-2026", "2024-2025"],
        )

    def test_cli_parser_sync_yes_flag(self):
        import zhixue_downloader as zd

        args = zd.build_parser().parse_args(["sync", "--yes"])
        self.assertTrue(args.yes)
        self.assertFalse(zd.build_parser().parse_args(["sync"]).yes)

    def test_build_report_runs_independent_calls_concurrently(self):
        import threading
        import time

        from zx.report import build_report

        class SlowClient:
            def __init__(self):
                self.throttle = SimpleNamespace(concurrency=4)
                self.lock = threading.Lock()
                self.active = 0
                self.max_active = 0

            def _work(self):
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                time.sleep(0.05)
                with self.lock:
                    self.active -= 1

            def papers(self, exam_id):
                return {
                    "paperList": [
                        {
                            "paperId": "p1",
                            "subjectName": "数学",
                            "paperName": "数学卷",
                            "userScore": 100,
                            "standardScore": 150,
                            "showKnowledge": True,
                        },
                        {
                            "paperId": "p2",
                            "subjectName": "物理",
                            "paperName": "物理卷",
                            "userScore": 60,
                            "standardScore": 100,
                            "showKnowledge": False,
                        },
                    ]
                }

            def topics(self, exam_id, paper_id):
                self._work()
                return [
                    {
                        "topicNumber": 1,
                        "contentHtml": "<p>题干</p>",
                        "analysisHtml": "<p>解析</p>",
                    }
                ]

            def answer_info(self, exam_id, paper_id):
                self._work()
                return {1: {"sectionName": "单选", "difficult": "简单", "gradeAvgScore": 1.5}}

            def knowledge(self, exam_id, paper_id):
                self._work()
                return {"k": 1}

            def sheets(self, exam_id, paper_id):
                self._work()
                return ["https://img.example/a.png"]

        client = SlowClient()
        exam = {
            "examId": "e1",
            "examName": "测试考试",
            "examCreateDateTime": make_ms(2026, 10, 1),
            "_reportType": "exam",
        }
        report = build_report(client, exam, log=lambda *_: None)
        self.assertGreaterEqual(client.max_active, 2)
        self.assertEqual(len(report["papers"]), 2)
        math_paper, physics_paper = report["papers"]
        self.assertEqual(math_paper["topics"][0]["sectionName"], "单选")
        self.assertEqual(math_paper["knowledge"], {"k": 1})
        self.assertEqual(math_paper["sheets"], ["https://img.example/a.png"])
        self.assertEqual(physics_paper["knowledge"], {})
        self.assertTrue(physics_paper["sheets"])
        self.assertFalse(math_paper["analysisMissing"])

    def test_report_list_reads_past_old_30_page_cap(self):
        from zx.report import ReportClient
        from zx.throttle import Throttle

        class PagedExamClient(ReportClient):
            def __init__(self):
                super().__init__(
                    "token",
                    throttle=Throttle(min_delay=0, max_delay=0, concurrency=2, retries=0),
                )

            def call(self, path, **params):
                page = int(params.get("pageIndex") or 1)
                if path == "/getPageAllExamList":
                    if page <= 32:
                        return {
                            "examInfoList": [
                                {
                                    "examId": f"e{page}",
                                    "examName": f"考试{page}",
                                    "examCreateDateTime": page,
                                }
                            ],
                            "hasNextPage": page < 32,
                        }
                    return {"examInfoList": [], "hasNextPage": False}
                return {}

        client = PagedExamClient()
        items = client.list_reports(
            "exam",
            year_bounds=[bounds(2026)],
            progress=lambda *_: None,
        )
        self.assertEqual(len(items), 32)
        self.assertEqual({item["examId"] for item in items}, {f"e{i}" for i in range(1, 33)})

    def test_homework_list_does_not_stop_at_short_first_page(self):
        from zx.report import ReportClient
        from zx.throttle import Throttle

        class PagedHomeworkClient(ReportClient):
            def __init__(self):
                super().__init__(
                    "token",
                    throttle=Throttle(min_delay=0, max_delay=0, concurrency=2, retries=0),
                )

            def get(self, base, path, **params):
                page = int(params.get("curPage") or 1)
                if page == 1:
                    return [
                        {
                            "homeworkId": f"h{i}",
                            "homeworkName": f"作业{i}",
                            "generateTime": "2026-09-13",
                        }
                        for i in range(10)
                    ]
                if page == 2:
                    return [
                        {
                            "homeworkId": f"h{i}",
                            "homeworkName": f"作业{i}",
                            "generateTime": "2026-09-13",
                        }
                        for i in range(10, 20)
                    ]
                return []

        client = PagedHomeworkClient()
        items = client.homework_list(year_bounds=[bounds(2026)], progress=lambda *_: None)
        self.assertEqual(len(items), 20)

    def test_report_client_uses_thread_local_session(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from zx.report import ReportClient
        from zx.throttle import Throttle

        client = ReportClient(
            "token",
            throttle=Throttle(min_delay=0, max_delay=0, concurrency=2, retries=0),
        )
        main_session = client._http()
        barrier = threading.Barrier(2)

        def worker():
            session = client._http()
            barrier.wait(timeout=5)
            return session

        with ThreadPoolExecutor(max_workers=2) as pool:
            s1, s2 = list(pool.map(lambda _: worker(), range(2)))
        self.assertIsNot(s1, main_session)
        self.assertIsNot(s2, main_session)
        self.assertIsNot(s1, s2)

    def test_gui_sync_plan_ready_can_cancel_and_confirms_selection(self):
        import tkinter as tk

        try:
            from zx.gui import App

            with TemporaryDirectory() as td:
                root = Path(td) / "sync"
                cfg = Config(
                    {
                        "token": "",
                        "sync_dir": str(root),
                        "sync_formats": ["json", "md"],
                    }
                )
                try:
                    app = App(cfg)
                except tk.TclError as exc:
                    self.skipTest(f"无图形环境：{exc}")
                try:
                    app.withdraw()
                    client, reporter, _years = build_fixture()
                    plan = build_sync_plan(
                        client, reporter, root, ("json", "md")
                    )
                    app._ask_subject_selection = lambda _plan: None
                    app._on_sync_plan_ready(plan)
                    app._drain_queue()
                    self.assertEqual(app.sync_info_var.get(), "已取消同步")
                    self.assertIn("已取消同步", app.log_text.get("1.0", "end"))
                    app._busy = True
                    app._ask_subject_selection = lambda _plan: ["数学"]
                    app._on_sync_plan_ready(plan)
                    self.assertEqual(app._pending_sync[0], plan)
                    self.assertEqual(app._pending_sync[1], ["数学"])
                    app._pending_sync = None
                finally:
                    app._stop = True
                    app.destroy()
        except ImportError as exc:
            self.skipTest(str(exc))


class SubjectPlanFlowTestCase(unittest.TestCase):
    """实际列表生成范围、学科多选、分学科进度/中止/续传。"""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "sync"
        self.client, self.report_client, self.years = build_fixture()
        self.logs = []

    def tearDown(self):
        self._tmp.cleanup()

    def test_plan_lists_exact_subjects_years_and_counts(self):
        plan = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        self.assertEqual(
            [sp.name for sp in plan.subjects], ["语文", "数学", "英语", "物理"]
        )
        counts = {
            sp.name: (sp.report_count, sp.errorbook_count) for sp in plan.subjects
        }
        self.assertEqual(
            counts,
            {
                "语文": (1, 1),
                "数学": (2, 1),
                "英语": (1, 1),
                "物理": (1, 1),
            },
        )
        text = plan_text(plan)
        for code in ("2024-2025", "2025-2026", "2026-2027"):
            self.assertIn(code, text)
        self.assertIn("语文：学情报告 1 份，错题本 1 份", text)
        self.assertIn("数学：学情报告 2 份，错题本 1 份", text)
        self.assertIn("英语：学情报告 1 份，错题本 1 份", text)
        self.assertIn("物理：学情报告 1 份，错题本 1 份", text)
        self.assertNotIn("全部学科", text)
        self.assertEqual(plan.total_tasks, 9)

    def test_subject_progress_abort_and_resume_skips_completed(self):
        plan = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        events = []
        checks = {"数学": 0}

        def stop_subject(name):
            if name == "数学":
                checks["数学"] += 1
                return checks["数学"] >= 2
            return False

        stats = sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=("json", "md"),
            plan=plan,
            selected_subjects=["数学", "英语"],
            subject_progress=events.append,
            should_stop_subject=stop_subject,
            log=self.logs.append,
        )
        self.assertFalse(stats.stopped)
        math_rec = stats.subjects["数学"]
        english_rec = stats.subjects["英语"]
        self.assertEqual(math_rec["status"], "aborted")
        self.assertEqual(math_rec["done"], 1)
        self.assertEqual(math_rec["total"], 3)
        self.assertEqual(math_rec["percent"], 33.3)
        self.assertIn("已中止", math_rec["summary"])
        self.assertEqual(english_rec["status"], "completed")
        self.assertEqual(english_rec["done"], 2)
        self.assertEqual(english_rec["total"], 2)
        self.assertEqual(english_rec["percent"], 100.0)
        self.assertEqual(stats.reports_total, 3)
        self.assertEqual(stats.errorbooks_total, 2)
        self.assertEqual(stats.reports_new, 2)  # 数学 1 份报告 + 英语 1 份
        self.assertEqual(stats.errorbooks_new, 1)  # 仅英语执行了错题本

        math_running = [
            event
            for event in events
            if event["subject"] == "数学" and event["status"] == "running"
        ]
        self.assertTrue(math_running)
        self.assertEqual(math_running[0]["percent"], 0.0)
        self.assertIn("eta_text", math_running[0])
        self.assertTrue(
            any(
                event["status"] == "running"
                and event["done"] == 1
                and event["total"] == 3
                and event["percent"] == 33.3
                for event in events
                if event["subject"] == "数学"
            )
        )
        math_final = [
            event for event in events if event["subject"] == "数学"
        ][-1]
        self.assertEqual(math_final["status"], "aborted")
        self.assertEqual(math_final["eta_seconds"], 0.0)
        self.assertEqual(math_final["eta_text"], "0 秒")
        self.assertTrue(
            any(event["subject"] == "英语" and event["status"] == "completed" for event in events)
        )

        files = sorted(
            p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()
        )
        # 数学只完成了第一份考试报告；作业报告和错题本尚未写
        self.assertTrue(any(p.startswith("学情报告/数学/2025-2026/") for p in files))
        self.assertFalse(any(p.startswith("学情报告/数学/2026-2027/") for p in files))
        self.assertFalse(any(p.startswith("错题本/数学/") for p in files))
        # 英语完整完成
        self.assertTrue(any(p.startswith("学情报告/英语/") for p in files))
        self.assertTrue(any(p.startswith("错题本/英语/") for p in files))

        # 再次生成计划：已完成的英语跳过，数学标记已中止待继续
        plan2 = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        by_name = {sp.name: sp for sp in plan2.subjects}
        self.assertEqual(by_name["数学"].status, "aborted")
        self.assertIn("上次已中止", by_name["数学"].note)
        self.assertEqual(by_name["英语"].status, "completed")
        self.assertIn("自动跳过", by_name["英语"].note)
        self.assertEqual(by_name["语文"].status, "pending")
        self.assertEqual(select_subjects(plan2), ["语文", "数学", "物理"])
        self.assertEqual(select_subjects(plan2, ["02"]), ["数学"])
        self.assertEqual(select_subjects(plan2, ["英语"]), [])
        self.assertEqual(
            select_subjects(plan2, ["英语"], full=True), ["英语"]
        )

        # 只续传数学；英语保持跳过
        stats2 = sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=("json", "md"),
            plan=plan2,
            selected_subjects=["数学"],
            subject_progress=events.append,
            log=self.logs.append,
        )
        self.assertEqual(stats2.subjects["数学"]["status"], "completed")
        self.assertEqual(stats2.subjects["数学"]["done"], 3)
        self.assertEqual(stats2.subjects["英语"]["status"], "skipped")
        files2 = sorted(
            p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()
        )
        self.assertTrue(any(p.startswith("学情报告/数学/2026-2027/") for p in files2))
        self.assertTrue(any(p.startswith("错题本/数学/") for p in files2))
        state = json.loads((self.root / ".sync_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["subjects"]["数学"]["status"], "completed")
        self.assertEqual(state["subjects"]["英语"]["status"], "completed")

    def test_eta_estimate_and_format(self):
        self.assertIsNone(estimate_eta(10, 0, 5))
        self.assertEqual(estimate_eta(10, 2, 5), 15.0)
        self.assertEqual(estimate_eta(10, 5, 5), 0.0)
        self.assertEqual(format_eta(None), "计算中…")
        self.assertEqual(format_eta(0), "0 秒")
        self.assertEqual(format_eta(0.5), "<1 秒")
        self.assertEqual(format_eta(65), "1 分 05 秒")
        self.assertEqual(format_eta(3660), "1 小时 01 分")

    def test_gui_sync_row_progress_and_aborted_status(self):
        import tkinter as tk

        from zx.sync import SyncPlan

        try:
            from zx.gui import App
            from zx.sync import SubjectPlan

            with TemporaryDirectory() as td:
                cfg = Config(
                    {
                        "token": "",
                        "sync_dir": str(Path(td) / "sync"),
                        "sync_formats": ["json", "md"],
                    }
                )
                try:
                    app = App(cfg)
                except tk.TclError as exc:
                    self.skipTest(f"无图形环境：{exc}")
                try:
                    app.withdraw()
                    plan = SyncPlan(
                        root=Path(td) / "sync",
                        formats=("json", "md"),
                        years=[],
                        subjects=[
                            SubjectPlan(
                                name="数学",
                                code="02",
                                tasks=[
                                    SimpleNamespace(kind="report")
                                    for _ in range(3)
                                ],
                            )
                        ],
                    )
                    app._reset_sync_rows(plan, ["数学"])
                    app._update_sync_row(
                        {
                            "subject": "数学",
                            "status": "running",
                            "done": 1,
                            "total": 3,
                            "percent": 33.3,
                            "eta_text": "2 分 00 秒",
                            "summary": "数学：同步中（1/3，33%）",
                        }
                    )
                    row = app._sync_rows["数学"]
                    self.assertEqual(row["pct"].cget("text"), "33%")
                    self.assertEqual(row["count"].cget("text"), "1/3")
                    self.assertEqual(row["status"].cget("text"), "同步中")
                    self.assertIn("2 分 00 秒", row["eta"].cget("text"))
                    app._update_sync_row(
                        {
                            "subject": "数学",
                            "status": "aborted",
                            "done": 1,
                            "total": 3,
                            "percent": 33.3,
                            "summary": "数学：已中止（1/3，33%）",
                        }
                    )
                    self.assertEqual(row["status"].cget("text"), "已中止")
                    self.assertEqual(str(row["button"].cget("state")), "disabled")
                finally:
                    app._stop = True
                    app.destroy()
        except ImportError as exc:
            self.skipTest(str(exc))


class SyncFixesTestCase(unittest.TestCase):
    """缓存、失败重试、占位无主数据、管线版本与勾选默认值回归。"""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "sync"
        self.client, self.report_client, self.years = build_fixture()
        self.logs = []

    def tearDown(self):
        self._tmp.cleanup()

    def test_plan_cache_hit_refresh_and_json_roundtrip(self):
        original_fresh = build_sync_plan

        plan1 = original_fresh(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
            use_cache=True,
        )
        counts = (
            self.report_client.subjects_calls,
            len(self.report_client.list_calls),
            len(self.report_client.homework_list_calls),
            self.client.academic_years_calls,
            len(self.client.exams_calls),
            len(self.client.papers_calls),
        )
        plan2 = original_fresh(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
            use_cache=True,
        )
        self.assertEqual(
            [year.code for year in plan2.years],
            ["2026-2027", "2025-2026", "2024-2025"],
        )
        self.assertEqual(
            [task.key for sp in plan2.subjects for task in sp.tasks],
            [task.key for sp in plan1.subjects for task in sp.tasks],
        )
        self.assertEqual(
            (
                self.report_client.subjects_calls,
                len(self.report_client.list_calls),
                len(self.report_client.homework_list_calls),
                self.client.academic_years_calls,
                len(self.client.exams_calls),
                len(self.client.papers_calls),
            ),
            counts,
        )
        self.assertTrue((self.root / ".sync_plan_cache.json").is_file())

        original_fresh(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
            use_cache=True,
            refresh=True,
        )
        self.assertEqual(self.report_client.subjects_calls, counts[0] + 1)
        self.assertEqual(len(self.report_client.list_calls), counts[1] + 4)
        self.assertEqual(len(self.report_client.homework_list_calls), counts[2] + 1)
        self.assertEqual(self.client.academic_years_calls, counts[3] + 1)
        self.assertEqual(len(self.client.exams_calls), counts[4] + 1)
        self.assertEqual(len(self.client.papers_calls), counts[5] + 3)

    def test_failed_plan_cache_call_is_not_cached(self):
        from zx.sync import _PlanCache

        cache = _PlanCache.fresh(self.root, 600, lambda *_: None)
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("临时网络错误")
            return ["ok"]

        with self.assertRaises(RuntimeError):
            cache.call(("subjects",), flaky)
        self.assertEqual(cache.call(("subjects",), flaky), ["ok"])
        self.assertEqual(len(attempts), 2)
        cache.save()
        loaded = _PlanCache.load(self.root, 600, lambda *_: None)
        self.assertEqual(loaded.call(("subjects",), flaky), ["ok"])
        self.assertEqual(len(attempts), 2)

    def test_no_main_data_report_uses_task_subject_and_succeeds(self):
        from zx.api import ZhixueError
        from zx.sync import sync_user_data

        exam = self.client.exam_list[0]  # 高二上期中考试：数学 + 物理
        self.report_client.fail_papers_for[exam["examId"]] = ZhixueError(
            -1, "未知错误"
        )
        plan = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        stats = sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=("json", "md"),
            plan=plan,
            selected_subjects=["数学"],
            log=self.logs.append,
        )
        self.assertFalse(stats.errors, stats.errors)
        self.assertEqual(stats.subjects["数学"]["status"], "completed")
        self.assertEqual(stats.subjects["数学"]["failed"] if "failed" in stats.subjects["数学"] else 0, 0)
        reports = sorted(
            self.root.glob("学情报告/数学/**/考试报告/**/report.json"),
            key=lambda p: p.stat().st_mtime,
        )
        self.assertTrue(reports)
        payload = json.loads(reports[-1].read_text(encoding="utf-8"))
        self.assertEqual(payload.get("syncSubject"), "数学")
        self.assertEqual(len(payload["papers"]), 1)
        self.assertEqual(payload["papers"][0].get("subjectName"), "数学")

    def test_pipeline_version_change_forces_reexport(self):
        from zx.sync import PIPELINE_VERSION, sync_user_data

        first = sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=("json", "md"),
            selected_subjects=["英语"],
            log=self.logs.append,
        )
        self.assertFalse(first.errors, first.errors)
        self.assertEqual(first.subjects["英语"]["status"], "completed")
        self.assertEqual(first.reports_new, 1)
        self.assertEqual(first.errorbooks_new, 1)

        state_path = self.root / ".sync_state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for rec in state["items"].values():
            rec["pipeline"] = 0
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

        plan = build_sync_plan(
            self.client,
            self.report_client,
            self.root,
            ("json", "md"),
            log=self.logs.append,
        )
        by_name = {sp.name: sp for sp in plan.subjects}
        self.assertEqual(by_name["英语"].status, "pending")
        self.assertIn("本地文件不完整", by_name["英语"].note)

        second = sync_user_data(
            self.client,
            self.report_client,
            self.root,
            formats=("json", "md"),
            plan=plan,
            selected_subjects=["英语"],
            log=self.logs.append,
        )
        self.assertFalse(second.errors, second.errors)
        self.assertEqual(second.reports_updated, 1)
        self.assertEqual(second.errorbooks_updated, 1)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(
            all(rec.get("pipeline") == PIPELINE_VERSION for rec in saved["items"].values())
        )

    def test_subject_picker_rows_default_unchecked_and_disable_completed(self):
        from zx.sync import subject_picker_rows

        plan = SyncPlan(
            root=self.root,
            formats=("json", "md"),
            years=[],
            subjects=[
                SubjectPlan(name="数学", code="02", status="completed"),
                SubjectPlan(name="物理", code="05", status="pending", note="有新数据"),
            ],
        )
        self.assertEqual(
            subject_picker_rows(plan),
            [("数学", False, False), ("物理", True, False)],
        )

    def test_cli_parser_sync_refresh_flag(self):
        import zhixue_downloader as zd

        args = zd.build_parser().parse_args(["sync", "--refresh"])
        self.assertTrue(args.refresh)
        self.assertFalse(zd.build_parser().parse_args(["sync"]).refresh)

    def test_sync_shares_one_image_downloader_across_tasks(self):
        import zx.sync as sync_mod

        used = []
        original_report = sync_mod.export_report
        original_homework = sync_mod.export_homework
        original_paper = sync_mod.export_paper

        def spy_report(*args, **kwargs):
            used.append(kwargs.get("downloader"))
            return original_report(*args, **kwargs)

        def spy_homework(*args, **kwargs):
            used.append(kwargs.get("downloader"))
            return original_homework(*args, **kwargs)

        def spy_paper(*args, **kwargs):
            used.append(args[4])
            return original_paper(*args, **kwargs)

        with patch.object(sync_mod, "export_report", side_effect=spy_report), patch.object(
            sync_mod, "export_homework", side_effect=spy_homework
        ), patch.object(sync_mod, "export_paper", side_effect=spy_paper):
            stats = sync_user_data(
                self.client,
                self.report_client,
                self.root,
                formats=("json", "md"),
                log=self.logs.append,
            )
        self.assertFalse(stats.errors, stats.errors)
        self.assertGreaterEqual(len(used), 6)
        self.assertIsNotNone(used[0])
        self.assertTrue(all(item is used[0] for item in used))


if __name__ == "__main__":
    unittest.main()
