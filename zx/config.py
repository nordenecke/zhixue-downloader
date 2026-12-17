"""配置读写。

配置文件仍是原版的 ``zhixue_config.json``（保持向后兼容），只是新增了可选字段：

    {
      "uid": "1500000100275953172",
      "tlsysSessionId": "...",      # 可选：仅用于“从网页登录态换 token”
      "token": "<JWT>",             # 必需：所有接口都用它认证
      "output_dir": "D:\\\\...",       # 可选：默认导出目录
      "formats": ["json", "md"],  # 可选 json / md / docx / pdf
    "tree_dirs": True,  # 按 学科/年级/年份/地区 建目录树    # 可选：导出格式
      "download_images": true       # 可选：是否下载图片
    }
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CONFIG_NAME = "zhixue_config.json"

DEFAULTS: Dict[str, Any] = {
    "uid": "",
    "tlsysSessionId": "",
    "token": "",
    "output_dir": "",
    "formats": ["json", "md"],
    # 用户数据单向同步（学情报告 / 错题本）：同步目录为空时用 <程序目录>/sync
    "sync_dir": "",
    "sync_formats": ["json", "md"],
    # 同步高效模式（默认开启）：同步期间临时降低请求间隔、提高并发；
    # 仍保留 HTTP 429 / 风控文案 / token 失效的自动熔断与失败重试。
    "sync_fast_mode": True,
    "sync_fast_min_delay": 0.0,
    "sync_fast_max_delay": 0.02,
    "sync_fast_concurrency": 6,
    "sync_fast_image_threads": 12,
    "sync_fast_image_concurrency": 8,
    "download_images": True,
    "math_display": True,          # 复杂行内公式是否转成行间 $$…$$（默认开）
    "image_threads": 6,
    "duplicate_policy": "overwrite",  # 目标已存在：overwrite 覆盖 / skip 跳过
    # 反爬节流：随机间隔（秒）、并发上限、失败重试次数
    "throttle_min_delay": 0.35,
    "throttle_max_delay": 1.1,
    "throttle_concurrency": 2,
    "throttle_retries": 4,
    "axToken": "",                 # 试卷库（App）用的 zzclass JWT，抓包后 --harvest 写入
    "axId": "",                    # 试卷库设备号 AX-UI
    "chrome_profile": "",          # 留空表示用 <程序目录>/chrome-profile
    "debug_port": 0,               # 0 表示自动分配
    # 学情报告「作业报告」用到的身份（留空走内置默认，与抓包一致）
    "student_id": "1500000100275880990",
    "school_id": "2300000001000059358",
    "clazz_id": "1500000100275870109",
    "app_token": "",               # 作业详情接口的 App token（gece 域），留空则只出列表级信息
}


CONFIG_DIR_NAME = "config"


def config_dir() -> Path:
    """配置目录：<程序目录>/config（随包走，便携）。"""
    target = app_dir() / CONFIG_DIR_NAME
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return target


def config_path(explicit: str | os.PathLike | None = None) -> Path:
    """定位配置文件：<程序目录>/config/zhixue_config.json。

    老版本把配置放在程序目录或当前工作目录，这里做一次性迁移（复制过去，
    原文件保留），避免升级后配置「丢」了。
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    target = config_dir() / DEFAULT_CONFIG_NAME
    if target.exists():
        return target.resolve()
    for legacy in (Path(DEFAULT_CONFIG_NAME), app_dir() / DEFAULT_CONFIG_NAME):
        try:
            if legacy.exists() and legacy.resolve() != target.resolve():
                shutil.copy2(legacy, target)
                return target.resolve()
        except OSError:
            return legacy.resolve()
    return target


def app_dir() -> Path:
    """程序所在目录：打包成 exe 后是 exe 所在目录，源码运行时是仓库根目录。"""
    if getattr(sys, "frozen", False):  # PyInstaller
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


class Config(dict):
    """带默认值的配置字典。"""

    def __init__(self, data: Dict[str, Any] | None = None, path: Path | None = None):
        super().__init__()
        self.path = path
        merged = dict(DEFAULTS)
        if data:
            merged.update({k: v for k, v in data.items() if v is not None})
        self.update(merged)

    # ---- 读写 -------------------------------------------------------------
    @classmethod
    def load(cls, explicit: str | os.PathLike | None = None) -> "Config":
        path = config_path(explicit)
        data: Dict[str, Any] = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = {}
        # 老版本把配置目录写死在 ~/.zhixue-downloader/xxx-profile；视为「未设置」，
        # 让它重新跟随程序目录（用户自己选过别的目录则保留）。
        raw_profile = str(data.get("chrome_profile") or "").strip()
        if raw_profile:
            try:
                from .chrome import is_legacy_profile

                if is_legacy_profile(raw_profile):
                    data["chrome_profile"] = ""
            except Exception:  # noqa: BLE001 - 迁移失败不影响启动
                pass
        return cls(data, path)

    def save(self, path: str | os.PathLike | None = None) -> Path:
        target = Path(path) if path else (self.path or config_path())
        payload = {k: self.get(k) for k in DEFAULTS}
        payload["uid"] = str(payload.get("uid") or "").strip()
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.path = target
        return target

    # ---- 常用属性 ---------------------------------------------------------
    @property
    def token(self) -> str:
        return str(self.get("token") or "").strip()

    @token.setter
    def token(self, value: str) -> None:
        self["token"] = (value or "").strip()

    @property
    def uid(self) -> str:
        return str(self.get("uid") or "").strip()

    @property
    def formats(self) -> List[str]:
        fmts = [str(f).lower() for f in (self.get("formats") or [])]
        fmts = [f for f in fmts if f in ("json", "md", "docx", "pdf")]
        return fmts or ["json", "md"]

    @property
    def sync_formats(self) -> List[str]:
        fmts = [str(f).lower() for f in (self.get("sync_formats") or [])]
        fmts = [f for f in fmts if f in ("json", "md", "docx", "pdf")]
        return fmts or ["json", "md"]

    @property
    def tree_dirs(self) -> bool:
        raw = self.get("tree_dirs")
        return True if raw is None else bool(raw)

    @property
    def output_dir(self) -> Path:
        """导出目录：设置里填了就用它；否则 <程序目录>/output（不存在就建）。"""
        raw = str(self.get("output_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        default = app_dir() / "output"
        try:
            default.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return default

    @property
    def sync_dir(self) -> Path:
        """用户数据同步目录：设置里填了就用它；否则 <程序目录>/sync。"""
        raw = str(self.get("sync_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        default = app_dir() / "sync"
        try:
            default.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return default

    def masked_token(self) -> str:
        t = self.token
        if len(t) < 24:
            return "未设置"
        return f"{t[:12]}…{t[-8:]}（{len(t)} 位）"
