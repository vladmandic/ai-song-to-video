/** The app content column width, in percent of the viewport, set from the
 *  settings > ui section. Applied to `.app`, `.topbar-inner`, `.dock-bar` and
 *  `.dock-panel` so the whole UI (including the full-bleed bars) narrows or
 *  widens together; the CSS default is 60%. Persisted client-side only — the
 *  layout is a browser preference, not project state. */
const KEY = "socials.ui-width";
/** The default column width in percent; also the CSS fallback default. */
export const DEFAULT_UI_WIDTH = 60;

/** Read the stored width, clamped to the slider range (30..100). */
function read(): number {
  try {
    const raw = localStorage.getItem(KEY);
    const value = raw === null ? DEFAULT_UI_WIDTH : Number(raw);
    return Number.isFinite(value) ? Math.min(100, Math.max(30, value)) : DEFAULT_UI_WIDTH;
  } catch {
    return DEFAULT_UI_WIDTH;
  }
}

/** Apply `width` to the content column and remember it. */
export function setUiWidth(width: number): void {
  const clamped = Math.min(100, Math.max(30, width));
  document.documentElement.style.setProperty("--app-max-width", `${clamped}%`);
  try {
    localStorage.setItem(KEY, String(clamped));
  } catch {
    /* storage unavailable: the width simply resets on reload */
  }
}

export { read as readUiWidth };