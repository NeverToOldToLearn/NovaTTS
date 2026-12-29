"""Per-game folder links and the RenPy helper mod.

One conscious moment per game: the user points NovaTTS at a game folder.
That single link then covers two things:

- The helper mod (``game/novatts_helper.rpy``, URM-style distribution: one
  file dropped into a Ren'Py game's ``game`` directory) enables clipboard
  voicing, writes *only* spoken dialogue to the clipboard (so mouse/keyboard
  focus on buttons and HUD text can never overwrite a line), and hides
  Ren'Py's native "Clipboard voicing enabled" banner every interaction. The
  banner text is Ren'Py's own, not the game's, and the user already chose
  NovaTTS for TTS. Non-Ren'Py games (Luna hooks Unity, Godot, RPG Maker, ...)
  get no .rpy file; they only need the data folder below.
- The game's ``speakers.json`` moves into ``<game-root>/novatts/`` so it is
  deleted *with* the game instead of orphaning in our data dir. This is the
  part that matters for Luna games too: speaker settings survive a restart.

Only files carrying our marker are ever overwritten; a foreign file with
the same name is left alone and reported.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)

HELPER_VERSION = 4
HELPER_FILENAME = "novatts_helper.rpy"
HELPER_MARKER = "# NovaTTS helper"
HELPER_SPEAKERS_SUBDIR = "novatts"
HELPER_SPEAKERS_FILE = "speakers.json"

HELPER_TEMPLATE = """\
# NovaTTS helper v{version} -- managed by NovaTTS, safe to overwrite on reinstall.
# - Enables Ren'Py clipboard self-voicing (the same mode as Shift+C).
# - Copies ONLY spoken dialogue ("Name: line", or plain narration) to the
#   clipboard at the moment each line is displayed, by wrapping Ren'Py's
#   ADVCharacter.do_display. Mouse/keyboard focus and HUD text on the say
#   screen can never overwrite the dialogue line, and Ren'Py 7.4 (which adds
#   history entries only after the interaction) has no one-line lag.
# - Silences Ren'Py's focus-driven clipboard writes while in clipboard mode,
#   so hovering "Save" / "Exit" no longer clobbers the current line.
# - Hides Ren'Py's native "Clipboard voicing enabled" banner every
#   interaction, so it never covers game UI.
init 1600 python:
    import re

    _novatts_last_line = ""

    def _novatts_clean(text):
        try:
            text = renpy.substitutions.substitute(text)[0]
        except Exception:
            pass
        text = re.sub(r"\\{{alt=[^}}]*\\}}", "", text)
        try:
            text = renpy.text.extras.filter_alt_text(text)
        except Exception:
            text = re.sub(r"\\{{[^}}]*\\}}", "", text)
        return " ".join(text.split()).strip()

    def _novatts_write_dialogue(who, what):
        global _novatts_last_line
        if renpy.game.preferences.self_voicing != "clipboard":
            return
        text = _novatts_clean(what or "")
        if not text:
            return
        if not isinstance(who, str):
            who = None
        line = "{{}}: {{}}".format(who, text) if who else text
        if line == _novatts_last_line:
            return
        _novatts_last_line = line
        # Same clipboard writer Ren'Py uses in clipboard self-voicing mode.
        renpy.display.tts.default_tts_function(line)

    def _novatts_tts_function(text):
        # Ren'Py's focus/displayable route would otherwise copy whichever
        # button is focused ("Save", "Exit", ...) over the dialogue line.
        if renpy.game.preferences.self_voicing == "clipboard":
            return
        renpy.display.tts.default_tts_function(text)

    _novatts_original_do_display = renpy.character.ADVCharacter.do_display

    def _novatts_do_display(self, who, what, **display_args):
        _novatts_write_dialogue(who, what)
        return _novatts_original_do_display(self, who, what, **display_args)

    _preferences.self_voicing = "clipboard"
    config.tts_function = _novatts_tts_function
    renpy.character.ADVCharacter.do_display = _novatts_do_display
    config.interact_callbacks.append(lambda: renpy.hide_screen("_self_voicing"))
"""


def helper_source(*, version: int = HELPER_VERSION) -> str:
    """Render the snippet (LF endings; RenPy accepts them on all platforms)."""
    return HELPER_TEMPLATE.format(version=version).replace("\r\n", "\n").replace("\r", "\n")


def find_game_root(folder: str | Path) -> Path | None:
    """Resolve a user-picked folder to a RenPy game root, or None.

    Accepts the root (containing ``game/``) or the ``game/`` dir itself.
    Kept for RenPy-only callers; use :func:`resolve_link_folder` when the
    folder may belong to any engine.
    """
    p = Path(folder).expanduser()
    if not p.is_dir():
        return None
    if (p / "game").is_dir():
        return p.resolve()
    if p.name.lower() == "game" and p.parent.is_dir():
        return p.parent.resolve()
    return None


def is_renpy_root(folder: str | Path) -> bool:
    """Whether a folder really is a RenPy game root.

    A plain ``game/`` subdir is not enough: Unity and other engines use that
    name too. Packaged RenPy games always keep ``.rpy``/``.rpyc`` scripts or
    a cache in it; source builds have librenpy under ``lib/``.
    """
    p = Path(folder)
    game_dir = p / "game"
    if not game_dir.is_dir():
        return False
    if any(game_dir.glob("*.rpy")) or any(game_dir.glob("*.rpyc")):
        return True
    if (game_dir / "cache").is_dir():
        return True
    return any((p / "lib").glob("*/librenpy*"))


def resolve_link_folder(folder: str | Path) -> Path | None:
    """Resolve a picked folder for *any* game engine, or None if missing.

    RenPy's ``game/`` dir still maps to its parent root. Every other existing
    folder is used as-is, so a Unity/Godot/Luna game can keep its speakers
    beside the game instead of being rejected for lacking ``game/``.
    """
    p = Path(folder).expanduser()
    if not p.is_dir():
        return None
    if is_renpy_root(p):
        return p.resolve()
    if p.name.lower() == "game" and is_renpy_root(p.parent):
        return p.parent.resolve()
    return p.resolve()


def helper_path(root: str | Path) -> Path:
    return Path(root) / "game" / HELPER_FILENAME


def speakers_path_for(root: str | Path) -> Path:
    return Path(root) / HELPER_SPEAKERS_SUBDIR / HELPER_SPEAKERS_FILE


def helper_status(root: str | Path) -> str:
    """One of: current, outdated, missing, foreign, unwritable."""
    target = helper_path(root)
    if not target.exists():
        return "missing"
    try:
        content = target.read_text(encoding="utf-8")
    except OSError:
        return "unwritable"
    if HELPER_MARKER not in content:
        return "foreign"
    if f"v{HELPER_VERSION} " in content or f"v{HELPER_VERSION}\n" in content:
        return "current"
    return "outdated"


def install_helper(root: str | Path) -> str:
    """Write the snippet unless a foreign file blocks the name.

    Returns the resulting status (see :func:`helper_status`). Never
    overwrites a file without our marker.
    """
    status = helper_status(root)
    if status in ("current", "foreign", "unwritable"):
        return status
    target = helper_path(root)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(helper_source(), encoding="utf-8")
    except OSError as exc:
        log.warning("Helper install failed for %s: %s", target, exc)
        return "unwritable"
    log.info("Helper %s installed in %s", HELPER_FILENAME, target.parent)
    return "current"
