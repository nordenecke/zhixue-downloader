"""试卷库（全国题库）下载与清单输出 —— CLI 与 GUI 共用。"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .throttle import RiskStop
from . import formats as fmt
from .secretpaper import Paper, SecretPaperClient, SecretPaperError, safe_filename

ProgressFn = Callable[[int, int, str], None]


def folder_for(
    root: Path, paper: Paper, grade_label: str, subject_label: str, region: str = ""
) -> Path:
    """学科/年级/年份/地区 目录树（与 GUI「按筛选建目录树」一致）。"""
    return fmt.tree_dir(
        root,
        subject=subject_label or paper.subject_name,
        grade=paper.grade_name or grade_label,
        year=fmt.year_of(paper.date_ms),
        region=region or paper.province_name,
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
    formats: Sequence[str] = ("pdf",),
) -> Dict[str, Any]:
    """下载单份试卷的 PDF + 封面，返回清单条目。失败抛 SecretPaperError/OSError。"""
    detail = client.detail(paper.id, paper.code)
    grade_detail = str((detail.get("paperGrade") or {}).get("value") or "")
    folder = folder_for(root, paper, grade_detail or grade_label, paper.subject_name or "")
    folder.mkdir(parents=True, exist_ok=True)
    base = _unique_base(folder, paper.title, paper.id)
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
    row = {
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
    _write_paper_docs(folder, base, row, formats, thumb)
    return row


def _load_done(root: Path) -> Dict[str, Dict[str, Any]]:
    """读上次的 index.json，返回 {paperId: row}，用于断点续跑（已下过的直接跳过）。"""
    path = root / "index.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = payload.get("papers") if isinstance(payload, dict) else None
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows or []:
        pid = str(row.get("paperId") or "")
        if pid and (row.get("pdf_bytes") or not row.get("pdf")):
            out[pid] = row
    return out


def download_many(
    client: SecretPaperClient,
    papers: Sequence[Paper],
    root: Path,
    *,
    grade_label: str = "",
    with_images: bool = True,
    formats: Sequence[str] = ("pdf",),
    on_progress: Optional[ProgressFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    duplicate: str = "overwrite",
) -> tuple[List[Dict[str, Any]], List[tuple[Paper, str]]]:
    """批量下载。返回（成功清单, [(失败试卷, 原因)])。"""
    root.mkdir(parents=True, exist_ok=True)
    index: List[Dict[str, Any]] = []
    failed: List[tuple[Paper, str]] = []
    # overwrite：忽略 index 里的完成记录，重新下一遍；skip：沿用记录跳过
    done = _load_done(root) if (duplicate or "overwrite") == "skip" else {}
    total = len(papers)
    for i, paper in enumerate(papers, 1):
        if should_stop and should_stop():
            break
        if on_progress:
            on_progress(i, total, paper.title)
        if paper.id in done:
            index.append(done[paper.id])
            continue
        try:
            row = download_one(
                client,
                paper,
                root,
                grade_label=grade_label,
                with_images=with_images,
                formats=formats,
            )
            index.append(row)
        except RiskStop:  # 风控/token 失效：整体停下，不记成单份失败
            raise
        except Exception as exc:  # noqa: BLE001 - 单份失败不影响其它
            failed.append((paper, str(exc)))
    return index, failed


def _write_paper_docs(
    folder: Path, base: str, row: Dict[str, Any], formats: Sequence[str], thumb: str
) -> None:
    """除了服务端 PDF，再按需写 md / json / docx（图片放 <base>.assets/）。"""
    wanted = {f for f in formats if f in fmt.SUPPORTED}
    if not wanted:
        return
    assets = fmt.assets_dir_for(folder / f"{base}.md")
    img_rel = ""
    if thumb:
        try:
            assets.mkdir(parents=True, exist_ok=True)
            src = folder / thumb
            if src.exists():
                dst = assets / src.name
                if not dst.exists():
                    shutil.move(str(src), str(dst))  # 只留一份，别在目录里复制
                elif src.exists():
                    src.unlink()
                img_rel = f"{assets.name}/{src.name}"
                row["封面"] = img_rel
        except OSError:
            img_rel = ""
    pdf_name = f"{base}.pdf"
    lines = [f"# {row.get('标题') or base}", ""]
    table = [
        ("科目", row.get("科目")),
        ("年级", row.get("年级")),
        ("省份", row.get("省份")),
        ("类型", row.get("类型")),
        ("题数", row.get("题数")),
        ("总分", row.get("总分")),
        ("原卷", f"[{pdf_name}]({pdf_name})"),
        ("详情页", row.get("详情页")),
    ]
    lines.extend(["| 项目 | 内容 |", "| --- | --- |"])
    for key, value in table:
        if value not in (None, ""):
            lines.append(f"| {key} | {value} |")
    lines.append("")
    if img_rel:
        lines.extend([f"![封面]({img_rel})", ""])
    payload = {k: v for k, v in row.items() if not k.startswith("_")}
    payload["pdf"] = pdf_name
    payload["assets"] = [{"kind": "cover", "local": img_rel, "ref": fmt.asset_ref(img_rel, "json")}] if img_rel else []
    fmt.write_outputs(
        folder,
        stem=base,
        formats=tuple(wanted),
        title=str(row.get("标题") or base),
        rows=[(k, v) for k, v in table if k != "原卷"],
        md_text="\n".join(lines),
        payload=payload,
        images=(folder / thumb,) if thumb else (),
    )


def _load_done_rows(root: Path) -> Dict[str, Dict[str, Any]]:
    """读现有 index.json 的 rows（保持顺序），用于多次运行累积同一份清单。"""
    path = root / "index.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for row in (payload.get("papers") if isinstance(payload, dict) else None) or []:
        key = str(row.get("paperId") or row.get("标题") or "")
        if key:
            out[key] = row
    return out


def write_index(root: Path, rows: Sequence[Dict[str, Any]], filters: Dict[str, str]) -> None:
    """写 index.json + index.md（Markdown 里带 PDF 与封面的相对链接）。"""
    if not rows:
        return
    merged = _load_done_rows(root)
    for row in rows:
        merged[str(row.get("paperId") or row.get("标题") or "")] = {
            k: v for k, v in row.items() if not k.startswith("_")
        }
    clean = list(merged.values())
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
