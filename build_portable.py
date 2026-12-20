"""打包「bat + 本机 Python」绿色版。

不依赖 PyInstaller：目标机器只要装了 Python 3.10+，双击 start-gui.bat 即可运行。
依赖全部放在 vendor/（pip --target），由启动脚本塞进 PYTHONPATH。

用法：
    python build_portable.py            # 生成 dist/zhixue-downloader-v<版本>-portable.zip
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
# 采用白名单：仓库根目录同时放本机导出、同步副本、日志和临时资料，这些绝不能
# 因为“复制整棵目录”被顺手打进公开安装包。新增运行时代码目录时在这里显式登记。
ROOT_DIRS = ("zx",)
ROOT_FILES = {
    "zhixue_downloader.py", "zhixue_gui.py",
    "requirements.txt", "requirements-pdf.txt", "README.md", "LICENSE",
    "start-gui.bat", "start-cli.bat", "install-deps.bat", "诊断.bat",
}
# docs/ 还存有含账号数据的核对报告、调研截图和未公开计划，只随包发布用户手册。
PUBLIC_DOCS = ("产品使用手册.md", "产品使用手册.pdf")
COPY_IGNORE = ("__pycache__", "*.pyc", "*.pyo")


def version() -> str:
    text = (ROOT / "zhixue_downloader.py").read_text(encoding="utf-8")
    match = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return match.group(1) if match else "0.0"


def copy_tree(src: Path, dst: Path) -> None:
    for name in ROOT_DIRS:
        item = src / name
        if not item.is_dir():
            continue
        shutil.copytree(item, dst / name, ignore=shutil.ignore_patterns(*COPY_IGNORE), dirs_exist_ok=True)
    for name in sorted(ROOT_FILES):
        item = src / name
        if item.is_file():
            shutil.copy2(item, dst / name)


def main() -> int:
    ver = version()
    folder_name = f"zhixue-downloader-v{ver}-portable"
    # 先在 out/ 里组装，再整体复制到 dist/，避免删不掉被锁的 vendor\*.pyd
    BUILD = ROOT / "out" / "portable_build"
    if BUILD.exists():
        shutil.rmtree(BUILD, ignore_errors=True)
    out_dir = BUILD / folder_name
    out_dir.mkdir(parents=True, exist_ok=True)

    copy_tree(ROOT, out_dir)
    vendor_src = ROOT / "vendor"
    if not vendor_src.exists():
        print("vendor/ 不存在，先跑：python -m pip install -r requirements.txt -r requirements-pdf.txt --target vendor")
        return 1
    shutil.copytree(vendor_src, out_dir / "vendor", ignore=shutil.ignore_patterns(*COPY_IGNORE), dirs_exist_ok=True)

    docs_src = ROOT / "docs"
    if docs_src.exists():
        (out_dir / "docs").mkdir(exist_ok=True)
        for name in PUBLIC_DOCS:
            item = docs_src / name
            if item.is_file():
                shutil.copy2(item, out_dir / "docs" / item.name)

    readme = out_dir / "使用说明.txt"
    readme.write_text(
        f"""智学网下载器 {ver}（绿色版，需要本机 Python 3.10+）
================================================

1. 双击 install-deps.bat —— 只有换机器/升级时才需要（依赖已在 vendor\\ 里，通常会秒过）
2. 双击 start-gui.bat    —— 打开图形界面
   双击 start-cli.bat    —— 打开命令行（后面可跟参数，如 start-cli.bat status）
3. 登录：点顶部「从 Edge 获取」，首次会弹出浏览器窗口，登录一次即可（约有效 24 小时）

为什么是 bat 而不是 exe：
  未签名的 exe 会被安全软件拦「写用户目录 / 起子进程」，表现是到处 WinError 5、
  浏览器起不来。用本机 python.exe 跑源码不会有这些问题。
  想改成 exe：python build_exe.py（产物在 dist\\onedir\\），但不建议在有火绒的机器上用。

导出目录：默认在程序目录下的「导出\\」；也可以在导出时选择其它目录。
""",
        encoding="utf-8",
    )

    zip_path = DIST / f"{folder_name}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(out_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(out_dir.parent))
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (zip_path.with_suffix(".zip.sha256")).write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    size = zip_path.stat().st_size / 1024 / 1024
    print(f"目录：{out_dir}")
    print(f"压缩包：{zip_path}  {size:.1f} MB")
    print(f"sha256：{digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
