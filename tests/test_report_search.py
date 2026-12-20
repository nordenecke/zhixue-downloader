# -*- coding: utf-8 -*-
"""阶段三服务层：服务商配置、OCR/搜题适配器、候选规范化与确认补丁。"""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from zx import report_patches as rp
from zx import report_search as rs
from zx import report_workspace as ws

from tests.test_report_workspace import NOW, PNG, content, make_exam, make_homework


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


def instance(kind, **cfg):
    defaults = {
        "ocr_space": {"api_key": "ocr-secret-key"},
        "baidu_ocr": {"api_key": "baidu-ak", "api_key_secret": "baidu-sk-secret"},
        "generic_ocr": {"endpoint": "https://ocr.example.test/v1/ocr", "api_key": "ocr-gateway-secret"},
        "openai_compatible": {"api_key": "llm-secret-key", "model": "provider/model-x"},
        "generic_http": {"endpoint": "https://search.example.test/v1/photo-search", "api_key": "search-secret-key"},
    }[kind]
    defaults.update(cfg)
    return rs.normalize_instance({"kind": kind, "label": "测试 " + kind, "config": defaults})


class ProviderConfigTests(unittest.TestCase):
    def test_catalog_defaults_and_required_validation(self):
        self.assertEqual(rs.PROVIDER_SPECS["ocr_space"].category, "ocr")
        self.assertEqual(rs.PROVIDER_SPECS["openai_compatible"].category, "search")
        normalized = instance("ocr_space")
        self.assertEqual(normalized["config"]["endpoint"], "https://api.ocr.space/parse/image")
        self.assertEqual(normalized["config"]["timeout"], "60")
        bad = rs.ProviderConfigError
        with self.assertRaises(bad) as ctx:
            rs.normalize_instance({"kind": "baidu_ocr", "config": {"api_key": "a"}})
        self.assertIn("Secret Key", str(ctx.exception))
        with self.assertRaises(bad) as ctx:
            instance("generic_http", endpoint="file:///etc/passwd")
        self.assertIn("http(s)", str(ctx.exception))
        with self.assertRaises(bad) as ctx:
            instance("generic_http", endpoint="https://user:pass@example.test/api")
        self.assertIn("地址", str(ctx.exception))
        with self.assertRaises(bad):
            instance("generic_http", max_candidates="9")
        with self.assertRaises(bad):
            instance("generic_ocr", api_key="abc\r\nX-Evil: yes")

    def test_store_roundtrip_default_switch_disable_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cfg" / rs.PROVIDER_FILENAME
            store = rs.ProviderStore(path)
            self.assertIsNone(store.default_instance("ocr"))
            self.assertEqual(store.load()["providers"], [])
            a = store.new_instance("ocr_space", "主 OCR")
            a["config"]["api_key"] = "private-key-1"
            saved_a = store.save_instance(a)
            b = store.save_instance(instance("generic_ocr"))
            saved_b = store.save_instance(instance("generic_http"))
            self.assertTrue(path.exists())
            self.assertEqual(store.default_instance("ocr")["id"], saved_a["id"])
            self.assertEqual(store.default_instance("search")["id"], saved_b["id"])
            store.set_default("ocr", b["id"])
            self.assertEqual(store.default_instance("ocr")["id"], b["id"])
            # 保存到磁盘的是合法 JSON；密钥只出现在独立本机配置文件中。
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["format"], rs.PROVIDER_FORMAT)
            self.assertIn("private-key-1", path.read_text(encoding="utf-8"))
            # 停用默认服务后，默认应落到下一个启用的同类服务。
            b["enabled"] = False
            store.save_instance(b)
            self.assertEqual(store.default_instance("ocr")["id"], saved_a["id"])
            with self.assertRaises(rs.ProviderConfigError):
                store.set_default("ocr", b["id"])
            # 读取返回副本，外部修改不污染存储。
            copy_one = store.get(saved_a["id"])
            copy_one["config"]["api_key"] = "changed"
            self.assertEqual(store.get(saved_a["id"])["config"]["api_key"], "private-key-1")
            store.delete_instance(saved_a["id"])
            self.assertIsNone(store.get(saved_a["id"]))
            self.assertIsNone(store.default_instance("ocr"))

    def test_corrupt_or_wrong_version_never_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "providers.json"
            store = rs.ProviderStore(path)
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(rs.ProviderConfigError):
                store.load()
            with self.assertRaises(rs.ProviderConfigError):
                store.save_instance(instance("generic_ocr"))
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")
            path.write_text(json.dumps({"format": rs.PROVIDER_FORMAT, "format_version": 99, "providers": []}), encoding="utf-8")
            with self.assertRaises(rs.ProviderConfigError):
                store.load()


class OCRTests(unittest.TestCase):
    @mock.patch("zx.report_search.requests.request")
    def test_ocr_space_sends_base64_and_collects_text_confidence(self, request):
        request.return_value = FakeResponse({
            "IsErroredOnProcessing": False,
            "ParsedResults": [
                {"ParsedText": "第一题 题干\r\n", "TextOverlay": {"Lines": [{"Words": [{"Confidence": "0.9"}, {"Confidence": "0.8"}]}]}},
                {"ParsedText": "\n第二段"},
            ],
        })
        result = rs.recognize_image(instance("ocr_space"), PNG)
        self.assertEqual(result.text, "第一题 题干\n\n第二段")
        self.assertAlmostEqual(result.confidence, 0.85)
        self.assertEqual(result.kind, "ocr_space")
        method, url = request.call_args.args
        kwargs = request.call_args.kwargs
        self.assertEqual((method, url), ("POST", "https://api.ocr.space/parse/image"))
        self.assertTrue(kwargs["verify"])
        self.assertEqual(kwargs["headers"]["apikey"], "ocr-secret-key")
        self.assertTrue(kwargs["data"]["base64Image"].startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(kwargs["data"]["base64Image"].split(",", 1)[1]), PNG)
        self.assertEqual(kwargs["data"]["OCREngine"], "2")

    @mock.patch("zx.report_search.requests.request")
    def test_ocr_space_error_is_sanitized(self, request):
        request.return_value = FakeResponse({"IsErroredOnProcessing": True, "ErrorMessage": "bad key ocr-secret-key"})
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.recognize_image(instance("ocr_space"), PNG)
        self.assertNotIn("ocr-secret-key", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    @mock.patch("zx.report_search.requests.request")
    def test_baidu_token_and_general_basic(self, request):
        request.side_effect = [FakeResponse({"access_token": "temp-token-value"}), FakeResponse({
            "words_result": [{"words": "物理", "probability": {"average": 0.92}}, {"words": "第一题"}],
            "words_result_num": 2,
        })]
        result = rs.recognize_image(instance("baidu_ocr"), PNG)
        self.assertEqual(result.text, "物理\n第一题")
        self.assertAlmostEqual(result.confidence, 0.92)
        first, second = [call.kwargs for call in request.call_args_list]
        self.assertEqual(first["data"]["client_secret"], "baidu-sk-secret")
        self.assertEqual(first["data"]["grant_type"], "client_credentials")
        self.assertTrue(first["verify"])
        self.assertEqual(second["params"], {"access_token": "temp-token-value"})
        self.assertIn("image", second["data"])
        self.assertEqual(second["data"]["language_type"], "CHN_ENG")
        self.assertNotIn("baidu-sk-secret", str(request.call_args_list[1]))

    @mock.patch("zx.report_search.requests.request")
    def test_baidu_network_error_scrubs_token(self, request):
        request.side_effect = requests.ConnectionError("failed access_token=temp-token-value&x=1 baidu-sk-secret")
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.recognize_image(instance("baidu_ocr"), PNG)
        message = str(ctx.exception)
        self.assertNotIn("temp-token-value", message)
        self.assertNotIn("baidu-sk-secret", message)
        self.assertNotIn("baidu-ak", message)

    @mock.patch("zx.report_search.requests.request")
    def test_generic_ocr_contract_and_validation(self, request):
        request.return_value = FakeResponse({"text": "识别出的题目", "confidence": 0.77})
        result = rs.recognize_image(instance("generic_ocr"), PNG)
        self.assertEqual(result.text, "识别出的题目")
        self.assertEqual(result.confidence, 0.77)
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer ocr-gateway-secret")
        self.assertEqual(kwargs["json"]["task"], "ocr")
        self.assertEqual(kwargs["json"]["images"][0]["media_type"], "image/png")
        with self.assertRaises(rs.ProviderError):
            rs.recognize_image(instance("generic_ocr"), b"not an image")
        with self.assertRaises(rs.ProviderError):
            rs.recognize_image(instance("openai_compatible"), PNG)

    @mock.patch("zx.report_search.requests.request")
    def test_timeout_message_and_http_error(self, request):
        request.side_effect = requests.Timeout("secret=ocr-secret-key slow")
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.recognize_image(instance("ocr_space"), PNG)
        self.assertIn("超时", str(ctx.exception))
        self.assertNotIn("ocr-secret-key", str(ctx.exception))
        request.side_effect = None
        request.return_value = FakeResponse({"error": {"message": "quota exhausted for ocr-secret-key"}}, status=429)
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.recognize_image(instance("ocr_space"), PNG)
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertNotIn("ocr-secret-key", str(ctx.exception))


class SearchTests(unittest.TestCase):
    def test_normalize_candidate_whitelists_fields_and_confidence(self):
        candidate = rs.normalize_candidate({
            "title": " 测试 ", "question": " 题干 ", "answer": " B ", "explanation": " 解析 ",
            "knowledge": ["受力分析", {"name": "牛顿定律"}, "受力分析"], "url": "javascript:alert(1)",
            "confidence": 1.2, "score": 0.8, "provider_secret": "drop", "my_answer": "never adopted",
        }, provider="服务A", confidence_basis="模型自评")
        self.assertEqual(candidate.title, "测试")
        self.assertEqual(candidate.reference_answer, "B")
        self.assertEqual(candidate.knowledge_points, ["受力分析", "牛顿定律"])
        self.assertEqual(candidate.url, "")  # 不接受 javascript:
        self.assertIsNone(candidate.confidence)  # 不在 0~1 范围，不擅自缩放
        self.assertFalse(hasattr(candidate, "provider_secret"))
        self.assertEqual(rs.normalize_candidate({"score": 0.75}).confidence, 0.75)
        self.assertEqual(rs.normalize_candidate({"confidence": "0.8"}).confidence, None)

    @mock.patch("zx.report_search.requests.request")
    def test_openai_compatible_candidates_fenced_json(self, request):
        content_text = "```json\n" + json.dumps({"candidates": [{
            "title": "带电粒子", "question": "完整题干", "reference_answer": "B",
            "analysis": "由动能定理可得", "knowledge_points": ["动能定理"], "url": "",
            "confidence": 0.82, "my_answer": "不应采纳",
        }]}, ensure_ascii=False) + "\n```"
        request.return_value = FakeResponse({"choices": [{"message": {"role": "assistant", "content": content_text}}]})
        items = rs.search_candidates(instance("openai_compatible"), "识别文字", images=[PNG], max_candidates=2)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.reference_answer, "B")
        self.assertEqual(item.confidence, 0.82)
        self.assertEqual(item.confidence_basis, "模型自评")
        self.assertEqual(item.provider, "测试 openai_compatible")
        _, url = request.call_args.args
        kwargs = request.call_args.kwargs
        self.assertEqual(url, "https://api.openai.com/v1/chat/completions")
        self.assertTrue(kwargs["verify"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer llm-secret-key")
        self.assertEqual(kwargs["json"]["model"], "provider/model-x")
        self.assertIn("识别文字", kwargs["json"]["messages"][1]["content"])
        self.assertEqual(kwargs["json"]["messages"][0]["role"], "system")
        self.assertNotIn("data:image", json.dumps(kwargs["json"], ensure_ascii=False))

    @mock.patch("zx.report_search.requests.request")
    def test_openai_malformed_or_empty_candidates_are_reported_not_confirmed(self, request):
        request.return_value = FakeResponse({"choices": [{"message": {"content": "这不是 JSON"}}]})
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.search_candidates(instance("openai_compatible"), "题干")
        self.assertIn("JSON", str(ctx.exception))
        request.return_value = FakeResponse({"choices": [{"message": {"content": '{"candidates": []}'}}]})
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.search_candidates(instance("openai_compatible"), "题干")
        self.assertIn("没有可用", str(ctx.exception))
        request.return_value = FakeResponse({"error": {"message": "bad llm-secret-key"}}, status=401)
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.search_candidates(instance("openai_compatible"), "题干")
        self.assertNotIn("llm-secret-key", str(ctx.exception))

    @mock.patch("zx.report_search.requests.request")
    def test_generic_http_search_contract_sends_photo_and_parses_data_results(self, request):
        request.return_value = FakeResponse({"data": {"results": [
            {"title": "相似题", "stem": "OCR 订正题干", "correct_answer": "C", "solution": "步骤",
             "knowledge_points": "匀变速直线运动、牛顿第二定律", "source_url": "https://source.example.test/q/1",
             "confidence": 0.6},
            {"title": "空候选"},
            {"title": "多余候选", "answer": "D"},
        ]}})
        items = rs.search_candidates(instance("generic_http", api_key_header="X-API-Key", api_key_prefix=""), "识别文字", images=[PNG], max_candidates=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].question, "OCR 订正题干")
        self.assertEqual(items[0].reference_answer, "C")
        self.assertEqual(items[0].url, "https://source.example.test/q/1")
        self.assertEqual(items[0].knowledge_points, ["匀变速直线运动", "牛顿第二定律"])
        self.assertEqual(items[1].reference_answer, "D")
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["headers"]["X-API-Key"], "search-secret-key")
        body = kwargs["json"]
        self.assertEqual(body["task"], "photo_search")
        self.assertEqual(body["query"], "识别文字")
        self.assertEqual(body["max_candidates"], 2)
        self.assertEqual(body["images"][0]["media_type"], "image/png")
        self.assertEqual(base64.b64decode(body["images"][0]["data_base64"]), PNG)
        self.assertNotIn("sha256", body["images"][0])

    @mock.patch("zx.report_search.requests.request")
    def test_generic_search_errors_and_default_limit(self, request):
        request.return_value = FakeResponse({"error": "search-secret-key exhausted"}, status=403)
        with self.assertRaises(rs.ProviderError) as ctx:
            rs.search_candidates(instance("generic_http"), "题干", images=[PNG])
        self.assertNotIn("search-secret-key", str(ctx.exception))
        with self.assertRaises(rs.ProviderError):
            rs.search_candidates(instance("generic_http"), "   ")
        with self.assertRaises(rs.ProviderError):
            rs.search_candidates(instance("generic_http"), "题干", images=[PNG], max_candidates=99)
        with self.assertRaises(rs.ProviderError):
            rs.search_candidates(instance("ocr_space"), "题干")


class CandidatePatchTests(unittest.TestCase):
    def setUp(self):
        self.report = make_homework(gap=True, reference_gap=True)
        self.q = self.report["questions"][0]
        self.candidate = rs.SearchCandidate(
            title="候选", question="识别后的完整题干", reference_answer="参考答案 B", analysis="解析步骤",
            knowledge_points=["受力分析", "牛顿第二定律"], url="https://source.example.test/q/1",
            confidence=0.78, provider="测试搜题", confidence_basis="模型自评",
        )

    def test_unconfirmed_candidates_are_rejected(self):
        for confirmed in (False, None, "yes", 1):
            with self.assertRaises(rs.CandidateError) as ctx:
                rs.build_candidate_patch(
                    self.report, self.q, self.candidate,
                    selected_fields=["reference_answer"], confirmed=confirmed, provider="测试搜题",
                )
            self.assertIn("确认", str(ctx.exception))
        with self.assertRaises(rs.CandidateError):
            rs.build_candidate_patch(self.report, self.q, self.candidate, selected_fields=[], confirmed=True, provider="x")
        with self.assertRaises(rs.CandidateError):
            rs.build_candidate_patch(self.report, self.q, self.candidate, selected_fields=["my_answer"], confirmed=True, provider="x")
        empty = rs.SearchCandidate(title="空")
        with self.assertRaises(rs.CandidateError):
            rs.build_candidate_patch(self.report, self.q, empty, selected_fields=["analysis"], confirmed=True, provider="x")

    def test_confirmed_patch_carries_safe_source_and_only_selected_fields(self):
        candidate = rs.SearchCandidate(**{**self.candidate.__dict__})
        patch = rs.build_candidate_patch(
            self.report, self.q, candidate,
            selected_fields=["question", "reference_answer", "analysis", "knowledge_points"],
            confirmed=True, provider="测试搜题（人工核验）", ocr_provider="测试 OCR", now=NOW,
        )
        self.assertEqual(patch["revision"], 1)
        self.assertEqual([op["field"] for op in patch["operations"]], ["question", "reference_answer", "analysis", "knowledge_points"])
        for op in patch["operations"]:
            self.assertEqual(op["mode"], "fill_missing")
            source = op["source"]
            self.assertEqual(source["kind"], "photo_search")
            self.assertTrue(source["confirmed_by_user"])
            self.assertEqual(source["provider"], "测试搜题（人工核验）")
            self.assertEqual(source["confidence"], 0.78)
            self.assertEqual(source["captured_at"], NOW)
            self.assertEqual(source["url"], "https://source.example.test/q/1")
            self.assertIn("不是平台官方答案", source["note"])
            self.assertNotIn("api_key", json.dumps(source, ensure_ascii=False))
        self.assertEqual(rp.validate_patch(patch), patch)
        merged = ws.preview_patch(self.report, patch)
        q = merged["questions"][0]
        self.assertEqual(q["effective"]["reference_answer"]["markdown"], "参考答案 B")
        label = rp.provenance_label(q["provenance"]["reference_answer"])
        self.assertIn("拍照搜题", label)
        self.assertIn("测试搜题（人工核验）", label)
        self.assertIn("用户已确认", label)
        self.assertEqual(q["original"]["question"]["markdown"], "")
        # 补丁可保存/加载，来源元数据不丢失。
        with tempfile.TemporaryDirectory() as td:
            store = rp.PatchStore(Path(td))
            store.import_patch(patch)
            self.assertEqual(store.get(patch["patch_id"])["patch"]["operations"][0]["source"]["kind"], "photo_search")

    def test_complete_platform_field_requires_explicit_override(self):
        # my_answer 平台完整，但候选不支持 my_answer；用 make_exam 的 answer 完整验证覆盖门槛。
        report = make_exam(analysis="")
        q = report["questions"][0]
        candidate = rs.SearchCandidate(title="候选", reference_answer="新答案", analysis="新解析", confidence=0.5)
        with self.assertRaises(rp.PatchValidationError) as ctx:
            rs.build_candidate_patch(
                report, q, candidate, selected_fields=["reference_answer", "analysis"], confirmed=True,
                provider="测试搜题", now=NOW,
            )
        self.assertTrue(any("不能补缺" in msg or "override" in msg or "完整" in msg for msg in ctx.exception.errors))
        patch = rs.build_candidate_patch(
            report, q, candidate, selected_fields=["reference_answer", "analysis"], confirmed=True,
            provider="测试搜题", overrides={"reference_answer": True}, now=NOW,
        )
        modes = {op["field"]: op["mode"] for op in patch["operations"]}
        self.assertEqual(modes, {"reference_answer": "override", "analysis": "fill_missing"})
        merged = ws.preview_patch(report, patch)
        self.assertEqual(merged["questions"][0]["effective"]["reference_answer"]["markdown"], "新答案")
        self.assertTrue(all(op["source"]["kind"] == "photo_search" for op in patch["operations"]))

    def test_stage2_manual_patch_stays_manual_by_default(self):
        patch = ws.build_manual_patch(self.report, self.q, {"analysis": {"markdown": "人工"}})
        source = patch["operations"][0]["source"]
        self.assertEqual(source["kind"], "manual")
        self.assertFalse(source["confirmed_by_user"])


if __name__ == "__main__":
    unittest.main()
