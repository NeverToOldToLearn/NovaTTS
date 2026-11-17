// LunaTranslator bridge for the GUI.
//
// The backend owns both halves of the integration: the websocket client for
// Luna's text stream and the detection of the external LunaTranslator /
// LunaHost process (port + process table). NovaTTS never bundles or injects
// Luna; it stays a separate GPL-3.0 program that the user installs and starts
// themselves (see AGENTS.md).
//
// Every helper degrades to a neutral value when the backend route is missing
// or unreachable, so an older backend cannot break the Dashboard.

const BASE = "http://127.0.0.1:8765";

export type HookMode = "clipboard" | "luna" | "both";

/** A speaker name the hook delivered; `registered` comes from the registry. */
export interface HookName {
  name: string;
  count?: number;
  last_seen?: number;
  registered: boolean;
}

/** Most recent line the websocket adapter turned into dialogue. */
export interface LunaLine {
  speaker: string | null;
  text: string;
  at?: number;
}

export interface LunaStatus {
  /** True when the backend answered with hook data at all. */
  available: boolean;
  mode: HookMode;
  url: string;
  host: string;
  port: number;
  /** Adapter thread running (the mode asked for Luna). */
  adapterRunning: boolean;
  /** Websocket currently open to Luna. */
  connected: boolean;
  clients: number;
  received: number;
  dropped: number;
  lastRaw: string;
  lastLine: LunaLine | null;
  lastFiltered: string;
  lastError: string;
  /** Something accepts TCP connections on host:port. */
  serverUp: boolean;
  /** A LunaTranslator/LunaHost executable is running. */
  processRunning: boolean;
  processes: string[];
  lunaExe: string;
  lunaExeExists: boolean;
  canLaunch: boolean;
  hint: string;
}

/** One entry of Luna's own game manager. */
export interface LunaGame {
  uid: string;
  title: string;
  path: string;
  /** A visible window for this executable exists right now. */
  running: boolean;
}

/** A visible top-level window that looks like a game. */
export interface LunaGameWindow {
  pid: number;
  exe: string;
  name: string;
  title: string;
  /** Luna's game id when this executable is in Luna's list. */
  uid: string | null;
  lunaTitle: string;
  known: boolean;
}

/**
 * Game discovery for the "Game attach" card.
 *
 * `games` are entries from Luna's own game manager (read-only); `windows` are
 * game windows that are running right now. NovaTTS can start Luna together
 * with a game through Luna's `--Exec <uid>` argument, but it cannot attach
 * Luna to an already running game: that stays a step inside Luna's window.
 */
export interface LunaGames {
  available: boolean;
  lunaExe: string;
  lunaExeExists: boolean;
  lunaRunning: boolean;
  processes: string[];
  configDir: string;
  storeFile: string;
  storeError: string;
  canLaunch: boolean;
  canStartGame: boolean;
  games: LunaGame[];
  /** Running windows whose executable is in Luna's game list. */
  windows: LunaGameWindow[];
  /** Running windows that are not in Luna's list (helps identify a game). */
  otherWindows: LunaGameWindow[];
  hint: string;
}

export const LUNA_GAMES_UNAVAILABLE: LunaGames = {
  available: false,
  lunaExe: "",
  lunaExeExists: false,
  lunaRunning: false,
  processes: [],
  configDir: "",
  storeFile: "",
  storeError: "",
  canLaunch: false,
  canStartGame: false,
  games: [],
  windows: [],
  otherWindows: [],
  hint: "Backend not reachable — start NovaTTS to detect games.",
};

export const LUNA_UNAVAILABLE: LunaStatus = {
  available: false,
  mode: "clipboard",
  url: "",
  host: "127.0.0.1",
  port: 2333,
  adapterRunning: false,
  connected: false,
  clients: 0,
  received: 0,
  dropped: 0,
  lastRaw: "",
  lastLine: null,
  lastFiltered: "",
  lastError: "",
  serverUp: false,
  processRunning: false,
  processes: [],
  lunaExe: "",
  lunaExeExists: false,
  canLaunch: false,
  hint: "Backend not reachable — start NovaTTS to use the Luna hook.",
};

const MODES: HookMode[] = ["clipboard", "luna", "both"];

const asMode = (value: unknown): HookMode =>
  MODES.includes(value as HookMode) ? (value as HookMode) : "clipboard";

const str = (value: unknown, fallback = ""): string =>
  typeof value === "string" ? value : fallback;

const num = (value: unknown, fallback = 0): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

const bool = (value: unknown): boolean => value === true;

/** Fetch that returns null for any non-2xx response or transport error. */
async function request<T>(path: string, init?: RequestInit): Promise<T | null> {
  try {
    const res = await fetch(`${BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...init,
    });
    if (!res.ok) return null;
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

type RawHookStatus = {
  mode?: unknown;
  hook_mode?: unknown;
  url?: unknown;
  luna_url?: unknown;
  host?: unknown;
  hook_host?: unknown;
  port?: unknown;
  hook_port?: unknown;
  adapter_running?: unknown;
  connected?: unknown;
  luna_connected?: unknown;
  clients?: unknown;
  hook_clients?: unknown;
  received?: unknown;
  dropped?: unknown;
  hook_dropped?: unknown;
  last_raw?: unknown;
  hook_last_raw?: unknown;
  last_line?: unknown;
  last_filtered?: unknown;
  last_error?: unknown;
  server_up?: unknown;
  process_running?: unknown;
  processes?: unknown;
  luna_exe?: unknown;
  luna_exe_exists?: unknown;
  can_launch?: unknown;
  hint?: unknown;
};

function toLine(value: unknown): LunaLine | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as { speaker?: unknown; text?: unknown; at?: unknown };
  if (typeof raw.text !== "string") return null;
  return {
    speaker: typeof raw.speaker === "string" ? raw.speaker : null,
    text: raw.text,
    at: typeof raw.at === "number" ? raw.at : undefined,
  };
}

function fromPayload(raw: RawHookStatus): LunaStatus {
  const processes = Array.isArray(raw.processes)
    ? raw.processes.filter((p): p is string => typeof p === "string")
    : [];
  const host = str(raw.host, str(raw.hook_host, LUNA_UNAVAILABLE.host));
  const port = num(raw.port, num(raw.hook_port, LUNA_UNAVAILABLE.port));
  return {
    available: true,
    mode: asMode(raw.mode ?? raw.hook_mode),
    url: str(raw.url, str(raw.luna_url, "")),
    host,
    port,
    adapterRunning: bool(raw.adapter_running),
    connected:
      raw.connected !== undefined ? bool(raw.connected) : bool(raw.luna_connected),
    clients: num(raw.clients, num(raw.hook_clients)),
    received: num(raw.received),
    dropped: num(raw.dropped, num(raw.hook_dropped)),
    lastRaw: str(raw.last_raw, str(raw.hook_last_raw)),
    lastLine: toLine(raw.last_line),
    lastFiltered: str(raw.last_filtered),
    lastError: str(raw.last_error),
    serverUp: bool(raw.server_up),
    processRunning: bool(raw.process_running),
    processes,
    lunaExe: str(raw.luna_exe),
    lunaExeExists: bool(raw.luna_exe_exists),
    canLaunch: bool(raw.can_launch),
    hint: str(raw.hint),
  };
}

type RawLunaGames = {
  available?: unknown;
  luna_exe?: unknown;
  luna_exe_exists?: unknown;
  luna_running?: unknown;
  processes?: unknown;
  config_dir?: unknown;
  store_file?: unknown;
  store_error?: unknown;
  can_launch?: unknown;
  can_start_game?: unknown;
  games?: unknown;
  windows?: unknown;
  other_windows?: unknown;
  hint?: unknown;
};

function strList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

function toGame(value: unknown): LunaGame | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as { uid?: unknown; title?: unknown; path?: unknown; running?: unknown };
  const uid = str(raw.uid);
  if (!uid) return null;
  return {
    uid,
    title: str(raw.title, uid),
    path: str(raw.path),
    running: bool(raw.running),
  };
}

function toWindow(value: unknown): LunaGameWindow | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as {
    pid?: unknown;
    exe?: unknown;
    name?: unknown;
    title?: unknown;
    uid?: unknown;
    luna_title?: unknown;
    known?: unknown;
  };
  const title = str(raw.title);
  if (!title) return null;
  return {
    pid: num(raw.pid),
    exe: str(raw.exe),
    name: str(raw.name),
    title,
    uid: typeof raw.uid === "string" && raw.uid ? raw.uid : null,
    lunaTitle: str(raw.luna_title),
    known: bool(raw.known),
  };
}

function fromGames(raw: RawLunaGames): LunaGames {
  const games = Array.isArray(raw.games)
    ? raw.games.map(toGame).filter((g): g is LunaGame => g !== null)
    : [];
  const windows = Array.isArray(raw.windows)
    ? raw.windows.map(toWindow).filter((w): w is LunaGameWindow => w !== null)
    : [];
  const otherWindows = Array.isArray(raw.other_windows)
    ? raw.other_windows.map(toWindow).filter((w): w is LunaGameWindow => w !== null)
    : [];
  return {
    available: raw.available !== false,
    lunaExe: str(raw.luna_exe),
    lunaExeExists: bool(raw.luna_exe_exists),
    lunaRunning: bool(raw.luna_running),
    processes: strList(raw.processes),
    configDir: str(raw.config_dir),
    storeFile: str(raw.store_file),
    storeError: str(raw.store_error),
    canLaunch: bool(raw.can_launch),
    canStartGame: bool(raw.can_start_game),
    games,
    windows,
    otherWindows,
    hint: str(raw.hint),
  };
}

/** POST that keeps the backend's error detail instead of dropping it. */
async function postWithDetail<T>(path: string, body?: unknown): Promise<{ data: T | null; detail: string }> {
  try {
    const res = await fetch(`${BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!res.ok) {
      let detail = "";
      try {
        const payload = (await res.json()) as { detail?: unknown };
        detail = typeof payload.detail === "string" ? payload.detail : "";
      } catch {}
      return { data: null, detail };
    }
    return { data: (await res.json()) as T, detail: "" };
  } catch (e) {
    return { data: null, detail: (e as Error).message };
  }
}

export const luna = {
  /** Connection state, process detection and counters from `/luna/status`. */
  async status(): Promise<LunaStatus> {
    const raw = await request<RawHookStatus>("/luna/status");
    if (raw) return fromPayload(raw);

    // Fallback for a backend that only exposes the hook fields on /status.
    const s = await request<RawHookStatus>("/status");
    if (s && typeof s.hook_mode === "string") {
      const fallback = fromPayload({ ...s, mode: s.hook_mode });
      return {
        ...fallback,
        hint: "This backend predates /luna/status — no process detection.",
      };
    }
    return { ...LUNA_UNAVAILABLE };
  },

  /** Names the hook has delivered. Empty list when the route is missing. */
  async names(): Promise<HookName[]> {
    const r = await request<{ names?: HookName[] }>("/hook/names");
    return Array.isArray(r?.names) ? r.names : [];
  },

  /** Ask the backend to reconnect its websocket to Luna. */
  async reconnect(): Promise<LunaStatus | null> {
    const raw = await request<RawHookStatus>("/luna/reconnect", { method: "POST" });
    return raw ? fromPayload(raw) : null;
  },

  /** Start the configured LunaTranslator.exe (never a bundled binary). */
  async launch(): Promise<{ status: string; message: string; state: LunaStatus | null }> {
    const raw = await request<RawHookStatus & { status?: unknown; message?: unknown }>(
      "/luna/launch",
      { method: "POST" },
    );
    if (!raw) {
      return {
        status: "error",
        message: "Start failed — set the LunaTranslator executable in Settings.",
        state: null,
      };
    }
    return {
      status: str(raw.status, "unknown"),
      message: str(raw.message),
      state: fromPayload(raw),
    };
  },

  /** Persist a new hook mode and report the adapter state that follows. */
  async setMode(mode: HookMode): Promise<LunaStatus | null> {
    const saved = await request<unknown>("/settings", {
      method: "POST",
      body: JSON.stringify({ hook_mode: mode }),
    });
    if (!saved) return null;
    return luna.status();
  },

  /** Running game windows plus the games in Luna's own game manager. */
  async games(): Promise<LunaGames> {
    const raw = await request<RawLunaGames>("/luna/games");
    return raw ? fromGames(raw) : { ...LUNA_GAMES_UNAVAILABLE };
  },

  /**
   * Start LunaTranslator together with one of its games.
   *
   * The backend passes the id to Luna's own `--Exec` argument, so Luna (not
   * NovaTTS) launches and hooks the game.
   */
  async startGame(uid: string): Promise<{ status: string; message: string; state: LunaGames | null }> {
    const { data, detail } = await postWithDetail<RawLunaGames & { status?: unknown; message?: unknown }>(
      "/luna/start-game",
      { uid },
    );
    if (!data) {
      return { status: "error", message: detail || "Could not start the game.", state: null };
    }
    return {
      status: str(data.status, "unknown"),
      message: str(data.message),
      state: fromGames(data),
    };
  },

  /** Bring a running LunaTranslator window to the front (best effort). */
  async focus(): Promise<{ status: string; message: string; state: LunaStatus | null }> {
    const { data, detail } = await postWithDetail<RawHookStatus & { status?: unknown; message?: unknown }>(
      "/luna/focus",
    );
    if (!data) {
      return { status: "error", message: detail || "Could not reach Luna.", state: null };
    }
    return {
      status: str(data.status, "unknown"),
      message: str(data.message),
      state: fromPayload(data),
    };
  },
};
