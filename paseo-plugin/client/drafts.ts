import { useCallback, useState } from "react";

/**
 * Persisted text drafts for the panel's inputs.
 *
 * Two layers: a module-level map (kept while the plugin stays loaded, so switching tabs,
 * which unmounts a tab component, does not drop what was typed) and `localStorage` (kept
 * across plugin reloads / app restarts on hosts that have it — Electron and web do; React
 * Native on iOS/Android may not, hence the guards and the try/catch around every access).
 */

const memory = new Map<string, string>();
const PREFIX = "roost:draft:";

function readStorage(key: string): string | null {
  try {
    if (typeof localStorage === "undefined" || localStorage === null) return null;
    return localStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof localStorage === "undefined" || localStorage === null) return;
    if (value) localStorage.setItem(PREFIX + key, value);
    else localStorage.removeItem(PREFIX + key);
  } catch {
    // quota exceeded / privacy mode / storage disabled: the in-memory copy still works
  }
}

/** The stored draft for `key` ("" when none). */
export function loadDraft(key: string): string {
  const cached = memory.get(key);
  if (cached !== undefined) return cached;
  const stored = readStorage(key);
  if (stored !== null) {
    memory.set(key, stored);
    return stored;
  }
  return "";
}

/** Store `key`'s draft; an empty value removes it. */
export function saveDraft(key: string, value: string): void {
  if (value) memory.set(key, value);
  else memory.delete(key);
  writeStorage(key, value);
}

/** Drop `key`'s draft. */
export function clearDraft(key: string): void {
  memory.delete(key);
  writeStorage(key, "");
}

/** Draft keys, namespaced so every input has its own. */
export const draftKeys = {
  /** Room composer, keyed by channel (the panel posts to the default room, `all` is the unfiltered view). */
  room: (channel = "all") => `room:${channel}`,
  /** Tasks tab: the "New task title" field. */
  newTaskTitle: "tasks:new-title",
  /** Tasks tab: the note field of one task. */
  taskNote: (id: number) => `tasks:note:${id}`,
};

export type DraftHandle = [string, (value: string) => void];

/**
 * A text draft that survives tab switches and plugin reloads. The component reads the
 * stored value on mount; every change writes memory + storage. Call the setter with "" to
 * clear (do that on a successful send only).
 */
export function useDraft(key: string): DraftHandle {
  const [value, setValue] = useState<string>(() => loadDraft(key));
  const set = useCallback(
    (next: string) => {
      saveDraft(key, next);
      setValue(next);
    },
    [key],
  );
  return [value, set];
}
