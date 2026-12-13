// Which URLs the CLI follows (TEMPA-237): https everywhere, plain http only on this machine (a local control plane
// in development), and for the control plane's own addresses the endpoint's origin.

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

function parse(value: string): URL | undefined {
  try {
    return new URL(value);
  } catch {
    return undefined;
  }
}

/** https, or http to this machine. Anything else (`file:`, `javascript:`, http to another host) is not. */
export function isSecureUrl(value: string): boolean {
  const url = parse(value);
  if (!url) return false;
  return url.protocol === "https:" || (url.protocol === "http:" && LOOPBACK.has(url.hostname));
}

/** Both URLs parse and share scheme, host and port. */
export function sameOrigin(a: string, b: string): boolean {
  const x = parse(a);
  const y = parse(b);
  return !!x && !!y && x.origin === y.origin && x.origin !== "null";
}
