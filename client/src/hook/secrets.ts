// A conservative local check for secrets and personal data in prompts. It names what it found, never the
// value. False positives block a prompt, so every pattern is narrow; IBANs and BSNs must pass their checksum.

export interface Finding {
  kind: string;
}

interface Rule {
  kind: string;
  pattern: RegExp;
  valid?: (match: RegExpExecArray) => boolean;
}

const PLACEHOLDER =
  /^(?:<.*>|\$\{?.*|\{\{.*|x{3,}|\*{3,}|\.{3,}|changeme|password|secret|example|redacted|your[_-].*)$/i;

/** ISO 13616 mod-97 check. */
export function validIban(raw: string): boolean {
  const iban = raw.replace(/ /g, "").toUpperCase();
  if (!/^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$/.test(iban)) return false;
  const rearranged = iban.slice(4) + iban.slice(0, 4);
  let remainder = 0;
  for (const ch of rearranged) {
    const value = /\d/.test(ch) ? ch : String(ch.charCodeAt(0) - 55);
    for (const digit of value) remainder = (remainder * 10 + Number(digit)) % 97;
  }
  return remainder === 1;
}

/** Dutch BSN "elfproef": 9 digits, weights 9..2 and -1, sum divisible by 11. */
export function validBsn(raw: string): boolean {
  if (!/^\d{9}$/.test(raw) || /^0+$/.test(raw)) return false;
  const digits = [...raw].map(Number);
  const sum = digits.reduce((acc, d, i) => acc + d * (i === 8 ? -1 : 9 - i), 0);
  return sum % 11 === 0;
}

const RULES: Rule[] = [
  { kind: "a private key", pattern: /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----/ },
  { kind: "an AWS access key", pattern: /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/ },
  {
    kind: "an AWS secret key",
    pattern: /aws_secret_access_key\s*[=:]\s*["']?[A-Za-z0-9/+]{40}\b/i,
  },
  { kind: "a GitHub token", pattern: /\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b/ },
  { kind: "an Anthropic API key", pattern: /\bsk-ant-[A-Za-z0-9_-]{20,}/ },
  { kind: "a Slack token", pattern: /\bxox[abposr]-[A-Za-z0-9-]{10,}/ },
  {
    kind: "a password or secret",
    pattern:
      /(?<![A-Za-z])(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)["']?\s*[=:]\s*["']?([^\s"'`,;]{8,})/i,
    valid: (m) => !PLACEHOLDER.test(m[1] ?? ""),
  },
  {
    kind: "an IBAN",
    pattern: /\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b/,
    valid: (m) => validIban(m[0]),
  },
  {
    kind: "a BSN",
    pattern: /\b(?:bsn|burgerservicenummer|sofinummer)\b\D{0,20}(\d{9})\b/i,
    valid: (m) => validBsn(m[1] ?? ""),
  },
];

export function findSecrets(text: string): Finding[] {
  const found: Finding[] = [];
  for (const rule of RULES) {
    const re = new RegExp(
      rule.pattern.source,
      rule.pattern.flags.includes("g") ? rule.pattern.flags : `${rule.pattern.flags}g`,
    );
    for (let m = re.exec(text); m; m = re.exec(text)) {
      if (!rule.valid || rule.valid(m)) {
        found.push({ kind: rule.kind });
        break;
      }
    }
  }
  return found;
}

export function blockReason(findings: Finding[]): string {
  const kinds = findings.map((f) => f.kind);
  const what = kinds.length > 1 ? `${kinds.slice(0, -1).join(", ")} and ${kinds.at(-1)}` : kinds[0];
  return `Tempa blocked this prompt: it looks like it contains ${what}. Remove it (use an environment variable or a secret store for credentials, and leave personal data out) and send the prompt again.`;
}
