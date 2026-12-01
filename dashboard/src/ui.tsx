import { Fragment, type ReactNode, useState } from "react";
import { Inbox, RefreshCw } from "lucide-react";
import { TERMINAL, duration, short, time, type Run } from "./api";

/** A page's title, an optional sentence about it, and its actions on the right. */
export function Heading({
  title,
  description,
  children,
}: {
  title: string;
  description?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="heading">
      <div className="heading-text">
        <h1>{title}</h1>
        {description && <p className="heading-description">{description}</p>}
      </div>
      {children && <div className="heading-tools">{children}</div>}
    </div>
  );
}
export function Panel({
  title,
  action,
  id,
  className,
  children,
}: {
  title: string;
  action?: ReactNode;
  /** Lets a page link to this panel. */
  id?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={"panel" + (className ? " " + className : "")} id={id}>
      <div className="panel-head">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}
/** A state as a pill with a colored dot. The text names the state, so color never carries it alone. */
export function Status({ value }: { value: string }) {
  return (
    <span className={"state state-" + value.toLowerCase()}>{value.replaceAll("_", " ").toLowerCase()}</span>
  );
}
/** An identifier such as deepwiki_read_wiki_structure, allowed to wrap after each underscore or slash. */
export function Breakable({ text }: { text: string }) {
  const parts = text.split(/(?<=[_/])/);
  return (
    <>
      {parts.map((part, i) => (
        <Fragment key={i}>
          {i > 0 && <wbr />}
          {part}
        </Fragment>
      ))}
    </>
  );
}
type Result = { isPending: boolean; error: Error | null; refetch: () => unknown };
export function ResultState({ query }: { query: Result }) {
  if (query.error)
    return (
      <div className="feedback" role="alert">
        {query.error.message}{" "}
        <button type="button" className="refresh" onClick={() => void query.refetch()}>
          <RefreshCw size={14} /> Retry
        </button>
      </div>
    );
  return query.isPending ? (
    <p className="feedback" role="status">
      Loading…
    </p>
  ) : null;
}
export function More({
  query,
}: {
  query: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown };
}) {
  return query.hasNextPage ? (
    <button
      type="button"
      className="refresh more"
      disabled={query.isFetchingNextPage}
      onClick={() => void query.fetchNextPage()}
    >
      Load more
    </button>
  ) : null;
}
export function Table({
  headers,
  rows,
  empty,
}: {
  headers: string[];
  rows: { key: string; cells: ReactNode[] }[];
  empty: string;
}) {
  if (!rows.length)
    return (
      <p className="empty">
        <Inbox size={19} />
        {empty}
      </p>
    );
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {headers.map((h) => (
              <th key={h} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              {row.cells.map((cell, i) => (
                <td key={headers[i]}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function RunTable({ runs }: { runs: Run[] }) {
  return (
    <Table
      headers={["Execution", "Agent", "State", "Duration", "Started"]}
      empty="No runs match this view."
      rows={runs.map((r) => ({
        key: r.id,
        cells: [
          <a className="mono" href={"/runs/" + r.id} title={r.id}>
            {short(r.id)}
          </a>,
          r.agent_id ? (
            <span className="cell-stack">
              <a href={"/agents/" + r.agent_id}>{r.agent_name}</a>
              <small title={r.agent_version_id}>version {short(r.agent_version_id)}</small>
            </span>
          ) : (
            <code title={r.agent_version_id}>{short(r.agent_version_id)}</code>
          ),
          <Status value={r.status} />,
          TERMINAL.includes(r.status) ? duration(r.created_at, r.updated_at) : "—",
          time(r.created_at),
        ],
      }))}
    />
  );
}
export function Json({ value }: { value: unknown }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}
export function useAction() {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function perform(task: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The operation failed.");
    } finally {
      setBusy(false);
    }
  }
  return {
    busy,
    perform,
    error: error ? (
      <p role="alert" className="feedback">
        {error}
      </p>
    ) : null,
  };
}
