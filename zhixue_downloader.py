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
from typing import Any, Dict, List, Optional

import requests
from tqdm import tqdm

from zx.api import AuthError, ZhixueClient, ZhixueError, jwt_expiry
from zx.config import Config
from zx.throttle import RiskStop
from zx.export import ExportOptions, export_exam, export_single_paper

VERSION = "3.0"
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
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(timestamp) // 1000))
    except (TypeError, ValueError):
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

    response = requests.get(file_data["path"], stream=True, timeout=60)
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


def build_client(cfg: Config) -> ZhixueClient:
    return ZhixueClient(
        cfg.token, cfg.uid, log=lambda msg: print(f"  · {msg}"),
        session_id=str(cfg.get("tlsysSessionId") or ""),
    )


def ensure_client(cfg: Config, auto_chrome: bool = True) -> ZhixueClient:
    """确保拿到可用登录态，拿不到就引导用户处理。"""
    client = build_client(cfg)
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
                return build_client(cfg)
        except Exception as exc:  # noqa: BLE001
            print(f"  未读到：{exc}")

    print("\n可以这样修复：")
    print("  1) python zhixue_downloader.py login     # 打开专用浏览器，登录后自动抓取")
    print("  2) python zhixue_downloader.py --gui     # 图形界面里点「从 Chrome 自动获取」")
    print("  3) 手动在 zhixue_config.json 里填 token")
    raise AuthError("登录态无效", "请先执行 login 或更新配置里的 token")


def cmd_login(cfg: Config, args: argparse.Namespace) -> int:
    from zx.chrome import default_profile_dir, ensure_login

    profile = Path(str(cfg.get("chrome_profile") or "")).expanduser() if cfg.get("chrome_profile") else default_profile_dir()
    print(f"浏览器配置目录：{profile}")
    print("先尝试复用已保存的登录态；若没有可用的，会打开浏览器让你登录（最多等 3 分钟）。")
    token, uid = ensure_login(
        profile,
        int(cfg.get("debug_port") or 0) or None,
        log=lambda msg: print(f"  {msg}"),
        wait_seconds=int(getattr(args, "wait", 180) or 180),
    )
    cfg["token"], cfg["uid"] = token, uid
    cfg.save()
    print(f"登录态已保存：{describe_login(cfg)}")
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
    return ExportOptions(
        formats=formats,
        images=not getattr(args, "no_images", False),
        sheets=not getattr(args, "no_sheets", False),
        errorbooks=not getattr(args, "no_errors", False),
        threads=int(getattr(args, "threads", None) or cfg.get("image_threads") or 6),
        tree=not getattr(args, "no_tree", False),
        grade=str(cfg.get("grade_label") or ""),
        region=str(cfg.get("region_label") or ""),
    )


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
            f'{exam.get("examName")}  [{exam.get("examType")}]'
            f'{score_text}  {str(exam.get("examId"))[:8]}'
        )


def cmd_exams(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    print_exams(exams)
    print(f"\n共 {len(exams)} 场考试。")
    return 0


def cmd_export_exam(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    exams = load_exams(cfg, client, int(getattr(args, "years", 3) or 3))
    exam = pick_exam(exams, args)
    if not exam:
        print("没有找到指定考试，可先用 exams 命令查看列表。")
        return 1
    root = resolve_root(cfg, args)
    root.mkdir(parents=True, exist_ok=True)
    log = lambda msg: print(msg, flush=True)  # noqa: E731
    result = export_exam(client, exam, root, export_options(cfg, args), log)
    print(f"\n完成：{result.summary}")
    print(f"目录：{result.root}")
    if result.failed_images:
        print(f"有 {len(result.failed_images)} 张图片下载失败（详见 json 的 failedImages）。")
    return 0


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
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    total, images = 0, 0
    for exam, paper in iter_papers(cfg, client, args):
        subject = str(paper.get("subjectName") or "")
        name = str(paper.get("paperName") or "")
        print(f'\n>>> {exam.get("examName")} / {subject} {name}')
        try:
            result = export_single_paper(client, exam, paper, root, options, lambda m: print(m, flush=True))
        except ZhixueError as exc:
            print(f"  失败：{exc.message}")
            continue
        total += 1
        images += result.images
    print(f"\n共导出 {total} 份试卷，{images} 张图片 → {root}")
    return 0


def cmd_export_errors(cfg: Config, args: argparse.Namespace) -> int:
    client = ensure_client(cfg)
    root = resolve_root(cfg, args)
    root.mkdir(parents=True, exist_ok=True)
    options = export_options(cfg, args)
    options.sheets = False  # 只要错题本
    total, topics, images = 0, 0, 0
    for exam, paper in iter_papers(cfg, client, args, need_errorbook=True):
        subject = str(paper.get("subjectName") or "")
        name = str(paper.get("paperName") or "")
        print(f'\n>>> {exam.get("examName")} / {subject} {name}')
        try:
            result = export_single_paper(client, exam, paper, root, options, lambda m: print(m, flush=True))
        except ZhixueError as exc:
            print(f"  失败：{exc.message}")
            continue
        total += 1
        topics += result.topics
        images += result.images
    print(f"\n共导出 {total} 份错题本，{topics} 道错题，{images} 张图片 → {root}")
    return 0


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
    """下载 App「试卷库」里的真题试卷（PDF）。"""
    from zx.secretpaper import SecretPaperError, find_by_name, safe_filename, copy_capture_hint

    client = library_client(cfg, args)
    try:
        subjects = client.subjects()
        cond = client.conditions()
    except SecretPaperError as exc:
        print(f"接口出错：{exc}")
        if exc.code in (3001, 3002):
            print(copy_capture_hint())
        return 3

    grade_code = find_by_name(cond["grades"], getattr(args, "grade", "") or "")
    subject_code = find_by_name(subjects, getattr(args, "subject", "") or "")
    year_code = find_by_name(cond["years"], getattr(args, "year", "") or "")
    # 省份/城市字段名是 areaId/areaName，先归一化再匹配
    prov_opts = [{"code": str(p.get("areaId") or ""), "name": str(p.get("areaName") or "")}
                 for p in cond["provinces"]]
    province_code = find_by_name(prov_opts, getattr(args, "province", "") or "")
    city_code = ""
    if getattr(args, "city", ""):
        try:
            city_opts = [{"code": str(c.get("areaId") or ""), "name": str(c.get("areaName") or "")}
                         for c in client.cities(province_code)]
            city_code = find_by_name(city_opts, args.city) if province_code else ""
        except SecretPaperError as exc:
            print(f"取城市列表失败：{exc}")

    # 省份是该接口的必填项；没指定就逐个省查一遍（全国汇总）
    if province_code:
        targets = [province_code]
    else:
        targets = [str(p.get("areaId")) for p in cond["provinces"]]
        print(f"未指定省份：将逐个查 {len(targets)} 个省级行政区（约 {len(targets)} 次请求）")

    print("筛选：年级=%s 学科=%s 年份=%s 省份=%s 城市=%s 关键词=%s" % (
        grade_code or "全部", subject_code or "全部", year_code or "全部",
        getattr(args, "province", "") or ("全国" if not province_code else ""),
        getattr(args, "city", "") or "全部", getattr(args, "keyword", "") or "无"))

    limit = int(getattr(args, "limit", 0) or 0)
    keyword = (getattr(args, "keyword", "") or "").strip()
    rows: List[Any] = []
    seen = set()
    try:
        for prov in targets:
            try:
                for paper in client.iter_papers(limit=limit, province_id=prov, city_id=city_code,
                                                grade_code=grade_code, subject_code=subject_code,
                                                year_code=year_code):
                    if keyword and keyword not in paper.title:
                        continue
                    if paper.id in seen:
                        continue
                    seen.add(paper.id)
                    rows.append(paper)
                    print(f"  {len(rows):3d}. [{paper.province_name or prov}] {paper.title}"
                          f"  [{paper.exam_type_txt}]  {paper.topic_count} 题")
                    if limit and len(rows) >= limit:
                        break
            except SecretPaperError as exc:
                print(f"  省 {prov} 查询失败：{exc}")
            if limit and len(rows) >= limit:
                break
    except SecretPaperError as exc:
        print(f"取列表失败：{exc}")
        return 3

    if not rows:
        print("没有匹配的试卷。")
        return 0
    print(f"\n共 {len(rows)} 份。")

    root = Path(getattr(args, "out", "") or cfg.get("output_dir") or "out/paperlib")
    root.mkdir(parents=True, exist_ok=True)
    if getattr(args, "list_only", False):
        print(f"（--list-only：只列清单，未下载；目录 {root}）")
        return 0

    from zx.paperlib import download_many, write_index

    index, failed = download_many(
        client,
        rows,
        root,
        grade_label=grade_code,
        with_images=getattr(args, "images", True),
        formats=tuple(export_options(cfg, args).formats),
    )
    write_index(root, index, {
        "年级": grade_code, "学科": subject_code, "年份": year_code,
        "省份": getattr(args, "province", ""), "城市": getattr(args, "city", ""),
    })
    for paper, reason in failed:
        print(f"  FAIL {paper.title}：{reason}")
    saved = sum(1 for r in index if r.get("pdf_bytes"))
    print(f"\n完成：成功 {len(index)} 份（PDF {saved} 个），失败 {len(failed)} 份 → {root}")
    return 0


def cmd_gui(cfg: Config, args: argparse.Namespace) -> int:
    from zx.gui import main as gui_main

    gui_main(cfg)
    return 0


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

    p_login = sub.add_parser("login", help="从本机 Chrome 自动获取登录态")
    p_login.add_argument("--wait", type=int, default=180, help="等待登录的秒数（默认 180）")
    sub.add_parser("status", help="查看登录态与配置")

    add_common(sub.add_parser("exams", help="列出可下载的考试"))

    p_exam = sub.add_parser("export-exam", help="导出整场考试（含各科试卷与错题本）")
    add_common(p_exam)
    p_exam.add_argument("--id", help="按 examId 精确指定")
    p_exam.add_argument("--index", help="按 exams 列表里的序号（从 1 开始）")
    p_exam.add_argument("--keyword", help="按考试名称关键词匹配")

    p_papers = sub.add_parser("export-papers", help="批量导出试卷库里的试卷")
    add_common(p_papers)
    p_papers.add_argument("--keyword", help="只导出名称含该关键词的考试/试卷")
    p_papers.add_argument("--limit", type=int, help="最多导出多少份")

    p_errors = sub.add_parser("export-errors", help="批量导出错题本（只含有错题的卷）")
    add_common(p_errors)
    p_errors.add_argument("--keyword", help="只导出名称含该关键词的考试/试卷")
    p_errors.add_argument("--limit", type=int, help="最多导出多少份")

    p_lib = sub.add_parser("library", help="下载 App 试卷库（真题/模拟卷 PDF）")
    p_lib.add_argument("--harvest", metavar="CAPDIR", help="从抓包目录提取 axToken / AX-UI 并写入配置")
    p_lib.add_argument("--ax-token", dest="ax_token", help="直接指定 axToken（AT 头）")
    p_lib.add_argument("--ax-ui", dest="ax_ui", help="直接指定 AX-UI 设备号")
    p_lib.add_argument("--grade", help="年级，如 高三 或 12")
    p_lib.add_argument("--subject", help="学科，如 数学 或 02")
    p_lib.add_argument("--year", help="年份，如 2026")
    p_lib.add_argument("--province", help="省份，如 江苏 或 881")
    p_lib.add_argument("--city", help="城市，如 南京市")
    p_lib.add_argument("--keyword", help="只保留标题含该词的试卷")
    p_lib.add_argument("--limit", type=int, default=0, help="最多多少份（默认 0 = 不限）")
    p_lib.add_argument("--list-only", dest="list_only", action="store_true", help="只列清单不下载")
    p_lib.add_argument("--no-images", dest="images", action="store_false", help="不下载封面图")
    p_lib.add_argument("--out", help="输出目录（默认 out/paperlib）")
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

    if getattr(args, "gui", False):
        return cmd_gui(cfg, args)

    command = getattr(args, "command", None)
    handlers = {
        "login": cmd_login,
        "status": cmd_status,
        "exams": cmd_exams,
        "export-exam": cmd_export_exam,
        "export-papers": cmd_export_papers,
        "export-errors": cmd_export_errors,
        "library": cmd_library,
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
