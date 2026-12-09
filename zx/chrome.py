"""从本机 Chrome 自动获取智学网登录态。

思路
----
智学网网页登录后，浏览器里存着 `tlsysSessionId` 这个 Cookie；拿它调
``/container/app/token/getToken`` 就能换到接口用的 JWT。问题在于 Chrome 的
Cookie 库在运行中被独占锁定（实测复制直接 WinError 32），而且新版 Chrome
的 Cookie 值是 AES-GCM 加密的，标准库解不开。

所以这里走 **Chrome DevTools Protocol**：让浏览器自己把 Cookie 交出来，
完全不需要解密。

三种用法
--------
1. ``ensure_login(profile_dir=...)``：用**本工具专用的 Chrome 配置目录**开一个
   带调试端口的窗口。第一次需要在这个窗口里登录智学网，登录态会持久保存在该
   目录，以后一键即可拿到 token；不影响你平时用的 Chrome。
2. ``ensure_login(profile_dir=用户自己的配置目录)``：直接复用你自己的登录态，
   但需要先完全退出 Chrome（否则目录被占用）。
3. ``cookies_from_running(port=9222)``：如果你平时就以
   ``--remote-debugging-port=9222`` 启动 Chrome，可直接读取。

本模块只依赖 ``websocket-client``（已安装）；缺失时会给出明确提示。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

try:  # websocket-client
    import websocket  # type: ignore
except Exception:  # noqa: BLE001
    websocket = None  # type: ignore

from .api import fetch_current_user, fetch_xtoken

ZHIXUE_URL = "https://www.zhixue.com/htm-vessel/"
COOKIE_NAMES = ("tlsysSessionId", "ui")

CHROME_CANDIDATES = [
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
]
EDGE_CANDIDATES = [
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
]


class ChromeError(RuntimeError):
    pass


def find_browser() -> Tuple[Path, str]:
    """返回 (可执行文件, 名称)。优先 Chrome，其次 Edge。"""
    for pattern, label in (
        [(p, "Chrome") for p in CHROME_CANDIDATES] + [(p, "Edge") for p in EDGE_CANDIDATES]
    ):
        path = Path(os.path.expandvars(pattern))
        if path.exists():
            return path, label
    raise ChromeError("没有找到 Chrome 或 Edge，请手动填写 token")


def default_profile_dir() -> Path:
    return Path.home() / ".zhixue-downloader" / "chrome-profile"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(port: int, path: str, timeout: float = 2.0):
    import urllib.request

    url = f"http://127.0.0.1:{port}{path}"
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_for_debug_port(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            _http_json(port, "/json/version", timeout=1.0)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    return False


def launch_chrome(
    profile_dir: Path,
    port: Optional[int] = None,
    url: str = ZHIXUE_URL,
    headless: bool = False,
    extra_args: Optional[list] = None,
) -> Tuple[subprocess.Popen, int]:
    """启动一个带调试端口的浏览器实例。"""
    exe, _ = find_browser()
    port = port or free_port()
    profile_dir.mkdir(parents=True, exist_ok=True)
    if not clear_stale_lock(profile_dir):
        raise ChromeError(
            f"浏览器配置目录正被占用：{profile_dir}\n"
            "请先关闭用这个目录打开的浏览器窗口（或结束残留的 chrome.exe）后重试。"
        )
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
    ]
    if headless:
        args.append("--headless=new")
    if extra_args:
        args.extend(extra_args)
    args.append(url)
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen(
        args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags
    )
    if not wait_for_debug_port(port):
        # 端口偶尔要 1~2 秒才就绪；再给一次机会
        clear_stale_lock(profile_dir)
        kill_browser(process)
        process = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags
        )
        if not wait_for_debug_port(port):
            kill_browser(process)
            raise ChromeError(
                "浏览器调试端口没有就绪。常见原因：\n"
                "  1) 该配置目录已被另一个浏览器窗口占用（先把窗口关掉）；\n"
                "  2) 安全软件拦截了 --remote-debugging-port；\n"
                "  3) 可改用 Edge（脚本会自动回退）。"
            )
    return process, port


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（Windows 用 OpenProcess，POSIX 用 signal 0）。"""
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def clear_stale_lock(profile_dir: Path) -> bool:
    """处理 Chrome 的 Singleton 锁。

    返回 True 表示目录可用（本来就没锁，或锁已清理）；False 表示浏览器正在用。
    Windows 上 ``process.terminate()`` 只杀父进程，子进程会继续占着 profile，
    导致下次启动时新实例把请求交给旧实例而不开调试端口——这里按锁里记录的
    PID 判断是否为陈旧锁并清掉。
    """
    profile_dir = Path(profile_dir)
    lock = profile_dir / "SingletonLock"
    if not lock.exists():
        return True
    try:
        text = lock.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    match = re.search(r"-(\d+)\s*$", text.strip())
    pid = int(match.group(1)) if match else 0
    if pid and _pid_alive(pid):
        return False
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        target = profile_dir / name
        try:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink()
        except OSError:
            pass
    return True


def kill_browser(process: Optional[subprocess.Popen] = None) -> None:
    """结束浏览器进程树（Windows 用 taskkill /T，避免子进程残留）。"""
    if process is None or process.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except Exception:  # noqa: BLE001
            pass
    try:
        process.terminate()
    except Exception:  # noqa: BLE001
        pass
    try:
        process.wait(timeout=8)
    except Exception:  # noqa: BLE001
        pass


def cdp_get_cookies(port: int, url: str = "https://www.zhixue.com") -> Dict[str, str]:
    """通过 CDP 读取指定站点 Cookie（浏览器已解密）。"""
    if websocket is None:
        raise ChromeError("缺少 websocket-client，请先 pip install websocket-client")
    targets = _http_json(port, "/json/list")
    page = next(
        (t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")),
        None,
    )
    if page is None:
        raise ChromeError("找不到可用的浏览器页面，请确认窗口已打开")
    ws = websocket.create_connection(
        page["webSocketDebuggerUrl"], timeout=8.0, suppress_origin=True
    )
    try:
        ws.send(json.dumps({"id": 1, "method": "Network.enable"}))
        ws.recv()
        ws.send(
            json.dumps(
                {
                    "id": 2,
                    "method": "Network.getCookies",
                    "params": {"urls": [url, url + "/"]},
                }
            )
        )
        deadline = time.time() + 10
        cookies: Dict[str, str] = {}
        while time.time() < deadline:
            message = json.loads(ws.recv())
            if message.get("id") == 2:
                for item in (message.get("result") or {}).get("cookies") or []:
                    cookies[item.get("name")] = item.get("value")
                break
        return cookies
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass


def cookies_to_token(cookies: Dict[str, str]) -> Tuple[str, str]:
    """用浏览器整套 Cookie 换 JWT，返回 (token, uid)。"""
    session_id = (cookies.get("tlsysSessionId") or "").strip()
    uid = (cookies.get("ui") or "").strip()
    if not session_id:
        raise ChromeError("浏览器里没有智学网登录态，请先在窗口里登录")
    token = fetch_xtoken(session_id, uid, cookies=cookies)
    return token, uid


def _try_existing_login(
    profile: Path, log: Callable[[str], None], return_cookies: bool = False
):
    """用已有的持久化登录态静默换 token（无头浏览器，不弹窗）。

    成功返回 (token, uid)；未登录/失败返回 None。
    """
    try:
        process, port = launch_chrome(profile, None, headless=True)
    except ChromeError as exc:
        log(f"静默检查跳过：{exc}")
        return None
    try:
        time.sleep(1.5)
        cookies = cdp_get_cookies(port)
        if not cookies.get("tlsysSessionId"):
            return None
        user = fetch_current_user(cookies)
        if not user:
            return None
        log(f"复用已登录会话：{user.get('name') or user.get('id')}")
        token, uid = cookies_to_token(cookies)
        if return_cookies:
            return token, str(user.get("id") or uid), cookies
        return token, str(user.get("id") or uid)
    except Exception as exc:  # noqa: BLE001
        log(f"静默获取 token 失败：{exc}")
        return None
    finally:
        kill_browser(process)


def ensure_login(
    profile_dir: Optional[Path] = None,
    port: Optional[int] = None,
    log: Callable[[str], None] = print,
    wait_seconds: float = 180.0,
    poll: float = 3.0,
    should_stop: Optional[Callable[[], bool]] = None,
    reuse_session: bool = True,
    return_cookies: bool = False,
) -> Any:
    """拿到 token，返回 (token, uid)。

    ``reuse_session`` 为真时先无头复用已保存的登录态（秒回、不弹窗）；
    没有可用登录态才打开一个可见窗口让用户登录。
    """
    profile = Path(profile_dir) if profile_dir else default_profile_dir()
    if reuse_session:
        cached = _try_existing_login(profile, log, return_cookies=return_cookies)
        if cached:
            return cached
    process, actual_port = launch_chrome(profile, port)
    log(f"已打开浏览器（配置目录：{profile}），调试端口 {actual_port}")
    try:
        deadline = time.time() + wait_seconds
        last_message = 0.0
        while time.time() < deadline:
            if should_stop and should_stop():
                raise ChromeError("已取消")
            try:
                cookies = cdp_get_cookies(actual_port)
            except ChromeError as exc:
                log(f"读取 Cookie 失败：{exc}")
                cookies = {}
            # 注意：未登录访客也会拿到匿名 tlsysSessionId，不能用它判断登录成功
            user = None
            if cookies.get("tlsysSessionId"):
                try:
                    user = fetch_current_user(cookies)
                except Exception as exc:  # noqa: BLE001
                    log(f"查询登录用户失败：{exc}")
            if user:
                log(f"已检测到登录用户：{user.get('name') or user.get('id')}，正在换 token …")
                try:
                    token, uid = cookies_to_token(cookies)
                except Exception as exc:  # noqa: BLE001
                    log(f"换 token 失败（{exc}），继续等待登录…")
                else:
                    log("token 获取成功")
                    if return_cookies:
                        return token, str(user.get("id") or uid), cookies
                    return token, str(user.get("id") or uid)
            now = time.time()
            if now - last_message > 10:
                last_message = now
                log("等待你在浏览器窗口里登录智学网（登录成功会自动继续）…")
            time.sleep(poll)
        raise ChromeError("等待登录超时，请登录后重试")
    finally:
        kill_browser(process)


def cookies_from_running(port: int = 9222) -> Tuple[str, str]:
    """从“已经带调试端口运行的 Chrome”读取登录态。"""
    if not wait_for_debug_port(port, timeout=2.0):
        raise ChromeError(
            f"127.0.0.1:{port} 上没有调试端口。请用 --remote-debugging-port={port} 启动 Chrome 后重试"
        )
    return cookies_to_token(cdp_get_cookies(port))


def chrome_running(profile_dir: Path) -> bool:
    """该配置目录是否正被浏览器占用（存在锁文件）。"""
    return (Path(profile_dir) / "SingletonLock").exists()


def _diagnose() -> int:
    print("== 环境检查 ==")
    try:
        exe, label = find_browser()
        print(f"浏览器：{label} {exe}")
    except ChromeError as exc:
        print(f"浏览器：未找到（{exc}）")
    print(f"websocket-client：{'可用' if websocket else '缺失'}")
    print(f"默认配置目录：{default_profile_dir()}")
    print(f"该目录是否已被占用：{chrome_running(default_profile_dir())}")
    print("\n如果要在本机测试自动登录，运行：")
    print("  python -m zx.chrome --login")
    return 0


def _main(argv) -> int:
    if "--login" in argv:
        try:
            token, uid = ensure_login()
        except Exception as exc:  # noqa: BLE001
            print(f"失败：{exc}")
            return 1
        print(f"uid = {uid}")
        print(f"token = {token}")
        return 0
    return _diagnose()


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
