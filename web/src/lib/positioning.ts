/**
 * The positioning pages under /why (TEMPA-103), as data: one hub and a page per theme and persona, rendered by
 * `components/positioning.tsx`. Positioning from the market analysis in Atlas and the epic (TEMPA-E9):
 * harness-agnostic first, per group, bring your own subscription, EU-owned, next to the vendors' own managed
 * settings. Rules for the copy, checked by `positioning.test.ts`:
 *  - name a harness as supported only when `HARNESSES` says so (a planned one is "<name> (planned)");
 *  - never promise "AI Act compliance" or call Tempa "compliant": say evidence of controlled, documented use;
 *  - no prices (the plan catalogue owns them) and no claims about another vendor's prices or roadmap.
 */
import { CONTENT_CLI_SUMMARY } from "./collected";
import { EARLY_ACCESS_NOTE, HARNESSES, LOCK_DOWN_NOTE } from "./product";

export interface Point {
  title: string;
  body: string;
}

export interface Section {
  id: string;
  heading: string;
  paragraphs?: string[];
  points?: Point[];
}

/** A comparison table: the first column names the row, the others compare. */
export interface Comparison {
  caption: string;
  columns: string[];
  rows: string[][];
}

export interface WhyPage {
  slug: string;
  /** Short name for links and the page's eyebrow. */
  label: string;
  title: string;
  /** The opening paragraph, also the meta description. */
  lead: string;
  sections: Section[];
  comparison?: Comparison;
}

const supported = HARNESSES.filter((h) => h.supported).map((h) => h.name);
const planned = HARNESSES.filter((h) => !h.supported).map((h) => `${h.name} (planned)`);

/** "Claude Code, Codex and GitHub Copilot" */
export const SUPPORTED_HARNESSES =
  supported.length > 1
    ? `${supported.slice(0, -1).join(", ")} and ${supported.at(-1)}`
    : (supported[0] ?? "");

export const WHY_HUB: WhyPage = {
  slug: "",
  label: "Why Tempa",
  title: "One control plane for every coding agent",
  lead: `Your developers use ${SUPPORTED_HARNESSES}, often side by side. Tempa gives each of them the same standards, guardrails and company context, per team, from one place, on the subscriptions they already have.`,
  sections: [
    {
      id: "problem",
      heading: "Every agent has its own settings",
      paragraphs: [
        "Each coding agent has its own instructions file, its own skills format, its own hooks and its own MCP configuration. A standard written for one agent does not reach the next, and a guardrail set in one vendor's admin console stops at that vendor.",
        "Teams differ too. The payments team needs stricter rules than the prototyping team, and a client project needs its own context. One configuration for the whole company does not fit either.",
      ],
    },
    {
      id: "control-plane",
      heading: "Describe it once, deliver it everywhere",
      points: [
        {
          title: "One profile per team",
          body: "Standards, skills, commands, subagents, policies and MCP endpoints per organisation, department, team and project. Each level inherits from the one above, and modes say whether a team may add to, change or only tighten what it inherits.",
        },
        {
          title: "Each harness in its own format",
          body: `Tempa renders the profile for ${SUPPORTED_HARNESSES}, and says per harness what it enforces natively and what it approximates.${planned.length ? ` ${planned.join(", ")} follows.` : ""}`,
        },
        {
          title: "Decisions on every tool call",
          body: "The same policy bundles decide for every harness: allow, ask or deny, with a reason and what to do instead.",
        },
        {
          title: "One view of the result",
          body: "Adoption, policy decisions and delivered work per team, across harnesses, and an audit log of every change.",
        },
      ],
    },
  ],
};

export const WHY_PAGES: WhyPage[] = [
  {
    slug: "vendor-settings",
    label: "Next to your vendors' settings",
    title: "Next to the vendors' own settings, not in place of them",
    lead: "The coding agents' business plans come with admin settings of their own: managed instructions, permission rules, MCP allowlists, usage analytics. Keep using them. Tempa covers what they leave out, and helps you lock them down.",
    comparison: {
      caption: "What a vendor's own admin settings cover, and what Tempa adds",
      columns: ["", "A vendor's own admin settings", "With Tempa"],
      rows: [
        [
          "Who it reaches",
          "Developers signed in to that vendor's business plan",
          "Every developer who signs in to Tempa, on a personal, team or company plan",
        ],
        [
          "Per team",
          "Typically one configuration for the whole organisation",
          "Per organisation, department, team and project, inherited with modes",
        ],
        ["Harnesses", "That vendor's own agent", `${SUPPORTED_HARNESSES} from one profile`],
        [
          "Company context",
          "Allow and deny lists of MCP servers",
          "An MCP proxy that adds the credentials, with a tool allowlist per team",
        ],
        [
          "Change control",
          "Edited in the vendor's admin console",
          "A Git repository with pull requests, or drafts reviewed and published in Tempa",
        ],
        [
          "Evidence",
          "Usage analytics for that vendor",
          "Adoption, decisions and work across harnesses, and a hash-chained audit log",
        ],
      ],
    },
    sections: [
      {
        id: "together",
        heading: "Use both",
        paragraphs: [
          `Tempa reads nothing from your vendor contracts and changes none of their settings. ${LOCK_DOWN_NOTE} Each pack builds on the vendor's own managed settings, and you review and deploy it yourself.`,
          "If every developer is on one vendor's enterprise plan and one configuration fits everyone, that vendor's settings may be all you need. Tempa is for the companies where that is not the case.",
        ],
      },
    ],
  },
  {
    slug: "engineering-leads",
    label: "For engineering leads",
    title: "For engineering leads: the same standards in every agent",
    lead: "You want your teams to get the benefit of AI coding agents without every developer working to different rules. Tempa makes your standards the default in every session, and shows you what happens.",
    sections: [
      {
        id: "what-you-get",
        heading: "What you get",
        points: [
          {
            title: "Your standards, everywhere",
            body: "Coding standards, review checklists, skills and commands written once, in every developer's agent, whichever one they prefer.",
          },
          {
            title: "A starter library",
            body: "Ready-made packs for common stacks and workflows to start from, which you adopt per team and make your own.",
          },
          {
            title: "Numbers per team",
            body: "Who has the CLI enrolled, how often agents are used, which guardrails fire, and what was delivered, per team. Names appear only on a work board you switch to names after a DPIA, and there is no minimum team size.",
          },
          {
            title: "A work board",
            body: "The issues agents are working on now and what they delivered, across harnesses, with a CSV for your own reporting.",
          },
        ],
      },
      {
        id: "start",
        heading: "Start small",
        paragraphs: [
          "Start with one team and the baseline guardrails. Each developer signs in once from their own agent; the profile arrives at the start of the next session. Widen it team by team once it works.",
        ],
      },
    ],
  },
  {
    slug: "platform-teams",
    label: "For platform teams",
    title: "For platform teams: config as code, for every harness",
    lead: "You run the developer platform. Tempa gives you one place for the agents' configuration, in the workflow you already use for everything else.",
    sections: [
      {
        id: "how",
        heading: "How it works for you",
        points: [
          {
            title: "GitOps or the web app",
            body: "Keep the configuration in a Git repository with pull requests and a webhook, or edit drafts in Tempa with a diff and a preview before you publish.",
          },
          {
            title: "Inheritance with modes",
            body: "Set the baseline at the top; each level below may add to it, change it or only tighten it, as you decide per setting.",
          },
          {
            title: "Policies as code",
            body: "Guardrails are Rego policy bundles with unit tests and sample events, tested against the live config before they ship.",
          },
          {
            title: "An MCP proxy",
            body: "Developers' agents reach your internal MCP servers through Tempa's local proxy, which adds the credentials in memory and allows only the tools each team may use.",
          },
          {
            title: "A CLI and plugins",
            body: `One \`tempa\` CLI and a plugin per harness for ${SUPPORTED_HARNESSES}; files Tempa renders stay out of your repositories' committed tree. ${EARLY_ACCESS_NOTE}`,
          },
          {
            title: "An admin API and MCP",
            body: "Everything the web app does is in the API, and in an MCP server for your own agents, with the same role checks.",
          },
        ],
      },
    ],
  },
  {
    slug: "security",
    label: "For security teams",
    title: "For security teams: a decision on every tool call",
    lead: "AI coding agents run commands, edit files and call tools on developers' machines. Tempa puts a policy decision in front of each tool call, keeps secrets out of prompts, and keeps a record.",
    sections: [
      {
        id: "controls",
        heading: "Controls",
        points: [
          {
            title: "Guardrails before the tool runs",
            body: "Every tool call is checked against the team's policies: allow, ask the developer, or deny with the reason. Tempa publishes per harness what happens when the check itself cannot run.",
          },
          {
            title: "Secrets stay out",
            body: "In Claude Code and Codex, a prompt that contains a secret or personal data such as a private key, an access token or an IBAN is stopped before it reaches the model provider. Where a harness cannot block a prompt, Tempa says so.",
          },
          {
            title: "MCP under control",
            body: "Only the MCP servers and tools you approve, per team. Tempa keeps the credentials encrypted and hands them to the developer's local proxy, which holds them in memory only and never writes them to disk.",
          },
          {
            title: "An audit log",
            body: "Every change to the configuration, every role granted and every sign-in, append-only and hash-chained.",
          },
        ],
      },
      {
        id: "honest",
        heading: "What client-side enforcement means",
        paragraphs: [
          `Tempa's guardrails run in the developer's own agent, like the vendors' own settings do: a control for teams that work in good faith, not a barrier against someone determined to get around it. ${LOCK_DOWN_NOTE}`,
          `Telemetry carries counts, pseudonyms instead of names and repository addresses, the device id, and the key of the work item an agent works on. Prompt text and tool details stay out unless you switch them on for a team; tool details include error messages and a work item's title, link and branch. ${CONTENT_CLI_SUMMARY}`,
        ],
      },
    ],
  },
  {
    slug: "eu",
    label: "EU-hosted, EU-owned",
    title: "EU-hosted and EU-owned",
    lead: "Tempa is built and run by Devleaps, a Dutch company. The control plane, its database, the telemetry and the policy decisions stay in the EU.",
    sections: [
      {
        id: "where",
        heading: "Where your data is",
        points: [
          {
            title: "Hosting",
            body: "Scaleway, a European cloud provider, in its EU regions. Secrets are kept in Scaleway's secret manager. Microsoft signs people in and sends Tempa's invitations and sign-in links by e-mail.",
          },
          {
            title: "What Tempa holds",
            body: "Your configuration, the people with a role (name and e-mail address) and their devices, the audit log, the credentials you give it, encrypted, and pseudonymised telemetry with a retention you set.",
          },
          {
            title: "What it does not",
            body: "Tempa calls no model provider. Prompts go from the developer's agent to the provider you chose; Tempa does not resell model access.",
          },
        ],
      },
      {
        id: "evidence",
        heading: "Evidence, not a certificate",
        paragraphs: [
          "The EU AI Act asks organisations that use AI to make sure their people use it with sufficient knowledge (Article 4). NIS2 asks for control over the tools and the supply chain of your development. Tempa does not make you compliant with either; it gives you evidence of controlled, documented use of AI in development: which standards and guardrails each team had, what they decided, and who changed them.",
        ],
      },
    ],
  },
];

export function whyPage(slug: string): WhyPage | undefined {
  return WHY_PAGES.find((page) => page.slug === slug);
}

/** The public paths of the positioning pages, for the sitemap. */
export const WHY_PATHS: string[] = ["/why", ...WHY_PAGES.map((page) => `/why/${page.slug}`)];
