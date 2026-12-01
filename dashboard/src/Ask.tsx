import { useEffect, useRef, useState, type FormEvent } from "react";
import { Bot, CircleAlert, ExternalLink, LoaderCircle, Send, Signpost, Wrench } from "lucide-react";
import {
  TERMINAL,
  canWrite,
  request,
  short,
  time,
  usePages,
  useResource,
  type Route,
  type RoutingAgent,
  type Run,
  type Session,
} from "./api";
import { ROUTE_FAILURES, ROUTING_PROBLEMS, explainFailure } from "./guides";
import { Outcome } from "./Runs";
import { Breakable, Heading, More, Panel, ResultState, Status, Table, useAction } from "./ui";

const EXAMPLES = [
  "What's the weather in Tokyo right now?",
  "What is 17 * 23, and what time is it in London?",
  "How is the fastapi/fastapi repository organized?",
];

function routeLink(id: string) {
  return "/ask?route=" + id;
}

/** Who chose the agent and how, in a few words. */
function chooser(route: Route) {
  if (route.method === "model") return "Chosen by " + (route.model ?? "the router model");
  if (route.method === "keywords") return "Matched by words";
  return null;
}

function RunProgress({ s, id }: { s: Session; id: string }) {
  const q = useResource<Run>(s, "/runs/" + id, (run) => (run && TERMINAL.includes(run.status) ? false : 2000)),
    r = q.data;
  return (
    <>
      <ResultState query={q} />
      {r && !TERMINAL.includes(r.status) && !["WAITING_FOR_APPROVAL", "PAUSED", "PAUSE_REQUESTED"].includes(r.status) && (
        <p className="route-step" role="status">
          <LoaderCircle size={16} className="spin" /> The agent is working: <Status value={r.status} />
        </p>
      )}
      {r && <Outcome run={r} waited={0} />}
      <a className="text-link" href={"/runs/" + id}>
        <ExternalLink size={14} /> Open the run timeline
      </a>
    </>
  );
}

/** One request and what became of it: the choice, the run, and the answer once there is one. */
export function RouteView({ s, id }: { s: Session; id: string }) {
  const [pendingSince] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  // Quick while an agent is being chosen, then slower: the run's own progress is read separately.
  const q = useResource<Route>(s, "/routes/" + id, (r) => (!r || r.status === "pending" ? 1000 : 10000));
  const route = q.data;
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <section className="conversation" aria-label="Request and answer">
      <ResultState query={q} />
      {route && (
        <>
          <p className="request-bubble preserve">{route.prompt}</p>
          {route.status === "pending" ? (
            <div className="route-step" role="status">
              <LoaderCircle size={16} className="spin" /> Choosing an agent…
              {now - pendingSince > 10000 && (
                <span className="hint">
                  No worker has picked the request up yet. <a href="/workers">Check the workers</a>.
                </span>
              )}
            </div>
          ) : (
            <div className="route-decision">
              <Signpost size={18} />
              <div>
                {route.agent_id ? (
                  <strong>
                    Routed to{" "}
                    <a className="text-link" href={"/agents/" + route.agent_id}>
                      {route.agent_name}
                    </a>
                    {route.agent_version_number != null && <small> v{route.agent_version_number}</small>}
                  </strong>
                ) : (
                  <strong>{route.status === "unmatched" ? "No agent fits this request" : "No run started"}</strong>
                )}
                {chooser(route) && <span className="badge">{chooser(route)}</span>}
                {route.reason && <p>{route.reason}</p>}
                {route.failure && (
                  <p className="route-failure">
                    <CircleAlert size={15} /> {ROUTE_FAILURES[route.failure] ?? route.failure}
                  </p>
                )}
                {route.status === "unmatched" && (
                  <p className="hint">
                    Describe your agents so the router knows what each one does, or start a run on an agent
                    yourself from <a href="/agents">Agents</a>.
                  </p>
                )}
              </div>
            </div>
          )}
          {route.run_id && <RunProgress s={s} id={route.run_id} />}
        </>
      )}
    </section>
  );
}

function Candidates({ s }: { s: Session }) {
  const q = useResource<{ items: RoutingAgent[] }>(s, "/routes/candidates", 15000);
  const items = q.data?.items ?? [];
  const eligible = items.filter((a) => a.eligible),
    others = items.filter((a) => !a.eligible);
  return (
    <Panel title="Agents the router can choose" action={<Bot size={18} />}>
      <ResultState query={q} />
      {q.data && !eligible.length && (
        <p className="empty">
          None yet. The router chooses among agents whose newest published version uses a real model that a
          worker serves.
        </p>
      )}
      {!!eligible.length && (
        <ul className="router-agents">
          {eligible.map((a) => (
            <li key={a.agent_id}>
              <strong>
                <a className="text-link" href={"/agents/" + a.agent_id}>
                  {a.name}
                </a>{" "}
                <small>v{a.version_number}</small>
              </strong>
              <p className={a.description ? "" : "hint"}>
                {a.description || "No description. Add one so the router knows what this agent is for."}
              </p>
              {!!a.tools.length && (
                <p className="version-summary">
                  {a.tools.map((t) => (
                    <span className="badge tool" key={t}>
                      <Wrench size={12} />
                      <span>
                        <Breakable text={t} />
                      </span>
                    </span>
                  ))}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
      {!!others.length && (
        <details className="router-others">
          <summary>Not available to the router ({others.length})</summary>
          <ul>
            {others.map((a) => (
              <li key={a.agent_id}>
                <a className="text-link" href={"/agents/" + a.agent_id}>
                  {a.name}
                </a>
                : {a.problem ? ROUTING_PROBLEMS[a.problem] : ""}
                {a.problem === "model_unserved" && a.model ? " (" + a.model + ")" : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Panel>
  );
}

export function Ask({ session: s }: { session: Session }) {
  const [current, setCurrent] = useState<string | null>(() => new URLSearchParams(location.search).get("route"));
  // The overview's Ask box opens this page with ?prompt=..., which is sent once on arrival.
  const [incoming] = useState(() => new URLSearchParams(location.search).get("prompt")?.trim() ?? "");
  const [prompt, setPrompt] = useState(""),
    action = useAction(),
    submission = useRef({ body: "", key: "" }),
    history_ = usePages<Route>(s, "/routes", 5000);
  function show(id: string) {
    setCurrent(id);
    history.replaceState(null, "", routeLink(id));
  }
  useEffect(() => {
    if (!incoming || !canWrite(s)) return;
    history.replaceState(null, "", "/ask");
    send(incoming);
    // Runs once, for the prompt this page was opened with.
  }, []);
  function submit(e?: FormEvent) {
    e?.preventDefault();
    send(prompt.trim());
  }
  function send(text: string) {
    if (!text) return;
    void action.perform(async () => {
      const body = JSON.stringify({ prompt: text });
      // Sending the same words again after a network error reuses the key, so it cannot start a second run.
      if (body !== submission.current.body) submission.current = { body, key: crypto.randomUUID() };
      const route = await request<Route>(s, "/routes", {
        method: "POST",
        headers: { "Idempotency-Key": submission.current.key },
        body,
      });
      setPrompt("");
      submission.current = { body: "", key: "" };
      show(route.id);
      void history_.refetch();
    });
  }
  const routes = history_.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <>
      <Heading
        title="Ask"
        description="Say what you need. The router chooses the agent that fits, starts its run, and the answer appears
          here."
      />
      {canWrite(s) ? (
        <Panel title="Request">
          <form className="editor ask-form" onSubmit={submit}>
            <textarea
              aria-label="Request"
              value={prompt}
              maxLength={8000}
              required
              placeholder={EXAMPLES[0]}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submit();
              }}
            />
            <div className="examples" aria-label="Example requests">
              <span className="hint">Try:</span>
              {EXAMPLES.map((x) => (
                <button type="button" className="chip" key={x} onClick={() => setPrompt(x)}>
                  {x}
                </button>
              ))}
            </div>
            {action.error}
            <div className="actions">
              <button className="primary" disabled={action.busy || !prompt.trim()}>
                <Send size={15} /> Ask
              </button>
              <span className="hint">Ctrl+Enter sends.</span>
            </div>
          </form>
        </Panel>
      ) : (
        <p className="hint notice">Your role can read requests and answers. Developers and administrators can ask.</p>
      )}
      {current && <RouteView key={current} s={s} id={current} />}
      <Panel title="Recent requests">
        <ResultState query={history_} />
        {history_.data && (
          <div className="ask-requests">
            <Table
            headers={["Request", "Agent", "Outcome", "Asked"]}
            empty="No requests yet."
            rows={routes.map((r) => ({
              key: r.id,
              cells: [
                <button type="button" className="link-button" onClick={() => show(r.id)} title={r.prompt}>
                  {r.prompt.length > 80 ? r.prompt.slice(0, 79) + "…" : r.prompt}
                </button>,
                r.agent_id ? (
                  <a href={"/agents/" + r.agent_id}>{r.agent_name}</a>
                ) : (
                  <span className="hint">{r.status === "pending" ? "Choosing…" : "None"}</span>
                ),
                r.run_id ? (
                  <a href={"/runs/" + r.run_id} title={"Run " + short(r.run_id)}>
                    <Status value={r.run_status ?? "QUEUED"} />
                  </a>
                ) : (
                  <span title={r.failure ? explainFailure(r.failure) ?? r.failure : undefined}>
                    <Status value={r.status} />
                  </span>
                ),
                time(r.created_at),
              ],
            }))}
            />
          </div>
        )}
        <More query={history_} />
      </Panel>
      <Candidates s={s} />
    </>
  );
}
