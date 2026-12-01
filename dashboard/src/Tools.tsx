import { Boxes, Clock, Download, Globe, KeyRound, Plug, Wrench } from "lucide-react";
import {
  isAdmin,
  isHttpTool,
  isMcpTool,
  request,
  usePages,
  useResource,
  type CatalogTool,
  type Secret,
  type Session,
  type Tool,
} from "./api";
import { HttpTools, Parameters, RiskBadge } from "./HttpTools";
import { McpServers } from "./McpServers";
import { WorkspaceSecrets } from "./Secrets";
import { Breakable, Heading, More, Panel, ResultState, useAction } from "./ui";

const SECTIONS = [
  { id: "tool-catalog", label: "Built-in tools", icon: Boxes },
  { id: "http-tools", label: "HTTP tools", icon: Globe },
  { id: "mcp-servers", label: "MCP servers", icon: Plug },
  { id: "workspace-secrets", label: "Secrets", icon: KeyRound },
];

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
          <Breakable text={tool.name} />
        </h3>
        <span className={"state state-" + state.replace(" ", "_")}>{state}</span>
      </div>
      <p>{tool.description}</p>
      <div className="version-summary">
        <RiskBadge risk={tool.risk} />
        {tool.timeout_seconds != null && (
          <span className="badge">
            <Clock size={12} /> {tool.timeout_seconds}s timeout
          </span>
        )}
        {tool.max_output_bytes != null && (
          <span className="badge">{Math.round(tool.max_output_bytes / 1024)} KiB output</span>
        )}
      </div>
      <Parameters name={tool.name} schema={tool.input_schema} />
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
    hosts = useResource<{ hosts: string[] }>(s, "/tools/http-hosts", false),
    registry = usePages<Tool>(s, "/tools"),
    // Shares its cache with the Workspace secrets panel, which uses the same query.
    secrets = usePages<Secret>(s, "/secrets"),
    admin = isAdmin(s);
  const registered = registry.data?.pages.flatMap((p) => p.items) ?? [];
  const secretNames = secrets.data?.pages.flatMap((p) => p.items.map((secret) => secret.name)) ?? [];
  const installed = new Map(registered.filter((t) => !isHttpTool(t)).map((t) => [t.name, t] as const));
  // Saving, enabling or disabling a tool changes which tools use each secret.
  const refresh = () => {
    void registry.refetch();
    void secrets.refetch();
  };
  return (
    <>
      <Heading
        title="Tools"
        description="Built-in tools ship with AgentOS; install one to use it in this workspace. HTTP tools call a web
          service you describe, and MCP servers bring their own tools. Grant any of them to an agent version: the
          model sees only granted tools and chooses which to call at each step."
      />
      <div className="section-jump" role="group" aria-label="Jump to a section">
        {SECTIONS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" })}
          >
            <Icon size={14} /> {label}
          </button>
        ))}
      </div>
      {!admin && (
        <p className="hint notice">
          Only tenant administrators can install, define, enable or disable tools, and set secrets.
        </p>
      )}
      <ResultState query={catalog} />
      <ResultState query={registry} />
      {catalog.data && registry.data && (
        <Panel title="Tool catalog" id="tool-catalog">
          <div className="tool-cards">
            {catalog.data.map((tool) => (
              <ToolCard
                key={tool.name}
                tool={tool}
                installed={installed.get(tool.name)}
                admin={admin}
                s={s}
                refresh={refresh}
              />
            ))}
          </div>
        </Panel>
      )}
      {registry.data && (
        <HttpTools
          s={s}
          tools={registered.filter(isHttpTool)}
          hosts={hosts.data?.hosts}
          secrets={secretNames}
          admin={admin}
          refresh={refresh}
        />
      )}
      {registry.data && (
        <McpServers
          s={s}
          admin={admin}
          hosts={hosts.data?.hosts}
          secrets={secretNames}
          tools={registered.filter(isMcpTool)}
          refreshTools={refresh}
        />
      )}
      <More query={registry} />
      <WorkspaceSecrets s={s} admin={admin} />
    </>
  );
}
