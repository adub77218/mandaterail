# @mandaterail/sdk

Two-line MandateRail SDK for agent spend limits and circuit breakers.

```bash
npm install @mandaterail/sdk
```

```ts
import { createGuardedFetch } from "@mandaterail/sdk";
const fetch = createGuardedFetch({ apiKey: "mr_live_...", mandateId: "bme_..." });
```

MCP tools use the same rail:

```ts
import { wrapMcpTool } from "@mandaterail/sdk";
const refund = wrapMcpTool(stripeRefund, { apiKey: "mr_live_...", mandateId: "bme_...", toolName: "stripe.refund" });
```

The client authorizes before the call, settles on success, and releases on error. Timeouts fail closed.

MIT License.
