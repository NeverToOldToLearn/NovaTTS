# Ren'Py clipboard helper (`novatts_helper.rpy`)

NovaTTS does not hook into Ren'Py's process. For Ren'Py games it relies on a
single managed file, `game/novatts_helper.rpy`, installed when the user links a
game folder (`backend/novatts/game_link.py`). That file is MIT-licensed like the
rest of NovaTTS; it only uses Ren'Py's public Python API.

## Why v2 exists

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

## What v2 does

`init 1600 python:` (late priority, after URM and other mods):

1. Sets `_preferences.self_voicing = "clipboard"` and hides Ren'Py's native
   "Clipboard voicing enabled" banner on every interaction.
2. Replaces `config.tts_function` with a function that does nothing while in
   clipboard mode, so Ren'Py's focus-driven `displayable()` /
   `tts.tick()` route can no longer clobber the clipboard with button labels.
   In other self-voicing modes it delegates to
   `renpy.display.tts.default_tts_function` as usual.
3. Registers a `config.history_callbacks` writer that fires once per spoken
   line (`HistoryEntry.who` / `.what`), cleans substitutions and text tags via
   `renpy.substitutions.substitute` and `renpy.text.extras.filter_alt_text`,
   and writes **only** that line to the clipboard using Ren'Py's own
   `default_tts_function`: `"Name: line"` for a speaker, plain `line` for
   narration. The `"current"` and `"adv"` history entries for the same line
   are deduplicated.
4. Ensures `config.history_length` is enabled, so the callback fires even in
   games that disable Ren'Py's history screen. On Ren'Py 7.5/8.0+ it also sets
   `config.history_current_dialogue = True`; that config variable does not
   exist in Ren'Py 7.4.x, so the assignment is guarded and ignored there.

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
