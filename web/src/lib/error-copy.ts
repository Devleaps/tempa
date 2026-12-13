import type { ApiError } from "./api";

export interface ErrorCopy {
  kind: "forbidden" | "notFound" | "unavailable" | "other";
  title: string;
  body: string;
  detail?: string;
}

/** The words for a failed call, by status. Pure, so the 403 wording is tested. */
export function errorCopy(error: ApiError, what = "this"): ErrorCopy {
  if (error.forbidden) {
    return {
      kind: "forbidden",
      title: "Outside your part of the tree",
      body: `Your roles do not cover ${what}. Roles apply to the node they are bound to and everything below it; ask a platform owner or a node admin above it if you need access.`,
      detail: error.detail,
    };
  }
  if (error.notFound) {
    return {
      kind: "notFound",
      title: "Not found",
      body: `tempa-api does not know ${what}.`,
      detail: error.detail,
    };
  }
  if (error.unavailable) {
    return {
      kind: "unavailable",
      title: error.status === 0 ? "tempa-api cannot be reached" : "Not available right now",
      body:
        error.status === 0
          ? "The control plane did not answer. Try again in a moment."
          : "tempa-api answered, but this part is not set up or its data store is down.",
      detail: error.detail,
    };
  }
  return {
    kind: "other",
    title: "Something went wrong",
    body: `tempa-api answered ${error.status}.`,
    detail: error.detail,
  };
}
