# -*- coding: utf-8 -*-
"""阶段三桌面工作台：服务商配置、OCR / 搜题流程、候选审核与主界面接入。"""
from __future__ import annotations

import copy
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from zx import report_patches as rp
from zx import report_search as rs
from zx import report_search_ui as rsui
from zx import report_workspace as ws
from tests.test_report_workspace import PNG, content, make_homework


def run_sync(owner, label, work, on_success):
    """测试替身：仍在同一个调用里执行生产逻辑，只跳过线程等待。"""
    owner.status_var.set(label)
    result = work()
    on_success(result)
    return True


class SearchUiCase(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover
            self.skipTest(f"Tk 显示不可用：{exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.out = self.base / "output"
        self.space = ws.ReportWorkspace(self.out, patch_dir=self.base / "patches", cache_dir=self.base / "cache")
        self.providers = rs.ProviderStore(self.base / "providers.json")
        self.config = {"output_dir": str(self.out), "token": ""}
        self.report = make_homework("hw-search")

    def pump(self, root=None):
        (root or self.root).update_idletasks()
        (root or self.root).update()

    def add_provider(self, kind, label, **values):
        item = self.providers.new_instance(kind, label)
        for key, value in values.items():
            item["config"][key] = value
        return self.providers.save_instance(item)

    def make_dialog(self, report=None, existing=None):
        report = report or copy.deepcopy(self.report)
        dialog = rsui.ReportSearchDialog(
            self.root, self.space, report, report["questions"][0],
            provider_store=self.providers, existing=existing,
        )
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        return dialog


class ProviderConfigDialogTests(SearchUiCase):
    def test_new_secret_config_save_toggle_display_default_delete(self):
        dialog = rsui.ProviderConfigDialog(self.root, self.providers)
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        self.assertIn("providers.json", str(self.providers.path))
        dialog.new_kind_var.set("OCR · OCR.Space")
        dialog._new_selected()
        self.assertTrue(dialog._editing_new)
        self.assertEqual(dialog._spec.id, "ocr_space")
        self.assertEqual(dialog._form_vars["api_key"].get(), "")
        dialog.label_var.set("我的 OCR.Space")
        dialog._form_vars["api_key"].set("ui-secret-value")
        dialog._form_vars["language"].set("eng")
        # 保存前只有草稿，不存在磁盘配置。
        self.assertEqual(self.providers.list_instances(), [])
        entry = dialog._secret_entries[0]
        self.assertEqual(str(entry.cget("show")), "●")
        dialog.show_secrets_var.set(True)
        dialog._toggle_secrets()
        self.assertEqual(str(entry.cget("show")), "")
        dialog._save_current()
        self.pump()
        saved = self.providers.list_instances("ocr")
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["label"], "我的 OCR.Space")
        self.assertEqual(saved[0]["config"]["api_key"], "ui-secret-value")
        self.assertEqual(saved[0]["config"]["language"], "eng")
        self.assertEqual(self.providers.load()["default_ocr"], saved[0]["id"])
        self.assertTrue(dialog.btn_default.instate(["!disabled"]))
        self.assertFalse(dialog._editing_new)
        self.assertEqual(str(dialog._secret_entries[0].cget("show")), "●")

        # 保存校验错误只在界面提示，不覆盖已有配置。
        original = self.providers.get(saved[0]["id"])
        dialog._form_vars["api_key"].set("")
        with mock.patch.object(rsui.messagebox, "showerror") as show:
            dialog._save_current()
        self.assertIn("API Key", show.call_args[0][1])
        self.assertEqual(self.providers.get(saved[0]["id"]), original)

        # 新建第二种配置并设为默认（此前 key 必须恢复有效）。
        dialog._form_vars["api_key"].set("ui-secret-value")
        dialog.new_kind_var.set("OCR · 通用 JSON OCR 网关")
        dialog._new_selected()
        dialog.label_var.set("自建 OCR 网关")
        dialog._form_vars["endpoint"].set("https://ocr.example.test/recognize")
        dialog._form_vars["api_key_prefix"].set("")
        dialog.enabled_var.set(True)
        dialog._save_current()
        self.pump()
        ocr_rows = self.providers.list_instances("ocr")
        self.assertEqual(len(ocr_rows), 2)
        second = next(row for row in ocr_rows if row["label"] == "自建 OCR 网关")
        dialog._set_default()
        self.assertEqual(self.providers.load()["default_ocr"], second["id"])
        self.assertEqual(second["config"]["api_key_prefix"], "")
        with mock.patch.object(rsui.messagebox, "askyesno", return_value=True):
            dialog._delete_current()
        self.pump()
        remaining = self.providers.list_instances("ocr")
        self.assertEqual([row["label"] for row in remaining], ["我的 OCR.Space"])
        self.assertEqual(self.providers.load()["default_ocr"], saved[0]["id"])


class ReportSearchDialogTests(SearchUiCase):
    def test_ocr_then_search_is_not_auto_adopted_and_saves_only_confirmed_fields(self):
        self.add_provider("ocr_space", "测试 OCR", api_key="ocr-key")
        self.add_provider("generic_http", "测试搜题", endpoint="https://search.example.test/query")
        dialog = self.make_dialog()
        self.assertEqual(len(dialog._provider_maps["ocr"]), 1)
        self.assertEqual(len(dialog._provider_maps["search"]), 1)
        self.assertIn("测试 OCR", dialog.ocr_provider_var.get())
        self.assertIn("测试搜题", dialog.search_provider_var.get())
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "disabled")  # 尚无照片
        self.assertTrue(dialog._set_photo_data(PNG + b"ocr-photo", "题目.png"))
        self.assertEqual(dialog.photo_bytes, PNG + b"ocr-photo")
        self.assertIn("题目.png", dialog.photo_info_var.get())
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "normal")
        self.assertEqual(self.space.store.list(), [])

        ocr = rs.OCRResult(provider="OCR.Space", kind="ocr_space", text="识别出的题干", confidence=0.88)
        with mock.patch.object(rsui, "_start_task", side_effect=run_sync), \
                mock.patch.object(rs, "recognize_image", return_value=ocr) as ocr_call:
            dialog._recognize_ocr()
        self.assertEqual(ocr_call.call_args[0][0]["config"]["api_key"], "ocr-key")
        self.assertEqual(dialog.last_ocr_result, ocr)
        self.assertEqual(dialog._ocr_query(), "识别出的题干")
        self.assertIn("88.0%", dialog.status_var.get())
        self.assertEqual(dialog.candidates, [])
        self.assertEqual(self.space.store.list(), [])

        # 用户修正 OCR 文字；实际搜题参数应当是文本框里的最终文字和原照片。
        dialog.ocr_text_widget.delete("1.0", "end")
        dialog.ocr_text_widget.insert("1.0", "核对后修正的题干")
        candidate = rs.SearchCandidate(
            title="某题库候选", question="候选题干", reference_answer="候选答案",
            analysis="候选解析", knowledge_points=["受力分析", "牛顿定律"],
            confidence=0.71, confidence_basis="第三方模型自评", provider="某模型",
        )
        with mock.patch.object(rsui, "_start_task", side_effect=run_sync), \
                mock.patch.object(rs, "search_candidates", return_value=[candidate]) as search_call:
            dialog._search()
        args, kwargs = search_call.call_args
        self.assertEqual(args[1], "核对后修正的题干")
        self.assertEqual(kwargs["images"], [PNG + b"ocr-photo"])
        self.assertEqual(dialog.candidates, [candidate])
        self.assertEqual(len(dialog.candidate_tree.get_children()), 1)
        self.assertEqual(dialog.selected_candidate_index, 0)
        self.assertIn("已返回 1 条候选题解", dialog.status_var.get())
        self.assertIn("只有勾选确认并保存才会形成补丁", dialog.status_var.get())
        self.assertIn("候选题干", dialog.candidate_detail.get("1.0", "end-1c"))
        self.assertIn("不代表正确率", dialog.candidate_detail.get("1.0", "end-1c"))
        self.assertEqual(self.space.store.list(), [])
        # 默认不采纳任何字段，也不自动确认。
        self.assertTrue(all(not var.get() for var in dialog.adopt_vars.values()))
        self.assertFalse(dialog.confirm_var.get())

        # 没有明确确认：预览与保存都拒绝，且不写补丁。
        dialog.adopt_vars["question"].set(True)
        dialog._on_review_toggle()
        with mock.patch.object(rsui.messagebox, "showwarning") as warn:
            dialog._save_candidate()
        self.assertIn("明确确认", warn.call_args[0][1])
        self.assertEqual(self.space.store.list(), [])
        with mock.patch.object(rsui.messagebox, "showwarning") as warn:
            dialog._preview_candidate()
        self.assertIn("明确确认", warn.call_args[0][1])

        # 只采纳所选两项（题干、解析），不能把候选参考答案当成平台答案收入补丁。
        dialog.adopt_vars["question"].set(True)
        dialog.adopt_vars["analysis"].set(True)
        dialog._on_review_toggle()
        dialog.confirm_var.set(True)
        with mock.patch("zx.report_completion_ui.PreviewDialog") as preview:
            dialog._preview_candidate()
        shown = preview.call_args[0][2]
        self.assertIn("尚未写入任何文件", shown)
        self.assertIn("候选解析", shown)
        self.assertIn("拍照搜题（测试搜题，用户已确认）", shown)
        self.assertEqual(self.space.store.list(), [])
        dialog._save_candidate()
        saved = dialog.saved_patch
        self.assertIsNotNone(saved)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual({op["field"] for op in saved["operations"]}, {"question", "analysis"})
        stored = self.space.store.get(saved["patch_id"])["patch"]
        self.assertEqual(stored["operations"][0]["source"]["kind"], "photo_search")
        self.assertTrue(stored["operations"][0]["source"]["confirmed_by_user"])
        source = stored["operations"][0]["source"]
        self.assertEqual(source["provider"], "测试搜题")
        self.assertEqual(source["confidence"], 0.71)
        self.assertIn("OCR：测试 OCR", source["note"])
        self.assertEqual(self.report["questions"][0]["original"]["question"]["text"], "")

    def test_complete_platform_fields_need_explicit_override_and_changes_reset_confirm(self):
        self.add_provider("generic_ocr", "文字网关", endpoint="https://ocr.example.test/go")
        self.add_provider("openai_compatible", "模型作答", api_key="model-key", base_url="https://model.example.test/v1")
        dialog = self.make_dialog()
        # 用纯手输题干，不要求照片或 OCR。让 OCR 文本来源保持为空。
        dialog.ocr_text_widget.insert("1.0", "手输题干")
        candidate = rs.SearchCandidate(
            title="模型候选", question="模型题干", reference_answer="模型给的答案",
            analysis="模型解析", knowledge_points=["知识点A"],
            confidence=0.5, confidence_basis="模型自评", provider="model",
        )
        with mock.patch.object(rsui, "_start_task", side_effect=run_sync), \
                mock.patch.object(rs, "search_candidates", return_value=[candidate]) as call:
            dialog._search()
        self.assertEqual(call.call_args.kwargs["images"], [])
        # make_homework: reference_answer 平台已完整，question/analysis/knowledge 原缺。
        self.assertEqual(dialog._field_platform_states["reference_answer"], "complete")
        dialog.adopt_vars["reference_answer"].set(True)
        dialog.adopt_vars["question"].set(True)
        dialog._on_review_toggle()
        self.assertIn("必须同时勾选", dialog.review_hint_var.get())
        dialog.confirm_var.set(True)
        # 未勾覆盖：最终内核拒绝（不能默默压过平台已有答案）。
        with mock.patch.object(rsui.messagebox, "showerror") as error:
            dialog._save_candidate()
        self.assertIn("override", error.call_args[0][1].lower())
        self.assertEqual(self.space.store.list(), [])
        dialog.override_vars["reference_answer"].set(True)
        dialog._on_review_toggle()
        # 选择变化使既有确认失效，必须重新明确确认。
        self.assertFalse(dialog.confirm_var.get())
        dialog.confirm_var.set(True)
        dialog._save_candidate()
        saved = dialog.saved_patch
        ops = {op["field"]: op for op in saved["operations"]}
        self.assertEqual(set(ops), {"question", "reference_answer"})
        self.assertEqual(ops["question"]["mode"], "fill_missing")
        self.assertEqual(ops["reference_answer"]["mode"], "override")
        self.assertEqual(ops["reference_answer"]["base_sha256"], self.report["questions"][0]["original_sha256"]["reference_answer"])
        self.assertEqual(ops["reference_answer"]["value"]["text"], "模型给的答案")
        self.assertTrue(ops["reference_answer"]["source"]["confirmed_by_user"])
        # 手输来源不含 OCR 标注。
        self.assertNotIn("OCR：", ops["reference_answer"]["source"]["note"])

    def test_changing_photo_invalidates_old_ocr_and_candidates_and_async_poll_works(self):
        self.add_provider("ocr_space", "异步 OCR", api_key="ocr-key")
        self.add_provider("generic_http", "异步搜题", endpoint="https://search.example.test/query")
        dialog = self.make_dialog()
        dialog._set_photo_data(PNG + b"first-photo", "a.png")
        ocr = rs.OCRResult(provider="OCR.Space", kind="ocr_space", text="旧照片文字", confidence=None)
        with mock.patch.object(rsui, "_start_task", side_effect=run_sync), \
                mock.patch.object(rs, "recognize_image", return_value=ocr):
            dialog._recognize_ocr()
        self.assertIn("未返回置信度", dialog.status_var.get())
        self.assertEqual(dialog._ocr_query(), "旧照片文字")
        # 第二张照片到来：前一张的识别文字、候选和确认均清除。
        dialog._set_photo_data(PNG + b"second-photo", "b.png")
        self.assertIsNone(dialog.last_ocr_result)
        self.assertEqual(dialog._ocr_query(), "")
        self.assertEqual(dialog.candidates, [])
        self.assertEqual(len(dialog.candidate_tree.get_children()), 0)

        # 走真实后台线程与 Tk after 轮询：结果回到界面线程后才显示。
        import time
        with mock.patch.object(rs, "recognize_image", return_value=rs.OCRResult(
                provider="OCR.Space", kind="ocr_space", text="新照片文字", confidence=0.95)):
            dialog._recognize_ocr()
            self.assertTrue(dialog._busy)
            self.assertEqual(str(dialog.btn_ocr.cget("state")), "disabled")
            deadline = time.time() + 8
            while dialog._busy and time.time() < deadline:
                self.pump()
                time.sleep(0.03)
            self.pump()
        self.assertFalse(dialog._busy)
        self.assertEqual(dialog._ocr_query(), "新照片文字")
        self.assertIn("新照片文字", dialog.last_ocr_result.text)
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "normal")

    def test_existing_patch_is_new_revision_and_candidate_replaces_its_operation_fields(self):
        self.add_provider("generic_http", "测试搜题", endpoint="https://search.example.test/query")
        first = self.space.store.import_patch(ws.build_manual_patch(
            self.report, self.report["questions"][0], {"analysis": {"markdown": "原先人工写的解析"}},
        ))
        if isinstance(first, dict) and first.get("patch_id"):
            existing = first
        else:
            rows = self.space.store.list(include_invalid=False)
            existing = rows[0]["patch"]
        pid = existing["patch_id"]
        dialog = self.make_dialog(existing=existing)
        # existing 的新修订会把操作字段替换为此次确认的字段。
        dialog.ocr_text_widget.insert("1.0", "题干")
        candidate = rs.SearchCandidate(title="候选", question="新题干", analysis="新候选解析")
        with mock.patch.object(rsui, "_start_task", side_effect=run_sync), \
                mock.patch.object(rs, "search_candidates", return_value=[candidate]):
            dialog._search()
        dialog.adopt_vars["question"].set(True)
        dialog._on_review_toggle()
        dialog.confirm_var.set(True)
        dialog._save_candidate()
        saved = dialog.saved_patch
        self.assertEqual(saved["patch_id"], pid)
        self.assertEqual(saved["revision"], 2)
        self.assertEqual([op["field"] for op in saved["operations"]], ["question"])
        self.assertEqual(saved["operations"][0]["source"]["kind"], "photo_search")
        self.assertEqual(len(self.space.store.list(include_invalid=False)), 1)

    def test_no_enabled_provider_disables_ocr_and_worker_error_restores_controls(self):
        dialog = self.make_dialog()
        self.assertEqual(dialog.ocr_provider_var.get(), "")
        self.assertEqual(dialog.search_provider_var.get(), "")
        self.assertTrue(dialog._set_photo_data(PNG + b"photo-without-provider", "题目.png"))
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "disabled")
        with mock.patch.object(rsui.messagebox, "showwarning") as warn:
            dialog._recognize_ocr()
        self.assertIn("尚未选择已启用的", warn.call_args[0][1])
        self.assertIn("OCR 识别服务", warn.call_args[0][1])
        # 没有 OCR 配置时仍可手输题干；但没有启用的搜题服务时必须提示而不是联网。
        dialog.ocr_text_widget.insert("1.0", "手输文字不应被偷偷发送")
        with mock.patch.object(rs, "search_candidates") as search_call, \
                mock.patch.object(rsui.messagebox, "showwarning") as warn:
            dialog._search()
        search_call.assert_not_called()
        self.assertIn("尚未选择已启用的搜题服务", warn.call_args[0][1])

        # 加入启用配置并刷新后按钮恢复；后台任务报错必须清 busy 并展示脱敏后的错误。
        self.add_provider("ocr_space", "稍后启用的 OCR", api_key="ocr-key")
        dialog._refresh_providers()
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "normal")
        dialog._busy = True
        dialog._update_task_buttons()
        dialog._task_queue.put(("error", RuntimeError("上游暂时不可用")))
        with mock.patch.object(rsui.messagebox, "showerror") as error:
            rsui._poll_tasks(dialog, dialog._task_done)
        self.assertIn("上游暂时不可用", error.call_args[0][1])
        self.assertEqual(error.call_args[0][0], "OCR / 拍题操作失败")
        self.assertFalse(dialog._busy)
        self.assertEqual(str(dialog.btn_ocr.cget("state")), "normal")
        self.assertIn("操作失败", dialog.status_var.get())


class CompletionIntegrationTests(SearchUiCase):
    def test_frame_exposes_entry_buttons_and_saved_candidate_refreshes_report(self):
        from zx.report_completion_ui import ReportCompletionFrame

        self.add_provider("generic_http", "测试搜题", endpoint="https://search.example.test/query")
        folder = self.out / "学情报告" / "作业报告" / "2026-12-17" / "hw-search"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(__import__("json").dumps(self.report, ensure_ascii=False), encoding="utf-8")
        frame = ReportCompletionFrame(self.root, self.config, workspace=self.space, provider_store=self.providers)
        frame.pack(fill="both", expand=True)
        self.addCleanup(lambda: frame.destroy() if frame.winfo_exists() else None)
        self.pump()
        self.assertIs(frame.provider_store, self.providers)
        self.assertEqual(str(frame.btn_search_question.cget("state")), "normal")
        self.assertEqual(str(frame.btn_provider_config.cget("state")), "normal")
        self.assertIn("OCR / 拍照搜题", str(frame.btn_search_question.cget("text")))

        candidate = rs.SearchCandidate(title="候选", analysis="通过界面采纳的候选解析", confidence=0.8, provider="测试模型")
        patch = rs.build_candidate_patch(
            frame.current_raw, frame.current_raw["questions"][0], candidate,
            selected_fields=["analysis"], confirmed=True, provider="测试搜题",
        )

        class FakeDialog(tk.Toplevel):
            def __init__(self, parent, workspace, report, question, **kwargs):
                super().__init__(parent)
                self.saved_patch = None
                if getattr(case, "fake_save", False):
                    workspace.store.import_patch(patch)
                    self.saved_patch = patch
                # 真实对话框在确认/取消时销毁自己；测试替身也必须退出 wait_window。
                self.after(5, self.destroy)

        case = self
        case.fake_save = False
        with mock.patch.object(rsui, "ReportSearchDialog", FakeDialog):
            frame._open_search_dialog()
        self.assertEqual(self.space.store.list(), [])
        case.fake_save = True
        with mock.patch.object(rsui, "ReportSearchDialog", FakeDialog):
            frame._open_search_dialog()
        self.pump()
        self.assertIn("photo_search", frame.report_status_var.get())
        self.assertEqual(len(frame._patch_rows), 1)
        q = frame.current_merged["questions"][0]
        self.assertIn("通过界面采纳的候选解析", q["effective"]["analysis"]["markdown"])
        src = q["provenance"]["analysis"]["source"]
        self.assertEqual(src["kind"], "photo_search")
        self.assertTrue(src["confirmed_by_user"])
        self.assertEqual(frame.current_raw["questions"][0]["original"]["analysis"]["text"], "")


if __name__ == "__main__":
    unittest.main()
