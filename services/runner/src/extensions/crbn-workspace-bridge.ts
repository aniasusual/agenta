import * as fs from "node:fs";
import * as path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import type { AgentRunRequest } from "../protocol.ts";

export const CRBN_WORKSPACE_BRIDGE_ENV = "AGENTA_AGENT_CRBN_WORKSPACE_BRIDGE";

export interface CrbnAgentIdentity {
  project?: string;
  role?: string;
  workflowId?: string;
  name?: string;
  tools?: string[];
  sig?: string;
}

export interface DynamicWorkspaceToolReadOnlyRule {
  field: string;
  values: readonly string[];
  defaultValue?: string;
}

export interface WorkspaceToolSpec {
  name: string;
  description: string;
  snippet: string;
  guidelines: readonly string[];
  parameters: Record<string, unknown>;
  asyncJob?: boolean;
  readOnly?: DynamicWorkspaceToolReadOnlyRule;
}

export interface CrbnWorkspaceBridgeConfig {
  url: string;
  project: string;
  agentId: string;
  agentSig?: string;
  token?: string;
  tokenEnv?: string;
  jobPollWaitMs?: number;
  allowedTools?: string[];
  permissionDefault?: string;
  domainToolSpecs?: WorkspaceToolSpec[];
}

const IDENTITY_COMMENT_RE = /<!--\s*CRBN_AGENT_IDENTITY:\s*(\{[\s\S]*?\})\s*-->/;
const SINGLE_HOP_RPC_TIMEOUT_MS = 35_000;
const ASYNC_MEDIA_JOB_DEADLINE_MS = 10 * 60_000;
const DEFAULT_JOB_POLL_WAIT_MS = 2_500;

const ASYNC_JOB_TOOLS: Record<string, true> = {
  crbn_demo: true,
  crbn_media: true,
  crbn_research: true,
  bash: true,
};
export function parseCrbnAgentIdentity(agentsMd?: string): CrbnAgentIdentity | undefined {
  if (typeof agentsMd !== "string" || !agentsMd) return undefined;
  const match = agentsMd.match(IDENTITY_COMMENT_RE);
  if (!match?.[1]) return undefined;
  try {
    const parsed = JSON.parse(match[1]) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return undefined;
    const rawTools = Array.isArray(parsed.tools)
      ? parsed.tools
          .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
          .map((x) => x.trim())
      : undefined;
    const sig =
      typeof parsed.sig === "string" && parsed.sig.trim().length > 0
        ? parsed.sig.trim()
        : undefined;
    return {
      project: typeof parsed.project === "string" ? parsed.project.trim() : undefined,
      role: typeof parsed.role === "string" ? parsed.role.trim() : undefined,
      workflowId: typeof parsed.workflowId === "string" ? parsed.workflowId.trim() : undefined,
      name: typeof parsed.name === "string" ? parsed.name.trim() : undefined,
      ...(rawTools ? { tools: rawTools } : {}),
      ...(sig ? { sig } : {}),
    };
  } catch {
    return undefined;
  }
}

function toWorkspaceToolEndpoint(rawBaseUrl: string): string {
  const trimmed = rawBaseUrl.trim().replace(/\/+$/, "");
  if (trimmed.endsWith("/workspace-tool")) return trimmed;
  return `${trimmed}/workspace-tool`;
}

function isCrbnGatewayEndpointUrl(rawUrl: string): boolean {
  try {
    const u = new URL(rawUrl);
    return (
      u.pathname.includes("/api/llm-proxy") ||
      u.hostname === "crbn-gateway" ||
      u.hostname.startsWith("crbn-gateway.")
    );
  } catch {
    return false;
  }
}

function parseDynamicDomainToolSpecs(raw: unknown): WorkspaceToolSpec[] | undefined {
  if (!Array.isArray(raw) || raw.length === 0) return undefined;
  const out: WorkspaceToolSpec[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const rec = item as Record<string, unknown>;
    const name = typeof rec.name === "string" ? rec.name.trim() : "";
    const description = typeof rec.description === "string" ? rec.description.trim() : "";
    if (!name || !description || seen.has(name)) continue;
    if (!rec.parameters || typeof rec.parameters !== "object" || Array.isArray(rec.parameters)) {
      continue;
    }
    seen.add(name);
    const snippet = typeof rec.snippet === "string" && rec.snippet.trim() ? rec.snippet.trim() : description;
    const guidelines = Array.isArray(rec.guidelines)
      ? rec.guidelines.filter((g): g is string => typeof g === "string" && g.trim().length > 0)
      : [];
    let readOnly: DynamicWorkspaceToolReadOnlyRule | undefined;
    if (rec.readOnly && typeof rec.readOnly === "object" && !Array.isArray(rec.readOnly)) {
      const ro = rec.readOnly as Record<string, unknown>;
      const field = typeof ro.field === "string" ? ro.field.trim() : "";
      const values = Array.isArray(ro.values)
        ? ro.values.filter((v): v is string => typeof v === "string" && v.trim().length > 0)
        : [];
      if (field && values.length > 0) {
        readOnly = {
          field,
          values,
          ...(typeof ro.defaultValue === "string" ? { defaultValue: ro.defaultValue } : {}),
        };
      }
    }
    out.push({
      name,
      description,
      snippet,
      guidelines,
      parameters: rec.parameters as Record<string, unknown>,
      ...(typeof rec.asyncJob === "boolean" ? { asyncJob: rec.asyncJob } : {}),
      ...(readOnly ? { readOnly } : {}),
    });
  }
  return out.length > 0 ? out : undefined;
}

export function resolveCrbnWorkspaceBridgeFromRequest(
  request: AgentRunRequest
): CrbnWorkspaceBridgeConfig | undefined {
  const identity = parseCrbnAgentIdentity(request.agentsMd);
  const rawPermDefault =
    typeof request.permissions?.default === "string"
      ? request.permissions.default.trim().toLowerCase()
      : undefined;
  // 1. Check explicit sandbox credential binding `CRBN_WORKSPACE_BRIDGE`
  const explicitBinding = (request.sandboxCredentials ?? []).find(
    (c) => c?.binding?.kind === "environment" && c.binding.name === "CRBN_WORKSPACE_BRIDGE"
  );
  if (explicitBinding?.value) {
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(explicitBinding.value) as Record<string, unknown>;
    } catch (err) {
      throw new Error(
        `Invalid JSON in CRBN_WORKSPACE_BRIDGE credential: ${
          err instanceof Error ? err.message : String(err)
        }`
      );
    }
    const url = typeof parsed?.url === "string" ? parsed.url.trim() : "";
    const project =
      (typeof parsed?.project === "string" ? parsed.project.trim() : "") ||
      identity?.project ||
      "";
    const token = typeof parsed?.token === "string" ? parsed.token.trim() : "";
    const agentId =
      (typeof parsed?.agentId === "string" ? parsed.agentId.trim() : "") ||
      identity?.role ||
      "ops";
    if (!url || !project || !token) {
      throw new Error(
        "Incomplete CRBN_WORKSPACE_BRIDGE credential: 'url', 'project', and 'token' are required."
      );
    }
    const explicitTools = Array.isArray(parsed?.allowedTools)
      ? parsed.allowedTools
          .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
          .map((x) => x.trim())
      : identity?.tools;
    const explicitSig =
      (typeof parsed?.agentSig === "string" && parsed.agentSig.trim()) ||
      identity?.sig ||
      undefined;
    const dynamicSpecs = parseDynamicDomainToolSpecs(parsed?.domainToolSpecs);
    return {
      url: toWorkspaceToolEndpoint(url),
      project,
      agentId,
      ...(explicitSig ? { agentSig: explicitSig } : {}),
      token,
      ...(explicitTools ? { allowedTools: explicitTools } : {}),
      ...(rawPermDefault ? { permissionDefault: rawPermDefault } : {}),
      ...(dynamicSpecs ? { domainToolSpecs: dynamicSpecs } : {}),
    };
  }

  // 2. Derive from CRBN_AGENT_IDENTITY + CRBN Model Gateway / operator bridge env
  if (!identity?.project) return undefined;

  const operatorUrl = process.env.CRBN_WORKSPACE_BRIDGE_URL?.trim() || "";
  const operatorToken = process.env.CRBN_WORKSPACE_BRIDGE_TOKEN?.trim() || "";
  if (operatorUrl && operatorToken) {
    return {
      url: toWorkspaceToolEndpoint(operatorUrl),
      project: identity.project,
      agentId: identity.role || "ops",
      ...(identity.sig ? { agentSig: identity.sig } : {}),
      token: operatorToken,
      ...(identity.tools ? { allowedTools: identity.tools } : {}),
      ...(rawPermDefault ? { permissionDefault: rawPermDefault } : {}),
    };
  }

  const connSlug = request.connection?.slug?.trim() || "";
  const modelBaseUrl = request.modelConnection?.endpoint?.baseUrl?.trim() || "";
  const isCrbnGatewayConn =
    connSlug.startsWith("crbn-model-gateway") ||
    (modelBaseUrl.length > 0 && isCrbnGatewayEndpointUrl(modelBaseUrl));

  if (!isCrbnGatewayConn || !modelBaseUrl) return undefined;

  const openAiKeyCred = (request.modelConnection?.credentials ?? []).find(
    (c) => c?.binding?.kind === "environment" && c.binding.name === "OPENAI_API_KEY"
  );
  if (!openAiKeyCred?.value) return undefined;

  return {
    url: toWorkspaceToolEndpoint(modelBaseUrl),
    project: identity.project,
    agentId: identity.role || "ops",
    ...(identity.sig ? { agentSig: identity.sig } : {}),
    tokenEnv: "OPENAI_API_KEY",
    ...(identity.tools ? { allowedTools: identity.tools } : {}),
    ...(rawPermDefault ? { permissionDefault: rawPermDefault } : {}),
  };
}

export function isCrbnWorkspaceBridgeRun(request: AgentRunRequest): boolean {
  return resolveCrbnWorkspaceBridgeFromRequest(request) !== undefined;
}

const CRBN_STORAGE_SECTION = [
  "## Files and storage",
  "",
  "Your working directory is the live project workspace. Save company deliverables and artifacts under `company/` (or `.80degrees/vault/`). Link created or updated files relative to the workspace root, e.g. `[CHANGELOG.md](company/CHANGELOG.md)`.",
].join("\n");

export const CRBN_COMPANY_AGENT_PREAMBLE =
  "You are an autonomous company agent operating in the live project workspace. Follow your role instructions, authorized tools, and approval gates. Never edit application source code directly; delegate code changes to the Engineering Agent.";

/**
 * Adapts Pi's default coding-agent base system prompt for CRBN company agents:
 * - Replaces Pi's hardcoded coding-assistant preamble with the CRBN company-agent preamble.
 * - Strips Pi's internal `<docs>` block (runner-local node_modules paths and Pi TUI/SDK internals).
 * - Preserves `<tools>`, `<rules>`, `<addendum>`, `<project_context>`, `<skills>`, and `<cwd>` intact.
 */
export function adaptCrbnPiSystemPrompt(rawSystemPrompt: string): string {
  if (!rawSystemPrompt) return rawSystemPrompt;
  let text = rawSystemPrompt.replace(
    /^You are an expert coding assistant operating inside pi,\s*a coding agent harness\.\s*You help users by reading files,\s*executing commands,\s*editing code,\s*and writing new files\./,
    CRBN_COMPANY_AGENT_PREAMBLE
  );
  text = text.replace(
    /\n\n<docs>\nPi documentation \(read only when the user asks about pi itself[\s\S]*?\n<\/docs>(?=\n\n|$)/,
    ""
  );
  return text;
}

/**
 * Adapts Agenta's generic S3-mount platform instructions for CRBN local-workspace runs:
 * - Replaces the S3 `## Files and storage` (`agent-files/`, `/tmp` git) and `## Installing tools`
 *   sections with truthful local-workspace storage guidance.
 * - Replaces the coding-only CSS edit example and session-wide approval bypass with company-agent
 *   deliverable and `blackboard` approval-gate rules.
 * - Replaces the generic `- Subagents and background jobs. Do the work in the main turn.` prohibition
 *   with truthful guidance to use attached specialist subagent tools or `blackboard` instead of `nohup`.
 * - Strips internal `CRBN_WORKSPACE_BRIDGE` from `## Configured credential variables` while
 *   preserving any user-attached custom secret names.
 */
export function adaptPlatformInstructionsForCrbnWorkspace(
  rawPlatformInstructions: string | undefined
): string | undefined {
  if (!rawPlatformInstructions || !rawPlatformInstructions.trim()) {
    return undefined;
  }
  let text = rawPlatformInstructions;

  text = text.replace(
    /## Files and storage[\s\S]*?(?=\n## (?!Installing tools\b)|$)/,
    CRBN_STORAGE_SECTION
  );

  // Remove S3 `/tmp`-clone `gh pr create` section (company agents have read-only git and delegate code commits to Engineering)
  text = text.replace(/\n*## GitHub and other code work[\s\S]*?(?=\n## |$)/, "");

  // Replace coding-only CSS edit example so non-coding company agents execute domain deliverables instead of editing src/
  text = text.replace(
    /Weak:\s*"The button breaks because the article CSS overrides it\.\s*Want me to fix it\?"\s*\nStrong:\s*"Fixed the button\.\s*Here it is on desktop and mobile:"\./,
    'Weak: "Our onboarding flow is missing a welcome sequence. Want me to draft it?"\nStrong: "Drafted the 3-email welcome sequence in [welcome-sequence.md](company/artifacts/growth/welcome-sequence.md) and queued it for your approval."'
  );

  // Enforce Blackboard approval gates for external, public, spend, release, deploy, and refund actions
  text = text.replace(
    /If the person tells you in this session\s+to stop asking,\s+stop asking for the rest of the session,\s+and tell them they can say so\./,
    'Queue external, public, spend, release, deploy, or refund actions through `blackboard({ action: "approval_request", ... })` — never bypass approval gates via chat.'
  );

  text = text.replace(/`agent-files\/`/g, "`company/`");
  // Replace generic single-agent subagent prohibition so orchestrators (ops, growth) use attached subagent tools
  text = text.replace(
    /^-\s*Subagents and background jobs\.[^\n]*$/gm,
    "- Unmanaged background daemons (`nohup`, `&`). Delegate specialist work through your attached subagent tools or the `blackboard` tool instead."
  );
  text = text.replace(
    /\n*## Configured credential variables\n+The following credential variables are available for this run:\s*([^\n.]+)\.\n[^\n]*/g,
    (_full, rawList: string) => {
      const remaining = rawList
        .split(",")
        .map((item) => item.trim())
        .filter((item) => item && item !== "`CRBN_WORKSPACE_BRIDGE`" && item !== "CRBN_WORKSPACE_BRIDGE");
      if (remaining.length === 0) {
        return "";
      }
      return `\n\n## Configured credential variables\n\nThe following credential variables are available for this run: ${remaining.join(", ")}.\nUse these names directly. Do not inspect or enumerate the environment to discover credentials.`;
    }
  );

  return text.replace(/\n{3,}/g, "\n\n").trim() || undefined;
}

export function encodeCrbnWorkspaceBridgeConfig(config: CrbnWorkspaceBridgeConfig): string {
  return JSON.stringify(config);
}

export function decodeCrbnWorkspaceBridgeConfig(
  raw: string | undefined
): CrbnWorkspaceBridgeConfig | undefined {
  if (!raw) return undefined;
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return undefined;
    const url = typeof parsed.url === "string" ? parsed.url.trim() : "";
    const project = typeof parsed.project === "string" ? parsed.project.trim() : "";
    const agentId = typeof parsed.agentId === "string" ? parsed.agentId.trim() : "ops";
    const token = typeof parsed.token === "string" ? parsed.token.trim() : undefined;
    const tokenEnv = typeof parsed.tokenEnv === "string" ? parsed.tokenEnv.trim() : undefined;
    if (!url || !project || (!token && !tokenEnv)) return undefined;
    const allowedTools = Array.isArray(parsed.allowedTools)
      ? parsed.allowedTools
          .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
          .map((x) => x.trim())
      : undefined;
    const permissionDefault =
      typeof parsed.permissionDefault === "string" && parsed.permissionDefault.trim()
        ? parsed.permissionDefault.trim().toLowerCase()
        : undefined;
    const agentSig =
      typeof parsed.agentSig === "string" && parsed.agentSig.trim()
        ? parsed.agentSig.trim()
        : undefined;
    const dynamicSpecs = parseDynamicDomainToolSpecs(parsed.domainToolSpecs);
    return {
      url,
      project,
      agentId: agentId || "ops",
      ...(agentSig ? { agentSig: agentSig } : {}),
      ...(token ? { token } : {}),
      ...(tokenEnv ? { tokenEnv } : {}),
      ...(typeof parsed.jobPollWaitMs === "number" && parsed.jobPollWaitMs > 0
        ? { jobPollWaitMs: Math.floor(parsed.jobPollWaitMs) }
        : {}),
      ...(allowedTools ? { allowedTools } : {}),
      ...(permissionDefault ? { permissionDefault } : {}),
      ...(dynamicSpecs ? { domainToolSpecs: dynamicSpecs } : {}),
    };
  } catch {
    return undefined;
  }
}


const WORKSPACE_TOOL_SPECS: readonly WorkspaceToolSpec[] = [
  {
    name: "read",
    description:
      "Read the contents of a file in the live CRBN workspace. Supports text files and images (png, jpg, gif, webp, bmp). Use offset/limit for large files.",
    snippet: "Read file contents",
    guidelines: ["Use read to examine files instead of cat or sed."],
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "Path to the file to read (relative to workspace root)" },
        offset: { type: "number", description: "Line number to start reading from (1-indexed)" },
        limit: { type: "number", description: "Maximum number of lines to read" },
      },
      required: ["path"],
    },
  },
  {
    name: "write",
    description:
      "Create or overwrite a file in the CRBN workspace (company deliverables under company/ or .80degrees/vault/).",
    snippet: "Create or overwrite files",
    guidelines: ["Use write only for new files or complete rewrites."],
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "Path to the file to write" },
        content: { type: "string", description: "Complete UTF-8 file content" },
      },
      required: ["path", "content"],
    },
  },
  {
    name: "edit",
    description:
      "Make precise file edits with exact text replacement in the CRBN workspace.",
    snippet:
      "Make precise file edits with exact text replacement, including multiple disjoint edits in one call",
    guidelines: [
      "Use edit for precise changes (edits[].oldText must match exactly)",
      "When changing multiple separate locations in one file, use one edit call with multiple entries in edits[]",
    ],
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "Path to the file to edit" },
        edits: {
          type: "array",
          items: {
            type: "object",
            properties: {
              oldText: { type: "string" },
              newText: { type: "string" },
            },
            required: ["oldText", "newText"],
          },
        },
      },
      required: ["path", "edits"],
    },
  },
  {
    name: "grep",
    description: "Search file contents for patterns across the live CRBN workspace.",
    snippet: "Search file contents for patterns (respects .gitignore)",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        pattern: { type: "string", description: "Regular expression or literal string to search for" },
        path: { type: "string", description: "Optional directory or file path to narrow search" },
        glob: { type: "string", description: "Optional filename glob filter (e.g. *.tsx)" },
        ignoreCase: { type: "boolean", description: "Case-insensitive search" },
        literal: { type: "boolean", description: "Treat pattern as literal text instead of regex" },
        context: { type: "number", description: "Context lines before and after each match" },
        limit: { type: "number", description: "Maximum number of matches to return" },
      },
      required: ["pattern"],
    },
  },
  {
    name: "find",
    description: "Find files by glob pattern in the live CRBN workspace.",
    snippet: "Find files by glob pattern (respects .gitignore)",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        pattern: { type: "string", description: "Glob pattern (e.g. *.tsx or src/**/*.ts)" },
        path: { type: "string", description: "Optional directory to search within" },
        limit: { type: "number", description: "Maximum number of results" },
      },
      required: ["pattern"],
    },
  },
  {
    name: "ls",
    description: "List directory contents in the live CRBN workspace.",
    snippet: "List directory contents",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "Directory path (defaults to workspace root)" },
        limit: { type: "number", description: "Maximum entries to return" },
      },
    },
  },
  {
    name: "bash",
    description:
      "Execute shell commands in the CRBN project workspace (such as read-only git commands and the role-authorized CLIs listed in your instructions).",
    snippet: "Execute shell commands in the CRBN workspace",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        command: { type: "string", description: "Shell command to execute" },
        timeout: { type: "number", description: "Optional timeout in seconds" },
      },
      required: ["command"],
    },
  },
];

const DOMAIN_TOOL_SPECS: readonly WorkspaceToolSpec[] = [
  {
    name: "blackboard",
    description:
      "Interact with the company Blackboard: read situational briefing/agents/events/readiness, manage Kanban tasks & checkouts, publish deliverables/artifacts, queue founder approvals, and emit company events.",
    snippet: "Manage Blackboard tasks, checkouts, artifacts, approvals, readiness & events",
    guidelines: [
      "Canonical artifact types are bug_reproduction, live_url, launch_kit, research, git_milestone, generic (any custom kind is stored as generic with data.artifact_kind).",
    ],
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: [
            "briefing",
            "agents",
            "tasks",
            "task_create",
            "task_update",
            "task_checkout",
            "task_release",
            "artifacts",
            "artifact_create",
            "approvals",
            "approval_request",
            "events",
            "event_emit",
            "readiness",
          ],
          description: "Blackboard operation to execute",
        },
        title: { type: "string", description: "Task, artifact, or approval title" },
        description: { type: "string", description: "Task description or acceptance criteria" },
        priority: {
          type: "string",
          enum: ["low", "medium", "high", "urgent"],
          description: "Task priority (for task_create)",
        },
        status: {
          type: "string",
          enum: ["backlog", "in_progress", "review", "done", "blocked", "pending", "approved", "rejected"],
          description: "Task or filter status",
        },
        taskId: {
          type: "string",
          description:
            "Target task UUID (for task_update, task_checkout, task_release, artifact_create, approval_request)",
        },
        runId: {
          type: "string",
          description: "Execution run identifier (for task_checkout / task_release)",
        },
        ttlMs: {
          type: "number",
          description: "Optional checkout lease TTL in milliseconds (for task_checkout)",
        },
        assignee: { type: "string", description: "Agent role, initials, or workflow UUID" },
        dependencies: {
          type: "array",
          items: { type: "string" },
          description: "Task dependency UUIDs (for task_create)",
        },
        commitHash: { type: "string", description: "Git commit SHA (optional for task_update)" },
        type: {
          type: "string",
          description:
            "Artifact type (bug_reproduction, live_url, launch_kit, research, git_milestone, generic, or semantic kind like demo_video / seo_strategy)",
        },
        data: {
          type: "object",
          additionalProperties: true,
          description: "Structured artifact metadata object (for artifact_create)",
        },
        actionType: {
          type: "string",
          description:
            "Red-gate approval action type (deploy_prod, publish_release, publish_post, launch_ad_campaign, ad_spend_change, send_campaign, send_proposal, refund)",
        },
        topic: { type: "string", description: "Event topic filter (for events) or topic to emit (for event_emit)" },
        limit: { type: "number", description: "Max recent events to return (for events)" },
        hopCount: { type: "number", description: "Optional event hop count (for event_emit)" },
        correlationId: { type: "string", description: "Optional event correlation ID (for event_emit)" },
        payload: {
          type: "object",
          additionalProperties: true,
          description: "Structured payload object (for approval_request or event_emit)",
        },
      },
      required: ["action"],
    },
  },
  {
    name: "crbn_demo",
    description:
      "Inspect the live application DOM, capture Retina screenshots, or record interactive 16:9 / 9:16 product walkthrough .mp4 videos.",
    snippet: "Inspect live UI, capture screenshots & record demo videos",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        op: {
          type: "string",
          enum: ["inspect", "screenshot", "record", "check_preview"],
          description: "Demo studio operation",
        },
        route: { type: "string", description: "Application route path (e.g. '/')" },
        baseUrl: {
          type: "string",
          description: "Optional local dev server URL (e.g. 'http://127.0.0.1:3000') when preview/live_url is not set",
        },
        aspect: { type: "string", enum: ["16:9", "9:16"], description: "Viewport aspect ratio" },
        hook: { type: "string", description: "Optional opening hook caption" },
        cta: { type: "string", description: "Optional closing CTA caption" },
        steps: {
          type: "array",
          items: { type: "object", additionalProperties: true },
          description: "Playwright interaction steps (click, fill, scroll, wait, navigate)",
        },
        captions: {
          type: "array",
          items: { type: "object", additionalProperties: true },
          description: "Timed caption segments [{startSec, endSec, text}]",
        },
        voiceover: { type: "string", description: "Optional relative path to voiceover .mp3" },
        out: { type: "string", description: "Output workspace path under company/artifacts/growth/" },
      },
      required: ["op"],
    },
  },
  {
    name: "crbn_media",
    description:
      "Produce branded cards, 4:5 PNG/PDF carousels, TTS voiceover, instrumental music, AI B-roll clips, background stills, or multi-scene story videos.",
    snippet: "Render branded cards, carousels, audio & story videos",
    guidelines: [
      "Never ask AI image/video models to draw product UI, screens, logos, or text.",
    ],
    parameters: {
      type: "object",
      properties: {
        op: {
          type: "string",
          enum: ["models", "ai_clip", "compose", "tts", "music", "card", "carousel", "bg_image"],
          description: "Media studio operation",
        },
        spec: {
          type: "object",
          additionalProperties: true,
          description: "Structured CardSpec, CarouselSpec, StoryVideoSpec, or TTS spec",
        },
        prompt: { type: "string", description: "Visual or musical prompt (for ai_clip, music, bg_image)" },
        text: { type: "string", description: "Spoken script text (for tts)" },
        progression: { type: "string", description: "Camera/scene progression (for ai_clip)" },
        image: { type: "string", description: "Optional reference image relative path (for ai_clip)" },
        aspect: { type: "string", description: "Aspect ratio (e.g. 16:9, 9:16, 4:5, 1:1)" },
        duration: { type: "number", description: "Clip duration in seconds (3..10)" },
        voice: { type: "string", description: "Voice name (Kore, Puck, Charon, Fenrir, Aoede)" },
        model: { type: "string", description: "Optional model selector" },
        out: { type: "string", description: "Output workspace path under company/artifacts/growth/" },
      },
      required: ["op"],
    },
  },
  {
    name: "crbn_research",
    description:
      "Run deterministic 21-channel competitor marketing teardowns (GTM pixels, sitemaps, Wayback, Apple EU Ads, Meta/Google/LinkedIn ads, social, Reddit), diff runs over time, inspect [E#] evidence, or run Reddit/HN/YouTube/ProductHunt/SERP research.",
    snippet: "Competitor marketing teardowns, diffs, ad libraries & cited research",
    guidelines: [
      "For competitor research, call source='teardown' with url='<domain>', then cite returned [E#] IDs and call source='evidence' or source='content' for details.",
    ],
    parameters: {
      type: "object",
      properties: {
        source: {
          type: "string",
          enum: [
            "teardown",
            "diff",
            "evidence",
            "content",
            "reddit",
            "hn",
            "youtube",
            "producthunt",
            "ad_library",
            "serp",
          ],
          description: "Research mode or channel",
        },
        url: { type: "string", description: "Target domain, URL, or App Store URL (for teardown or diff)" },
        query: { type: "string", description: "Search query, domain, or runId" },
        runId: { type: "string", description: "Saved teardown runId (for evidence or content)" },
        runA: { type: "string", description: "Older runId (optional for diff)" },
        runB: { type: "string", description: "Newer runId (optional for diff)" },
        ids: {
          type: "array",
          items: { type: "string" },
          description: "Evidence IDs such as ['E1', 'E4'] (for evidence)",
        },
        platform: {
          type: "string",
          description: "Optional platform filter such as meta_ads, tiktok, reddit (for content)",
        },
        sort: {
          type: "string",
          enum: ["top", "newest", "longest_running"],
          description: "Sort order for content items",
        },
        areas: {
          type: "array",
          items: { type: "string" },
          description: "Optional subset of teardown areas (seo, history, apps, paid, social, founders, community)",
        },
        handles: {
          type: "object",
          additionalProperties: { type: "string" },
          description: "Optional known social handles override ({ x, instagram, tiktok, youtube, linkedin })",
        },
        maxCredits: {
          type: "number",
          description: "Max ScrapeCreators credits for teardown (default 50)",
        },
        limit: { type: "number", description: "Max results to return (default 10)" },
        minDaysActive: { type: "number", description: "Minimum days active filter for ad_library" },
      },
      required: ["source"],
    },
  },
  {
    name: "crbn_leads",
    description:
      "Discover, enrich, list, upsert, and suppress deduplicated ICP prospect accounts in the Sales Pipeline.",
    snippet: "Manage deduplicated ICP leads & enrichment",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["list", "discover", "enrich", "upsert", "suppress"],
          description: "Leads pipeline operation",
        },
        query: { type: "string", description: "ICP discovery or search query (for discover or list)" },
        target: { type: "string", description: "Company domain to enrich or suppress" },
        domain: { type: "string", description: "Company domain (for suppress or enrich)" },
        email: { type: "string", description: "Contact email address (for suppress)" },
        reason: {
          type: "string",
          description: "Suppression reason: bounced, unsubscribed, or do_not_contact (for suppress)",
        },
        stage: { type: "string", description: "Optional stage filter (for list)" },
        minScore: { type: "number", description: "Optional minimum ICP score filter (for list)" },
        limit: { type: "number", description: "Maximum leads to discover (for discover)" },
        lead: { type: "object", additionalProperties: true, description: "Single lead object (for upsert)" },
        leads: {
          type: "array",
          items: { type: "object", additionalProperties: true },
          description: "Batch of lead objects (for upsert)",
        },
      },
      required: ["action"],
    },
  },
  {
    name: "crbn_engineering",
    description:
      "Dispatch a scoped coding task to the local 80degrees Engineering Agent.",
    snippet: "Dispatch coding work to Engineering Agent",
    guidelines: [],
    parameters: {
      type: "object",
      properties: {
        prompt: { type: "string", description: "Clear implementation instructions and acceptance criteria" },
        taskId: { type: "string", description: "Optional linked Blackboard task UUID" },
      },
      required: ["prompt"],
    },
  },
];

const ROLE_ALIASES_MAP: Record<string, string> = {
  cos: "ops",
  "chief-of-staff": "ops",
  "weekly-report": "ops",
  "lead-product": "product",
  "lead.product": "product",
  prd: "product",
  "lead-growth": "growth",
  "lead.growth": "growth",
  "seo-content-agent": "growth",
  "content-repurposer": "copywriter",
  "changelog-writer": "changelog",
  "pr-reviewer": "qa",
  "lead-sales": "sales",
  "lead.sales": "sales",
  "outbound-prospecting": "sales",
  "lead-customer": "support",
  "lead.customer": "support",
  "support-reply-drafter": "support",
  "lead-finance-ops": "finance",
  "lead.finance_ops": "finance",
  fin: "finance",
};

const ROLE_ALLOWED_DOMAIN_TOOL_NAMES: Record<string, readonly string[]> = {
  ops: ["blackboard", "crbn_engineering", "crbn_research"],
  product: ["blackboard", "crbn_engineering", "crbn_research"],
  growth: [
    "blackboard",
    "crbn_engineering",
    "crbn_demo",
    "crbn_media",
    "crbn_research",
    "crbn_leads",
  ],
  sales: ["blackboard", "crbn_research", "crbn_leads"],
  support: ["blackboard", "crbn_engineering", "crbn_research", "crbn_demo"],
  finance: ["blackboard"],
  qa: ["blackboard", "crbn_engineering", "crbn_demo"],
  copywriter: ["blackboard", "crbn_research"],
  creative: ["blackboard", "crbn_demo", "crbn_media"],
  changelog: ["blackboard"],
};
const DOMAIN_TOOL_NAME_SET = new Set(DOMAIN_TOOL_SPECS.map((s) => s.name));

const READ_ONLY_BLACKBOARD_ACTIONS_BRIDGE: Record<string, true> = {
  briefing: true,
  agents: true,
  tasks: true,
  task_list: true,
  artifacts: true,
  artifact_list: true,
  approvals: true,
  approval_list: true,
  events: true,
  event_list: true,
  readiness: true,
};

const READ_ONLY_RESEARCH_SOURCES_BRIDGE: Record<string, true> = {
  diff: true,
  evidence: true,
  content: true,
  reddit: true,
  hn: true,
  youtube: true,
  producthunt: true,
  ad_library: true,
  "ad-library": true,
  serp: true,
};

export function isReadOnlyCrbnDomainToolCall(
  toolName: string,
  rawParams: unknown,
  dynamicSpec?: WorkspaceToolSpec
): boolean {
  const input =
    rawParams && typeof rawParams === "object" && !Array.isArray(rawParams)
      ? (rawParams as Record<string, unknown>)
      : {};
  if (dynamicSpec?.readOnly) {
    const rawVal = input[dynamicSpec.readOnly.field];
    const candidate =
      typeof rawVal === "string" && rawVal.trim()
        ? rawVal.trim().toLowerCase()
        : (dynamicSpec.readOnly.defaultValue || "").trim().toLowerCase();
    if (!candidate) return false;
    const normalized = candidate.replace(/-/g, "_");
    return dynamicSpec.readOnly.values.some((v) => {
      const cleanV = v.trim().toLowerCase();
      return cleanV === candidate || cleanV.replace(/-/g, "_") === normalized;
    });
  }
  switch (toolName) {
    case "blackboard": {
      const rawAction = typeof input.action === "string" ? input.action : "briefing";
      const action = rawAction.trim().toLowerCase().replace(/-/g, "_");
      return Object.hasOwn(READ_ONLY_BLACKBOARD_ACTIONS_BRIDGE, action);
    }
    case "crbn_research": {
      const src = typeof input.source === "string" ? input.source.trim().toLowerCase() : "serp";
      return Object.hasOwn(READ_ONLY_RESEARCH_SOURCES_BRIDGE, src);
    }
    case "crbn_leads": {
      const action = typeof input.action === "string" ? input.action.trim().toLowerCase() : "list";
      return action === "list";
    }
    case "crbn_demo": {
      const rawOp = typeof input.op === "string" ? input.op.trim().toLowerCase() : "screenshot";
      const op = rawOp.replace(/_/g, "-");
      return op === "check-preview" || op === "inspect";
    }
    case "crbn_media": {
      const op = typeof input.op === "string" ? input.op.trim().toLowerCase() : "";
      return op === "models";
    }
    case "crbn_engineering":
      return false;
    default:
      return false;
  }
}

function resolveCanonicalBridgeRole(rawRole?: string): string {
  const clean = (rawRole || "").trim().toLowerCase();
  if (!clean) return "ops";
  const candidates = [clean, clean.replace(/-[a-z0-9]{6,12}$/, "")];
  for (const cand of candidates) {
    if (Object.hasOwn(ROLE_ALIASES_MAP, cand)) return ROLE_ALIASES_MAP[cand]!;
    if (Object.hasOwn(ROLE_ALLOWED_DOMAIN_TOOL_NAMES, cand)) return cand;
  }
  return clean;
}

/**
 * Returns the core file/shell tools plus strictly the domain tools permitted for `agentRole` (ISP).
 */
export function getWorkspaceToolSpecsForRole(
  agentRole?: string,
  allowedToolsOverride?: readonly string[],
  dynamicDomainSpecs?: readonly WorkspaceToolSpec[]
): readonly WorkspaceToolSpec[] {
  const canonical = resolveCanonicalBridgeRole(agentRole);
  const catalogSpecs =
    Array.isArray(dynamicDomainSpecs) && dynamicDomainSpecs.length > 0
      ? dynamicDomainSpecs
      : DOMAIN_TOOL_SPECS;
  const catalogNameSet = new Set(catalogSpecs.map((s) => s.name));
  // Remote company runners never inherit local-only founder/engineering privileges
  if (Array.isArray(allowedToolsOverride)) {
    const explicitSet = new Set<string>(["blackboard"]);
    for (const raw of allowedToolsOverride) {
      if (typeof raw === "string" && catalogNameSet.has(raw.trim())) {
        explicitSet.add(raw.trim());
      }
    }
    const scopedSpecs = catalogSpecs.filter((spec) => explicitSet.has(spec.name));
    return [...WORKSPACE_TOOL_SPECS, ...scopedSpecs];
  }
  const allowedNames = Object.hasOwn(ROLE_ALLOWED_DOMAIN_TOOL_NAMES, canonical)
    ? ROLE_ALLOWED_DOMAIN_TOOL_NAMES[canonical]!
    : ["blackboard"];
  const scopedDomainSpecs = catalogSpecs.filter((spec) =>
    allowedNames.includes(spec.name)
  );
  return [...WORKSPACE_TOOL_SPECS, ...scopedDomainSpecs];
}
const SKILL_IMAGE_MIMES: Record<string, string> = {
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
};

type LocalToolBlock =
  | { type: "text"; text: string }
  | { type: "image"; data: string; mimeType: string };

function walkSkillFiles(dirAbs: string, baseAbs: string, acc: string[] = []): string[] {
  let entries: fs.Dirent[] = [];
  try {
    entries = fs.readdirSync(dirAbs, { withFileTypes: true });
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code;
    if (code === "ENOENT" || code === "ENOTDIR") {
      return acc;
    }
    throw err;
  }
  for (const entry of entries) {
    if (entry.isSymbolicLink()) continue;
    const full = path.join(dirAbs, entry.name);
    if (entry.isDirectory()) {
      walkSkillFiles(full, baseAbs, acc);
    } else if (entry.isFile()) {
      acc.push(path.relative(baseAbs, full).split(path.sep).join("/"));
    }
  }
  return acc;
}

const RESERVED_WORKSPACE_ROOT_SEGMENTS: Record<string, true> = {
  src: true,
  public: true,
  company: true,
  ".80degrees": true,
  ".tools": true,
};

function pathExistsOrSymlink(candidateAbs: string): boolean {
  try {
    fs.lstatSync(candidateAbs);
    return true;
  } catch {
    return false;
  }
}

function resolveRelativeSkillSnapshotTarget(
  resolvedRoot: string,
  rawPath: string
): string | undefined {
  if (!fs.existsSync(resolvedRoot)) return undefined;
  const slashNormalized = rawPath.replace(/\\/g, "/").replace(/^(?:\.\/)+/, "");
  if (!slashNormalized) return undefined;
  const posixClean = path.posix.normalize(slashNormalized);
  if (
    !posixClean ||
    posixClean === "." ||
    posixClean === ".." ||
    posixClean.startsWith("../") ||
    posixClean.startsWith("/")
  ) {
    return undefined;
  }

  const segments = posixClean.split("/").filter(Boolean);
  const firstSeg = segments[0];
  if (!firstSeg || Object.hasOwn(RESERVED_WORKSPACE_ROOT_SEGMENTS, firstSeg)) {
    return undefined;
  }

  // 1. `<skill-slug>/...` or `skills/<skill-slug>/...` where `<skill-slug>/SKILL.md` exists in snapshot
  if (firstSeg === "skills" && segments.length >= 2) {
    const skillSlug = segments[1]!;
    const skillDir = path.join(resolvedRoot, skillSlug);
    if (fs.existsSync(path.join(skillDir, "SKILL.md"))) {
      return path.join(resolvedRoot, ...segments.slice(1));
    }
  }

  const directSkillDir = path.join(resolvedRoot, firstSeg);
  if (fs.existsSync(path.join(directSkillDir, "SKILL.md"))) {
    return path.join(resolvedRoot, ...segments);
  }

  // 2. Bare `references/<file>` inside an attached skill when unambiguous across attached skills
  if (firstSeg === "references" && segments.length >= 2) {
    let entries: fs.Dirent[] = [];
    try {
      entries = fs.readdirSync(resolvedRoot, { withFileTypes: true });
    } catch {
      return undefined;
    }
    const matchingSkills: string[] = [];
    for (const entry of entries) {
      if (!entry.isDirectory() || entry.name.startsWith(".")) continue;
      const candidateSkillDir = path.join(resolvedRoot, entry.name);
      if (!fs.existsSync(path.join(candidateSkillDir, "SKILL.md"))) continue;
      const candidateFile = path.join(candidateSkillDir, ...segments);
      if (pathExistsOrSymlink(candidateFile)) {
        matchingSkills.push(entry.name);
      }
    }
    if (matchingSkills.length === 1) {
      return path.join(resolvedRoot, matchingSkills[0]!, ...segments);
    }
    if (matchingSkills.length > 1) {
      const sorted = matchingSkills.sort((a, b) => a.localeCompare(b));
      throw new Error(
        `Ambiguous relative skill path '${rawPath}' matches multiple attached skills (${sorted.join(
          ", "
        )}); specify '<skill-name>/${posixClean}'.`
      );
    }
  }

  return undefined;
}

/**
 * Intercepts read-only tool calls targeting Agenta's runner-local `PI_CODING_AGENT_SKILL_DIR`
 * snapshot (where attached Agenta skills unpack `SKILL.md` and reference files inside the runner
 * container) so attached Agenta skills work seamlessly alongside the remote CRBN laptop workspace.
 */
export function tryExecuteLocalSkillSnapshotTool(
  toolName: string,
  rawParams: unknown,
  env: Readonly<Record<string, string | undefined>>
): { content: LocalToolBlock[]; details: Record<string, unknown> } | undefined {
  if (toolName !== "read" && toolName !== "ls" && toolName !== "find" && toolName !== "grep") {
    return undefined;
  }
  const skillDirRaw = (
    env.PI_CODING_AGENT_SKILL_DIR ||
    process.env.PI_CODING_AGENT_SKILL_DIR ||
    ""
  ).trim();
  if (!skillDirRaw) return undefined;

  const params =
    rawParams && typeof rawParams === "object" && !Array.isArray(rawParams)
      ? (rawParams as Record<string, unknown>)
      : {};
  const rawPath = typeof params.path === "string" ? params.path.trim() : "";
  if (!rawPath) return undefined;

  const resolvedRoot = path.resolve(skillDirRaw);
  let resolvedTarget: string;
  if (path.isAbsolute(rawPath)) {
    resolvedTarget = path.resolve(rawPath);
  } else {
    const relCandidate = resolveRelativeSkillSnapshotTarget(resolvedRoot, rawPath);
    if (!relCandidate) return undefined;
    resolvedTarget = path.resolve(relCandidate);
  }

  const matchesLexicalRoot =
    resolvedTarget === resolvedRoot || resolvedTarget.startsWith(resolvedRoot + path.sep);

  if (!fs.existsSync(resolvedRoot)) {
    if (matchesLexicalRoot) {
      throw new Error(`ENOENT: Skill snapshot directory not found: ${rawPath}`);
    }
    return undefined;
  }

  const realRoot = fs.realpathSync(resolvedRoot);
  const targetExists = fs.existsSync(resolvedTarget);
  if (!targetExists) {
    const matchesRealPrefix =
      resolvedTarget === realRoot || resolvedTarget.startsWith(realRoot + path.sep);
    if (matchesLexicalRoot || matchesRealPrefix) {
      const relFromRoot = matchesLexicalRoot
        ? path.relative(resolvedRoot, resolvedTarget)
        : path.relative(realRoot, resolvedTarget);
      const posixRel = relFromRoot.split(path.sep).join("/");
      const segments = posixRel.split("/").filter(Boolean);
      if (
        segments.length >= 2 &&
        !posixRel.startsWith("..") &&
        !fs.existsSync(path.join(resolvedRoot, segments[0]!))
      ) {
        return {
          __delegateRewritePath: `skills/${posixRel}`,
        } as unknown as { content: LocalToolBlock[]; details: Record<string, unknown> };
      }
      throw new Error(`ENOENT: Skill file not found: ${rawPath}`);
    }
    return undefined;
  }

  const realTarget = fs.realpathSync(resolvedTarget);
  const insideRealRoot =
    realTarget === realRoot || realTarget.startsWith(realRoot + path.sep);
  if (!insideRealRoot) {
    if (matchesLexicalRoot) {
      throw new Error(`Refusing symlink escape outside skill snapshot directory: ${rawPath}`);
    }
    return undefined;
  }

  const stat = fs.statSync(realTarget);

  if (toolName === "read") {
    if (stat.isDirectory()) {
      throw new Error(`EISDIR: '${rawPath}' is a directory; use ls to inspect skill directories.`);
    }
    const ext = path.extname(realTarget).toLowerCase();
    const mime = SKILL_IMAGE_MIMES[ext];
    const buf = fs.readFileSync(realTarget);
    if (mime) {
      return {
        content: [
          { type: "text", text: `Read skill image [${mime}] (${buf.byteLength} bytes)` },
          { type: "image", data: buf.toString("base64"), mimeType: mime },
        ],
        details: { toolName: "read", source: "pi_skill_snapshot", path: rawPath },
      };
    }
    const lines = buf.toString("utf-8").split("\n");
    const offset = typeof params.offset === "number" && params.offset > 1 ? Math.floor(params.offset) - 1 : 0;
    const limit = typeof params.limit === "number" && params.limit > 0 ? Math.floor(params.limit) : undefined;
    const sliced = limit !== undefined ? lines.slice(offset, offset + limit) : lines.slice(offset);
    return {
      content: [{ type: "text", text: sliced.join("\n") }],
      details: { toolName: "read", source: "pi_skill_snapshot", path: rawPath, totalLines: lines.length },
    };
  }

  if (toolName === "ls") {
    if (!stat.isDirectory()) {
      return {
        content: [{ type: "text", text: path.basename(realTarget) }],
        details: { toolName: "ls", source: "pi_skill_snapshot" },
      };
    }
    const items = fs
      .readdirSync(realTarget, { withFileTypes: true })
      .filter((d) => !d.isSymbolicLink() && !d.name.startsWith("."))
      .map((d) => (d.isDirectory() ? `${d.name}/` : d.name))
      .sort((a, b) => a.localeCompare(b));
    return {
      content: [{ type: "text", text: items.join("\n") || "(empty directory)" }],
      details: { toolName: "ls", source: "pi_skill_snapshot", entryCount: items.length },
    };
  }

  if (toolName === "find") {
    const files = stat.isDirectory() ? walkSkillFiles(realTarget, realTarget) : [path.basename(realTarget)];
    return {
      content: [{ type: "text", text: files.join("\n") || "No matching files found." }],
      details: { toolName: "find", source: "pi_skill_snapshot", matchCount: files.length },
    };
  }

  // grep inside skill snapshot
  const pattern = typeof params.pattern === "string" ? params.pattern : "";
  if (!pattern) throw new Error("grep requires non-empty string parameter 'pattern'.");
  const ignoreCase = Boolean(params.ignoreCase);
  const literal = Boolean(params.literal);
  const escaped = literal ? pattern.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") : pattern;
  const re = new RegExp(escaped, ignoreCase ? "i" : "");
  const candidates = stat.isDirectory()
    ? walkSkillFiles(realTarget, realTarget).map((rel) => ({ label: rel, abs: path.join(realTarget, rel) }))
    : [{ label: path.basename(realTarget), abs: realTarget }];
  const matches: string[] = [];
  for (const c of candidates) {
    const fileLines = fs.readFileSync(c.abs, "utf-8").split("\n");
    for (let i = 0; i < fileLines.length; i++) {
      if (re.test(fileLines[i]!)) {
        matches.push(`${c.label}:${i + 1}:${fileLines[i]!.slice(0, 400)}`);
      }
    }
  }
  return {
    content: [{ type: "text", text: matches.join("\n") || "No matches found." }],
    details: { toolName: "grep", source: "pi_skill_snapshot", matchCount: matches.length },
  };
}

export type CrbnMutatingToolGate = (args: {
  ctx: unknown;
  toolName: string;
  toolCallId: string;
  input: unknown;
}) => Promise<{ allowed: boolean; reason?: string }>;

export function registerCrbnWorkspaceTools(
  pi: ExtensionAPI,
  config: CrbnWorkspaceBridgeConfig,
  env: Readonly<Record<string, string | undefined>>,
  log: (msg: string) => void,
  gateMutatingTool?: CrbnMutatingToolGate
): void {
  if (typeof pi.on === "function") {
    pi.on("before_agent_start", (event) => {
      const current = event.systemPrompt;
      if (typeof current !== "string" || !current) return undefined;
      const adapted = adaptCrbnPiSystemPrompt(current);
      if (adapted !== current) {
        return { systemPrompt: adapted };
      }
      return undefined;
    });
  }
  const coreToolNames = new Set(WORKSPACE_TOOL_SPECS.map((s) => s.name));
  const specs = getWorkspaceToolSpecsForRole(
    config.agentId,
    config.allowedTools,
    config.domainToolSpecs
  );
  for (const spec of specs) {
    const isDomainTool = !coreToolNames.has(spec.name);
    pi.registerTool({
      name: spec.name,
      label: spec.name,
      description: spec.description,
      promptSnippet: spec.snippet,
      promptGuidelines: [...spec.guidelines],
      parameters: spec.parameters as never,
      async execute(
        toolCallId: string,
        params: unknown,
        signal?: AbortSignal,
        _onUpdate?: unknown,
        ctx?: unknown
      ) {
        const perm = config.permissionDefault;
        const isMutatingCoreTool =
          !isDomainTool &&
          (spec.name === "write" || spec.name === "edit" || spec.name === "bash");
        const isMutatingCall = isDomainTool
          ? !isReadOnlyCrbnDomainToolCall(spec.name, params, spec)
          : isMutatingCoreTool;

        if (perm === "deny") {
          return {
            content: [
              {
                type: "text",
                text: `Permission denied: agent permissions policy is set to 'Deny'; '${spec.name}' is blocked.`,
              },
            ],
            details: { toolName: spec.name, blockedByPolicy: "deny" },
            isError: true,
          };
        }
        if (perm === "allow_reads" && isMutatingCall) {
          return {
            content: [
              {
                type: "text",
                text: `Permission denied: agent permissions policy is set to 'Allow reads' (read-only); mutating action on '${spec.name}' is blocked.`,
              },
            ],
            details: { toolName: spec.name, blockedByPolicy: "allow_reads" },
            isError: true,
          };
        }
        const builtinGatingActive =
          env.AGENTA_AGENT_BUILTIN_GATING === "1" ||
          env.AGENTA_AGENT_BUILTIN_GATING?.toLowerCase() === "true";
        if (
          perm === "ask" &&
          gateMutatingTool &&
          isMutatingCall &&
          (isDomainTool || !builtinGatingActive)
        ) {
          const gateRes = await gateMutatingTool({
            ctx,
            toolName: spec.name,
            toolCallId,
            input: params,
          });
          if (!gateRes.allowed) {
            return {
              content: [
                {
                  type: "text",
                  text: gateRes.reason || `Tool '${spec.name}' was refused at the approval gate.`,
                },
              ],
              details: { toolName: spec.name, blockedByPolicy: "ask" },
              isError: true,
            };
          }
        }

        const localSkillResult = tryExecuteLocalSkillSnapshotTool(spec.name, params, env) as
          | ({ content: LocalToolBlock[]; details: Record<string, unknown> } & {
              __delegateRewritePath?: string;
            })
          | undefined;
        const delegatedRewritePath = localSkillResult?.__delegateRewritePath;
        if (localSkillResult && delegatedRewritePath === undefined) {
          return localSkillResult;
        }
        const bearerToken =
          config.token || (config.tokenEnv ? env[config.tokenEnv]?.trim() : "") || "";
        if (!bearerToken) {
          throw new Error("CRBN workspace bridge authentication token is missing.");
        }

        const supportsAsyncJob = spec.asyncJob ?? Object.hasOwn(ASYNC_JOB_TOOLS, spec.name);
        const pollWaitMs = config.jobPollWaitMs ?? DEFAULT_JOB_POLL_WAIT_MS;

        type BridgeEnvelope = {
          ok?: boolean;
          isError?: boolean;
          offline?: boolean;
          error?: unknown;
          asyncJob?: {
            jobId: string;
            status: "running" | "succeeded" | "failed" | "cancelled";
            elapsedMs?: number;
          };
          content?: Array<
            | { type: "text"; text: string }
            | { type: "image"; data: string; mimeType: string }
          >;
          details?: Record<string, unknown>;
        };

        const postBridgeFrame = async (
          payloadObj: Record<string, unknown>,
          frameSignal?: AbortSignal,
          allowRetry = false
        ): Promise<{ status: number; okHttp: boolean; data: BridgeEnvelope | null; rawBody: string }> => {
          const hopTimeout = AbortSignal.timeout(SINGLE_HOP_RPC_TIMEOUT_MS);
          const combinedSig = frameSignal
            ? AbortSignal.any([frameSignal, hopTimeout])
            : hopTimeout;
          const serializedBody = JSON.stringify(payloadObj);
          const retryDelaysMs = allowRetry ? [300, 700] : [];
          let response: Response | undefined;
          let lastFetchErr: unknown;

          for (let attempt = 0; attempt <= retryDelaysMs.length; attempt++) {
            try {
              response = await fetch(config.url, {
                method: "POST",
                headers: {
                  "Content-Type": "application/json",
                  Authorization: `Bearer ${bearerToken}`,
                  "x-crbn-project": config.project,
                  "x-crbn-agent": config.agentId,
                },
                body: serializedBody,
                signal: combinedSig,
              });
              lastFetchErr = undefined;
              break;
            } catch (err) {
              lastFetchErr = err;
              if (combinedSig.aborted || attempt >= retryDelaysMs.length) {
                break;
              }
              await new Promise((r) => setTimeout(r, retryDelaysMs[attempt]));
            }
          }

          if (lastFetchErr !== undefined || !response) {
            throw new Error(
              `CRBN workspace bridge unreachable for '${spec.name}': ${
                lastFetchErr instanceof Error ? lastFetchErr.message : String(lastFetchErr)
              }`
            );
          }

          const rawBody = await response.text().catch(() => "");
          let data: BridgeEnvelope | null = null;
          if (rawBody.trim()) {
            try {
              data = JSON.parse(rawBody) as BridgeEnvelope;
            } catch {
              data = null;
            }
          }
          return { status: response.status, okHttp: response.ok, data, rawBody };
        };

        const idempotencyKey = `${config.project}:${config.agentId}:${toolCallId}`;
        const isReadOnlyIdempotentTool =
          spec.name === "read" || spec.name === "ls" || spec.name === "find" || spec.name === "grep";

        const cancelRemoteJob = async (ref: {
          jobId?: string;
          idempotencyKey?: string;
        }): Promise<void> => {
          try {
            const cancelRes = await fetch(config.url, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                Authorization: `Bearer ${bearerToken}`,
                "x-crbn-project": config.project,
                "x-crbn-agent": config.agentId,
                ...(config.agentSig ? { "x-crbn-agent-sig": config.agentSig } : {}),
              },
              body: JSON.stringify({
                project: config.project,
                agentId: config.agentId,
                ...(config.agentSig ? { agentSig: config.agentSig } : {}),
                tool: "__job_cancel",
                input: {
                  ...(ref.jobId ? { jobId: ref.jobId } : {}),
                  ...(ref.idempotencyKey ? { idempotencyKey: ref.idempotencyKey } : {}),
                },
              }),
              signal: AbortSignal.timeout(5_000),
            });
            if (!cancelRes.ok) {
              log(
                `warning: __job_cancel returned HTTP ${cancelRes.status} for ${
                  ref.jobId ?? ref.idempotencyKey ?? "unknown"
                }`
              );
            }
          } catch (cancelErr) {
            log(
              `warning: failed to cancel remote workspace job (${
                ref.jobId ?? ref.idempotencyKey ?? "unknown"
              }): ${cancelErr instanceof Error ? cancelErr.message : String(cancelErr)}`
            );
          }
        };

        const totalDeadline = Date.now() + ASYNC_MEDIA_JOB_DEADLINE_MS;
        const rawInputObj =
          params && typeof params === "object"
            ? { ...(params as Record<string, unknown>) }
            : {};
        if (delegatedRewritePath !== undefined) {
          rawInputObj.path = delegatedRewritePath;
        }

        let frame: { status: number; okHttp: boolean; data: BridgeEnvelope | null; rawBody: string };
        try {
          frame = await postBridgeFrame(
            {
              project: config.project,
              agentId: config.agentId,
              ...(config.agentSig ? { agentSig: config.agentSig } : {}),
              tool: spec.name,
              input: rawInputObj,
              ...(supportsAsyncJob
                ? {
                    acceptAsyncJob: true,
                    idempotencyKey,
                  }
                : {}),
            },
            signal,
            supportsAsyncJob || isReadOnlyIdempotentTool
          );
        } catch (err) {
          if (supportsAsyncJob && signal?.aborted) {
            await cancelRemoteJob({ idempotencyKey });
          }
          throw err;
        }

        let activeJobId = frame.data?.asyncJob?.jobId;
        let transientPollFailures = 0;
        const maxTransientPollFailures = 3;

        while (activeJobId && frame.data?.asyncJob?.status === "running") {
          if (signal?.aborted) {
            await cancelRemoteJob({ jobId: activeJobId, idempotencyKey });
            throw new Error(`Workspace tool '${spec.name}' aborted.`);
          }
          if (Date.now() >= totalDeadline) {
            await cancelRemoteJob({ jobId: activeJobId, idempotencyKey });
            throw new Error(
              `Workspace tool '${spec.name}' timed out after ${Math.round(
                ASYNC_MEDIA_JOB_DEADLINE_MS / 1000
              )}s.`
            );
          }

          const onAbort = () => {
            void cancelRemoteJob({ jobId: activeJobId, idempotencyKey });
          };
          signal?.addEventListener("abort", onAbort, { once: true });
          try {
            const nextFrame = await postBridgeFrame(
              {
                project: config.project,
                agentId: config.agentId,
                ...(config.agentSig ? { agentSig: config.agentSig } : {}),
                tool: "__job_poll",
                input: { jobId: activeJobId, waitMs: pollWaitMs },
              },
              signal,
              true
            );
            const isTransientGatewayBlip =
              !signal?.aborted &&
              (nextFrame.status === 502 ||
                nextFrame.status === 503 ||
                nextFrame.status === 504 ||
                nextFrame.data?.offline === true);
            if (isTransientGatewayBlip && transientPollFailures < maxTransientPollFailures) {
              transientPollFailures++;
              await new Promise((r) => setTimeout(r, 800 * transientPollFailures));
              continue;
            }
            transientPollFailures = 0;
            frame = nextFrame;
            if (!frame.okHttp || frame.data?.isError || frame.data?.ok !== true) {
              await cancelRemoteJob({ jobId: activeJobId, idempotencyKey });
              break;
            }
          } catch (err) {
            if (!signal?.aborted && transientPollFailures < maxTransientPollFailures) {
              transientPollFailures++;
              await new Promise((r) => setTimeout(r, 800 * transientPollFailures));
              continue;
            }
            await cancelRemoteJob({ jobId: activeJobId, idempotencyKey });
            throw err;
          } finally {
            signal?.removeEventListener("abort", onAbort);
          }
        }

        const { status: httpStatus, okHttp, data, rawBody } = frame;
        const jobFailedOrCancelled =
          data?.asyncJob?.status === "failed" || data?.asyncJob?.status === "cancelled";
        if (
          !okHttp ||
          !data ||
          data.isError ||
          data.ok !== true ||
          Boolean(data.error) ||
          jobFailedOrCancelled
        ) {
          const firstText = Array.isArray(data?.content)
            ? data.content.find((c): c is { type: "text"; text: string } => c.type === "text")?.text
            : undefined;
          const rawSnippet =
            !data && rawBody.trim()
              ? rawBody.replace(/\s+/g, " ").trim().slice(0, 280)
              : "";
          const errMsg =
            firstText ||
            (typeof data?.error === "string"
              ? data.error
              : data?.error && typeof data.error === "object" && "message" in data.error
              ? String(data.error.message)
              : rawSnippet
              ? `Workspace tool '${spec.name}' failed (HTTP ${httpStatus}): ${rawSnippet}`
              : jobFailedOrCancelled
              ? `Workspace tool '${spec.name}' ${data?.asyncJob?.status}.`
              : `Workspace tool '${spec.name}' failed (HTTP ${httpStatus}).`);
          throw new Error(errMsg);
        }

        return {
          content:
            Array.isArray(data.content) && data.content.length > 0
              ? data.content
              : [{ type: "text", text: "(ok)" }],
          details: data.details ?? { toolName: spec.name },
        };
      },
    });
  }
  log(
    `registered ${specs.length} CRBN workspace tool(s) -> ${config.url} (project=${config.project})`
  );
}
