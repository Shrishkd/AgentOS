import { useEffect, useState, type FormEvent } from "react";
import { CalendarClock, History, Pause, Pencil, Play, Plus, Trash2, Zap } from "lucide-react";
import {
  canWrite,
  navigate,
  request,
  short,
  time,
  usePages,
  type Agent,
  type Run,
  type Schedule,
  type ScheduleFire,
  type SchedulePreview,
  type Session,
  type Version,
} from "./api";
import { Heading, More, Panel, ResultState, Status, Table, useAction } from "./ui";

type Preset = "hourly" | "daily" | "weekdays" | "weekly" | "monthly" | "custom";
interface When {
  preset: Preset;
  minute: string;
  clock: string;
  weekday: string;
  date: string;
  custom: string;
}
const PRESETS: { id: Preset; label: string }[] = [
  { id: "daily", label: "Every day" },
  { id: "weekdays", label: "Weekdays" },
  { id: "weekly", label: "Every week" },
  { id: "monthly", label: "Every month" },
  { id: "hourly", label: "Every hour" },
  { id: "custom", label: "Custom cron" },
];
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const REASONS: Record<NonNullable<ScheduleFire["reason"]>, string> = {
  overlap: "the previous run was still active",
  version_unavailable: "the agent had no published version to run",
  budget_exhausted: "the monthly budget was used up",
  quota_exceeded: "the workspace's pending run limit was reached",
};
const pad = (n: number) => String(n).padStart(2, "0");

/** The cron expression a preset and its fields describe. */
export function cronFor(w: When): string {
  const [hour, minute] = w.clock.split(":").map(Number);
  switch (w.preset) {
    case "hourly":
      return `${Number(w.minute)} * * * *`;
    case "daily":
      return `${minute} ${hour} * * *`;
    case "weekdays":
      return `${minute} ${hour} * * 1-5`;
    case "weekly":
      return `${minute} ${hour} * * ${w.weekday}`;
    case "monthly":
      return `${minute} ${hour} ${Number(w.date)} * *`;
    default:
      return w.custom.trim().replace(/\s+/g, " ");
  }
}

/** The preset that writes an expression, so a schedule opens for editing with familiar fields. */
export function presetOf(cron: string): When {
  const base: When = { preset: "custom", minute: "0", clock: "09:00", weekday: "1", date: "1", custom: cron };
  const at = (h: string, m: string) => pad(Number(h)) + ":" + pad(Number(m));
  let match;
  if ((match = /^(\d{1,2}) \* \* \* \*$/.exec(cron))) return { ...base, preset: "hourly", minute: match[1] };
  if ((match = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(cron)))
    return { ...base, preset: "daily", clock: at(match[2], match[1]) };
  if ((match = /^(\d{1,2}) (\d{1,2}) \* \* 1-5$/.exec(cron)))
    return { ...base, preset: "weekdays", clock: at(match[2], match[1]) };
  if ((match = /^(\d{1,2}) (\d{1,2}) \* \* ([0-6])$/.exec(cron)))
    return { ...base, preset: "weekly", clock: at(match[2], match[1]), weekday: match[3] };
  if ((match = /^(\d{1,2}) (\d{1,2}) (\d{1,2}) \* \*$/.exec(cron)))
    return { ...base, preset: "monthly", clock: at(match[2], match[1]), date: match[3] };
  return base;
}

/** "in 5 min", "in 3 h", "in 2 days": how far away a time is. */
export function fromNow(iso: string, now = Date.now()) {
  const minutes = Math.round((Date.parse(iso) - now) / 60000);
  if (minutes < 1) return "now";
  if (minutes < 60) return `in ${minutes} min`;
  if (minutes < 48 * 60) return `in ${Math.round(minutes / 60)} h`;
  return `in ${Math.round(minutes / 1440)} days`;
}

const zoned = (iso: string, zone: string) =>
  new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: zone,
  });
// Browsers report some zones by names the IANA database has since replaced. Both work, but people
// expect the current ones.
const CURRENT: Record<string, string> = {
  "Asia/Calcutta": "Asia/Kolkata",
  "Asia/Katmandu": "Asia/Kathmandu",
  "Asia/Saigon": "Asia/Ho_Chi_Minh",
  "Asia/Rangoon": "Asia/Yangon",
  "Africa/Asmera": "Africa/Asmara",
  "America/Godthab": "America/Nuuk",
  "Atlantic/Faeroe": "Atlantic/Faroe",
  "Europe/Kiev": "Europe/Kyiv",
  "Pacific/Ponape": "Pacific/Pohnpei",
  "Pacific/Truk": "Pacific/Chuuk",
};
const current = (zone: string) => CURRENT[zone] ?? zone;
const browserZone = current(Intl.DateTimeFormat().resolvedOptions().timeZone);
const ZONES = [...new Set(["UTC", browserZone, ...Intl.supportedValuesOf("timeZone").map(current).sort()])];

/** The expression in words and its next times, checked by the API as the form changes. */
function usePreview(s: Session, cron: string, zone: string) {
  const [state, setState] = useState<{ preview?: SchedulePreview; error?: string }>({});
  useEffect(() => {
    if (!cron) return setState({});
    const controller = new AbortController();
    const timer = setTimeout(() => {
      request<SchedulePreview>(
        s,
        "/schedules/preview?cron=" + encodeURIComponent(cron) + "&timezone=" + encodeURIComponent(zone),
        { signal: controller.signal },
      ).then(
        (preview) => setState({ preview }),
        (e: Error) => controller.signal.aborted || setState({ error: e.message }),
      );
    }, 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [s, cron, zone]);
  return state;
}

function VersionPicker({
  s,
  agent,
  value,
  onChange,
}: {
  s: Session;
  agent: string;
  value: string;
  onChange: (v: string) => void;
}) {
  const versions = usePages<Version>(s, "/agents/" + agent + "/versions", 30000);
  const published = (versions.data?.pages.flatMap((p) => p.items) ?? []).filter((v) => v.state === "PUBLISHED");
  return (
    <label>
      Version
      <select aria-label="Version" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Newest published version</option>
        {published.map((v) => (
          <option key={v.id} value={v.id}>
            Version {v.number} ({v.provider} / {v.model})
          </option>
        ))}
        {value && !published.some((v) => v.id === value) && <option value={value}>Pinned version {short(value)}</option>}
      </select>
    </label>
  );
}

function ScheduleForm({
  s,
  schedule,
  agentHint,
  done,
  cancel,
}: {
  s: Session;
  schedule?: Schedule;
  agentHint?: string;
  done: () => void;
  cancel: () => void;
}) {
  const agents = usePages<Agent>(s, "/agents", 30000);
  const [agent, setAgent] = useState(schedule?.agent_id ?? agentHint ?? ""),
    [version, setVersion] = useState(schedule?.agent_version_id ?? ""),
    [when, setWhen] = useState<When>(() =>
      schedule ? presetOf(schedule.cron) : { ...presetOf(""), preset: "weekdays" as Preset },
    ),
    [zone, setZone] = useState(schedule?.timezone ?? browserZone),
    [input, setInput] = useState(JSON.stringify(schedule?.input ?? { text: "Write today's summary." }, null, 2)),
    action = useAction();
  const cron = cronFor(when),
    preview = usePreview(s, cron, zone);
  const set = (change: Partial<When>) => setWhen({ ...when, ...change });
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    void action.perform(async () => {
      let parsed;
      try {
        parsed = JSON.parse(input);
      } catch {
        throw new Error("Enter valid JSON for the run input.");
      }
      if (parsed === null || Array.isArray(parsed) || typeof parsed !== "object")
        throw new Error("Run input must be a JSON object.");
      const body: Record<string, unknown> = {
        name: String(f.get("name")).trim(),
        agent_version_id: version || null,
        cron,
        timezone: zone,
        input: parsed,
        overlap: f.get("overlap") === "on" ? "skip" : "allow",
      };
      if (schedule) {
        for (const key of Object.keys(body))
          if (JSON.stringify(body[key]) === JSON.stringify(schedule[key as keyof Schedule])) delete body[key];
        if (!Object.keys(body).length) return cancel();
      } else {
        body.agent_id = agent;
        if (!version) delete body.agent_version_id;
      }
      await request<Schedule>(s, schedule ? "/schedules/" + schedule.id : "/schedules", {
        method: schedule ? "PATCH" : "POST",
        body: JSON.stringify(body),
      });
      done();
    });
  }
  const agentList = agents.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <form className="editor http-form schedule-form" onSubmit={submit} aria-label={schedule ? "Edit schedule" : "New schedule"}>
      <h3>{schedule ? "Edit " + schedule.name : "New schedule"}</h3>
      <div className="form-grid">
        <label>
          Name
          <input name="name" required maxLength={128} defaultValue={schedule?.name} placeholder="Morning digest" />
        </label>
        <label>
          Agent
          <select
            aria-label="Agent"
            value={agent}
            required
            disabled={!!schedule}
            onChange={(e) => {
              setAgent(e.target.value);
              setVersion("");
            }}
          >
            <option value="">Choose an agent</option>
            {agentList.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        {agent && <VersionPicker s={s} agent={agent} value={version} onChange={setVersion} />}
      </div>
      <fieldset className="choice-group when-group">
        <legend>When</legend>
        <div className="form-grid">
          <label>
            Repeat
            <select aria-label="Repeat" value={when.preset} onChange={(e) => set({ preset: e.target.value as Preset })}>
              {PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          {when.preset === "hourly" && (
            <label>
              Minute past the hour
              <input
                type="number"
                min={0}
                max={59}
                required
                value={when.minute}
                onChange={(e) => set({ minute: e.target.value })}
              />
            </label>
          )}
          {when.preset === "weekly" && (
            <label>
              Day
              <select aria-label="Day" value={when.weekday} onChange={(e) => set({ weekday: e.target.value })}>
                {WEEKDAYS.map((day, i) => (
                  <option key={day} value={String(i)}>
                    {day}
                  </option>
                ))}
              </select>
            </label>
          )}
          {when.preset === "monthly" && (
            <label>
              Day of the month
              <input
                type="number"
                min={1}
                max={31}
                required
                value={when.date}
                onChange={(e) => set({ date: e.target.value })}
              />
            </label>
          )}
          {["daily", "weekdays", "weekly", "monthly"].includes(when.preset) && (
            <label>
              Time
              <input type="time" required value={when.clock} onChange={(e) => set({ clock: e.target.value })} />
            </label>
          )}
          {when.preset === "custom" && (
            <label>
              Cron expression
              <input
                required
                spellCheck={false}
                className="mono"
                value={when.custom}
                onChange={(e) => set({ custom: e.target.value })}
                placeholder="*/30 8-18 * * 1-5"
              />
            </label>
          )}
          <label>
            Time zone
            <select aria-label="Time zone" value={zone} onChange={(e) => setZone(e.target.value)}>
              {ZONES.map((z) => (
                <option key={z} value={z}>
                  {z.replaceAll("_", " ")}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="schedule-preview" aria-live="polite" aria-label="Schedule preview">
          {preview.error ? (
            <p className="availability warn">{preview.error}</p>
          ) : preview.preview ? (
            <>
              <p>
                <strong>{preview.preview.description}</strong> <code>{preview.preview.cron}</code>
              </p>
              <p className="hint">
                Next: {preview.preview.next_runs.slice(0, 3).map((t) => zoned(t, zone)).join(" · ")}
                {zone !== browserZone && " (" + zone.replaceAll("_", " ") + ")"}
              </p>
            </>
          ) : (
            <p className="hint">Checking the schedule…</p>
          )}
        </div>
      </fieldset>
      <label>
        Run input (JSON)
        <textarea value={input} onChange={(e) => setInput(e.target.value)} required spellCheck={false} />
      </label>
      <label className="check-label">
        <input type="checkbox" name="overlap" defaultChecked={schedule?.overlap !== "allow"} />
        Skip a time while the previous run is still active
      </label>
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy || !agent || !!preview.error}>
          {schedule ? "Save changes" : "Create schedule"}
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** What happened at one scheduled time, in words. */
function FireResult({ fire }: { fire: ScheduleFire }) {
  if (fire.outcome === "started" && fire.run_id)
    return (
      <span className="fire-result">
        {fire.manual ? "Run now started" : "Started"}{" "}
        <a className="mono" href={"/runs/" + fire.run_id} title={fire.run_id}>
          {short(fire.run_id)}
        </a>
        {fire.run_status && <Status value={fire.run_status} />}
      </span>
    );
  if (fire.outcome === "missed")
    return <span className="fire-result">Missed: AgentOS was not running within an hour of this time</span>;
  return <span className="fire-result">Skipped: {fire.reason ? REASONS[fire.reason] : "no run started"}</span>;
}

function Fires({ s, schedule }: { s: Session; schedule: Schedule }) {
  const fires = usePages<ScheduleFire>(s, "/schedules/" + schedule.id + "/fires", 10000);
  const items = fires.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="deliveries" role="region" aria-label={"History of " + schedule.name}>
      <ResultState query={fires} />
      {fires.data && (
        <Table
          headers={["Scheduled for", "Result"]}
          empty="Nothing has run yet. Use Run now to try the schedule."
          rows={items.map((f, i) => ({
            key: f.id ?? String(i),
            cells: [time(f.scheduled_for), <FireResult fire={f} />],
          }))}
        />
      )}
      <More query={fires} />
    </div>
  );
}

function ScheduleCard({ s, schedule, refresh }: { s: Session; schedule: Schedule; refresh: () => void }) {
  const [mode, setMode] = useState<"edit" | "delete" | null>(null),
    [open, setOpen] = useState(false),
    action = useAction();
  const writable = canWrite(s);
  function act(path: string, method: string, body?: unknown) {
    void action.perform(async () => {
      const result = await request<Schedule | Run>(s, "/schedules/" + schedule.id + path, {
        method,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (path === "/run") navigate("/runs/" + (result as Run).id);
      else refresh();
    });
  }
  return (
    <article className="mcp-server schedule" aria-labelledby={"schedule-" + schedule.id}>
      <div className="tool-card-head">
        <span className="tool-icon">
          <CalendarClock size={18} />
        </span>
        <h3 id={"schedule-" + schedule.id}>{schedule.name}</h3>
        <span className={"state state-" + (schedule.enabled ? "enabled" : "disabled")}>
          {schedule.enabled ? "Active" : "Paused"}
        </span>
      </div>
      <p className="schedule-when">
        <strong>{schedule.description}</strong> <span className="muted">{schedule.timezone.replaceAll("_", " ")}</span>
      </p>
      <p className="hint">
        <span>
          Runs <a href={"/agents/" + schedule.agent_id}>{schedule.agent_name}</a>,{" "}
          {schedule.agent_version_number ? "version " + schedule.agent_version_number : "its newest published version"}
          {schedule.overlap === "allow" ? ". Runs may overlap." : ", one run at a time."}
        </span>
      </p>
      <dl className="schedule-facts">
        <div>
          <dt>Next run</dt>
          <dd>
            {schedule.next_run_at ? (
              <>
                {zoned(schedule.next_run_at, schedule.timezone)}
                <small> {fromNow(schedule.next_run_at)}</small>
              </>
            ) : (
              "Paused"
            )}
          </dd>
        </div>
        <div>
          <dt>Last time</dt>
          <dd>{schedule.last_fire ? <FireResult fire={schedule.last_fire} /> : "Not run yet"}</dd>
        </div>
      </dl>
      {mode === "edit" && (
        <ScheduleForm
          s={s}
          schedule={schedule}
          done={() => {
            setMode(null);
            refresh();
          }}
          cancel={() => setMode(null)}
        />
      )}
      {mode === "delete" && (
        <div className="confirm-delete" role="group" aria-label={"Delete " + schedule.name}>
          <p>Delete this schedule and its history? Runs it started remain.</p>
          <button
            className="refresh danger"
            disabled={action.busy}
            onClick={() =>
              void action.perform(async () => {
                await request(s, "/schedules/" + schedule.id, { method: "DELETE" });
                refresh();
              })
            }
          >
            Delete
          </button>
          <button className="refresh" onClick={() => setMode(null)}>
            Keep
          </button>
        </div>
      )}
      {!mode && (
        <div className="actions webhook-actions">
          {writable && (
            <>
              <button className="refresh" disabled={action.busy} onClick={() => act("/run", "POST")}>
                <Zap size={15} /> Run now
              </button>
              <button
                className="refresh"
                disabled={action.busy}
                onClick={() => act("", "PATCH", { enabled: !schedule.enabled })}
              >
                {schedule.enabled ? <Pause size={15} /> : <Play size={15} />} {schedule.enabled ? "Pause" : "Resume"}
              </button>
              <button className="refresh" onClick={() => setMode("edit")}>
                <Pencil size={15} /> Edit
              </button>
            </>
          )}
          <button className="refresh" aria-expanded={open} onClick={() => setOpen(!open)}>
            <History size={15} /> {open ? "Hide history" : "History"}
          </button>
          {writable && (
            <button className="refresh icon-button" aria-label={"Delete " + schedule.name} onClick={() => setMode("delete")}>
              <Trash2 size={15} />
            </button>
          )}
        </div>
      )}
      {action.error}
      {open && <Fires s={s} schedule={schedule} />}
    </article>
  );
}

export function Schedules({ session: s }: { session: Session }) {
  const agentHint = new URLSearchParams(location.search).get("agent") ?? undefined;
  const [adding, setAdding] = useState(!!agentHint && canWrite(s));
  const schedules = usePages<Schedule>(s, "/schedules", 15000);
  const items = schedules.data?.pages.flatMap((p) => p.items) ?? [];
  const refresh = () => void schedules.refetch();
  return (
    <>
      <Heading title="Schedules">
        {canWrite(s) && !adding && (
          <button className="primary" onClick={() => setAdding(true)}>
            <Plus size={16} /> New schedule
          </button>
        )}
      </Heading>
      <p className="context-line">
        A schedule starts an agent&apos;s run at set times in a time zone you choose. Each time starts at most one run.
      </p>
      <Panel title="Schedules">
        <div className="http-tools">
          {adding && (
            <ScheduleForm
              s={s}
              agentHint={agentHint}
              done={() => {
                setAdding(false);
                refresh();
              }}
              cancel={() => setAdding(false)}
            />
          )}
          <ResultState query={schedules} />
          {schedules.data && !items.length && !adding && (
            <p className="hint">
              No schedules yet.{" "}
              {canWrite(s)
                ? "Create one to run an agent every morning, each weekday or every hour."
                : "A developer or administrator can create one."}
            </p>
          )}
        </div>
        {items.length > 0 && (
          <div className="mcp-servers">
            {items.map((schedule) => (
              <ScheduleCard key={schedule.id} s={s} schedule={schedule} refresh={refresh} />
            ))}
          </div>
        )}
        <More query={schedules} />
      </Panel>
    </>
  );
}
