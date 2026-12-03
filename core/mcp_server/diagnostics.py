"""Startup self-check, written to the server log (stderr).

Claude Desktop starts the server itself, so problems that only appear there (a
sandbox, a missing environment variable, a blocked port) cannot be seen from a
terminal. At every start this logs what the server process really sees: which
Python, whether it runs inside a Windows app package or AppContainer, which relevant
environment variables are set (names only, never values), whether a raw TCP
connection to the database port works, and whether a database login works.

    python scripts/mcp_server.py --check     (the same check, printed, then exit)
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time

log = logging.getLogger("daf.mcp.startup")


def _appcontainer() -> str:
    """Whether this process runs inside a Windows AppContainer sandbox (and which one).
    Programs started by Microsoft Store apps can be, and then 127.0.0.1 is blocked
    unless that container is loopback-exempt."""
    if sys.platform != "win32":
        return "n/a (not Windows)"
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        return "unknown"
    try:
        flag, size = wintypes.DWORD(), wintypes.DWORD()
        if not advapi32.GetTokenInformation(token, 29, ctypes.byref(flag), ctypes.sizeof(flag),
                                            ctypes.byref(size)):  # TokenIsAppContainer
            return "unknown"
        if not flag.value:
            return "no"
        buf = ctypes.create_string_buffer(512)
        if advapi32.GetTokenInformation(token, 31, buf, 512, ctypes.byref(size)):  # TokenAppContainerSid
            psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if psid and advapi32.ConvertSidToStringSidW(psid, ctypes.byref(text)):
                sid = text.value
                kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
                return f"yes, SID {sid}"
        return "yes"
    finally:
        kernel32.CloseHandle(token)


def _package() -> str:
    """The Windows app package this process runs under, if any (programs started by a
    Microsoft Store app inherit its package identity)."""
    if sys.platform != "win32":
        return "n/a (not Windows)"
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    length = wintypes.UINT(0)
    rc = kernel32.GetCurrentPackageFullName(ctypes.byref(length), None)
    if rc == 15700:  # APPMODEL_ERROR_NO_PACKAGE
        return "none"
    buf = ctypes.create_unicode_buffer(max(length.value, 1))
    if kernel32.GetCurrentPackageFullName(ctypes.byref(length), buf) == 0:
        return buf.value
    return f"unknown (code {rc})"


def _env_names() -> str:
    names = sorted(k for k in os.environ
                   if k.upper().startswith(("ANALYTICS_", "PG")) or "PROXY" in k.upper()
                   or k.upper() in ("SYSTEMROOT", "DEPLOYMENT"))
    return ", ".join(names) or "none"


def _tcp(host: str, port: int) -> str:
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=5):
            return f"open ({time.monotonic() - started:.2f}s)"
    except OSError as e:
        return f"FAILED after {time.monotonic() - started:.1f}s: {type(e).__name__}: {e}"


def _safe(fn) -> str:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - diagnostics must never stop the server
        return f"unknown ({type(e).__name__})"


def startup_check() -> list[str]:
    from core.db import DEFAULT_HOST, connect_reader, reader_target

    host = os.environ.get("ANALYTICS_DB_HOST", DEFAULT_HOST)
    port = int(os.environ.get("ANALYTICS_DB_PORT", "5434"))
    lines = [f"python {sys.executable} (pid {os.getpid()}, parent {os.getppid()})",
             f"app package: {_safe(_package)}; appcontainer: {_safe(_appcontainer)}",
             f"environment variables set: {_env_names()}",
             f"tcp {host}:{port}: {_tcp(host, port)}"]
    if host == "127.0.0.1":
        lines.append(f"tcp localhost:{port}: {_tcp('localhost', port)}")
    started = time.monotonic()
    try:
        with connect_reader() as conn, conn.cursor() as cur:
            cur.execute("select count(*) from verification.trust_receipts")
            n = cur.fetchone()[0]
        lines.append(f"database {reader_target()}: OK ({time.monotonic() - started:.2f}s, {n} receipts)")
    except Exception as e:  # noqa: BLE001
        lines.append(f"database {reader_target()}: FAILED after {time.monotonic() - started:.1f}s: "
                     f"{type(e).__name__}: {str(e).strip()[:300]}")
    return lines


def start_in_background() -> None:
    """Claude Desktop waits for the handshake, so the check runs beside it."""
    def run() -> None:
        for line in startup_check():
            log.info("startup check: %s", line)

    threading.Thread(target=run, name="startup-check", daemon=True).start()
