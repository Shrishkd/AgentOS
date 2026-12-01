import { useState, type FormEvent } from "react";
import {
  CircleAlert,
  Copy,
  KeyRound,
  Pause,
  Pencil,
  Play,
  Plus,
  RotateCw,
  Send,
  ShieldCheck,
  Trash2,
  Webhook as WebhookIcon,
} from "lucide-react";
import {
  isAdmin,
  request,
  short,
  time,
  useResource,
  usePages,
  type Session,
  type Webhook,
  type WebhookDelivery,
  type WebhookEvent,
  type WebhookHosts,
} from "./api";
import { explainFailure } from "./guides";
import { Heading, Json, More, Panel, ResultState, Table, useAction } from "./ui";

export const EVENT_LABELS: Record<WebhookEvent | "webhook.test", string> = {
  "run.succeeded": "Run succeeded",
  "run.failed": "Run failed",
  "run.cancelled": "Run cancelled",
  "run.timed_out": "Run timed out",
  "run.waiting_for_approval": "Waiting for approval",
  "budget.threshold_reached": "Budget alert reached",
  "budget.limit_reached": "Budget limit reached",
  "webhook.test": "Test event",
};
const ALL_EVENTS = Object.keys(EVENT_LABELS).filter((e) => e !== "webhook.test") as WebhookEvent[];
const EVENT_GROUPS = [
  { label: "Runs", events: ALL_EVENTS.filter((e) => e.startsWith("run.")) },
  { label: "Workspace budget", events: ALL_EVENTS.filter((e) => e.startsWith("budget.")) },
];
const hostOf = (url: string) => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

/** Create a webhook, or change one when `webhook` is given. Only changed fields are sent. */
function WebhookForm({
  s,
  hosts,
  webhook,
  done,
  cancel,
}: {
  s: Session;
  hosts: WebhookHosts;
  webhook?: Webhook;
  done: (saved: Webhook) => void;
  cancel: () => void;
}) {
  const [events, setEvents] = useState<WebhookEvent[]>(webhook?.events ?? ["run.succeeded", "run.failed"]),
    action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const body: Record<string, unknown> = {
      url: String(f.get("url")).trim(),
      description: String(f.get("description")).trim(),
      events: ALL_EVENTS.filter((event) => events.includes(event)),
      include_output: f.get("include_output") === "on",
    };
    if (webhook)
      for (const key of Object.keys(body))
        if (JSON.stringify(body[key]) === JSON.stringify(webhook[key as keyof Webhook])) delete body[key];
    void action.perform(async () => {
      if (webhook && !Object.keys(body).length) return cancel();
      const saved = await request<Webhook>(s, webhook ? "/webhooks/" + webhook.id : "/webhooks", {
        method: webhook ? "PATCH" : "POST",
        body: JSON.stringify(body),
      });
      done(saved);
    });
  }
  const suggestion = hosts.hosts[0]
    ? "https://" + hosts.hosts[0] + "/agentos"
    : hosts.local_hosts[0]
      ? "http://" + hosts.local_hosts[0] + ":8787/"
      : "https://hooks.example.com/agentos";
  return (
    <form
      className="editor http-form"
      onSubmit={submit}
      aria-label={webhook ? "Edit webhook" : "Add a webhook"}
      autoComplete="off"
    >
      <h3>{webhook ? "Edit webhook" : "Add a webhook"}</h3>
      <div className="form-grid">
        <label className="wide-field">
          Endpoint URL
          <input
            name="url"
            required
            maxLength={2048}
            spellCheck={false}
            defaultValue={webhook?.url}
            placeholder={suggestion}
          />
        </label>
        <label>
          Description
          <input name="description" maxLength={200} defaultValue={webhook?.description} placeholder="CI notifier" />
        </label>
      </div>
      <fieldset className="choice-group event-choice">
        <legend>Events</legend>
        {EVENT_GROUPS.map((group) => (
          <div className="event-group" role="group" aria-label={group.label} key={group.label}>
            <span className="event-group-label" aria-hidden="true">
              {group.label}
            </span>
            {group.events.map((event) => (
              <label className="check-label" key={event}>
                <input
                  type="checkbox"
                  checked={events.includes(event)}
                  onChange={(e) =>
                    setEvents(e.target.checked ? [...events, event] : events.filter((other) => other !== event))
                  }
                />
                {EVENT_LABELS[event]}
              </label>
            ))}
          </div>
        ))}
      </fieldset>
      <label className="check-label">
        <input type="checkbox" name="include_output" defaultChecked={webhook?.include_output} />
        Include the run's output in run.succeeded events
      </label>
      <p className="hint">
        Output can hold anything an agent produced and goes to the receiver as sent. Output over 16 KiB is left out and
        marked.
      </p>
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy || !events.length}>
          {webhook ? "Save changes" : "Add webhook"}
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** The signing secret appears once, after a webhook is created or its secret rotated. */
function SecretReveal({ webhook, close }: { webhook: Webhook; close: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="secret-reveal" role="region" aria-label="New signing secret">
      <p className="hint with-icon">
        <KeyRound size={15} />
        <span>
          Signing secret for <code>{hostOf(webhook.url)}</code>. Copy it now and give it to the receiver: AgentOS will
          not show it again.
        </span>
      </p>
      <div className="secret-value">
        <code aria-label="Signing secret">{webhook.secret}</code>
        <button
          className="refresh"
          onClick={() =>
            void navigator.clipboard?.writeText(webhook.secret ?? "").then(
              () => setCopied(true),
              () => setCopied(false),
            )
          }
        >
          <Copy size={15} /> {copied ? "Copied" : "Copy"}
        </button>
        <button className="primary" onClick={close}>
          Done
        </button>
      </div>
    </div>
  );
}

function deliveryResult(d: WebhookDelivery | NonNullable<Webhook["last_delivery"]>) {
  if (d.status === "delivered") return { tone: "succeeded", text: "Delivered" };
  if (d.status === "failed") return { tone: "failed", text: "Failed" };
  return d.attempts ? { tone: "retry_wait", text: "Retrying" } : { tone: "queued", text: "Queued" };
}

function DeliveryNote({ d }: { d: WebhookDelivery | NonNullable<Webhook["last_delivery"]> }) {
  const parts = [];
  if (d.response_status) parts.push("HTTP " + d.response_status);
  // HTTP 410 speaks for itself here; the webhook card explains what it changed.
  if (d.error && !["webhook_http_status", "receiver_gone"].includes(d.error))
    parts.push(explainFailure(d.error) ?? d.error);
  if (d.status === "pending" && d.attempts) parts.push("next attempt " + time(d.next_attempt_at));
  return parts.length ? <small>{parts.join(" · ")}</small> : null;
}

function Deliveries({ s, webhook }: { s: Session; webhook: Webhook }) {
  const [shown, setShown] = useState<WebhookDelivery | null>(null),
    action = useAction();
  const deliveries = usePages<WebhookDelivery>(s, "/webhooks/" + webhook.id + "/deliveries", webhook.pending ? 3000 : 15000);
  const items = deliveries.data?.pages.flatMap((p) => p.items) ?? [];
  function again(d: WebhookDelivery) {
    void action.perform(async () => {
      await request(s, `/webhooks/${webhook.id}/deliveries/${d.id}/retry`, { method: "POST" });
      void deliveries.refetch();
    });
  }
  function view(d: WebhookDelivery) {
    void action.perform(async () => {
      setShown(shown?.id === d.id ? null : await request<WebhookDelivery>(s, `/webhooks/${webhook.id}/deliveries/${d.id}`));
    });
  }
  return (
    <div className="deliveries" aria-label={"Deliveries to " + hostOf(webhook.url)} role="region">
      <ResultState query={deliveries} />
      {deliveries.data && (
        <Table
          headers={["Sent", "Event", "Run", "Result", "Attempts", ""]}
          empty="No deliveries yet. Send a test event or run an agent."
          rows={items.map((d) => {
            const result = deliveryResult(d);
            return {
              key: d.id,
              cells: [
                time(d.created_at),
                EVENT_LABELS[d.event] ?? d.event,
                d.run_id ? (
                  <a className="mono" href={"/runs/" + d.run_id} title={d.run_id}>
                    {short(d.run_id)}
                  </a>
                ) : (
                  "—"
                ),
                <span className="cell-stack">
                  <span className={"state state-" + result.tone}>{result.text}</span>
                  <DeliveryNote d={d} />
                </span>,
                d.attempts,
                <div className="secret-actions">
                  <button className="refresh" onClick={() => view(d)} aria-expanded={shown?.id === d.id}>
                    Body
                  </button>
                  <button
                    className="refresh"
                    disabled={d.status === "pending" || action.busy}
                    onClick={() => again(d)}
                    aria-label={"Send " + short(d.id) + " again"}
                  >
                    Send again
                  </button>
                </div>,
              ],
            };
          })}
        />
      )}
      {shown && (
        <div className="delivery-body">
          <p className="hint">
            Body of delivery <code>{shown.id}</code>, sent as <code>webhook-id</code> on every attempt.
          </p>
          {shown.body ? <Json value={JSON.parse(shown.body)} /> : <p className="hint">Not built yet.</p>}
        </div>
      )}
      <More query={deliveries} />
      {action.error}
    </div>
  );
}

function WebhookCard({
  s,
  webhook,
  hosts,
  revealed,
  refresh,
}: {
  s: Session;
  webhook: Webhook;
  hosts: WebhookHosts;
  revealed: (w: Webhook) => void;
  refresh: () => void;
}) {
  const [mode, setMode] = useState<"edit" | "rotate" | "delete" | null>(null),
    [open, setOpen] = useState(false),
    [stopOld, setStopOld] = useState(false),
    action = useAction();
  const name = webhook.description || hostOf(webhook.url);
  function act(path: string, method: string, body?: unknown, then?: (w: Webhook) => void) {
    void action.perform(async () => {
      const result = await request<Webhook>(s, "/webhooks/" + webhook.id + path, {
        method,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      setMode(null);
      then?.(result);
      refresh();
    });
  }
  const state = webhook.enabled ? "Active" : webhook.disabled_reason ? "Stopped by receiver" : "Paused";
  const last = webhook.last_delivery;
  return (
    <article className="mcp-server webhook" aria-labelledby={"webhook-" + webhook.id}>
      <div className="tool-card-head">
        <span className="tool-icon">
          <WebhookIcon size={18} />
        </span>
        <h3 id={"webhook-" + webhook.id}>{name}</h3>
        <span className={"state state-" + (webhook.enabled ? "enabled" : "disabled")}>{state}</span>
      </div>
      <p className="endpoint">
        <code>{webhook.url}</code>
      </p>
      <div className="version-summary">
        {webhook.events.map((event) => (
          <span className="badge" key={event}>
            {EVENT_LABELS[event]}
          </span>
        ))}
        {webhook.include_output && <span className="badge tool">Includes output</span>}
        {webhook.previous_secret_expires_at && (
          <span className="badge" title="Deliveries carry a signature for each secret until then.">
            Previous secret valid until {time(webhook.previous_secret_expires_at)}
          </span>
        )}
        {!webhook.secret_current && (
          <span className="badge warn" title="Sealed with an earlier key pair. Rotate the secret.">
            <CircleAlert size={12} /> Needs a new secret
          </span>
        )}
      </div>
      {webhook.disabled_reason === "receiver_gone" && (
        <p className="availability warn" role="alert">
          <CircleAlert size={14} /> {explainFailure("receiver_gone")}
        </p>
      )}
      <p className="hint last-delivery">
        {last ? (
          <>
            Last delivery {time(last.created_at)}, {EVENT_LABELS[last.event]}:{" "}
            <span className={"state state-" + deliveryResult(last).tone}>{deliveryResult(last).text}</span>
            <DeliveryNote d={last} />
          </>
        ) : (
          "No deliveries yet."
        )}
      </p>
      {mode === "edit" && (
        <WebhookForm
          s={s}
          hosts={hosts}
          webhook={webhook}
          done={() => {
            setMode(null);
            refresh();
          }}
          cancel={() => setMode(null)}
        />
      )}
      {mode === "rotate" && (
        <div className="confirm-delete" role="group" aria-label={"Rotate the secret of " + name}>
          <p>
            Issue a new signing secret? By default the current one keeps signing for 24 hours, so the receiver can switch
            without missing events.
          </p>
          <label className="check-label">
            <input type="checkbox" checked={stopOld} onChange={(e) => setStopOld(e.target.checked)} />
            Stop signing with the current secret now
          </label>
          <button
            className="refresh danger"
            disabled={action.busy}
            onClick={() => act("/rotate-secret", "POST", { keep_previous: !stopOld }, revealed)}
          >
            Rotate secret
          </button>
          <button className="refresh" onClick={() => setMode(null)}>
            Keep
          </button>
        </div>
      )}
      {mode === "delete" && (
        <div className="confirm-delete" role="group" aria-label={"Delete " + name}>
          <p>Delete this webhook? Deliveries stop, and its delivery history is removed.</p>
          <button
            className="refresh danger"
            disabled={action.busy}
            onClick={() =>
              void action.perform(async () => {
                await request(s, "/webhooks/" + webhook.id, { method: "DELETE" });
                refresh();
              })
            }
          >
            Delete
          </button>
          <button className="refresh" onClick={() => setMode(null)}>
            Keep
          </button>
        </div>
      )}
      {!mode && (
        <div className="actions webhook-actions">
          <button className="refresh" disabled={action.busy} onClick={() => act("/test", "POST", undefined, () => setOpen(true))}>
            <Send size={15} /> Send test event
          </button>
          <button className="refresh" disabled={action.busy} onClick={() => act("", "PATCH", { enabled: !webhook.enabled })}>
            {webhook.enabled ? <Pause size={15} /> : <Play size={15} />} {webhook.enabled ? "Pause" : "Resume"}
          </button>
          <button className="refresh" onClick={() => setMode("edit")}>
            <Pencil size={15} /> Edit
          </button>
          <button className="refresh" onClick={() => setMode("rotate")}>
            <RotateCw size={15} /> Rotate secret
          </button>
          <button className="refresh" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide deliveries" : "Deliveries"}
            {webhook.pending > 0 && <span className="nav-badge">{webhook.pending}</span>}
          </button>
          <button className="refresh icon-button" aria-label={"Delete " + name} onClick={() => setMode("delete")}>
            <Trash2 size={15} />
          </button>
        </div>
      )}
      {action.error}
      {open && <Deliveries s={s} webhook={webhook} />}
    </article>
  );
}

function HostsNote({ hosts }: { hosts: WebhookHosts }) {
  if (!hosts.hosts.length && !hosts.local_hosts.length)
    return (
      <p className="hint notice">
        This deployment allows no webhook hosts. The operator lists them in AGENTOS_WEBHOOK_HOSTS (public HTTPS
        receivers) or AGENTOS_WEBHOOK_LOCAL_HOSTS (receivers on the same network).
      </p>
    );
  return (
    <p className="hint">
      {hosts.hosts.length > 0 && (
        <>
          Public hosts (HTTPS on port 443):{" "}
          {hosts.hosts.map((h) => (
            <code key={h}>{h}</code>
          ))}
        </>
      )}
      {hosts.local_hosts.length > 0 && (
        <>
          Local hosts (HTTP or HTTPS, any port):{" "}
          {hosts.local_hosts.map((h) => (
            <code key={h}>{h}</code>
          ))}
        </>
      )}
    </p>
  );
}

function WebhookList({ s }: { s: Session }) {
  const hosts = useResource<WebhookHosts>(s, "/webhooks/hosts", false);
  const webhooks = usePages<Webhook>(s, "/webhooks");
  const [adding, setAdding] = useState(false),
    [secret, setSecret] = useState<Webhook | null>(null);
  const items = webhooks.data?.pages.flatMap((p) => p.items) ?? [];
  const refresh = () => void webhooks.refetch();
  const allowed = hosts.data && (hosts.data.hosts.length > 0 || hosts.data.local_hosts.length > 0);
  return (
    <Panel
      title="Notifications"
      action={
        !adding && (
          <button className="primary" onClick={() => setAdding(true)} disabled={!allowed}>
            <Plus size={15} /> Add webhook
          </button>
        )
      }
    >
      <div className="http-tools">
        <Intro />
        {hosts.data && <HostsNote hosts={hosts.data} />}
        <ResultState query={hosts} />
        {secret && <SecretReveal webhook={secret} close={() => setSecret(null)} key={secret.secret} />}
        {adding && hosts.data && (
          <WebhookForm
            s={s}
            hosts={hosts.data}
            done={(saved) => {
              setAdding(false);
              setSecret(saved);
              refresh();
            }}
            cancel={() => setAdding(false)}
          />
        )}
        <ResultState query={webhooks} />
        {webhooks.data && !items.length && !adding && (
          <p className="hint">
            No webhooks yet. Add one to hear about finished runs and budget alerts without polling.
          </p>
        )}
        <p className="hint">
          To try one on this machine, run <code>agentos listen</code>: it adds a temporary webhook and prints each
          verified delivery.
        </p>
      </div>
      {items.length > 0 && hosts.data && (
        <div className="mcp-servers">
          {items.map((webhook) => (
            <WebhookCard
              key={webhook.id}
              s={s}
              webhook={webhook}
              hosts={hosts.data}
              revealed={setSecret}
              refresh={refresh}
            />
          ))}
        </div>
      )}
      <More query={webhooks} />
    </Panel>
  );
}

function Intro() {
  return (
    <p className="hint with-icon">
      <ShieldCheck size={15} />
      <span>
        AgentOS sends a signed POST when a run finishes or waits for approval, and when spending reaches a budget
        alert. Signatures follow the Standard Webhooks format, so its libraries can verify them, and every retry keeps
        the same <code>webhook-id</code>.
      </span>
    </p>
  );
}

export function Webhooks({ session: s }: { session: Session }) {
  return (
    <>
      <Heading
        title="Webhooks"
        description="Signed HTTP notifications to your own systems when runs finish, wait for approval or reach a budget
          threshold."
      />
      {isAdmin(s) ? (
        <WebhookList s={s} />
      ) : (
        <Panel title="Notifications">
          <div className="http-tools">
            <Intro />
            <p className="hint">Only a tenant administrator can view and manage webhooks.</p>
          </div>
        </Panel>
      )}
    </>
  );
}
