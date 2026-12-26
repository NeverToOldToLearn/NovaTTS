<script lang="ts">
  // Dedicated Luna tab. Only reachable while Luna is hooked (connected, API
  // answering) and a game window is detected — App.svelte hides the sidebar
  // item otherwise and kicks the user back to the Dashboard when the hook
  // drops. Luna stays an external process (see AGENTS.md): nothing here
  // injects or links against LunaTranslator.

  import { luna, type HookName, type HookMode, type LunaGames, type LunaStatus } from "../luna";

  let {
    status,
    games,
    names,
    onrefresh,
  }: {
    status: LunaStatus | null;
    games: LunaGames | null;
    names: HookName[];
    onrefresh?: () => Promise<void> | void;
  } = $props();

  let busy = $state(false);
  let gamesBusy = $state(false);
  let msg = $state("");
  let gamesMsg = $state("");

  const unregisteredNames = $derived(names.filter((n) => !n.registered));

  const pill = (s: LunaStatus | null) => {
    if (!s?.available) return "unavailable";
    if (s.connected) return "connected";
    if (s.serverUp) return "server up";
    if (s.processRunning) return "luna running";
    return "offline";
  };

  const settle = async () => {
    await onrefresh?.();
  };

  const setMode = async (mode: HookMode) => {
    busy = true; msg = "";
    try {
      const s = await luna.setMode(mode);
      msg = s ? `Hook mode saved: ${mode}.` : "Could not change the hook mode.";
    } catch (e) {
      msg = `Hook mode failed: ${(e as Error).message}`;
    }
    busy = false;
    await settle();
  };

  const reconnect = async () => {
    busy = true; msg = "";
    try {
      const s = await luna.reconnect();
      msg = s?.connected ? "Reconnected to Luna." : "Reconnect requested — Luna is not answering yet.";
    } catch (e) {
      msg = `Reconnect failed: ${(e as Error).message}`;
    }
    busy = false;
    await settle();
  };

  const launch = async () => {
    busy = true; msg = "";
    try {
      const r = await luna.launch();
      msg = r.message || r.status;
    } catch (e) {
      msg = `Start failed: ${(e as Error).message}`;
    }
    busy = false;
    await settle();
  };

  const showLuna = async () => {
    gamesBusy = true; gamesMsg = "";
    try {
      const r = await luna.focus();
      gamesMsg = r.message || r.status;
    } catch (e) {
      gamesMsg = `Show Luna failed: ${(e as Error).message}`;
    }
    gamesBusy = false;
    await settle();
  };

  const startWithGame = async (uid: string) => {
    gamesBusy = true; gamesMsg = "";
    try {
      const r = await luna.startGame(uid);
      gamesMsg = r.message || r.status;
      // Luna needs a moment to boot before its websocket answers.
      setTimeout(() => void settle(), 4000);
    } catch (e) {
      gamesMsg = `Start failed: ${(e as Error).message}`;
    }
    gamesBusy = false;
    await settle();
  };

  const refresh = async () => {
    gamesBusy = true; gamesMsg = "";
    await settle();
    gamesBusy = false;
  };
</script>

<section class="luna-panel">
  <header class="page-head">
    <div>
      <h2>Luna Hook</h2>
      <p class="subtitle">External LunaTranslator text stream · clipboard keeps working when Luna is closed</p>
    </div>
    <span class="pill" class:ok={status?.connected}>{pill(status)}</span>
  </header>

  <div class="section">
    <div class="panel-head">
      <h3>Connection</h3>
    </div>
    {#if status?.available}
      <div class="row">
        <label class="inline">
          <span class="k">Mode</span>
          <select
            class="field sm"
            value={status.mode}
            onchange={(e) => setMode((e.target as HTMLSelectElement).value as HookMode)}
            disabled={busy}
          >
            <option value="both">both (dedup)</option>
            <option value="luna">luna only</option>
            <option value="clipboard">clipboard only</option>
          </select>
        </label>
        <button class="ghost" onclick={reconnect} disabled={busy}>{busy ? "…" : "Reconnect"}</button>
        <button
          class="ghost"
          onclick={launch}
          disabled={busy || !status.canLaunch}
          title={status.canLaunch
            ? `Start ${status.lunaExe}`
            : "Set the LunaTranslator executable under Settings to enable this button"}
        >Start Luna</button>
      </div>
      <div class="row">
        <span class="k">Endpoint</span>
        <span class="mono small">{status.host}:{status.port}</span>
        <span class="k">Adapter</span>
        <span>{status.adapterRunning ? (status.connected ? "listening" : "reconnecting") : "stopped"}</span>
      </div>
      <div class="row">
        <span class="k">Frames</span><span>{status.received}</span>
        <span class="k">Dropped</span><span>{status.dropped}</span>
        {#if status.lastFiltered}<span class="k">Last drop</span><span>{status.lastFiltered}</span>{/if}
      </div>
      {#if status.lastLine}
        <div class="mono small wrap">
          last: {status.lastLine.speaker ?? "narrator"} — {status.lastLine.text}
        </div>
      {:else if status.lastRaw}
        <div class="mono small wrap">last raw: {status.lastRaw}</div>
      {/if}
      {#if status.lastError}<p class="err">{status.lastError}</p>{/if}
      {#if status.processes.length}
        <span class="hint mono small">detected: {status.processes.join(", ")}</span>
      {/if}
      {#if unregisteredNames.length}
        <span class="hint">
          {unregisteredNames.length} unregistered name(s):
          {unregisteredNames.map((n) => `${n.name}${n.count ? ` (${n.count})` : ""}`).join(", ")}
          — add them under Characters to give them a voice.
        </span>
      {/if}
      {#if status.hint}<p class="hint">{status.hint}</p>{/if}
      {#if msg}<span class="hint">{msg}</span>{/if}
    {:else}
      <p class="hint">Luna is not reachable from the backend. The clipboard keeps working; start NovaTTS and reload.</p>
    {/if}
  </div>

  <div class="section">
    <div class="panel-head">
      <h3>Game attach</h3>
      <span class="pill" class:ok={!!status?.processRunning}>
        {status?.processRunning ? "luna running" : "luna closed"}
      </span>
    </div>
    {#if games?.available}
      <p class="hint">
        NovaTTS can start Luna together with a game from Luna's own list. Attaching a game
        that is already running stays a step inside Luna's window — Luna has no external
        attach command.
      </p>
      {#if games.windows.length}
        <span class="k">Running now — in Luna's game list</span>
        {#each games.windows.slice(0, 4) as w (w.pid)}
          <div class="row">
            <span class="mono small wrap">{w.title}</span>
            <span class="k">{w.name} · {w.lunaTitle}</span>
          </div>
        {/each}
      {:else if games.otherWindows.length}
        <span class="k">Running windows not in Luna's game list</span>
        {#each games.otherWindows.slice(0, 2) as w (w.pid)}
          <div class="row">
            <span class="mono small wrap">{w.title}</span>
            <span class="k">{w.name}</span>
          </div>
        {/each}
        <span class="hint">
          Add the game once in Luna's game manager so NovaTTS recognises it next time.
        </span>
      {:else}
        <span class="hint">No game window detected right now.</span>
      {/if}
      <div class="row">
        <button class="ghost" onclick={showLuna} disabled={gamesBusy || !status?.processRunning}>
          Show Luna
        </button>
        <span class="hint">then use Luna's “Attach process” on the game.</span>
      </div>
      {#if games.games.length}
        <span class="k">Luna's game list ({games.games.length})</span>
        {#each games.games.slice(0, 8) as g (g.uid)}
          <div class="row">
            <span class="mono small">{g.title}</span>
            {#if g.running}<span class="k">running</span>{/if}
            <button
              class="ghost"
              onclick={() => startWithGame(g.uid)}
              disabled={gamesBusy || g.running || !status?.lunaExeExists || !!status?.processRunning}
              title={g.running
                ? "This game is already running — attach it inside Luna"
                : "Start LunaTranslator and let Luna launch and hook this game (--Exec)"}
            >Start with Luna</button>
          </div>
        {/each}
        {#if games.games.length > 8}
          <span class="hint">…and {games.games.length - 8} more in Luna's game manager.</span>
        {/if}
      {:else if games.storeError}
        <span class="hint">{games.storeError}</span>
      {/if}
      <div class="row">
        <button class="ghost" onclick={refresh} disabled={gamesBusy}>
          {gamesBusy ? "…" : "Refresh games"}
        </button>
        {#if games.storeFile}<span class="mono small wrap">{games.storeFile}</span>{/if}
      </div>
      {#if games.hint}<p class="hint">{games.hint}</p>{/if}
      {#if gamesMsg}<span class="hint">{gamesMsg}</span>{/if}
    {:else}
      <p class="hint">Game detection is not available from this backend.</p>
    {/if}
  </div>
</section>

<style>
  .luna-panel{ display:flex; flex-direction:column; gap:0.85rem; max-width:900px; }
  .panel-head{ display:flex; justify-content:space-between; align-items:center; gap:1rem; flex-wrap:wrap; }
  .section h3{ font-size:0.98rem; }
  .pill{ font-size:0.72rem; font-weight:650; padding:0.2rem 0.55rem; border-radius:999px; background:var(--danger-bg); border:1px solid var(--danger-border); color:var(--danger-fg); }
  .pill.ok{ background:var(--ok-bg); border-color:var(--ok-border); color:var(--ok-fg); }
  .row{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; }
  .inline{ display:flex; align-items:center; gap:0.35rem; }
  .k{ color:var(--muted-foreground); font-size:0.82rem; white-space:nowrap; }
  .field.sm{ flex:0 1 130px; max-width:130px; min-width:110px; }
  .mono.small{ font-family:ui-monospace,monospace; font-size:0.76rem; color:var(--muted-foreground); }
  .mono.small.wrap{ word-break:break-all; line-height:1.4; }
  .err{ color:var(--danger); font-size:0.82rem; margin:0; word-break:break-all; background:var(--danger-bg); border:1px solid var(--danger-border); border-radius:8px; padding:0.5rem 0.65rem; }
  .hint{ color:var(--muted-foreground); font-size:0.82rem; }
</style>