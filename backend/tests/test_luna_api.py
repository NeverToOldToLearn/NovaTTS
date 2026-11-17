"""HTTP surface for the Luna hook.

Uses a stub runtime so no listener thread, websocket or model is started. The
process probe is monkeypatched: these tests must pass on a machine without
LunaTranslator installed.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from novatts import luna_probe
from novatts import main as main_mod
from novatts.adapters.luna import LunaAdapter
from novatts.config import settings
from novatts.main import NovaApp, app

TAGGED = "<WordWrap>\n<\\c[2]Man>\\c[0]Tch! If I ever see you again..."


class _Registry:
    def names(self) -> list[str]:
        return ["Man"]


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    seen: list[object] = []
    runtime = NovaApp.__new__(NovaApp)
    runtime.luna = LunaAdapter(on_dialogue=seen.append)  # type: ignore[arg-type]
    runtime.registry = _Registry()  # type: ignore[assignment]
    monkeypatch.setattr(main_mod, "_runtime", runtime)
    monkeypatch.setattr(settings, "hook_mode", "both", raising=False)
    monkeypatch.setattr(settings, "luna_ws_url", luna_probe.DEFAULT_WS_URL, raising=False)
    monkeypatch.setattr(settings, "luna_exe", "", raising=False)
    monkeypatch.setattr(
        luna_probe,
        "probe_luna",
        lambda url="", timeout=0.4: {
            "url": url,
            "host": "127.0.0.1",
            "port": 2333,
            "server_up": False,
            "process_running": False,
            "processes": [],
        },
    )
    return TestClient(app)


def test_luna_status_reports_mode_and_hint(client: TestClient):
    data = client.get("/luna/status").json()

    assert data["available"] is True
    assert data["mode"] == "both"
    assert (data["host"], data["port"]) == ("127.0.0.1", 2333)
    assert data["adapter_running"] is False
    assert data["server_up"] is False
    assert data["process_running"] is False
    assert "LunaTranslator is not running" in data["hint"]


def test_hook_names_lists_seen_speakers(client: TestClient, monkeypatch):
    runtime = main_mod._runtime
    assert runtime is not None
    runtime.luna._handle_frame(TAGGED)  # type: ignore[union-attr]

    data = client.get("/hook/names").json()

    assert data["names"][0]["name"] == "Man"
    assert data["names"][0]["registered"] is True
    assert data["names"][0]["count"] == 1


def test_launch_without_configured_executable_is_a_clear_400(client: TestClient):
    res = client.post("/luna/launch")

    assert res.status_code == 400
    assert "executable" in res.json()["detail"]


def test_launch_refuses_when_luna_already_runs(client: TestClient, monkeypatch):
    monkeypatch.setattr(
        luna_probe,
        "probe_luna",
        lambda url="", timeout=0.4: {
            "url": url,
            "host": "127.0.0.1",
            "port": 2333,
            "server_up": True,
            "process_running": True,
            "processes": ["LunaTranslator.exe"],
        },
    )

    data = client.post("/luna/launch").json()

    assert data["status"] == "already_running"
    assert "LunaTranslator.exe" in data["message"]


# ----------------------------------------------------------------------
# Level 2: game discovery and start-with-game
# ----------------------------------------------------------------------


def _fake_luna_install(tmp_path, monkeypatch, game_path: str) -> None:
    """Configure settings.luna_exe and a game list in a temp folder."""
    import json

    exe = tmp_path / "LunaTranslator.exe"
    exe.write_bytes(b"")
    config = tmp_path / "userconfig"
    config.mkdir()
    (config / "savegamedata_5.3.1.json").write_text(
        json.dumps(
            [
                ["uid-1"],
                {"uid-1": {"gamepath": game_path, "title": "My Game"}},
                [None, 1],
                {},
                {},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "luna_exe", str(exe), raising=False)


def test_games_route_separates_running_windows_from_lunas_list(
    client: TestClient, tmp_path, monkeypatch
):
    game_exe = str(tmp_path / "games" / "game.exe")
    _fake_luna_install(tmp_path, monkeypatch, game_exe)
    monkeypatch.setattr(
        main_mod.luna_games,
        "list_game_windows",
        lambda: [
            {
                "pid": 4242,
                "exe": game_exe,
                "name": "game.exe",
                "title": "My Game",
            }
        ],
    )

    data = client.get("/luna/games").json()

    assert data["can_start_game"] is True
    assert data["games"] == [
        {"uid": "uid-1", "title": "My Game", "path": game_exe, "running": True}
    ]
    window = data["windows"][0]
    assert window["known"] is True
    assert window["uid"] == "uid-1"
    assert window["luna_title"] == "My Game"
    assert data["other_windows"] == []


def test_games_route_separates_unmatched_windows(client: TestClient, tmp_path, monkeypatch):
    game_exe = str(tmp_path / "known" / "game.exe")
    _fake_luna_install(tmp_path, monkeypatch, game_exe)
    windows = [
        {"pid": 1, "exe": game_exe, "name": "game.exe", "title": "My Game"},
        {
            "pid": 2,
            "exe": str(tmp_path / "other" / "tool.exe"),
            "name": "tool.exe",
            "title": "Some Tool",
        },
    ]
    monkeypatch.setattr(main_mod.luna_games, "list_game_windows", lambda: windows)

    data = client.get("/luna/games").json()

    assert [w["title"] for w in data["windows"]] == ["My Game"]
    assert [w["title"] for w in data["other_windows"]] == ["Some Tool"]


def test_games_route_without_executable_explains_what_to_do(client: TestClient):
    data = client.get("/luna/games").json()

    assert data["can_launch"] is False
    assert data["can_start_game"] is False
    assert "Settings" in data["hint"]


def test_start_game_rejects_unknown_uid(client: TestClient, tmp_path, monkeypatch):
    _fake_luna_install(tmp_path, monkeypatch, str(tmp_path / "game.exe"))

    res = client.post("/luna/start-game", json={"uid": "nope"})

    assert res.status_code == 400
    assert "Unknown Luna game id" in res.json()["detail"]


def test_start_game_refuses_while_luna_runs(client: TestClient, tmp_path, monkeypatch):
    _fake_luna_install(tmp_path, monkeypatch, str(tmp_path / "game.exe"))
    monkeypatch.setattr(
        luna_probe,
        "probe_luna",
        lambda url="", timeout=0.4: {
            "url": url,
            "host": "127.0.0.1",
            "port": 2333,
            "server_up": True,
            "process_running": True,
            "processes": ["LunaTranslator.exe"],
        },
    )
    called: list[list[str]] = []
    monkeypatch.setattr(
        main_mod.subprocess, "Popen", lambda *a, **k: called.append(list(a[0]))
    )

    data = client.post("/luna/start-game", json={"uid": "uid-1"}).json()

    assert data["status"] == "already_running"
    assert called == []


def test_start_game_refuses_while_the_game_runs(client: TestClient, tmp_path, monkeypatch):
    game_exe = str(tmp_path / "game.exe")
    _fake_luna_install(tmp_path, monkeypatch, game_exe)
    monkeypatch.setattr(
        main_mod.luna_games,
        "list_game_windows",
        lambda: [{"pid": 1, "exe": game_exe, "name": "game.exe", "title": "My Game"}],
    )
    called: list[list[str]] = []
    monkeypatch.setattr(
        main_mod.subprocess, "Popen", lambda *a, **k: called.append(list(a[0]))
    )

    data = client.post("/luna/start-game", json={"uid": "uid-1"}).json()

    assert data["status"] == "game_running"
    assert "cannot attach to a running game" in data["message"]
    assert called == []


def test_start_game_passes_lunas_own_exec_argument(client: TestClient, tmp_path, monkeypatch):
    game_exe = str(tmp_path / "game.exe")
    _fake_luna_install(tmp_path, monkeypatch, game_exe)
    monkeypatch.setattr(main_mod.luna_games, "list_game_windows", lambda: [])
    called: list[list[str]] = []
    monkeypatch.setattr(
        main_mod.subprocess, "Popen", lambda *a, **k: called.append(list(a[0]))
    )

    data = client.post("/luna/start-game", json={"uid": "uid-1"}).json()

    assert data["status"] == "launched"
    assert called and called[0][-2:] == ["--Exec", "uid-1"]


def test_focus_reports_when_luna_is_not_running(client: TestClient):
    data = client.post("/luna/focus").json()

    assert data["status"] == "not_running"
    assert "not running" in data["message"]


def test_focus_reports_a_raised_window(client: TestClient, monkeypatch):
    monkeypatch.setattr(
        luna_probe,
        "probe_luna",
        lambda url="", timeout=0.4: {
            "url": url,
            "host": "127.0.0.1",
            "port": 2333,
            "server_up": False,
            "process_running": True,
            "processes": ["LunaTranslator.exe"],
        },
    )
    monkeypatch.setattr(
        main_mod.luna_games,
        "focus_luna_window",
        lambda: {"found": True, "raised": True},
    )

    data = client.post("/luna/focus").json()

    assert data["status"] == "focused"
    assert data["processes"] == ["LunaTranslator.exe"]
