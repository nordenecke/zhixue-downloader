"""导出目录的可写性预检与自动回退。

背景（2026-12-11 实测）：安全软件（本机火绒）会拦未签名的打包 exe 往
`文档`/`桌面` 这类受保护目录写文件，表现是 `PermissionError: [WinError 5] 拒绝访问`。
用户看到的就是「点导出，什么都没生成，弹一个 PermissionError」。

这里做两件事：
1. ``probe_writable`` 先把目标目录真写一次（建目录 + 写探针 + 删除）；
2. 不可写时自动退到 ``%LOCALAPPDATA%\\zhixue-downloader\\导出``，并把原因带回去给界面显示。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Tuple


def probe_writable(path: Path) -> Tuple[bool, str]:
    """真写一次探针；返回 (是否可写, 错误说明)。"""
    target = Path(path)
    probe = target / f".zx-write-{os.getpid()}.tmp"
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
        return True, ""
    except OSError as exc:
        return False, f"{exc.__class__.__name__}: {exc}"


def fallback_root() -> Path:
    """受保护目录写不了时的落脚点：本地应用数据目录。"""
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or ""
    base = Path(local) if local else Path.home() / ".zhixue-downloader"
    return base / "zhixue-downloader" / "导出"


def resolve_root(root: Path) -> Tuple[Path, Optional[str]]:
    """返回 (实际可用目录, 提示语)。提示语非空表示发生了回退，界面应展示。"""
    ok, err = probe_writable(root)
    if ok:
        return Path(root), None

    alt = fallback_root()
    ok2, err2 = probe_writable(alt)
    if ok2:
        return alt, (
            f"导出目录写不进去（{err}）。\n\n"
            f"常见原因：安全软件（火绒/Defender）拦了未签名程序的写入。\n"
            f"本次已自动改存到：{alt}\n\n"
            "想存回原目录：把程序加入安全软件的信任区，或在导出时重新选一个目录。"
        )
    raise RuntimeError(f"导出目录不可写：{root}（{err}）；备用目录也不可用：{alt}（{err2}）")
