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
    "download_images": True,
    "math_display": True,          # 复杂行内公式是否转成行间 $$…$$（默认开）
    "image_threads": 6,
    # 反爬节流：随机间隔（秒）、并发上限、失败重试次数
    "throttle_min_delay": 0.35,
    "throttle_max_delay": 1.1,
    "throttle_concurrency": 2,
    "throttle_retries": 4,
    "axToken": "",                 # 试卷库（App）用的 zzclass JWT，抓包后 --harvest 写入
    "axId": "",                    # 试卷库设备号 AX-UI
    "chrome_profile": "",          # 留空表示用 <程序目录>/chrome-profile
    "debug_port": 0,               # 0 表示自动分配
}


def config_path(explicit: str | os.PathLike | None = None) -> Path:
    """定位配置文件。优先显式路径，其次当前目录，最后程序目录。"""
    if explicit:
        return Path(explicit).expanduser().resolve()
    local = Path(DEFAULT_CONFIG_NAME)
    if local.exists():
        return local.resolve()
    return app_dir() / DEFAULT_CONFIG_NAME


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
    def tree_dirs(self) -> bool:
        raw = self.get("tree_dirs")
        return True if raw is None else bool(raw)

    @property
    def output_dir(self) -> Path:
        raw = str(self.get("output_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        import sys

        if getattr(sys, "frozen", False):
            # 打包版默认写程序目录：安全软件常拦未签名 exe 写「文档」
            return Path(sys.executable).resolve().parent / "导出"
        return Path.home() / "Documents" / "智学网导出"

    def masked_token(self) -> str:
        t = self.token
        if len(t) < 24:
            return "未设置"
        return f"{t[:12]}…{t[-8:]}（{len(t)} 位）"
