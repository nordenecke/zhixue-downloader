# -*- coding: utf-8 -*-
"""阶段一：补丁格式、独立补丁库、字段级合并与考试报告规范化。"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest import mock

from zx import report_patches as rp

PNG = b"\x89PNG\r\n\x1a\n" + b"zheng-xue-test-image"


def image_payload(data: bytes = PNG, filename: str = "stem.png") -> dict:
    return {
        "filename": filename,
        "media_type": "image/png",
        "sha256": hashlib.sha256(data).hexdigest(),
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


def content(text: str = "", markdown: str = "", images=None) -> dict:
    return {"text": text, "markdown": markdown or text, "images": list(images or [])}


def make_patch(
    *,
    report_id: str = "hw-1",
    question_id: str = "q-1",
    source: str = "homework",
    paper_id=None,
    patch_id: str | None = None,
    revision: int = 1,
    enabled: bool = True,
    operations=None,
) -> dict:
    return {
        "format": rp.PATCH_FORMAT,
        "format_version": 1,
        "patch_id": patch_id or str(uuid.uuid4()),
        "revision": revision,
        "enabled": enabled,
        "created_at": "2026-12-20T10:00:00+08:00",
        "updated_at": "2026-12-20T10:00:00+08:00",
        "target": {
            "source": source,
            "report_id": report_id,
            "paper_id": paper_id,
            "question_id": question_id,
        },
        "display_hint": {"report_title": "仅展示不匹配", "question_number": "999"},
        "operations": operations or [],
    }


def make_op(field: str, value, *, mode: str = "fill_missing", op_id: str | None = None, kind: str = "photo_search", **extra) -> dict:
    op = {
        "op_id": op_id or f"op-{field}",
        "field": field,
        "mode": mode,
        "value": value,
        "source": {
            "kind": kind,
            "provider": "测试搜题服务" if kind == "photo_search" else "",
            "url": "https://search.example/q/1" if kind != "manual" else "",
            "confirmed_by_user": kind != "manual",
            "confidence": 0.9 if kind == "photo_search" else None,
        },
    }
    op.update(extra)
    return op


def make_report(*, report_id: str = "hw-1", questions=None) -> dict:
    if questions is None:
        original = {
            "question": content("", "", []),
            "my_answer": content("A"),
            "reference_answer": content("略"),
            "analysis": content(""),
            "knowledge_points": ["高中化学（默认）"],
        }
        q = rp.make_question_v2(
            {"index": 1, "number": "1", "question_id": "q-1", "topic_id": "t-1", "group_index": 1, "group_size": 1},
            original,
            marked_only_fields=("question",),
        )
        q["completeness"]["platform"]["question"] = "missing"
        q["completeness"]["effective"]["question"] = "missing"
        questions = [q]
    report = {
        "schema_version": 2,
        "report_source": "homework",
        "report_id": report_id,
        "questions": questions,
        "completeness": {
            "platform": rp.aggregate_completeness(questions, "platform"),
            "effective": rp.aggregate_completeness(questions, "effective"),
        },
    }
    return report


class ValidationTests(unittest.TestCase):
    def test_valid_patch_with_embedded_image_and_photo_search_requires_confirmation(self):
        raw = make_patch(operations=[make_op("question", {"text": "题干", "markdown": "**题干**", "images": [image_payload()]})])
        patch = rp.validate_patch(raw)
        self.assertEqual(patch["format_version"], 1)
        self.assertEqual(patch["operations"][0]["value"]["images"][0]["filename"], "stem.png")
        self.assertNotIn("_bytes", patch["operations"][0]["value"]["images"][0])
        raw["operations"][0]["source"]["confirmed_by_user"] = False
        with self.assertRaises(rp.PatchValidationError) as ctx:
            rp.validate_patch(raw)
        self.assertTrue(any("用户确认" in e for e in ctx.exception.errors))

    def test_rejects_bad_hash_bad_uuid_future_version_duplicate_fields_and_unknown_keys(self):
        raw = make_patch(patch_id="not-a-uuid", operations=[
            make_op("analysis", content("解析1"), kind="manual"),
            make_op("analysis", content("解析2"), kind="manual"),
        ])
        raw["format_version"] = 2
        raw["extra"] = "不要忽略"
        payload = image_payload()
        payload["sha256"] = "0" * 64
        raw["operations"].append(make_op("question", {"text": "题干", "markdown": "题干", "images": [payload]}, kind="manual"))
        with self.assertRaises(rp.PatchValidationError) as ctx:
            rp.validate_patch(raw)
        text = "\n".join(ctx.exception.errors)
        self.assertIn("更高补丁版本", text)
        self.assertIn("未知字段", text)
        self.assertIn("UUID", text)
        self.assertIn("同一补丁中 field=analysis 只能有一条操作", text)
        self.assertIn("sha256 与图片内容不符", text)

    def test_override_requires_matching_base_and_fill_missing_rejects_complete_originals(self):
        original = {"analysis": content("平台已有解析")}
        state = rp.assess_original_fields(original)
        raw = make_patch(operations=[make_op("analysis", content("补录解析"), kind="manual")])
        with self.assertRaises(rp.PatchValidationError):
            rp.validate_patch(raw, original_states=state)
        override = make_patch(operations=[make_op("analysis", content("人工覆盖"), mode="override", kind="manual")])
        with self.assertRaises(rp.PatchValidationError):
            rp.validate_patch(override)
        override["operations"][0]["base_sha256"] = rp.field_sha256(rp.normalize_original_fields(original)["analysis"])
        self.assertEqual(rp.validate_patch(override)["operations"][0]["mode"], "override")

    def test_knowledge_points_and_placeholder_values(self):
        raw = make_patch(operations=[
            make_op("knowledge_points", [{"name": "  氧化还原反应 ", "code": " H001 ", "confidence": 0.8}], kind="manual")
        ])
        normalized = rp.validate_patch(raw)
        self.assertEqual(normalized["operations"][0]["value"], [{"name": "氧化还原反应", "code": "H001", "confidence": 0.8}])
        raw["operations"] = [make_op("analysis", content("略"), kind="manual")]
        with self.assertRaises(rp.PatchValidationError):
            rp.validate_patch(raw)

    def test_markdown_images_must_be_registered_embedded_unique_files(self):
        # 人工字段可以只写文字，也可以引用同字段内嵌图片；引用必须用登记的文件名。
        raw = make_patch(operations=[make_op("question", {
            "text": "如图",
            "markdown": "如图\n\n![示意图](stem.png)",
            "images": [image_payload()],
        }, kind="manual")])
        validated = rp.validate_patch(raw)
        self.assertEqual(validated["operations"][0]["value"]["images"][0]["filename"], "stem.png")

        bad_markdowns = [
            "![外链](https://example.com/a.png)",
            "![内联](data:image/png;base64,AAAA)",
            '<img src="stem.png">',
            "![引用式][ref]\n\n[ref]: https://example.com/a.png",
            "![未登记的图片](other.png)",
            '![路径穿越](../paper.assets/x.png)',
        ]
        for markdown in bad_markdowns:
            with self.subTest(markdown=markdown):
                candidate = copy.deepcopy(raw)
                candidate["operations"][0]["value"]["markdown"] = markdown
                with self.assertRaises(rp.PatchValidationError):
                    rp.validate_patch(candidate)

        # 空 images 不能靠 Markdown URL 绕过“每张图都内嵌并校验哈希”。
        external_only = copy.deepcopy(raw)
        external_only["operations"][0]["value"] = {
            "text": "题干", "markdown": "题干\n\n![外链](https://example.com/a.png)", "images": []
        }
        with self.assertRaises(rp.PatchValidationError):
            rp.validate_patch(external_only)

    def test_rejects_duplicate_or_unsafe_patch_image_filenames(self):
        second_bytes = PNG + b"-second"
        raw = make_patch(operations=[make_op("question", {
            "text": "两图同名",
            "markdown": "![图一](same.png)\n\n![图二](same.png)",
            "images": [image_payload(PNG, "same.png"), image_payload(second_bytes, "same.png")],
        }, kind="manual")])
        with self.assertRaises(rp.PatchValidationError) as ctx:
            rp.validate_patch(raw)
        self.assertTrue(any("重名" in e for e in ctx.exception.errors))

        for filename in ["../escape.png", "sub/dir.png", "has space.png", "paren(1).png"]:
            with self.subTest(filename=filename):
                candidate = make_patch(operations=[make_op("analysis", {
                    "text": "解析", "markdown": "解析", "images": [image_payload(PNG, filename)],
                }, kind="manual")])
                with self.assertRaises(rp.PatchValidationError):
                    rp.validate_patch(candidate)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = rp.PatchStore(self.tmp.name)

    def test_import_revision_immutable_binding_enable_disable_and_zip_roundtrip(self):
        pid = str(uuid.uuid4())
        raw = make_patch(patch_id=pid, operations=[make_op("analysis", content("第一版"), kind="manual")])
        first = self.store.import_patch(raw)
        self.assertEqual(first["action"], "created")
        self.assertEqual(first["patch"]["patch_id"], pid)
        self.assertEqual(self.store.import_patch(raw)["action"], "unchanged")

        rev = copy.deepcopy(raw)
        rev["revision"] = 2
        rev["updated_at"] = "2026-12-20T10:05:00+08:00"
        rev["operations"][0]["value"] = content("第二版")
        self.assertEqual(self.store.import_patch(rev)["patch"]["revision"], 2)
        with self.assertRaises(rp.PatchStoreError):
            self.store.import_patch(raw)  # 拒绝回退修订号
        changed_same_revision = copy.deepcopy(rev)
        changed_same_revision["operations"][0]["value"] = content("偷偷改内容")
        with self.assertRaises(rp.PatchStoreError):
            self.store.import_patch(changed_same_revision)
        changed_target = copy.deepcopy(rev)
        changed_target["revision"] = 3
        changed_target["target"]["question_id"] = "q-other"
        with self.assertRaises(rp.PatchStoreError):
            self.store.import_patch(changed_target)

        disabled = self.store.set_enabled(pid, False)
        self.assertTrue(str(disabled["path"]).startswith(str(self.store.archive_dir)))
        rows = self.store.list()
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["patch"]["enabled"])
        enabled = self.store.set_enabled(pid, True)
        self.assertTrue(str(enabled["path"]).startswith(str(self.store.patches_dir)))

        bundle = self.store.export_bundle(Path(self.tmp.name) / "bundle.zip")
        with zipfile.ZipFile(bundle) as zf:
            self.assertEqual(len(zf.namelist()), 1)
        other = rp.PatchStore(Path(self.tmp.name) / "other")
        results = other.import_path(bundle)
        self.assertEqual(results[0]["patch"]["patch_id"], pid)

    def test_misplaced_patch_is_damaged_and_not_applied(self):
        raw = make_patch(operations=[make_op("analysis", content("解析"), kind="manual")])
        target = Path(self.tmp.name) / "patches" / "homework" / "别的报告" / "q-1.zxpatch.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        rows = self.store.scan()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["patch"])
        self.assertIn("文件位置", rows[0]["error"])
        self.assertEqual(self.store.entries_for_report("homework", "hw-1"), [])


class MergeTests(unittest.TestCase):
    def test_apply_fills_fields_extracts_images_and_never_changes_original(self):
        report = make_report()
        raw_before = copy.deepcopy(report)
        patch = make_patch(operations=[
            make_op("question", {"text": "新题干", "markdown": "新题干 $x^2$", "images": [image_payload()]}),
            make_op("my_answer", content("B"), kind="manual"),  # 平台已有 -> 让位
            make_op("reference_answer", content("正确答案 B"), kind="manual"),
            make_op("analysis", content("因为 B 正确"), kind="manual"),
            make_op("knowledge_points", [{"name": "化学平衡"}], kind="manual"),
        ])
        with tempfile.TemporaryDirectory() as td:
            merged = rp.apply_report_patches(report, [patch], assets_dir=Path(td), assets_prefix="paper.assets")
            q = merged["questions"][0]
            self.assertEqual(report, raw_before)
            self.assertEqual(q["original"]["question"]["text"], "")
            self.assertEqual(q["effective"]["question"]["text"], "新题干")
            self.assertRegex(q["effective"]["question"]["images"][0], r"^paper\.assets/patch_[0-9a-f]{64}\.png$")
            self.assertTrue((Path(td) / Path(q["effective"]["question"]["images"][0]).name).is_file())
            self.assertEqual(q["effective"]["my_answer"]["text"], "A")
            self.assertEqual(q["provenance"]["my_answer"]["origin"], "platform")
            self.assertEqual(q["provenance"]["question"]["origin"], "patch")
            self.assertEqual(q["provenance"]["question"]["revision"], 1)
            self.assertEqual(q["provenance"]["question"]["source"]["kind"], "photo_search")
            self.assertEqual([k["name"] for k in q["effective"]["knowledge_points"]], ["化学平衡"])
            statuses = {s["field"]: s["result"] for s in q["patch_status"]}
            self.assertEqual(statuses, {"question": "applied", "my_answer": "superseded_by_platform", "reference_answer": "applied", "analysis": "applied", "knowledge_points": "applied"})
            self.assertEqual(q["completeness"]["platform"]["my_answer"], "complete")
            self.assertEqual(q["completeness"]["platform"]["question"], "missing")
            self.assertEqual(q["completeness"]["effective"]["question"], "complete")
            self.assertEqual(q["completeness"]["effective"]["reference_answer"], "complete")
            self.assertEqual(merged["completeness"]["effective"], {"missing": [], "default_only": []})
            # 再次应用：始终从 original 起算，幂等，也不丢原图。
            again = rp.apply_report_patches(merged, [patch], assets_dir=Path(td), assets_prefix="paper.assets")
            self.assertEqual(again["questions"][0]["effective"], q["effective"])
            self.assertEqual(again["questions"][0]["original"], q["original"])
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()), [Path(q["effective"]["question"]["images"][0]).name])

    def test_inline_patch_images_are_rewritten_to_export_paths(self):
        report = make_report()
        second_bytes = PNG + b"-second"
        first_sha = hashlib.sha256(PNG).hexdigest()
        second_sha = hashlib.sha256(second_bytes).hexdigest()
        patch = make_patch(operations=[make_op("question", {
            "text": "如图",
            "markdown": "题干第一行\n\n![第一张](first.png)\n\n![第二张](second.png \"标题\")",
            "images": [image_payload(PNG, "first.png"), image_payload(second_bytes, "second.png")],
        }, kind="manual")])
        with tempfile.TemporaryDirectory() as td:
            assets = Path(td)
            merged = rp.apply_report_patches(report, [patch], assets_dir=assets, assets_prefix="report.assets")
            q = merged["questions"][0]
            self.assertEqual(q["patch_status"][0]["result"], "applied")
            expected = [
                f"report.assets/patch_{first_sha}.png",
                f"report.assets/patch_{second_sha}.png",
            ]
            self.assertEqual(q["effective"]["question"]["images"], expected)
            self.assertIn(f"![第一张]({expected[0]})", q["effective"]["question"]["markdown"])
            self.assertIn(f"![第二张]({expected[1]})", q["effective"]["question"]["markdown"])
            self.assertNotIn("](first.png)", q["effective"]["question"]["markdown"])
            self.assertNotIn("](second.png", q["effective"]["question"]["markdown"])
            self.assertEqual((assets / Path(expected[0]).name).read_bytes(), PNG)
            self.assertEqual((assets / Path(expected[1]).name).read_bytes(), second_bytes)
            # 重复导出幂等；已存在的同哈希图片复用，不产生新文件。
            again = rp.apply_report_patches(merged, [patch], assets_dir=assets, assets_prefix="report.assets")
            self.assertEqual(again["questions"][0]["effective"]["question"], q["effective"]["question"])
            self.assertEqual(sorted(p.name for p in assets.iterdir()), sorted(Path(x).name for x in expected))

    def test_patch_image_write_failure_rolls_back_partial_set(self):
        report = make_report()
        second_bytes = PNG + b"-second"
        patch = make_patch(operations=[make_op("question", {
            "text": "两图",
            "markdown": "![一](first.png)\n\n![二](second.png)",
            "images": [image_payload(PNG, "first.png"), image_payload(second_bytes, "second.png")],
        }, kind="manual")])
        real_write = rp._atomic_write_bytes
        calls = []

        def flaky_write(path, data):
            calls.append(Path(path))
            if len(calls) == 2:
                raise OSError("模拟磁盘空间不足")
            return real_write(path, data)

        with tempfile.TemporaryDirectory() as td, mock.patch.object(rp, "_atomic_write_bytes", side_effect=flaky_write):
            assets = Path(td)
            merged = rp.apply_report_patches(report, [patch], assets_dir=assets)
            q = merged["questions"][0]
            self.assertEqual(len(calls), 2)
            self.assertEqual(list(assets.iterdir()), [])
            self.assertEqual(q["effective"]["question"], q["original"]["question"])
            self.assertEqual(q["provenance"]["question"]["origin"], "platform")
            self.assertEqual(len(q["patch_status"]), 1)
            self.assertEqual(q["patch_status"][0]["result"], "invalid")
            self.assertIn("模拟磁盘空间不足", q["patch_status"][0]["message"])
            self.assertIn("question", merged["completeness"]["effective"]["missing"])

    def test_existing_corrupt_patch_asset_is_not_overwritten(self):
        report = make_report()
        sha = hashlib.sha256(PNG).hexdigest()
        patch = make_patch(operations=[make_op("analysis", {
            "text": "带图解析", "markdown": "带图解析\n\n![图](x.png)", "images": [image_payload(PNG, "x.png")],
        }, kind="manual")])
        with tempfile.TemporaryDirectory() as td:
            assets = Path(td)
            existing = assets / f"patch_{sha}.png"
            existing.write_bytes(b"corrupted")
            merged = rp.apply_report_patches(report, [patch], assets_dir=assets, assets_prefix="paper.assets")
            q = merged["questions"][0]
            self.assertEqual(existing.read_bytes(), b"corrupted")
            self.assertEqual(q["effective"]["analysis"]["text"], "")
            self.assertEqual(q["patch_status"][0]["result"], "invalid")
            self.assertIn("内容哈希不符", q["patch_status"][0]["message"])

    def _q(self, *, report_id="hw-1", qid="q-1", original_fields=None, meta=None, report_kind="homework"):
        fields = original_fields or {"question": content(""), "my_answer": content("A"), "reference_answer": content("B"), "analysis": content(""), "knowledge_points": []}
        q = rp.make_question_v2({"index": 1, "number": "1", "question_id": qid, "topic_id": qid, "paper_id": ""} | (meta or {}), fields)
        report = make_report(report_id=report_id, questions=[q])
        report["report_source"] = report_kind
        return report

    def test_two_active_patches_on_same_field_conflict_whole_field_only(self):
        report = self._q()
        a = make_patch(operations=[make_op("question", content("甲的题干"), kind="manual"), make_op("analysis", content("甲的解析"), kind="manual")])
        b = make_patch(operations=[make_op("question", content("乙的题干"), kind="manual")])
        merged = rp.apply_report_patches(report, [a, b])
        q = merged["questions"][0]
        self.assertEqual(q["effective"]["question"]["text"], "")
        self.assertEqual(q["provenance"]["question"]["origin"], "platform")
        self.assertEqual(q["effective"]["analysis"]["text"], "甲的解析")
        conflict = [s for s in q["patch_status"] if s["field"] == "question"]
        self.assertEqual({s["result"] for s in conflict}, {"field_conflict"})
        self.assertEqual(len(conflict[0]["competing_patch_ids"]), 2)
        # 停用其中一份后，另一份立即生效；不用给它改修订号。
        store = rp.PatchStore(tempfile.mkdtemp())
        self.addCleanup(lambda: store.root.exists() and [p.unlink() for p in store.root.rglob("*") if p.is_file()])
        store.import_patch(a)
        store.import_patch(b)
        store.set_enabled(b["patch_id"], False)
        merged2 = rp.apply_report_patches(report, store=store)
        q2 = merged2["questions"][0]
        self.assertEqual(q2["effective"]["question"]["text"], "甲的题干")
        self.assertEqual(q2["patch_status"][-1]["result"], "applied")
        disabled = [s for s in q2["patch_status"] if s["patch_id"] == b["patch_id"]]
        self.assertEqual([s["result"] for s in disabled], ["disabled"])

    def test_override_detects_platform_change_and_survives_localized_original(self):
        report = self._q(original_fields={"question": content("原始题干"), "my_answer": content("A"), "reference_answer": content("B"), "analysis": content("旧解析"), "knowledge_points": []})
        base = report["questions"][0]["original_sha256"]["analysis"]
        patch = make_patch(operations=[make_op("analysis", content("人工解析"), mode="override", kind="manual", base_sha256=base)])
        applied = rp.apply_report_patches(report, [patch])
        self.assertEqual(applied["questions"][0]["effective"]["analysis"]["text"], "人工解析")
        self.assertEqual(rp.provenance_label(applied["questions"][0]["provenance"]["analysis"]), f"人工确认覆盖：人工填写 · 补丁 {patch['patch_id'][:8]} · 修订 1")
        # 模拟导出后 original 的远程 URL 被本地化：override 仍按固定摘要判断，不误报平台变更。
        applied["questions"][0]["original"]["analysis"]["images"] = ["paper.assets/x.jpg"]
        still = rp.apply_report_patches(applied, [patch])
        self.assertEqual(still["questions"][0]["effective"]["analysis"]["text"], "人工解析")
        # 平台更新原始解析：旧覆盖让位并标记 platform_conflict，保留平台最新值。
        changed = copy.deepcopy(report)
        changed["questions"][0]["original"]["analysis"] = content("平台新解析")
        changed["questions"][0]["original_sha256"]["analysis"] = rp.field_sha256(
            changed["questions"][0]["original"]["analysis"]
        )
        stale = rp.apply_report_patches(changed, [patch])
        q = stale["questions"][0]
        self.assertEqual(q["effective"]["analysis"]["text"], "平台新解析")
        self.assertEqual(q["patch_status"][0]["result"], "platform_conflict")
        self.assertEqual(q["provenance"]["analysis"]["origin"], "platform")

    def test_orphan_by_report_question_and_paper_never_matches_by_hint_or_index(self):
        a = rp.make_question_v2({"index": 1, "number": "1", "question_id": "topic-1", "paper_id": "paper-A"}, {"question": content("A卷题干"), "my_answer": content("A"), "reference_answer": content("B"), "analysis": content(""), "knowledge_points": []})
        b = rp.make_question_v2({"index": 2, "number": "1", "question_id": "topic-1", "paper_id": "paper-B"}, {"question": content("B卷题干"), "my_answer": content("A"), "reference_answer": content("B"), "analysis": content(""), "knowledge_points": []})
        report = make_report(report_id="exam-1", questions=[a, b])
        report["report_source"] = "exam"
        wrong_report = make_patch(report_id="exam-other", source="exam", paper_id="paper-A", question_id="topic-1", operations=[make_op("analysis", content("不串报告"), kind="manual")])
        right_paper = make_patch(report_id="exam-1", source="exam", paper_id="paper-B", question_id="topic-1", operations=[make_op("analysis", content("B卷解析"), kind="manual")])
        no_paper = make_patch(report_id="exam-1", source="exam", paper_id=None, question_id="topic-1", operations=[make_op("analysis", content("不猜试卷"), kind="manual")])
        wrong_q = make_patch(report_id="exam-1", source="exam", paper_id="paper-A", question_id="q-99", operations=[make_op("analysis", content("不按题号匹配"), kind="manual")])
        merged = rp.apply_report_patches(report, [wrong_report, right_paper, no_paper, wrong_q])
        self.assertEqual(merged["questions"][0]["effective"]["analysis"]["text"], "")
        self.assertEqual(merged["questions"][1]["effective"]["analysis"]["text"], "B卷解析")
        # 只返回归属本报告的两条孤立诊断（未指定试卷 + 不存在的题目）；别的报告完全不参与。
        self.assertEqual(len(merged["patch_issues"]), 2)
        self.assertEqual({i["result"] for i in merged["patch_issues"]}, {"orphan"})
        self.assertEqual(merged["questions"][0]["patch_status"], [])

    def test_failed_image_download_is_unavailable_not_missing_and_patch_still_applies(self):
        original = {"question": content("", "", ["https://img.example/q.jpg"]), "my_answer": content("A"), "reference_answer": content("B"), "analysis": content(""), "knowledge_points": []}
        report = self._q(original_fields=original)
        failed = ["https://img.example/q.jpg"]
        rp.mark_unavailable_images(report, failed)
        q = report["questions"][0]
        self.assertEqual(q["completeness"]["platform"]["question"], "complete")
        self.assertEqual(q["completeness"]["effective"]["question"], "unavailable")
        self.assertIn("question", report["completeness"]["effective"]["unavailable"])
        # 图片只是下载失败而非平台缺失：基于平台原始状态的补录不会被错误触发。
        store = rp.PatchStore(tempfile.mkdtemp())
        self.addCleanup(lambda: store.root.exists() and [p.unlink() for p in store.root.rglob("*") if p.is_file()])
        raw = make_patch(operations=[make_op("question", content("人工题干"), kind="manual")])
        store.import_patch(raw)
        merged = rp.apply_report_patches(report, store=store)
        self.assertEqual(merged["questions"][0]["patch_status"][0]["result"], "superseded_by_platform")
        self.assertEqual(merged["questions"][0]["completeness"]["effective"]["question"], "unavailable")
        # 题图下载失败时，渲染层必须显示“暂不可用”，不能把失效链接重新塞回
        # effective 文档，更不能误报成平台缺题、诱导用户重复补录。
        # 本用例补丁被平台取代，不会自动切到 effective 排版；直接调用同一个
        # effective 渲染器，验证它对 unavailable 的处理。
        from zx.homework_report import _render_effective_topic_sections

        lines = _render_effective_topic_sections(merged, [])
        rendered = "\n".join(lines)
        self.assertIn("图片下载失败，暂不可用", rendered)
        self.assertNotIn("https://img.example/q.jpg", rendered)
        self.assertNotIn("**题目**：平台未提供", rendered)

        from zx.report import render_markdown

        exam_like = copy.deepcopy(merged)
        exam_like["examName"] = "题图失败测试"
        exam_like["papers"] = [{"subjectName": "数学", "paperId": "paper-1"}]
        exam_like["questions"][0]["paper_id"] = "paper-1"
        analysis_patch = make_patch(operations=[make_op("analysis", content("人工补充解析"), kind="manual")])
        exam_like = rp.apply_report_patches(exam_like, [analysis_patch])
        self.assertEqual(exam_like["questions"][0]["provenance"]["analysis"]["origin"], "patch")
        exam_md, _ = render_markdown(exam_like)
        self.assertIn("图片下载失败，暂不可用", exam_md)
        self.assertNotIn("https://img.example/q.jpg", exam_md)
        self.assertNotIn("**题目（平台标注，非独立清晰题干）**", exam_md)


class ExamNormalizationTests(unittest.TestCase):
    def test_exam_normalization_keeps_original_html_and_rewrites_links_separately(self):
        topic = {
            "topicId": "topic-1", "topicNumber": 3, "topicType": "简答题",
            "score": "4.0", "standardScore": "5.0",
            "contentHtml": '<p>求 <span class="Wirisformula" data-latex="x^2"></span></p>',
            "userAnswer": "https://img.example/u.jpg",
            "standardAnswer": "x=2", "answerHtml": "<p><strong>x=2</strong></p>",
            "analysisHtml": "<p>移项即可。</p>",
            "relatedKnowledgeGroups": json.dumps([{"relatedKnowledges": [{"id": "K1", "name": "一元二次方程"}]}], ensure_ascii=False),
        }
        report = {"examId": "exam-1", "papers": [{"paperId": "paper-1", "paperName": "数学", "topics": [topic]}]}
        result = rp.build_exam_structured(report)
        self.assertEqual(result["schema_version"], 2)
        self.assertEqual(result["report_source"], "exam")
        q = result["questions"][0]
        self.assertEqual(q["question_id"], "topic-1")
        self.assertEqual(q["paper_id"], "paper-1")
        self.assertEqual(q["original"], q["effective"])
        self.assertEqual(q["effective"]["my_answer"]["images"], ["https://img.example/u.jpg"])
        self.assertIn("x=2", q["effective"]["reference_answer"]["text"])
        self.assertEqual(q["effective"]["analysis"]["text"], "移项即可。")
        self.assertEqual(q["effective"]["knowledge_points"], [{"name": "一元二次方程", "code": "K1"}])
        self.assertEqual(q["score"], {"student": 4.0, "standard": 5.0})
        patch = make_patch(report_id="exam-1", source="exam", paper_id="paper-1", question_id="topic-1", operations=[make_op("analysis", content("人工补充解析"), mode="override", kind="manual", base_sha256=q["original_sha256"]["analysis"])])
        merged = rp.apply_report_patches(result, [patch])
        self.assertEqual(merged["questions"][0]["effective"]["analysis"]["text"], "人工补充解析")
        self.assertEqual(merged["questions"][0]["original"]["analysis"]["text"], "移项即可。")


class ExportIntegrationTests(unittest.TestCase):
    def test_homework_export_releases_patch_image_next_to_paper_assets_and_keeps_provenance(self):
        from zx.export import ExportOptions
        from zx.homework_report import build_homework_structured, export_homework

        class StubDownloader:
            failed = []

            def download(self, urls, assets):
                return {}  # 本用例没有平台远程图片；补丁内嵌图由合并层直接释放。

        report = {
            "homework": {"homeworkId": "hw-1", "homeworkName": "补丁导出测试", "subjectName": "化学"},
            "info": {"title": "补丁导出测试"},
            "detail": {"subjectName": "化学", "scoreMode": "2"},
            "kind": "auto",
            "topics": [{"topicNo": "1", "questionId": "q-1", "myAnswer": "A", "topicDTO": {"topicId": "t-1"}}],
        }
        report.update(build_homework_structured(report))
        patch = make_patch(report_id="hw-1", question_id="q-1", operations=[
            make_op("analysis", {"text": "补录的解析", "markdown": "**补录的解析**", "images": [image_payload()]}),
        ])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = rp.PatchStore(root / "patch-store")
            store.import_patch(patch)
            target, _files = export_homework(
                report, root / "out",
                ExportOptions(tree=False, formats=("json", "md"), images=True, patch_store=store),
                downloader=StubDownloader(),
            )
            saved = json.loads((target / "report.json").read_text(encoding="utf-8"))
            q = saved["questions"][0]
            self.assertEqual(q["completeness"]["platform"]["analysis"], "missing")
            self.assertEqual(q["completeness"]["effective"]["analysis"], "complete")
            self.assertEqual(q["provenance"]["analysis"]["origin"], "patch")
            self.assertEqual(q["effective"]["analysis"]["text"], "补录的解析")
            image_path = q["effective"]["analysis"]["images"][0]
            self.assertRegex(image_path, r"^paper\.assets/patch_[0-9a-f]{64}\.png$")
            self.assertTrue((target / image_path).is_file())
            self.assertEqual((target / image_path).read_bytes(), PNG)
            self.assertIn("补录的解析", saved["markdown"])
            self.assertIn("补录：拍照搜题", saved["markdown"])
            self.assertIn("analysis", saved["completeness"]["platform"]["missing"])
            self.assertNotIn("analysis", saved["completeness"]["effective"]["missing"])

    def test_homework_export_can_explicitly_disable_all_patch_loading(self):
        from zx.export import ExportOptions
        from zx.homework_report import build_homework_structured, export_homework

        report = {
            "homework": {"homeworkId": "hw-off", "homeworkName": "禁用补丁测试", "subjectName": "物理"},
            "info": {"title": "禁用补丁测试"},
            "detail": {"subjectName": "物理", "scoreMode": "2"},
            "kind": "auto",
            "topics": [{"topicNo": "1", "questionId": "q-off", "myAnswer": "A", "topicDTO": {"topicId": "t-off"}}],
        }
        report.update(build_homework_structured(report))
        with tempfile.TemporaryDirectory() as td, mock.patch.object(rp, "PatchStore") as store_cls:
            target, _files = export_homework(
                report,
                Path(td) / "out",
                ExportOptions(tree=False, formats=("json",), images=False, apply_patches=False),
            )
            store_cls.assert_not_called()
            saved = json.loads((target / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], 2)
            self.assertEqual(saved["questions"][0]["effective"], saved["questions"][0]["original"])


if __name__ == "__main__":
    unittest.main()
