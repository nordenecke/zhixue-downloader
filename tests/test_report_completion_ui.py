# -*- coding: utf-8 -*-
"""阶段二桌面工作台：自动体检、人工补录、修订与启停的界面级验证。"""
from __future__ import annotations

import json
import copy
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from zx import report_patches as rp
from zx import report_workspace as ws
from tests.test_report_workspace import make_homework, make_exam, content


class CompletionUiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - 无桌面 CI 跳过
            self.skipTest(f"Tk 显示不可用：{exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.out = self.base / "output"
        self.report = make_homework("hw-ui", gap=False)
        folder = self.out / "学情报告" / "作业报告" / "2026-12-17" / "hw-ui"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps(self.report, ensure_ascii=False), encoding="utf-8")
        self.space = ws.ReportWorkspace(self.out, patch_dir=self.base / "patches", cache_dir=self.base / "cache")
        self.config = {"output_dir": str(self.out), "token": ""}

    def _pump(self, root=None):
        (root or self.root).update_idletasks()
        (root or self.root).update()

    def _frame(self):
        from zx.report_completion_ui import ReportCompletionFrame

        frame = ReportCompletionFrame(self.root, self.config, workspace=self.space)
        frame.pack(fill="both", expand=True)
        self._pump()
        return frame

    def test_local_export_auto_audit_and_manual_fill_photo_flow(self):
        from zx.report_completion_ui import ManualEntryDialog, describe_question

        frame = self._frame()
        try:
            self.assertEqual(len(frame.entries), 1)
            entry = frame.entries[0]
            self.assertEqual(entry["key"], "homework:hw-ui")
            self.assertEqual(entry["completion_code"], "open")
            self.assertEqual(len(frame.report_tree.get_children()), 1)
            self.assertEqual(len(frame.question_tree.get_children()), 1)
            q = frame.current_merged["questions"][0]
            description = describe_question(q)
            self.assertIn("平台原始（平台已提供）", description)
            self.assertIn("平台原始（平台缺失）", description)
            self.assertIn("最终生效（平台原始；平台已提供）", description)

            dialog = ManualEntryDialog(frame, self.space, frame.current_merged, q)
            try:
                dialog._widgets["analysis"].insert("1.0", "先受力分析，再列牛顿第二定律。")
                dialog._widgets["knowledge_points"].insert("1.0", "受力分析、牛顿第二定律")
                png = b"\x89PNG\r\n\x1a\n" + b"manual-photo"
                # 解析在平台原始缺漏，可直接 fill_missing，文字与手写照片一起补录。
                dialog._photos["analysis"] = [{"display": "解析照片.png", "data": png}]
                dialog._sync_photo_box("analysis")
                # 保存前没有补丁落盘，也没有动平台原始报告。
                self.assertEqual(self.space.store.list(), [])
                dialog._save()
            finally:
                if dialog.winfo_exists():
                    dialog.destroy()
            self.assertIsNotNone(dialog.saved_patch)
            patch = dialog.saved_patch
            self.assertEqual(patch["revision"], 1)
            self.assertEqual({op["field"] for op in patch["operations"]}, {"analysis", "knowledge_points"})
            self.assertEqual(len(self.space.store.list()), 1)
            stored = self.space.store.get(patch["patch_id"])["patch"]
            analysis_op = next(op for op in stored["operations"] if op["field"] == "analysis")
            photos = analysis_op["value"]["images"]
            self.assertEqual(photos[0]["filename"], "analysis_01.png")
            self.assertIn("![analysis照片1](analysis_01.png)", analysis_op["value"]["markdown"])

            frame.refresh(keep_key=entry["key"], keep_patch=patch["patch_id"])
            self._pump()
            self.assertEqual(frame.entries[0]["completion_code"], "completed")
            merged = frame.audits["homework:hw-ui"]["report"]
            q2 = merged["questions"][0]
            raw = json.loads((self.out / "学情报告" / "作业报告" / "2026-12-17" / "hw-ui" / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(raw, self.report)  # 平台原始文件未改写
            self.assertEqual(q2["original"]["analysis"]["text"], "")
            self.assertIn("先受力分析，再列牛顿第二定律。", q2["effective"]["analysis"]["markdown"])
            self.assertEqual(q2["provenance"]["analysis"]["origin"], "patch")
            self.assertIn("人工填写", rp.provenance_label(q2["provenance"]["analysis"]))
            self.assertEqual(len(frame._patch_rows), 1)
            self.assertEqual(frame._patch_rows[0]["status_code"], "applied")
            self.assertEqual(str(frame.btn_disable_patch.cget("state")), "normal")
            self.assertEqual(str(frame.btn_edit_patch.cget("state")), "normal")
        finally:
            frame.destroy()

    def test_existing_composition_is_preserved_and_override_is_explicit(self):
        from zx.report_completion_ui import ManualEntryDialog

        frame = self._frame()
        try:
            q = frame.current_merged["questions"][0]
            dialog = ManualEntryDialog(frame, self.space, frame.current_merged, q)
            try:
                self.assertFalse(dialog._override_vars["question"].get())
                self.assertEqual(dialog._widgets["question"].get("1.0", "end-1c"), "")
                self.assertEqual(dialog._widgets["my_answer"].get("1.0", "end-1c"), "")
                # 原平台已有题目/我的答案：表单初始留空，不预填成新补录，更不会用空内容覆盖。
                dialog._widgets["analysis"].insert("1.0", "只补缺的解析")
                self.assertEqual(self.space.store.list(), [])
                dialog._widgets["knowledge_points"].insert("1.0", "牛顿第二定律")
                draft = dialog._build_draft()
                self.assertEqual({op["field"] for op in draft["operations"]}, {"analysis", "knowledge_points"})
                # 平台原本已完整的题目：直接改写会校验失败且不落盘，草稿本身也未写入补丁库。
                dialog._widgets["question"].insert("1.0", "人工确认题干")
                with self.assertRaises(rp.PatchValidationError):
                    dialog._build_draft()
                self.assertEqual(self.space.store.list(), [])
                # 只有显式勾选覆盖，才生成 override 并绑定平台原哈希。
                dialog._override_vars["question"].set(True)
                draft = dialog._build_draft()
                ops = {op["field"]: op for op in draft["operations"]}
                self.assertEqual(ops["question"]["mode"], "override")
                self.assertEqual(ops["question"]["base_sha256"], q["original_sha256"]["question"])
            finally:
                dialog.destroy()
        finally:
            frame.destroy()

    def test_patch_edit_revision_disable_restore_inventory(self):
        from zx.report_completion_ui import ManualEntryDialog

        frame = self._frame()
        try:
            q = frame.current_merged["questions"][0]
            first = ManualEntryDialog(frame, self.space, frame.current_merged, q)
            first._widgets["analysis"].insert("1.0", "初版解析")
            first._save()
            pid = first.saved_patch["patch_id"]
            frame.refresh(keep_key="homework:hw-ui", keep_patch=pid)
            self._pump()
            self.assertEqual(frame._patch_rows[0]["status_code"], "applied")

            # 从补丁库中取出已有补丁，编辑并保存为同一 patch_id 的修订 2。
            patch = self.space.store.get(pid)["patch"]
            merged = frame.current_merged
            second = ManualEntryDialog(frame, self.space, merged, q, existing=patch)
            try:
                current = second._widgets["analysis"].get("1.0", "end-1c")
                self.assertEqual(current, "初版解析")
                second._widgets["analysis"].delete("1.0", "end")
                second._widgets["analysis"].insert("1.0", "修订后的解析")
                self.assertIsNone(second.saved_patch)
                second._save()
            finally:
                if second.winfo_exists():
                    second.destroy()
            self.assertEqual(second.saved_patch["patch_id"], pid)
            self.assertEqual(second.saved_patch["revision"], 2)
            self.assertEqual(len(self.space.store.list()), 1)
            frame.refresh(keep_key="homework:hw-ui", keep_patch=pid)
            self._pump()
            self.assertEqual(frame.audits["homework:hw-ui"]["report"]["questions"][0]["effective"]["analysis"]["text"], "修订后的解析")
            self.assertEqual(frame._patch_rows[0]["revision"], 2)
            self.assertEqual(frame._patch_rows[0]["status_code"], "applied")

            frame._toggle_selected_patch(False)
            self._pump()
            self.assertEqual(frame.audits["homework:hw-ui"]["summary"]["status_code"], "open")
            self.assertEqual(frame._patch_rows[0]["status_code"], "disabled")
            rows = self.space.store.list(include_invalid=False)
            self.assertEqual(len(rows), 1)  # 已移入归档，不删除
            self.assertTrue(rows[0]["archive"])
            self.assertEqual(rows[0]["patch"]["patch_id"], pid)
            self.assertFalse(rows[0]["patch"]["enabled"])
            self.assertEqual(str(frame.btn_enable_patch.cget("state")), "normal")

            frame._toggle_selected_patch(True)
            self._pump()
            rows = self.space.store.list(include_invalid=False)
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["archive"])
            self.assertEqual(frame._patch_rows[0]["status_code"], "applied")
            self.assertEqual(frame.audits["homework:hw-ui"]["summary"]["status_code"], "partial")
        finally:
            frame.destroy()

    def test_gui_saved_patch_is_reexported_to_markdown_and_json(self):
        """阶段2验收：界面补录落盘后，重新导出的两种格式都含补录及来源。"""
        from zx.export import ExportOptions
        from zx.homework_report import export_homework
        from zx.report_completion_ui import ManualEntryDialog

        frame = self._frame()
        try:
            q = frame.current_merged["questions"][0]
            dialog = ManualEntryDialog(frame, self.space, frame.current_raw, q)
            dialog._widgets["analysis"].insert("1.0", "人工补录的解析，供再次导出验证。")
            dialog._save()
            target, _files = export_homework(
                copy.deepcopy(self.report), self.base / "reexport",
                ExportOptions(tree=False, formats=("json", "md"), images=False, patch_store=self.space.store),
            )
            markdown = (target / "report.md").read_text(encoding="utf-8")
            saved = json.loads((target / "report.json").read_text(encoding="utf-8"))
            self.assertIn("人工补录的解析，供再次导出验证。", markdown)
            self.assertIn("补录：人工填写", markdown)
            self.assertIn("人工填写", saved["markdown"])
            q2 = saved["questions"][0]
            self.assertIn("人工补录的解析，供再次导出验证。", q2["effective"]["analysis"]["markdown"])
            self.assertEqual(q2["provenance"]["analysis"]["origin"], "patch")
            self.assertEqual(q2["provenance"]["analysis"]["source"]["kind"], "manual")
            # 最终内容补全了，但平台原始缺漏仍然如实保留。
            self.assertEqual(q2["completeness"]["platform"]["analysis"], "missing")
            self.assertIn("analysis", saved["completeness"]["platform"]["missing"])
            self.assertNotIn("analysis", saved["completeness"]["effective"]["missing"])
            # 原始平台字段没有被界面保存动作改写。
            self.assertEqual(q2["original"]["analysis"]["text"], "")
        finally:
            frame.destroy()

    def test_conflict_shows_rejected_value_and_resolving_revision_rebases(self):
        from zx.report_completion_ui import ManualEntryDialog, describe_question

        frame = self._frame()
        try:
            q = frame.current_merged["questions"][0]
            first = ManualEntryDialog(frame, self.space, frame.current_raw, q)
            first._widgets["reference_answer"].delete("1.0", "end")
            first._widgets["reference_answer"].insert("1.0", "人工修订参考答案")
            first._override_vars["reference_answer"].set(True)
            first._save()
            pid = first.saved_patch["patch_id"]
            old_base = first.saved_patch["operations"][0]["base_sha256"]
            self.assertEqual(old_base, q["original_sha256"]["reference_answer"])

            # 模拟再次从平台读取时参考答案发生变化。
            changed = copy.deepcopy(self.report)
            changed_q = changed["questions"][0]
            changed_q["original"]["reference_answer"] = content("平台最新参考答案")
            changed_q["effective"]["reference_answer"] = content("平台最新参考答案")
            changed_q["original_sha256"]["reference_answer"] = rp.field_sha256(changed_q["original"]["reference_answer"])
            rp.refresh_report_completeness(changed)
            self.space.cache_report(changed)
            frame.refresh(keep_key="homework:hw-ui", keep_patch=pid)
            self._pump()

            self.assertEqual(frame._patch_rows[0]["status_code"], "conflict")
            self.assertEqual(frame.audits["homework:hw-ui"]["summary"]["status_code"], "conflict")
            q2 = frame.current_merged["questions"][0]
            self.assertEqual(q2["effective"]["reference_answer"]["text"], "平台最新参考答案")
            self.assertEqual(q2["provenance"]["reference_answer"]["origin"], "platform")
            self.assertEqual(frame.current_raw["questions"][0]["provenance"]["reference_answer"]["origin"], "platform")
            detail = describe_question(q2, patch_lookup=frame._lookup_patch)
            self.assertIn("被拒绝的补丁值（未生效）", detail)
            self.assertIn("人工修订参考答案", detail)
            self.assertIn(old_base, detail)
            self.assertIn(q2["original_sha256"]["reference_answer"], detail)
            found = frame._patch_for_question(q2)
            self.assertIsNotNone(found)
            self.assertEqual(found["patch_id"], pid)

            resolving = ManualEntryDialog(frame, self.space, frame.current_raw, q2, existing=found)
            try:
                self.assertTrue(resolving._override_vars["reference_answer"].get())
                self.assertEqual(resolving._widgets["reference_answer"].get("1.0", "end-1c"), "人工修订参考答案")
                resolving._widgets["reference_answer"].delete("1.0", "end")
                resolving._widgets["reference_answer"].insert("1.0", "核对后保留的新答案")
                with mock.patch("zx.report_completion_ui.PreviewDialog") as preview:
                    resolving._preview()
                    shown = preview.call_args[0][2]
                self.assertIn("核对后保留的新答案", shown)
                self.assertIn("人工填写", shown)
                self.assertNotIn("人工修订参考答案", shown)
                resolving._save()
            finally:
                if resolving.winfo_exists():
                    resolving.destroy()
            saved = resolving.saved_patch
            self.assertEqual(saved["patch_id"], pid)
            self.assertEqual(saved["revision"], 2)
            op = next(op for op in saved["operations"] if op["field"] == "reference_answer")
            self.assertEqual(op["mode"], "override")
            self.assertEqual(op["base_sha256"], changed_q["original_sha256"]["reference_answer"])
            self.assertNotEqual(op["base_sha256"], old_base)
            frame.refresh(keep_key="homework:hw-ui", keep_patch=pid)
            self._pump()
            self.assertEqual(frame._patch_rows[0]["status_code"], "applied")
            q3 = frame.current_merged["questions"][0]
            self.assertEqual(q3["effective"]["reference_answer"]["text"], "核对后保留的新答案")
            self.assertEqual(q3["provenance"]["reference_answer"]["origin"], "patch")
        finally:
            frame.destroy()

    def test_patch_bundle_export_and_import_through_ui(self):
        from zx.report_completion_ui import ManualEntryDialog

        frame = self._frame()
        first = ManualEntryDialog(frame, self.space, frame.current_raw, frame.current_merged["questions"][0])
        first._widgets["analysis"].insert("1.0", "便携包往返解析")
        first._photos["analysis"] = [{"display": "photo.png", "data": b"\x89PNG\r\n\x1a\n" + b"bundle-roundtrip"}]
        first._save()
        pid = first.saved_patch["patch_id"]
        bundle = self.base / "exported.zxpatch.zip"
        with mock.patch("zx.report_completion_ui.filedialog.asksaveasfilename", return_value=str(bundle)), \
                mock.patch("zx.report_completion_ui.messagebox.showinfo"):
            frame._export_patches(False)
        self.assertTrue(bundle.is_file())
        frame.destroy()

        imported_space = ws.ReportWorkspace(self.out, patch_dir=self.base / "imported", cache_dir=self.base / "cache-2")
        frame2 = ReportCompletionFrameForTest(self, imported_space)
        try:
            with mock.patch("zx.report_completion_ui.filedialog.askopenfilenames", return_value=(str(bundle),)), \
                    mock.patch("zx.report_completion_ui.messagebox.showinfo"):
                frame2._import_patches()
            self._pump()
            rows = imported_space.store.list(include_invalid=False)
            self.assertEqual(len(rows), 1)
            patch = rows[0]["patch"]
            self.assertEqual(patch["patch_id"], pid)
            op = next(op for op in patch["operations"] if op["field"] == "analysis")
            self.assertEqual(op["value"]["text"], "便携包往返解析")
            self.assertEqual(len(op["value"]["images"]), 1)
            self.assertEqual(op["value"]["images"][0]["sha256"], ws.photo_image_payload(
                b"\x89PNG\r\n\x1a\n" + b"bundle-roundtrip", field="analysis", index=1)["sha256"])
            self.assertEqual(frame2._patch_rows[0]["status_code"], "applied")
            self.assertIn("便携包往返解析", frame2.audits["homework:hw-ui"]["report"]["questions"][0]["effective"]["analysis"]["text"])
        finally:
            if frame2.winfo_exists():
                frame2.destroy()


def ReportCompletionFrameForTest(case, space):
    from zx.report_completion_ui import ReportCompletionFrame

    frame = ReportCompletionFrame(case.root, case.config, workspace=space)
    frame.pack(fill="both", expand=True)
    case._pump()
    return frame


if __name__ == "__main__":
    unittest.main()
