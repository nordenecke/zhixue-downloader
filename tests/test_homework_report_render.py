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


if __name__ == "__main__":
    unittest.main()
