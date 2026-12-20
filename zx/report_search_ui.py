"""学情报告补全工作台 · 阶段 3 桌面界面。

只负责交互：服务商配置、题目照片 OCR、请求候选、逐项核对后确认保存。
配置规则、HTTP、候选规范化和补丁校验仍全部由 :mod:`report_search` /
:mod:`report_patches` / :mod:`report_workspace` 负责。此模块不记录请求日志，
也不在用户确认前写入任何补丁；照片只在用户点击 OCR / 搜题时发送给所选服务。
"""

from __future__ import annotations

import copy
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import report_patches as rp
from . import report_search as rs
from . import report_workspace as ws

FONT = ("Microsoft YaHei UI", 9)
FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 11, "bold")
CATEGORY_SHORT = {"ocr": "OCR", "search": "搜题"}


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


def _percent(value: Optional[float]) -> str:
    if value is None:
        return "服务未提供"
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "服务未提供"


def _question_label(question: Mapping[str, Any]) -> str:
    number = str(question.get("number") or question.get("index") or "").strip()
    title = str(question.get("question_type") or "").strip()
    return " · ".join(part for part in (f"第 {number} 题" if number else "所选题目", title) if part)


def _start_task(
    owner: Any, label: str, work: Callable[[], Any], on_success: Callable[[Any], None],
) -> bool:
    """把阻塞 HTTP 工作放到后台线程，结果仅在 Tk 主线程由轮询器处理。"""
    if owner._busy:
        return False
    owner._busy = True
    owner.status_var.set(label)
    owner._update_task_buttons()

    def worker() -> None:
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - 在界面线程统一展示已分类错误
            owner._task_queue.put(("error", exc))
        else:
            # 回调随结果一起回传，确保 OCR / 搜题各自的结果由对应的界面
            # 处理函数接收，而不是把所有成功结果都交给同一个无类型回调。
            owner._task_queue.put(("ok", (result, on_success)))

    threading.Thread(target=worker, name="zx-report-search", daemon=True).start()
    return True


def _poll_tasks(owner: Any, on_success: Callable[[Any], None]) -> None:
    if not owner._alive:
        return
    owner._poll_after_id = None
    try:
        while True:
            try:
                kind, payload = owner._task_queue.get_nowait()
            except queue.Empty:
                break
            owner._busy = False
            owner._update_task_buttons()
            if kind == "ok":
                result, callback = payload
                callback(result)
            else:
                text = str(payload) or payload.__class__.__name__
                owner.status_var.set("操作失败：" + text)
                messagebox.showerror("OCR / 拍题操作失败", text, parent=owner)
        if owner._alive:
            owner._poll_after_id = owner.after(100, lambda: _poll_tasks(owner, on_success))
    except tk.TclError:
        owner._alive = False


class ProviderConfigDialog(tk.Toplevel):
    """独立的本机 OCR / 搜题服务商配置。密钥只保存到 ``ProviderStore.path``。"""

    def __init__(self, parent: tk.Misc, provider_store: Optional[rs.ProviderStore] = None) -> None:
        super().__init__(parent)
        self.provider_store = provider_store or rs.ProviderStore()
        self.title("OCR / 搜题服务商配置")
        width = min(1080, max(900, int(self.winfo_screenwidth()) - 160))
        height = min(790, max(640, int(self.winfo_screenheight()) - 140))
        self.geometry(f"{width}x{height}")
        self.minsize(860, 610)
        self.transient(parent.winfo_toplevel() if hasattr(parent, "winfo_toplevel") else parent)
        self._instances: Dict[str, Dict[str, Any]] = {}
        self._spec: Optional[rs.ProviderSpec] = None
        self._instance_id = ""
        self._current_id = ""
        self._editing_new = False
        self._form_vars: Dict[str, tk.StringVar] = {}
        self._secret_entries: List[ttk.Entry] = []
        self.status_var = tk.StringVar(value="选择左侧已有配置，或选择服务类型后新建。")
        self._kind_choices: Dict[str, str] = {}
        self._build()
        self._refresh_list()

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="OCR / 拍题搜题 · 服务商配置", style="CompleteTitle.TLabel").pack(anchor="w")
        ttk.Label(
            outer,
            text="配置独立保存在本机；密钥以明文存入该文件，请勿分享或提交。不会写入报告、补丁或日志。",
            style="CompleteHint.TLabel",
        ).pack(anchor="w", pady=(2, 1))
        ttk.Label(
            outer, text=f"本机配置文件：{self.provider_store.path}", style="CompleteHint.TLabel", wraplength=980,
        ).pack(anchor="w", pady=(0, 7))
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=False)
        cols = ("category", "label", "kind", "state")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse", height=12)
        for name, text, width in (
            ("category", "类别", 55), ("label", "配置名称", 170),
            ("kind", "服务类型", 175), ("state", "状态", 105),
        ):
            self.tree.heading(name, text=text)
            self.tree.column(name, width=width, minwidth=48, anchor="w", stretch=name in ("label", "kind"))
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        new_row = ttk.Frame(left)
        new_row.pack(fill="x", pady=(8, 0))
        ttk.Label(new_row, text="新增类型").pack(side="left")
        for kind in ("ocr_space", "baidu_ocr", "generic_ocr", "openai_compatible", "generic_http"):
            spec = rs.PROVIDER_SPECS[kind]
            self._kind_choices[f"{CATEGORY_SHORT[spec.category]} · {spec.name}"] = kind
        self.new_kind_var = tk.StringVar(value=next(iter(self._kind_choices)))
        self.new_kind_combo = ttk.Combobox(
            new_row, textvariable=self.new_kind_var, values=list(self._kind_choices), state="readonly", width=29,
        )
        self.new_kind_combo.pack(side="left", padx=(4, 4))
        self.btn_new = ttk.Button(new_row, text="新建配置", command=self._new_selected)
        self.btn_new.pack(side="left")
        ttk.Separator(body, orient="vertical").pack(side="left", fill="y", padx=9)
        self.editor = ttk.Frame(body, padding=(3, 0))
        self.editor.pack(side="left", fill="both", expand=True)
        self.editor_title_var = tk.StringVar(value="尚未选择配置")
        ttk.Label(self.editor, textvariable=self.editor_title_var, style="CompleteSection.TLabel").pack(anchor="w")
        self.editor_summary_var = tk.StringVar(value="从左侧选择现有配置，或在下方新建。")
        ttk.Label(
            self.editor, textvariable=self.editor_summary_var, style="CompleteHint.TLabel", wraplength=520, justify="left",
        ).pack(anchor="w", pady=(2, 4))
        self.form = ttk.Frame(self.editor)
        self.form.pack(fill="x", pady=(2, 0))
        self.fields_frame = ttk.Frame(self.form)
        self.fields_frame.pack(fill="x")
        self.caution_var = tk.StringVar(value="")
        ttk.Label(
            self.form, textvariable=self.caution_var, style="CompleteHint.TLabel", wraplength=520, justify="left",
        ).pack(anchor="w", pady=(5, 4))
        self.enabled_var = tk.BooleanVar(value=True)
        self.enabled_check = ttk.Checkbutton(self.form, text="启用此配置（停用后不会出现在 OCR / 搜题下拉列表）", variable=self.enabled_var)
        self.enabled_check.pack(anchor="w", pady=(2, 2))
        self.show_secrets_var = tk.BooleanVar(value=False)
        self.show_secrets_check = ttk.Checkbutton(
            self.form, text="显示密钥（仅在当前窗口临时显示）", variable=self.show_secrets_var, command=self._toggle_secrets,
        )
        self.show_secrets_check.pack(anchor="w", pady=(0, 6))
        actions = ttk.Frame(self.editor)
        actions.pack(fill="x", pady=(6, 0))
        self.btn_save = ttk.Button(actions, text="保存配置", command=self._save_current, style="Accent.TButton")
        self.btn_save.pack(side="left")
        self.btn_default = ttk.Button(actions, text="设为该类默认", command=self._set_default)
        self.btn_default.pack(side="left", padx=5)
        self.btn_delete = ttk.Button(actions, text="删除配置…", command=self._delete_current)
        self.btn_delete.pack(side="left")
        ttk.Button(actions, text="关闭", command=self.destroy).pack(side="right")
        ttk.Label(outer, textvariable=self.status_var, style="CompleteHint.TLabel", wraplength=980).pack(anchor="w", pady=(7, 0))

    # -------------------------------------------------------------- 列表与表单
    def _refresh_list(self, prefer_id: str = "") -> None:
        self.tree.delete(*self.tree.get_children())
        self._instances = {}
        try:
            doc = self.provider_store.load()
        except rs.ProviderConfigError as exc:
            self.status_var.set(f"读取服务商配置失败：{exc}")
            messagebox.showerror("读取服务商配置失败", str(exc), parent=self)
            return
        for item in doc["providers"]:
            ident = item["id"]
            spec = rs.PROVIDER_SPECS[item["kind"]]
            is_default = doc.get(f"default_{spec.category}") == ident
            state = ("默认 · " if is_default else "") + ("启用" if item["enabled"] else "停用")
            self._instances[ident] = copy.deepcopy(item)
            self.tree.insert("", "end", iid=ident, values=(
                CATEGORY_SHORT[spec.category], item["label"], spec.name, state,
            ))
        wanted = prefer_id or self._current_id
        if wanted in self._instances:
            self._current_id = wanted
            self.tree.selection_set(wanted)
            self.tree.see(wanted)
            self._open_instance(self._instances[wanted], is_new=False)
        elif not self._instances:
            self._current_id = ""
            self._clear_editor("还没有配置。选择服务类型后点击「新建配置」。")
        self._update_buttons()

    def _clear_editor(self, message: str) -> None:
        for child in self.fields_frame.winfo_children():
            child.destroy()
        self._form_vars = {}
        self._secret_entries = []
        self._spec = None
        self._instance_id = ""
        self.editor_title_var.set("新建 / 编辑配置")
        self.editor_summary_var.set(message)
        self.caution_var.set("")

    def _on_tree_select(self, _event: Any = None) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        ident = selected[0]
        if not self._editing_new and ident == self._current_id and self._spec is not None:
            return
        item = self._instances.get(ident)
        if item:
            self._current_id = ident
            self._open_instance(item, is_new=False)
            self._update_buttons()

    def _open_instance(self, item: Mapping[str, Any], *, is_new: bool) -> None:
        self._editing_new = bool(is_new)
        self._current_id = "" if is_new else item["id"]
        self._clear_editor("")
        # _clear_editor 会重置编辑器字段；当前实例 id 必须在它之后恢复，
        # 否则已有配置的「设为默认 / 删除」按钮会一直处于禁用状态。
        self._instance_id = item["id"]
        self._spec = rs.PROVIDER_SPECS[item["kind"]]
        spec = self._spec
        self.editor_title_var.set(("新建：" if is_new else "编辑：") + str(item.get("label") or spec.name))
        self.editor_summary_var.set(spec.summary)
        self.caution_var.set("使用提示：" + spec.caution)
        self.label_var = tk.StringVar(value=str(item.get("label") or spec.name))
        self._form_vars["label"] = self.label_var
        row = ttk.Frame(self.fields_frame)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text="配置名称 *", width=25).pack(side="left", anchor="w")
        name_entry = ttk.Entry(row, textvariable=self.label_var, width=42)
        name_entry.pack(side="left", fill="x", expand=True)
        for field in spec.fields:
            row = ttk.Frame(self.fields_frame)
            row.pack(fill="x", pady=2)
            label_text = field.label + (" *" if field.required else "")
            ttk.Label(row, text=label_text, width=25).pack(side="left", anchor="w")
            var = tk.StringVar(value=str(item.get("config", {}).get(field.key, field.default) or ""))
            self._form_vars[field.key] = var
            entry = ttk.Entry(row, textvariable=var, width=42)
            if field.kind == "secret":
                entry.configure(show="●")
                self._secret_entries.append(entry)
            entry.pack(side="left", fill="x", expand=True)
            hint = field.hint or field.placeholder
            if field.kind == "secret":
                hint = ((hint + "；") if hint else "") + "输入内容以圆点隐藏；修改会覆盖已保存的值"
            if hint:
                ttk.Label(self.fields_frame, text="  " + hint, style="CompleteHint.TLabel", wraplength=510).pack(anchor="w")
        self.enabled_var.set(bool(item.get("enabled", True)))
        self.show_secrets_var.set(False)
        self._toggle_secrets()
        self._update_buttons()

    def _toggle_secrets(self) -> None:
        mask = "" if self.show_secrets_var.get() else "●"
        for entry in self._secret_entries:
            try:
                entry.configure(show=mask)
            except tk.TclError:
                pass

    def _update_buttons(self) -> None:
        exists = bool(self._spec and self._instance_id and not self._editing_new)
        self.btn_save.configure(state="normal" if self._spec else "disabled")
        self.btn_default.configure(state="normal" if exists else "disabled")
        self.btn_delete.configure(state="normal" if exists else "disabled")
        self.show_secrets_check.configure(state="normal" if self._secret_entries else "disabled")

    def _collect_instance(self) -> Optional[Dict[str, Any]]:
        if self._spec is None or not self.label_var.get().strip() and "label" not in self._form_vars:
            return None
        return {
            "id": self._instance_id, "kind": self._spec.id, "label": self.label_var.get().strip(),
            "enabled": bool(self.enabled_var.get()),
            "config": {field.key: self._form_vars[field.key].get().strip() for field in self._spec.fields},
        }

    # -------------------------------------------------------------- 操作
    def _new_selected(self) -> None:
        kind = self._kind_choices.get(self.new_kind_var.get())
        if not kind:
            return
        try:
            draft = self.provider_store.new_instance(kind)
        except rs.ProviderConfigError as exc:
            messagebox.showerror("新建配置失败", str(exc), parent=self)
            return
        self.tree.selection_remove(*self.tree.selection())
        self._open_instance(draft, is_new=True)
        self.status_var.set("新配置尚未保存；请填写必填项（带 *），然后点击「保存配置」。")

    def _save_current(self) -> None:
        raw = self._collect_instance()
        if raw is None:
            messagebox.showinfo("保存服务配置", "请先选择服务类型并新建配置，或编辑已有配置。", parent=self)
            return
        try:
            saved = self.provider_store.save_instance(raw)
        except rs.ProviderConfigError as exc:
            self.status_var.set(f"保存失败：{exc}")
            messagebox.showerror("保存服务配置失败", str(exc), parent=self)
            return
        self._editing_new = False
        self._current_id = saved["id"]
        self._refresh_list(prefer_id=saved["id"])
        self.status_var.set(f"已保存配置「{saved['label']}」。密钥仅保存在本机配置文件中，不会进入补丁或报告。")

    def _set_default(self) -> None:
        if self._spec is None or not self._instance_id or self._editing_new:
            return
        try:
            self.provider_store.set_default(self._spec.category, self._instance_id)
            saved = self.provider_store.get(self._instance_id)
        except rs.ProviderConfigError as exc:
            messagebox.showerror("设为默认失败", str(exc), parent=self)
            return
        if saved is not None:
            self._refresh_list(prefer_id=saved["id"])
            self.status_var.set(f"已将「{saved['label']}」设为{CATEGORY_SHORT[self._spec.category]}默认服务。")

    def _delete_current(self) -> None:
        if self._spec is None or not self._instance_id or self._editing_new:
            return
        label = self.label_var.get().strip() or self._spec.name
        if not messagebox.askyesno("删除服务配置", f"删除配置「{label}」？\n对应的密钥也会从本机配置文件中移除，且不可恢复。", parent=self):
            return
        try:
            self.provider_store.delete_instance(self._instance_id)
        except rs.ProviderConfigError as exc:
            messagebox.showerror("删除配置失败", str(exc), parent=self)
            return
        self._current_id = ""
        self.status_var.set(f"已删除配置「{label}」。")
        self._refresh_list()


class ReportSearchDialog(tk.Toplevel):
    """单题 OCR / 拍照搜题 / 候选审核。所有结果仅在点击确认采纳时写为补丁。"""

    def __init__(
        self,
        parent: tk.Misc,
        workspace: ws.ReportWorkspace,
        report: Mapping[str, Any],
        question: Mapping[str, Any],
        *,
        provider_store: Optional[rs.ProviderStore] = None,
        existing: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(parent)
        self.workspace = workspace
        self.provider_store = provider_store or rs.ProviderStore()
        self.report = report
        self.question = question
        self.existing = dict(existing) if isinstance(existing, Mapping) else None
        self.title("OCR / 拍照搜题 · " + _question_label(question))
        width = min(1120, max(960, int(self.winfo_screenwidth()) - 160))
        height = min(880, max(700, int(self.winfo_screenheight()) - 120))
        self.geometry(f"{width}x{height}")
        self.minsize(940, 680)
        self.transient(parent.winfo_toplevel() if hasattr(parent, "winfo_toplevel") else parent)
        self.photo_bytes: Optional[bytes] = None
        self.photo_name = ""
        self.last_ocr_result: Optional[rs.OCRResult] = None
        self.last_ocr_provider = ""
        self.last_search_provider = ""
        self.candidates: List[rs.SearchCandidate] = []
        self._candidate_by_iid: Dict[str, int] = {}
        self.selected_candidate_index: Optional[int] = None
        self.saved_patch: Optional[Dict[str, Any]] = None
        self._provider_maps: Dict[str, Dict[str, Dict[str, Any]]] = {"ocr": {}, "search": {}}
        self._busy = False
        self._alive = True
        self._task_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._poll_after_id: Optional[str] = None
        self.status_var = tk.StringVar(value="请选择题目照片；也可直接在识别结果框中输入或修改文字后搜题。")
        self.photo_info_var = tk.StringVar(value="尚未选择照片（可只输入文字搜题）")
        self.review_hint_var = tk.StringVar(value="先识别或输入文字并生成候选；候选不会自动采纳。")
        self._field_platform_states: Dict[str, str] = {}
        self.adopt_vars: Dict[str, tk.BooleanVar] = {}
        self.override_vars: Dict[str, tk.BooleanVar] = {}
        self.adopt_checks: Dict[str, ttk.Checkbutton] = {}
        self.override_checks: Dict[str, ttk.Checkbutton] = {}
        self._build()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._refresh_providers()
        self._update_task_buttons()
        self._poll_after_id = self.after(100, lambda: _poll_tasks(self, self._task_done))

    # -------------------------------------------------------------- 构建界面
    def _build(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        self.status_label = ttk.Label(outer, textvariable=self.status_var, style="CompleteHint.TLabel", wraplength=1020)
        self.status_label.pack(side="bottom", anchor="w", pady=(5, 0))
        ttk.Label(outer, text="OCR / 拍照搜题 · " + _question_label(self.question), style="CompleteTitle.TLabel").pack(anchor="w")
        note = "照片和文字只在点击 OCR / 生成候选时发送给所选第三方服务。候选不是平台官方答案，须逐项核对并明确确认后才写入补丁。"
        ttk.Label(outer, text=note, style="CompleteHint.TLabel", wraplength=1020).pack(anchor="w", pady=(1, 5))
        if self.existing:
            existing_note = (
                f"本题已有补丁 {str(self.existing.get('patch_id') or '')[:8]} · 修订 {self.existing.get('revision')}："
                "保存将形成该补丁的新修订，且只保留本次勾选采纳的字段，原有其他字段不会保留。"
            )
            ttk.Label(outer, text=existing_note, foreground="#9a4a00", wraplength=1020).pack(anchor="w", pady=(0, 4))

        provider_box = ttk.Frame(outer)
        provider_box.pack(fill="x")
        ttk.Label(provider_box, text="OCR 服务", width=10).grid(row=0, column=0, sticky="w")
        self.ocr_provider_var = tk.StringVar()
        self.ocr_provider_combo = ttk.Combobox(provider_box, textvariable=self.ocr_provider_var, state="readonly", width=43)
        self.ocr_provider_combo.grid(row=0, column=1, sticky="w", padx=(0, 5))
        self.btn_ocr = ttk.Button(provider_box, text="识别题目照片（OCR）", command=self._recognize_ocr)
        self.btn_ocr.grid(row=0, column=2, sticky="w")
        ttk.Button(provider_box, text="选择题目照片…", command=self._choose_photo).grid(row=0, column=3, sticky="w", padx=(14, 5))
        ttk.Label(provider_box, textvariable=self.photo_info_var, style="CompleteHint.TLabel").grid(row=0, column=4, sticky="w")
        ttk.Label(provider_box, text="搜题服务", width=10).grid(row=1, column=0, sticky="w", pady=(5, 0))
        self.search_provider_var = tk.StringVar()
        self.search_provider_combo = ttk.Combobox(provider_box, textvariable=self.search_provider_var, state="readonly", width=43)
        self.search_provider_combo.grid(row=1, column=1, sticky="w", pady=(5, 0), padx=(0, 5))
        self.btn_search = ttk.Button(provider_box, text="生成候选题解", command=self._search)
        self.btn_search.grid(row=1, column=2, sticky="w", pady=(5, 0))
        ttk.Button(provider_box, text="服务商配置…", command=self._open_provider_config).grid(
            row=1, column=4, sticky="w", padx=(14, 0), pady=(5, 0),
        )
        ttk.Label(
            outer, text="OCR 识别文字（可手动修正或直接输入；搜题服务实际接收的是此框当前文字）", style="CompleteSection.TLabel",
        ).pack(anchor="w", pady=(7, 2))
        holder, self.ocr_text_widget = _scrolled_text(outer, height=6)
        holder.pack(fill="x")
        self.ocr_text_widget.configure(state="normal")  # 仅 OCR 文本框允许用户修改

        ttk.Label(outer, text="候选题解 · 逐项核对后选择要采纳的字段", style="CompleteSection.TLabel").pack(anchor="w", pady=(9, 2))
        cols = ("index", "title", "confidence", "basis", "provider")
        self.candidate_tree = ttk.Treeview(outer, columns=cols, show="headings", selectmode="browse", height=5)
        for name, text, width, anchor in (
            ("index", "序号", 46, "center"), ("title", "候选标题", 360, "w"),
            ("confidence", "自报置信度", 100, "center"), ("basis", "置信度来源", 180, "w"),
            ("provider", "生成服务", 150, "w"),
        ):
            self.candidate_tree.heading(name, text=text)
            self.candidate_tree.column(name, width=width, minwidth=40, anchor=anchor, stretch=name == "title")
        self.candidate_tree.pack(fill="x")
        self.candidate_tree.bind("<<TreeviewSelect>>", self._on_candidate_select)
        self.candidate_detail_var = tk.StringVar(value="尚无候选。OCR 只负责识别文字；请明确点击「生成候选题解」。")
        holder, self.candidate_detail = _scrolled_text(outer, height=8)
        holder.pack(fill="both", expand=True, pady=(4, 3))
        _set_text(self.candidate_detail, self.candidate_detail_var.get() + "\n")

        review = ttk.LabelFrame(outer, text="候选审核（默认全部不勾选）")
        review.pack(fill="x", pady=(3, 0))
        ttk.Label(
            review,
            text="勾「采纳」表示愿意把该字段写进补丁；若平台原始已有内容，还必须同时勾「覆盖」并核对差异。",
            style="CompleteHint.TLabel",
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=4, pady=(2, 2))
        states = ((self.question.get("completeness") or {}).get("platform") or {})
        for field in rs.CANDIDATE_FIELDS:
            self._field_platform_states[field] = str(states.get(field) or "missing")
            state = self._field_platform_states[field]
            state_text = "平台原缺" if state in ("missing", "") else "平台已有，需覆盖"
            frame = ttk.Frame(review)
            frame.grid(row=1, column=rs.CANDIDATE_FIELDS.index(field), sticky="nw", padx=5, pady=1)
            label = str(rs.CANDIDATE_FIELD_LABELS[field])
            self.adopt_vars[field] = tk.BooleanVar(value=False)
            self.override_vars[field] = tk.BooleanVar(value=False)
            adopt = ttk.Checkbutton(
                frame, text=f"采纳{label}", variable=self.adopt_vars[field], command=self._on_review_toggle, state="disabled",
            )
            adopt.pack(anchor="w")
            ttk.Label(frame, text=state_text, style="CompleteHint.TLabel").pack(anchor="w", padx=(22, 0))
            override = ttk.Checkbutton(
                frame, text=f"覆盖平台{label}", variable=self.override_vars[field], command=self._on_review_toggle, state="disabled",
            )
            override.pack(anchor="w")
            self.adopt_checks[field] = adopt
            self.override_checks[field] = override
        ttk.Label(review, textvariable=self.review_hint_var, style="CompleteHint.TLabel", wraplength=980).grid(
            row=2, column=0, columnspan=4, sticky="w", padx=4, pady=(1, 1),
        )
        self.confirm_var = tk.BooleanVar(value=False)
        self.confirm_check = ttk.Checkbutton(
            review,
            text="我已逐项核对所选候选内容，确认以此生成 photo_search 补丁（第三方候选，不是平台官方答案）",
            variable=self.confirm_var,
        )
        self.confirm_check.grid(row=3, column=0, columnspan=4, sticky="w", padx=4, pady=(1, 2))
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(5, 0))
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right")
        self.btn_save_candidate = ttk.Button(actions, text="确认采纳并保存补丁", command=self._save_candidate)
        self.btn_save_candidate.pack(side="right", padx=5)
        self.btn_preview_candidate = ttk.Button(actions, text="预览最终效果（不保存）", command=self._preview_candidate)
        self.btn_preview_candidate.pack(side="right")
        ttk.Label(actions, text="未勾选确认或未选择候选字段时不会写入补丁。", style="CompleteHint.TLabel").pack(side="left")

    # -------------------------------------------------------------- 服务与异步
    def _on_destroy(self, event: Any) -> None:
        if event.widget is self:
            self._alive = False
            if self._poll_after_id:
                try:
                    self.after_cancel(self._poll_after_id)
                except tk.TclError:
                    pass
                self._poll_after_id = None

    @staticmethod
    def _provider_display(item: Mapping[str, Any]) -> str:
        spec = rs.PROVIDER_SPECS[item["kind"]]
        return f"{item['label']} · {spec.name} · {str(item['id'])[:8]}"

    def _refresh_providers(self, prefer_ocr: str = "", prefer_search: str = "") -> None:
        previous = {"ocr": prefer_ocr or self.ocr_provider_var.get(), "search": prefer_search or self.search_provider_var.get()}
        try:
            doc = self.provider_store.load()
        except rs.ProviderConfigError as exc:
            for category in ("ocr", "search"):
                self._provider_maps[category] = {}
                (self.ocr_provider_var if category == "ocr" else self.search_provider_var).set("")
                (self.ocr_provider_combo if category == "ocr" else self.search_provider_combo).configure(values=[])
            self.status_var.set(f"读取服务商配置失败：{exc}。请先检查或修复「服务商配置」。")
            self._update_task_buttons()
            return
        for category, var, combo in (
            ("ocr", self.ocr_provider_var, self.ocr_provider_combo),
            ("search", self.search_provider_var, self.search_provider_combo),
        ):
            items = [
                item for item in doc["providers"]
                if item["enabled"] and rs.PROVIDER_SPECS[item["kind"]].category == category
            ]
            default_id = doc.get(f"default_{category}") or ""
            items.sort(key=lambda item: (item["id"] != default_id, item["label"].lower()))
            self._provider_maps[category] = {self._provider_display(item): copy.deepcopy(item) for item in items}
            displays = list(self._provider_maps[category])
            combo.configure(values=displays)
            if previous[category] in displays:
                var.set(previous[category])
            elif displays:
                var.set(displays[0])
            else:
                var.set("")
        # 配置窗口关闭后会重新读取服务；可用服务可能从无到有或从有到无，
        # 按钮状态必须同时刷新，不能等下一次换照片才恢复。
        self._update_task_buttons()

    def _chosen_instance(self, category: str) -> Optional[Dict[str, Any]]:
        display = (self.ocr_provider_var if category == "ocr" else self.search_provider_var).get()
        item = self._provider_maps[category].get(display)
        return dict(item) if item else None

    def _warn_no_provider(self, category: str) -> None:
        what = "OCR 识别" if category == "ocr" else "搜题"
        messagebox.showwarning("未选择服务", f"尚未选择已启用的{what}服务。请点击「服务商配置…」新建、填写并启用配置。", parent=self)

    def _open_provider_config(self) -> None:
        if self._busy:
            return
        dialog = ProviderConfigDialog(self, self.provider_store)
        self.wait_window(dialog)
        self._refresh_providers()
        self._update_task_buttons()
        self.status_var.set("服务商配置已返回；下拉列表只显示已启用的配置。")

    def _update_task_buttons(self) -> None:
        if not hasattr(self, "btn_ocr"):
            return
        ocr_state = "disabled" if self._busy or self.photo_bytes is None or not self._provider_maps["ocr"] else "normal"
        search_state = "disabled" if self._busy or not self._provider_maps["search"] else "normal"
        self.btn_ocr.configure(state=ocr_state)
        self.btn_search.configure(state=search_state)
        self.btn_preview_candidate.configure(state="disabled" if self._busy else "normal")
        self.btn_save_candidate.configure(state="disabled" if self._busy else "normal")

    def _task_done(self, payload: Any) -> None:
        if isinstance(payload, tuple) and len(payload) == 2 and payload[0] in ("ocr", "search"):
            kind, result = payload
            if kind == "ocr":
                self._on_ocr_done(result[0], result[1])
            else:
                self._on_search_done(result[0], result[1])

    # -------------------------------------------------------------- 照片与 OCR
    def _choose_photo(self) -> None:
        if self._busy:
            return
        path = filedialog.askopenfilename(
            parent=self, title="选择题目照片",
            filetypes=[("图片文件", "*.jpg *.jpeg *.png *.webp *.bmp *.gif"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            messagebox.showerror("读取照片失败", str(exc), parent=self)
            return
        if self._set_photo_data(data, Path(path).name):
            self.status_var.set(f"已选择照片「{Path(path).name}」。点击「识别题目照片（OCR）」才会发送给所选 OCR 服务。")

    def _set_photo_data(self, data: bytes, name: str) -> bool:
        try:
            ws.photo_image_payload(bytes(data), field="photo", index=1)
        except (rp.PatchValidationError, TypeError, ValueError) as exc:
            detail = "；".join(exc.errors) if isinstance(exc, rp.PatchValidationError) else str(exc)
            self.status_var.set("照片不可用：" + detail)
            messagebox.showerror("照片不可用", detail, parent=self)
            return False
        self.photo_bytes = bytes(data)
        self.photo_name = name or "题目照片"
        self.photo_info_var.set(f"已选：{self.photo_name}（{max(1, len(data) // 1024)} KB）")
        # 换照片后旧的识别/候选与照片不再对应，全部废弃，避免把旧图的结果配到新图上。
        self._set_ocr_text("")
        self.last_ocr_result = None
        self.last_ocr_provider = ""
        self._clear_candidates("照片已选择。点击「识别题目照片（OCR）」，或在此直接输入题目文字后生成候选。")
        self._update_task_buttons()
        return True

    def _set_ocr_text(self, text: str) -> None:
        self.ocr_text_widget.delete("1.0", "end")
        self.ocr_text_widget.insert("1.0", text)

    def _ocr_query(self) -> str:
        return self.ocr_text_widget.get("1.0", "end-1c").strip()

    def _recognize_ocr(self) -> None:
        if self._busy:
            return
        if self.photo_bytes is None:
            messagebox.showwarning("识别题目照片", "请先点击「选择题目照片…」。", parent=self)
            return
        instance = self._chosen_instance("ocr")
        if instance is None:
            self._warn_no_provider("ocr")
            return
        data = self.photo_bytes
        label = str(instance["label"])
        started = _start_task(
            self, f"正在调用 OCR 服务「{label}」；结果不会自动保存…",
            lambda: rs.recognize_image(instance, data), lambda result: self._task_done(("ocr", (result, instance))),
        )
        if started:
            self._update_task_buttons()

    def _on_ocr_done(self, result: rs.OCRResult, instance: Optional[Mapping[str, Any]] = None) -> None:
        self.last_ocr_result = result
        label = str((instance or {}).get("label") or result.provider or "OCR 服务")
        self.last_ocr_provider = label
        self._set_ocr_text(result.text)
        self._clear_candidates("OCR 已完成：请核对并修正上方文字，然后点击「生成候选题解」。识别结果不会自动保存。")
        conf = "服务未返回置信度" if result.confidence is None else f"平均置信度 {_percent(result.confidence)}"
        self.status_var.set(f"OCR 完成：{label}（{result.provider}），{conf}。结果为第三方识别，可能出错，可修改文字后搜题。")
        self._update_task_buttons()

    # -------------------------------------------------------------- 搜题与候选
    def _search(self) -> None:
        if self._busy:
            return
        text = self._ocr_query()
        if not text:
            messagebox.showwarning("生成候选题解", "没有可搜题的题目文字。请先识别照片，或直接在上方文本框输入题干。", parent=self)
            return
        instance = self._chosen_instance("search")
        if instance is None:
            self._warn_no_provider("search")
            return
        images = [self.photo_bytes] if self.photo_bytes is not None else []
        label = str(instance["label"])
        self._clear_candidates("正在请求候选题解，请在结果返回后逐项核对。")
        started = _start_task(
            self, f"正在调用搜题服务「{label}」生成候选；尚未写入任何补丁…",
            lambda: rs.search_candidates(instance, text, images=images),
            lambda result: self._task_done(("search", (result, instance))),
        )
        if started:
            self._update_task_buttons()

    def _clear_candidates(self, detail_text: str) -> None:
        self.candidates = []
        self._candidate_by_iid.clear()
        self.selected_candidate_index = None
        if hasattr(self, "candidate_tree"):
            self.candidate_tree.delete(*self.candidate_tree.get_children())
            _set_text(self.candidate_detail, detail_text + "\n")
            self._reset_review()

    def _on_search_done(self, items: Sequence[rs.SearchCandidate], instance: Optional[Mapping[str, Any]] = None) -> None:
        self.candidates = list(items)
        self.last_search_provider = str((instance or {}).get("label") or (self.candidates[0].provider if self.candidates else "") or "搜题服务")
        self.candidate_tree.delete(*self.candidate_tree.get_children())
        self._candidate_by_iid.clear()
        self.selected_candidate_index = None
        if not self.candidates:
            _set_text(self.candidate_detail, "服务没有返回候选题解。可以修正 OCR 文字后重试，或改用手动补录；未写入任何补丁。\n")
            self._reset_review()
            self.status_var.set("搜题服务未返回候选；未写入任何补丁。可检查 OCR 文字或更换服务后重试。")
            return
        for index, candidate in enumerate(self.candidates):
            iid = f"cand_{index}"
            self._candidate_by_iid[iid] = index
            self.candidate_tree.insert("", "end", iid=iid, values=(
                str(index + 1), candidate.title or "（无标题）", _percent(candidate.confidence),
                candidate.confidence_basis or "服务未说明", candidate.provider or self.last_search_provider,
            ))
        count = len(self.candidates)
        self.status_var.set(f"已返回 {count} 条候选题解（{self.last_search_provider}）。请逐项核对；只有勾选确认并保存才会形成补丁。")
        self._select_candidate(0)

    def _select_candidate(self, index: int) -> None:
        if index < 0 or index >= len(self.candidates):
            return
        iid = f"cand_{index}"
        if self.candidate_tree.exists(iid):
            self.candidate_tree.selection_set(iid)
            self.candidate_tree.see(iid)
        self._render_candidate(index)

    def _on_candidate_select(self, _event: Any = None) -> None:
        selected = self.candidate_tree.selection()
        if not selected:
            return
        index = self._candidate_by_iid.get(selected[0])
        if index is not None:
            self._render_candidate(index)

    def _selected_candidate(self) -> Optional[rs.SearchCandidate]:
        if self.selected_candidate_index is None or not 0 <= self.selected_candidate_index < len(self.candidates):
            return None
        return self.candidates[self.selected_candidate_index]

    def _candidate_detail_text(self, candidate: rs.SearchCandidate) -> str:
        lines = [
            f"候选标题：{candidate.title or '（无标题）'}",
            f"生成服务：{candidate.provider or self.last_search_provider or '未说明'}",
            f"自报置信度：{_percent(candidate.confidence)}（来源：{candidate.confidence_basis or '服务未说明'}）",
        ]
        if candidate.url:
            lines.append(f"来源链接：{candidate.url}")
        lines += [
            "", "注意：置信度可能是模型自评或第三方评分，不代表正确率；请核对题干是否与原题一致，答案与解析是否可靠。", "",
        ]
        for field in rs.CANDIDATE_FIELDS:
            label = str(rs.CANDIDATE_FIELD_LABELS[field])
            state = self._field_platform_states.get(field, "missing")
            state_text = "平台原缺，可补充" if state in ("missing", "") else "平台原始已有内容，采纳需同时勾选覆盖"
            value = candidate.field_value(field)
            if field == "knowledge_points":
                body = "、".join(value) if value else "（候选未提供）"
            else:
                body = str(value or "").strip() or "（候选未提供）"
            lines += [f"【{label}】（{state_text}）", body, ""]
        return "\n".join(lines).rstrip() + "\n"

    def _render_candidate(self, index: int) -> None:
        if index < 0 or index >= len(self.candidates):
            return
        self.selected_candidate_index = index
        candidate = self.candidates[index]
        _set_text(self.candidate_detail, self._candidate_detail_text(candidate))
        self._reset_review()

    # -------------------------------------------------------------- 审核与保存
    def _reset_review(self) -> None:
        if not hasattr(self, "confirm_var"):
            return
        candidate = self._selected_candidate()
        for field in rs.CANDIDATE_FIELDS:
            self.adopt_vars[field].set(False)
            self.override_vars[field].set(False)
            available = bool(candidate is not None and candidate.field_value(field))
            state = "normal" if available else "disabled"
            self.adopt_checks[field].configure(state=state)
            self.override_checks[field].configure(state=state)
        self.confirm_var.set(False)
        self._update_review_hint()

    def _on_review_toggle(self) -> None:
        # 任何采纳/覆盖选择变化后，之前给的“确认”都不再有效，必须重新核对勾选。
        self.confirm_var.set(False)
        self._update_review_hint()

    def _selected_fields(self) -> List[str]:
        return [field for field in rs.CANDIDATE_FIELDS if self.adopt_vars[field].get()]

    def _update_review_hint(self) -> None:
        fields = self._selected_fields()
        if not self.candidate_vars_ready():
            self.review_hint_var.set("先识别或输入文字并生成候选；候选不会自动采纳。")
            return
        if not fields:
            self.review_hint_var.set("尚未勾选采纳字段。只有勾选的字段才会写入补丁；空字段不可选。")
            return
        names = "、".join(str(rs.CANDIDATE_FIELD_LABELS[field]) for field in fields)
        needs_override = [
            str(rs.CANDIDATE_FIELD_LABELS[field]) for field in fields
            if self._field_platform_states.get(field, "missing") not in ("missing", "")
        ]
        if needs_override:
            self.review_hint_var.set(f"已选择：{names}。其中「{'、'.join(needs_override)}」平台原始已有内容，必须同时勾选对应的「覆盖」并在预览中核对差异。")
        else:
            self.review_hint_var.set(f"已选择：{names}。所选字段均为平台原始缺漏，将按补缺写入；仍需逐项核对并勾选下方确认。")

    def candidate_vars_ready(self) -> bool:
        return bool(hasattr(self, "adopt_vars") and self.adopt_vars)

    def _build_patch(self) -> Dict[str, Any]:
        candidate = self._selected_candidate()
        if candidate is None:
            raise rs.CandidateError("请先选择一条候选。OCR 结果只是识别文字，不是候选题解。")
        fields = self._selected_fields()
        overrides = {field: bool(self.override_vars[field].get()) for field in fields}
        return rs.build_candidate_patch(
            self.report, self.question, candidate, selected_fields=fields,
            confirmed=bool(self.confirm_var.get()),
            provider=self.last_search_provider or candidate.provider,
            ocr_provider=self.last_ocr_provider if self.last_ocr_result is not None else "",
            overrides=overrides, existing=self.existing,
        )

    def _show_patch_error(self, exc: Exception, title: str) -> None:
        if isinstance(exc, rs.CandidateError):
            messagebox.showwarning("尚未满足采纳条件", str(exc), parent=self)
        elif isinstance(exc, rp.PatchValidationError):
            messagebox.showerror(title, "\n".join(f"• {item}" for item in exc.errors), parent=self)
        else:
            messagebox.showerror(title, str(exc), parent=self)

    def _preview_candidate(self) -> None:
        if self._busy:
            return
        try:
            patch = self._build_patch()
            draft = copy.deepcopy(patch)
            draft["enabled"] = True
            merged = ws.preview_patch(self.report, draft)
        except (rs.CandidateError, rp.PatchValidationError, ValueError) as exc:
            self._show_patch_error(exc, "无法预览候选补丁")
            return
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("无法预览候选补丁", str(exc), parent=self)
            return
        target_qid = str(self.question.get("question_id") or "")
        new_q = next((q for q in merged.get("questions") or [] if str(q.get("question_id") or "") == target_qid), None)
        if new_q is None:
            messagebox.showerror("无法预览候选补丁", "补丁合并后找不到本题。", parent=self)
            return
        from .report_completion_ui import PreviewDialog, describe_question
        text = (
            "预览只在内存中把本次候选补丁合并到平台原始报告，尚未写入任何文件，也不会自动保存。\n"
            "保存后还会与补丁库中其他启用补丁一起按规则合并；返回本窗口后仍需点击「确认采纳并保存补丁」。\n\n"
            + describe_question(new_q)
        )
        PreviewDialog(self, "候选补丁预览（尚未保存）", text)

    def _save_candidate(self) -> None:
        if self._busy:
            return
        try:
            patch = self._build_patch()
            self.workspace.store.import_patch(patch)
        except (rs.CandidateError, rp.PatchValidationError, ValueError) as exc:
            self._show_patch_error(exc, "保存候选补丁失败")
            return
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存候选补丁失败", str(exc), parent=self)
            return
        self.saved_patch = patch
        self.destroy()


__all__ = ["ProviderConfigDialog", "ReportSearchDialog"]
