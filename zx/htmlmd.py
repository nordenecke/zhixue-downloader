"""把智学网返回的 HTML 片段转成可读 Markdown。

只用标准库 ``html.parser``（本机没有 bs4 / lxml）。针对智学网的实际结构做了
几处特化：

* ``<img data-latex="%5Ctext%7Ba%7D">`` 是公式图，转成行内 LaTeX ``$...$``；
* ``<img src="...">`` 是题目/答案图片，转成 ``![img](url)``；
* ``<table>`` 转成 Markdown 管道表（选项常以两列表格给出）；
* ``<sup>/<sub>`` 转成 ``^x^`` / ``~x~``。
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from typing import List, Optional
from urllib.parse import unquote

BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "header",
    "footer",
    "li",
    "ul",
    "ol",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
    "table",
    "tr",
    "figure",
}
VOID_TAGS = {"br", "hr", "img", "input", "meta", "link"}
MULTI_SPACE = re.compile(r"[ \t\u00a0]{2,}")
BLANK_LINES = re.compile(r"\n{3,}")


# 判定 data-latex 里装的是不是公式：靠 LaTeX 特征，而不是长度。
# （旧实现用「长度 > 120 就当纯文本」，于是 \begin{cases} 这类长公式直接丢了 $…$ 包裹，
#  Typora/VSCode 里就原样显示 \frac、\overrightarrow。）
_MATH_SIGNALS = re.compile(r"\\[A-Za-z]+|\\begin\{|\^\{|_\{|\\frac|\\sqrt")
_CJK = re.compile(r"[\u3400-\u9fff]")
_MATH_SYMBOL = re.compile(r"[A-Za-z0-9=+\-*/<>≤≥≠±×÷()\[\]{}^_.]")


def _looks_like_math(text: str) -> bool:
    if not text or len(text) > 4000:
        return False
    if _MATH_SIGNALS.search(text):
        return True
    # data-latex 里很多是短公式：{S_1}、F = ma、ε=hν、7.9 —— 没有反斜杠但不是中文 OCR 文字。
    if _CJK.search(text):
        return False
    return bool(_MATH_SYMBOL.search(text))


def latex_from_img(attrs: dict) -> str:
    raw = attrs.get("data-latex") or ""
    if not raw:
        return ""
    text = unescape(unquote(raw))
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    if _looks_like_math(text):
        return f"${text}$"
    # 兜底：OCR 出来的整段文字（没有 LaTeX 特征）保持纯文本
    return text


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.images: List[str] = []
        self._list_depth = 0
        self._table_depth = 0
        self._has_th = False
        self._rows: List[List[str]] = []
        self._row: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None
        self._skip = 0
        self._href_stack: List[str] = []

    # ------------------------------------------------------------ 输出工具
    def _emit(self, text: str) -> None:
        if not text:
            return
        if self._cell is not None:
            self._cell.append(text)
        else:
            self.parts.append(text)

    def _newline(self, count: int = 1) -> None:
        if self._cell is not None:
            self._cell.append("\n")
            return
        text = "".join(self.parts)
        if count == 1:
            if not text.endswith("\n"):
                self.parts.append("\n")
        else:
            while text.count("\n", max(0, len(text) - 4)) < count and not text.endswith(
                "\n" * count
            ):
                if text.endswith("\n") and text.endswith("\n\n"):
                    break
                self.parts.append("\n")
                text += "\n"

    # ------------------------------------------------------------ 解析入口
    def handle_starttag(self, tag: str, attrs_list) -> None:
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if tag in ("script", "style"):
            self._skip += 1
            return
        if self._skip:
            return

        if tag == "br":
            self._newline()
            return
        if tag == "hr":
            self._emit("\n\n---\n\n")
            return
        if tag == "img":
            src = attrs.get("src") or ""
            latex = latex_from_img(attrs)
            if latex:
                self._emit(latex)
                return
            if src:
                self.images.append(src)
                alt = attrs.get("alt") or "img"
                self._emit(f"![{alt}]({src})")
            return

        if tag in BLOCK_TAGS:
            if tag in ("ul", "ol"):
                self._list_depth += 1
            elif tag == "table":
                self._table_depth += 1
                self._has_th = False
                self._newline(2)
            elif tag == "tr":
                self._row = []
            self._newline()

        if tag == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self._emit(f"{indent}- ")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("#" * int(tag[1]) + " ")
        elif tag == "td" or tag == "th":
            if tag == "th":
                self._has_th = True
            self._cell = []
            if self._row is None:
                self._row = []
        elif tag == "blockquote":
            self._emit("> ")
        elif tag == "a":
            href = attrs.get("href") or ""
            self._href_stack.append(href)
            if href:
                self._emit("[")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "code":
            self._emit("`")
        elif tag == "sup":
            self._emit("^")
        elif tag == "sub":
            self._emit("~")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return

        if tag in ("td", "th"):
            cell = "".join(self._cell or []).strip()
            if self._row is None:
                self._row = []
            self._row.append(cell)
            self._cell = None
            return
        if tag == "tr":
            if self._row is not None and (self._row or self._cell):
                if self._cell is not None:
                    self._row.append("".join(self._cell).strip())
                self._rows.append(self._row)
            self._row = None
            return
        if tag == "table":
            self._flush_table()
            self._table_depth = max(0, self._table_depth - 1)
            return

        if tag in BLOCK_TAGS:
            if tag in ("ul", "ol"):
                self._list_depth = max(0, self._list_depth - 1)
            elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                self._newline()
            if tag in ("p", "div", "li", "blockquote", "pre", "ul", "ol"):
                self._newline(2)

        if tag == "a":
            href = self._href_stack.pop() if self._href_stack else ""
            if href:
                self._emit(f"]({href})")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "code":
            self._emit("`")
        elif tag == "sup":
            self._emit("^")
        elif tag == "sub":
            self._emit("~")

    def handle_data(self, data: str) -> None:
        if self._skip or not data:
            return
        self._emit(data.replace("\u00a0", " "))

    # --------------------------------------------------------------- 表格
    def _flush_table(self) -> None:
        rows = [row for row in self._rows if any(cell for cell in row)]
        self._rows = []
        has_th = self._has_th
        self._has_th = False
        if not rows:
            return
        width = max(len(row) for row in rows)
        rows = [row + [""] * (width - len(row)) for row in rows]
        if not has_th:
            # 没有表头的表格多半是排版用的（选项 A/B/C/D），逐行转成列表更好读
            lines = []
            for row in rows:
                text = " ".join(cell for cell in row if cell).strip()
                if not text:
                    continue
                images = IMG_MD.findall(text)
                if images:
                    text = IMG_MD.sub("", text).strip()
                    line = "- " + text if text else "-"
                    lines.append(line)
                    lines.extend(f"  ![{alt or 'img'}]({url})" for alt, url in images)
                else:
                    lines.append("- " + text)
            if lines:
                self._emit("\n\n" + "\n".join(lines) + "\n\n")
            return
        lines = []
        for index, row in enumerate(rows):
            lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
            if index == 0:
                lines.append("| " + " | ".join(["---"] * width) + " |")
        self._emit("\n\n" + "\n".join(lines) + "\n\n")


def html_to_markdown(
    html: str, collect_images: Optional[List[str]] = None, math_display: Optional[bool] = None
) -> str:
    """HTML → Markdown。``collect_images`` 传入列表时会收集其中所有图片地址。

    ``math_display`` 为 None 时跟随 :func:`get_math_display` 的全局开关。
    """
    if not html:
        return ""
    if (html or "").strip().startswith("http") and " " not in html.strip():
        # 有些字段直接就是一个图片地址
        url = html.strip()
        if collect_images is not None:
            collect_images.append(url)
        return f"![img]({url})"
    parser = _Converter()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - 畸形 HTML 不阻断导出
        pass
    text = "".join(parser.parts)
    if collect_images is not None:
        collect_images.extend(parser.images)
    text = MULTI_SPACE.sub(" ", text)
    text = normalize_math(text)
    if math_display is None:
        math_display = MATH_DISPLAY
    if math_display:
        text = promote_display_math(text)
    text = BLANK_LINES.sub("\n\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


# 站点把一条公式拆成多个 span，转出来会变成「$a$$b$」「$ a $$ b $」这类畸形，
# Typora/VSCode 数学解析器会把后半截当普通文本、原样显示 \frac 之类。
_DISPLAY_MATH = re.compile(r"\$\$.*?\$\$", re.S)
# 只合并同一行里紧挨着的行内公式；不能跨行（\s* 会把上下两行独立公式吞成一个）。
_MATH_SPLIT = re.compile(
    r"\$([^$\n]{1,4000}?)\$[ \t]*\$([^$\n]{1,4000}?)\$"
)
_MATH_PAD_LEFT = re.compile(r"\$[ \t]+([^$\n]*?)\$")
_MATH_PAD_RIGHT = re.compile(r"\$([^$\n]*?)[ \t]+\$")


def normalize_math(text: str) -> str:
    """把被拆开的行内公式合回一个 $…$，并去掉定界符里的多余空格。"""
    if "$" not in text:
        return text

    def fix_segment(segment: str) -> str:
        if "$" not in segment:
            return segment
        for _ in range(20):
            merged = _MATH_SPLIT.sub(r"$\1\2$", segment)
            if merged == segment:
                break
            segment = merged
        segment = _MATH_PAD_LEFT.sub(r"$\1$", segment)
        segment = _MATH_PAD_RIGHT.sub(r"$\1$", segment)
        # 遗留的空公式 $ $ 直接去掉
        return segment.replace("$ $", " ")

    # 行间公式块 $$…$$ 原样保留，只整理块外的行内公式
    out: List[str] = []
    pos = 0
    for match in _DISPLAY_MATH.finditer(text):
        if match.start() > pos:
            out.append(fix_segment(text[pos:match.start()]))
        out.append(match.group(0))
        pos = match.end()
    if pos < len(text):
        out.append(fix_segment(text[pos:]))
    return "".join(out)


# ---------------------------------------------------------------- 行间公式
# 站点把长公式整段塞进一个行内 $…$，在 Typora 里会被挤成一行、看不清层次。
# 这里给一个默认打开的兼容开关：复杂/超长的行内公式提升为 $$…$$（行间），
# 短公式仍保持 $…$，保证「a 的取值是 3」这种句子里的符号不换行。
MATH_DISPLAY = True

# 命中即视为行间公式（与长度无关）
_ALWAYS_DISPLAY = ("\\begin{", "\\end{", "\\\\", "\\displaystyle", "\\qquad", "&")
# 命中两个以上视为行间公式（单个 \frac 太常见，仍算行内）
_DISPLAY_HINTS = ("\\frac", "\\sum", "\\int", "\\prod", "\\oint", "\\lim", "\\left\\{")


def set_math_display(enabled: bool) -> None:
    """全局开关：复杂行内公式是否提升为 $$…$$。GUI / CLI 启动时设置一次。"""
    global MATH_DISPLAY
    MATH_DISPLAY = bool(enabled)


def get_math_display() -> bool:
    return MATH_DISPLAY


def _wants_display(body: str, threshold: int = 60) -> bool:
    text = body.strip()
    if not text:
        return False
    if any(hint in text for hint in _ALWAYS_DISPLAY):
        return True
    if len(text) >= threshold:
        return True
    if text.count("\\frac") >= 2:
        return True
    return sum(text.count(hint) for hint in _DISPLAY_HINTS) >= 2


# 只匹配单行内、且不与 $$ 相邻的 $…$
_INLINE_MATH = re.compile(r"(?<!\$)\$(?!\$)([^$\n]{1,600}?)(?<!\$)\$(?!\$)")


WHOLE_LINE_MATH = re.compile(r"^(?<!\$)\$(?!\$)([^$\n]{1,600}?)(?<!\$)\$(?!\$)$")


def promote_display_math(text: str, threshold: int = 60) -> str:
    """把**独占一行**的复杂行内公式提升成行间 $$…$$。

    句子里夹着的公式一律保持 `$…$`：Typora / VSCode 的数学解析器只认「$$ 独占一行」
    的行间块，写在句子中间的 `则$$…$$，取…` 会整段退化成源码（这是线上反馈的坑）。
    """
    if "$" not in text:
        return text
    out: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        match = WHOLE_LINE_MATH.match(stripped)
        if match and _wants_display(match.group(1), threshold):
            out.extend(["$$", match.group(1).strip(), "$$"])
        else:
            out.append(line)
    return "\n".join(out)


IMG_MD = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
BARE_URL = re.compile(r"^(https?://\S+\.(?:png|jpg|jpeg|gif|webp|bmp)(?:\?\S*)?)$", re.I)
LATEX_DOLLAR = re.compile(r"\$([^$]{1,120})\$")


def split_images(markdown: str) -> tuple[str, List[str]]:
    """把 Markdown 里的图片语法抽出来，正文留下 ``[[img:N]]`` 占位。"""
    urls: List[str] = []

    def _sub(match: re.Match) -> str:
        urls.append(match.group(2))
        return f"[[img:{len(urls) - 1}]]"

    return IMG_MD.sub(_sub, markdown), urls


def text_only(html_or_text: str) -> str:
    """粗粒度取纯文本（用于生成标题、摘要）。"""
    if not html_or_text:
        return ""
    if "<" not in html_or_text:
        return html_or_text.strip()
    stripped = re.sub(r"<[^>]+>", " ", html_or_text)
    return MULTI_SPACE.sub(" ", unescape(stripped)).strip()
