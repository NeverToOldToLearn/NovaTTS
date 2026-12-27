<script lang="ts">
  import { onMount } from "svelte";
  import { api } from "../api";
  import type { Speaker, SpeakersResponse } from "../types";

  let speakers: Record<string, Speaker> = $state({});
  let voices: string[] = $state([]);
  let stale: { speaker: string; voice: string }[] = $state([]);
  let voiceUsed: Record<string, string[]> = $state({});
  let qwenOnline = $state(false);
  let samplesDir = $state("");
  let fallback: string = $state("Narrator");
  let newName = $state("");
  let err = $state("");
  let info = $state("");
  /** "Name: ..." prefixes the strict parser refused — one-click linkable. */
  let candidates: { name: string; count: number }[] = $state([]);
  let previewBusy: string | null = $state(null);
  let previewText = $state("The quick brown fox jumps over the lazy dog.");
  let showAdvanced = $state(false);
  let showVoices = $state(false);
  let editing: string | null = $state(null);
  let editVal = $state("");
  let dragOver = $state(false);
  let fileInput: HTMLInputElement | undefined = $state(undefined);
  let refTextFallback = $state("");
  let pollId: ReturnType<typeof setInterval> | null = null;

  const load = async () => {
    const [sp, st, vs] = await Promise.all([api.speakers(), api.status(), api.voices()]);
    // Proposals are a nice-to-have: an older backend without the endpoint
    // must not break the whole panel, so this one tolerates failure.
    try {
      const cand = await api.speakerCandidates();
      candidates = cand.candidates ?? [];
    } catch {
      candidates = [];
    }
    speakers = (sp as unknown as SpeakersResponse).speakers ?? (sp as Record<string, Speaker>);
    voices = vs.voices ?? st.voices ?? [];
    stale = st.stale_mappings ?? [];
    voiceUsed = (st as unknown as { voice_used_by?: Record<string, string[]> }).voice_used_by ?? {};
    qwenOnline = vs.qwen_online ?? st.qwen ?? false;
    fallback = (sp as unknown as SpeakersResponse).fallback ?? "Narrator";
    try {
      const cfg = await api.settings();
      samplesDir = cfg.settings.qwen_samples_dir ?? "";
    } catch {
      samplesDir = "";
    }
  };
  const isStale = (name: string, voice: string) => stale.some((s) => s.speaker === name && s.voice === voice);

  const addSpeaker = async () => {
    err = ""; const n = newName.trim(); if (!n) return;
    try { await api.createSpeaker(n); newName = ""; info = `Added ${n}`; await load(); } catch (e) { err = (e as Error).message; }
  };
  /** Link a suggested name: registers it as a character (same path as Add). */
  const linkCandidate = async (name: string) => {
    err = ""; info = "";
    try { await api.createSpeaker(name); info = `Linked ${name} as a character`; await load(); }
    catch (e) { err = (e as Error).message; }
  };
  const patchVoice = async (name: string, voice: string) => {
    err = "";
    try { await api.updateSpeaker(name, { voice }); info = `${name} → ${voice || "(default)"}`; await load(); }
    catch (e) { err = (e as Error).message; }
  };
  const delSpeaker = async (name: string) => {
    if (name === fallback) return;
    err = "";
    try { await api.deleteSpeaker(name); info = `Removed ${name}`; await load(); }
    catch (e) { err = (e as Error).message; }
  };
  const doRename = async (old: string) => {
    const nn = editVal.trim(); if (!nn || nn === old) { editing = null; return; }
    try { await api.renameSpeaker(old, nn); editing = null; info = `Renamed ${old} → ${nn}`; await load(); }
    catch (e) { err = (e as Error).message; }
  };
  let fixing = $state(false);
  const fixMissing = async (speaker?: string) => {
    fixing = true; err = ""; info = "";
    try {
      const r = await api.fixMissingVoices(speaker ?? "");
      const parts = r.fixed.map((f) => `${f.speaker}: ${f.from} → ${f.to}`);
      info = parts.length
        ? `Reassigned ${parts.join(" · ")} (saved)`
        : "Nothing to fix — no missing voices.";
      await load();
    } catch (e) { err = (e as Error).message; }
    fixing = false;
  };

  const preview = async (voice: string) => {
    if (!voice) return;
    previewBusy = voice; err = ""; info = "";
    try { const r = await api.previewVoice(voice, previewText); info = `Queued ${r.voice}`; }
    catch (e) { err = (e as Error).message; } finally { previewBusy = null; }
  };
  const cloneFiles = async (files: FileList | File[]) => {
    const list = Array.from(files).filter((f) => f.name.toLowerCase().endsWith(".wav"));
    if (!list.length) { err = "No .wav selected."; return; }
    err = ""; info = ""; let ok = 0, fail = 0;
    for (const file of list) {
      const voiceName = file.name.replace(/\.wav$/i, "");
      const txtName = voiceName + ".txt";
      let refText = "";
      const sib = Array.from(files).find((f) => f.name.toLowerCase() === txtName.toLowerCase());
      if (sib) refText = (await sib.text()).trim();
      else if (refTextFallback.trim()) refText = refTextFallback.trim();
      try { const buf = new Uint8Array(await file.arrayBuffer()); await api.cloneVoiceFromBytes(voiceName, buf, refText); ok++; }
      catch (e) { fail++; err = (e as Error).message; }
    }
    info = `Cloned ${ok}${fail ? `, ${fail} failed` : ""}`; await load();
  };
  const onFileInput = async (e: Event) => {
    const i = e.target as HTMLInputElement; if (i.files?.length) await cloneFiles(i.files); i.value = "";
  };
  const onDrop = async (e: DragEvent) => { dragOver = false; if (e.dataTransfer?.files.length) await cloneFiles(e.dataTransfer.files); };

  onMount(() => { load(); pollId = setInterval(load, 4000); return () => { if (pollId) clearInterval(pollId); }; });
</script>

<section class="panel">
  <header class="page-head">
    <div>
      <h2>Characters</h2>
      <p class="subtitle">Voices per character · live from clipboard & game save</p>
    </div>
    <span class="pill">{Object.keys(speakers).length} speakers · {voices.length} voices {qwenOnline ? "● online" : "○ offline"}</span>
  </header>

  {#if stale.length}
    <div class="banner">
      ⚠ {stale.length} speaker(s) point to missing voices — pick a voice below, or let the
      round-robin assign the next available one for you.
      <button class="ghost small" onclick={() => fixMissing()} disabled={fixing}>{fixing ? "…" : "Fix all missing"}</button>
    </div>
  {/if}
  {#if err}<p class="callout error">{err}</p>{/if}
  {#if info}<p class="callout info">{info}</p>{/if}

  {#if candidates.length}
    <div class="cand-box">
      <div class="cand-head">
        <span class="cand-title">Detected names — not linked yet</span>
        <span class="muted small">Lines like “Naam: …” where the parser stayed cautious. Press link to add them as a character.</span>
      </div>
      <ul class="cand-list">
        {#each candidates as c (c.name)}
          <li>
            <span class="sname">{c.name}</span>
            <span class="badge" title={`Seen ${c.count} time(s)`}>{c.count}×</span>
            <button class="ghost small" title="Link this name as a character" onclick={() => linkCandidate(c.name)}>Link</button>
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  <div class="add-row">
    <input class="field" bind:value={newName} placeholder="New character name…" onkeydown={(e) => e.key === "Enter" && addSpeaker()} />
    <button onclick={addSpeaker} disabled={!newName.trim()}>Add</button>
  </div>

  <div class="table-wrap">
  <div class="grid-head" aria-hidden="true"><span>Character</span><span>Voice</span><span></span></div>
  <ul class="rows">
      {#each Object.values(speakers).sort((a,b)=>a.name.localeCompare(b.name)) as s (s.name)}
        <li class:fallback={s.name===fallback} class:stale={isStale(s.name, s.voice)} class:unassigned={!s.voice} class:open={editing===s.name}>
          <div class="name-cell">
            {#if editing===s.name}
              <input class="field sm" bind:value={editVal} onkeydown={(e)=>e.key==="Enter"&&doRename(s.name)} />
              <button class="ghost small" onclick={()=>doRename(s.name)}>Save</button>
              <button class="ghost small" onclick={()=>editing=null}>Cancel</button>
            {:else}
              <span class="sname">{s.name}</span>
              {#if s.name===fallback}<span class="tag">fallback</span>{/if}
              {#if !s.voice}<span class="badge warn" title="No voice assigned — will play as Narrator default">no voice</span>{/if}
              {#if isStale(s.name,s.voice)}<span class="badge err">missing</span>{/if}
              <button class="icon small" title="Rename / fix spelling" onclick={()=>{editing=s.name;editVal=s.name;}}>✎</button>
            {/if}
          </div>
          <div class="voice-cell">
            <select value={s.voice} onchange={(e)=>patchVoice(s.name,(e.target as HTMLSelectElement).value)} aria-label="Voice for {s.name}">
              <option value="">— no voice (Narrator default) —</option>
              {#if s.voice && !voices.includes(s.voice)}<option value={s.voice}>{s.voice} ⚠ missing</option>{/if}
              {#each voices as v (v)}<option value={v}>{v}{voiceUsed[v] ? ` — ${voiceUsed[v].join(", ")}` : ""}</option>{/each}
            </select>
            <button class="icon" title="Preview this voice" disabled={!s.voice || previewBusy!==null} onclick={()=>preview(s.voice)}>{previewBusy===s.voice?"…":"▶"}</button>
          </div>
          <div class="actions">
            {#if s.name!==fallback}<button class="del" title="Remove speaker" onclick={()=>delSpeaker(s.name)}>✕</button>{/if}
            {#if isStale(s.name, s.voice)}<button class="icon small rr" title="Reassign with the next available voice (round-robin, saved)" onclick={()=>fixMissing(s.name)} disabled={fixing}>↻</button>{/if}
          </div>
        </li>
      {/each}
  </ul>
  </div>
  <p class="muted small">Auto-discovered from clipboard. Pick a voice per character — changes apply on next line, no restart.</p>

  <details class="adv" bind:open={showAdvanced}>
    <summary>Advanced — import voices</summary>
    {#if showAdvanced}
      <div class="adv-body">
        <p class="muted small">Voices are cloned samples. Auto-imported from <code>{samplesDir || "the samples folder"}</code> on Qwen start; use below for extras.</p>
        <input class="field" bind:value={refTextFallback} placeholder="Fallback ref_text if no .txt sibling" />
        <!-- svelte-ignore a11y_click_events_have_key_events -->
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div class="dropzone" class:over={dragOver} ondragover={(e)=>{e.preventDefault();dragOver=true;}} ondragleave={()=>dragOver=false} ondrop={(e)=>{e.preventDefault(); onDrop(e);}} onclick={()=>fileInput?.click()}>
          Drop .wav (+ .txt) here or click to browse
        </div>
        <input bind:this={fileInput} type="file" accept=".wav,.txt" multiple hidden onchange={onFileInput} />
      </div>
    {/if}
  </details>

  <details class="adv" bind:open={showVoices}>
    <summary>All voices on engine ({voices.length})</summary>
    {#if showVoices}
      <div class="preview-row">
        <input class="field grow" bind:value={previewText} placeholder="Preview text…" />
        <button class="ghost" onclick={()=>preview(previewText)} disabled={!previewText.trim()}>Test default</button>
      </div>
      {#if voices.length}
        <ul class="voice-list">
          {#each voices as v (v)}<li><span class="vname" title={v}>{v}{voiceUsed[v] ? ` — ${voiceUsed[v].join(", ")}` : ""}</span><button class="ghost" disabled={previewBusy!==null} onclick={()=>preview(v)}>{previewBusy===v?"…":"▶ Preview"}</button></li>{/each}
        </ul>
      {:else}<p class="muted">No voices yet.</p>{/if}
    {/if}
  </details>
</section>

<style>
  .panel{ display:flex; flex-direction:column; gap:0.85rem; max-width:920px; }
  .pill{ align-self:center; font-size:0.78rem; }
  .banner{ background:var(--surface-tint); border:1px solid var(--danger-border); color:var(--danger-fg); border-radius:10px; padding:0.6rem 0.8rem; font-size:0.85rem; }
  .add-row{ display:flex; gap:0.5rem; align-items:center; }
  .add-row .field{ flex:1; min-width:160px; }
  input,select{ border-radius:7px; padding:0.32rem 0.5rem; font-size:0.8rem; }
  .field{ flex:1; } .field.sm{ flex:0 1 160px; max-width:200px; }
  button{ border-radius:7px; padding:0.32rem 0.6rem; font-size:0.8rem; line-height:1.2; white-space:nowrap; }
  button.del{ background:transparent; color:var(--danger); padding:0.35rem 0.55rem; border-radius:8px; } button.del:hover{ background:var(--danger-bg); }
  button.ghost{ font-size:0.82rem; padding:0.38rem 0.75rem; }
  button.ghost.small{ font-size:0.78rem; padding:0.3rem 0.6rem; }
  button.icon{ background:var(--ghost-bg); padding:0.25rem 0.4rem; font-size:0.78rem; min-width:26px; } button.icon.small{ font-size:0.7rem; padding:0.2rem 0.35rem; min-width:24px; }
  .table-wrap{ overflow:hidden; border-radius:12px; border:1px solid var(--border); background:var(--card); }
  .grid-head, .rows li{ display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.5fr) 36px; gap:0.5rem; align-items:center; padding:0.28rem 0.5rem; }
  .grid-head{ color:var(--muted-foreground); font-size:0.70rem; text-transform:uppercase; letter-spacing:0.06em; background:var(--surface-alt); font-weight:600; }
  .rows{ list-style:none; margin:0; padding:0; }
  .rows li{ border-top:1px solid var(--border-subtle); font-size:0.78rem; min-width:0; }
  .rows li.stale{ background:var(--danger-bg); } .rows li.unassigned{ background:var(--surface-selected); } .rows li.fallback .name-cell{ color:var(--muted-foreground); }
  .rows li:hover{ background:var(--surface-hover); }
  .name-cell{ display:flex; gap:0.3rem; align-items:center; flex-wrap:nowrap; min-width:0; overflow:hidden; }
  .sname{ font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; flex:1; }
  .badge{ border-radius:999px; font-size:0.6rem; padding:0.1rem 0.35rem; font-weight:600; white-space:nowrap; }
  .badge.warn{ background:var(--warn-bg); color:var(--warn-strong-fg); border:1px solid var(--warn-border); }
  .badge.err{ background:var(--danger-strong-bg); color:var(--danger-strong-fg); border:1px solid var(--danger-strong-border); }
  .tag{ background:var(--accent); border-radius:999px; font-size:0.6rem; padding:0.1rem 0.35rem; font-weight:600; color:var(--on-accent); white-space:nowrap; }
  .voice-cell{ display:flex; gap:0.3rem; align-items:center; min-width:0; }
  .voice-cell select{ flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; }
  .actions{ display:flex; gap:0.25rem; align-items:center; flex-wrap:nowrap; min-width:0; }
  li.open .name-cell, li.open .actions{ flex-wrap:wrap; }
  .muted{ color:var(--muted-foreground); font-size:0.85rem; } .muted.small{ font-size:0.8rem; margin:0; line-height:1.4; }
  .cand-box{ background:var(--surface-tint); border:1px solid var(--border); border-radius:12px; padding:0.6rem 0.8rem; display:flex; flex-direction:column; gap:0.5rem; }
  .cand-head{ display:flex; gap:0.6rem; align-items:baseline; flex-wrap:wrap; }
  .cand-title{ font-weight:600; font-size:0.85rem; white-space:nowrap; }
  .cand-list{ list-style:none; margin:0; padding:0; display:flex; flex-wrap:wrap; gap:0.4rem; }
  .cand-list li{ display:flex; gap:0.35rem; align-items:center; background:var(--card); border:1px solid var(--border-subtle); border-radius:9px; padding:0.3rem 0.6rem; font-size:0.8rem; }
  .cand-list .sname{ font-weight:600; }
  .cand-list .badge{ background:var(--ghost-bg); color:var(--muted-foreground); }
  .adv{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:0.8rem 1rem; }
  .adv summary{ cursor:pointer; font-size:0.88rem; color:var(--soft-foreground); font-weight:600; list-style:none; display:flex; align-items:center; gap:0.4rem; }
  .adv summary::before{ content:"▶"; font-size:0.65rem; transition:transform 0.15s; display:inline-block; } .adv[open] summary::before{ transform:rotate(90deg); }
  .adv-body{ margin-top:0.7rem; display:flex; flex-direction:column; gap:0.6rem; }
  code{ background:var(--ghost-bg); padding:0.15rem 0.4rem; border-radius:6px; font-size:0.78rem; word-break:break-all; }
  .dropzone{ border:1.5px dashed var(--border-strong); border-radius:10px; padding:1rem; text-align:center; color:var(--muted-foreground); cursor:pointer; font-size:0.88rem; transition:border-color 0.15s, background 0.15s; }
  .dropzone.over{ border-color:var(--accent-soft); background:var(--ghost-bg); color:var(--foreground); } .dropzone:hover{ border-color:var(--accent-border); }
  .preview-row{ display:flex; gap:0.5rem; margin:0.5rem 0 0.6rem; align-items:center; }
  .preview-row input.grow{ flex:1; min-width:160px; }
  .voice-list{ list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:0.35rem; max-height:340px; overflow-y:auto; padding-right:0.2rem; }
  .voice-list li{ display:flex; gap:0.5rem; align-items:center; background:var(--background); border:1px solid var(--border); border-radius:10px; padding:0.45rem 0.6rem; }
  .vname{ flex:1; font-size:0.84rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
</style>
