export type Decision = "allow" | "deny" | "settled" | "released";

export interface WindowRemaining {
  name: string;
  max_usd: string;
  used_usd: string;
  remaining_usd: string;
}

export interface RemainingBudget {
  per_task_usd: string;
  per_task_spent_usd: string;
  per_task_pending_usd: string;
  task_calls: number;
  task_calls_remaining: number;
  windows: WindowRemaining[];
}

export interface AuthorizeResult {
  decision: "allow" | "deny";
  hold_id: string | null;
  reason: string;
  remaining: RemainingBudget | null;
  mandate_id: string;
  expires_at?: string;
  estimated_usd?: string;
  latency_ms?: number;
  idempotent_replay?: boolean;
}

export interface SettleResult {
  decision: "settled";
  hold_id: string;
  settled_usd: string;
  reason: string;
  remaining?: RemainingBudget | null;
  mandate_id?: string;
}

export interface ReleaseResult {
  decision: "released";
  hold_id: string;
  reason: string;
  remaining?: RemainingBudget | null;
  mandate_id?: string;
}

export interface MandateClientOptions {
  apiKey: string;
  mandateId?: string;
  baseUrl?: string;
  timeoutMs?: number;
  taskId?: string;
  fetchImpl?: typeof fetch;
}

export interface AuthorizeInput {
  estimatedUsd: string;
  venue: string;
  args?: unknown;
  argsHash?: string;
  mandateId?: string;
  taskId?: string;
  idempotencyKey?: string;
  tool?: string;
  openEnded?: boolean;
}

export class MandateDenied extends Error {
  readonly reason: string;
  readonly payload: unknown;

  constructor(reason: string, payload: unknown = {}) {
    super(`MandateRail denied spend: ${reason}`);
    this.name = "MandateDenied";
    this.reason = reason;
    this.payload = payload;
  }
}

export class MandateTimeout extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MandateTimeout";
  }
}
