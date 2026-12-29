# Ren'Py clipboard helper (`novatts_helper.rpy`)

NovaTTS does not hook into Ren'Py's process. For Ren'Py games it relies on a
single managed file, `game/novatts_helper.rpy`, installed when the user links a
game folder (`backend/novatts/game_link.py`). That file is MIT-licensed like the
rest of NovaTTS; it only uses Ren'Py's public Python API.

## Why the helper exists

Ren'Py's clipboard self-voicing mode (`_preferences.self_voicing = "clipboard"`,
the same mode as `Shift+C`) copies the text of the **focused displayable** when
one is focused (buttons like "Save" or "Exit"), and only falls back to
unfocused on-screen text — the say screen — when nothing has focus
(`renpy/display/focus.py:233-266`, `renpy/display/tts.py:385-451`,
`renpy/display/displayable.py:611-667`).

Helper v1 only enabled that preference. On games with a persistent quickmenu or
other focusable widgets, hovering or keyboard focus therefore overwrote the
clipboard with UI labels instead of dialogue. Removing a HUD text displayable
(such as a Playtime clock) does not fix this: it only removes one of the
unfocused text displayables that Ren'Py used to copy.

## What v4 does

`init 1600 python:` (late priority, after URM and other mods):

1. Sets `_preferences.self_voicing = "clipboard"` and hides Ren'Py's native
   "Clipboard voicing enabled" banner on every interaction.
2. Replaces `config.tts_function` with a function that does nothing while in
   clipboard mode, so Ren'Py's focus-driven `displayable()` /
   `tts.tick()` route can no longer clobber the clipboard with button labels.
   In other self-voicing modes it delegates to
   `renpy.display.tts.default_tts_function` as usual.
3. Wraps `renpy.character.ADVCharacter.do_display(self, who, what, **kwargs)`
   (the same method in Ren'Py 7.4 and 8.x, inherited by `NVLCharacter`) to
   write the line to the clipboard **when it is displayed**, before calling the
   original method. Substitutions and text tags are cleaned via
   `renpy.substitutions.substitute` and `renpy.text.extras.filter_alt_text`,
   and the line is written with Ren'Py's own `default_tts_function`:
   `"Name: line"` for a speaker, plain `line` for narration. Repeated displays
   of the same line (CTC, rollback) are deduplicated.

Versions 2 and 3 used `config.history_callbacks` instead. That worked on
Ren'Py 7.5/8.x (which add a `"current"` history entry before display), but on
Ren'Py 7.4.x history entries are only added in `do_done`, **after** the
interaction — so clipboard output lagged one line behind. Version 4 avoids
version-specific config variables (`history_current_dialogue` does not exist
in 7.4.x) and works identically across both branches.

The resulting clipboard text is exactly the `Name: Text` shape that
`backend/novatts/adapters/clipboard.py` already parses. The shared NovaTTS
pipeline is unchanged; there are no per-game rules.

## Installing and upgrading

`helper_status()` / `install_helper()` overwrite the file only when it carries
the `# NovaTTS helper` marker; foreign files are left alone. Bumping
`HELPER_VERSION` marks old helpers as `outdated`, and the next `set_link()`
call upgrades them. Calling `install_helper()` directly against a linked game
root does the same without touching its `speakers.json`.

Nothing here changes the external-process rule for LunaHook / LunaTranslator
(see `AGENTS.md`), and the clipboard path remains the working fallback when
Luna is absent.
