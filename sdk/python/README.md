# mandaterail

Two-line MandateRail SDK for agent spend limits and circuit breakers.

```bash
pip install mandaterail
```

```python
from mandaterail import wrap_openai
client = wrap_openai(OpenAI(), api_key="mr_live_...", mandate_id="bme_...")
```

MCP tools use the same rail:

```python
from mandaterail import wrap_mcp_tool
refund = wrap_mcp_tool(stripe_refund, "bme_...", api_key="mr_live_...", tool_name="stripe.refund")
```

The client authorizes before the call, settles on success, and releases on error. Timeouts fail closed.

MIT License.
