"""导出：把考试 / 试卷 / 错题本 / 原卷保存成 JSON + Markdown，并下载全部图片。

目录结构（``<根目录>/`` 下每次导出建一个文件夹）::

    <考试名>_<examId 前 8 位>/
        exam.md                    考试总览（科目成绩表 + 指向各试卷的链接）
        exam.json                  原始接口数据 + 导出清单
        <序号>_<科目>_<试卷名>/
            paper.md               试卷详情 + 错题本全文
            paper.json             原始接口数据 + 图片清单
            images/                题干/答案/解析/我的答案 图片
            原卷/原卷_1.jpg …       答题卡扫描件

所有图片都下载到本地，Markdown 里用相对路径引用，JSON 里单独给一份
``assets`` 清单（原始 URL ↔ 本地文件）。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from . import http

# 下载失败（如 OSS 归档对象 403）时把会过期的签名图片链接换成提示文本
_REMOTE_IMG_MD = re.compile(
    r"!\[[^\]]*\]\(\s*<?(https?://[^)\s>]+)>?[^)]*\)"
)

from . import formats as fmt
from .paths import resolve_root
from .throttle import RiskStop, Throttle, TransientError

from .api import NoTopicData, ZhixueClient, ZhixueError
from .htmlmd import html_to_markdown, IMG_MD

TZ = timezone(timedelta(hours=8))
ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')

# 与学情报告共用同一张学科编码表（接口实际编码：05=物理、06=化学、09=美术、
# 12=历史、13=生物学、14=地理、27=政治、90/91/92=选修），见 zx/report_types.py。
from .report_types import SUBJECT_NAMES  # noqa: E402,F401

EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)


def safe_name(name: str, limit: int = 80) -> str:
    cleaned = ILLEGAL.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "未命名"
    return cleaned[:limit]


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def parse_time_ms(value: Any) -> int:
    """把毫秒/秒时间戳或日期字符串统一转成毫秒；解析不了返回 0。"""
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
        return parse_time_ms(int(text))
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return int(dt.timestamp() * 1000)
    except ValueError:
        pass
    match = re.match(
        r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
        r"(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?",
        text,
    )
    if not match:
        return 0
    try:
        dt = datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4) or 0),
            int(match.group(5) or 0),
            int(match.group(6) or 0),
            tzinfo=TZ,
        )
    except ValueError:
        return 0
    return int(dt.timestamp() * 1000)


def ms_to_text(value: Any) -> str:
    millis = parse_time_ms(value)
    if millis <= 0:
        return ""
    return datetime.fromtimestamp(millis / 1000, TZ).strftime("%Y-%m-%d %H:%M")


def subject_of(paper: Dict[str, Any]) -> str:
    return (
        str(paper.get("subjectName") or "").strip()
        or SUBJECT_NAMES.get(str(paper.get("subjectCode") or "").strip(), "")
        or "未知科目"
    )


def percent(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return ""


def num(value: Any) -> str:
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if number == int(number) else f"{number:g}"


# ---------------------------------------------------------------- 图片下载
@dataclass
class ExportOptions:
    formats: Tuple[str, ...] = ("json", "md")
    images: bool = True
    sheets: bool = True
    errorbooks: bool = True
    threads: int = 6
    timeout: float = 60.0
    #: 按 学科/年级/年份/地区 建目录树（缺哪级少哪级）
    tree: bool = True
    grade: str = ""
    region: str = ""
    #: 目标目录已存在时："overwrite" 覆盖（默认）/ "skip" 跳过
    duplicate: str = "overwrite"
    #: 学情报告补丁库；为 None 时由导出函数决定是否使用默认库。
    patch_store: Any = None
    patches_dir: Optional[Path] = None
    #: 显式关闭补丁融合（用于导出平台原始数据做对照）。
    apply_patches: bool = True


@dataclass
class ExportResult:
    root: Path
    exam_json: Optional[Path] = None
    exam_md: Optional[Path] = None
    papers: int = 0
    errorbooks: int = 0
    topics: int = 0
    skipped: bool = False
    images: int = 0
    failed_images: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        bits = [f"试卷 {self.papers} 份", f"错题本 {self.errorbooks} 份", f"题目 {self.topics} 道"]
        if self.images:
            bits.append(f"图片 {self.images} 张")
        if self.failed_images:
            bits.append(f"图片失败 {len(self.failed_images)} 张")
        return "，".join(bits)


class ImageDownloader:
    """线程池下载图片，按 URL 去重，按内容哈希命名。"""

    INDEX_FILE = ".image_index.json"
    INDEX_VERSION = 1

    def __init__(
        self,
        log: Callable[[str], None] = lambda *_: None,
        threads: int = 6,
        throttle: Optional[Throttle] = None,
    ):
        self.log = log
        self.threads = max(1, int(threads))
        # 图片走 CDN，节奏可以快一点，但同样有并发上限与硬熔断
        self.throttle = throttle or Throttle(
            min_delay=0.05,
            max_delay=0.2,
            concurrency=min(self.threads, 4),
            retries=2,
        )
        self.session = http.new_session()
        self.session.trust_env = False
        self.session.verify = False
        self._cache: Dict[str, Optional[Path]] = {}
        self.failed: List[str] = []
        self.count = 0
        self._cleaned: set = set()
        self._clean_ok: Dict[Path, bool] = {}
        self._clean_warned = False
        self._failure_by_url: Dict[str, str] = {}
        self._file_lock = threading.RLock()

    def _note_failed(self, url: str, reason: str) -> None:
        self._failure_by_url[url] = reason
        self.failed.append(f"{url} ({reason})")

    def _clean_file(self, path: Path) -> bool:
        """对下载/复用到的图片做去水印+裁剪；Pillow 不可用时只提示一次。"""
        with self._file_lock:
            if path in self._cleaned:
                return self._clean_ok.get(path, True)
            self._cleaned.add(path)
            if path.suffix.lower() not in (".png", ".gif", ".webp", ".bmp"):
                self._clean_ok[path] = True
                return True
            from .images import clean_transparent, pillow_available

            ok, err = pillow_available()
            if not ok:
                if not self._clean_warned:
                    self._clean_warned = True
                    self.log(
                        f"  [!] 图片去水印/裁剪不可用（Pillow 加载失败：{err}），"
                        "图片将保持原样；请检查启动用的 Python 版本与 vendor/Pillow 是否匹配"
                    )
                self._clean_ok[path] = False
                return False
            info = clean_transparent(path)
            self._clean_ok[path] = True
            if info:
                (bw, bh), (aw, ah) = info["before"], info["after"]
                extra = f"，去水印 {info['removed']} px" if info["removed"] else ""
                self.log(f"  裁图：{path.name} {bw}x{bh} → {aw}x{ah}{extra}")
            return True

    @classmethod
    def _load_index(cls, target_dir: Path) -> Dict[str, Dict[str, Any]]:
        path = target_dir / cls.INDEX_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != cls.INDEX_VERSION:
            return {}
        raw = data.get("urls")
        out: Dict[str, Dict[str, Any]] = {}
        if not isinstance(raw, dict):
            return out
        for url, entry in raw.items():
            if isinstance(entry, str):
                name, cleaned = entry, False
            elif isinstance(entry, dict):
                name = str(entry.get("file") or "")
                cleaned = bool(entry.get("cleaned"))
            else:
                continue
            if url and name and Path(name).name == name:
                out[str(url)] = {"file": name, "cleaned": cleaned}
        return out

    @classmethod
    def _save_index(cls, target_dir: Path, index: Dict[str, Dict[str, Any]]) -> None:
        if not index:
            return
        path = target_dir / cls.INDEX_FILE
        payload = json.dumps(
            {"version": cls.INDEX_VERSION, "urls": index},
            ensure_ascii=False,
            sort_keys=True,
        )
        try:
            if path.is_file() and path.read_text(encoding="utf-8") == payload:
                return
        except OSError:
            pass
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass

    def _materialize(
        self,
        url: str,
        cached: Path,
        target_dir: Path,
        index: Dict[str, Dict[str, Any]],
    ) -> Optional[Path]:
        """把共享缓存里的图片落到当前目录（同目录直接复用，跨目录复制）。"""
        with self._file_lock:
            if not cached.is_file():
                return None
            cleaned = self._clean_ok.get(cached, False)
            if cached.parent == target_dir:
                if not cleaned:
                    cleaned = self._clean_file(cached)
                index[url] = {"file": cached.name, "cleaned": bool(cleaned)}
                return cached
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / cached.name
            if not dest.exists():
                try:
                    shutil.copy2(cached, dest)
                except OSError:
                    return None
            if not cleaned:
                cleaned = self._clean_file(dest)
            else:
                self._cleaned.add(dest)
                self._clean_ok[dest] = True
            index[url] = {"file": dest.name, "cleaned": bool(cleaned)}
            return dest

    def _fetch(self, url: str, target_dir: Path, index: int) -> Optional[Path]:
        def once() -> requests.Response:
            resp = self.session.get(
                url,
                timeout=(10, 40),
                headers={"User-Agent": UA, "Referer": "https://www.zhixue.com/"},
                stream=True,
            )
            if resp.status_code == 429:
                raise RiskStop("图片下载被限流（HTTP 429），已停止", kind="rate", code=429)
            if resp.status_code >= 500:
                raise TransientError(f"HTTP {resp.status_code}")
            return resp

        try:
            response = self.throttle.call(once)
        except RiskStop as exc:
            self._note_failed(url, str(exc))
            return None
        except (TransientError, requests.RequestException) as exc:
            self._note_failed(url, f"{exc.__class__.__name__}: {exc}")
            return None
        if response.status_code != 200:
            self._note_failed(url, f"HTTP {response.status_code}")
            return None
        body = response.content
        if not body:
            self._note_failed(url, "空内容")
            return None
        content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = EXT_BY_TYPE.get(content_type)
        if not ext:
            suffix = Path(urlparse(url).path).suffix.lower()
            ext = suffix if suffix in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp") else ".jpg"
        digest = hashlib.sha1(body).hexdigest()[:10]
        with self._file_lock:
            target_dir.mkdir(parents=True, exist_ok=True)
            # 同一张图被多个字段引用时只存一份
            reuse = next(target_dir.glob(f"img_*_{digest}{ext}"), None)
            if reuse is not None:
                # 复用的旧文件也必须补做去水印/裁剪（旧版本可能没清理过）
                self._clean_file(reuse)
                return reuse
            path = target_dir / f"img_{index:03d}_{digest}{ext}"
            path.write_bytes(body)
            # 题图/图标常见「大画布 + 水印底纹 + 小内容」：先去掉半透明水印，再裁透明边
            self._clean_file(path)
            return path

    def download(self, urls: Iterable[str], target_dir: Path) -> Dict[str, Path]:
        """下载一组 URL，返回 {url: 本地路径}（失败的 URL 不在结果里）。"""
        target_dir = Path(target_dir)
        results: Dict[str, Path] = {}
        todo: List[str] = []
        seen = set()
        index = self._load_index(target_dir)
        index_dirty = False
        reused = 0
        for url in urls:
            if not url or url in seen:
                continue
            seen.add(url)
            if url in self._cache:
                cached = self._cache[url]
                if cached:
                    local = self._materialize(url, cached, target_dir, index)
                    if local is not None:
                        results[url] = local
                        reused += 1
                        index_dirty = True
                        continue
                    self._cache.pop(url, None)
                else:
                    reason = self._failure_by_url.get(url)
                    if reason:
                        self._note_failed(url, reason)
                    continue
            entry = index.get(url)
            if entry:
                cached_path = target_dir / entry["file"]
                if cached_path.is_file():
                    cleaned = bool(entry.get("cleaned"))
                    if not cleaned:
                        cleaned = self._clean_file(cached_path)
                        entry["cleaned"] = bool(cleaned)
                        index_dirty = True
                    else:
                        self._cleaned.add(cached_path)
                        self._clean_ok[cached_path] = True
                    self._cache[url] = cached_path
                    results[url] = cached_path
                    reused += 1
                    continue
                index.pop(url, None)
                index_dirty = True
            else:
                todo.append(url)
                continue
            todo.append(url)
        if not todo:
            if index_dirty:
                self._save_index(target_dir, index)
            return results
        total = len(todo)
        step = max(5, total // 10)
        self.log(f"  图片下载：待下载 {total} 张…")
        finished = 0
        with ThreadPoolExecutor(max_workers=self.threads) as pool:
            futures = {
                pool.submit(self._fetch, url, target_dir, index): url
                for index, url in enumerate(todo, start=self.count + 1)
            }
            for future in as_completed(futures):
                if self.throttle.is_stopped:
                    break
                finished += 1
                url = futures[future]
                try:
                    path = future.result()
                except Exception as exc:  # noqa: BLE001
                    path = None
                    self._note_failed(url, str(exc))
                self._cache[url] = path
                if path:
                    results[url] = path
                    self.count += 1
                if finished == total or finished % step == 0:
                    self.log(f"  图片下载：{finished}/{total}")
        if finished < total:
            self.log(f"  图片下载已停止：{finished}/{total}")
        for url, path in results.items():
            try:
                local = path.relative_to(target_dir).as_posix()
            except ValueError:
                continue
            if "/" in local:
                continue
            entry = {"file": path.name, "cleaned": bool(self._clean_ok.get(path, False))}
            if index.get(url) != entry:
                index[url] = entry
                index_dirty = True
        if index_dirty:
            self._save_index(target_dir, index)
        if reused:
            self.log(f"  图片复用：{reused} 张（跳过下载/清理）")
        return results


def collect_image_urls(*texts: str) -> List[str]:
    urls: List[str] = []
    for text in texts:
        if not text:
            continue
        urls.extend(match.group(2) for match in IMG_MD.finditer(text))
    return urls


def _as_url_list(value: Any) -> List[str]:
    """字段可能是 list / JSON 字符串 / 嵌套 list，统一成 URL 列表。"""
    if not value:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                return _as_url_list(json.loads(text))
            except json.JSONDecodeError:
                return [text] if text.startswith("http") else []
        return [text] if text.startswith("http") else []
    if isinstance(value, (list, tuple)):
        urls: List[str] = []
        for item in value:
            urls.extend(_as_url_list(item))
        return urls
    return []


# ---------------------------------------------------------------- 单个题目
def render_topic(topic: Dict[str, Any], index: int) -> Tuple[str, List[str]]:
    """渲染一道错题，返回 (Markdown, 图片 URL 列表)。"""
    number = topic.get("topicNumber") or topic.get("disTitleNumber") or index
    score = topic.get("score")
    standard = topic.get("standardScore")
    title = f"第 {number} 题"
    if standard not in (None, "", 0):
        title += f"（{num(score)} / {num(standard)} 分）"
    lines: List[str] = [f"### {title}", ""]

    knowledge = []
    for group in topic.get("relatedKnowledgeGroups") or []:
        for item in group.get("relatedKnowledges") or []:
            name = item.get("name") if isinstance(item, dict) else str(item)
            if name:
                knowledge.append(str(name))
    meta = []
    if knowledge:
        meta.append("知识点：" + "、".join(knowledge))
    if topic.get("difficultyValue") not in (None, ""):
        meta.append(f"难度：{num(topic.get('difficultyValue'))}")
    if topic.get("classScoreRate") not in (None, ""):
        meta.append(f"班级得分率：{percent(topic.get('classScoreRate'))}")
    if topic.get("userScoreRate") not in (None, ""):
        meta.append(f"我的得分率：{percent(topic.get('userScoreRate'))}")
    if meta:
        lines.extend(f"- {item}" for item in meta)
        lines.append("")

    images: List[str] = []

    def add_block(heading: str, html: str) -> None:
        markdown = html_to_markdown(html)
        if not markdown:
            return
        lines.extend([f"**{heading}**", "", markdown, ""])
        images.extend(collect_image_urls(markdown))

    add_block("题干", topic.get("contentHtml") or "")
    if not (topic.get("contentHtml") or ""):
        content = (topic.get("content") or "").strip()
        if content:
            lines.extend(["**题干**", "", content, ""])

    topic_img = topic.get("topicImgUrl")
    if topic_img:
        lines.extend(["**题目图片**", "", f"![题目图片]({topic_img})", ""])
        images.append(topic_img)

    answer_urls = _as_url_list(topic.get("imageAnswer")) or _as_url_list(
        topic.get("relativeImageAnswers")
    )
    answer_urls = [u for u in answer_urls if u.startswith("http")]
    if answer_urls:
        lines.extend(["**我的答案（原图）**", ""])
        for i, url in enumerate(answer_urls, 1):
            lines.append(f"![我的答案{i}]({url})")
            images.append(url)
        lines.append("")

    answer_html = topic.get("answerHtml") or ""
    add_block("正确答案", answer_html)
    user_answer = (topic.get("userAnswer") or "").strip()
    if user_answer:
        rendered_user = html_to_markdown(user_answer)
        if rendered_user:
            lines.extend(["**我的答案**", "", rendered_user, ""])
            images.extend(collect_image_urls(rendered_user))
    standard_answer = (topic.get("standardAnswer") or "").strip()
    if standard_answer and not html_to_markdown(answer_html):
        if standard_answer.startswith("http"):
            lines.extend(["![正确答案]({})".format(standard_answer), ""])
            images.append(standard_answer)
        else:
            lines.extend(["**参考答案**", "", standard_answer, ""])

    add_block("解析", topic.get("analysisHtml") or "")
    analysis_img = topic.get("topicAnalysisImgUrl")
    if analysis_img:
        lines.extend(["**解析图片**", "", f"![解析图片]({analysis_img})", ""])
        images.append(analysis_img)

    return "\n".join(lines).rstrip() + "\n", images


# ---------------------------------------------------------------- 单个试卷
def export_paper(
    client: ZhixueClient,
    exam: Dict[str, Any],
    paper: Dict[str, Any],
    paper_dir: Path,
    downloader: ImageDownloader,
    options: ExportOptions,
    log: Callable[[str], None],
) -> Tuple[Dict[str, Any], int, int, str]:
    """导出一份试卷，返回 (纸面数据, 错题数, 图片数, Markdown 正文)。"""
    exam_id = str(exam.get("examId") or "")
    paper_id = str(paper.get("paperId") or "")
    subject = subject_of(paper)
    paper_name = str(paper.get("paperName") or paper.get("title") or subject)
    paper_dir.mkdir(parents=True, exist_ok=True)
    doc_stem = "paper"

    payload: Dict[str, Any] = {
        "schema": "zhixue.paper/v1",
        "exportedAt": now_iso(),
        "subject": subject,
        "paper": paper,
        "exam": {
            "examId": exam_id,
            "examName": exam.get("examName"),
            "examCreateDateTime": exam.get("examCreateDateTime"),
        },
    }
    md_parts: List[str] = [f"# {paper_name}", ""]
    md_parts.append("| 项目 | 内容 |")
    md_parts.append("| --- | --- |")
    md_parts.append(f"| 科目 | {subject} |")
    md_parts.append(f"| 得分 | {num(paper.get('userScore'))} / {num(paper.get('standardScore'))} |")
    if paper.get("clazzRank") not in (None, ""):
        md_parts.append(f"| 班级排名 | {num(paper.get('clazzRank'))} |")
    if paper.get("gradeRank") not in (None, ""):
        md_parts.append(f"| 年级排名 | {num(paper.get('gradeRank'))} |")
    md_parts.append(f"| 考试 | {exam.get('examName')} |")
    md_parts.append(f"| 导出时间 | {now_iso()} |")
    md_parts.append("")

    image_total = 0
    assets: List[Dict[str, Any]] = []
    collected_urls: List[str] = []
    assets_dir = paper_dir / (doc_stem + ".assets") if options.images else paper_dir
    pdf_images: List[Path] = []

    # ---- 原卷 ----
    if options.sheets:
        try:
            sheet = client.checksheet(exam_id, paper_id)
        except ZhixueError as exc:
            sheet = {}
            log(f"  原卷不可用：{exc.message}")
            payload["checksheetError"] = {"code": exc.code, "message": exc.message}
        if sheet:
            payload["checksheet"] = sheet
            urls = _as_url_list(sheet.get("sheetImagesList"))
            land_open = False
            if urls and options.images:
                collected_urls.extend(urls)
                sheet_dir = assets_dir
                mapping = downloader.download(urls, sheet_dir)
                if mapping:
                    md_parts.extend(["## 原卷（答题卡扫描）", ""])
                    for i, url in enumerate(urls, 1):
                        local = mapping.get(url)
                        if not local:
                            continue
                        try:
                            rel = local.relative_to(paper_dir).as_posix()
                        except ValueError:
                            rel = local.name
                        # 每页扫描图单独一页，且整页按横向 A4 铺满：
                        # 用哨兵把这段切成「横向」段，渲染时换成 A4 横版 + 零边距
                        if not land_open:
                            md_parts.extend(["<!--ZX:LAND-->", ""])
                            land_open = True
                        elif i > 1:
                            md_parts.extend(['<div class="page-break"></div>', ""])
                        md_parts.extend([f"![原卷第{i}页]({rel})", ""])
                        assets.append(
                            {
                                "kind": "sheet",
                                "page": i,
                                "url": url,
                                "local": rel,
                                "ref": fmt.asset_ref(rel, "json"),
                            }
                        )
                        pdf_images.append(local)
                        image_total += 1
                if land_open:
                    md_parts.extend(["", "<!--ZX:PORT-->", ""])
            elif urls:
                payload["checksheet"]["sheetImagesRemote"] = urls

    # ---- 错题本 ----
    topics: List[Dict[str, Any]] = []
    if options.errorbooks:
        try:
            topics = client.error_book(exam_id, paper_id)
            payload["errorBook"] = {"available": bool(topics), "topics": topics}
        except NoTopicData as exc:
            payload["errorBook"] = {"available": False, "reason": exc.message, "code": exc.code}
            log(f"  错题本无数据：{exc.message}")
        except ZhixueError as exc:
            payload["errorBook"] = {"available": False, "reason": exc.message, "code": exc.code}
            log(f"  错题本失败：{exc.message}")

    if topics:
        section: List[str] = ["## 错题本", "", f"共 {len(topics)} 道错题。", ""]
        topic_dir = assets_dir
        collected: List[str] = []
        rendered: List[Tuple[str, List[str]]] = []
        for index, topic in enumerate(topics, 1):
            text, urls = render_topic(topic, index)
            rendered.append((text, urls))
            collected.extend(urls)
        collected_urls.extend(collected)
        mapping = downloader.download(collected, topic_dir) if (options.images and collected) else {}
        for text, urls in rendered:
            for url in urls:
                if url in mapping:
                    mapping_url = mapping[url]
                    try:
                        rel = mapping_url.relative_to(paper_dir).as_posix()
                    except ValueError:
                        rel = mapping_url.name
                    text = text.replace(f"]({url})", f"]({rel})")
                    assets.append(
                        {
                            "kind": "topic",
                            "url": url,
                            "local": rel,
                            "ref": fmt.asset_ref(rel, "json"),
                        }
                    )
                    if mapping_url not in pdf_images:
                        pdf_images.append(mapping_url)
                    image_total += 1
            # 没下下来的图（例如 OSS 归档对象 403 InvalidObjectState）别把会过期的
            # 签名链接留在 md 里，换成一行提示，保证离线可读
            text = _REMOTE_IMG_MD.sub(
                lambda m: f"> ⚠ 图片未能下载：{m.group(1).split('/')[2]}", text
            )
            section.append(text)
        md_parts.extend(['<div class="page-break"></div>', ""])
        md_parts.extend(section)
    else:
        md_parts.extend(
            [
                '<div class="page-break"></div>',
                "",
                "## 错题本",
                "",
                "> 该试卷没有可查看的错题数据（平台未做试题采集）。",
                "",
            ]
        )

    payload["assets"] = assets
    payload["doc"] = {"stem": doc_stem, "assetsDir": assets_dir.name}
    # JSON 与 Markdown 做同样的后处理：本地图片路径、失败列表、markdown 正文
    md_text = "\n".join(md_parts)
    all_urls = list(dict.fromkeys(collected_urls))
    local_map = {url: asset["local"] for asset in assets for url in [asset["url"]]}
    failed = fmt.parse_download_failures(downloader.failed)
    all_url_set = set(all_urls)
    failed = {url: reason for url, reason in failed.items() if url in all_url_set}
    for url in all_urls:
        if options.images and url not in local_map and url not in failed:
            failed[url] = "图片下载失败"
    if failed:
        md_text = fmt.replace_failed_images(md_text, failed)
        payload["imageFailures"] = [
            {"url": url, "reason": reason} for url, reason in failed.items()
        ]
    payload = fmt.localize_urls(payload, local_map) if local_map else payload
    if isinstance(payload, dict):
        # JSON 里保存与 paper.md 一致的正文（去掉仅供 PDF 分页的内部标记）
        payload["markdown"] = fmt.strip_internal(md_text)
    cover_rows = [
        ("学科", subject),
        ("得分", f"{num(paper.get('userScore'))} / {num(paper.get('standardScore'))}"),
        ("考试", str(exam.get("examName") or "")),
        ("错题数", str(len(topics))),
        ("导出时间", now_iso()),
    ]
    fmt.write_outputs(
        paper_dir,
        stem=doc_stem,
        formats=options.formats,
        title=f"{subject} {paper_name}",
        rows=cover_rows,
        md_text=md_text,
        payload=payload,
        images=pdf_images,
        log=log,
    )

    meta = {
        "paperId": paper_id,
        "paperName": paper_name,
        "subject": subject,
        "dir": paper_dir.name,
        "score": paper.get("userScore"),
        "standardScore": paper.get("standardScore"),
        "clazzRank": paper.get("clazzRank"),
        "gradeRank": paper.get("gradeRank"),
        "topics": len(topics),
        "images": image_total,
    }
    return meta, len(topics), image_total, md_text


# ---------------------------------------------------------------- 整场考试
def _skip_existing(target: Path, options: "ExportOptions", log: Callable[[str], None]) -> bool:
    """duplicate=skip 且目标目录已有内容时返回 True（调用方直接返回）。"""
    if (options.duplicate or "overwrite") != "skip":
        return False
    try:
        if target.is_dir() and any(target.iterdir()):
            log(f"  跳过（已存在）：{target}")
            return True
    except OSError:
        return False
    return False


def export_exam(
    client: ZhixueClient,
    exam: Dict[str, Any],
    root: Path,
    options: ExportOptions,
    log: Callable[[str], None] = lambda *_: None,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> ExportResult:
    exam_id = str(exam.get("examId") or "")
    exam_name = str(exam.get("examName") or exam_id)
    root, note = resolve_root(Path(root))
    if note:
        log(note.splitlines()[0])
    folder = safe_name(f"{exam_name}_{exam_id[:8]}", 100)
    if options.tree:
        base = fmt.tree_dir(
            root,
            grade=options.grade or fmt.guess_grade(exam_name) or "未分级",
            year=fmt.year_of(exam.get("examCreateDateTime")),
            region=options.region,
        )
    else:
        base = root
    exam_dir = base / folder
    if _skip_existing(exam_dir, options, log):
        return ExportResult(root=exam_dir, skipped=True)
    exam_dir.mkdir(parents=True, exist_ok=True)
    downloader = ImageDownloader(
        log=log, threads=options.threads, throttle=getattr(client, "throttle", None)
    )
    result = ExportResult(root=exam_dir)

    log(f"考试：{exam_name}")
    try:
        report = client.report_main(exam_id)
    except ZhixueError as exc:
        report = {}
        result.notes.append(f"学情报告获取失败：{exc.message}")
        log(f"  学情报告失败：{exc.message}")
    papers = list(report.get("paperList") or [])

    payload: Dict[str, Any] = {
        "schema": "zhixue.exam/v1",
        "exportedAt": now_iso(),
        "exam": exam,
        "report": report,
        "papers": [],
    }

    md: List[str] = [f"# {exam_name}", ""]
    total_user = sum(float(p.get("userScore") or 0) for p in papers)
    total_std = sum(float(p.get("standardScore") or 0) for p in papers)
    exam_score = exam.get("score")
    exam_std = exam.get("standardTotalScore")
    total_text = (
        f"{num(exam_score)} / {num(exam_std)}"
        if exam_score not in (None, "", 0) or exam_std not in (None, "", 0)
        else f"{num(total_user)} / {num(total_std)}（各科合计）"
    )
    md.extend(
        [
            "| 项目 | 内容 |",
            "| --- | --- |",
            f"| 考试时间 | {ms_to_text(exam.get('examCreateDateTime'))} |",
            f"| 考试类型 | {exam.get('examType') or ''} |",
            f"| 总分 | {total_text} |",
            f"| 考试 ID | {exam_id} |",
            f"| 导出时间 | {now_iso()} |",
            "",
        ]
    )

    if papers:
        md.extend(["## 科目成绩", "", "| 科目 | 试卷 | 得分 | 满分 | 班级排名 | 年级排名 |", "| --- | --- | --- | --- | --- | --- |"])
        for paper in papers:
            md.append(
                "| {} | {} | {} | {} | {} | {} |".format(
                    subject_of(paper),
                    paper.get("paperName") or "",
                    num(paper.get("userScore")),
                    num(paper.get("standardScore")),
                    num(paper.get("clazzRank")) or "-",
                    num(paper.get("gradeRank")) or "-",
                )
            )
        md.append("")

    book: List[str] = list(md)  # 合订本开头：考试封面 + 成绩表
    md.extend(["## 试卷明细", ""])
    ordered = sorted(papers, key=lambda p: str(p.get("subjectCode") or "99"))
    for index, paper in enumerate(ordered, 1):
        subject = subject_of(paper)
        paper_name = str(paper.get("paperName") or paper.get("title") or subject)
        paper_dir = exam_dir / safe_name(subject, 20) / safe_name(f"{index:02d}_{paper_name}", 90)
        message = f"  [{index}/{len(ordered)}] {subject} {paper_name}"
        log(message)
        if progress:
            progress(index - 1, len(ordered), subject)
        try:
            meta, topic_count, image_count, paper_md = export_paper(
                client, exam, paper, paper_dir, downloader, options, log
            )
        except ZhixueError as exc:
            result.notes.append(f"{subject} 导出失败：{exc.message}")
            log(f"    失败：{exc.message}")
            continue
        payload["papers"].append(meta)
        result.papers += 1
        result.topics += topic_count
        result.images += image_count
        if topic_count:
            result.errorbooks += 1
        try:
            rel_dir = paper_dir.relative_to(exam_dir).as_posix()
        except ValueError:
            rel_dir = paper_dir.name
        try:
            rel_prefix = paper_dir.relative_to(exam_dir).as_posix()
        except ValueError:
            rel_prefix = ""
        if rel_prefix and paper_md:
            # 合订本里的图片改成相对考试目录的路径，pandoc 才能内嵌
            book.append('<div class="page-break"></div>')
            book.append(paper_md.replace("](paper.assets/", f"]({rel_prefix}/paper.assets/"))
            book.append("")
        md.append(
            "- [{}](<./{}/{}.md>) — 得分 {} / {}，错题 {} 道".format(
                f"{subject}｜{paper_name}",
                rel_dir,
                "paper",
                num(paper.get("userScore")),
                num(paper.get("standardScore")),
                topic_count,
            )
        )
        if progress:
            progress(index, len(ordered), subject)

    md.append("")
    if not papers:
        md.extend(["> 该场考试没有可下载的试卷。", ""])

    payload["assets"] = []
    payload["notes"] = result.notes
    payload["failedImages"] = downloader.failed
    result.failed_images = downloader.failed

    written = fmt.write_outputs(
        exam_dir,
        stem="exam",
        formats=options.formats,
        title=exam_name,
        md_text="\n".join(md),
        pdf_md_text="\n".join(book) if book else None,
        payload=payload,
        images=(),
        log=log,
    )
    result.exam_md = written.get("md")
    result.exam_json = written.get("json")
    log(f"完成：{result.summary} → {exam_dir}")
    return result


def export_single_paper(
    client: ZhixueClient,
    exam: Dict[str, Any],
    paper: Dict[str, Any],
    root: Path,
    options: ExportOptions,
    log: Callable[[str], None] = lambda *_: None,
) -> ExportResult:
    """单独导出一份试卷（图形界面的「试卷库 / 错题本」用）。"""
    root, note = resolve_root(Path(root))
    if note:
        log(note.splitlines()[0])
    exam_id = str(exam.get("examId") or "")
    exam_name = str(exam.get("examName") or exam_id)
    subject = subject_of(paper)
    paper_name = str(paper.get("paperName") or paper.get("title") or subject)
    if options.tree:
        base = fmt.tree_dir(
            root,
            subject=subject,
            grade=options.grade or fmt.guess_grade(exam_name, paper_name) or "未分级",
            year=fmt.year_of(
                paper.get("dateMs") or exam.get("examCreateDateTime") or paper.get("date")
            ),
            region=options.region,
        )
    else:
        base = root / safe_name(f"{exam_name}_{exam_id[:8]}", 100)
    paper_dir = base / safe_name(f"{paper_name}", 100)
    if _skip_existing(paper_dir, options, log):
        return ExportResult(root=paper_dir, skipped=True)
    downloader = ImageDownloader(
        log=log, threads=options.threads, throttle=getattr(client, "throttle", None)
    )
    meta, topics, images, _md = export_paper(
        client, exam, paper, paper_dir, downloader, options, log
    )
    result = ExportResult(root=paper_dir, papers=1, topics=topics, images=images)
    if topics:
        result.errorbooks = 1
    result.failed_images = downloader.failed
    log(f"完成：{subject} {paper_name} → {paper_dir}")
    return result


def export_many(    client: ZhixueClient,
    exams: List[Dict[str, Any]],
    root: Path,
    options: ExportOptions,
    log: Callable[[str], None] = lambda *_: None,
    progress: Optional[Callable[[int, int, str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> List[ExportResult]:
    """批量导出多场考试（每场一个文件夹）。"""
    results: List[ExportResult] = []
    total = len(exams)
    for index, exam in enumerate(exams, 1):
        if should_stop and should_stop():
            log("已取消。")
            break
        log(f"\n=== [{index}/{total}] {exam.get('examName')} ===")
        if progress:
            progress(index - 1, total, str(exam.get("examName") or ""))
        try:
            results.append(export_exam(client, exam, root, options, log, progress=None))
        except ZhixueError as exc:
            log(f"  跳过：{exc.message}")
        if progress:
            progress(index, total, str(exam.get("examName") or ""))
    return results
