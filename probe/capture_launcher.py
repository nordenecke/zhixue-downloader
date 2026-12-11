"""抓包启动器：打印本机 IP、连通性自检和操作步骤，然后起 mitmproxy。

双击 probe\\run_capture.cmd 或命令行运行：

    python probe\\capture_launcher.py            # 起代理（默认 8080）
    python probe\\capture_launcher.py --dry-run  # 只看诊断和步骤，不起代理
    python probe\\capture_launcher.py --adb      # Android 走 USB：adb reverse，绕开防火墙
    python probe\\capture_launcher.py --port 8899 --capdir probe/cap

为什么要自检：手机连不上 99% 是 Windows 防火墙（Wi-Fi 被识别成「公用网络」时默认禁止入站），
所以这里会先把网络类别、8080 入站规则查出来，连不上时直接把需要执行的命令打出来。
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "probe" / "mitm_capture.py"


def _run(cmd: list[str], timeout: int = 15) -> str:
    try:
        done = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (done.stdout or "") + (done.stderr or "")
    except Exception:  # noqa: BLE001
        return ""


def local_ips() -> list[str]:
    """列出本机可用的 IPv4（手机要填的那个），按「像不像局域网」排序。"""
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
    """越可能是手机该填的地址，分数越小。

    192.168.x 家用 Wi-Fi 最可能；100.64-127 是 Tailscale；172.16-31 多是 WSL/Docker；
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



def adb_path() -> str:
    """优先用仓库里自带的 adb（tools/platform-tools），没有再退回 PATH。"""
    local = ROOT / "tools" / "platform-tools" / "adb.exe"
    if local.exists():
        return str(local)
    return "adb"


def adb_devices() -> list[str]:
    out = _run([adb_path(), "devices"])
    return [line.split("\t")[0] for line in out.splitlines()[1:] if line.strip() and "device" in line]

def wlan_profile() -> str:
    """当前 Wi-Fi 的网络类别：Public / Private / 空。"""
    out = _run([
        "powershell", "-NoProfile", "-Command",
        "(Get-NetConnectionProfile | Where-Object { $_.InterfaceAlias -like 'WLAN*' }"
        " | Select-Object -First 1 -ExpandProperty NetworkCategory)",
    ])
    return out.strip()


def firewall_hint(port: int, profile: str, ip: str) -> list[str]:
    """返回「连不上时该干什么」的行。"""
    lines = [
        f"  连不上怎么办（手机浏览器打不开 http://{ip}:{port} 时）：",
        "",
        "  A. 放行入站端口（推荐，管理员 PowerShell 里执行一次即可）：",
        f'     New-NetFirewallRule -DisplayName "zx-capture-{port}" -Direction Inbound',
        f"       -Protocol TCP -LocalPort {port} -Action Allow -Profile Any",
        "",
        "  B. 把 Wi-Fi 改成「专用网络」（之后首次监听会弹「允许访问」，勾专用）：",
        "     Set-NetConnectionProfile -InterfaceAlias WLAN -NetworkCategory Private",
        "",
        "  C. 完全绕开 Wi-Fi 和防火墙（Android + USB 数据线，需装 adb）：",
        f"     adb reverse tcp:{port} tcp:{port}",
        f"     然后把手机代理填成 127.0.0.1:{port}",
        "",
        "  D. 手机上直接抓（不经过电脑）：装 HttpCanary / Stream，导出 .har 后",
        "     python probe/har_extract.py 那个.har -o probe/cap/har",
        "",
        "  E. 日志里出现 certificate unknown（证书不信任）：",
        "     说明手机没装 mitmproxy 的 CA，或者 App 不认「用户证书」。",
        "     · 先按第 3 步装证书，再重抓一次；浏览器能通而 App 不通 = App 不认用户证书",
        "     · Android 7+ 的 App 默认只信「系统证书」，需要 root/Magisk 或安卓模拟器（开 root）",
        "     · 默认已把 www/app/ali-bg.zhixue.com 直通，只解密明文 log.zhixue.com:9120；",
        "       正常现象就是：App 能登录，抓到的只有日志上报那一条",
    ]
    if profile.lower() == "public":
        lines.insert(1, "  ⚠ 当前 Wi-Fi 是「公用网络（Public）」，Windows 默认禁止入站 —— 这基本就是连不上的原因。")
        lines.insert(2, "")
    return lines


def banner(ip: str, port: int, capdir: str, profile: str, use_adb: bool, decrypt: bool = False) -> None:
    print("=" * 62)
    print("  智学网 App 抓包")
    print("=" * 62)
    if use_adb:
        print(f"\n第 1 步  Android USB 模式：手机代理填 127.0.0.1:{port}")
        print("         （脚本已经执行 adb reverse，USB 连好、装好证书即可）")
    else:
        print("\n第 1 步  手机 Wi-Fi 的「HTTP 代理」改成：")
        print(f"            {ip}:{port}  ★ 手机填这个")
    check_url = f"http://127.0.0.1:{port}" if use_adb else f"http://{ip}:{port}"
    print(f"\n第 2 步  先用手机浏览器打开 {check_url} 验证能连通")
    print("            能看到 mitmproxy 的报错页/证书提示 = 通了；一直转圈 = 看下面「连不上怎么办」")
    print("\n第 3 步  手机浏览器打开 http://mitm.it 装证书")
    print("            鸿蒙：设置 → 隐私和安全 → 更多安全设置 → 加密和凭据")
    print("                  → 从存储设备安装 → CA 证书（可能要求先设锁屏密码）")
    print("            装完到「受信任的凭据 → 用户」里确认能看到 mitmproxy")
    print("            mitm.it 打不开时：把电脑上的 ~/.mitmproxy/mitmproxy-ca-cert.cer 传到手机再装")
    print("            Android：装 user 证书一般就够；App 不认时需要 root 装进系统证书")
    print("            iOS：装完再去 设置-通用-关于本机-证书信任设置，打开完全信任")
    if decrypt:
        print("            ★ 解密模式：智学域名全部解密 —— 手机没装好证书会全站报网络错误")
    else:
        print("            （默认只截明文的 log.zhixue.com，其余 zhixue/zzclass 直通，App 不会报错；"
              "保存过滤器 zhixue,zzclass,cycore）")
    if decrypt:
        print("\n第 4 步  打开智学网 App → 试卷库（已解密，接口地址会被记录）：")
    else:
        print("\n第 4 步  打开智学网 App → 试卷库（默认模式只截明文日志）：")
    print("            年级、学科、年份、地区 每个筛选各点一次")
    print("            往下翻两页，再点开一份试卷")
    if not decrypt:
        print("            注意：默认模式下智学接口是直通的，抓不到接口地址，只用于验证连通性")
    print("\n第 5 步  回到这个窗口按 Ctrl+C 结束")
    print(f"\n抓包结果写到：{os.path.abspath(capdir)}\\<时间戳>\\")
    print("抓完把最新那个目录发我（含 index.jsonl 和 flows）。")
    print("\n" + "\n".join(firewall_hint(port, profile, ip)))
    print("\n开始监听…（这个窗口不要关）\n")


def run_wireguard(args, ip: str) -> int:
    """起 WireGuard 模式：手机扫码后所有流量走这里，App 绕过系统代理也能抓。"""
    import subprocess as sp
    import threading

    ser = ROOT / "probe" / "wg_server.py"
    print("=" * 62)
    print("  智学网 App 抓包（WireGuard 模式）")
    print("=" * 62)
    print("\n手机端只需要做一次：")
    print("  1) 应用市场装一个 WireGuard（官方 App，图标是黑白盾牌）")
    print("  2) 点右下角 + → 扫描二维码 → 扫下面这个码")
    print("  3) 打开隧道开关，状态显示已连接即可")
    print("\n然后正常打开智学网 App，进试卷库 → 点筛选 → 翻页 → 开一份试卷，")
    print("完事回这个窗口按 Ctrl+C。\n")
    print(f"  ⚠ 首次使用要先放行 UDP 入站（管理员 PowerShell 执行一次）：")
    print('     New-NetFirewallRule -DisplayName "zx-capture-wg" -Direction Inbound')
    print("       -Protocol UDP -LocalPort 51820 -Action Allow -Profile Any\n")

    conf_lines: list[str] = []
    printed = {"qr": False}
    keys = ("[Interface]", "[Peer]", "PrivateKey", "Address", "DNS",
            "PublicKey", "AllowedIPs", "Endpoint")

    def show_qr(conf: str) -> None:
        printed["qr"] = True
        capdir = Path(args.capdir)
        capdir.mkdir(parents=True, exist_ok=True)
        cpath = capdir / "wireguard-phone.conf"
        cpath.write_text(conf, encoding="utf-8")
        try:
            import qrcode  # noqa: PLC0415

            qr = qrcode.QRCode(border=1, box_size=1)
            qr.add_data(conf)
            qr.make(fit=True)
            print("\n把手机对准下面这个二维码（WireGuard → + → 扫描）：\n")
            qr.print_ascii(invert=True)
        except Exception as exc:  # noqa: BLE001
            print(f"（二维码生成失败：{exc}；配置已存到 {cpath}）")
        print(f"\n配置也存了一份：{cpath}")
        print(f"端点 {ip}:51820；连不上先确认 UDP 51820 已放行。\n")

    cmd = [sys.executable, "-u", str(ser), "--capdir", args.capdir,
           "--hostfilter", args.hostfilter, "--bypass", args.bypass]
    proc = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True,
                    encoding="utf-8", errors="replace", bufsize=1)

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            s = line.strip()
            if any(s.startswith(k) for k in keys):
                conf_lines.append(s)
            if not printed["qr"] and s.startswith("Endpoint") and len(conf_lines) >= 6:
                show_qr("\n".join(conf_lines) + "\n")

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\n已停止抓包。")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
    finally:
        latest = sorted(Path(args.capdir).glob("20*")) if Path(args.capdir).exists() else []
        if latest:
            print(f"\n最新一次抓包：{latest[-1]}")
        else:
            print("\n还没抓到东西。")
    return 0


NOISE_HOSTS = (
    r".*(dbankcloud|hicloud|huawei|qq\.com|umeng|geetest|changyan|iflytek"
    r"|google|microsoft|xiaomi|amap|baidu|taobao|jd\.com|weixin|alipay"
    r"|myqcloud|aliyuncs|oss-cn|cos\.ap-|cycore).*"
)

# 智学主接口（www/app/ali-bg）会校验证书，用户证书过不去 → 直通，避免 App 登录失败。
# 只有明文的 log.zhixue.com:9120 仍然解密（它带 App 行为日志，里面有全部请求 URL）。
# 注意：mitmproxy 的 ignore_hosts 是拿「host:port」去匹配的，写 $ 锚点会永远匹配不上。
DEFAULT_BYPASS = NOISE_HOSTS + r"|^(?!log\.zhixue\.com).*zhixue\.com"

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="起 mitmproxy 抓智学网 App")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--capdir", default="probe/cap")
    parser.add_argument(
        "--hostfilter", default="zhixue,zzclass,cycore",
        help="只保存域名含这些子串的请求（逗号分隔，默认 zhixue,zzclass,cycore）")
    parser.add_argument(
        "--bypass", default=DEFAULT_BYPASS,
        help="完全不劫持的域名正则（逗号分隔）；默认直通噪音域名和会校验证书的智学主接口")
    parser.add_argument("--keep-auth", dest="keep_auth", default="true",
                        help="true/false：是否保留 Cookie 与 XToken")
    parser.add_argument("--adb", action="store_true", help="Android USB：先执行 adb reverse")
    parser.add_argument("--wg", action="store_true",
                        help="WireGuard 模式：App 绕过系统代理时用它（手机装 WireGuard App 扫码）")
    parser.add_argument(
        "--textonly", action="store_true",
        help="明文模式：一个 HTTPS 都不解密（App 不受证书影响），只截 log.zhixue.com 的明文日志")
    parser.add_argument(
        "--decrypt", "--all", dest="decrypt", action="store_true",
        help="解密智学全部域名（手机已安装并信任 mitm 证书时才用；没装证书会全站报网络错误）")
    parser.add_argument("--dry-run", action="store_true", help="只打印诊断与步骤，不起代理")
    args = parser.parse_args(argv)

    if args.decrypt:
        args.bypass = NOISE_HOSTS

    if args.textonly:
        # 纯血鸿蒙等「用户证书不被信任」的场景：TLS 全部隧道直通，只处理明文 HTTP。
        args.bypass = r"^(?!log\.zhixue\.com).*"
        args.hostfilter = "zhixue"


    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    if not ADDON.exists():
        print(f"找不到插件：{ADDON}")
        return 2

    ips = local_ips()
    profile = wlan_profile()

    if args.adb:
        devices = adb_devices()
        print(f"adb: {adb_path()}")
        print(f"已连接设备: {devices or '（无）'}")
        if not devices:
            print("\n没看到已授权的设备，先做这几步：")
            print("  1) 手机「设置 → 关于手机」连点版本号，打开开发者选项")
            print("  2) 开发者选项里打开「USB 调试」，用数据线连电脑")
            print("  3) 手机上弹「允许 USB 调试吗」时点允许（勾「始终允许」）")
            print("  4) 再跑：python probe\\capture_launcher.py --adb")
            print(f"  5) 单独确认设备：{adb_path()} devices")
            print("\n也可以先用 Wi-Fi 模式（不带 --adb）。")
            return 2
        out = _run([adb_path(), "reverse", f"tcp:{args.port}", f"tcp:{args.port}"])
        if "error" in out.lower():
            print(f"adb reverse 失败：{out.strip()[:300]}")
            return 2
        print(f"adb reverse 已建立：手机 127.0.0.1:{args.port} → 电脑 {args.port}")
        print("（手机端代理填 127.0.0.1:%d，不再依赖 Wi-Fi 和防火墙）" % args.port)

    if args.wg:
        return run_wireguard(args, ips[0] if ips else "127.0.0.1")

    banner(ips[0] if ips else "<本机IP>", args.port, args.capdir, profile, args.adb,
           decrypt=args.decrypt)
    if args.textonly:
        print("★ 明文模式：所有 HTTPS 都隧道直通（App 不会报证书错误），")
        print("  只截 http://log.zhixue.com:9120 的日志上报。手机不用装证书。\n")

    if args.dry_run:
        print("（--dry-run：没有启动代理）")
        return 0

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
        "--set", f"ignore_hosts={args.bypass}",
        "--set", f"keep_auth={args.keep_auth}",
        # lazy：先收完客户端请求再连上游，App 断开连接时不会炸成「连接中断」
        "--set", "connection_strategy=lazy",
    ]
    try:
        mitmdump()
    except KeyboardInterrupt:
        print("\n已停止抓包。")
    except SystemExit:
        pass
    except Exception as exc:  # noqa: BLE001
        import traceback

        stamp = __import__("time").strftime("%Y%m%d-%H%M%S")
        crash = Path(args.capdir) / f"crash-{stamp}.log"
        crash.parent.mkdir(parents=True, exist_ok=True)
        crash.write_text(traceback.format_exc(), encoding="utf-8")
        print(f"\n⚠ 代理异常退出：{type(exc).__name__}: {exc}")
        print(f"  完整堆栈已写到 {crash}")
        print("  已抓到的请求都在（每个 flow 一个文件），不用重抓；"
              "把 crash 文件和同一个时间戳目录里的 errors.log 一起发我即可。")
    finally:
        latest = sorted(Path(args.capdir).glob("20*")) if Path(args.capdir).exists() else []
        if latest:
            print(f"\n最新一次抓包：{latest[-1]}")
        else:
            print("\n还没抓到东西——先确认手机浏览器打得开第 2 步那个地址。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
