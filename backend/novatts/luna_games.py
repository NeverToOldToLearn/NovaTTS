"""Game windows and Luna's own game list — read-only helpers.

License boundary (see ``AGENTS.md``): nothing here injects into a game, loads
LunaHook or writes Luna's configuration. The module only

* enumerates visible top-level windows and the executable that owns them,
* reads LunaTranslator's ``userconfig/savegamedata_*.json`` game list,
* raises Luna's own window when the user asks for it.

Starting a game *through* Luna is done by the caller with Luna's own
``--Exec <gameuid>`` argument, i.e. Luna stays the program that launches and
hooks the game. LunaTranslator ships no separate CLI that can attach to an
already running process (verified against upstream: the only control surface
is the in-process ``LunaHost*.dll`` C API, which would be GPL contamination).
Everything here degrades to an empty result and never raises.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Window owners that are never a game worth attaching.
_SYSTEM_EXES = frozenset(
    {
        "applicationframehost.exe",
        "audacity.exe",
        "backgroundtaskhost.exe",
        "brave.exe",
        "chrome.exe",
        "code.exe",
        "codium.exe",
        "discord.exe",
        "dwm.exe",
        "explorer.exe",
        "firefox.exe",
        "lockapp.exe",
        "mpv.exe",
        "msedge.exe",
        "notion.exe",
        "obs64.exe",
        "openconsole.exe",
        "opera.exe",
        "python.exe",
        "pythonw.exe",
        "runtimebroker.exe",
        "searchhost.exe",
        "shellexperiencehost.exe",
        "slack.exe",
        "spotify.exe",
        "startmenuexperiencehost.exe",
        "steamwebhelper.exe",
        "systemsettings.exe",
        "taskmgr.exe",
        "teams.exe",
        "textinputhost.exe",
        "vivaldi.exe",
        "vlc.exe",
        "windowsterminal.exe",
        "wslhost.exe",
        "zoom.exe",
    }
)

# Window sizes below this are tool windows / invisible helpers.
_MIN_WINDOW_WIDTH = 200
_MIN_WINDOW_HEIGHT = 120

_MAX_WINDOWS = 40

_SAVEGAME_RE = re.compile(r"^savegamedata_(?P<ver>\d+(?:\.\d+)*)\.json$", re.IGNORECASE)
_OLD_SAVEHOOK_RE = re.compile(r"^savehook_new_(?P<ver>\d+(?:\.\d+)*)\.json$", re.IGNORECASE)


@dataclass(frozen=True)
class LunaGame:
    """One entry of Luna's game manager."""

    uid: str
    title: str
    path: str


@dataclass(frozen=True)
class GameWindow:
    """A visible top-level window and the executable that owns it."""

    pid: int
    exe: str
    name: str
    title: str

    def as_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "exe": self.exe, "name": self.name, "title": self.title}


def normalize_path(path: str) -> str:
    """Comparable form of a filesystem path (case-insensitive on Windows)."""
    raw = (path or "").strip().strip('"')
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.abspath(os.path.expanduser(raw)))
    except (OSError, ValueError):
        return os.path.normcase(raw)


def _version_key(name: str, pattern: re.Pattern[str]) -> tuple[int, ...]:
    match = pattern.match(name)
    if not match:
        return ()
    return tuple(int(part) for part in match.group("ver").split("."))


def _candidate_files(config_dir: Path) -> list[Path]:
    """Newest ``savegamedata_*.json`` first, then the legacy file names."""
    try:
        entries = [p for p in config_dir.iterdir() if p.is_file()]
    except OSError:
        return []

    new = sorted(
        (p for p in entries if _SAVEGAME_RE.match(p.name)),
        key=lambda p: _version_key(p.name, _SAVEGAME_RE),
        reverse=True,
    )
    old = sorted(
        (p for p in entries if _OLD_SAVEHOOK_RE.match(p.name)),
        key=lambda p: _version_key(p.name, _OLD_SAVEHOOK_RE),
        reverse=True,
    )
    return [*new, *old]


def _parse_store(payload: object) -> list[LunaGame]:
    """Turn the game store JSON into entries.

    Current layout is ``[list, data, tagged, ...]`` where ``data`` maps a uid to
    ``{"gamepath": ..., "launchpath": ..., "title": ...}``. The older layout was
    a dict keyed by game path, which is still accepted.
    """
    data: object = payload
    if isinstance(payload, (list, tuple)) and len(payload) >= 2:
        data = payload[1]
    if not isinstance(data, dict):
        return []

    games: list[LunaGame] = []
    seen: set[str] = set()
    for uid, entry in data.items():
        if not isinstance(entry, dict):
            continue
        path = entry.get("launchpath") or entry.get("gamepath") or ""
        if not isinstance(path, str) or not path.strip():
            # Legacy stores used the path itself as the key.
            key = str(uid)
            if os.path.isabs(key):
                path = key
            else:
                continue
        key_uid = str(uid)
        normalized = normalize_path(path)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            title = Path(path).stem or key_uid
        games.append(LunaGame(uid=key_uid, title=title.strip(), path=path))
    return games


def read_game_store(luna_exe: str) -> dict[str, Any]:
    """Read Luna's game list from the ``userconfig`` next to ``luna_exe``.

    Returns ``{"config_dir", "file", "error", "games"}``; ``games`` is an empty
    list when the executable is not configured, the folder is missing or the
    JSON layout is unknown. Nothing is written.
    """
    result: dict[str, Any] = {"config_dir": "", "file": "", "error": "", "games": []}
    raw_exe = (luna_exe or "").strip()
    if not raw_exe:
        return result
    exe = Path(os.path.expanduser(raw_exe))
    # Luna runs with the exe folder as its working directory, so `userconfig`
    # normally sits beside the executable. The second candidate covers a
    # portable build that keeps its config directly next to the exe.
    for config_dir in (exe.parent / "userconfig", exe.parent):
        if not config_dir.is_dir():
            continue
        result["config_dir"] = str(config_dir)
        files = _candidate_files(config_dir)
        if not files:
            continue
        for candidate in files:
            try:
                with open(candidate, encoding="utf-8", errors="ignore") as fh:
                    payload = json.load(fh)
            except (OSError, ValueError) as exc:
                result["error"] = f"{candidate.name}: {exc}"
                continue
            games = _parse_store(payload)
            result["file"] = str(candidate)
            result["games"] = games
            result["error"] = "" if games else "game list is empty"
            return result
        break
    if not result["error"]:
        result["error"] = "no savegamedata_*.json found next to LunaTranslator"
    return result


def match_game(games: list[LunaGame], exe_path: str) -> LunaGame | None:
    """Luna's entry for an executable path.

    Exact normalized match first. When a path moved (other drive letter, other
    install folder) a *unique* matching file name is accepted; ambiguous names
    are not guessed.
    """
    wanted = normalize_path(exe_path)
    if not wanted:
        return None
    for game in games:
        if normalize_path(game.path) == wanted:
            return game
    base = os.path.basename(wanted)
    if not base:
        return None
    hits = [g for g in games if os.path.basename(normalize_path(g.path)) == base]
    return hits[0] if len(hits) == 1 else None


# ----------------------------------------------------------------------
# Windows: window enumeration
# ----------------------------------------------------------------------

if sys.platform == "win32":  # pragma: no cover - platform specific
    import ctypes
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SW_RESTORE = 9
    _SW_SHOW = 5

    def _win_dlls() -> tuple[Any, Any]:
        user32: Any = ctypes.WinDLL("user32", use_last_error=True)
        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
        return user32, kernel32

    def _configure_user32(user32: Any) -> None:
        """Declare the prototypes once, so HWND stays a pointer-sized value."""
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]

    def _configure_kernel32(kernel32: Any) -> None:
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _process_exe(user32: Any, kernel32: Any, pid: int) -> str:
        """Full executable path for ``pid`` (empty when access is denied)."""
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)
            ):
                return ""
            return str(buffer.value)
        finally:
            kernel32.CloseHandle(handle)

    def _window_title(user32: Any, hwnd: int) -> str:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        copied = user32.GetWindowTextW(hwnd, buffer, length + 1)
        if copied <= 0:
            return ""
        return str(buffer.value).strip()

    def _window_size(user32: Any, hwnd: int) -> tuple[int, int]:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return 0, 0
        return int(rect.right - rect.left), int(rect.bottom - rect.top)

    def _enumerate_windows() -> list[GameWindow]:
        from .luna_probe import is_luna_process

        user32, kernel32 = _win_dlls()
        _configure_user32(user32)
        _configure_kernel32(kernel32)

        own_pids = {os.getpid()}
        found: dict[str, GameWindow] = {}
        best_area: dict[str, int] = {}

        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect(hwnd: int, _param: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _window_title(user32, hwnd)
            if not title:
                return True
            width, height = _window_size(user32, hwnd)
            if width < _MIN_WINDOW_WIDTH or height < _MIN_WINDOW_HEIGHT:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value or pid.value in own_pids:
                return True
            exe = _process_exe(user32, kernel32, pid.value)
            if not exe:
                return True
            name = os.path.basename(exe)
            if name.casefold() in _SYSTEM_EXES or is_luna_process(name):
                return True
            key = normalize_path(exe)
            area = width * height
            if key not in best_area or area > best_area[key]:
                best_area[key] = area
                found[key] = GameWindow(
                    pid=int(pid.value), exe=exe, name=name, title=title
                )
            return True

        try:
            user32.EnumWindows(callback_type(collect), 0)
        except Exception:
            log.debug("window enumeration failed (swallowed)", exc_info=True)
            return []
        return sorted(found.values(), key=lambda w: w.title.casefold())[:_MAX_WINDOWS]

    def _luna_window_handles() -> list[int]:
        """Visible titled top-level windows owned by a Luna executable.

        Sorted by area so the main window wins over tooltips and helpers.
        """
        from .luna_probe import is_luna_process

        user32, kernel32 = _win_dlls()
        _configure_user32(user32)
        _configure_kernel32(kernel32)

        found: list[tuple[int, int]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect(hwnd: int, _param: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or not _window_title(user32, hwnd):
                return True
            width, height = _window_size(user32, hwnd)
            if width < _MIN_WINDOW_WIDTH or height < _MIN_WINDOW_HEIGHT:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            exe = _process_exe(user32, kernel32, pid.value)
            if exe and is_luna_process(os.path.basename(exe)):
                found.append((width * height, int(hwnd)))
            return True

        try:
            user32.EnumWindows(callback_type(collect), 0)
        except Exception:
            log.debug("luna window scan failed (swallowed)", exc_info=True)
            return []
        return [hwnd for _area, hwnd in sorted(found, reverse=True)]

    def focus_luna_window() -> dict[str, bool]:
        """Bring Luna's main window forward. Best effort (Windows only)."""
        handles = _luna_window_handles()
        if not handles:
            return {"found": False, "raised": False}
        user32: Any = ctypes.WinDLL("user32", use_last_error=True)
        _configure_user32(user32)
        hwnd = handles[0]
        raised = False
        try:
            user32.ShowWindow(hwnd, _SW_RESTORE)
            raised = bool(user32.SetForegroundWindow(hwnd))
            if not raised:
                user32.ShowWindow(hwnd, _SW_SHOW)
                raised = bool(user32.SetForegroundWindow(hwnd))
        except Exception:
            log.debug("could not raise Luna window (swallowed)", exc_info=True)
        return {"found": True, "raised": raised}

else:

    def _enumerate_windows() -> list[GameWindow]:
        return []

    def focus_luna_window() -> dict[str, bool]:
        return {"found": False, "raised": False}


def list_game_windows() -> list[dict[str, Any]]:
    """Visible windows that plausibly belong to a game (empty when unsupported)."""
    return [window.as_dict() for window in _enumerate_windows()]
