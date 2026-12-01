import { useEffect, useState, type FormEvent } from "react";
import { CircleAlert, Plug, Plus, RefreshCw, Trash2 } from "lucide-react";
import { request, time, usePages, type McpServer, type Session, type Tool } from "./api";
import { AuthFields, authBody, authDraft, authLabel } from "./AuthFields";
import { explainFailure } from "./guides";
import { Breakable, More, Panel, ResultState, Table, useAction } from "./ui";

const DISCOVERING = ["requested", "syncing"];
const summary = (text: string) => (text.length > 160 ? text.slice(0, 157).trimEnd() + "…" : text);

function ConnectForm({
  s,
  hosts,
  secrets,
  done,
  cancel,
}: {
  s: Session;
  hosts: string[];
  secrets: string[];
  done: () => void;
  cancel: () => void;
}) {
  const [auth, setAuth] = useState(authDraft(null, secrets)),
    action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const body = {
      name: String(f.get("name")).trim(),
      url: String(f.get("url")).trim(),
      ...(authBody(auth) ? { auth: authBody(auth) } : {}),
    };
    void action.perform(async () => {
      await request(s, "/mcp-servers", { method: "POST", body: JSON.stringify(body) });
      done();
    });
  }
  return (
    <form className="editor http-form" onSubmit={submit} aria-label="Connect an MCP server">
      <h3>Connect an MCP server</h3>
      <p className="hint">
        A remote server that speaks the Model Context Protocol over HTTPS. A worker lists its tools; you choose which
        ones agents may use.
      </p>
      <div className="form-grid">
        <label>
          Server name
          <input
            name="name"
            required
            pattern="[a-z][a-z0-9]{1,15}"
            title="2 to 16 lowercase letters or digits, starting with a letter. Tool names start with it."
            placeholder="deepwiki"
          />
        </label>
        <label className="wide-field">
          MCP endpoint URL
          <input
            name="url"
            required
            maxLength={2048}
            spellCheck={false}
            placeholder={hosts.includes("mcp.deepwiki.com") ? "https://mcp.deepwiki.com/mcp" : "https://mcp.example.com/mcp"}
          />
        </label>
      </div>
      <AuthFields secrets={secrets} value={auth} onChange={setAuth} />
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy}>
          Connect and discover
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

interface Choice {
  selected: boolean;
  readOnly: boolean;
  approval: boolean;
}

/** Discovered tools with what importing each would do. Tools that may change something always need approval. */
function ToolPicker({
  s,
  server,
  imported,
  admin,
  done,
}: {
  s: Session;
  server: McpServer;
  imported: Map<string, Tool>;
  admin: boolean;
  done: () => void;
}) {
  // Start from the version already added, or else from the server's read-only hint.
  const [choices, setChoices] = useState<Record<string, Choice>>(() =>
    Object.fromEntries(
      server.tools
        .filter((t) => t.name)
        .map((t) => {
          const added = imported.get(t.name!)?.definition;
          const readOnly = added?.mcp?.read_only ?? t.read_only_hint;
          return [t.name!, { selected: false, readOnly, approval: added ? added.risk === "high" : !readOnly }];
        }),
    ),
  );
  const action = useAction();
  const chosen = Object.entries(choices).filter(([, c]) => c.selected);
  function change(name: string, patch: Partial<Choice>) {
    setChoices((all) => ({ ...all, [name]: { ...all[name], ...patch } }));
  }
  function add() {
    const body = {
      tools: chosen.map(([name, c]) => ({ name, read_only: c.readOnly, requires_approval: c.approval || !c.readOnly })),
    };
    void action.perform(async () => {
      await request(s, "/mcp-servers/" + server.id + "/tools", { method: "POST", body: JSON.stringify(body) });
      setChoices((all) =>
        Object.fromEntries(Object.entries(all).map(([name, c]) => [name, { ...c, selected: false }])),
      );
      done();
    });
  }
  if (!server.tools.length) return <p className="hint">The server listed no tools.</p>;
  return (
    <>
      <Table
        headers={["Tool", "What it does", "Read-only", "Approval", "In this workspace"]}
        empty=""
        rows={server.tools.map((tool, i) => {
          const name = tool.name ?? "";
          const c = choices[name];
          const added = imported.get(name);
          return {
            key: name || String(i),
            cells: [
              <label className="check-label tool-pick">
                {admin && (
                  <input
                    type="checkbox"
                    aria-label={"Add " + name}
                    disabled={!!tool.problem || !c}
                    checked={c?.selected ?? false}
                    onChange={(e) => change(name, { selected: e.target.checked })}
                  />
                )}
                <code>{name || "unnamed"}</code>
              </label>,
              <span className="tool-summary" title={tool.description}>
                {summary(tool.description || tool.title || "No description")}
              </span>,
              c && !tool.problem ? (
                <input
                  type="checkbox"
                  aria-label={name + " only reads"}
                  disabled={!admin}
                  checked={c.readOnly}
                  onChange={(e) => change(name, { readOnly: e.target.checked, approval: !e.target.checked || c.approval })}
                />
              ) : (
                "—"
              ),
              c && !tool.problem ? (
                <input
                  type="checkbox"
                  aria-label={name + " needs approval"}
                  disabled={!admin || !c.readOnly}
                  checked={c.approval || !c.readOnly}
                  onChange={(e) => change(name, { approval: e.target.checked })}
                />
              ) : (
                "—"
              ),
              tool.problem ? (
                <span className="availability warn">
                  <CircleAlert size={13} /> {tool.problem}
                </span>
              ) : added ? (
                <span className="badge tool">
                  <span>
                    Added as <Breakable text={added.name} /> v{added.version}
                  </span>
                </span>
              ) : (
                "Not added"
              ),
            ],
          };
        })}
      />
      {admin && (
        <div className="actions picker-actions">
          <button className="primary" disabled={!chosen.length || action.busy} onClick={add}>
            <Plus size={15} /> Add {chosen.length || ""} {chosen.length === 1 ? "tool" : "tools"}
          </button>
          <span className="hint">
            Read-only tools may run without approval and are retried once if the server is unreachable. Others need a
            reviewer and are sent at most once.
          </span>
        </div>
      )}
      {action.error}
    </>
  );
}

function ServerCard({
  s,
  server,
  imported,
  admin,
  refresh,
  refreshTools,
}: {
  s: Session;
  server: McpServer;
  imported: Map<string, Tool>;
  admin: boolean;
  refresh: () => void;
  refreshTools: () => void;
}) {
  const [confirming, setConfirming] = useState(false),
    action = useAction();
  const discovering = DISCOVERING.includes(server.status);
  function discover() {
    void action.perform(async () => {
      await request(s, "/mcp-servers/" + server.id + "/discover", { method: "POST" });
      refresh();
    });
  }
  function disconnect() {
    void action.perform(async () => {
      await request(s, "/mcp-servers/" + server.id, { method: "DELETE" });
      refresh();
    });
  }
  const state = discovering
    ? "discovering"
    : server.status === "ready"
      ? server.tools.length + (server.tools.length === 1 ? " tool" : " tools")
      : "discovery failed";
  return (
    <article className="mcp-server" aria-labelledby={"mcp-" + server.name}>
      <div className="tool-card-head">
        <span className="tool-icon">
          <Plug size={18} />
        </span>
        <h3 id={"mcp-" + server.name}>{server.name}</h3>
        <span className={"state state-" + (server.status === "failed" ? "failed" : discovering ? "discovering" : "enabled")}>
          {state}
        </span>
      </div>
      <p className="endpoint">
        <code>{server.url}</code>
      </p>
      <div className="version-summary">
        {server.protocol_version && <span className="badge">MCP {server.protocol_version}</span>}
        {server.server_info?.name && (
          <span className="badge">
            {server.server_info.name}
            {server.server_info.version ? " " + server.server_info.version : ""}
          </span>
        )}
        {server.auth && <span className="badge tool">{authLabel(server.auth)}</span>}
        {server.synced_at && <span className="badge">Discovered {time(server.synced_at)}</span>}
      </div>
      {discovering && (
        <p className="hint" role="status">
          <RefreshCw size={14} className="spin" /> A worker is listing this server's tools.
        </p>
      )}
      {server.status === "failed" && (
        <p className="availability warn" role="alert">
          <CircleAlert size={14} /> {explainFailure(server.sync_error) ?? "Discovery failed"} ({server.sync_error})
        </p>
      )}
      {server.status === "ready" && (
        <ToolPicker s={s} server={server} imported={imported} admin={admin} done={refreshTools} key={server.synced_at} />
      )}
      {admin &&
        (confirming ? (
          <div className="confirm-delete" role="group" aria-label={"Disconnect " + server.name}>
            <p>
              Disconnect <code>{server.name}</code>? Tools already added keep working; they pin the server's URL.
            </p>
            <button className="refresh danger" disabled={action.busy} onClick={disconnect}>
              Disconnect
            </button>
            <button className="refresh" onClick={() => setConfirming(false)}>
              Keep
            </button>
          </div>
        ) : (
          <div className="actions">
            <button className="refresh" disabled={action.busy || discovering} onClick={discover}>
              <RefreshCw size={15} /> Discover again
            </button>
            <button className="refresh icon-button" aria-label={"Disconnect " + server.name} onClick={() => setConfirming(true)}>
              <Trash2 size={15} />
            </button>
          </div>
        ))}
      {action.error}
    </article>
  );
}

export function McpServers({
  s,
  admin,
  hosts,
  secrets,
  tools,
  refreshTools,
}: {
  s: Session;
  admin: boolean;
  hosts: string[] | undefined;
  secrets: string[];
  tools: Tool[];
  refreshTools: () => void;
}) {
  const [fast, setFast] = useState(false),
    [connecting, setConnecting] = useState(false);
  // Poll quickly while a worker is discovering, so results appear within seconds.
  const servers = usePages<McpServer>(s, "/mcp-servers", fast ? 2000 : 15000);
  const items = servers.data?.pages.flatMap((p) => p.items) ?? [];
  const busy = items.some((server) => DISCOVERING.includes(server.status));
  useEffect(() => setFast(busy), [busy]);
  const refresh = () => void servers.refetch();
  const imported = (server: string) => {
    const latest = new Map<string, Tool>();
    for (const t of tools) {
      const m = t.definition?.mcp;
      if (m?.server !== server) continue;
      const seen = latest.get(m.tool);
      if (!seen || t.version > seen.version) latest.set(m.tool, t);
    }
    return latest;
  };
  return (
    <Panel
      id="mcp-servers"
      title="MCP servers"
      action={
        admin &&
        !connecting && (
          <button className="primary" onClick={() => setConnecting(true)} disabled={!hosts?.length}>
            <Plus size={15} /> Connect MCP server
          </button>
        )
      }
    >
      <div className="http-tools">
        <p className="hint with-icon">
          <Plug size={15} />
          <span>
            Tools from remote MCP servers. Each added tool is pinned as a version with the server's own input schema,
            and AgentOS checks every call against it before approval or sending.
          </span>
        </p>
        {connecting && hosts && (
          <ConnectForm
            s={s}
            hosts={hosts}
            secrets={secrets}
            done={() => {
              setConnecting(false);
              refresh();
            }}
            cancel={() => setConnecting(false)}
          />
        )}
        <ResultState query={servers} />
        {servers.data && !items.length && !connecting && (
          <p className="hint">
            No MCP servers yet. {admin ? "Connect one on an allowed host." : "A tenant administrator can connect one."}
          </p>
        )}
      </div>
      {items.length > 0 && (
        <div className="mcp-servers">
          {items.map((server) => (
            <ServerCard
              key={server.id}
              s={s}
              server={server}
              imported={imported(server.name)}
              admin={admin}
              refresh={refresh}
              refreshTools={() => {
                refreshTools();
                refresh();
              }}
            />
          ))}
        </div>
      )}
      <More query={servers} />
    </Panel>
  );
}
