/**
 * Remembering, per viewer and browser, that a panel was collapsed (the "How this works" intros). Storage can be
 * missing or throw (a private window, blocked site data, even reading `window.localStorage` itself): then the
 * panel simply starts open and nothing is remembered. A convenience, never state that matters.
 */
export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/** Returns the store, or throws or gives nothing when the browser has none. */
export type StoreGetter = () => KeyValueStore | null | undefined;

const key = (id: string) => `tempa.collapsed.${id}`;

export function readCollapsed(store: StoreGetter, id: string): boolean {
  try {
    return store()?.getItem(key(id)) === "1";
  } catch {
    return false;
  }
}

export function writeCollapsed(store: StoreGetter, id: string, collapsed: boolean): void {
  try {
    const s = store();
    if (!s) return;
    if (collapsed) s.setItem(key(id), "1");
    else s.removeItem(key(id));
  } catch {
    // Nothing is remembered; the panel still opens and closes.
  }
}

/** The browser's localStorage, or nothing on the server. */
export const browserStore: StoreGetter = () => (typeof window === "undefined" ? null : window.localStorage);
