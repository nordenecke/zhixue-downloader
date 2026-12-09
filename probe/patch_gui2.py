"""补丁 2：全选/反选只作用于「当前筛选可见的行」，计数里显示已选数量。

用法：python probe/patch_gui2.py
"""

from __future__ import annotations

import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "zx" / "gui.py"

PATCHES: list[tuple[str, str]] = []

# 1) CheckTree：可见行 + 只对可见行操作
PATCHES.append(
    (
        '    def all_iids(self) -> List[str]:\n'
        '        return list(self._values.keys())\n'
        '\n'
        '    def set_all(self, flag: bool) -> None:\n'
        '        for iid in self.all_iids():\n'
        '            self.set_checked(iid, flag)\n'
        '\n'
        '    def invert(self) -> None:\n'
        '        for iid in self.all_iids():\n'
        '            self.set_checked(iid, self._values[iid].get("sel") != "☑")\n',
        '    def all_iids(self) -> List[str]:\n'
        '        return list(self._values.keys())\n'
        '\n'
        '    def visible_iids(self) -> List[str]:\n'
        '        """当前真正显示在表格里的行（被筛选隐藏的不算）。"""\n'
        '        return list(self.tree.get_children(""))\n'
        '\n'
        '    def set_all(self, flag: bool, visible_only: bool = False) -> None:\n'
        '        targets = self.visible_iids() if visible_only else self.all_iids()\n'
        '        for iid in targets:\n'
        '            self.set_checked(iid, flag)\n'
        '\n'
        '    def invert(self, visible_only: bool = False) -> None:\n'
        '        targets = self.visible_iids() if visible_only else self.all_iids()\n'
        '        for iid in targets:\n'
        '            self.set_checked(iid, self._values[iid].get("sel") != "☑")\n'
        '\n'
        '    def checked_count(self) -> int:\n'
        '        return sum(1 for v in self._values.values() if v.get("sel") == "☑")\n',
    )
)

# 2) 三个「全选」按钮只对可见行生效
PATCHES.append(
    (
        'ttk.Button(bar, text="全选", command=lambda: self.exam_tree.set_all(True)).pack(side="left", padx=2)',
        'ttk.Button(bar, text="全选", command=lambda: self.exam_tree.set_all(True)).pack(side="left", padx=2)',
    )
)
PATCHES.append(
    (
        'ttk.Button(bar, text="全选", command=lambda: self.paper_tree.set_all(True)).pack(side="left", padx=6)',
        'ttk.Button(bar, text="全选(当前筛选)", command=lambda: self.paper_tree.set_all(True, True)).pack(\n'
        '            side="left", padx=6\n'
        '        )',
    )
)

# 3) 计数里带「已选」
PATCHES.append(
    (
        '        self.paper_count.configure(text=f"显示 {visible} / {len(self.paper_rows)} 份")\n',
        '        self.paper_count.configure(\n'
        '            text=f"显示 {visible} / {len(self.paper_rows)} 份 · 已选 {self.paper_tree.checked_count()}"\n'
        '        )\n',
    )
)
PATCHES.append(
    (
        '        self.error_count.configure(text=f"显示 {visible} / {len(self.paper_rows)} 份试卷")\n',
        '        self.error_count.configure(\n'
        '            text=f"显示 {visible} / {len(self.paper_rows)} 份 · 已选 {self.error_tree.checked_count()}"\n'
        '        )\n',
    )
)

# 4) 勾选变化时刷新计数（点勾选列后）
PATCHES.append(
    (
        '        self.tree.bind("<Button-1>", self._on_click, add="+")\n',
        '        self.tree.bind("<Button-1>", self._on_click, add="+")\n'
        '        self.on_change: Optional[Callable[[], None]] = None\n',
    )
)
PATCHES.append(
    (
        '        self.update_row(iid, sel="☑" if flag else "☐")\n',
        '        self.update_row(iid, sel="☑" if flag else "☐")\n'
        '        if self.on_change is not None:\n'
        '            self.on_change()\n',
    )
)

# 5) App 里给两个表格挂上计数刷新
PATCHES.append(
    (
        '        self.paper_tree.pack(fill="both", expand=True)\n',
        '        self.paper_tree.on_change = self.refresh_counts\n'
        '        self.paper_tree.pack(fill="both", expand=True)\n',
    )
)
PATCHES.append(
    (
        '        self.error_tree.pack(fill="both", expand=True)\n',
        '        self.error_tree.on_change = self.refresh_counts\n'
        '        self.error_tree.pack(fill="both", expand=True)\n',
    )
)

# 6) refresh_counts 方法（顺便让错题本按科目过滤后仍能全选可见行）
PATCHES.append(
    (
        '    def subject_values(self) -> List[str]:\n',
        '    def refresh_counts(self) -> None:\n'
        '        shown_paper = len(self.paper_tree.visible_iids())\n'
        '        self.paper_count.configure(\n'
        '            text=f"显示 {shown_paper} / {len(self.paper_rows)} 份 · 已选 {self.paper_tree.checked_count()}"\n'
        '        )\n'
        '        shown_error = len(self.error_tree.visible_iids())\n'
        '        self.error_count.configure(\n'
        '            text=f"显示 {shown_error} / {len(self.paper_rows)} 份 · 已选 {self.error_tree.checked_count()}"\n'
        '        )\n'
        '\n'
        '    def subject_values(self) -> List[str]:\n',
    )
)

# 7) 「全选有错题」也只选可见行
PATCHES.append(
    (
        '    def select_with_topics(self) -> None:\n'
        '        for iid in self.error_tree.all_iids():\n',
        '    def select_with_topics(self) -> None:\n'
        '        for iid in self.error_tree.visible_iids():\n',
    )
)


def main() -> int:
    text = TARGET.read_text(encoding="utf-8")
    missed = []
    for old, new in PATCHES:
        if old == new or new in text:
            continue
        if old not in text:
            missed.append(old.splitlines()[0])
            continue
        text = text.replace(old, new, 1)
    TARGET.write_text(text, encoding="utf-8")
    if missed:
        print("✗ 未匹配：")
        for item in missed:
            print("   ", item)
        return 1
    print(f"✓ 补丁 2 完成：{TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
