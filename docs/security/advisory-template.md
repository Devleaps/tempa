# Security advisory template

Copy this into the GitHub Security Advisory draft (Security, Advisories) when the fix is ready
([advisories.md](advisories.md)). GitHub's form has its own fields for the title, CVE, severity (CVSS vector),
affected and patched versions and credits; the rest goes in the description. Write for an operator who has to
decide today whether to upgrade: what is affected, what an attacker can do, what to do. No exploit code.

---

**Title:** `<component>: <what an attacker can do>` (for example "tempa-api: a member of one tenant can read
another tenant's audit log")

**Package / ecosystem:** `tempa-api` and `tempa-web` images (`ghcr.io/devleaps/tempa-<edition>-api`, `-web`), the Helm
chart, or the `tempa` CLI, as applicable.

**Affected versions:** `>= vA.B.C, < vX.Y.Z` per line, for example:

| Channel or line   | Affected              | Fixed in |
| ----------------- | --------------------- | -------- |
| edge and stable   | `>= v1.4.0, < v1.7.2` | `v1.7.2` |
| LTS `release/1.6` | `>= v1.6.0, < v1.6.5` | `v1.6.5` |

**Severity:** CVSS v4.0 vector and score.

**CWE:** the closest CWE (for example CWE-639, authorization bypass through a user-controlled key).

**Credits:** the reporter as they want to be named (or not at all), and the fixers.

## Description

### Summary

One paragraph: the weakness, the component, who can exploit it (anonymous, any signed-in user, a member of a
tenant, an operator) and the impact.

### Impact

What an attacker can read, change or stop, and what they need first. Say whether the tenant boundary or a
guardrail is affected. Say what is **not** affected.

### Patches

Upgrade to the fixed version of your channel or LTS line (table above). For the Helm chart: `helm upgrade` to
chart version `X.Y.Z`. Tempa Cloud was patched on `<date>`; its customers need to do nothing.

### Workarounds

What an operator can do until they upgrade (a setting, a network rule, turning a feature off), or "None".

### How to tell whether you were affected

Log lines, audit events or queries that show an attempt or a successful exploit, if any.

### References

- The fix: `<commit or pull request>`
- Release notes: `<release links>`
- [docs/security/advisories.md](https://github.com/Devleaps/tempa/blob/main/docs/security/advisories.md)

### Timeline

| Date (Europe/Amsterdam) | Event                                   |
| ----------------------- | --------------------------------------- |
| `<date>`                | Reported                                |
| `<date>`                | Confirmed and triaged                   |
| `<date>`                | Private customers notified (embargo)    |
| `<date>`                | Fixed releases and this advisory public |
