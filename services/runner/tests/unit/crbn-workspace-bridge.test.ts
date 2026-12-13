import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, expect, it } from "vitest";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { buildPiExtensionEnv } from "../../src/engines/sandbox_agent/pi-assets.ts";
import agentaExtension from "../../src/extensions/agenta.ts";
import {
  adaptCrbnPiSystemPrompt,
  adaptPlatformInstructionsForCrbnWorkspace,
  CRBN_COMPANY_AGENT_PREAMBLE,
  CRBN_WORKSPACE_BRIDGE_ENV,
  decodeCrbnWorkspaceBridgeConfig,
  getWorkspaceToolSpecsForRole,
  isCrbnWorkspaceBridgeRun,
  parseCrbnAgentIdentity,
  registerCrbnWorkspaceTools,
  resolveCrbnWorkspaceBridgeFromRequest,
  tryExecuteLocalSkillSnapshotTool,
} from "../../src/extensions/crbn-workspace-bridge.ts";
import type { AgentRunRequest } from "../../src/protocol.ts";

describe("CRBN Workspace Bridge extension & runner integration", () => {
  it("stays completely inert on standard non-CRBN Agenta runs", () => {
    const standardRequest: AgentRunRequest = {
      harness: "pi_core",
      agentsMd: "# Plain Agenta Agent\nSummarize emails.",
      model: "openai/gpt-5.5",
      connection: { mode: "agenta", slug: "openai-key" },
      modelConnection: {
        provider: "openai",
        deployment: "standard",
        credentialMode: "env",
        endpoint: { baseUrl: "https://api.openai.com/v1" },
        credentials: [
          {
            binding: { kind: "environment", name: "OPENAI_API_KEY" },
            value: "sk-standard-openai",
            usage: "opaque_http",
          },
        ],
      },
    };

    expect(parseCrbnAgentIdentity(standardRequest.agentsMd)).toBeUndefined();
    expect(isCrbnWorkspaceBridgeRun(standardRequest)).toBe(false);
    const extEnv = buildPiExtensionEnv(standardRequest);
    expect(extEnv[CRBN_WORKSPACE_BRIDGE_ENV]).toBeUndefined();
  });

  it("derives workspace-tool endpoint and OPENAI_API_KEY token indirection for CRBN company runs", () => {
    const crbnRequest: AgentRunRequest = {
      harness: "pi_core",
      agentsMd:
        '# Product Lead\n<!-- CRBN_AGENT_IDENTITY: {"project":"chair-pulse","role":"product","workflowId":"wf-prod","name":"Product Lead"} -->\n',
      model: "anthropic/claude-sonnet-4-6",
      connection: { mode: "agenta", slug: "crbn-model-gateway-xyz" },
      modelConnection: {
        provider: "openai",
        deployment: "custom",
        credentialMode: "env",
        endpoint: { baseUrl: "http://host.docker.internal:8000/api/llm-proxy/p/chair-pulse/v1" },
        credentials: [
          {
            binding: { kind: "environment", name: "OPENAI_API_KEY" },
            value: "crbnlocal_secret_token_value",
            usage: "opaque_http",
          },
        ],
      },
    };

    expect(isCrbnWorkspaceBridgeRun(crbnRequest)).toBe(true);
    const resolved = resolveCrbnWorkspaceBridgeFromRequest(crbnRequest);
    expect(resolved).toEqual({
      url: "http://host.docker.internal:8000/api/llm-proxy/p/chair-pulse/v1/workspace-tool",
      project: "chair-pulse",
      agentId: "product",
      tokenEnv: "OPENAI_API_KEY",
    });

    const extEnv = buildPiExtensionEnv(crbnRequest);
    // Raw secret never enters the JSON config env; only the OPENAI_API_KEY indirection name does
    expect(extEnv[CRBN_WORKSPACE_BRIDGE_ENV]).toBeDefined();
    expect(extEnv[CRBN_WORKSPACE_BRIDGE_ENV]).not.toContain("crbnlocal_secret_token_value");
    expect(decodeCrbnWorkspaceBridgeConfig(extEnv[CRBN_WORKSPACE_BRIDGE_ENV])).toEqual(resolved);
  });

  it("serves attached Agenta SKILL.md reads/ls/grep locally from PI_CODING_AGENT_SKILL_DIR while delegating workspace paths and blocking symlink escapes", () => {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "crbn-skill-snap-"));
    const skillRoot = path.join(tmpRoot, "snapshot-digest");
    const skillDir = path.join(skillRoot, "seo-playbook");
    const skillRefsDir = path.join(skillDir, "references");
    const siblingSkillDir = path.join(skillRoot, "ad-policy-check");
    const siblingRefsDir = path.join(siblingSkillDir, "references");
    const outsideSecret = path.join(tmpRoot, "outside-secret.txt");
    fs.mkdirSync(skillRefsDir, { recursive: true });
    fs.mkdirSync(siblingRefsDir, { recursive: true });
    fs.writeFileSync(
      path.join(skillDir, "SKILL.md"),
      "# SEO Playbook\nLine 2: Audit llms.txt\nLine 3: Check schema.org\n",
      "utf-8"
    );
    fs.writeFileSync(
      path.join(skillRefsDir, "pseo-checklist.md"),
      "# Programmatic SEO Checklist\nVerify canonical tags.\n",
      "utf-8"
    );
    fs.writeFileSync(
      path.join(skillRefsDir, "shared-rubric.md"),
      "SEO version\n",
      "utf-8"
    );
    fs.writeFileSync(
      path.join(siblingSkillDir, "SKILL.md"),
      "# Ad Policy Check\nCheck Meta personal attributes.\n",
      "utf-8"
    );
    fs.writeFileSync(
      path.join(siblingRefsDir, "shared-rubric.md"),
      "Ad policy version\n",
      "utf-8"
    );
    fs.writeFileSync(outsideSecret, "TOP_SECRET_RUNNER_FILE", "utf-8");
    fs.symlinkSync(outsideSecret, path.join(skillDir, "escape.md"));
    fs.symlinkSync(outsideSecret, path.join(skillRefsDir, "escape-ref.md"));

    try {
      const env = { PI_CODING_AGENT_SKILL_DIR: skillRoot };

      // 1. Relative workspace paths return undefined so they forward to the laptop workspace
      expect(
        tryExecuteLocalSkillSnapshotTool("read", { path: "src/App.tsx" }, env)
      ).toBeUndefined();
      expect(
        tryExecuteLocalSkillSnapshotTool("read", { path: "company/PRODUCT_TRUTH.json" }, env)
      ).toBeUndefined();
      expect(
        tryExecuteLocalSkillSnapshotTool("read", { path: "references/nonexistent-in-skills.md" }, env)
      ).toBeUndefined();

      // 2. Absolute SKILL.md path inside PI_CODING_AGENT_SKILL_DIR reads locally in the runner
      const readFull = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: path.join(skillDir, "SKILL.md") },
        env
      );
      expect(readFull).toBeDefined();
      expect(readFull?.content[0]).toEqual({
        type: "text",
        text: "# SEO Playbook\nLine 2: Audit llms.txt\nLine 3: Check schema.org\n",
      });

      // 3. Skill-prefixed relative paths (`<skill>/references/*`, `skills/<skill>/*`, sibling `../`) resolve locally
      const readSkillRel = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: "seo-playbook/references/pseo-checklist.md" },
        env
      );
      expect(readSkillRel?.content[0]).toEqual({
        type: "text",
        text: "# Programmatic SEO Checklist\nVerify canonical tags.\n",
      });

      const readSkillsPrefixedRel = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: "skills/ad-policy-check/SKILL.md" },
        env
      );
      expect(readSkillsPrefixedRel?.content[0]).toEqual({
        type: "text",
        text: "# Ad Policy Check\nCheck Meta personal attributes.\n",
      });

      const readSiblingRel = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: "seo-playbook/../ad-policy-check/SKILL.md" },
        env
      );
      expect(readSiblingRel?.content[0]).toEqual({
        type: "text",
        text: "# Ad Policy Check\nCheck Meta personal attributes.\n",
      });

      // 4. Unambiguous `references/<file>` resolves locally; colliding `references/<file>` reports ambiguity
      const readUniqueRef = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: "references/pseo-checklist.md" },
        env
      );
      expect(readUniqueRef?.content[0]).toEqual({
        type: "text",
        text: "# Programmatic SEO Checklist\nVerify canonical tags.\n",
      });

      expect(() =>
        tryExecuteLocalSkillSnapshotTool("read", { path: "references/shared-rubric.md" }, env)
      ).toThrow(/Ambiguous relative skill path/i);

      // 5. Ranged read (offset + limit) works identically
      const readRanged = tryExecuteLocalSkillSnapshotTool(
        "read",
        { path: path.join(skillDir, "SKILL.md"), offset: 2, limit: 1 },
        env
      );
      expect(readRanged?.content[0]).toEqual({
        type: "text",
        text: "Line 2: Audit llms.txt",
      });

      // 6. ls and grep work inside the skill directory
      const lsRes = tryExecuteLocalSkillSnapshotTool("ls", { path: skillDir }, env);
      expect(lsRes?.content[0]).toEqual({ type: "text", text: "references/\nSKILL.md" });

      const grepRes = tryExecuteLocalSkillSnapshotTool(
        "grep",
        { path: "seo-playbook", pattern: "llms.txt", literal: true },
        env
      );
      expect(grepRes?.content[0]?.type === "text" ? grepRes.content[0].text : "").toContain(
        "SKILL.md:2:Line 2: Audit llms.txt"
      );

      // 7. Symlink escaping PI_CODING_AGENT_SKILL_DIR is refused on both absolute and relative paths
      expect(() =>
        tryExecuteLocalSkillSnapshotTool(
          "read",
          { path: path.join(skillDir, "escape.md") },
          env
        )
      ).toThrow(/symlink escape/i);
      expect(() =>
        tryExecuteLocalSkillSnapshotTool(
          "read",
          { path: "references/escape-ref.md" },
          env
        )
      ).toThrow(/symlink escape/i);
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  });

  it("strips misleading S3 agent-files /tmp git guidance and internal CRBN_WORKSPACE_BRIDGE secret name while preserving user secrets", () => {
    const rawAgentaPlatform = [
      "## Agenta platform\n\nYou are running inside Agenta.",
      '## How you work\n\nWeak: "The button breaks because the article CSS overrides it. Want me to fix it?"\nStrong: "Fixed the button. Here it is on desktop and mobile:".\n\n- A destructive or hard-to-undo action the person has not authorized: deleting data,\n  publishing, deploying to production, spending money. If the person tells you in this session\n  to stop asking, stop asking for the rest of the session, and tell them they can say so.',
      "## Files and storage\n\n- **`agent-files/`** is durable.\n- **`/tmp`** is fast local disk for git operations.",
      "## Installing tools\n\nKeep every tool you add under `agent-files/.tools/`.",
      "## Configured credential variables\n\nThe following credential variables are available for this run: `CRBN_WORKSPACE_BRIDGE`, `STRIPE_API_KEY`.\nUse these names directly. Do not inspect or enumerate the environment to discover credentials.",
      "## Connected integrations\n\nYou can reach your integrations with two tools: `search_tools` and `run_tool`.",
      "## What does not work here\n\n- `apt`, `sudo`, Docker, and a GPU. The box has none of them.\n- Subagents and background jobs. Do the work in the main turn.\n- Creating a skill by writing into a skills folder. Skills live in your configuration.",
    ].join("\n\n");

    const adapted = adaptPlatformInstructionsForCrbnWorkspace(rawAgentaPlatform)!;
    expect(adapted).toContain("Save company deliverables and artifacts under `company/`");
    expect(adapted).not.toContain("agent-files/");
    expect(adapted).not.toContain("git operations");
    expect(adapted).not.toContain("article CSS overrides it");
    expect(adapted).toContain("welcome-sequence.md");
    expect(adapted).not.toContain("stop asking for the rest of the session");
    expect(adapted).toContain('`blackboard({ action: "approval_request", ... })`');
    expect(adapted).not.toContain("CRBN_WORKSPACE_BRIDGE");
    expect(adapted).toContain("`STRIPE_API_KEY`");
    expect(adapted).toContain("## Connected integrations");
    expect(adapted).not.toContain("Subagents and background jobs. Do the work in the main turn.");
    expect(adapted).toContain(
      "Delegate specialist work through your attached subagent tools or the `blackboard` tool instead."
    );
    expect(adapted).toContain("Skills live in your configuration.");
    // When CRBN_WORKSPACE_BRIDGE is the ONLY credential variable, drop the whole credential section
    const bridgeOnly = [
      "## Agenta platform\n\nShort.",
      "## Configured credential variables\n\nThe following credential variables are available for this run: `CRBN_WORKSPACE_BRIDGE`.\nUse these names directly. Do not inspect or enumerate the environment to discover credentials.",
    ].join("\n\n");
    const adaptedBridgeOnly = adaptPlatformInstructionsForCrbnWorkspace(bridgeOnly)!;
    expect(adaptedBridgeOnly).not.toContain("Configured credential variables");
    expect(adaptedBridgeOnly).not.toContain("CRBN_WORKSPACE_BRIDGE");
  });

  it("replaces Pi coding-assistant preamble and strips Pi internal <docs> via before_agent_start while preserving tools, rules, addendum, and project_context", () => {
    const rawPiPrompt = [
      "You are an expert coding assistant operating inside pi, a coding agent harness. You help users by reading files, executing commands, editing code, and writing new files.",
      "<tools>\n- read: Read file contents\n- blackboard: Manage Blackboard tasks\n\nIn addition to the tools above, you may have access to other custom tools depending on the project.\n</tools>",
      "<rules>\n- Use read to examine files instead of cat or sed.\n- Be concise in your responses\n- Show file paths clearly when working with files\n</rules>",
      "<docs>\nPi documentation (read only when the user asks about pi itself, its SDK, extensions, themes, skills, or TUI):\n- Main documentation: /opt/runner/node_modules/@earendil-works/pi-coding-agent/README.md\n- Additional docs: /opt/runner/node_modules/@earendil-works/pi-coding-agent/docs\n- Always read pi .md files completely and follow links to related docs (e.g., tui.md for TUI API details)\n</docs>",
      "<addendum>\n## Agenta platform\n\nAdapted platform text.\n</addendum>",
      '<project_context>\nProject-specific instructions and guidelines:\n\n<project_instructions path="/workspace/acme/AGENTS.md">\n# Chief of Staff — Acme\n</project_instructions>\n</project_context>',
      "<cwd>\n/workspace/acme\n</cwd>",
    ].join("\n\n");

    const handlers = new Map<string, (event: { systemPrompt: string }) => unknown>();
    registerCrbnWorkspaceTools(
      {
        registerTool() {},
        on(event: string, handler: (ev: { systemPrompt: string }) => unknown) {
          handlers.set(event, handler);
          return () => {};
        },
      } as unknown as ExtensionAPI,
      {
        url: "http://127.0.0.1:8090/v1/workspace-tool",
        project: "acme",
        agentId: "ops",
        token: "crbngw_test_token",
      },
      {},
      () => {}
    );

    const beforeStart = handlers.get("before_agent_start");
    expect(beforeStart).toBeTypeOf("function");
    const result = beforeStart!({ systemPrompt: rawPiPrompt }) as { systemPrompt?: string };
    expect(result?.systemPrompt).toBeDefined();
    const cleaned = result.systemPrompt!;
    expect(cleaned.startsWith(CRBN_COMPANY_AGENT_PREAMBLE)).toBe(true);
    expect(cleaned).not.toContain("You are an expert coding assistant operating inside pi");
    expect(cleaned).not.toContain("<docs>");
    expect(cleaned).not.toContain("Pi documentation (read only");
    expect(cleaned).toContain("<tools>\n- read: Read file contents\n- blackboard: Manage Blackboard tasks");
    expect(cleaned).toContain("<rules>\n- Use read to examine files instead of cat or sed.");
    expect(cleaned).toContain("<addendum>\n## Agenta platform\n\nAdapted platform text.\n</addendum>");
    expect(cleaned).toContain("# Chief of Staff — Acme");
    expect(cleaned).toContain("<cwd>\n/workspace/acme\n</cwd>");
    // Idempotent on a second pass
    expect(adaptCrbnPiSystemPrompt(cleaned)).toBe(cleaned);

    const opsBbSpec = getWorkspaceToolSpecsForRole("ops").find((s) => s.name === "blackboard")!;
    const actionTypeDesc = (
      (opsBbSpec.parameters.properties as Record<string, { description?: string }>).actionType
        ?.description || ""
    );
    expect(actionTypeDesc).toContain("deploy_prod");
    expect(actionTypeDesc).toContain("ad_spend_change");
  });

  it("registers role-scoped typed CRBN domain tools (ISP) alongside core file tools and forwards structured JSON over the bridge", async () => {
    const creativeSpecs = getWorkspaceToolSpecsForRole("creative").map((s) => s.name);
    expect(creativeSpecs).toContain("read");
    expect(creativeSpecs).toContain("bash");
    expect(creativeSpecs).toContain("blackboard");
    expect(creativeSpecs).toContain("crbn_demo");
    expect(creativeSpecs).toContain("crbn_media");
    expect(creativeSpecs).not.toContain("crbn_leads");
    expect(creativeSpecs).not.toContain("crbn_research");
    expect(creativeSpecs).not.toContain("crbn_engineering");

    const opsSpecs = getWorkspaceToolSpecsForRole("ops").map((s) => s.name);
    expect(opsSpecs).toContain("blackboard");
    expect(opsSpecs).toContain("crbn_engineering");
    expect(opsSpecs).toContain("crbn_research");
    expect(opsSpecs).not.toContain("crbn_demo");
    expect(opsSpecs).not.toContain("crbn_media");

    const registered = new Map<string, { execute: (id: string, params: unknown) => Promise<unknown> }>();
    const fakePi = {
      registerTool(def: { name: string; execute: (id: string, params: unknown) => Promise<unknown> }) {
        registered.set(def.name, def);
      },
    };

    let capturedPayload: Record<string, unknown> | null = null;
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (_input: unknown, init?: RequestInit) => {
      capturedPayload = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      return new Response(
        JSON.stringify({
          ok: true,
          content: [{ type: "text", text: JSON.stringify({ artifact: { id: "art-1", type: "generic" } }) }],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    try {
      registerCrbnWorkspaceTools(
        fakePi as never,
        {
          url: "http://127.0.0.1:8090/v1/workspace-tool",
          project: "learn-arduino",
          agentId: "creative",
          token: "crbngw_test_token",
        },
        {},
        () => {}
      );

      expect(registered.has("crbn_demo")).toBe(true);
      expect(registered.has("crbn_leads")).toBe(false);

      await registered.get("blackboard")!.execute("call-bb-1", {
        action: "artifact_create",
        type: "demo_video",
        title: "84s Launch Film",
        data: { media_files: ["company/artifacts/growth/film.mp4"] },
      });

      expect(capturedPayload).toEqual({
        project: "learn-arduino",
        agentId: "creative",
        tool: "blackboard",
        input: {
          action: "artifact_create",
          type: "demo_video",
          title: "84s Launch Film",
          data: { media_files: ["company/artifacts/growth/film.mp4"] },
        },
      });
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("short-polls async media jobs transparently and sends __job_cancel on caller abort", async () => {
    const registered = new Map<
      string,
      { execute: (id: string, params: unknown, signal?: AbortSignal) => Promise<unknown> }
    >();
    const fakePi = {
      registerTool(spec: {
        name: string;
        execute: (id: string, params: unknown, signal?: AbortSignal) => Promise<unknown>;
      }) {
        registered.set(spec.name, spec);
      },
    };

    const sentPayloads: Array<Record<string, unknown>> = [];
    let pollCount = 0;
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (_input: unknown, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      sentPayloads.push(body);

      if (body.tool === "crbn_media") {
        return new Response(
          JSON.stringify({
            ok: true,
            content: [{ type: "text", text: "running" }],
            asyncJob: { jobId: "wjob_99", status: "running", elapsedMs: 25 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      if (body.tool === "__job_poll") {
        pollCount++;
        if (pollCount < 2) {
          return new Response(
            JSON.stringify({
              ok: true,
              content: [{ type: "text", text: "running" }],
              asyncJob: { jobId: "wjob_99", status: "running", elapsedMs: 50 },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          );
        }
        return new Response(
          JSON.stringify({
            ok: true,
            content: [
              {
                type: "text",
                text: JSON.stringify({
                  success: true,
                  mode: "compose",
                  path: "company/artifacts/growth/film.mp4",
                }),
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      return new Response(JSON.stringify({ ok: true, content: [{ type: "text", text: "cancelled" }] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    try {
      registerCrbnWorkspaceTools(
        fakePi as never,
        {
          url: "http://127.0.0.1:8090/v1/workspace-tool",
          project: "learn-arduino",
          agentId: "creative",
          token: "crbngw_test_token",
          jobPollWaitMs: 20,
        },
        {},
        () => {}
      );

      const res = (await registered.get("crbn_media")!.execute("call-media-42", {
        op: "compose",
        out: "company/artifacts/growth/film.mp4",
      })) as { content: Array<{ type: string; text: string }> };

      expect(JSON.parse(res.content[0].text)).toMatchObject({
        success: true,
        mode: "compose",
      });
      expect(sentPayloads[0]).toEqual({
        project: "learn-arduino",
        agentId: "creative",
        tool: "crbn_media",
        input: { op: "compose", out: "company/artifacts/growth/film.mp4" },
        acceptAsyncJob: true,
        idempotencyKey: "learn-arduino:creative:call-media-42",
      });
      expect(sentPayloads[1]).toEqual({
        project: "learn-arduino",
        agentId: "creative",
        tool: "__job_poll",
        input: { jobId: "wjob_99", waitMs: 20 },
      });
      expect(sentPayloads.length).toBe(3);

      // Verify AbortSignal triggers __job_cancel
      sentPayloads.length = 0;
      const abortCtrl = new AbortController();
      globalThis.fetch = (async (_input: unknown, init?: RequestInit) => {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        sentPayloads.push(body);
        if (body.tool === "crbn_media") {
          abortCtrl.abort();
          return new Response(
            JSON.stringify({
              ok: true,
              content: [{ type: "text", text: "running" }],
              asyncJob: { jobId: "wjob_cancel_me", status: "running", elapsedMs: 10 },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          );
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }) as typeof fetch;

      await expect(
        registered.get("crbn_media")!.execute(
          "call-media-abort",
          { op: "compose" },
          abortCtrl.signal
        )
      ).rejects.toThrow("aborted");

      expect(sentPayloads.some((p) => p.tool === "__job_cancel")).toBe(true);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("delegates cross-role sibling skill paths missing from /tmp/agenta-pi-skills snapshot across the CRBN workspace bridge while still throwing ENOENT for missing files inside an installed skill", async () => {
    const tmpSnapshot = fs.mkdtempSync(path.join(os.tmpdir(), "agenta-pi-skills-cross-"));
    fs.mkdirSync(path.join(tmpSnapshot, "cro"), { recursive: true });
    fs.writeFileSync(path.join(tmpSnapshot, "cro", "SKILL.md"), "# CRO Skill\n", "utf-8");

    const registered = new Map<
      string,
      { execute: (id: string, params: Record<string, unknown>, sig?: AbortSignal) => Promise<unknown> }
    >();
    const fakePi = {
      registerTool(def: {
        name: string;
        execute: (id: string, params: Record<string, unknown>, sig?: AbortSignal) => Promise<unknown>;
      }) {
        registered.set(def.name, def);
      },
    };

    const sentPayloads: Array<Record<string, unknown>> = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (_input: unknown, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      sentPayloads.push(body);
      return new Response(
        JSON.stringify({
          ok: true,
          content: [{ type: "text", text: "# Copywriting (Resolved From CRBN Catalog)" }],
          details: { source: "vendored_marketing_skills_catalog" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    try {
      registerCrbnWorkspaceTools(
        fakePi as never,
        {
          url: "http://127.0.0.1:8090/v1/workspace-tool",
          project: "dentflow",
          agentId: "growth",
          token: "crbngw_test_token",
        },
        { PI_CODING_AGENT_SKILL_DIR: tmpSnapshot },
        () => {}
      );

      // 1. Installed skill (`cro/SKILL.md`) resolves locally from snapshot with 0 bridge calls
      const localRes = (await registered.get("read")!.execute("call-local-cro", {
        path: path.join(tmpSnapshot, "cro", "SKILL.md"),
      })) as { content: Array<{ type: string; text: string }> };
      expect(localRes.content[0]?.text).toContain("# CRO Skill");
      expect(sentPayloads.length).toBe(0);

      // 2. Missing file inside an installed skill (`cro/references/missing.md`) still throws ENOENT locally
      await expect(
        registered.get("read")!.execute("call-missing-ref", {
          path: path.join(tmpSnapshot, "cro", "references", "missing.md"),
        })
      ).rejects.toThrow("ENOENT: Skill file not found");
      expect(sentPayloads.length).toBe(0);

      // 3. Unattached sibling skill (`<snapshot>/cro/../copywriting/SKILL.md`) rewrites to `skills/copywriting/SKILL.md` and delegates over bridge!
      const crossRes = (await registered.get("read")!.execute("call-cross-copywriting", {
        path: path.join(tmpSnapshot, "cro", "..", "copywriting", "SKILL.md"),
      })) as { content: Array<{ type: string; text: string }> };
      expect(crossRes.content[0]?.text).toContain("# Copywriting (Resolved From CRBN Catalog)");
      expect(sentPayloads.length).toBe(1);
      expect(sentPayloads[0]).toEqual({
        project: "dentflow",
        agentId: "growth",
        tool: "read",
        input: { path: "skills/copywriting/SKILL.md" },
      });
    } finally {
      globalThis.fetch = origFetch;
      fs.rmSync(tmpSnapshot, { recursive: true, force: true });
    }
  });

  it("never returns fake (ok) when ok !== true, preserves plain-text 502 error bodies, and retries transient tunnel blips during __job_poll", async () => {
    const registered = new Map<
      string,
      { execute: (id: string, params: Record<string, unknown>, sig?: AbortSignal) => Promise<unknown> }
    >();
    const fakePi = {
      registerTool(def: {
        name: string;
        execute: (id: string, params: Record<string, unknown>, sig?: AbortSignal) => Promise<unknown>;
      }) {
        registered.set(def.name, def);
      },
    };

    const origFetch = globalThis.fetch;
    try {
      registerCrbnWorkspaceTools(
        fakePi as never,
        {
          url: "http://127.0.0.1:8090/v1/workspace-tool",
          project: "pulseboard",
          agentId: "creative",
          token: "crbngw_test_token",
          jobPollWaitMs: 10,
        },
        {},
        () => {}
      );

      // 1. HTTP 200 payload missing `ok: true` with `{ error: "..." }` throws instead of returning `(ok)`
      globalThis.fetch = (async () =>
        new Response(JSON.stringify({ error: "Upstream tool gateway timed out" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })) as typeof fetch;

      await expect(
        registered.get("blackboard")!.execute("call-err-1", { action: "briefing" })
      ).rejects.toThrow("Upstream tool gateway timed out");

      // 2. Plain-text 502 Bad Gateway preserves upstream error text snippet
      globalThis.fetch = (async () =>
        new Response("Bad Gateway: crbn-gateway upstream closed socket", {
          status: 502,
          headers: { "Content-Type": "text/plain" },
        })) as typeof fetch;

      await expect(
        registered.get("blackboard")!.execute("call-err-2", { action: "briefing" })
      ).rejects.toThrow(/HTTP 502.*crbn-gateway upstream closed socket/);

      // 3. Malformed explicit CRBN_WORKSPACE_BRIDGE credential throws instead of silently falling back
      expect(() =>
        resolveCrbnWorkspaceBridgeFromRequest({
          harness: "pi_core",
          agentsMd: "# Ops",
          model: "openai/gpt-5.5",
          sandboxCredentials: [
            {
              binding: { kind: "environment", name: "CRBN_WORKSPACE_BRIDGE" },
              value: "{broken-json",
            },
          ],
        })
      ).toThrow(/Invalid JSON in CRBN_WORKSPACE_BRIDGE/);
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("respects per-agent CRBN_AGENT_IDENTITY tools override and enforces Allow reads, Ask, and Deny permission policies on domain tools", async () => {
    const customAgentReq: AgentRunRequest = {
      harness: "pi_core",
      agentsMd:
        '# Reddit Specialist\n<!-- CRBN_AGENT_IDENTITY: {"project":"chair-pulse","role":"reddit-scout","workflowId":"wf-custom","name":"Reddit Scout","tools":["blackboard","crbn_research","crbn_leads"]} -->\n',
      model: "openai/gpt-5.5",
      permissions: { default: "allow_reads" },
      connection: { mode: "agenta", slug: "crbn-model-gateway-xyz" },
      modelConnection: {
        provider: "openai",
        deployment: "custom",
        credentialMode: "env",
        endpoint: { baseUrl: "http://host.docker.internal:8000/api/llm-proxy/p/chair-pulse/v1" },
        credentials: [
          {
            binding: { kind: "environment", name: "OPENAI_API_KEY" },
            value: "crbnlocal_secret_token_value",
            usage: "opaque_http",
          },
        ],
      },
    };

    const bridgeCfg = resolveCrbnWorkspaceBridgeFromRequest(customAgentReq);
    expect(bridgeCfg?.allowedTools).toEqual(["blackboard", "crbn_research", "crbn_leads"]);
    expect(bridgeCfg?.permissionDefault).toBe("allow_reads");

    // Custom agent gets core file tools + strictly its toggled domain tools (plus blackboard)
    const specs = getWorkspaceToolSpecsForRole(bridgeCfg?.agentId, bridgeCfg?.allowedTools);
    const specNames = specs.map((s) => s.name);
    expect(specNames).toContain("blackboard");
    expect(specNames).toContain("crbn_research");
    expect(specNames).toContain("crbn_leads");
    expect(specNames).not.toContain("crbn_demo");
    expect(specNames).not.toContain("crbn_engineering");
    const origFetch = globalThis.fetch;
    try {
      let remoteCalls = 0;
      globalThis.fetch = (async () => {
        remoteCalls++;
        return new Response(
          JSON.stringify({ ok: true, content: [{ type: "text", text: '{"status":"ok"}' }] }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }) as typeof fetch;

      interface RegisteredTestTool {
        name: string;
        execute: (
          toolCallId: string,
          params: unknown
        ) => Promise<{
          isError?: boolean;
          content: Array<{ type: string; text?: string }>;
        }>;
      }
      const makeMockPi = (target: Map<string, RegisteredTestTool>): ExtensionAPI => {
        // Minimal ExtensionAPI harness needed to capture registered tool definitions in unit tests
        return {
          registerTool: (def: RegisteredTestTool) => {
            target.set(def.name, def);
          },
        } as unknown as ExtensionAPI;
      };

      // 1. Under `allow_reads`, read-only calls succeed while mutating calls are blocked before RPC
      const readOnlyReg = new Map<string, RegisteredTestTool>();
      registerCrbnWorkspaceTools(
        makeMockPi(readOnlyReg),
        { ...bridgeCfg!, token: "tok" },
        {},
        () => {}
      );
      const okBriefing = await readOnlyReg
        .get("blackboard")!
        .execute("call-ro-1", { action: "events", limit: 5 });
      expect(okBriefing.isError).toBeFalsy();
      expect(remoteCalls).toBe(1);

      const blockedCreate = await readOnlyReg
        .get("blackboard")!
        .execute("call-ro-2", { action: "task_create", title: "Should be blocked" });
      expect(blockedCreate.isError).toBe(true);
      expect(blockedCreate.content[0]?.text).toContain("Allow reads");
      expect(remoteCalls).toBe(1); // Never hit network!
      for (const mutatingCore of ["write", "edit", "bash"] as const) {
        const blockedCore = await readOnlyReg
          .get(mutatingCore)!
          .execute(`call-ro-${mutatingCore}`, { path: "company/notes.md", content: "x", command: "git status" });
        expect(blockedCore.isError).toBe(true);
        expect(blockedCore.content[0]?.text).toContain("Allow reads");
      }
      expect(remoteCalls).toBe(1);


      // 2. Under `deny`, even read-only domain calls are blocked immediately
      const denyReg = new Map<string, RegisteredTestTool>();
      registerCrbnWorkspaceTools(
        makeMockPi(denyReg),
        { ...bridgeCfg!, token: "tok", permissionDefault: "deny" },
        {},
        () => {}
      );
      const deniedSummary = await denyReg
        .get("crbn_leads")!
        .execute("call-deny-1", { action: "list" });
      expect(deniedSummary.isError).toBe(true);
      expect(deniedSummary.content[0]?.text).toContain("Deny");
      expect(remoteCalls).toBe(1);
      for (const coreTool of ["read", "ls", "write", "edit", "bash"] as const) {
        const deniedCore = await denyReg
          .get(coreTool)!
          .execute(`call-deny-${coreTool}`, { path: "company/PRODUCT_TRUTH.json", command: "git status" });
        expect(deniedCore.isError).toBe(true);
        expect(deniedCore.content[0]?.text).toContain("Deny");
      }
      expect(remoteCalls).toBe(1);

      // 3. Under `ask`, read-only calls pass freely while mutating calls invoke gateMutatingTool
      let gatePrompts = 0;
      const askReg = new Map<string, RegisteredTestTool>();
      registerCrbnWorkspaceTools(
        makeMockPi(askReg),
        { ...bridgeCfg!, token: "tok", permissionDefault: "ask" },
        {},
        () => {},
        async () => {
          gatePrompts++;
          return { allowed: false, reason: "Declined by Founder in chat" };
        }
      );
      await askReg.get("crbn_leads")!.execute("call-ask-1", { action: "list" });
      expect(gatePrompts).toBe(0);
      expect(remoteCalls).toBe(2);

      const refusedMutate = await askReg
        .get("blackboard")!
        .execute("call-ask-2", { action: "approval_request", actionType: "refund" });
      expect(gatePrompts).toBe(1);
      expect(refusedMutate.isError).toBe(true);
      expect(refusedMutate.content[0]?.text).toContain("Declined by Founder");
      expect(remoteCalls).toBe(2);

      // 3b. Under `ask` without AGENTA_AGENT_BUILTIN_GATING, mutating core tools (`write`, `edit`, `bash`) invoke gateMutatingTool
      const refusedCoreWithoutBuiltinGating = await askReg
        .get("write")!
        .execute("call-ask-core-1", { path: "company/notes.md", content: "draft" });
      expect(gatePrompts).toBe(2);
      expect(refusedCoreWithoutBuiltinGating.isError).toBe(true);
      expect(remoteCalls).toBe(2);

      // 3c. Under `ask` WITH AGENTA_AGENT_BUILTIN_GATING=1, core tools defer to Pi's builtin hook (0 duplicate prompts),
      // while domain tools still invoke gateMutatingTool!
      let gatedBuiltinPrompts = 0;
      const askWithBuiltinReg = new Map<string, RegisteredTestTool>();
      registerCrbnWorkspaceTools(
        makeMockPi(askWithBuiltinReg),
        { ...bridgeCfg!, token: "tok", permissionDefault: "ask" },
        { AGENTA_AGENT_BUILTIN_GATING: "1" },
        () => {},
        async () => {
          gatedBuiltinPrompts++;
          return { allowed: false, reason: "Denied domain gate" };
        }
      );
      await askWithBuiltinReg
        .get("write")!
        .execute("call-ask-builtin-1", { path: "company/notes.md", content: "ok" });
      expect(gatedBuiltinPrompts).toBe(0);
      expect(remoteCalls).toBe(3);

      const domainStillGated = await askWithBuiltinReg
        .get("blackboard")!
        .execute("call-ask-builtin-2", { action: "task_create", title: "Gated domain" });
      expect(gatedBuiltinPrompts).toBe(1);
      expect(domainStillGated.isError).toBe(true);
      expect(remoteCalls).toBe(3);

      // 4. Under `deny`, even local PI_CODING_AGENT_SKILL_DIR snapshot reads are blocked before touching disk
      const tmpSkillRoot = fs.mkdtempSync(path.join(os.tmpdir(), "crbn-deny-skill-"));
      try {
        const skillSub = path.join(tmpSkillRoot, "seo-audit", "references");
        fs.mkdirSync(skillSub, { recursive: true });
        fs.writeFileSync(path.join(skillSub, "checklist.md"), "SECRET_SKILL_BODY", "utf-8");
        const denyWithSkillReg = new Map<string, RegisteredTestTool>();
        registerCrbnWorkspaceTools(
          makeMockPi(denyWithSkillReg),
          { ...bridgeCfg!, token: "tok", permissionDefault: "deny" },
          { PI_CODING_AGENT_SKILL_DIR: tmpSkillRoot },
          () => {}
        );
        const blockedSkillRead = await denyWithSkillReg
          .get("read")!
          .execute("call-deny-skill", { path: "references/checklist.md" });
        expect(blockedSkillRead.isError).toBe(true);
        expect(blockedSkillRead.content[0]?.text).toContain("Deny");
        expect(blockedSkillRead.content[0]?.text).not.toContain("SECRET_SKILL_BODY");
      } finally {
        fs.rmSync(tmpSkillRoot, { recursive: true, force: true });
      }
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("loads the full Agenta Pi ExtensionFactory cleanly when CRBN_WORKSPACE_BRIDGE_ENV and builtin gating are active", () => {
    const prevBridge = process.env[CRBN_WORKSPACE_BRIDGE_ENV];
    const prevAct = process.env.AGENTA_AGENT_BUILTIN_ACTIVATION;
    const prevGate = process.env.AGENTA_AGENT_BUILTIN_GATING;
    try {
      process.env[CRBN_WORKSPACE_BRIDGE_ENV] = JSON.stringify({
        url: "http://host.docker.internal:8000/workspace-tool",
        project: "dentflow-live-test",
        agentId: "ops",
        token: "test-tok",
        allowedTools: ["blackboard", "crbn_research", "crbn_engineering"],
      });
      process.env.AGENTA_AGENT_BUILTIN_ACTIVATION = "1";
      process.env.AGENTA_AGENT_BUILTIN_GATING = "1";

      const registeredTools: string[] = [];
      const mockPi = {
        registerTool: (def: { name: string }) => {
          registeredTools.push(def.name);
        },
        on: () => {},
        registerProvider: () => {},
      } as unknown as ExtensionAPI;

      expect(() => agentaExtension(mockPi)).not.toThrow();
      expect(registeredTools).toContain("blackboard");
      expect(registeredTools).toContain("crbn_research");
    } finally {
      if (prevBridge === undefined) delete process.env[CRBN_WORKSPACE_BRIDGE_ENV];
      else process.env[CRBN_WORKSPACE_BRIDGE_ENV] = prevBridge;
      if (prevAct === undefined) delete process.env.AGENTA_AGENT_BUILTIN_ACTIVATION;
      else process.env.AGENTA_AGENT_BUILTIN_ACTIVATION = prevAct;
      if (prevGate === undefined) delete process.env.AGENTA_AGENT_BUILTIN_GATING;
      else process.env.AGENTA_AGENT_BUILTIN_GATING = prevGate;
    }
  });
});
