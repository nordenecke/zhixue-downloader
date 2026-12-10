"""给使用手册生成 CLI 截图：开一个独立控制台窗口跑演示脚本，再裁窗口截图。"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PIL import ImageGrab

OUT = Path("docs/images")
TITLE = "智学网 CLI 演示"
user32 = ctypes.windll.user32

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # noqa: BLE001
    pass


def find_window(title: str) -> int:
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):  # noqa: ANN001
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.startswith(title):
                found.append(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    return found[0] if found else 0


def shot(title: str, script: str, wait: float, name: str) -> None:
    # 先关掉上一条演示窗口，避免抓到旧窗口
    old = find_window(title)
    if old:
        user32.PostMessageW(old, 0x0010, 0, 0)
        time.sleep(1.0)
    proc = subprocess.Popen(
        ["cmd", "/c", "start", TITLE, "cmd", "/k", f"call {script}"],
        cwd=str(Path.cwd()),
    )
    time.sleep(wait)
    hwnd = find_window(TITLE)
    if not hwnd:
        print("window not found", script)
        return
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.2)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    img = ImageGrab.grab(all_screens=True).crop(
        (rect.left, rect.top, rect.right, rect.bottom)
    )
    img.save(OUT / name)
    print(name, img.size)
    user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    proc.wait(timeout=10)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    import os
    only = os.environ.get("ONLY")
    if not only or only == "status":
        shot(TITLE, "probe\\cli_shot_status.cmd", 14, "07-cli-status.png")
    if not only or only == "pipe":
        shot(TITLE, "probe\\cli_shot_pipe.cmd", 26, "08-cli-pipe.png")
    if not only or only == "tree":
        shot(TITLE, "probe\\cli_shot_tree.cmd", 9, "09-tree.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
