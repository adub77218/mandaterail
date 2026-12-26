import { useCallback, useEffect, useMemo, useState } from "react";
import { api, getAdminToken, setAdminToken, type ApiKey, type Bootstrap, type EnvInfo, type Hold, type Mandate } from "./api";

type Tab = "overview" | "mandates" | "keys" | "stream" | "stress" | "quickstart";

const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "mandates", label: "Mandates" },
  { id: "keys", label: "API keys" },
  { id: "stream", label: "Live stream" },
  { id: "stress", label: "Stress tests" },
  { id: "quickstart", label: "Quickstart" },
];

const MOBILE_TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Home" },
  { id: "mandates", label: "Mandates" },
  { id: "keys", label: "Keys" },
  { id: "stream", label: "Stream" },
  { id: "stress", label: "Stress" },
  { id: "quickstart", label: "Start" },
];

type FeedEvent = Record<string, unknown> & { type?: string; ts?: string };

export default function App() {
  const [tab, setTab] = useState<Tab>("overview");
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [events, setEvents] = useState<FeedEvent[]>([]);
  const [freshKey, setFreshKey] = useState<string | null>(null);
  const [stressOut, setStressOut] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [verifyNote, setVerifyNote] = useState<string | null>(null);
  const [envInfo, setEnvInfo] = useState<EnvInfo | null>(null);
  const [adminDraft, setAdminDraft] = useState(getAdminToken());
  const [needsAdmin, setNeedsAdmin] = useState(false);

  const refresh = useCallback(async () => {
    const data = await api.bootstrap();
    setBoot(data);
    if (data.env) setEnvInfo(data.env);
    setNeedsAdmin(false);
  }, []);

  useEffect(() => {
    api.health()
      .then((info) => {
        setEnvInfo(info);
        if (info.admin_token_required && !getAdminToken()) {
          setNeedsAdmin(true);
          return;
        }
        return refresh();
      })
      .catch((err: Error) => setError(err.message));
  }, [refresh]);

  useEffect(() => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/feed`);
    ws.onmessage = (msg) => {
      try {
        const event = JSON.parse(msg.data) as FeedEvent;
        setEvents((prev) => [{ ...event, ts: new Date().toISOString() }, ...prev].slice(0, 200));
        if (event.type && event.type !== "hello") {
          refresh().catch(() => undefined);
        }
      } catch {
        /* ignore malformed frames */
      }
    };
    const ping = window.setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) ws.send("ping");
    }, 15000);
    return () => {
      window.clearInterval(ping);
      ws.close();
    };
  }, [refresh]);

  const copy = async (label: string, value: string) => {
    await navigator.clipboard.writeText(value);
    setCopied(label);
    window.setTimeout(() => setCopied(null), 1200);
  };

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const ledgerOk = boot?.freeze.ledger.ok ?? false;
  const frozen = boot?.freeze.frozen ?? false;
  const demoKey = boot?.demo.api_key ?? "";
  const demoMandate = boot?.demo.mandate_id ?? "";
  const badge = envInfo?.badge || boot?.env?.badge || "Demo Mode";
  const production = Boolean(envInfo?.admin_token_required || boot?.env?.admin_token_required);

  if (needsAdmin) {
    return (
      <div className="app">
        <a className="skip-link" href="#main">Skip to content</a>
        <main id="main" className="main">
          <form
            className="card admin-gate"
            onSubmit={(event) => {
              event.preventDefault();
              setAdminToken(adminDraft.trim());
              setNeedsAdmin(false);
              refresh().catch((err: Error) => setError(err.message));
            }}
          >
            <h1>MandateRail</h1>
            <p className="env-badge production">Production Auth Enforced</p>
            <label htmlFor="admin-token">Admin token
              <input
                id="admin-token"
                name="admin-token"
                type="password"
                autoComplete="current-password"
                aria-label="Admin token"
                value={adminDraft}
                onChange={(e) => setAdminDraft(e.target.value)}
              />
            </label>
            {error && <p className="error" role="alert" aria-live="polite">{error}</p>}
            <button className="btn" type="submit" aria-label="Unlock production console">Unlock console</button>
          </form>
        </main>
      </div>
    );
  }

  return (
    <div className="app">
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="sidebar">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true" />
          <div>
            <h1>MandateRail</h1>
            <p>Spend rail for agents</p>
          </div>
        </div>
        <nav className="nav" aria-label="Console sections">
          {TABS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={tab === item.id ? "active" : ""}
              aria-label={item.label}
              aria-current={tab === item.id ? "page" : undefined}
              onClick={() => setTab(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <span className={`pill ${ledgerOk ? "ok" : "bad"}`} aria-live="polite">
            <span className="dot" />
            {ledgerOk ? "Hash chain intact" : "Hash chain broken"}
          </span>
          <span className={`pill ${frozen ? "bad" : "ok"}`} aria-live="polite">
            <span className="dot" />
            {frozen ? "Emergency freeze on" : "Rail live"}
          </span>
        </div>
      </header>

      <main id="main" className="main">
        <div className="topbar">
          <div>
            <h2>{TABS.find((t) => t.id === tab)?.label}</h2>
            <p className={`env-badge ${production ? "production" : ""}`}>{badge}</p>
            <p>
              Bounded Mandate Envelopes, atomic two-phase reservation, and one-click circuit breakers.
              Every decision is appended to a SHA-256 ledger.
            </p>
          </div>
          <div className="pills">
            <button
              type="button"
              className={`pill ${ledgerOk ? "ok" : "bad"}`}
              aria-label="Verify hash chain"
              onClick={() =>
                run("verify", async () => {
                  const result = await api.verify();
                  setVerifyNote(
                    result.ok
                      ? `Chain intact · ${result.entries} entries`
                      : `Tamper detected · ${result.reason}`,
                  );
                  if (!result.ok) throw new Error(`Hash chain broken: ${result.reason}`);
                })
              }
            >
              <span className="dot" />
              {ledgerOk ? "Verify hash chain" : "Hash chain broken"}
            </button>
            {frozen ? (
              <button type="button" className="btn secondary" aria-label="Lift emergency freeze" disabled={!!busy} onClick={() => run("unfreeze", async () => { await api.unfreeze(); })}>
                Lift freeze
              </button>
            ) : (
              <button type="button" className="kill" aria-label="Emergency kill switch" disabled={!!busy} onClick={() => run("freeze", async () => { await api.freeze(); })}>
                Emergency kill switch
              </button>
            )}
          </div>
        </div>

        <div aria-live="polite" aria-atomic="true">
          {error && <p className="error" role="alert">{error}</p>}
          {verifyNote && <p className={verifyNote.startsWith("Chain") ? "oktext" : "error"}>{verifyNote}</p>}
          {!boot && !error && <p className="oktext">Loading console…</p>}
        </div>

        {boot && tab === "overview" && <Overview boot={boot} />}
        {boot && tab === "mandates" && (
          <Mandates
            boot={boot}
            busy={busy}
            onCreate={(body) => run("mandate", async () => { await api.createMandate(body); })}
            onRevoke={(id) => run("revoke", async () => { await api.revokeMandate(id); })}
            onReset={(id) => run("reset", async () => { await api.resetMandate(id); })}
          />
        )}
        {boot && tab === "keys" && (
          <Keys
            keys={boot.keys}
            freshKey={freshKey}
            copied={copied}
            onCopy={copy}
            onCreate={(name) =>
              run("key", async () => {
                const created = await api.createKey(name);
                setFreshKey(created.api_key);
              })
            }
            onRevoke={(id) => run("revoke-key", async () => { await api.revokeKey(id); })}
          />
        )}
        {boot && tab === "stream" && <Stream events={events} holds={boot.holds} ledgerOk={ledgerOk} />}
        {boot && tab === "stress" && (
          <Stress
            busy={busy}
            output={stressOut}
            onRun={(kind) =>
              run(kind, async () => {
                const result = await api.stress(kind);
                setStressOut(result);
              })
            }
          />
        )}
        {boot && tab === "quickstart" && (
          <Quickstart apiKey={demoKey} mandateId={demoMandate} copied={copied} onCopy={copy} />
        )}
      </main>

      <nav className="mobile-nav" aria-label="Console sections">
        {MOBILE_TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            className={tab === item.id ? "active" : ""}
            aria-label={item.label}
            aria-current={tab === item.id ? "page" : undefined}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </nav>
    </div>
  );
}

function Overview({ boot }: { boot: Bootstrap }) {
  const totals = boot.usage.totals;
  return (
    <div className="grid">
      <div className="grid metrics">
        <div className="card"><h3>Authorizations</h3><div className="metric">{totals.authorize_count}<span>allow {totals.allow_count} · deny {totals.deny_count}</span></div></div>
        <div className="card"><h3>Settled spend</h3><div className="metric">${totals.settled_usd}<span>exact decimal, never float</span></div></div>
        <div className="card"><h3>Active mandates</h3><div className="metric">{boot.mandates.filter((m) => m.status === "active").length}<span>{boot.mandates.length} issued</span></div></div>
        <div className="card"><h3>Ledger entries</h3><div className="metric">{boot.freeze.ledger.entries}<span>{boot.freeze.ledger.reason}</span></div></div>
      </div>
      <div className="split">
        <div className="card">
          <h3>Demo credentials</h3>
          {boot.demo.api_key ? (
            <>
              <p className="tiny">API key</p>
              <div className="secret">{boot.demo.api_key}</div>
              <p className="tiny" style={{ marginTop: 12 }}>Mandate ID</p>
              <div className="secret">{boot.demo.mandate_id}</div>
            </>
          ) : (
            <p className="tiny">Production mode does not seed a demo key. Create an API key from the Keys tab.</p>
          )}
        </div>
        <div className="card">
          <h3>Recent holds</h3>
          <HoldTable holds={boot.holds.slice(0, 8)} />
        </div>
      </div>
    </div>
  );
}

function Mandates({
  boot,
  busy,
  onCreate,
  onRevoke,
  onReset,
}: {
  boot: Bootstrap;
  busy: string | null;
  onCreate: (body: Record<string, unknown>) => void;
  onRevoke: (id: string) => void;
  onReset: (id: string) => void;
}) {
  const [form, setForm] = useState({
    api_key_id: boot.demo.api_key_id,
    name: "Production agent",
    agent_id: "agent_prod",
    per_call_max_usd: "0.25",
    per_task_max_usd: "2.00",
    max_calls_per_task: "20",
    max_calls_per_minute: "30",
    hourly: "5.00",
    daily: "20.00",
    monthly: "100.00",
    allow: "openai:*, anthropic:*, mcp:*, card:issuing",
    deny: "",
  });

  const set = (key: string, value: string) => setForm((prev) => ({ ...prev, [key]: value }));

  return (
    <div className="grid">
      <div className="card">
        <h3>Issue a Bounded Mandate Envelope</h3>
        <div className="form-grid">
          <label htmlFor="mandate-key">API key
            <select id="mandate-key" aria-label="API key" value={form.api_key_id} onChange={(e) => set("api_key_id", e.target.value)}>
              {boot.keys.filter((k) => k.status === "active").map((k) => (
                <option key={k.id} value={k.id}>{k.name} · {k.prefix}</option>
              ))}
            </select>
          </label>
          <label htmlFor="mandate-name">Name<input id="mandate-name" aria-label="Mandate name" value={form.name} onChange={(e) => set("name", e.target.value)} /></label>
          <label htmlFor="mandate-agent">Agent ID<input id="mandate-agent" aria-label="Agent ID" value={form.agent_id} onChange={(e) => set("agent_id", e.target.value)} /></label>
          <label htmlFor="mandate-call">Per-call max USD<input id="mandate-call" aria-label="Per-call max USD" value={form.per_call_max_usd} onChange={(e) => set("per_call_max_usd", e.target.value)} /></label>
          <label htmlFor="mandate-task">Per-task max USD<input id="mandate-task" aria-label="Per-task max USD" value={form.per_task_max_usd} onChange={(e) => set("per_task_max_usd", e.target.value)} /></label>
          <label htmlFor="mandate-calls-task">Max calls / task<input id="mandate-calls-task" aria-label="Max calls per task" value={form.max_calls_per_task} onChange={(e) => set("max_calls_per_task", e.target.value)} /></label>
          <label htmlFor="mandate-calls-min">Max calls / minute<input id="mandate-calls-min" aria-label="Max calls per minute" value={form.max_calls_per_minute} onChange={(e) => set("max_calls_per_minute", e.target.value)} /></label>
          <label htmlFor="mandate-hourly">Hourly cap USD<input id="mandate-hourly" aria-label="Hourly cap USD" value={form.hourly} onChange={(e) => set("hourly", e.target.value)} /></label>
          <label htmlFor="mandate-daily">Daily cap USD<input id="mandate-daily" aria-label="Daily cap USD" value={form.daily} onChange={(e) => set("daily", e.target.value)} /></label>
          <label htmlFor="mandate-monthly">Monthly cap USD<input id="mandate-monthly" aria-label="Monthly cap USD" value={form.monthly} onChange={(e) => set("monthly", e.target.value)} /></label>
          <label className="full" htmlFor="mandate-allow">Allow globs<input id="mandate-allow" aria-label="Allow globs" value={form.allow} onChange={(e) => set("allow", e.target.value)} /></label>
          <label className="full" htmlFor="mandate-deny">Deny globs<input id="mandate-deny" aria-label="Deny globs" value={form.deny} onChange={(e) => set("deny", e.target.value)} /></label>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button
            type="button"
            className="btn"
            aria-label="Issue envelope"
            disabled={!!busy}
            onClick={() =>
              onCreate({
                api_key_id: form.api_key_id,
                name: form.name,
                agent_id: form.agent_id,
                per_call_max_usd: form.per_call_max_usd,
                per_task_max_usd: form.per_task_max_usd,
                max_calls_per_task: Number(form.max_calls_per_task),
                max_calls_per_minute: Number(form.max_calls_per_minute),
                windows: [
                  { name: "hourly", duration_seconds: 3600, max_usd: form.hourly },
                  { name: "daily", duration_seconds: 86400, max_usd: form.daily },
                  { name: "monthly", duration_seconds: 2592000, max_usd: form.monthly },
                ],
                allow: form.allow.split(",").map((s) => s.trim()).filter(Boolean),
                deny: form.deny.split(",").map((s) => s.trim()).filter(Boolean),
              })
            }
          >
            Issue envelope
          </button>
        </div>
      </div>
      <div className="card">
        <h3>Issued envelopes</h3>
        <div className="table-wrap">
        <table className="stack-table">
          <thead>
            <tr><th>Mandate</th><th>Caps</th><th>Status</th><th>Actions</th></tr>
          </thead>
          <tbody>
            {boot.mandates.map((m) => (
              <tr key={m.id}>
                <td>
                  <div>{m.name}</div>
                  <div className="tiny">{m.id}</div>
                </td>
                <td className="caps">${m.per_call_max_usd}/call · ${m.per_task_max_usd}/task</td>
                <td><span className={`status ${m.status}`}>{m.status}</span></td>
                <td>
                  <div className="row">
                    {m.status !== "revoked" && (
                      <button type="button" className="btn danger" aria-label={`Kill mandate ${m.name}`} onClick={() => onRevoke(m.id)}>Kill</button>
                    )}
                    {m.status === "tripped" && (
                      <button type="button" className="btn secondary" aria-label={`Reset mandate ${m.name}`} onClick={() => onReset(m.id)}>Reset</button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      </div>
    </div>
  );
}

function Keys({
  keys,
  freshKey,
  copied,
  onCopy,
  onCreate,
  onRevoke,
}: {
  keys: ApiKey[];
  freshKey: string | null;
  copied: string | null;
  onCopy: (label: string, value: string) => void;
  onCreate: (name: string) => void;
  onRevoke: (id: string) => void;
}) {
  const [name, setName] = useState("CI key");
  return (
    <div className="split">
      <div className="card">
        <h3>Create a developer API key</h3>
        <label htmlFor="key-name">Name<input id="key-name" aria-label="API key name" value={name} onChange={(e) => setName(e.target.value)} /></label>
        <div className="row" style={{ marginTop: 12 }}>
          <button type="button" className="btn" aria-label="Create key" onClick={() => onCreate(name)}>Create key</button>
        </div>
        {freshKey && (
          <div style={{ marginTop: 14 }}>
            <p className="tiny">Copy now — this secret is shown once in this session.</p>
            <div className="secret">{freshKey}</div>
            <button type="button" className="btn secondary" style={{ marginTop: 8 }} aria-label="Copy API key" onClick={() => onCopy("key", freshKey)}>
              {copied === "key" ? "Copied" : "Copy key"}
            </button>
          </div>
        )}
      </div>
      <div className="card">
        <h3>Keys</h3>
        <div className="table-wrap">
        <table className="stack-table">
          <thead><tr><th>Name</th><th>Prefix</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id}>
                <td>{k.name}</td>
                <td className="tiny">{k.prefix}</td>
                <td><span className={`status ${k.status}`}>{k.status}</span></td>
                <td>{k.status === "active" && <button type="button" className="btn danger" aria-label={`Revoke key ${k.name}`} onClick={() => onRevoke(k.id)}>Revoke</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      </div>
    </div>
  );
}

function Stream({ events, holds, ledgerOk }: { events: FeedEvent[]; holds: Hold[]; ledgerOk: boolean }) {
  return (
    <div className="split">
      <div className="card">
        <h3>Real-time enforcement stream · /ws/feed</h3>
        <p className={`pill ${ledgerOk ? "ok" : "bad"}`} style={{ marginBottom: 12 }}>
          <span className="dot" />
          {ledgerOk ? "Verify hash chain: intact" : "Verify hash chain: tamper detected"}
        </p>
        <div className="feed" aria-live="polite" aria-relevant="additions">
          {events.length === 0 && <p className="tiny">Waiting for holds, settlements, denials, and breaker trips…</p>}
          {events.map((event, i) => (
            <article className="event" key={`${event.ts}-${i}`}>
              <header>
                <strong>{String(event.type)}</strong>
                <span className="tiny">{String(event.ts || "")}</span>
              </header>
              <div className="reason">
                {String(event.reason || event.venue || event.hold_id || event.mandate_id || "")}
                {event.estimated_usd ? ` · $${String(event.estimated_usd)}` : ""}
                {event.settled_usd ? ` · settled $${String(event.settled_usd)}` : ""}
              </div>
            </article>
          ))}
        </div>
      </div>
      <div className="card">
        <h3>Hold ledger</h3>
        <HoldTable holds={holds} />
      </div>
    </div>
  );
}

function Stress({
  busy,
  output,
  onRun,
}: {
  busy: string | null;
  output: Record<string, unknown> | null;
  onRun: (kind: "runaway" | "race") => void;
}) {
  return (
    <div className="grid">
      <div className="stress">
        <div className="card">
          <div className="live-label">LIVE API TEST</div>
          <h3>3 AM Runaway Agent Loop</h3>
          <p>
            Fires identical tool/args hashes against a real mandate. The two-strike duplicate-call
            breaker trips on the third identical call and subsequent authorizations deny.
          </p>
          <button type="button" className="btn" aria-label="Run runaway loop" disabled={!!busy} onClick={() => onRun("runaway")}>
            {busy === "runaway" ? "Running live…" : "Run runaway loop"}
          </button>
        </div>
        <div className="card">
          <div className="live-label">LIVE API TEST</div>
          <h3>20 Concurrent Race-Condition Calls</h3>
          <p>
            Twenty parallel $0.10 reservations against a $1.00 per-task cap. Atomic pending_usd
            reservation lets exactly ten through and blocks the rest.
          </p>
          <button type="button" className="btn" aria-label="Run 20-way race" disabled={!!busy} onClick={() => onRun("race")}>
            {busy === "race" ? "Running live…" : "Run 20-way race"}
          </button>
        </div>
      </div>
      {output && (
        <div className="card">
          <h3>{String(output.label || "Live result")}</h3>
          {output.kind === "race" && (
            <p className="oktext">
              Allowed {String(output.allowed)} · denied {String(output.denied)} · reserved ${String(output.reserved_usd)} of ${String(output.task_cap_usd)} task cap
            </p>
          )}
          {output.kind === "runaway" && (
            <p className="oktext">
              Mandate status {(output.mandate as { status?: string } | undefined)?.status || "unknown"} after identical-call loop
            </p>
          )}
          <pre>{JSON.stringify(output, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}

function Quickstart({
  apiKey,
  mandateId,
  copied,
  onCopy,
}: {
  apiKey: string;
  mandateId: string;
  copied: string | null;
  onCopy: (label: string, value: string) => void;
}) {
  const snippets = useMemo(
    () => ({
      python: `from mandaterail import wrap_openai\nclient = wrap_openai(OpenAI(), api_key="${apiKey}", mandate_id="${mandateId}")`,
      typescript: `import { createGuardedFetch } from "mandaterail";\nconst fetch = createGuardedFetch({ apiKey: "${apiKey}", mandateId: "${mandateId}" });`,
      mcp: `from mandaterail import wrap_mcp_tool\nrefund = wrap_mcp_tool(stripe_refund, "${mandateId}", api_key="${apiKey}", tool_name="stripe.refund")`,
      stripe: `# Stripe Issuing real-time auth webhook\n# POST /v1/webhooks/stripe-issuing\n# Bind card ic_... to mandate ${mandateId}\n# Set STRIPE_ISSUING_WEBHOOK_SECRET and point Stripe at this rail.`,
    }),
    [apiKey, mandateId],
  );

  return (
    <div className="grid">
      {Object.entries(snippets).map(([key, value]) => (
        <div className="card" key={key}>
          <div className="snippet-head">
            <h3>{key === "stripe" ? "Stripe Issuing webhook" : `${key} · 2-line quickstart`}</h3>
            <button type="button" className="btn secondary" aria-label={`Copy ${key} quickstart`} onClick={() => onCopy(key, value)}>
              {copied === key ? "Copied" : "Copy"}
            </button>
          </div>
          <pre className="snippet">{value}</pre>
        </div>
      ))}
    </div>
  );
}

function HoldTable({ holds }: { holds: Hold[] }) {
  if (holds.length === 0) return <p className="tiny">No holds yet.</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Hold</th><th>Venue</th><th>USD</th><th>Status</th></tr></thead>
        <tbody>
          {holds.map((h) => (
            <tr key={h.id}>
              <td className="tiny">{h.id.slice(0, 14)}</td>
              <td className="tiny">{h.venue}</td>
              <td className="tiny">${h.settled_usd ?? h.estimated_usd}</td>
              <td><span className={`status ${h.status}`}>{h.reason}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
