# MandateRail launch copy

Use these drafts as written. Numbers below match the latest verified runs on this repository: authorize p99 22.5ms over 400 live HTTP calls, 20-way race 10 allow / 10 deny, 62 passing tests.

## Show HN

**Title:** Show HN: MandateRail – hard spend caps and loop breakers for agent tool calls

**Body:**

MandateRail is a small spend enforcer for autonomous agents. Before a model or MCP tool is allowed to spend, the caller asks the rail to authorize a decimal USD amount against a mandate. The rail either reserves that amount or denies the call.

What it checks, in process, with no model in the path:

- Per-call, per-task, and rolling window caps. Money is a decimal string, stored as integer nanodollars.
- Two-phase reservation: authorize holds budget, settle records the actual amount, release frees the hold.
- A two-strike duplicate-call breaker. The second repeat of the same tool/args hash inside the window trips the mandate.
- A SHA-256 hash-chained ledger of every decision.
- Stripe Issuing real-time authorization webhooks that fail closed unless the HMAC secret is configured and the signature verifies.

Measured on the live HTTP path in this repo:

- `POST /v1/authorize`: 400 calls, latest p99 22.5ms. Repeated runs stayed under 27ms p99. The target is under 50ms.
- 20 concurrent $0.10 reservations against a $1.00 task cap: 10 allow, 10 deny, $1.00 reserved.
- 62 tests passing (57 Python, 5 TypeScript).

Python:

```python
from mandaterail import wrap_openai
client = wrap_openai(OpenAI(), api_key="mr_live_...", mandate_id="bme_...")
```

TypeScript:

```ts
import { createGuardedFetch } from "@mandaterail/sdk";
const fetch = createGuardedFetch({ apiKey: "mr_live_...", mandateId: "bme_..." });
```

The SDKs fail closed on timeout. Source is MIT licensed.

## X launch thread

**1/**

MandateRail is a spend rail for agents.

Hard caps before the call. Atomic authorize → settle/release. A two-strike breaker for repeated tool loops. SHA-256 receipts.

No model in the approval path.

**2/**

Latest local numbers:

- 400 live `/v1/authorize` calls, p99 22.5ms
- 20-way race on a $1.00 task cap: 10 allow / 10 deny
- 62 tests passing

**3/**

Two lines:

```python
from mandaterail import wrap_openai
client = wrap_openai(OpenAI(), api_key="mr_live_...", mandate_id="bme_...")
```

```ts
import { createGuardedFetch } from "@mandaterail/sdk";
const fetch = createGuardedFetch({ apiKey: "mr_live_...", mandateId: "bme_..." });
```

Timeouts fail closed.

**4/**

Also wraps MCP tools. Keys are stored as SHA-256 hashes. Cross-tenant reads and writes return 403. MIT licensed.

## MCP registry

**Description:**

MandateRail spend-guard middleware for MCP tools. `wrap_mcp_tool` / `wrapMcpTool` authorizes a decimal USD estimate against a mandate before the tool runs, settles the hold on success, and releases it if the tool throws. The rail enforces per-call and per-task caps, rolling windows, and a two-strike duplicate-call breaker, and records each decision on a SHA-256 hash-chained ledger. The client fails closed on timeout.

**Manifest:** [`mcp-registry.json`](../mcp-registry.json)
