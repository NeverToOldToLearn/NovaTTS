"""Auto-forward must never inject a Space into an unrelated window.

Regression: with an empty target, _find_window used to fall back to the
foreground window, so `fg == hwnd` was always true and a Space was sent to
whatever app the player was using when a TTS line finished.
"""

from __future__ import annotations

import novatts.auto_forward as af_mod
from novatts.auto_forward import AutoForward, VK_SPACE


class FakeUser32:
    def __init__(self, titles: list[tuple[int, str]], foreground: int) -> None:
        self.titles = dict(titles)
        self.foreground = foreground
        self.sent: list[tuple[int, int]] = []

    def GetForegroundWindow(self) -> int:
        return self.foreground

    def keybd_event(self, vk: int, scan: int, flags: int, extra: int) -> None:
        self.sent.append((vk, flags))

    def IsWindowVisible(self, hwnd: int) -> bool:
        return True

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        return len(self.titles.get(hwnd, ""))

    def GetWindowTextW(self, hwnd: int, buf: object, max_count: int) -> int:
        text = self.titles.get(hwnd, "")
        buf.value = text  # type: ignore[attr-defined]
        return len(text)

    def EnumWindows(self, callback: object, lparam: int) -> int:
        for hwnd in self.titles:
            if not callback(hwnd, lparam):  # type: ignore[operator]
                return 0
        return 1


def _patch_win32(monkeypatch, fake: FakeUser32) -> None:
    monkeypatch.setattr(af_mod, "_IS_WINDOWS", True)
    monkeypatch.setattr(af_mod, "_USER32", fake)
    monkeypatch.setattr(af_mod.time, "sleep", lambda _: None)


def test_empty_target_never_sends_space(monkeypatch) -> None:
    fake = FakeUser32([(123, "Some Other App")], foreground=123)
    _patch_win32(monkeypatch, fake)
    af = AutoForward(target="")

    af._advance_win32()

    assert fake.sent == []


def test_space_only_when_target_is_foreground(monkeypatch) -> None:
    fake = FakeUser32(
        [(10, "Waifu Academy"), (20, "NovaTTS")], foreground=20
    )
    _patch_win32(monkeypatch, fake)
    af = AutoForward(target="waifu academy")

    af._advance_win32()
    assert fake.sent == []

    fake.foreground = 10
    af._advance_win32()
    assert fake.sent == [(VK_SPACE, 0), (VK_SPACE, 0x0002)]


def test_empty_target_test_advance_reports_missing_target(monkeypatch) -> None:
    fake = FakeUser32([(123, "Some Other App")], foreground=123)
    _patch_win32(monkeypatch, fake)
    af = AutoForward(target="")

    result = af.test_advance()

    assert result["ok"] is False
    assert fake.sent == []
