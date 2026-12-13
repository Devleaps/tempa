/**
 * The public docs site (TEMPA-104): which files in `docs/` are public, under which name, and how their links
 * become links of the site. Pure; reading the files is `docs-source.ts`. Only the allowlist below is served:
 * operations, runbooks, auth internals, telemetry internals, Devleaps' own gateway setup, the backlog, spikes,
 * the pilot, legal drafts and security reviews stay internal. A test keeps this list, `.dockerignore` (which
 * puts exactly these files into the image) and the files in step.
 */
import { headingSlug, parseMarkdown, plainText, type Block } from "./markdown";
import { EARLY_ACCESS_HARNESSES, GENERAL_HARNESSES, listNames } from "./product";

export interface DocPage {
  slug: string;
  /** The file in `docs/`. */
  file: string;
  title: string;
  summary: string;
}

export interface DocGroup {
  title: string;
  pages: DocPage[];
}

export const DOC_GROUPS: DocGroup[] = [
  {
    title: "Get started",
    pages: [
      {
        slug: "install",
        file: "install.md",
        title: "Install",
        summary: `The plugin for ${listNames(GENERAL_HARNESSES)}, and for ${listNames(EARLY_ACCESS_HARNESSES)} in early access; logging in, updates and troubleshooting.`,
      },
      {
        slug: "cli",
        file: "cli.md",
        title: "The tempa CLI",
        summary: "Commands, sync and the profile cache, how each harness is rendered, several tenants, CI.",
      },
      {
        slug: "accounts",
        file: "accounts.md",
        title: "Claude accounts",
        summary: "Why the kind of Claude account matters, what Tempa can see of it, and how to switch.",
      },
    ],
  },
  {
    title: "Configure",
    pages: [
      {
        slug: "config",
        file: "config.md",
        title: "Config as code",
        summary:
          "The config repo's layout, settings and modes, validation, publishing, Git sources and drafts.",
      },
      {
        slug: "profiles",
        file: "profiles.md",
        title: "Effective profiles",
        summary: "How a developer's profile for a repo is resolved, signed and explained.",
      },
      {
        slug: "library",
        file: "library.md",
        title: "The starter library",
        summary: "Packs of standards, skills and policies to start from: format, versions and subscriptions.",
      },
    ],
  },
  {
    title: "Guardrails",
    pages: [
      {
        slug: "policies",
        file: "policies.md",
        title: "Policies",
        summary: "Rego policy bundles, how a decision is made, the MCP allowlist, writing and testing rules.",
      },
      {
        slug: "when-tempa-says-no",
        file: "when-tempa-says-no.md",
        title: "When Tempa says no",
        summary: "What a deny or ask means, how to ask for an exception, and who decides.",
      },
      {
        slug: "hooks",
        file: "hooks.md",
        title: "Hooks per harness",
        summary: `What Tempa does on each hook event in ${listNames([...GENERAL_HARNESSES, ...EARLY_ACCESS_HARNESSES])}.`,
      },
    ],
  },
  {
    title: "MCP",
    pages: [
      {
        slug: "mcp-proxy",
        file: "mcp-proxy.md",
        title: "Company context: the MCP proxy",
        summary:
          "How each repo gets exactly the MCP endpoints of its profile, with credentials held in memory, never on disk.",
      },
      {
        slug: "mcp-server",
        file: "mcp-server.md",
        title: "The Tempa MCP server",
        summary: "Everything the admin app does, as MCP tools for your own agents.",
      },
      {
        slug: "mcp-clients",
        file: "mcp-clients.md",
        title: "Connecting an AI client",
        summary: "Adding Tempa's MCP server to Claude Code, claude.ai, Codex, Gemini CLI and GitHub Copilot.",
      },
    ],
  },
  {
    title: "Self-hosting",
    pages: [
      {
        slug: "self-hosting",
        file: "self-hosting.md",
        title: "Self-hosting Tempa",
        summary:
          "Run Tempa yourself: Helm, Azure Container Apps or one machine, logins, telemetry, backups and upgrades.",
      },
      {
        slug: "configuration",
        file: "configuration.md",
        title: "Configuration reference",
        summary: "Every setting of tempa-api, generated from the code.",
      },
    ],
  },
];

export const DOC_PAGES: DocPage[] = DOC_GROUPS.flatMap((group) => group.pages);

export function docPage(slug: string): DocPage | undefined {
  return DOC_PAGES.find((page) => page.slug === slug);
}

/** The public paths of the docs, for the sitemap. */
export const DOC_PATHS: string[] = ["/docs", ...DOC_PAGES.map((page) => `/docs/${page.slug}`)];

/**
 * Where a link in a doc goes on the site: web and mail links as they are, anchors on the page, another public
 * page as `/docs/<slug>#anchor`. A link to a file that is not public, or anywhere else in the repository, is
 * null: shown as text, so the site never links to what it does not serve.
 */
export function docHref(href: string | null): string | null {
  if (!href) return null;
  if (/^(https?:|mailto:|#)/i.test(href)) return href;
  const match = /^(?:\.\/)?([\w.-]+\.md)(#[\w-]*)?$/.exec(href);
  if (!match) return null;
  const page = DOC_PAGES.find((p) => p.file === match[1]);
  return page ? `/docs/${page.slug}${match[2] ?? ""}` : null;
}

/** HTML comments (notes for maintainers) never reach the page. */
export function stripComments(source: string): string {
  return source.replace(/<!--[\s\S]*?-->/g, "");
}

export interface DocHeading {
  level: number;
  text: string;
  id: string;
}

/** A doc ready to render: its blocks, the id of each heading (deduplicated as GitHub does), its description. */
export interface ParsedDoc {
  blocks: Block[];
  headings: DocHeading[];
  /** The id of each top-level heading block. */
  ids: Map<Block, string>;
  description: string;
}

/** `headingOffset` moves every heading down, for a doc shown inside a page that has its own `h1`. */
export function parseDoc(source: string, headingOffset = 0): ParsedDoc {
  const blocks = parseMarkdown(stripComments(source)).map((block) =>
    block.type === "heading" ? { ...block, level: Math.min(block.level + headingOffset, 6) } : block,
  );
  const seen = new Map<string, number>();
  const headings: DocHeading[] = [];
  const ids = new Map<Block, string>();
  for (const block of blocks) {
    if (block.type !== "heading") continue;
    const base = headingSlug(block.children);
    const count = seen.get(base) ?? 0;
    seen.set(base, count + 1);
    const id = count ? `${base}-${count}` : base;
    ids.set(block, id);
    headings.push({ level: block.level, text: plainText(block.children), id });
  }
  const first = blocks.find(
    (block): block is Extract<Block, { type: "paragraph" }> => block.type === "paragraph",
  );
  return { blocks, headings, ids, description: first ? truncate(plainText(first.children), 160) : "" };
}

function truncate(text: string, max: number): string {
  if (text.length <= max) return text;
  return `${text.slice(0, text.lastIndexOf(" ", max - 1))}…`;
}
