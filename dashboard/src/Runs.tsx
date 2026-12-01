import { useEffect, useState } from "react";
import { CircleAlert, CircleCheck, CirclePause, Clock3, Pause, Play, Search, ShieldAlert } from "lucide-react";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  TERMINAL,
  canWrite,
  money,
  request,
  short,
  states,
  time,
  usePages,
  useResource,
  type Route,
  type Run,
  type Session,
  type Usage,
} from "./api";
import { explainFailure } from "./guides";
import { Heading, Json, More, Panel, ResultState, RunTable, Status, Table, useAction } from "./ui";

export function Runs({ session: s }: { session: Session }) {
  const [term, setTerm] = useState(""),
    [search, setSearch] = useState(""),
    [status, setStatus] = useState("");
  const params = new URLSearchParams();
  if (search) params.set("search", search);
  if (status) params.set("status", status);
  const q = usePages<Run>(s, "/runs?" + params);
  return (
    <>
      <Heading title="Runs" description="Every execution in this workspace, newest first. Open one for its timeline." />
      <div className="filters">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setSearch(term.trim());
          }}
        >
          <label>
            <Search size={16} />
            <input
              aria-label="Run ID or agent name"
              placeholder="Run ID or agent name"
              value={term}
              maxLength={128}
              onChange={(e) => setTerm(e.target.value)}
            />
          </label>
          <button className="refresh">Search</button>
        </form>
        <label className="inline-label">
          State
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All states</option>
            {states.map((st) => (
              <option key={st}>{st}</option>
            ))}
          </select>
        </label>
      </div>
      <Panel title="Execution history">
        <ResultState query={q} />
        {q.data && <RunTable runs={q.data.pages.flatMap((p) => p.items)} />}
        <More query={q} />
      </Panel>
    </>
  );
}

interface EventRow {
  seq: number;
  kind: string;
  created_at: string;
  payload: Record<string, string>;
}
interface Diag {
  duration_seconds: number;
  retry_count: number;
  trace_id: string | null;
  last_attempt: { worker_id: string; number: number; outcome: string | null } | null;
  last_step: { ordinal: number; kind: string; status: string } | null;
}
interface Step {
  id: string;
  tool_name: string | null;
  ordinal: number;
  kind: string;
  status: string;
  result: unknown;
  error_code: string | null;
  dispatch_count: number;
  last_dispatch_error: string | null;
}
interface Checkpoint {
  id: string;
  ordinal: number;
  event_seq: number;
  next_action: string;
  created_at: string;
}
interface Invocation {
  id: string;
  model: string;
  status: string;
  input_tokens: number | null;
  output_tokens: number | null;
  estimated_cost: string | null;
  error_code: string | null;
  latency_ms: number | null;
}
interface Attempt {
  number: number;
  worker_id: string;
  started_at: string;
  ended_at: string | null;
  outcome: string | null;
}

function Timeline({ s, path }: { s: Session; path: string }) {
  const [events, setEvents] = useState<EventRow[]>([]),
    [message, setMessage] = useState("Connecting…"),
    [restart, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let cursor = 0;
    let timer: ReturnType<typeof setTimeout>;
    setEvents([]);
    async function read() {
      try {
        const r = await fetch("/v1/tenants/" + s.tenant + path + "/events", {
          signal: controller.signal,
          cache: "no-store",
          headers: {
            Authorization: "Bearer " + s.token,
            Accept: "text/event-stream",
            "Last-Event-ID": String(cursor),
          },
        });
        if (!r.ok) {
          setMessage("Stream unavailable (HTTP " + r.status + ").");
          return;
        }
        if (!r.body) throw new Error("No stream");
        setMessage("Live");
        const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = "",
          terminal = false;
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += value;
          let boundary;
          while ((boundary = buffer.indexOf("\n\n")) >= 0) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const line = frame.split("\n").find((l) => l.startsWith("data: "));
            if (!line) continue;
            const row: EventRow = JSON.parse(line.slice(6));
            if (row.seq <= cursor) continue;
            cursor = row.seq;
            terminal = ["SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"].includes(row.payload.status);
            setEvents((prev) => [...prev, row]);
          }
        }
        if (terminal) {
          setMessage("Complete");
          return;
        }
      } catch {
        if (controller.signal.aborted) return;
      }
      if (!controller.signal.aborted) {
        setMessage("Reconnecting…");
        timer = setTimeout(() => void read(), 2000);
      }
    }
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [s, path, restart]);
  return (
    <Panel title="Execution timeline" action={<span className="stream-state">{message}</span>}>
      {message.startsWith("Stream unavailable") && (
        <button className="refresh more" onClick={() => retry((n) => n + 1)}>
          Reconnect
        </button>
      )}
      {!events.length ? (
        <p className="empty">Waiting for execution events.</p>
      ) : (
        <ol className="timeline">
          {events.map((e) => (
            <li key={e.seq}>
              <span className="timeline-node" />
              <div>
                <strong>
                  {e.payload.status ? (
                    <Status value={e.payload.status} />
                  ) : e.kind === "run.checkpoint" ? (
                    "Checkpoint saved" + (e.payload.next_action ? " · next: " + e.payload.next_action : "")
                  ) : (
                    e.kind
                  )}
                </strong>
                <small>
                  {e.kind} · event {e.seq}
                </small>
                {e.kind !== "run.state" && (
                  <code>
                    {Object.entries(e.payload)
                      .map(([k, v]) => k + " = " + v)
                      .join(" · ")}
                  </code>
                )}
              </div>
              <time>{time(e.created_at)}</time>
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

const clip = (text: string, size = 90) => (text.length > size ? text.slice(0, size - 1) + "…" : text);

/** One readable line per step: the tool a model proposed, its final answer, or a tool's output. */
export function stepSummary(step: Pick<Step, "kind" | "result">): string {
  type Call = { name?: string; arguments?: Record<string, unknown> };
  const result = step.result as Call & { kind?: string; answer?: string; calls?: Call[] };
  const call = (c: Call) =>
    `${c.name}(${Object.entries(c.arguments ?? {})
      .map(([k, v]) => k + ": " + JSON.stringify(v))
      .join(", ")})`;
  if (step.kind === "model" && result?.kind === "tool") return clip("Calls " + call(result));
  if (step.kind === "model" && result?.kind === "tools")
    return clip(`Calls ${result.calls?.length} tools: ` + (result.calls ?? []).map(call).join(", "));
  if (step.kind === "model" && result?.kind === "final") return clip("Answer: " + result.answer);
  return clip(JSON.stringify(step.result));
}

function useBoundaries<T>(s: Session, path: string, after: string, seq: (r: T) => number) {
  return useInfiniteQuery({
    queryKey: [s.key, path],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      request<T[]>(s, path + "?limit=50&" + after + "=" + pageParam, { signal }),
    getNextPageParam: (last) => (last.length === 50 ? seq(last[last.length - 1]) : undefined),
    refetchInterval: 5000,
    retry: false,
  });
}
function Steps({ s, path }: { s: Session; path: string }) {
  const steps = useBoundaries<Step>(s, path + "/steps", "after", (r) => r.ordinal),
    cp = useBoundaries<Checkpoint>(s, path + "/checkpoints", "after_event", (r) => r.event_seq);
  return (
    <>
      <Panel title="Model and tool steps">
        <ResultState query={steps} />
        {steps.data && (
          <Table
            headers={["Step", "Kind", "State", "Dispatches", "Result or error"]}
            empty="No steps recorded."
            rows={steps.data.pages.flat().map((r) => ({
              key: r.id,
              cells: [
                r.ordinal,
                r.tool_name ? "Tool · " + r.tool_name : r.kind === "model" ? "Model" : r.kind,
                <Status value={r.status} />,
                r.dispatch_count,
                r.error_code ??
                  r.last_dispatch_error ??
                  (r.result != null ? (
                    <details className="step-result">
                      <summary>{stepSummary(r)}</summary>
                      <Json value={r.result} />
                    </details>
                  ) : (
                    "—"
                  )),
              ],
            }))}
          />
        )}
        <More query={steps} />
      </Panel>
      <Panel title="Checkpoints">
        <ResultState query={cp} />
        {cp.data && (
          <Table
            headers={["Event", "Step", "Continuation", "Saved"]}
            empty="No checkpoints recorded."
            rows={cp.data.pages.flat().map((r) => ({
              key: r.id,
              cells: [r.event_seq, r.ordinal, r.next_action, time(r.created_at)],
            }))}
          />
        )}
        <More query={cp} />
      </Panel>
    </>
  );
}
function Calls({ s, path }: { s: Session; path: string }) {
  const q = usePages<Invocation>(s, path + "/usage"),
    a = useResource<Attempt[]>(s, path + "/attempts");
  return (
    <>
      <Panel title="Worker attempts">
        <ResultState query={a} />
        {a.data && (
          <Table
            headers={["Attempt", "Worker", "Started", "Outcome"]}
            empty="No attempts recorded."
            rows={a.data.map((r) => ({
              key: String(r.number),
              cells: [
                r.number,
                <code title={r.worker_id}>{short(r.worker_id)}</code>,
                time(r.started_at),
                r.outcome ?? "In progress",
              ],
            }))}
          />
        )}
      </Panel>
      <Panel title="Model calls">
        <ResultState query={q} />
        {q.data && (
          <Table
            headers={["Model", "State", "Input / output", "USD estimate", "Latency", "Error"]}
            empty="No model invocations recorded."
            rows={q.data.pages
              .flatMap((p) => p.items)
              .map((r) => ({
                key: r.id,
                cells: [
                  r.model,
                  r.status,
                  (r.input_tokens ?? "—") + " / " + (r.output_tokens ?? "—"),
                  r.estimated_cost != null ? money(r.estimated_cost) : "—",
                  r.latency_ms != null ? r.latency_ms + " ms" : "—",
                  r.error_code ?? "—",
                ],
              }))}
          />
        )}
        <More query={q} />
      </Panel>
    </>
  );
}

// A running run pauses after its current step. A run waiting for a reviewer is already stopped.
const PAUSABLE = ["QUEUED", "RUNNING", "RETRY_WAIT"];

export function Outcome({ run, waited }: { run: Run; waited: number }) {
  const output = run.output as { answer?: unknown } | null;
  if (run.status === "SUCCEEDED")
    return (
      <section className="outcome good" aria-label="Run outcome">
        <CircleCheck size={22} />
        <div>
          <strong>Answer</strong>
          {output && typeof output.answer === "string" ? (
            <p className="preserve">{output.answer}</p>
          ) : (
            <Json value={run.output} />
          )}
        </div>
      </section>
    );
  if (["FAILED", "TIMED_OUT"].includes(run.status)) {
    const code = run.failure_reason ?? (run.status === "TIMED_OUT" ? "deadline_elapsed" : null);
    return (
      <section className="outcome bad" aria-label="Run outcome">
        <CircleAlert size={22} />
        <div>
          <strong>{run.status === "TIMED_OUT" ? "Timed out" : "Failed"}</strong>
          {code && <code>{code}</code>}
          <p>{explainFailure(code) ?? "Inspect the steps and attempts below for details."}</p>
        </div>
      </section>
    );
  }
  if (run.status === "WAITING_FOR_APPROVAL")
    return (
      <section className="outcome wait" aria-label="Run outcome">
        <ShieldAlert size={22} />
        <div>
          <strong>Waiting for approval</strong>
          <p>
            A protected tool call needs a reviewer. <a href="/approvals">Open the approval inbox</a>.
          </p>
        </div>
      </section>
    );
  if (run.status === "PAUSED" || run.status === "PAUSE_REQUESTED")
    return (
      <section className="outcome paused" aria-label="Run outcome">
        <CirclePause size={22} />
        <div>
          <strong>{run.status === "PAUSED" ? "Paused" : "Pausing after the current step"}</strong>
          <p>
            {run.status === "PAUSED"
              ? "The run keeps its completed steps and continues from its last checkpoint when resumed. Its deadline still applies."
              : "The worker finishes the step in progress, then releases the run."}
          </p>
        </div>
      </section>
    );
  if (run.status === "QUEUED" && waited > 15)
    return (
      <section className="outcome wait" aria-label="Run outcome">
        <Clock3 size={22} />
        <div>
          <strong>Still queued after {Math.round(waited)} seconds</strong>
          <p>
            Check that a healthy worker serves this version&apos;s model and that the tenant has a free slot.{" "}
            <a href="/workers">Inspect workers</a>.
          </p>
        </div>
      </section>
    );
  return null;
}

/** The request this run answers, when the router chose its agent. */
function Routed({ s, id }: { s: Session; id: string }) {
  const q = useResource<Route>(s, "/routes/" + id, false),
    route = q.data;
  if (!route) return null;
  return (
    <>
      <dt>Requested as</dt>
      <dd className="preserve">{route.prompt}</dd>
      <dt>Chosen by the router</dt>
      <dd>
        {route.method === "model" ? "The model " + (route.model ?? "") : "Matching words"}
        {route.reason ? ": " + route.reason : ""}{" "}
        <a className="text-link" href={"/ask?route=" + route.id}>
          View the request
        </a>
      </dd>
    </>
  );
}

export function RunDetail({ session: s, id }: { session: Session; id: string }) {
  const path = "/runs/" + id,
    q = useResource<Run>(s, path, 3000),
    diag = useResource<Diag>(s, path + "/diagnostics", 3000),
    u = useResource<Usage>(s, "/usage?run_id=" + id, 3000);
  const [tab, setTab] = useState("Timeline"),
    action = useAction(),
    r = q.data,
    d = diag.data;
  const act = (suffix: string) =>
    void action.perform(async () => {
      await request(s, path + suffix, { method: "POST" });
      await q.refetch();
    });
  return (
    <>
      <a className="back" href="/runs">
        Execution history
      </a>
      <Heading title="Run details">{r && <Status value={r.status} />}</Heading>
      <p className="context-line mono">{id}</p>
      <ResultState query={q} />
      {r && <Outcome run={r} waited={d ? Number(d.duration_seconds) : 0} />}
      {r && (
        <>
          <Panel title="Execution">
            <dl className="facts">
              {r.agent_id && (
                <>
                  <dt>Agent</dt>
                  <dd>
                    <a className="text-link" href={"/agents/" + r.agent_id}>
                      {r.agent_name}
                    </a>
                  </dd>
                </>
              )}
              <dt>Agent version</dt>
              <dd>{r.agent_version_id}</dd>
              {r.route_id && <Routed s={s} id={r.route_id} />}
              {r.schedule_id && (
                <>
                  <dt>Started by schedule</dt>
                  <dd>
                    <a className="text-link" href="/schedules">
                      {r.schedule_name}
                    </a>
                  </dd>
                </>
              )}
              <dt>Started</dt>
              <dd>{time(r.created_at)}</dd>
              {d && (
                <>
                  <dt>Worker / attempt</dt>
                  <dd>
                    {d.last_attempt
                      ? d.last_attempt.worker_id + " / " + d.last_attempt.number
                      : "Awaiting assignment"}
                  </dd>
                  <dt>Latest step</dt>
                  <dd>
                    {d.last_step
                      ? [d.last_step.ordinal, d.last_step.kind, d.last_step.status].join(" · ")
                      : "No steps recorded"}
                  </dd>
                  <dt>Duration / retries</dt>
                  <dd>
                    {Number(d.duration_seconds).toFixed(1)}s · {d.retry_count} retries
                  </dd>
                  <dt>Trace ID</dt>
                  <dd>{d.trace_id ?? "Unavailable"}</dd>
                </>
              )}
              {u.data && (
                <>
                  <dt>Reported usage</dt>
                  <dd>
                    {u.data.input_tokens} input · {u.data.output_tokens} output ·{" "}
                    {money(u.data.estimated_cost_usd)} priced
                  </dd>
                </>
              )}
              {r.retry_at && (
                <>
                  <dt>Retry scheduled</dt>
                  <dd>{time(r.retry_at)}</dd>
                </>
              )}
              {r.failure_reason && (
                <>
                  <dt>Failure reason</dt>
                  <dd>
                    <code>{r.failure_reason}</code>
                  </dd>
                </>
              )}
            </dl>
            <ResultState query={diag} />
            <ResultState query={u} />
            {canWrite(s) && ![...TERMINAL, "CANCEL_REQUESTED"].includes(r.status) && (
              <div className="actions run-actions">
                {PAUSABLE.includes(r.status) && (
                  <button className="refresh" disabled={action.busy} onClick={() => act("/pause")}>
                    <Pause size={15} /> Pause
                  </button>
                )}
                {["PAUSED", "PAUSE_REQUESTED"].includes(r.status) && (
                  <button className="refresh" disabled={action.busy} onClick={() => act("/resume")}>
                    <Play size={15} /> Resume
                  </button>
                )}
                <button className="refresh" disabled={action.busy} onClick={() => act("/cancel")}>
                  Cancel run
                </button>
              </div>
            )}
            {action.error}
          </Panel>
          <div className="tabs" aria-label="Run detail views">
            {["Timeline", "Steps & checkpoints", "Calls & attempts", "Input & output"].map((t) => (
              <button key={t} aria-pressed={tab === t} onClick={() => setTab(t)}>
                {t}
              </button>
            ))}
          </div>
          {tab === "Timeline" ? (
            <Timeline s={s} path={path} />
          ) : tab === "Steps & checkpoints" ? (
            <Steps s={s} path={path} />
          ) : tab === "Calls & attempts" ? (
            <Calls s={s} path={path} />
          ) : (
            <div className="overview-pair">
              <Panel title="Submitted input">
                <Json value={r.input} />
              </Panel>
              <Panel title="Final output">
                {r.output == null ? <p className="empty">No output recorded.</p> : <Json value={r.output} />}
              </Panel>
            </div>
          )}
        </>
      )}
    </>
  );
}
