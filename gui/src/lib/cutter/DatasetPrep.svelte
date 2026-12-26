<script lang="ts">
  // Tab 2 — Dataset Prep (the old VoiceClonePrep-TTS.py).
  //
  // Batch clean (silenceremove + loudnorm → 24 kHz mono PCM16) + whisper
  // transcription, run server-side so it survives closing the window.

  import { onDestroy, onMount } from "svelte";
  import { cutterApi, type BatchInput } from "./api";
  import { pickDir, pickExe, pickModel, openPath } from "./tauri";
  import type { BatchStatus, CutterConfig, CutterTools } from "./types";

  interface Props {
    config: CutterConfig;
    onconfig: (patch: Partial<CutterConfig>) => void;
    onstatus: (msg: string) => void;
  }

  let { config, onconfig, onstatus }: Props = $props();

  const LANGS = ["en", "nl", "de", "fr", "auto"];

  let tools = $state<CutterTools | null>(null);
  let status = $state<BatchStatus | null>(null);
  let logLines = $state<string[]>([]);
  let busy = $state(false);
  let split = $state(true);
  let minSeg = $state(3);
  let maxSeg = $state(12);
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  /** Guards the "batch done" status line so it is announced only once. */
  let announced = false;

  const batch = (): BatchInput => ({
    input_dir: config.input_dir,
    output_dir: config.output_dir,
    whisper_exe: config.whisper_exe,
    whisper_model: config.whisper_model,
    lang: config.lang,
    split,
    min_seg: minSeg,
    max_seg: maxSeg,
  });

  /**
   * Every field pushes its own new value up. The config object is owned by the
   * shell (CutterApp), which applies the patch locally and debounces the POST,
   * so a held key keeps every character instead of only the first one.
   */
  async function refreshTools() {
    try {
      tools = await cutterApi.tools();
    } catch (e) {
      onstatus(`✗ backend unreachable: ${(e as Error).message}`);
    }
  }

  async function autoDetect() {
    try {
      tools = await cutterApi.autoTools();
      onconfig({
        ffmpeg: tools.ffmpeg,
        whisper_exe: tools.whisper_exe,
        whisper_model: tools.whisper_model,
      });
      onstatus("Re-detected ffmpeg and whisper.");
    } catch (e) {
      onstatus(`✗ ${(e as Error).message}`);
    }
  }

  async function test(tool: "ffmpeg" | "whisper_exe") {
    try {
      const r = await cutterApi.testTool(tool);
      onstatus(`${r.ok ? "✓" : "✗"} ${r.path} — ${r.message}`);
    } catch (e) {
      onstatus(`✗ ${(e as Error).message}`);
    }
  }

  // --- run control ------------------------------------------------------

  async function preflight() {
    try {
      const r = await cutterApi.batchPreflight(batch());
      logLines = r.lines;
      return r.ok;
    } catch (e) {
      logLines = [`✗ ${(e as Error).message}`];
      return false;
    }
  }

  async function start() {
    busy = true;
    announced = false;
    logLines = ["running preflight…"];
    if (!(await preflight())) {
      busy = false;
      onstatus("✗ preflight failed.");
      return;
    }
    try {
      await cutterApi.batchStart(batch());
      onstatus("▶ batch started.");
      startPolling();
    } catch (e) {
      logLines = [...logLines, `✗ ${(e as Error).message}`];
      onstatus("✗ could not start the batch.");
    } finally {
      busy = false;
    }
  }

  async function stop() {
    try {
      await cutterApi.batchStop();
      onstatus("⏹ stop requested — finishing the current file.");
    } catch (e) {
      onstatus(`✗ ${(e as Error).message}`);
    }
  }

  async function poll() {
    try {
      status = await cutterApi.batchStatus();
      if (status.lines.length) logLines = status.lines;
    } catch {
      return; // backend busy — try again on the next tick
    }
    if (status.finished && !announced) {
      announced = true;
      onstatus(`🏁 batch done — ✓ ${status.ok} · ✗ ${status.fail}`);
    }
  }

  /**
   * The timer is started once and left running for the life of the tab. It
   * must NOT be cleared when a job ends: `poll()` is also what re-arms
   * progress for the *next* job, and clearing here used to leave the second
   * batch of a session frozen on its first poll.
   */
  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(() => void poll(), 500);
  }

  onMount(() => {
    void (async () => {
      await refreshTools();
      await poll();
    })();
    startPolling();
  });

  onDestroy(() => {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
  });

  // --- pickers ----------------------------------------------------------

  async function browseDir(which: "input_dir" | "output_dir") {
    const p = await pickDir(which === "input_dir" ? "Input dir (wavs)" : "Output dir", config[which]);
    if (p) {
      onconfig({ [which]: p });
      onstatus(`${which} → ${p}`);
    }
  }

  async function browseExe() {
    const p = await pickExe("whisper-cli.exe", config.whisper_exe);
    if (p) onconfig({ whisper_exe: p });
  }

  async function browseModel() {
    const p = await pickModel("Whisper model (.bin)", config.whisper_model);
    if (p) onconfig({ whisper_model: p });
  }

  async function reveal(dir: string) {
    if (!dir) return;
    try {
      await openPath(dir);
    } catch (e) {
      onstatus(`✗ ${(e as Error).message}`);
    }
  }
</script>

<section class="prep">
  <header class="head">
    <div>
      <h2>Dataset Prep</h2>
      <p class="subtitle">Batch clean (silenceremove + loudnorm → 24 kHz mono PCM16) + utterance split + whisper transcription</p>
    </div>
    {#if status?.running}
      <span class="pill running">{status.index}/{status.total}</span>
    {:else if status?.finished}
      <span class="pill">idle</span>
    {/if}
  </header>

  <div class="panel">
    <h3>Folders</h3>
    <label class="f">
      <span>Input dir (wav)</span>
      <div class="fv">
        <input class="mono" value={config.input_dir} oninput={(e) => onconfig({ input_dir: e.currentTarget.value })} placeholder="D:\Samples_Clone\Done" />
        <button class="ghost" onclick={() => browseDir("input_dir")}>Browse…</button>
      </div>
    </label>
    <label class="f">
      <span>Output dir</span>
      <div class="fv">
        <input class="mono" value={config.output_dir} oninput={(e) => onconfig({ output_dir: e.currentTarget.value })} placeholder="D:\Samples_Clone\Reference" />
        <button class="ghost" onclick={() => browseDir("output_dir")}>Browse…</button>
        <button class="ghost" onclick={() => reveal(config.output_dir)} disabled={!config.output_dir}>Open</button>
      </div>
    </label>
  </div>

  <div class="panel">
    <div class="row">
      <h3>Tools</h3>
      <span class="spacer"></span>
      <button class="ghost sm" onclick={autoDetect}>Auto-detect</button>
      <button class="ghost sm" onclick={refreshTools}>Refresh</button>
    </div>
    <label class="f">
      <span>ffmpeg</span>
      <div class="fv">
        <input class="mono" value={config.ffmpeg} oninput={(e) => onconfig({ ffmpeg: e.currentTarget.value })} />
        <span class="dot" class:ok={tools?.ffmpeg_exists}>{tools?.ffmpeg_exists ? "✓" : "✗"}</span>
        <button class="ghost" onclick={() => test("ffmpeg")}>Test</button>
      </div>
    </label>
    <label class="f">
      <span>whisper-cli</span>
      <div class="fv">
        <input class="mono" value={config.whisper_exe} oninput={(e) => onconfig({ whisper_exe: e.currentTarget.value })} />
        <span class="dot" class:ok={tools?.whisper_exe_exists}>{tools?.whisper_exe_exists ? "✓" : "✗"}</span>
        <button class="ghost" onclick={browseExe}>Browse…</button>
        <button class="ghost" onclick={() => test("whisper_exe")}>Test</button>
      </div>
    </label>
    <label class="f">
      <span>whisper model</span>
      <div class="fv">
        <input class="mono" value={config.whisper_model} oninput={(e) => onconfig({ whisper_model: e.currentTarget.value })} />
        <span class="dot" class:ok={tools?.whisper_model_exists}>{tools?.whisper_model_exists ? "✓" : "✗"}</span>
        <button class="ghost" onclick={browseModel}>Browse…</button>
      </div>
    </label>
    <label class="f sm">
      <span>Language</span>
      <div class="fv">
        <select value={config.lang} onchange={(e) => onconfig({ lang: e.currentTarget.value })}>
          {#each LANGS as l}<option value={l}>{l}</option>{/each}
        </select>
      </div>
    </label>
  </div>

  <div class="panel">
    <div class="row">
      <h3>Segments</h3>
    </div>
    <label class="chk">
      <input type="checkbox" bind:checked={split} />
      <span>Split long files into utterances (edgelock) — shorts under <em>min</em> merge into a neighbour</span>
    </label>
    <div class="row">
      <label class="f sm">
        <span>Min (s)</span>
        <input type="number" value={minSeg} min={0.5} max={30} step={0.5} disabled={!split} oninput={(e) => (minSeg = e.currentTarget.valueAsNumber || 3)} />
      </label>
      <label class="f sm">
        <span>Max (s)</span>
        <input type="number" value={maxSeg} min={1} max={60} step={1} disabled={!split} oninput={(e) => (maxSeg = e.currentTarget.valueAsNumber || 12)} />
      </label>
      <span class="spacer"></span>
    </div>
    <p class="muted">Split files become <code>name_001.wav</code> (+ .txt) per utterance. Files that need no split keep their plain name — same output as before.</p>
  </div>

  <div class="panel">
    <div class="row">
      <button onclick={start} disabled={busy || !!status?.running}>▶ Start batch</button>
      <button class="ghost" onclick={stop} disabled={!status?.running}>■ Stop</button>
      <button class="ghost" onclick={preflight}>Preflight</button>
      <span class="spacer"></span>
      {#if status}
        <span class="counts">
          <span class="ok">✓ {status.ok}</span>
          <span class="bad">✗ {status.fail}</span>
          <span class="tot">/ {status.total}</span>
        </span>
      {/if}
    </div>
    {#if status?.total}
      <div class="bar"><div class="fill" style="width:{status.pct}%"></div></div>
      <p class="cur mono">{status.name || "—"}</p>
    {/if}
  </div>

  <div class="panel log">
    <div class="row">
      <h3>Log</h3>
      <span class="spacer"></span>
      <button class="ghost sm" onclick={() => (logLines = [])}>Clear</button>
    </div>
    <pre class="mono">{#each logLines as line, i (i)}{line}
{/each}</pre>
  </div>

  <p class="foot">Files with <code>_clean</code> in the name are skipped. Intermediate WAVs go to a temp dir, never to your input dir.</p>
</section>

<style>
  .prep{ display:flex; flex-direction:column; gap:0.8rem; max-width:900px; }
  .head{ display:flex; justify-content:space-between; align-items:flex-start; gap:1rem; }
  .head h2{ margin:0; font-size:1.2rem; letter-spacing:-0.02em; }
  .subtitle{ margin:0.2rem 0 0; color:var(--muted-foreground); font-size:0.82rem; }
  .pill{ background:var(--card); border:1px solid var(--border); border-radius:999px; padding:0.3rem 0.7rem; font-size:0.75rem; font-family:ui-monospace,monospace; color:var(--muted-foreground); white-space:nowrap; }
  .pill.running{ border-color:var(--accent-border); color:var(--info-fg); }
  .panel{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:0.85rem 1rem; display:flex; flex-direction:column; gap:0.6rem; }
  .panel h3{ margin:0; font-size:0.92rem; letter-spacing:-0.01em; }
  .row{ display:flex; gap:0.5rem; align-items:center; flex-wrap:wrap; }
  .spacer{ flex:1; }
  .f{ display:flex; flex-direction:column; gap:0.2rem; min-width:0; }
  .f.sm{ max-width:180px; }
  .f > span{ font-size:0.7rem; text-transform:uppercase; letter-spacing:0.05em; color:var(--muted-foreground); font-weight:600; }
  .fv{ display:flex; gap:0.4rem; align-items:center; }
  .fv input{ flex:1; min-width:0; }
  .dot{ font-size:0.8rem; font-weight:700; color:var(--danger); min-width:1.1rem; text-align:center; }
  .dot.ok{ color:var(--ok); }
  .counts{ display:flex; gap:0.5rem; font-family:ui-monospace,monospace; font-size:0.8rem; }
  .counts .ok{ color:var(--ok); } .counts .bad{ color:var(--danger); } .counts .tot{ color:var(--faint-foreground); }
  .bar{ height:8px; background:var(--background); border:1px solid var(--border); border-radius:999px; overflow:hidden; }
  .bar .fill{ height:100%; background:var(--accent); transition:width 0.3s ease; }
  .cur{ margin:0; color:var(--muted-foreground); font-size:0.75rem; }
  .log pre{ margin:0; background:var(--background); border:1px solid var(--border); border-radius:9px; padding:0.6rem 0.7rem; max-height:260px; overflow:auto; font-size:0.74rem; line-height:1.45; color:var(--soft-foreground); white-space:pre-wrap; word-break:break-word; }
  .chk{ display:flex; gap:0.5rem; align-items:flex-start; font-size:0.84rem; color:var(--soft-foreground); cursor:pointer; line-height:1.4; }
  .chk input{ accent-color:var(--accent); margin-top:0.2rem; }
  .chk em{ font-style:normal; color:var(--muted-foreground); }
  .muted{ margin:0; color:var(--muted-foreground); font-size:0.78rem; }
  .muted code{ background:var(--ghost-bg); padding:0.05rem 0.3rem; border-radius:4px; font-size:0.72rem; }
  .foot{ margin:0; color:var(--faint-foreground); font-size:0.75rem; }
  .foot code{ background:var(--ghost-bg); padding:0.05rem 0.3rem; border-radius:4px; font-size:0.72rem; }
  input,select{ background:var(--background); border:1px solid var(--control-border); color:var(--foreground); border-radius:9px; padding:0.45rem 0.6rem; font-size:0.85rem; line-height:1.2; }
  input[type="checkbox"]{ padding:0; width:1rem; height:1rem; flex:none; }
  input.mono{ font-family:ui-monospace,monospace; }
  input:focus,select:focus{ outline:none; border-color:var(--accent-border); box-shadow:0 0 0 3px rgba(59,75,143,0.25); }
  button{ background:var(--accent); color:var(--on-accent); border:none; border-radius:9px; padding:0.5rem 0.85rem; cursor:pointer; font-size:0.84rem; font-weight:550; line-height:1; white-space:nowrap; }
  button:hover:not(:disabled){ background:var(--accent-hover); } button:active:not(:disabled){ background:var(--accent-active); }
  button.ghost{ background:var(--ghost-bg); color:var(--foreground); } button.ghost:hover:not(:disabled){ background:var(--surface-hover); }
  button.sm{ padding:0.4rem 0.6rem; font-size:0.76rem; }
  button:disabled{ opacity:0.45; cursor:default; }
</style>
