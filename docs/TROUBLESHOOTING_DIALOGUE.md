# Troubleshooting: a speaker is captured but not spoken

**Date:** 2026-11-25  
**Status:** investigated, **not reproducible** in another game, **no code changes made** (deliberate decision — see [Decision](#decision)).

This note records a one-off report so the next investigation does not have to start
from scratch if it ever returns. It is diagnostic documentation only, not a promised fix.

---

## Symptom

In `TheLibidoEnigma2-8.0-pc`, lines spoken by **Rick** were heard, while lines by
**Isabella** and **Julian** usually were not — even though all of them appeared in
`data/logs/clipboard_raw.log` with status `OK`:

```text
15:08:00.818411  OK  Isabella:  Oh stop. Anyway.: Naughty: 0: Nice: 0
15:08:02.822101  OK  Rick: We should get Julian and Brooke on this ASAP.: Naughty: 0: Nice: 0
15:09:07.416085  OK  Julian: Well, we're in the home stretch.: Naughty: 0: Nice: 0
```

`OK` means only "the adapter parsed the capture and called `on_dialogue()`"
(`adapters/clipboard.py:156-163`, `adapters/rawclipboard.py:38-49`). It does **not**
mean audio was generated, queued, or heard. The authoritative "TTS was started" line
is `Streaming ...` in `backend.log`.

Testing with a different game showed no problem at all; the user has not had this
issue before.

---

## Finding 1 — rapid lines cancel each other (affects any speaker)

This is a scheduling/interrupt design, not a speaker filter:

1. `main.py:930-935`: every accepted dialogue increments `_pending_seq`, **overwrites
   the single `_pending_dialogue` slot**, and calls `player.stop_current()`.
   Early returns (exception filter, blacklist, `is_voiceable`, cross-adapter dedup)
   happen earlier at `main.py:883-901`.
2. `player/audio.py:145-155`: `stop_current()` cuts playback immediately
   ("Cut playback the moment a new line arrives"). `begin_stream()` also aborts any
   previous stream (`audio.py:178-195`).
3. `main.py:707-730`: the single dialogue worker waits `0.12 s`, then processes only
   the newest pending line; a superseded sequence is skipped.
4. `main.py:769-771`, `:814-858`: while audio is being generated/fed, staleness is
   checked continuously; a superseded stream is aborted and logged as
   `Skipped stale stream seq=...`. The file fallback has the same check
   (`main.py:754-759`).

In the affected capture, lines arrived every 250 ms – 2 s while synthesis takes
seconds. Most intermediate lines therefore never finished. Which speaker survives is
incidental: in this particular conversation Rick's lines happened to land just before
a pause. Direct evidence:

- `backend.log:1084`: `15:07:31,355 ... Skipped stale stream seq=61`
- `backend.log:1098`: `15:08:01,012 ... Streaming Oh stop. Anyway…: (voice=!#!female004)`

That second line is important: **Isabella was actually sent to TTS with her configured
voice**. The voice mapping was never broken.

There is **no setting** that disables per-line interruption. `streaming_enabled=false`
only switches to the file path (`main.py:731-740`); `stop_current()` at `:933-934`
still runs and the file path still has stale checks. `stream_prebuffer_sec` and
`stream_gain` (`config.py:142-155`) do not change this.

---

## Finding 2 — unknown speakers can be mangled by the HUD suffix (Julian specifically)

`parser/renpy.py:246-273` (`_strip_history`) has a shortcut that returns the line
untouched only when it starts with a **registered** name. Rick and Isabella are in
`<game folder>\novatts\speakers.json`; Julian was not registered yet. For

```text
Julian: Well, we're in the home stretch.: Naughty: 0: Nice: 0
```

step 2 of `_strip_history` takes the **last** `Name:` tag beyond position 40 — which
is the HUD fragment `Nice: 0`. The line is then parsed as speaker `Nice`, text `0`;
the enabled "Digits (0-9)" blacklist preset (`data/blacklist.json`) removes `0`, and
`main.py:890-893` drops the empty result. Hence an `OK` raw capture with no audio.

This is a parser/blacklist interaction, not a voice lookup problem.

---

## Ruled out

- **Speaker → voice lookup is generic.** `registry/speakers.py:24` uses `Narrator` as
  fallback, `:49-60` simply returns the registered voice; unknown speakers are
  auto-registered and given an unused voice (`main.py:902-925`,
  `tts/voice_manager.py:37-65`). There is no mute/skip list per speaker.
- The only "Rick" special case in config is `NOVATTS_ACTOR_NAMES=1=Rick`
  (`backend/.env`), used for RPG Maker `\n[1]` placeholders (`main.py:298-301`).
  It has nothing to do with `Rick: ...` RenPy dialogue.
- Unknown voices are retried with the model default (`tts/qwen.py:160-167`,
  `:223-232`), not silently dropped.
- Luna hook mode was `both`, but the adapter was not connected in this session; the
  captures came from the clipboard route. Dedup (`main.py:314-340`) only drops a line
  received from the *other* adapter within the dedup window and cannot explain these
  losses.

---

## If it ever returns — quick triage

1. Compare `clipboard_raw.log` (`OK` lines) with `Streaming ...` lines in
   `backend.log`. Missing `Streaming` = dropped before/at the worker; `Streaming`
   present but inaudible = interrupted or playback/engine issue.
2. Look for `Skipped stale stream seq=...` / `Skipped stale dialogue` in `backend.log`
   and `skipped` events in the Dashboard event log.
3. Check whether the missing speaker exists in the active game's `speakers.json`.
   Registering the name once (GUI or file) both assigns a voice and protects the line
   from `_strip_history` — the immediate workaround for the Julian case.
4. Try disabling auto-forward so the game does not advance faster than TTS can speak.
5. Try a second game. If that one is clean, treat it as a game/author-quirk rather
   than changing the shared pipeline.

## Potential changes if the decision is ever revisited (NOT implemented)

- Coalesce lines with a short quiet-gap rule before starting synthesis, instead of
  aborting on every capture.
- Replace the single pending slot with a real queue (all lines spoken, but the TTS
  lags behind the game).
- In `renpy.py::_strip_history`, validate the *leading* tag with `_clean_speaker()`
  even when the name is not yet registered, so unknown speakers are not rewritten
  into a HUD fragment.

---

## Decision

Keep this as a one-off observation. Do **not** add per-game fixes: NovaTTS has a
generic clipboard/parser pipeline and the principle is to avoid special cases for
individual titles or authors. No files other than this note were changed.
