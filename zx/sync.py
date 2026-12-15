"""用户数据单向同步：学情报告 + 错题本 → 本地目录。

设计目标（与产品需求一致）：

* 单向：只读取智学网当前账号的数据写到本地，不向平台回写任何内容；
* 只同步当前用户自己的数据（学情报告 / 错题本），不包含「全国试卷」试卷库；
* 不做关键词 / 学科过滤：覆盖账号下全部学科、最近 3 个学年（含当前学年）；
* 输出目录第一层按「学科」，第二层按「学年」分类；
* 增量：``<同步目录>/.sync_state.json`` 记录每条数据的内容指纹与已落盘文件；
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
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import formats as fmt
from . import report_types as rt
from .api import AcademicYear, AuthError, NoTopicData, ZhixueClient, ZhixueError
from .export import ExportOptions, ImageDownloader, export_paper, safe_name
from .homework_report import build_homework_report, export_homework
from .paths import resolve_root
from .report import ReportClient, build_report, export_report, ms_date
from .schoolyear import CST, bounds, current_year_start, recent_bounds
from .throttle import RiskStop

SYNC_STATE_NAME = ".sync_state.json"
STATE_VERSION = 1
REPORT_DIR = "学情报告"
ERRORBOOK_DIR = "错题本"
SUPPORTED_FORMATS = ("json", "md", "docx", "pdf")
DEFAULT_FORMATS = ("json", "md")
SYNC_YEARS = 3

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
    """同步前向用户展示的「学科 + 学年」范围说明。"""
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
        self.dirty = False

    def load(self) -> None:
        if not self.path.exists():
            self.items = {}
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.log(f"⚠ 同步状态文件损坏，将重新建立：{exc}")
            self.items = {}
            return
        raw_items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(raw_items, dict):
            self.log("⚠ 同步状态文件格式不正确，将重新建立")
            self.items = {}
            return
        self.items = {str(key): value for key, value in raw_items.items() if isinstance(value, dict)}

    def save(self) -> bool:
        payload = {
            "version": STATE_VERSION,
            "updatedAt": now_iso(),
            "items": self.items,
        }
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        try:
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

    def summary(self) -> str:
        head = "同步已停止" if self.stopped else "同步完成"
        reports = (
            f"学情报告 新增 {self.reports_new}，更新 {self.reports_updated}，"
            f"未变化 {self.reports_unchanged}，失败 {self.reports_failed}"
        )
        errorbooks = (
            f"错题本 新增 {self.errorbooks_new}，更新 {self.errorbooks_updated}，"
            f"未变化 {self.errorbooks_unchanged}，空数据 {self.errorbooks_empty}，"
            f"失败 {self.errorbooks_failed}"
        )
        return f"{head}（{self.root}）：{reports}；{errorbooks}"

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
    ):
        self.client = client
        self.report_client = report_client
        self.root = Path(root)
        self.formats = tuple(formats)
        self.full = bool(full)
        self.log = log
        self.should_stop = should_stop or (lambda: False)
        self.threads = max(1, int(threads or 6))
        self._progress_cb = progress or (lambda *_: None)
        self._status_cb = status or (lambda *_: None)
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

    # ------------------------------------------------------------ 路径工具
    def _rel(self, folder: Path) -> str:
        try:
            return folder.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return ""

    def _resolve_rel(self, rel: str) -> Optional[Path]:
        if not rel:
            return None
        target = (self.root / rel).resolve()
        try:
            target.relative_to(self.root.resolve())
        except ValueError:
            return None
        return target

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

    def _save_state(self) -> None:
        if self.state.dirty:
            self.state.save()

    # ------------------------------------------------------------ 增量判断
    def _report_unchanged(self, old: Dict[str, Any], fingerprint: str) -> bool:
        if not old or old.get("kind") != "report" or old.get("fingerprint") != fingerprint:
            return False
        outputs = old.get("outputs")
        if not isinstance(outputs, list) or not outputs:
            return False
        for output in outputs:
            if not isinstance(output, dict):
                return False
            folder = self._resolve_rel(str(output.get("folder") or ""))
            if folder is None or not folder.is_dir():
                return False
            if not _files_exist(folder, "report", self.formats):
                return False
        return True

    def _errorbook_unchanged(self, old: Dict[str, Any], fingerprint: str) -> bool:
        if not old or old.get("kind") != "errorbook" or old.get("fingerprint") != fingerprint:
            return False
        status = old.get("status")
        if status == "empty":
            return True
        if status != "ok":
            return False
        folder = self._resolve_rel(str(old.get("folder") or ""))
        if folder is None or not folder.is_dir():
            return False
        return _files_exist(folder, "paper", self.formats)

    # ------------------------------------------------------------ 报告同步
    def _sync_report_item(self, item: Dict[str, Any], source: str) -> None:
        if not isinstance(item, dict):
            return
        item_id = str(
            item.get("examId") or item.get("homeworkId") or item.get("homeworkName") or ""
        ).strip()
        if not item_id:
            raise ValueError("列表项缺少 ID")
        label = str(item.get("examName") or item.get("homeworkName") or item_id)
        key = f"report:{source}:{item_id}"
        fingerprint = content_fingerprint(item, self.formats)
        old = self.state.items.get(key) or {}

        self.stats.reports_total += 1
        if not self.full and self._report_unchanged(old, fingerprint):
            self.stats.reports_unchanged += 1
            return

        ms = item_date_ms(item, source)
        year = academic_year_of_ms(ms) or "未知学年"
        self.log(f"→ 学情报告：{label}")

        plans: List[Tuple[str, Dict[str, Any]]] = []
        if source == "homework":
            report = build_homework_report(self.report_client, item, log=self.log)
            subject = _homework_subject(item, report)
            report = dict(report)
            report["syncSubject"] = subject
            report["syncYear"] = year
            plans.append((subject, report))
        else:
            report = build_report(self.report_client, item, log=self.log)
            groups: Dict[str, List[Dict[str, Any]]] = {}
            for paper in report.get("papers") or []:
                if not isinstance(paper, dict):
                    continue
                subject = _subject_name(paper)
                groups.setdefault(subject, []).append(paper)
            if not groups:
                groups["未知科目"] = []
            for subject, papers in groups.items():
                plans.append((subject, _subject_report(report, subject, papers, year)))

        outputs: List[Dict[str, Any]] = []
        all_complete = True
        for subject, report_payload in plans:
            subject_dir = fmt.safe_part(subject, 60) or "未知科目"
            year_dir = fmt.safe_part(year, 40) or "未知学年"
            base = self.root / REPORT_DIR / subject_dir / year_dir
            if source == "homework":
                target, _files = export_homework(
                    report_payload, base, self.report_options, log=self.log
                )
                folder = Path(target)
                actual = tuple(
                    name for name in self.formats if (folder / f"report.{name}").is_file()
                )
                error = ""
            else:
                result = export_report(
                    report_payload, base, self.report_options, log=self.log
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
                all_complete = False
                missing = [name for name in self.formats if name not in actual]
                detail = error or f"缺少格式：{','.join(missing)}"
                self.stats.errors.append(f"{label}（{subject}）导出不完整：{detail}")
                self.log(f"  ⚠ {label}（{subject}）导出不完整：{detail}")
            outputs.append(
                {
                    "subject": subject,
                    "year": year,
                    "folder": folder_rel,
                    "formats": list(actual),
                }
            )

        old_folders: List[str] = []
        if isinstance(old.get("outputs"), list):
            old_folders = [
                str(entry.get("folder"))
                for entry in old["outputs"]
                if isinstance(entry, dict) and entry.get("folder")
            ]
        new_folders = {entry["folder"] for entry in outputs}
        for rel in old_folders:
            if rel not in new_folders:
                self._remove_folder(rel)

        if not outputs:
            raise RuntimeError("没有可写出的学情报告")
        self.state.items[key] = {
            "kind": "report",
            "source": source,
            "id": item_id,
            "fingerprint": fingerprint,
            "formats": list(self.formats),
            "outputs": outputs,
            "updatedAt": now_iso(),
        }
        self.state.dirty = True
        if all_complete:
            if old.get("kind") == "report":
                self.stats.reports_updated += 1
                self.log("  ✓ 学情报告已更新")
            else:
                self.stats.reports_new += 1
                self.log("  ✓ 学情报告已新增")
        else:
            self.stats.reports_failed += 1

    # ------------------------------------------------------------ 错题本同步
    def _sync_errorbook_paper(self, exam: Dict[str, Any], paper: Dict[str, Any]) -> None:
        if not isinstance(exam, dict) or not isinstance(paper, dict):
            return
        exam_id = str(exam.get("examId") or "").strip()
        paper_id = str(paper.get("paperId") or "").strip()
        if not exam_id or not paper_id:
            raise ValueError("考试或试卷缺少 ID")
        key = f"errorbook:{exam_id}:{paper_id}"
        fingerprint = content_fingerprint(
            {"exam": exam, "paper": paper}, self.formats
        )
        old = self.state.items.get(key) or {}
        self.stats.errorbooks_total += 1
        if not self.full and self._errorbook_unchanged(old, fingerprint):
            self.stats.errorbooks_unchanged += 1
            return

        ms = item_date_ms(exam, "exam") or item_date_ms(paper, "exam")
        date_text = ms_date(ms) or "未知日期"
        year = academic_year_of_ms(ms) or "未知学年"
        subject = _subject_name(paper)
        subject_dir = fmt.safe_part(subject, 60) or "未知科目"
        year_dir = fmt.safe_part(year, 40) or "未知学年"
        exam_name = str(exam.get("examName") or "")
        paper_name = str(paper.get("paperName") or paper.get("title") or subject)
        self.log(f"→ 错题本：{exam_name} / {paper_name}")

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
            self.state.items[key] = {
                "kind": "errorbook",
                "fingerprint": fingerprint,
                "status": "empty",
                "folder": "",
                "formats": [],
                "subject": subject,
                "year": year,
                "checkedAt": now_iso(),
            }
            self.state.dirty = True
            self.stats.errorbooks_empty += 1
            return

        base_name = f"{date_text}_{exam_name}_{paper_name}"
        folder_name = (
            f"{safe_name(base_name, 90)}_{paper_id[:8]}"
        )
        folder = self.root / ERRORBOOK_DIR / subject_dir / year_dir / folder_name
        folder_rel = self._rel(folder)
        if not folder_rel:
            raise RuntimeError(f"错题本目录不在同步根目录内：{folder}")
        proxy = _ErrorBookProxy(self.client, topics)
        downloader = ImageDownloader(log=self.log, threads=self.threads)
        export_paper(
            proxy,
            exam,
            paper,
            folder,
            downloader,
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
        self.state.items[key] = {
            "kind": "errorbook",
            "fingerprint": fingerprint,
            "status": "ok",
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
            self.stats.errors.append(f"{exam_name} / {paper_name} 导出不完整：{detail}")
            self.log(f"  ⚠ 错题本导出不完整：{detail}")
            self.stats.errorbooks_failed += 1
        elif old_ok:
            self.stats.errorbooks_updated += 1
            self.log("  ✓ 错题本已更新")
        else:
            self.stats.errorbooks_new += 1
            self.log("  ✓ 错题本已新增")

    # ------------------------------------------------------------ 主流程
    def run(self) -> SyncStats:
        self.root.mkdir(parents=True, exist_ok=True)
        resolved, note = resolve_root(self.root)
        if note:
            self.log(note.splitlines()[0])
        self.root = Path(resolved)
        self.stats.root = str(self.root)
        self.state = _SyncState(self.root, log=self.log)
        self.state.load()

        self._status("获取学年列表…")
        years = _resolve_years(self.client, self.log)
        windows = [(year.begin_ms, year.end_ms) for year in years]
        if years:
            self.log(
                f"学年范围：{years[-1].code} ～ {years[0].code}（共 {len(years)} 个学年）"
            )
        report_total = 0
        report_done = 0

        try:
            exam_items: List[Dict[str, Any]] = []
            self._status("拉取考试报告列表…")
            self.log(f"拉取考试报告列表（{len(windows)} 个学年）…")
            try:
                exam_items = (
                    self.report_client.list_reports(
                        "exam", year_bounds=windows, progress=self._status
                    )
                    or []
                )
            except (AuthError, RiskStop):
                raise
            except Exception as exc:  # noqa: BLE001 - 一类列表失败不阻挡另一类
                message = f"考试报告列表获取失败：{exc}"
                self.stats.errors.append(message)
                self.log(f"⚠ {message}")
            self.log(f"考试报告：{len(exam_items)} 份")
            self._status("拉取作业报告列表…")
            self.log(f"拉取作业报告列表（{len(windows)} 个学年）…")
            homework_items: List[Dict[str, Any]] = []
            try:
                homework_items = (
                    self.report_client.homework_list(
                        year_bounds=windows, progress=self._status
                    )
                    or []
                )
            except (AuthError, RiskStop):
                raise
            except Exception as exc:  # noqa: BLE001
                message = f"作业报告列表获取失败：{exc}"
                self.stats.errors.append(message)
                self.log(f"⚠ {message}")
            self.log(f"作业报告：{len(homework_items)} 份")

            report_total = len(exam_items) + len(homework_items)
            self._progress(0, report_total)
            for source, items in (("exam", exam_items), ("homework", homework_items)):
                for item in items:
                    if self._stop_requested():
                        self.stats.stopped = True
                        break
                    label = (
                        (item.get("examName") or item.get("homeworkName") or "")
                        if isinstance(item, dict)
                        else ""
                    )
                    self._status(
                        f"同步学情报告 {report_done + 1}/{report_total}："
                        f"{label or '未命名'}"
                    )
                    try:
                        self._sync_report_item(item, source)
                    except (AuthError, RiskStop):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.stats.reports_failed += 1
                        message = f"学情报告同步失败：{label or exc}"
                        self.stats.errors.append(message)
                        self.log(f"✗ {message}（{exc}）")
                    finally:
                        report_done += 1
                        self._progress(report_done, report_total)
                if self.stats.stopped:
                    break

            if not self.stats.stopped:
                self._status("拉取考试列表（错题本）…")
                self.log("拉取考试列表（错题本）…")
                exams: List[Dict[str, Any]] = []
                try:
                    exams = self.client.exams(years=years) or []
                except (AuthError, RiskStop):
                    raise
                except Exception as exc:  # noqa: BLE001
                    message = f"考试列表获取失败（错题本）：{exc}"
                    self.stats.errors.append(message)
                    self.log(f"⚠ {message}")
                tasks: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
                exam_total = len(exams)
                for exam_index, exam in enumerate(exams, start=1):
                    if self._stop_requested():
                        self.stats.stopped = True
                        break
                    exam_id = str(exam.get("examId") or "").strip()
                    if not exam_id:
                        continue
                    exam_name = str(exam.get("examName") or exam_id)
                    self._status(
                        f"读取错题本试卷列表 {exam_index}/{exam_total}：{exam_name}"
                    )
                    try:
                        papers = self.client.papers(exam_id) or []
                    except (AuthError, RiskStop):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.stats.errorbooks_failed += 1
                        message = f"错题本试卷列表获取失败：{exam.get('examName') or exam_id}"
                        self.stats.errors.append(message)
                        self.log(f"✗ {message}（{exc}）")
                        continue
                    for paper in papers:
                        if isinstance(paper, dict):
                            tasks.append((exam, paper))
                error_total = len(tasks)
                total_all = report_total + error_total
                self._progress(report_done, total_all)
                self.log(f"错题本：{exam_total} 场考试，{error_total} 份试卷")
                error_done = 0
                for task_index, (exam, paper) in enumerate(tasks, start=1):
                    if self._stop_requested():
                        self.stats.stopped = True
                        break
                    exam_id = str(exam.get("examId") or "").strip()
                    exam_name = str(exam.get("examName") or exam_id)
                    paper_name = str(paper.get("paperName") or paper.get("paperId") or "")
                    self._status(
                        f"同步错题本 {task_index}/{error_total}：{exam_name} / {paper_name}"
                    )
                    try:
                        self._sync_errorbook_paper(exam, paper)
                    except (AuthError, RiskStop):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self.stats.errorbooks_failed += 1
                        label = str(paper.get("paperName") or paper.get("paperId") or "")
                        message = (
                            f"错题本同步失败：{exam.get('examName') or exam_id} / {label}"
                        )
                        self.stats.errors.append(message)
                        self.log(f"✗ {message}（{exc}）")
                    finally:
                        error_done += 1
                        self._progress(report_done + error_done, total_all)
        finally:
            self._save_state()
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
) -> SyncStats:
    """同步当前用户的学情报告与错题本到 ``root``。

    ``client`` 需要提供 ``academic_years / exams / papers / error_book``
    （通常为 :class:`ZhixueClient`）；``report_client`` 需要提供
    ``list_reports / homework_list`` 及作业 / 考试报告详情所需方法
    （通常为 :class:`ReportClient`）。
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
    )
    return runner.run()
