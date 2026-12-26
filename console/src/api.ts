export type Mandate = {
  id: string;
  api_key_id: string;
  agent_id: string;
  name: string;
  per_call_max_usd: string;
  per_task_max_usd: string;
  max_calls_per_task: number;
  max_calls_per_minute: number;
  duplicate_window_seconds: number;
  windows: { name: string; duration_seconds: number; max_usd: string }[];
  allow: string[];
  deny: string[];
  status: string;
  spent_usd?: string;
  pending_usd?: string;
  trip_reason?: string | null;
};

export type ApiKey = {
  id: string;
  name: string;
  prefix: string;
  status: string;
  created_at: string;
};

export type Hold = {
  id: string;
  mandate_id: string;
  task_id: string;
  estimated_usd: string;
  settled_usd: string | null;
  venue: string;
  status: string;
  decision: string;
  reason: string;
  created_at: string;
};

export type EnvInfo = {
  env: string;
  demo: boolean;
  badge: string;
  admin_token_required: boolean;
};

export type Bootstrap = {
  demo: {
    api_key_id: string;
    api_key: string;
    mandate_id: string;
    prefix: string;
  };
  env?: EnvInfo;
  freeze: { frozen: boolean; ledger: { ok: boolean; entries: number; head_hash: string; reason: string } };
  mandates: Mandate[];
  keys: ApiKey[];
  usage: {
    totals: {
      authorize_count: number;
      allow_count: number;
      deny_count: number;
      settle_count: number;
      settled_usd: string;
    };
  };
  holds: Hold[];
};

const ADMIN_STORE = "mandaterail.admin";

export function getAdminToken(): string {
  try {
    return sessionStorage.getItem(ADMIN_STORE) || "";
  } catch {
    return "";
  }
}

export function setAdminToken(token: string): void {
  try {
    if (token) sessionStorage.setItem(ADMIN_STORE, token);
    else sessionStorage.removeItem(ADMIN_STORE);
  } catch {
    /* private mode */
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const admin = getAdminToken();
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(admin ? { "X-MandateRail-Admin": admin } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || response.statusText);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => req<EnvInfo & { ok: boolean }>("/health"),
  bootstrap: () => req<Bootstrap>("/console/bootstrap"),
  state: () => req<Omit<Bootstrap, "demo">>("/console/state"),
  createKey: (name: string) => req<{ id: string; api_key: string; prefix: string; name: string }>("/console/keys", { method: "POST", body: JSON.stringify({ name }) }),
  revokeKey: (id: string) => req(`/console/keys/${id}/revoke`, { method: "POST", body: "{}" }),
  createMandate: (body: Record<string, unknown>) => req<Mandate>("/console/mandates", { method: "POST", body: JSON.stringify(body) }),
  revokeMandate: (id: string) => req<Mandate>(`/console/mandates/${id}/revoke`, { method: "POST", body: "{}" }),
  resetMandate: (id: string) => req<Mandate>(`/console/mandates/${id}/reset`, { method: "POST", body: "{}" }),
  freeze: () => req("/console/emergency/freeze", { method: "POST", body: "{}" }),
  unfreeze: () => req("/console/emergency/unfreeze", { method: "POST", body: "{}" }),
  verify: () => req<{ ok: boolean; entries: number; head_hash: string; reason: string }>("/v1/ledger/verify"),
  stress: (kind: "runaway" | "race") => req<Record<string, unknown>>("/console/stress", { method: "POST", body: JSON.stringify({ kind }) }),
  checkout: (plan: string) => req<{ url: string; mode: string }>("/v1/billing/checkout", { method: "POST", body: JSON.stringify({ plan }) }),
  usage: () => req<Record<string, unknown>>("/v1/billing/usage"),
};
