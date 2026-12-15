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

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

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
    """「高三年级」→「高三」，「初二年级」→「初二」；「未分级」这类占位保持原样。"""
    text = str(label or "").strip()
    text = re.sub(r"年级$", "", text)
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
_REMOTE_IMG = re.compile(r"!\[[^\]]*\]\(\s*<?(https?://[^)\s>]+)>?[^)]*\)")
_REMOTE_IMG_HTML = re.compile(
    r"<img\b[^>]*\bsrc=\"\s*https?://[^\"]*\"[^>]*>", re.IGNORECASE
)


def strip_remote_images(text: str) -> Tuple[str, int]:
    """把没下载下来的远程图片换成一句提示。

    原因：pandoc 的 ``--embed-resources`` 会去抓 http(s) 图片，Windows 上
    证书链走 Haskell 的 X509 实现，抓不到就**整个进程报错退出**，连本地图
    都渲不出来。所以渲染前先把远程图片摘掉，只留说明。
    """
    count = 0

    def _drop(_match: "re.Match[str]") -> str:
        nonlocal count
        count += 1
        return "_（该图片未能下载，源文件里保留了链接）_"

    text = _REMOTE_IMG.sub(_drop, text)
    # 错题详情里偶尔是裸 HTML <img src="https://…">，pandoc 同样会去抓
    text, html_count = _REMOTE_IMG_HTML.subn(_drop, text)
    return text, count + html_count


def md_to_docx(md_path: Path, docx_path: Path) -> Tuple[bool, str]:
    """md → docx（pandoc）。返回 (成功?, 说明)。"""
    pandoc = find_pandoc()
    if not pandoc:
        return False, "没找到 pandoc（装一个，或改成只导 Markdown）"
    md_path, docx_path = Path(md_path).resolve(), Path(docx_path).resolve()
    text = md_path.read_text(encoding="utf-8")
    clean, dropped = strip_remote_images(text)
    if dropped:
        tmp = Path(tempfile.mkdtemp(prefix="zxdocx-")) / md_path.name
        tmp.write_text(clean, encoding="utf-8")
        md_path = tmp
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


# ------------------------------------------------------------------ 工具链
_CHROME_HINTS = (
    "chrome",
    "chrome.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def find_chrome() -> Optional[str]:
    """找 Chrome / Edge（用来把 HTML 打成 PDF）。"""
    env = os.environ.get("ZX_CHROME") or os.environ.get("CHROME_PATH")
    if env and Path(env).exists():
        return env
    for hint in _CHROME_HINTS:
        if os.sep in hint:
            if Path(hint).exists():
                return hint
        else:
            found = shutil.which(hint)
            if found:
                return found
    return None


def has_weasyprint() -> bool:
    try:
        import weasyprint  # noqa: F401
    except Exception:  # noqa: BLE001 - 缺 DLL 时 ImportError/OSError 都算没有
        return False
    return True


def _has_pymupdf() -> bool:
    try:
        import fitz  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def check_tools() -> Dict[str, Any]:
    """启动自检：返回各项依赖的可用性与人话说明。"""
    pandoc = find_pandoc()
    chrome = find_chrome()
    weasy = has_weasyprint()
    mupdf = _has_pymupdf()
    if pandoc and chrome:
        engine = "chrome"
    elif pandoc and weasy:
        engine = "weasyprint"
    else:
        engine = ""
    return {
        "pandoc": pandoc,
        "chrome": chrome,
        "weasyprint": weasy,
        "pymupdf": mupdf,
        "pdf_engine": engine,
        "ok": bool(pandoc and engine and mupdf),
    }


def missing_tools() -> List[str]:
    """缺什么、怎么装（给界面/命令行提示用）。"""
    tools = check_tools()
    tips: List[str] = []
    if not tools["pandoc"]:
        tips.append("缺 pandoc：Word 导出与 PDF 排版都不可用 → winget install JohnMacFarlane.Pandoc")
    if not tools["pdf_engine"]:
        if not tools["chrome"]:
            tips.append("缺 Chrome/Edge：PDF 排版不可用 → 装 Chrome，或设置环境变量 ZX_CHROME 指向浏览器")
        elif not tools["weasyprint"]:
            tips.append("缺 weasyprint：PDF 排版不可用 → pip install weasyprint（需 GTK 运行时）")
    if not tools["pymupdf"]:
        tips.append("缺 PyMuPDF：图片版 PDF 不可用 → pip install pymupdf")
    return tips


_LAND_CSS = """
@page { size: A4 landscape; margin: 0; }
html, body { margin: 0; padding: 0; background: #fff; }
p { margin: 0; }
img { display: block; width: 297mm; height: 210mm; object-fit: contain; }
figure { margin: 0; }
figcaption { display: none; }
#title-block-header, header#title-block-header { display: none; }
.page-break { break-after: page; page-break-after: always; height: 0; margin: 0; }
"""


_PDF_CSS = """
@page { size: A4; margin: 16mm 14mm; }
body { font-family: "Microsoft YaHei", "微软雅黑", "SimSun", serif; font-size: 10.5pt; line-height: 1.65; color: #111; }
h1 { font-size: 17pt; margin: 0 0 10pt; }
h2 { font-size: 13pt; margin: 16pt 0 6pt; border-bottom: 1px solid #ddd; padding-bottom: 3pt; }
h3 { font-size: 11.5pt; margin: 12pt 0 4pt; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 9.5pt; }
th, td { border: 1px solid #bbb; padding: 3pt 6pt; text-align: left; }
img { max-width: 100%; max-height: 88vh; height: auto; }
h1, h2, h3 { break-after: avoid-page; page-break-after: avoid; }
p, table, pre { break-inside: avoid; }
.page-break { break-after: page; page-break-after: always; height: 0; margin: 0; }
pre, code { font-family: "Microsoft YaHei", "Cascadia Mono", Consolas, monospace; font-size: 9pt; }
blockquote { margin: 6pt 0; padding: 4pt 8pt; border-left: 3px solid #ccc; color: #555; }
header#title-block-header { display: none; }
"""


def _run(cmd: Sequence[str], cwd: Optional[Path] = None, timeout: int = 180) -> Tuple[int, str]:
    flags = 0
    if os.name == "nt":  # 打包成 --windowed 的 exe 时不要给子进程开控制台
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
        return -1, str(exc)
    return proc.returncode, (proc.stderr or proc.stdout or "")


# 图片引用：Markdown ![](...) 与 raw HTML <img src="...">
_IMG_MD = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)")
_IMG_HTML = re.compile(r"""(<img[^>]+src=["\'])([^"\']+)(["\'])""", re.IGNORECASE)


def _shrink_for_pdf(md_path: Path, workdir: Path, base: Path) -> Optional[Path]:
    """把 md 里引用的本地图片压成 JPEG 副本，返回指向副本的临时 md（失败返回 None）。

    扫描件/题目图原图动辄 2–6 MB，直接嵌进 PDF 会做出 100 MB 的单卷；这里按长边
    ``ZX_PDF_MAX_PX``（默认 2000）缩放、``ZX_PDF_JPEG_Q``（默认 85）重编码，体积降一个量级。
    """
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 - 没装 Pillow 就保持原样
        return None
    text = md_path.read_text(encoding="utf-8")
    text, _dropped = strip_remote_images(text)  # 远程图会让 pandoc --embed-resources 崩掉
    mapping: Dict[str, str] = {}
    max_px = int(os.environ.get("ZX_PDF_MAX_PX") or 2000)
    quality = int(os.environ.get("ZX_PDF_JPEG_Q") or 85)

    refs = list(_IMG_MD.findall(text)) + [m[1] for m in _IMG_HTML.findall(text)]
    for ref in dict.fromkeys(refs):
        if ref.startswith(("http://", "https://", "data:", "#")):
            continue
        src = (base / ref).resolve()
        if not src.is_file() or src.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            continue
        try:
            with Image.open(src) as im:
                im = im.convert("RGB")
                width, height = im.size
                scale = min(1.0, max_px / max(width, height))
                if scale < 1.0:
                    im = im.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.LANCZOS)
                target = workdir / "img" / (hashlib.md5(ref.encode("utf-8")).hexdigest()[:12] + ".jpg")
                target.parent.mkdir(parents=True, exist_ok=True)
                im.save(target, "JPEG", quality=quality, optimize=True, progressive=True)
            mapping[ref] = os.path.relpath(target, workdir).replace(os.sep, "/")
        except Exception:  # noqa: BLE001 - 单张失败就跳过，不影响整份文档
            continue

    if not mapping:
        return None
    for old, new in mapping.items():
        text = text.replace(f"]({old})", f"]({new})")
        pattern = re.compile(
            r'(<img[^>]+src=["\'])' + re.escape(old) + r'(["\'])', re.IGNORECASE
        )
        text = pattern.sub(lambda m: m.group(1) + new + m.group(2), text)
    out = workdir / md_path.name
    out.write_text(text, encoding="utf-8")
    return out


def compress_pdf(path: Path, dpi_threshold: int = 200, dpi_target: int = 150,
                 quality: int = 80) -> Tuple[int, int]:
    """把 PDF 里的图片重压成 150dpi JPEG，返回 (压缩前, 压缩后) 字节数。

    Chrome 打印会把放大后的位图按无损的方式塞进 PDF，一份 22 页的错题本能到 100 MB；
    这里只重压「分辨率高于 dpi_threshold」的图，扫描件（≈188dpi）不会被二次劣化。
    """
    try:
        import fitz
    except Exception:  # noqa: BLE001
        return 0, 0
    path = Path(path)
    before = path.stat().st_size if path.exists() else 0
    try:
        doc = fitz.open(path)
        doc.rewrite_images(dpi_threshold=dpi_threshold, dpi_target=dpi_target, quality=quality)
        tmp = path.with_name(path.stem + ".__tmp.pdf")
        doc.save(tmp, garbage=4, deflate=True)
        doc.close()
        tmp.replace(path)
    except Exception:  # noqa: BLE001 - 压缩失败就保留原文件
        return before, before
    return before, path.stat().st_size


def md_to_pdf(
    md_path: Path, pdf_path: Path, doc_title: str = "", css: Optional[str] = None
) -> Tuple[bool, str]:
    """Markdown → PDF（文字 + 图片 + 公式混排）：pandoc 转 HTML，再用 Chrome/weasyprint 打印。"""
    md_path, pdf_path = Path(md_path).resolve(), Path(pdf_path).resolve()
    pandoc = find_pandoc()
    if not pandoc:
        return False, "没找到 pandoc（Word/PDF 排版需要它，winget install JohnMacFarlane.Pandoc）"
    base = md_path.parent
    html_path = base / (md_path.stem + ".__render.html")
    css_path = base / (md_path.stem + ".__render.css")
    shrink_dir = Path(tempfile.mkdtemp(prefix="zxpdf-"))
    profile: Optional[Path] = None
    source_md = _shrink_for_pdf(md_path, shrink_dir, base) or md_path
    resource_dir = source_md.parent
    html_path.write_text("", encoding="utf-8")
    try:
        css_path.write_text(css or _PDF_CSS, encoding="utf-8")
        rc, msg = _run(
            [
                pandoc,
                "-f",
                "markdown+tex_math_dollars+pipe_tables+raw_html",
                "-t",
                "html5",
                "--mathml",
                "--standalone",
                "--embed-resources",
                "--resource-path",
                str(resource_dir),
                "--css",
                css_path.name,
                "--metadata",
                f"title={doc_title or '智学网导出'}",
                "--metadata",
                "lang=zh-CN",
                "-o",
                str(html_path),
                str(source_md),  # 用压缩副本：远程图已剔除、图片已缩过
            ],
            cwd=resource_dir,
        )
        if rc != 0:
            return False, f"pandoc 转 HTML 失败：{msg.strip().splitlines()[-1] if msg.strip() else rc}"

        chrome = find_chrome()
        if chrome:
            # 每次渲染用独立 profile：并发跑两个进程时不会抢同一个 Chrome 锁
            profile = Path(tempfile.mkdtemp(prefix="zxpdf-profile-"))
            rc, msg = _run(
                [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                    "--no-sandbox",
                    "--disable-crash-reporter",
                    "--disable-breakpad",
                    "--no-pdf-header-footer",
                    f"--user-data-dir={profile}",
                    "--virtual-time-budget=4000",
                    f"--print-to-pdf={pdf_path}",
                    html_path.as_uri(),
                ],
                timeout=240,
            )
            if pdf_path.exists() and pdf_path.stat().st_size > 1024:
                compress_pdf(pdf_path)
                return True, "chrome"
            shutil.rmtree(profile, ignore_errors=True)
            if rc != 0:
                last = msg.strip().splitlines()[-1] if msg.strip() else str(rc)
                return False, f"Chrome 打印 PDF 失败：{last}"

        if has_weasyprint():
            from weasyprint import HTML  # 延迟导入，缺 GTK 时不影响其它格式

            HTML(filename=str(html_path)).write_pdf(str(pdf_path))
            compress_pdf(pdf_path)
            return True, "weasyprint"
        return False, "没有可用的 PDF 渲染器（装 Chrome，或 pip install weasyprint）"
    finally:
        for temp in (html_path, css_path):
            try:
                temp.unlink()
            except OSError:
                pass
        if profile:
            shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(shrink_dir, ignore_errors=True)


_MARK = re.compile(r"<!--ZX:(LAND|PORT)-->")


_BREAK_LINE = re.compile(r"^\s*<div class=\"page-break\"></div>\s*$", re.MULTILINE)


def strip_internal(text: str) -> str:
    """去掉仅供 PDF 用的内部标记（哨兵、分页 div），给 md/docx 用。"""
    text = _MARK.sub("", text or "")
    text = _BREAK_LINE.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def _trim_breaks(text: str) -> str:
    """去掉段首/段尾的分页 div：段与段之间已经天然分页。"""
    lines = text.splitlines()
    while lines and (not lines[0].strip() or _BREAK_LINE.match(lines[0])):
        lines.pop(0)
    while lines and (not lines[-1].strip() or _BREAK_LINE.match(lines[-1])):
        lines.pop()
    return "\n".join(lines)


def split_markers(text: str) -> List[Tuple[str, str]]:
    """按 <!--ZX:LAND--> / <!--ZX:PORT--> 切成 [(orientation, md)]，首段默认纵向。"""
    chunks = _MARK.split(text or "")
    segments: List[Tuple[str, str]] = []
    # chunks[0] 是首个哨兵之前的内容，之后成对出现 (marker, text)
    head = _trim_breaks(chunks[0])
    if head.strip():
        segments.append(("portrait", head))
    for i in range(1, len(chunks) - 1, 2):
        marker, body = chunks[i].lower(), _trim_breaks(chunks[i + 1])
        if body.strip():
            segments.append(("landscape" if marker == "land" else "portrait", body))
    return segments


def merge_pdfs(paths: Sequence[Path], dest: Path, page_numbers: bool = True) -> int:
    """按顺序合并 PDF，返回总页数。

    ``page_numbers``：给横向（扫描件）页右上角叠一个很小的「n / 总数」水印，
    不影响满页排版——只是叠加在图片上，不参与布局。
    """
    import fitz  # PyMuPDF

    out = fitz.open()
    try:
        for part in paths:
            with fitz.open(str(part)) as doc:
                out.insert_pdf(doc)
        total = out.page_count
        if page_numbers:
            for i in range(total):
                page = out[i]
                if page.rect.width <= page.rect.height:
                    continue  # 只给横向扫描页加，竖版文字页保持干净
                label = f"{i + 1} / {total}"
                size = 8.0
                width = fitz.get_text_length(label, fontname="helv", fontsize=size)
                x = page.rect.width - 8 - width
                y = page.rect.height - 7
                page.insert_text(
                    (x, y),
                    label,
                    fontname="helv",
                    fontsize=size,
                    color=(0.45, 0.45, 0.45),
                    fill_opacity=0.75,
                )
        out.save(str(dest))
        return total
    finally:
        out.close()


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
def localize_urls(value: Any, mapping: Dict[str, str]) -> Any:
    """把 payload 里的远程图片地址换成同目录相对路径（JSON 也能离线看）。

    ``mapping`` 形如 ``{远程URL: 相对路径}``，按 URL 长度降序替换，避免短 URL 误伤长 URL。
    """
    if not mapping:
        return value
    items = sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True)
    if isinstance(value, str):
        if "http" not in value:
            return value
        for url, rel in items:
            if url and url in value:
                value = value.replace(url, rel)
        return value
    if isinstance(value, list):
        return [localize_urls(item, mapping) for item in value]
    if isinstance(value, tuple):
        return [localize_urls(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: localize_urls(item, mapping) for key, item in value.items()}
    return value


_IMG_URL_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg")
_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>\\]+")


def collect_payload_image_urls(value: Any) -> List[str]:
    """收集 payload 里出现的所有图片 URL。

    字段里既有纯 URL，也有 JSON 字符串化后的 URL 数组（如 ``imageAnswer``），
    统一用正则从字符串里捞；只保留路径以图片扩展名结尾的（不含 HTML 正文——那部分由渲染器收集）。
    """
    out: List[str] = []
    seen = set()

    def scan(text: str) -> None:
        for match in _URL_IN_TEXT.finditer(text):
            url = match.group(0).rstrip(".,;)]}")
            if url in seen:
                continue
            if urlparse(url).path.lower().endswith(_IMG_URL_EXT):
                seen.add(url)
                out.append(url)

    def walk(node: Any) -> None:
        if isinstance(node, str):
            if "http" in node:
                scan(node)
        elif isinstance(node, dict):
            for key, item in node.items():
                if key == "markdown":
                    continue
                walk(item)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(value)
    return out


def parse_download_failures(failed_lines: Iterable[str]) -> Dict[str, str]:
    """把 ImageDownloader.failed 的 ``"<url> (<原因>)"`` 解析成 {url: 原因}。"""
    out: Dict[str, str] = {}
    for line in failed_lines or []:
        text = str(line or "").strip()
        match = re.match(r"^(https?://\S+)\s+\((.*)\)$", text)
        if match:
            out[match.group(1)] = match.group(2)
    return out


def replace_failed_images(md: str, failed: Dict[str, str]) -> str:
    """把无法下载（平台 403/归档等）的图片引用换成人可读的缺失说明，避免留下死链。"""
    if not failed:
        return md
    for url, reason in failed.items():
        pattern = re.compile(r"!\[[^\]]*\]\(" + re.escape(url) + r"\)")
        tail = url.split("?")[0].rsplit("/", 1)[-1]
        note = f"（图片无法下载：{reason}；原图 {tail} 在平台侧不可用）"
        md = pattern.sub(lambda _m, _n=note: _n, md)
    return md


def write_outputs(
    base: Path,
    *,
    stem: str = "paper",
    formats: Iterable[str] = ("md", "json"),
    title: str = "",
    rows: Optional[Sequence[Tuple[str, str]]] = None,
    md_text: str = "",
    pdf_md_text: Optional[str] = None,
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
        # 落盘的 md/docx 不带内部哨兵（<!--ZX:LAND--> 等），只给 PDF 分页用
        md_path.write_text(strip_internal(md_text or f"# {title}\n"), encoding="utf-8")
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
        pdf_source_text = pdf_md_text if pdf_md_text is not None else md_text
        body = (pdf_source_text or "").lstrip()
        cover_title, cover_rows = title, rows
        if body.startswith("#"):
            # md 自身已带标题/信息表时不再补封面，避免重复
            cover_title, cover_rows = "", None
        cover: List[str] = []
        if cover_title:
            cover.extend([f"# {cover_title}", ""])
        if cover_rows:
            cover.extend(["| 项目 | 内容 |", "| --- | --- |"])
            cover.extend(f"| {k} | {v} |" for k, v in cover_rows if v not in (None, ""))
            cover.append("")

        if body:
            segments = split_markers(pdf_source_text or "")
            has_landscape = any(orient == "landscape" for orient, _ in segments)
            try:
                if has_landscape:
                    parts: List[Path] = []
                    for idx, (orient, seg_body) in enumerate(segments):
                        seg_md = base / f"{stem}.__seg{idx}.md"
                        seg_pdf = base / f"{stem}.__seg{idx}.pdf"
                        text = seg_body
                        if idx == 0 and cover:
                            text = "\n".join(cover) + "\n" + seg_body
                        seg_md.write_text(text, encoding="utf-8")
                        ok, why = md_to_pdf(
                            seg_md,
                            seg_pdf,
                            doc_title=cover_title or stem,
                            css=_LAND_CSS if orient == "landscape" else _PDF_CSS,
                        )
                        if not ok:
                            raise RuntimeError(why)
                        parts.append(seg_pdf)
                    pages = merge_pdfs(parts, pdf_path)
                    if pages <= 0:
                        raise RuntimeError("合并后没有页面")
                    out["pdf"] = pdf_path
                    log(f"  PDF：排版版（{len(parts)} 段 / {pages} 页）→ {pdf_path.name}")
                else:
                    source = base / f"{stem}.__pdfsrc.md"
                    source.write_text(
                        "\n".join(cover) + "\n" + (pdf_source_text or ""), encoding="utf-8"
                    )
                    ok, why = md_to_pdf(source, pdf_path, doc_title=cover_title or stem)
                    if ok:
                        out["pdf"] = pdf_path
                        log(f"  PDF：排版版（{why}）→ {pdf_path.name}")
                    else:
                        log(f"  PDF 排版失败：{why}")
            except Exception as exc:  # noqa: BLE001 - PDF 失败不影响其它格式
                log(f"  PDF 排版失败：{exc}")
            finally:
                for temp in list(base.glob(f"{stem}.__seg*")) + [base / f"{stem}.__pdfsrc.md"]:
                    try:
                        temp.unlink()
                    except OSError:
                        pass
        if "pdf" not in out and images:
            try:
                pages = images_to_pdf(pdf_path, title=title, rows=rows, images=images)
                out["pdf"] = pdf_path
                log(f"  PDF：图片版 {pages} 页 → {pdf_path.name}")
            except Exception as exc:  # noqa: BLE001 - PDF 失败不影响其它格式
                log(f"  PDF 导出失败：{exc}")
    return out
