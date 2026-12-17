# The standalone tempa binary

`tempa` also builds as one executable per platform, with Node inside it, so a developer needs no Node
(TEMPA-112). It is the same CLI as `client/dist/tempa.js`, bundled as a Node
[single executable application](https://nodejs.org/api/single-executable-applications.html) (SEA). Node builds
it itself with `node --build-sea` (Node 25.5 or newer), so the build adds no dependency.

**Status: internal.** The binaries are built and kept as workflow artifacts only. Nothing is published, and the
released plugins do not carry them yet. Shipping them in the plugins, or offering them for download, is a later
decision (TEMPA-E10).

## Targets

| Target | File | Built on |
|--------|------|----------|
| `darwin-arm64` | `tempa-darwin-arm64` | `macos-15` |
| `darwin-x64` | `tempa-darwin-x64` | `macos-15-intel` |
| `linux-x64` | `tempa-linux-x64` | `ubuntu-24.04` |
| `linux-arm64` | `tempa-linux-arm64` | `ubuntu-24.04-arm` |
| `win-x64` | `tempa-win-x64.exe` | `windows-2025` |

Each target is built on its own platform: the binary is that platform's Node with the CLI injected, and macOS
and Windows sign it there. Every binary carries the Node of the build (26 in CI), not the Node 20 floor of the
npm package.

## Building

```sh
pnpm install --frozen-lockfile
node client/build-sea.mjs build          # dist/sea/tempa-<this target>[.exe] and its SBOM
node client/build-sea.mjs checksums dist/sea
```

`build --bundle-only` stops after the first step and runs the bundle with the Node you have (any Node 20+).
CI's `client-node20` job runs it on every pull request.

`build` needs Node 25.5 or newer. It refuses a `--target` other than this machine's. It does these steps:

1. Bundles `client/src/main.ts` as one CommonJS file (`dist/sea/tempa.cjs`), with the version from
   `client/package.json`.
2. Writes `sea-config.json` (no code cache or snapshot, no experimental warning) and runs
   `node --build-sea`.
3. On macOS, signs the binary ad hoc. Apple silicon runs only signed code, and the release replaces that
   signature with the Developer ID.
4. Runs `<binary> --version` and checks the version.
5. Writes `<binary>.cdx.json`: a CycloneDX 1.5 SBOM of the npm packages in the bundle (from esbuild's
   metafile) and the Node inside.

`checksums DIR` writes `<binary>.sha256` for each binary in DIR, in `sha256sum` format (`sha256sum -c` and
`shasum -a 256 -c` read it). Run it after signing, because signing changes the bytes.

## The workflow

`.github/workflows/build-binaries.yml` runs on:

- manual dispatch (`gh workflow run build-binaries --ref <branch>`, once the workflow is on `main`);
- a `cli-v*` tag;
- a pull request that changes the binary's build. A pull request is never signed.

It needs only `contents: read`, and its actions are pinned to commits. For each target it does these steps:

1. Builds the binary.
2. Signs it and notarises it, when the secrets below exist. Otherwise it adds a notice that the binary is
   unsigned.
3. Checks that the signed binary still runs.
4. Checks that the plugin's launcher picks the binary with no Node on the PATH (macOS and Linux).
5. Writes the checksum.
6. Uploads `tempa-<target>`, `.sha256` and `.cdx.json` as the artifact `tempa-<target>`, kept for 30 days.

### Signing (human steps)

Signing keys and certificates are never in the repo. A person creates them and adds them as repository or
organisation secrets. Without them, the matching step is skipped.

| Secret | For |
|--------|-----|
| `APPLE_CERTIFICATE_P12` | The Developer ID Application certificate and its private key, as a `.p12`, base64 |
| `APPLE_CERTIFICATE_PASSWORD` | The `.p12`'s password |
| `APPLE_SIGNING_IDENTITY` | For example `Developer ID Application: Devleaps B.V. (TEAMID)` |
| `APPLE_NOTARY_KEY` | An App Store Connect API key (`.p8`, base64) with the Developer role, for `notarytool` |
| `APPLE_NOTARY_KEY_ID`, `APPLE_NOTARY_ISSUER` | That key's id and issuer id |
| `WINDOWS_CERTIFICATE_PFX` | An Authenticode code-signing certificate with its key, as a `.pfx`, base64 |
| `WINDOWS_CERTIFICATE_PASSWORD` | The `.pfx`'s password |

macOS:

- Signs with the hardened runtime and `client/sea/entitlements.plist`. These are the JIT entitlements V8
  needs, as Node's own release uses.
- Submits a zip to Apple's notary service and waits for the answer.
- Cannot staple a bare executable: Gatekeeper checks the notarisation online the first time the binary runs.

Windows:

- Signs with `signtool`, using SHA-256 and an RFC 3161 timestamp.
- Code-signing certificates issued since June 2023 keep their key in hardware (an HSM or a cloud signing
  service) and cannot be exported as a `.pfx`. With such a certificate, replace this step with the provider's
  signing action, for example Azure Trusted Signing.

## The launcher

The plugin's launcher (`plugins/core/bin/tempa-launch`) prefers a binary over Node. This is the order:

1. `TEMPA_CLI`, if set: the JavaScript CLI, run with Node, as before.
2. `TEMPA_BINARY`, else `bin/tempa-<target>` next to the launcher, when it is executable. The target comes
   from `uname -s` and `uname -m`.
3. Node 20+ with the bundled `bin/tempa.mjs` or another tempa, as before.

When a binary cannot be executed (exit 126 or 127, for example the wrong architecture or a quarantine block),
the launcher falls back to Node. If Node is missing too, a hook still fails closed with the fix. A hook that
the binary fails in any other way is turned into exit 2, as it is for Node.

Inside the binary, the CLI does not record `~/.tempa/node-path` or `cli-path`. Those paths would point at the
binary, which is not a Node.
