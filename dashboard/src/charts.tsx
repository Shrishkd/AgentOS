import { useId, useLayoutEffect, useRef, useState } from "react";
import { money } from "./api";

/** One UTC day of run outcomes. Days without runs are filled with zeros by fillDays(). */
export interface DayVolume {
  day: string;
  runs: number;
  succeeded: number;
  failures: number;
}

const DAY = 86400000;

/** A continuous run of UTC days from `since` through today, so gaps plot as zero. */
export function fillDays(since: string, rows: DayVolume[], today = new Date()): DayVolume[] {
  const byDay = new Map(rows.map((r) => [r.day, r]));
  const start = Date.parse(since.slice(0, 10) + "T00:00:00Z");
  const end = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  const days: DayVolume[] = [];
  for (let t = start; t <= end; t += DAY) {
    const day = new Date(t).toISOString().slice(0, 10);
    const row = byDay.get(day);
    days.push({
      day,
      runs: Number(row?.runs ?? 0),
      succeeded: Number(row?.succeeded ?? 0),
      failures: Number(row?.failures ?? 0),
    });
  }
  return days;
}

export const dayLabel = (day: string) =>
  new Date(day + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

/** Clean axis ticks: 0 and steps of 1, 2 or 5 × 10^k, at most `count` intervals. */
export function ticks(max: number, count = 4): number[] {
  if (max <= 0) return [0, 1];
  const raw = max / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw)!;
  const top = Math.max(step, Math.ceil(max / step) * step);
  return Array.from({ length: Math.round(top / step) + 1 }, (_, i) => Math.round(i * step * 1e6) / 1e6);
}

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(node);
    setWidth(Math.floor(node.getBoundingClientRect().width));
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** A column with a 4px rounded data-end and a square baseline. */
function cap(x: number, y: number, w: number, h: number) {
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

const SERIES = [
  { key: "succeeded", label: "Succeeded", color: "var(--chart-good)" },
  { key: "other", label: "Other (cancelled or unfinished)", color: "var(--chart-other)" },
  { key: "failures", label: "Failed or timed out", color: "var(--chart-bad)" },
] as const;

function parts(d: DayVolume) {
  return { succeeded: d.succeeded, other: Math.max(0, d.runs - d.succeeded - d.failures), failures: d.failures };
}

const GAP = 2;
const HEIGHT = 220;
const M = { top: 10, right: 8, bottom: 28, left: 40 };

/** Daily run volume as stacked columns: succeeded, other, failed. */
export function RunVolumeChart({ days }: { days: DayVolume[] }) {
  const [box, width] = useWidth<HTMLDivElement>();
  const [active, setActive] = useState<number | null>(null);
  const axis = ticks(Math.max(1, ...days.map((d) => d.runs)));
  const top = axis[axis.length - 1];
  const plotW = Math.max(0, width - M.left - M.right);
  const plotH = HEIGHT - M.top - M.bottom;
  const band = days.length ? plotW / days.length : 0;
  const barW = Math.max(2, Math.min(24, band * 0.62));
  const y = (v: number) => M.top + plotH - (v / top) * plotH;
  const labelEvery = Math.max(1, Math.ceil(days.length / Math.max(1, Math.floor(plotW / 64))));
  const hovered = active === null ? null : days[active];
  return (
    <figure className="chart">
      <ul className="chart-legend" aria-label="Legend">
        {SERIES.map((s) => (
          <li key={s.key}>
            <svg width="12" height="12" aria-hidden="true">
              <rect width="12" height="12" rx="3" fill={s.color} />
            </svg>
            {s.label}
          </li>
        ))}
      </ul>
      <div className="chart-plot" ref={box} onMouseLeave={() => setActive(null)}>
        {width > 0 && (
          <svg width={width} height={HEIGHT} role="group" aria-label="Runs per UTC day by outcome">
            {axis.map((t) => (
              <g key={t}>
                <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} className="chart-grid" />
                <text x={M.left - 8} y={y(t)} dy="0.32em" textAnchor="end" className="chart-tick">
                  {t.toLocaleString()}
                </text>
              </g>
            ))}
            {days.map((d, i) => {
              const x = M.left + i * band + (band - barW) / 2;
              const values = parts(d);
              let base = y(0);
              const drawn = SERIES.filter((s) => values[s.key] > 0);
              return (
                <g key={d.day} className={active !== null && active !== i ? "chart-dim" : undefined}>
                  {drawn.map((s, j) => {
                    const h = (values[s.key] / top) * plotH - (j > 0 ? GAP : 0);
                    const yTop = base - (j > 0 ? GAP : 0) - Math.max(1, h);
                    const shape =
                      j === drawn.length - 1 ? (
                        <path key={s.key} d={cap(x, yTop, barW, Math.max(1, h))} fill={s.color} />
                      ) : (
                        <rect key={s.key} x={x} y={yTop} width={barW} height={Math.max(1, h)} fill={s.color} />
                      );
                    base = yTop;
                    return shape;
                  })}
                  {i % labelEvery === 0 && (
                    <text x={M.left + i * band + band / 2} y={HEIGHT - 8} textAnchor="middle" className="chart-tick">
                      {dayLabel(d.day)}
                    </text>
                  )}
                  <rect
                    x={M.left + i * band}
                    y={M.top}
                    width={Math.max(band, 1)}
                    height={plotH}
                    className="chart-hit"
                    tabIndex={0}
                    aria-label={`${dayLabel(d.day)}: ${d.runs} runs, ${values.succeeded} succeeded, ${values.failures} failed or timed out, ${values.other} other`}
                    onMouseEnter={() => setActive(i)}
                    onFocus={() => setActive(i)}
                    onBlur={() => setActive(null)}
                  />
                </g>
              );
            })}
            <line x1={M.left} x2={width - M.right} y1={y(0)} y2={y(0)} className="chart-axis" />
          </svg>
        )}
        {hovered && active !== null && (
          <div
            className="chart-tooltip"
            role="status"
            style={{
              left: Math.min(Math.max(M.left + active * band + band / 2, 90), width - 90),
            }}
          >
            <strong>{dayLabel(hovered.day)}</strong>
            {SERIES.map((s) => (
              <span key={s.key}>
                <i style={{ background: s.color }} />
                <b>{parts(hovered)[s.key].toLocaleString()}</b> {s.label.split(" (")[0].toLowerCase()}
              </span>
            ))}
          </div>
        )}
      </div>
      <details className="chart-table">
        <summary>Show as table</summary>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">UTC day</th>
                <th scope="col">Runs</th>
                <th scope="col">Succeeded</th>
                <th scope="col">Failed or timed out</th>
                <th scope="col">Other</th>
              </tr>
            </thead>
            <tbody>
              {days.map((d) => (
                <tr key={d.day}>
                  <td>{d.day}</td>
                  <td>{d.runs}</td>
                  <td>{d.succeeded}</td>
                  <td>{d.failures}</td>
                  <td>{parts(d).other}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

/** Mini columns for a stat tile: the earlier period in gray, the current period in the accent. */
export function TrendColumns({ values, current, label }: { values: number[]; current: number; label: string }) {
  const max = Math.max(1, ...values);
  const w = 7,
    gap = 2,
    h = 36;
  return (
    <svg
      className="trend-columns"
      width={values.length * (w + gap) - gap}
      height={h}
      role="img"
      aria-label={label + ": " + values.join(", ")}
    >
      <line x1={0} x2={values.length * (w + gap) - gap} y1={h - 0.5} y2={h - 0.5} className="chart-grid" />
      {values.map((v, i) => {
        if (v === 0) return null; // A zero day draws nothing; the baseline shows it.
        const bar = Math.max(2, (v / max) * (h - 1));
        return (
          <path
            key={i}
            d={cap(i * (w + gap), h - 1 - bar, w, bar)}
            fill={i >= values.length - current ? "var(--accent)" : "var(--chart-other)"}
          >
            <title>{v + " runs"}</title>
          </path>
        );
      })}
    </svg>
  );
}

/** Money on an axis, with just enough decimals for the step between ticks. */
export function axisMoney(value: number, step: number) {
  const decimals = step >= 1 ? 0 : Math.min(8, Math.ceil(-Math.log10(step) - 1e-9));
  return "$" + value.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

export interface SpendDay {
  day: string;
  spent_usd: string;
}

const SPEND_HEIGHT = 210;

/** Spending accumulated through a UTC month: a line with a light wash, the budget limit as a labelled
 * line, and a dashed line at the current pace to the month's end once a few days have passed. */
export function MonthSpendChart({
  start,
  end,
  days,
  limit,
  now = new Date(),
}: {
  start: string;
  end: string;
  days: SpendDay[];
  limit: number | null;
  now?: Date;
}) {
  const [box, width] = useWidth<HTMLDivElement>();
  const [active, setActive] = useState<number | null>(null);
  const clip = useId();
  const first = Date.parse(start),
    last = Date.parse(end);
  const count = Math.round((last - first) / DAY);
  const elapsed = Math.min(1, Math.max(0, (now.getTime() - first) / (last - first)));
  const today = Math.min(count - 1, Math.floor(elapsed * count));
  const byDay = new Map(days.map((d) => [d.day, Number(d.spent_usd)]));
  let running = 0;
  const points = Array.from({ length: today + 1 }, (_, i) => {
    const day = new Date(first + i * DAY).toISOString().slice(0, 10);
    const spent = byDay.get(day) ?? 0;
    running += spent;
    // Finished days end at midnight. Today ends now.
    return { day, spent, total: running, at: i === today ? elapsed : (i + 1) / count };
  });
  const total = running;
  // A pace needs a few days behind it, and near the month's end the line itself says enough.
  const pace = elapsed * count >= 3 && elapsed < 0.9 && total > 0 ? total / elapsed : null;
  const reach = Math.max(limit ?? 0, total);
  const axis = ticks(Math.max(reach, pace ? Math.min(pace, reach * 1.5) : 0));
  const top = axis[axis.length - 1];
  const step = axis[1] - axis[0];
  const labels = axis.map((t) => axisMoney(t, step));
  const M = { top: 24, right: 14, bottom: 28, left: Math.max(40, Math.max(...labels.map((l) => l.length)) * 6.6 + 14) };
  const plotW = Math.max(0, width - M.left - M.right);
  const plotH = SPEND_HEIGHT - M.top - M.bottom;
  const x = (f: number) => M.left + f * plotW;
  const y = (v: number) => M.top + plotH - (Math.min(v, top) / top) * plotH;
  const end_ = points[points.length - 1];
  const line = [{ at: 0, total: 0 }, ...points].map((p, i) => (i ? "L" : "M") + x(p.at) + "," + y(p.total)).join("");
  const hovered = active === null ? null : points[active];
  const labelDays = [0, 7, 14, 21, 28].filter((i) => i < count);
  return (
    <figure className="chart spend-chart">
      <div className="chart-plot" ref={box} onMouseLeave={() => setActive(null)}>
        {width > 0 && (
          <svg width={width} height={SPEND_HEIGHT} role="group" aria-label="Spending accumulated this month">
            <defs>
              <clipPath id={clip}>
                <rect x={M.left} y={M.top - 2} width={plotW} height={plotH + 2} />
              </clipPath>
            </defs>
            {axis.map((t, i) => (
              <g key={t}>
                <line x1={M.left} x2={width - M.right} y1={y(t)} y2={y(t)} className="chart-grid" />
                <text x={M.left - 8} y={y(t)} dy="0.32em" textAnchor="end" className="chart-tick">
                  {labels[i]}
                </text>
              </g>
            ))}
            {labelDays.map((i) => (
              <text
                key={i}
                x={x(i / count)}
                y={SPEND_HEIGHT - 8}
                textAnchor={i ? "middle" : "start"}
                className="chart-tick"
              >
                {dayLabel(new Date(first + i * DAY).toISOString().slice(0, 10))}
              </text>
            ))}
            <path d={line + `L${x(end_.at)},${y(0)}L${x(0)},${y(0)}Z`} className="spend-area" />
            <path d={line} className="spend-line" />
            {pace !== null && (
              <g clipPath={`url(#${clip})`}>
                <line x1={x(elapsed)} y1={y(total)} x2={x(1)} y2={y(pace)} className="spend-pace" />
              </g>
            )}
            {pace !== null && (
              <text x={x(1)} y={Math.max(14, y(Math.min(pace, top)) - 8)} textAnchor="end" className="chart-label">
                At this pace {money(pace.toFixed(6))}
              </text>
            )}
            {limit !== null && (
              <g>
                <line x1={M.left} x2={width - M.right} y1={y(limit)} y2={y(limit)} className="spend-limit" />
                <text x={M.left + 6} y={y(limit) - 6} className="chart-label">
                  Limit {money(limit)}
                </text>
              </g>
            )}
            <line x1={M.left} x2={width - M.right} y1={y(0)} y2={y(0)} className="chart-axis" />
            {hovered && <line x1={x(hovered.at)} x2={x(hovered.at)} y1={M.top} y2={y(0)} className="chart-crosshair" />}
            <circle cx={x((hovered ?? end_).at)} cy={y((hovered ?? end_).total)} r={4} className="spend-dot" />
            {!hovered && (
              <text
                x={x(end_.at) + (end_.at > 0.75 ? -10 : 10)}
                y={y(total) - 10}
                textAnchor={end_.at > 0.75 ? "end" : "start"}
                className="chart-value"
              >
                {money(total)}
              </text>
            )}
            {points.map((p, i) => (
              <rect
                key={p.day}
                x={x(i / count)}
                y={M.top}
                width={Math.max(plotW / count, 1)}
                height={plotH}
                className="chart-hit"
                tabIndex={0}
                aria-label={`${dayLabel(p.day)}: ${money(p.spent)} spent, ${money(p.total)} this month`}
                onMouseEnter={() => setActive(i)}
                onFocus={() => setActive(i)}
                onBlur={() => setActive(null)}
              />
            ))}
          </svg>
        )}
        {hovered && (
          <div
            className="chart-tooltip"
            role="status"
            style={{ left: Math.min(Math.max(x(hovered.at), 90), width - 90) }}
          >
            <strong>{dayLabel(hovered.day)}</strong>
            <span>
              <b>{money(hovered.spent)}</b> spent that day
            </span>
            <span>
              <b>{money(hovered.total)}</b> this month
            </span>
          </div>
        )}
      </div>
      <details className="chart-table">
        <summary>Show as table</summary>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">UTC day</th>
                <th scope="col">Spent that day</th>
                <th scope="col">This month</th>
              </tr>
            </thead>
            <tbody>
              {points.map((p) => (
                <tr key={p.day}>
                  <td>{p.day}</td>
                  <td>{money(p.spent)}</td>
                  <td>{money(p.total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
