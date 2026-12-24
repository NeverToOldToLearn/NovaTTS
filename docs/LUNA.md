# LunaTranslator hook — setup and reference

NovaTTS can speak text captured by **LunaTranslator**. Luna stays a separate program:
NovaTTS only connects to Luna's own websocket, exactly like any other external tool.
That keeps NovaTTS MIT-licensed while LunaHook / LunaTranslator remain GPL-3.0.

Nothing from Luna is bundled, copied or injected into the game by NovaTTS.

---

## Quick start

1. **Install LunaTranslator yourself** (from its official release) and start it.
   NovaTTS works without it — the clipboard route stays available.
2. In Luna: attach the game process and pick a working hook (Luna shows the captured
   lines in its own window).
3. In Luna: enable its built-in websocket/TCP server (`networktcpenable`). The default
   listening port is **2333**. There is no extra "NovaTTS" setting inside Luna.
4. In NovaTTS: open **Settings → Text hooks (Luna)** and check
   - **Hook mode** = `both` (recommended) or `luna`
   - **Luna websocket URL** = `ws://127.0.0.1:2333/api/ws/text/origin`
5. Watch the **Dashboard → Luna Hook** card. `connected` means lines are streaming.

`both` mode is the safe default: if Luna is closed or its server is off, RenPy/Luna
clipboard captures still work. A line that arrives through both routes is spoken once.

> NovaTTS never attaches to the game process itself. "Attach the game" always happens
> inside Luna; that is the boundary that keeps the licenses separate.

### Optional: start Luna together with a game

If you tell NovaTTS where `LunaTranslator.exe` lives (Settings → Text hooks → *LunaTranslator
executable*), the **Game attach (Luna)** card on the Dashboard can start Luna *and* a game from
Luna's own game list in one click. This uses Luna's own `--Exec <gameuid>` argument: Luna
launches the game and hooks it. See [Starting a game through](#starting-a-game-through-luna-level-2)
below for exactly what this does and does not do.

### Speaker settings for non-RenPy games

**Dashboard → Link folder** is not RenPy-only. Point it at the game's own folder
(for example `D:\VNs\WR RE v1.1.0 windows\WR`) and NovaTTS keeps that game's
`speakers.json` in `<game folder>\novatts\`, next to its auto-forward target.
That is how Luna's captured speaker names stay registered after a restart.
No `game\` subdir is needed: the RenPy clipboard helper is installed only when
the folder really is a RenPy game. Link once per game; clipboard stays available.

---

## Where the data goes

| Piece | Value |
| --- | --- |
| Default stream endpoint | `ws://127.0.0.1:2333/api/ws/text/origin` |
| Default listening port | `2333` (Luna's `networktcpenable` server) |
| Frame format | one UTF-8 text frame per captured line, with Luna's post-processing |
| Fallback | system clipboard (`hook_mode=clipboard` or Luna unavailable) |
| Duplicate handling | same line from the other adapter ignored inside `hook_dedup_window` seconds |

### Settings and environment variables

| Setting | Env var | Meaning |
| --- | --- | --- |
| `hook_mode` | `NOVATTS_HOOK_MODE` | `clipboard`, `luna`, or `both` |
| `luna_ws_url` | `NOVATTS_LUNA_WS_URL` | Websocket URL; blank means the default |
| `luna_exe` | `NOVATTS_LUNA_EXE` | Optional path to `LunaTranslator.exe` / `LunaHost.exe`; enables *Start Luna*, game detection and *Start with Luna* |
| `actor_names` | `NOVATTS_ACTOR_NAMES` | RPG Maker name placeholders, e.g. `1=Rick,2=Otsu` |
| `hook_dedup_window` | `NOVATTS_HOOK_DEDUP_WINDOW` | Seconds in which the duplicate copy is dropped (default `3`) |

Settings changed in the GUI are written to `backend/.env` and **apply immediately** for
the hook (the adapters restart); engine/path settings still need a restart.

---

## Backend API for the GUI

| Route | Purpose |
| --- | --- |
| `GET /luna/status` | Adapter state, frame counters, last raw frame, last parsed line, detected process(es), port probe, actionable hint |
| `GET /hook/names` | Speaker names the stream delivered, each flagged `registered` |
| `POST /luna/reconnect` | Drop and reopen the websocket (after starting/restarting Luna) |
| `POST /luna/launch` | Start the `luna_exe` path if configured; refuses when Luna already runs |
| `GET /luna/games` | Running game windows plus the games in Luna's own game list (read-only), with a match between the two |
| `POST /luna/start-game` | Start Luna with one of its games (`{"uid": "..."}` → `LunaTranslator.exe --Exec <uid>`) |
| `POST /luna/focus` | Raise a running Luna window so the user can attach the game there |
| `GET /status` | Also carries `hook_mode`, `hook_host`, `hook_port`, `hook_clients`, `hook_dropped`, `hook_last_raw` |

The probe answers two questions separately, because they fail separately:

- **process running** — a `LunaTranslator.exe` / `LunaHost*.exe` process exists.
- **server up** — something accepts TCP on the configured host/port.

That lets the card say *"Luna is running, but nothing answers on 127.0.0.1:2333"*
instead of a generic "not connected".

---

## The Luna card's states

| Pill | Meaning | What to do |
| --- | --- | --- |
| `connected` | Websocket open, lines arriving | Nothing |
| `server up` | Port answers, adapter stopped or not yet connected | Set mode to `luna`/`both`; press Reconnect |
| `luna running` | Luna process found, port closed | Enable Luna's websocket server or fix the URL |
| `offline` | No process and no answering port | Start Luna, attach the game, press Reconnect (clipboard still works) |
| `unavailable` | Backend itself not reachable | Start NovaTTS |

`Last drop` shows *why* the newest capture was skipped (`too_short`, `garbage`,
`not_voiceable`, ...). `Unregistered names` lists speakers the hook saw that are not in
the active game's character list yet.

---

## Starting a game through Luna (Level 2)

NovaTTS can start LunaTranslator *and* a game in one step:

1. Set **LunaTranslator executable** in Settings.
2. Open **Dashboard → Game attach (Luna)** and press **Refresh games**.
3. NovaTTS reads `<Luna folder>/userconfig/savegamedata_*.json` (read-only) and lists the
   games from Luna's own game manager.
4. **Start with Luna** runs `LunaTranslator.exe --Exec <gameuid>`. Luna launches the game
   from its own game manager (launch path, locale emulator, hook settings) and hooks it.

The argument is Luna's own entry point; NovaTTS only passes the id. Luna launches and hooks
the game exactly as if you had started it from Luna's window.

### What it deliberately does not do

**Attaching to a game that is already running cannot be automated.** Upstream
LunaTranslator (checked November 2026) exposes:

| Interface | Verdict |
| --- | --- |
| `--Exec <gameuid>` and the `lunatranslator://Exec?...` URL protocol | Starts Luna and **launches** a game from its game manager |
| Luna's websocket `api/ws/...` | Output only — no attach/inject command |
| `LunaHost32/64.dll` (`Luna_Start`, `Luna_ConnectProcess`, `Luna_DetachProcess`, …) | In-process C API; loading it would make NovaTTS a GPL combined work, so it is off limits |
| `LunaHostCLI32/64.exe` | Does not exist in the upstream source |

So there is **no documented, stable, external attach command**. NovaTTS does not guess: the
card lists the running game windows and offers **Show Luna** instead, and you attach the game
in Luna's own window (*Attach process*). That is the boundary `AGENTS.md` describes, and it
keeps NovaTTS MIT-licensed.

The start action therefore refuses in two situations:

- **Luna already runs** — a second Luna instance would launch the game a second time. Use
  *Show Luna* and attach the game there.
- **The game already runs** — Luna would start another copy of it. Attach the running one
  in Luna.

`--Exec` is not part of a versioned CLI contract, so treat this as a convenience: if a future
Luna release changes it, the card still works as detection plus *Show Luna*, and the manual
attach path never breaks.

---

## Parser behaviour worth knowing

- Luna already applies its own text post-processing; the parser expects hook payloads
  such as `<WordWrap>\n<\c[2]Man>\c[0]Tch! ...` and uses the game's own speaker tag.
- Unknown or invalid speaker tags are treated as **narration**, never guessed from the
  first word of the line.
- RPG Maker actor placeholders (`\n[1]`) are resolved through `actor_names`; without a
  mapping the placeholder is dropped instead of being spoken.
- Duplicate word-wrap renderings, browser JS paths and multi-hook noise are discarded.

---

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Dashboard says `luna running`, no text | Luna's websocket server is off, or the port differs from `luna_ws_url` |
| Dashboard says `server up`, but `adapter` is `stopped` | `hook_mode` is `clipboard`; switch to `both` or `luna` |
| Lines arrive but nobody speaks | The line was filtered — check `Last drop` and the live log |
| Speaker names are wrong / missing | Add the character under **Characters**, or map RPG Maker codes in `actor_names` |
| Same line spoken twice | `hook_mode` is not `both`, so deduplication is off, or Luna and the clipboard used different speaker text |
| `Start Luna` disabled | No `luna_exe` configured, or Luna is already running |
| `Start with Luna` disabled | No `luna_exe`, Luna already runs, or that game is already running |
| Luna's game list is empty | No `savegamedata_*.json` beside `luna_exe`; add the game once in Luna's game manager, or point the setting at the Luna you actually use |
| `Show Luna` does not raise the window | Windows refused the focus change — click Luna on the taskbar |
| `Koppelen mislukt: Not an existing folder` | The path is a typo or was moved; link an existing game folder (any engine) |

Linux notes: the port probe and `/proc` process scan work the same; LunaTranslator itself
is a Windows program, so on Linux this path is mostly relevant under Wine/Proton setups
where the websocket must be reachable on loopback.

---

## License and attribution

- **NovaTTS**: MIT.
- **LunaTranslator / LunaHook**: GPL-3.0, by **HIllya51** —
  <https://github.com/HIllya51/LunaTranslator>.
- NovaTTS talks to Luna over a loopback websocket and a TCP port check. No Luna source or
  binary is linked, embedded, or shipped. Users install Luna separately.
