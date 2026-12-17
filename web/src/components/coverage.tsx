import type { CoverageHarness, CoverageItem, EffectiveCoverage } from "@/lib/api-types";
import {
  COVERAGE_INFO,
  COVERAGE_LEVELS,
  coverageGaps,
  coverageLabel,
  coverageTitle,
  failModeLabel,
  failModeNote,
  itemGaps,
  usedRules,
} from "@/lib/coverage";
import { SECTION_TITLES, type SectionKey } from "@/lib/why";
import { Badge, Card, Mono, TableFrame, td, th } from "./ui";

function HarnessHeading({ harness }: { harness: CoverageHarness }) {
  return (
    <span className="flex flex-col gap-0.5">
      <span className="text-fg">{harness.name}</span>
      <span className="font-normal text-fg-subtle">
        {harness.support === "planned" ? `planned (${harness.epic}) · ` : null}
        {failModeLabel(harness)}
      </span>
    </span>
  );
}

/**
 * The coverage matrix of a node's effective profile (TEMPA-139): per harness how many items are enforced,
 * degraded or advisory, and a row for every item some harness does not enforce.
 */
export function CoverageMatrix({ coverage }: { coverage: EffectiveCoverage }) {
  const gaps = coverageGaps(coverage);
  const rules = usedRules(coverage);
  const failMode = failModeNote(coverage);
  return (
    <Card
      id="coverage"
      title="Coverage per harness"
      description="How each coding harness carries this profile, from its capability matrix. Items every harness enforces are only counted."
    >
      <TableFrame label="Coverage per harness">
        <thead>
          <tr>
            <th className={th} scope="col">
              Item
            </th>
            {coverage.harnesses.map((h) => (
              <th key={h.id} className={th} scope="col">
                <HarnessHeading harness={h} />
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <th className={`${td} text-left font-medium`} scope="row">
              All items
            </th>
            {coverage.harnesses.map((h) => (
              <td key={h.id} className={td}>
                <span className="flex flex-wrap gap-1">
                  {COVERAGE_LEVELS.map((level) => (
                    <Badge
                      key={level}
                      tone={COVERAGE_INFO[level].tone}
                      title={COVERAGE_INFO[level].description}
                    >
                      <span className="tempa-num">{coverage.summary[h.id]?.[level] ?? 0}</span>{" "}
                      {COVERAGE_INFO[level].label.toLowerCase()}
                    </Badge>
                  ))}
                </span>
              </td>
            ))}
          </tr>
          {gaps.map((item) => (
            <tr key={`${item.section}/${item.name}`}>
              <th className={`${td} text-left font-normal`} scope="row">
                <Mono className="text-fg">{item.name}</Mono>
                <span className="block text-xs text-fg-subtle">
                  {SECTION_TITLES[item.section as SectionKey] ?? item.section}
                </span>
              </th>
              {coverage.harnesses.map((h) => {
                const cell = item.harnesses[h.id];
                return (
                  <td key={h.id} className={td}>
                    {cell ? (
                      <Badge
                        tone={COVERAGE_INFO[cell.level].tone}
                        title={coverageTitle(cell, coverage.rules)}
                      >
                        {coverageLabel(cell)}
                      </Badge>
                    ) : null}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </TableFrame>
      {gaps.length === 0 ? (
        <p className="mt-3 text-sm text-fg-muted">Every harness enforces every item of this profile.</p>
      ) : null}
      {failMode ? <p className="mt-3 text-sm text-fg-muted">{failMode}</p> : null}
      {rules.length ? (
        <dl className="mt-4 grid gap-x-3 gap-y-1 border-t border-line pt-3 text-xs sm:grid-cols-[auto_1fr]">
          {rules.map((r) => (
            <div key={r.id} className="contents">
              <dt>
                <Mono>{r.id}</Mono>
              </dt>
              <dd className="text-fg-muted">{r.summary}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </Card>
  );
}

/** Under an item: the harnesses that do not enforce it, or nothing when every harness does. */
export function CoverageLine({ item, harnesses }: { item: CoverageItem; harnesses: CoverageHarness[] }) {
  const gaps = itemGaps(item, harnesses);
  if (!gaps.length) return null;
  return (
    <p className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-fg-muted">
      <span>Not enforced in</span>
      {gaps.map(({ harness, cell }) => (
        <Badge key={harness.id} tone={COVERAGE_INFO[cell.level].tone} title={coverageTitle(cell, {})}>
          {harness.name}: {coverageLabel(cell)}
        </Badge>
      ))}
    </p>
  );
}
