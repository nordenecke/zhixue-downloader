"""把 mitmdump 的 WireGuard 模式单独跑起来（给 capture_launcher --wg 用）。

为什么要单独一个进程：
  App 的原生网络栈会绕过系统代理（智学网就是这样），只有 VPN 层才拦得住。
  WireGuard 模式下手机装个 WireGuard App 扫码连上，所有流量都走这台机器。

直接运行也行：
    python probe/wg_server.py --capdir probe/cap
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "probe" / "mitm_capture.py"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--capdir", default="probe/cap")
    ap.add_argument("--hostfilter", default="zhixue")
    ap.add_argument("--bypass", default=r"^(?!.*zhixue).*$")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    from mitmproxy.tools.main import mitmdump  # noqa: PLC0415

    sys.argv = [
        "mitmdump",
        "--mode", "wireguard",
        "-s", str(ADDON),
        "--set", f"capdir={args.capdir}",
        "--set", f"hostfilter={args.hostfilter}",
        "--set", f"ignore_hosts={args.bypass}",
    ]
    mitmdump()
    return 0


if __name__ == "__main__":
    sys.exit(main())
