"""节流/熔断自测：节奏、并发、退避、429 与 token 失效熔断。

运行：python probe/throttle_test.py
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.throttle import RiskStop, Throttle, TransientError, looks_like_rate_limit  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  · ' + detail if detail else ''}")
    if not ok:
        FAILED.append(name)


def test_pacing() -> None:
    th = Throttle(min_delay=0.08, max_delay=0.12, concurrency=2, retries=0)
    start = time.monotonic()
    for _ in range(5):
        th.call(lambda: 1)
    elapsed = time.monotonic() - start
    # N 次请求产生 N-1 个间隔（最后一次请求后不再等），留 20% 余量
    expect = 4 * th.min_delay * 0.8
    check("节奏：5 次请求 ≥ 4×min_delay", elapsed >= expect, f"{elapsed:.2f}s ≥ {expect:.2f}s")


def test_concurrency() -> None:
    th = Throttle(min_delay=0, max_delay=0, concurrency=2, retries=0)
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def job() -> None:
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.25)
        with lock:
            live["now"] -= 1

    threads = [threading.Thread(target=lambda: th.call(job)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("并发：峰值不超过上限", live["peak"] <= 2, f"peak={live['peak']}")


def test_retry() -> None:
    th = Throttle(min_delay=0, max_delay=0, concurrency=1, retries=3, backoff=1.05)
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientError("boom")
        return "ok"

    start = time.monotonic()
    result = th.call(flaky)
    elapsed = time.monotonic() - start
    check("重试：两次失败后成功", result == "ok" and calls["n"] == 3, f"attempts={calls['n']}")
    check("重试：确有退避等待", elapsed >= 0.5, f"{elapsed:.2f}s")


def test_give_up() -> None:
    th = Throttle(min_delay=0, max_delay=0, concurrency=1, retries=1, backoff=1.0)

    def always() -> None:
        raise TransientError("always")

    try:
        th.call(always)
    except TransientError:
        check("重试：用尽后抛出最后一次错误", True)
    else:
        check("重试：用尽后抛出最后一次错误", False)


def test_trip() -> None:
    th = Throttle(min_delay=0, max_delay=0, concurrency=1, retries=3)
    th.trip("token 失效", kind="auth")
    try:
        th.call(lambda: 1)
    except RiskStop as exc:
        check("熔断：已熔断时立即停止", exc.kind == "auth", str(exc))
    else:
        check("熔断：已熔断时立即停止", False)
    check("熔断：原因可读", "token" in th.stop_reason)


def test_rate_text() -> None:
    check("文案识别：访问过于频繁", looks_like_rate_limit("访问过于频繁，请稍后再试"))
    check("文案识别：普通错误不算", not looks_like_rate_limit("试卷不存在"))


class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None, text: str = ""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text
        self.encoding = "utf-8"

    def json(self) -> dict:
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def request(self, *args, **kwargs):
        self.calls += 1
        item = self.responses.pop(0) if self.responses else self.responses_last
        self.responses_last = item
        return item


def test_secretpaper_429() -> None:
    from zx.secretpaper import SecretPaperClient

    client = SecretPaperClient("AT-fake", "UI-fake", throttle=Throttle(min_delay=0, max_delay=0, retries=2))
    client.session = FakeSession([FakeResponse(429)])
    try:
        client.subjects()
    except RiskStop as exc:
        check("试卷库：HTTP 429 → 自动停止", exc.kind == "rate")
    else:
        check("试卷库：HTTP 429 → 自动停止", False)
    check("试卷库：429 后不再发请求", client.session.calls == 1, f"calls={client.session.calls}")


def test_secretpaper_token() -> None:
    from zx.secretpaper import SecretPaperClient, SecretPaperError

    client = SecretPaperClient("AT-fake", "UI-fake", throttle=Throttle(min_delay=0, max_delay=0, retries=0))
    client.session = FakeSession([FakeResponse(200, {"errorCode": 3001, "errorInfo": "token已经失效"})])
    try:
        client.subjects()
    except SecretPaperError:
        pass
    check("试卷库：3001 → 熔断", client.throttle.is_stopped and "3001" in client.throttle.stop_reason)
    try:
        client.subjects()
    except RiskStop:
        check("试卷库：熔断后后续调用直接拒绝", True)
    else:
        check("试卷库：熔断后后续调用直接拒绝", False)


def main() -> int:
    print("=" * 60)
    print("  节流 / 熔断自测")
    print("=" * 60)
    test_pacing()
    test_concurrency()
    test_retry()
    test_give_up()
    test_trip()
    test_rate_text()
    test_secretpaper_429()
    test_secretpaper_token()
    print("=" * 60)
    if FAILED:
        print(f"未通过 {len(FAILED)} 项：{', '.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
