<script lang="ts">
  import { onMount } from "svelte";
  import { api, type AutoForwardStatus } from "../api";
  import { openCutter } from "../cutter/tauri";
  import { luna } from "../luna";
  import type { PathStatus, SettingsData, SettingsResponse } from "../types";
  import PathField from "./PathField.svelte";
  import { applyTheme, loadTheme, THEMES, type ThemeId } from "../theme";

  let { onrunsetup = () => {} }: { onrunsetup?: () => void } = $props();

  let data: SettingsResponse | null = $state(null);
  let form: Partial<SettingsData> = $state({});
  let pathStatus: Record<string, PathStatus> = $state({});
  let err = $state("");
  let info = $state("");
  let saving = $state(false);
  let testing = $state(false);
  let converting = $state(false);
  let theme = $state<ThemeId>(loadTheme());
  let convertForce = $state(false);

  let af: AutoForwardStatus | null = $state(null);
  let afWindows: string[] = $state([]);
  let afBusy = $state(false);
  let afMsg = $state("");

  let hookBusy = $state(false);
  let hookMsg = $state("");

  const testLuna = async () => {
    hookBusy = true; hookMsg = "";
    try {
      const s = await luna.status();
      hookMsg = s.available ? s.hint : "Backend not reachable — start NovaTTS first.";
    } catch (e) {
      hookMsg = `Test failed: ${(e as Error).message}`;
    }
    hookBusy = false;
  };

  const loadAutoForward = async () => {
    try {
      af = await api.autoForwardStatus();
    } catch (e) {
      afMsg = `Auto-forward status unavailable: ${(e as Error).message}`;
    }
  };

  const saveAutoForward = async () => {
    afBusy = true; afMsg = ""; err = "";
    try {
      af = await api.setAutoForward({
        target: (form.auto_forward_target ?? "").toString(),
        delay: Number(form.auto_forward_delay ?? 1),
        enabled: form.auto_forward_enabled === true,
      });
      afMsg = af.enabled ? "Auto-forward enabled." : "Auto-forward saved (off).";
    } catch (e) {
      err = (e as Error).message;
    }
    afBusy = false;
  };

  const toggleAutoForward = async () => {
    afBusy = true; afMsg = ""; err = "";
    try {
      af = await api.toggleAutoForward();
      form.auto_forward_enabled = af.enabled;
    } catch (e) {
      err = (e as Error).message;
    }
    afBusy = false;
  };

  const captureAutoForwardTarget = async () => {
    afBusy = true; afMsg = ""; err = "";
    try {
      const r = await api.captureAutoForwardTarget();
      af = r;
      if (r.title) {
        form.auto_forward_target = r.title;
        afMsg = `Target captured: ${r.title}`;
      } else {
        afMsg = "No foreground X11 window could be captured. Click the game first, or pick a window below.";
      }
    } catch (e) {
      err = (e as Error).message;
    }
    afBusy = false;
  };

  const listAutoForwardWindows = async () => {
    afBusy = true; afMsg = ""; err = "";
    try {
      const r = await api.autoForwardWindows();
      afWindows = r.windows;
      afMsg = r.windows.length
        ? `${r.windows.length} X11/Xwayland window(s) visible.`
        : "No X11/Xwayland windows visible. Native Wayland windows cannot be targeted.";
    } catch (e) {
      err = (e as Error).message;
    }
    afBusy = false;
  };

  const testAutoForward = async () => {
    afBusy = true; afMsg = ""; err = "";
    try {
      const r = await api.testAutoForward();
      afMsg = r.ok
        ? `Test keystroke sent (${r.method}${r.wid ? `, window ${r.wid}` : ""}).`
        : `Test failed: ${r.reason ?? "unknown error"}`;
    } catch (e) {
      err = (e as Error).message;
    }
    afBusy = false;
  };

  const load = async () => {
    try {
      const raw = await api.settings();
      // Robust fallback: settings response structure may vary
      const response = raw as any;
      data = {
        settings: response?.settings || response || {},
        path_status: response?.path_status || {},
        env_file: response?.env_file || "unknown",
      };
      form = { ...data.settings };
      pathStatus = data.path_status || {};
      err = "";
    } catch (e) {
      err = `Failed to load settings: ${(e as Error).message}`;
      console.error("Settings load error:", e);
      data = null;
      // Provide empty fallback so UI doesn't break
      form = {};
      pathStatus = {};
    }
  };

  const save = async () => {
    saving = true; err = ""; info = "";
    try {
      const res = await api.updateSettings(form);
      info = "Settings saved to .env — hook changes apply now; engine paths need a restart.";
      pathStatus = res.path_status;
      form = { ...res.settings };
    } catch (e) {
      err = (e as Error).message;
    }
    saving = false;
  };

  const testTts = async () => {
    testing = true; err = ""; info = "";
    try {
      await api.testTts();
      info = "TTS test OK — audio queued.";
    } catch (e) {
      err = (e as Error).message;
    }
    testing = false;
  };

  const openLog = async () => {
    err = "";
    try {
      const r = await api.openClipboardLog();
      info = `Opened raw clipboard log: ${r.path}`;
    } catch (e) {
      err = (e as Error).message;
    }
  };

  const clearLog = async () => {
    err = "";
    try {
      await api.clearClipboardLog();
      info = "Raw clipboard log cleared.";
    } catch (e) {
      err = (e as Error).message;
    }
  };

  const convertSamples = async () => {
    converting = true; err = ""; info = "";
    try {
      const r = await api.convertSamples(convertForce);
      if (r.failed > 0) {
        err = `${r.failed} conversion(s) failed: ${(r.errors ?? []).slice(0, 3).join(" | ")}`;
      }
      info = `Converted ${r.converted}/${r.total} wav(s), skipped ${r.skipped}. Pairs available: ${r.import_status?.pairs ?? "?"} (unpaired: ${r.import_status?.unpaired ?? "?"}). Restart Qwen engine to register them.`;
    } catch (e) {
      err = (e as Error).message;
    }
    converting = false;
  };

  const openPerfectCut = async () => {
    err = ""; info = "";
    try {
      const wasOpen = await openCutter();
      info = wasOpen
        ? "Perfect Cut was already open — brought to the front."
        : "Perfect Cut opened in its own window.";
    } catch (e) {
      err = (e as Error).message;
    }
  };

  const exists = (key: string) => pathStatus[key]?.exists ?? false;

  onMount(() => {
    load();
    loadAutoForward();
  });
</script>

<section class="panel">
  <header class="page-head">
    <div>
      <h2>Settings</h2>
      <p class="subtitle">Qwen engine paths, samples dir, general config</p>
    </div>
    <span class="pill">{data?.env_file ?? "…"}</span>
  </header>

  {#if err}<p class="callout error">{err}</p>{/if}
  {#if info}<p class="callout info">{info}</p>{/if}

  <div class="section">
    <h3>Appearance</h3>
    <p class="muted small">
      Choose a theme. Status marks (✓/✗) and lamps follow the theme, so a
      green lamp always means "ok" in whatever palette you pick. The choice
      is saved on this machine and also applies to the Perfect Cut window.
    </p>
    <label class="field-row">
      <span class="fk">Theme</span>
      <select
        aria-label="Theme"
        value={theme}
        onchange={(e) => { theme = applyTheme((e.currentTarget as HTMLSelectElement).value as ThemeId); }}
      >
        {#each THEMES as t}
          <option value={t.id}>{t.label}</option>
        {/each}
      </select>
    </label>
    <span class="muted small">{THEMES.find((t) => t.id === theme)?.description ?? ""}</span>
    <div class="theme-preview" aria-hidden="true">
      {#each THEMES as t}
        <button
          type="button"
          class="ghost theme-swatch"
          class:selected={theme === t.id}
          title={t.label}
          onclick={() => { theme = applyTheme(t.id); }}
        >
          <span class="sw" style="background:{t.swatches[0]}"></span>
          <span class="sw" style="background:{t.swatches[1]}"></span>
          <span class="sw" style="background:{t.swatches[2]}"></span>
          <span class="check-mark" class:ok={theme === t.id}>{theme === t.id ? "✓" : ""}</span>
        </button>
      {/each}
    </div>
  </div>

  <div class="section">
    <h3>Qwen Engine</h3>
    <div class="form-grid">
      <PathField
        label="tts-server binary"
        kind="exe"
        bind:value={form.qwen_bin}
        placeholder="path to tts-server.exe"
        status={pathStatus.qwen_bin}
      />
      <PathField
        label="Model (.gguf)"
        kind="model"
        bind:value={form.qwen_model}
        placeholder="path to model"
        status={pathStatus.qwen_model}
      />
      <PathField
        label="Codec (.gguf)"
        kind="model"
        bind:value={form.qwen_codec}
        placeholder="path to codec"
        status={pathStatus.qwen_codec}
      />
      <PathField
        label="qwen-codec binary"
        kind="exe"
        bind:value={form.qwen_codec_bin}
        placeholder="auto = next to tts-server.exe"
        status={pathStatus.qwen_codec_bin}
      />
      <label class="field-row">
        <span class="fk">Server URL</span>
        <input class="field" bind:value={form.qwen_url} placeholder="http://127.0.0.1:8080" />
      </label>
      <label class="field-row">
        <span class="fk">Default voice</span>
        <input class="field" bind:value={form.qwen_default_voice} placeholder="empty = model built-in voice" />
      </label>
      <label class="field-row">
        <span class="fk">Extra args</span>
        <input class="field" bind:value={form.qwen_extra_args} placeholder="--alias qwen3-tts" />
      </label>
      <label class="field-row">
        <span class="fk">Timeout (s)</span>
        <input class="field sm" type="number" bind:value={form.qwen_timeout} min="10" max="600" step="10" />
      </label>
    </div>
    <div class="actions">
      <button class="ghost" onclick={onrunsetup}>Run setup wizard…</button>
    </div>
  </div>

  <div class="section">
    <h3>Voice Design (experimenteel)</h3>
    <label class="chk"><input type="checkbox" bind:checked={form.voice_design_enabled} /> Inschakelen (opt-in — standaard uit)</label>
    <div class="form-grid">
      <PathField
        label="Voicedesign model (.gguf)"
        kind="model"
        bind:value={form.qwen_voicedesign_model}
        placeholder="qwen-talker-1.7b-voicedesign-Q8_0.gguf"
        status={pathStatus.qwen_voicedesign_model}
      />
      <PathField
        label="qwen-tts binary"
        kind="exe"
        bind:value={form.qwen_tts_bin}
        placeholder="auto = next to tts-server.exe"
        status={pathStatus.qwen_tts_bin}
      />
      <PathField
        label="Output folder"
        kind="dir"
        bind:value={form.voice_design_dir}
        placeholder="data/voice_design"
        status={pathStatus.voice_design_dir}
      />
    </div>
    <p class="muted small">Genereert los van de draaiende engine via <code>qwen-tts.exe --instruct …</code>; de base server blijft ongemoeid.</p>
  </div>

  <div class="section">
    <h3>Voice Samples</h3>
    <div class="form-grid">
      <PathField
        label="Samples directory"
        kind="dir"
        bind:value={form.qwen_samples_dir}
        placeholder="folder with .wav voices"
        status={pathStatus.qwen_samples_dir}
      />
      <label class="field-row">
        <span class="fk">Extra dirs (comma-sep)</span>
        <input class="field" bind:value={form.qwen_samples_dirs_extra} placeholder="optional, comma separated" />
      </label>
    </div>
    <p class="muted small">Pre-extract <code>.spk</code>/<code>.rvq</code> pairs met qwen-codec.exe: importeert sneller bij elke Qwen-start (geen GPU-extractie per stem meer). Wavs zonder pair vallen terug op server-side extractie. Eenmaal omgezet mag de <code>.wav</code> zelfs weg — het paar alleen volstaat.</p>
    <div class="actions">
      <button class="ghost" onclick={convertSamples} disabled={converting}>
        {converting ? "Converting…" : "Pre-extract .spk/.rvq"}
      </button>
      <label class="chk"><input type="checkbox" bind:checked={convertForce} disabled={converting} /> force (alle, ook bestaande)</label>
    </div>
  </div>

  <div class="section">
    <h3>Misc</h3>
    <div class="form-grid">
      <label class="field-row">
        <span class="fk">Emotion sounds dir</span>
        <div class="fv">
          <input class="field" bind:value={form.emotion_sounds_dir} placeholder="C:\Piper\emotion_sounds" />
          <span class="dot" class:ok={exists("emotion_sounds_dir")}>{exists("emotion_sounds_dir") ? "✓" : "✗"}</span>
        </div>
      </label>
      <label class="field-row">
        <span class="fk">Clipboard poll (s)</span>
        <input class="field sm" type="number" bind:value={form.poll_interval} min="0.05" max="2" step="0.05" />
      </label>
      <label class="chk">
        <input type="checkbox" bind:checked={form.strip_renpy_accessibility} />
        Strip Ren'Py HUD lines from the clipboard (e.g. a "Playtime: 27m" clock glued to the dialogue)
      </label>
    </div>
  </div>

  <div class="section">
    <h3>Text hooks (Luna)</h3>
    <p class="muted small">
      NovaTTS reads LunaTranslator's own websocket; Luna stays a separate program that you install and
      start yourself (nothing is bundled). Clipboard lines keep working when Luna is closed. Use
      <code>both</code> so a line delivered by Luna and by the clipboard is spoken once. NovaTTS can
      also start Luna together with a game from Luna's own list; attaching an already running game
      stays a step inside Luna.
    </p>
    <div class="form-grid">
      <label class="field-row">
        <span class="fk">Hook mode</span>
        <select class="field" bind:value={form.hook_mode}>
          <option value="both">both — Luna + clipboard (dedup)</option>
          <option value="luna">luna — websocket only</option>
          <option value="clipboard">clipboard — RenPy/Luna clipboard only</option>
        </select>
      </label>
      <label class="field-row">
        <span class="fk">Luna websocket URL</span>
        <input
          class="field"
          bind:value={form.luna_ws_url}
          placeholder="ws://127.0.0.1:2333/api/ws/text/origin"
          spellcheck="false"
        />
      </label>
      <label class="field-row">
        <span class="fk">Actor name codes</span>
        <input
          class="field"
          bind:value={form.actor_names}
          placeholder="1=Rick,2=Otsu — RPG Maker \n[1] placeholders"
          spellcheck="false"
        />
      </label>
      <PathField
        label="LunaTranslator executable"
        kind="exe"
        bind:value={form.luna_exe}
        placeholder="optional — enables Start Luna and game detection"
      />
      <label class="field-row">
        <span class="fk">Dedup window (s)</span>
        <input class="field sm" type="number" bind:value={form.hook_dedup_window} min="0" max="30" step="0.5" />
      </label>
    </div>
    <div class="actions">
      <button class="ghost" onclick={testLuna} disabled={hookBusy}>{hookBusy ? "…" : "Test Luna connection"}</button>
      {#if hookMsg}<span class="muted small">{hookMsg}</span>{/if}
    </div>
  </div>

  <div class="section">
    <h3>Auto-forward (RenPy)</h3>
    <p class="muted small">
      Sends Space to the game window after each clipboard line finishes, so RenPy advances to the next line.
      Linux uses <code>xdotool</code> and can only reach X11/Xwayland windows — native Wayland games cannot receive synthetic input.
      Set a target window title; the toggle is applied immediately.
    </p>
    {#if af}
      <p class="muted small">
        Platform: {af.platform}{af.wayland ? " (Wayland session)" : ""} · xdotool: {af.xdotool ? "found" : "missing"}
        {#if !af.available} · <strong>{af.reason}</strong>{/if}
        {#if af.available && af.reason} · {af.reason}{/if}
      </p>
    {/if}
    <label class="chk">
      <input
        type="checkbox"
        bind:checked={form.auto_forward_enabled}
        onchange={saveAutoForward}
        disabled={afBusy || !af?.available}
      />
      Enable auto-forward
    </label>
    <div class="form-grid">
      <label class="field-row">
        <span class="fk">Target window title</span>
        <div class="fv">
          <input class="field" bind:value={form.auto_forward_target} placeholder="e.g. MyGame — case-insensitive substring" />
          <button class="ghost" onclick={captureAutoForwardTarget} disabled={afBusy || !af?.can_capture}>Capture</button>
        </div>
      </label>
      {#if afWindows.length}
        <label class="field-row">
          <span class="fk">Visible X11/Xwayland windows</span>
          <select class="field" bind:value={form.auto_forward_target}>
            <option value="">— pick a window —</option>
            {#each afWindows as w}
              <option value={w}>{w}</option>
            {/each}
          </select>
        </label>
      {/if}
      <label class="field-row">
        <span class="fk">Delay after line (s)</span>
        <input class="field sm" type="number" bind:value={form.auto_forward_delay} min="0.1" max="30" step="0.1" />
      </label>
    </div>
    <div class="actions">
      <button onclick={saveAutoForward} disabled={afBusy}>Apply target &amp; delay</button>
      <button class="ghost" onclick={listAutoForwardWindows} disabled={afBusy}>List windows</button>
      <button class="ghost" onclick={testAutoForward} disabled={afBusy || !af?.can_test}>Send test Space</button>
    </div>
    {#if afMsg}<p class="muted small">{afMsg}</p>{/if}
  </div>

  <div class="actions">
    <button onclick={save} disabled={saving}>{saving ? "Saving…" : "Save to .env"}</button>
    <button class="ghost" onclick={testTts} disabled={testing}>{testing ? "Testing…" : "Test TTS"}</button>
    <button class="ghost" onclick={load} disabled={saving || testing}>Reload</button>
  </div>

  <div class="section">
    <h3>Tools</h3>
    <p class="muted small">Perfect Cut is a separate window — it is deliberately not in the sidebar, so it stays out of the way until you are prepping samples.</p>
    <div class="actions">
      <button class="ghost" onclick={openPerfectCut}>Open Perfect Cut</button>
    </div>
  </div>

  <div class="section">
    <h3>Clipboard raw log</h3>
    <p class="muted small">Every clipboard capture is written verbatim before any filtering, so you can copy the exact source text when tuning regex/filters (e.g. variable-length “aaaah”).</p>
    <div class="actions">
      <button onclick={openLog}>Open log</button>
      <button class="ghost" onclick={clearLog}>Clear</button>
    </div>
  </div>
</section>

<style>
  .panel{ display:flex; flex-direction:column; gap:1rem; max-width:860px; }
  .pill{ align-self:center; font-family:ui-monospace,monospace; max-width:340px; overflow:hidden; text-overflow:ellipsis; }
  .muted{ color:var(--muted-foreground); } .small{ font-size:0.8rem; }
  .chk{ display:flex; align-items:center; gap:0.4rem; font-size:0.82rem; color:var(--muted-foreground); cursor:pointer; }
  .chk input{ accent-color:var(--accent); }
  .form-grid{ display:flex; flex-direction:column; gap:0.65rem; }
  .fk{ font-size:0.78rem; color:var(--muted-foreground); font-weight:550; text-transform:uppercase; letter-spacing:0.04em; }
  .fv{ display:flex; gap:0.5rem; align-items:center; }
  .fv .field{ flex:1; }
  .field{ width:100%; font-family:ui-monospace,monospace; }
  .field.sm{ max-width:100px; width:auto; flex:0 1 100px; }
  .dot{ font-size:0.8rem; font-weight:700; color:var(--danger); min-width:1.2rem; text-align:center; }
  .dot.ok{ color:var(--ok); }
  .actions{ display:flex; gap:0.5rem; flex-wrap:wrap; align-items:center; }
  .theme-preview{ display:flex; gap:0.5rem; flex-wrap:wrap; }
  .theme-swatch{ display:inline-flex; align-items:center; gap:0.3rem; padding:0.4rem 0.55rem; }
  .theme-swatch.selected{ border:1px solid var(--accent-border); box-shadow:0 0 0 2px var(--accent-ring); }
  .sw{ width:14px; height:14px; border-radius:3px; border:1px solid var(--border-strong); display:inline-block; }
</style>
