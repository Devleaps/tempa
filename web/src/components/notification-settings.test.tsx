import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { NotificationKindSetting, NotificationSettings } from "@/lib/api-types";
import { digestAvailable, kindNote, orderedKinds } from "@/lib/notifications";
import { allowedPath } from "@/lib/nav";
import { NotificationSettingsForm } from "./notification-settings";

const kind = (over: Partial<NotificationKindSetting>): NotificationKindSetting => ({
  kind: "approval_requested",
  label: "A draft awaits your approval",
  description: "A config draft in your part of the tree needs an approval you can give.",
  available: true,
  default: true,
  enabled: true,
  chosen: null,
  ...over,
});

const developer: NotificationSettings = {
  mail_configured: false,
  timezone: "Europe/Amsterdam",
  digest_day: "monday",
  digest_day_default: true,
  kinds: [
    kind({ available: false, default: false, enabled: false }),
    kind({ kind: "draft_decided", label: "Your draft was approved, published or discarded" }),
    kind({
      kind: "weekly_digest",
      label: "Weekly team digest",
      available: false,
      default: false,
      enabled: false,
    }),
  ],
};

const lead: NotificationSettings = {
  ...developer,
  mail_configured: true,
  digest_day: "friday",
  digest_day_default: false,
  kinds: [
    kind({ enabled: false, chosen: false }),
    kind({ kind: "weekly_digest", label: "Weekly team digest" }),
  ],
};

const noop = () => undefined;

function render(settings: NotificationSettings): string {
  return renderToStaticMarkup(
    <NotificationSettingsForm settings={settings} busy={false} onToggle={noop} onReset={noop} onDay={noop} />,
  );
}

describe("notification settings", () => {
  it("says which kinds follow the roles' default and which are the viewer's choice", () => {
    expect(kindNote(kind({}))).toBe("Default for your roles (on)");
    expect(kindNote(kind({ chosen: false, enabled: false }))).toBe(
      "Your choice; the default for your roles is on",
    );
    expect(kindNote(kind({ available: false }))).toBe("Not for your roles");
  });

  it("lists the kinds the viewer can get first", () => {
    expect(orderedKinds(developer).map((k) => k.kind)).toEqual([
      "draft_decided",
      "approval_requested",
      "weekly_digest",
    ]);
  });

  it("tells a viewer when the installation sends no mail, and hides the digest day without the digest", () => {
    const html = render(developer);
    expect(html).toContain("does not send e-mail yet");
    expect(digestAvailable(developer)).toBe(false);
    expect(html).not.toContain('id="digest-day"');
    // A kind the roles do not get cannot be switched on.
    expect(html).toMatch(/id="kind-approval_requested"[^>]*disabled/);
  });

  it("shows a lead's choice with a way back to the default, and the digest day", () => {
    const html = render(lead);
    expect(html).not.toContain("does not send e-mail yet");
    expect(html).toContain("Back to the default");
    expect(html).toContain('<option value="friday" selected="">Friday</option>');
    expect(html).toContain('for="kind-weekly_digest"');
  });

  it("is a page everyone signed in may open", () => {
    expect(allowedPath("/me/notifications", [])).toBe(true);
  });
});
