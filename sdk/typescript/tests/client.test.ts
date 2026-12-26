import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { MandateClient } from "../src/client.js";
import { createGuardedFetch } from "../src/fetch.js";
import { wrapMcpTool } from "../src/mcp.js";
import { MandateDenied, MandateTimeout } from "../src/types.js";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("MandateClient", () => {
  it("authorizes with a decimal string and rejects numbers", async () => {
    const calls: unknown[] = [];
    const fetchImpl: typeof fetch = async (_url, init) => {
      calls.push(JSON.parse(String(init?.body)));
      return jsonResponse(200, {
        decision: "allow",
        hold_id: "hld_1",
        reason: "reserved",
        remaining: null,
        mandate_id: "bme_1",
      });
    };
    const client = new MandateClient({
      apiKey: "mr_live_test",
      mandateId: "bme_1",
      fetchImpl,
      timeoutMs: 500,
    });
    const result = await client.authorize({
      estimatedUsd: "0.05",
      venue: "openai:gpt-4.1",
      args: { q: "hi" },
    });
    assert.equal(result.decision, "allow");
    assert.equal((calls[0] as { estimated_usd: string }).estimated_usd, "0.05");
    await assert.rejects(
      () => client.authorize({ estimatedUsd: 0.05 as unknown as string, venue: "openai:gpt-4.1" }),
      /decimal string/,
    );
  });

  it("throws MandateDenied on deny", async () => {
    const fetchImpl: typeof fetch = async () =>
      jsonResponse(200, {
        decision: "deny",
        hold_id: null,
        reason: "per_call_max_exceeded",
        remaining: null,
        mandate_id: "bme_1",
      });
    const client = new MandateClient({ apiKey: "mr_live_test", mandateId: "bme_1", fetchImpl });
    await assert.rejects(
      () => client.authorize({ estimatedUsd: "9.00", venue: "openai:gpt-4.1" }),
      (err: unknown) => err instanceof MandateDenied && err.reason === "per_call_max_exceeded",
    );
  });

  it("fail-closes on timeout", async () => {
    const fetchImpl: typeof fetch = async (_url, init) => {
      await new Promise((_, reject) => {
        init?.signal?.addEventListener("abort", () => {
          const err = new Error("aborted");
          err.name = "AbortError";
          reject(err);
        });
      });
      return jsonResponse(200, {});
    };
    const client = new MandateClient({
      apiKey: "mr_live_test",
      mandateId: "bme_1",
      fetchImpl,
      timeoutMs: 20,
    });
    await assert.rejects(
      () => client.authorize({ estimatedUsd: "0.01", venue: "openai:gpt-4.1" }),
      (err: unknown) => err instanceof MandateTimeout,
    );
  });
});

describe("createGuardedFetch", () => {
  it("settles after a successful inner fetch", async () => {
    const paths: string[] = [];
    const fetchImpl: typeof fetch = async (url, init) => {
      const href = String(url);
      paths.push(href);
      if (href.endsWith("/v1/authorize")) {
        return jsonResponse(200, {
          decision: "allow",
          hold_id: "hld_fetch",
          reason: "reserved",
          remaining: null,
          mandate_id: "bme_1",
        });
      }
      if (href.endsWith("/v1/settle")) {
        return jsonResponse(200, { decision: "settled", hold_id: "hld_fetch", settled_usd: "0.02", reason: "settled" });
      }
      return new Response("ok", { status: 200 });
    };
    const guarded = createGuardedFetch({
      apiKey: "mr_live_test",
      mandateId: "bme_1",
      fetchImpl,
      estimatedUsd: "0.02",
    });
    const response = await guarded("https://api.openai.com/v1/models");
    assert.equal(response.status, 200);
    assert.ok(paths.some((p) => p.endsWith("/v1/authorize")));
    assert.ok(paths.some((p) => p.endsWith("/v1/settle")));
  });
});

describe("wrapMcpTool", () => {
  it("authorizes then settles a tool call", async () => {
    const fetchImpl: typeof fetch = async (url) => {
      const href = String(url);
      if (href.endsWith("/v1/authorize")) {
        return jsonResponse(200, {
          decision: "allow",
          hold_id: "hld_mcp",
          reason: "reserved",
          remaining: null,
          mandate_id: "bme_1",
        });
      }
      return jsonResponse(200, { decision: "settled", hold_id: "hld_mcp", settled_usd: "0.01", reason: "settled" });
    };
    const rail = new MandateClient({ apiKey: "mr_live_test", mandateId: "bme_1", fetchImpl });
    const wrapped = wrapMcpTool(async (amount: string) => `refunded ${amount}`, {
      mandateId: "bme_1",
      rail,
      toolName: "stripe.refund",
      estimatedUsd: "0.01",
    });
    assert.equal(await wrapped("1.00"), "refunded 1.00");
  });
});
