import { useState, type FormEvent } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  Check,
  CheckCheck,
  CircleAlert,
  ClipboardCheck,
  Cpu,
  ListTree,
  Plus,
  Sparkles,
  Timer,
} from "lucide-react";
import {
  canWrite,
  money,
  navigate,
  number,
  request,
  short,
  time,
  usePages,
  useResource,
  type Agent,
  type ModelOption,
  type Run,
  type Session,
  type Tool,
  type Usage,
} from "./api";
import { BudgetLine, BudgetPanel } from "./Budget";
import { RunVolumeChart, TrendColumns, fillDays, type DayVolume } from "./charts";
import { Heading, More, Panel, ResultState, RunTable, Status, Table } from "./ui";

interface Counts {
  total: number;
  succeeded: number;
  failed: number;
  running: number;
  queued: number;
  healthy_workers: number;
  pending_approvals: number;
}
interface Worker {
  id: string;
  status: string;
  heartbeat_at: string;
  active_runs: string[];
  open_attempts: number;
  last_error: string | null;
  last_error_at: string | null;
}
interface AnalyticsData {
  since: string;
  days: (DayVolume & { finished: number; duration: number | null })[];
  models: {
    model: string;
    provider: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    unresolved: number;
  }[];
  agents: { id: string; name: string; estimated_cost: number; unpriced: number }[];
  tools: { name: string; steps: number; dispatches: number; failures: number }[];
}

function GettingStarted({ s, total }: { s: Session; total: number }) {
  const tools = usePages<Tool>(s, "/tools", 30000),
    agents = usePages<Agent>(s, "/agents", 30000);
  if (!tools.data || !agents.data) return null;
  const steps = [
    { label: "Install a tool", done: tools.data.pages[0].items.some((t) => t.enabled), href: "/tools" },
    { label: "Create an agent and publish a version", done: agents.data.pages[0].items.length > 0, href: "/agents" },
    { label: "Start a run", done: total > 0, href: "/agents" },
  ];
  if (steps.every((step) => step.done)) return null;
  return (
    <section className="panel getting-started" aria-label="Getting started">
      <div className="panel-head">
        <h2>Get started</h2>
        <span className="muted">
          {steps.filter((step) => step.done).length} of {steps.length} done
        </span>
      </div>
      <ol>
        {steps.map((step, i) => (
          <li key={step.label} className={step.done ? "done" : ""}>
            <span className="step-mark">{step.done ? <Check size={14} /> : i + 1}</span>
            {step.done ? (
              <span>{step.label}</span>
            ) : (
              <a href={step.href}>
                {step.label} <ArrowRight size={14} />
              </a>
            )}
          </li>
        ))}
      </ol>
      <p className="panel-note">
        Or run <code>python scripts/demo.py</code> on the AgentOS host to create sample tools, agents and runs.
      </p>
    </section>
  );
}

function WeekTile({ s }: { s: Session }) {
  const q = useResource<AnalyticsData>(s, "/analytics?days=14", 30000);
  if (!q.data) return <article className="metric metric-hero" aria-busy="true" />;
  const values = fillDays(q.data.since, q.data.days).map((d) => d.runs);
  const current = values.slice(-7).reduce((a, b) => a + b, 0),
    previous = values.slice(-14, -7).reduce((a, b) => a + b, 0);
  const delta = current - previous;
  return (
    <article className="metric metric-hero">
      <div>
        <span>Runs, last 7 days</span>
        <ListTree size={18} />
      </div>
      <strong>{number(current)}</strong>
      <small className="muted">
        {delta === 0 ? "Same as" : (delta > 0 ? "+" : "−") + number(Math.abs(delta)) + " vs"} the previous 7
        days
      </small>
      <TrendColumns values={values} current={7} label="Runs per day over the last 14 UTC days" />
    </article>
  );
}

function SuccessTile({ s }: { s: Session }) {
  const q = useResource<AnalyticsData>(s, "/analytics?days=7", 30000);
  const finished = q.data?.days.reduce((n, d) => n + Number(d.finished), 0) ?? 0,
    succeeded = q.data?.days.reduce((n, d) => n + Number(d.succeeded), 0) ?? 0;
  return (
    <article className="metric">
      <div>
        <span>Success rate, last 7 days</span>
        <CheckCheck size={18} />
      </div>
      <strong>{finished ? Math.round((100 * succeeded) / finished) + "%" : "—"}</strong>
      <small className="muted">
        {finished ? `${number(succeeded)} of ${number(finished)} finished runs` : "No finished runs yet"}
      </small>
    </article>
  );
}

function greeting(hour = new Date().getHours()) {
  return hour < 5 ? "Working late" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
}

/** A request typed here opens the Ask page, which sends it to the router. */
function QuickAsk() {
  const [text, setText] = useState("");
  function submit(e: FormEvent) {
    e.preventDefault();
    if (text.trim()) navigate("/ask?prompt=" + encodeURIComponent(text.trim()));
  }
  return (
    <form className="quick-ask" onSubmit={submit} role="search" aria-label="Ask AgentOS">
      <Sparkles size={18} />
      <input
        aria-label="What do you need?"
        placeholder="Describe what you need, such as: What's the weather in Tokyo right now?"
        value={text}
        maxLength={8000}
        onChange={(e) => setText(e.target.value)}
      />
      <button className="primary" disabled={!text.trim()}>
        Ask
      </button>
    </form>
  );
}

export function Overview({ session: s }: { session: Session }) {
  const counts = useResource<Counts>(s, "/overview"),
    usage = useResource<Usage>(s, "/usage"),
    models = useResource<{ items: ModelOption[] }>(s, "/models", 15000),
    recent = useResource<{ items: Run[] }>(s, "/runs?limit=6");
  const c = counts.data;
  const remote = models.data?.items.filter((m) => m.provider === "openai-compatible") ?? [];
  const local = models.data?.items.find((m) => m.provider === "mock");
  return (
    <>
      <section className="overview-hero" aria-labelledby="overview-title">
        <div>
          <h1 id="overview-title">Overview</h1>
          <p>
            {greeting()}. Here is what is happening in <strong>{s.workspace.slug}</strong>, where you are{" "}
            {/^[aeiou]/i.test(s.workspace.role) ? "an" : "a"} {s.workspace.role}.
          </p>
        </div>
        <div className="heading-actions">
          <a className="refresh" href="/runs">
            <ListTree size={15} /> Explore runs
          </a>
          {canWrite(s) && (
            <a className="primary" href="/agents">
              <Plus size={16} /> New agent
            </a>
          )}
        </div>
        {canWrite(s) && <QuickAsk />}
      </section>
      {c && canWrite(s) && <GettingStarted s={s} total={c.total} />}
      <ResultState query={counts} />
      {c && (
        <div className="metrics">
          <WeekTile s={s} />
          <SuccessTile s={s} />
          <article className="metric">
            <div>
              <span>Active now</span>
              <Activity size={18} />
            </div>
            <strong>{number(c.running + c.queued)}</strong>
            <small className="muted">
              {number(c.running)} running · {number(c.queued)} queued
            </small>
          </article>
          <article className={"metric" + (c.pending_approvals ? " metric-attention" : "")}>
            <div>
              <span>Pending approvals</span>
              <ClipboardCheck size={18} />
            </div>
            <strong>{number(c.pending_approvals)}</strong>
            <small>
              {c.pending_approvals ? (
                <a href="/approvals">Review in the inbox</a>
              ) : (
                <span className="muted">Nothing waiting</span>
              )}
            </small>
          </article>
        </div>
      )}
      <div className="overview-pair">
        <Panel title="Capacity" action={<Cpu size={18} />}>
          <ResultState query={models} />
          {c && (
            <dl className="readings">
              <dt>Healthy workers</dt>
              <dd>{number(local?.workers ?? c.healthy_workers)}</dd>
              <dt>Execution slots</dt>
              <dd>{number(local?.slots ?? 0)}</dd>
              <dt>Tenant concurrency limit</dt>
              <dd>{number(s.workspace.concurrency_limit)}</dd>
              <dt>Real models served</dt>
              <dd>{remote.length ? remote.map((m) => m.model).join(", ") : "None"}</dd>
            </dl>
          )}
        </Panel>
        <Panel title="Model usage" action={<a href="/analytics">View analytics</a>}>
          <BudgetLine s={s} />
          <ResultState query={usage} />
          {usage.data && (
            <>
              <dl className="readings">
                <dt>Reported input tokens</dt>
                <dd>{number(usage.data.input_tokens)}</dd>
                <dt>Reported output tokens</dt>
                <dd>{number(usage.data.output_tokens)}</dd>
                <dt>Priced usage</dt>
                <dd>{money(usage.data.estimated_cost_usd)}</dd>
              </dl>
              {usage.data.unpriced + usage.data.unknown + usage.data.reserved > 0 && (
                <p className="panel-note">
                  {usage.data.unpriced} unpriced · {usage.data.unknown} unknown · {usage.data.reserved}{" "}
                  outstanding
                </p>
              )}
            </>
          )}
        </Panel>
      </div>
      <Panel title="Recent runs" action={<a href="/runs">View all runs</a>}>
        <ResultState query={recent} />
        {recent.data && <RunTable runs={recent.data.items} />}
      </Panel>
    </>
  );
}

export function Workers({ session: s }: { session: Session }) {
  const q = usePages<Worker>(s, "/workers");
  return (
    <>
      <Heading
        title="Workers"
        description={
          <>
            Worker sessions that have run work for this workspace. At most {s.workspace.concurrency_limit} of its runs
            execute at once.
          </>
        }
      />
      <Panel title="Worker sessions">
        <ResultState query={q} />
        {q.data && (
          <Table
            headers={["Worker", "State", "Last heartbeat", "Active executions", "Latest error"]}
            empty="No worker has handled a run for this tenant."
            rows={q.data.pages
              .flatMap((p) => p.items)
              .map((w) => ({
                key: w.id,
                cells: [
                  <code title={w.id}>{short(w.id)}</code>,
                  <Status value={w.status} />,
                  time(w.heartbeat_at),
                  w.active_runs.length
                    ? w.active_runs.map((id) => (
                        <a className="inline-run" key={id} href={"/runs/" + id}>
                          {short(id)}
                        </a>
                      ))
                    : "0",
                  w.last_error ? (
                    <span>
                      {w.last_error}
                      <small>{w.last_error_at && time(w.last_error_at)}</small>
                    </span>
                  ) : (
                    "—"
                  ),
                ],
              }))}
          />
        )}
        <More query={q} />
      </Panel>
    </>
  );
}

export function Analytics({ session: s }: { session: Session }) {
  const [period, setPeriod] = useState(7);
  const q = useQuery({
      queryKey: [s.key, "/analytics", period],
      queryFn: ({ signal }) => request<AnalyticsData>(s, "/analytics?days=" + period, { signal }),
      placeholderData: keepPreviousData,
      refetchInterval: 10000,
      retry: false,
    }),
    d = q.data;
  const finished = d?.days.reduce((n, r) => n + r.finished, 0) ?? 0,
    failed = d?.days.reduce((n, r) => n + r.failures, 0) ?? 0;
  const duration = d?.days.reduce((n, r) => n + (r.duration ?? 0) * r.finished, 0) ?? 0;
  const max = Math.max(1, ...(d?.days.map((r) => r.runs) ?? []));
  return (
    <>
      <Heading
        title="Usage & analytics"
        description="Spending against the monthly budget, run outcomes, and usage by model, agent and tool."
      />
      <BudgetPanel s={s} />
      {/* The period scopes everything below it. The budget above always covers the current UTC month. */}
      <div className="filter-row">
        <label className="inline-label">
          Period
          <select value={period} onChange={(e) => setPeriod(Number(e.target.value))}>
            {[7, 30, 90].map((n) => (
              <option key={n} value={n}>
                Last {n} UTC days
              </option>
            ))}
          </select>
        </label>
      </div>
      <ResultState query={q} />
      {d && (
        <>
          <div className="metrics analytics-metrics">
            <article className="metric">
              <div>
                Finished runs
                <CheckCheck size={18} />
              </div>
              <strong>{number(finished)}</strong>
            </article>
            <article className="metric">
              <div>
                Failure rate
                <CircleAlert size={18} />
              </div>
              <strong>{finished ? ((100 * failed) / finished).toFixed(1) + "%" : "—"}</strong>
            </article>
            <article className="metric">
              <div>
                Mean duration
                <Timer size={18} />
              </div>
              <strong>{finished ? (duration / finished).toFixed(1) + " s" : "—"}</strong>
            </article>
          </div>
          <Panel title="Runs per day by outcome" action={<span className="muted">UTC days</span>}>
            <div className={q.isPlaceholderData ? "refetching" : undefined}>
              <RunVolumeChart days={fillDays(d.since, d.days)} />
            </div>
          </Panel>
          <Panel title="Tokens by model">
            <Table
              headers={["Model", "Provider", "Calls", "Input", "Output", "Unresolved"]}
              empty="No model calls in this period."
              rows={d.models.map((r) => ({
                key: r.provider + "/" + r.model,
                cells: [
                  r.model,
                  r.provider,
                  r.calls,
                  number(r.input_tokens),
                  number(r.output_tokens),
                  r.unresolved,
                ],
              }))}
            />
          </Panel>
          <div className="overview-pair">
            <Panel title="Cost by agent">
              <Table
                headers={["Agent", "Priced usage", "Unpriced calls"]}
                empty="No agent usage in this period."
                rows={d.agents.map((r) => ({
                  key: r.id,
                  cells: [<a href={"/agents/" + r.id}>{r.name}</a>, money(r.estimated_cost), r.unpriced],
                }))}
              />
            </Panel>
            <Panel title="Tool usage">
              <Table
                headers={["Tool", "Steps", "Dispatches", "Failed"]}
                empty="No tool activity in this period."
                rows={d.tools.map((r) => ({
                  key: r.name,
                  cells: [r.name, r.steps, r.dispatches, r.failures],
                }))}
              />
            </Panel>
          </div>
          <p className="panel-note">
            Failure rate includes failed and timed-out runs among finished executions submitted in the
            selected period.
          </p>
        </>
      )}
    </>
  );
}
