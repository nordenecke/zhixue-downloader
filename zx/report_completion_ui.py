"""学情报告补全工作台（tkinter）。

阶段 2：把 ``report_workspace`` 的列表体检、人工补录、照片内嵌与补丁管理接到
主界面。此模块只负责交互与展示；所有规则（字段白名单、哈希、补丁校验、合并
优先级、照片大小与格式）仍由 ``report_patches`` / ``report_workspace`` 统一裁决。

界面分成两页：

* **报告体检与补录**：跨考试/作业列表 → 筛选 → 按需读取平台详情 → 逐题对照
  原始字段与最终字段 → 人工填写/上传照片 → 预览 → 保存为独立补丁。
* **补丁管理**：已应用、被平台更新满足、冲突、孤立、停用、无效与待体检；
  支持恢复/停用归档、编辑新修订、导入与导出便携包。
"""

from __future__ import annotations

import base64
import copy
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import report_patches as rp
from . import report_search as rs
from . import report_search_ui as rsui
from . import report_workspace as ws

FONT = ("Microsoft YaHei UI", 9)
FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 11, "bold")
FIELDS: Tuple[str, ...] = tuple(rp.FIELDS)
CONTENT_FIELDS = tuple(rp.CONTENT_FIELDS)
FIELD_LABELS = dict(rp.FIELD_LABELS)

STATE_TEXT = {
    "complete": "平台已提供",
    "missing": "平台缺失",
    "default_only": "平台仅有默认值",
    "unavailable": "图片下载失败，补丁未能落地",
}
SHORT_STATE = {
    "complete": "平台",
    "missing": "缺",
    "default_only": "默认",
    "unavailable": "失败",
}
DATE_RANGES = ["全部", "近 7 天", "近 30 天", "近 90 天", "近 1 年"]
GAP_VALUES = ["全部"] + [FIELD_LABELS[f] for f in FIELDS] + [ws.NO_GAP]
STATUS_VALUES = ["全部"] + list(dict.fromkeys(ws.STATUS_LABELS.values()))
PATCH_TAG_COLORS = {
    "applied": "#0b7a53",
    "partial": "#9a6b00",
    "superseded": "#64748b",
    "disabled": "#64748b",
    "conflict": "#b42318",
    "invalid": "#b42318",
    "orphan": "#b42318",
    "unchecked": "#334155",
}


def _indent(value: str, prefix: str = "    ") -> str:
    text = str(value or "").rstrip()
    if not text:
        return prefix + "（空）"
    return "\n".join(prefix + line if line else "" for line in text.splitlines())


def content_display(value: Any, field: str) -> str:
    """把原始/最终字段转成供人阅读的文本（不改变数据）。"""
    if field == "knowledge_points":
        if not isinstance(value, list):
            return "（空）"
        names = [str(item.get("name") or "").strip() for item in value if isinstance(item, Mapping)]
        names = [name for name in names if name]
        return "、".join(names) if names else "（空）"
    if not isinstance(value, Mapping):
        return "（空）"
    markdown = str(value.get("markdown") or "").strip()
    text = str(value.get("text") or "").strip()
    body = markdown or text
    images = [str(u) for u in value.get("images") or [] if str(u).strip()]
    shown = [u for u in images if u not in body]
    if shown:
        body = (body + "\n" if body else "") + "\n".join(f"[附带图片] {u}" for u in shown)
    return body or "（空）"


def describe_question(
    question: Mapping[str, Any],
    *,
    show_status: bool = True,
    patch_lookup: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None,
) -> str:
    """逐字段并列展示平台原始值与最终生效值、来源、完整度和补丁状态。"""
    effective = question.get("effective") or {}
    original = question.get("original") or {}
    provenance = question.get("provenance") or {}
    completeness = question.get("completeness") or {}
    platform_states = completeness.get("platform") or {}
    effective_states = completeness.get("effective") or {}
    lines: List[str] = []
    if show_status:
        title = f"第 {question.get('index', '?')} 题"
        if question.get("number") not in (None, ""):
            title += f" · 题号 {question.get('number')}"
        if question.get("question_type"):
            title += f" · {question.get('question_type')}"
        lines += [title, ""]
        bits: List[str] = []
        if question.get("status_label"):
            bits.append(f"作答状态：{question.get('status_label')}")
        score = question.get("score") or {}
        if score.get("student") is not None or score.get("standard") is not None:
            def _num(value: Any) -> str:
                if isinstance(value, float) and value.is_integer():
                    return str(int(value))
                return "—" if value is None else str(value)
            bits.append(f"得分：{_num(score.get('student'))} / {_num(score.get('standard'))}")
        if bits:
            lines += ["　｜　".join(bits), ""]
    for field in FIELDS:
        label = FIELD_LABELS[field]
        p_state = platform_states.get(field, "missing")
        e_state = effective_states.get(field, "missing")
        prov = provenance.get(field) or {}
        source_tag = rp.provenance_label(prov) or "平台原始"
        lines += [f"【{label}】", ""]
        lines.append(f"  平台原始（{STATE_TEXT.get(p_state, p_state)}）：")
        lines.append(_indent(content_display(original.get(field), field), "      "))
        lines.append("")
        if e_state == "unavailable":
            lines.append(f"  最终生效（{source_tag}；{STATE_TEXT['unavailable']}）：")
            lines.append(_indent(content_display(effective.get(field), field), "      "))
        else:
            lines.append(f"  最终生效（{source_tag}；{STATE_TEXT.get(e_state, e_state)}）：")
            lines.append(_indent(content_display(effective.get(field), field), "      "))
        lines.append("")
    statuses = question.get("patch_status") or []
    if statuses:
        lines.append("补丁操作记录：")
        for row in statuses:
            field = FIELD_LABELS.get(str(row.get("field")), str(row.get("field")))
            result = ws.RESULT_LABELS.get(str(row.get("result")), str(row.get("result")))
            note = str(row.get("message") or "").strip()
            lines.append(
                f"  · {field}：{result}　补丁 {str(row.get('patch_id') or '')[:8]} 修订 {row.get('revision', '?')}"
                + (f"　{note}" if note else "")
            )
            if row.get("result") in ws.CONFLICT_RESULTS and patch_lookup is not None:
                raw_patch = patch_lookup(str(row.get("patch_id") or ""))
                if isinstance(raw_patch, Mapping):
                    op = next(
                        (
                            item for item in raw_patch.get("operations") or []
                            if isinstance(item, Mapping)
                            and (
                                str(item.get("op_id") or "") == str(row.get("op_id") or "")
                                or str(item.get("field") or "") == str(row.get("field") or "")
                            )
                        ),
                        None,
                    )
                    if op is not None:
                        lines.append("      被拒绝的补丁值（未生效）：")
                        lines.append(_indent(content_display(op.get("value"), str(row.get("field") or "")), "        "))
            if row.get("base_sha256") or row.get("current_sha256"):
                old_hash = str(row.get("base_sha256") or "—")
                new_hash = str(row.get("current_sha256") or "—")
                lines.append(f"      旧基准哈希：{old_hash}")
                lines.append(f"      当前平台原始哈希：{new_hash}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _set_text(widget: tk.Text, text: str) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", text)
    widget.configure(state="disabled")


def _scrolled_text(parent: Any, *, height: int = 10) -> Tuple[ttk.Frame, tk.Text]:
    holder = ttk.Frame(parent)
    widget = tk.Text(
        holder, height=height, wrap="word", font=FONT, relief="solid", borderwidth=1,
        padx=8, pady=6, background="#fbfdff", foreground="#17212b",
    )
    bar = ttk.Scrollbar(holder, orient="vertical", command=widget.yview)
    widget.configure(yscrollcommand=bar.set, state="disabled")
    widget.pack(side="left", fill="both", expand=True)
    bar.pack(side="right", fill="y")
    return holder, widget


class ManualEntryDialog(tk.Toplevel):
    """人工补录 / 修正一份题目的一个或多个字段；保存成独立人工补丁。"""

    def __init__(
        self,
        parent: tk.Misc,
        workspace: ws.ReportWorkspace,
        report: Mapping[str, Any],
        question: Mapping[str, Any],
        existing: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.workspace = workspace
        self.report = copy.deepcopy(dict(report))
        self.question = copy.deepcopy(dict(question))
        self.existing = copy.deepcopy(dict(existing)) if existing else None
        self.saved_patch: Optional[Dict[str, Any]] = None
        self._photos: Dict[str, List[Dict[str, Any]]] = {field: [] for field in CONTENT_FIELDS}
        self._boxes: Dict[str, tk.Listbox] = {}
        self._widgets: Dict[str, tk.Text] = {}
        self._override_vars: Dict[str, tk.BooleanVar] = {}
        self._existing_ops: Dict[str, Mapping[str, Any]] = {}
        if self.existing:
            for op in self.existing.get("operations") or []:
                if isinstance(op, Mapping) and op.get("field") in FIELDS:
                    self._existing_ops.setdefault(str(op.get("field")), op)

        self.title("人工补录 / 修正题目")
        self.transient(parent.winfo_toplevel() if hasattr(parent, "winfo_toplevel") else parent)
        height = min(900, max(650, int(self.winfo_screenheight()) - 100))
        width = min(1060, max(780, int(self.winfo_screenwidth()) - 120))
        self.geometry(f"{width}x{height}")
        self.minsize(760, 620)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self._build()

    def _field_state(self, field: str) -> Tuple[str, str]:
        states = (self.question.get("completeness") or {}).get("platform") or {}
        return str(states.get(field) or "missing"), str(FIELD_LABELS[field])

    @staticmethod
    def _strip_embedded_refs(markdown: str, filenames: Sequence[str]) -> str:
        out = markdown or ""
        for name in filenames:
            if not name:
                continue
            out = re.sub(r"!\[[^\]]*\]\(" + re.escape(name) + r"\)\s*", "", out)
        return out.strip()

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        title = "编辑已有补丁的新修订" if self.existing else "新增人工补录"
        ttk.Label(outer, text=title, style="CompleteTitle.TLabel").pack(anchor="w")
        report_title = str(
            self.report.get("examName")
            or (self.report.get("homework") or {}).get("homeworkName")
            or ws.report_id_of(self.report)
        )
        ttk.Label(
            outer,
            text=f"{report_title}　｜　第 {self.question.get('index', '?')} 题 · 题号 {self.question.get('number') or '—'}",
            style="CompleteHint.TLabel",
            wraplength=980,
        ).pack(anchor="w", pady=(2, 6))
        hint = (
            "平台原始缺漏默认用「补录（fill_missing）」；平台原本已完整时默认不覆盖。"
            "只有明确勾选「覆盖」才会生成 override，并绑定本次平台原始哈希。保存会写新补丁或新修订，不改报告。"
        )
        if self.existing:
            hint += "若平台原文已更新，核对后保存会把覆盖基准更新为本次最新原文；也可取消勾选改为补缺或移除该字段。"
        ttk.Label(outer, text=hint, style="CompleteHint.TLabel", wraplength=980).pack(anchor="w", pady=(0, 8))

        self._form = ttk.Frame(outer)
        self._form.pack(fill="both", expand=True)
        prov = self.question.get("provenance") or {}
        for field in FIELDS:
            platform_state, label = self._field_state(field)
            op = self._existing_ops.get(field)
            value = (op or {}).get("value")
            text_value = ""
            if field == "knowledge_points":
                if isinstance(value, list):
                    text_value = "、".join(str(item.get("name") or "") for item in value if isinstance(item, Mapping))
            elif isinstance(value, Mapping):
                text_value = str(value.get("markdown") or value.get("text") or "")
            photos: List[Dict[str, Any]] = []
            if field != "knowledge_points" and isinstance(value, Mapping):
                filenames = []
                for image in value.get("images") or []:
                    if not isinstance(image, Mapping):
                        continue
                    filename = str(image.get("filename") or "")
                    filenames.append(filename)
                    try:
                        raw = base64.b64decode(str(image.get("data_base64") or ""), validate=True)
                    except (ValueError, TypeError):
                        raw = b""
                    if raw:
                        photos.append({"display": f"{filename}（已有内嵌照片）", "data": raw})
                text_value = self._strip_embedded_refs(text_value, filenames)
                self._photos[field] = photos

            box = ttk.LabelFrame(self._form, text=f" {label} ", padding=(8, 4))
            box.pack(fill="x", pady=3)
            info = f"平台原始：{STATE_TEXT.get(platform_state, platform_state)}"
            if op:
                origin = "人工确认覆盖（override）" if op.get("mode") == "override" else "人工补录（fill_missing）"
                info += f"　｜　已有补丁：{origin} · 修订 {self.existing.get('revision') if self.existing else '?'}"
            else:
                cur = prov.get(field) or {}
                if cur.get("origin") == "patch":
                    info += f"　｜　当前生效：{rp.provenance_label(cur)}"
            ttk.Label(box, text=info, style="CompleteHint.TLabel").pack(anchor="w")

            widget = tk.Text(box, height=2 if field != "knowledge_points" else 1, wrap="word", font=FONT,
                             relief="solid", borderwidth=1, padx=5, pady=3)
            widget.insert("1.0", text_value)
            widget.pack(fill="x", pady=(2, 2))
            self._widgets[field] = widget
            override = tk.BooleanVar(value=bool(op and op.get("mode") == "override"))
            self._override_vars[field] = override
            controls = ttk.Frame(box)
            controls.pack(fill="x")
            ttk.Checkbutton(
                controls, text="覆盖平台原始内容（显式 override）", variable=override,
            ).pack(side="left")
            if field != "knowledge_points":
                ttk.Button(controls, text="添加照片…", command=lambda f=field: self._add_photos(f)).pack(side="left", padx=(8, 2))
                ttk.Button(controls, text="移除所选照片", command=lambda f=field: self._remove_photo(f)).pack(side="left", padx=2)
                info_var = tk.StringVar()
                self.__dict__[f"_photo_info_{field}"] = info_var
                ttk.Label(controls, textvariable=info_var, style="CompleteHint.TLabel").pack(side="left", padx=(8, 0))
                listbox = tk.Listbox(box, height=2, font=FONT, activestyle="none", exportselection=False)
                listbox.pack(fill="x", pady=(2, 0))
                self._boxes[field] = listbox
                self._sync_photo_box(field)
            elif field == "knowledge_points":
                ttk.Label(controls, text="多个知识点用顿号、逗号或分号分隔", style="CompleteHint.TLabel").pack(side="right")

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(8, 0))
        ttk.Button(footer, text="预览最终效果", command=self._preview).pack(side="left")
        ttk.Button(footer, text="保存补丁", style="Accent.TButton", command=self._save).pack(side="left", padx=6)
        ttk.Button(footer, text="取消", command=self.destroy).pack(side="left")
        ttk.Label(
            footer, text="照片只保存在你确认保存的补丁 JSON 内（Base64 + SHA-256），不会上传。",
            style="CompleteHint.TLabel",
        ).pack(side="right")

    def _sync_photo_box(self, field: str) -> None:
        box = self._boxes.get(field)
        if box is None:
            return
        box.delete(0, "end")
        for item in self._photos[field]:
            box.insert("end", item["display"])
        var = self.__dict__.get(f"_photo_info_{field}")
        if var is not None:
            count = len(self._photos[field])
            total = sum(len(item["data"]) for item in self._photos[field])
            var.set(f"已选 {count} 张 · {total / 1024:.0f} KB" if count else "未添加照片")

    def _add_photos(self, field: str) -> None:
        paths = filedialog.askopenfilenames(
            parent=self, title=f"为「{FIELD_LABELS[field]}」添加清晰照片",
            filetypes=[("图片", "*.jpg *.jpeg *.png *.gif *.webp *.bmp"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        added = 0
        for raw_path in paths:
            path = Path(raw_path)
            try:
                size = path.stat().st_size
                if size > rp.MAX_IMAGE_BYTES:
                    raise rp.PatchValidationError([
                        f"{FIELD_LABELS[field]} 的照片「{path.name}」超过 {rp.MAX_IMAGE_BYTES // 1024 // 1024} MiB 上限"
                    ])
                data = path.read_bytes()
                # 复用同一套内容识别；哈希由构造补丁时重新计算。
                ws.photo_image_payload(data, field=field, index=len(self._photos[field]) + 1)
            except (OSError, rp.PatchValidationError) as exc:
                messagebox.showerror("照片无法添加", str(exc), parent=self)
                continue
            self._photos[field].append({"display": path.name, "data": data})
            added += 1
        if added:
            self._sync_photo_box(field)

    def _remove_photo(self, field: str) -> None:
        box = self._boxes.get(field)
        if box is None:
            return
        indexes = list(box.curselection())
        if not indexes:
            messagebox.showinfo("移除照片", "请先在下面的列表里选中要移除的照片。", parent=self)
            return
        for index in reversed(indexes):
            if 0 <= index < len(self._photos[field]):
                del self._photos[field][index]
        self._sync_photo_box(field)

    def _collect_entries(self) -> Dict[str, Dict[str, Any]]:
        entries: Dict[str, Dict[str, Any]] = {}
        for field in FIELDS:
            raw = self._widgets[field].get("1.0", "end-1c").strip()
            override = bool(self._override_vars[field].get())
            if field == "knowledge_points":
                if raw:
                    entries[field] = {"names": raw, "override": override}
                continue
            photos = [item["data"] for item in self._photos[field]]
            if raw or photos:
                entries[field] = {"markdown": raw, "override": override, "images": photos}
        return entries

    def _build_draft(self) -> Dict[str, Any]:
        entries = self._collect_entries()
        return ws.build_manual_patch(
            self.report, self.question, entries, existing=self.existing,
        )

    def _preview(self) -> None:
        try:
            patch = self._build_draft()
            draft = copy.deepcopy(patch)
            draft["enabled"] = True
            merged = ws.preview_patch(self.report, draft)
        except rp.PatchValidationError as exc:
            messagebox.showerror("补丁校验失败", "\n".join(f"• {item}" for item in exc.errors), parent=self)
            return
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("无法预览", str(exc), parent=self)
            return
        target_qid = str(self.question.get("question_id") or "")
        new_q = next(
            (q for q in merged.get("questions") or [] if str(q.get("question_id") or "") == target_qid),
            None,
        )
        if new_q is None:
            messagebox.showerror("无法预览", "草稿合并后找不到本题。", parent=self)
            return
        text = (
            "预览只把当前草稿单独合并到平台原始报告，不会保存；保存后还会与补丁库里其他启用补丁一起按规则合并。\n\n"
            + describe_question(new_q)
        )
        PreviewDialog(self, "最终效果预览", text)

    def _save(self) -> None:
        try:
            patch = self._build_draft()
            self.workspace.store.import_patch(patch)
        except rp.PatchValidationError as exc:
            messagebox.showerror("补丁校验失败", "\n".join(f"• {item}" for item in exc.errors), parent=self)
            return
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存补丁失败", str(exc), parent=self)
            return
        self.saved_patch = patch
        self.destroy()


class PreviewDialog(tk.Toplevel):
    """只读文本预览窗口（补录最终效果 / 补丁内容）。"""

    def __init__(self, parent: tk.Misc, title: str, text: str) -> None:
        super().__init__(parent)
        self.title(title)
        self.transient(parent.winfo_toplevel() if hasattr(parent, "winfo_toplevel") else parent)
        width = min(980, max(720, int(self.winfo_screenwidth()) - 160))
        height = min(780, max(480, int(self.winfo_screenheight()) - 160))
        self.geometry(f"{width}x{height}")
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=title, style="CompleteTitle.TLabel").pack(anchor="w", pady=(0, 6))
        holder, widget = _scrolled_text(outer, height=24)
        holder.pack(fill="both", expand=True)
        _set_text(widget, text)
        foot = ttk.Frame(outer)
        foot.pack(fill="x", pady=(8, 0))
        ttk.Button(foot, text="关闭", command=self.destroy).pack(side="right")


class ReportCompletionFrame(ttk.Frame):
    """嵌入主 Notebook 的两页式补全工作台。"""

    def __init__(
        self,
        parent: tk.Misc,
        config_data: Any,
        *,
        workspace: Optional[ws.ReportWorkspace] = None,
        live_provider: Optional[Callable[[], Sequence[Mapping[str, Any]]]] = None,
        provider_store: Optional[rs.ProviderStore] = None,
    ) -> None:
        super().__init__(parent, padding=8)
        self.config_data = config_data
        self.live_provider = live_provider
        if workspace is not None:
            self.workspace = workspace
        else:
            raw_dir = str(config_data.get("output_dir") or "").strip() if hasattr(config_data, "get") else ""
            output_dir = Path(raw_dir).expanduser() if raw_dir else getattr(config_data, "output_dir", Path("output"))
            self.workspace = ws.ReportWorkspace(output_dir)
        self.provider_store = provider_store or rs.ProviderStore()
        self.live_items: List[Dict[str, Any]] = []
        self._live_keys: set = set()
        self.entries: List[Dict[str, Any]] = []
        self.visible_entries: List[Dict[str, Any]] = []
        self.audits: Dict[str, Dict[str, Any]] = {}
        self._entry_by_iid: Dict[str, Dict[str, Any]] = {}
        self._entry_by_key: Dict[str, Dict[str, Any]] = {}
        self.current_key = ""
        self.current_entry: Optional[Dict[str, Any]] = None
        self.current_merged: Optional[Dict[str, Any]] = None
        self._questions: List[Dict[str, Any]] = []
        self._question_by_iid: Dict[str, Dict[str, Any]] = {}
        self._patch_by_iid: Dict[str, Dict[str, Any]] = {}
        self._patch_rows: List[Dict[str, Any]] = []
        self._selected_patch_id = ""
        self._busy = False
        self._queue: "queue.Queue[Tuple[Any, ...]]" = queue.Queue()
        self._alive = True
        self._poll_after_id: Optional[str] = None
        self._configure_styles()
        self._build()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._poll_after_id = self.after(120, self._poll)
        self.refresh()

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.configure("CompleteTitle.TLabel", font=FONT_TITLE)
        style.configure("CompleteHint.TLabel", font=FONT, foreground="#52606d")
        style.configure("CompleteSection.TLabel", font=FONT_BOLD, foreground="#0f5f57")
        try:
            style.configure("Accent.TButton", font=FONT_BOLD)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ 界面
    def _build(self) -> None:
        self._tabs = ttk.Notebook(self)
        self._tabs.pack(fill="both", expand=True)
        self.report_page = ttk.Frame(self._tabs, padding=8)
        self.patch_page = ttk.Frame(self._tabs, padding=8)
        self._tabs.add(self.report_page, text="  报告体检与人工补录  ")
        self._tabs.add(self.patch_page, text="  补丁管理  ")
        self._build_report_page()
        self._build_patch_page()

    def _build_report_page(self) -> None:
        page = self.report_page
        ttk.Label(page, text="全部学情报告 · 缺漏体检与补全", style="CompleteTitle.TLabel").pack(anchor="w")
        ttk.Label(
            page,
            text="平台原始值只读保留；人工补录写入独立补丁。未体检的在线记录不会显示成无缺漏，需点「读取/更新平台详情」。",
            style="CompleteHint.TLabel",
        ).pack(anchor="w", pady=(1, 5))

        actions = ttk.Frame(page)
        actions.pack(fill="x", pady=(0, 3))
        self.online_years_var = tk.StringVar(value="近 1 学年")
        ttk.Label(actions, text="在线范围").pack(side="left")
        ttk.Combobox(
            actions, textvariable=self.online_years_var, width=9, state="readonly",
            values=["近 1 学年", "近 2 学年", "近 3 学年"],
        ).pack(side="left", padx=(3, 6))
        self.btn_online = ttk.Button(actions, text="加载在线列表", command=self._load_online)
        self.btn_online.pack(side="left")
        self.btn_provider_config = ttk.Button(actions, text="OCR / 搜题服务配置…", command=self._open_provider_config)
        self.btn_provider_config.pack(side="left", padx=(0, 4))
        ttk.Button(actions, text="刷新本地 / 缓存 / 补丁", command=self.refresh).pack(side="left", padx=4)
        self.btn_audit = ttk.Button(actions, text="读取 / 更新平台详情", command=self._audit_selected)
        self.btn_audit.pack(side="left", padx=4)
        ttk.Button(actions, text="体检当前筛选（本地）", command=self._audit_visible_local).pack(side="left", padx=4)
        ttk.Button(actions, text="打开导出目录", command=lambda: self._open_folder(self.workspace.output_dir)).pack(
            side="left", padx=4
        )
        self.auto_audit_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(actions, text="本地已导出自动体检", variable=self.auto_audit_var).pack(side="right")
        ttk.Button(actions, text="查看所选体检报告", command=self._show_selected_preview).pack(side="right", padx=4)

        filters = ttk.Frame(page)
        filters.pack(fill="x", pady=(0, 5))
        self.filter_vars: Dict[str, tk.StringVar] = {}
        self._filter_combos: Dict[str, ttk.Combobox] = {}
        def add_filter(key: str, label: str, values: Sequence[str], width: int) -> None:
            ttk.Label(filters, text=label).pack(side="left", padx=(0, 2))
            var = tk.StringVar(value=ws.FILTER_ALL)
            combo = ttk.Combobox(filters, textvariable=var, values=list(values), state="readonly", width=width)
            combo.pack(side="left", padx=(0, 6))
            combo.bind("<<ComboboxSelected>>", lambda _e: self._populate_report_list())
            self.filter_vars[key] = var
            self._filter_combos[key] = combo
        add_filter("kind", "类型", [ws.FILTER_ALL], 10)
        add_filter("subject", "学科", [ws.FILTER_ALL], 8)
        add_filter("date_range", "日期", DATE_RANGES, 8)
        add_filter("gap", "缺漏", GAP_VALUES, 10)
        add_filter("status", "状态", STATUS_VALUES, 12)
        ttk.Label(filters, text="关键词").pack(side="left", padx=(4, 2))
        self.report_keyword = tk.StringVar()
        kw = ttk.Entry(filters, textvariable=self.report_keyword, width=18)
        kw.pack(side="left")
        kw.bind("<KeyRelease>", lambda _e: self._populate_report_list())
        ttk.Button(filters, text="重置筛选", command=self._reset_filters).pack(side="left", padx=(6, 0))
        self.report_status_var = tk.StringVar(value="正在读取本地索引…")
        ttk.Label(page, textvariable=self.report_status_var, style="CompleteHint.TLabel").pack(anchor="w", pady=(0, 3))

        detail = ttk.Frame(page)
        detail.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Separator(page, orient="horizontal").pack(side="bottom", fill="x", pady=(5, 0))
        self._build_detail_pane(detail)

        tree_box = ttk.Frame(page)
        tree_box.pack(fill="both", expand=True)
        columns = ("date", "kind", "subject", "name", "completion")
        self.report_tree = ttk.Treeview(tree_box, columns=columns, show="headings", selectmode="browse", height=10)
        headings = {
            "date": ("时间", 130, "w"), "kind": ("类型", 90, "center"), "subject": ("学科", 82, "center"),
            "name": ("报告", 520, "w"), "completion": ("体检 / 补全状态", 230, "w"),
        }
        for name, (text, width, anchor) in headings.items():
            self.report_tree.heading(name, text=text)
            self.report_tree.column(name, width=width, minwidth=56, anchor=anchor, stretch=name == "name")
        self.report_tree.tag_configure("unchecked", foreground="#52606d")
        self.report_tree.tag_configure("completed", foreground="#0b7a53")
        self.report_tree.tag_configure("complete", foreground="#0b7a53")
        self.report_tree.tag_configure("partial", foreground="#9a6b00")
        self.report_tree.tag_configure("open", foreground="#9a4a00")
        self.report_tree.tag_configure("conflict", foreground="#b42318")
        self.report_tree.tag_configure("error", foreground="#b42318")
        ybar = ttk.Scrollbar(tree_box, orient="vertical", command=self.report_tree.yview)
        self.report_tree.configure(yscrollcommand=ybar.set)
        self.report_tree.pack(side="left", fill="both", expand=True)
        ybar.pack(side="right", fill="y")
        self.report_tree.bind("<<TreeviewSelect>>", self._on_report_select)
        self.report_tree.bind("<Double-1>", lambda _e: self._edit_question())

    def _build_detail_pane(self, detail: ttk.Frame) -> None:
        self.detail_summary_var = tk.StringVar(value="请选择一份报告。")
        ttk.Label(detail, textvariable=self.detail_summary_var, style="CompleteSection.TLabel", wraplength=1080).pack(
            anchor="w", pady=(0, 3)
        )
        bar = ttk.Frame(detail)
        bar.pack(fill="x", pady=(0, 3))
        ttk.Label(bar, text="逐题完整度：平台=原始已提供　默认=平台只有默认值　缺=平台未提供　已补=补丁生效　失败=补丁图片未能落地", style="CompleteHint.TLabel").pack(side="left")
        self.btn_edit_question = ttk.Button(bar, text="人工补录 / 修正所选题目", command=self._edit_question, state="disabled")
        self.btn_edit_question.pack(side="right", padx=(0, 4))
        self.btn_search_question = ttk.Button(
            bar, text="OCR / 拍照搜题…", command=self._open_search_dialog, state="disabled",
        )
        self.btn_search_question.pack(side="right", padx=(0, 4))
        qcols = ("number", "type", "status") + FIELDS
        qhead = {
            "number": ("题号", 82, "center"), "type": ("题型", 110, "w"), "status": ("作答", 68, "center"),
            **{f: (FIELD_LABELS[f], 74, "center") for f in FIELDS},
        }
        qbox = ttk.Frame(detail)
        qbox.pack(fill="x")
        self.question_tree = ttk.Treeview(qbox, columns=qcols, show="headings", selectmode="browse", height=4)
        for name, (text, width, anchor) in qhead.items():
            self.question_tree.heading(name, text=text)
            self.question_tree.column(name, width=width, minwidth=55, anchor=anchor, stretch=name == "type")
        qy = ttk.Scrollbar(qbox, orient="vertical", command=self.question_tree.yview)
        self.question_tree.configure(yscrollcommand=qy.set)
        self.question_tree.pack(side="left", fill="x", expand=True)
        qy.pack(side="right", fill="y")
        self.question_tree.bind("<<TreeviewSelect>>", self._on_question_select)
        self.question_tree.bind("<Double-1>", lambda _e: self._edit_question())
        self.question_tree.tag_configure("patched", foreground="#0b7a53")
        self.question_tree.tag_configure("conflict", foreground="#b42318")
        holder, self.preview_text = _scrolled_text(detail, height=9)
        holder.pack(fill="both", expand=True, pady=(4, 0))
        _set_text(self.preview_text, "这里显示所选题目的平台原始值、最终生效值、来源与冲突。\n未体检报告不会显示成无缺漏；请先点上方「读取 / 更新平台详情」。\n")

    def _build_patch_page(self) -> None:
        page = self.patch_page
        ttk.Label(page, text="补丁管理 · 独立、可追踪、可迁移", style="CompleteTitle.TLabel").pack(anchor="w")
        ttk.Label(
            page,
            text="补丁库与导出目录分离；停用会移入 archive/ 可恢复。状态依据最近一次体检的缓存报告计算，不联网。",
            style="CompleteHint.TLabel",
        ).pack(anchor="w", pady=(1, 6))
        tools = ttk.Frame(page)
        tools.pack(fill="x", pady=(0, 5))
        ttk.Button(tools, text="刷新补丁库", command=self.refresh).pack(side="left")
        ttk.Button(tools, text="导入补丁 / 便携包…", command=self._import_patches).pack(side="left", padx=4)
        ttk.Button(tools, text="导出全部启用补丁…", command=lambda: self._export_patches(False)).pack(side="left", padx=4)
        self.btn_export_selected = ttk.Button(tools, text="导出选中…", command=lambda: self._export_patches(True), state="disabled")
        self.btn_export_selected.pack(side="left", padx=4)
        ttk.Button(tools, text="打开补丁库目录", command=lambda: self._open_folder(self.workspace.store.root)).pack(side="left", padx=4)
        self.patch_status_var = tk.StringVar(value="")
        ttk.Label(page, textvariable=self.patch_status_var, style="CompleteHint.TLabel").pack(anchor="w", pady=(0, 3))

        foot = ttk.Frame(page)
        foot.pack(side="bottom", fill="x", pady=(6, 0))
        self.btn_edit_patch = ttk.Button(foot, text="编辑为新修订", command=self._edit_selected_patch, state="disabled")
        self.btn_edit_patch.pack(side="left")
        self.btn_disable_patch = ttk.Button(foot, text="停用并归档", command=lambda: self._toggle_selected_patch(False), state="disabled")
        self.btn_disable_patch.pack(side="left", padx=4)
        self.btn_enable_patch = ttk.Button(foot, text="恢复启用", command=lambda: self._toggle_selected_patch(True), state="disabled")
        self.btn_enable_patch.pack(side="left", padx=4)
        ttk.Label(foot, text="停用不会删除文件；选中一行可在下方查看补丁详情。", style="CompleteHint.TLabel").pack(side="right")

        holder, self.patch_detail_text = _scrolled_text(page, height=11)
        holder.pack(side="bottom", fill="x", pady=(4, 0))
        _set_text(self.patch_detail_text, "选择补丁查看详情。损坏文件会列出具体错误；不会显示为已应用。\n")
        tree_box = ttk.Frame(page)
        tree_box.pack(fill="both", expand=True)
        cols = ("status", "title", "number", "patch_id", "rev", "updated", "detail")
        heads = {
            "status": ("状态", 145, "w"), "title": ("报告", 250, "w"), "number": ("题号", 70, "center"),
            "patch_id": ("补丁 ID", 115, "w"), "rev": ("修订", 48, "center"), "updated": ("更新时间", 138, "w"),
            "detail": ("说明", 360, "w"),
        }
        self.patch_tree = ttk.Treeview(tree_box, columns=cols, show="headings", selectmode="browse")
        for name, (text, width, anchor) in heads.items():
            self.patch_tree.heading(name, text=text)
            self.patch_tree.column(name, width=width, minwidth=42, anchor=anchor, stretch=name in ("detail", "title"))
        for code, color in PATCH_TAG_COLORS.items():
            self.patch_tree.tag_configure(code, foreground=color)
        bar = ttk.Scrollbar(tree_box, orient="vertical", command=self.patch_tree.yview)
        self.patch_tree.configure(yscrollcommand=bar.set)
        self.patch_tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.patch_tree.bind("<<TreeviewSelect>>", self._on_patch_select)

    # ------------------------------------------------------------------ 目录/筛选
    def _reset_filters(self) -> None:
        for var in self.filter_vars.values():
            var.set(ws.FILTER_ALL)
        self.report_keyword.set("")
        self._populate_report_list()

    def _on_destroy(self, event: Any) -> None:
        if event.widget is self:
            self._alive = False
            if self._poll_after_id:
                try:
                    self.after_cancel(self._poll_after_id)
                except tk.TclError:
                    pass
                self._poll_after_id = None

    def _poll(self) -> None:
        if not self._alive:
            return
        self._poll_after_id = None
        try:
            while True:
                try:
                    message = self._queue.get_nowait()
                except queue.Empty:
                    break
                kind, *payload = message
                if kind == "log":
                    self.report_status_var.set(str(payload[0]))
                elif kind == "online_list":
                    items = payload[0]
                    self._busy = False
                    self.btn_online.configure(state="normal")
                    self.live_items = [dict(item) for item in items]
                    self.refresh()
                    self.report_status_var.set(f"在线列表已加载：{len(items)} 条；未体检项请选择后读取详情。")
                elif kind == "report_done":
                    key, report = payload
                    self._busy = False
                    self.btn_audit.configure(state="normal")
                    try:
                        self.workspace.cache_report(report)
                    except Exception as exc:  # noqa: BLE001
                        self._busy = False
                        messagebox.showerror("缓存体检结果失败", str(exc), parent=self)
                        continue
                    self.refresh(keep_key=key)
                    self.report_status_var.set("平台详情已读取并完成体检；上表显示原始与补全后的状态。")
                elif kind == "error":
                    self._busy = False
                    self.btn_online.configure(state="normal")
                    self.btn_audit.configure(state="normal")
                    self.report_status_var.set("操作失败：" + str(payload[0]))
                    messagebox.showerror("操作失败", str(payload[0]), parent=self)
            if self._alive:
                self._poll_after_id = self.after(120, self._poll)
        except tk.TclError:
            self._alive = False

    def _ingest_local_cache(self, audits: Dict[str, Dict[str, Any]]) -> int:
        """把本地已导出的原始报告读入体检缓存（不联网；已缓存的不覆盖）。"""
        if not self.auto_audit_var.get():
            return 0
        ingested = 0
        for entry in self.entries:
            path = entry.get("local_path")
            if not path or entry.get("key") in audits:
                continue
            try:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("report.json 顶层不是对象")
                self.workspace.cache_report(raw)
                ingested += 1
            except Exception as exc:  # noqa: BLE001
                # 保留未体检/失败说明，不用损坏的本地文件影响其他报告。
                entry["completion_code"] = "error"
                entry["completion_label"] = ws.STATUS_LABELS["error"]
                entry["completion_detail"] = f"本地报告读取失败：{exc}"
        return ingested

    def refresh(
        self,
        live_items: Optional[Sequence[Mapping[str, Any]]] = None,
        *,
        keep_key: Optional[str] = None,
        keep_patch: Optional[str] = None,
    ) -> None:
        """重新读取缓存与补丁库，重算所有已体检报告，并刷新两页。"""
        if live_items is not None:
            self.live_items = [dict(item) for item in live_items]
        if keep_key:
            self.current_key = keep_key
        if keep_patch:
            self._selected_patch_id = keep_patch
        try:
            self.audits = self.workspace.audit_map()
            self.entries = self.workspace.catalog(self.live_items, audits=self.audits)
            if self._ingest_local_cache(self.audits):
                self.audits = self.workspace.audit_map()
                self.entries = self.workspace.catalog(self.live_items, audits=self.audits)
        except Exception as exc:  # noqa: BLE001
            self.report_status_var.set(f"读取本地索引/补丁库失败：{exc}")
            self.entries = []
            self.audits = {}
        self._live_keys = {
            ws.report_key(ws.source_of(item), ws.report_id_of(item)) for item in self.live_items
        }
        self._entry_by_key = {entry["key"]: entry for entry in self.entries}
        self._sync_filter_options()
        self._populate_report_list(prefer_key=self.current_key)
        self._refresh_patch_list()

    def _sync_filter_options(self) -> None:
        kinds = [ws.FILTER_ALL] + sorted({entry.get("kind_label") or "" for entry in self.entries if entry.get("kind_label")})
        subjects = [ws.FILTER_ALL]
        for entry in self.entries:
            for subject in entry.get("subjects") or [entry.get("subject") or ""]:
                if subject and subject not in subjects:
                    subjects.append(subject)
        self._set_combo_values(self._filter_combos["kind"], kinds, self.filter_vars["kind"])
        self._set_combo_values(self._filter_combos["subject"], subjects, self.filter_vars["subject"])

    @staticmethod
    def _set_combo_values(combo: ttk.Combobox, values: Sequence[str], var: tk.StringVar) -> None:
        combo.configure(values=list(values))
        if var.get() not in values:
            var.set(values[0] if values else ws.FILTER_ALL)

    def _populate_report_list(self, prefer_key: str = "") -> None:
        if not hasattr(self, "report_tree"):
            return
        try:
            visible = ws.filter_catalog(
                self.entries,
                kind=self.filter_vars["kind"].get(),
                subject=self.filter_vars["subject"].get(),
                date_range=self.filter_vars["date_range"].get(),
                gap=self.filter_vars["gap"].get(),
                status=self.filter_vars["status"].get(),
                keyword=self.report_keyword.get(),
            )
        except Exception as exc:  # noqa: BLE001
            self.report_status_var.set(f"筛选失败：{exc}")
            return
        self.visible_entries = list(visible)
        self.report_tree.delete(*self.report_tree.get_children())
        self._entry_by_iid.clear()
        wanted = prefer_key or self.current_key
        chosen = ""
        for index, entry in enumerate(visible):
            iid = f"report_{index}"
            self._entry_by_iid[iid] = entry
            self.report_tree.insert("", "end", iid=iid, values=(
                str(entry.get("date_text") or "")[:16], entry.get("kind_label") or "",
                entry.get("subject") or "", entry.get("title") or "", entry.get("completion_label") or "未体检",
            ), tags=(entry.get("completion_code") or "unchecked",))
            if entry["key"] == wanted:
                chosen = iid
        audited = sum(1 for entry in self.entries if entry["key"] in self.audits)
        cache_errors = list(self.workspace.last_cache_errors)
        text = f"显示 {len(visible)} / {len(self.entries)} 份 · 已体检 {audited} 份 · 未体检 {len(self.entries) - audited} 份"
        if cache_errors:
            text += f" · 缓存损坏 {len(cache_errors)} 个"
        if self._busy:
            text += " · 后台读取中…"
        self.report_status_var.set(text)
        if chosen:
            self.report_tree.selection_set(chosen)
            self.report_tree.see(chosen)
            self._on_report_select()
        elif visible:
            first = self.report_tree.get_children()[0]
            self.report_tree.selection_set(first)
            self.report_tree.see(first)
            self._on_report_select()
        else:
            self.current_key = ""
            self.current_entry = None
            self.current_merged = None
            self._render_report_detail()

    # ------------------------------------------------------------------ 报告详情
    def _on_report_select(self, _event: Any = None) -> None:
        selected = self.report_tree.selection()
        if not selected:
            return
        entry = self._entry_by_iid.get(selected[0])
        if not entry:
            return
        if self.current_key != entry["key"]:
            self.current_key = entry["key"]
        self.current_entry = entry
        self._render_report_detail()

    def _render_report_detail(self) -> None:
        entry = self.current_entry
        self.question_tree.delete(*self.question_tree.get_children())
        self._question_by_iid.clear()
        self._questions = []
        self.current_merged = None
        self.current_raw = None
        self.btn_edit_question.configure(state="disabled")
        self.btn_search_question.configure(state="disabled")
        if not entry:
            self.detail_summary_var.set("请选择一份报告。")
            _set_text(self.preview_text, "尚未选择报告。\n")
            return
        audit = self.audits.get(entry["key"])
        head = f"{entry.get('title') or '（未命名）'}　｜　{entry.get('kind_label') or ''}　｜　{entry.get('subject') or ''}"
        if not audit:
            self.detail_summary_var.set(head + "　｜　未体检")
            msg = entry.get("completion_detail") or "尚未读取平台详情；未检查不等于无缺漏。"
            _set_text(self.preview_text, msg + "\n\n操作提示：\n• 「读取 / 更新平台详情」从当前登录态拉取平台详情（需要登录态）。\n• 本地已导出的报告在左侧点击后会自动体检；也可先导出报告。\n")
            return
        if audit.get("error") or not isinstance(audit.get("report"), Mapping):
            self.detail_summary_var.set(head + "　｜　体检失败")
            _set_text(self.preview_text, f"体检失败：{audit.get('error') or '没有可用报告'}\n")
            return
        merged = audit["report"]
        self.current_merged = merged
        self.current_raw = audit.get("raw_report") or merged
        summary = audit.get("summary") or {}
        cached = str(audit.get("cached_at") or "")
        text = f"{head}　｜　{summary.get('status_label') or entry.get('completion_label') or ''}"
        if cached:
            text += f"　｜　缓存时间 {cached[:19].replace('T', ' ')}"
        self.detail_summary_var.set(text)
        line2 = str(summary.get("detail") or "")
        if summary.get("conflict_count"):
            line2 += f"　｜　冲突/无效操作 {summary.get('conflict_count')} 项"
        if summary.get("superseded_count"):
            line2 += f"　｜　平台更新取代补缺 {summary.get('superseded_count')} 项"
        self._detail_line2 = line2
        self._questions = [q for q in merged.get("questions") or [] if isinstance(q, dict)]
        for index, question in enumerate(self._questions):
            iid = f"q_{index}"
            self._question_by_iid[iid] = question
            states_eff = (question.get("completeness") or {}).get("effective") or {}
            prov = question.get("provenance") or {}
            vals: List[str] = [str(question.get("number") or question.get("index") or ""), str(question.get("question_type") or ""), str(question.get("status_label") or "—")]
            for field in FIELDS:
                state = str(states_eff.get(field) or "missing")
                if state == "unavailable":
                    vals.append("失败")
                elif (prov.get(field) or {}).get("origin") == "patch":
                    vals.append("已补")
                else:
                    vals.append(SHORT_STATE.get(state, state))
            bad = any(str(row.get("result")) in ws.CONFLICT_RESULTS for row in question.get("patch_status") or [])
            tagged = any((prov.get(field) or {}).get("origin") == "patch" for field in FIELDS)
            self.question_tree.insert("", "end", iid=iid, values=vals, tags=("conflict",) if bad else (("patched",) if tagged else ()))
        if self._questions:
            first = self.question_tree.get_children()[0]
            self.question_tree.selection_set(first)
            self.question_tree.see(first)
            self._on_question_select()
            self.btn_edit_question.configure(state="normal")
            self.btn_search_question.configure(state="normal")
        else:
            self._show_no_questions(merged)

    def _show_no_questions(self, merged: Mapping[str, Any]) -> None:
        self.btn_edit_question.configure(state="disabled")
        self.btn_search_question.configure(state="disabled")
        info = getattr(self, "_detail_line2", "") or str((self.audits.get(self.current_key) or {}).get("summary", {}).get("detail") or "")
        body = info + "\n\n这份报告没有逐题明细，无法定位可补录的题目（例如平台尚未发布解析或只含整页扫描）。\n"
        issues = merged.get("patch_issues") or []
        if issues:
            body += "\n补丁问题：\n"
            for issue in issues:
                body += f"• 补丁 {str(issue.get('patch_id') or '')[:8]}：{issue.get('message') or issue.get('result')}\n"
        _set_text(self.preview_text, body)

    def _on_question_select(self, _event: Any = None) -> None:
        selected = self.question_tree.selection()
        if not selected:
            return
        q = self._question_by_iid.get(selected[0])
        if q is None:
            return
        info = getattr(self, "_detail_line2", "")
        text = (info + "\n\n" if info else "") + describe_question(q, patch_lookup=self._lookup_patch)
        issues = (self.current_merged or {}).get("patch_issues") or []
        if issues:
            text += "\n报告级补丁问题：\n" + "\n".join(
                f"• 补丁 {str(i.get('patch_id') or '')[:8]}：{i.get('message') or i.get('result')}" for i in issues
            ) + "\n"
        _set_text(self.preview_text, text)

    def _selected_question(self) -> Optional[Dict[str, Any]]:
        selected = self.question_tree.selection()
        if not selected:
            return None
        return self._question_by_iid.get(selected[0])

    def _patch_for_question(self, question: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        prov = question.get("provenance") or {}
        for field in FIELDS:
            info = prov.get(field) or {}
            if info.get("origin") == "patch" and info.get("patch_id"):
                row = self.workspace.store.get(str(info["patch_id"]))
                patch = (row or {}).get("patch")
                if isinstance(patch, Mapping):
                    return dict(patch)
        # 平台更新导致旧覆盖冲突、或多补丁争用字段时，生效来源仍是平台；
        # 仍要能找到被拒绝的原补丁，方便在表单中核对旧值并显式保存为新修订。
        for status in reversed(question.get("patch_status") or []):
            if not isinstance(status, Mapping) or status.get("result") not in ws.CONFLICT_RESULTS:
                continue
            patch = self._lookup_patch(str(status.get("patch_id") or ""))
            if patch:
                return dict(patch)
        return None

    def _lookup_patch(self, patch_id: str) -> Optional[Dict[str, Any]]:
        if not patch_id:
            return None
        try:
            row = self.workspace.store.get(patch_id)
        except Exception:  # noqa: BLE001 - 仅用于详情展示，不因坏补丁中断体检
            return None
        patch = (row or {}).get("patch")
        return dict(patch) if isinstance(patch, Mapping) else None

    def _show_selected_preview(self) -> None:
        if not self.current_entry:
            messagebox.showinfo("查看体检报告", "请先选择一份报告。", parent=self)
            return
        if not self.current_merged:
            messagebox.showinfo("查看体检报告", "这份报告尚未体检或体检失败，请先读取平台详情。", parent=self)
            return
        summary = (self.audits.get(self.current_key) or {}).get("summary") or {}
        chunks = [f"{self.current_entry.get('title') or ''}", f"状态：{summary.get('status_label') or ''}", f"摘要：{summary.get('detail') or ''}"]
        if summary.get("platform_gap_fields"):
            chunks.append("平台原始缺：" + "、".join(FIELD_LABELS[f] for f in summary["platform_gap_fields"]))
        if summary.get("effective_gap_fields"):
            chunks.append("补全后仍缺：" + "、".join(FIELD_LABELS[f] for f in summary["effective_gap_fields"]))
        for q in self._questions:
            chunks += ["", "═" * 36, ""]
            chunks[-1] = describe_question(q, patch_lookup=self._lookup_patch).rstrip()
        PreviewDialog(self, "所选报告体检详情", "\n".join(chunks) + "\n")

    def _edit_question(self) -> None:
        if not self.current_merged or not self.current_entry:
            return
        question = self._selected_question()
        if question is None:
            messagebox.showinfo("人工补录", "请先在上面的逐题列表里选中一道题。", parent=self)
            return
        existing = self._patch_for_question(question)
        if existing:
            proceed = messagebox.askokcancel(
                "编辑已有补丁",
                f"本题已有补丁 {str(existing.get('patch_id') or '')[:8]} · 修订 {existing.get('revision')}。\n"
                "保存会形成同一补丁的新修订，且只保留本次表单中填写的字段；原有其他字段不会自动保留。\n\n是否继续编辑？",
                parent=self,
            )
            if not proceed:
                return
        # 草稿校验/预览必须建立在平台原始规范化报告上。current_merged 是已合并
        # 旧补丁的视图；直接拿它预览会把旧补丁和草稿叠加，无法代表本次修改。
        base_report = self.current_raw or self.current_merged
        dialog = ManualEntryDialog(self, self.workspace, base_report, question, existing=existing)
        self.wait_window(dialog)
        if dialog.saved_patch:
            self.refresh(keep_key=self.current_key, keep_patch=str(dialog.saved_patch["patch_id"]))
            patch = dialog.saved_patch
            target = patch.get("target") or {}
            key = ws.report_key(str(target.get("source") or ""), str(target.get("report_id") or ""))
            if key in self.audits:
                # 切回目标报告，刷新后继续查看本题。
                self.current_key = key
                self._populate_report_list(prefer_key=key)
            self.report_status_var.set(f"已保存补丁 {str(patch.get('patch_id') or '')[:8]} · 修订 {patch.get('revision')}；报告原始数据未被改写。")

    def _open_provider_config(self) -> None:
        dialog = rsui.ProviderConfigDialog(self, self.provider_store)
        self.wait_window(dialog)
        self.report_status_var.set("已关闭服务商配置。密钥只保存在本机配置中；OCR / 拍题对话框会读取已启用的服务。")

    def _open_search_dialog(self) -> None:
        if not self.current_merged or not self.current_entry:
            return
        question = self._selected_question()
        if question is None:
            messagebox.showinfo("OCR / 拍照搜题", "请先在上面的逐题列表里选中一道题。", parent=self)
            return
        existing = self._patch_for_question(question)
        base_report = self.current_raw or self.current_merged
        dialog = rsui.ReportSearchDialog(
            self, self.workspace, base_report, question, provider_store=self.provider_store, existing=existing,
        )
        self.wait_window(dialog)
        if not dialog.saved_patch:
            return
        patch = dialog.saved_patch
        self.refresh(keep_key=self.current_key, keep_patch=str(patch["patch_id"]))
        target = patch.get("target") or {}
        key = ws.report_key(str(target.get("source") or ""), str(target.get("report_id") or ""))
        if key in self.audits:
            self.current_key = key
            self._populate_report_list(prefer_key=key)
        self.report_status_var.set(
            f"已保存第三方候选补丁 {str(patch.get('patch_id') or '')[:8]} · 修订 {patch.get('revision')}；"
            "来源标为 photo_search / 已由用户确认，平台原始数据未被改写。"
        )

    # ------------------------------------------------------------------ 在线读取
    def _make_client(self) -> Any:
        cfg = self.config_data
        token = str(cfg.get("token") or "").strip()
        if not token:
            raise ws.WorkspaceError("当前没有登录态。请先在主界面刷新登录态，再读取平台详情。")
        from .report import ReportClient
        from .throttle import Throttle
        return ReportClient(
            token, throttle=Throttle.from_config(cfg),
            student_id=str(cfg.get("student_id") or ""), school_id=str(cfg.get("school_id") or ""),
            clazz_id=str(cfg.get("clazz_id") or ""), app_token=str(cfg.get("app_token") or ""),
        )

    def _load_online(self) -> None:
        if self._busy:
            return
        try:
            client = self._make_client()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("加载在线列表", str(exc), parent=self)
            return
        text = self.online_years_var.get()
        years = 3 if "3" in text else 2 if "2" in text else 1
        self._busy = True
        self.btn_online.configure(state="disabled")
        self.report_status_var.set(f"正在加载近 {years} 学年在线报告列表…")
        def work() -> None:
            try:
                items: List[Dict[str, Any]] = []
                for item in client.list_reports("exam", years=years):
                    item["_source"] = "exam"
                    items.append(item)
                try:
                    for item in client.homework_list(years=years):
                        item["_source"] = "homework"
                        items.append(item)
                except Exception as exc:  # noqa: BLE001
                    self._queue.put(("log", f"作业列表暂不可用：{exc}"))
                self._queue.put(("online_list", items))
            except Exception as exc:  # noqa: BLE001
                self._queue.put(("error", f"加载在线列表失败：{exc}"))
        threading.Thread(target=work, name="zx-completion-list", daemon=True).start()

    def _audit_selected(self) -> None:
        if self._busy:
            return
        entry = self.current_entry
        if not entry:
            messagebox.showinfo("读取平台详情", "请先选择一份报告。", parent=self)
            return
        if entry["key"] in self._live_keys:
            try:
                client = self._make_client()
            except Exception as exc:  # noqa: BLE001
                messagebox.showwarning("读取平台详情", str(exc), parent=self)
                return
            self._busy = True
            self.btn_audit.configure(state="disabled")
            self.report_status_var.set(f"正在读取平台详情：{entry.get('title') or ''}…")
            source = entry["source"]
            item = copy.deepcopy(dict(entry["item"]))
            item["_source"] = source
            key = entry["key"]
            def work() -> None:
                try:
                    if source == "homework":
                        from .homework_report import build_homework_report
                        report = build_homework_report(client, item, log=lambda msg: self._queue.put(("log", str(msg))))
                    else:
                        from .report import build_report
                        report = build_report(client, item, log=lambda msg: self._queue.put(("log", str(msg))))
                    self._queue.put(("report_done", key, report))
                except Exception as exc:  # noqa: BLE001
                    self._queue.put(("error", f"读取详情失败：{exc}"))
            threading.Thread(target=work, name="zx-completion-audit", daemon=True).start()
            return
        path = entry.get("local_path")
        if not path:
            messagebox.showinfo("读取平台详情", "这份记录既不在在线列表中，也没有本地已导出的 report.json。请先加载在线列表。", parent=self)
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("report.json 顶层不是对象")
            self.workspace.cache_report(raw)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("体检失败", f"读取本地报告失败：{exc}", parent=self)
            return
        self.refresh(keep_key=entry["key"])
        self.report_status_var.set("已从本地导出重新读取并完成体检（未联网）。")

    def _audit_visible_local(self) -> None:
        targets = [entry for entry in self.visible_entries if entry.get("local_path") and entry["key"] not in self.audits]
        if not targets:
            self.report_status_var.set("当前筛选内没有尚未体检的本地导出报告；纯在线记录请选中后逐个读取平台详情。")
            return
        done = 0
        failures: List[str] = []
        for entry in targets:
            try:
                raw = json.loads(Path(entry["local_path"]).read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("report.json 顶层不是对象")
                self.workspace.cache_report(raw)
                done += 1
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{entry.get('title')}：{exc}")
        self.refresh()
        msg = f"本地体检完成：{done} 份"
        if failures:
            msg += f"，失败 {len(failures)} 份：" + "；".join(failures[:3])
        self.report_status_var.set(msg)

    def _open_folder(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            messagebox.showinfo("打开目录", f"请手动在资源管理器中打开：\n{path}\n\n（{exc}）", parent=self)

    # ------------------------------------------------------------------ 补丁管理
    def _refresh_patch_list(self, prefer_id: str = "") -> None:
        try:
            rows = ws.patch_inventory(self.workspace.store, self.audits, catalog_keys=[e["key"] for e in self.entries])
        except Exception as exc:  # noqa: BLE001
            self.patch_status_var.set(f"读取补丁库失败：{exc}")
            rows = []
        self._patch_rows = rows
        self.patch_tree.delete(*self.patch_tree.get_children())
        self._patch_by_iid.clear()
        wanted = prefer_id or self._selected_patch_id
        chosen = ""
        for index, item in enumerate(rows):
            iid = f"patch_{index}"
            self._patch_by_iid[iid] = item
            patch = item.get("patch")
            pid = item.get("patch_id") or "—"
            updated = str((patch or {}).get("updated_at") or "")[:19].replace("T", " ") or "—"
            values = (
                item.get("status_label") or "", item.get("title") or "（无匹配报告信息）",
                item.get("question_number") or "", pid[:8] if item.get("patch") else "—",
                item.get("revision") or "—", updated, item.get("detail") or "",
            )
            self.patch_tree.insert("", "end", iid=iid, values=values, tags=(item.get("status_code") or "unchecked",))
            if item.get("patch_id") and item.get("patch_id") == wanted:
                chosen = iid
        counts = {code: 0 for code in ("applied", "partial", "superseded", "conflict", "orphan", "disabled", "invalid", "unchecked")}
        for item in rows:
            counts[item.get("status_code", "unchecked")] = counts.get(item.get("status_code", "unchecked"), 0) + 1
        self.patch_counts = counts
        bits = [f"共 {len(rows)} 份"]
        for code in ("applied", "partial", "superseded", "conflict", "orphan", "disabled", "invalid", "unchecked"):
            if counts.get(code):
                bits.append(f"{ws.PATCH_STATUS_LABELS[code]} {counts[code]}")
        self.patch_status_var.set(" · ".join(bits) + "　（仅依据已体检报告；未体检=待体检，不等于孤立或无效）")
        if chosen:
            self.patch_tree.selection_set(chosen)
            self.patch_tree.see(chosen)
            self._on_patch_select()
        elif rows:
            first = self.patch_tree.get_children()[0]
            self.patch_tree.selection_set(first)
            self.patch_tree.see(first)
            self._on_patch_select()
        else:
            self._on_patch_select()

    def _on_patch_select(self, _event: Any = None) -> None:
        selected = self.patch_tree.selection()
        item = self._patch_by_iid.get(selected[0]) if selected else None
        for button in (self.btn_edit_patch, self.btn_disable_patch, self.btn_enable_patch, self.btn_export_selected):
            button.configure(state="disabled")
        if not item:
            self._selected_patch_id = ""
            _set_text(self.patch_detail_text, "补丁库为空，或未选择补丁。\n\n人工补录：切到「报告体检与人工补录」，选择报告和题目后点击「人工补录 / 修正所选题目」。\n导入：支持 .zxpatch.json、补丁 JSON、目录或补丁便携包 zip。\n")
            return
        self._selected_patch_id = str(item.get("patch_id") or "")
        patch = item.get("patch")
        if not patch:
            row = item.get("row") or {}
            lines = ["无效 / 损坏的补丁文件", "", f"路径：{item.get('path') or ''}", "", "校验错误："]
            lines += [f"• {err}" for err in (row.get("errors") or [row.get("error") or item.get("detail") or "无法读取"])]
            _set_text(self.patch_detail_text, "\n".join(lines) + "\n")
            return
        self.btn_edit_patch.configure(state="normal")
        self.btn_export_selected.configure(state="normal")
        if item.get("enabled"):
            self.btn_disable_patch.configure(state="normal")
        else:
            self.btn_enable_patch.configure(state="normal")
        safe = copy.deepcopy(patch)
        for op in safe.get("operations") or []:
            value = op.get("value")
            if isinstance(value, dict):
                for image in value.get("images") or []:
                    if isinstance(image, dict) and image.get("data_base64"):
                        image["data_base64"] = f"<内嵌 {len(str(image['data_base64']))} 字符，已省略显示>"
        lines = [
            f"补丁 {patch.get('patch_id')} · 修订 {patch.get('revision')} · {'启用' if item.get('enabled') else '已停用归档'}",
            f"当前归类：{item.get('status_label')}　{item.get('detail') or ''}",
            f"报告：{item.get('title') or '—'}　题号：{item.get('question_number') or '—'}",
            f"目标键：{json.dumps(patch.get('target') or {}, ensure_ascii=False)}",
            f"文件：{item.get('path') or ''}",
            "",
        ]
        for op in safe.get("operations") or []:
            field = FIELD_LABELS.get(str(op.get("field")), str(op.get("field")))
            mode = "显式覆盖 override" if op.get("mode") == "override" else "补缺 fill_missing"
            source = (op.get("source") or {}).get("kind") or "manual"
            lines.append(f"• {field}：{mode}　来源 {source}　op_id {op.get('op_id')}")
        lines += ["", "补丁内容（Base64 已省略，避免界面卡顿）：", json.dumps(safe, ensure_ascii=False, indent=2)]
        _set_text(self.patch_detail_text, "\n".join(lines) + "\n")

    def _refresh_patch_selection(self, prefer_id: str = "") -> None:
        self.refresh(keep_key=self.current_key, keep_patch=prefer_id or self._selected_patch_id)

    def _edit_selected_patch(self) -> None:
        selected = self.patch_tree.selection()
        item = self._patch_by_iid.get(selected[0]) if selected else None
        if not item or not item.get("patch"):
            return
        patch = item["patch"]
        audit = self.audits.get(item.get("key") or "")
        if not audit or audit.get("error") or not isinstance(audit.get("report"), Mapping):
            messagebox.showinfo(
                "编辑补丁的新修订",
                "请先切到「报告体检与人工补录」，加载并体检目标报告，再回来编辑；这样能核对最新平台原始内容和哈希。",
                parent=self,
            )
            return
        report = audit["report"]
        target = patch.get("target") or {}
        question = next(
            (
                q for q in report.get("questions") or []
                if isinstance(q, Mapping)
                and str(q.get("question_id") or "") == str(target.get("question_id") or "")
                and (
                    str(target.get("source") or "") != "exam"
                    or not target.get("paper_id")
                    or str(q.get("paper_id") or "") == str(target.get("paper_id") or "")
                )
            ),
            None,
        )
        if question is None:
            messagebox.showinfo("编辑补丁的新修订", "目标题目已不在当前体检报告中（可能是孤立补丁），无法用人工表单编辑。", parent=self)
            return
        dialog = ManualEntryDialog(
            self, self.workspace, audit.get("raw_report") or report, question, existing=patch,
        )
        self.wait_window(dialog)
        if dialog.saved_patch:
            pid = str(dialog.saved_patch["patch_id"])
            self._refresh_patch_selection(pid)
            self.patch_status_var.set(f"已保存补丁 {pid[:8]} · 修订 {dialog.saved_patch.get('revision')}；可在报告页重新查看最终效果。")

    def _toggle_selected_patch(self, enabled: bool) -> None:
        selected = self.patch_tree.selection()
        item = self._patch_by_iid.get(selected[0]) if selected else None
        if not item or not item.get("patch"):
            return
        pid = str(item["patch_id"])
        try:
            self.workspace.store.set_enabled(pid, enabled)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("更新补丁状态失败", str(exc), parent=self)
            return
        self._refresh_patch_selection(pid)
        self.patch_status_var.set(f"补丁 {pid[:8]} 已{'恢复启用' if enabled else '停用并移入 archive/（可恢复）'}。")

    def _import_patches(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self, title="导入补丁或便携包",
            filetypes=[("学情报告补丁", "*.zxpatch.json *.json *.zip"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        messages: List[str] = []
        first_id = ""
        for path in paths:
            try:
                results = self.workspace.store.import_path(path)
                for row in results:
                    action = str(row.get("action") or "")
                    status = {
                        "created": "已导入新补丁",
                        "updated": "已导入并更新修订",
                        "unchanged": "已存在完全相同修订，未改写",
                    }.get(action, action or str(row.get("status") or "已处理"))
                    source_patch = row.get("patch") or {}
                    row_patch_id = row.get("patch_id") or source_patch.get("patch_id")
                    if row_patch_id and not first_id:
                        first_id = str(row_patch_id)
                    if row.get("valid") is False or row.get("errors"):
                        messages.append(f"{Path(path).name}：{'；'.join(str(e) for e in row.get('errors') or [])}")
                    else:
                        revision = source_patch.get("revision") or row.get("revision")
                        messages.append(f"{Path(path).name}：{status}" + (f"（修订 {revision}）" if revision else ""))
            except Exception as exc:  # noqa: BLE001
                messages.append(f"{Path(path).name}：导入失败 — {exc}")
        self.refresh(keep_key=self.current_key)
        if first_id:
            self._refresh_patch_selection(first_id)
        self.patch_status_var.set("导入完成：" + "；".join(messages)[:360])
        messagebox.showinfo("导入补丁", "\n".join(messages), parent=self)

    def _export_patches(self, selected_only: bool) -> None:
        ids: Optional[List[str]] = None
        if selected_only:
            selected = self.patch_tree.selection()
            item = self._patch_by_iid.get(selected[0]) if selected else None
            if not item or not item.get("patch"):
                messagebox.showinfo("导出补丁", "请先选中一份有效补丁。", parent=self)
                return
            ids = [str(item["patch_id"])]
        default = "学情报告补丁包.zxpatch.zip"
        if ids:
            default = f"补丁_{ids[0][:8]}.zxpatch.zip"
        target = filedialog.asksaveasfilename(
            parent=self, title="导出便携补丁包", defaultextension=".zip", initialfile=default,
            filetypes=[("便携补丁包", "*.zip")],
        )
        if not target:
            return
        try:
            out = self.workspace.store.export_bundle(target, patch_ids=ids)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        messagebox.showinfo("导出成功", f"已导出到：\n{out}\n\n迁移到另一台电脑后，可用「导入补丁 / 便携包…」导入。", parent=self)
        self.patch_status_var.set(f"已导出便携补丁包：{out}")


__all__ = [
    "ManualEntryDialog", "PreviewDialog", "ReportCompletionFrame",
    "describe_question", "content_display",
]
