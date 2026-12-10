"""智学网下载器安装程序（自包含，PyInstaller 单文件）。

用法：
    zhixue-downloader-v3.0-setup.exe               图形安装向导
    zhixue-downloader-v3.0-setup.exe /S            静默安装到默认目录
    zhixue-downloader-v3.0-setup.exe /S /DIR=...   静默安装到指定目录

安装内容：解压内置 payload.zip 到目标目录 + 开始菜单/桌面快捷方式 + 卸载登记
（HKCU，无需管理员权限）。
"""

from __future__ import annotations

import base64
import os
import winreg
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

APP_NAME = "智学网下载器"
APP_VERSION = "3.0"
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ZhixueDownloader"
UNINSTALL_NAME = "卸载智学网下载器.cmd"

DEFAULT_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "ZhixueDownloader"


# --------------------------------------------------------------------------- 基础
def payload_path() -> Path:
    """PyInstaller 解包目录或源码同级目录里的 payload.zip。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    for cand in (base / "payload.zip", Path(__file__).resolve().parent / "payload.zip"):
        if cand.exists():
            return cand
    raise FileNotFoundError("安装包缺少 payload.zip")


def powershell(script: str) -> int:
    # 用 -EncodedCommand（UTF-16LE base64）避免中文路径被命令行编码搞坏
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        print("PS rc=%d err=%s" % (proc.returncode, (proc.stderr or "")[-400:]), file=sys.stderr)
    return proc.returncode


def make_shortcut(lnk: Path, target: Path, workdir: Path, desc: str = "") -> None:
    """优先进程内 COM 写 .lnk（冻结 exe 起子进程会被安全软件拦）。"""
    lnk.parent.mkdir(parents=True, exist_ok=True)
    try:
        from shortcut import create_shortcut

        create_shortcut(lnk, target, workdir=workdir, description=desc)
        return
    except Exception as exc:  # noqa: BLE001
        print("COM 建快捷方式失败，改用 powershell：", exc, file=sys.stderr)

    script = (
        "$s=(New-Object -COM WScript.Shell).CreateShortcut('{lnk}');"
        "$s.TargetPath='{tgt}';$s.WorkingDirectory='{wd}';$s.Description='{desc}';"
        "$s.IconLocation='{tgt}';$s.Save()"
    ).format(lnk=lnk, tgt=target, wd=workdir, desc=desc)
    if powershell(script) != 0:
        raise RuntimeError("创建快捷方式失败：" + str(lnk))


def register_uninstall(target: Path) -> None:
    values = {
        "DisplayName": APP_NAME,
        "DisplayVersion": APP_VERSION,
        "Publisher": "zhixue-downloader",
        "InstallLocation": str(target),
        "DisplayIcon": str(target / "zhixue-gui.exe"),
        "UninstallString": f'"{target / UNINSTALL_NAME}"',
        "NoModify": 1,
        "NoRepair": 1,
    }
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_WRITE) as key:
        for name, value in values.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ if isinstance(value, str) else winreg.REG_DWORD, value)


def write_uninstaller(target: Path) -> None:
    """写卸载脚本：删快捷方式、注册表、目录自身（用 replace 拼，避免 % 转义）."""
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "echo 正在卸载 __APP__ …",
        'del "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\__APP__.lnk" 2>nul',
        'del "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\__APP__ - 命令行.lnk" 2>nul',
        'del "%USERPROFILE%\\Desktop\\__APP__.lnk" 2>nul',
        'reg delete "HKCU\\__REGKEY__" /f >nul 2>&1',
        'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\zhixue-gui.exe" /f >nul 2>&1',
        'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\zhixue-cli.exe" /f >nul 2>&1',
        "cd /d %TEMP%",
        "timeout /t 1 /nobreak >nul",
        'rd /s /q "__DIR__"',
    ]
    text = "\r\n".join(lines)
    text = text.replace("__APP__", APP_NAME).replace("__REGKEY__", REG_KEY).replace("__DIR__", str(target))
    (target / UNINSTALL_NAME).write_text(text + "\r\n", encoding="utf-8")


# --------------------------------------------------------------------------- 安装
def install(target: Path, *, desktop: bool = True, progress=None) -> list[str]:
    """解压 + 快捷方式 + 卸载登记；返回非致命警告列表。"""
    warnings: list[str] = []
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(payload_path()) as zf:
        names = zf.namelist()
        for index, name in enumerate(names, 1):
            zf.extract(name, target)
            if progress:
                progress(index / max(len(names), 1), name)

    exe = target / "zhixue-gui.exe"
    if not exe.exists():
        raise RuntimeError("解压后没找到 zhixue-gui.exe")

    start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    desktop_dir = Path(os.environ["USERPROFILE"]) / "Desktop"
    plans = [
        (start_menu / f"{APP_NAME}.lnk", exe, "智学网下载器"),
        (start_menu / f"{APP_NAME} - 命令行.lnk", target / "zhixue-cli.exe", "智学网下载器 CLI"),
    ]
    if desktop:
        plans.append((desktop_dir / f"{APP_NAME}.lnk", exe, APP_NAME))

    failed = 0
    for lnk, exe_path, desc in plans:
        try:
            make_shortcut(lnk, exe_path, target, desc)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            warnings.append(f"快捷方式没建成：{lnk.name}（{exc}）")
    if failed:
        warnings.append("可双击安装目录里的 make-shortcuts.cmd 补建，或直接把 zhixue-gui.exe 拖到桌面。")

    try:
        register_uninstall(target)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"卸载登记失败：{exc}")

    try:
        write_app_paths(target)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"App Paths 登记失败：{exc}")

    write_uninstaller(target)
    write_shortcut_helper(target)
    return warnings


def write_app_paths(target: Path) -> None:
    """让 Win+R 直接敲 zhixue-gui 就能启动（不依赖开始菜单快捷方式）。"""
    base = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for exe_name in ("zhixue-gui.exe", "zhixue-cli.exe"):
        key_path = base + "\\" + exe_name
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(target / exe_name))
            winreg.SetValueEx(key, "Path", 0, winreg.REG_SZ, str(target))


def write_shortcut_helper(target: Path) -> None:
    """安全软件拦快捷方式时，用户可以双击「创建快捷方式.cmd」补建。

    实现在 .ps1 里（PowerShell 对路径/中文/引号最省心），.cmd 只负责调用。
    """
    ps1 = r"""# 由智学网下载器安装包生成：在开始菜单和桌面重建快捷方式
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$shell = New-Object -ComObject WScript.Shell
$targets = @(
    @{ Link = (Join-Path ([Environment]::GetFolderPath("Programs")) "__APP__.lnk");            Exe = "zhixue-gui.exe" },
    @{ Link = (Join-Path ([Environment]::GetFolderPath("Programs")) "__APP__ - 命令行.lnk");  Exe = "zhixue-cli.exe" },
    @{ Link = (Join-Path ([Environment]::GetFolderPath("Desktop")) "__APP__.lnk");             Exe = "zhixue-gui.exe" }
)
foreach ($t in $targets) {
    $exe = Join-Path $here $t.Exe
    if (-not (Test-Path $exe)) { Write-Host "跳过（找不到 $exe）"; continue }
    try {
        $lnk = $shell.CreateShortcut($t.Link)
        $lnk.TargetPath = $exe
        $lnk.WorkingDirectory = $here
        $lnk.Description = "__APP__"
        $lnk.Save()
        Write-Host ("已创建：" + $t.Link)
    } catch {
        Write-Host ("失败：" + $t.Link + " -> " + $_.Exception.Message)
    }
}
Write-Host ""
Write-Host "完成。若开始菜单仍没有，把上面的失败信息发给作者。"
"""
    ps1 = ps1.replace("__APP__", APP_NAME)
    ps1_path = target / "make-shortcuts.ps1"
    ps1_path.write_bytes(b"\xef\xbb\xbf" + ps1.replace("\n", "\r\n").encode("utf-8"))

    cmd = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-shortcuts.ps1"\r\n'
        'if /i not "%1"=="nopause" pause\r\n'
    )
    (target / "make-shortcuts.cmd").write_bytes(cmd.encode("utf-8"))


def uninstall(target: Path) -> None:
    subprocess.Popen(["cmd", "/c", str(target / UNINSTALL_NAME)], close_fds=True)


# --------------------------------------------------------------------------- GUI
def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f"{APP_NAME} 安装向导 v{APP_VERSION}")
    root.geometry("620x430")
    root.resizable(False, False)
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass

    dir_var = tk.StringVar(value=str(DEFAULT_DIR))
    desk_var = tk.BooleanVar(value=True)
    launch_var = tk.BooleanVar(value=True)
    status = tk.StringVar(value="点击「开始安装」")

    tk.Label(root, text=f"{APP_NAME} {APP_VERSION}", font=("Microsoft YaHei UI", 16, "bold")).pack(
        pady=(18, 4)
    )
    tk.Label(
        root,
        text="把智学网的考试、试卷、错题本导出成 JSON / Markdown / Word / PDF。\n"
        "安装到当前用户目录，不需要管理员权限。",
        justify="left",
        fg="#555",
    ).pack(padx=24, anchor="w")

    box = tk.Frame(root)
    box.pack(fill="x", padx=24, pady=14)
    tk.Label(box, text="安装目录").grid(row=0, column=0, sticky="w")
    entry = tk.Entry(box, textvariable=dir_var, width=52)
    entry.grid(row=0, column=1, sticky="we", padx=6)

    def browse() -> None:
        chosen = filedialog.askdirectory(initialdir=dir_var.get())
        if chosen:
            dir_var.set(chosen)

    tk.Button(box, text="浏览…", command=browse).grid(row=0, column=2)
    box.columnconfigure(1, weight=1)

    tk.Checkbutton(root, text="创建桌面快捷方式", variable=desk_var).pack(anchor="w", padx=26)
    tk.Checkbutton(root, text="安装完成后启动", variable=launch_var).pack(anchor="w", padx=26)

    bar = ttk.Progressbar(root, mode="determinate", maximum=100)
    bar.pack(fill="x", padx=24, pady=(16, 6))
    tk.Label(root, textvariable=status, fg="#666").pack(anchor="w", padx=26)

    btns = tk.Frame(root)
    btns.pack(side="bottom", fill="x", padx=24, pady=16)

    def do_install() -> None:
        target = Path(dir_var.get().strip() or DEFAULT_DIR)
        btn.configure(state="disabled")

        def work() -> None:
            try:
                warns = install(
                    target,
                    desktop=desk_var.get(),
                    progress=lambda ratio, name: root.after(
                        0, lambda: (bar.configure(value=ratio * 100), status.set(f"正在安装：{name}"))
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                root.after(0, lambda: messagebox.showerror("安装失败", str(exc)))
                root.after(0, lambda: btn.configure(state="normal"))
                return
            root.after(0, lambda: done(target, warns))

        threading.Thread(target=work, daemon=True).start()

    def done(target: Path, warns: list[str]) -> None:
        bar.configure(value=100)
        status.set("安装完成")
        if launch_var.get():
            subprocess.Popen([str(target / "zhixue-gui.exe")], cwd=str(target))
        text = f"{APP_NAME} 已安装到：\n{target}\n\n开始菜单里可以找到「{APP_NAME}」。"
        if warns:
            text += "\n\n注意：\n" + "\n".join(warns)
        messagebox.showinfo("完成", text)
        root.destroy()

    btn = tk.Button(btns, text="开始安装", width=14, command=do_install)
    btn.pack(side="right")
    tk.Button(btns, text="退出", width=10, command=root.destroy).pack(side="right", padx=8)

    root.mainloop()
    return 0


def main(argv: list[str]) -> int:
    silent = "/S" in argv or "--silent" in argv
    target = DEFAULT_DIR
    for arg in argv:
        if arg.upper().startswith("/DIR="):
            target = Path(arg.split("=", 1)[1])
        elif arg.startswith("--dir="):
            target = Path(arg.split("=", 1)[1])

    if silent:
        try:
            warns = install(target, desktop=True)
        except Exception as exc:  # noqa: BLE001
            print("安装失败:", exc, file=sys.stderr)
            return 1
        for line in warns:
            print("提示:", line, file=sys.stderr)
        print(f"已安装到 {target}")
        return 0
    return run_gui()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
