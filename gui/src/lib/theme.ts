// GUI theme presets.
//
// The palette lives entirely in CSS custom properties (see styles.css);
// a theme only re-defines those tokens under a `data-theme` attribute on
// <html>. Status indicators (✓/✗ marks, lamp dots, pills, health chips)
// all read --ok / --warn / --danger, so they follow the theme automatically
// instead of carrying their own hard-coded colours. The choice is stored in
// localStorage and re-applied from main.ts before the first render, so both
// windows (main app and Perfect Cut) open in the saved theme.

export type ThemeId = "charcoal" | "forest" | "pixel" | "parchment" | "ocean" | "amber" | "lavender";

export interface ThemePreset {
  id: ThemeId;
  label: string;
  description: string;
  dark: boolean;
  /** Three representative swatches shown next to the picker. */
  swatches: [string, string, string];
}

export const THEMES: ThemePreset[] = [
  {
    id: "charcoal",
    label: "Charcoal Black",
    description: "Charcoal black with grey surfaces and a red accent.",
    dark: true,
    swatches: ["#0a0a0a", "#b32d2d", "#e0e0e0"],
  },
  {
    id: "forest",
    label: "Forest Green",
    description: "Deep green shades with a moss accent, dark.",
    dark: true,
    swatches: ["#0f1a12", "#2f7a3d", "#e6f0e2"],
  },
  {
    id: "pixel",
    label: "Pixel Terminal",
    description: "Phosphor-green terminal look, monospace type, sharp corners.",
    dark: true,
    swatches: ["#0a0f0a", "#79c04a", "#c8ff9e"],
  },
  {
    id: "parchment",
    label: "Parchment Light",
    description: "Warm paper light theme with a moss accent.",
    dark: false,
    swatches: ["#f4f1e6", "#5b6e3f", "#23231d"],
  },
  {
    id: "ocean",
    label: "Ocean Midnight",
    description: "Deep navy dark theme with a cool blue accent.",
    dark: true,
    swatches: ["#0b1220", "#3470c4", "#dce6f5"],
  },
  {
    id: "amber",
    label: "Amber Sunset",
    description: "Very dark warm brown with an amber accent, dark.",
    dark: true,
    swatches: ["#120d08", "#c8802e", "#f0e6d8"],
  },
  {
    id: "lavender",
    label: "Lavender Light",
    description: "Light lavender theme with a violet accent.",
    dark: false,
    swatches: ["#f5f4fa", "#7a5cc0", "#2a2736"],
  },
];

export const THEME_KEY = "novatts.theme";
export const DEFAULT_THEME: ThemeId = "charcoal";

export function loadTheme(): ThemeId {
  try {
    const saved = localStorage.getItem(THEME_KEY) as ThemeId | null;
    if (saved && THEMES.some((t) => t.id === saved)) return saved;
  } catch {
    /* localStorage unavailable (private mode) — fall back to the default. */
  }
  return DEFAULT_THEME;
}

/** Set the active theme and persist it. Safe to call before DOM mount. */
export function applyTheme(id: ThemeId, persist = true): ThemeId {
  const theme = THEMES.find((t) => t.id === id) ?? THEMES[0];
  const root = document.documentElement;
  root.dataset.theme = theme.id;
  root.style.colorScheme = theme.dark ? "dark" : "light";
  if (persist) {
    try {
      localStorage.setItem(THEME_KEY, theme.id);
    } catch {
      /* Non-fatal: the theme still applies for this session. */
    }
  }
  return theme.id;
}
