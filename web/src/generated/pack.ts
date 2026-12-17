/* Generated from schema/ by `make schema`. Do not edit. */

/**
 * A semantic version without build metadata, for example 1.2.0 or 2.0.0-rc.1
 */
export type Semver = string;
export type AssetName = string;

/**
 * pack.yaml: the manifest of a Tempa library pack (TEMPA-117), a versioned set of standards, skills, commands, agents, policy bundles and MCP templates. See docs/library.md.
 */
export interface Pack {
  /**
   * The pack's slug, unique on the installation, for example python-fastapi
   */
  id: string;
  name: string;
  description?: string;
  /**
   * tempa for the installation's own packs, else the publishing tenant's id
   */
  publisher?: string;
  version: Semver;
  /**
   * Newest first; the first entry is this version
   *
   * @minItems 1
   */
  changelog: [ChangelogEntry, ...ChangelogEntry[]];
  requires?: PackRequires;
  contents?: PackContents;
  defaults?: PackDefaults | null;
}
export interface ChangelogEntry {
  version: Semver;
  date?: string | null;
  /**
   * @minItems 1
   */
  changes: [string, ...string[]];
}
export interface PackRequires {
  /**
   * The oldest Tempa version the pack works with
   */
  tempa?: Semver | null;
}
/**
 * The pack's assets by kind; must match its files exactly
 */
export interface PackContents {
  standards?: AssetName[];
  skills?: AssetName[];
  commands?: AssetName[];
  agents?: AssetName[];
  /**
   * Policy bundles: Rego packages, so underscores are allowed
   */
  policies?: string[];
  mcp?: AssetName[];
}
export interface PackDefaults {
  /**
   * Settings with modes, as in a node.yaml, that a subscriber can adopt; they name only the pack's assets
   */
  settings?: {
    [k: string]: {};
  };
}
