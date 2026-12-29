"""Tests for per-game folder links and the RenPy helper mod."""

import json
from pathlib import Path

from novatts import game_link
from novatts.game_link import (
    HELPER_FILENAME,
    HELPER_MARKER,
    find_game_root,
    helper_status,
    install_helper,
    is_renpy_root,
    resolve_link_folder,
)
from novatts.games import GameManager


def _game_root(tmp_path: Path, name: str = "SomeGame") -> Path:
    root = tmp_path / name
    (root / "game").mkdir(parents=True)
    # A packaged RenPy game keeps compiled scripts in game/.
    (root / "game" / "script.rpyc").write_bytes(b"")
    return root


def _manager(tmp_path: Path, monkeypatch=None) -> GameManager:
    from novatts import config as _config

    data = tmp_path / "data"
    (data / "games").mkdir(parents=True)
    monkeypatch.setattr(_config.settings, "games_dir", data / "games")
    monkeypatch.setattr(_config.settings, "speakers_file", data / "speakers.json")
    monkeypatch.setattr(_config.settings, "cache_dir", data / "cache")
    return GameManager()


def test_find_game_root_accepts_root_and_gamedir(tmp_path):
    root = _game_root(tmp_path)
    assert find_game_root(root) == root.resolve()
    assert find_game_root(root / "game") == root.resolve()
    assert find_game_root(tmp_path / "nope") is None
    plain = tmp_path / "plain"
    plain.mkdir()
    assert find_game_root(plain) is None


def test_renpy_detection_needs_real_scripts(tmp_path):
    root = _game_root(tmp_path)
    assert is_renpy_root(root) is True
    other = tmp_path / "UnityGame"
    (other / "game").mkdir(parents=True)  # engines other than RenPy use this name too
    assert is_renpy_root(other) is False


def test_resolve_link_folder_accepts_any_engine(tmp_path):
    root = _game_root(tmp_path)
    assert resolve_link_folder(root) == root.resolve()
    assert resolve_link_folder(root / "game") == root.resolve()

    unity = tmp_path / "WR"
    unity.mkdir()
    assert resolve_link_folder(unity) == unity.resolve()
    assert resolve_link_folder(tmp_path / "nope") is None


def test_install_helper_fresh_and_idempotent(tmp_path):
    root = _game_root(tmp_path)
    assert helper_status(root) == "missing"
    assert install_helper(root) == "current"
    target = root / "game" / HELPER_FILENAME
    assert HELPER_MARKER in target.read_text(encoding="utf-8")
    assert helper_status(root) == "current"
    assert install_helper(root) == "current"


def test_install_helper_never_overwrites_foreign(tmp_path):
    root = _game_root(tmp_path)
    target = root / "game" / HELPER_FILENAME
    target.write_text("A totally different mod.\n", encoding="utf-8")
    assert helper_status(root) == "foreign"
    assert install_helper(root) == "foreign"
    assert target.read_text(encoding="utf-8") == "A totally different mod.\n"


def test_install_helper_upgrades_outdated(tmp_path):
    root = _game_root(tmp_path)
    target = root / "game" / HELPER_FILENAME
    target.write_text(f"{HELPER_MARKER} v0 -- managed\ninit python:\n    pass\n", encoding="utf-8")
    assert helper_status(root) == "outdated"
    assert install_helper(root) == "current"


def test_snippet_enables_clipboard_and_hides_banner():
    src = game_link.helper_source()
    assert f"v{game_link.HELPER_VERSION} " in src
    assert '_preferences.self_voicing = "clipboard"' in src
    assert 'renpy.hide_screen("_self_voicing")' in src
    assert "renpy.character.ADVCharacter.do_display = _novatts_do_display" in src
    assert "config.tts_function = _novatts_tts_function" in src
    assert "\r" not in src


def _run_helper_body(src: str, ns: dict) -> None:
    import textwrap

    lines = src.splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("init "))
    body = textwrap.dedent("\n".join(lines[header + 1 :]))
    compile(body, "<novatts_helper>", "exec")
    exec(body, ns)  # noqa: S102 - fixture renders our own managed snippet


def _helper_fixtures(strict_74_config: bool = False):
    import re
    from types import SimpleNamespace

    clipboard = []
    displayed = []
    prefs = SimpleNamespace(self_voicing=False)
    shown = []

    class ADVCharacter:
        def do_display(self, who, what, **display_args):
            shown.append((who, what))
            return "displayed"

    class Config:
        def __init__(self):
            object.__setattr__(self, "interact_callbacks", [])
            object.__setattr__(self, "tts_function", None)

        def __setattr__(self, name, value):
            if strict_74_config and name not in ("interact_callbacks", "tts_function"):
                raise Exception("config.%s is not a known configuration variable." % (name))
            object.__setattr__(self, name, value)

    config = Config()
    renpy = SimpleNamespace(
        game=SimpleNamespace(preferences=prefs),  # Ren'Py binds store._preferences to this object
        character=SimpleNamespace(ADVCharacter=ADVCharacter),
        substitutions=SimpleNamespace(substitute=lambda s: (s.replace("[name]", "Rick"), 0)),
        text=SimpleNamespace(extras=SimpleNamespace(filter_alt_text=lambda s: re.sub(r"\{[^}]*\}", "", s))),
        display=SimpleNamespace(
            tts=SimpleNamespace(default_tts_function=lambda s: clipboard.append(s.strip())),
        ),
        hide_screen=lambda name: None,
    )
    ns = {"renpy": renpy, "config": config, "_preferences": prefs}
    return ns, clipboard, shown


def test_helper_writes_dialogue_only_at_display_time_and_ignores_focus():
    ns, clipboard, shown = _helper_fixtures()
    _run_helper_body(game_link.helper_source(), ns)
    config, renpy = ns["config"], ns["renpy"]
    prefs = ns["_preferences"]

    assert prefs.self_voicing == "clipboard"

    char = renpy.character.ADVCharacter()
    # Dialogue is written when the line is displayed, not after the interaction.
    assert char.do_display("Rick", "Sorry.", interact=True) == "displayed"
    assert shown == [("Rick", "Sorry.")]
    assert clipboard == ["Rick: Sorry."]

    # A redisplay of the same line (CTC / rollback) must not speak it twice.
    char.do_display("Rick", "Sorry.", interact=True)
    assert clipboard == ["Rick: Sorry."]

    char.do_display(None, "{i}Hello [name]{/i}", interact=True)
    assert clipboard == ["Rick: Sorry.", "Hello Rick"]

    # Ren'Py's focus-driven route ("Save", "Exit", ...) must not clobber dialogue.
    config.tts_function("Save")
    config.tts_function("Exit")
    assert len(clipboard) == 2

    # Turning self-voicing off stops clipboard writes; native tts takes over.
    renpy.game.preferences.self_voicing = False
    char.do_display("Rick", "Another line.", interact=True)
    assert len(clipboard) == 2
    config.tts_function("Save")
    assert clipboard[-1] == "Save"


def test_helper_is_compatible_with_renpy_74_config_store():
    ns, clipboard, shown = _helper_fixtures(strict_74_config=True)
    _run_helper_body(game_link.helper_source(), ns)

    assert ns["_preferences"].self_voicing == "clipboard"
    ns["renpy"].character.ADVCharacter().do_display("Rick", "Sorry.", interact=True)
    assert clipboard == ["Rick: Sorry."]
    assert shown == [("Rick", "Sorry.")]


def test_set_link_installs_and_migrates(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    gm.ensure_game("My Game")
    legacy = tmp_path / "data" / "games" / "My_Game" / "speakers.json"
    assert legacy.exists()
    root = _game_root(tmp_path)
    result = gm.set_link("My Game", str(root))
    assert result["game"] == "My_Game"
    assert result["folder"] == str(root.resolve())
    assert result["renpy"] is True
    assert result["helper"] == "current"
    assert result["migrated"] is True
    assert not legacy.exists()
    assert gm.speakers_path("My Game") == root.resolve() / "novatts" / "speakers.json"
    assert gm.links() == {"My_Game": str(root.resolve())}


def test_set_link_keeps_existing_target_speakers(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    gm.ensure_game("My Game")
    root = _game_root(tmp_path)
    target = root.resolve() / "novatts" / "speakers.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"versions": 1, "speakers": {}}), encoding="utf-8")
    result = gm.set_link("My Game", str(root))
    assert result["migrated"] is False
    assert gm.speakers_path("My Game") == target


def test_set_link_rejects_missing_folder(tmp_path, monkeypatch):
    import pytest

    gm = _manager(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="Not an existing folder"):
        gm.set_link("My Game", str(tmp_path / "missing"))


def test_set_link_accepts_luna_game_without_game_subdir(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    gm.ensure_game("WR RE")
    legacy = tmp_path / "data" / "games" / "WR_RE" / "speakers.json"
    root = tmp_path / "WR RE v1.1.0 windows" / "WR"
    root.mkdir(parents=True)

    result = gm.set_link("WR RE", str(root))

    assert result["renpy"] is False
    assert result["helper"] == "not_renpy"
    assert result["helper_file"] == ""
    assert result["migrated"] is True
    assert not legacy.exists()
    assert result["speakers"] == str(root.resolve() / "novatts" / "speakers.json")
    assert (root / "novatts" / "speakers.json").exists()
    assert not (root / "game" / HELPER_FILENAME).exists()
    assert gm.links() == {"WR_RE": str(root.resolve())}
    assert gm.speakers_path("WR RE") == root.resolve() / "novatts" / "speakers.json"


def test_set_link_skips_helper_for_non_renpy_game_subdir(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    root = tmp_path / "UnityGame"
    (root / "game").mkdir(parents=True)  # asset folder, not RenPy

    result = gm.set_link("UnityGame", str(root))

    assert result["folder"] == str(root.resolve())
    assert result["renpy"] is False
    assert result["helper"] == "not_renpy"
    assert not (root / "game" / HELPER_FILENAME).exists()


def test_unlink_falls_back_to_legacy(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    root = _game_root(tmp_path)
    gm.set_link("My Game", str(root))
    assert gm.remove_link("My Game") == "My_Game"
    assert gm.links() == {}
    assert gm.speakers_path("My Game") == tmp_path / "data" / "games" / "My_Game" / "speakers.json"


def test_prunes_dead_links(tmp_path, monkeypatch):
    gm = _manager(tmp_path, monkeypatch)
    root = _game_root(tmp_path)
    gm.set_link("My Game", str(root))
    import shutil

    shutil.rmtree(root)
    assert gm.links() == {}
    assert gm.speakers_path("My Game") == tmp_path / "data" / "games" / "My_Game" / "speakers.json"
