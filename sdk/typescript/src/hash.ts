import { createHash } from "node:crypto";

export function hashArgs(value: unknown): string {
  const canonical = JSON.stringify(sortValue(value));
  return createHash("sha256").update(canonical).digest("hex");
}

function sortValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sortValue);
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a.localeCompare(b),
    );
    const out: Record<string, unknown> = {};
    for (const [k, v] of entries) {
      out[k] = sortValue(v);
    }
    return out;
  }
  return value;
}

export function assertUsdString(value: unknown, field: string): asserts value is string {
  if (typeof value !== "string") {
    throw new TypeError(`${field} must be a decimal string, never a number`);
  }
  if (!/^\d+(\.\d{1,9})?$/.test(value)) {
    throw new TypeError(`${field} must be a non-negative decimal string with <= 9 places`);
  }
}
