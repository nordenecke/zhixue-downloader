"""学情报告补丁内核：格式校验、独立补丁库、字段级合并与完整度。

这一层刻意不依赖 ``report.py`` / ``homework_report.py``，方便测试与复用：

* 平台数据只读，规范化后放在每道题的 ``original``；
* 补丁文件是独立、可移植的 ``.zxpatch.json``，新增图片内嵌为 Base64；
* 合并结果只写 ``effective`` / ``provenance`` / ``patch_status``；
* ``fill_missing`` 遇到平台更新让位；``override`` 用原始字段哈希识别平台变更。
"""

from __future__ import annotations

import ast
import base64
import binascii
import copy
import hashlib
import hmac
import json
import os
import re
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .config import config_dir
from .htmlmd import html_to_markdown

PATCH_FORMAT = "zhixue-report-patch"
PATCH_FORMAT_VERSION = 1
REPORT_SCHEMA_VERSION = 2
PATCH_SUFFIX = ".zxpatch.json"

FIELDS: Tuple[str, ...] = (
    "question",
    "my_answer",
    "reference_answer",
    "analysis",
    "knowledge_points",
)
CONTENT_FIELDS: Tuple[str, ...] = FIELDS[:-1]
FIELD_LABELS = {
    "question": "题目",
    "my_answer": "我的作答",
    "reference_answer": "参考答案",
    "analysis": "解析",
    "knowledge_points": "知识点关联",
}
FIELD_STATES = ("missing", "default_only", "complete", "unavailable")
STATE_LABELS = {
    "missing": "缺失",
    "default_only": "仅有默认关联",
    "complete": "完整",
    "unavailable": "图片获取失败/资源暂不可用",
}
PATCH_SOURCES = ("homework", "exam")
SOURCE_KINDS = ("manual", "user_photo", "photo_search")
OP_MODES = ("fill_missing", "override")

# 图片在补丁里自带，设上限防止误导入超大文件；保存后的字节必须与 SHA-256 一致。
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 60 * 1024 * 1024
_MEDIA_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
}
_EXT_MEDIA = {v: k for k, v in _MEDIA_EXT.items()}
_MAGIC = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
    "image/bmp": (b"BM",),
}

_PLACEHOLDERS = {
    "",
    "-",
    "--",
    "—",
    "–",
    "……",
    "...",
    "…",
    "略",
    "无",
    "暂无",
    "暂无数据",
    "暂无答案",
    "暂无题目",
    "暂无解析",
    "暂无解析。",
    "暂无答案解析",
    "暂无知识点",
    "暂无知识点数据",
    "暂无作答",
    "没有",
    "没有答案",
    "没有解析",
    "未提供",
    "未提供答案",
    "未提供解析",
    "未作答",
    "未答",
    "未提交",
    "未交",
    "null",
    "none",
    "n/a",
    "na",
    "undefined",
}
_PLACEHOLDER_PHRASES = (
    "没有制作解析",
    "无法查看",
    "暂无解析",
    "暂无答案",
    "暂无题目",
    "解析暂缺",
    "答案暂缺",
    "题目暂缺",
    "无解析",
    "暂无知识点数据",
)
_DEFAULT_KP = re.compile(r"[（(]\s*默认\s*[）)]\s*$")


class PatchError(Exception):
    """补丁处理错误的基类。"""


class PatchValidationError(PatchError):
    """补丁不符合 v1 格式；携带全部校验错误。"""

    def __init__(self, errors: Sequence[str]):
        # 内部有时只抛一条错误；直接传字符串时不能按字符拆成几十条。
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("；".join(self.errors))


class PatchStoreError(PatchError):
    """补丁库读写、导入或状态切换失败。"""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_component(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串")
    text = value.strip()
    if text in (".", "..") or any(ch in text for ch in '/\\:*?"<>|\x00'):
        raise ValueError(f"{name} 含路径分隔符或非法字符")
    if len(text) > 180:
        raise ValueError(f"{name} 过长")
    if text.startswith("."):
        raise ValueError(f"{name} 不能以点开头")
    return text


def _parse_uuid(value: Any, name: str, errors: List[str]) -> str:
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        errors.append(f"{name} 必须是合法 UUID")
        return str(value or "")
    return str(parsed)


def _parse_time(value: Any, name: str, errors: List[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{name} 必须是带时区的 ISO-8601 时间")
        return ""
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{name} 不是合法 ISO-8601 时间")
        return text
    if parsed.tzinfo is None:
        errors.append(f"{name} 必须带时区")
    return text


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def field_sha256(value: Any) -> str:
    """平台原始字段规范化值的 SHA-256（UTF-8 规范 JSON）。"""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _strict_keys(obj: Any, allowed: Iterable[str], required: Iterable[str], where: str, errors: List[str]) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{where} 必须是对象")
        return False
    allowed_set = set(allowed)
    required_set = set(required)
    unknown = sorted(set(obj) - allowed_set)
    if unknown:
        errors.append(f"{where} 含未知字段：{', '.join(unknown)}")
    missing = sorted(required_set - set(obj))
    if missing:
        errors.append(f"{where} 缺少字段：{', '.join(missing)}")
    return True


def _strip_markup_for_placeholder(text: str) -> str:
    value = str(text or "").replace("\xa0", " ").strip()
    # 纯图片/公式的 HTML 片段经转换后可能只剩空壳，不能当作可读题干。
    value = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", value)
    value = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"[\s`*_#>{}\[\]()（）【】]+", "", value)
    return value


def is_placeholder_text(text: Any) -> bool:
    raw = str(text or "").strip()
    compact = _strip_markup_for_placeholder(raw)
    if compact.lower() in _PLACEHOLDERS or compact in _PLACEHOLDERS:
        return True
    packed = re.sub(r"\s+", "", raw)
    return any(phrase in packed for phrase in _PLACEHOLDER_PHRASES)


def _normalize_kp_items(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        parsed: Any = None
        for loader in (json.loads, ast.literal_eval):
            try:
                parsed = loader(text)
                break
            except (ValueError, SyntaxError, TypeError):
                continue
        value = parsed
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value:
        if isinstance(item, str):
            name = item.strip()
            if name:
                out.append({"name": name})
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("knowledgeName") or "").strip()
            if not name:
                continue
            entry: Dict[str, Any] = {"name": name}
            code = str(item.get("code") or item.get("knowledgeCode") or item.get("id") or "").strip()
            if code:
                entry["code"] = code
            conf = item.get("confidence")
            if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= float(conf) <= 1:
                entry["confidence"] = float(conf)
            out.append(entry)
    return out


def _kp_state(items: Any) -> str:
    normalized = _normalize_kp_items(items)
    if not normalized:
        return "missing"
    names = [str(i.get("name") or "").strip() for i in normalized]
    names = [n for n in names if n]
    if not names:
        return "missing"
    if all(_DEFAULT_KP.search(n) for n in names):
        return "default_only"
    return "complete"


def field_state(field: str, value: Any, *, marked_only: bool = False) -> str:
    """返回单个字段的平台/有效状态：missing、default_only、complete。"""
    if field == "knowledge_points":
        return _kp_state(value)
    if field not in CONTENT_FIELDS:
        raise KeyError(field)
    if not isinstance(value, Mapping):
        return "missing"
    md = str(value.get("markdown") or "")
    text = str(value.get("text") or "")
    readable_md = bool(md.strip()) and not is_placeholder_text(md)
    readable_text = bool(text.strip()) and not is_placeholder_text(text)
    if field == "question" and marked_only:
        # 平台只给了带红笔等标注的答卷图，不算独立清晰题干；但若平台本身
        # 还给了真实可读文字，则应视为完整，不能因图片带标注而抹掉正文。
        return "complete" if (readable_md or readable_text) else "missing"
    images = [u for u in (value.get("images") or []) if str(u or "").strip()]
    if images:
        return "complete"
    # Markdown 里直接嵌入的图片（非空 URLs）也算题图。
    if re.search(r"!\[[^\]]*\]\(([^)\s]+)", md):
        return "complete"
    if readable_md or readable_text:
        return "complete"
    return "missing"


def explain_state(field: str, state: str) -> str:
    """可解释判据（供 CLI / 后续 GUI 直接展示）。"""
    label = FIELD_LABELS.get(field, field)
    if state == "missing":
        if field == "question":
            return f"{label}缺失：没有可读题干/清晰题图（只有标注答卷图不算）"
        if field == "my_answer":
            return f"{label}缺失：平台没有可识别的作答，或仅标记未作答"
        if field == "knowledge_points":
            return f"{label}缺失：没有知识点关联"
        return f"{label}缺失：为空或只有占位文字"
    if state == "default_only":
        return f"{label}不完整：仅有“高中××（默认）”这类默认关联"
    if state == "unavailable":
        return f"{label}暂不可用：平台提供了图片链接但本次下载失败"
    return f"{label}完整"


_MISSING_CONTENT = {"text": "", "markdown": "", "images": []}


def empty_content() -> Dict[str, Any]:
    return copy.deepcopy(_MISSING_CONTENT)


def normalize_original_fields(fields: Mapping[str, Any], order: Sequence[str] = FIELDS) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for field in order:
        value = fields.get(field)
        if field == "knowledge_points":
            out[field] = _normalize_kp_items(value)
        else:
            if not isinstance(value, Mapping):
                out[field] = empty_content()
            else:
                out[field] = {
                    "text": str(value.get("text") or ""),
                    "markdown": str(value.get("markdown") or ""),
                    "images": [str(x) for x in (value.get("images") or []) if str(x or "").strip()],
                }
    return out


def assess_original_fields(
    fields: Mapping[str, Any], *, marked_only_fields: Iterable[str] = ()
) -> Dict[str, str]:
    marked = set(marked_only_fields)
    return {
        field: field_state(field, fields.get(field), marked_only=field in marked)
        for field in FIELDS
    }


def make_question_v2(
    metadata: Mapping[str, Any],
    original_fields: Mapping[str, Any],
    *,
    marked_only_fields: Iterable[str] = (),
) -> Dict[str, Any]:
    """把平台原始字段包装成 v2 题目（补丁合并前 original==effective）。"""
    original = normalize_original_fields(original_fields)
    states = assess_original_fields(original, marked_only_fields=marked_only_fields)
    question = {k: copy.deepcopy(v) for k, v in metadata.items() if k not in FIELDS and k not in ("original", "effective", "provenance", "patch_status", "completeness")}
    question.update(
        {
            "original": original,
            "effective": copy.deepcopy(original),
            # 覆盖基准的稳定摘要：必须在 URL 本地化之前算好并随 JSON 保存。
            # 否则导出的 report.json 里 original.images 变成 paper.assets/… 后，
            # 下次按原始远程 URL 计算哈希时会把“同一内容”误判成平台更新。
            "original_sha256": {field: field_sha256(original[field]) for field in FIELDS},
            "provenance": {field: {"origin": "platform"} for field in FIELDS},
            "patch_status": [],
            "completeness": {"platform": dict(states), "effective": dict(states)},
        }
    )
    return question


def aggregate_completeness(questions: Sequence[Mapping[str, Any]], key: str) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {"missing": [], "default_only": []}
    any_unavailable = False
    for question in questions:
        states = ((question.get("completeness") or {}).get(key) or {})
        for field in FIELDS:
            state = states.get(field)
            if state == "unavailable":
                any_unavailable = True
            if state in ("missing", "default_only") and field not in result[state]:
                result[state].append(field)
    if key == "effective" and any_unavailable:
        result["unavailable"] = [f for f in FIELDS if any(((q.get("completeness") or {}).get(key) or {}).get(f) == "unavailable" for q in questions)]
    return result


def refresh_report_completeness(report: Dict[str, Any]) -> Dict[str, Any]:
    questions = report.get("questions") or []
    report["schema_version"] = REPORT_SCHEMA_VERSION
    report["completeness"] = {
        "platform": aggregate_completeness(questions, "platform"),
        "effective": aggregate_completeness(questions, "effective"),
    }
    return report


# ------------------------------------------------------------------ 补丁格式校验
def _validate_source(source: Any, where: str, errors: List[str]) -> Dict[str, Any]:
    allowed = ("kind", "provider", "url", "captured_at", "confidence", "confirmed_by_user", "note")
    if not _strict_keys(source, allowed, ("kind",), where, errors):
        return {}
    kind = source.get("kind")
    if kind not in SOURCE_KINDS:
        errors.append(f"{where}.kind 只能是 {'/'.join(SOURCE_KINDS)}")
    out: Dict[str, Any] = {"kind": kind}
    for key in ("provider", "url", "note"):
        if key in source:
            if not isinstance(source[key], str):
                errors.append(f"{where}.{key} 必须是字符串")
            else:
                out[key] = source[key]
    if "captured_at" in source and source["captured_at"] not in ("", None):
        out["captured_at"] = _parse_time(source["captured_at"], f"{where}.captured_at", errors)
    if "confidence" in source and source["confidence"] is not None:
        conf = source["confidence"]
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= float(conf) <= 1:
            errors.append(f"{where}.confidence 必须在 0~1 之间")
        else:
            out["confidence"] = float(conf)
    confirmed = source.get("confirmed_by_user", False)
    if not isinstance(confirmed, bool):
        errors.append(f"{where}.confirmed_by_user 必须是布尔值")
        confirmed = False
    out["confirmed_by_user"] = confirmed
    if kind == "photo_search" and not confirmed:
        errors.append(f"{where}: photo_search 必须经用户确认（confirmed_by_user=true），不自动写入未确认候选")
    return out


def _validate_patch_image(image: Any, where: str, errors: List[str]) -> Optional[Dict[str, Any]]:
    if not _strict_keys(image, ("filename", "media_type", "sha256", "data_base64"), ("filename", "media_type", "sha256", "data_base64"), where, errors):
        return None
    filename = image.get("filename")
    if (
        not isinstance(filename, str)
        or not filename.strip()
        or len(filename.strip()) > 180
        or any(c in filename for c in '/\\\x00')
        or any(c.isspace() for c in filename)
        or any(c in filename for c in "()[]<>")
        or filename.strip() in (".", "..")
    ):
        errors.append(f"{where}.filename 必须是不含路径、空白或括号的文件名")
        filename = "image"
    else:
        filename = filename.strip()
    media_type = image.get("media_type")
    if media_type not in _MEDIA_EXT:
        errors.append(f"{where}.media_type 仅支持 {', '.join(_MEDIA_EXT)}")
        return None
    sha = image.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        errors.append(f"{where}.sha256 必须是 64 位小写十六进制")
        return None
    b64 = image.get("data_base64")
    if not isinstance(b64, str) or not b64.strip():
        errors.append(f"{where}.data_base64 不能为空")
        return None
    compact = re.sub(r"\s+", "", b64)
    try:
        raw_bytes = base64.b64decode(compact.encode("ascii"), validate=True)
    except (ValueError, binascii.Error, UnicodeEncodeError):
        errors.append(f"{where}.data_base64 不是合法 Base64")
        return None
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        errors.append(f"{where} 单张图片超过 {MAX_IMAGE_BYTES // 1024 // 1024} MiB 上限")
    actual = hashlib.sha256(raw_bytes).hexdigest()
    if not hmac.compare_digest(actual, sha):
        errors.append(f"{where}.sha256 与图片内容不符（内容哈希 {actual}）")
    # 图片魔数核对 MIME；不解码渲染，不信任扩展名。
    magic_ok = any(raw_bytes.startswith(sig) for sig in _MAGIC.get(media_type, ()))
    if media_type == "image/webp":
        magic_ok = magic_ok and raw_bytes[8:12] == b"WEBP"
    if not magic_ok:
        errors.append(f"{where}.media_type（{media_type}）与实际图片内容不符")
    return {
        "filename": filename,
        "media_type": media_type,
        "sha256": sha,
        "data_base64": compact,
        "_bytes": raw_bytes,
    }


def _validate_op_value(field: str, value: Any, where: str, errors: List[str], *, embedded: bool = True) -> Any:
    if field == "knowledge_points":
        if not isinstance(value, list) or not value:
            errors.append(f"{where} 必须是非空知识点列表")
            return []
        out: List[Dict[str, Any]] = []
        for idx, item in enumerate(value):
            at = f"{where}[{idx}]"
            if not _strict_keys(item, ("name", "code", "confidence"), ("name",), at, errors):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{at}.name 必须是非空字符串")
                continue
            entry: Dict[str, Any] = {"name": name.strip()}
            if "code" in item and item["code"] is not None:
                if not isinstance(item["code"], str):
                    errors.append(f"{at}.code 必须是字符串")
                elif item["code"].strip():
                    entry["code"] = item["code"].strip()
            if "confidence" in item and item["confidence"] is not None:
                conf = item["confidence"]
                if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= float(conf) <= 1:
                    errors.append(f"{at}.confidence 必须在 0~1 之间")
                else:
                    entry["confidence"] = float(conf)
            out.append(entry)
        return out
    if not _strict_keys(value, ("text", "markdown", "images"), ("text", "markdown", "images"), where, errors):
        return empty_content()
    text, markdown, images = value.get("text"), value.get("markdown"), value.get("images")
    if not isinstance(text, str):
        errors.append(f"{where}.text 必须是字符串")
        text = ""
    if not isinstance(markdown, str):
        errors.append(f"{where}.markdown 必须是字符串")
        markdown = ""
    if not isinstance(images, list):
        errors.append(f"{where}.images 必须是数组")
        images = []
    checked_images: List[Any] = []
    if embedded:
        total = 0
        seen_names: set = set()
        for idx, image in enumerate(images):
            checked = _validate_patch_image(image, f"{where}.images[{idx}]", errors)
            if checked is not None:
                total += len(checked.pop("_bytes"))
                checked_images.append(checked)
                name = checked["filename"]
                if name in seen_names:
                    errors.append(f"{where}.images[{idx}].filename 与同字段其他图片重名：{name}")
                seen_names.add(name)
        if total > MAX_TOTAL_IMAGE_BYTES:
            errors.append(f"{where}.images 总体积超过 {MAX_TOTAL_IMAGE_BYTES // 1024 // 1024} MiB 上限")
        # Markdown 中只允许引用本字段 images[].filename。外部 URL、data URI、
        # HTML img 或未登记的本机路径都会绕过补丁内嵌与哈希校验，必须拒绝。
        if isinstance(markdown, str) and markdown:
            if re.search(r"<img\b", markdown, re.I):
                errors.append(f"{where}.markdown 不允许 HTML <img>，请改用 Markdown 图片语法并引用 images[].filename")
            if re.search(r"!\[[^\]]*\](?!\()", markdown):
                errors.append(f"{where}.markdown 只支持内联图片语法 ![说明](images[].filename)")
            for match in re.finditer(r"!\[[^\]]*\]\(([^)]*)\)", markdown):
                destination = match.group(1).strip()
                if destination.startswith("<") and destination.endswith(">"):
                    destination = destination[1:-1].strip()
                # 标准 Markdown 可带标题：filename "title"；只取首个词作为目标。
                destination = destination.split(None, 1)[0] if destination else ""
                if destination not in seen_names:
                    errors.append(
                        f"{where}.markdown 的图片引用“{destination or '空'}”不是本字段 images[] 中登记的 filename；"
                        "外部链接和 data URI 不允许写入补丁 Markdown"
                    )
    else:
        checked_images = [str(u) for u in images if str(u or "").strip()]
    if not checked_images and is_placeholder_text(markdown or text):
        errors.append(f"{where} 没有可用的题目/答案/解析内容")
    return {"text": text.strip(), "markdown": markdown.strip(), "images": checked_images}


def validate_patch(
    data: Any,
    *,
    original_fields: Optional[Mapping[str, Any]] = None,
    original_states: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """严格校验并返回规范化补丁；任何错误都抛 ``PatchValidationError``。

    ``original_fields`` / ``original_states`` 可选：提供本次平台原始字段或完整度
    状态时，会拒绝把 ``fill_missing`` 保存到平台已经完整的字段上（应改用
    ``override``）。后者能保留“题干仅有标注图 → missing”的判断。
    """
    errors: List[str] = []
    if not isinstance(data, dict):
        raise PatchValidationError(["补丁顶层必须是 JSON 对象"])
    allowed_top = (
        "format", "format_version", "patch_id", "revision", "enabled",
        "created_at", "updated_at", "target", "display_hint", "operations",
    )
    _strict_keys(data, allowed_top, allowed_top[:-1], "补丁", errors)
    if data.get("format") != PATCH_FORMAT:
        errors.append(f"format 必须是 {PATCH_FORMAT}")
    version = data.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int):
        errors.append("format_version 必须是整数")
    elif version != PATCH_FORMAT_VERSION:
        if version > PATCH_FORMAT_VERSION:
            errors.append(f"不支持的更高补丁版本 {version}，当前仅支持 {PATCH_FORMAT_VERSION}")
        else:
            errors.append(f"不支持的补丁版本 {version}")
    patch_id = _parse_uuid(data.get("patch_id"), "patch_id", errors)
    revision = data.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        errors.append("revision 必须是 >=1 的整数")
        revision = 1
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        errors.append("enabled 必须是布尔值")
        enabled = True
    created = _parse_time(data.get("created_at"), "created_at", errors)
    updated = _parse_time(data.get("updated_at"), "updated_at", errors)
    try:
        if created and updated and datetime.fromisoformat(updated.replace("Z", "+00:00")) < datetime.fromisoformat(created.replace("Z", "+00:00")):
            errors.append("updated_at 不能早于 created_at")
    except ValueError:
        pass

    target = data.get("target")
    norm_target: Dict[str, Any] = {"source": "", "report_id": "", "paper_id": None, "question_id": ""}
    if _strict_keys(target, ("source", "report_id", "paper_id", "question_id"), ("source", "report_id", "paper_id", "question_id"), "target", errors):
        source = target.get("source")
        if source not in PATCH_SOURCES:
            errors.append(f"target.source 只能是 {'/'.join(PATCH_SOURCES)}")
        norm_target["source"] = source
        for key in ("report_id", "question_id"):
            try:
                norm_target[key] = _safe_component(target.get(key), f"target.{key}")
            except ValueError as exc:
                errors.append(str(exc))
        paper_id = target.get("paper_id")
        if paper_id is not None:
            try:
                norm_target["paper_id"] = _safe_component(paper_id, "target.paper_id")
            except ValueError as exc:
                errors.append(str(exc))
        if source == "homework" and paper_id is not None:
            errors.append("作业补丁的 target.paper_id 必须为 null")

    display = data.get("display_hint", {})
    norm_display: Dict[str, str] = {}
    if _strict_keys(display, ("report_title", "question_number"), (), "display_hint", errors):
        for key in ("report_title", "question_number"):
            if key in display:
                if not isinstance(display[key], str):
                    errors.append(f"display_hint.{key} 必须是字符串")
                else:
                    norm_display[key] = display[key]

    operations = data.get("operations")
    norm_ops: List[Dict[str, Any]] = []
    if not isinstance(operations, list) or not operations:
        errors.append("operations 必须是非空数组")
        operations = []
    seen_fields: set = set()
    seen_ops: set = set()
    for idx, op in enumerate(operations):
        where = f"operations[{idx}]"
        if not _strict_keys(op, ("op_id", "field", "mode", "value", "source", "base_sha256"), ("op_id", "field", "value", "source"), where, errors):
            continue
        op_id = op.get("op_id")
        if not isinstance(op_id, str) or not op_id.strip():
            errors.append(f"{where}.op_id 必须是非空字符串")
            op_id = ""
        else:
            op_id = op_id.strip()
            if op_id in seen_ops:
                errors.append(f"{where}.op_id 重复：{op_id}")
            seen_ops.add(op_id)
        field = op.get("field")
        if field not in FIELDS:
            errors.append(f"{where}.field 不允许：{field}（仅允许 {', '.join(FIELDS)}）")
            continue
        if field in seen_fields:
            errors.append(f"{where}: 同一补丁中 field={field} 只能有一条操作")
            continue
        seen_fields.add(field)
        mode = op.get("mode", "fill_missing")
        if mode not in OP_MODES:
            errors.append(f"{where}.mode 只能是 {'/'.join(OP_MODES)}")
        source_norm = _validate_source(op.get("source"), f"{where}.source", errors)
        value_norm = _validate_op_value(field, op.get("value"), f"{where}.value", errors, embedded=True)
        if mode == "override":
            base = op.get("base_sha256")
            if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{64}", base):
                errors.append(f"{where}.base_sha256 是 override 必填的 64 位小写 SHA-256")
                base = ""
        else:
            if "base_sha256" in op:
                errors.append(f"{where}.base_sha256 仅 override 使用")
            base = ""
        normalized_op: Dict[str, Any] = {
            "op_id": op_id,
            "field": field,
            "mode": mode,
            "value": value_norm,
            "source": source_norm,
        }
        if mode == "override":
            normalized_op["base_sha256"] = base
        norm_ops.append(normalized_op)

    if original_fields is not None:
        normalized_original = normalize_original_fields(original_fields)
        for op in norm_ops:
            if op["mode"] == "fill_missing":
                state = field_state(op["field"], normalized_original.get(op["field"]))
                if state == "complete":
                    errors.append(
                        f"fill_missing 不允许用于平台原始已完整的字段 {op['field']}；确需替换请改用 override 并提供 base_sha256"
                    )
    if original_states is not None:
        for op in norm_ops:
            if op["mode"] == "fill_missing" and original_states.get(op["field"]) == "complete":
                errors.append(
                    f"fill_missing 不允许用于平台原始已完整的字段 {op['field']}；确需替换请改用 override 并提供 base_sha256"
                )
    if errors:
        raise PatchValidationError(errors)
    return {
        "format": PATCH_FORMAT,
        "format_version": PATCH_FORMAT_VERSION,
        "patch_id": patch_id,
        "revision": revision,
        "enabled": enabled,
        "created_at": created,
        "updated_at": updated,
        "target": norm_target,
        "display_hint": norm_display,
        "operations": norm_ops,
    }


# ------------------------------------------------------------------ 独立补丁库
def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".zxpatch-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".zxpatch-img-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


class PatchStore:
    """独立补丁库，默认 ``<程序目录>/config/report_patches``。

    活动库在 ``patches/``，停用/归档在 ``archive/``；路径只是方便定位，
    真正绑定与匹配永远以文件内 ``target`` 为准。
    """

    def __init__(self, root: Any = None):
        self.root = Path(root) if root is not None else config_dir() / "report_patches"
        self.patches_dir = self.root / "patches"
        self.archive_dir = self.root / "archive"

    def _relative(self, patch: Mapping[str, Any]) -> Path:
        target = patch["target"]
        parts = [target["source"], target["report_id"]]
        if target.get("paper_id"):
            parts.append(target["paper_id"])
        parts.append(str(target["question_id"]) + PATCH_SUFFIX)
        return Path(*parts)

    def canonical_path(self, patch: Mapping[str, Any], *, archived: Optional[bool] = None) -> Path:
        base = self.archive_dir if (archived if archived is not None else not patch.get("enabled", True)) else self.patches_dir
        return base / self._relative(patch)

    @staticmethod
    def dump_patch(patch: Mapping[str, Any]) -> str:
        return json.dumps(patch, ensure_ascii=False, indent=2) + "\n"

    def _scan_dir(self, base: Path, archived: bool) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        if not base.is_dir():
            return entries
        for path in sorted(base.rglob("*" + PATCH_SUFFIX)):
            if not path.is_file():
                continue
            try:
                raw_text = path.read_text(encoding="utf-8")
                raw = json.loads(raw_text)
                patch = validate_patch(raw)
                desired = self.canonical_path(patch, archived=archived)
                alt = desired.with_name(
                    f"{patch['target']['question_id']}.{patch['patch_id']}{PATCH_SUFFIX}"
                )
                if path not in (desired, alt):
                    raise PatchValidationError(
                        "补丁文件位置与 target/patch_id/enabled 不一致（可能被误复制到其他报告或活动/归档目录）"
                    )
                entries.append({"path": path, "archive": archived, "patch": patch, "raw": raw, "error": ""})
            except (OSError, UnicodeDecodeError, ValueError, PatchError) as exc:
                raw: Any = None
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    pass
                entries.append({"path": path, "archive": archived, "patch": None, "raw": raw, "error": str(exc)})
        return entries

    def scan(self) -> List[Dict[str, Any]]:
        return self._scan_dir(self.archive_dir, True) + self._scan_dir(self.patches_dir, False)

    def list(self, *, include_invalid: bool = True) -> List[Dict[str, Any]]:
        rows = self.scan()
        return rows if include_invalid else [r for r in rows if r.get("patch")]

    def _find(self, patch_id: str) -> List[Dict[str, Any]]:
        try:
            wanted = str(uuid.UUID(str(patch_id)))
        except (ValueError, TypeError):
            raise PatchStoreError(f"非法 patch_id：{patch_id}")
        return [
            row for row in self.scan()
            if (row.get("patch") or {}).get("patch_id") == wanted
        ]

    def _binding_error(self, existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> Optional[str]:
        old, new = existing.get("target") or {}, incoming.get("target") or {}
        for key in ("source", "report_id", "paper_id", "question_id"):
            if old.get(key) != new.get(key):
                return f"补丁 {incoming.get('patch_id')} 的绑定目标 {key} 不可修改；改变归属请新建补丁"
        return None

    @staticmethod
    def _same_content(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        # 启停状态/更新时间属于管理元数据；同修订的内容比较忽略 enabled/updated_at。
        aa, bb = copy.deepcopy(dict(a)), copy.deepcopy(dict(b))
        for obj in (aa, bb):
            obj.pop("updated_at", None)
            obj.pop("enabled", None)
        return canonical_json(aa) == canonical_json(bb)

    def import_patch(self, data: Any) -> Dict[str, Any]:
        """导入/修订一份已校验或原始补丁，返回 action/path/patch。"""
        patch = validate_patch(data)
        existing_rows = self._find(patch["patch_id"])
        if len(existing_rows) > 1:
            raise PatchStoreError(f"补丁库中 patch_id={patch['patch_id']} 出现多份，请先人工处理")
        if existing_rows:
            row = existing_rows[0]
            if row["patch"] is None:
                raise PatchStoreError(f"同 ID 的已有补丁损坏：{row['path']}")
            existing = row["patch"]
            err = self._binding_error(existing, patch)
            if err:
                raise PatchStoreError(err)
            if patch["revision"] < existing["revision"]:
                raise PatchStoreError(
                    f"修订号回退：已存在修订 {existing['revision']}，拒绝修订 {patch['revision']}"
                )
            if patch["revision"] == existing["revision"]:
                if self._same_content(existing, patch):
                    return {"action": "unchanged", "path": row["path"], "patch": existing}
                raise PatchStoreError(
                    f"同一修订号 {patch['revision']} 的内容不同；编辑已有补丁必须递增 revision"
                )
            # 递增修订：保留目标绑定，按新 enabled 决定活动/归档位置。
            new_path = self._choose_path(patch, row["path"])
            _atomic_write_text(new_path, self.dump_patch(patch))
            if row["path"] != new_path and row["path"].exists():
                row["path"].unlink()
            return {"action": "updated", "path": new_path, "patch": patch}

        new_path = self._choose_path(patch, None)
        _atomic_write_text(new_path, self.dump_patch(patch))
        return {"action": "created", "path": new_path, "patch": patch}

    def import_file(self, path: Any) -> Dict[str, Any]:
        source = Path(path)
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise PatchStoreError(f"读取补丁失败 {source}: {exc}")
        return self.import_patch(data)

    def import_path(self, path: Any) -> List[Dict[str, Any]]:
        """导入单份 JSON、ZIP 备份或目录下全部 ``.zxpatch.json``。"""
        source = Path(path)
        if source.is_dir():
            return [self.import_file(p) for p in sorted(source.rglob("*" + PATCH_SUFFIX))]
        if source.suffix.lower() == ".zip":
            results: List[Dict[str, Any]] = []
            try:
                with zipfile.ZipFile(source) as zf:
                    for name in sorted(zf.namelist()):
                        if not name.lower().endswith(PATCH_SUFFIX) or name.endswith("/"):
                            continue
                        # 备份包只读内部 JSON，不按包内路径解压落盘。
                        raw = zf.read(name).decode("utf-8")
                        results.append(self.import_patch(json.loads(raw)))
            except (OSError, UnicodeDecodeError, ValueError, zipfile.BadZipFile) as exc:
                raise PatchStoreError(f"读取补丁备份失败 {source}: {exc}")
            return results
        return [self.import_file(source)]

    def _choose_path(self, patch: Mapping[str, Any], existing_path: Optional[Path]) -> Path:
        desired = self.canonical_path(patch)
        if existing_path is not None and existing_path == desired:
            return desired
        if not desired.exists():
            return desired
        # 同 ID 修订旧文件可能仍在 desired；由调用方比较后处理。
        try:
            current = json.loads(desired.read_text(encoding="utf-8"))
            if current.get("patch_id") == patch.get("patch_id"):
                return desired
        except Exception:  # noqa: BLE001
            pass
        # 不同补丁身份争用同一目标：不覆盖；加 patch_id 后缀共存，由合并器判 field_conflict。
        alt = desired.with_name(f"{patch['target']['question_id']}.{patch['patch_id']}{PATCH_SUFFIX}")
        if alt.exists():
            try:
                current = json.loads(alt.read_text(encoding="utf-8"))
                if current.get("patch_id") == patch.get("patch_id"):
                    return alt
            except Exception:  # noqa: BLE001
                pass
            raise PatchStoreError(f"补丁落盘冲突，目标文件已存在：{alt}")
        return alt

    def get(self, patch_id: str) -> Optional[Dict[str, Any]]:
        rows = self._find(patch_id)
        if not rows:
            return None
        return rows[0]

    def set_enabled(self, patch_id: str, enabled: bool) -> Dict[str, Any]:
        rows = self._find(patch_id)
        if not rows:
            raise PatchStoreError(f"找不到补丁 {patch_id}")
        if len(rows) > 1:
            raise PatchStoreError(f"补丁 ID {patch_id} 不唯一，请先处理重复文件")
        row = rows[0]
        if row["patch"] is None:
            raise PatchStoreError(f"补丁损坏，无法切换状态：{row['error']}")
        patch = copy.deepcopy(row["patch"])
        patch["enabled"] = bool(enabled)
        patch["updated_at"] = _now_iso()
        desired = self.canonical_path(patch, archived=not enabled)
        if desired.exists() and row["path"] != desired:
            # 不覆盖另一身份的文件。
            desired = desired.with_name(f"{patch['target']['question_id']}.{patch['patch_id']}{PATCH_SUFFIX}")
        _atomic_write_text(desired, self.dump_patch(patch))
        if row["path"] != desired and row["path"].exists():
            row["path"].unlink()
        return {"action": "enabled" if enabled else "disabled", "path": desired, "patch": patch}

    enable = lambda self, patch_id: self.set_enabled(patch_id, True)
    restore = enable
    disable = lambda self, patch_id: self.set_enabled(patch_id, False)
    archive = disable

    def remove_for_tests(self, patch_id: str) -> None:  # pragma: no cover - 管理辅助
        for row in self._find(patch_id):
            row["path"].unlink(missing_ok=True)

    def export_bundle(self, out_path: Any, *, patch_ids: Optional[Sequence[str]] = None) -> Path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        wanted = None
        if patch_ids:
            wanted = {str(uuid.UUID(str(x))) for x in patch_ids}
        rows = [r for r in self.scan() if r.get("patch") and (wanted is None or r["patch"]["patch_id"] in wanted)]
        if wanted is not None and len(rows) != len(wanted):
            found = {r["patch"]["patch_id"] for r in rows}
            missing = sorted(wanted - found)
            raise PatchStoreError(f"找不到补丁：{', '.join(missing)}")
        fd, tmp_name = tempfile.mkstemp(prefix=".zxpatch-zip-", suffix=".tmp", dir=str(target.parent))
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp_name, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for row in rows:
                    try:
                        arc = row["path"].relative_to(self.root).as_posix()
                    except ValueError:
                        arc = row["path"].name
                    zf.writestr(arc, row["path"].read_bytes())
            os.replace(tmp_name, target)
        finally:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
        return target

    def entries_for_report(self, source: str, report_id: str) -> List[Dict[str, Any]]:
        """返回归属本报告的库记录（含停用/归档及带路径提示的损坏文件）。"""
        out: List[Dict[str, Any]] = []
        for row in self.scan():
            patch = row.get("patch")
            if patch is not None:
                t = patch.get("target") or {}
                if t.get("source") == source and t.get("report_id") == report_id:
                    out.append(row)
                continue
            # 损坏文件：尽量按目录归属过滤，避免把别份报告的坏文件重复警告到每份报告。
            try:
                rel = row["path"].relative_to(self.archive_dir if row["archive"] else self.patches_dir)
                parts = rel.parts
                if len(parts) >= 3 and parts[0] == source and parts[1] == report_id:
                    out.append(row)
            except ValueError:
                continue
        return out


# ------------------------------------------------------------------ 合并
def _markdown_to_plain(markdown: str) -> str:
    text = str(markdown or "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _release_patch_images(
    images: Sequence[Mapping[str, Any]], assets_dir: Optional[Path], assets_prefix: str
) -> List[str]:
    """释放一条操作的图片；要么这一条操作的全部图片都落盘，要么全部撤回。"""
    paths: List[str] = []
    created: List[Path] = []
    try:
        for image in images:
            sha = image["sha256"]
            ext = _MEDIA_EXT[image["media_type"]]
            name = f"patch_{sha}.{ext}"
            if assets_dir is None:
                paths.append(f"zxpatch://{name}")
                continue
            raw_bytes = base64.b64decode(image["data_base64"])
            destination = assets_dir / name
            assets_dir.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                # 内容寻址文件已存在且一致就复用；不一致说明资产目录被破坏或
                # 发生意外碰撞，不能静默覆盖，也不能把非本补丁内容当成本次结果。
                existing = destination.read_bytes()
                if len(existing) != len(raw_bytes) or hashlib.sha256(existing).hexdigest() != sha:
                    raise OSError(f"已存在的补丁图片与内容哈希不符：{destination.name}")
            else:
                _atomic_write_bytes(destination, raw_bytes)
                created.append(destination)
            relative = f"{assets_prefix.rstrip('/')}/{name}" if assets_prefix else name
            if relative not in paths:
                paths.append(relative)
    except Exception:
        # 一条操作是原子单位：第二张图写入失败时，撤回本次操作刚写出的第一张，
        # 不留下“半套题图”。复用的旧文件不属于本次新建，不删除。
        for path in reversed(created):
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return paths


def _resolve_patch_markdown(markdown: str, images: Sequence[Mapping[str, Any]], paths: Sequence[str]) -> str:
    """把补丁 Markdown 中的容器内图片名换成最终导出路径（仅校验过的 filename）。"""
    by_name = {str(image["filename"]): path for image, path in zip(images, paths)}
    if not by_name or "![" not in markdown:
        return markdown

    def replace(match: re.Match) -> str:
        whole = match.group(0)
        destination = match.group("destination").strip()
        if destination.startswith("<") and destination.endswith(">"):
            destination = destination[1:-1].strip()
        target = destination.split(None, 1)[0] if destination else ""
        resolved = by_name.get(target)
        if resolved is None:
            return whole
        # 保留人工写的标题/替代文字，只改图片目标；落盘名不含空白或右括号。
        return f"{match.group('prefix')}{resolved})"

    pattern = re.compile(r"(?P<prefix>!\[[^\]]*\]\()(?P<destination>[^)]*)\)")
    return pattern.sub(replace, markdown)


def _resolved_patch_value(
    op: Mapping[str, Any], assets_dir: Optional[Path], assets_prefix: str
) -> Any:
    field = op["field"]
    value = copy.deepcopy(op["value"])
    if field == "knowledge_points":
        return value
    original_images = list(value.get("images") or [])
    resolved_images = _release_patch_images(original_images, assets_dir, assets_prefix)
    value["markdown"] = _resolve_patch_markdown(str(value.get("markdown") or ""), original_images, resolved_images)
    value["images"] = resolved_images
    value["text"] = str(value.get("text") or _markdown_to_plain(value["markdown"]))
    return value


def _status_entry(op: Mapping[str, Any], patch: Mapping[str, Any], result: str, **extra: Any) -> Dict[str, Any]:
    entry = {
        "patch_id": patch["patch_id"],
        "revision": patch["revision"],
        "op_id": op.get("op_id", ""),
        "field": op.get("field", ""),
        "mode": op.get("mode", "fill_missing"),
        "result": result,
    }
    entry.update(extra)
    return entry


def apply_report_patches(
    report: Mapping[str, Any],
    patches: Optional[Iterable[Any]] = None,
    *,
    store: Optional[PatchStore] = None,
    assets_dir: Any = None,
    assets_prefix: str = "paper.assets",
) -> Dict[str, Any]:
    """按字段合并补丁，返回全新报告字典；绝不修改传入对象。

    ``patches`` 可直接传补丁数据（未经校验也行）；不传而给 ``store`` 时按报告 ID
    加载活动库+归档库里的本报告补丁。补丁图片只在操作成功应用时释放到
    ``assets_dir``（使用内容哈希命名），不会先写半套再校验。
    """
    out = copy.deepcopy(dict(report))
    source = str(out.get("report_source") or ("homework" if out.get("kind") == "homework" else "exam"))
    if source not in PATCH_SOURCES:
        source = "exam"
    if source == "homework":
        report_id = str(out.get("report_id") or (out.get("homework") or {}).get("homeworkId") or (out.get("info") or {}).get("hwId") or (out.get("detail") or {}).get("hwId") or "")
    else:
        report_id = str(out.get("report_id") or out.get("examId") or "")
    out["report_id"] = report_id
    out["report_source"] = source
    out["schema_version"] = REPORT_SCHEMA_VERSION
    questions: List[Dict[str, Any]] = out.get("questions") or []
    if not questions:
        raise PatchError("报告尚未结构化（缺少 questions），请先用对应 build_* 函数生成")
    out.setdefault("patch_issues", [])
    if not isinstance(out["patch_issues"], list):
        out["patch_issues"] = []

    candidates: List[Tuple[Mapping[str, Any], str]] = []
    if patches is not None:
        for raw in patches:
            try:
                patch = validate_patch(raw)
                candidates.append((patch, ""))
            except PatchValidationError as exc:
                raw_target = raw.get("target") if isinstance(raw, Mapping) else None
                if isinstance(raw_target, Mapping) and raw_target.get("report_id") == report_id:
                    out["patch_issues"].append({
                        "patch_id": str(raw.get("patch_id") or "") if isinstance(raw, Mapping) else "",
                        "result": "invalid",
                        "message": str(exc),
                    })
                elif not isinstance(raw_target, Mapping):
                    out["patch_issues"].append({"patch_id": "", "result": "invalid", "message": str(exc)})
    if store is not None:
        for row in store.entries_for_report(source, report_id):
            if row.get("patch") is not None:
                candidates.append((row["patch"], str(row["path"])))
            else:
                out["patch_issues"].append({
                    "patch_id": "",
                    "result": "invalid",
                    "path": str(row["path"]),
                    "message": row.get("error") or "补丁损坏",
                })

    q_by_id: Dict[str, List[Dict[str, Any]]] = {}
    for q in questions:
        # 每次合并都从不可变的 original 重新起算，保证重复调用/重复导出幂等；
        # 这样平台后来补齐字段、补丁被停用或修订后，不会残留上次的 effective 或旧图片路径。
        original = copy.deepcopy(q.get("original") or {})
        previous_effective_states = dict(((q.get("completeness") or {}).get("effective") or {}))
        previous_provenance = q.get("provenance") or {}
        q["original"] = original
        hashes = q.get("original_sha256")
        if not isinstance(hashes, dict) or any(field not in hashes for field in FIELDS):
            # 新生成的报告在 make_question_v2 中已经固定摘要；此处兼容早期 v2 报告。
            old_hashes = dict(hashes or {})
            for field in FIELDS:
                if field not in old_hashes:
                    old_hashes[field] = field_sha256(original.get(field))
            q["original_sha256"] = old_hashes
            hashes = old_hashes
        q["effective"] = copy.deepcopy(original)
        q["provenance"] = {field: {"origin": "platform"} for field in FIELDS}
        q["patch_status"] = []
        old_states = ((q.get("completeness") or {}).get("platform") or {})
        if not all(field in old_states for field in FIELDS):
            old_states = assess_original_fields(original)
        q["completeness"] = {"platform": dict(old_states), "effective": dict(old_states)}
        # 下载失败是一种“本次/最近一次获取”的资源可用性，不是平台状态。
        # 重新合并时保留它；否则先 mark_unavailable_images 再 apply 会被重置回 complete。
        # 平台后续真正补齐字段时，标记函数不再会命中，自然恢复 complete。
        for field in FIELDS:
            if (
                (previous_provenance.get(field) or {}).get("origin", "platform") == "platform"
                and previous_effective_states.get(field) == "unavailable"
                and old_states.get(field) == "complete"
            ):
                q["completeness"]["effective"][field] = "unavailable"
        q_by_id.setdefault(str(q.get("question_id") or ""), []).append(q)

    buckets: Dict[Tuple[int, str], List[Tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    for patch, path in candidates:
        target = patch["target"]
        if target["report_id"] != report_id:
            continue
        base_issue = {
            "patch_id": patch["patch_id"], "revision": patch["revision"],
            "source": target.get("source"), "report_id": target.get("report_id"),
        }
        if target.get("source") != source:
            out["patch_issues"].append({**base_issue, "result": "orphan", "message": "补丁来源与该报告不一致"})
            continue
        matches = list(q_by_id.get(str(target.get("question_id") or "")) or [])
        if source == "exam":
            paper_id = target.get("paper_id")
            if paper_id is not None:
                matches = [q for q in matches if str(q.get("paper_id") or "") == str(paper_id)]
            elif len(matches) > 1:
                matches = []  # 多试卷重名题目且未指定 paper_id：不猜
        if len(matches) != 1:
            reason = "题目 ID 不在该报告" if not q_by_id.get(str(target.get("question_id") or "")) else "试卷 ID 不匹配或题目 ID 不唯一"
            out["patch_issues"].append({**base_issue, "result": "orphan", "question_id": target.get("question_id"), "paper_id": target.get("paper_id"), "message": reason})
            continue
        question = matches[0]
        if not patch.get("enabled", True):
            for op in patch.get("operations") or []:
                question["patch_status"].append(_status_entry(op, patch, "disabled", message="补丁已停用/归档，不参与应用"))
            continue
        for op in patch["operations"]:
            # 绑定到具体题目对象：同一 topicId 出现在多份试卷时也不会串题。
            buckets.setdefault((id(question), op["field"]), []).append((patch, op))

    assets_path = Path(assets_dir) if assets_dir is not None else None
    for (question_object_id, field), items in buckets.items():
        question = next((q for q in questions if id(q) == question_object_id), None)
        if question is None:
            continue
        if len(items) > 1:
            patch_ids = list(dict.fromkeys(p["patch_id"] for p, _op in items))
            for patch, op in items:
                question["patch_status"].append(_status_entry(
                    op, patch, "field_conflict",
                    competing_patch_ids=patch_ids,
                    message="多份活动补丁争用同一目标字段，整字段不应用",
                ))
            continue
        patch, op = items[0]
        platform_state = ((question.get("completeness") or {}).get("platform") or {}).get(field)
        if platform_state is None:
            platform_state = field_state(field, (question.get("original") or {}).get(field))
        mode = op.get("mode", "fill_missing")
        should_apply = False
        failure: Dict[str, Any] = {}
        if mode == "fill_missing":
            if platform_state in ("missing", "default_only"):
                should_apply = True
            else:
                question["patch_status"].append(_status_entry(op, patch, "superseded_by_platform", message="平台已提供实质内容，补缺补丁本次不应用"))
        elif mode == "override":
            # 优先用生成报告时（URL 本地化前）固定下来的摘要；这样无论当前内存里
            # 是远程 URL 还是导出后的 paper.assets 相对路径，比较的都是同一份平台原文。
            current_hash = str((question.get("original_sha256") or {}).get(field) or "")
            if not current_hash:
                current_hash = field_sha256((question.get("original") or {}).get(field))
            if hmac.compare_digest(current_hash, str(op.get("base_sha256") or "")):
                should_apply = True
            else:
                question["patch_status"].append(_status_entry(
                    op, patch, "platform_conflict", base_sha256=op.get("base_sha256"),
                    current_sha256=current_hash, message="平台原始字段已变化，旧覆盖不应用，保留平台最新值",
                ))
        if should_apply:
            try:
                effective_value = _resolved_patch_value(op, assets_path, assets_prefix)
            except (OSError, ValueError, binascii.Error) as exc:
                question["patch_status"].append(_status_entry(op, patch, "invalid", message=f"补丁值或图片释放失败：{exc}"))
                continue
            original = question.setdefault("original", {})
            # original 绝不被补丁改写；平台状态也保持真实。
            question.setdefault("effective", {})[field] = effective_value
            question.setdefault("provenance", {})[field] = {
                "origin": "patch",
                "patch_id": patch["patch_id"],
                "revision": patch["revision"],
                "op_id": op["op_id"],
                "mode": mode,
                "source": copy.deepcopy(op.get("source") or {}),
            }
            question["patch_status"].append(_status_entry(op, patch, "applied", source_kind=(op.get("source") or {}).get("kind")))
            if field == "knowledge_points":
                question["completeness"]["effective"][field] = _kp_state(effective_value)
            else:
                question["completeness"]["effective"][field] = field_state(field, effective_value)

    for question in questions:
        provenance = question.get("provenance") or {}
        states = ((question.get("completeness") or {}).get("effective") or {})
        for field in FIELDS:
            origin = (provenance.get(field) or {}).get("origin", "platform")
            if origin == "platform":
                # 未应用补丁：最终内容就是平台原始字段，沿用其真实状态（含标注图不算题干）。
                # 可下载失败是资源可用性：保留 unavailable，不误报成平台缺失或重新完整。
                if states.get(field) != "unavailable":
                    states[field] = ((question.get("completeness") or {}).get("platform") or {}).get(field, states.get(field))
            else:
                states[field] = _kp_state(question["effective"].get(field)) if field == "knowledge_points" else field_state(field, question["effective"].get(field))
        question.setdefault("completeness", {})["effective"] = states
    refresh_report_completeness(out)
    return out


def mark_unavailable_images(report: Dict[str, Any], failed_urls: Iterable[str]) -> Dict[str, Any]:
    """下载失败只标“暂不可用”，不算平台缺漏、不让补缺补丁误触发。

    必须在应用补丁之后调用；仅当字段没有可读文本、所有图片都下载失败时生效。
    """
    failed = {str(u) for u in failed_urls if u}
    questions = report.get("questions") or []
    for q in questions:
        eff = q.get("effective") or {}
        prov = q.get("provenance") or {}
        states = ((q.get("completeness") or {}).get("effective") or {})
        for field in CONTENT_FIELDS:
            if (prov.get(field) or {}).get("origin") != "platform" or not states.get(field) == "complete":
                continue
            value = eff.get(field) or {}
            readable_text = str(value.get("text") or "").strip()
            if readable_text and not is_placeholder_text(readable_text):
                continue
            md = str(value.get("markdown") or "")
            embedded = re.findall(r"!\[[^\]]*\]\(([^)\s]+)", md)
            if embedded:
                # Markdown 自带图片链接：只有链接也全失败才不可用。
                non_image_text = _strip_markup_for_placeholder(md)
                if non_image_text and not is_placeholder_text(md):
                    continue
                if not embedded or any(u not in failed for u in embedded):
                    continue
            else:
                visible = _strip_markup_for_placeholder(md)
                if visible and not is_placeholder_text(visible):
                    continue
            images = [str(u) for u in (value.get("images") or []) if str(u or "").strip()]
            if not images or any(u not in failed for u in images):
                continue
            states[field] = "unavailable"
        q.setdefault("completeness", {})["effective"] = states
    refresh_report_completeness(report)
    return report


# ------------------------------------------------------------------ 考试报告规范化
def _clean_md(text: Any) -> str:
    raw = str(text or "").replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines: List[str] = []
    for line in raw.split("\n"):
        line = line.strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
        else:
            lines.append(line)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _plain_from_markdown(markdown: str) -> str:
    return _markdown_to_plain(markdown)


def _looks_like_image_ref(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    if text.startswith(("http://", "https://", "data:image/", "zxpatch://")):
        return True
    bare = text.split("?", 1)[0].split("#", 1)[0].lower()
    return bare.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".jfif")) or any(
        p in text for p in ("paper.assets/", "report.assets/")
    )


def _split_exam_refs(value: Any) -> List[str]:
    if value in (None, "", [], {}):
        return []
    if isinstance(value, dict):
        for key in ("url", "imgUrl", "imageUrl", "path"):
            if value.get(key):
                return _split_exam_refs(value.get(key))
        return []
    if isinstance(value, list):
        out: List[str] = []
        for entry in value:
            out.extend(_split_exam_refs(entry))
        return list(dict.fromkeys(out))
    text = str(value).strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, (list, dict)):
            return _split_exam_refs(parsed)
    if _looks_like_image_ref(text):
        return [text]
    return []


def _exam_answer_fields(raw: Any, *, html_fallback: Any = None, extra_images: Any = None, images: List[str]) -> Dict[str, Any]:
    """把考试报告的 userAnswer/standardAnswer 等规范成统一内容对象。"""
    remaining = copy.deepcopy(raw)
    # 文本答案若是 JSON URL 数组，视作图片；普通字母答案保持文本。
    if isinstance(remaining, str) and remaining.strip().startswith("["):
        try:
            parsed = json.loads(remaining)
            if isinstance(parsed, list) and parsed and all(_split_exam_refs(x) for x in parsed):
                remaining = parsed
        except ValueError:
            pass
    if isinstance(remaining, (list, dict)):
        refs = _split_exam_refs(remaining)
        if refs:
            for u in refs:
                if u not in images:
                    images.append(u)
            return {"text": "", "markdown": "\n".join(f"![]({u})" for u in refs), "images": list(dict.fromkeys(images))}
        remaining = ""
    text = str(remaining or "").strip()
    if text and _looks_like_image_ref(text):
        if text not in images:
            images.append(text)
        return {"text": "", "markdown": f"![]({text})", "images": list(dict.fromkeys(images))}
    md = ""
    body = text
    if not body and html_fallback not in (None, "", [], {}):
        raw_html = str(html_fallback)
        if re.search(r"<[A-Za-z][^>]*>", raw_html):
            md = _clean_md(html_to_markdown(raw_html, collect_images=images))
            body = _plain_from_markdown(md)
        else:
            body = raw_html.strip()
    if body and not md:
        if re.search(r"<[A-Za-z][^>]*>", body):
            md = _clean_md(html_to_markdown(body, collect_images=images))
        else:
            md = body
            text_clean = _plain_from_markdown(body)
            if text_clean:
                text = text_clean if not text else text
    if not text and md:
        text = _plain_from_markdown(md)
    for u in _split_exam_refs(extra_images):
        if u not in images:
            images.append(u)
    if images and md and "![" not in md:
        md = md + "\n\n" + "\n".join(f"![]({u})" for u in images)
    return {"text": text, "markdown": md, "images": list(dict.fromkeys(images))}


def _exam_related_knowledge(topic: Mapping[str, Any]) -> List[Dict[str, Any]]:
    groups = topic.get("relatedKnowledgeGroups")
    if isinstance(groups, str):
        try:
            groups = json.loads(groups)
        except ValueError:
            try:
                groups = ast.literal_eval(groups)
            except (ValueError, SyntaxError):
                groups = []
    if isinstance(groups, dict):
        groups = [groups]
    out: List[Dict[str, Any]] = []
    if not isinstance(groups, list):
        return out
    for group in groups:
        if not isinstance(group, dict):
            continue
        for item in group.get("relatedKnowledges") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("knowledgeName") or "").strip()
            if not name:
                continue
            entry: Dict[str, Any] = {"name": name}
            code = str(item.get("id") or item.get("code") or item.get("knowledgeCode") or "").strip()
            if code:
                entry["code"] = code
            out.append(entry)
    # 同名去重
    unique: Dict[str, Dict[str, Any]] = {}
    for entry in out:
        unique.setdefault(entry["name"], entry)
    return list(unique.values())


def normalize_exam_question(topic: Mapping[str, Any], *, index: int, paper: Mapping[str, Any]) -> Dict[str, Any]:
    q_images = _split_exam_refs(topic.get("topicImgUrl"))
    raw_content = topic.get("contentHtml") or ""
    question_md = ""
    if raw_content:
        raw_text = str(raw_content)
        if re.search(r"<[A-Za-z][^>]*>", raw_text):
            question_md = _clean_md(html_to_markdown(raw_text, collect_images=q_images))
        else:
            question_md = _clean_md(raw_text)
    if q_images and question_md and "![" not in question_md:
        question_md = question_md + "\n\n" + "\n".join(f"![]({u})" for u in q_images)
    question = {"text": _plain_from_markdown(question_md), "markdown": question_md, "images": list(dict.fromkeys(q_images))}

    my_images: List[str] = []
    my = _exam_answer_fields(topic.get("userAnswer"), images=my_images)
    ref_images: List[str] = []
    ref = _exam_answer_fields(topic.get("standardAnswer"), html_fallback=topic.get("answerHtml"), images=ref_images)
    ana_images = _split_exam_refs(topic.get("topicAnalysisImgUrl"))
    raw_analysis = topic.get("analysisHtml") or ""
    analysis_md = ""
    if raw_analysis:
        raw_text = str(raw_analysis)
        if re.search(r"<[A-Za-z][^>]*>", raw_text):
            analysis_md = _clean_md(html_to_markdown(raw_text, collect_images=ana_images))
        else:
            analysis_md = _clean_md(raw_text)
    if ana_images and analysis_md and "![" not in analysis_md:
        analysis_md = analysis_md + "\n\n" + "\n".join(f"![]({u})" for u in ana_images)
    analysis = {"text": _plain_from_markdown(analysis_md), "markdown": analysis_md, "images": list(dict.fromkeys(ana_images))}
    original = {
        "question": question,
        "my_answer": my,
        "reference_answer": ref,
        "analysis": analysis,
        "knowledge_points": _exam_related_knowledge(topic),
    }
    meta = {
        "index": index,
        "number": str(topic.get("topicNumber") or topic.get("disTitleNumber") or ""),
        "question_id": str(topic.get("topicId") or "").strip(),
        "topic_id": str(topic.get("topicId") or "").strip(),
        "paper_id": str(paper.get("paperId") or ""),
        "paper_name": str(paper.get("paperName") or ""),
        "subject": str(paper.get("subjectName") or ""),
        "section_name": str(topic.get("sectionName") or ""),
        "question_type": str(topic.get("topicType") or ""),
        "difficulty": str(topic.get("difficult") or topic.get("difficultyValue") or ""),
        "is_correct": topic.get("isCorrect"),
        "status": str(topic.get("state") or ""),
        "score": {
            "student": _score_number(topic.get("score")),
            "standard": _score_number(topic.get("standardScore")),
        },
    }
    return make_question_v2(meta, original)


def _score_number(value: Any) -> Optional[float]:
    """平台的分值是数字字符串（如 "5.0"），统一成数字供页面/JSON 使用。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def build_exam_structured(report: Mapping[str, Any]) -> Dict[str, Any]:
    """从考试报告原始 ``papers[].topics[]`` 生成统一 v2 结构（纯函数）。"""
    out_questions: List[Dict[str, Any]] = []
    index = 0
    for paper in report.get("papers") or []:
        if not isinstance(paper, Mapping):
            continue
        for topic in paper.get("topics") or []:
            if not isinstance(topic, Mapping):
                continue
            index += 1
            out_questions.append(normalize_exam_question(topic, index=index, paper=paper))
    result: Dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_id": str(report.get("examId") or ""),
        "report_kind": "exam",
        "report_source": "exam",
        "questions": out_questions,
    }
    result["completeness"] = {
        "platform": aggregate_completeness(out_questions, "platform"),
        "effective": aggregate_completeness(out_questions, "effective"),
    }
    return result


def provenance_label(provenance: Mapping[str, Any]) -> str:
    """统一来源标签（Markdown/Word/PDF 共用）。"""
    if not provenance or provenance.get("origin") != "patch":
        return ""
    source = provenance.get("source") or {}
    kind = source.get("kind") or "manual"
    if kind == "manual":
        action = "人工填写"
    elif kind == "user_photo":
        action = "实拍照片"
    elif kind == "photo_search":
        bits = [str(source.get("provider") or "").strip(), "用户已确认" if source.get("confirmed_by_user") else ""]
        tail = "，".join(b for b in bits if b)
        action = "拍照搜题" + (f"（{tail}）" if tail else "")
    else:
        action = str(kind)
    if provenance.get("mode") == "override" or source.get("mode") == "override":
        label = f"人工确认覆盖：{action}"
    else:
        label = f"补录：{action}"
    pid = str(provenance.get("patch_id") or "")
    rev = provenance.get("revision")
    trace = f"补丁 {pid[:8]}" if pid else "补丁"
    if rev is not None:
        trace += f" · 修订 {rev}"
    return f"{label} · {trace}"


__all__ = [
    "PATCH_FORMAT", "PATCH_FORMAT_VERSION", "REPORT_SCHEMA_VERSION", "FIELDS", "CONTENT_FIELDS",
    "FIELD_LABELS", "PatchError", "PatchValidationError", "PatchStoreError", "PatchStore",
    "canonical_json", "field_sha256", "field_state", "explain_state", "is_placeholder_text",
    "empty_content", "normalize_original_fields", "assess_original_fields", "make_question_v2",
    "aggregate_completeness", "refresh_report_completeness", "validate_patch",
    "apply_report_patches", "mark_unavailable_images", "build_exam_structured",
    "normalize_exam_question", "provenance_label",
]
