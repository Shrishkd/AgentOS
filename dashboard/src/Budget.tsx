import { useState, type FormEvent } from "react";
import { BellRing, CircleAlert, CircleCheck, OctagonX, Pencil, Trash2, Wallet } from "lucide-react";
import { isAdmin, money, request, time, useResource, type BudgetStatus, type Session } from "./api";
import { MonthSpendChart } from "./charts";
import { Panel, ResultState, useAction } from "./ui";

const SUGGESTED_THRESHOLDS = [50, 75, 80, 90];
const MAX_THRESHOLDS = 4;

export const monthName = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
const resetDay = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

/** Spending as a share of the limit, for people: one decimal below 10%, and never rounded up to 100%. */
export function share(spent: number, limit: number) {
  const percent = (100 * spent) / limit;
  if (percent > 0 && percent < 10) return percent.toFixed(1) + "%";
  return Math.floor(percent) + "%";
}

type Level = "ok" | "warn" | "over";

export function budgetLevel(s: BudgetStatus): Level | null {
  if (!s.budget) return null;
  if (s.exhausted) return "over";
  const percent = (100 * Number(s.spent_usd)) / Number(s.budget.monthly_limit_usd);
  return s.budget.alert_thresholds.some((p) => percent >= p) ? "warn" : "ok";
}

/** What the budget's state means, with an icon and words, so color never carries it alone. */
export function BudgetState({ s }: { s: BudgetStatus }) {
  const level = budgetLevel(s);
  if (!level || !s.budget) return null;
  const percent = (100 * Number(s.spent_usd)) / Number(s.budget.monthly_limit_usd);
  const passed = Math.max(...s.budget.alert_thresholds.filter((p) => percent >= p));
  const [Icon, text] =
    level === "over"
      ? s.blocking
        ? [OctagonX, "Limit reached: real-model runs stopped"]
        : [CircleAlert, "Limit reached"]
      : level === "warn"
        ? [BellRing, `Past the ${passed}% alert`]
        : [CircleCheck, "Within budget"];
  return (
    <span className="budget-state" data-level={level}>
      <Icon size={15} aria-hidden="true" /> {text}
    </span>
  );
}

/** A thin track filled to the share of the limit spent, with a notch at each alert threshold. */
export function BudgetMeter({ s, compact = false }: { s: BudgetStatus; compact?: boolean }) {
  if (!s.budget) return null;
  const limit = Number(s.budget.monthly_limit_usd),
    spent = Number(s.spent_usd);
  const filled = spent > 0 ? Math.max(1, Math.min(100, (100 * spent) / limit)) : 0;
  return (
    <div
      className={"budget-meter" + (compact ? " compact" : "")}
      data-level={budgetLevel(s) ?? "ok"}
      role="meter"
      aria-label={"Spending in " + monthName(s.period_start)}
      aria-valuemin={0}
      aria-valuemax={limit}
      aria-valuenow={Math.min(spent, limit)}
      aria-valuetext={`${money(spent)} of ${money(limit)} (${share(spent, limit)})`}
    >
      <span className="budget-fill" style={{ width: filled + "%" }} />
      {s.budget.alert_thresholds.map((p) => (
        <span key={p} className="budget-notch" style={{ left: p + "%" }} />
      ))}
    </div>
  );
}

function BudgetForm({
  s,
  status,
  done,
  cancel,
}: {
  s: Session;
  status: BudgetStatus;
  done: () => void;
  cancel: () => void;
}) {
  const current = status.budget;
  const [thresholds, setThresholds] = useState<number[]>(current?.alert_thresholds ?? [80]),
    action = useAction();
  const options = [...new Set([...SUGGESTED_THRESHOLDS, ...(current?.alert_thresholds ?? [])])].sort((a, b) => a - b);
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    void action.perform(async () => {
      await request(s, "/budget", {
        method: "PUT",
        body: JSON.stringify({
          monthly_limit_usd: String(f.get("limit")).trim(),
          alert_thresholds: thresholds,
          enforcement: f.get("enforcement"),
        }),
      });
      done();
    });
  }
  return (
    <form className="editor http-form budget-form" onSubmit={submit} aria-label="Monthly budget">
      <h3>{current ? "Change the monthly budget" : "Set a monthly budget"}</h3>
      <label className="budget-limit-field">
        Monthly limit (USD)
        <span className="money-input">
          <span aria-hidden="true">$</span>
          <input
            name="limit"
            type="number"
            required
            min="0.000001"
            max="1000000"
            step="any"
            inputMode="decimal"
            defaultValue={current ? Number(current.monthly_limit_usd) : undefined}
            placeholder="50"
          />
        </span>
      </label>
      <fieldset className="choice-group">
        <legend>Alert when spending reaches</legend>
        <div className="threshold-choice">
          {options.map((p) => {
            const chosen = thresholds.includes(p);
            return (
              <label className="check-label" key={p}>
                <input
                  type="checkbox"
                  checked={chosen}
                  disabled={!chosen && thresholds.length >= MAX_THRESHOLDS}
                  onChange={(e) =>
                    setThresholds(
                      e.target.checked ? [...thresholds, p].sort((a, b) => a - b) : thresholds.filter((t) => t !== p),
                    )
                  }
                />
                {p}%
              </label>
            );
          })}
        </div>
        <p className="hint">
          The limit itself always alerts. Each alert is sent once a month to webhooks for budget events.
        </p>
      </fieldset>
      <fieldset className="choice-group">
        <legend>When the limit is reached</legend>
        <label className="check-label">
          <input type="radio" name="enforcement" value="notify" defaultChecked={current?.enforcement !== "block"} />
          Only alert
        </label>
        <label className="check-label">
          <input type="radio" name="enforcement" value="block" defaultChecked={current?.enforcement === "block"} />
          Alert and stop real-model spending
        </label>
        <p className="hint">
          Stopping refuses new runs of real models and fails a model call that could pass the limit. Mock and built-in
          runs cost nothing and keep running. It needs token prices on the worker.
        </p>
      </fieldset>
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy}>
          Save budget
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function Readings({ s }: { s: BudgetStatus }) {
  const pairs: [string, string, string?][] = [];
  if (s.remaining_usd !== null) pairs.push(["Remaining", money(s.remaining_usd)]);
  pairs.push(["Resets", resetDay(s.period_end) + ", 00:00 UTC"]);
  if (s.budget) pairs.push(["Alerts at", [...s.budget.alert_thresholds.map((p) => p + "%"), "the limit"].join(", ")]);
  if (Number(s.unconfirmed_usd) > 0)
    pairs.push([
      "Unconfirmed calls",
      money(s.unconfirmed_usd),
      "Calls whose outcome is unknown count at the worst case reserved for them.",
    ]);
  if (Number(s.in_flight_usd) > 0)
    pairs.push(["Reserved now", money(s.in_flight_usd), "The worst case reserved by model calls running now."]);
  if (s.unpriced_calls > 0)
    pairs.push(["Unpriced calls", String(s.unpriced_calls), "Calls to a model without configured prices."]);
  return (
    <dl className="budget-readings">
      {pairs.map(([label, value, help]) => (
        <div key={label} title={help}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function AlertList({ s }: { s: BudgetStatus }) {
  if (!s.alerts.length) return null;
  return (
    <div className="budget-alerts">
      <h3>Alerts this month</h3>
      <ul>
        {s.alerts.map((a) => (
          <li key={a.id}>
            <BellRing size={14} aria-hidden="true" />
            <span>
              {a.threshold_percent === 100 ? "Limit reached" : a.threshold_percent + "% reached"}:{" "}
              {money(a.spent_usd)} of {money(a.limit_usd)}
            </span>
            <small>{time(a.created_at)}</small>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** This month's spending and the workspace budget, for the Usage & analytics page. */
export function BudgetPanel({ s }: { s: Session }) {
  const q = useResource<BudgetStatus>(s, "/budget", 15000);
  const [mode, setMode] = useState<"edit" | "remove" | null>(null),
    action = useAction();
  const d = q.data;
  const admin = isAdmin(s);
  const refresh = () => {
    setMode(null);
    void q.refetch();
  };
  const spent = Number(d?.spent_usd ?? 0);
  return (
    <section className="panel budget-panel" aria-labelledby="budget-title">
      <div className="panel-head">
        <h2 id="budget-title">{d ? "Spending in " + monthName(d.period_start) : "Monthly spending"}</h2>
        {admin && d && !mode && (
          <div className="secret-actions">
            <button className="refresh" onClick={() => setMode("edit")}>
              {d.budget ? <Pencil size={15} /> : <Wallet size={15} />} {d.budget ? "Change budget" : "Set a budget"}
            </button>
            {d.budget && (
              <button className="refresh icon-button" aria-label="Remove the budget" onClick={() => setMode("remove")}>
                <Trash2 size={15} />
              </button>
            )}
          </div>
        )}
      </div>
      {/* The page's own loading message speaks for this panel too; a second status would repeat it. */}
      {q.error ? <ResultState query={q} /> : !d && <div className="budget-pending" aria-busy="true" />}
      {d && (
        <div className="budget-body">
          <div className="budget-head">
            <p className="budget-figure">
              <strong>{money(spent)}</strong>
              {d.budget ? (
                <span>
                  of {money(d.budget.monthly_limit_usd)} · {share(spent, Number(d.budget.monthly_limit_usd))}
                </span>
              ) : (
                <span>priced model usage, UTC month to date</span>
              )}
            </p>
            <BudgetState s={d} />
          </div>
          <BudgetMeter s={d} />
          {d.blocking && (
            <p className="availability warn" role="alert">
              <OctagonX size={14} /> Runs of real models are refused until {resetDay(d.period_end)}.{" "}
              {admin ? "Raise the limit to resume them." : "A tenant administrator can raise the limit."}
            </p>
          )}
          <Readings s={d} />
          {mode === "edit" && <BudgetForm s={s} status={d} done={refresh} cancel={() => setMode(null)} />}
          {mode === "remove" && (
            <div className="confirm-delete" role="group" aria-label="Remove the budget">
              <p>Remove the budget? Alerts stop and nothing is refused. Spending stays visible here.</p>
              <button
                className="refresh danger"
                disabled={action.busy}
                onClick={() =>
                  void action.perform(async () => {
                    await request(s, "/budget", { method: "DELETE" });
                    refresh();
                  })
                }
              >
                Remove
              </button>
              <button className="refresh" onClick={() => setMode(null)}>
                Keep
              </button>
            </div>
          )}
          {action.error}
          {!d.budget && !mode && (
            <p className="hint">
              {admin
                ? "Set a monthly limit to get alerts as spending grows, and optionally stop real-model spending " +
                  "at the limit."
                : "No budget is set. A tenant administrator can set a monthly limit with alerts."}
            </p>
          )}
          {spent > 0 || d.budget ? (
            <MonthSpendChart
              start={d.period_start}
              end={d.period_end}
              days={d.days}
              limit={d.budget ? Number(d.budget.monthly_limit_usd) : null}
            />
          ) : (
            <p className="hint">No priced model usage yet this month.</p>
          )}
          <AlertList s={d} />
        </div>
      )}
    </section>
  );
}

/** A compact line for the overview: this month's spending against the budget. */
export function BudgetLine({ s }: { s: Session }) {
  const q = useResource<BudgetStatus>(s, "/budget", 30000);
  const d = q.data;
  if (!d) return null;
  const spent = Number(d.spent_usd);
  return (
    <div className="budget-line">
      <div>
        <span>{monthName(d.period_start)}</span>
        <strong>
          {money(spent)}
          {d.budget && <small> of {money(d.budget.monthly_limit_usd)}</small>}
        </strong>
      </div>
      {d.budget ? (
        <>
          <BudgetMeter s={d} compact />
          <BudgetState s={d} />
        </>
      ) : (
        <small className="muted">
          No budget set.{" "}
          {isAdmin(s) && (
            <a className="text-link" href="/analytics">
              Set one
            </a>
          )}
        </small>
      )}
    </div>
  );
}

/** Shown on every page while a blocking budget refuses real-model runs. */
export function BudgetBanner({ s }: { s: Session }) {
  const q = useResource<BudgetStatus>(s, "/budget", 30000);
  if (!q.data?.blocking) return null;
  return (
    <div className="token-banner budget-banner" role="alert">
      <OctagonX size={17} />
      The workspace's monthly budget is used up. Runs of real models are refused until {resetDay(q.data.period_end)}.
      <a className="refresh" href="/analytics">
        Review the budget
      </a>
    </div>
  );
}
