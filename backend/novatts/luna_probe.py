"""Detect whether LunaTranslator / LunaHost is running and reachable.

License boundary (see ``AGENTS.md``): this module only *looks*. It never loads
LunaHook, never injects into a game and never links against Luna's binaries,
so LunaTranslator stays a separate GPL-3.0 process that NovaTTS talks to over
the loopback websocket. Everything here is dependency-free: a process-name
scan (Win32 toolhelp / ``/proc``) plus a TCP connect to the configured port.

The probe answers two separate questions because they fail separately:

``process_running``
    A LunaTranslator/LunaHost executable is listed. The GUI can then tell the
    user "Luna is running, but its server is off" instead of "install Luna".
``server_up``
    Something accepts TCP connections on the host/port from ``luna_ws_url``.
    That is what the websocket adapter actually needs.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 2333
DEFAULT_WS_URL = "ws://127.0.0.1:2333/api/ws/text/origin"

# Executable names of the external extractor. Matched case-insensitively;
# covers LunaTranslator plus the lighter LunaHost / LunaHostCLI builds.
_LUNA_EXE_NAMES = frozenset(
    {
        "lunatranslator.exe",
        "lunahost.exe",
        "lunahostcli32.exe",
        "lunahostcli64.exe",
        "lunahook.exe",
    }
)

_HINTS_CLIPBOARD = (
    "Clipboard only: Luna is not queried. Switch Hook mode to 'luna' or "
    "'both' to use Luna's websocket stream."
)

if sys.platform == "win32":  # pragma: no cover - platform specific
    import ctypes
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x00000002

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    def _process_names_windows() -> list[str]:
        """Snapshot every running executable name via kernel32."""
        try:
            kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.Process32FirstW.restype = wintypes.BOOL
            kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32NextW.restype = wintypes.BOOL
            kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

            snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
            if not snapshot:
                return []
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            names: list[str] = []
            try:
                ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
                while ok:
                    names.append(str(entry.szExeFile))
                    ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            finally:
                kernel32.CloseHandle(snapshot)
            return names
        except Exception:
            log.debug("process scan failed (swallowed)", exc_info=True)
            return []


else:

    def _process_names_windows() -> list[str]:
        return []


def _process_names_linux() -> list[str]:
    """Read executable names from ``/proc/<pid>/comm``."""
    names: list[str] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return names
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="ignore") as fh:
                name = fh.read().strip()
        except OSError:
            continue
        if name:
            names.append(name)
    return names


def list_processes() -> list[str]:
    """Executable names of all visible processes (empty when unsupported)."""
    if sys.platform == "win32":
        return _process_names_windows()
    if sys.platform.startswith("linux"):
        return _process_names_linux()
    return []


def is_luna_process(name: str) -> bool:
    """True for a LunaTranslator / LunaHost executable name."""
    return name.strip().casefold() in _LUNA_EXE_NAMES


def find_luna_processes() -> list[str]:
    """Names of running Luna executables, de-duplicated and sorted."""
    found = {name for name in list_processes() if is_luna_process(name)}
    return sorted(found, key=str.casefold)


def parse_ws_endpoint(url: str) -> tuple[str, int]:
    """Split ``ws://host:port/path`` (or ``host:port``) into host and port."""
    raw = (url or "").strip()
    if not raw:
        return DEFAULT_HOST, DEFAULT_PORT
    if "://" not in raw:
        raw = "ws://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname or DEFAULT_HOST
        port = parts.port or DEFAULT_PORT
    except ValueError:
        return DEFAULT_HOST, DEFAULT_PORT
    if not 0 < port < 65536:
        return host, DEFAULT_PORT
    return host, port


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """Whether a TCP connection to host:port succeeds within ``timeout``."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_luna(url: str = "", timeout: float = 0.4) -> dict[str, Any]:
    """Inspect the configured endpoint and the process table.

    Never raises: a failing process scan or connect attempt is reported as
    ``False`` so a GUI poll cannot break the backend.
    """
    host, port = parse_ws_endpoint(url)
    processes = find_luna_processes()
    return {
        "url": (url or "").strip() or DEFAULT_WS_URL,
        "host": host,
        "port": port,
        "server_up": port_open(host, port, timeout),
        "process_running": bool(processes),
        "processes": processes,
    }


def describe_state(
    *,
    mode: str,
    adapter_running: bool,
    connected: bool,
    server_up: bool,
    process_running: bool,
    host: str,
    port: int,
) -> str:
    """One actionable sentence for the GUI's Luna card.

    Ordered from "working" to "needs the user", so the first matching case is
    always the most useful thing to say.
    """
    if mode == "clipboard":
        return _HINTS_CLIPBOARD
    if connected:
        return "Luna connected — every captured line is streamed here."
    if server_up and not adapter_running:
        return (
            "Luna's websocket server answers, but the adapter is stopped. "
            "Set Hook mode to 'luna' or 'both'."
        )
    if process_running and not server_up:
        return (
            f"Luna is running, but nothing answers on {host}:{port}. In Luna "
            "enable the websocket/TCP server ('networktcpenable') or correct "
            "the websocket URL."
        )
    if server_up and not process_running:
        return (
            f"Something answers on {host}:{port}, but no LunaTranslator/"
            "LunaHost process was found. Another program may own that port."
        )
    return (
        "LunaTranslator is not running. Start Luna, attach the game process "
        "and press Reconnect; the clipboard keeps working meanwhile."
    )
