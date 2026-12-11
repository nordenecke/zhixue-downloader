"""打 onedir 绿色包：dist/zhixue-downloader-<版本>-win64.zip（版本取自源码）。"""

from __future__ import annotations

import hashlib
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _version() -> str:
    text = (ROOT / "zhixue_downloader.py").read_text(encoding="utf-8", errors="ignore")
    match = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise SystemExit("读不到 VERSION")
    return match.group(1)


VERSION = _version()
BUNDLE = ROOT / "dist" / f"zhixue-downloader-v{VERSION}"

PS1 = r"""$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $here "zhixue-gui\zhixue-gui.exe"
if (-not (Test-Path $exe)) { Write-Host "找不到 $exe"; exit 1 }
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")
$start = Join-Path ([Environment]::GetFolderPath("Programs")) "智学网下载器"
New-Item -ItemType Directory -Force -Path $start | Out-Null
foreach ($pair in @(@($desktop, "智学网下载器"), @($start, "智学网下载器"))) {
    $lnk = Join-Path $pair[0] ($pair[1] + ".lnk")
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $exe
    $s.WorkingDirectory = Join-Path $here "zhixue-gui"
    $s.IconLocation = $exe
    $s.Description = "智学网下载器"
    $s.Save()
    Write-Host "已创建 $lnk"
}
$cli = Join-Path $here "zhixue-cli\zhixue-cli.exe"
$lnk2 = Join-Path $start "智学网下载器-命令行.lnk"
$s2 = $shell.CreateShortcut($lnk2)
$s2.TargetPath = $cli
$s2.WorkingDirectory = Join-Path $here "zhixue-cli"
$s2.Save()
Write-Host "已创建 $lnk2"
Write-Host "完成。双击桌面「智学网下载器」即可。"
"""

CMD = """@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-shortcuts.ps1"
pause
"""

README = """智学网下载器 v3.1.1（免安装 / 绿色版）
=====================================

用法
----
1. 把整个文件夹解压到任意位置（不要只拷 exe，zhixue-gui 与 zhixue-cli 两个目录要一起留着）。
2. 双击 zhixue-gui\\zhixue-gui.exe 直接运行（无需安装、无需管理员）。
3. 想建桌面/开始菜单快捷方式：双击「创建快捷方式.cmd」。
4. 命令行用户：zhixue-cli\\zhixue-cli.exe --help。

为什么改成分目录
----------------
v3.1 及以前的单文件 exe 每次启动都要把自己解压到 %TEMP%，部分安全软件会拦截
「往临时目录写 dll」的行为，表现为弹窗 Could not create temporary directory!。
本版改成 onedir（exe + _internal 目录），启动时不再写临时目录，双击即开。

依赖
----
- Word 导出需要 pandoc；PDF 需要 pandoc + 本机 Chrome 或 Edge（缺了自动降级）。
- 首次运行会在程序目录旁生成 zhixue_config.json（存放 token，注意别外传）。

详细说明见 docs\\产品使用手册.md 与 .pdf。
"""


def main() -> int:
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)
    for name in ("zhixue-gui", "zhixue-cli"):
        shutil.copytree(ROOT / "dist_onedir" / name, BUNDLE / name)

    (BUNDLE / "make-shortcuts.ps1").write_bytes(b"\xef\xbb\xbf" + PS1.replace("\n", "\r\n").encode("utf-8"))
    (BUNDLE / "创建快捷方式.cmd").write_bytes(CMD.replace("\n", "\r\n").encode("utf-8"))
    (BUNDLE / "使用说明.txt").write_text(README, encoding="utf-8")
    unblock = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "echo 解除从网上下载后带的「锁定」标记（否则首次运行可能弹 SmartScreen）…\r\n"
        'powershell -NoProfile -Command "Get-ChildItem -LiteralPath \'%~dp0\' -Recurse -File | Unblock-File"\r\n'
        "echo 完成。\r\n"
        "pause\r\n"
    )
    (BUNDLE / "首次运行-解除锁定.cmd").write_bytes(unblock.encode("gbk", errors="replace"))

    docs = BUNDLE / "docs"
    docs.mkdir()
    shutil.copy(ROOT / "docs" / "产品使用手册.md", docs / "产品使用手册.md")
    shutil.copy(ROOT / "docs" / "产品使用手册.pdf", docs / "产品使用手册.pdf")

    zip_path = ROOT / "dist" / f"zhixue-downloader-v{VERSION}-win64.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(BUNDLE.rglob("*")):
            if f.is_file():
                z.write(f, Path(BUNDLE.name) / f.relative_to(BUNDLE))

    size = zip_path.stat().st_size
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (zip_path.with_suffix(".zip.sha256")).write_text(
        f"{digest}  {zip_path.name}\n", encoding="utf-8"
    )
    print(f"zip {size} bytes ({size / 1048576:.1f} MB)")
    print(f"sha256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
