/* Generated from schema/ by `make schema`. Do not edit. */

/**
 * defer: no policy has an opinion, the harness's own permission system decides
 */
export type DecisionKind = "allow" | "deny" | "ask" | "guidance" | "defer";

/**
 * The combined policy decision for one event. Strictest wins: deny > ask > guidance > allow > defer.
 */
export interface Decision {
  decision: DecisionKind;
  /**
   * Shown to the developer and the agent
   */
  reason?: string | null;
  /**
   * Correction for the agent; returned as additional context
   */
  guidance?: string | null;
  /**
   * Ids of the policies that produced this decision, for example universal/git
   */
  policy_ids: string[];
  /**
   * Config version of the bundles that were evaluated
   */
  bundle_version: string;
}
