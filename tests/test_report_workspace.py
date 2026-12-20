# -*- coding: utf-8 -*-
"""阶段二工作区服务：目录、缓存体检、人工补录、补丁管理和筛选。"""
from __future__ import annotations

import json
import hashlib
import tempfile
import unittest
from pathlib import Path

from zx import report_patches as rp
from zx import report_workspace as ws

NOW = "2026-12-20T10:00:00+08:00"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"


def content(text="", images=None, markdown=None):
    return {"text": text, "markdown": markdown if markdown is not None else text, "images": list(images or [])}


def make_exam(report_id="exam-1", *, analysis="", knowledge=None, reference="B"):
    fields = {
        "question": content("题干"),
        "my_answer": content("A"),
        "reference_answer": content(reference),
        "analysis": content(analysis),
        "knowledge_points": list(knowledge or []),
    }
    q = rp.make_question_v2(
        {
            "index": 1, "number": "1", "question_id": "q-1", "paper_id": "paper-1",
            "question_type": "单选题", "score": {"student": 0, "standard": 3},
            "is_correct": False, "status_label": "错误", "status_code": "wrong",
        },
        fields,
    )
    report = {
        "schema_version": 2, "report_source": "exam", "report_id": report_id, "examId": report_id,
        "examName": "2027届高三物理周测", "kind_label": "周考", "date": "2026-12-18",
        "papers": [{"paperId": "paper-1", "subjectName": "物理", "subjectCode": "05"}],
        "questions": [q],
    }
    rp.refresh_report_completeness(report)
    return report


def make_homework(report_id="hw-1", *, gap=True, reference_gap=False):
    fields = {
        "question": content("题目" if not gap else ""),
        "my_answer": content("作答"),
        "reference_answer": content("" if reference_gap else "答案"),
        "analysis": content(""),
        "knowledge_points": [],
    }
    q = rp.make_question_v2(
        {"index": 1, "number": "1-1", "question_id": "q-1", "question_type": "填空",
         "score": {"student": 0, "standard": 1}, "is_correct": False, "status_label": "错误"},
        fields,
    )
    report = {
        "schema_version": 2, "report_source": "homework", "report_id": report_id,
        "homework": {"homeworkId": report_id, "homeworkName": "高三年级英语同步作业12月17日", "subjectCode": "03"},
        "detail": {"subjectName": "英语", "hwId": report_id}, "kind_label": "智批作业",
        "questions": [q],
    }
    rp.refresh_report_completeness(report)
    return report


def patch_for(report, q, field="analysis", text="补全解析", *, mode="fill_missing", source=None):
    op = {"op_id": "op-" + field, "field": field, "mode": mode,
          "value": content(text), "source": source or {"kind": "manual"}}
    if mode == "override":
        op["base_sha256"] = q["original_sha256"][field]
    return rp.validate_patch({
        "format": rp.PATCH_FORMAT, "format_version": 1, "patch_id": "11111111-1111-4111-8111-111111111111",
        "revision": 1, "enabled": True, "created_at": NOW, "updated_at": NOW,
        "target": {"source": report["report_source"], "report_id": report["report_id"],
                   "paper_id": "paper-1" if report["report_source"] == "exam" else None,
                   "question_id": q["question_id"]},
        "display_hint": {"report_title": "测试报告", "question_number": "1"},
        "operations": [op],
    })


class CatalogTests(unittest.TestCase):
    def test_entries_subject_date_and_live_overrides_local(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "学情报告" / "作业报告" / "2026-12-17" / "hw"
            folder.mkdir(parents=True)
            report = make_homework()
            (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            local = ws.scan_local_reports(root)
            self.assertEqual(len(local), 1)
            live = [{"_source": "homework", "homeworkId": "hw-1", "homeworkName": "高三年级英语同步作业12月17日 11:02:38",
                     "generateTime": 1797303758000, "subjectCode": "03"}]
            entries = ws.build_catalog(live, local)
            self.assertEqual(len(entries), 1)
            e = entries[0]
            self.assertEqual(e["key"], "homework:hw-1")
            self.assertTrue(e["title"].endswith("11:02:38"))
            self.assertIn("英语", e["subjects"])
            self.assertTrue(e["local_path"].endswith("report.json"))
            self.assertEqual(e["completion_code"], "unchecked")  # 未体检不能冒充无缺漏

    def test_filters_gaps_status_and_subject(self):
        entries = [
            {"title": "英语周练", "kind_label": "智批作业", "subject": "英语", "subjects": ["英语"],
             "date_ms": 1000, "completion_label": "待补全", "completion_code": "open",
             "summary": {"effective_gap_fields": ["analysis", "knowledge_points"]}},
            {"title": "物理周测", "kind_label": "周考", "subject": "物理", "subjects": ["物理"],
             "date_ms": 1000, "completion_label": "平台完整", "completion_code": "complete",
             "summary": {"effective_gap_fields": []}},
            {"title": "已补全英语", "kind_label": "智批作业", "subject": "英语", "subjects": ["英语"],
             "date_ms": 1000, "completion_label": "已补全", "completion_code": "completed",
             "summary": {"effective_gap_fields": []}},
            {"title": "语文未查", "kind_label": "智批作业", "subject": "语文", "subjects": ["语文"],
             "date_ms": 1000},
        ]
        self.assertEqual([e["title"] for e in ws.filter_catalog(entries, gap="解析")],
                         ["英语周练"])
        self.assertEqual([e["title"] for e in ws.filter_catalog(entries, gap=ws.NO_GAP)],
                         ["物理周测", "已补全英语"])
        self.assertEqual([e["title"] for e in ws.filter_catalog(entries, subject="英语", status="已补全")],
                         ["已补全英语"])
        self.assertEqual([e["title"] for e in ws.filter_catalog(entries, kind="周考")], ["物理周测"])
        self.assertEqual([e["title"] for e in ws.filter_catalog(entries, keyword="物理")], ["物理周测"])

    def test_normalize_legacy_report_and_cache_roundtrip(self):
        legacy = {
            "examId": "exam-1", "examName": "旧版物理周测", "date": "2026-12-18", "kind_label": "周考",
            "papers": [{"paperId": "paper-1", "subjectName": "物理", "topics": [{
                "topicId": "q-1", "topicNumber": 1, "contentHtml": "<p>题干</p>", "standardAnswer": "B",
                "userAnswer": "A", "analysisHtml": "", "standardScore": "3", "userScore": "0", "isCorrect": False,
            }]}],
        }
        with tempfile.TemporaryDirectory() as td:
            space = ws.ReportWorkspace(td, patch_dir=Path(td) / "patches")
            normalized = ws.normalize_report(legacy)
            self.assertEqual(normalized["schema_version"], 2)
            self.assertEqual(normalized["report_source"], "exam")
            self.assertEqual(len(normalized["questions"]), 1)
            self.assertTrue(normalized["questions"][0]["original_sha256"]["question"])
            saved = space.cache_report(normalized, cached_at=NOW)
            self.assertTrue(saved["path"].is_file())
            loaded = space.load_cached_reports()
            self.assertIn("exam:exam-1", loaded)
            self.assertEqual(loaded["exam:exam-1"]["cached_at"], NOW)
            self.assertEqual(space.last_cache_errors, [])


class AuditTests(unittest.TestCase):
    def test_cache_audit_reports_completed_without_changing_platform_original(self):
        report = make_exam(knowledge=[{"name": "牛顿第二定律"}])
        patch = patch_for(report, report["questions"][0])
        with tempfile.TemporaryDirectory() as td:
            space = ws.ReportWorkspace(td, patch_dir=Path(td) / "patches")
            space.store.import_patch(patch)
            space.cache_report(report, cached_at=NOW)
            audits = space.audit_map()
            merged = audits["exam:exam-1"]["report"]
            summary = audits["exam:exam-1"]["summary"]
            self.assertEqual(summary["status_code"], "completed")
            self.assertEqual(summary["status_label"], "已补全")
            self.assertEqual(summary["platform_gap_fields"], ["analysis"])
            self.assertEqual(summary["effective_gap_fields"], [])
            q = merged["questions"][0]
            self.assertEqual(q["effective"]["analysis"]["text"], "补全解析")
            self.assertEqual(q["provenance"]["analysis"]["origin"], "patch")
            self.assertEqual(q["original"]["analysis"]["text"], "")
            self.assertEqual(q["completeness"]["platform"]["analysis"], "missing")
            self.assertEqual(q["completeness"]["effective"]["analysis"], "complete")

            # 第二次导出/体检不叠加、不改变结果。
            again = space.audit_report(merged)
            self.assertEqual(again["questions"][0]["effective"]["analysis"]["text"], "补全解析")
            self.assertEqual(len(again["questions"][0]["patch_status"]), 1)

    def test_manual_analysis_patch_is_only_effective_so_preview_no_assets(self):
        report = make_exam()
        q = report["questions"][0]
        patch = ws.build_manual_patch(report, q, {"analysis": {"text": "人工解析", "markdown": "人工解析"}})
        self.assertEqual(patch["operations"][0]["mode"], "fill_missing")
        self.assertEqual(patch["display_hint"]["report_title"], "2027届高三物理周测")
        merged = ws.preview_patch(report, patch)
        self.assertEqual(merged["questions"][0]["effective"]["analysis"]["markdown"], "人工解析")
        self.assertEqual(merged["questions"][0]["original"]["analysis"]["markdown"], "")
        self.assertEqual(patch["operations"][0]["source"]["kind"], "manual")

    def test_manual_photo_patch_embeds_photo_hash_and_markdown(self):
        report = make_exam(report_id="hw-photo", reference="")
        report["report_source"] = "homework"
        report.pop("papers", None)
        report["questions"][0]["paper_id"] = None
        q = report["questions"][0]
        patch = ws.build_manual_patch(report, q, {
            "reference_answer": {"markdown": "正确步骤", "images": [PNG]},
            "knowledge_points": {"names": "受力分析、牛顿第二定律、受力分析"},
            "question": {"override": True, "text": "人工确认题干"},
        })
        ops = {op["field"]: op for op in patch["operations"]}
        self.assertEqual(ops["reference_answer"]["value"]["images"][0]["filename"], "reference_answer_01.png")
        self.assertEqual(ops["reference_answer"]["value"]["images"][0]["sha256"], hashlib.sha256(PNG).hexdigest())
        self.assertIn("![reference_answer照片1](reference_answer_01.png)", ops["reference_answer"]["value"]["markdown"])
        self.assertEqual(ops["knowledge_points"]["value"], [{"name": "受力分析"}, {"name": "牛顿第二定律"}])
        self.assertEqual(ops["question"]["mode"], "override")
        self.assertEqual(ops["question"]["base_sha256"], q["original_sha256"]["question"])
        # 嵌入图片能通过独立校验；存库后仍可应用为普通补丁。
        self.assertEqual(rp.validate_patch(patch)["patch_id"], patch["patch_id"])

    def test_manual_requires_override_for_complete_and_removes_old_override_when_editing(self):
        report = make_exam()
        q = report["questions"][0]
        with self.assertRaises(rp.PatchValidationError):
            ws.build_manual_patch(report, q, {"question": {"text": "改写题干"}})
        override = ws.build_manual_patch(report, q, {"question": {"text": "改写题干", "override": True}}, now=NOW)
        edited = ws.build_manual_patch(report, q, {"analysis": {"text": "新解析"}}, existing=override, now="2026-12-20T11:00:00+08:00")
        self.assertEqual(edited["patch_id"], override["patch_id"])
        self.assertEqual(edited["revision"], 2)
        self.assertEqual(edited["created_at"], NOW)
        self.assertEqual(edited["updated_at"], "2026-12-20T11:00:00+08:00")
        self.assertEqual([op["field"] for op in edited["operations"]], ["analysis"])

    def test_photo_validation_rejects_bad_data(self):
        with self.assertRaises(rp.PatchValidationError):
            ws.photo_image_payload(b"", field="question", index=1)
        with self.assertRaises(rp.PatchValidationError):
            ws.photo_image_payload(b"not an image", field="question", index=1)


class InventoryTests(unittest.TestCase):
    def test_inventory_applied_superseded_conflict_disabled_and_invalid(self):
        report = make_exam()
        q = report["questions"][0]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = rp.PatchStore(root / "patches")
            space = ws.ReportWorkspace(root / "out", patch_dir=root / "patches")
            a = patch_for(report, q, "analysis", "补全解析")
            store.import_patch(a)
            space.cache_report(report)
            audits = space.audit_map()
            inv = ws.patch_inventory(store, audits)
            self.assertEqual(inv[0]["status_code"], "applied")
            self.assertEqual(inv[0]["fields"], ["解析"])

            # 平台已自带解析 → 补缺被取代，但不再是已应用。
            newer = make_exam(analysis="平台新解析")
            space.cache_report(newer)
            inv = ws.patch_inventory(store, space.audit_map())
            self.assertEqual(inv[0]["status_code"], "superseded")

            # override 遇到平台原始更新 → 冲突。
            op = dict(a["operations"][0])
            op.update({"mode": "override", "base_sha256": q["original_sha256"]["analysis"],
                       "value": content("旧的人工覆盖")})
            override = dict(a, patch_id="22222222-2222-4222-8222-222222222222",
                            target=dict(a["target"], question_id="q-1"), operations=[op])
            store.import_patch(override)
            space = ws.ReportWorkspace(root / "out", patch_dir=root / "patches")
            inv = {x["patch_id"]: x for x in ws.patch_inventory(store, space.audit_map())}
            self.assertEqual(inv[override["patch_id"]]["status_code"], "conflict")
            store.set_enabled(override["patch_id"], False)
            inv = {x["patch_id"]: x for x in ws.patch_inventory(store, space.audit_map())}
            self.assertEqual(inv[override["patch_id"]]["status_code"], "disabled")
            self.assertTrue(inv[override["patch_id"]]["patch"]["enabled"] is False)

            # 手工放一个损坏文件，管理列表必须明确报告而不是消失。
            (store.root / "patches" / "broken.zxpatch.json").write_text("{oops", encoding="utf-8")
            inv = ws.patch_inventory(store, space.audit_map())
            self.assertTrue(any(x["status_code"] == "invalid" and "broken.zxpatch.json" in x["path"] for x in inv))


if __name__ == "__main__":
    unittest.main()
