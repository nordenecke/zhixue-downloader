"""用户数据单向同步：学情报告 + 错题本 → 本地目录。

设计目标（与产品需求一致）：

* 单向：只读取智学网当前账号的数据写到本地，不向平台回写任何内容；
* 只同步当前用户自己的数据（学情报告 / 错题本），不包含「全国试卷」试卷库；
* 覆盖账号下全部学科、最近 3 个学年（含当前学年）；
* 输出目录第一层按「学科」，第二层按「学年」分类；
* 同步前先实际拉取列表生成计划，由用户勾选学科并确认；
* 按学科分别统计进度（份数百分比 + 动态预计剩余时间），支持单独中止某个学科，
  其他学科继续完成；再次同步时跳过已完成的学科，只处理未完成 / 上次被中止的学科；
* 增量：``<同步目录>/.sync_state.json`` 记录每条数据与每个学科的状态；
  每次同步先比对状态与本地文件，只重新抓取 / 重写发生变化、缺失或格式变更的部分。

目录结构::

    <同步目录>/
        学情报告/<学科>/<学年>/考试报告/<日期>/<考试名>_<短ID>/report.{json,md,docx,pdf}
        学情报告/<学科>/<学年>/作业报告/<日期>/<作业名>_<短ID>/report.{json,md,docx,pdf}
        错题本/<学科>/<学年>/<日期>_<考试>_<试卷>_<短ID>/paper.{json,md,docx,pdf}
        .sync_state.json

一场考试包含多个学科时，会按学科拆成多份（每份只保留该学科的试卷），
分别归入对应学科目录；作业报告本身只有单一学科，不做拆分。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import formats as fmt
from . import report_types as rt
from .api import AcademicYear, AuthError, NoTopicData
from .export import ExportOptions, ImageDownloader, export_paper, safe_name
from .homework_report import build_homework_report, export_homework
from .paths import resolve_root
from .report import ReportClient, build_report, export_report, ms_date
from .schoolyear import CST, bounds, current_year_start, recent_bounds
from .throttle import RiskStop, Throttle, sync_fast_enabled

SYNC_STATE_NAME = ".sync_state.json"
STATE_VERSION = 2
PLAN_CACHE_NAME = ".sync_plan_cache.json"
PLAN_CACHE_VERSION = 1
PLAN_CACHE_TTL = 600.0
# 导出管线版本：公式规范化 / 图片去水印裁剪 / JSON 本地化等后处理升级后递增，
# 旧状态里的条目会被视为需要重新导出（避免旧版本导出的问题文件被当成「未变化」跳过）。
PIPELINE_VERSION = 1
REPORT_DIR = "学情报告"
ERRORBOOK_DIR = "错题本"
SUPPORTED_FORMATS = ("json", "md", "docx", "pdf")
DEFAULT_FORMATS = ("json", "md")
SYNC_YEARS = 3

STATUS_LABELS = {
    "pending": "待同步",
    "completed": "已完成",
    "aborted": "已中止",
    "partial": "部分完成",
    "skipped": "已完成（跳过）",
    "running": "同步中",
}

# 列表里会随「已读/新消息」变化的字段，不参与内容指纹
_VOLATILE_KEYS = {
    "newFlag",
    "new",
    "isNew",
    "newest",
    "readFlag",
    "isRead",
    "unread",
    "hasNew",
}


class SyncCancelled(RuntimeError):
    """同步范围扫描被用户中止（例如预览阶段点了全局「中止」）。"""


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def normalize_formats(formats: Iterable[Any] | str | None) -> Tuple[str, ...]:
    if isinstance(formats, str):
        formats = [formats]
    out: List[str] = []
    for item in formats or ():
        name = str(item).strip().lower()
        if name in SUPPORTED_FORMATS and name not in out:
            out.append(name)
    return tuple(out) if out else DEFAULT_FORMATS


def _normalize_code(value: Any) -> str:
    text = str(value or "").strip()
    return text.zfill(2) if text.isdigit() else text


def academic_year_of_ms(ms: Any) -> str:
    """毫秒时间戳 → 学年代码（8 月 1 日切学年，北京时间）。"""
    try:
        value = int(ms)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(value / 1000, CST)
    except (OverflowError, OSError, ValueError):
        return ""
    start = dt.year if (dt.month, dt.day) >= (8, 1) else dt.year - 1
    return f"{start}-{start + 1}"


def recent_year_codes(count: int = SYNC_YEARS, now: datetime | None = None) -> List[str]:
    """最近 ``count`` 个学年的代码（新的在前），用于同步前范围确认。"""
    base = current_year_start(now)
    return [f"{start}-{start + 1}" for start in range(base, base - max(1, count), -1)]


def sync_scope_text() -> str:
    """兼容旧调用的粗略范围说明；实际同步前用 :func:`plan_text` 展示真实列表。"""
    codes = list(reversed(recent_year_codes()))
    subjects = "、".join(rt.SUBJECT_NAMES.values())
    return (
        f"学年范围：最近 {SYNC_YEARS} 个学年（{'、'.join(codes)}）\n"
        f"学科范围：全部学科（{subjects}，按实际报告自动归类）"
    )


def _parse_ms(value: Any) -> int:
    """把毫秒时间戳 / 秒时间戳 / 日期字符串转成毫秒；解析不了返回 0。"""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        number = int(value)
        if number <= 0:
            return 0
        return number * 1000 if number < 10**11 else number
    if not isinstance(value, str):
        return 0
    text = value.strip()
    if not text:
        return 0
    if text.isdigit():
        return _parse_ms(int(text))
    match = re.match(
        r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?",
        text,
    )
    if not match:
        return 0
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    try:
        dt = datetime(year, month, day, hour, minute, second, tzinfo=CST)
    except ValueError:
        return 0
    return int(dt.timestamp() * 1000)


def item_date_ms(item: Dict[str, Any], source: str) -> int:
    """从列表项里取用于分类 / 命名的日期毫秒。"""
    keys: Sequence[str]
    if source == "homework":
        keys = ("generateTime", "submitTime", "homeworkCreateTime", "createTime")
    else:
        keys = ("examCreateDateTime", "createTime", "submitTime", "generateTime")
    for key in keys:
        ms = _parse_ms(item.get(key))
        if ms:
            return ms
    return 0


def _clean_for_hash(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _clean_for_hash(item)
            for key, item in value.items()
            if not str(key).startswith("_") and str(key) not in _VOLATILE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_clean_for_hash(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def content_fingerprint(value: Any, formats: Sequence[str]) -> str:
    """内容指纹：排除下划线内部字段与已读标记，并包含输出格式配置。"""
    payload = {
        "data": _clean_for_hash(value),
        "formats": [str(fmt_name).lower() for fmt_name in formats],
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _files_exist(folder: Path, stem: str, formats: Iterable[str]) -> bool:
    return all((folder / f"{stem}.{name}").is_file() for name in formats)


def _prune_formats(folder: Path, stem: str, keep: Iterable[str]) -> None:
    """删掉本次未配置的旧格式文件（report.docx 等），避免残留误导。"""
    keep_set = {str(name).lower() for name in keep}
    for name in SUPPORTED_FORMATS:
        if name in keep_set:
            continue
        target = folder / f"{stem}.{name}"
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass


def _subject_name(paper: Dict[str, Any]) -> str:
    text = str(paper.get("subjectName") or paper.get("title") or "").strip()
    if text:
        return text
    return rt.subject_name(paper.get("subjectCode"), "未知科目") or "未知科目"


def _homework_subject(item: Dict[str, Any], report: Optional[Dict[str, Any]] = None) -> str:
    detail = (report or {}).get("detail") or {}
    text = str(detail.get("subjectName") or item.get("subjectName") or "").strip()
    if text:
        return text
    return rt.subject_name(item.get("subjectCode"), "未知科目") or "未知科目"


def _paper_matches(paper: Dict[str, Any], subject: str, code: str) -> bool:
    # 报告主数据接口失败时 build_report 会生成无学科的占位 paper，它应归入本次
    # 按学科列表拉到的任务学科，而不是让同步任务反复失败。
    if paper.get("noMainData") or paper.get("_noMain"):
        return True
    pcode = _normalize_code(paper.get("subjectCode"))
    if code and pcode and pcode == code:
        return True
    return _subject_name(paper) == subject


def _numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _subject_report(
    report: Dict[str, Any], subject: str, papers: List[Dict[str, Any]], year: str
) -> Dict[str, Any]:
    """按学科裁剪多科考试报告；分数按本学科试卷重新合计。"""
    sliced = dict(report)
    prepared: List[Dict[str, Any]] = []
    for paper in papers:
        clone = dict(paper)
        if paper.get("noMainData") or paper.get("_noMain"):
            clone["subjectName"] = subject
            clone["subjectCode"] = ""
        clone["syncSubject"] = subject
        clone["syncYear"] = year
        prepared.append(clone)
    sliced["papers"] = prepared
    sliced["syncSubject"] = subject
    sliced["syncYear"] = year
    scores = [_numeric(p.get("userScore")) for p in prepared]
    full_scores = [_numeric(p.get("standardScore")) for p in prepared]
    if prepared and all(value is not None for value in scores):
        total = sum(value for value in scores if value is not None)
        sliced["score"] = int(total) if total.is_integer() else round(total, 2)
    if prepared and all(value is not None for value in full_scores):
        total = sum(value for value in full_scores if value is not None)
        sliced["standardTotalScore"] = int(total) if total.is_integer() else round(total, 2)
    return sliced


def _normalize_year(raw: Any) -> Optional[AcademicYear]:
    if isinstance(raw, dict):
        code = str(raw.get("code") or raw.get("name") or "").strip()
        begin = _parse_ms(raw.get("begin_ms") or raw.get("beginTime") or raw.get("start") or 0)
        end = _parse_ms(raw.get("end_ms") or raw.get("endTime") or raw.get("end") or 0)
    elif isinstance(raw, str):
        code = raw.strip()
        begin = 0
        end = 0
    else:
        code = str(getattr(raw, "code", "") or getattr(raw, "name", "") or "").strip()
        begin = _parse_ms(getattr(raw, "begin_ms", 0) or 0)
        end = _parse_ms(getattr(raw, "end_ms", 0) or 0)
    if not code and begin:
        code = academic_year_of_ms(begin)
    if not code:
        return None
    if not begin or not end:
        first = code.split("-")[0]
        year_start = int(first) if first.isdigit() else current_year_start()
        begin, end = bounds(year_start)
    if begin <= 0 or end <= begin:
        return None
    return AcademicYear(code=code, name=code, begin_ms=begin, end_ms=end)


def _resolve_years(client: Any, log: Callable[[str], None]) -> List[AcademicYear]:
    raw: Any = []
    try:
        raw = client.academic_years()
    except (AuthError, RiskStop):
        raise
    except Exception as exc:  # noqa: BLE001 - 学年接口失败时仍尽量同步
        log(f"⚠ 学年列表获取失败（{exc}），改用最近 {SYNC_YEARS} 个学年窗口继续")
        raw = []
    years: List[AcademicYear] = []
    seen: set = set()
    for entry in raw or []:
        year = _normalize_year(entry)
        if year is None or year.code in seen:
            continue
        seen.add(year.code)
        years.append(year)
    if not years:
        current = current_year_start()
        years = [
            AcademicYear(
                code=f"{start}-{start + 1}",
                name=f"{start}-{start + 1} 学年",
                begin_ms=bounds(start)[0],
                end_ms=bounds(start)[1],
            )
            for start in range(current, current - SYNC_YEARS, -1)
        ]
    years.sort(key=lambda item: item.code, reverse=True)
    return years[:SYNC_YEARS]


class _SyncState:
    """同步状态文件（原子写入）。"""

    def __init__(self, root: Path, log: Callable[[str], None] = lambda *_: None):
        self.root = Path(root)
        self.path = self.root / SYNC_STATE_NAME
        self.log = log
        self.items: Dict[str, Dict[str, Any]] = {}
        self.subjects: Dict[str, Dict[str, Any]] = {}
        self.dirty = False

    def load(self) -> None:
        if not self.path.exists():
            self.items = {}
            self.subjects = {}
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.log(f"⚠ 同步状态文件损坏，将重新建立：{exc}")
            self.items = {}
            self.subjects = {}
            return
        raw_items = data.get("items") if isinstance(data, dict) else None
        raw_subjects = data.get("subjects") if isinstance(data, dict) else None
        if not isinstance(raw_items, dict):
            self.log("⚠ 同步状态文件格式不正确，将重新建立")
            self.items = {}
            self.subjects = {}
            return
        self.items = {str(key): value for key, value in raw_items.items() if isinstance(value, dict)}
        self.subjects = (
            {str(key): value for key, value in raw_subjects.items() if isinstance(value, dict)}
            if isinstance(raw_subjects, dict)
            else {}
        )

    def save(self) -> bool:
        payload = {
            "version": STATE_VERSION,
            "updatedAt": now_iso(),
            "items": self.items,
            "subjects": self.subjects,
        }
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self.dirty = False
            return True
        except OSError as exc:
            self.log(f"⚠ 同步状态保存失败：{exc}")
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return False


@dataclass
class SyncTask:
    """一个可独立计数的同步单元：某学科的某份学情报告，或某份错题本试卷。"""

    key: str
    kind: str  # report | errorbook
    subject: str
    subject_code: str
    year: str
    source: str  # exam | homework | errorbook
    item_id: str
    fingerprint: str
    label: str
    item: Dict[str, Any] = field(default_factory=dict)
    exam: Dict[str, Any] = field(default_factory=dict)
    paper: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SubjectPlan:
    name: str
    code: str = ""
    tasks: List[SyncTask] = field(default_factory=list)
    status: str = "pending"
    note: str = ""
    fingerprint: str = ""

    @property
    def report_count(self) -> int:
        return sum(1 for task in self.tasks if task.kind == "report")

    @property
    def errorbook_count(self) -> int:
        return sum(1 for task in self.tasks if task.kind == "errorbook")

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)


@dataclass
class SyncPlan:
    root: Path
    formats: Tuple[str, ...]
    years: List[AcademicYear]
    subjects: List[SubjectPlan] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def total_tasks(self) -> int:
        return sum(len(subject.tasks) for subject in self.subjects)


def _resolve_rel(root: Path, rel: str) -> Optional[Path]:
    if not rel:
        return None
    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def _report_unchanged(root: Path, old: Dict[str, Any], fingerprint: str, formats: Sequence[str]) -> bool:
    if (
        not old
        or old.get("kind") != "report"
        or old.get("fingerprint") != fingerprint
        or old.get("pipeline") != PIPELINE_VERSION
    ):
        return False
    outputs = old.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        return False
    for output in outputs:
        if not isinstance(output, dict):
            return False
        folder = _resolve_rel(root, str(output.get("folder") or ""))
        if folder is None or not folder.is_dir():
            return False
        if not _files_exist(folder, "report", formats):
            return False
    return True


def _errorbook_unchanged(
    root: Path, old: Dict[str, Any], fingerprint: str, formats: Sequence[str]
) -> bool:
    if (
        not old
        or old.get("kind") != "errorbook"
        or old.get("fingerprint") != fingerprint
        or old.get("pipeline") != PIPELINE_VERSION
    ):
        return False
    status = old.get("status")
    if status == "empty":
        return True
    if status != "ok":
        return False
    folder = _resolve_rel(root, str(old.get("folder") or ""))
    if folder is None or not folder.is_dir():
        return False
    return _files_exist(folder, "paper", formats)


def _task_complete(state: _SyncState, root: Path, task: SyncTask, formats: Sequence[str]) -> bool:
    old = state.items.get(task.key) or {}
    if task.kind == "report":
        return _report_unchanged(root, old, task.fingerprint, formats)
    return _errorbook_unchanged(root, old, task.fingerprint, formats)


def _subject_catalog(report_client: Any, log: Callable[[str], None]) -> List[Tuple[str, str]]:
    """返回 [(学科编码, 学科名称)]；接口失败时回退内置学科表。"""
    raw: Any = []
    if hasattr(report_client, "subjects"):
        try:
            raw = report_client.subjects()
        except (AuthError, RiskStop):
            raise
        except Exception as exc:  # noqa: BLE001
            log(f"⚠ 学科列表获取失败（{exc}），使用内置学科表")
            raw = []
    out: List[Tuple[str, str]] = []
    seen: set = set()
    for entry in raw or []:
        if isinstance(entry, dict):
            code = _normalize_code(entry.get("code") or entry.get("subjectCode"))
            name = str(entry.get("name") or entry.get("subjectName") or "").strip()
        else:
            code = _normalize_code(getattr(entry, "code", ""))
            name = str(getattr(entry, "name", "") or "").strip()
        if not name:
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append((code, name))
    if not out:
        out = [(_normalize_code(code), name) for code, name in rt.SUBJECT_NAMES.items()]
    return out


def _build_subject_index(catalog: Sequence[Tuple[str, str]]):
    by_code: Dict[str, str] = {code: name for code, name in catalog if code}
    by_name: Dict[str, str] = {name: code for code, name in catalog}
    return by_code, by_name


def _subject_label(code: str, name: str, by_code: Dict[str, str]) -> str:
    if code and code in by_code:
        return by_code[code]
    if name:
        return name
    return rt.subject_name(code, "未知科目") or "未知科目"


def _make_subject_plan(
    subjects: Dict[str, SubjectPlan], code: str, name: str, by_code: Dict[str, str]
) -> SubjectPlan:
    code = _normalize_code(code)
    canonical = _subject_label(code, name, by_code)
    if canonical in subjects:
        plan = subjects[canonical]
        if code and not plan.code:
            plan.code = code
        return plan
    plan = SubjectPlan(name=canonical, code=code)
    subjects[canonical] = plan
    return plan


class _PlanCache:
    """列表扫描结果缓存：即时重复同步 / 重新确认范围时避免重复拉列表。"""

    def __init__(
        self,
        root: Path,
        values: Optional[Dict[str, Any]],
        ttl: float,
        log: Callable[[str], None],
    ) -> None:
        self.path = root / PLAN_CACHE_NAME
        self.values: Dict[str, Any] = dict(values or {})
        self.ttl = float(ttl)
        self.log = log
        self.dirty = False

    @classmethod
    def load(
        cls, root: Path, ttl: float, log: Callable[[str], None]
    ) -> Optional["_PlanCache"]:
        path = root / PLAN_CACHE_NAME
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("version") != PLAN_CACHE_VERSION:
            return None
        values = raw.get("values")
        if not isinstance(values, dict):
            return None
        try:
            saved_at = float(raw.get("savedAt") or 0)
        except (TypeError, ValueError):
            return None
        age = max(0.0, time.time() - saved_at)
        if ttl is not None and ttl >= 0 and age > ttl:
            return None
        log(
            f"使用列表缓存（{int(age)} 秒前拉取，有效期 {int(ttl)} 秒）；"
            "如需最新列表请刷新列表"
        )
        return cls(root, values, ttl, log)

    @classmethod
    def fresh(cls, root: Path, ttl: float, log: Callable[[str], None]) -> "_PlanCache":
        return cls(root, None, ttl, log)

    @staticmethod
    def _key(key: Any) -> str:
        return json.dumps(key, ensure_ascii=False, sort_keys=True, default=str)

    def call(self, key: Any, fn: Callable[[], Any]) -> Any:
        encoded = self._key(key)
        entry = self.values.get(encoded)
        if isinstance(entry, dict) and entry.get("ok"):
            return entry.get("value")
        try:
            value = fn()
        except (AuthError, RiskStop):
            raise
        except Exception:
            # 失败结果不写入缓存：一次网络抖动不能污染整个 TTL。
            raise
        self.values[encoded] = {"ok": True, "value": value}
        self.dirty = True
        return value

    def save(self) -> None:
        if not self.dirty:
            return
        payload = {
            "version": PLAN_CACHE_VERSION,
            "savedAt": time.time(),
            "savedAtText": now_iso(),
            "values": self.values,
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            os.replace(tmp, self.path)
            self.dirty = False
        except OSError as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            self.log(f"⚠ 写入列表缓存失败：{exc}")


class _CachedReportClient:
    """只代理范围扫描会用到的读取接口，并把结果 / 异常记入计划缓存。"""

    def __init__(self, inner: Any, cache: _PlanCache) -> None:
        self.inner = inner
        self.cache = cache

    def subjects(self) -> Any:
        return self.cache.call(("subjects",), self.inner.subjects)

    def list_reports(
        self,
        report_type: str = "exam",
        years: int = 3,
        keyword: str = "",
        subject: str = "",
        limit: int = 0,
        year_bounds: Any = None,
        progress: Any = None,
        subject_code: str = "",
    ) -> Any:
        windows = tuple(
            (int(item[0]), int(item[1])) for item in (year_bounds or [])
        )
        key = (
            "list_reports",
            report_type,
            keyword,
            subject,
            int(limit or 0),
            windows,
            _normalize_code(subject_code),
        )
        return self.cache.call(
            key,
            lambda: self.inner.list_reports(
                report_type,
                years=years,
                keyword=keyword,
                subject=subject,
                limit=limit,
                year_bounds=year_bounds,
                progress=progress,
                subject_code=subject_code,
            ),
        )

    def homework_list(
        self,
        years: int = 1,
        year_bounds: Any = None,
        progress: Any = None,
    ) -> Any:
        windows = tuple(
            (int(item[0]), int(item[1])) for item in (year_bounds or [])
        )
        key = ("homework_list", windows)
        return self.cache.call(
            key,
            lambda: self.inner.homework_list(
                years=years, year_bounds=year_bounds, progress=progress
            ),
        )


class _CachedZhixueClient:
    def __init__(self, inner: Any, cache: _PlanCache) -> None:
        self.inner = inner
        self.cache = cache

    def academic_years(self) -> Any:
        def fetch() -> List[Dict[str, Any]]:
            raw = self.inner.academic_years() or []
            items: List[Dict[str, Any]] = []
            for entry in raw:
                if isinstance(entry, dict):
                    code = str(entry.get("code") or entry.get("name") or "")
                    begin = int(entry.get("begin_ms") or 0)
                    end = int(entry.get("end_ms") or 0)
                    name = str(entry.get("name") or code)
                else:
                    code = str(getattr(entry, "code", "") or getattr(entry, "name", "") or "")
                    begin = int(getattr(entry, "begin_ms", 0) or 0)
                    end = int(getattr(entry, "end_ms", 0) or 0)
                    name = str(getattr(entry, "name", "") or code)
                items.append(
                    {"code": code, "name": name, "begin_ms": begin, "end_ms": end}
                )
            return items

        return self.cache.call(("academic_years",), fetch)

    def exams(self, years: Any = None) -> Any:
        chosen = list(years) if years else None
        year_key = tuple(
            (
                str(getattr(item, "code", "")),
                int(getattr(item, "begin_ms", 0) or 0),
                int(getattr(item, "end_ms", 0) or 0),
            )
            for item in (chosen or [])
        )
        key = ("exams", year_key)
        return self.cache.call(key, lambda: self.inner.exams(years=chosen))

    def papers(self, exam_id: str) -> Any:
        key = ("papers", str(exam_id))
        return self.cache.call(key, lambda: self.inner.papers(exam_id))


def build_sync_plan(
    client: Any,
    report_client: Any,
    root: os.PathLike[str] | str,
    formats: Iterable[Any] | str | None = DEFAULT_FORMATS,
    *,
    log: Callable[[str], None] = lambda *_: None,
    status: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    use_cache: bool = False,
    refresh: bool = False,
    cache_ttl: float = PLAN_CACHE_TTL,
) -> SyncPlan:
    """实际拉取一次列表，生成「学科 + 学年 + 份数」的同步计划及状态。"""
    fmt_list = normalize_formats(formats)
    say = status or (lambda *_: None)
    stop = should_stop or (lambda: False)

    root_path = Path(root).expanduser()
    root_path.mkdir(parents=True, exist_ok=True)
    resolved, note = resolve_root(root_path)
    if note:
        log(note.splitlines()[0])
    root_path = Path(resolved)

    cache: Optional[_PlanCache] = None
    if use_cache:
        if not refresh:
            cache = _PlanCache.load(root_path, cache_ttl, log)
        if cache is None:
            cache = _PlanCache.fresh(root_path, cache_ttl, log)
        report_client = _CachedReportClient(report_client, cache)
        client = _CachedZhixueClient(client, cache)

    years = _resolve_years(client, log)
    windows = [(year.begin_ms, year.end_ms) for year in years]
    if years:
        log(f"学年范围：{years[-1].code} ～ {years[0].code}（共 {len(years)} 个学年）")

    plan = SyncPlan(root=root_path, formats=fmt_list, years=list(years))
    catalog = _subject_catalog(report_client, log)
    by_code, by_name = _build_subject_index(catalog)
    subjects: Dict[str, SubjectPlan] = {}

    def check_stop() -> None:
        if stop():
            raise SyncCancelled("已取消同步范围扫描")

    # 1) 考试报告：按学科逐个拉取，服务端按 subjectCode 过滤
    log(f"拉取考试报告列表（{len(windows)} 个学年，按学科）…")
    for code, name in catalog:
        check_stop()
        canonical = _subject_label(code, name, by_code)
        say(f"拉取考试报告列表：{canonical}…")
        try:
            items = report_client.list_reports(
                "exam",
                year_bounds=windows,
                progress=None,
                subject_code=code,
            ) or []
        except (AuthError, RiskStop):
            raise
        except Exception as exc:  # noqa: BLE001
            message = f"考试报告列表获取失败（{canonical}）：{exc}"
            plan.errors.append(message)
            log(f"⚠ {message}")
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            exam_id = str(
                item.get("examId") or item.get("homeworkId") or item.get("examName") or ""
            ).strip()
            if not exam_id:
                continue
            item_copy = dict(item)
            item_copy.setdefault("_source", "exam")
            ms = item_date_ms(item_copy, "exam")
            year = academic_year_of_ms(ms) or "未知学年"
            subject_plan = _make_subject_plan(subjects, code, canonical, by_code)
            label = str(item_copy.get("examName") or exam_id)
            task = SyncTask(
                key=f"report:exam:{exam_id}:{subject_plan.name}",
                kind="report",
                subject=subject_plan.name,
                subject_code=subject_plan.code,
                year=year,
                source="exam",
                item_id=exam_id,
                fingerprint=content_fingerprint(
                    {"item": item_copy, "subject": subject_plan.name}, fmt_list
                ),
                label=label,
                item=item_copy,
            )
            subject_plan.tasks.append(task)

    # 2) 作业报告：列表接口一次返回全部学科，再按 subjectCode 归类
    check_stop()
    log("拉取作业报告列表…")
    say("拉取作业报告列表…")
    try:
        homework_items = report_client.homework_list(year_bounds=windows, progress=None) or []
    except (AuthError, RiskStop):
        raise
    except Exception as exc:  # noqa: BLE001
        message = f"作业报告列表获取失败：{exc}"
        plan.errors.append(message)
        log(f"⚠ {message}")
        homework_items = []
    for item in homework_items:
        if not isinstance(item, dict):
            continue
        homework_id = str(
            item.get("homeworkId") or item.get("homeworkName") or ""
        ).strip()
        if not homework_id:
            continue
        item_copy = dict(item)
        item_copy["_source"] = "homework"
        code = _normalize_code(item_copy.get("subjectCode") or "")
        name = _homework_subject(item_copy)
        if code and code in by_code:
            name = by_code[code]
        elif not code and name in by_name:
            code = by_name[name]
        subject_plan = _make_subject_plan(subjects, code, name, by_code)
        ms = item_date_ms(item_copy, "homework")
        year = academic_year_of_ms(ms) or "未知学年"
        label = str(item_copy.get("homeworkName") or homework_id)
        task = SyncTask(
            key=f"report:homework:{homework_id}:{subject_plan.name}",
            kind="report",
            subject=subject_plan.name,
            subject_code=subject_plan.code,
            year=year,
            source="homework",
            item_id=homework_id,
            fingerprint=content_fingerprint(
                {"item": item_copy, "subject": subject_plan.name}, fmt_list
            ),
            label=label,
            item=item_copy,
        )
        subject_plan.tasks.append(task)

    # 3) 错题本：先枚举考试与试卷，按试卷学科归类
    check_stop()
    log("拉取考试列表（错题本）…")
    say("拉取考试列表（错题本）…")
    try:
        exams = client.exams(years=years) or []
    except (AuthError, RiskStop):
        raise
    except Exception as exc:  # noqa: BLE001
        message = f"考试列表获取失败（错题本）：{exc}"
        plan.errors.append(message)
        log(f"⚠ {message}")
        exams = []
    exam_total = len(exams)
    error_total = 0
    for exam_index, exam in enumerate(exams, start=1):
        check_stop()
        if not isinstance(exam, dict):
            continue
        exam_id = str(exam.get("examId") or "").strip()
        if not exam_id:
            continue
        exam_name = str(exam.get("examName") or exam_id)
        say(f"读取错题本试卷列表 {exam_index}/{exam_total}：{exam_name}")
        try:
            papers = client.papers(exam_id) or []
        except (AuthError, RiskStop):
            raise
        except Exception as exc:  # noqa: BLE001
            message = f"错题本试卷列表获取失败：{exam_name}"
            plan.errors.append(message)
            log(f"✗ {message}（{exc}）")
            continue
        for paper in papers:
            if not isinstance(paper, dict):
                continue
            paper_id = str(paper.get("paperId") or "").strip()
            if not paper_id:
                continue
            code = _normalize_code(paper.get("subjectCode") or "")
            name = _subject_name(paper)
            if code and code in by_code:
                name = by_code[code]
            subject_plan = _make_subject_plan(subjects, code, name, by_code)
            ms = item_date_ms(exam, "exam") or item_date_ms(paper, "exam")
            year = academic_year_of_ms(ms) or "未知学年"
            paper_name = str(paper.get("paperName") or paper.get("title") or name)
            error_total += 1
            task = SyncTask(
                key=f"errorbook:{exam_id}:{paper_id}",
                kind="errorbook",
                subject=subject_plan.name,
                subject_code=subject_plan.code,
                year=year,
                source="errorbook",
                item_id=paper_id,
                fingerprint=content_fingerprint(
                    {"exam": exam, "paper": paper, "subject": subject_plan.name}, fmt_list
                ),
                label=f"{exam_name} / {paper_name}",
                exam=dict(exam),
                paper=dict(paper),
            )
            subject_plan.tasks.append(task)
    log(f"错题本：{exam_total} 场考试，{error_total} 份试卷")

    # 4) 计算学科计划指纹与上次状态
    state = _SyncState(root_path, log=log)
    state.load()
    year_codes = [year.code for year in years]
    ordered = list(subjects.values())
    # 按内置学科顺序展示（语文、数学、英语、物理…），未知学科排最后
    order = {name: idx for idx, (_, name) in enumerate(catalog)}
    ordered.sort(key=lambda sp: (order.get(sp.name, 10**6), sp.code, sp.name))
    for sp in ordered:
        sp.fingerprint = content_fingerprint(
            {
                "subject": sp.name,
                "years": year_codes,
                "tasks": [[task.key, task.fingerprint] for task in sp.tasks],
            },
            fmt_list,
        )
        old = state.subjects.get(sp.name) or {}
        status = "pending"
        note_text = ""
        if old.get("fingerprint") == sp.fingerprint:
            old_status = str(old.get("status") or "")
            if old_status == "completed":
                if all(
                    _task_complete(state, root_path, task, fmt_list) for task in sp.tasks
                ):
                    status = "completed"
                    note_text = "已完成，将自动跳过"
                else:
                    status = "pending"
                    note_text = "本地文件不完整，需要修复"
            elif old_status in ("aborted", "partial"):
                status = old_status
                note_text = (
                    "上次已中止，可继续同步"
                    if old_status == "aborted"
                    else "上次部分完成，可继续同步"
                )
            else:
                status = "pending"
        elif old:
            status = "pending"
            note_text = "有新数据或同步设置变化"
        sp.status = status
        sp.note = note_text
    plan.subjects = ordered
    if cache is not None:
        cache.save()
    return plan


def plan_text(plan: SyncPlan) -> str:
    """同步前展示的「确切学年 + 真实学科列表 + 份数 + 上次状态」。"""
    years = sorted(plan.years, key=lambda item: item.code)
    year_text = "、".join(year.code for year in years) if years else "—"
    lines = [
        f"同步目录：{plan.root}",
        f"输出格式：{' / '.join(plan.formats)}",
        f"学年范围（最近 {len(years)} 个学年）：{year_text}",
    ]
    if not plan.subjects:
        lines.append("学科范围：没有找到可同步的学情报告 / 错题本")
    else:
        lines.append(
            f"学科范围（共 {len(plan.subjects)} 个学科，"
            f"合计 {plan.total_tasks} 份数据）："
        )
        for sp in plan.subjects:
            state_text = sp.status_label + (f"（{sp.note}）" if sp.note else "")
            lines.append(
                f"  · {sp.name}：学情报告 {sp.report_count} 份，"
                f"错题本 {sp.errorbook_count} 份 · {state_text}"
            )
    if plan.errors:
        lines.append(f"注意：扫描范围时有 {len(plan.errors)} 条警告，详见日志。")
    return "\n".join(lines)


def select_subjects(
    plan: SyncPlan, requested: Optional[Iterable[str]] = None, *, full: bool = False
) -> List[str]:
    """根据用户选择/默认规则返回要同步的学科名列表。

    默认：跳过状态为 ``completed`` 的学科，只处理待同步 / 已中止 / 部分完成的学科；
    ``full=True`` 时全部重新处理。显式 ``requested`` 可传学科名称或编码。
    """
    if requested is None:
        return [
            sp.name for sp in plan.subjects if full or sp.status != "completed"
        ]
    wanted = {str(item).strip() for item in requested if str(item).strip()}
    chosen: List[str] = []
    for sp in plan.subjects:
        match = sp.name in wanted or (sp.code and sp.code in wanted)
        if not match:
            continue
        if not full and sp.status == "completed":
            continue
        if sp.name not in chosen:
            chosen.append(sp.name)
    return chosen


def unknown_subjects(plan: SyncPlan, requested: Iterable[str]) -> List[str]:
    known = set()
    for sp in plan.subjects:
        known.add(sp.name)
        if sp.code:
            known.add(sp.code)
    return [str(item) for item in requested if str(item).strip() and str(item).strip() not in known]


def default_selected_subjects(plan: SyncPlan) -> List[str]:
    return select_subjects(plan, None, full=False)


def subject_picker_rows(plan: SyncPlan) -> List[Tuple[str, bool, bool]]:
    """确认框的学科勾选行：(学科名, 是否可选, 默认是否勾选)。

    默认一律不勾选，避免用户只是打开确认框、没勾选某学科却仍被同步；
    已完成的学科自动跳过、不可勾选。
    """
    return [
        (sp.name, sp.status != "completed", False)
        for sp in plan.subjects
    ]


def estimate_eta(elapsed: float, done: int, total: int) -> Optional[float]:
    """按已完成份数估算剩余秒数；还没完成任何一份时返回 None（计算中）。"""
    remaining = max(0, int(total) - int(done))
    if remaining <= 0:
        return 0.0
    if done <= 0 or elapsed <= 0:
        return None
    return float(elapsed) / float(done) * float(remaining)


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None:
        return "计算中…"
    if seconds <= 0:
        return "0 秒"
    if seconds < 1:
        return "<1 秒"
    if seconds < 60:
        return f"{int(round(seconds))} 秒"
    minutes, secs = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes} 分 {secs:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


@dataclass
class SyncStats:
    root: str = ""
    formats: Tuple[str, ...] = ()
    startedAt: str = ""
    finishedAt: str = ""
    stopped: bool = False
    reports_total: int = 0
    reports_new: int = 0
    reports_updated: int = 0
    reports_unchanged: int = 0
    reports_failed: int = 0
    errorbooks_total: int = 0
    errorbooks_new: int = 0
    errorbooks_updated: int = 0
    errorbooks_unchanged: int = 0
    errorbooks_empty: int = 0
    errorbooks_failed: int = 0
    errors: List[str] = field(default_factory=list)
    subjects: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def summary(self) -> str:
        aborted = [
            name
            for name, rec in self.subjects.items()
            if str(rec.get("status") or "") == "aborted"
        ]
        partial = [
            name
            for name, rec in self.subjects.items()
            if str(rec.get("status") or "") == "partial"
        ]
        if self.stopped:
            head = "同步已中止"
        elif aborted:
            head = f"同步完成（{'、'.join(aborted)} 已中止）"
        elif partial:
            head = f"同步完成（{'、'.join(partial)} 有失败项）"
        else:
            head = "同步完成"
        reports = (
            f"学情报告 新增 {self.reports_new}，更新 {self.reports_updated}，"
            f"未变化 {self.reports_unchanged}，失败 {self.reports_failed}"
        )
        errorbooks = (
            f"错题本 新增 {self.errorbooks_new}，更新 {self.errorbooks_updated}，"
            f"未变化 {self.errorbooks_unchanged}，空数据 {self.errorbooks_empty}，"
            f"失败 {self.errorbooks_failed}"
        )
        line = f"{head}（{self.root}）：{reports}；{errorbooks}"
        subject_lines = [
            str(rec.get("summary") or rec.get("name") or "")
            for rec in self.subjects.values()
            if rec.get("summary")
        ]
        if subject_lines:
            return line + "\n" + "\n".join(subject_lines)
        return line

    def as_dict(self) -> Dict[str, Any]:
        return {
            "root": self.root,
            "formats": list(self.formats),
            "startedAt": self.startedAt,
            "finishedAt": self.finishedAt,
            "stopped": self.stopped,
            "reports": {
                "total": self.reports_total,
                "new": self.reports_new,
                "updated": self.reports_updated,
                "unchanged": self.reports_unchanged,
                "failed": self.reports_failed,
            },
            "errorbooks": {
                "total": self.errorbooks_total,
                "new": self.errorbooks_new,
                "updated": self.errorbooks_updated,
                "unchanged": self.errorbooks_unchanged,
                "empty": self.errorbooks_empty,
                "failed": self.errorbooks_failed,
            },
            "subjects": {name: dict(rec) for name, rec in self.subjects.items()},
            "errors": list(self.errors),
        }


class _ErrorBookProxy:
    """把已经取到的错题数据交给 export_paper，避免同一个接口请求两次。"""

    def __init__(self, client: Any, topics: List[Dict[str, Any]]):
        self._client = client
        self._topics = list(topics)

    def error_book(self, exam_id: str, paper_id: str) -> List[Dict[str, Any]]:
        return list(self._topics)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def sync_image_settings(
    cfg: Any,
    *,
    fast_mode: Optional[bool] = None,
    threads_override: Optional[int] = None,
) -> Tuple[int, Optional[Throttle]]:
    """解析同步图片线程数及高效模式下的图片限速器。

    普通模式返回 ``(image_threads, None)``，由 ImageDownloader 使用默认限速；
    高效模式提高图片线程数并去掉等待，但仍保留并发上限与失败重试。
    """
    fast = sync_fast_enabled(cfg, fast_mode)

    def num(key: str, default: float) -> float:
        try:
            raw = cfg.get(key) if hasattr(cfg, "get") else None
            return float(default if raw is None else raw)
        except (TypeError, ValueError):
            return float(default)

    if threads_override:
        threads = int(threads_override)
    elif fast:
        threads = int(num("sync_fast_image_threads", 12))
    else:
        threads = int(num("image_threads", 6))
    threads = max(1, threads)
    if not fast:
        return threads, None
    min_delay = max(0.0, num("sync_fast_min_delay", 0.0))
    max_delay = max(min_delay, num("sync_fast_max_delay", 0.02))
    image_concurrency = max(1, int(num("sync_fast_image_concurrency", 8)))
    image_throttle = Throttle(
        min_delay=min_delay,
        max_delay=max_delay,
        concurrency=min(threads, image_concurrency),
        retries=2,
    )
    return threads, image_throttle


class _Syncer:
    def __init__(
        self,
        client: Any,
        report_client: Any,
        root: Path,
        formats: Sequence[str],
        *,
        full: bool = False,
        log: Callable[[str], None] = lambda *_: None,
        should_stop: Optional[Callable[[], bool]] = None,
        threads: int = 6,
        progress: Optional[Callable[[int, int], None]] = None,
        status: Optional[Callable[[str], None]] = None,
        plan: Optional[SyncPlan] = None,
        selected_subjects: Optional[Iterable[str]] = None,
        subject_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        should_stop_subject: Optional[Callable[[str], bool]] = None,
        image_throttle: Optional[Throttle] = None,
    ):
        self.client = client
        self.report_client = report_client
        self.plan = plan
        if plan is not None:
            self.root = Path(plan.root)
            self.formats = tuple(plan.formats)
        else:
            self.root = Path(root).expanduser()
            self.formats = tuple(formats)
        self.full = bool(full)
        self.log = log
        self.should_stop = should_stop or (lambda: False)
        self.threads = max(1, int(threads or 6))
        self._progress_cb = progress or (lambda *_: None)
        self._status_cb = status or (lambda *_: None)
        self._subject_progress_cb = subject_progress or (lambda *_: None)
        self.should_stop_subject = should_stop_subject or (lambda _name: False)
        self.selected_subjects = list(selected_subjects) if selected_subjects is not None else None
        self.stats = SyncStats(
            root=str(self.root), formats=self.formats, startedAt=now_iso()
        )
        self.state = _SyncState(self.root, log=log)
        # 报告：保持与 GUI「学情报告」一致的导出内容（含答题卡原图），但不建筛选目录树
        self.report_options = ExportOptions(
            formats=self.formats,
            images=True,
            sheets=True,
            errorbooks=False,
            threads=self.threads,
            tree=False,
            duplicate="overwrite",
        )
        # 错题本：只导出错题本数据（不含原卷/答题卡）
        self.error_options = ExportOptions(
            formats=self.formats,
            images=True,
            sheets=False,
            errorbooks=True,
            threads=self.threads,
            tree=False,
            duplicate="overwrite",
        )
        self._report_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # 整个同步运行共用一个图片下载器：同一 URL 只下载/清理一次，
        # 后续报告直接复制已处理好的本地文件，避免重复网络请求与去水印裁剪。
        self.image_downloader = ImageDownloader(
            log=self.log, threads=self.threads, throttle=image_throttle
        )

    # ------------------------------------------------------------ 界面进度
    def _progress(self, done: int, total: int) -> None:
        try:
            self._progress_cb(int(done), int(total))
        except Exception:  # noqa: BLE001 - 界面回调异常不能打断同步
            pass

    def _status(self, text: str) -> None:
        try:
            self._status_cb(str(text))
        except Exception:  # noqa: BLE001
            pass

    def _emit_subject(self, subject: SubjectPlan, rec: Dict[str, Any], status: str) -> None:
        try:
            self._subject_progress_cb(
                {
                    "subject": subject.name,
                    "code": subject.code,
                    "status": status,
                    "done": rec["done"],
                    "total": rec["total"],
                    "percent": rec["percent"],
                    "eta_seconds": rec["eta_seconds"],
                    "eta_text": rec["eta_text"],
                    "summary": rec["summary"],
                }
            )
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 路径工具
    def _rel(self, folder: Path) -> str:
        try:
            return folder.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return ""

    def _resolve_rel(self, rel: str) -> Optional[Path]:
        return _resolve_rel(self.root, rel)

    def _remove_folder(self, rel: str) -> None:
        target = self._resolve_rel(rel)
        if target is None or not target.exists() or not target.is_dir():
            return
        try:
            shutil.rmtree(target)
        except OSError as exc:
            self.log(f"⚠ 清理旧目录失败：{target}（{exc}）")

    def _stop_requested(self) -> bool:
        try:
            return bool(self.should_stop())
        except Exception:  # noqa: BLE001
            return False

    def _subject_stop_requested(self, name: str) -> bool:
        try:
            return bool(self.should_stop_subject(name))
        except Exception:  # noqa: BLE001
            return False

    def _save_state(self) -> None:
        if self.state.dirty:
            self.state.save()

    # ------------------------------------------------------------ 增量判断
    def _report_unchanged(self, old: Dict[str, Any], fingerprint: str) -> bool:
        return _report_unchanged(self.root, old, fingerprint, self.formats)

    def _errorbook_unchanged(self, old: Dict[str, Any], fingerprint: str) -> bool:
        return _errorbook_unchanged(self.root, old, fingerprint, self.formats)

    def _task_unchanged(self, task: SyncTask) -> bool:
        old = self.state.items.get(task.key) or {}
        if task.kind == "report":
            return self._report_unchanged(old, task.fingerprint)
        return self._errorbook_unchanged(old, task.fingerprint)

    # ------------------------------------------------------------ 报告同步
    def _build_full_report(self, task: SyncTask) -> Dict[str, Any]:
        cache_key = (task.source, task.item_id)
        if cache_key in self._report_cache:
            return self._report_cache[cache_key]
        if task.source == "homework":
            report = build_homework_report(self.report_client, task.item, log=self.log)
        else:
            report = build_report(self.report_client, task.item, log=self.log)
        if isinstance(report, dict):
            self._report_cache[cache_key] = report
        return report

    def _execute_report_task(self, task: SyncTask) -> str:
        item = task.item
        source = task.source
        item_id = task.item_id
        old = self.state.items.get(task.key) or {}
        self.log(f"→ 学情报告（{task.subject}）：{task.label}")

        report = self._build_full_report(task)
        subject_dir = fmt.safe_part(task.subject, 60) or "未知科目"
        year_dir = fmt.safe_part(task.year, 40) or "未知学年"
        base = self.root / REPORT_DIR / subject_dir / year_dir
        if source == "homework":
            report_payload = dict(report)
            report_payload["syncSubject"] = task.subject
            report_payload["syncYear"] = task.year
            target, _files = export_homework(
                report_payload,
                base,
                self.report_options,
                log=self.log,
                downloader=self.image_downloader,
            )
            folder = Path(target)
            actual = tuple(
                name for name in self.formats if (folder / f"report.{name}").is_file()
            )
            error = ""
        else:
            papers = [
                paper
                for paper in (report.get("papers") or [])
                if isinstance(paper, dict)
                and _paper_matches(paper, task.subject, task.subject_code)
            ]
            if not papers:
                raise RuntimeError(f"报告中没有找到「{task.subject}」学科的试卷")
            report_payload = _subject_report(report, task.subject, papers, task.year)
            result = export_report(
                report_payload,
                base,
                self.report_options,
                log=self.log,
                downloader=self.image_downloader,
            )
            folder = Path(result.folder)
            actual = tuple(
                name for name in self.formats if (folder / f"report.{name}").is_file()
            )
            error = result.error or ""

        folder_rel = self._rel(folder)
        if not folder_rel:
            raise RuntimeError(f"报告目录不在同步根目录内：{folder}")
        _prune_formats(folder, "report", self.formats)
        complete = len(actual) == len(self.formats)
        if not complete:
            missing = [name for name in self.formats if name not in actual]
            detail = error or f"缺少格式：{','.join(missing)}"
            message = f"{task.label}（{task.subject}）导出不完整：{detail}"
            self.stats.errors.append(message)
            self.log(f"  ⚠ {message}")

        old_folders: List[str] = []
        if isinstance(old.get("outputs"), list):
            old_folders = [
                str(entry.get("folder"))
                for entry in old["outputs"]
                if isinstance(entry, dict) and entry.get("folder")
            ]
        outputs = [
            {
                "subject": task.subject,
                "year": task.year,
                "folder": folder_rel,
                "formats": list(actual),
            }
        ]
        new_folders = {entry["folder"] for entry in outputs}
        for rel in old_folders:
            if rel not in new_folders:
                self._remove_folder(rel)

        old_kind = old.get("kind") == "report"
        self.state.items[task.key] = {
            "kind": "report",
            "source": source,
            "id": item_id,
            "subject": task.subject,
            "year": task.year,
            "fingerprint": task.fingerprint,
            "formats": list(self.formats),
            "pipeline": PIPELINE_VERSION,
            "outputs": outputs,
            "updatedAt": now_iso(),
        }
        self.state.dirty = True
        if not complete:
            return "failed"
        if old_kind:
            self.log("  ✓ 学情报告已更新")
            return "updated"
        self.log("  ✓ 学情报告已新增")
        return "new"

    # ------------------------------------------------------------ 错题本同步
    def _execute_errorbook_task(self, task: SyncTask) -> str:
        exam = task.exam
        paper = task.paper
        exam_id = str(exam.get("examId") or "").strip()
        paper_id = str(paper.get("paperId") or "").strip()
        if not exam_id or not paper_id:
            raise ValueError("考试或试卷缺少 ID")
        old = self.state.items.get(task.key) or {}
        ms = item_date_ms(exam, "exam") or item_date_ms(paper, "exam")
        date_text = ms_date(ms) or "未知日期"
        subject = task.subject
        year = task.year
        subject_dir = fmt.safe_part(subject, 60) or "未知科目"
        year_dir = fmt.safe_part(year, 40) or "未知学年"
        exam_name = str(exam.get("examName") or "")
        paper_name = str(paper.get("paperName") or paper.get("title") or subject)
        self.log(f"→ 错题本（{subject}）：{exam_name} / {paper_name}")

        try:
            topics = self.client.error_book(exam_id, paper_id) or []
        except NoTopicData:
            topics = []
        except (AuthError, RiskStop):
            raise

        old_folder_rel = str(old.get("folder") or "")
        old_ok = old.get("kind") == "errorbook" and old.get("status") == "ok"

        if not topics:
            if old_ok and old_folder_rel:
                self._remove_folder(old_folder_rel)
            self.state.items[task.key] = {
                "kind": "errorbook",
                "fingerprint": task.fingerprint,
                "status": "empty",
                "pipeline": PIPELINE_VERSION,
                "folder": "",
                "formats": [],
                "subject": subject,
                "year": year,
                "checkedAt": now_iso(),
            }
            self.state.dirty = True
            return "empty"

        base_name = f"{date_text}_{exam_name}_{paper_name}"
        folder_name = f"{safe_name(base_name, 90)}_{paper_id[:8]}"
        folder = self.root / ERRORBOOK_DIR / subject_dir / year_dir / folder_name
        folder_rel = self._rel(folder)
        if not folder_rel:
            raise RuntimeError(f"错题本目录不在同步根目录内：{folder}")
        proxy = _ErrorBookProxy(self.client, topics)
        export_paper(
            proxy,
            exam,
            paper,
            folder,
            self.image_downloader,
            self.error_options,
            self.log,
        )
        actual = tuple(
            name for name in self.formats if (folder / f"paper.{name}").is_file()
        )
        if not actual:
            raise RuntimeError("错题本没有写出任何文件")
        _prune_formats(folder, "paper", self.formats)
        complete = len(actual) == len(self.formats)
        if old_ok and old_folder_rel and old_folder_rel != folder_rel:
            self._remove_folder(old_folder_rel)
        self.state.items[task.key] = {
            "kind": "errorbook",
            "fingerprint": task.fingerprint,
            "status": "ok",
            "pipeline": PIPELINE_VERSION,
            "folder": folder_rel,
            "formats": list(self.formats if complete else actual),
            "subject": subject,
            "year": year,
            "updatedAt": now_iso(),
        }
        self.state.dirty = True
        if not complete:
            missing = [name for name in self.formats if name not in actual]
            detail = f"缺少格式：{','.join(missing)}"
            message = f"{task.label} 导出不完整：{detail}"
            self.stats.errors.append(message)
            self.log(f"  ⚠ 错题本导出不完整：{detail}")
            return "failed"
        if old_ok:
            self.log("  ✓ 错题本已更新")
            return "updated"
        self.log("  ✓ 错题本已新增")
        return "new"

    def _execute_task(self, task: SyncTask) -> str:
        if task.kind == "report":
            return self._execute_report_task(task)
        return self._execute_errorbook_task(task)

    # ------------------------------------------------------------ 学科统计
    @staticmethod
    def _label(status: str) -> str:
        return STATUS_LABELS.get(status, status)

    def _subject_summary(self, rec: Dict[str, Any]) -> str:
        status = str(rec.get("status") or "running")
        name = rec["name"]
        done = int(rec["done"])
        total = int(rec["total"])
        percent = float(rec.get("percent") or 0.0)
        text = f"{name}：{self._label(status)}（{done}/{total}，{percent:.0f}%）"
        parts: List[str] = []
        if rec["reports_total"]:
            parts.append(
                f"学情报告 新增 {rec['reports_new']}、更新 {rec['reports_updated']}、"
                f"未变 {rec['reports_unchanged']}、失败 {rec['reports_failed']}"
            )
        if rec["errorbooks_total"]:
            parts.append(
                f"错题本 新增 {rec['errorbooks_new']}、更新 {rec['errorbooks_updated']}、"
                f"未变 {rec['errorbooks_unchanged']}、空数据 {rec['errorbooks_empty']}、"
                f"失败 {rec['errorbooks_failed']}"
            )
        if parts:
            text += "；" + "；".join(parts)
        return text

    def _new_subject_rec(self, subject: SubjectPlan) -> Dict[str, Any]:
        reports = subject.report_count
        errorbooks = subject.errorbook_count
        rec: Dict[str, Any] = {
            "name": subject.name,
            "code": subject.code,
            "status": "running",
            "total": len(subject.tasks),
            "done": 0,
            "percent": 0.0,
            "eta_seconds": None,
            "eta_text": "计算中…",
            "reports_total": reports,
            "reports_new": 0,
            "reports_updated": 0,
            "reports_unchanged": 0,
            "reports_failed": 0,
            "errorbooks_total": errorbooks,
            "errorbooks_new": 0,
            "errorbooks_updated": 0,
            "errorbooks_unchanged": 0,
            "errorbooks_empty": 0,
            "errorbooks_failed": 0,
            "summary": f"{subject.name}：等待中（0/{len(subject.tasks)}）",
        }
        self.stats.reports_total += reports
        self.stats.errorbooks_total += errorbooks
        return rec

    def _skipped_rec(self, subject: SubjectPlan) -> Dict[str, Any]:
        rec: Dict[str, Any] = {
            "name": subject.name,
            "code": subject.code,
            "status": "skipped",
            "total": len(subject.tasks),
            "done": len(subject.tasks),
            "percent": 100.0,
            "eta_seconds": 0.0,
            "eta_text": "0 秒",
            "reports_total": 0,
            "reports_new": 0,
            "reports_updated": 0,
            "reports_unchanged": 0,
            "reports_failed": 0,
            "errorbooks_total": 0,
            "errorbooks_new": 0,
            "errorbooks_updated": 0,
            "errorbooks_unchanged": 0,
            "errorbooks_empty": 0,
            "errorbooks_failed": 0,
        }
        rec["summary"] = self._subject_summary(rec)
        return rec

    def _record_outcome(self, rec: Dict[str, Any], task: SyncTask, outcome: str) -> None:
        if task.kind == "report":
            if outcome == "new":
                rec["reports_new"] += 1
                self.stats.reports_new += 1
            elif outcome == "updated":
                rec["reports_updated"] += 1
                self.stats.reports_updated += 1
            elif outcome == "unchanged":
                rec["reports_unchanged"] += 1
                self.stats.reports_unchanged += 1
            else:
                rec["reports_failed"] += 1
                self.stats.reports_failed += 1
        else:
            if outcome == "new":
                rec["errorbooks_new"] += 1
                self.stats.errorbooks_new += 1
            elif outcome == "updated":
                rec["errorbooks_updated"] += 1
                self.stats.errorbooks_updated += 1
            elif outcome == "empty":
                rec["errorbooks_empty"] += 1
                self.stats.errorbooks_empty += 1
            elif outcome == "unchanged":
                rec["errorbooks_unchanged"] += 1
                self.stats.errorbooks_unchanged += 1
            else:
                rec["errorbooks_failed"] += 1
                self.stats.errorbooks_failed += 1

    def _finish_subject(self, subject: SubjectPlan, rec: Dict[str, Any], status: str) -> None:
        rec["status"] = status
        rec["percent"] = (
            round(rec["done"] / rec["total"] * 100.0, 1) if rec["total"] else 100.0
        )
        rec["eta_seconds"] = 0.0
        rec["eta_text"] = "0 秒"
        rec["summary"] = self._subject_summary(rec)
        self.stats.subjects[subject.name] = rec
        state_record = {
            "fingerprint": subject.fingerprint,
            "status": status,
            "total": rec["total"],
            "done": rec["done"],
            "updatedAt": now_iso(),
        }
        if self.state.subjects.get(subject.name) != state_record:
            self.state.subjects[subject.name] = state_record
            self.state.dirty = True
        self._save_state()
        self.log(rec["summary"])
        self._emit_subject(subject, rec, status)

    # ------------------------------------------------------------ 主流程
    def run(self) -> SyncStats:
        if self.plan is None:
            self.root.mkdir(parents=True, exist_ok=True)
            plan = build_sync_plan(
                self.client,
                self.report_client,
                self.root,
                self.formats,
                log=self.log,
                status=self._status,
                should_stop=self.should_stop,
            )
            self.plan = plan
            self.root = Path(plan.root)
            self.formats = tuple(plan.formats)
            self.stats.root = str(self.root)
            self.stats.formats = self.formats
            self.report_options = ExportOptions(
                formats=self.formats,
                images=True,
                sheets=True,
                errorbooks=False,
                threads=self.threads,
                tree=False,
                duplicate="overwrite",
            )
            self.error_options = ExportOptions(
                formats=self.formats,
                images=True,
                sheets=False,
                errorbooks=True,
                threads=self.threads,
                tree=False,
                duplicate="overwrite",
            )
        plan = self.plan
        self.root = Path(plan.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.stats.root = str(self.root)
        self.state = _SyncState(self.root, log=self.log)
        self.state.load()
        for message in plan.errors:
            if message not in self.stats.errors:
                self.stats.errors.append(message)

        selected_names = select_subjects(
            plan, self.selected_subjects, full=self.full
        )
        selected_set = set(selected_names)
        selected = [sp for sp in plan.subjects if sp.name in selected_set]
        # 已完成且没有被选中的学科记录为跳过；显式排除了待同步学科则保持不动
        for sp in plan.subjects:
            if sp.name in selected_set:
                continue
            if sp.status == "completed":
                rec = self._skipped_rec(sp)
                self.stats.subjects[sp.name] = rec
                self.log(rec["summary"])
                self._emit_subject(sp, rec, "skipped")

        total_all = sum(len(sp.tasks) for sp in selected)
        done_all = 0
        self._progress(0, total_all)
        if not selected:
            self.log("没有需要同步的学科（已完成的学科已跳过）")

        for idx, sp in enumerate(selected):
            if self._stop_requested():
                self.stats.stopped = True
                for remaining in selected[idx:]:
                    rec = self._new_subject_rec(remaining)
                    self._finish_subject(remaining, rec, "aborted")
                break
            rec = self._new_subject_rec(sp)
            self.stats.subjects[sp.name] = rec
            self.log(
                f"开始同步学科：{sp.name}（学情报告 {sp.report_count} 份，"
                f"错题本 {sp.errorbook_count} 份）"
            )
            self._status(f"同步学科：{sp.name}（0/{len(sp.tasks)}）")
            self._emit_subject(sp, rec, "running")
            started = time.monotonic()
            failed = False
            aborted = False
            for task in sp.tasks:
                if self._stop_requested() or self._subject_stop_requested(sp.name):
                    aborted = True
                    if self._stop_requested():
                        self.stats.stopped = True
                    break
                if not self.full and self._task_unchanged(task):
                    outcome = "unchanged"
                else:
                    self._status(
                        f"同步 {sp.name} {rec['done'] + 1}/{rec['total']}：{task.label}"
                    )
                    try:
                        outcome = self._execute_task(task)
                    except (AuthError, RiskStop):
                        # 保留当前已落盘/已记录的条目与状态，交给外层错误处理
                        raise
                    except Exception as exc:  # noqa: BLE001
                        outcome = "failed"
                        message = (
                            f"{'学情报告' if task.kind == 'report' else '错题本'}"
                            f"同步失败：{task.label}"
                        )
                        self.stats.errors.append(message)
                        self.log(f"✗ {message}（{exc}）")
                self._record_outcome(rec, task, outcome)
                if outcome == "failed":
                    failed = True
                rec["done"] += 1
                done_all += 1
                elapsed = max(0.0, time.monotonic() - started)
                rec["percent"] = round(rec["done"] / rec["total"] * 100.0, 1)
                eta = estimate_eta(elapsed, rec["done"], rec["total"])
                rec["eta_seconds"] = eta
                rec["eta_text"] = format_eta(eta)
                rec["summary"] = self._subject_summary(rec)
                self._emit_subject(sp, rec, "running")
                self._progress(done_all, total_all)
                self._save_state()

            if aborted:
                status = "aborted"
            elif failed:
                status = "partial"
            else:
                status = "completed"
            self._finish_subject(sp, rec, status)
            if status == "aborted" and self._stop_requested():
                for remaining in selected[idx + 1:]:
                    rec2 = self._new_subject_rec(remaining)
                    self._finish_subject(remaining, rec2, "aborted")
                break

        self.stats.finishedAt = now_iso()
        self.log(self.stats.summary())
        return self.stats


def sync_user_data(
    client: Any,
    report_client: Any,
    root: os.PathLike[str] | str,
    formats: Iterable[Any] | str | None = DEFAULT_FORMATS,
    *,
    full: bool = False,
    log: Callable[[str], None] = lambda *_: None,
    should_stop: Optional[Callable[[], bool]] = None,
    threads: int = 6,
    progress: Optional[Callable[[int, int], None]] = None,
    status: Optional[Callable[[str], None]] = None,
    plan: Optional[SyncPlan] = None,
    selected_subjects: Optional[Iterable[str]] = None,
    subject_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    should_stop_subject: Optional[Callable[[str], bool]] = None,
    image_throttle: Optional[Throttle] = None,
) -> SyncStats:
    """同步当前用户的学情报告与错题本到 ``root``。

    ``plan`` 可以传入 :func:`build_sync_plan` 的结果，避免再次拉列表；
    ``selected_subjects`` 为选中的学科名/编码列表（默认只处理未完成学科）；
    ``subject_progress`` 接收每个学科的进度事件；``should_stop_subject(name)``
    返回 True 时仅中止该学科，其他学科继续。
    """
    runner = _Syncer(
        client,
        report_client,
        Path(root).expanduser(),
        normalize_formats(formats),
        full=full,
        log=log,
        should_stop=should_stop,
        threads=threads,
        progress=progress,
        status=status,
        plan=plan,
        selected_subjects=selected_subjects,
        subject_progress=subject_progress,
        should_stop_subject=should_stop_subject,
        image_throttle=image_throttle,
    )
    return runner.run()
