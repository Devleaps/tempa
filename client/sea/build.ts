// The standalone tempa binary (TEMPA-112): the CLI as a Node single executable application (SEA), so a
// developer needs no Node. Pure helpers here; client/sea/cli.ts runs the build (client/build-sea.mjs).
// Node builds it itself (`node --build-sea`, Node 25.5+), so there is no new dependency.

/** Every platform a binary is built for, named as the plugin's launcher looks for it (`bin/tempa-<target>`). */
export const TARGETS = ["darwin-arm64", "darwin-x64", "linux-x64", "linux-arm64", "win-x64"] as const;
export type Target = (typeof TARGETS)[number];

export function isTarget(value: string): value is Target {
  return (TARGETS as readonly string[]).includes(value);
}

/** The target of this machine; undefined where no binary is built (FreeBSD, 32-bit, Windows on Arm). */
export function hostTarget(platform: string, arch: string): Target | undefined {
  const os = platform === "win32" ? "win" : platform;
  const name = `${os}-${arch}`;
  return isTarget(name) ? name : undefined;
}

/** The file name of a target's binary, as the launcher looks for it. */
export function binaryName(target: Target): string {
  return target.startsWith("win-") ? `tempa-${target}.exe` : `tempa-${target}`;
}

/** The first Node with `--build-sea`. */
export const MIN_BUILD_NODE = "25.5.0";

export function supportsBuildSea(nodeVersion: string): boolean {
  const parts = nodeVersion.replace(/^v/, "").split(".").map(Number);
  const min = MIN_BUILD_NODE.split(".").map(Number);
  for (let i = 0; i < 3; i++) {
    const d = (parts[i] ?? 0) - (min[i] ?? 0);
    if (d) return d > 0;
  }
  return true;
}

/**
 * The SEA configuration. CommonJS (the default `mainFormat`) works on every Node with `--build-sea`. No code
 * cache or snapshot: the binary stays byte-for-byte reproducible from the bundle and the Node release.
 */
export function seaConfig(main: string, output: string): Record<string, unknown> {
  return {
    main,
    output,
    disableExperimentalSEAWarning: true,
    useCodeCache: false,
    useSnapshot: false,
  };
}

/** One line of a `sha256sum`-style checksum file (`sha256sum -c` and `shasum -a 256 -c` read it). */
export function checksumLine(sha256: string, file: string): string {
  return `${sha256}  ${file}`;
}

export interface BundledPackage {
  name: string;
  version: string;
  license?: string;
}

/**
 * The npm packages a bundle contains, from esbuild's metafile inputs (`node_modules/<name>/...`, also through
 * pnpm's `.pnpm/<name>@<version>/node_modules/<name>/`): the package directory of each, once.
 */
export function packageDirs(inputs: string[]): string[] {
  const dirs = new Set<string>();
  for (const input of inputs) {
    const path = input.replace(/\\/g, "/");
    const at = path.lastIndexOf("node_modules/");
    if (at < 0) continue;
    const rest = path.slice(at + "node_modules/".length).split("/");
    const name = rest[0]?.startsWith("@") ? `${rest[0]}/${rest[1] ?? ""}` : rest[0];
    if (!name || name.endsWith("/")) continue;
    dirs.add(`${path.slice(0, at)}node_modules/${name}`);
  }
  return [...dirs].sort();
}

export interface SbomInput {
  version: string;
  target: Target;
  nodeVersion: string;
  packages: BundledPackage[];
  /** ISO time of the build. */
  timestamp: string;
  serialNumber: string;
}

/** A CycloneDX 1.5 SBOM of the binary: the bundled npm packages and the Node runtime inside it. */
export function sbom(input: SbomInput): Record<string, unknown> {
  const unique = new Map<string, BundledPackage>();
  for (const p of input.packages) unique.set(`${p.name}@${p.version}`, p);
  const components = [...unique.values()]
    .sort((a, b) => a.name.localeCompare(b.name) || a.version.localeCompare(b.version))
    .map((p) => ({
      type: "library",
      name: p.name,
      version: p.version,
      purl: `pkg:npm/${p.name.startsWith("@") ? `%40${p.name.slice(1)}` : p.name}@${p.version}`,
      ...(p.license ? { licenses: [{ expression: p.license }] } : {}),
    }));
  const node = input.nodeVersion.replace(/^v/, "");
  return {
    bomFormat: "CycloneDX",
    specVersion: "1.5",
    serialNumber: input.serialNumber,
    version: 1,
    metadata: {
      timestamp: input.timestamp,
      component: {
        type: "application",
        name: "tempa",
        version: input.version,
        purl: `pkg:npm/%40devleaps/tempa@${input.version}`,
        properties: [{ name: "tempa:target", value: input.target }],
      },
    },
    components: [
      ...components,
      { type: "platform", name: "node", version: node, purl: `pkg:generic/node@${node}` },
    ],
  };
}
