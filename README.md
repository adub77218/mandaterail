# MandateRail

MandateRail is a spend rail for autonomous agents. It puts a hard cap in front of every paid call, reserves the money atomically, and trips a circuit breaker when a loop starts repeating itself.

The enforcer is deterministic. There is no model in the approval path.

## What it solves

- **Hard pre-call spend caps.** Per-call, per-task, and rolling hourly / daily / monthly limits are checked before the agent is allowed to spend. Amounts are decimal strings. IEEE floats are rejected. Money is stored as integer nanodollars.
- **Atomic two-phase reservations.** `authorize` holds budget, then the caller `settle`s the actual amount or `release`s the hold. Concurrent callers cannot oversubscribe a task cap.
- **Two-strike loop circuit breakers.** The first identical tool/args hash is allowed. The first repeat inside the duplicate window records a strike and still allows. The second repeat denies and trips the mandate.
- **SHA-256 hash-chained receipts.** Every allow, deny, settle, release, trip, and revoke is appended to a ledger whose entry hash covers the previous hash, sequence, timestamp, type, and payload.
- **Fail-closed Stripe Issuing webhooks.** Real-time authorization requests are accepted only when `STRIPE_ISSUING_WEBHOOK_SECRET` is set and the HMAC signature verifies. A missing secret or bad signature declines the request.

Inspired by [draft-xu-agent-spend-guardrails-00](https://datatracker.ietf.org/doc/draft-xu-agent-spend-guardrails/00/).

## Verified numbers

Measured on this repository's live HTTP path:

| Check | Result |
| --- | --- |
| `POST /v1/authorize` over 400 live calls | p99 **22.5ms** on the latest run; repeated runs stayed under 27ms p99. Target is under 50ms. |
| 20 concurrent `$0.10` calls against a `$1.00` task cap | **10 allow / 10 deny**, reserved `$1.00` |
| Test suite | **62 passing tests** (57 Python + 5 TypeScript) |

```bash
python3 -m pytest server/tests sdk/python/tests -q
npm --prefix sdk/typescript test
python3 server/bench_authorize.py
```

## Two-line quickstarts

Point the SDK at a running rail. The default base URL is `http://127.0.0.1:8787`.

### Python

```bash
pip install mandaterail
```

```python
from mandaterail import wrap_openai
client = wrap_openai(OpenAI(), api_key="mr_live_...", mandate_id="bme_...")
```

### TypeScript

```bash
npm install @mandaterail/sdk
```

```ts
import { createGuardedFetch } from "@mandaterail/sdk";
const fetch = createGuardedFetch({ apiKey: "mr_live_...", mandateId: "bme_..." });
```

### MCP

```python
from mandaterail import wrap_mcp_tool
refund = wrap_mcp_tool(stripe_refund, "bme_...", api_key="mr_live_...", tool_name="stripe.refund")
```

```ts
import { wrapMcpTool } from "@mandaterail/sdk";
const refund = wrapMcpTool(stripeRefund, { apiKey: "mr_live_...", mandateId: "bme_...", toolName: "stripe.refund" });
```

Both SDKs fail closed. A timeout or network error raises and does not fall through to the model or tool.

## Local quickstart

```bash
python3 -m pip install -r server/requirements.txt
npm --prefix console install && npm --prefix console run build
PYTHONPATH=server python3 server/run.py
```

Open [http://127.0.0.1:8787](http://127.0.0.1:8787). Demo mode seeds a local API key and mandate so the console and stress tests work with no secrets. The badge reads **Demo Mode**.

## Docker quickstart

```bash
docker build -t mandaterail .
docker run --rm -p 8787:8787 mandaterail
```

Then open [http://127.0.0.1:8787](http://127.0.0.1:8787).

## Security hardening

- Unauthenticated `/v1` calls return **401**. A key cannot read, authorize, settle, release, revoke, or list ledger rows for another key's mandates (**403**).
- API keys are stored as **SHA-256** hashes plus a short display prefix. The raw key is returned only at creation.
- Per-IP and per-API-key sliding-window rate limits return **429** with `Retry-After`. Request bodies are capped at 64 KB (**413**). `/ws/feed` has a concurrent connection cap.
- Console, ledger, billing, and the live feed require a signed-in person. Platform API keys and bots are refused.
- Set `MANDATERAIL_ENV=production` to disable demo key seeding. Production console routes also require `MANDATERAIL_ADMIN_TOKEN`.
- Stripe webhooks verify HMAC signatures and reject the request when the matching secret is unset.

## Configuration

| Variable | Purpose |
| --- | --- |
| `STRIPE_SECRET_KEY` | Live Checkout / Billing. Unset → mock checkout + local metering. |
| `STRIPE_ISSUING_WEBHOOK_SECRET` | Verify Issuing webhooks. Unset → webhook rejects the request. |
| `STRIPE_BILLING_WEBHOOK_SECRET` | Verify Billing webhooks. Unset → webhook rejects the request. |
| `MANDATERAIL_ENV` | `demo` (default) or `production`. Production turns off demo key seeding. |
| `MANDATERAIL_ADMIN_TOKEN` | Required on console routes when `MANDATERAIL_ENV=production`. |
| `MANDATERAIL_RATE_IP_PER_MIN` | Per-IP sliding window. Default 3000. |
| `MANDATERAIL_RATE_KEY_PER_MIN` | Per-API-key sliding window. Default 2000. |
| `MANDATERAIL_WS_MAX_CONNECTIONS` | Concurrent `/ws/feed` cap. Default 32. |
| `DATABASE_URL` | Postgres. Unset → SQLite WAL at `server/data/mandaterail.db`. |

## Layout

- `server/` — FastAPI spend enforcer, SQLite/Postgres, Stripe hooks, developer console API
- `console/` — self-serve developer console
- `sdk/python/` — `mandaterail` on PyPI
- `sdk/typescript/` — `@mandaterail/sdk` on npm
- `docs/LAUNCH.md` — Show HN, X, and MCP registry copy

## License

MIT. See [LICENSE](LICENSE).
