<script lang="ts">
  import { onMount } from "svelte";
  import Dashboard from "./lib/components/Dashboard.svelte";
  import SpeakersPanel from "./lib/components/SpeakersPanel.svelte";
  import BlacklistPanel from "./lib/components/BlacklistPanel.svelte";
  import SettingsPanel from "./lib/components/SettingsPanel.svelte";
  import VoiceDesignPanel from "./lib/components/VoiceDesignPanel.svelte";
  import SetupWizard from "./lib/components/SetupWizard.svelte";
  import LunaPanel from "./lib/components/LunaPanel.svelte";
  import { api } from "./lib/api";
  import { isDesktop } from "./lib/cutter/tauri";
  import { luna, type HookName, type LunaGames, type LunaStatus } from "./lib/luna";
  import type { SettingsResponse } from "./lib/types";
  import { applyTheme, loadTheme, THEMES, type ThemeId } from "./lib/theme";

  type Tab = "dashboard" | "speakers" | "blacklist" | "luna" | "voicedesign" | "settings";

  let tab = $state<Tab>("dashboard");
  // Opt-in: sidebar-item alleen zichtbaar als voice-design aan staat (default uit).
  let voiceDesignEnabled = $state(false);
  // First-run setup: only when the engine paths do not resolve on this machine.
  let showSetup = $state(false);

  let lunaStatus = $state<LunaStatus | null>(null);
  let lunaGames = $state<LunaGames | null>(null);
  let lunaNames = $state<HookName[]>([]);
  const lunaTabActive = $derived(
    lunaStatus?.available === true &&
      lunaStatus.connected === true &&
      lunaGames?.available === true &&
      (lunaGames.windows.length > 0 || lunaGames.otherWindows.length > 0),
  );

  let fullscreen = $state(false);
  let theme = $state<ThemeId>(loadTheme());
  let windowMsg = $state("");
  let fontScale = $state(1);
  const BASE_FONT_SIZE = 14;
  const FONT_SCALE_KEY = "novatts.fontScale";

  const pathsMissing = (s: SettingsResponse) =>
    (["qwen_bin", "qwen_model", "qwen_codec"] as const).some((k) => !s.path_status?.[k]?.exists);

  const applyFontScale = (value: number, persist = true) => {
    const next = Math.min(2, Math.max(0.75, Math.round(value * 100) / 100));
    fontScale = Number.isFinite(next) ? next : 1;
    document.documentElement.style.fontSize = `${BASE_FONT_SIZE * fontScale}px`;
    if (persist) {
      try { localStorage.setItem(FONT_SCALE_KEY, String(fontScale)); } catch {}
    }
  };

  const setWindowFullscreen = async (requested?: boolean) => {
    windowMsg = "";
    try {
      if (!isDesktop()) {
        // The browser development server has no Tauri window command. The
        // browser Fullscreen API keeps the same toggle usable there.
        if (requested === undefined) {
          fullscreen = Boolean(document.fullscreenElement);
        } else if (requested) {
          await document.documentElement.requestFullscreen();
          fullscreen = Boolean(document.fullscreenElement);
        } else {
          if (document.fullscreenElement) await document.exitFullscreen();
          fullscreen = false;
        }
        return;
      }
      const { invoke } = await import("@tauri-apps/api/core");
      fullscreen = await invoke<boolean>(
        "main_fullscreen",
        requested === undefined ? {} : { fullscreen: requested },
      );
    } catch (e) {
      windowMsg = `Window control unavailable: ${(e as Error).message}`;
    }
  };

  const refreshLuna = async () => {
    try {
      const [status, games, names] = await Promise.all([
        luna.status(),
        luna.games(),
        luna.names().catch(() => []),
      ]);
      lunaStatus = status;
      lunaGames = games;
      lunaNames = names;
    } catch {
      // Keep the clipboard path usable if an older backend lacks a route.
      lunaStatus = null;
      lunaGames = null;
      lunaNames = [];
    }
  };

  const onWindowWheel = (event: WheelEvent) => {
    // Only an explicit Ctrl+wheel gesture changes text size. Normal scrolling
    // remains the content/log scrolling behavior.
    if (!event.ctrlKey || event.deltaY === 0) return;
    event.preventDefault();
    applyFontScale(fontScale + (event.deltaY < 0 ? 0.1 : -0.1));
  };

  const onWindowKey = (event: KeyboardEvent) => {
    if (event.key === "Enter" && event.ctrlKey) {
      // Global hotkey: toggle full screen, same as the sidebar button.
      event.preventDefault();
      void setWindowFullscreen(!fullscreen);
    } else if (event.key === "Escape" && fullscreen) {
      event.preventDefault();
      void setWindowFullscreen(false);
    }
  };

  onMount(() => {
    try {
      const saved = Number(localStorage.getItem(FONT_SCALE_KEY));
      applyFontScale(Number.isFinite(saved) && saved > 0 ? saved : 1, false);
    } catch {
      applyFontScale(1, false);
    }

    const loadSettings = async () => {
      try {
        const s = await api.settings();
        voiceDesignEnabled = (s.settings as { voice_design_enabled?: boolean }).voice_design_enabled === true;
        showSetup = pathsMissing(s);
      } catch {
        voiceDesignEnabled = false;
      }
    };
    void loadSettings();
    void refreshLuna();
    void setWindowFullscreen();
    const interval = setInterval(() => void refreshLuna(), 2500);
    window.addEventListener("wheel", onWindowWheel, { passive: false });
    window.addEventListener("keydown", onWindowKey);
    document.addEventListener("fullscreenchange", () => {
      if (!isDesktop()) fullscreen = Boolean(document.fullscreenElement);
    });
    return () => {
      clearInterval(interval);
      window.removeEventListener("wheel", onWindowWheel);
      window.removeEventListener("keydown", onWindowKey);
    };
  });

  // If Luna disconnects or its game window closes while this tab is open,
  // return to Dashboard rather than leaving an unavailable tab behind.
  $effect(() => {
    if (tab === "luna" && !lunaTabActive) tab = "dashboard";
  });
</script>

<main class="app">
  <aside class="sidebar">
    <div class="brand">
      <h1>NovaTTS</h1>
      <span class="brand-sub">Qwen3 · RenPy clipboard</span>
      <button type="button" class="ghost fullscreen-toggle" onclick={() => void setWindowFullscreen(!fullscreen)}>
        {fullscreen ? "Exit full screen" : "Open full screen"}
      </button>
      <label class="theme-pick">
        <span>Theme</span>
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
      <span class="zoom-label">{THEMES.find((t) => t.id === theme)?.description ?? ""}</span>
      <span class="zoom-label">Text zoom {Math.round(fontScale * 100)}%</span>
      {#if windowMsg}<span class="window-msg">{windowMsg}</span>{/if}
      <p class="hint shortcut-hint">Ctrl+wheel zooms text · Ctrl+Enter toggles full screen · Esc exits.</p>
    </div>
    <nav aria-label="Primary">
      <button class:active={tab === "dashboard"} onclick={() => (tab = "dashboard")}>
        <span class="ico">◉</span> Dashboard
      </button>
      <button class:active={tab === "speakers"} onclick={() => (tab = "speakers")}>
        <span class="ico">◎</span> Characters
      </button>
      <button class:active={tab === "blacklist"} onclick={() => (tab = "blacklist")}>
        <span class="ico">⊘</span> Blacklist
      </button>
      {#if lunaTabActive}
      <button class:active={tab === "luna"} onclick={() => (tab = "luna")}>
        <span class="ico">◈</span> Luna Hook
      </button>
      {/if}
      {#if voiceDesignEnabled}
      <button class:active={tab === "voicedesign"} onclick={() => (tab = "voicedesign")}>
        <span class="ico">✦</span> Voice Design
      </button>
      {/if}
      <button class:active={tab === "settings"} onclick={() => (tab = "settings")}>
        <span class="ico">⚙</span> Settings
      </button>
    </nav>
    <p class="hint">Close the window → backend/Qwen keep polling — use <code>stop_all.cmd</code>.</p>
  </aside>

  <section class="content">
    {#if tab === "dashboard"}
      <Dashboard {lunaStatus} />
    {:else if tab === "speakers"}
      <SpeakersPanel />
    {:else if tab === "blacklist"}
      <BlacklistPanel />
    {:else if tab === "luna"}
      <LunaPanel status={lunaStatus} games={lunaGames} names={lunaNames} onrefresh={refreshLuna} />
    {:else if tab === "voicedesign"}
      <VoiceDesignPanel />
    {:else}
      <SettingsPanel onrunsetup={() => (showSetup = true)} />
    {/if}
  </section>
</main>

{#if showSetup}
  <SetupWizard onclose={() => (showSetup = false)} />
{/if}

<style>
  .app {
    display: flex;
    height: 100vh;
  }
  .sidebar {
    width: 230px;
    min-width: 230px;
    padding: 1.1rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 1.1rem;
    background: var(--sidebar);
    border-right: 1px solid var(--border);
  }
  .brand h1 {
    font-size: 1.2rem;
    margin: 0;
    letter-spacing: -0.02em;
    font-weight: 750;
  }
  .brand-sub{ font-size:0.72rem; color:var(--muted-foreground); letter-spacing:0.04em; }
  .fullscreen-toggle{ width:100%; margin-top:0.65rem; padding:0.45rem 0.6rem; font-size:0.78rem; }
  .theme-pick{ display:flex; flex-direction:column; gap:0.3rem; margin-top:0.65rem; font-size:0.78rem; color:var(--muted-foreground); }
  .theme-pick select{ width:100%; }
  .zoom-label{ display:block; margin-top:0.35rem; color:var(--muted-foreground); font-size:0.72rem; }
  .window-msg{ display:block; margin-top:0.35rem; color:var(--warn-fg); font-size:0.72rem; line-height:1.35; }
  .shortcut-hint{ margin:0.55rem 0 0; border-top:none; padding-top:0; }
  nav {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }
  nav button {
    display:flex; align-items:center; gap:0.55rem;
    text-align: left;
    padding: 0.6rem 0.75rem;
    border: 1px solid transparent;
    border-radius: 10px;
    background: transparent;
    color: var(--soft-foreground);
    cursor: pointer;
    font-size: 0.9rem;
    font-weight: 500;
  }
  .ico{ width:1.1rem; text-align:center; font-size:0.85rem; opacity:0.9; }
  nav button:hover {
    background: var(--ghost-bg);
    border-color:var(--border);
    color:var(--foreground);
  }
  nav button.active {
    background: var(--accent);
    border-color:var(--accent-border);
    color: var(--on-accent);
  }
  .hint{ margin:auto 0 0; color:var(--faint-foreground); font-size:0.72rem; line-height:1.4; border-top:1px solid var(--border); padding-top:0.75rem; }
  .hint code{ background:var(--ghost-bg); padding:0.1rem 0.3rem; border-radius:5px; font-size:0.7rem; }
  .content {
    flex: 1;
    min-width:0;
    overflow-y: auto;
    padding: 1.4rem 1.5rem 1.5rem;
  }
</style>
