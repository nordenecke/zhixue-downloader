"""请求节奏与风控熔断 —— 让批量操作看起来不像机器人。

三件事：
1. **随机间隔**：每个请求前 sleep ``uniform(min_delay, max_delay)``，并保证全局限速节奏；
2. **并发上限**：同时最多 ``concurrency`` 个请求在飞（信号量）；
3. **失败退避 + 熔断**：临时故障指数退避重试；一旦出现 HTTP 429、风控文案或
   token 失效（3001/3002），立刻把节流器标记为「已熔断」，所有后续请求直接抛
   :class:`RiskStop`，由上层统一停下并提示，避免把账号刷进风控名单。
"""

from __future__ import annotations

import random
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional, Tuple


class RiskStop(RuntimeError):
    """命中风控 / 限流 / token 失效：必须整体停下，等人工处理。"""

    def __init__(self, message: str, kind: str = "risk", code: Any = None):
        super().__init__(message)
        self.kind = kind  # risk | rate | auth
        self.code = code


class TransientError(RuntimeError):
    """可重试的临时故障（网络抖动、5xx、超时）。"""


@dataclass
class Throttle:
    """线程安全的限速器，所有请求方共用一个实例。"""

    min_delay: float = 0.35
    max_delay: float = 1.1
    concurrency: int = 2
    retries: int = 4
    backoff: float = 1.8
    max_backoff: float = 20.0

    _sem: threading.Semaphore = field(init=False, repr=False)
    _pace_lock: threading.Lock = field(init=False, repr=False)
    _state_lock: threading.Lock = field(init=False, repr=False)
    _next_allowed: float = field(init=False, default=0.0)
    _stop: Optional[str] = field(init=False, default=None)
    _stop_kind: str = field(init=False, default="risk")
    requests: int = field(init=False, default=0)
    retries_done: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        self.concurrency = max(1, int(self.concurrency))
        self.retries = max(0, int(self.retries))
        self.min_delay = max(0.0, float(self.min_delay))
        self.max_delay = max(self.min_delay, float(self.max_delay))
        self._sem = threading.Semaphore(self.concurrency)
        self._pace_lock = threading.Lock()
        self._state_lock = threading.Lock()

    @classmethod
    def from_config(cls, cfg: Any) -> "Throttle":
        def num(key: str, default: float) -> float:
            try:
                return float(cfg.get(key))
            except (TypeError, ValueError):
                return default

        return cls(
            min_delay=num("throttle_min_delay", 0.35),
            max_delay=num("throttle_max_delay", 1.1),
            concurrency=int(num("throttle_concurrency", 2)),
            retries=int(num("throttle_retries", 4)),
        )

    @classmethod
    def for_sync(
        cls,
        cfg: Any,
        *,
        fast: Optional[bool] = None,
        concurrency_override: Optional[int] = None,
    ) -> "Throttle":
        """同步专用限速器：高效模式（默认）几乎不等待、并发更高。

        仅改变客户端请求节奏，不改动熔断与重试：遇到 429 / 风控文案 / token
        失效仍会立刻触发 ``RiskStop``，临时网络错误仍会退避重试。
        """
        from .config import DEFAULTS

        def value(key: str, default: Any) -> Any:
            raw = cfg.get(key) if hasattr(cfg, "get") else None
            return DEFAULTS.get(key, default) if raw is None else raw

        def num(key: str, default: float) -> float:
            try:
                return float(value(key, default))
            except (TypeError, ValueError):
                return float(default)

        if fast is None:
            raw_fast = value("sync_fast_mode", True)
            if isinstance(raw_fast, str):
                fast = raw_fast.strip().lower() not in ("0", "false", "no", "off", "")
            else:
                fast = bool(raw_fast)
        else:
            fast = bool(fast)

        retries = max(0, int(num("throttle_retries", 4)))
        if fast:
            min_delay = max(0.0, num("sync_fast_min_delay", 0.0))
            max_delay = max(min_delay, num("sync_fast_max_delay", 0.02))
            concurrency = int(num("sync_fast_concurrency", 6))
        else:
            min_delay = max(0.0, num("throttle_min_delay", 0.35))
            max_delay = max(min_delay, num("throttle_max_delay", 1.1))
            concurrency = int(num("throttle_concurrency", 2))
        if concurrency_override is not None:
            concurrency = int(concurrency_override)
        return cls(
            min_delay=min_delay,
            max_delay=max_delay,
            concurrency=max(1, concurrency),
            retries=retries,
        )

    # ---------------------------------------------------------------- 熔断
    @property
    def is_stopped(self) -> bool:
        return self._stop is not None

    @property
    def stop_reason(self) -> str:
        return self._stop or ""

    def trip(self, reason: str, kind: str = "risk") -> None:
        """标记熔断（只记录第一次的原因）。"""
        with self._state_lock:
            if self._stop is None:
                self._stop = reason
                self._stop_kind = kind

    def reset(self) -> None:
        with self._state_lock:
            self._stop = None
            self._stop_kind = "risk"

    def check(self) -> None:
        if self._stop is not None:
            raise RiskStop(self._stop, self._stop_kind)

    # ---------------------------------------------------------------- 节奏
    def _pace(self) -> None:
        """串行化「等间隔 + 随机抖动」。"""
        with self._pace_lock:
            wait = self._next_allowed - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_allowed = time.monotonic() + random.uniform(self.min_delay, self.max_delay)
            self.requests += 1

    @contextmanager
    def slot(self) -> Iterator[None]:
        """占一个并发位 + 按节奏等待；进入前先检查熔断。"""
        self.check()
        with self._sem:
            self.check()
            self._pace()
            yield

    def backoff_sleep(self, attempt: int) -> None:
        """指数退避（带抖动）；睡眠期间也会响应熔断。"""
        delay = min(self.max_backoff, self.backoff ** max(1, attempt)) * random.uniform(0.85, 1.15)
        end = time.monotonic() + delay
        while True:
            self.check()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.4, left))

    # ---------------------------------------------------------------- 调用
    def call(
        self,
        fn: Callable[[], Any],
        *,
        retry_on: Tuple[type, ...] = (TransientError, OSError, TimeoutError),
    ) -> Any:
        """在节流器里执行 ``fn``；临时故障自动退避重试，风控类异常直接上报。"""
        last: Optional[BaseException] = None
        for attempt in range(self.retries + 1):
            try:
                with self.slot():
                    return fn()
            except RiskStop as exc:
                # 任何线程命中 429 / 风控 / token 失效，都立刻熔断整个限速器，
                # 让其他并发线程在进入请求前直接停下（而不是继续发请求）。
                self.trip(str(exc), kind=getattr(exc, "kind", "risk"))
                raise
            except retry_on as exc:  # noqa: PERF203 - 每个异常都要重试
                last = exc
                if attempt >= self.retries:
                    break
                self.retries_done += 1
                self.backoff_sleep(attempt + 1)
        if last is not None:
            raise last
        raise TransientError("请求失败（无具体异常）")


def looks_like_rate_limit(text: str) -> bool:
    """粗判响应文案里是否出现限流/风控提示。"""
    if not text:
        return False
    needles = ("访问过于频繁", "访问频繁", "请求过快", "操作频繁", "稍后再试", "触发风控", "too many requests")
    low = text.lower()
    return any(n in text or n in low for n in needles)


def sync_fast_enabled(cfg: Any, override: Optional[bool] = None) -> bool:
    """解析同步高效模式开关：显式参数优先，其次配置项 sync_fast_mode（默认开）。"""
    if override is not None:
        return bool(override)
    raw = cfg.get("sync_fast_mode") if hasattr(cfg, "get") else None
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def make_sync_throttle(
    cfg: Any,
    *,
    fast: Optional[bool] = None,
    concurrency_override: Optional[int] = None,
) -> "Throttle":
    """按同步高效模式/普通模式构造接口限速器。"""
    return Throttle.for_sync(
        cfg, fast=fast, concurrency_override=concurrency_override
    )
