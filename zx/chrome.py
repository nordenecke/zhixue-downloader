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



def _trace(msg: str) -> None:
    """ZX_TRACE=<file> 时把关键步骤写文件（排查冻结 exe 用）。"""
    path = os.environ.get("ZX_TRACE")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


BROWSER_LABELS = {"edge": "Edge", "chrome": "Chrome"}


def find_browser(prefer: str = "edge") -> Tuple[Path, str]:
    """返回 (可执行文件, 名称)。默认优先 Edge，其次 Chrome。"""
    order = ["edge", "chrome"] if prefer != "chrome" else ["chrome", "edge"]
    for name in order:
        patterns = EDGE_CANDIDATES if name == "edge" else CHROME_CANDIDATES
        for pattern in patterns:
            path = Path(os.path.expandvars(pattern))
            if path.exists():
                return path, BROWSER_LABELS[name]
    raise ChromeError("没有找到 Edge 或 Chrome，请手动填写 token")


LEGACY_PROFILE_ROOT = Path.home() / ".zhixue-downloader"


def default_profile_dir(browser: str = "edge") -> Path:
    """登录用的独立浏览器配置目录：跟着程序走（<程序目录>/<edge|chrome>-profile）。

    老版本把它放在 ``~/.zhixue-downloader/<browser>-profile``；升级后第一次调用时
    会把旧目录**整体挪过来**（保留登录态），挪不动就退回旧目录，不破坏登录。
    """
    import shutil

    from .config import app_dir

    name = "chrome" if browser == "chrome" else "edge"
    target = app_dir() / f"{name}-profile"
    legacy = LEGACY_PROFILE_ROOT / f"{name}-profile"
    if not target.exists() and legacy.exists():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(legacy), str(target))
            try:
                legacy.parent.rmdir()  # 顺手清掉空壳目录
            except OSError:
                pass
        except OSError:
            return legacy
    return target


def is_legacy_profile(path: str | Path) -> bool:
    """判断是不是老版本写死的 ~/.zhixue-downloader/xxx-profile。"""
    try:
        return Path(path).expanduser().resolve().is_relative_to(LEGACY_PROFILE_ROOT.resolve())
    except (OSError, ValueError):
        return False


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(port: int, path: str, timeout: float = 2.0):
    import urllib.error
    import urllib.request

    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # 端口没开、连不上、返回不是 JSON —— 统一当成「还没就绪」，
        # 否则 socket 层的 TimeoutError 会直接穿透调用方。
        raise ChromeError(f"调试端口 {port} 未就绪：{exc}") from exc


def wait_for_debug_port(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            _http_json(port, "/json/version", timeout=1.0)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    return False




def _clean_env() -> dict:
    """给浏览器一个干净的 PATH。

    PyInstaller 会把打包目录（sys._MEIPASS / _internal）塞进 PATH，
    子进程 chrome.exe 会误加载我们 bundle 里的同名 DLL，表现为启动即崩
    （退出码 0x80000003 / STATUS_BREAKPOINT，调试端口永不就绪）。
    """
    import sys as _sys

    env = os.environ.copy()
    bundle = getattr(_sys, "_MEIPASS", None)
    if not bundle:
        return env
    target = Path(bundle).resolve()
    parts = []
    for item in env.get("PATH", "").split(os.pathsep):
        if not item:
            continue
        try:
            if Path(item).resolve() == target:
                continue
        except OSError:
            pass
        parts.append(item)
    env["PATH"] = os.pathsep.join(parts)
    return env


LOCK_HINTS = (
    "Lock file can not be created",
    "ProcessSingleton",
    "Access is denied",
    "Error code: 5",
    "无法创建",
)


def _diagnose_browser_log(path: Path) -> str:
    """把浏览器自己的 stderr 翻译成人话。"""
    text = _read_tail(path, 2000)
    low = text.lower()
    if any(h.lower() in low for h in LOCK_HINTS):
        return (
            "浏览器无法在你给的配置目录里写锁文件（Error 5 = 拒绝访问）。\n"
            "这是安全软件（火绒/Defender）拦了「本程序创建的子进程写用户目录」，"
            "不是配置写错。两条路：\n"
            "  a) 用『脚本启动 Edge 获取』——由你双击，浏览器不再是我们 exe 的子进程；\n"
            "  b) 把本程序目录加入安全软件信任区，再点『从 Edge 获取』。"
        )
    if "profile" in low and "in use" in low:
        return "配置目录正被另一个浏览器窗口占用，请先关掉那个窗口。"
    return text or "（浏览器没有输出）"


def _read_tail(path: Path, limit: int = 400) -> str:
    try:
        data = path.read_bytes()[-limit:]
        text = data.decode("utf-8", errors="replace").strip()
        return text or "（无输出）"
    except OSError:
        return "（无输出）"


def _launch_via_shell(exe: Path, args: list, port: int) -> None:
    """借 ShellExecute（explorer）起浏览器。

    某些安全软件只放行「已签名父进程」创建子进程：从打包后的 exe 直接
    Popen(chrome) 会被静默拦掉（进程一闪即退、调试端口永不 ready），
    交给 explorer 启动则正常。这里写一个一次性 .cmd 再 os.startfile。
    """
    from .runtime import temp_dir

    bat = temp_dir() / f"zx-chrome-{port}.cmd"
    quoted = " ".join(f'"{a}"' if " " in str(a) else str(a) for a in args)
    body = '@echo off\r\nstart "" ' + quoted.replace("%", "%%") + "\r\n"
    bat.write_bytes(body.encode("mbcs", errors="replace"))
    # 优先让 cmd.exe 去起（cmd 已签名，安全软件一般放行它的子进程）；
    # 不行再退回 ShellExecute。
    try:
        subprocess.Popen(
            ["cmd", "/c", str(bat)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except OSError:
        try:
            os.startfile(str(bat))  # noqa: S606 - 执行的是本进程刚写的脚本
        except OSError as exc:
            raise ChromeError(f"启动浏览器失败：{exc}") from exc


def launch_chrome(
    profile_dir: Path,
    port: Optional[int] = None,
    url: str = ZHIXUE_URL,
    headless: bool = False,
    extra_args: Optional[list] = None,
    browser: str = "edge",
) -> Tuple[subprocess.Popen, int]:
    """启动一个带调试端口的浏览器实例（默认 Edge）。"""
    exe, label = find_browser(browser)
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
    _trace(f"launch browser={label} exe={exe} port={port} headless={headless} profile={profile_dir}")
    _trace(f"args={args}")
    from .runtime import temp_dir

    stderr_path = temp_dir() / f"browser-{port}.log"
    try:
        stderr_handle = open(stderr_path, "wb")  # noqa: SIM115 - 交给子进程持有
    except OSError:
        stderr_handle = subprocess.DEVNULL
    child_env = _clean_env()
    _trace(f"PATH(clean)={child_env.get('PATH','')[:120]}")
    if getattr(sys, "frozen", False) and os.environ.get("ZX_FORCE_HELPER") != "1":
        # 打包版先自己拉一次浏览器（火绒关掉/已加白的时候这条路是通的）；
        # 起不来再退回「先生成脚本、由用户双击」，两条路都记录，方便排查。
        try:
            process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr_handle,
                env=child_env,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            )
            _trace(f"frozen: 直接启动 pid={process.pid}，等端口…")
            if wait_for_debug_port(port, timeout=20.0):
                _trace("frozen: 直接启动成功")
                return process, port
            _trace("frozen: 直接启动后端口没就绪，改用脚本方式")
            try:
                process.terminate()
            except Exception:  # noqa: BLE001
                pass
        except OSError as exc:
            _trace(f"frozen: 直接启动失败 {exc}，改用脚本方式")
        _launch_via_shell(exe, args, port)
        if not wait_for_debug_port(port, timeout=40.0):
            raise ChromeError(
                f"{label} 调试端口没有就绪（已尝试直接启动和脚本启动）。\n"
                + _diagnose_browser_log(stderr_path)
            )
        return None, port
    process = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=stderr_handle,
        creationflags=creationflags,
        env=child_env,
    )
    _trace(f"popen ok pid={process.pid}")
    if not wait_for_debug_port(port):
        _trace(f"port not ready after first launch; rc={process.poll()}")
        # 端口偶尔要 1~2 秒才就绪；再给一次机会
        clear_stale_lock(profile_dir)
        kill_browser(process)
        process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            env=_clean_env(),
        )
        if not wait_for_debug_port(port):
            _trace("second direct launch failed; retry through shell")
            kill_browser(process)
            # 安全软件可能只放行「已签名父进程」创建子进程：改由 explorer 启动
            _launch_via_shell(exe, args, port)
            if not wait_for_debug_port(port, timeout=30.0):
                raise ChromeError(
                    "浏览器调试端口没有就绪。常见原因：\n"
                    "  1) 该配置目录已被另一个浏览器窗口占用（先把窗口关掉）；\n"
                    "  2) 安全软件拦截了 --remote-debugging-port 或子进程创建；\n"
                    "  3) 可改用 Edge（脚本会自动回退）。"
                )
            process = None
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



def stop_browser(process, port: int = 0) -> None:
    """关掉浏览器：优先 taskkill 进程树；如果进程是经 ShellExecute 起的（拿不到句柄），
    就走 CDP 的 Browser.close。"""
    kill_browser(process)
    if process is None and port:
        try:
            info = _http_json(port, "/json/version", timeout=3.0)
            ws_url = info.get("webSocketDebuggerUrl")
            if ws_url and websocket is not None:
                ws = websocket.create_connection(ws_url, timeout=4.0, suppress_origin=True)
                ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                ws.close()
        except Exception:  # noqa: BLE001
            pass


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


FALLBACK_PORT = 9222


def write_login_helper(profile: Path, port: int = FALLBACK_PORT, browser: str = "edge") -> Path:
    """打包版起不动浏览器时，生成一个双击即用的登录窗口脚本。"""
    from .runtime import temp_dir

    try:
        exe, label = find_browser(browser)
    except ChromeError as exc:
        raise ChromeError(f"没找到 Edge/Chrome（{exc}）") from exc
    target = temp_dir() / f"打开登录窗口-{label}.cmd"
    body = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f'start "" "{exe}" --remote-debugging-port={port} '
        f'--user-data-dir="{profile}" --no-first-run --no-default-browser-check '
        "https://www.zhixue.com/htm-vessel/\r\n"
    )
    target.write_bytes(body.encode("mbcs", errors="replace"))
    return target


def _try_existing_login(
    profile: Path, log: Callable[[str], None], return_cookies: bool = False, browser: str = "edge"
):
    """用已有的持久化登录态静默换 token（无头浏览器，不弹窗）。

    成功返回 (token, uid)；未登录/失败返回 None。
    """
    try:
        process, port = launch_chrome(profile, None, headless=True, browser=browser)
    except ChromeError as exc:
        log(f"静默检查跳过：{exc}")
        return None
    try:
        time.sleep(1.5)
        cookies = cdp_get_cookies(port)
        _trace(f"reuse: cookie keys={sorted(cookies)}")
        if not cookies.get("tlsysSessionId"):
            _trace("reuse: 没有 tlsysSessionId，跳过")
            return None
        user = fetch_current_user(cookies)
        _trace(f"reuse: getCurrentUser={user}")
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
        stop_browser(process, port)



def _login_via_helper(
    profile: Path,
    log: Callable[[str], None],
    wait_seconds: float,
    poll: float,
    should_stop: Optional[Callable[[], bool]],
    return_cookies: bool,
    browser: str = "edge",
):
    """打包版专用：生成登录脚本 → 用户双击 → 轮询端口读 Cookie 换 token。"""
    try:
        helper = write_login_helper(profile, browser=browser)
    except ChromeError as exc:
        raise ChromeError(f"生成登录脚本失败：{exc}") from exc
    log(f"已生成登录脚本：{helper}")
    log(f"请双击运行它，在弹出的窗口里登录智学网；本程序会读取 {FALLBACK_PORT} 端口（最多等 {int(wait_seconds)} 秒）")

    deadline = time.time() + wait_seconds
    last_message = 0.0
    while time.time() < deadline:
        if should_stop and should_stop():
            raise ChromeError("已取消")
        cookies: Dict[str, str] = {}
        try:
            cookies = cdp_get_cookies(FALLBACK_PORT)
        except Exception:  # noqa: BLE001 - 浏览器还没起来/端口没开都算正常
            pass
        if cookies.get("tlsysSessionId"):
            try:
                user = fetch_current_user(cookies)
            except Exception:  # noqa: BLE001
                user = None
            if user:
                log(f"已检测到登录用户：{user.get('name') or user.get('id')}，正在换 token …")
                token, uid = cookies_to_token(cookies)
                log("token 获取成功")
                if return_cookies:
                    return token, str(user.get("id") or uid), cookies
                return token, str(user.get("id") or uid)
        now = time.time()
        if now - last_message > 10:
            last_message = now
            log("等待登录脚本启动并登录…")
        time.sleep(poll)
    raise ChromeError(
        f"等待登录超时。请双击 {helper} 登录后重试，或把 Chrome 加进安全软件白名单"
    )

def ensure_login(
    profile_dir: Optional[Path] = None,
    port: Optional[int] = None,
    log: Callable[[str], None] = print,
    wait_seconds: float = 180.0,
    poll: float = 3.0,
    should_stop: Optional[Callable[[], bool]] = None,
    reuse_session: bool = True,
    return_cookies: bool = False,
    browser: str = "edge",
    force_helper: bool = False,
) -> Any:
    """拿到 token，返回 (token, uid)。

    默认优先 Edge；``force_helper`` 为真（或打包版自己起不动浏览器）时，
    改为生成「打开登录窗口.cmd」交给用户双击。
    """
    browser = "chrome" if browser == "chrome" else "edge"
    label = BROWSER_LABELS[browser]
    profile = Path(profile_dir) if profile_dir else default_profile_dir(browser)
    frozen = bool(getattr(sys, "frozen", False))
    if force_helper or (frozen and os.environ.get("ZX_FORCE_HELPER") == "1"):
        log(f"按脚本方式启动 {label}（双击生成的 cmd 后会自动继续）")
        return _login_via_helper(
            profile, log, wait_seconds, poll, should_stop, return_cookies, browser=browser
        )
    if reuse_session:
        cached = _try_existing_login(profile, log, return_cookies=return_cookies, browser=browser)
        if cached:
            return cached
    try:
        process, actual_port = launch_chrome(profile, port, browser=browser)
        own_browser = True
        log(f"已打开 {label}（配置目录：{profile}），调试端口 {actual_port}")
    except ChromeError as exc:
        if getattr(sys, "frozen", False):
            log(f"自动打开浏览器没成功（{exc}），改用脚本方式")
            return _login_via_helper(
                profile, log, wait_seconds, poll, should_stop, return_cookies, browser=browser
            )
        raise
        # 打包版：安全软件常把「未签名 exe 起子进程」整条链路拦掉，
        # 改为生成一个脚本让用户双击，程序这边轮询固定端口读 Cookie。
        log(f"自动启动浏览器失败：{exc}")
        helper = write_login_helper(profile)
        log(f"请双击运行：{helper}")
        log(f"在弹出的窗口里登录智学网，本程序会读取 {FALLBACK_PORT} 端口（最多等 {int(wait_seconds)} 秒）")
        process, actual_port, own_browser = None, FALLBACK_PORT, False
    try:
        deadline = time.time() + wait_seconds
        last_message = 0.0
        while time.time() < deadline:
            if should_stop and should_stop():
                raise ChromeError("已取消")
            try:
                cookies = cdp_get_cookies(actual_port)
            except Exception as exc:  # noqa: BLE001 - 端口未就绪/浏览器刚起都很常见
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
        if own_browser:
            stop_browser(process, actual_port)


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
