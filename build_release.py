"""打发布包：绿色版 zip + 安装器 setup.exe + 校验文件。

用法::

    python build_release.py            # 用 dist 里现成的 exe 打包（先跑 build_exe.py）
    python build_release.py --build    # 先重新打 exe 再打包

产物（dist/）::

    zhixue-downloader-<ver>-win64.zip        绿色版
    zhixue-downloader-<ver>-setup.exe        安装器（内含 payload.zip）
    zhixue-downloader-<ver>-win64.sha256
    zhixue-downloader-<ver>-setup.sha256
    RELEASE-<ver>.md                         发行说明草稿（填 hash 后可直接贴到 Gitea）
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
DOCS = ROOT / "docs"
GUIDE_MD = DOCS / "产品使用手册.md"
GUIDE_PDF = DOCS / "产品使用手册.pdf"
CONFIG = ROOT / "zhixue_config.json"


def version() -> str:
    text = (ROOT / "zhixue_downloader.py").read_text(encoding="utf-8")
    match = re.search(r'VERSION\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_readme(dist_dir: Path, ver: str, name: str = "README-发布说明.txt") -> Path:
    text = f"""智学网下载器 v{ver}（Windows x64）
================================
zhixue-gui.exe   图形界面，双击即用
zhixue-cli.exe   命令行，功能与 GUI 完全一致
zhixue_config.json  配置样例（首次运行后可自动生成）

首次运行前请阅读 docs/产品使用手册.md（或同名 PDF）：
  - 单文件 exe 需要可写的 %TEMP%：临时不可写时报
    "Could not create temporary directory!"，把 TMP/TEMP 指到可写目录即可。
  - Word/PDF 需要外部 pandoc 与本机 Chrome，缺失时自动降级。

快速自检：
  .\\zhixue-cli.exe --version
  .\\zhixue-cli.exe status
"""
    path = dist_dir / name
    path.write_text(text, encoding="utf-8")
    return path


def make_payload(ver: str) -> Path:
    """安装器内置的 payload.zip：解压即得到完整程序目录。"""
    payload = ROOT / "installer" / "payload.zip"
    items = [
        (DIST / "zhixue-gui.exe", "zhixue-gui.exe"),
        (DIST / "zhixue-cli.exe", "zhixue-cli.exe"),
        (CONFIG, "zhixue_config.json"),
        (write_readme(DIST, ver), "README-发布说明.txt"),
    ]
    if GUIDE_MD.exists():
        items.append((GUIDE_MD, "docs/产品使用手册.md"))
    if GUIDE_PDF.exists():
        items.append((GUIDE_PDF, "docs/产品使用手册.pdf"))

    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, arc in items:
            if not src.exists():
                raise FileNotFoundError(src)
            zf.write(src, arc)
    print(f"payload: {payload} ({payload.stat().st_size / 1048576:.1f} MB)")
    return payload


def make_setup(ver: str, payload: Path) -> Path:
    """用 PyInstaller 把 installer.py + payload.zip 打成单文件安装器。"""
    from PyInstaller.__main__ import run as pyinstaller_run

    name = f"zhixue-downloader-v{ver}-setup"
    work = ROOT / "build" / "installer"
    pyinstaller_run(
        [
            str(ROOT / "installer" / "installer.py"),
            "--onefile",
            "--windowed",
            "--name", name,
            "--distpath", str(DIST),
            "--workpath", str(work),
            "--specpath", str(work),
            "--add-data", f"{payload}{__import__('os').pathsep}.",
            "--noconfirm",
            "--log-level", "WARN",
        ]
    )
    setup = DIST / f"{name}.exe"
    if not setup.exists():
        raise RuntimeError("安装器没有产出")
    print(f"setup: {setup} ({setup.stat().st_size / 1048576:.1f} MB)")
    return setup


def make_green_zip(ver: str) -> Path:
    out = DIST / f"zhixue-downloader-v{ver}-win64.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name in ("zhixue-gui.exe", "zhixue-cli.exe", "zhixue_config.json", "README-发布说明.txt"):
            zf.write(DIST / name, name)
        for doc in (GUIDE_MD, GUIDE_PDF):
            if doc.exists():
                zf.write(doc, f"docs/{doc.name}")
        release = DIST / f"RELEASE-v{ver}.md"
        if release.exists():
            zf.write(release, release.name)
    print(f"green: {out} ({out.stat().st_size / 1048576:.1f} MB)")
    return out


def make_release_note(ver: str, assets: dict[str, Path]) -> Path:
    lines = [
        f"# 智学网下载器 v{ver}",
        "",
        "## 本版新增",
        "",
        "- **学情报告批量导出**：新增「学情报告」页签与 `reports` / `export-reports` 子命令，"
        "可整站拉取考试报告与作业报告（近 1/2/3 学年），一份报告 = 成绩概览 + 逐题作答 + 错题明细 "
        "+ 知识点掌握 + 作答原卷，导出 md/json/docx/pdf 并带图片。",
        "- **解析缺失不再跳过整份导出**：老师未发布解析的卷子照常导出——顶部一条"
        "「解析缺失提示」写明科目与题数；逐题表结构保留，「解析」列逐题标 `解析暂缺`；"
        "连题级数据都没有时用题号/题型/难度/得分补占位行；概览与作答原卷不受影响。"
        "JSON 同步给出 `analysisMissing` / `missingTopics` / `noMainData`。",
        "- 版本号统一到 3.1（GUI 标题、`--version`、安装器登记）。",
        "",
        "## 下载",
        "",
    ]
    for name, path in assets.items():
        size = path.stat().st_size / 1048576
        digest = sha256(path)
        lines.append(f"- `{name}`（{size:.1f} MB）")
        lines.append(f"  - sha256：`{digest}`")
    lines += [
        "",
        "## 说明",
        "",
        "- 单文件 exe 启动时需要可写的 `%TEMP%`；不可写时把 `TMP`/`TEMP` 指到可写目录。",
        "- Word/PDF 需要外部 `pandoc` 与本机 Chrome/Edge，缺失时 PDF 自动降级为图片版。",
        "- 网页 token 约 24 小时；试卷库 AT 约 10 天，过期重抓一次。",
        "- 仅用于导出本人账号数据，请遵守智学网服务条款，不要高频请求。",
        "",
        "详细说明见仓库内 `docs/产品使用手册.md` 与 `README.md`。",
        "",
    ]
    path = DIST / f"RELEASE-v{ver}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"note: {path}")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="打发布包")
    parser.add_argument("--build", action="store_true", help="先重新打 exe")
    parser.add_argument("--skip-setup", action="store_true", help="只打绿色版（不重建安装器）")
    args = parser.parse_args()

    if args.build:
        import build_exe

        for target in ("cli", "gui"):
            build_exe.build(target)

    ver = version()
    for exe in ("zhixue-gui.exe", "zhixue-cli.exe"):
        if not (DIST / exe).exists():
            print(f"缺少 {DIST / exe}，先运行 python build_exe.py")
            return 1

    assets: dict[str, Path] = {}
    if not args.skip_setup:
        payload = make_payload(ver)
        setup = make_setup(ver, payload)
        assets[setup.name] = setup
    green = make_green_zip(ver)
    assets[green.name] = green

    for name, path in assets.items():
        digest = sha256(path)
        (DIST / f"{Path(name).stem}.sha256").write_text(f"{digest}  {name}\n", encoding="utf-8")
        print(f"sha256 {digest}  {name}")

    make_release_note(ver, assets)
    print("\n完成，产物在 dist/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
