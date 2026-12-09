"""补丁 3：窗口按屏幕可用区域自适应并居中（高缩放下不超出屏幕）。

用法：python probe/patch_gui3.py
"""

from __future__ import annotations

import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "zx" / "gui.py"

PATCHES: list[tuple[str, str]] = []

PATCHES.append(
    (
        'def enable_dpi_awareness() -> float:\n',
        'def _work_area() -> Optional[Tuple[int, int, int, int]]:\n'
        '    """Windows 桌面可用区域 (left, top, right, bottom)，不含任务栏。"""\n'
        '    if sys.platform != "win32":\n'
        '        return None\n'
        '\n'
        '    class _Rect(ctypes.Structure):\n'
        '        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),\n'
        '                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]\n'
        '\n'
        '    rect = _Rect()\n'
        '    try:\n'
        '        # SPI_GETWORKAREA = 48\n'
        '        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):\n'
        '            return rect.left, rect.top, rect.right, rect.bottom\n'
        '    except Exception:  # noqa: BLE001\n'
        '        pass\n'
        '    return None\n'
        '\n'
        '\n'
        'def enable_dpi_awareness() -> float:\n',
    )
)

PATCHES.append(
    (
        '        self.geometry(f"{int(1180 * self.scale)}x{int(760 * self.scale)}")\n'
        '        self.minsize(int(940 * self.scale), int(600 * self.scale))\n',
        '        self._fit_window()\n'
        '        self.minsize(int(940 * self.scale), int(600 * self.scale))\n',
    )
)

PATCHES.append(
    (
        '    # ------------------------------------------------------------- 界面搭建\n',
        '    def _fit_window(self) -> None:\n'
        '        """按屏幕可用区域决定窗口大小并居中，避免 200% 缩放下窗口撑出屏幕。"""\n'
        '        width = int(1180 * self.scale)\n'
        '        height = int(760 * self.scale)\n'
        '        area = _work_area()\n'
        '        if not area:\n'
        '            self.geometry(f"{width}x{height}")\n'
        '            return\n'
        '        left, top, right, bottom = area\n'
        '        avail_w, avail_h = max(1, right - left), max(1, bottom - top)\n'
        '        width = min(width, int(avail_w * 0.94))\n'
        '        height = min(height, int(avail_h * 0.94))\n'
        '        x = left + max(0, (avail_w - width) // 2)\n'
        '        y = top + max(0, (avail_h - height) // 2)\n'
        '        self.geometry(f"{width}x{height}+{x}+{y}")\n'
        '\n'
        '    # ------------------------------------------------------------- 界面搭建\n',
    )
)


def main() -> int:
    text = TARGET.read_text(encoding="utf-8")
    missed = []
    for old, new in PATCHES:
        if new in text:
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
    print(f"✓ 补丁 3 完成：{TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
