<script lang="ts">
  import { onMount } from "svelte";
  import { api, type AutoForwardStatus, type QwenStatus } from "../api";
  import { openCutter } from "../cutter/tauri";
  import type { LunaStatus } from "../luna";
  import type { EventEntry, ServerStatus, SettingsResponse } from "../types";
  import PathField from "./PathField.svelte";

  // Luna lives on its own sidebar tab (LunaPanel.svelte); the Dashboard only
  // keeps a small connection pill so the state stays visible at a glance.
  let { lunaStatus }: { lunaStatus: LunaStatus | null } = $props();

  // ---------------------------------------------------------------------------
  // Explicit Dashboard section visibility.
  //
  // Nothing is shown or hidden implicitly: every block below is wrapped in its
  // own `{#if sections.*}`. Flip a flag to show or hide a section. This is what
  // keeps the auto-forward block (and the rest) from disappearing by accident.
  // ---------------------------------------------------------------------------
  let sections = $state({
    game: true,
    status: true,
    engine: true,
    autoForward: true,
    import: true,
    log: true,
    // Quick-add box for the blacklist right on the Dashboard; the full
    // Blacklist tab stays as it is.
    quickBlacklist: true,
    // Backend path health check: green when every required directory is set,
    // orange when the engine runs but one path failed — click to see which.
    setupHealth: true,
  });

  let health: { qwen: boolean; status: string } | null = $state(null);
  let status: ServerStatus | null = $state(null);
  let qwen: QwenStatus | null = $state(null);
  let events: EventEntry[] = $state([]);
  let logging = $state(true);
  let qwenBusy = $state(false);
  let qwenMsg = $state("");
  let newGame = $state("");
  let importing = $state(false);
  let folderPath = $state("");
  let folders: Record<string, string> = $state({});
  // Folder linking is always available: the target game is chosen here
  // (not only when the backend already reports an active game), so the
  // field is visible even with no/default game selected.
  let gameList: string[] = $state([]);
  let activeGame = $state("");
  let linkGame = $state("");
  let newLinkGame = $state("");
  let linkEditing = $state(false);
  const statusGame = $derived((status as ServerStatus | null)?.game ?? "");
  const targetGame = $derived(linkGame || statusGame || activeGame || "");
  const linkedForTarget = $derived(targetGame ? folders[targetGame] ?? "" : "");
  let linkMsg = $state("");
  let linkBusy = $state(false);
  let cutterMsg = $state("");
  // --- Quick blacklist add ---------------------------------------------------
  let blQuick = $state("");
  let blCustom: string[] = $state([]);
  let blBusy = $state(false);
  let blMsg = $state("");

  const loadBlacklist = async () => {
    try { blCustom = (await api.blacklist()).custom_words; } catch {}
  };

  const quickBlacklistAdd = async () => {
    const w = blQuick.trim();
    if (!w || blBusy) return;
    if (blCustom.includes(w)) { blMsg = `"${w}" is already on the blacklist.`; return; }
    blBusy = true; blMsg = "";
    try {
      const d = await api.blacklist();
      const next = [...d.custom_words, w];
      await api.setBlacklist(next, d.enabled_presets);
      blCustom = next;
      blQuick = "";
      blMsg = `"${w}" saved — active on the next clipboard line.`;
    } catch (e) { blMsg = `Add failed: ${(e as Error).message}`; }
    blBusy = false;
  };

  // --- Backend path health ---------------------------------------------------
  // Green when every required directory is filled in and exists; orange when
  // the engine runs but one path failed; red when the engine is not up. Click
  // the indicator to see — briefly — which directory is not set.
  let settingsData: SettingsResponse | null = $state(null);
  let healthOpen = $state(false);

  const REQUIRED_PATHS: [string, string][] = [
    ["qwen_bin", "tts-server binary"],
    ["qwen_model", "voice model (.gguf)"],
    ["qwen_codec", "voice codec (.gguf)"],
    ["qwen_samples_dir", "voice samples folder"],
    ["emotion_sounds_dir", "emotion sounds folder"],
  ];

  const setupMissing = $derived.by(() => {
    const ps = settingsData?.path_status;
    if (!ps) return null;
    return REQUIRED_PATHS.filter(([key]) => !ps[key]?.exists);
  });

  const setupState = $derived.by(() => {
    if (!settingsData) return "unknown";
    const missing = setupMissing ?? [];
    if (missing.length === 0) return "ok";
    return (qwen?.online || status?.qwen || health?.status === "ok") ? "warn" : "bad";
  });

  // --- Raw clipboard log -----------------------------------------------------
  let logMsg = $state("");
  const openRawLog = async () => {
    logMsg = "";
    try {
      const r = await api.openClipboardLog();
      logMsg = `Raw clipboard log opened: ${r.path}`;
    } catch (e) { logMsg = (e as Error).message; }
  };

  const imp = $derived.by(() => status?.import_status ?? null);

  // --- Auto-forward ----------------------------------------------------------
  const FALLBACK_HOTKEYS = [
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    "PAUSE", "SCROLL", "INSERT",
  ];
  let af: AutoForwardStatus | null = $state(null);
  let afBusy = $state(false);
  let afMsg = $state("");
  let afForm = $state({ enabled: false, target: "", delay: 0.3, hotkey: "INSERT", capture_hotkey: "F11" });
  // Last values the backend reported; used to avoid overwriting a field while
  // the user is typing (hotkeys can change the state outside the GUI).
  const afSeen = { enabled: false, target: "", delay: 0.3, hotkey: "INSERT", capture_hotkey: "F11" };

  const hotkeyOptions = () =>
    af?.hotkey_options?.length ? af.hotkey_options : FALLBACK_HOTKEYS;

  const captureHotkeyOptions = () =>
    af?.capture_hotkey_options?.length ? af.capture_hotkey_options : hotkeyOptions();

  const syncAutoForward = (s: AutoForwardStatus) => {
    af = s;
    if (s.target !== afSeen.target) { afForm.target = s.target; afSeen.target = s.target; }
    if (s.enabled !== afSeen.enabled) { afForm.enabled = s.enabled; afSeen.enabled = s.enabled; }
    if (s.delay !== afSeen.delay) { afForm.delay = s.delay; afSeen.delay = s.delay; }
    if (s.hotkey !== afSeen.hotkey) { afForm.hotkey = s.hotkey; afSeen.hotkey = s.hotkey; }
    if (s.capture_hotkey !== afSeen.capture_hotkey) { afForm.capture_hotkey = s.capture_hotkey; afSeen.capture_hotkey = s.capture_hotkey; }
  };

  // The Dashboard keeps only the changeable hotkeys plus the game-folder link
  // (slim block below). Enable, target capture, delay and test stay under
  // Settings → Auto-forward, which talks to the same backend endpoint.
  const saveHotkey = async () => {
    afBusy = true; afMsg = "";
    try {
      const s = await api.setAutoForward({ hotkey: afForm.hotkey });
      syncAutoForward(s);
      afMsg = s.capture_hotkey_conflict
        ? `Toggle hotkey set to ${s.hotkey}; pick a different capture key.`
        : `Toggle hotkey set to ${s.hotkey}.`;
    } catch (e) {
      afMsg = `Hotkey failed: ${(e as Error).message}`;
    }
    afBusy = false;
  };

  const saveCaptureHotkey = async () => {
    afBusy = true; afMsg = "";
    try {
      const s = await api.setAutoForward({ capture_hotkey: afForm.capture_hotkey });
      syncAutoForward(s);
      afMsg = s.capture_hotkey_conflict
        ? `Capture hotkey ${s.capture_hotkey} is already used to toggle — pick another key.`
        : `Capture hotkey set to ${s.capture_hotkey}.`;
    } catch (e) {
      afMsg = `Capture hotkey failed: ${(e as Error).message}`;
    }
    afBusy = false;
  };

  // --- Engine / voices -------------------------------------------------------
  const levelOf = (t: string) => t === "error" ? "error" : t === "queued" ? "info" : t === "speaker_discovered" || t === "unassigned_speaker" ? "warn" : "muted";

  const poll = async () => {
    try {
      health = await api.health();
      status = await api.status();
      qwen = (status?.qwen_mgr as unknown as QwenStatus) ?? await api.qwenStatus();
      try {
        const g = await api.games();
        folders = g.folders ?? {};
        gameList = g.games ?? [];
        activeGame = g.active ?? "";
        if (!linkGame || !gameList.includes(linkGame)) {
          linkGame = status?.game || activeGame || gameList[0] || "";
        }
      } catch {}
      try { syncAutoForward(await api.autoForwardStatus()); } catch {}
    } catch { health = null; status = null; }
    if (logging) { try { events = await api.events(80); } catch {} }
    try { settingsData = await api.settings(); } catch {}
  };

  const qwenStart = async () => { qwenBusy = true; qwenMsg = ""; try { await api.qwenStart(); qwenMsg = "Qwen starting…"; } catch (e) { qwenMsg = `Failed: ${(e as Error).message}`; } qwenBusy = false; await poll(); };
  const qwenStop = async () => { qwenBusy = true; qwenMsg = ""; try { const r = await api.qwenStop(); qwenMsg = r.status; } catch (e) { qwenMsg = (e as Error).message; } qwenBusy = false; await poll(); };
  const importNow = async () => { importing = true; qwenMsg = ""; try { const r = await api.importSamples(); qwenMsg = `Imported ${r.imported}/${r.total} voice(s) (${r.pairs} pairs, ${r.wavs} wavs${r.failed.length ? `, ${r.failed.length} failed` : ""})`; } catch (e) { qwenMsg = `Import failed: ${(e as Error).message}`; } importing = false; await poll(); };
  const createGame = async () => { const n = newGame.trim(); if (!n) return; await api.createGame(n); newGame = ""; await poll(); };
  const switchGame = async (name: string) => { await api.setActiveGame(name); await poll(); };
  const openPerfectCut = async () => {
    cutterMsg = "";
    try {
      const wasOpen = await openCutter();
      cutterMsg = wasOpen ? "Perfect Cut was already open — brought to the front." : "Perfect Cut opened in its own window.";
    } catch (e) {
      cutterMsg = (e as Error).message;
    }
  };
  const linkFolder = async () => {
    // Create the game first if a brand-new name was typed, then make it
    // active so the link lands on the game the user actually picked.
    let game = linkGame.trim() || newLinkGame.trim();
    const folder = folderPath.trim();
    if (!game || !folder || linkBusy) return;
    linkBusy = true; linkMsg = "";
    try {
      if (!gameList.includes(game)) {
        await api.createGame(game);
        gameList = [...gameList, game];
        linkGame = game;
      }
      if (game !== (status?.game || activeGame)) await api.setActiveGame(game);
      const r = await api.linkGameFolder(game, folder);
      const helperMsg = r.renpy ? `mod: ${r.helper}` : "geen RenPy-mod nodig";
      linkMsg = `Gekoppeld — ${helperMsg}${r.migrated ? " · speakers verhuisd" : ""}${r.helper === "foreign" ? " · LET OP: eigen bestand met mod-naam blijft staan" : ""}`;
      folderPath = "";
      linkEditing = false;
    } catch (e) { linkMsg = `Koppelen mislukt: ${(e as Error).message}`; }
    linkBusy = false; await poll();
  };
  const unlinkFolder = async () => {
    const game = targetGame;
    if (!game || linkBusy) return;
    linkBusy = true; linkMsg = "";
    try { await api.unlinkGameFolder(game); linkMsg = "Ontkoppeld — speakers staan weer in de data-map."; linkEditing = true; }
    catch (e) { linkMsg = `Ontkoppelen mislukt: ${(e as Error).message}`; }
    linkBusy = false; await poll();
  };
  onMount(() => { poll(); void loadBlacklist(); const id = setInterval(poll, 2500); return () => clearInterval(id); });
</script>

<section class="dashboard">
  <header class="page-head">
    <div>
      <h2>Dashboard</h2>
      <p class="subtitle">Engine, auto-forward and playback at a glance</p>
    </div>
    <div class="head-pills">
      {#if sections.setupHealth}
        <button
          type="button"
          class="setup-health"
          class:ok={setupState === "ok"}
          class:warn={setupState === "warn"}
          class:bad={setupState === "bad"}
          onclick={() => (healthOpen = !healthOpen)}
          title="Backend path check — click to see which directory is not set"
        >
          {#if setupState === "ok"}
            <span class="mark">✓</span> all paths set
          {:else if settingsData}
            <span class="mark">⚠</span> {setupMissing?.length ?? "?"} path{(setupMissing?.length ?? 0) === 1 ? "" : "s"} not set
          {:else}
            <span class="mark">…</span> checking paths…
          {/if}
        </button>
        {#if healthOpen && setupMissing?.length}
          <ul class="health-list">
            {#each setupMissing as [key, label]}
              <li>
                <span class="k">{label}</span>
                <span class="mono small wrap">{settingsData?.path_status?.[key]?.path || "(empty)"}</span>
                — not set or missing
              </li>
            {/each}
            <li class="fix">Fix under Settings → Qwen Engine / Voice Samples.</li>
          </ul>
        {/if}
      {/if}
      {#if lunaStatus?.available}
        <span class="pill" class:ok={lunaStatus.connected} title="Luna runs on its own tab when connected">
          {lunaStatus.connected ? "luna connected" : lunaStatus.processRunning ? "luna running" : "luna offline"}
        </span>
      {/if}
      <span class="health-dot" class:ok={health?.status === "ok"}>{health ? health.status : "offline"}</span>
    </div>
  </header>

  {#if sections.game}
    <div class="game-bar">
      <div class="game-label">
        <span class="eyebrow">Active game</span>
        <strong class="game-name">{status?.game || "— default —"}</strong>
      </div>
      <div class="game-controls">
        <select value={status?.game ?? ""} onchange={(e) => switchGame((e.target as HTMLSelectElement).value)} aria-label="Active game">
          <option value="">— default —</option>
          {#each status?.games ?? [] as g}<option value={g}>{g}</option>{/each}
        </select>
        <input class="field" bind:value={newGame} placeholder="New game name…" onkeydown={(e) => e.key === "Enter" && createGame()} />
        <button onclick={createGame} disabled={!newGame.trim()}>Add</button>
      </div>
      {#if sections.quickBlacklist}
        <div class="quick-blacklist">
          <span class="k">Quick blacklist</span>
          <input
            class="field"
            bind:value={blQuick}
            placeholder="Word/phrase to strip from lines…"
            onkeydown={(e) => e.key === "Enter" && quickBlacklistAdd()}
          />
          <button onclick={quickBlacklistAdd} disabled={blBusy || !blQuick.trim()}>{blBusy ? "…" : "Add"}</button>
          {#if blMsg}<span class="hint">{blMsg}</span>{/if}
        </div>
      {/if}
    </div>
  {/if}

  {#if sections.status && status?.stale_mappings?.length}
    <div class="banner">⚠ {status.stale_mappings.length} speaker(s) point to missing voices — fix in Characters.</div>
  {/if}

  <div class="dash-grid">
    <div class="dash-col">
      {#if sections.engine}
        <div class="section">
          <div class="panel-head">
            <h3>Qwen engine</h3>
            <span class="pill" class:ok={qwen?.online || status?.qwen}>{qwen?.online || status?.qwen ? "online" : "offline"}</span>
          </div>
          {#if qwen?.last_error}<p class="err">{qwen.last_error}</p>{/if}
          <div class="row">
            <button onclick={qwenStart} disabled={qwenBusy || !!qwen?.online}>{qwenBusy ? "…" : "Start Qwen"}</button>
            <button class="ghost" onclick={qwenStop} disabled={qwenBusy || !qwen?.managed_running}>Stop</button>
            <button class="ghost" onclick={poll} disabled={qwenBusy}>Refresh</button>
            {#if qwenMsg}<span class="hint">{qwenMsg}</span>{/if}
          </div>
        </div>
      {/if}

      {#if sections.autoForward}
        <div class="section">
          <div class="panel-head">
            <h3>Auto-forward &amp; game link</h3>
            {#if af}<span class="pill" class:ok={af.enabled}>{af.enabled ? "on" : "off"}</span>{/if}
          </div>
          {#if af && !af.available}<p class="err">{af.reason || "Auto-forward is not available on this platform."}</p>{/if}
          <div class="af-row">
            <label class="af-inline">
              <span class="k">Hotkey</span>
              <select class="field sm" bind:value={afForm.hotkey} onchange={saveHotkey} disabled={afBusy}>
                {#each hotkeyOptions() as h}<option value={h}>{h}</option>{/each}
              </select>
            </label>
            <label class="af-inline" title="Global hotkey: retarget auto-forward at the window in front">
              <span class="k">Capture key</span>
              <select class="field sm" bind:value={afForm.capture_hotkey} onchange={saveCaptureHotkey} disabled={afBusy}>
                {#each captureHotkeyOptions() as h}<option value={h}>{h}</option>{/each}
              </select>
            </label>
            {#if af?.capture_hotkey_conflict}<span class="hint">Capture key equals the toggle key — capture is off.</span>{/if}
          </div>
          <div class="link-row">
            <label class="link-game">
              <span class="k">Game</span>
              {#if gameList.length}
                <select aria-label="Game to link a folder for" bind:value={linkGame}>
                  {#each gameList as g}<option value={g}>{g}</option>{/each}
                </select>
              {:else}
                <input class="field" bind:value={newLinkGame} placeholder="New game name…" aria-label="New game name" />
              {/if}
            </label>
            {#if linkedForTarget && !linkEditing}
              <span class="lamp ok" title="Folder linked"></span>
              <span class="mono small wrap" title={linkedForTarget}>🔗 {linkedForTarget}</span>
              <button class="ghost" onclick={() => (linkEditing = true)} disabled={linkBusy}>Change folder…</button>
              <button class="ghost" onclick={unlinkFolder} disabled={linkBusy}>Unlink</button>
            {:else}
              <div class="link-path">
                <PathField label="Game folder" kind="dir" bind:value={folderPath} placeholder="Game folder (RenPy or any engine)…" />
              </div>
              <button onclick={linkFolder} disabled={linkBusy || !folderPath.trim() || (!linkGame.trim() && !newLinkGame.trim())}>{linkBusy ? "…" : linkedForTarget ? "Relink folder" : "Link folder"}</button>
              {#if linkedForTarget}<button class="ghost" onclick={() => { linkEditing = false; folderPath = ""; }}>Cancel</button>{/if}
            {/if}
          </div>
          <span class="hint">Pick a game (or type a new one), browse to its folder and link — no active game needed first.</span>
          {#if linkMsg}<span class="hint">{linkMsg}</span>{/if}
          {#if afMsg}<span class="hint">{afMsg}</span>{/if}
          <span class="hint">Enable, target capture, delay and test live under Settings → Auto-forward.</span>
        </div>
      {/if}

      {#if sections.import}
        <div class="section">
          <div class="panel-head"><h3>Voices &amp; samples</h3></div>
          {#if imp}
            <div class="mono small wrap">{imp.dir}</div>
            <div class="mono small wrap">{imp.found} stem(men) gevonden — {imp.pairs} pairs, {imp.unpaired} wavs zonder pair · {imp.loaded}/{imp.total || imp.found} geladen {imp.active ? "… aan het importeren" : "✓ klaar"}</div>
            {#if imp.active}<div class="bar"><div class="fill" style="width:{imp.total ? Math.round(imp.loaded / imp.total * 100) : 0}%"></div></div>{/if}
            {#if imp.error}<p class="err">{imp.error}</p>{/if}
          {:else}
            <p class="hint">No import status yet — the backend reports it once the samples folder is scanned.</p>
          {/if}
          <div class="row">
            <button class="ghost" onclick={importNow} disabled={importing || !qwen?.online}>{importing ? "Importing…" : "Import now"}</button>
            <button class="ghost" onclick={openPerfectCut}>Perfect Cut…</button>
            <span class="hint">Registers .spk/.rvq pairs verbatim — even when the .wav is gone.</span>
            {#if cutterMsg}<span class="hint">{cutterMsg}</span>{/if}
          </div>
        </div>
      {/if}

    </div>

    <div class="dash-col">
      {#if sections.log}
        <div class="section log-panel">
          <div class="log-head">
            <h3>Live log</h3>
            <div class="log-actions">
              <button
                class="ghost log-btn"
                onclick={openRawLog}
                title="Open the raw clipboard log — every capture, verbatim, before any filtering"
              >Clipboard raw log</button>
              <label class="toggle"><input type="checkbox" bind:checked={logging} /> auto</label>
            </div>
            {#if logMsg}<span class="hint log-msg">{logMsg}</span>{/if}
          </div>
          <ul class="log-list">
            {#each events as e}<li class={levelOf(e.type)}><code>{e.type}</code><span class="payload">{JSON.stringify(e.payload)}</span></li>{:else}<li class="muted">No events yet — clipboard or TTS activity appears here.</li>{/each}
          </ul>
        </div>
      {/if}
    </div>
  </div>
</section>

<style>
  /* The Dashboard fills the content area instead of growing past it: the page
     itself should not scroll, only the live log (and, if the window gets very
     short, the left column). height:100% resolves against .content, which is a
     stretched flex item with a definite height. */
  .dashboard{ display:flex; flex-direction:column; gap:0.85rem; max-width:1100px; height:100%; min-height:0; box-sizing:border-box; }
  .page-head h2{ font-size:1.35rem; }
  .health-dot{ align-self:center; background:var(--card); border:1px solid var(--border); border-radius:999px; padding:0.3rem 0.7rem; font-size:0.78rem; font-weight:600; color:var(--muted-foreground); display:inline-flex; align-items:center; gap:0.4rem; }
  .health-dot::before{ content:""; width:8px; height:8px; border-radius:50%; background:var(--danger); }
  .health-dot.ok{ color:var(--foreground); border-color:var(--ok-border); } .health-dot.ok::before{ background:var(--ok); }
  .game-bar{ display:flex; justify-content:space-between; gap:1rem; flex-wrap:wrap; align-items:center; background:var(--card); border:1px solid var(--border); border-radius:12px; padding:0.75rem 1rem; }
  .game-label{ display:flex; flex-direction:column; gap:0.15rem; min-width:160px; }
  .eyebrow{ font-size:0.68rem; text-transform:uppercase; letter-spacing:0.07em; color:var(--muted-foreground); }
  .game-name{ font-size:0.95rem; }
  .game-controls{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; flex:1; justify-content:flex-end; }
  .game-controls select{ min-width:170px; flex:1 1 160px; max-width:220px; }
  .head-pills{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; align-self:center; }
  .setup-health{ display:inline-flex; align-items:center; gap:0.35rem; background:var(--card); border:1px solid var(--border); border-radius:999px; padding:0.3rem 0.7rem; font-size:0.78rem; font-weight:600; color:var(--muted-foreground); }
  .setup-health .mark{ font-size:0.8rem; font-weight:700; }
  .setup-health.ok{ color:var(--foreground); border-color:var(--ok-border); background:var(--ok-bg); } .setup-health.ok .mark{ color:var(--ok); }
  .setup-health.warn{ color:var(--warn-strong-fg); border-color:var(--warn-border); background:var(--warn-bg); } .setup-health.warn .mark{ color:var(--warn-fg); }
  .setup-health.bad{ color:var(--danger-fg); border-color:var(--danger-border); background:var(--danger-bg); } .setup-health.bad .mark{ color:var(--danger); }
  .health-list{ list-style:none; margin:0; padding:0.5rem 0.75rem; background:var(--warn-bg); border:1px solid var(--warn-border); border-radius:10px; font-size:0.8rem; display:flex; flex-direction:column; gap:0.3rem; }
  .health-list li{ display:flex; gap:0.4rem; align-items:baseline; flex-wrap:wrap; color:var(--soft-foreground); }
  .health-list li.fix{ color:var(--muted-foreground); font-size:0.74rem; }
  .quick-blacklist{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; flex-basis:100%; }
  .quick-blacklist .field{ flex:1 1 200px; max-width:300px; }
  .field{ flex:1 1 180px; max-width:240px; min-width:160px; }
  .field.grow{ flex:1 1 240px; max-width:none; min-width:180px; }
  .field.sm{ flex:0 1 130px; max-width:130px; min-width:110px; }
  .field.xs{ flex:0 1 76px; max-width:76px; min-width:64px; }
  .banner{ background:var(--surface-tint); border:1px solid var(--danger-border); color:var(--danger-fg); border-radius:10px; padding:0.6rem 0.8rem; font-size:0.85rem; }
  .dash-grid{ display:grid; grid-template-columns:minmax(0,1.35fr) minmax(0,0.9fr); gap:0.85rem; flex:1; min-height:0; }
  .dash-col{ display:flex; flex-direction:column; gap:0.85rem; min-width:0; min-height:0; overflow-y:auto; overscroll-behavior:contain; }
  .dashboard .section{ padding:0.85rem 1rem; gap:0.6rem; }
  .panel-head{ display:flex; justify-content:space-between; align-items:center; gap:1rem; flex-wrap:wrap; }
  .section h3{ font-size:0.98rem; }
  .pill{ font-size:0.72rem; font-weight:650; padding:0.2rem 0.55rem; border-radius:999px; background:var(--danger-bg); border:1px solid var(--danger-border); color:var(--danger-fg); }
  .pill.ok{ background:var(--ok-bg); border-color:var(--ok-border); color:var(--ok-fg); }
  .link-row{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:flex-end; }
  .link-game{ display:flex; flex-direction:column; gap:0.2rem; }
  .link-path{ flex:1 1 260px; min-width:220px; }
  .af-row{ display:flex; flex-wrap:wrap; align-items:center; gap:0.5rem; }
  .af-inline{ display:flex; align-items:center; gap:0.35rem; }
  .k{ color:var(--muted-foreground); font-size:0.82rem; white-space:nowrap; }
  .mono.small{ font-family:ui-monospace,monospace; font-size:0.76rem; color:var(--muted-foreground); }
  .mono.small.wrap{ word-break:break-all; line-height:1.4; }
  .err{ color:var(--danger); font-size:0.82rem; margin:0; word-break:break-all; background:var(--danger-bg); border:1px solid var(--danger-border); border-radius:8px; padding:0.5rem 0.65rem; }
  .hint{ color:var(--muted-foreground); font-size:0.82rem; }
  .row{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; }
  .bar{ height:8px; background:var(--background); border:1px solid var(--border); border-radius:999px; overflow:hidden; }
  .bar .fill{ height:100%; background:var(--accent); transition:width 0.4s ease; }
  .log-panel{ padding:0; overflow:hidden; flex:1; min-height:0; }
  .log-head{ display:flex; justify-content:space-between; align-items:center; gap:0.5rem; flex-wrap:wrap; padding:0.85rem 1rem 0.6rem; }
  .log-actions{ display:flex; gap:0.5rem; align-items:center; }
  .log-btn{ padding:0.35rem 0.7rem; font-size:0.76rem; }
  .log-msg{ flex-basis:100%; }
  .toggle{ display:flex; align-items:center; gap:0.4rem; font-size:0.78rem; color:var(--muted-foreground); cursor:pointer; }
  .toggle input{ accent-color:var(--accent); }
  .log-list{ list-style:none; margin:0; padding:0; background:var(--background); border-top:1px solid var(--border); flex:1; min-height:0; overflow-y:auto; overscroll-behavior:contain; font-size:0.78rem; }
  .log-list li{ display:flex; gap:0.6rem; padding:0.4rem 0.75rem; border-bottom:1px solid var(--surface-alt); align-items:baseline; }
  .log-list li:last-child{ border-bottom:none; }
  .log-list code{ color:var(--accent-soft); font-family:ui-monospace,monospace; font-size:0.74rem; white-space:nowrap; }
  .log-list li.error code{ color:var(--danger); } .log-list li.warn code{ color:var(--warn-fg); } .log-list li.muted{ color:var(--faint-foreground); }
  .payload{ color:var(--soft-foreground); word-break:break-all; font-family:ui-monospace,monospace; font-size:0.74rem; }
  /* The app window is 1200px wide with a 230px sidebar, so the content column
     is ~920px. Keep two columns until the window itself gets narrow. Below
     that the grid stacks, so give the page its height back and cap the log
     instead of squeezing both columns into one viewport. */
  @media (max-width:900px){
    .dashboard{ height:auto; }
    .dash-grid{ grid-template-columns:1fr; flex:none; }
    .dash-col{ overflow:visible; }
    .log-panel{ min-height:240px; max-height:60vh; }
  }
</style>
