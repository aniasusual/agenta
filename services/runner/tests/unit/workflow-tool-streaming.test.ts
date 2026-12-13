import { EventEmitter, once } from "node:events";
import { createServer, type Server } from "node:http";
import { afterEach, describe, expect, it } from "vitest";
import { callAgentaTool } from "../../src/tools/callback.ts";
import { startToolRelay, type RelayHost } from "../../src/tools/relay.ts";
import type { ResolvedToolSpec } from "../../src/protocol.ts";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function closeServer(server: Server): Promise<void> {
  return new Promise((resolve) => server.close(() => resolve()));
}

describe("Slice 3 — Streaming NDJSON Keepalive & Relay Abort Propagation for workflow.* tools", () => {
  it("consumes NDJSON heartbeat frames + terminal result frame on workflow.variant.* calls", async () => {
    let seenAccept = "";
    const server = createServer((req, res) => {
      seenAccept = String(req.headers["accept"] ?? "");
      res.writeHead(200, {
        "content-type": "application/x-ndjson",
        "cache-control": "no-cache",
        "x-accel-buffering": "no",
      });
      res.write(JSON.stringify({ kind: "heartbeat", ts: 1 }) + "\n");
      setTimeout(() => {
        res.write(JSON.stringify({ kind: "heartbeat", ts: 2 }) + "\n");
        res.write(
          JSON.stringify({
            kind: "result",
            call: {
              id: "res-1",
              data: {
                tool_call_id: "tc-1",
                content: JSON.stringify({ messages: [{ role: "assistant", content: "Done!" }] }),
              },
              status: { code: "STATUS_CODE_OK", message: null },
            },
          }) + "\n",
        );
        res.end();
      }, 15);
    });

    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const addr = server.address() as { port: number };

    try {
      const output = await callAgentaTool(
        `http://127.0.0.1:${addr.port}/api/tools/call`,
        "Secret tok",
        "workflow.variant.creative-hllin9",
        "tc-1",
        { messages: [{ role: "user", content: "make launch video" }] },
      );

      expect(seenAccept).toContain("application/x-ndjson");
      expect(JSON.parse(output)).toEqual({
        messages: [{ role: "assistant", content: "Done!" }],
      });
    } finally {
      await closeServer(server);
    }
  });

  it("surfaces NDJSON terminal error frame as HTTP failure", async () => {
    const server = createServer((_req, res) => {
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.write(JSON.stringify({ kind: "heartbeat", ts: 1 }) + "\n");
      res.write(
        JSON.stringify({
          kind: "error",
          status: 502,
          detail: "Workflow tool 'creative' invocation failed.",
        }) + "\n",
      );
      res.end();
    });

    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const addr = server.address() as { port: number };

    try {
      await expect(
        callAgentaTool(
          `http://127.0.0.1:${addr.port}/api/tools/call`,
          "Secret tok",
          "workflow.variant.creative",
          "tc-err",
          {},
        ),
      ).rejects.toThrow("HTTP 502");
    } finally {
      await closeServer(server);
    }
  });

  it("propagates turn AbortSignal from startToolRelay into in-flight workflow.variant.* callback fetch", async () => {
    const events = new EventEmitter();
    const enteredPromise = once(events, "entered");
    const abortedPromise = once(events, "aborted");

    const server = createServer((req, res) => {
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.write(JSON.stringify({ kind: "heartbeat", ts: 1 }) + "\n");
      res.on("close", () => events.emit("aborted"));
      req.on("close", () => events.emit("aborted"));
      events.emit("entered");
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const addr = server.address() as { port: number };

    const files = new Map<string, string>();
    const host: RelayHost = {
      list: async (dir) =>
        [...files.keys()]
          .filter((p) => p.startsWith(`${dir}/`))
          .map((p) => p.slice(dir.length + 1)),
      read: async (p) => {
        const v = files.get(p);
        if (v === undefined) throw new Error("missing");
        return v;
      },
      write: async (p, c) => {
        files.set(p, c);
      },
      rename: async (from, to) => {
        const v = files.get(from);
        if (v !== undefined) {
          files.delete(from);
          files.set(to, v);
        }
      },
      remove: async (p) => {
        files.delete(p);
      },
    };

    const wfSpec: ResolvedToolSpec = {
      name: "creative_agent",
      description: "Delegate to Creative Director",
      inputSchema: { type: "object", properties: {} },
      kind: "callback",
      callRef: "workflow.variant.creative-hllin9",
      permission: "allow",
    } as unknown as ResolvedToolSpec;

    const turnAbort = new AbortController();
    const relay = startToolRelay(
      host,
      "/relay",
      [wfSpec],
      {
        endpoint: `http://127.0.0.1:${addr.port}/api/tools/call`,
        credential: () => "Secret tok",
      },
      undefined,
      undefined,
      undefined,
      { signal: turnAbort.signal },
    );

    try {
      await relay.ready;
      files.set(
        "/relay/call_wf_1.req.json",
        JSON.stringify({
          toolName: "creative_agent",
          toolCallId: "call_wf_1",
          args: {},
        }),
      );

      await enteredPromise;
      // Abort the parent turn — the child HTTP stream MUST abort immediately without waiting 20m!
      turnAbort.abort();
      await abortedPromise;
      await relay.stop();
    } finally {
      await closeServer(server);
    }
  });

  it("rewrites host.docker.internal/localhost callback endpoints to AGENTA_API_INTERNAL_URL and sends identity encoding + x-agenta-parent-session-id", async () => {
    let seenHeaders: Record<string, string | string[] | undefined> = {};
    let seenPath = "";
    const server = createServer((req, res) => {
      seenHeaders = req.headers;
      seenPath = req.url ?? "";
      res.writeHead(200, { "Content-Type": "application/x-ndjson" });
      res.write(
        JSON.stringify({
          kind: "result",
          call: {
            data: { role: "tool", content: "Direct internal hop OK" },
            status: { code: "STATUS_CODE_OK" },
          },
        }) + "\n",
      );
      res.end();
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const addr = server.address() as { port: number };
    const prevInternal = process.env.AGENTA_API_INTERNAL_URL;
    process.env.AGENTA_API_INTERNAL_URL = `http://127.0.0.1:${addr.port}`;

    try {
      const out = await callAgentaTool(
        "http://host.docker.internal/api/tools/call",
        "ApiKey test-key",
        "workflow.variant.product-0002",
        "call_direct_hop_1",
        { prompt: "Check internal hop" },
        { parentSessionId: "sess_cos_thread_live_1" },
      );
      expect(out).toBe("Direct internal hop OK");
      expect(seenPath).toBe("/api/tools/call");
      expect(String(seenHeaders["accept"])).toContain("application/x-ndjson");
      expect(seenHeaders["accept-encoding"]).toBe("identity");
      expect(seenHeaders["x-agenta-parent-session-id"]).toBe("sess_cos_thread_live_1");
    } finally {
      if (prevInternal === undefined) {
        delete process.env.AGENTA_API_INTERNAL_URL;
      } else {
        process.env.AGENTA_API_INTERNAL_URL = prevInternal;
      }
      await closeServer(server);
    }
  });

  it("transparently reconnects once on mid-stream TCP drop and completes the single-flight workflow.variant.* call", async () => {
    let connectionCount = 0;
    const server = createServer((_req, res) => {
      connectionCount += 1;
      res.writeHead(200, { "Content-Type": "application/x-ndjson" });
      res.write(JSON.stringify({ kind: "heartbeat", ts: Date.now() }) + "\n");
      if (connectionCount === 1) {
        // Simulate mid-stream TCP socket drop (undici TypeError: terminated)
        setTimeout(() => {
          res.socket?.destroy();
        }, 25);
        return;
      }
      setTimeout(() => {
        res.write(
          JSON.stringify({
            kind: "result",
            call: {
              data: { role: "tool", content: "Recovered via single-flight reconnect" },
              status: { code: "STATUS_CODE_OK" },
            },
          }) + "\n",
        );
        res.end();
      }, 30);
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    const addr = server.address() as { port: number };

    try {
      const out = await callAgentaTool(
        `http://127.0.0.1:${addr.port}/api/tools/call`,
        "ApiKey test-key",
        "workflow.variant.growth-0005",
        "call_reconnect_wf_1",
        { prompt: "Long subagent analysis" },
        { parentSessionId: "sess_cos_parent_1" },
      );
      expect(connectionCount).toBe(2);
      expect(out).toBe("Recovered via single-flight reconnect");
    } finally {
      await closeServer(server);
    }
  });
});
