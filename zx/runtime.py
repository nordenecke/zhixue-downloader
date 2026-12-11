"""运行期兜底：给「写不了 %TEMP%」的机器找一个能用的临时目录。

背景（2026-12-11 实测）：火绒会拦未签名的打包 exe 往 `%TEMP%` 写文件，
表现为 PyInstaller onefile 报 `Could not create temporary directory!`，
而 onedir 虽然能启动，但 `tempfile.gettempdir()` 会抛
`FileNotFoundError: No usable temporary directory found`。
这里在进程启动时把 `tempfile.tempdir` 和 TMP/TEMP 指到一个确实能写的目录，
后续所有子进程（pandoc / chrome / 解包）也跟着受益。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

_cached: Optional[Path] = None


def _candidates() -> list[Path]:
    items: list[Path] = []
    if getattr(sys, "frozen", False):
        items.append(Path(sys.executable).resolve().parent / "tmp")
    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        items.append(Path(local) / "zhixue-downloader" / "tmp")
    items.append(Path.home() / ".zhixue-downloader" / "tmp")
    items.append(Path.cwd() / ".zx-tmp")
    return items


def ensure_writable_temp() -> Path:
    """确保 tempfile 可用；返回最终使用的目录（失败时退回系统默认）。"""
    global _cached
    if _cached is not None:
        return _cached

    try:
        current = Path(tempfile.gettempdir())
        probe = current / f".zx-probe-{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink()
        _cached = current
        return current
    except Exception:  # noqa: BLE001 - 任何异常都说明用不了
        pass

    for folder in _candidates():
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / f".zx-probe-{os.getpid()}"
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError:
            continue
        tempfile.tempdir = str(folder)
        os.environ["TMP"] = str(folder)
        os.environ["TEMP"] = str(folder)
        _cached = folder
        return folder

    _cached = Path(tempfile.gettempdir())
    return _cached


def temp_dir() -> Path:
    """取一个可写的临时目录（必要时自动探测）。"""
    return ensure_writable_temp()
