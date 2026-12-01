import { useRef, useState, type FormEvent } from "react";
import { CalendarClock, Check, CircleAlert, Globe, Play, Plug, Plus, ShieldAlert, Signpost, Wrench } from "lucide-react";
import {
  canWrite,
  latestTools,
  navigate,
  request,
  short,
  time,
  usePages,
  useResource,
  type Agent,
  type ModelOption,
  type RoutingAgent,
  type Run,
  type Session,
  type Tool,
  type ToolDefinition,
  type Version,
} from "./api";
import { PROVIDERS, ROUTING_PROBLEMS, inputExamples, type Provider } from "./guides";
import { Breakable, Heading, More, Panel, ResultState, Status, Table, useAction } from "./ui";

export function Agents({ session: s }: { session: Session }) {
  const q = usePages<Agent>(s, "/agents"),
    [creating, setCreating] = useState(false),
    action = useAction();
  function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    void action.perform(async () => {
      const agent = await request<Agent>(s, "/agents", {
        method: "POST",
        body: JSON.stringify(Object.fromEntries(data)),
      });
      // A new agent has no runnable configuration yet. Open its first version straight away.
      navigate("/agents/" + agent.id + "?setup=1");
    });
  }
  const agents = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <Heading
        title="Agents"
        description="An agent is a name and a purpose. Its versions pin the instructions, model, limits and tools a run
          uses; publish one to run it."
      >
        {canWrite(s) && (
          <button className="primary" onClick={() => setCreating(!creating)}>
            <Plus size={16} />
            Create agent
          </button>
        )}
      </Heading>
      {creating && (
        <Panel title="New agent">
          <form className="editor" onSubmit={create}>
            <label>
              Name
              <input name="name" maxLength={128} required autoFocus />
            </label>
            <label>
              Description
              <textarea
                name="description"
                maxLength={4096}
                placeholder="Answers weather questions for any city, now and for the next days."
              />
            </label>
            <p className="hint">
              The router reads the description to decide which agent answers a request on the Ask page. Next you
              choose its instructions, model, limits and tools in a version.
            </p>
            {action.error}
            <button className="primary" disabled={action.busy}>
              Save agent
            </button>
          </form>
        </Panel>
      )}
      <Panel title="Agent registry">
        <ResultState query={q} />
        {q.data && (
          <Table
            headers={["Agent", "Description", "Routing", "Registered"]}
            empty={
              canWrite(s)
                ? "No agents yet. Choose Create agent to register your first one."
                : "No agents are registered in this workspace."
            }
            rows={agents.map((a) => ({
              key: a.id,
              cells: [
                <a href={"/agents/" + a.id}>{a.name}</a>,
                a.description || "—",
                a.routable ? "On" : "Off",
                time(a.created_at),
              ],
            }))}
          />
        )}
        <More query={q} />
      </Panel>
    </>
  );
}

function useModels(s: Session) {
  return useResource<{ items: ModelOption[] }>(s, "/models", 15000);
}

function Availability({ option, model }: { option?: ModelOption; model: string }) {
  if (!model) return null;
  if (option && option.workers > 0)
    return (
      <span className="availability ok">
        <Check size={14} /> {option.workers} healthy {option.workers === 1 ? "worker" : "workers"} ·{" "}
        {option.slots} slots
      </span>
    );
  return (
    <span className="availability warn">
      <CircleAlert size={14} /> No healthy worker serves this model yet. Runs wait in the queue until a worker
      starts with AGENTOS_REMOTE_MODEL={model}.
    </span>
  );
}

function ToolChoice({ tool }: { tool: Tool }) {
  const d = tool.definition;
  return (
    <label className="tool-choice">
      <input type="checkbox" name="tools" value={tool.id} />
      <span>
        <strong>
          <span>
            <Breakable text={tool.name} />
          </span>{" "}
          <small>v{tool.version}</small>
          {d?.http && (
            <em className="badge tool" title={d.http.url}>
              <Globe size={12} /> {d.http.method}
            </em>
          )}
          {d?.mcp && (
            <em className="badge tool" title={d.mcp.url}>
              <Plug size={12} /> MCP
            </em>
          )}
          {d?.risk === "high" && (
            <em className="badge warn" title="A reviewer must approve each call in the Approvals inbox">
              <ShieldAlert size={12} /> Needs approval
            </em>
          )}
        </strong>
        {d?.description && <small>{d.description}</small>}
      </span>
    </label>
  );
}

function VersionForm({
  session: s,
  path,
  done,
  cancel,
}: {
  session: Session;
  path: string;
  done: () => void;
  cancel: () => void;
}) {
  const tools = usePages<Tool>(s, "/tools"),
    models = useModels(s),
    [provider, setProvider] = useState<Provider>("mock"),
    remote = models.data?.items.filter((m) => m.provider === "openai-compatible") ?? [],
    [model, setModel] = useState(""),
    action = useAction();
  const chosen = model || (provider === "openai-compatible" ? (remote[0]?.model ?? "") : "");
  // One version per name: a version may not grant two versions of one tool.
  const enabled = latestTools(tools.data?.pages.flatMap((p) => p.items).filter((t) => t.enabled) ?? []);
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const body = {
      instructions: f.get("instructions"),
      provider,
      model: PROVIDERS.find((p) => p.id === provider)!.model || String(f.get("model")).trim(),
      limits: {
        max_steps: Number(f.get("steps")),
        max_tokens: Number(f.get("tokens")),
        timeout_seconds: Number(f.get("timeout")),
        max_cost_usd: f.get("cost") ? Number(f.get("cost")) : null,
        max_tool_calls_per_turn: provider === "builtin" ? 1 : Number(f.get("per_turn") ?? 1),
      },
      tool_version_ids: provider === "builtin" ? [] : f.getAll("tools"),
    };
    void action.perform(async () => {
      await request(s, path, { method: "POST", body: JSON.stringify(body) });
      done();
    });
  }
  return (
    <Panel title="New version">
      <form className="editor" onSubmit={submit}>
        <label>
          Instructions
          <textarea
            name="instructions"
            required
            maxLength={32000}
            placeholder="You are a helpful assistant. Use the granted tools when they help, then answer concisely."
          />
        </label>
        <fieldset className="choice-group">
          <legend>Provider</legend>
          <div className="provider-grid">
            {PROVIDERS.map((p) => (
              <label key={p.id} className={"provider-card" + (provider === p.id ? " chosen" : "")}>
                <input
                  type="radio"
                  name="provider"
                  value={p.id}
                  checked={provider === p.id}
                  onChange={() => setProvider(p.id)}
                />
                <strong>{p.title}</strong>
                <small>{p.detail}</small>
              </label>
            ))}
          </div>
        </fieldset>
        {provider === "openai-compatible" && (
          <div className="field">
            <label htmlFor="model-name">Model name</label>
            <input
              id="model-name"
              name="model"
              required
              maxLength={128}
              list="served-models"
              aria-describedby="model-availability"
              value={chosen}
              onChange={(e) => setModel(e.target.value)}
              placeholder="llama3.2:3b"
            />
            <datalist id="served-models">
              {remote.map((m) => (
                <option key={m.model} value={m.model} />
              ))}
            </datalist>
            <div id="model-availability" aria-live="polite">
              <Availability option={remote.find((m) => m.model === chosen.trim())} model={chosen.trim()} />
            </div>
          </div>
        )}
        <div className="form-grid">
          {[
            ["Step limit", "steps", 1, 1000, 8],
            ["Token limit", "tokens", 1, 10000000, 20000],
            ["Timeout (seconds)", "timeout", 1, 604800, 300],
          ].map(([label, name, min, max, value]) => (
            <label key={name}>
              {label}
              <input type="number" name={String(name)} min={min} max={max} defaultValue={value} required />
            </label>
          ))}
          <label>
            Cost limit (USD, optional)
            <input type="number" name="cost" min="0.00000001" max="100000" step="any" />
          </label>
          {provider !== "builtin" && (
            <label>
              Tool calls per turn
              <input type="number" name="per_turn" min={1} max={8} defaultValue={1} required />
            </label>
          )}
        </div>
        {provider !== "builtin" && (
          <fieldset className="choice-group">
            <legend>Tool permissions</legend>
            <p className="hint">
              The model sees only the tools you grant and decides at each step which ones it needs. With more
              than one tool call per turn it can use several at once; each call still counts as one step.
            </p>
            <ResultState query={tools} />
            {tools.data &&
              (!enabled.length ? (
                <p className="hint">
                  <Wrench size={15} /> No tools are enabled in this workspace.{" "}
                  <a className="text-link" href="/tools">
                    Open Tools
                  </a>{" "}
                  to install one.
                </p>
              ) : (
                <div className="tool-grid">
                  {enabled.map((t) => (
                    <ToolChoice key={t.id} tool={t} />
                  ))}
                </div>
              ))}
            <More query={tools} />
          </fieldset>
        )}
        {action.error}
        <div className="actions">
          <button className="primary" disabled={action.busy}>
            Save draft version
          </button>
          <button type="button" className="refresh" onClick={cancel}>
            Cancel
          </button>
        </div>
      </form>
    </Panel>
  );
}

function VersionCard({
  v,
  s,
  path,
  tools,
  models,
  refresh,
}: {
  v: Version;
  s: Session;
  path: string;
  tools: Map<string, Tool>;
  models: ModelOption[] | undefined;
  refresh: () => void;
}) {
  const [runForm, showRun] = useState(false),
    [input, setInput] = useState("{}"),
    action = useAction(),
    submission = useRef({ body: "", key: "" });
  const granted = v.tool_version_ids.map((id) => tools.get(id)?.name ?? short(id));
  const definitions: Record<string, ToolDefinition | undefined> = Object.fromEntries(
    v.tool_version_ids.map((id) => [tools.get(id)?.name ?? id, tools.get(id)?.definition]),
  );
  const perTurn = v.limits.max_tool_calls_per_turn ?? 1;
  const examples = inputExamples(v.provider, granted, perTurn, definitions);
  const served = v.provider !== "openai-compatible" || models?.some((m) => m.model === v.model && m.workers > 0);
  function launch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const raw = String(new FormData(e.currentTarget).get("input"));
    void action.perform(async () => {
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch {
        throw new Error("Enter valid JSON for the run input.");
      }
      if (parsed === null || Array.isArray(parsed) || typeof parsed !== "object")
        throw new Error("Run input must be a JSON object.");
      const body = JSON.stringify({ agent_version_id: v.id, input: parsed });
      if (body !== submission.current.body) submission.current = { body, key: crypto.randomUUID() };
      const run = await request<Run>(s, "/runs", {
        method: "POST",
        headers: { "Idempotency-Key": submission.current.key },
        body,
      });
      navigate("/runs/" + run.id);
    });
  }
  function change(op: string) {
    void action.perform(async () => {
      await request(s, path + "/" + v.id + "/" + op, { method: "POST" });
      refresh();
    });
  }
  return (
    <article className="version">
      <div className="version-head">
        <strong>Version {v.number}</strong>
        <Status value={v.state} />
        <code title={v.id}>{short(v.id)}</code>
      </div>
      <p className="version-summary">
        <span className="badge">{v.provider}</span>
        <span className="badge">{v.model}</span>
        {perTurn > 1 && <span className="badge">up to {perTurn} tool calls per turn</span>}
        {granted.map((name) => (
          <span className="badge tool" key={name}>
            <Wrench size={12} />
            <span>
              <Breakable text={name} />
            </span>
          </span>
        ))}
      </p>
      {models && !served && (
        <p className="availability warn">
          <CircleAlert size={14} /> No healthy worker serves {v.model}. Runs stay queued until one does.
        </p>
      )}
      <details>
        <summary>Configuration and grants</summary>
        <dl className="facts">
          <dt>Instructions</dt>
          <dd className="preserve">{v.instructions}</dd>
          <dt>Execution limits</dt>
          <dd>
            {v.limits.max_steps} steps · {v.limits.max_tokens.toLocaleString()} tokens ·{" "}
            {v.limits.timeout_seconds}s{v.limits.max_cost_usd != null ? " · $" + v.limits.max_cost_usd : ""} ·{" "}
            {perTurn} tool {perTurn === 1 ? "call" : "calls"} per turn
          </dd>
          <dt>Tool grants</dt>
          <dd>
            {v.tool_version_ids.length
              ? v.tool_version_ids
                  .map((id) => {
                    const t = tools.get(id);
                    return t ? t.name + " v" + t.version + " (" + short(id) + ")" : "Unknown tool (" + short(id) + ")";
                  })
                  .join(", ")
              : "No grants"}
          </dd>
        </dl>
      </details>
      {canWrite(s) && (
        <div className="actions">
          {v.state === "DRAFT" && (
            <>
              <button className="primary" disabled={action.busy} onClick={() => change("publish")}>
                Publish version
              </button>
              <span className="hint">Publishing freezes this configuration so runs can use it.</span>
            </>
          )}
          {v.state === "PUBLISHED" && (
            <>
              <button className="primary" onClick={() => showRun(!runForm)}>
                <Play size={14} />
                Start run
              </button>
              <button className="refresh" disabled={action.busy} onClick={() => change("deactivate")}>
                Deactivate version
              </button>
            </>
          )}
        </div>
      )}
      {runForm && v.state === "PUBLISHED" && (
        <form className="editor run-editor" onSubmit={launch}>
          <div className="examples" aria-label="Example inputs">
            <span className="hint">Try:</span>
            {examples.map((x) => (
              <button
                type="button"
                className="chip"
                key={x.label}
                onClick={() => setInput(JSON.stringify(x.input, null, 2))}
              >
                {x.label}
              </button>
            ))}
          </div>
          <label>
            Run input (JSON)
            <textarea name="input" value={input} onChange={(e) => setInput(e.target.value)} required spellCheck={false} />
          </label>
          <button className="primary" disabled={action.busy}>
            Submit run
          </button>
        </form>
      )}
      {action.error}
    </article>
  );
}

/** What the router reads about the agent, and whether it may choose the agent at all. */
function RoutingSettings({ s, agent, refresh }: { s: Session; agent: Agent; refresh: () => void }) {
  const candidates = useResource<{ items: RoutingAgent[] }>(s, "/routes/candidates", 15000),
    me = candidates.data?.items.find((a) => a.agent_id === agent.id),
    [description, setDescription] = useState(agent.description),
    [routable, setRoutable] = useState(agent.routable),
    [saved, setSaved] = useState(false),
    action = useAction();
  const changed = description !== agent.description || routable !== agent.routable;
  function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    void action.perform(async () => {
      await request(s, "/agents/" + agent.id, { method: "PATCH", body: JSON.stringify({ description, routable }) });
      setSaved(true);
      refresh();
      void candidates.refetch();
    });
  }
  const status = !me ? null : me.eligible ? (
    <p className="availability ok">
      <Check size={14} /> The router can choose this agent for requests on the <a href="/ask">Ask</a> page.
    </p>
  ) : (
    <p className="availability warn">
      <CircleAlert size={14} /> The router cannot choose this agent now. {me.problem && ROUTING_PROBLEMS[me.problem]}
    </p>
  );
  return (
    <Panel title="Routing" action={<Signpost size={18} />}>
      {canWrite(s) ? (
        <form className="editor" onSubmit={save}>
          {status}
          <label>
            Description for the router
            <textarea
              value={description}
              maxLength={4096}
              placeholder="Say what this agent is for, such as: Answers weather questions for any city."
              onChange={(e) => {
                setDescription(e.target.value);
                setSaved(false);
              }}
            />
          </label>
          <p className="hint">The router also reads the newest published version's instructions and tools.</p>
          <label className="check-label">
            <input
              type="checkbox"
              checked={routable}
              onChange={(e) => {
                setRoutable(e.target.checked);
                setSaved(false);
              }}
            />
            Let the router choose this agent
          </label>
          {action.error}
          <div className="actions">
            <button className="primary" disabled={action.busy || !changed}>
              Save routing
            </button>
            {saved && !changed && (
              <span className="hint" role="status">
                Saved.
              </span>
            )}
          </div>
        </form>
      ) : (
        <div className="editor">
          {status}
          <p className="hint">Routing is {agent.routable ? "on" : "off"} for this agent.</p>
        </div>
      )}
    </Panel>
  );
}

function SetupSteps({ versions }: { versions: Version[] }) {
  const steps = [
    ["Create the agent", true],
    ["Save a version", versions.length > 0],
    ["Publish it", versions.some((v) => v.state === "PUBLISHED")],
    ["Start a run", false],
  ] as const;
  return (
    <ol className="setup-steps" aria-label="Setup progress">
      {steps.map(([label, done], i) => (
        <li key={label} className={done ? "done" : ""}>
          <span>{done ? <Check size={14} /> : i + 1}</span>
          {label}
        </li>
      ))}
    </ol>
  );
}

export function AgentDetail({ session: s, id }: { session: Session; id: string }) {
  const path = "/agents/" + id,
    q = useResource<Agent>(s, path),
    versions = usePages<Version>(s, path + "/versions"),
    tools = usePages<Tool>(s, "/tools"),
    models = useModels(s),
    [creating, setCreating] = useState(() => new URLSearchParams(location.search).has("setup"));
  const list = versions.data?.pages.flatMap((p) => p.items) ?? [];
  const toolMap = new Map((tools.data?.pages.flatMap((p) => p.items) ?? []).map((t) => [t.id, t]));
  const runnable = list.some((v) => v.state === "PUBLISHED");
  function close() {
    setCreating(false);
    if (location.search) history.replaceState(null, "", location.pathname);
  }
  function done() {
    close();
    void versions.refetch();
  }
  return (
    <>
      <a className="back" href="/agents">
        Agent registry
      </a>
      <Heading title={q.data?.name ?? "Agent configuration"}>
        {canWrite(s) && q.data && (
          <div className="heading-actions">
            {runnable && (
              <a className="refresh" href={"/schedules?agent=" + id}>
                <CalendarClock size={16} /> Schedule runs
              </a>
            )}
            <button className="primary" onClick={() => setCreating(true)}>
              <Plus size={16} />
              New version
            </button>
          </div>
        )}
      </Heading>
      <ResultState query={q} />
      {q.data && <p className="context-line">{q.data.description || q.data.id}</p>}
      {versions.data && !runnable && canWrite(s) && <SetupSteps versions={list} />}
      {creating && <VersionForm session={s} path={path + "/versions"} done={done} cancel={close} />}
      <Panel title="Version history">
        <ResultState query={versions} />
        {versions.data &&
          (!list.length ? (
            <div className="empty guide">
              <p>
                A version pins the instructions, model, limits and tools that a run uses. Save one, publish it, then
                start runs from it.
              </p>
              {canWrite(s) && !creating && (
                <button className="primary" onClick={() => setCreating(true)}>
                  <Plus size={16} /> Create the first version
                </button>
              )}
            </div>
          ) : (
            list.map((v) => (
              <VersionCard
                key={v.id}
                s={s}
                v={v}
                path={path + "/versions"}
                tools={toolMap}
                models={models.data?.items}
                refresh={() => void versions.refetch()}
              />
            ))
          ))}
        <More query={versions} />
      </Panel>
      {q.data && <RoutingSettings key={q.data.id} s={s} agent={q.data} refresh={() => void q.refetch()} />}
    </>
  );
}
