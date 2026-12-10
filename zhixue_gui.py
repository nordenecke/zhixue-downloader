"""图形界面入口（打包成 zhixue-gui.exe 用）。

命令行版请用 ``zhixue_downloader.py``（打包成 zhixue-cli.exe）。
这里只做一件事：读配置、起窗口，出错时用消息框提示，避免 windowed 模式下静默崩溃。
"""

from __future__ import annotations

import sys


def _config_path(argv):
    """支持 `zhixue-gui.exe --config D:\\x.json`。"""
    if "--config" in argv:
        index = argv.index("--config")
        if index + 1 < len(argv):
            return argv[index + 1]
    return None


def _fatal(message: str) -> None:
    print(message, file=sys.stderr)
    try:  # windowed 模式没有控制台，尽量弹个框
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("智学网下载器", message)
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        from zx.config import Config
        from zx.gui import main as gui_main

        gui_main(Config.load(_config_path(argv)))
        return 0
    except Exception as exc:  # noqa: BLE001 - 窗口程序崩溃要能看到原因
        import traceback

        _fatal(f"启动失败：{exc}\n\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
