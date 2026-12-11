"""把项目打成两个独立 exe：``dist/zhixue-cli.exe``（命令行）与 ``dist/zhixue-gui.exe``（图形界面）。

用法::

    python build_exe.py              # 两个都打
    python build_exe.py --only cli   # 只打命令行版
    python build_exe.py --only gui   # 只打图形版

依赖：``pip install pyinstaller``（其余运行期依赖会被 PyInstaller 自动收集）。
pandoc / Chrome 属于**运行期外部依赖**，不打进 exe，见 README「导出依赖」。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

try:  # Windows 控制台默认 GBK，打包输出可能含非 GBK 字符
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
DIST_ONEDIR = ROOT / "dist_onedir"
BUILD = ROOT / "build"

# 只跟「抓包/开发」有关的模块，不打进发布包
EXCLUDES = [
    "qrcode", "IPython", "pytest", "pandas", "matplotlib",
    "PyQt5", "PyQt6", "PySide2", "PySide6", "wx",
]

CLI_EXCLUDES = EXCLUDES + ["tkinter"]

TARGETS = {
    "cli": {
        "script": "zhixue_downloader.py",
        "name": "zhixue-cli",
        "console": True,
        "excludes": CLI_EXCLUDES,
    },
    "gui": {
        "script": "zhixue_gui.py",
        "name": "zhixue-gui",
        "console": False,
        "excludes": EXCLUDES,
    },
}


def build(target: str) -> Path:
    """打包一个目标，返回产物路径。"""
    from PyInstaller.__main__ import run as pyinstaller_run

    spec = TARGETS[target]
    script = ROOT / spec["script"]
    if not script.exists():
        raise SystemExit(f"入口脚本不存在：{script}")

    onedir = os.environ.get("ZX_ONEDIR") == "1"
    args = [
        str(script),
        "--name", spec["name"],
        "--onedir" if onedir else "--onefile",
        "--console" if spec["console"] else "--windowed",
        "--noconfirm",
        "--clean",
        "--distpath", str(DIST_ONEDIR if onedir else DIST),
        "--workpath", str(BUILD / target),
        "--specpath", str(BUILD),
        "--log-level", "WARN",
    ]
    for module in spec["excludes"]:
        args += ["--exclude-module", module]

    print(f"[build] 打包 {spec['name']}（入口 {spec['script']}）…")
    started = time.time()
    pyinstaller_run(args)
    out_dir = DIST_ONEDIR if onedir else DIST
    exe = out_dir / (f"{spec['name']}.exe" if not onedir else str(Path(spec["name"]) / f"{spec['name']}.exe"))
    if not exe.exists():
        raise SystemExit(f"打包失败：没有生成 {exe}")
    if onedir:
        total = sum(f.stat().st_size for f in exe.parent.rglob("*") if f.is_file()) / 1024 / 1024
        print(f"[ok] {exe.parent.name}/  {total:.1f} MB  {time.time() - started:.0f}s")
    else:
        size = exe.stat().st_size / 1024 / 1024
        print(f"[ok] {exe.name}  {size:.1f} MB  {time.time() - started:.0f}s")
    return exe


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="打包智学网下载器 exe")
    parser.add_argument("--only", choices=sorted(TARGETS), help="只打其中一个")
    args = parser.parse_args(argv)

    if not DIST.exists():
        DIST.mkdir(parents=True)
    if BUILD.exists():
        shutil.rmtree(BUILD, ignore_errors=True)

    picked = [args.only] if args.only else list(TARGETS)
    built = [build(name) for name in picked]

    print("\n产物：")
    for path in built:
        print(f"  {path}  ({path.stat().st_size / 1024 / 1024:.1f} MB)")
    print("\n自检提醒：dist 目录里需要同时放 zhixue_config.json 才能直接用；")
    print("也可以首次运行时用 --config 指向别处，或让 GUI 在设置页保存。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
