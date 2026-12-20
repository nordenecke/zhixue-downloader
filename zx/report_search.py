"""学情报告阶段 3：本地服务商配置、OCR 与拍照搜题适配器。

本模块不依赖 Tk，也不写入平台报告或补丁库。它负责三件事：

* ``ProviderStore``：把用户主动配置的第三方 OCR / 搜题服务保存在本机独立文件；
  密钥不出现在报告、补丁或导出包中。
* ``recognize_image`` / ``search_candidates``：把不同服务商的响应规范化为
  ``OCRResult`` / ``SearchCandidate``；不假定服务可用，也不把候选当成官方答案。
* ``build_candidate_patch``：只有调用方明确传入 ``confirmed=True``，才以
  ``photo_search`` 来源构造补丁；默认不自动写入任何未确认候选。

第三方请求只发送到用户配置的地址，使用 requests 默认的证书校验。错误信息会
移除密钥和访问令牌；本模块不记录请求正文或凭据。
"""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import requests

from . import report_patches as rp
from . import report_workspace as ws
from .config import config_dir

PROVIDER_FORMAT = "zx-report-providers"
PROVIDER_FORMAT_VERSION = 1
PROVIDER_FILENAME = "report_search_providers.json"
MAX_CANDIDATES = 5
CANDIDATE_FIELDS: Tuple[str, ...] = ("question", "reference_answer", "analysis", "knowledge_points")
CANDIDATE_FIELD_LABELS = {
    "question": "题干",
    "reference_answer": "参考答案",
    "analysis": "解析",
    "knowledge_points": "知识点",
}


class ProviderError(Exception):
    """可向用户展示的 OCR / 搜题错误（已脱敏）。"""


class ProviderConfigError(ValueError):
    """服务商配置无效。"""


class CandidateError(ValueError):
    """候选审核或采纳参数无效。"""


@dataclass(frozen=True)
class ProviderField:
    key: str
    label: str
    kind: str = "text"  # text / secret / url / int
    required: bool = False
    default: str = ""
    placeholder: str = ""
    hint: str = ""
    minimum: Optional[int] = None
    maximum: Optional[int] = None


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    category: str
    name: str
    summary: str
    fields: Tuple[ProviderField, ...]
    caution: str


@dataclass
class OCRResult:
    provider: str
    kind: str
    text: str
    confidence: Optional[float] = None


@dataclass
class SearchCandidate:
    title: str
    question: str = ""
    reference_answer: str = ""
    analysis: str = ""
    knowledge_points: List[str] = None  # type: ignore[assignment]
    url: str = ""
    confidence: Optional[float] = None
    provider: str = ""
    confidence_basis: str = ""

    def __post_init__(self) -> None:
        if self.knowledge_points is None:
            self.knowledge_points = []

    def field_value(self, field: str) -> Any:
        if field == "knowledge_points":
            return list(self.knowledge_points)
        return str(getattr(self, field, "") or "")


def _fields(*items: ProviderField) -> Tuple[ProviderField, ...]:
    return tuple(items)


_TIMEOUT_FIELD = ProviderField("timeout", "超时（秒）", "int", default="60", minimum=5, maximum=300,
                               hint="只限制本次请求的等待时间。")


PROVIDER_SPECS: Dict[str, ProviderSpec] = {
    "ocr_space": ProviderSpec(
        id="ocr_space", category="ocr", name="OCR.Space",
        summary="把题目照片发送给 OCR.Space，返回识别出的文字；密钥和语言可配置。",
        fields=_fields(
            ProviderField("endpoint", "接口地址", "url", True, "https://api.ocr.space/parse/image"),
            ProviderField("api_key", "API Key", "secret", True, placeholder="从服务商控制台获取"),
            ProviderField("language", "识别语言", default="chs", hint="如 chs（中文）、eng（英文）；默认 chs。"),
            ProviderField("engine", "OCR 引擎", default="2", hint="默认 2；具体可用值以 OCR.Space 文档为准。"),
            _TIMEOUT_FIELD,
        ),
        caution="第三方服务；免费额度、收费和可用性以 OCR.Space 为准。照片会发送至该接口。",
    ),
    "baidu_ocr": ProviderSpec(
        id="baidu_ocr", category="ocr", name="百度智能云 OCR",
        summary="用 API Key / Secret Key 换取短期令牌，调用通用文字识别（标准版）接口。",
        fields=_fields(
            ProviderField("endpoint", "OCR 接口地址", "url", True, "https://aip.baidubce.com/rest/2.0/ocr/v1/general_basic"),
            ProviderField("token_endpoint", "令牌地址", "url", True, "https://aip.baidubce.com/oauth/2.0/token"),
            ProviderField("api_key", "API Key（Client ID）", "secret", True),
            ProviderField("api_key_secret", "Secret Key（Client Secret）", "secret", True),
            ProviderField("language_type", "语言类型", default="CHN_ENG", hint="如 CHN_ENG / ENG；以百度 OCR 文档为准。"),
            _TIMEOUT_FIELD,
        ),
        caution="第三方服务；需在百度智能云开通 OCR 并具备相应额度，费用以服务商为准。照片会发送至百度云。",
    ),
    "generic_ocr": ProviderSpec(
        id="generic_ocr", category="ocr", name="通用 JSON OCR 网关",
        summary="发送照片给自建或已授权的兼容网关：POST JSON，返回 {\"text\": \"识别文字\", \"confidence\": 0~1（可选）}。",
        fields=_fields(
            ProviderField("endpoint", "接口地址", "url", True, placeholder="https://你的网关/ocr"),
            ProviderField("api_key", "API Key（可选）", "secret", placeholder="留空则不发送认证头"),
            ProviderField("api_key_header", "认证头名称", default="Authorization"),
            ProviderField("api_key_prefix", "认证值前缀", default="Bearer", placeholder="如 Bearer 或留空"),
            _TIMEOUT_FIELD,
        ),
        caution="只连接你有权使用的网关；按本模块公开的最小 JSON 协议调用，不保证通用兼容。照片会发送至该地址。",
    ),
    "openai_compatible": ProviderSpec(
        id="openai_compatible", category="search", name="OpenAI 兼容对话模型（生成候选）",
        summary="把 OCR 文字交给兼容 /chat/completions 的模型，请它生成候选题干、答案与解析。属于模型作答，不是联网题库检索。",
        fields=_fields(
            ProviderField("base_url", "API Base URL", "url", True, "https://api.openai.com/v1", hint="填写到 /v1；本程序会追加 /chat/completions。"),
            ProviderField("api_key", "API Key", "secret", True),
            ProviderField("model", "模型 ID", True, placeholder="填写你的服务账号实际可用的模型 ID"),
            ProviderField("max_candidates", "最多候选数", "int", default="3", minimum=1, maximum=MAX_CANDIDATES),
            ProviderField("timeout", "超时（秒）", "int", default="90", minimum=5, maximum=300),
        ),
        caution="第三方模型可能答错或编造，置信度只是模型自评，不代表正确率。按服务商计费；本程序不绑定任何特定收费模型。",
    ),
    "generic_http": ProviderSpec(
        id="generic_http", category="search", name="通用 JSON 搜题网关（已授权题库/搜题服务）",
        summary="调用你有权使用的搜题网关：POST JSON（query、images、max_candidates），返回 {\"candidates\": [...]}。",
        fields=_fields(
            ProviderField("endpoint", "接口地址", "url", True, placeholder="https://你的网关/photo-search"),
            ProviderField("api_key", "API Key（可选）", "secret", placeholder="留空则不发送认证头"),
            ProviderField("api_key_header", "认证头名称", default="Authorization"),
            ProviderField("api_key_prefix", "认证值前缀", default="Bearer", placeholder="如 Bearer 或留空"),
            ProviderField("max_candidates", "最多候选数", "int", default="3", minimum=1, maximum=MAX_CANDIDATES),
            _TIMEOUT_FIELD,
        ),
        caution="只连接你有权使用的搜题网关；第三方候选不是平台官方答案，须逐项核对并由你确认。照片和文字会发送至该地址。",
    ),
}
PROVIDER_BY_CATEGORY: Dict[str, Tuple[str, ...]] = {
    "ocr": ("ocr_space", "baidu_ocr", "generic_ocr"),
    "search": ("openai_compatible", "generic_http"),
}
CATEGORY_LABELS = {"ocr": "OCR 识别服务", "search": "拍照搜题服务"}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _scrub(text: Any, secrets: Sequence[str] = ()) -> str:
    out = str(text or "")
    for secret in sorted({str(s) for s in secrets if s and len(str(s)) >= 3}, key=len, reverse=True):
        out = out.replace(secret, "***")
    out = re.sub(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?|(?:access_token|api[_-]?key|apikey|secret)\s*[=:]\s*)([^&\s,;]+)", r"\1***", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out[:400]


def _valid_http_url(value: str) -> bool:
    try:
        parts = urlsplit(str(value).strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname) and not parts.username and not parts.password


def _validate_url(value: str, label: str, errors: List[str]) -> None:
    if not _valid_http_url(value):
        errors.append(f"{label} 必须是 http(s) 地址，且不要在地址里写用户名或密码")


def normalize_instance(raw: Mapping[str, Any], *, _allow_incomplete: bool = False) -> Dict[str, Any]:
    """校验并规范化一个服务实例；不修改入参。错误信息不包含密钥值。

    ``_allow_incomplete`` 仅供 ``new_instance`` 生成尚未填写的配置草稿；保存时始终严格校验。
    """
    if not isinstance(raw, Mapping):
        raise ProviderConfigError("服务商配置必须是 JSON 对象")
    errors: List[str] = []
    kind = str(raw.get("kind") or "")
    spec = PROVIDER_SPECS.get(kind)
    if spec is None:
        raise ProviderConfigError(f"未知服务类型：{kind or '（空）'}")
    ident = str(raw.get("id") or "").strip()
    if not ident:
        ident = uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", ident):
        errors.append("服务配置 ID 格式无效")
    label = str(raw.get("label") or spec.name).strip()
    if not label or len(label) > 80 or any(ord(c) < 32 for c in label):
        errors.append("配置名称必须是 1~80 个字符的单行文字")
        label = spec.name
    enabled_raw = raw.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        errors.append("enabled 必须是布尔值")
    cfg = raw.get("config")
    if cfg is None:
        cfg = {}
    if not isinstance(cfg, Mapping):
        errors.append("config 必须是对象")
        cfg = {}
    normalized_cfg: Dict[str, str] = {}
    for field in spec.fields:
        value_raw = cfg.get(field.key, field.default)
        if value_raw is None:
            value_raw = ""
        if isinstance(value_raw, bool) or not isinstance(value_raw, (str, int, float)):
            errors.append(f"「{field.label}」格式无效")
            value_raw = ""
        value = str(value_raw).strip()
        label_text = f"「{field.label}」"
        if field.required and not value and not _allow_incomplete:
            errors.append(f"{label_text}不能为空")
        if field.kind == "url":
            if value:
                _validate_url(value, label_text, errors)
        elif field.kind == "int":
            if value:
                try:
                    number = int(value)
                except ValueError:
                    errors.append(f"{label_text}必须是整数")
                else:
                    if field.minimum is not None and number < field.minimum:
                        errors.append(f"{label_text}不能小于 {field.minimum}")
                    elif field.maximum is not None and number > field.maximum:
                        errors.append(f"{label_text}不能大于 {field.maximum}")
                    else:
                        value = str(number)
        if field.kind == "secret" or field.key in ("api_key_header", "api_key_prefix"):
            if "\r" in value or "\n" in value or "\x00" in value:
                errors.append(f"{label_text}不能包含换行或控制字符")
        normalized_cfg[field.key] = value
    if errors:
        raise ProviderConfigError("；".join(errors))
    return {
        "id": ident,
        "kind": kind,
        "label": label,
        "enabled": bool(enabled_raw),
        "config": normalized_cfg,
    }


def _empty_document() -> Dict[str, Any]:
    return {
        "format": PROVIDER_FORMAT,
        "format_version": PROVIDER_FORMAT_VERSION,
        "default_ocr": "",
        "default_search": "",
        "providers": [],
    }


class ProviderStore:
    """独立的本机服务商配置。密钥只在此文件里明文保存，不导出、不进日志。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else Path(config_dir()) / PROVIDER_FILENAME

    def load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return _empty_document()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProviderConfigError(f"服务商配置文件无法读取或不是有效 JSON：{exc}") from exc
        if not isinstance(raw, Mapping) or raw.get("format") != PROVIDER_FORMAT:
            raise ProviderConfigError("服务商配置文件格式标识不正确")
        if raw.get("format_version") != PROVIDER_FORMAT_VERSION:
            raise ProviderConfigError("不支持的服务商配置版本")
        providers_raw = raw.get("providers") or []
        if not isinstance(providers_raw, list):
            raise ProviderConfigError("providers 必须是列表")
        providers: List[Dict[str, Any]] = []
        seen: set = set()
        try:
            for item in providers_raw:
                norm = normalize_instance(item)
                if norm["id"] in seen:
                    raise ProviderConfigError(f"服务配置 ID 重复：{norm['id'][:8]}")
                seen.add(norm["id"])
                providers.append(norm)
        except ProviderConfigError as exc:
            raise ProviderConfigError(f"服务商配置无效：{exc}") from exc
        doc = _empty_document()
        doc["providers"] = providers
        for category in ("ocr", "search"):
            default = str(raw.get(f"default_{category}") or "")
            if default and not any(p["id"] == default and PROVIDER_SPECS[p["kind"]].category == category for p in providers):
                default = ""
            doc[f"default_{category}"] = default
        return doc

    def _write(self, doc: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_name = ""
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".report_providers_", suffix=".tmp", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(doc, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, self.path)
        except OSError as exc:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise ProviderConfigError(f"无法写入服务商配置：{exc}") from exc

    def list_instances(self, category: Optional[str] = None, *, enabled_only: bool = False) -> List[Dict[str, Any]]:
        if category is not None and category not in PROVIDER_BY_CATEGORY:
            raise ProviderConfigError(f"未知服务类别：{category}")
        out: List[Dict[str, Any]] = []
        for item in self.load()["providers"]:
            if category is not None and PROVIDER_SPECS[item["kind"]].category != category:
                continue
            if enabled_only and not item["enabled"]:
                continue
            out.append(copy.deepcopy(item))
        return out

    def get(self, ident: str) -> Optional[Dict[str, Any]]:
        for item in self.load()["providers"]:
            if item["id"] == ident:
                return copy.deepcopy(item)
        return None

    def new_instance(self, kind: str, label: Optional[str] = None, *, enabled: bool = True) -> Dict[str, Any]:
        spec = PROVIDER_SPECS.get(kind)
        if spec is None:
            raise ProviderConfigError(f"未知服务类型：{kind}")
        raw = {
            "id": uuid.uuid4().hex,
            "kind": kind,
            "label": label or spec.name,
            "enabled": enabled,
            "config": {field.key: field.default for field in spec.fields},
        }
        return normalize_instance(raw, _allow_incomplete=True)

    def save_instance(self, instance: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = normalize_instance(instance)
        doc = self.load()
        providers = doc["providers"]
        category = PROVIDER_SPECS[normalized["kind"]].category
        replaced = False
        for index, item in enumerate(providers):
            if item["id"] == normalized["id"]:
                # 同一实例不允许悄悄改变类别。
                if PROVIDER_SPECS[item["kind"]].category != category:
                    raise ProviderConfigError("不能把已有配置改为另一类别的服务")
                providers[index] = normalized
                replaced = True
                break
        if not replaced:
            providers.append(normalized)
        key = f"default_{category}"
        if not doc.get(key) and normalized["enabled"]:
            doc[key] = normalized["id"]
        if not normalized["enabled"] and doc.get(key) == normalized["id"]:
            replacement = next((p["id"] for p in providers if p["enabled"] and PROVIDER_SPECS[p["kind"]].category == category), "")
            doc[key] = replacement
        self._write(doc)
        return copy.deepcopy(normalized)

    def delete_instance(self, ident: str, *, keep_file: bool = True) -> None:
        doc = self.load()
        doc["providers"] = [p for p in doc["providers"] if p["id"] != ident]
        for category in ("ocr", "search"):
            key = f"default_{category}"
            if doc.get(key) == ident:
                doc[key] = next((p["id"] for p in doc["providers"] if p["enabled"] and PROVIDER_SPECS[p["kind"]].category == category), "")
        self._write(doc)

    def set_default(self, category: str, ident: str) -> None:
        if category not in PROVIDER_BY_CATEGORY:
            raise ProviderConfigError(f"未知服务类别：{category}")
        doc = self.load()
        chosen = next((p for p in doc["providers"] if p["id"] == ident), None)
        if chosen is None or PROVIDER_SPECS[chosen["kind"]].category != category:
            raise ProviderConfigError("要设为默认的服务不存在或类别不匹配")
        if not chosen["enabled"]:
            raise ProviderConfigError("已停用的服务不能设为默认，请先启用")
        doc[f"default_{category}"] = ident
        self._write(doc)

    def default_instance(self, category: str) -> Optional[Dict[str, Any]]:
        if category not in PROVIDER_BY_CATEGORY:
            raise ProviderConfigError(f"未知服务类别：{category}")
        doc = self.load()
        enabled = [p for p in doc["providers"] if p["enabled"] and PROVIDER_SPECS[p["kind"]].category == category]
        if not enabled:
            return None
        wanted = doc.get(f"default_{category}") or ""
        chosen = next((p for p in enabled if p["id"] == wanted), enabled[0])
        return copy.deepcopy(chosen)


# --------------------------------------------------------------------------- HTTP


def _request_json(
    provider: str,
    method: str,
    url: str,
    *,
    secrets: Sequence[str] = (),
    timeout: float = 60,
    **kwargs: Any,
) -> Any:
    """发送一次第三方请求；网络异常、HTTP 错误和非 JSON 都转换成安全的 ProviderError。"""
    try:
        response = requests.request(method, url, timeout=timeout, verify=True, **kwargs)
    except requests.Timeout as exc:
        raise ProviderError(f"{provider} 请求超时（超过 {int(timeout)} 秒）；请检查网络、接口地址或稍后重试。") from exc
    except requests.RequestException as exc:
        raise ProviderError(f"{provider} 网络请求失败：{_scrub(exc, secrets)}") from exc
    status = getattr(response, "status_code", 0)
    if isinstance(status, int) and status >= 400:
        detail = ""
        try:
            payload = response.json()
            if isinstance(payload, Mapping):
                detail = _response_error(payload)
        except Exception:  # noqa: BLE001 - 错误响应可能不是 JSON
            detail = ""
        raise ProviderError(f"{provider} 返回 HTTP {status}" + (f"：{_scrub(detail, secrets)}" if detail else ""))
    try:
        return response.json()
    except Exception as exc:  # noqa: BLE001 - requests 的 JSONDecodeError 类型随版本变化
        raise ProviderError(f"{provider} 返回的不是有效 JSON；请核对接口地址和服务商配置。") from exc


def _response_error(payload: Any) -> str:
    if not isinstance(payload, Mapping):
        return ""
    for key in ("error", "ErrorMessage", "message", "msg", "error_msg", "detail"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, Mapping):
            nested = value.get("message") or value.get("msg") or value.get("code")
            if nested:
                return str(nested)
        if isinstance(value, list) and value:
            first = value[0]
            if isinstance(first, str):
                return first
            if isinstance(first, Mapping) and first.get("message"):
                return str(first["message"])
    if payload.get("error_code") not in (None, 0, "0", ""):
        return str(payload.get("error_msg") or payload.get("error_code"))
    return ""


def _timeout(config: Mapping[str, Any], default: int = 60) -> float:
    try:
        seconds = int(str(config.get("timeout") or default))
    except ValueError:
        seconds = default
    return float(min(300, max(5, seconds)))


def _auth_headers(config: Mapping[str, Any], secrets: Sequence[str]) -> Dict[str, str]:
    headers = {"Accept": "application/json"}
    key = str(config.get("api_key") or "").strip()
    if key:
        header = str(config.get("api_key_header") or "Authorization").strip()
        prefix = str(config.get("api_key_prefix") or "").strip()
        if not header or "\r" in header or "\n" in header:
            raise ProviderError("认证头名称无效；请检查服务商配置。")
        headers[header] = f"{prefix} {key}".strip() if prefix else key
    return headers


def _confidence(value: Any, *, allow_text: bool = False) -> Optional[float]:
    if allow_text and isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if 0 <= number <= 1 else None


def _recognize_ocr_space(spec: ProviderSpec, config: Mapping[str, Any], image: Mapping[str, str], data: bytes) -> OCRResult:
    key = str(config.get("api_key") or "")
    payload = _request_json(
        spec.name, "POST", str(config["endpoint"]),
        secrets=(key,), timeout=_timeout(config),
        headers={"apikey": key, "Accept": "application/json"},
        data={
            "base64Image": f"data:{image['media_type']};base64,{image['data_base64']}",
            "language": str(config.get("language") or "chs"),
            "OCREngine": str(config.get("engine") or "2"),
            "detectOrientation": "true",
            "scale": "true",
        },
    )
    if not isinstance(payload, Mapping):
        raise ProviderError("OCR.Space 返回的数据格式不正确。")
    if payload.get("IsErroredOnProcessing") or payload.get("ErrorMessage"):
        raise ProviderError("OCR.Space 识别失败：" + (_scrub(_response_error(payload) or "服务未返回原因", (key,)) or "服务未返回原因"))
    parsed = payload.get("ParsedResults")
    if not isinstance(parsed, list):
        raise ProviderError("OCR.Space 响应缺少 ParsedResults。")
    chunks: List[str] = []
    confidences: List[float] = []
    for item in parsed:
        if not isinstance(item, Mapping):
            continue
        raw_text = str(item.get("ParsedText") or "").replace("\r\n", "\n").replace("\r", "\n")
        if raw_text.strip():
            chunks.append(raw_text)
        overlay = item.get("TextOverlay")
        if isinstance(overlay, Mapping):
            for line in overlay.get("Lines") or []:
                if not isinstance(line, Mapping):
                    continue
                words = line.get("Words") or []
                scores = [_confidence(word.get("Confidence"), allow_text=True) for word in words if isinstance(word, Mapping)]
                valid = [score for score in scores if score is not None]
                if valid:
                    confidences.append(sum(valid) / len(valid))
    # OCR.Space 按返回顺序拼接各 ParsedText；保留服务返回的段间空行。
    text = "".join(chunks).strip()
    if not text:
        raise ProviderError("OCR.Space 没有识别出文字；请换一张更清晰、正向的照片，或手动补录。")
    confidence = round(sum(confidences) / len(confidences), 4) if confidences else None
    return OCRResult(provider=str(spec.name), kind=spec.id, text=text, confidence=confidence)


def _recognize_baidu(spec: ProviderSpec, config: Mapping[str, Any], image: Mapping[str, str], data: bytes) -> OCRResult:
    api_key = str(config.get("api_key") or "")
    secret = str(config.get("api_key_secret") or "")
    token_payload = _request_json(
        "百度智能云 OCR（换取令牌）", "POST", str(config["token_endpoint"]),
        secrets=(api_key, secret), timeout=min(30.0, _timeout(config)),
        data={"grant_type": "client_credentials", "client_id": api_key, "client_secret": secret},
        headers={"Accept": "application/json"},
    )
    if not isinstance(token_payload, Mapping) or not str(token_payload.get("access_token") or "").strip():
        raise ProviderError("百度智能云 OCR 未返回访问令牌：" + (_scrub(_response_error(token_payload) or "请核对 API Key、Secret Key 与权限", (api_key, secret)) or "请核对 API Key、Secret Key 与权限"))
    token = str(token_payload["access_token"]).strip()
    payload = _request_json(
        spec.name, "POST", str(config["endpoint"]),
        secrets=(api_key, secret, token), timeout=_timeout(config),
        params={"access_token": token},
        data={
            "image": image["data_base64"],
            "language_type": str(config.get("language_type") or "CHN_ENG"),
        },
        headers={"Accept": "application/json"},
    )
    if not isinstance(payload, Mapping):
        raise ProviderError("百度智能云 OCR 返回的数据格式不正确。")
    if payload.get("error_code") not in (None, 0, "0", ""):
        raise ProviderError("百度智能云 OCR 识别失败：" + (_scrub(payload.get("error_msg") or str(payload.get("error_code")), (api_key, secret, token)) or "服务未返回原因"))
    rows = payload.get("words_result")
    if not isinstance(rows, list):
        raise ProviderError("百度智能云 OCR 响应缺少 words_result。")
    text = "\n".join(str(row.get("words") or "").strip() for row in rows if isinstance(row, Mapping) and str(row.get("words") or "").strip()).strip()
    if not text:
        raise ProviderError("百度智能云 OCR 没有识别出文字；请换一张更清晰、正向的照片，或手动补录。")
    probs: List[float] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        probability = row.get("probability")
        if isinstance(probability, Mapping):
            score = _confidence(probability.get("average"), allow_text=True)
            if score is not None:
                probs.append(score)
    confidence = round(sum(probs) / len(probs), 4) if probs else None
    return OCRResult(provider=str(spec.name), kind=spec.id, text=text, confidence=confidence)


def _recognize_generic_ocr(spec: ProviderSpec, config: Mapping[str, Any], image: Mapping[str, str], data: bytes) -> OCRResult:
    headers = _auth_headers(config, (str(config.get("api_key") or ""),))
    headers["Content-Type"] = "application/json"
    payload = _request_json(
        spec.name, "POST", str(config["endpoint"]),
        secrets=(str(config.get("api_key") or ""),), timeout=_timeout(config), headers=headers,
        json={
            "task": "ocr",
            "images": [{
                "filename": image["filename"], "media_type": image["media_type"],
                "data_base64": image["data_base64"],
            }],
        },
    )
    if not isinstance(payload, Mapping):
        raise ProviderError("通用 OCR 网关返回格式不正确，应为 JSON 对象。")
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ProviderError("OCR 网关没有返回文字：" + (_response_error(payload) or "请核对网关协议与返回字段"))
    return OCRResult(provider=str(spec.name), kind=spec.id, text=text, confidence=_confidence(payload.get("confidence"), allow_text=True))


def recognize_image(instance: Mapping[str, Any], image_data: bytes) -> OCRResult:
    """校验照片后调用所选 OCR 服务；不在本地写文件、不保存返回原文到日志。"""
    instance = normalize_instance(instance)
    spec = PROVIDER_SPECS[instance["kind"]]
    if spec.category != "ocr":
        raise ProviderError("所选配置不是 OCR 识别服务。")
    if not instance["enabled"]:
        raise ProviderError(f"OCR 服务「{instance['label']}」已停用，请先启用或选择其他服务。")
    # 复用阶段2的照片内容识别与 20 MiB 上限；字段名只用于请求内文件名。
    try:
        normalized_image = ws.photo_image_payload(bytes(image_data), field="photo", index=1)
    except rp.PatchValidationError as exc:
        raise ProviderError("照片无法发送给 OCR 服务：" + "；".join(exc.errors)) from exc
    config = instance["config"]
    if spec.id == "ocr_space":
        return _recognize_ocr_space(spec, config, normalized_image, image_data)
    if spec.id == "baidu_ocr":
        return _recognize_baidu(spec, config, normalized_image, image_data)
    if spec.id == "generic_ocr":
        return _recognize_generic_ocr(spec, config, normalized_image, image_data)
    raise ProviderError("暂不支持该 OCR 服务类型。")


# ------------------------------------------------------------------ candidates


def _clean_text(value: Any, *, max_chars: int = 200_000) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    return text[:max_chars]


def _normalize_knowledge(value: Any) -> List[str]:
    names: List[str] = []
    if isinstance(value, str):
        items: Sequence[Any] = re.split(r"[、,，;；\n]+", value)
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = []
    for item in items:
        if isinstance(item, Mapping):
            item = item.get("name") or item.get("label") or ""
        name = _clean_text(item, max_chars=120)
        if name and name not in names:
            names.append(name)
    return names[:50]


def normalize_candidate(
    raw: Mapping[str, Any], *, provider: str = "", index: int = 1, confidence_basis: str = "",
) -> SearchCandidate:
    """把第三方返回的一个候选规范化为白名单字段；缺失字段保持为空。"""
    if not isinstance(raw, Mapping):
        raise ProviderError("搜题服务返回的候选格式不正确。")
    question = _clean_text(raw.get("question") if raw.get("question") is not None else raw.get("stem"))
    answer = _clean_text(
        raw.get("reference_answer") if raw.get("reference_answer") is not None
        else (raw.get("answer") if raw.get("answer") is not None else raw.get("correct_answer"))
    )
    analysis = _clean_text(
        raw.get("analysis") if raw.get("analysis") is not None
        else (raw.get("explanation") if raw.get("explanation") is not None else raw.get("solution"))
    )
    points = _normalize_knowledge(raw.get("knowledge_points") if raw.get("knowledge_points") is not None else raw.get("knowledge"))
    url = _clean_text(raw.get("url") or raw.get("source_url") or raw.get("link"), max_chars=2000)
    if url and not _valid_http_url(url):
        url = ""
    title = _clean_text(raw.get("title") or raw.get("label") or raw.get("name"), max_chars=80)
    if not title:
        title = (question.splitlines()[0][:40] if question else f"候选 {index}")
    if raw.get("confidence") is not None:
        confidence = _confidence(raw.get("confidence"))
    else:
        confidence = _confidence(raw.get("score"))
    return SearchCandidate(
        title=title, question=question, reference_answer=answer, analysis=analysis,
        knowledge_points=points, url=url, confidence=confidence, provider=provider,
        confidence_basis=confidence_basis,
    )


def _parse_candidates_envelope(payload: Any, *, provider: str, max_candidates: int, confidence_basis: str) -> List[SearchCandidate]:
    items: Any = None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping):
        if isinstance(payload.get("candidates"), list):
            items = payload["candidates"]
        elif isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("data"), Mapping):
            data = payload["data"]
            for key in ("candidates", "results", "items"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        elif isinstance(payload.get("results"), list):
            items = payload["results"]
    if not isinstance(items, list):
        message = _response_error(payload)
        raise ProviderError("搜题服务没有返回可识别的 candidates 列表" + (f"：{message}" if message else "。"))
    candidates: List[SearchCandidate] = []
    for raw in items:
        if len(candidates) >= max_candidates:
            break
        if not isinstance(raw, Mapping):
            continue
        candidate = normalize_candidate(raw, provider=provider, index=len(candidates) + 1, confidence_basis=confidence_basis)
        if not any((candidate.question, candidate.reference_answer, candidate.analysis, candidate.knowledge_points)):
            continue
        candidates.append(candidate)
    if not candidates:
        raise ProviderError("搜题服务返回成功，但没有可用的候选内容；请换一种表述或改用人工补录。")
    return candidates


def _search_openai(spec: ProviderSpec, instance: Mapping[str, Any], text: str, images: Sequence[Mapping[str, str]], limit: int) -> List[SearchCandidate]:
    config = instance["config"]
    key = str(config.get("api_key") or "")
    base_url = str(config.get("base_url") or "").rstrip("/")
    endpoint = base_url + "/chat/completions"
    system_prompt = (
        "你是学情报告补全助手。请根据用户提供的 OCR 题目文字作答。"
        "只输出一个 JSON 对象，不要 Markdown 代码围栏或额外说明。格式："
        '{"candidates":[{"title":"简短标题","question":"整理后的完整题干","reference_answer":"参考答案",'
        '"analysis":"解题解析","knowledge_points":["知识点"],"url":"","confidence":0.0}]}。'
        f"最多返回 {limit} 个候选；若无法确定答案，将 reference_answer 留空并在 analysis 中说明不确定，不能编造。"
        "url 只在确有可核验的 http(s) 来源时填写，否则留空。confidence 是你自评的 0~1 把握程度，不是事实保证。"
        "这些内容只是供用户核对的候选，不是平台官方答案。"
    )
    payload = _request_json(
        spec.name, "POST", endpoint, secrets=(key,), timeout=_timeout(config, 90),
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        json={
            "model": str(config.get("model") or ""),
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "OCR 识别文字如下：\n" + text},
            ],
        },
    )
    if not isinstance(payload, Mapping):
        raise ProviderError("模型服务返回的数据格式不正确。")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise ProviderError("模型服务响应缺少 choices：" + (_scrub(_response_error(payload), (key,)) or "请核对模型 ID、地址与接口兼容性"))
    message = choices[0].get("message") or {}
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, list):
        content = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, Mapping) and part.get("type") in (None, "text"))
    if not isinstance(content, str) or not content.strip():
        raise ProviderError("模型没有返回文本内容，无法形成候选。")
    cleaned = content.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.S | re.I)
    if fence:
        cleaned = fence.group(1).strip()
    if not cleaned.startswith("{") and not cleaned.startswith("["):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start:end + 1]
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProviderError("模型没有返回可解析的 JSON 候选；请换用更适合结构化输出的模型或重试。") from exc
    candidates = _parse_candidates_envelope(parsed, provider=str(instance["label"]), max_candidates=limit, confidence_basis="模型自评")
    for candidate in candidates:
        candidate.provider = str(instance["label"])
    return candidates


def _search_generic(spec: ProviderSpec, instance: Mapping[str, Any], text: str, images: Sequence[Mapping[str, str]], limit: int) -> List[SearchCandidate]:
    config = instance["config"]
    key = str(config.get("api_key") or "")
    headers = _auth_headers(config, (key,))
    headers["Content-Type"] = "application/json"
    payload = _request_json(
        spec.name, "POST", str(config["endpoint"]), secrets=(key,), timeout=_timeout(config), headers=headers,
        json={
            "task": "photo_search",
            "query": text,
            "max_candidates": limit,
            "images": [{"filename": image["filename"], "media_type": image["media_type"], "data_base64": image["data_base64"]} for image in images],
        },
    )
    return _parse_candidates_envelope(payload, provider=str(instance["label"]), max_candidates=limit, confidence_basis="服务返回的自评/匹配分")


def search_candidates(
    instance: Mapping[str, Any], text: str, *, images: Sequence[bytes] = (), max_candidates: Optional[int] = None,
) -> List[SearchCandidate]:
    """用 OCR 文字（通用网关可同时带原照片）请求候选题解；返回未确认候选，不落盘。"""
    instance = normalize_instance(instance)
    spec = PROVIDER_SPECS[instance["kind"]]
    if spec.category != "search":
        raise ProviderError("所选配置不是拍照搜题服务。")
    if not instance["enabled"]:
        raise ProviderError(f"搜题服务「{instance['label']}」已停用，请先启用或选择其他服务。")
    query = _clean_text(text)
    if not query:
        raise ProviderError("没有可供搜题的识别文字；请先识别照片、补充文字，或改用人工补录。")
    config = instance["config"]
    configured_limit = int(str(config.get("max_candidates") or "3"))
    limit = configured_limit if max_candidates is None else max_candidates
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CANDIDATES:
        raise ProviderError(f"候选数量必须在 1~{MAX_CANDIDATES} 之间。")
    if len(images) > 4:
        raise ProviderError("一次最多发送 4 张照片给通用搜题网关。")
    normalized_images: List[Mapping[str, str]] = []
    for index, data in enumerate(images, start=1):
        try:
            normalized_images.append(ws.photo_image_payload(bytes(data), field="photo", index=index))
        except (rp.PatchValidationError, TypeError, ValueError) as exc:
            detail = "；".join(exc.errors) if isinstance(exc, rp.PatchValidationError) else str(exc)
            raise ProviderError(f"第 {index} 张照片无法发送给搜题服务：{detail}") from exc
    if spec.id == "openai_compatible":
        return _search_openai(spec, instance, query, normalized_images[:0], limit)
    if spec.id == "generic_http":
        return _search_generic(spec, instance, query, normalized_images, limit)
    raise ProviderError("暂不支持该搜题服务类型。")


# --------------------------------------------------------------- confirmed patch


def build_candidate_patch(
    report: Mapping[str, Any],
    question: Mapping[str, Any],
    candidate: SearchCandidate,
    *,
    selected_fields: Sequence[str],
    confirmed: bool,
    provider: str,
    ocr_provider: str = "",
    overrides: Optional[Mapping[str, bool]] = None,
    existing: Optional[Mapping[str, Any]] = None,
    enabled: Optional[bool] = None,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """用户审核确认后构造 ``photo_search`` 补丁（不写盘）。

    未明确 ``confirmed=True``、未选字段、所选字段均为空都会拒绝。平台原始已完整
    的字段仍须在 ``overrides`` 里逐项显式勾选，最终由补丁内核校验哈希/优先级。
    """
    if confirmed is not True:
        raise CandidateError("拍照搜题候选必须经用户明确确认（confirmed=True）后才能生成补丁；未确认候选不会自动写入。")
    overrides = overrides or {}
    seen: List[str] = []
    for field in selected_fields:
        if field not in CANDIDATE_FIELDS:
            raise CandidateError(f"拍照搜题候选不支持字段：{field}")
        if field not in seen:
            seen.append(field)
    if not seen:
        raise CandidateError("请至少勾选一个要采纳的候选字段。")
    entries: Dict[str, Dict[str, Any]] = {}
    for field in seen:
        value = candidate.field_value(field)
        if field == "knowledge_points":
            if not value:
                continue
            entries[field] = {"names": "、".join(value), "override": bool(overrides.get(field))}
        else:
            body = str(value or "").strip()
            if not body:
                continue
            entries[field] = {"markdown": body, "override": bool(overrides.get(field))}
    if not entries:
        raise CandidateError("所选字段都没有可采纳的内容，请补充候选或选择其他字段。")
    stamp = now or _now_iso()
    provider_text = re.sub(r"\s+", " ", str(provider or candidate.provider or "未命名搜题服务")).strip()[:160]
    source: Dict[str, Any] = {
        "kind": "photo_search",
        "provider": provider_text,
        "confirmed_by_user": True,
        "captured_at": stamp,
        "note": "第三方 OCR/搜题服务生成的候选，经用户在界面核对后采纳；不是平台官方答案。",
    }
    if candidate.url and _valid_http_url(candidate.url):
        source["url"] = candidate.url[:2000]
    if candidate.confidence is not None and _confidence(candidate.confidence) is not None:
        source["confidence"] = float(candidate.confidence)
    if ocr_provider:
        source["note"] += f" OCR：{str(ocr_provider)[:80]}。"
    return ws.build_manual_patch(
        report, question, entries, existing=existing, enabled=enabled, now=stamp, operation_source=source,
    )


__all__ = [
    "PROVIDER_FORMAT", "PROVIDER_FORMAT_VERSION", "PROVIDER_FILENAME", "MAX_CANDIDATES",
    "CANDIDATE_FIELDS", "CANDIDATE_FIELD_LABELS", "ProviderError", "ProviderConfigError",
    "CandidateError", "ProviderField", "ProviderSpec", "PROVIDER_SPECS", "PROVIDER_BY_CATEGORY",
    "CATEGORY_LABELS", "OCRResult", "SearchCandidate", "normalize_instance", "ProviderStore",
    "normalize_candidate", "recognize_image", "search_candidates", "build_candidate_patch",
]
