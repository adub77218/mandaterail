import { hashArgs, assertUsdString } from "./hash.js";
import {
  AuthorizeInput,
  AuthorizeResult,
  MandateClientOptions,
  MandateDenied,
  MandateTimeout,
  ReleaseResult,
  SettleResult,
} from "./types.js";

export class MandateClient {
  readonly apiKey: string;
  mandateId: string;
  readonly baseUrl: string;
  readonly timeoutMs: number;
  taskId: string;
  private readonly fetchImpl: typeof fetch;

  constructor(options: MandateClientOptions) {
    if (!options.apiKey) {
      throw new Error("apiKey is required");
    }
    this.apiKey = options.apiKey;
    this.mandateId = options.mandateId ?? "";
    this.baseUrl = (options.baseUrl ?? process.env.MANDATERAIL_URL ?? "http://127.0.0.1:8787").replace(
      /\/$/,
      "",
    );
    this.timeoutMs = options.timeoutMs ?? 250;
    this.taskId = options.taskId ?? "task_default";
    this.fetchImpl = options.fetchImpl ?? fetch;
  }

  async authorize(input: AuthorizeInput): Promise<AuthorizeResult> {
    assertUsdString(input.estimatedUsd, "estimatedUsd");
    const body = {
      mandate_id: input.mandateId ?? this.mandateId,
      task_id: input.taskId ?? this.taskId,
      estimated_usd: input.estimatedUsd,
      venue: input.venue,
      args_hash: input.argsHash ?? hashArgs(input.args ?? { venue: input.venue }),
      idempotency_key: input.idempotencyKey ?? null,
      tool: input.tool ?? null,
      open_ended: input.openEnded ?? false,
    };
    const result = await this.post<AuthorizeResult>("/v1/authorize", body);
    if (result.decision !== "allow") {
      throw new MandateDenied(result.reason, result);
    }
    return result;
  }

  async settle(holdId: string, settledUsd: string): Promise<SettleResult> {
    assertUsdString(settledUsd, "settledUsd");
    return this.post<SettleResult>("/v1/settle", { hold_id: holdId, settled_usd: settledUsd });
  }

  async release(holdId: string, reason = "released"): Promise<ReleaseResult> {
    return this.post<ReleaseResult>("/v1/release", { hold_id: holdId, reason });
  }

  async revoke(mandateId?: string): Promise<unknown> {
    const id = mandateId ?? this.mandateId;
    return this.post(`/v1/mandates/${id}/revoke`, {});
  }

  private async post<T>(path: string, body: unknown): Promise<T> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.apiKey}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (response.status >= 500) {
        throw new MandateTimeout(`MandateRail error ${response.status} (fail-closed)`);
      }
      const data = (await response.json()) as T & { reason?: string; detail?: unknown };
      if (response.status >= 400) {
        throw new MandateDenied(`http_${response.status}`, data);
      }
      return data;
    } catch (error) {
      if (error instanceof MandateDenied || error instanceof MandateTimeout) {
        throw error;
      }
      if (error instanceof Error && error.name === "AbortError") {
        throw new MandateTimeout(`MandateRail timed out after ${this.timeoutMs}ms (fail-closed)`);
      }
      throw new MandateTimeout(`MandateRail unreachable (fail-closed): ${String(error)}`);
    } finally {
      clearTimeout(timer);
    }
  }
}
