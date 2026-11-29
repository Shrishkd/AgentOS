import { Clock, Download, ShieldAlert, ShieldCheck, Wrench } from "lucide-react";
import {
  isAdmin,
  request,
  usePages,
  useResource,
  type CatalogTool,
  type Session,
  type Tool,
} from "./api";
import { Heading, Panel, ResultState, useAction } from "./ui";

function Parameters({ tool }: { tool: CatalogTool }) {
  const properties = Object.entries(tool.input_schema.properties ?? {});
  if (!properties.length) return null;
  const required = new Set(tool.input_schema.required ?? []);
  return (
    <ul className="parameters" aria-label={tool.name + " inputs"}>
      {properties.map(([name, spec]) => (
        <li key={name}>
          <code>{name}</code>
          <small>
            {spec.type ?? "value"}
            {required.has(name) ? "" : " · optional"}
          </small>
        </li>
      ))}
    </ul>
  );
}

function ToolCard({
  tool,
  installed,
  admin,
  s,
  refresh,
}: {
  tool: CatalogTool;
  installed?: Tool;
  admin: boolean;
  s: Session;
  refresh: () => void;
}) {
  const action = useAction();
  const state = !installed ? "not installed" : installed.enabled ? "enabled" : "disabled";
  function perform(init: RequestInit, path: string) {
    void action.perform(async () => {
      await request(s, path, init);
      refresh();
    });
  }
  return (
    <article className="tool-card" aria-labelledby={"tool-" + tool.name}>
      <div className="tool-card-head">
        <span className="tool-icon">
          <Wrench size={18} />
        </span>
        <h3 id={"tool-" + tool.name}>
          {tool.name.split("_").map((part, i) => (
            <span key={i}>
              {i > 0 && (
                <>
                  _<wbr />
                </>
              )}
              {part}
            </span>
          ))}
        </h3>
        <span className={"state state-" + state.replace(" ", "_")}>{state}</span>
      </div>
      <p>{tool.description}</p>
      <div className="version-summary">
        {tool.risk === "high" ? (
          <span className="badge warn">
            <ShieldAlert size={12} /> Needs approval
          </span>
        ) : (
          <span className="badge">
            <ShieldCheck size={12} /> Runs automatically
          </span>
        )}
        {tool.timeout_seconds != null && (
          <span className="badge">
            <Clock size={12} /> {tool.timeout_seconds}s timeout
          </span>
        )}
        {tool.max_output_bytes != null && (
          <span className="badge">{Math.round(tool.max_output_bytes / 1024)} KiB output</span>
        )}
      </div>
      <Parameters tool={tool} />
      {admin && (
        <div className="actions">
          {!installed ? (
            <button
              className="primary"
              disabled={action.busy}
              onClick={() => perform({ method: "POST", body: JSON.stringify({ name: tool.name }) }, "/tools")}
            >
              <Download size={15} /> Install {tool.name}
            </button>
          ) : (
            <button
              className="refresh"
              disabled={action.busy}
              onClick={() =>
                perform(
                  { method: "PATCH", body: JSON.stringify({ enabled: !installed.enabled }) },
                  "/tools/" + installed.id,
                )
              }
            >
              {installed.enabled ? "Disable " : "Enable "}
              {tool.name}
            </button>
          )}
        </div>
      )}
      {action.error}
    </article>
  );
}

export function Tools({ session: s }: { session: Session }) {
  const catalog = useResource<CatalogTool[]>(s, "/tools/catalog", false),
    registry = usePages<Tool>(s, "/tools"),
    admin = isAdmin(s);
  const installed = new Map(
    (registry.data?.pages.flatMap((p) => p.items) ?? []).map((t) => [t.name, t] as const),
  );
  return (
    <>
      <Heading title="Tools" />
      <p className="context-line">
        Tools ship with AgentOS. Install one in this workspace, then grant it to an agent version. The model sees
        only granted tools and chooses which to call at each step.
      </p>
      {!admin && (
        <p className="hint notice">Only tenant administrators can install, enable or disable tools.</p>
      )}
      <ResultState query={catalog} />
      <ResultState query={registry} />
      {catalog.data && registry.data && (
        <Panel title="Tool catalog">
          <div className="tool-cards">
            {catalog.data.map((tool) => (
              <ToolCard
                key={tool.name}
                tool={tool}
                installed={installed.get(tool.name)}
                admin={admin}
                s={s}
                refresh={() => void registry.refetch()}
              />
            ))}
          </div>
        </Panel>
      )}
    </>
  );
}
