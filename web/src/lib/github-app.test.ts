import { describe, expect, it } from "vitest";
import { setupMessage, setupParams } from "./github-app";

describe("the GitHub App's setup callback (TEMPA-080)", () => {
  it("takes a numeric installation id and a well-formed state", () => {
    const query = new URLSearchParams({
      installation_id: "77",
      state: "eyJ0IjoiYWNtZSJ9.c2ln-_",
      setup_action: "install",
    });
    expect(setupParams(query)).toEqual({ installation_id: 77, state: "eyJ0IjoiYWNtZSJ9.c2ln-_" });
  });

  it("passes on GitHub's OAuth code, the proof that the installation is the person's (TEMPA-228)", () => {
    const query = new URLSearchParams({
      installation_id: "77",
      state: "eyJ0IjoiYWNtZSJ9.c2ln-_",
      code: "a1b2c3d4e5",
    });
    expect(setupParams(query)).toEqual({
      installation_id: 77,
      state: "eyJ0IjoiYWNtZSJ9.c2ln-_",
      code: "a1b2c3d4e5",
    });
    query.set("code", "not a code <x>");
    expect(setupParams(query)).toEqual({ installation_id: 77, state: "eyJ0IjoiYWNtZSJ9.c2ln-_" });
  });

  it("refuses anything else", () => {
    expect(setupParams(new URLSearchParams({ state: "eyJ0IjoiYWNtZSJ9.c2ln" }))).toBeNull();
    expect(
      setupParams(new URLSearchParams({ installation_id: "0", state: "eyJ0IjoiYWNtZSJ9.c2ln" })),
    ).toBeNull();
    expect(
      setupParams(new URLSearchParams({ installation_id: "7x", state: "eyJ0IjoiYWNtZSJ9.c2ln" })),
    ).toBeNull();
    expect(setupParams(new URLSearchParams({ installation_id: "7", state: "short" }))).toBeNull();
    expect(
      setupParams(new URLSearchParams({ installation_id: "7", state: "has spaces in it <x>" })),
    ).toBeNull();
  });

  it("says what came of it", () => {
    expect(setupMessage(new URLSearchParams({ github_app: "bound" }))?.ok).toBe(true);
    expect(setupMessage(new URLSearchParams({ github_app: "refused", reason: "expired" }))).toEqual({
      ok: false,
      text: "The installation was not bound: expired",
    });
    expect(setupMessage(new URLSearchParams())).toBeNull();
  });
});
