// POSIX shell quoting for command lines Tempa writes into settings and scripts.

/** A word as is when it is safe, else single-quoted. */
export function shellQuote(value: string): string {
  return /^[\w@%+=:,./-]+$/.test(value) ? value : `'${value.replace(/'/g, "'\\''")}'`;
}
