"""不依赖 pywin32 的 .lnk 创建：用 ctypes 直接调 IShellLinkW + IPersistFile。

之所以不用 WScript.Shell：PyInstaller 冻结后的 exe 再起 powershell 子进程写
开始菜单，会被主机上的安全软件拦成 UnauthorizedAccessException；
在进程内用 COM 写就没有这层父子进程链的问题。
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_void_p, c_wchar_p
from pathlib import Path

CLSID_ShellLink = "{00021401-0000-0000-C000-000000000046}"
IID_IShellLinkW = "{000214F9-0000-0000-C000-000000000046}"
IID_IPersistFile = "{0000010B-0000-0000-C000-000000000046}"

CLSCTX_INPROC_SERVER = 1
COINIT_APARTMENTTHREADED = 0x2


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def guid_from_string(text: str) -> GUID:
    raw = text.strip("{}")
    parts = raw.split("-")
    g = GUID()
    g.Data1 = int(parts[0], 16)
    g.Data2 = int(parts[1], 16)
    g.Data3 = int(parts[2], 16)
    rest = bytes.fromhex(parts[3] + parts[4])
    for i, byte in enumerate(rest):
        g.Data4[i] = byte
    return g


def _vtable_call(ptr: c_void_p, index: int, *arg_types, **kwargs):
    """取 vtable 第 index 个函数并返回可调用对象。"""
    vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *arg_types)
    return proto(vtbl[index]), proto


def create_shortcut(
    lnk_path: Path,
    target: Path,
    *,
    workdir: Path | None = None,
    description: str = "",
    icon: Path | None = None,
) -> None:
    ole32 = ctypes.windll.ole32
    hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    if hr < 0:
        raise OSError(f"CoInitializeEx 失败: 0x{hr & 0xFFFFFFFF:08X}")

    shell_link = c_void_p()
    clsid = guid_from_string(CLSID_ShellLink)
    iid = guid_from_string(IID_IShellLinkW)
    hr = ole32.CoCreateInstance(
        byref(clsid), None, CLSCTX_INPROC_SERVER, byref(iid), byref(shell_link)
    )
    if hr < 0:
        raise OSError(f"CoCreateInstance(ShellLink) 失败: 0x{hr & 0xFFFFFFFF:08X}")

    try:
        # SetPath (vtable 20)
        fn, proto = _vtable_call(shell_link, 20, c_wchar_p)
        hr = fn(shell_link, str(target))
        if hr < 0:
            raise OSError(f"IShellLink::SetPath 失败: 0x{hr & 0xFFFFFFFF:08X}")

        # SetWorkingDirectory (vtable 9)
        if workdir is not None:
            fn, _ = _vtable_call(shell_link, 9, c_wchar_p)
            fn(shell_link, str(workdir))

        # SetDescription (vtable 7)
        if description:
            fn, _ = _vtable_call(shell_link, 7, c_wchar_p)
            fn(shell_link, description)

        # SetIconLocation (vtable 17): LPCWSTR, int
        fn, _ = _vtable_call(shell_link, 17, c_wchar_p, ctypes.c_int)
        fn(shell_link, str(icon or target), 0)

        # QueryInterface(IPersistFile) —— IUnknown vtable 0
        iid_pf = guid_from_string(IID_IPersistFile)
        persist = c_void_p()
        fn, _ = _vtable_call(shell_link, 0, POINTER(GUID), POINTER(c_void_p))
        hr = fn(shell_link, byref(iid_pf), byref(persist))
        if hr < 0:
            raise OSError(f"QueryInterface(IPersistFile) 失败: 0x{hr & 0xFFFFFFFF:08X}")

        # IPersistFile::Save (vtable 6): LPCOLESTR, BOOL
        fn, _ = _vtable_call(persist, 6, c_wchar_p, ctypes.c_int)
        hr = fn(persist, str(lnk_path), 1)
        if hr < 0:
            raise OSError(f"IPersistFile::Save 失败: 0x{hr & 0xFFFFFFFF:08X}")
    finally:
        if shell_link:
            release, _ = _vtable_call(shell_link, 2)  # IUnknown::Release
            release(shell_link)
        ole32.CoUninitialize()
