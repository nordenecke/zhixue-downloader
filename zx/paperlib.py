"""试卷库（全国题库）下载与清单输出 —— CLI 与 GUI 共用。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .throttle import RiskStop
from .secretpaper import Paper, SecretPaperClient, SecretPaperError, safe_filename

ProgressFn = Callable[[int, int, str], None]


def folder_for(root: Path, paper: Paper, grade_label: str, subject_label: str) -> Path:
    return (
        root
        / safe_filename(paper.province_name or "未知省份")
        / safe_filename(grade_label or "未知年级")
        / safe_filename(subject_label or paper.subject_name or "未知学科")
    )


def _unique_base(folder: Path, title: str, paper_id: str) -> str:
    """同名试卷（不同 paperId）不互相覆盖：第二次起加短 id 后缀。"""
    base = safe_filename(title)
    if (folder / (base + ".pdf")).exists():
        base = f"{base}_{paper_id[:8]}"
    return base


def download_one(
    client: SecretPaperClient,
    paper: Paper,
    root: Path,
    *,
    grade_label: str = "",
    with_images: bool = True,
) -> Dict[str, Any]:
    """下载单份试卷的 PDF + 封面，返回清单条目。失败抛 SecretPaperError/OSError。"""
    folder = folder_for(root, paper, grade_label, paper.subject_name or "")
    folder.mkdir(parents=True, exist_ok=True)
    base = _unique_base(folder, paper.title, paper.id)

    detail = client.detail(paper.id, paper.code)
    pdf_url = str(detail.get("paperDownloadUrl") or detail.get("topicUrl") or "")
    pdf_path = folder / (base + ".pdf")
    size = client.download(pdf_url, pdf_path) if pdf_url else 0

    thumb = ""
    thumb_url = str(detail.get("thumbnail") or paper.thumbnail or "")
    if with_images and thumb_url:
        ext = os.path.splitext(thumb_url.split("?")[0])[1] or ".png"
        tp = folder / (base + "_封面" + ext)
        try:
            client.download(thumb_url, tp)
            thumb = tp.name
        except RiskStop:  # noqa: BLE001
            raise
        except Exception:  # noqa: BLE001 - 封面失败不影响试卷
            thumb = ""

    main = detail.get("mainInfo") or {}
    paper_grade = detail.get("paperGrade") or {}
    return {
        "标题": paper.title,
        "科目": paper.subject_name,
        "年级": paper_grade.get("value") or grade_label,
        "省份": paper.province_name,
        "类型": paper.exam_type_txt,
        "题数": main.get("topicCount") or paper.topic_count,
        "知识点数": main.get("knowCount") or paper.knowledge_count,
        "总分": main.get("totalScore"),
        "paperId": paper.id,
        "code": paper.code,
        "pdf": str(pdf_path.relative_to(root)).replace("\\", "/") if pdf_url else "",
        "pdf_bytes": size,
        "封面": thumb,
        "详情页": detail.get("paperInfoUrl") or "",
        "缩略图": paper.thumbnail,
        "_folder": folder,
        "_base": base,
    }


def download_many(
    client: SecretPaperClient,
    papers: Sequence[Paper],
    root: Path,
    *,
    grade_label: str = "",
    with_images: bool = True,
    on_progress: Optional[ProgressFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> tuple[List[Dict[str, Any]], List[tuple[Paper, str]]]:
    """批量下载。返回（成功清单, [(失败试卷, 原因)])。"""
    root.mkdir(parents=True, exist_ok=True)
    index: List[Dict[str, Any]] = []
    failed: List[tuple[Paper, str]] = []
    total = len(papers)
    for i, paper in enumerate(papers, 1):
        if should_stop and should_stop():
            break
        if on_progress:
            on_progress(i, total, paper.title)
        try:
            row = download_one(client, paper, root, grade_label=grade_label, with_images=with_images)
            index.append(row)
        except RiskStop:  # 风控/token 失效：整体停下，不记成单份失败
            raise
        except Exception as exc:  # noqa: BLE001 - 单份失败不影响其它
            failed.append((paper, str(exc)))
    return index, failed


def write_index(root: Path, rows: Sequence[Dict[str, Any]], filters: Dict[str, str]) -> None:
    """写 index.json + index.md（Markdown 里带 PDF 与封面的相对链接）。"""
    if not rows:
        return
    clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    for i, row in enumerate(clean, 1):
        row["序号"] = i
    payload = {
        "filters": {k: v for k, v in filters.items() if v},
        "count": len(clean),
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "papers": clean,
    }
    (root / "index.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 试卷库导出清单",
        "",
        f"- 导出时间：{payload['generatedAt']}",
        f"- 筛选：{'、'.join(f'{k}={v}' for k, v in payload['filters'].items()) or '全部'}",
        f"- 份数：{len(clean)}",
        "",
        "| # | 标题 | 科目 | 年级 | 省份 | 类型 | 题数 | 总分 | 文件 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in clean:
        pdf = row.get("pdf") or ""
        cell = f"[PDF]({pdf})" if pdf else "无"
        thumb = row.get("封面")
        if thumb and pdf:
            cell += f" · [封面]({Path(pdf).parent.as_posix()}/{thumb})"
        lines.append(
            f"| {row['序号']} | {row['标题']} | {row['科目']} | {row['年级'] or ''} | "
            f"{row['省份'] or ''} | {row['类型'] or ''} | {row['题数'] or ''} | "
            f"{row['总分'] or ''} | {cell} |"
        )
    (root / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
