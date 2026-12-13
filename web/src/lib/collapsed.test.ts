import { describe, expect, it } from "vitest";
import { readCollapsed, writeCollapsed, type KeyValueStore } from "./collapsed";

function memory(): KeyValueStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
  };
}

describe("remembering a collapsed intro", () => {
  it("remembers it per panel and forgets it when opened again", () => {
    const store = memory();
    expect(readCollapsed(() => store, "config-drafts")).toBe(false);
    writeCollapsed(() => store, "config-drafts", true);
    expect(readCollapsed(() => store, "config-drafts")).toBe(true);
    expect(readCollapsed(() => store, "config-versions")).toBe(false);
    writeCollapsed(() => store, "config-drafts", false);
    expect(readCollapsed(() => store, "config-drafts")).toBe(false);
    expect(store.data.size).toBe(0);
  });

  it("starts open and remembers nothing without storage, or when storage throws", () => {
    expect(readCollapsed(() => null, "x")).toBe(false);
    expect(() => writeCollapsed(() => null, "x", true)).not.toThrow();
    const blocked = () => {
      throw new DOMException("The operation is insecure.", "SecurityError");
    };
    expect(readCollapsed(blocked, "x")).toBe(false);
    expect(() => writeCollapsed(blocked, "x", true)).not.toThrow();
    const full: KeyValueStore = {
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("QuotaExceededError");
      },
      removeItem: () => {
        throw new Error("denied");
      },
    };
    expect(readCollapsed(() => full, "x")).toBe(false);
    expect(() => writeCollapsed(() => full, "x", true)).not.toThrow();
    expect(() => writeCollapsed(() => full, "x", false)).not.toThrow();
  });
});
