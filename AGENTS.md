# AGENTS.md — Text Extraction Integration Guide for NovaTTS

> **Audience**: AI assistants and developers working on NovaTTS  
> **Goal**: Integrate reliable game text extraction (HOOK) while preserving the MIT license of NovaTTS  
> **Status**: Level 1 (external Luna over websocket) is implemented and hardened: adapter,
> parser, process/port detection, diagnostics API and Dashboard/Settings UI. Level 2 is
> implemented as far as upstream allows: game-window detection, Luna's read-only game list
> and one-click start of Luna *with* a game via Luna's own `--Exec`. Attaching an already
> running game stays a manual step inside Luna (no external attach interface exists).

---

## 1. Core Principle (Non-negotiable)

**NovaTTS is MIT-licensed. LunaHook / LunaTranslator are GPL-3.0.**

Never statically link, embed source, or create a single combined binary that includes LunaHook code.  
Always treat LunaHook / LunaTranslator as an **external process**. Communicate via IPC (pipes, WebSocket, clipboard, or HTTP).

This keeps NovaTTS under MIT and respects the intent of HIllya51 (LunaHook author).

---

## 2. Recommended Integration Order (Priority)

Follow this order. Do **not** jump to deeper integration unless the previous levels are fully working and documented.

### Level 0 — Clipboard (already implemented & stable)
- RenPy accessibility option (`SHIFT+C` / `copy_text_to_clipboard`)
- LunaHook can also push extracted text to the clipboard
- NovaTTS already watches the clipboard and speaks the text
- **Status**: Production-ready. Keep as fallback.

### Level 1 — LunaTranslator / LunaHook as External Process (Preferred)
This is the recommended path and matches the design HIllya51 intended for external tools.

**How it works:**
1. User (or NovaTTS) starts LunaTranslator or the lighter LunaHost CLI.
2. User attaches the game process inside Luna (or NovaTTS can trigger attach if the CLI is used).
3. Luna extracts text via HOOK and exposes it through one of these channels:
   - WebSocket: `ws://127.0.0.1:<port>/api/ws/text/origin` (preferred for streaming)
   - HTTP endpoints under `/api/...`
   - Clipboard (already supported)
4. NovaTTS connects to the chosen channel and feeds the text into the existing TTS pipeline.

**Advantages:**
- Full engine coverage (Unity, RenPy, Tyrano, many obscure engines, emulators, etc.)
- No license contamination
- User can still use Luna’s advanced features if desired
- Matches the “DLL/CLI for other programs” design of LunaHook

**Implementation notes for AI agents:**
- Prefer the WebSocket origin text stream when available.
- Fall back to clipboard if the API is not running.
- Detect whether LunaTranslator / LunaHost is already running before launching a new instance.
- Never ship or embed the GPL binaries inside the NovaTTS installer as a required component without clear attribution and source availability. Prefer documenting “install Luna separately” or offering it as an optional download.

### Level 2 — Start a game through Luna (Advanced, external only)

**Verified upstream reality (November 2026):** LunaTranslator ships **no** `LunaHostCLI*.exe`
and no stable control API. The upstream tree contains only:

| Interface | What it actually is |
| --- | --- |
| `--Exec <gameuid>` (and the `lunatranslator://Exec?...` URL protocol) | Starts Luna and **launches** a game from Luna's game manager, then hooks it |
| `api/ws/text/...` | Text output only — no attach/inject command |
| `LunaHost{32,64}.dll` (`Luna_Start`, `Luna_ConnectProcess`, `Luna_CheckIfNeedInject`, `Luna_DetachProcess`, `Luna_Settings`, …) | In-process C API; `Luna_ConnectAndInjectProcess` is even compiled out (`#if 0`). Loading it would make NovaTTS a GPL combined work → **forbidden** |
| `LunaSubProcess{32,64}.exe` (`dllinject`, `listpm`, …) | Undocumented internal helpers with no stability contract; they expect Luna's own pipe/host protocol → do not drive them |

Consequences for AI agents:

1. **One-click start** is implemented: NovaTTS reads Luna's own game list
   (`userconfig/savegamedata_*.json`, read-only), matches running game windows against it, and
   starts `LunaTranslator.exe --Exec <uid>`. Luna launches and hooks the game; NovaTTS only
   passes the id.
2. **Attaching to an already running game is not automatable** and must stay a manual step in
   Luna's window. Provide *Show Luna* (`POST /luna/focus`) instead of inventing an injection
   path.
3. Never start a second Luna while one is running (the game would launch twice), and never
   start a game that is already running.
4. `--Exec` has no versioned CLI contract: keep the feature degradable (detection + manual
   attach must always work without it).

`backend/novatts/luna_games.py` holds exactly these helpers; it never writes Luna config and
never touches a game process.

### Level 3 — Custom lightweight hooks (only when justified)
Only for engines that Luna handles poorly **and** that are important to NovaTTS users.

- RenPy: possible but low priority (clipboard already works well).
- Other engines: only if a clean, minimal, MIT-compatible implementation is feasible.

Never re-implement large parts of LunaHook.

---

## 3. Why Not Limit to RenPy?

The visual novel / AVN landscape has shifted:

- AI image generation dramatically lowers the cost of producing assets.
- Many new titles use Unity, Godot, custom engines, or hybrid approaches instead of classic RenPy + DAZ pipelines.
- A TTS tool that only works with RenPy will miss a large and growing part of the market.

Therefore NovaTTS must support **multi-engine text extraction**. LunaHook currently provides the broadest and most actively maintained coverage. Treat it as the primary external extractor.

---

## 4. What Is Already Done

- Clipboard auto-forward is implemented and working.
- Level 1 is in place on top of the original base integration:
  - `backend/novatts/adapters/luna.py` — websocket client for
    `/api/ws/text/origin` with reconnect/backoff, dedup, and diagnostics
    counters (`state()`, `names_seen()`).
  - `backend/novatts/parser/luna.py` — hook parser (speaker tags, RPG Maker
    name placeholders, markup/JS-noise stripping).
  - `backend/novatts/luna_probe.py` — dependency-free process detection
    (Win32 toolhelp / `/proc`), TCP port probe, and actionable advice text.
  - Backend routes: `GET /luna/status`, `GET /hook/names`,
    `POST /luna/reconnect`, `POST /luna/launch`, plus `hook_*` fields on
    `/status`.
  - GUI: Dashboard "Luna Hook" card (state, endpoint, counters, last line,
    unregistered names, Start/Reconnect) and Settings → "Text hooks (Luna)".
  - `docs/LUNA.md` documents ports, endpoints, settings and troubleshooting.
- Level 2 is in place as far as upstream allows:
  - `backend/novatts/luna_games.py` — read-only reader for Luna's game list
    (`userconfig/savegamedata_*.json`), Win32 window enumeration to spot running
    game windows, and a best-effort "raise Luna's window" helper.
  - Backend routes: `GET /luna/games`, `POST /luna/start-game` (spawns
    `LunaTranslator.exe --Exec <uid>`), `POST /luna/focus`.
  - GUI: Dashboard "Game attach (Luna)" card; Settings points at the same
    `luna_exe` path.
  - Refuses to start when Luna or the game already runs, because Luna would
    launch a second copy. Attaching a running game stays manual inside Luna
    (no stable external attach interface exists upstream).
- The architecture follows the external-process model recommended by both
  this document and HIllya51's design: nothing links against Luna.
- Folder linking works for **any** game engine: a non-RenPy game folder is linked
  as-is so its `speakers.json` (and auto-forward target) live in
  `<game folder>\novatts\`. The RenPy clipboard helper is installed only when the
  folder really contains a RenPy game; no `game/` subdir is required for a link.

When extending, **build on top of the existing code**. Do not rewrite the
clipboard path or the Luna connection layer.

---

## 5. Strict Rules for AI Agents

1. **License first**  
   Any change that would force NovaTTS (or a significant part of it) under GPL-3.0 is forbidden unless the project owner explicitly decides to relicense.

2. **External only**  
   LunaHook / LunaTranslator must remain a separate process.

3. **No translation features**  
   NovaTTS is a TTS engine. Do not pull in or expose Luna’s translation, embedding, or dictionary features unless the owner requests it.

4. **Graceful degradation**  
   Always keep clipboard as a working fallback. If Luna is not present or not attached, the app must still function for RenPy and any other clipboard-based sources.

5. **Clear user messaging**  
   When Luna is required for a game, tell the user clearly what to do (start Luna, attach the process, etc.). Prefer making the experience as one-click as possible without violating the external-process rule.

6. **Attribution**  
   Keep proper credit for LunaHook / LunaTranslator in the README and about screen.

---

## 6. Suggested Implementation Steps (for future work)

1. ~~Verify and harden the existing Luna connection code from commit `3d21a58`.~~ Done:
   adapter counters, error reporting, reconnect endpoint and tests.
2. ~~Add robust detection of a running LunaTranslator / LunaHost instance.~~ Done:
   `luna_probe.py` (Win32 toolhelp + `/proc`, TCP probe).
3. ~~Implement WebSocket client for `/api/ws/text/origin`~~ Done (websockets sync client,
   reconnect/backoff, dedup).
4. ~~Add automatic process discovery + optional one-click "Attach current game"~~
   Done to the extent upstream allows: game windows are detected and Luna can be started
   *with* a game through its own `--Exec` id. Attaching an already running game stays a
   manual step inside Luna; no stable external attach interface exists.
5. ~~Improve UI feedback~~ Done: Dashboard Luna card, Game attach card and Settings →
   Text hooks.
6. ~~Document the exact ports, endpoints, and any required Luna settings~~ Done in
   `docs/LUNA.md`.
7. ~~Consider deeper CLI automation (Level 2).~~ Done and closed: upstream ships no CLI, and
   the DLL route is forbidden by the license rule. Revisit only if HIllya51 publishes a
   documented, versioned external control interface (then keep it external).

---

## 7. Summary for Quick Reference

| Priority | Method                  | License Safe | Engine Coverage      | Effort | Status          |
|----------|-------------------------|--------------|----------------------|--------|-----------------|
| 0        | Clipboard               | Yes          | RenPy + anything that copies | Low    | Done            |
| 1        | Luna as external process (WS / API / clipboard) | Yes     | Excellent            | Medium | Working (websocket, detection, GUI) |
| 2        | Start Luna + game through Luna's own `--Exec` | Yes | Excellent | Medium | Working; attach of a running game stays manual |
| 3        | Custom engine hooks     | Yes (if clean) | Limited            | High   | Avoid unless necessary |

**Default recommendation to any AI agent**:  
Continue improving **Level 1** (external Luna) on top of the existing integration. Do not change the license model.

---

*This document reflects the architecture decided for NovaTTS as of late 2026. Update it when the integration strategy changes.*