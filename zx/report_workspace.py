"""阶段二：全部学情报告的体检、人工补录与补丁管理工作区。

这一层不依赖 tkinter。界面只负责展示与收集输入；目录合并、体检缓存、状态
归类、照片转内嵌补丁都放在这里，便于自动化测试，也保证与命令行导出使用同一套
``report_patches`` 规则。原始平台报告始终只读：缓存和补丁库都在导出目录之外。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import report_patches as rp
from . import report_types as rt
from .config import config_dir
from .export import SUBJECT_NAMES, ms_to_text, parse_time_ms

CACHE_SCHEMA_VERSION = 1
FILTER_ALL = "全部"
NO_GAP = "无缺漏"

STATUS_LABELS = {
    "complete": "平台完整",
    "completed": "已补全",
    "partial": "部分补全",
    "open": "待补全",
    "conflict": "存在冲突",
    "no_detail": "无逐题数据",
    "unchecked": "未体检",
    "error": "体检失败",
}
PATCH_STATUS_LABELS = {
    "applied": "已应用",
    "partial": "部分生效",
    "superseded": "已被平台更新满足",
    "conflict": "冲突（未应用）",
    "orphan": "孤立（未找到目标）",
    "disabled": "停用/已归档",
    "invalid": "无效/损坏",
    "unchecked": "待体检",
}
RESULT_LABELS = {
    "applied": "已应用",
    "superseded_by_platform": "平台已更新，补缺让位",
    "platform_conflict": "平台原始内容变化，覆盖冲突",
    "field_conflict": "多补丁争用同一字段",
    "disabled": "补丁已停用",
    "orphan": "题目或报告未找到",
    "invalid": "值或图片无效",
}
CONFLICT_RESULTS = {"platform_conflict", "field_conflict", "invalid"}

_SUBJECT_WORDS = (
    "语文", "数学", "英语", "物理", "化学", "生物", "生物学", "政治", "历史",
    "地理", "道德与法治", "科学", "信息技术", "信息", "音乐", "美术", "体育",
)
_GAP_LABELS = {field: rp.FIELD_LABELS[field] for field in rp.FIELDS}


class WorkspaceError(Exception):
    """工作区读写失败（不包含补丁校验错误，后者沿用 ``PatchValidationError``）。"""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ------------------------------------------------------------------ 标识与目录
def source_of(item: Mapping[str, Any]) -> str:
    """判定列表项或报告属于考试还是作业。"""
    explicit = str(item.get("report_source") or item.get("_source") or "").strip()
    if explicit in ("homework", "exam"):
        return explicit
    if item.get("homeworkId") or item.get("homework") or item.get("hwQueryType") is not None:
        return "homework"
    if str(item.get("examType") or "") in ("homework", "limitedTimeWork") or item.get("kind") == "homework":
        return "homework"
    return "exam"


def report_id_of(item: Mapping[str, Any], source: Optional[str] = None) -> str:
    source = source or source_of(item)
    if source == "homework":
        for value in (
            item.get("report_id"),
            item.get("homeworkId"),
            (item.get("homework") or {}).get("homeworkId") if isinstance(item.get("homework"), Mapping) else None,
            (item.get("info") or {}).get("hwId") if isinstance(item.get("info"), Mapping) else None,
            (item.get("detail") or {}).get("hwId") if isinstance(item.get("detail"), Mapping) else None,
            item.get("examId"),
        ):
            if value not in (None, ""):
                return str(value)
        return ""
    for value in (item.get("report_id"), item.get("examId"), item.get("exam_id")):
        if value not in (None, ""):
            return str(value)
    return ""


def report_key(source: str, report_id: str) -> str:
    return f"{source}:{report_id}"


def _subject_from_title(title: str) -> str:
    for word in _SUBJECT_WORDS:
        if word in title:
            return "生物" if word == "生物学" else word
    return ""


def entry_subjects(item: Mapping[str, Any], report: Optional[Mapping[str, Any]] = None) -> List[str]:
    values: List[str] = []

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in values:
            values.append(text)

    add(item.get("subjectName"))
    add(SUBJECT_NAMES.get(str(item.get("subjectCode") or "").strip(), ""))
    if report:
        source = source_of(report)
        if source == "homework":
            add((report.get("detail") or {}).get("subjectName"))
            hw = report.get("homework") or {}
            add(hw.get("subjectName"))
            add(SUBJECT_NAMES.get(str(hw.get("subjectCode") or "").strip(), ""))
            add((report.get("info") or {}).get("subjectName"))
        else:
            for paper in report.get("papers") or []:
                if isinstance(paper, Mapping):
                    add(paper.get("subjectName") or SUBJECT_NAMES.get(str(paper.get("subjectCode") or "").strip(), ""))
    if not values:
        derived = _subject_from_title(str(item.get("examName") or item.get("homeworkName") or item.get("title") or ""))
        # 作业列表接口常不带 subjectCode/subjectName，只能从规范作业名识别。
        if derived:
            add(derived)
    return values or ["未知科目"]


def _entry_title(item: Mapping[str, Any], report: Optional[Mapping[str, Any]]) -> str:
    title = item.get("examName") or item.get("homeworkName")
    if not title and report:
        title = (
            report.get("examName")
            or (report.get("homework") or {}).get("homeworkName")
            or (report.get("info") or {}).get("title")
        )
    return str(title or report_id_of(item) or "（未命名报告）")


def make_entry(
    item: Mapping[str, Any],
    report: Optional[Mapping[str, Any]] = None,
    *,
    local_path: Optional[Path] = None,
    cached_at: str = "",
    cache_error: str = "",
) -> Dict[str, Any]:
    source = source_of(report) if report is not None else source_of(item)
    rid = report_id_of(report or {}, source) or report_id_of(item, source)
    title = _entry_title(item, report)
    raw_time: Any = None
    if source == "homework":
        raw_time = item.get("generateTime") or item.get("submitTime") or item.get("createTime")
        if raw_time in (None, "") and report:
            raw_time = (report.get("homework") or {}).get("generateTime") or (report.get("info") or {}).get("submitTime")
    else:
        raw_time = item.get("examCreateDateTime") or item.get("createTime")
    date_ms = parse_time_ms(raw_time)
    date_text = ms_to_text(raw_time) or str(raw_time or "")[:16].replace("T", " ")
    if not date_text and report:
        date_text = str(report.get("date") or report.get("fetchedAt") or "")[:16].replace("T", " ")
    if not date_ms and date_text:
        date_ms = parse_time_ms(date_text)
    kind_label = ""
    if report:
        kind_label = str(report.get("kind_label") or "")
    if not kind_label:
        kind_label = rt.badge(rt.kind_of(dict(item), source)) or ("作业报告" if source == "homework" else "考试报告")
    score = item.get("score")
    if score in (None, "", 0, 0.0) and report:
        score = report.get("score")
    return {
        "key": report_key(source, rid) if rid else f"{source}:missing-id:{title}:{date_ms}",
        "source": source,
        "report_id": rid,
        "title": title,
        "subject": "、".join(entry_subjects(item, report)),
        "subjects": entry_subjects(item, report),
        "kind_label": kind_label,
        "date_ms": date_ms,
        "date_text": date_text,
        "score": "" if score in (None, "", 0, 0.0) else str(score),
        "item": dict(item),
        "local_path": str(local_path) if local_path else "",
        "cached_at": cached_at,
        "cache_error": cache_error,
    }


def scan_local_reports(root: Any) -> List[Tuple[Dict[str, Any], Path]]:
    """扫描导出目录里的 report.json；损坏文件跳过，不影响其余报告。"""
    base = Path(root) / "学情报告"
    if not base.is_dir():
        base = Path(root)
    found: List[Tuple[Dict[str, Any], Path]] = []
    if not base.is_dir():
        return found
    for path in sorted(base.rglob("report.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(data, dict):
            found.append((data, path))
    return found


def build_catalog(
    live_items: Sequence[Mapping[str, Any]],
    local_reports: Sequence[Tuple[Mapping[str, Any], Path]],
    audits: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """合并列表项与本地导出，按 source+report_id 去重；实时列表优先。"""
    audits = audits or {}
    by_key: Dict[str, Dict[str, Any]] = {}
    for report, path in local_reports:
        entry = make_entry(report, report, local_path=path)
        prev = by_key.get(entry["key"])
        if prev is None or entry["date_ms"] >= prev.get("date_ms", 0):
            by_key[entry["key"]] = entry
    for item in live_items:
        entry = make_entry(item)
        old = by_key.get(entry["key"])
        if old is not None:
            # 保留本地导出路径，但用实时列表的标题/时间/分数刷新元数据。
            entry["local_path"] = old.get("local_path", "")
            if old.get("cached_at"):
                entry["cached_at"] = old["cached_at"]
        by_key[entry["key"]] = entry
    for key, entry in by_key.items():
        audit = audits.get(key)
        if audit:
            entry["cached_at"] = str(audit.get("cached_at") or "")
            entry["cache_error"] = str(audit.get("error") or "")
            summary = audit.get("summary") or {}
            if audit.get("error"):
                entry["completion_code"] = "error"
                entry["completion_label"] = STATUS_LABELS["error"]
            elif summary:
                entry["completion_code"] = summary["status_code"]
                entry["completion_label"] = summary["status_label"]
                entry["summary"] = summary
        if "completion_code" not in entry:
            entry["completion_code"] = "unchecked"
            entry["completion_label"] = STATUS_LABELS["unchecked"]
    return sorted(by_key.values(), key=lambda e: (e.get("date_ms", 0), e.get("title", "")), reverse=True)


def filter_catalog(
    entries: Sequence[Mapping[str, Any]],
    *,
    kind: str = FILTER_ALL,
    subject: str = FILTER_ALL,
    date_range: str = FILTER_ALL,
    gap: str = FILTER_ALL,
    status: str = FILTER_ALL,
    keyword: str = "",
    now_ms: Optional[int] = None,
) -> List[Mapping[str, Any]]:
    """按计划 9.1 的维度筛选。未体检记录只有列表信息，绝不会被当作“无缺漏”。"""
    now_ms = int(now_ms if now_ms is not None else datetime.now().timestamp() * 1000)
    windows = {"近 7 天": 7, "近 30 天": 30, "近 90 天": 90, "近 1 年": 365}
    kw = keyword.strip().lower()
    out: List[Mapping[str, Any]] = []
    for entry in entries:
        if kind != FILTER_ALL and entry.get("kind_label") != kind:
            continue
        if subject != FILTER_ALL and subject not in (entry.get("subjects") or [entry.get("subject")]):
            continue
        if date_range in windows and entry.get("date_ms"):
            if int(entry["date_ms"]) < now_ms - windows[date_range] * 86400 * 1000:
                continue
        summary = entry.get("summary") or {}
        state = entry.get("completion_code") or "unchecked"
        label = entry.get("completion_label") or STATUS_LABELS.get(state, state)
        if status != FILTER_ALL and label != status:
            continue
        if gap != FILTER_ALL:
            effective = {_GAP_LABELS.get(f, f) for f in summary.get("effective_gap_fields") or []}
            if gap == NO_GAP:
                if state in ("unchecked", "error", "no_detail") or effective:
                    continue
            elif gap not in effective:
                continue
        if kw and kw not in str(entry.get("title") or "").lower():
            continue
        out.append(entry)
    return out


# ------------------------------------------------------------------ 规范化和缓存
def _looks_v2(report: Mapping[str, Any]) -> bool:
    if report.get("schema_version") != rp.REPORT_SCHEMA_VERSION:
        return False
    qs = report.get("questions")
    if not isinstance(qs, list):
        return False
    return all(
        isinstance(q, dict)
        and isinstance(q.get("original"), dict)
        and isinstance(q.get("effective"), dict)
        and isinstance(q.get("provenance"), dict)
        and isinstance(q.get("completeness"), dict)
        for q in qs
    )


def normalize_report(report: Mapping[str, Any]) -> Dict[str, Any]:
    """把线上报告或旧版导出升级为统一的 schema v2（返回副本）。"""
    if _looks_v2(report):
        out = dict(report)
        out["report_source"] = source_of(report)
        out["report_id"] = report_id_of(report)
        rp.refresh_report_completeness(out)
        return out
    out = dict(report)
    source = source_of(report)
    if source == "homework":
        from .homework_report import build_homework_structured

        out.update(build_homework_structured(out))
    else:
        out.update(rp.build_exam_structured(out))
    out["report_source"] = source
    out["report_id"] = report_id_of(out, source)
    rp.refresh_report_completeness(out)
    return out


def _cache_filename(source: str, report_id: str) -> str:
    readable = re.sub(r"[^A-Za-z0-9_.-]+", "_", report_id).strip(".") or "report"
    digest = hashlib.sha256(report_id.encode("utf-8")).hexdigest()[:10]
    return f"{readable}_{digest}.json"


class ReportWorkspace:
    """一个导出目录 + 一个补丁库 + 独立体检缓存。"""

    def __init__(
        self,
        output_dir: Any,
        *,
        patch_dir: Any = None,
        cache_dir: Any = None,
    ):
        self.output_dir = Path(output_dir)
        self.store = rp.PatchStore(patch_dir)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else config_dir() / "report_inspect_cache"
        self._audits: Dict[str, Dict[str, Any]] = {}
        self.last_cache_errors: List[str] = []

    # -- 缓存 ---------------------------------------------------------------
    def cache_path(self, source: str, report_id: str) -> Path:
        return self.cache_dir / source / _cache_filename(source, report_id)

    def cache_report(self, report: Mapping[str, Any], *, cached_at: Optional[str] = None) -> Dict[str, Any]:
        normalized = normalize_report(report)
        source = normalized["report_source"]
        rid = str(normalized.get("report_id") or "")
        if not rid:
            raise WorkspaceError("报告缺少可绑定的 report_id/examId/homeworkId，无法缓存体检结果")
        stamp = cached_at or _now_iso()
        wrapper = {
            "cache_schema_version": CACHE_SCHEMA_VERSION,
            "cached_at": stamp,
            "source": source,
            "report_id": rid,
            "report": normalized,
        }
        target = self.cache_path(source, rid)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".report-cache-", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
                json.dump(wrapper, fp, ensure_ascii=False)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, target)
        finally:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
        return {"path": target, "cached_at": stamp, "source": source, "report_id": rid, "report": normalized}

    def load_cached_reports(self) -> Dict[str, Dict[str, Any]]:
        """读取全部缓存原始规范化报告；损坏缓存进入 last_cache_errors，不冒充无缺漏。"""
        self.last_cache_errors = []
        result: Dict[str, Dict[str, Any]] = {}
        if not self.cache_dir.is_dir():
            return result
        for path in sorted(self.cache_dir.rglob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or raw.get("cache_schema_version") != CACHE_SCHEMA_VERSION:
                    raise ValueError("缓存版本或结构不识别")
                source = str(raw.get("source") or "")
                rid = str(raw.get("report_id") or "")
                report = raw.get("report")
                if source not in rp.PATCH_SOURCES or not rid or not isinstance(report, dict):
                    raise ValueError("缓存缺少 source/report_id/report")
                key = report_key(source, rid)
                result[key] = {
                    "source": source,
                    "report_id": rid,
                    "cached_at": str(raw.get("cached_at") or ""),
                    "report": report,
                    "path": str(path),
                }
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                self.last_cache_errors.append(f"{path.name}: {exc}")
        return result

    # -- 体检/合并 ----------------------------------------------------------
    def audit_report(self, report: Mapping[str, Any]) -> Dict[str, Any]:
        """把原始规范化报告与当前补丁库合并，返回带 effective/provenance 的结果。"""
        normalized = normalize_report(report)
        if normalized.get("questions"):
            try:
                merged = rp.apply_report_patches(normalized, store=self.store)
            except rp.PatchError as exc:
                raise WorkspaceError(f"合并补丁失败：{exc}") from exc
        else:
            merged = normalized
            merged["patch_issues"] = []
            rp.refresh_report_completeness(merged)
        return merged

    def audit_map(self) -> Dict[str, Dict[str, Any]]:
        """重算所有已缓存报告（补丁库更新后无需重新联网）。"""
        raw_map = self.load_cached_reports()
        audits: Dict[str, Dict[str, Any]] = {}
        for key, raw in raw_map.items():
            try:
                merged = self.audit_report(raw["report"])
                summary = summarize_audit(merged)
                audits[key] = {
                    **raw,
                    "report": merged,
                    # 保存最近一次合并前的平台原始规范化快照（只读语义，供界面
                    # “仅预览当前草稿”和重新定基时使用，不作为导出原始数据）。
                    "raw_report": raw["report"],
                    "summary": summary,
                }
            except (rp.PatchError, WorkspaceError, KeyError, TypeError, ValueError) as exc:
                audits[key] = {**raw, "report": None, "summary": {}, "error": str(exc)}
        return audits

    def catalog(
        self,
        live_items: Sequence[Mapping[str, Any]] = (),
        *,
        audits: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        audits = audits if audits is not None else self.audit_map()
        entries = build_catalog(live_items, scan_local_reports(self.output_dir), audits)
        for entry in entries:
            self.decorate_entry(entry, audits)
        return entries

    def decorate_entry(self, entry: Dict[str, Any], audits: Mapping[str, Mapping[str, Any]]) -> None:
        audit = audits.get(entry.get("key", ""))
        summary = (audit or {}).get("summary") or {}
        entry["summary"] = summary
        if audit and audit.get("error"):
            entry["completion_code"] = "error"
            entry["completion_label"] = STATUS_LABELS["error"]
            entry["completion_detail"] = audit.get("error", "")
        elif audit and summary:
            entry["completion_code"] = summary["status_code"]
            entry["completion_label"] = summary["status_label"]
            entry["completion_detail"] = summary["detail"]
        else:
            entry["completion_code"] = "unchecked"
            entry["completion_label"] = STATUS_LABELS["unchecked"]
            entry["completion_detail"] = "尚未读取平台详情；未检查不等于无缺漏"


def summarize_audit(report: Mapping[str, Any]) -> Dict[str, Any]:
    """生成列表用的缺漏/补全摘要。"""
    questions = [q for q in report.get("questions") or [] if isinstance(q, dict)]
    platform_gap_fields: List[str] = []
    effective_gap_fields: List[str] = []
    patched_count = 0
    applied_count = 0
    conflict_count = 0
    superseded_count = 0
    invalid_count = 0
    for q in questions:
        comp = q.get("completeness") or {}
        ps = comp.get("platform") or {}
        es = comp.get("effective") or {}
        prov = q.get("provenance") or {}
        for field in rp.FIELDS:
            if ps.get(field) in ("missing", "default_only") and field not in platform_gap_fields:
                platform_gap_fields.append(field)
            if es.get(field) in ("missing", "default_only") and field not in effective_gap_fields:
                effective_gap_fields.append(field)
            if (prov.get(field) or {}).get("origin") == "patch":
                patched_count += 1
        for status in q.get("patch_status") or []:
            result = status.get("result")
            if result == "applied":
                applied_count += 1
            elif result in CONFLICT_RESULTS:
                conflict_count += 1
                if result == "invalid":
                    invalid_count += 1
            elif result == "superseded_by_platform":
                superseded_count += 1
        for issue in report.get("patch_issues") or []:
            if issue.get("result") == "invalid":
                invalid_count += 1
    if not questions:
        code, label = "no_detail", STATUS_LABELS["no_detail"]
    elif not platform_gap_fields:
        code, label = "complete", STATUS_LABELS["complete"]
    elif not effective_gap_fields:
        code, label = "completed", STATUS_LABELS["completed"]
    elif conflict_count or invalid_count:
        code, label = "conflict", STATUS_LABELS["conflict"]
    elif patched_count:
        code, label = "partial", STATUS_LABELS["partial"]
    else:
        code, label = "open", STATUS_LABELS["open"]
    def names(fields: Sequence[str]) -> str:
        return "、".join(_GAP_LABELS[f] for f in fields)
    if not questions:
        detail = "报告没有逐题明细，无法定位可补字段"
    elif code == "complete":
        detail = "平台原始字段完整"
    else:
        detail = f"平台原始缺：{names(platform_gap_fields) or '无'}"
        if effective_gap_fields:
            detail += f"；补录后仍缺：{names(effective_gap_fields)}"
        else:
            detail += "；补录后已齐全"
        if patched_count:
            detail += f"（生效补录 {patched_count} 项）"
    return {
        "status_code": code,
        "status_label": label,
        "detail": detail,
        "platform_gap_fields": platform_gap_fields,
        "effective_gap_fields": effective_gap_fields,
        "patched_count": patched_count,
        "applied_count": applied_count,
        "conflict_count": conflict_count + invalid_count,
        "superseded_count": superseded_count,
        "question_count": len(questions),
    }


# ------------------------------------------------------------------ 补丁管理状态
def patch_inventory(
    store: rp.PatchStore,
    audits: Mapping[str, Mapping[str, Any]],
    catalog_keys: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """把补丁库文件与最近体检结果合成可操作的管理列表。"""
    keys = set(catalog_keys or [])
    out: List[Dict[str, Any]] = []
    for row in store.list(include_invalid=True):
        path = row.get("path")
        patch = row.get("patch")
        if not isinstance(patch, dict):
            out.append({
                "row": row, "patch": None, "patch_id": "", "revision": 0,
                "status_code": "invalid", "status_label": PATCH_STATUS_LABELS["invalid"],
                "detail": str(row.get("error") or "补丁文件损坏或位置不对"),
                "path": str(path), "fields": [], "title": "", "target": {}, "enabled": False,
            })
            continue
        target = patch.get("target") or {}
        key = report_key(str(target.get("source") or ""), str(target.get("report_id") or ""))
        fields = [rp.FIELD_LABELS.get(op.get("field"), str(op.get("field"))) for op in patch.get("operations") or []]
        hint = patch.get("display_hint") or {}
        item: Dict[str, Any] = {
            "row": row, "patch": patch, "patch_id": patch["patch_id"],
            "revision": int(patch.get("revision") or 1), "path": str(path),
            "fields": fields, "title": str(hint.get("report_title") or ""),
            "question_number": str(hint.get("question_number") or ""),
            "target": target, "enabled": bool(patch.get("enabled")), "key": key,
            "detail": "", "audit": None,
        }
        if not patch.get("enabled"):
            item.update(status_code="disabled", status_label=PATCH_STATUS_LABELS["disabled"],
                        detail="已停用并移入归档；恢复后可重新参与合并")
            out.append(item)
            continue
        audit = audits.get(key)
        if audit and audit.get("error"):
            item.update(status_code="unchecked", status_label=STATUS_LABELS["error"], detail=str(audit["error"]))
            out.append(item)
            continue
        if not audit:
            if keys and key not in keys:
                item.update(status_code="orphan", status_label=PATCH_STATUS_LABELS["orphan"],
                            detail="当前报告目录中没有这份报告；加载更多学年后再确认")
            else:
                item.update(status_code="unchecked", status_label=PATCH_STATUS_LABELS["unchecked"],
                            detail="目标报告尚未体检，无法判断是否已应用或被更新满足")
            out.append(item)
            continue
        report = audit.get("report") or {}
        questions = report.get("questions") or []
        if not questions:
            item.update(status_code="orphan", status_label=PATCH_STATUS_LABELS["orphan"],
                        detail="目标报告没有逐题明细，补丁无法匹配")
            out.append(item)
            continue
        try:
            merged = rp.apply_report_patches(report, store=store)
        except rp.PatchError as exc:
            item.update(status_code="conflict", status_label=PATCH_STATUS_LABELS["conflict"], detail=str(exc))
            out.append(item)
            continue
        statuses: List[Dict[str, Any]] = []
        for q in merged.get("questions") or []:
            statuses.extend(s for s in q.get("patch_status") or [] if s.get("patch_id") == patch["patch_id"])
        issues = [i for i in merged.get("patch_issues") or [] if i.get("patch_id") == patch["patch_id"]]
        results = [str(s.get("result")) for s in statuses]
        if not results:
            issues_only = [str(i.get("result")) for i in issues]
            code = "orphan" if "orphan" in issues_only else "invalid" if "invalid" in issues_only else "orphan"
            item.update(status_code=code, status_label=PATCH_STATUS_LABELS[code], detail="；".join(
                str(i.get("message") or i.get("result") or "") for i in issues
            ) or "没有字段状态记录")
            out.append(item)
            continue
        applied = results.count("applied")
        conflicts = [r for r in results if r in CONFLICT_RESULTS]
        superseded = results.count("superseded_by_platform")
        if applied == len(results) and len(results) == len(patch.get("operations") or []):
            code = "applied"
        elif applied:
            code = "partial"
        elif conflicts:
            code = "conflict"
        elif superseded == len(results):
            code = "superseded"
        else:
            code = "conflict"
        parts: List[str] = []
        if applied:
            parts.append(f"已应用 {applied}/{len(results)} 项")
        if superseded:
            parts.append(f"平台更新满足 {superseded} 项（补缺自动让位）")
        if conflicts:
            parts.append(f"冲突/无效 {len(conflicts)} 项")
        messages = [str(s.get("message") or "") for s in statuses if s.get("message")]
        messages += [str(i.get("message") or "") for i in issues if i.get("message")]
        detail = "；".join(parts + messages)
        item.update(status_code=code, status_label=PATCH_STATUS_LABELS[code],
                    detail=detail, statuses=statuses, issues=issues, audit=audit)
        out.append(item)
    priority = {"invalid": 0, "orphan": 1, "conflict": 2, "partial": 3, "applied": 4,
                "unchecked": 5, "superseded": 6, "disabled": 7}
    out.sort(key=lambda x: (priority.get(x["status_code"], 9), x.get("patch_id", "")))
    return out


# ------------------------------------------------------------------ 人工补录
_PHOTO_MAGIC = (
    ("image/jpeg", "jpg", (b"\xff\xd8\xff",)),
    ("image/png", "png", (b"\x89PNG\r\n\x1a\n",)),
    ("image/gif", "gif", (b"GIF87a", b"GIF89a")),
    ("image/bmp", "bmp", (b"BM",)),
)


def photo_image_payload(data: bytes, *, field: str, index: int) -> Dict[str, Any]:
    """把用户选择的本地照片封装为可移植补丁图片（内嵌 Base64 + 哈希）。"""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise rp.PatchValidationError([f"{field} 的第 {index} 张照片为空"])
    raw = bytes(data)
    media, ext = "", ""
    for candidate, candidate_ext, magics in _PHOTO_MAGIC:
        if any(raw.startswith(sig) for sig in magics):
            media, ext = candidate, candidate_ext
            break
    if not media and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        media, ext = "image/webp", "webp"
    if not media:
        raise rp.PatchValidationError([
            f"{field} 的第 {index} 张照片格式不支持（仅 JPEG/PNG/GIF/WebP/BMP，按文件内容识别）"
        ])
    if len(raw) > rp.MAX_IMAGE_BYTES:
        raise rp.PatchValidationError([
            f"{field} 的第 {index} 张照片超过 {rp.MAX_IMAGE_BYTES // 1024 // 1024} MiB 上限"
        ])
    return {
        "filename": f"{field}_{index:02d}.{ext}",
        "media_type": media,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data_base64": base64.b64encode(raw).decode("ascii"),
    }


def _split_knowledge(text: Any) -> List[str]:
    if isinstance(text, (list, tuple)):
        return [str(x).strip() for x in text if str(x).strip()]
    names: List[str] = []
    for part in re.split(r"[、,，;；\n]+", str(text or "")):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    return names


def build_manual_patch(
    report: Mapping[str, Any],
    question: Mapping[str, Any],
    entries: Mapping[str, Mapping[str, Any]],
    *,
    existing: Optional[Mapping[str, Any]] = None,
    enabled: Optional[bool] = None,
    now: Optional[str] = None,
    operation_source: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """由界面表单构造并严格校验一份人工补丁（不写盘）。

    ``entries[field]`` 可含 ``markdown``/``text``/``override``/``images``（本地照片
    字节列表），知识点用 ``names`` 或 ``text``。平台原始缺漏默认 ``fill_missing``；
    平台原始完整的字段只有在界面显式勾选 override 后才走覆盖并绑定原始哈希。

    ``operation_source`` 默认是 ``{"kind":"manual"}``；阶段 3 的拍照搜题由调用方
    传入已经过用户确认的 ``photo_search`` 来源。最终仍由 ``validate_patch`` 校验。
    """
    source = source_of(report)
    rid = report_id_of(report, source)
    qid = str(question.get("question_id") or "")
    if not rid or not qid:
        raise rp.PatchValidationError(["报告或题目缺少稳定标识，无法绑定补丁"])
    states = dict(((question.get("completeness") or {}).get("platform") or {}))
    if not states:
        states = rp.assess_original_fields(question.get("original") or {})
    hashes = dict(question.get("original_sha256") or {})
    operations: List[Dict[str, Any]] = []
    for field in rp.FIELDS:
        entry = entries.get(field)
        if not isinstance(entry, Mapping):
            continue
        override = bool(entry.get("override"))
        mode = "override" if override else "fill_missing"
        op: Dict[str, Any] = {
            "op_id": f"op-{field}",
            "field": field,
            "mode": mode,
            "source": copy.deepcopy(dict(operation_source)) if operation_source is not None else {"kind": "manual"},
        }
        if field == "knowledge_points":
            names = _split_knowledge(entry.get("names") if entry.get("names") is not None else entry.get("text"))
            if not names:
                continue
            op["value"] = [{"name": name} for name in names]
        else:
            markdown = entry.get("markdown")
            explicit_text = entry.get("text")
            if markdown is None:
                markdown = explicit_text if explicit_text is not None else ""
            markdown = str(markdown or "")
            photos = list(entry.get("images") or [])
            if not markdown.strip() and not photos:
                continue
            payloads = [photo_image_payload(data, field=field, index=i) for i, data in enumerate(photos, start=1)]
            plain = rp._markdown_to_plain(markdown)
            if photos:
                blocks = [markdown.rstrip()] if markdown.strip() else []
                for i, payload in enumerate(payloads, start=1):
                    blocks.append(f"![{field}照片{i}]({payload['filename']})")
                markdown = "\n\n".join(blocks)
            text = explicit_text if explicit_text is not None and str(explicit_text).strip() else plain
            op["value"] = {"text": str(text or ""), "markdown": markdown.strip(), "images": payloads}
        if override:
            op["base_sha256"] = str(hashes.get(field) or rp.field_sha256((question.get("original") or {}).get(field)))
        operations.append(op)
    if not operations:
        raise rp.PatchValidationError(["至少填写一个要补录/覆盖的字段，或添加一张清晰照片"])
    stamp = now or _now_iso()
    if existing:
        patch_id = str(existing.get("patch_id") or uuid.uuid4())
        revision = int(existing.get("revision") or 0) + 1
        created = str(existing.get("created_at") or stamp)
        keep_enabled = bool(existing.get("enabled")) if enabled is None else bool(enabled)
        target = copy.deepcopy(existing.get("target") or {})
    else:
        patch_id = str(uuid.uuid4())
        revision = 1
        created = stamp
        keep_enabled = True if enabled is None else bool(enabled)
        target = {
            "source": source,
            "report_id": rid,
            "paper_id": str(question.get("paper_id")) if source == "exam" and question.get("paper_id") else None,
            "question_id": qid,
        }
    raw = {
        "format": rp.PATCH_FORMAT,
        "format_version": rp.PATCH_FORMAT_VERSION,
        "patch_id": patch_id,
        "revision": revision,
        "enabled": keep_enabled,
        "created_at": created,
        "updated_at": stamp,
        "target": target,
        "display_hint": {
            "report_title": str(report.get("examName") or (report.get("homework") or {}).get("homeworkName") or "")[:200],
            "question_number": str(question.get("number") or question.get("index") or "")[:80],
        },
        "operations": operations,
    }
    return rp.validate_patch(raw, original_states=states)


def preview_patch(report: Mapping[str, Any], patch: Mapping[str, Any]) -> Dict[str, Any]:
    """仅内存合并用于保存前预览/保存后刷新，不写任何文件。"""
    normalized = normalize_report(report)
    return rp.apply_report_patches(normalized, [dict(patch)])


__all__ = [
    "CACHE_SCHEMA_VERSION", "FILTER_ALL", "NO_GAP", "STATUS_LABELS", "PATCH_STATUS_LABELS",
    "RESULT_LABELS", "WorkspaceError", "ReportWorkspace", "source_of", "report_id_of",
    "report_key", "entry_subjects", "make_entry", "scan_local_reports", "build_catalog",
    "filter_catalog", "normalize_report", "summarize_audit", "patch_inventory",
    "photo_image_payload", "build_manual_patch", "preview_patch",
]
