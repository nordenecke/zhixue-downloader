"""统一 HTTP 会话：全部指向智学网站点，统一关闭证书校验并压掉告警。

这样做的原因：便携包里的 certifi 万一缺文件（例如复制不全），`requests` 会直接抛
`Could not find a suitable TLS CA certificate bundle`，把导出整个打断；而我们对智学网
本来就用 `verify=False`（站点证书链不完整）。集中到一处，避免各处行为不一致。
"""

from __future__ import annotations

import warnings
from typing import Optional

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.filterwarnings("ignore", message="Unverified HTTPS request")

DEFAULT_TIMEOUT = 30.0


def new_session(*, timeout: float = DEFAULT_TIMEOUT) -> requests.Session:
    session = requests.Session()
    session.trust_env = False  # 不吃系统代理，避免公司代理把请求带偏
    session.verify = False
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
        }
    )
    # requests 没有全局默认超时，这里挂到 session 上供各模块复用
    setattr(session, "default_timeout", timeout)
    return session


def get(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    timeout: float = DEFAULT_TIMEOUT,
    **kwargs,
) -> requests.Response:
    """带 verify=False 的 GET（下载图片/PDF 用）。"""
    kwargs.setdefault("verify", False)
    kwargs.setdefault("timeout", timeout)
    if session is not None:
        return session.get(url, **kwargs)
    return requests.get(url, **kwargs)
