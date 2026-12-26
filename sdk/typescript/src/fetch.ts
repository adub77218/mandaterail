import { MandateClient } from "./client.js";
import { hashArgs } from "./hash.js";

export interface GuardedFetchOptions {
  apiKey: string;
  mandateId: string;
  estimatedUsd?: string;
  venueForUrl?: (url: string) => string;
  baseUrl?: string;
  timeoutMs?: number;
  taskId?: string;
  fetchImpl?: typeof fetch;
}

function defaultVenue(url: string): string {
  try {
    const parsed = new URL(url);
    if (parsed.hostname.includes("openai.com")) return "openai:http";
    if (parsed.hostname.includes("anthropic.com")) return "anthropic:http";
    return `mcp:${parsed.hostname}`;
  } catch {
    return "mcp:fetch";
  }
}

export function createGuardedFetch(options: GuardedFetchOptions): typeof fetch {
  const rail = new MandateClient({
    apiKey: options.apiKey,
    mandateId: options.mandateId,
    baseUrl: options.baseUrl,
    timeoutMs: options.timeoutMs,
    taskId: options.taskId,
    fetchImpl: options.fetchImpl,
  });
  const estimate = options.estimatedUsd ?? "0.02";
  const venueForUrl = options.venueForUrl ?? defaultVenue;
  const inner = options.fetchImpl ?? fetch;

  const guarded: typeof fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const venue = venueForUrl(url);
    const hold = await rail.authorize({
      estimatedUsd: estimate,
      venue,
      args: { url, method: init?.method ?? "GET" },
      argsHash: hashArgs({ url, method: init?.method ?? "GET", body: init?.body ?? null }),
      tool: "fetch",
    });
    try {
      const response = await inner(input, init);
      if (!response.ok) {
        await rail.release(hold.hold_id as string, "http_error");
      } else {
        await rail.settle(hold.hold_id as string, estimate);
      }
      return response;
    } catch (error) {
      await rail.release(hold.hold_id as string, "fetch_failed");
      throw error;
    }
  };

  return guarded;
}
