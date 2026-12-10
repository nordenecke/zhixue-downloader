"""导出格式：Markdown+assets / JSON+assets / Word(docx) / PDF。

设计约定（与用户需求一致）：

* ``md``：Typora 风格 —— 图片放在与文档同名的 ``<stem>.assets/`` 目录里，
  正文用 ``![](<stem>.assets/img_001.jpg)`` 引用，LaTeX 公式原样保留 ``$...$``；
* ``json``：同样的 ``<stem>.assets/`` 目录，图片字段写成 ``"@/<stem>.assets/…"``；
* ``docx``：由上面的 md 经 pandoc 转换（``$...$`` 会变成 Word 原生公式）；
* ``pdf``：PyMuPDF 合成 —— 封面（标题 + 信息表）+ 每张图一页（等比缩放到 A4）。

另外提供「按筛选条件建目录树」：``subject/grade/year/region``，缺哪级就少哪级。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SUPPORTED = ("json", "md", "docx", "pdf")

_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]+')

_PANDOC_HINTS = (
    "pandoc",
    r"C:\Program Files\Pandoc\pandoc.exe",
    r"C:\Program Files (x86)\Pandoc\pandoc.exe",
    r"D:\Program Files\Pandoc\pandoc.exe",
    str(Path.home() / "AppData/Local/Pandoc/pandoc.exe"),
)


# --------------------------------------------------------------------- 工具
def safe_part(name: Any, limit: int = 60) -> str:
    """目录/文件名安全化（保留中文）。"""
    text = str(name or "").strip()
    text = _ILLEGAL.sub("_", text).strip(" ._")
    return text[:limit] or ""


def short_grade(label: Any) -> str:
    """「高三年级」→「高三」，「初二年级」→「初二」。"""
    text = str(label or "").strip()
    text = re.sub(r"(年级|级)?$", "", text)
    return text


def year_of(value: Any) -> str:
    """从毫秒时间戳 / "2026-12-01 ..." / 数字年份里取 4 位年份。"""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit() and len(value) >= 10):
        try:
            ms = int(value)
            if ms > 10**11:
                ms //= 1000
            import datetime as _dt

            return str(_dt.datetime.fromtimestamp(ms).year)
        except (ValueError, OSError, OverflowError):
            return ""
    match = re.search(r"(19|20)\d{2}", str(value))
    return match.group(0) if match else ""


def tree_dir(root: Path, *, subject: Any = "", grade: Any = "", year: Any = "", region: Any = "") -> Path:
    """按 学科/年级/年份/地区 逐级建目录；空值直接跳过。"""
    path = Path(root)
    for part in (safe_part(subject), safe_part(short_grade(grade)), safe_part(year), safe_part(region)):
        if part:
            path = path / part
    return path


def assets_dir_for(doc_path: Path) -> Path:
    """``a.assets`` 风格：``paper.md`` / ``paper.json`` / ``paper.docx`` 共用 ``paper.assets/``。"""
    doc_path = Path(doc_path)
    return doc_path.with_name(doc_path.stem + ".assets")


def asset_ref(rel: str, style: str = "md") -> str:
    """md 用相对路径；json 用 ``@/`` 前缀（资源根 = 文档所在目录）。"""
    rel = rel.replace("\\", "/").lstrip("./")
    return f"@/{rel}" if style == "json" else rel


def find_pandoc() -> Optional[str]:
    for hint in _PANDOC_HINTS:
        found = shutil.which(hint) if os.sep not in hint else (hint if Path(hint).exists() else None)
        if found:
            return found
    return None


# --------------------------------------------------------------------- Word
def md_to_docx(md_path: Path, docx_path: Path) -> Tuple[bool, str]:
    """md → docx（pandoc）。返回 (成功?, 说明)。"""
    pandoc = find_pandoc()
    if not pandoc:
        return False, "没找到 pandoc（装一个，或改成只导 Markdown）"
    md_path, docx_path = Path(md_path).resolve(), Path(docx_path).resolve()
    cmd = [
        pandoc,
        "-f",
        "markdown+tex_math_dollars+pipe_tables",
        "-t",
        "docx",
        "--resource-path",
        str(md_path.parent),
        "-o",
        str(docx_path),
        str(md_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(md_path.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
        return False, f"pandoc 执行失败：{exc}"
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, f"pandoc 退出码 {proc.returncode}：{msg[-1] if msg else ''}"
    return True, ""


def _cjk_font() -> Tuple[str, str]:
    """找一个能显示中文的字体文件（Windows 常见字体），返回 (路径, 字体别名)。"""
    candidates = (
        (r"C:\Windows\Fonts\msyh.ttc", "msyh"),
        (r"C:\Windows\Fonts\simhei.ttf", "simhei"),
        (r"C:\Windows\Fonts\Deng.ttf", "deng"),
        (r"C:\Windows\Fonts\simsun.ttc", "simsun"),
    )
    for path, name in candidates:
        if Path(path).exists():
            return path, name
    return "", "china-s"


_GRADE_RE = __import__("re").compile(r"((?:高|初)[一二三]|小学[一二三四五六])")


def guess_grade(*texts: Any) -> str:
    """从考试/试卷名里兜底取年级（「2027届高三年级…」→ 高三）。"""
    for text in texts:
        match = _GRADE_RE.search(str(text or ""))
        if match:
            return match.group(1)
    return ""


# --------------------------------------------------------------------- PDF
def images_to_pdf(
    out_path: Path,
    *,
    title: str = "",
    rows: Optional[Sequence[Tuple[str, str]]] = None,
    images: Sequence[Path] = (),
    note: str = "",
) -> int:
    """把标题页 + 图片页合成 PDF，返回页数。没有图片但有标题时也会生成标题页。"""
    import fitz  # PyMuPDF

    doc = fitz.open()
    width, height = 595, 842  # A4 pt
    margin = 36
    fontfile, fontname = _cjk_font()
    style: Dict[str, Any] = (
        {"fontname": fontname, "fontfile": fontfile} if fontfile else {"fontname": fontname}
    )
    if title or rows:
        page = doc.new_page(width=width, height=height)
        y = 72
        page.insert_text(
            (margin + 24, y), title or "智学网导出", fontsize=17, **style
        )
        y += 26
        for key, value in rows or ():
            text = f"{key}：{value}" if value not in (None, "") else str(key)
            page.insert_text((margin + 24, y), text[:60], fontsize=10.5, **style)
            y += 17
            if y > height - 60:
                page = doc.new_page(width=width, height=height)
                y = 72
        if note:
            page.insert_text((margin + 24, y + 6), note[:60], fontsize=9, **style)
    for image in images:
        path = Path(image)
        if not path.exists():
            continue
        page = doc.new_page(width=width, height=height)
        rect = fitz.Rect(margin, margin, width - margin, height - margin)
        try:
            page.insert_image(rect, filename=str(path), keep_proportion=True)
        except (RuntimeError, ValueError):
            continue
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    pages = doc.page_count
    doc.close()
    return pages


# --------------------------------------------------------------------- 汇总
def write_outputs(
    base: Path,
    *,
    stem: str = "paper",
    formats: Iterable[str] = ("md", "json"),
    title: str = "",
    rows: Optional[Sequence[Tuple[str, str]]] = None,
    md_text: str = "",
    payload: Optional[Dict[str, Any]] = None,
    images: Sequence[Path] = (),
    log=None,
) -> Dict[str, Path]:
    """按 formats 落盘，返回 {格式: 路径}。

    约定同模块 docstring；``images`` 是 PDF 要拼进去的图片（按展示顺序）。
    """
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    wanted = [f for f in formats if f in SUPPORTED]
    out: Dict[str, Path] = {}
    log = log or (lambda *_: None)

    md_path = base / f"{stem}.md"
    if "md" in wanted or "docx" in wanted:
        md_path.write_text(md_text or f"# {title}\n", encoding="utf-8")
        if "md" in wanted:
            out["md"] = md_path

    if "json" in wanted:
        json_path = base / f"{stem}.json"
        json_path.write_text(
            json.dumps(payload or {}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        out["json"] = json_path

    if "docx" in wanted:
        docx_path = base / f"{stem}.docx"
        ok, why = md_to_docx(md_path, docx_path)
        if ok:
            out["docx"] = docx_path
        else:
            log(f"  Word 导出失败：{why}")
        if "md" not in wanted and md_path.exists():
            # 只为转换而写的 md，转换后清理掉
            try:
                md_path.unlink()
            except OSError:
                pass

    if "pdf" in wanted:
        pdf_path = base / f"{stem}.pdf"
        try:
            pages = images_to_pdf(pdf_path, title=title, rows=rows, images=images)
            out["pdf"] = pdf_path
            log(f"  PDF：{pages} 页 → {pdf_path.name}")
        except Exception as exc:  # noqa: BLE001 - PDF 失败不影响其它格式
            log(f"  PDF 导出失败：{exc}")
    return out
