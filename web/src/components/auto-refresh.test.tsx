import { describe, expect, it, vi } from "vitest";
import { refreshTick } from "./auto-refresh";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => undefined }) }));

function page(visible: boolean, pending: boolean) {
  const refresh = vi.fn();
  return { refresh, tick: refreshTick({ visible: () => visible, pending: () => pending, refresh }) };
}

describe("the work board's auto refresh", () => {
  it("refreshes a visible page whose last refresh has finished", () => {
    const { refresh, tick } = page(true, false);
    tick();
    expect(refresh).toHaveBeenCalledOnce();
  });

  it("does not start a refresh while the previous one is still loading", () => {
    const { refresh, tick } = page(true, true);
    tick();
    tick();
    expect(refresh).not.toHaveBeenCalled();
  });

  it("does not refresh a hidden tab", () => {
    const { refresh, tick } = page(false, false);
    tick();
    expect(refresh).not.toHaveBeenCalled();
  });

  it("asks again on the next tick once the refresh has finished", () => {
    let pending = true;
    const refresh = vi.fn();
    const tick = refreshTick({ visible: () => true, pending: () => pending, refresh });
    tick();
    pending = false;
    tick();
    expect(refresh).toHaveBeenCalledOnce();
  });
});
