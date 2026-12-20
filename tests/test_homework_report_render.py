"""作业报告逐题内容回归：年级优秀作文、原卷/标注图、题目/答案/解析/知识点。"""

from __future__ import annotations

import copy
import json
import unittest


def _report(topics=None, **extra):
    report = {
        "homework": {"homeworkName": "测试作业", "subjectName": "化学"},
        "info": {"title": "测试作业"},
        "detail": {"subjectName": "化学", "scoreMode": "2"},
        "kind": "auto",
        "topics": topics or [],
    }
    report.update(extra)
    return report


class ExcellentEssayTestCase(unittest.TestCase):
    def test_prefers_first_nonempty_grade_essay(self):
        from zx.homework_report import _grade_excellent_essay

        analysis = {
            "reportExcellentStudentIds": {
                "studentExcellentInfoList": [
                    {"ocr": "   ", "studentName": "占位"},
                    {
                        "ocr": "Grade essay body",
                        "studentName": "邹可欣",
                        "className": "4班",
                        "classId": "class-4",
                        "answerImageUrl": '["https://img.example/essay.jpg"]',
                    },
                    {"ocr": "Second essay", "studentName": "第二名"},
                ],
                "studentScoreInfoList": [{"ocr": "High score essay"}],
            }
        }
        essay = _grade_excellent_essay(analysis, "class-2")
        self.assertEqual(essay["content"], "Grade essay body")
        self.assertEqual(essay["student_name"], "邹可欣")
        self.assertEqual(essay["class_name"], "4班")
        self.assertFalse(essay["is_current_class"])
        self.assertEqual(essay["images"], ["https://img.example/essay.jpg"])

    def test_falls_back_to_score_list_and_recognizes_current_class(self):
        from zx.homework_report import _grade_excellent_essay

        analysis = {
            "reportExcellentStudentIds": {
                "studentExcellentInfoList": [{"ocr": ""}],
                "studentScoreInfoList": [
                    {"ocr": "", "studentName": "空占位"},
                    {"ocr": "High score essay", "studentName": "本班同学", "classId": 102},
                ],
            }
        }
        essay = _grade_excellent_essay(analysis, "102")
        self.assertEqual(essay["content"], "High score essay")
        self.assertTrue(essay["is_current_class"])

    def test_missing_or_malformed_pool_is_empty(self):
        from zx.homework_report import _grade_excellent_essay

        self.assertEqual(_grade_excellent_essay(None), {})
        self.assertEqual(_grade_excellent_essay({"reportExcellentStudentIds": "not-json"}), {})
        self.assertEqual(_grade_excellent_essay({"reportExcellentStudentIds": []}), {})
        self.assertEqual(
            _grade_excellent_essay(
                {"reportExcellentStudentIds": {"studentScoreInfoList": [{"ocr": None}]}}
            ),
            {},
        )

    def test_tabs_and_markdown_include_essay_also_for_legacy_saved_tabs(self):
        from zx.homework_report import build_composition_tabs, render_homework_markdown

        analysis = {
            "writingAnalysisStu": {"imageAnswerToOCR": "My own essay"},
            "reportExcellentStudentIds": {
                "studentExcellentInfoList": [],
                "studentScoreInfoList": [
                    {
                        "ocr": "Dear Jack,\n\nGrade essay body.",
                        "studentName": "邹可欣",
                        "className": "4班",
                        "classId": "class-4",
                    }
                ],
            },
        }
        tabs = build_composition_tabs(analysis, "class-2")
        self.assertEqual(
            tabs["original"]["grade_excellent_essay"]["content"],
            "Dear Jack,\n\nGrade essay body.",
        )
        report = _report(
            kind="writing", composition_analysis=analysis, composition_tabs=tabs
        )
        report["detail"]["subjectName"] = "英语"
        md, _ = render_homework_markdown(report)
        self.assertIn("#### 年级优秀作文", md)
        self.assertIn("Grade essay body.", md)
        self.assertIn("——（4班邹可欣）", md)

        # 修复前保存的报告：composition_tabs 已经存在，但没有新增字段；原始响应仍在。
        legacy_tabs = copy.deepcopy(tabs)
        legacy_tabs["original"].pop("grade_excellent_essay")
        legacy = copy.deepcopy(report)
        legacy["composition_tabs"] = legacy_tabs
        md_legacy, _ = render_homework_markdown(legacy)
        self.assertIn("#### 年级优秀作文", md_legacy)
        self.assertIn("Dear Jack,", md_legacy)
        self.assertIn("——（4班邹可欣）", md_legacy)

    def test_same_class_omits_class_name_and_no_essay_adds_no_heading(self):
        from zx.homework_report import render_homework_markdown

        base = {"writingAnalysisStu": {"imageAnswerToOCR": "My essay"}}
        report = _report(
            kind="writing",
            composition_analysis=base,
            composition_tabs={"original": {"ocr": "My essay", "grade_excellent_essay": {
                "content": "Same class essay",
                "student_name": "小明",
                "class_name": "2班",
                "is_current_class": True,
            }}},
        )
        md, _ = render_homework_markdown(report)
        self.assertIn("——（小明）", md)
        self.assertNotIn("（2班小明）", md)

        empty = _report(kind="writing", composition_analysis=base)
        md_empty, _ = render_homework_markdown(empty)
        self.assertNotIn("年级优秀作文", md_empty)


class AnswerFormatTestCase(unittest.TestCase):
    def test_plain_formula_is_wrapped_without_touching_plain_letters(self):
        from zx.homework_report import _answer_to_markdown

        raw = json.dumps([{"value": "CH_{3}Cl"}, {"value": "A"}], ensure_ascii=False)
        self.assertEqual(_answer_to_markdown(raw, []), "$CH_{3}Cl$\n\nA")
        self.assertEqual(_answer_to_markdown('[{"value": ""}]', []), "")
        self.assertEqual(_answer_to_markdown("null", []), "")

    def test_raw_latex_multiline_and_correct_answer_list(self):
        from zx.homework_report import _answer_to_markdown

        raw = "(1)5m/s\n(2)5s\n(3)\\frac{7}{3}c"
        out = _answer_to_markdown(raw, [])
        self.assertIn("$(1)5m/s$", out)
        self.assertIn("$(3)\\frac{7}{3}c$", out)

        choices = '[{"value":"B"},{"value":"C"}]'
        self.assertEqual(_answer_to_markdown(choices, []), "B\n\nC")

    def test_html_formula_becomes_markdown_not_image(self):
        from zx.homework_report import _answer_to_markdown

        raw = (
            '<img class="Wirisformula" data-latex="%5Cfrac%7B1%7D%7B2%7D" '
            'src="https://www.zhixue.com/gxhFormulaService/api/latex/toPng?x" /><br />'
            '<img class="Wirisformula" data-latex="%5Csqrt%7B2%7D" src="https://example/y" />'
        )
        out = _answer_to_markdown(raw, [])
        self.assertIn("$\\frac{1}{2}$", out)
        self.assertIn("$\\sqrt{2}$", out)
        self.assertNotIn("<img", out)


class TopicSectionTestCase(unittest.TestCase):
    def _rich_topic(self, no, mine, status="2"):
        dto = {
            "topicId": "same-reading-material#1++",
            "categoryName": "现代文阅读",
            "topicContent": "<p>阅读下面材料并回答。</p>",
            "topicAnswer": "<p>【小题1】B<br/>【小题2】景物描写的作用。</p>",
            "topicAnalysis": "<p>结合上下文分析。</p>",
            "knowledgeNameList": ["情节", "人物", "情节"],
            "answer": "[]",
        }
        return {
            "topicNo": no,
            "myAnswer": mine,
            "scoreStatus": status,
            "scoreMode": "1",
            "topicDTO": dto,
        }

    def test_hand_graded_rich_text_group_keeps_question_answers_analysis_knowledge(self):
        from zx.homework_report import render_homework_markdown

        topics = [self._rich_topic("1-1", "B"), self._rich_topic("1-2", "C")]
        report = _report(topics)
        report["kind"] = "paper"
        report["detail"]["answerSheetImageList"] = ["https://img.example/sheet.jpg"]
        md, images = render_homework_markdown(report)
        self.assertIn("### 第 1 组 · 题号 1-1–1-2（2 小题） · 现代文阅读", md)
        self.assertEqual(md.count("阅读下面材料并回答。"), 1)
        self.assertIn("**题目**", md)
        self.assertIn("**参考答案**", md)
        self.assertIn("【小题2】景物描写的作用。", md)
        self.assertIn("**题目解析**", md)
        self.assertIn("结合上下文分析。", md)
        self.assertIn("**知识点**：情节、人物", md)
        self.assertEqual(md.count("## 作答原卷"), 1)
        self.assertEqual(md.count("https://img.example/sheet.jpg"), 1)
        self.assertEqual(images, ["https://img.example/sheet.jpg"])

    def test_auto_answer_sheet_pages_are_gallery_deduplicated_but_each_answer_kept(self):
        from zx.homework_report import render_homework_markdown

        topics = []
        answers = ["被亲切地称为", "推荐信", "产量", "转折", "$对\\cdots 有感情喜爱$", "扭转"]
        for i, answer in enumerate(answers, start=1):
            topics.append({
                "topicNo": f"1-{i}",
                "myAnswer": f"我的作答{i}",
                "scoreStatus": "2",
                "studentScore": 1,
                "standardScore": 1,
                "attachments": [{
                    "path": "https://img.example/scan/original.jpg?x-oss-process=crop,i=1",
                    "extensionName": "jpg",
                }],
                "topicDTO": {
                    "topicId": "feedback-page#1++",
                    "categoryName": "单词语法填空",
                    "answer": json.dumps([{"value": answer}], ensure_ascii=False),
                    "topicImageList": ["https://img.example/template.jpg?x-oss-process=crop,i=1"],
                },
            })
        md, images = render_homework_markdown(_report(topics))
        self.assertIn("## 作答原卷", md)
        self.assertIn("## 答案原卷（平台标注图）", md)
        self.assertEqual(md.count("### 第 1 组 · 题号 1-1–1-6（6 小题）"), 1)
        # 整页扫描图只在顶部按页展示一次；同页几十个小问不会重复贴几十次。
        self.assertEqual(md.count("https://img.example/scan/original.jpg"), 1)
        self.assertEqual(md.count("https://img.example/template.jpg"), 1)
        self.assertEqual(md.count("![作答原卷第1页]"), 1)
        self.assertEqual(md.count("![答案原卷第1页]"), 1)
        self.assertNotIn("**题目原图（平台标注）**", md)
        self.assertNotIn("**我的作答原图**", md)
        self.assertEqual(len(images), 2)
        self.assertIn("**各小题作答与参考答案**", md)
        for i, answer in enumerate(answers, start=1):
            self.assertIn(
                f"- **1-{i}**　我的答案：我的作答{i}　｜　状态：正确　｜　参考答案：{answer}",
                md,
            )

    def test_physics_subquestions_keep_cropped_images_each_answer_and_shared_reference(self):
        from zx.homework_report import render_homework_markdown

        reference = (
            "(1)\\frac{mgR}{B^{2}e^{2}}\n(2)\\frac{qR}{BL}\n"
            "(3)\\frac{mR}{B^{2}L^{2}}+\\frac{qBL}{mg}"
        )
        topics = []
        for i in range(1, 4):
            topics.append({
                "topicNo": f"13-{i}",
                "myAnswer": "-",
                "scoreStatus": "2" if i != 2 else "1",
                "studentScore": 0,
                "standardScore": 1,
                "attachments": [{
                    "path": "https://img.example/scan/answer-crop.jpg?x=1",
                    "extensionName": "jpg",
                }],
                "topicDTO": {
                    "topicId": "physics-13#1++",
                    "categoryName": "简答题",
                    "answer": json.dumps([{"value": reference}], ensure_ascii=False),
                    "topicImageList": ["https://img.example/template/question-crop.jpg?x=1"],
                },
            })
        md, images = render_homework_markdown(_report(topics))
        # 3 个小问共用同一张裁图并不是整页卷：不提升为顶部图册，也不按小问重复贴图。
        self.assertNotIn("## 作答原卷", md)
        self.assertNotIn("## 答案原卷", md)
        self.assertIn("**题目原图（平台标注）**", md)
        self.assertIn("**我的作答原图**", md)
        self.assertEqual(md.count("https://img.example/scan/answer-crop.jpg"), 1)
        self.assertEqual(md.count("https://img.example/template/question-crop.jpg"), 1)
        self.assertEqual(len(images), 2)
        self.assertIn("**各小题作答**", md)
        self.assertEqual(md.count("**参考答案**"), 1)
        self.assertIn("- **13-1**　我的答案：-　｜　状态：正确", md)
        self.assertIn("- **13-2**　我的答案：-　｜　状态：错误", md)
        self.assertIn("- **13-3**　我的答案：-　｜　状态：正确", md)
        self.assertEqual(md.count("$(1)\\frac{mgR}{B^{2}e^{2}}$"), 1)


class StructuredReportTestCase(unittest.TestCase):
    """report.json 里除 Markdown 外还须有可直接读取的题目/作答/答案/解析/原卷字段。"""

    def test_rich_report_has_structured_question_answer_analysis_and_sheet(self):
        from zx.homework_report import build_homework_structured

        topic = {
            "topicNo": "1-2",
            "questionId": "q-102",
            "myAnswer": "C",
            "scoreStatus": "2",
            "studentScore": "3.0",
            "standardScore": 4,
            "isObjective": "False",
            "topicDTO": {
                "topicId": "reading-1#1++",
                "categoryName": "现代文阅读",
                "topicContent": "<p>阅读下面材料并回答。</p>",
                "topicAnswer": (
                    '<p><strong>答案</strong>：由 <img class="Wirisformula" '
                    'data-latex="%5Cfrac%7B1%7D%7B2%7D" src="https://example/formula?x" /> 可得。</p>'
                ),
                "topicAnalysis": "<p>结合上下文<span>分析</span>。</p>",
                "knowledgeNameList": ["情节", "人物", "情节"],
                "answer": "[]",
            },
        }
        report = _report([topic], kind="paper")
        report["detail"]["answerSheetImageList"] = ["https://img.example/sheet.jpg?x-sig=abc"]

        structured = build_homework_structured(report)
        self.assertNotIn("questions", report)  # 纯函数，不修改入参
        self.assertEqual(structured["schema_version"], 2)
        self.assertEqual(len(structured["questions"]), 1)
        q = structured["questions"][0]
        self.assertEqual(q["index"], 1)
        self.assertEqual(q["number"], "1-2")
        self.assertEqual(q["question_id"], "q-102")
        self.assertEqual(q["topic_id"], "reading-1#1++")
        self.assertEqual(q["question_type"], "现代文阅读")
        self.assertFalse(q["is_objective"])
        self.assertEqual(q["status"], "correct")
        self.assertEqual(q["status_label"], "正确")
        self.assertEqual(q["score"], {"student": 3.0, "standard": 4.0})
        fields = q["effective"]
        self.assertEqual([k["name"] for k in fields["knowledge_points"]], ["情节", "人物"])
        self.assertEqual(q["original"], fields)
        self.assertEqual((q["group_index"], q["group_size"]), (1, 1))

        self.assertEqual(fields["question"]["text"], "阅读下面材料并回答。")
        self.assertIn("阅读下面材料并回答。", fields["question"]["markdown"])
        self.assertEqual(fields["my_answer"], {"text": "C", "markdown": "C", "images": []})
        # Markdown 可交给公式渲染器；纯文本可直接检索且不夹带 HTML / Waris 占位图。
        self.assertIn("$\\frac{1}{2}$", fields["reference_answer"]["markdown"])
        self.assertIn("$\\frac{1}{2}$", fields["reference_answer"]["text"])
        self.assertIn("答案：由", fields["reference_answer"]["text"])
        self.assertNotIn("<img", fields["reference_answer"]["text"])
        self.assertNotIn("<strong>", fields["reference_answer"]["text"])
        self.assertEqual(fields["analysis"]["text"], "结合上下文分析。")
        self.assertEqual(
            structured["original_papers"],
            {
                "answer_sheets": ["https://img.example/sheet.jpg?x-sig=abc"],
                "student_answer_pages": [],
                "marked_answer_pages": [],
            },
        )

    def test_physics_subquestions_keep_fields_images_and_plain_formula_answers(self):
        from zx.homework_report import build_homework_structured

        reference = (
            "(1)\\frac{mgR}{B^{2}e^{2}}\n(2)\\frac{qR}{BL}\n"
            "(3)\\frac{mR}{B^{2}L^{2}}+\\frac{qBL}{mg}"
        )
        topics = []
        for i in range(1, 4):
            topics.append({
                "topicNo": f"13-{i}",
                "myAnswer": "-",
                "scoreStatus": "2" if i != 2 else "1",
                "studentScore": 0,
                "standardScore": 1,
                "attachments": [{
                    "path": "https://img.example/scan/answer-crop.jpg?x-oss-process=image/crop,i=1",
                    "extensionName": "jpg?x-oss-process=image/crop,i=1",
                }],
                "topicDTO": {
                    "topicId": "physics-13#1++",
                    "categoryName": "简答题",
                    "answer": json.dumps([{"value": reference}], ensure_ascii=False),
                    "topicImageList": ["https://img.example/template/question-crop.jpg?x=1"],
                },
            })
        structured = build_homework_structured(_report(topics))
        questions = structured["questions"]
        self.assertEqual(len(questions), 3)
        self.assertEqual([q["number"] for q in questions], ["13-1", "13-2", "13-3"])
        self.assertEqual([q["status"] for q in questions], ["correct", "wrong", "correct"])
        self.assertEqual([q["status_label"] for q in questions], ["正确", "错误", "正确"])
        self.assertEqual([q["score"] for q in questions], [
            {"student": 0.0, "standard": 1.0},
            {"student": 0.0, "standard": 1.0},
            {"student": 0.0, "standard": 1.0},
        ])
        for q in questions:
            self.assertEqual((q["group_index"], q["group_size"]), (1, 3))
            fields = q["effective"]
            self.assertEqual(fields["my_answer"]["text"], "-")
            self.assertEqual(fields["my_answer"]["images"], [
                "https://img.example/scan/answer-crop.jpg?x-oss-process=image/crop,i=1"
            ])
            self.assertEqual(fields["question"]["images"], [
                "https://img.example/template/question-crop.jpg?x=1"
            ])
            self.assertIn("$(1)\\frac{mgR}{B^{2}e^{2}}$", fields["reference_answer"]["markdown"])
            self.assertIn("\\frac{qR}{BL}", fields["reference_answer"]["text"])
            self.assertEqual(fields["analysis"], {"text": "", "markdown": "", "images": []})
        # 3 个小问共用裁图不是整页原卷，不应误收进 original_papers。
        self.assertEqual(structured["original_papers"]["student_answer_pages"], [])
        self.assertEqual(structured["original_papers"]["marked_answer_pages"], [])

    def test_english_auto_page_group_keeps_structs_and_localized_legacy_export(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        from zx.export import ExportOptions
        from zx.homework_report import (
            build_homework_structured,
            export_homework,
            render_homework_markdown,
        )

        original = "https://img.example/scan/original.jpg?x-oss-process=image/crop,i=1"
        marked = "https://img.example/scan/template.jpg?x-oss-process=image/crop,i=1"
        topics = []
        for i in range(1, 7):
            topics.append({
                "topicNo": f"1-{i}",
                "myAnswer": f"我的作答{i}",
                "scoreStatus": "2",
                "studentScore": 1,
                "standardScore": 1,
                "attachments": [{
                    "path": original,
                    # 真实 gece 响应：扩展名后面还拼着 OSS 处理参数。
                    "extensionName": "jpg?x-oss-process=image/crop,i=1",
                }],
                "topicDTO": {
                    "topicId": "feedback-page#1++",
                    "categoryName": "单词语法填空",
                    "answer": json.dumps([{"value": f"答案{i}"}], ensure_ascii=False),
                    "topicImageList": [marked],
                },
            })
        report = _report(topics, kind="auto")
        report["homework"].update({
            "homeworkName": "英语同步作业",
            "subjectName": "英语",
            "generateTime": 1797293000000,
        })
        report["detail"]["subjectName"] = "英语"

        md, images = render_homework_markdown(report)
        self.assertEqual(images, [original, marked])
        self.assertIn("![作答原卷第1页]", md)
        self.assertIn("![答案原卷第1页]", md)

        structured = build_homework_structured(report)
        self.assertEqual(len(structured["questions"]), 6)
        for i, q in enumerate(structured["questions"], start=1):
            self.assertEqual(q["number"], f"1-{i}")
            self.assertEqual((q["group_index"], q["group_size"]), (1, 6))
            fields = q["effective"]
            self.assertEqual(fields["my_answer"]["text"], f"我的作答{i}")
            self.assertEqual(fields["my_answer"]["images"], [original])
            self.assertEqual(fields["question"]["images"], [marked])
            self.assertEqual(fields["reference_answer"]["text"], f"答案{i}")
            self.assertEqual(fields["analysis"]["text"], "")
            self.assertEqual(fields["knowledge_points"], [])
        self.assertEqual(structured["original_papers"]["student_answer_pages"], [original])
        self.assertEqual(structured["original_papers"]["marked_answer_pages"], [marked])
        self.assertEqual(structured["original_papers"]["answer_sheets"], [])

        # 模拟修复前已保存到磁盘的旧报告：没有 questions/original_papers。
        # 重新导出时应从原始题目字段补全，并把结构化字段里的图片也本地化。
        class StubDownloader:
            failed = []

            def download(self, urls, assets):
                mapping = {}
                for index, url in enumerate(urls, start=1):
                    path = assets / f"img_{index:03d}.jpg"
                    path.write_bytes(b"stub")
                    mapping[url] = path
                return mapping

        with TemporaryDirectory() as tmp:
            target, _ = export_homework(
                report,
                tmp,
                ExportOptions(tree=False, formats=("json", "md"), images=True),
                downloader=StubDownloader(),
            )
            saved = json.loads((target / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], 2)
            self.assertEqual(len(saved["questions"]), 6)
            first = saved["questions"][0]
            fields = first["effective"]
            self.assertEqual(first["number"], "1-1")
            self.assertEqual(fields["my_answer"]["text"], "我的作答1")
            self.assertTrue(fields["my_answer"]["images"][0].startswith("paper.assets/"))
            self.assertTrue(fields["question"]["images"][0].startswith("paper.assets/"))
            self.assertEqual(fields["reference_answer"]["text"], "答案1")
            # 原始字段也随导出本地化，但用于判断平台是否更新的哈希仍是原始 URL 阶段的值。
            self.assertTrue(first["original"]["question"]["images"][0].startswith("paper.assets/"))
            self.assertEqual(
                first["original_sha256"]["question"],
                structured["questions"][0]["original_sha256"]["question"],
            )
            papers = saved["original_papers"]
            self.assertEqual(len(papers["student_answer_pages"]), 1)
            self.assertEqual(len(papers["marked_answer_pages"]), 1)
            self.assertNotEqual(
                papers["student_answer_pages"], papers["marked_answer_pages"]
            )
            for path in papers["student_answer_pages"] + papers["marked_answer_pages"]:
                self.assertTrue(path.startswith("paper.assets/"))
            self.assertIn("![作答原卷第1页](paper.assets/", saved["markdown"])
            self.assertIn("![答案原卷第1页](paper.assets/", saved["markdown"])

    def test_missing_dto_fields_keep_uniform_empty_structures_and_statuses(self):
        from zx.homework_report import build_homework_structured

        topics = [
            {"topicNo": "9", "myAnswer": "null", "scoreStatus": "0", "topicDTO": {}},
            {"topicNo": "10", "myAnswer": "", "scoreStatus": "5", "topicDTO": {"answer": "null"}},
            {"topicNo": "11", "myAnswer": "B", "scoreStatus": "3", "topicDTO": {}},
        ]
        structured = build_homework_structured(_report(topics))
        self.assertEqual(structured["schema_version"], 2)
        self.assertEqual(
            [q["status"] for q in structured["questions"]],
            ["unsubmitted", "ungraded", "partial"],
        )
        self.assertEqual(
            [q["status_label"] for q in structured["questions"]],
            ["未交", "未批", "半对"],
        )
        for index, q in enumerate(structured["questions"]):
            fields = q["effective"]
            for key in ("question", "my_answer", "reference_answer", "analysis"):
                if key != "my_answer":
                    self.assertEqual(fields[key], {"text": "", "markdown": "", "images": []})
            expected_mine = "" if index == 0 else ("B" if index == 2 else "")
            self.assertEqual(fields["my_answer"], {"text": expected_mine, "markdown": expected_mine, "images": []})
            self.assertEqual(q["score"], {"student": None, "standard": None})
            self.assertEqual(fields["knowledge_points"], [])
            self.assertEqual(q["question_id"], "")
        self.assertEqual(structured["original_papers"], {
            "answer_sheets": [],
            "student_answer_pages": [],
            "marked_answer_pages": [],
        })


if __name__ == "__main__":
    unittest.main()
