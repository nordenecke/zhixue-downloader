#!/usr/bin/env python3
"""智学网下载器 —— 统一入口（命令行 / 图形界面）。

用法::

    python zhixue_downloader.py                 # 交互式下载作业文件（原版流程）
    python zhixue_downloader.py --gui           # 图形界面（考试 / 试卷库 / 错题本）
    python zhixue_downloader.py login           # 从本机 Chrome 自动获取登录态
    python zhixue_downloader.py status          # 查看登录态与配置
    python zhixue_downloader.py exams           # 列出可下载的考试
    python zhixue_downloader.py export-exam --index 1
    python zhixue_downloader.py export-papers --keyword 数学 --limit 5
    python zhixue_downloader.py export-errors --limit 3

导出的考试包含 ``exam.md``/``exam.json``（可选 docx/pdf）；每份试卷一个子目录，
内含 ``paper.*`` 与 ``paper.assets/``（图片已下载并按相对路径引用，支持 LaTeX）。
'--formats json md docx pdf' 选格式，默认按 学科/年级/年份/地区 建目录树。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import requests
from tqdm import tqdm

from zx.api import AuthError, ZhixueClient, ZhixueError, jwt_expiry
from zx.chrome import ChromeError
from zx import http
from zx.config import Config
from zx.htmlmd import set_math_display
from zx.paths import resolve_root as resolve_export_root
from zx.labels import (
    exam_type_label,
    exam_year_label,
    grade_from_exam_name,
    region_label,
)
from zx.throttle import RiskStop
from zx.export import ExportOptions, export_exam, export_single_paper, parse_time_ms

VERSION = "3.1.24"
HEADERS_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def setup_console() -> None:
    """Windows 控制台中文/特殊字符兼容。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def format_time(timestamp: Any) -> str:
    millis = parse_time_ms(timestamp)
    if millis <= 0:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(millis // 1000))
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def parse_range(s: str, max_value: int) -> List[int]:
    """把「编号序列」（从 1 开始）转成索引列表（从 0 开始）。

    支持 ``n`` 与 ``a-b``（a 可以大于 b），越界丢弃、自动去重。
    例：``1 3-5 7 10-8`` → ``[0, 2, 3, 4, 6, 9, 8, 7]``
    """
    result: List[int] = []
    for item in str(s).replace(",", " ").split():
        if "-" in item:
            parts = item.split("-")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                begin, end = int(parts[0]) - 1, int(parts[1]) - 1
                if not (begin < 0 and end < 0 or begin >= max_value and end >= max_value):
                    step = -1 if begin > end else 1
                    for i in range(begin, end + step, step):
                        if 0 <= i < max_value and i not in result:
                            result.append(i)
        elif item.isdigit():
            n = int(item) - 1
            if 0 <= n < max_value and n not in result:
                result.append(n)
    return result


def to_file(file: Any, source_type: str, name: str = "") -> Dict[str, Any]:
    """把接口返回的各种文件描述统一成下载项。

    ``{name, path, type, is_text}``：文本时 ``path`` 即正文。
    """
    if isinstance(file, str):
        result = {"name": name or Path(file).name, "path": file, "is_text": bool(name)}
    elif isinstance(file, dict) and file.get("fileType") == 5:
        result = {"name": name, "path": file.get("description") or "", "is_text": True}
    else:
        raw_path = str((file or {}).get("path") or "")
        result = {
            "name": name or (file or {}).get("name") or Path(raw_path).name,
            "path": raw_path,
            "is_text": False,
        }
    result["name"] = re.sub(r'[\\/:*?"<>|]', "_", str(result.get("name") or "未命名"))
    result["type"] = source_type
    return result


def analyze_homework(client: ZhixueClient, homework: Dict[str, Any], include_text: bool) -> List[Dict[str, Any]]:
    """解析一次作业，返回待下载文件列表（保持原版三种作业类型的逻辑）。"""
    files: List[Dict[str, Any]] = []
    hw_type = homework.get("hwType")

    if hw_type == 102:  # 题库作业
        result = (client.homework_detail(homework).get("report") or {})
        if result:
            files.append(to_file(result.get("hwDescription"), "题目", f'{result.get("hwTitle")}_说明.txt'))
            for problem in result.get("mainTopics") or []:
                content = "".join(
                    str(problem.get(k) or "") for k in ("content", "answerHtml", "analysisHtml")
                )
                files += [to_file(url, "题目") for url in re.findall(r'bigger="(.+?)"', content)]
                files += [
                    to_file(item, "提交")
                    for sub in problem.get("subTopics") or []
                    for item in sub.get("answerResList") or []
                ]

    elif hw_type == 105:  # 自由出题
        detail = client.homework_detail(homework)
        files += [to_file(item, "题目") for item in detail.get("attachments") or []]
        result = detail.get("report") or {}
        if result:
            files.append(to_file(result.get("hwDescription"), "题目", f'{result.get("hwTitle")}_说明.txt'))
            files += [to_file(item, "答案") for item in result.get("answerAttachList") or []]
            for problem in result.get("mainTopics") or []:
                files += [
                    to_file(item, "提交")
                    for sub in problem.get("subTopics") or []
                    for item in sub.get("answerResList") or []
                ]

    elif hw_type == 107:  # 习惯练习
        result = client.clock_homework(homework) or {}
        if result:
            files.append(to_file(result.get("description"), "题目", f'{result.get("title")}_说明.txt'))
            files += [to_file(item, "题目") for item in result.get("hwTopicAttachments") or []]
            files += [to_file(item, "答案") for item in result.get("hwAnswerAttachments") or []]
            previews = result.get("hwClockRecordPreviewResponses") or [{}]
            first = previews[0] if previews else {}
            files += [to_file(item, "答案") for item in first.get("teacherAnswerAttachments") or []]
            files += [
                to_file(item, "提交", f'{result.get("title")}_提交.txt')
                for item in first.get("answerAttachments") or []
            ]

    return [f for f in files if f.get("path") and (include_text or not f.get("is_text"))]


def download(file_data: Dict[str, Any], path: str, overwrite: bool = False) -> None:
    """下载单个文件（文本直接写盘，二进制走流式 + 进度条）。"""
    i = 0
    index = -2
    parts = path.split(".")
    if len(parts) == 1 or "\\" in parts[-1]:
        index = -1
    while not overwrite and os.path.exists(path):
        i += 1
        renamed = parts[:]
        renamed[index] += f" ({i})"
        path = ".".join(renamed)

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if file_data.get("is_text"):
        with open(path, "w", encoding="utf-8") as file:
            file.write(str(file_data.get("path") or ""))
        print(f"{Path(path).name} 已保存。")
        return

    response = http.get(file_data["path"], stream=True, timeout=60)
    response.raise_for_status()
    size = int(response.headers.get("content-length") or 0)
    print(f'正在下载：{file_data["path"]}')
    progress = tqdm(total=size, unit="B", unit_scale=True)
    with open(path, "wb") as file:
        for chunk in response.iter_content(chunk_size=1024):
            progress.update(len(chunk))
            file.write(chunk)
    progress.close()


def save_files(file_list: List[Dict[str, Any]], selected: List[int], batch: bool = True) -> None:
    """批量保存到同一目录，或逐个询问保存路径。"""
    from tkinter import filedialog

    if batch:
        target = filedialog.askdirectory(title="选择保存目录")
        if not target:
            return
        for i in selected:
            print()
            download(file_list[i], os.path.join(target, file_list[i]["name"]))
        return

    queue: List[Any] = []
    finished = [False]
    lock = threading.Lock()
    event = threading.Event()

    def ask_names() -> None:
        for i in selected:
            chosen = filedialog.asksaveasfilename(initialfile=file_list[i]["name"])
            if chosen:
                with lock:
                    queue.append((file_list[i], chosen))
                event.set()
        with lock:
            finished[0] = True

    def consume() -> None:
        while not finished[0] or queue:
            if not event.wait(0.2):
                continue
            with lock:
                if not queue:
                    event.clear()
                    continue
                item, path = queue.pop(0)
                if not queue:
                    event.clear()
            print()
            download(item, path, True)

    t1 = threading.Thread(target=ask_names)
    t2 = threading.Thread(target=consume)
    t1.start()
    t2.start()
    t1.join()
    t2.join()


# --------------------------------------------------------------------------- #
# 登录态
# --------------------------------------------------------------------------- #
def describe_login(cfg: Config) -> str:
    token = cfg.token
    if not token:
        return "未登录（配置文件里没有 token）"
    exp = jwt_expiry(token)
    if exp is None:
        return f"已配置 token（{len(token)} 位，无法解析有效期）"
    left = exp - time.time()
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp))
    if left <= 0:
        return f"已过期（{when}）"
    return f"有效（剩余约 {left / 3600:.0f} 小时，{when} 到期）"


def build_client(
    cfg: Config, throttle: Optional[Any] = None
) -> ZhixueClient:
    return ZhixueClient(
        cfg.token, cfg.uid, log=lambda msg: print(f"  · {msg}"),
        session_id=str(cfg.get("tlsysSessionId") or ""),
        throttle=throttle,
    )


def ensure_client(
    cfg: Config,
    auto_chrome: bool = True,
    throttle: Optional[Any] = None,
) -> ZhixueClient:
    """确保拿到可用登录态，拿不到就引导用户处理。"""
    client = build_client(cfg, throttle=throttle)
    if client.check_token():
        return client

    print(f"当前登录态：{describe_login(cfg)}")

    if auto_chrome:
        try:
            from zx.chrome import cookies_from_running

            print("尝试从已开启调试端口的 Chrome 读取登录态……")
            token, uid = cookies_from_running(int(cfg.get("debug_port") or 9222))
            if token and uid:
                cfg["token"], cfg["uid"] = token, uid
                cfg.save()
                print("已从 Chrome 获取登录态并写入配置。")
                return build_client(cfg, throttle=throttle)
        except Exception as exc:  # noqa: BLE001
            print(f"  未读到：{exc}")

    print("\n可以这样修复：")
    print("  1) python zhixue_downloader.py login     # 打开专用浏览器，登录后自动抓取")
    print("  2) python zhixue_downloader.py --gui     # 图形界面里点「从 Chrome 自动获取」")
    print("  3) 手动在 zhixue_config.json 里填 token")
    raise AuthError("登录态无效", "请先执行 login 或更新配置里的 token")


def cmd_login(cfg: Config, args: argparse.Namespace) -> int:
    from zx.chrome import default_profile_dir, ensure_login

    browser = "chrome" if getattr(args, "browser", "edge") == "chrome" else "edge"
    label = "Chrome" if browser == "chrome" else "Edge"
    force_helper = bool(getattr(args, "script", False))
    profile = Path(str(cfg.get("chrome_profile") or "")).expanduser() if cfg.get("chrome_profile") else default_profile_dir(browser)
    print(f"{label} 配置目录：{profile}", flush=True)
    if force_helper:
        print("按脚本方式：会生成一个 cmd，双击它登录后本程序自动继续。", flush=True)
    else:
        print("先尝试复用已保存的登录态；若没有可用的，会打开浏览器让你登录（最多等 3 分钟）。", flush=True)
    try:
        token, uid = ensure_login(
            profile,
            int(cfg.get("debug_port") or 0) or None,
            log=lambda msg: print(f"  {msg}", flush=True),
            wait_seconds=int(getattr(args, "wait", 180) or 180),
            browser=browser,
            force_helper=force_helper,
        )
    except ChromeError as exc:
        print(f"登录失败：{exc}", flush=True)
        print(
            "换个方式再试：\n"
            f"  1) .\\zhixue-cli.exe login --browser {browser} --script   # 生成 cmd，双击登录\n"
            "  2) 或用 --browser chrome 换浏览器\n"
            "  3) 或到 GUI 里点『手动填 Token』",
            flush=True,
        )
        return 1
    cfg["token"], cfg["uid"] = token, uid
    cfg.save()
    print(f"登录态已保存：{describe_login(cfg)}", flush=True)
    return 0


def cmd_selftest(cfg: Config, args: argparse.Namespace) -> int:
    """诊断：打印进程身份与若干目录的可写性，排查 WinError 5。"""
    import os
    import sys

    from zx.paths import fallback_root, probe_writable, resolve_root

    print(f"可执行文件：{sys.executable}")
    print(f"frozen：{bool(getattr(sys, 'frozen', False))}｜pid={os.getpid()}")
    print(f"TMP={os.environ.get('TMP')}｜TEMP={os.environ.get('TEMP')}")
    targets = [Path(args.dir)] if args.dir else [
        cfg.output_dir,
        Path.home() / "Documents" / "zx-selftest",
        fallback_root(),
    ]
    for target in targets:
        target = Path(target)
        ok, err = probe_writable(target)
        print(f"{'OK  ' if ok else 'FAIL'} {target}" + ("" if ok else f"  ← {err}"))
    try:
        root, note = resolve_root(Path(args.dir) if args.dir else cfg.output_dir)
    except RuntimeError as exc:
        print(f"不可写：{exc}")
        return 1
    print(f"最终会写到：{root}")
    if note:
        print(f"（发生过回退：{note}）")
    return 0


def cmd_status(cfg: Config, args: argparse.Namespace) -> int:
    print(f"智学网下载器 {VERSION}")
    print(f"配置文件：{cfg.path}")
    print(f"UID：{cfg.uid or '未设置'}")
    print(f"登录态：{describe_login(cfg)}")
    print(f"导出目录：{cfg.output_dir}")
    try:
        client = build_client(cfg)
        ok = client.check_token()
        print(f"校验：{'通过' if ok else '失败（token 无效或已过期）'}")
    except Exception as exc:  # noqa: BLE001
        print(f"校验出错：{exc}")
    from zx import formats as fmt

    tips = fmt.missing_tools()
    if tips:
        print("导出依赖：")
        for tip in tips:
            print(f"  · {tip}")
    else:
        tools = fmt.check_tools()
        engine = "Chrome" if tools.get("pdf_engine") == "chrome" else "WeasyPrint"
        print(f"导出依赖：齐全（Word 用 pandoc，PDF 用 pandoc + {engine}）")
    return 0


# --------------------------------------------------------------------------- #
# 作业（原版交互流程）
# --------------------------------------------------------------------------- #
def interactive_homework(cfg: Config, args: argparse.Namespace) -> int:
    requests.packages.urllib3.disable_warnings()  # type: ignore[attr-defined]
    print(f"智学网文件下载器 {VERSION}")
    print("对于所有需回答「是」或「否」的问题，输入任意字符代表是，直接按回车键代表否。\n")

    client = ensure_client(cfg)

    subjects_raw = client.subjects() or []
    subject_codes = {str(item.get("code")): str(item.get("name")) for item in subjects_raw}
    print()
    for code, name in subject_codes.items():
        print(f"{code}: {name}")
    print()
    raw = input("请输入学科代码，以空格分隔（不输入默认为全部）：").split()
    subjects = [code for code in raw if code in subject_codes] or ["-1"]

    status = input("请输入要获取的作业状态（0 为未完成，1 为已完成，其他为全部）：").strip()
    try:
        page_size = int(input("请输入单次请求的作业数量，默认为 20: ") or 20)
        if page_size <= 0:
            raise ValueError
    except ValueError:
        page_size = 20

    statuses = []
    if status != "1":
        statuses.append(0)
    if status != "0":
        statuses.append(1)

    homework_list: List[Dict[str, Any]] = []
    for code in subjects:
        for st in statuses:
            print(f"获取作业：{subject_codes.get(code, code)} / {'已完成' if st else '未完成'}")
            for item in client.iter_homeworks(code, st, page_size):
                homework_list.append(item)

    if not homework_list:
        print("没有获取到作业。")
        return 1

    print()
    for i, hw in enumerate(homework_list, 1):
        name = subject_codes.get(str(hw.get("subjectCode")), str(hw.get("subjectCode")))
        print(
            f'{i}: [{name}] {hw.get("hwTitle")} '
            f'\t{format_time(hw.get("beginTime"))} - {format_time(hw.get("endTime"))}'
        )
    print()

    selected_homework = parse_range(
        input("请输入要解析的作业编号，以空格分隔，连续的范围可用两数间加-表示："), len(homework_list)
    )
    if not selected_homework:
        print("没有选中任何作业。")
        return 1
    include_text = bool(input("是否解析题目、提交的文本？"))

    print("解析作业中……")
    file_list: List[Dict[str, Any]] = []
    for i in tqdm(selected_homework, unit=""):
        try:
            file_list += analyze_homework(client, homework_list[i], include_text)
        except ZhixueError as exc:
            print(f"  作业解析失败：{exc.message}")
    print("解析作业成功。\n")

    for i, item in enumerate(file_list, 1):
        print(f'{i}: [{item.get("type")}] {item.get("name")}')
    print()
    selected_files = parse_range(
        input("请输入要下载的文件编号，以空格分隔，连续的范围可用两数间加-表示："), len(file_list)
    )
    if not selected_files:
        print("没有选中任何文件。")
        return 1

    batch = True
    if len(selected_files) > 1:
        batch = bool(input("是否批量下载（全部下载至同一个文件夹）？"))

    if batch and len(selected_files) > 1 and bool(input("是否批量重命名为连续数字？")):
        try:
            begin = int(input("请输入起始数字，默认为 1: ") or 1)
            if begin < 0:
                raise ValueError
        except ValueError:
            begin = 1
        zfill = bool(input("是否在高位补 0 以统一位数？"))
        width = len(str(begin + len(selected_files) - 1))
        n = begin
        for i in selected_files:
            new_name = str(n).zfill(width) if zfill else str(n)
            name = file_list[i]["name"]
            if "." in name:
                new_name += "." + name.split(".")[-1]
            file_list[i]["name"] = new_name
            n += 1

    save_files(file_list, selected_files, batch)
    print("全部完成。")
    return 0


# --------------------------------------------------------------------------- #
# 考试 / 试卷库 / 错题本
# --------------------------------------------------------------------------- #
def load_exams(cfg: Config, client: ZhixueClient, years: int = 3) -> List[Dict[str, Any]]:
    """取最近 N 个学年的考试，按时间倒序。"""
    try:
        all_years = client.academic_years()
    except ZhixueError:
        all_years = []
    chosen = all_years[:years] if years > 0 else []
    exams = client.exams(chosen)
    exams.sort(key=lambda e: int(e.get("examCreateDateTime") or 0), reverse=True)
    return exams


def pick_exam(exams: List[Dict[str, Any]], args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    if not exams:
        return None
    if getattr(args, "id", None):
        wanted = str(args.id).strip().lower()
        for exam in exams:
            if str(exam.get("examId")).lower() == wanted:
                return exam
        # 允许用 exams 列表里显示的 8 位前缀
        matches = [
            exam for exam in exams
            if str(exam.get("examId") or "").lower().startswith(wanted)
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            print(f"ID 前缀 {args.id} 匹配到 {len(matches)} 场考试，请写得更长一些。")
        return None
    if getattr(args, "index", None):
        try:
            idx = int(args.index)
        except ValueError:
            return None
        if 1 <= idx <= len(exams):
            return exams[idx - 1]
        return None
    if getattr(args, "keyword", None):
        for exam in exams:
            if args.keyword in str(exam.get("examName") or ""):
                return exam
        return None
    return exams[0]


def export_options(cfg: Config, args: argparse.Namespace) -> ExportOptions:
    formats = tuple(f for f in (getattr(args, "formats", None) or cfg.formats))
    patch_dir = getattr(args, "patch_dir", None)
    return ExportOptions(
        formats=formats,
        images=not getattr(args, "no_images", False),
        sheets=not getattr(args, "no_sheets", False),
        errorbooks=not getattr(args, "no_errors", False),
        threads=int(getattr(args, "threads", None) or cfg.get("image_threads") or 6),
        tree=not getattr(args, "no_tree", False),
        grade=str(cfg.get("grade_label") or ""),
        region=str(cfg.get("region_label") or ""),
        duplicate=str(getattr(args, "duplicate", None) or cfg.get("duplicate_policy") or "overwrite"),
        patches_dir=Path(patch_dir).expanduser() if patch_dir else None,
        apply_patches=not getattr(args, "no_patches", False),
    )


# --------------------------------------------------------------------------- #
# 列表 / 过滤 / 输出（GUI 与 CLI 共用同一套标签规则）
# --------------------------------------------------------------------------- #
def _multi(value: Any) -> List[str]:
    """--subject 数学,物理 或重复传参都支持。"""
    if not value:
        return []
    items: List[str] = []
    for chunk in value if isinstance(value, (list, tuple)) else [value]:
        items.extend(part.strip() for part in str(chunk).split(",") if part.strip())
    return items


def _hit(text: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return True
    low = (text or "").lower()
    return any(p.lower() in low for p in patterns)


def make_rows(cfg: Config, client: ZhixueClient, args: argparse.Namespace,
              need_errors: Optional[bool] = None) -> List[Dict[str, Any]]:
    """把 (考试, 试卷) 摊平成可过滤、可序列化的行；GUI 的列含义与此一致。"""
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    exam_years = _multi(getattr(args, "exam_year", None))
    exam_types = _multi(getattr(args, "type", None))
    subjects = _multi(getattr(args, "subject", None))
    grades = _multi(getattr(args, "grade", None))
    regions = _multi(getattr(args, "region", None))
    schools = _multi(getattr(args, "school", None))
    keyword = str(getattr(args, "keyword", None) or "").strip()
    limit = int(getattr(args, "limit", 0) or 0)

    profile: Dict[str, Any] = {}
    try:
        profile = client.account_profile()
    except Exception:  # noqa: BLE001 - 画像拿不到就按考试名兜底
        profile = {}
    profile_grade = str(profile.get("gradeName") or "")
    profile_school = str(profile.get("schoolName") or "")
    profile_region = region_label(str(profile.get("schoolCode") or "")) if profile else ""

    rows: List[Dict[str, Any]] = []
    for exam in exams:
        exam_id = str(exam.get("examId") or "")
        exam_name = str(exam.get("examName") or "")
        grade = profile_grade or grade_from_exam_name(exam_name)
        region = profile_region
        school = profile_school
        year = exam_year_label(exam)
        etype = exam_type_label(exam)
        if not _hit(year, exam_years) or not _hit(etype, exam_types):
            continue
        if not _hit(grade, grades) or not _hit(region, regions) or not _hit(school, schools):
            continue
        if keyword and not (_hit(exam_name, [keyword])):
            # 关键词也可能只命中试卷名，交给下面按试卷再判一次
            pass
        try:
            papers = client.papers(exam_id)
        except ZhixueError as exc:
            print(f"跳过《{exam_name}》：{exc.message}", file=sys.stderr)
            continue
        for paper in papers:
            subject = str(paper.get("subjectName") or "")
            paper_name = str(paper.get("paperName") or "")
            if not _hit(subject, subjects):
                continue
            if keyword and not (_hit(paper_name, [keyword]) or _hit(exam_name, [keyword])
                                or _hit(subject, [keyword])):
                continue
            if need_errors is not None:
                try:
                    topics = client.error_book(exam_id, str(paper.get("paperId")))
                except ZhixueError:
                    continue
                if bool(topics) != bool(need_errors):
                    continue
                error_count = len(topics)
            else:
                error_count = None
            rows.append(
                {
                    "examId": exam_id,
                    "examName": exam_name,
                    "paperId": str(paper.get("paperId") or ""),
                    "paperName": paper_name,
                    "subject": subject,
                    "grade": grade,
                    "year": year,
                    "region": region,
                    "school": school,
                    "examType": etype,
                    "examDate": format_time(exam.get("examCreateDateTime")),
                    "userScore": paper.get("userScore"),
                    "standardScore": paper.get("standardScore"),
                    "errorCount": error_count,
                }
            )
            if limit and len(rows) >= limit:
                return rows
    return rows


def emit_rows(rows: Sequence[Dict[str, Any]], args: argparse.Namespace, columns) -> None:
    """--json 时只吐 JSON（便于管道），否则打印表格。"""
    if getattr(args, "json", False):
        print(_json_text(list(rows), args))
        return
    for i, row in enumerate(rows, 1):
        cells = [str(row.get(key) or "") for key in columns]
        print(f"{i:3d}. " + "  ".join(c for c in cells if c))


def _json_text(payload: Any, args: argparse.Namespace) -> str:
    """默认 ASCII 转义：Windows 控制台/管道任何编码下都不会乱码；--json-raw 保留中文。"""
    ensure_ascii = not getattr(args, "json_raw", False)
    return json.dumps(payload, ensure_ascii=ensure_ascii)


def _log(args: argparse.Namespace, msg: str) -> None:
    """--json 时把过程日志写到 stderr，保证 stdout 只有 JSON。"""
    print(msg, file=sys.stderr if getattr(args, "json", False) else sys.stdout, flush=True)


def read_ids(source: str) -> List[Dict[str, str]]:
    """从文件/stdin 读取要导出的 (examId, paperId)：支持 JSON 数组、JSON 行、examId paperId。"""
    raw = sys.stdin.read() if source == "-" else Path(source).expanduser().read_text(encoding="utf-8")
    text = raw.strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        return [
            {"examId": str(d.get("examId") or ""), "paperId": str(d.get("paperId") or "")}
            for d in data
            if isinstance(d, dict)
        ]
    out: List[Dict[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            d = json.loads(line)
            out.append({"examId": str(d.get("examId") or ""), "paperId": str(d.get("paperId") or "")})
            continue
        parts = re.split(r"[\s,:]+", line)
        if len(parts) >= 2:
            out.append({"examId": parts[0], "paperId": parts[1]})
        elif parts and parts[0]:
            # 兼容「每行一个 id」的清单（如 reports --json 导出的 examId 列表）
            out.append({"examId": parts[0], "paperId": ""})
    return out


def resolve_root(cfg: Config, args: argparse.Namespace) -> Path:
    raw = getattr(args, "root", None)
    return Path(raw).expanduser() if raw else cfg.output_dir


def print_exams(exams: List[Dict[str, Any]]) -> None:
    for i, exam in enumerate(exams, 1):
        score = exam.get("score")
        std = exam.get("standardTotalScore")
        score_text = ""
        if score not in (None, "", 0, 0.0) or std not in (None, "", 0, 0.0):
            score_text = f"  {score}/{std}"
        print(
            f'{i:3d}. {format_time(exam.get("examCreateDateTime"))}  '
            f'{exam.get("examName")}  [{exam_type_label(exam)}]'
            f'{score_text}  {str(exam.get("examId"))[:8]}'
        )


def cmd_years(cfg: Config, args: argparse.Namespace) -> int:
    """打印学年窗口与各窗口能取到的数据量，用于定位「最近一年没数据」。"""
    from datetime import datetime

    from zx import schoolyear
    from zx.api import ZhixueClient
    from zx.report import ReportClient

    exp = jwt_expiry(cfg.token)
    if not cfg.token or (exp is not None and exp <= time.time()):
        print(f"登录态：{describe_login(cfg)}")
        print("先刷新登录态再跑本命令：")
        print("  · GUI 顶部「刷新登录态」→ 从 Edge 自动打开；或")
        print("  · python zhixue_downloader.py login")
        return 1
    client = ZhixueClient(cfg.token, cfg.uid, timeout=30, session_id=str(cfg.get("tlsysSessionId") or ""))
    try:
        years = client.academic_years()
    except Exception as exc:  # noqa: BLE001
        print(f"取学年列表失败：{exc}")
        print("如果是「未登录/302」，说明 token 已失效，刷新后重试。")
        return 1
    print(f"当前学年代码 {schoolyear.year_code()}（窗口从 {schoolyear.SCHOOL_YEAR_START_MONTH} 月 1 日算起）")
    print(f"{'学年代码':<12}{'起':<12}{'止':<12}{'考试数':>6}{'考试报告':>8}")
    report = ReportClient(cfg.token)
    for year in years[:5]:
        start = datetime.fromtimestamp(year.begin_ms / 1000, schoolyear.CST)
        end = datetime.fromtimestamp(year.end_ms / 1000, schoolyear.CST)
        try:
            exams = list(client.iter_exams(year))
        except Exception as exc:  # noqa: BLE001
            exams = []
            print(f"{year.code:<12}取考试失败：{exc}")
        print(f"{year.code:<12}{start:%Y-%m-%d}  {end:%Y-%m-%d}  {len(exams):>6}")

    print()
    print("按「最近 1 个学年」窗口再取一次报告列表：")
    latest = report.list_reports("exam", years=1)
    if latest:
        newest = max(latest, key=lambda x: x.get("examCreateDateTime") or 0)
        when = datetime.fromtimestamp(int(newest.get("examCreateDateTime") or 0) / 1000, schoolyear.CST)
        print(f"  共 {len(latest)} 份，最新一份：{when:%Y-%m-%d %H:%M} {newest.get('examName')}")
    else:
        print("  0 份（当前学年窗口内没有报告）")
    return 0


def cmd_exams(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    print_exams(exams)
    print(f"\n共 {len(exams)} 场考试。")
    return 0


def cmd_papers(cfg: Config, args: argparse.Namespace) -> int:
    """列出「我的试卷」并支持学科/年级/年份/地区/类型/学校/关键词过滤。"""
    client = ensure_client(cfg)
    rows = make_rows(cfg, client, args)
    emit_rows(rows, args, ("examDate", "subject", "grade", "paperName", "year", "examType"))
    _log(args, f"共 {len(rows)} 份试卷。")
    return 0


def cmd_errors(cfg: Config, args: argparse.Namespace) -> int:
    """列出有错题本的试卷（等同 GUI「错题本」页的扫描结果）。"""
    client = ensure_client(cfg)
    rows = make_rows(cfg, client, args, need_errors=True)
    emit_rows(rows, args, ("examDate", "subject", "paperName", "errorCount", "examName"))
    _log(args, f"共 {len(rows)} 份含错题的试卷。")
    return 0


def _exams_index(cfg: Config, client: ZhixueClient, args: argparse.Namespace) -> Dict[str, Dict[str, Any]]:
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    return {str(e.get("examId") or ""): e for e in exams}


def run_exports(cfg: Config, client: ZhixueClient, rows, root: Path,
                options: ExportOptions, args: argparse.Namespace, kind: str) -> int:
    """按行导出试卷 / 错题本（GUI 里「导出选中」的 CLI 版）。"""
    exams = _exams_index(cfg, client, args)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["examId"], []).append(row)
    total = images = topics = 0
    failures: List[Dict[str, str]] = []
    for exam_id, items in grouped.items():
        exam = exams.get(exam_id) or {"examId": exam_id, "examName": items[0]["examName"]}
        try:
            papers = {str(p.get("paperId")): p for p in client.papers(exam_id)}
        except ZhixueError as exc:
            failures.append({"paperId": "", "paperName": items[0]["examName"], "reason": exc.message})
            continue
        for row in items:
            paper = papers.get(row["paperId"]) or {
                "paperId": row["paperId"], "paperName": row["paperName"],
                "subjectName": row["subject"],
            }
            _log(args, f">>> {row['examName']} / {row['subject']} {row['paperName']}")
            try:
                result = export_single_paper(client, exam, paper, root, options,
                                             lambda m: _log(args, m))
            except ZhixueError as exc:
                failures.append({"paperId": row["paperId"], "paperName": row["paperName"],
                                 "reason": exc.message})
                continue
            total += 1
            images += result.images
            topics += result.topics
    summary = {
        "kind": kind, "papers": total, "images": images, "topics": topics,
        "failed": len(failures), "failures": failures, "root": str(root),
    }
    if getattr(args, "json", False):
        print(_json_text(summary, args))
    else:
        label = "份错题本" if kind == "errors" else "份试卷"
        print(f"\n共导出 {total} {label}，{topics} 道错题，{images} 张图片 → {root}")
        for item in failures:
            print(f"  FAIL {item['paperName']}：{item['reason']}")
    return 0 if total else 1


def _rows_from_args(cfg: Config, client: ZhixueClient, args: argparse.Namespace,
                    need_errors: Optional[bool]) -> List[Dict[str, Any]]:
    ids_source = getattr(args, "ids_from", None)
    if ids_source:
        wanted = read_ids(ids_source)
        rows = make_rows(cfg, client, args, need_errors=None)
        wanted_ids = {f"{w.get('examId','')}|{w.get('paperId','')}" for w in wanted}
        picked = [r for r in rows if f"{r['examId']}|{r['paperId']}" in wanted_ids]
        if need_errors:
            picked = [r for r in picked if r.get("errorCount")]
        return picked
    rows = make_rows(cfg, client, args, need_errors=need_errors)

    wanted = _multi(getattr(args, "ids", None))
    if wanted:
        keys = [w.lower() for w in wanted]
        rows = [
            r for r in rows
            if any(str(r["paperId"]).lower().startswith(k)
                   or str(r["examId"]).lower().startswith(k) for k in keys)
        ]

    index_arg = getattr(args, "index", None)
    if index_arg:
        picks = set(parse_range(str(index_arg), len(rows)))
        rows = [row for pos, row in enumerate(rows, 1) if pos in picks]

    return rows


def cmd_export_exam(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    targets: List[Dict[str, Any]] = []
    if getattr(args, "all", False):
        types = _multi(getattr(args, "type", None))
        years = _multi(getattr(args, "exam_year", None))
        targets = [
            e for e in exams
            if _hit(exam_type_label(e), types) and _hit(exam_year_label(e), years)
        ]
        if not targets:
            print("没有匹配的考试。")
            return 1
    elif getattr(args, "ids", None):
        wanted = [w.strip().lower() for w in str(args.ids).split(",") if w.strip()]
        for exam in exams:
            eid = str(exam.get("examId") or "").lower()
            if any(eid == w or eid.startswith(w) for w in wanted):
                targets.append(exam)
        if not targets:
            print("没有找到指定考试，可先用 exams 命令查看列表。")
            return 1
    else:
        exam = pick_exam(exams, args)
        if not exam:
            print("没有找到指定考试，可先用 exams 命令查看列表。")
            return 1
        targets = [exam]

    root = resolve_root(cfg, args)
    root, _fallback_note = resolve_export_root(root)
    if _fallback_note:
        _log(args, _fallback_note.splitlines()[0])
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    log = lambda msg: _log(args, msg)  # noqa: E731
    done: List[Dict[str, Any]] = []
    failures: List[Dict[str, str]] = []
    for exam in targets:
        log(f">>> 导出考试：{exam.get('examName')}")
        try:
            result = export_exam(client, exam, root, options, log)
        except ZhixueError as exc:
            failures.append({"examName": str(exam.get("examName")), "reason": exc.message})
            continue
        done.append(
            {
                "examId": exam.get("examId"),
                "examName": exam.get("examName"),
                "root": str(result.root),
                "summary": result.summary,
                "failedImages": len(result.failed_images),
            }
        )
        if not getattr(args, "json", False):
            print(f"\n完成：{result.summary}")
            print(f"目录：{result.root}")
            if result.failed_images:
                print(f"有 {len(result.failed_images)} 张图片下载失败（详见 json 的 failedImages）。")
    if getattr(args, "json", False):
        print(_json_text({"exams": done, "failures": failures}, args))
    elif len(targets) > 1:
        print(f"\n共导出 {len(done)}/{len(targets)} 场考试 → {root}")
        for item in failures:
            print(f"  FAIL {item['examName']}：{item['reason']}")
    return 0 if done else 1


def iter_papers(
    cfg: Config,
    client: ZhixueClient,
    args: argparse.Namespace,
    need_errorbook: bool = False,
):
    """遍历 (exam, paper)，可按关键词过滤，并按需只保留有错题本的卷。"""
    keyword = str(getattr(args, "keyword", None) or "")
    limit = int(getattr(args, "limit", None) or 0)
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    count = 0
    for exam in exams:
        try:
            papers = client.papers(str(exam.get("examId")))
        except ZhixueError as exc:
            print(f"跳过《{exam.get('examName')}》：{exc.message}")
            continue
        for paper in papers:
            name = f'{paper.get("subjectName") or ""} {paper.get("paperName") or ""}'
            if keyword and keyword not in name and keyword not in str(exam.get("examName") or ""):
                continue
            if need_errorbook:
                try:
                    topics = client.error_book(str(exam.get("examId")), str(paper.get("paperId")))
                except ZhixueError:
                    continue
                if not topics:
                    continue
            yield exam, paper
            count += 1
            if limit and count >= limit:
                return


def cmd_export_papers(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    root = resolve_root(cfg, args)
    root, _fallback_note = resolve_export_root(root)
    if _fallback_note:
        _log(args, _fallback_note.splitlines()[0])
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    rows = _rows_from_args(cfg, client, args, need_errors=None)
    _log(args, f"匹配 {len(rows)} 份试卷，开始导出…")
    return run_exports(cfg, client, rows, root, options, args, "papers")


def cmd_export_errors(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    root = resolve_root(cfg, args)
    root, _fallback_note = resolve_export_root(root)
    if _fallback_note:
        _log(args, _fallback_note.splitlines()[0])
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    options.sheets = False  # 只要错题本
    rows = _rows_from_args(cfg, client, args, need_errors=True)
    _log(args, f"匹配 {len(rows)} 份含错题的试卷，开始导出…")
    return run_exports(cfg, client, rows, root, options, args, "errors")


def report_rows(cfg: Config, args: argparse.Namespace) -> List[Dict[str, Any]]:
    """学情报告列表（考试报告 / 作业报告）。

    实测服务端的 reportType 参数并不分区（exam/homework 返回同一批 300 条），
    所以这里只拉一次，再按 examType 在本地拆成「考试」和「作业」。
    """
    if not getattr(args, "years", None):
        args.years = 1
    from zx import report_types as rt
    from zx.report import ReportClient, TYPE_LABELS
    from zx.throttle import Throttle

    want = getattr(args, "report_type", None) or "all"
    client = ReportClient(
        cfg.token,
        throttle=Throttle.from_config(cfg),
        student_id=str(cfg.get("student_id") or ""),
        school_id=str(cfg.get("school_id") or ""),
        clazz_id=str(cfg.get("clazz_id") or ""),
        app_token=str(cfg.get("app_token") or ""),
    )
    try:
        items = client.list_reports(
            "exam",
            years=getattr(args, "years", 1) or 1,
            keyword=getattr(args, "keyword", None) or "",
        )
    except AuthError:
        _log(args, "登录态已失效：请重新获取 token（GUI 点「从 Chrome 自动获取」，或 zhixue-cli.exe login）")
        return []
    except Exception as exc:  # noqa: BLE001
        _log(args, f"拉取学情报告失败：{exc}")
        return []

    rows: List[Dict[str, Any]] = []
    seen = set()
    for raw in items:
        item = dict(raw)
        exam_id = str(item.get("examId") or "")
        if not exam_id or exam_id in seen:
            continue
        seen.add(exam_id)
        item["_source"] = "exam"
        item["_reportType"] = "exam"
        rows.append(
            {
                "examId": exam_id,
                "shortId": exam_id[:8],
                "date": format_time(item.get("examCreateDateTime")),
                "reportType": "exam",
                "kind": rt.badge(rt.kind_of(item)) or item.get("examTypeName") or "考试报告",
                "subkind": rt.label(rt.kind_of(item)),
                "name": item.get("examName") or "",
                "score": item.get("score") if item.get("score") is not None else "",
                "new": bool(item.get("newFlag")),
                "raw": item,
            }
        )

    # 作业报告 tab 是另一套接口
    if want == "homework":
        rows = []
    if want in ("all", "homework"):
        try:
            for item in client.homework_list(years=getattr(args, "years", 1) or 1):
                hid = str(item.get("homeworkId") or "")
                if not hid or hid in seen:
                    continue
                seen.add(hid)
                rows.append(
                    {
                        "examId": hid,
                        "shortId": hid[:8],
                        "date": (str(item.get("generateTime"))[:16].replace("T", " ")
                         if item.get("generateTime") and not str(item.get("generateTime")).isdigit()
                         else format_time(item.get("generateTime"))),
                        "reportType": "homework",
                        "kind": rt.badge(rt.kind_of(item)) or "作业报告",
                        "subkind": rt.label(rt.kind_of(item)),
                        "name": item.get("homeworkName") or "",
                        "score": "",
                        "new": bool(item.get("newFlag")),
                        "raw": item,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            _log(args, f"作业报告列表获取失败：{exc}")
    else:
        rows = [r for r in rows if r["reportType"] == want]
    keyword = (getattr(args, "keyword", None) or "").strip().lower()
    if keyword:
        rows = [r for r in rows if keyword in str(r.get("name") or "").lower()]
    rows.sort(key=lambda r: r["date"], reverse=True)
    limit = getattr(args, "limit", 0) or 0
    return rows[:limit] if limit else rows


def pick_reports(rows: Sequence[Dict[str, Any]], args: argparse.Namespace) -> List[Dict[str, Any]]:
    """按 --ids / --index / --ids-from 选报告；都没有就全选（配合筛选条件）。"""
    ids = getattr(args, "ids", None)
    index = getattr(args, "index", None)
    ids_from = getattr(args, "ids_from", None)
    if ids_from:
        picked = []
        for entry in read_ids(ids_from):
            exam_id = str(entry.get("examId") or "")
            matched = [r for r in rows if exam_id and str(r["examId"]).startswith(exam_id)]
            picked.extend(matched)
        return picked
    if ids:
        wanted = [x.strip() for x in ids.split(",") if x.strip()]
        return [r for r in rows if any(str(r["examId"]).startswith(w) for w in wanted)]
    if index:
        picked = []
        for part in index.split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                picked.extend(rows[int(a) - 1:int(b)])
            elif part:
                picked.append(rows[int(part) - 1])
        return picked
    return list(rows)


def cmd_harvest_app_token(cfg: Config, args: argparse.Namespace) -> int:
    """从抓包目录里挑一条最新的、未过期的 App token 写进配置（作业详情用）。"""
    import datetime as _dt

    from zx.report import harvest_app_token

    token, exp = harvest_app_token(getattr(args, "capture", None))
    if not token:
        _log(args, "抓包目录里没有找到未过期的 App token（uid 235c5a2f…）。")
        _log(args, "请先抓一次：probe\\run_capture.cmd --decrypt → App 打开 2~3 份作业详情 → Ctrl+C")
        return 1
    cfg["app_token"] = token
    path = cfg.save()
    when = _dt.datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M")
    _log(args, f"已写入 app_token（有效期至 {when}）→ {path}")
    return 0


def cmd_reports(cfg: Config, args: argparse.Namespace) -> int:
    rows = report_rows(cfg, args)
    emit_rows(rows, args, ("date", "kind", "name", "shortId"))
    return 0


def cmd_export_reports(cfg: Config, args: argparse.Namespace) -> int:
    from zx.report import ReportClient, build_report, export_report
    from zx.throttle import RiskStop, Throttle

    rows = report_rows(cfg, args)
    picked = pick_reports(rows, args)
    if not picked:
        _log(args, "没有匹配到学情报告")
        return 1
    root = resolve_root(cfg, args)
    root, _fallback_note = resolve_export_root(root)
    if _fallback_note:
        _log(args, _fallback_note.splitlines()[0])
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    if getattr(args, "topics", True) is False:
        options = replace(options, include_topics=False) if False else options
    thr = Throttle.from_config(cfg)
    if getattr(args, "rate_min", None) is not None:
        thr.min_delay = max(0.0, float(args.rate_min))
    if getattr(args, "rate_max", None) is not None:
        thr.max_delay = max(thr.min_delay, float(args.rate_max))
    if getattr(args, "concurrency", None) is not None:
        thr.concurrency = max(1, int(args.concurrency))
    thr.__post_init__()
    client = ReportClient(
        cfg.token,
        throttle=thr,
        student_id=str(cfg.get("student_id") or ""),
        school_id=str(cfg.get("school_id") or ""),
        clazz_id=str(cfg.get("clazz_id") or ""),
        app_token=str(cfg.get("app_token") or ""),
    )
    results: List[Dict[str, Any]] = []
    failed = 0
    _log(args, f"匹配 {len(picked)} 份报告，开始导出…")
    for i, row in enumerate(picked, 1):
        name = row.get("name") or row["examId"]
        _log(args, f"[{i}/{len(picked)}] {name}")
        try:
            raw = row.get("raw") or row
            if raw.get("_source") == "homework":
                from zx.homework_report import homework_folder

                target = homework_folder(raw, root, options)
            else:
                from zx.report import report_folder

                target = report_folder(
                    root,
                    {
                        "date": (row.get("date") or "")[:10],
                        "examName": name,
                        "examId": row["examId"],
                        "reportType": "exam",
                    },
                )
            if (getattr(options, "duplicate", "overwrite") or "overwrite") == "skip" and target.is_dir() and any(target.iterdir()):
                _log(args, f"  跳过（已存在）：{target}")
                results.append(
                    {
                        "examId": row["examId"],
                        "name": name,
                        "folder": str(target),
                        "files": [],
                        "skipped": True,
                    }
                )
                continue
            if raw.get("_source") == "homework":
                from zx.homework_report import build_homework_report, export_homework

                homework = build_homework_report(
                    client,
                    raw,
                    with_detail=True,
                    log=lambda msg: _log(args, "  " + msg),
                )
                folder, files = export_homework(homework, root, options, log=lambda msg: _log(args, "  " + msg))
                _log(args, f"  → {folder}")
                results.append(
                    {
                        "examId": row["examId"],
                        "name": name,
                        "folder": str(folder),
                        "files": [str(f) for f in files],
                        "kind": homework.get("kind_label"),
                    }
                )
                continue
            report = build_report(
                client,
                raw,
                with_topics=not getattr(args, "no_topics", False),
                with_sheets=not getattr(args, "no_sheets", False),
                log=lambda msg: _log(args, "  " + msg),
            )
            res = export_report(
                report, root, options, log=lambda msg: _log(args, "  " + msg)
            )
        except RiskStop as exc:
            _log(args, f"已停止：{exc}")
            return 5
        except Exception as exc:  # noqa: BLE001
            failed += 1
            _log(args, f"  失败：{exc}")
            results.append({"examId": row["examId"], "name": name, "error": str(exc)})
            continue
        _log(args, f"  → {res.folder}")
        results.append(
            {
                "examId": row["examId"],
                "name": name,
                "folder": str(res.folder),
                "files": [str(f) for f in res.files],
                "images": res.images,
            }
        )
    if getattr(args, "json", False):
        print(_json_text(results, args))
    else:
        print(f"完成：{len(results) - failed} 份，失败 {failed} 份 → {root}")
    return 5 if failed and failed == len(results) else 0


def cmd_report_patches(cfg: Config, args: argparse.Namespace) -> int:
    """补丁库命令行：校验、导入、查看、启停、导出便携包。

    导出学情报告时补丁会自动融合；这里不联网、不需要登录态，也不会改动导出目录。
    """
    from zx import report_patches as rp

    store = rp.PatchStore(getattr(args, "patch_dir", None) or None)
    action = args.patch_action
    values = list(getattr(args, "values", None) or [])
    as_json = bool(getattr(args, "json", False))

    def jsonable(value: Any) -> Any:
        """把补丁库返回的 Path 递归转为字符串，--json 才能稳定序列化。"""
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, dict):
            return {str(k): jsonable(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [jsonable(v) for v in value]
        return value

    def emit(payload: Any) -> None:
        payload = jsonable(payload)
        if as_json:
            print(_json_text(payload, args))
        elif isinstance(payload, list):
            for row in payload:
                print(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False))
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))

    def need(count: int) -> bool:
        if len(values) == count:
            return True
        print(f"用法错误：{action} 需要 {count} 个参数，收到 {len(values)} 个", file=sys.stderr)
        return False

    try:
        if action == "list":
            rows = store.list(include_invalid=True)
            if as_json:
                print(_json_text(jsonable(rows), args))
                return 0
            if not rows:
                print(f"补丁库为空：{store.root}")
                return 0
            for row in rows:
                patch = row.get("patch")
                if not patch:
                    print(f"无效  {row.get('path') or '?'}：{'；'.join(row.get('errors') or []) or row.get('error') or '无法读取'}")
                    continue
                target = patch["target"]
                label = "启用" if patch.get("enabled") else "停用"
                print(
                    f"{label}  {patch['patch_id']}  rev={patch.get('revision', 1)}  "
                    f"{target['question_id']}  {patch.get('title') or ''}  [{row.get('path') or ''}]"
                )
            return 0
        if action == "show":
            if not need(1):
                return 2
            patch = store.get(values[0])
            if patch is None:
                print(f"找不到有效补丁：{values[0]}", file=sys.stderr)
                return 1
            emit(patch)
            return 0
        if action == "validate":
            if not need(1):
                return 2
            path = Path(values[0]).expanduser()
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            patch = rp.validate_patch(data)
            emit({"valid": True, "patch_id": patch["patch_id"], "target": patch["target"],
                  "revision": patch.get("revision", 1), "operations": len(patch["operations"])})
            return 0
        if action == "import":
            if not values:
                print("用法错误：import 需要至少一个补丁 JSON、目录或 zip 路径", file=sys.stderr)
                return 2
            results: List[Dict[str, Any]] = []
            for source in values:
                results.extend(store.import_path(source))
            emit(results)
            return 0
        if action in ("enable", "disable"):
            if not need(1):
                return 2
            emit(store.set_enabled(values[0], action == "enable"))
            return 0
        if action == "export":
            if not need(1):
                return 2
            out = store.export_bundle(values[0], patch_ids=getattr(args, "ids", None))
            emit({"exported": str(out)})
            return 0
    except rp.PatchValidationError as exc:
        if as_json:
            print(_json_text({"valid": False, "errors": exc.errors}, args))
        else:
            print("补丁校验失败：", file=sys.stderr)
            for err in exc.errors:
                print(f"  - {err}", file=sys.stderr)
        return 1
    except (rp.PatchError, OSError, ValueError) as exc:
        print(f"补丁操作失败：{exc}", file=sys.stderr)
        return 1
    return 2


def library_client(cfg: Config, args: argparse.Namespace):
    """按配置/参数构造试卷库客户端；--harvest 会先把 token 写进配置文件。"""
    from zx.secretpaper import SecretPaperClient, harvest_tokens

    capdir = getattr(args, "harvest", None)
    if capdir:
        token, ui = harvest_tokens(capdir)
        cfg["axToken"], cfg["axId"] = token, ui
        cfg.save()
        print(f"已从 {capdir} 提取 axToken（{len(token)} 字符）和 AX-UI（{ui or '空'}），已写入配置文件")
    token = getattr(args, "ax_token", None) or str(cfg.get("axToken") or "")
    ui = getattr(args, "ax_ui", None) or str(cfg.get("axId") or "")
    if not token:
        from zx.secretpaper import copy_capture_hint
        raise SystemExit(f"缺少 axToken。\n{copy_capture_hint()}")
    return SecretPaperClient(token, ui)


def cmd_library(cfg: Config, args: argparse.Namespace) -> int:
    """下载 App「试卷库」里的真题试卷；--subject 可传多个（数理化语外生）。"""
    from zx.secretpaper import SecretPaperError, find_by_name, copy_capture_hint
    from zx.throttle import RiskStop

    client = library_client(cfg, args)
    try:
        subjects = client.subjects()
        cond = client.conditions()
    except SecretPaperError as exc:
        print(f"接口出错：{exc}", file=sys.stderr)
        if exc.code in (3001, 3002):
            print(copy_capture_hint(), file=sys.stderr)
        return 3

    grade_code = find_by_name(cond["grades"], getattr(args, "grade", "") or "")
    subject_names = _multi(getattr(args, "subject", None))
    year_names = _multi(getattr(args, "year", None))
    subject_codes = [(name, find_by_name(subjects, name)) for name in subject_names] or [("", "")]
    year_codes = [(name, find_by_name(cond["years"], name)) for name in year_names] or [("", "")]

    prov_opts = [{"code": str(p.get("areaId") or ""), "name": str(p.get("areaName") or "")}
                 for p in cond["provinces"]]
    # 「全部/全国/所有」这类词当作不筛选，避免拼出非法 provinceId（服务端 200001）
    _all_words = {"", "全部", "全国", "所有", "全部省份"}
    prov_arg = (getattr(args, "province", "") or "").strip()
    if prov_arg in _all_words:
        prov_arg = ""
    city_arg = (getattr(args, "city", "") or "").strip()
    if city_arg in _all_words:
        city_arg = ""
    year_arg = (getattr(args, "year", "") or "").strip()
    if year_arg in _all_words:
        year_arg = ""
    province_code = find_by_name(prov_opts, prov_arg)
    city_code = ""
    if getattr(args, "city", ""):
        try:
            city_opts = [{"code": str(c.get("areaId") or ""), "name": str(c.get("areaName") or "")}
                         for c in client.cities(province_code)]
            city_code = find_by_name(city_opts, args.city) if province_code else ""
        except SecretPaperError as exc:
            print(f"取城市列表失败：{exc}", file=sys.stderr)

    if province_code:
        targets = [province_code]
    else:
        targets = [str(p.get("areaId")) for p in cond["provinces"]]
        _log(args, f"未指定省份：将逐个查 {len(targets)} 个省级行政区")

    _log(args, "筛选：年级=%s 学科=%s 年份=%s 省份=%s 城市=%s 关键词=%s" % (
        grade_code or "全部",
        ",".join(n for n, _ in subject_codes) or "全部",
        ",".join(n for n, _ in year_codes) or "全部",
        getattr(args, "province", "") or ("全国" if not province_code else ""),
        getattr(args, "city", "") or "全部", getattr(args, "keyword", "") or "无"))

    keyword = (getattr(args, "keyword", "") or "").strip()
    limit_per = int(getattr(args, "limit_per_subject", 0) or 0)
    limit_total = int(getattr(args, "limit", 0) or 0)
    rows: List[Any] = []
    seen = set()
    errors: List[str] = []
    blocked = ""
    try:
        for subj_name, subj_code in subject_codes:
            per_subject = 0
            for _year_name, year_code in year_codes:
                for prov in targets:
                    # 只取还缺的条数，避免为了 1 条而翻遍整个省的全部页
                    need = 0
                    if limit_per:
                        need = limit_per - per_subject
                    if limit_total:
                        remain = limit_total - len(rows)
                        need = min(need, remain) if need else remain
                    try:
                        # 上游 pageSize 太小时会直接返回空表（实测 limit<=10 拿不到数据），
                        # 至少按 20 请求，再在循环里按 need 截断
                        for paper in client.iter_papers(
                            limit=max(need, 20) if need else 0,
                            province_id=prov, city_id=city_code,
                            grade_code=grade_code, subject_code=subj_code, year_code=year_code,
                        ):
                            if keyword and keyword not in paper.title:
                                continue
                            if paper.id in seen:
                                continue
                            seen.add(paper.id)
                            rows.append(paper)
                            per_subject += 1
                            _log(args, f"  {len(rows):4d}. [{paper.province_name or prov}] "
                                       f"{paper.title}  [{paper.exam_type_txt}]  {paper.topic_count} 题")
                            if limit_per and per_subject >= limit_per:
                                break
                            if limit_total and len(rows) >= limit_total:
                                break
                    except RiskStop as exc:
                        blocked = str(exc)
                        errors.append(f"省 {prov}: {exc}")
                        _log(args, f"  ⛔ {exc} —— 停止后续查询")
                    except SecretPaperError as exc:
                        errors.append(f"省 {prov}: {exc}")
                        _log(args, f"  省 {prov} 查询失败：{exc}")
                    if blocked:
                        break
                    if (limit_per and per_subject >= limit_per) or (limit_total and len(rows) >= limit_total):
                        break
                if blocked:
                    break
                if (limit_per and per_subject >= limit_per) or (limit_total and len(rows) >= limit_total):
                    break
            if limit_total and len(rows) >= limit_total:
                break
    except SecretPaperError as exc:
        print(f"取列表失败：{exc}", file=sys.stderr)
        return 3

    if getattr(args, "json", False):
        preview = [
            {"id": p.id, "title": p.title, "province": p.province_name,
             "examType": p.exam_type_txt, "topics": p.topic_count}
            for p in rows
        ]
        if getattr(args, "list_only", False):
            print(_json_text(preview, args))
            return 0
    elif not rows:
        if getattr(args, "json", False):
            print("[]")
        else:
            print("没有匹配的试卷。")
        return 5 if blocked else 0
    if not getattr(args, "json", False):
        print(f"\n共 {len(rows)} 份。")

    root = Path(getattr(args, "out", "") or cfg.get("output_dir") or "out/paperlib")
    root, _fallback_note = resolve_export_root(root)
    if _fallback_note:
        _log(args, _fallback_note.splitlines()[0])
    root.mkdir(parents=True, exist_ok=True)
    if getattr(args, "list_only", False):
        _log(args, f"（--list-only：只列清单，未下载；目录 {root}）")
        return 0

    from zx.paperlib import download_many, write_index

    index, failed = download_many(
        client,
        rows,
        root,
        grade_label=grade_code,
        with_images=getattr(args, "images", True),
        formats=tuple(export_options(cfg, args).formats),
        duplicate=str(cfg.get("duplicate_policy") or "overwrite"),
    )
    write_index(root, index, {
        "年级": grade_code,
        "学科": ",".join(n for n, _ in subject_codes),
        "年份": ",".join(n for n, _ in year_codes),
        "省份": getattr(args, "province", ""), "城市": getattr(args, "city", ""),
    })
    saved = sum(1 for r in index if r.get("pdf_bytes"))
    if getattr(args, "json", False):
        print(_json_text({
            "downloaded": len(index), "pdf": saved, "failed": len(failed),
            "root": str(root),
            "failures": [{"title": p.title, "reason": why} for p, why in failed][:50],
            "queryErrors": errors[:20],
        }, args))
    else:
        for paper, reason in failed:
            print(f"  FAIL {paper.title}：{reason}")
        print(f"\n完成：成功 {len(index)} 份（PDF {saved} 个），失败 {len(failed)} 份 → {root}")
    if blocked:
        print(f"注意：{blocked}（已停止继续查询，可稍后重跑，已下载的会跳过）", file=sys.stderr)
        return 5
    return 0


def cmd_doctor(cfg: Config, args: argparse.Namespace) -> int:
    """启动前自检：Python / tkinter / 依赖 / 目录 / 配置，失败就打印原因。"""
    import platform
    import tempfile

    print("== 环境自检 ==")
    print(f"Python   {platform.python_version()} ({sys.executable})")
    print(f"程序目录 {Path(__file__).resolve().parent}")
    ok = True

    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        print(f"tkinter  {tk.TkVersion}")
        root.destroy()
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"tkinter  ✗ 不可用：{exc!r}")
        print("         这个 Python 没带 tkinter，请换用 python.org 的完整安装包")

    # 只探测、不导入：扩展模块 ABI 不匹配时 import 会直接把解释器打崩（0xC0000005），
    # 那样连日志都来不及写，所以这里用 find_spec。
    import importlib.util

    for mod in ("requests", "fitz", "tqdm", "websocket"):
        spec = None
        try:
            spec = importlib.util.find_spec(mod)
        except Exception:  # noqa: BLE001
            spec = None
        print(f"依赖     {mod:<10} {'✓' if spec else '✗ 找不到'}")
        if not spec:
            ok = False
    # find_spec 只能证明文件存在；Pillow 的 C 扩展必须与当前 Python 版本匹配，
    # 否则导入时才会报 ImportError（图片去水印裁剪会静默失效）。
    try:
        from PIL import Image as _PilImage  # noqa: F401

        print("依赖     Pillow 可正常导入（图片去水印裁剪可用）")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"依赖     Pillow ✗ 无法导入：{exc!r}")
        print(
            f"         当前解释器 {sys.executable} 与 vendor/Pillow 版本不匹配，"
            "请用 start-gui.bat / start-cli.bat 启动（会自动选择可用解释器）"
        )

    for label, path in (("配置目录", Path(cfg.path).parent if cfg.path else Path.cwd()),
                        ("导出目录", Path(cfg.output_dir)),
                        ("临时目录", Path(tempfile.gettempdir()))):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".zx-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            print(f"{label}   {path}（可写）")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"{label}   ✗ {path}：{exc!r}")

    print("== 自检" + ("通过 ==" if ok else "失败 =="))
    return 0 if ok else 1


def cmd_gui(cfg: Config, args: argparse.Namespace) -> int:
    from zx.gui import main as gui_main

    gui_main(cfg)
    return 0


def cmd_sync(cfg: Config, args: argparse.Namespace) -> int:
    """单向同步当前用户的学情报告 / 错题本到本地（增量，不包含全国试卷）。"""
    from zx.report import ReportClient
    from zx.sync import (
        build_sync_plan,
        normalize_formats,
        plan_text,
        select_subjects,
        sync_image_settings,
        sync_user_data,
        unknown_subjects,
    )
    from zx.throttle import make_sync_throttle, sync_fast_enabled

    fast_mode = sync_fast_enabled(cfg, getattr(args, "fast", None))
    throttle = make_sync_throttle(
        cfg,
        fast=fast_mode,
        concurrency_override=getattr(args, "fast_concurrency", None),
    )
    client = ensure_client(cfg, throttle=throttle)
    reporter = ReportClient(
        cfg.token,
        throttle=throttle,
        student_id=str(cfg.get("student_id") or ""),
        school_id=str(cfg.get("school_id") or ""),
        clazz_id=str(cfg.get("clazz_id") or ""),
        app_token=str(cfg.get("app_token") or ""),
    )
    threads, image_throttle = sync_image_settings(
        cfg,
        fast_mode=fast_mode,
        threads_override=getattr(args, "threads", None),
    )
    if fast_mode:
        _log(
            args,
            f"同步高效模式已开启：接口并发 {throttle.concurrency}，"
            f"请求间隔 {throttle.min_delay:g}~{throttle.max_delay:g} 秒，"
            f"图片线程 {threads}；遇到 429/风控/登录失效仍会自动停止",
        )
    else:
        _log(
            args,
            f"同步普通模式（高效模式已关闭）：接口并发 {throttle.concurrency}，"
            f"请求间隔 {throttle.min_delay:g}~{throttle.max_delay:g} 秒，图片线程 {threads}",
        )
    root = Path(args.root).expanduser() if getattr(args, "root", None) else cfg.sync_dir
    formats = normalize_formats(
        getattr(args, "formats", None) or cfg.sync_formats
    )
    full = bool(getattr(args, "full", False))
    requested = getattr(args, "subjects", None)
    _log(args, "正在实际拉取列表，生成同步范围…")
    refresh_list = bool(getattr(args, "refresh", False))
    if refresh_list:
        _log(args, "已选择刷新列表：忽略缓存重新拉取范围")
    plan = build_sync_plan(
        client,
        reporter,
        root,
        formats,
        log=lambda msg: _log(args, msg),
        use_cache=True,
        refresh=refresh_list,
    )
    _log(args, plan_text(plan))
    if requested:
        unknown = unknown_subjects(plan, requested)
        if unknown:
            _log(args, f"✗ 未知学科：{'、'.join(unknown)}")
            return 2
    selected = select_subjects(plan, requested, full=full)
    selected_set = set(selected)
    not_selected = [
        sp.name
        for sp in plan.subjects
        if sp.status != "completed" and sp.name not in selected_set
    ]
    _log(
        args,
        f"本次同步学科（{len(selected)} 个）：{'、'.join(selected) if selected else '（无，已完成的学科会自动跳过）'}",
    )
    if not_selected:
        _log(args, f"未选学科（不会同步）：{'、'.join(not_selected)}")
    if not getattr(args, "yes", False):
        if sys.stdin is not None and sys.stdin.isatty():
            try:
                answer = input("按以上范围开始同步？[y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("y", "yes"):
                _log(args, "已取消同步")
                return 0
        else:
            _log(args, "非交互环境：未确认，已取消同步（确认请加 --yes）")
            return 0
    _log(
        args,
        f"开始同步到 {root}（格式：{' / '.join(formats)}，"
        f"{'全量重导' if full else '增量'}）…",
    )
    if not selected:
        _log(args, "没有需要同步的学科（已完成的学科已跳过）")
    stats = sync_user_data(
        client,
        reporter,
        root,
        formats=formats,
        full=full,
        log=lambda msg: _log(args, msg),
        threads=threads,
        plan=plan,
        selected_subjects=selected,
        image_throttle=image_throttle,
    )
    if getattr(args, "json", False):
        print(_json_text(stats.as_dict(), args))
    if stats.stopped:
        return 130
    return 1 if stats.errors else 0


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zhixue_downloader",
        description="智学网下载器：作业文件 / 考试试卷 / 试卷库 / 错题本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--config", help="配置文件路径（默认 ./zhixue_config.json）")
    parser.add_argument("--gui", action="store_true", help="打开图形界面")
    parser.add_argument("--doctor", action="store_true", help="启动前自检（Python/tkinter/依赖/目录）")
    parser.add_argument("-v", "--version", action="version", version=f"智学网下载器 {VERSION}")

    th = parser.add_argument_group("限速（防封号）")
    th.add_argument("--delay-min", type=float, help="请求最小间隔秒（默认 0.35）")
    th.add_argument("--delay-max", type=float, help="请求最大间隔秒（默认 1.1）")
    th.add_argument("--concurrency", type=int, help="同时进行的请求数（默认 2）")
    th.add_argument("--retries", type=int, help="失败重试次数（默认 4）")

    sub = parser.add_subparsers(dest="command")

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--years", type=int, default=3, help="扫描最近几个学年（默认 3，0 表示全部）")
        p.add_argument("--root", help="导出目录（默认取配置里的 output_dir）")
        p.add_argument(
            "--formats",
            nargs="+",
            choices=["json", "md", "docx", "pdf"],
            help="导出格式：json md docx pdf（默认取配置，初始 json md）",
        )
        p.add_argument("--no-tree", action="store_true", help="不按筛选建目录树（学科/年级/年份/地区）")
        p.add_argument("--no-images", action="store_true", help="不下载图片，只保留原始链接")
        p.add_argument("--no-sheets", action="store_true", help="不下载答题卡原卷")
        p.add_argument("--no-errors", action="store_true", help="不下载错题本")
        p.add_argument("--threads", type=int, help="图片并发数（默认 6）")
        p.add_argument("--duplicate", choices=["overwrite", "skip"],
                       help="目标目录已存在：overwrite 覆盖（默认）/ skip 跳过（默认取配置 duplicate_policy）")
        p.add_argument(
            "--math-display",
            dest="math_display",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="复杂公式转成行间 $$…$$（默认跟随配置，默认开）；--no-math-display 保持纯行内",
        )
        p.add_argument("--json", action="store_true", help="只输出 JSON（便于管道），日志走 stderr")
        p.add_argument("--json-raw", dest="json_raw", action="store_true",
                       help="JSON 里保留中文（默认转义成 \\uXXXX，穿过 PowerShell 不乱码）")

    def add_filters(p: argparse.ArgumentParser, *, keyword: bool = True,
                    ids: bool = False, school: bool = True) -> None:
        """与 GUI 试卷库一致的筛选维度；多个值用逗号分隔。"""
        p.add_argument("--subject", help="学科，如 数学,物理")
        p.add_argument("--grade", help="年级，如 高三")
        p.add_argument("--exam-year", dest="exam_year", help="年份，如 2025,2026")
        p.add_argument("--region", help="地区，如 江苏")
        if school:
            p.add_argument("--school", help="学校名，如 第九中学")
        p.add_argument("--type", help="类型，如 月考,周测,期中")
        if keyword:
            p.add_argument("--keyword", help="关键词（考试名/试卷名/学科）")
        p.add_argument("--limit", type=int, default=0, help="最多多少条（0 = 不限）")
        if ids:
            p.add_argument("--ids-from", dest="ids_from", metavar="FILE|-",
                           help="从文件/stdin 读取要导出的 examId+paperId 清单（JSON 或 examId paperId）")

    p_login = sub.add_parser("login", help="从本机 Edge/Chrome 获取登录态")
    p_login.add_argument("--wait", type=int, default=180, help="等待登录的秒数（默认 180）")
    p_login.add_argument(
        "--browser", choices=["edge", "chrome"], default="edge", help="用哪个浏览器取登录态（默认 Edge）"
    )
    p_login.add_argument(
        "--script", action="store_true", help="生成登录脚本让你双击（打包版被安全软件拦截时用）"
    )
    sub.add_parser("status", help="查看登录态与配置")
    st = sub.add_parser("selftest", help="检查某个目录能不能写（排查权限问题）")
    st.add_argument("--dir", default="", help="要测试的目录；留空测默认导出目录")

    p_years = sub.add_parser("years", help="检查学年窗口（数据查不到时先跑这个）")
    add_common(p_years)

    add_common(sub.add_parser("exams", help="列出可下载的考试"))

    p_exam = sub.add_parser("export-exam", help="导出整场考试（含各科试卷与错题本）")
    add_common(p_exam)
    p_exam.add_argument("--id", help="按 examId 精确指定")
    p_exam.add_argument("--ids", help="多个 examId，逗号分隔（支持 8 位前缀）")
    p_exam.add_argument("--all", action="store_true", help="导出匹配到的全部考试")
    p_exam.add_argument("--index", help="按 exams 列表里的序号（从 1 开始）")
    p_exam.add_argument("--keyword", help="按考试名称关键词匹配")
    p_exam.add_argument("--type", help="按考试类型过滤（配合 --all），如 月考,周测")
    p_exam.add_argument("--exam-year", dest="exam_year", help="按年份过滤（配合 --all）")

    p_list = sub.add_parser("papers", help="列出我的试卷（可按学科/年级/年份/地区/类型/学校过滤）")
    add_common(p_list)
    add_filters(p_list)

    p_err_list = sub.add_parser("errors", help="列出有错题本的试卷")
    add_common(p_err_list)
    add_filters(p_err_list)

    for _name, _help in (("export-papers", "批量导出试卷（按筛选条件，默认全部）"),
                         ("export-errors", "批量导出错题本（只含有错题的卷）")):
        _p = sub.add_parser(_name, help=_help)
        add_common(_p)
        add_filters(_p, ids=True)
        _p.add_argument("--all", action="store_true", help="导出全部匹配到的（也是默认行为）")
        _p.add_argument("--ids", help="paperId / examId 前缀，逗号分隔")
        _p.add_argument("--index", help="按 papers/errors 列表里的序号，如 1,3-5")

    p_ht = sub.add_parser("harvest-app-token", help="从抓包目录提取 App token（作业详情用）并写入配置")
    p_ht.add_argument("--capture", help="抓包根目录，默认 probe/cap")

    p_rep = sub.add_parser("reports", help="列出学情报告（考试报告 / 作业报告）")
    add_common(p_rep)
    p_rep.add_argument("--type", dest="report_type", default="all",
                       help="exam（考试报告）| homework（作业报告）| both，默认 exam")
    p_rep.add_argument("--keyword", help="按报告名称过滤")
    p_rep.add_argument("--limit", type=int, default=0, help="最多多少条（0 = 不限）")

    p_rep_exp = sub.add_parser("export-reports", help="批量导出学情报告（md/json/word/pdf 含图）")
    add_common(p_rep_exp)
    p_rep_exp.add_argument("--type", dest="report_type", default="all",
                           help="exam | homework | both，默认 exam")
    p_rep_exp.add_argument("--keyword", help="按报告名称过滤")
    p_rep_exp.add_argument("--limit", type=int, default=0, help="最多处理多少份（0 = 不限）")
    p_rep_exp.add_argument("--all", action="store_true", help="导出全部匹配到的（默认行为）")
    p_rep_exp.add_argument("--ids", help="examId 或 8 位前缀，逗号分隔")
    p_rep_exp.add_argument("--index", help="按 reports 列表里的序号，如 1,3-5")
    p_rep_exp.add_argument("--ids-from", dest="ids_from", metavar="FILE|-",
                           help="从文件/stdin 读取 examId 清单（JSON 或每行一个）")
    p_rep_exp.add_argument("--no-topics", dest="no_topics", action="store_true", help="不拉题目作答明细",
                           default=argparse.SUPPRESS)
    p_rep_exp.add_argument("--rate-min", dest="rate_min", type=float, help="请求最小间隔秒（覆盖配置，仅本次）")
    p_rep_exp.add_argument("--rate-max", dest="rate_max", type=float, help="请求最大间隔秒（覆盖配置，仅本次）")
    p_rep_exp.add_argument("--concurrency", type=int, help="同时请求数（覆盖配置，仅本次）")
    p_rep_exp.add_argument(
        "--patch-dir", "--patches-dir", dest="patch_dir", metavar="DIR",
        help="补丁库目录（默认 <程序目录>/config/report_patches；有匹配的有效补丁会在导出时自动融合）",
    )
    p_rep_exp.add_argument(
        "--no-patches", action="store_true", help="本次不融合补丁，导出平台原始数据以便对照",
    )

    p_patches = sub.add_parser(
        "report-patches", help="补丁库：校验、导入、查看、启停、导出便携包（不需登录态）",
    )
    p_patches.add_argument("patch_action", choices=["list", "show", "validate", "import", "enable", "disable", "export"],
                           metavar="{list,show,validate,import,enable,disable,export}")
    p_patches.add_argument("values", nargs="*", metavar="VALUE",
                           help="show/enable/disable 的补丁 UUID；import 的一个或多个文件/目录/zip；export 的输出 zip；validate 的补丁 JSON")
    p_patches.add_argument("--patch-dir", "--patches-dir", dest="patch_dir", metavar="DIR",
                           help="补丁库目录（默认 <程序目录>/config/report_patches）")
    p_patches.add_argument("--ids", nargs="+", metavar="UUID", help="export 时只打包指定补丁")
    p_patches.add_argument("--json", action="store_true", help="只输出 JSON")
    p_patches.add_argument("--json-raw", dest="json_raw", action="store_true", help="JSON 保留中文原文")

    p_sync = sub.add_parser(
        "sync",
        help="单向同步当前用户最近3学年的学情报告与错题本到本地（增量，不含全国试卷）",
    )
    p_sync.add_argument("--root", help="同步目录（默认取配置 sync_dir）")
    p_sync.add_argument(
        "--formats",
        nargs="+",
        choices=["json", "md", "docx", "pdf"],
        help="同步输出格式（默认取配置 sync_formats，初始 json md）",
    )
    p_sync.add_argument("--full", action="store_true", help="忽略增量状态，全部重新导出")
    p_sync.add_argument(
        "--subjects",
        nargs="+",
        help="只同步指定学科（名称或编码，可多个；默认同步所有未完成学科）",
    )
    p_sync.add_argument("-y", "--yes", action="store_true", help="跳过同步前的范围确认提示")
    p_sync.add_argument(
        "--refresh",
        action="store_true",
        help="忽略列表缓存，重新拉取学科与学年范围",
    )
    p_sync.add_argument(
        "--threads",
        type=int,
        help="图片并发数（普通模式默认 6；高效模式默认 12）",
    )
    p_sync.add_argument(
        "--fast",
        dest="fast",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="同步是否启用高效模式（默认跟随配置 sync_fast_mode，初始开启；--no-fast 关闭）",
    )
    p_sync.add_argument(
        "--fast-concurrency",
        dest="fast_concurrency",
        type=int,
        help="高效模式接口并发数（默认取配置 sync_fast_concurrency=6）",
    )
    p_sync.add_argument("--json", action="store_true", help="只输出 JSON 统计（日志走 stderr）")

    p_lib = sub.add_parser("library", help="下载 App 试卷库（真题/模拟卷 PDF）")
    p_lib.add_argument("--harvest", metavar="CAPDIR", help="从抓包目录提取 axToken / AX-UI 并写入配置")
    p_lib.add_argument("--ax-token", dest="ax_token", help="直接指定 axToken（AT 头）")
    p_lib.add_argument("--ax-ui", dest="ax_ui", help="直接指定 AX-UI 设备号")
    p_lib.add_argument("--grade", help="年级，如 高三 或 12")
    p_lib.add_argument("--subject", nargs="+",
                       help="学科，可传多个：数学 物理 化学 语文 英语 生物")
    p_lib.add_argument("--year", help="年份，如 2026（可逗号分隔多个）")
    p_lib.add_argument("--limit-per-subject", dest="limit_per_subject", type=int, default=0,
                       help="每个学科最多下多少份（默认 0 = 不限）")
    p_lib.add_argument("--json", action="store_true", help="只输出 JSON（便于管道）")
    p_lib.add_argument("--province", help="省份，如 江苏 或 881")
    p_lib.add_argument("--city", help="城市，如 南京市")
    p_lib.add_argument("--keyword", help="只保留标题含该词的试卷")
    p_lib.add_argument("--limit", type=int, default=0, help="最多多少份（默认 0 = 不限）")
    p_lib.add_argument("--list-only", dest="list_only", action="store_true", help="只列清单不下载")
    p_lib.add_argument("--no-images", dest="images", action="store_false", help="不下载封面图")
    p_lib.add_argument("--out", "--root", dest="out", help="输出目录（默认 out/paperlib，--root 同义）")
    p_lib.add_argument(
        "--formats", nargs="+", choices=["json", "md", "docx", "pdf"], help="额外导出格式"
    )
    p_lib.add_argument("--no-tree", action="store_true", help="不按筛选建目录树")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    args = build_parser().parse_args(argv)
    cfg = Config.load(getattr(args, "config", None))
    for opt, key in (
        ("delay_min", "throttle_min_delay"),
        ("delay_max", "throttle_max_delay"),
        ("concurrency", "throttle_concurrency"),
        ("retries", "throttle_retries"),
    ):
        value = getattr(args, opt, None)
        if value is not None:
            cfg[key] = value

    # 行间公式开关：命令行显式指定优先，否则跟随配置（默认开）
    math_display = getattr(args, "math_display", None)
    if math_display is None:
        math_display = cfg.get("math_display", True)
    set_math_display(bool(math_display))

    if getattr(args, "doctor", False):
        return cmd_doctor(cfg, args)

    if getattr(args, "gui", False):
        return cmd_gui(cfg, args)

    command = getattr(args, "command", None)
    handlers = {
        "harvest-app-token": cmd_harvest_app_token,
        "login": cmd_login,
        "status": cmd_status,
        "exams": cmd_exams,
        "papers": cmd_papers,
        "errors": cmd_errors,
        "export-exam": cmd_export_exam,
        "reports": cmd_reports,
        "export-reports": cmd_export_reports,
        "report-patches": cmd_report_patches,
        "sync": cmd_sync,
        "export-papers": cmd_export_papers,
        "export-errors": cmd_export_errors,
        "library": cmd_library,
        "selftest": cmd_selftest,
        "years": cmd_years,
    }
    if command in handlers:
        return handlers[command](cfg, args)
    return interactive_homework(cfg, args)


if __name__ == "__main__":
    while True:
        try:
            code = main()
        except RiskStop as exc:
            print(f"\n⛔ 已自动停止：{exc}")
            print("   为避免账号被限流/风控，本工具不会继续重试。")
            print("   · token 失效 → 重新登录 / 重新抓包提取 AT")
            print("   · 请求过频 → 调大间隔：--delay-min 0.8 --delay-max 2.0")
            code = 4
        except AuthError as exc:
            print(f"\n登录态问题：{exc.message}")
            code = 2
        except ZhixueError as exc:
            print(f"\n接口出错：{exc.message}（code={exc.code}）")
            code = 3
        except KeyboardInterrupt:
            print("\n已中断。")
            code = 130
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            code = 1
        if not sys.stdin.isatty() or len(sys.argv) > 1:
            sys.exit(code)
        if input("\n是否重启程序？"):
            os.system("cls")
        else:
            sys.exit(code)
