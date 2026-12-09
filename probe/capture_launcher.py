"""抓包启动器：打印本机 IP 和操作步骤，然后起 mitmproxy。

双击 probe\\run_capture.cmd 或直接命令行运行：

    python probe\\capture_launcher.py
    python probe\\capture_launcher.py --port 8899 --capdir probe/cap

为什么用 Python 而不是在 .cmd 里写 echo：批处理里中文 + 全角括号 + `http://` 很容易被
cmd 拆行，实测会把「点开一份试卷」当成命令执行。这里所有提示文字交给 Python 输出。
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "probe" / "mitm_capture.py"


def local_ips() -> list[str]:
    """列出本机可用的 IPv4（手机要填的那个）。"""
    ips: list[str] = []
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:  # noqa: BLE001
        pass
    if not ips:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("8.8.8.8", 80))
            ips.append(sock.getsockname()[0])
            sock.close()
        except Exception:  # noqa: BLE001
            pass
    return sorted(ips, key=_ip_rank)


def _ip_rank(ip: str) -> int:
    """越可能是手机该填的局域网地址，分数越小。

    家用 Wi-Fi 一般是 192.168.x，100.64-127 是 Tailscale，172.16-31 多是 WSL/Docker，
    169.254 是没拿到 DHCP 时的自分配地址，都不适合手机填。
    """
    if ip.startswith("192.168."):
        return 0
    if ip.startswith("10."):
        return 1
    if ip.startswith("169.254."):
        return 9
    try:
        first, second = (int(part) for part in ip.split(".")[:2])
    except Exception:  # noqa: BLE001
        return 5
    if first == 100 and 64 <= second <= 127:
        return 9
    if first == 172 and 16 <= second <= 31:
        return 4
    return 3


def banner(port: int, capdir: str) -> None:
    ips = local_ips() or ["<本机IP>"]
    print("=" * 62)
    print("  智学网 App 抓包")
    print("=" * 62)
    print("\n第 1 步  手机 Wi-Fi 的「HTTP 代理」改成下面这个地址：")
    for index, ip in enumerate(ips):
        mark = "  ★ 手机填这个" if index == 0 else ""
        print(f"            {ip}:{port}{mark}")
    print("\n第 2 步  手机浏览器打开 http://mitm.it 装证书")
    print("          Android：装 user 证书一般就够；App 不认时需要 root 装进系统证书")
    print("          iOS：装完再去 设置-通用-关于本机-证书信任设置，打开完全信任")
    print("\n第 3 步  打开智学网 App → 试卷库：")
    print("          年级、学科、年份、地区 每个筛选各点一次")
    print("          往下翻两页，再点开一份试卷")
    print("\n第 4 步  回到这个窗口按 Ctrl+C 结束")
    print(f"\n抓包结果会写到：{os.path.abspath(capdir)}\\<时间戳>\\")
    print("抓完把最新那个目录发我（含 index.jsonl 和 flows）。")
    print("\n开始监听…（这个窗口不要关）\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="起 mitmproxy 抓智学网 App")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--capdir", default="probe/cap")
    parser.add_argument("--hostfilter", default="zhixue")
    parser.add_argument("--keep-auth", dest="keep_auth", default="true",
                        help="true/false：是否保留 Cookie 与 XToken")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    if not ADDON.exists():
        print(f"找不到插件：{ADDON}")
        return 2

    banner(args.port, args.capdir)

    try:
        from mitmproxy.tools.main import mitmdump  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        print(f"没装 mitmproxy：{exc}\n先执行：python -m pip install mitmproxy")
        return 2

    sys.argv = [
        "mitmdump",
        "-p", str(args.port),
        "-s", str(ADDON),
        "--set", f"capdir={args.capdir}",
        "--set", f"hostfilter={args.hostfilter}",
        "--set", f"keep_auth={args.keep_auth}",
    ]
    try:
        mitmdump()
    except KeyboardInterrupt:
        print("\n已停止抓包。")
    except SystemExit:
        pass
    finally:
        latest = sorted(Path(args.capdir).glob("20*")) if Path(args.capdir).exists() else []
        if latest:
            print(f"\n最新一次抓包：{latest[-1]}")
        else:
            print("\n还没抓到东西——检查手机代理是否生效（手机浏览器能打开 http://mitm.it 就说明通了）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
