import { useState, type FormEvent } from "react";
import { Clock, Globe, KeyRound, Plus, ShieldAlert, ShieldCheck, Trash2 } from "lucide-react";
import { request, type HttpAuth, type HttpParameter, type Session, type Tool, type ToolDefinition } from "./api";
import { Panel, useAction } from "./ui";

/** The inputs a tool accepts, from its JSON schema. */
export function Parameters({ name, schema }: { name: string; schema: ToolDefinition["input_schema"] }) {
  const properties = Object.entries(schema.properties ?? {});
  if (!properties.length) return null;
  const required = new Set(schema.required ?? []);
  return (
    <ul className="parameters" aria-label={name + " inputs"}>
      {properties.map(([key, spec]) => (
        <li key={key} title={spec.description}>
          <code>{key}</code>
          <small>
            {spec.type ?? "value"}
            {required.has(key) ? "" : " · optional"}
          </small>
        </li>
      ))}
    </ul>
  );
}

export function RiskBadge({ risk }: { risk: string }) {
  return risk === "high" ? (
    <span className="badge warn">
      <ShieldAlert size={12} /> Needs approval
    </span>
  ) : (
    <span className="badge">
      <ShieldCheck size={12} /> Runs automatically
    </span>
  );
}

/** One editable input row. Numbers and choices stay text until the form is saved. */
interface ParameterDraft {
  name: string;
  type: HttpParameter["type"];
  description: string;
  required: boolean;
  choices: string;
  minimum: string;
  maximum: string;
  /** Kept from the saved definition; the form does not edit it. */
  max_length?: number;
}

const blank = (): ParameterDraft => ({
  name: "",
  type: "string",
  description: "",
  required: true,
  choices: "",
  minimum: "",
  maximum: "",
});

function draft(p: HttpParameter): ParameterDraft {
  return {
    name: p.name,
    type: p.type,
    description: p.description,
    required: p.required,
    choices: (p.choices ?? []).join(", "),
    minimum: p.minimum == null ? "" : String(p.minimum),
    maximum: p.maximum == null ? "" : String(p.maximum),
    max_length: p.max_length,
  };
}

function parameter(p: ParameterDraft): Partial<HttpParameter> {
  const numeric = p.type === "integer" || p.type === "number";
  const choices = p.choices
    .split(",")
    .map((c) => c.trim())
    .filter(Boolean);
  return {
    name: p.name.trim(),
    type: p.type,
    description: p.description.trim(),
    required: p.required,
    ...(p.type === "string" && choices.length ? { choices } : {}),
    ...(p.type === "string" && p.max_length ? { max_length: p.max_length } : {}),
    ...(numeric && p.minimum.trim() ? { minimum: Number(p.minimum) } : {}),
    ...(numeric && p.maximum.trim() ? { maximum: Number(p.maximum) } : {}),
  };
}

const PLACEHOLDER = /\{([a-z][a-z0-9_]*)\}/g;

/** Where a secret goes, in words: "Bearer token from weather_key". */
export function authLabel(auth: HttpAuth) {
  const where = auth.type === "bearer" ? "Bearer token" : auth.type === "header" ? auth.name + " header" : "?" + auth.name;
  return where + " from " + auth.secret;
}

function host(url: string) {
  try {
    return new URL(url.replace(PLACEHOLDER, "x")).hostname;
  } catch {
    return "";
  }
}

export function HttpToolForm({
  s,
  hosts,
  secrets,
  base,
  done,
  cancel,
}: {
  s: Session;
  hosts: string[];
  secrets: string[];
  base?: Tool;
  done: () => void;
  cancel: () => void;
}) {
  const d = base?.definition,
    [method, setMethod] = useState<"GET" | "POST">(d?.http?.method ?? "GET"),
    [url, setUrl] = useState(d?.http?.url ?? (hosts[0] ? "https://" + hosts[0] + "/" : "https://")),
    [parameters, setParameters] = useState<ParameterDraft[]>(d?.http ? d.http.parameters.map(draft) : [blank()]),
    // A GET may ask for approval; every POST needs it, so the box is fixed on for POST.
    [approval, setApproval] = useState(d?.http?.method === "GET" && d.risk === "high"),
    [authType, setAuthType] = useState<HttpAuth["type"] | "none">(d?.http?.auth?.type ?? "none"),
    [authSecret, setAuthSecret] = useState(d?.http?.auth?.secret ?? secrets[0] ?? ""),
    [authName, setAuthName] = useState(d?.http?.auth?.name ?? ""),
    action = useAction();
  const placeholders = [...url.matchAll(PLACEHOLDER)].map((m) => m[1]);
  const missing = placeholders.filter((name) => !parameters.some((p) => p.name.trim() === name));
  const target = host(url);
  function change(i: number, patch: Partial<ParameterDraft>) {
    setParameters((all) => all.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  }
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const body = {
      name: base?.name ?? String(f.get("name")).trim(),
      description: String(f.get("description")).trim(),
      method,
      url: url.trim(),
      parameters: parameters.filter((p) => p.name.trim()).map(parameter),
      requires_approval: method === "POST" || approval,
      timeout_seconds: Number(f.get("timeout")),
      max_output_bytes: Number(f.get("output")) * 1024,
      ...(authType === "none"
        ? {}
        : { auth: { type: authType, secret: authSecret, ...(authType === "bearer" ? {} : { name: authName.trim() }) } }),
    };
    void action.perform(async () => {
      await request(s, "/tools/http", { method: "POST", body: JSON.stringify(body) });
      done();
    });
  }
  return (
    <form className="editor http-form" onSubmit={submit} aria-label="HTTP tool definition">
      <h3>{base ? "New version of " + base.name : "Define an HTTP tool"}</h3>
      <p className="hint">
        Saving creates a new version. Agent versions keep the tool version they were granted, so a change reaches an
        agent only after you grant the new version in a new agent version.
      </p>
      <div className="form-grid">
        {!base && (
          <label>
            Name
            <input
              name="name"
              required
              pattern="[a-z][a-z0-9_]{2,47}"
              title="3 to 48 lowercase letters, digits or underscores, starting with a letter"
              placeholder="weather_now"
            />
          </label>
        )}
        <fieldset className="choice-group">
          <legend>Method</legend>
          <div className="method-choice">
            {(["GET", "POST"] as const).map((m) => (
              <label key={m} className="check-label">
                <input type="radio" name="method" checked={method === m} onChange={() => setMethod(m)} />
                {m === "GET" ? "GET: read data" : "POST: send data"}
              </label>
            ))}
          </div>
        </fieldset>
      </div>
      <label>
        Description
        <textarea
          name="description"
          required
          maxLength={500}
          defaultValue={d?.description}
          placeholder="Current temperature and wind speed at a latitude and longitude."
        />
        <small className="hint">The model reads this to decide when the tool helps.</small>
      </label>
      <label>
        URL
        <input
          name="url"
          required
          maxLength={2048}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://api.example.com/v1/items/{item}"
          aria-describedby="url-help"
          spellCheck={false}
        />
      </label>
      <div id="url-help" className="url-help" aria-live="polite">
        <p className="hint">
          HTTPS only. Write {"{name}"} in the path for an input that goes there. Other inputs become query parameters
          for GET or a JSON body for POST.
        </p>
        {target && hosts.length > 0 && !hosts.includes(target) && (
          <p className="availability warn">
            {target} is not an allowed host. Allowed: {hosts.join(", ")}.
          </p>
        )}
        {missing.length > 0 && (
          <p className="availability warn">Add an input named {missing.join(", ")} for the URL path.</p>
        )}
      </div>
      <fieldset className="choice-group">
        <legend>Inputs</legend>
        {parameters.map((p, i) => (
          <div className="param-row" key={i} role="group" aria-label={"Input " + (i + 1)}>
            <label>
              Input name
              <input
                value={p.name}
                onChange={(e) => change(i, { name: e.target.value })}
                pattern="[a-z][a-z0-9_]{0,31}"
                title="Lowercase letters, digits or underscores, starting with a letter"
                placeholder="latitude"
              />
            </label>
            <label>
              Type
              <select value={p.type} onChange={(e) => change(i, { type: e.target.value as ParameterDraft["type"] })}>
                <option value="string">text</option>
                <option value="integer">whole number</option>
                <option value="number">number</option>
                <option value="boolean">true / false</option>
              </select>
            </label>
            <label className="wide">
              What it means
              <input
                value={p.description}
                maxLength={200}
                onChange={(e) => change(i, { description: e.target.value })}
                placeholder="Latitude in decimal degrees"
              />
            </label>
            {(p.type === "integer" || p.type === "number") && (
              <>
                <label>
                  Minimum
                  <input
                    type="number"
                    step="any"
                    value={p.minimum}
                    onChange={(e) => change(i, { minimum: e.target.value })}
                  />
                </label>
                <label>
                  Maximum
                  <input
                    type="number"
                    step="any"
                    value={p.maximum}
                    onChange={(e) => change(i, { maximum: e.target.value })}
                  />
                </label>
              </>
            )}
            {p.type === "string" && (
              <label>
                Choices (optional)
                <input
                  value={p.choices}
                  onChange={(e) => change(i, { choices: e.target.value })}
                  placeholder="celsius, fahrenheit"
                />
              </label>
            )}
            <div className="param-tail">
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={p.required}
                  onChange={(e) => change(i, { required: e.target.checked })}
                />
                Required
              </label>
              <button
                type="button"
                className="refresh icon-button"
                aria-label={"Remove input " + (p.name || i + 1)}
                onClick={() => setParameters((all) => all.filter((_, j) => j !== i))}
              >
                <Trash2 size={15} />
              </button>
            </div>
          </div>
        ))}
        <button
          type="button"
          className="refresh add-input"
          disabled={parameters.length >= 16}
          onClick={() => setParameters((all) => [...all, blank()])}
        >
          <Plus size={15} /> Add input
        </button>
      </fieldset>
      <fieldset className="choice-group">
        <legend>Authentication</legend>
        <div className="form-grid">
          <label>
            Send a secret
            <select value={authType} onChange={(e) => setAuthType(e.target.value as typeof authType)}>
              <option value="none">No authentication</option>
              <option value="bearer">Bearer token (Authorization header)</option>
              <option value="header">Custom header</option>
              <option value="query">Query parameter</option>
            </select>
          </label>
          {authType !== "none" && (
            <label>
              Secret
              <select required value={authSecret} onChange={(e) => setAuthSecret(e.target.value)}>
                {!secrets.includes(authSecret) && <option value={authSecret}>{authSecret || "Choose a secret"}</option>}
                {secrets.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {(authType === "header" || authType === "query") && (
            <label>
              {authType === "header" ? "Header name" : "Parameter name"}
              <input
                required
                value={authName}
                onChange={(e) => setAuthName(e.target.value)}
                pattern="[A-Za-z0-9_\-]{1,64}"
                placeholder={authType === "header" ? "X-Api-Key" : "appid"}
              />
            </label>
          )}
        </div>
        {authType !== "none" && !secrets.length && (
          <p className="availability warn">Add a secret under Workspace secrets first.</p>
        )}
        <p className="hint with-icon">
          <KeyRound size={15} />
          <span>The worker adds the secret when it sends the call. The model and reviewers never see it.</span>
        </p>
      </fieldset>
      <div className="form-grid">
        <label>
          Timeout (seconds)
          <input type="number" name="timeout" min={1} max={10} defaultValue={d?.timeout_seconds ?? 5} required />
        </label>
        <label>
          Output limit (KiB)
          <input
            type="number"
            name="output"
            min={1}
            max={64}
            defaultValue={Math.round((d?.max_output_bytes ?? 16384) / 1024)}
            required
          />
        </label>
        <label className="check-label">
          <input
            type="checkbox"
            checked={method === "POST" || approval}
            disabled={method === "POST"}
            onChange={(e) => setApproval(e.target.checked)}
          />
          Require approval for each call
        </label>
      </div>
      {method === "POST" && (
        <p className="hint notice">
          <ShieldAlert size={15} />
          <span>
            A reviewer approves every POST before it is sent, and AgentOS sends it at most once. If a worker stops
            mid-call, the run fails with tool_outcome_unknown instead of sending it again.
          </span>
        </p>
      )}
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy}>
          Save tool version
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export function HttpToolCard({
  versions,
  admin,
  s,
  refresh,
  edit,
}: {
  versions: Tool[];
  admin: boolean;
  s: Session;
  refresh: () => void;
  edit: (tool: Tool) => void;
}) {
  const action = useAction();
  const latest = versions[0],
    d = latest.definition!,
    http = d.http!;
  const state = latest.enabled ? "enabled" : "disabled";
  function toggle() {
    void action.perform(async () => {
      await request(s, "/tools/" + latest.id, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !latest.enabled }),
      });
      refresh();
    });
  }
  return (
    <article className="tool-card" aria-labelledby={"tool-" + latest.name}>
      <div className="tool-card-head">
        <span className="tool-icon">
          <Globe size={18} />
        </span>
        <h3 id={"tool-" + latest.name}>{latest.name}</h3>
        <span className={"state state-" + state}>{state}</span>
      </div>
      <p>{d.description}</p>
      <p className="endpoint">
        <span className="badge tool">{http.method}</span>
        <code>{http.url}</code>
      </p>
      <div className="version-summary">
        <span className="badge">
          v{latest.version}
          {versions.length > 1 && " · " + (versions.length - 1) + " older"}
        </span>
        <RiskBadge risk={d.risk} />
        {d.timeout_seconds != null && (
          <span className="badge">
            <Clock size={12} /> {d.timeout_seconds}s timeout
          </span>
        )}
        {http.auth && (
          <span className="badge tool" title="Sends a workspace secret">
            <KeyRound size={12} /> {authLabel(http.auth)}
          </span>
        )}
      </div>
      <Parameters name={latest.name} schema={d.input_schema} />
      {admin && (
        <div className="actions">
          <button className="refresh" disabled={action.busy} onClick={() => edit(latest)}>
            New version
          </button>
          <button className="refresh" disabled={action.busy} onClick={toggle}>
            {latest.enabled ? "Disable v" + latest.version : "Enable v" + latest.version}
          </button>
        </div>
      )}
      {action.error}
    </article>
  );
}

export function HttpTools({
  s,
  tools,
  hosts,
  secrets,
  admin,
  refresh,
}: {
  s: Session;
  tools: Tool[];
  hosts: string[] | undefined;
  secrets: string[];
  admin: boolean;
  refresh: () => void;
}) {
  const [editing, setEditing] = useState<Tool | "new" | null>(null);
  const byName = new Map<string, Tool[]>();
  for (const t of tools) byName.set(t.name, [...(byName.get(t.name) ?? []), t]);
  const groups = [...byName.values()].map((v) => v.sort((a, b) => b.version - a.version));
  return (
    <Panel
      title="Workspace HTTP tools"
      action={
        admin &&
        !editing && (
          <button className="primary" onClick={() => setEditing("new")} disabled={!hosts?.length}>
            <Plus size={15} /> Define HTTP tool
          </button>
        )
      }
    >
      <div className="http-tools">
        {hosts &&
          (hosts.length ? (
            <p className="hint">
              <Globe size={15} /> Allowed hosts: {hosts.map((h) => <code key={h}>{h}</code>)}
            </p>
          ) : (
            <p className="hint notice">
              This deployment allows no hosts, so HTTP tools cannot be defined. Set AGENTOS_TOOL_HOSTS on the API
              and worker, for example AGENTOS_TOOL_HOSTS=api.open-meteo.com.
            </p>
          ))}
        {editing && hosts && (
          <HttpToolForm
            s={s}
            hosts={hosts}
            secrets={secrets}
            base={editing === "new" ? undefined : editing}
            key={editing === "new" ? "new" : editing.id}
            done={() => {
              setEditing(null);
              refresh();
            }}
            cancel={() => setEditing(null)}
          />
        )}
        {!groups.length && !editing && (
          <p className="hint">
            No HTTP tools yet.{" "}
            {admin
              ? "Define one to let agents call a web service on an allowed host."
              : "A tenant administrator can define one."}
          </p>
        )}
      </div>
      {groups.length > 0 && (
        <div className="tool-cards">
          {groups.map((versions) => (
            <HttpToolCard
              key={versions[0].name}
              versions={versions}
              admin={admin}
              s={s}
              refresh={refresh}
              edit={(tool) => setEditing(tool)}
            />
          ))}
        </div>
      )}
    </Panel>
  );
}
