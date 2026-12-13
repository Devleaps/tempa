import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { PolicyDecisionRow } from "@/lib/api-types";
import { enrolmentTable, policyTable } from "@/lib/dashboard";
import { KpiTableView } from "./kpi-table";

const PERIOD = { from: "2026-10-12", to: "2026-11-08" };

describe("a dashboard table", () => {
  it("renders sortable headers, team links and decision counts that open the work board", () => {
    const rows: PolicyDecisionRow[] = [
      { team: "team-platform", policy: "python_uv", decision: "deny", decisions: 6 },
      { team: "team-platform", policy: "python_uv", decision: "allow", decisions: 1200 },
    ];
    const html = renderToStaticMarkup(<KpiTableView table={policyTable(rows, PERIOD)} suffix="x" />);
    expect(html).toContain('aria-sort="descending"'); // sorted by total, largest first
    expect(html).toContain('href="/teams/team-platform"');
    expect(html).toContain('href="/devices?node=team-platform"');
    expect(html).toContain('href="/insights/work?node=team-platform&amp;from=2026-10-12&amp;to=2026-11-08"');
    expect(html).toContain(
      'href="/insights/work?node=team-platform&amp;from=2026-10-12&amp;to=2026-11-08&amp;view=kanban&amp;policy=python_uv"',
    );
    expect(html).toContain("1,200");
    expect(html).toMatch(/CSV<span class="sr-only"> of policy decisions per team and policy<\/span>/);
  });

  it("shows a rate as a meter and nothing about a developer", () => {
    const html = renderToStaticMarkup(
      <KpiTableView
        table={enrolmentTable(
          [
            {
              team: "team-data",
              developers: 6,
              enrolled: 2,
              in_sync: 1,
              enrolment_rate: 0.3333,
              compliance_rate: 0.5,
            },
          ],
          PERIOD,
        )}
        suffix="x"
      />,
    );
    expect(html).toContain("On the live config");
    expect(html).toContain("50%");
    expect(html).not.toMatch(/@|compliance/i);
  });
});
