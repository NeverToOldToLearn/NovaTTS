"""Read-only helpers around LunaTranslator's game list.

These tests build a fake Luna install in a temporary folder. No Luna binary,
game or window is required and nothing outside the temp folder is touched.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from novatts import luna_games


def _write_store(folder: Path, name: str, payload: object) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_text(json.dumps(payload), encoding="utf-8")
    return target


def _fake_luna(tmp_path: Path) -> Path:
    exe = tmp_path / "LunaTranslator.exe"
    exe.write_bytes(b"")
    return exe


def test_read_game_store_uses_current_layout(tmp_path: Path):
    exe = _fake_luna(tmp_path)
    game = str(tmp_path / "games" / "My Game" / "game.exe")
    store_file = _write_store(
        tmp_path / "userconfig",
        "savegamedata_5.3.1.json",
        [["uid-1"], {"uid-1": {"gamepath": game, "title": "My Game"}}, [None, 1], {}, {}],
    )

    store = luna_games.read_game_store(str(exe))

    assert store["error"] == ""
    assert Path(store["file"]).resolve() == store_file.resolve()
    assert [g.uid for g in store["games"]] == ["uid-1"]
    assert store["games"][0].title == "My Game"
    assert store["games"][0].path == game


def test_read_game_store_prefers_newer_version_file(tmp_path: Path):
    exe = _fake_luna(tmp_path)
    config = tmp_path / "userconfig"
    _write_store(config, "savegamedata_4.9.9.json", [[], {"old": {"gamepath": "C:/old.exe"}}])
    _write_store(config, "savegamedata_5.3.1.json", [[], {"new": {"gamepath": "C:/new.exe"}}])

    store = luna_games.read_game_store(str(exe))

    assert [g.uid for g in store["games"]] == ["new"]


def test_read_game_store_falls_back_to_legacy_file(tmp_path: Path):
    exe = _fake_luna(tmp_path)
    _write_store(
        tmp_path / "userconfig",
        "savehook_new_1.39.4.json",
        [[], {"legacy": {"gamepath": "C:/legacy.exe"}}],
    )

    store = luna_games.read_game_store(str(exe))

    assert [g.uid for g in store["games"]] == ["legacy"]


def test_old_path_keyed_layout_is_accepted():
    games = luna_games._parse_store(
        [["C:/games/a.exe"], {"C:/games/a.exe": {"title": "A"}}]
    )

    assert [(g.uid, g.path) for g in games] == [("C:/games/a.exe", "C:/games/a.exe")]


def test_entries_without_a_path_are_skipped():
    games = luna_games._parse_store(
        [["a", "b"], {"a": {"gamepath": "", "launchpath": ""}, "b": {"gamepath": "C:/b.exe"}}]
    )

    assert [g.uid for g in games] == ["b"]


def test_read_game_store_without_executable_is_empty(tmp_path: Path):
    assert luna_games.read_game_store("") == {
        "config_dir": "",
        "file": "",
        "error": "",
        "games": [],
    }


def test_read_game_store_reports_missing_list(tmp_path: Path):
    exe = _fake_luna(tmp_path)

    store = luna_games.read_game_store(str(exe))

    assert store["games"] == []
    assert "savegamedata_" in store["error"]


def test_read_game_store_skips_broken_json(tmp_path: Path):
    exe = _fake_luna(tmp_path)
    config = tmp_path / "userconfig"
    config.mkdir()
    (config / "savegamedata_5.3.1.json").write_text("{not json", encoding="utf-8")
    _write_store(config, "savegamedata_5.3.0.json", [[], {"ok": {"gamepath": "C:/ok.exe"}}])

    store = luna_games.read_game_store(str(exe))

    assert [g.uid for g in store["games"]] == ["ok"]


def test_match_game_exact_path_ignores_separators(tmp_path: Path):
    game = luna_games.LunaGame("uid", "Game", str(tmp_path / "game.exe"))

    assert luna_games.match_game([game], str(tmp_path / "game.exe") + os.sep) is game
    assert luna_games.match_game([game], "") is None


def test_match_game_falls_back_to_unique_file_name(tmp_path: Path):
    game = luna_games.LunaGame("uid", "Game", str(tmp_path / "old" / "game.exe"))

    assert luna_games.match_game([game], str(tmp_path / "new" / "game.exe")) is game


def test_match_game_does_not_guess_ambiguous_names(tmp_path: Path):
    games = [
        luna_games.LunaGame("a", "A", str(tmp_path / "a" / "game.exe")),
        luna_games.LunaGame("b", "B", str(tmp_path / "b" / "game.exe")),
    ]

    assert luna_games.match_game(games, str(tmp_path / "c" / "game.exe")) is None


def test_game_window_helpers_degrade_without_windows():
    windows = luna_games.list_game_windows()

    assert isinstance(windows, list)
    if sys.platform != "win32":
        assert windows == []
        assert luna_games.focus_luna_window() == {"found": False, "raised": False}
