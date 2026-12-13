import { describe, expect, it } from "vitest";
import type { RetentionStatus } from "./api-types";
import { planLimitText, retentionEffect, retentionForm, retentionFromForm } from "./retention";

const FREE: RetentionStatus = { events_days: 14, aggregates_days: 14, plan_days: 14, plan: "Free" };

describe("the telemetry retention form (TEMPA-285)", () => {
  it("starts from what the organisation chose, empty where it chose nothing", () => {
    expect(retentionForm(null)).toEqual({ events: "", aggregates: "" });
    expect(retentionForm({ events_days: 7, aggregates_days: null })).toEqual({ events: "7", aggregates: "" });
  });

  it("takes a value up to the plan's limit", () => {
    expect(retentionFromForm({ events: "7", aggregates: "" }, 14)).toEqual({
      value: { events_days: 7, aggregates_days: null },
    });
    expect(retentionFromForm({ events: "14", aggregates: "14" }, 14)).toEqual({
      value: { events_days: 14, aggregates_days: 14 },
    });
  });

  it("refuses more days than the plan allows, naming the limit", () => {
    const parsed = retentionFromForm({ events: "30", aggregates: "" }, 14);
    expect(parsed).toEqual({
      error: "Events: between 1 and 14 days; your plan keeps telemetry for at most 14 days.",
    });
  });

  it("refuses a value that is not a whole number of days, and an empty form", () => {
    expect(retentionFromForm({ events: "1.5", aggregates: "" }, 14)).toHaveProperty("error");
    expect(retentionFromForm({ events: "0", aggregates: "" }, null)).toHaveProperty("error");
    expect(retentionFromForm({ events: "", aggregates: "4000" }, null)).toHaveProperty("error");
    expect(retentionFromForm({ events: " ", aggregates: "" }, 14)).toEqual({
      error: "Fill in at least one number of days, or use the default.",
    });
  });

  it("says that a shorter retention deletes older telemetry", () => {
    expect(retentionEffect({ events_days: 7, aggregates_days: null }, FREE)).toBe(
      "Telemetry is kept for events 7 days. Telemetry older than that is deleted by the daily retention clean-up and cannot be brought back.",
    );
    expect(retentionEffect({ events_days: 14, aggregates_days: 14 }, FREE)).toBe(
      "Telemetry is kept for events 14 days and aggregates 14 days.",
    );
  });

  it("names the plan's limit, or that there is none", () => {
    expect(planLimitText(FREE)).toBe("The Free plan keeps telemetry for at most 14 days.");
    expect(planLimitText({ ...FREE, plan_days: null, plan: "Enterprise" })).toBe(
      "The Enterprise plan has no fixed limit.",
    );
    expect(planLimitText({ ...FREE, plan_days: null, exempt: true })).toBe(
      "This installation's own organisation is not limited by a plan.",
    );
  });
});
