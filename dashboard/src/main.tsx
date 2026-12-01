import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BookOpen,
  Boxes,
  CalendarClock,
  ChartNoAxesCombined,
  ClipboardCheck,
  Cpu,
  KeyRound,
  LayoutDashboard,
  ListTree,
  LogOut,
  Menu,
  MessageSquareText,
  Moon,
  Plug,
  Settings2,
  ShieldCheck,
  Sun,
  TriangleAlert,
  Webhook,
  Workflow,
  Wrench,
  X,
} from "lucide-react";
import Approvals from "./Approvals";
import Health from "./SystemHealth";
import { loadHealth } from "./health";
import { Agents, AgentDetail } from "./Agents";
import { Runs, RunDetail } from "./Runs";
import { Analytics, Overview, Workers } from "./Operations";
import { BudgetBanner } from "./Budget";
import { Tools } from "./Tools";
import { Webhooks } from "./Webhooks";
import { Schedules } from "./Schedules";
import { Ask } from "./Ask";
import { Logo, Wordmark } from "./brand";
import { navigate, request, tokenSecondsLeft, useResource, type Session, type Workspace } from "./api";
import { Heading, Panel, useAction } from "./ui";
import "@fontsource-variable/inter/wght.css";
import "./styles/index.css";

const groups = [
  {
    label: "Workspace",
    routes: [
      { path: "/", label: "Overview", icon: LayoutDashboard },
      { path: "/ask", label: "Ask", icon: MessageSquareText },
    ],
  },
  {
    label: "Execution",
    routes: [
      { path: "/runs", label: "Runs", icon: ListTree },
      { path: "/approvals", label: "Approvals", icon: ClipboardCheck },
      { path: "/schedules", label: "Schedules", icon: CalendarClock },
    ],
  },
  {
    label: "Build",
    routes: [
      { path: "/agents", label: "Agents", icon: Boxes },
      { path: "/tools", label: "Tools", icon: Wrench },
      { path: "/webhooks", label: "Webhooks", icon: Webhook },
    ],
  },
  {
    label: "Operate",
    routes: [
      { path: "/workers", label: "Workers", icon: Cpu },
      { path: "/analytics", label: "Usage & analytics", icon: ChartNoAxesCombined },
      { path: "/system-health", label: "System health", icon: Activity },
      { path: "/settings", label: "Settings", icon: Settings2 },
    ],
  },
];
const routes = groups.flatMap((group) => group.routes);
type Theme = "system" | "light" | "dark";
// Opt-in only. sessionStorage is scoped to this tab and cleared when the tab closes or on disconnect.
const SAVED_SESSION = "agentos-session";
type Credentials = { tenant: string; token: string };

async function open(credentials: Credentials): Promise<Session> {
  const workspace = await request<Workspace>(credentials, "/workspace");
  return { ...credentials, key: crypto.randomUUID(), workspace };
}

function savedCredentials(): Credentials | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(SAVED_SESSION) ?? "null");
    if (saved?.tenant && saved?.token && (tokenSecondsLeft(saved.token) ?? 1) > 0) return saved;
  } catch {
    /* Ignore an unreadable entry. */
  }
  sessionStorage.removeItem(SAVED_SESSION);
  return null;
}

/** Time left on the access token, compactly: 7h 52m, 12 min, or expired. */
function timeLeft(seconds: number) {
  if (seconds <= 0) return "Expired";
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return minutes + " min";
  const hours = Math.floor(minutes / 60);
  return hours + "h " + String(minutes % 60).padStart(2, "0") + "m";
}

function Connect({ onConnect, inbox }: { onConnect: (s: Session) => void; inbox: boolean }) {
  const action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const credentials = {
      tenant: String(data.get("tenant")).trim(),
      token: String(data.get("token")).trim(),
    };
    const remember = data.get("remember") === "on";
    void action.perform(async () => {
      const session = await open(credentials);
      if (remember) sessionStorage.setItem(SAVED_SESSION, JSON.stringify(credentials));
      onConnect(session);
    });
  }
  return (
    <form className="panel connect" onSubmit={submit}>
      <div className="connect-head">
        <span className="form-icon">
          <Plug size={20} />
        </span>
        <div>
          <h2>{inbox ? "Open a tenant inbox" : "Connect to a workspace"}</h2>
          <p>Use a tenant ID and access token issued by your AgentOS operator.</p>
        </div>
      </div>
      <label>
        Tenant ID
        <input
          name="tenant"
          required
          placeholder="00000000-0000-0000-0000-000000000000"
          autoComplete="off"
          spellCheck={false}
          pattern="[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
        />
      </label>
      <label>
        Access token
        <input type="password" name="token" required autoComplete="off" placeholder="Paste the token" />
      </label>
      <label className="check-label">
        <input type="checkbox" name="remember" />
        Keep me connected in this browser tab
      </label>
      {action.error}
      <button className="primary connect-submit" disabled={action.busy}>
        {action.busy ? "Connecting…" : inbox ? "Open inbox" : "Connect workspace"}
      </button>
      <details className="credentials-help">
        <summary>Where do I get these?</summary>
        <p>On the machine running AgentOS, from the repository folder:</p>
        <pre>python scripts/demo.py</pre>
        <p>
          It prints a tenant ID and a local access token, and adds sample tools, agents and runs. For only a new
          token later, run <code>python scripts/demo.py token</code>.
        </p>
      </details>
    </form>
  );
}

function PendingBadge({ session }: { session: Session }) {
  // Shares the overview query, so the count costs no extra request on the overview page.
  const q = useResource<{ pending_approvals: number }>(session, "/overview");
  const pending = q.data?.pending_approvals ?? 0;
  return pending ? (
    <span className="nav-badge" aria-label={pending + " pending"}>
      {pending > 99 ? "99+" : pending}
    </span>
  ) : null;
}

function ServiceSummary() {
  const health = useQuery({
    queryKey: ["system-health"],
    queryFn: ({ signal }) => loadHealth(signal),
    refetchInterval: 10000,
    retry: false,
  });
  const services = [
    ["api", "Control plane"],
    ["postgresql", "PostgreSQL"],
    ["redis", "Redis"],
    ["jetstream", "NATS JetStream"],
  ] as const;
  return (
    <Panel title="Service availability" action={<Activity size={16} />}>
      <dl className="readings">
        {services.map(([key, name]) => {
          const state = health.data?.[key];
          return (
            <div className="reading-pair" key={key}>
              <dt>{name}</dt>
              <dd>
                <span className={"state state-" + (state === "up" ? "healthy" : "stale")}>
                  {state === "up"
                    ? "Healthy"
                    : state === "down"
                      ? "Unavailable"
                      : state === "unknown"
                        ? "Unknown"
                        : "Checking…"}
                </span>
              </dd>
            </div>
          );
        })}
      </dl>
      <div className="service-link">
        <a className="text-link" href="/system-health">
          Inspect system health
        </a>
      </div>
    </Panel>
  );
}

const FEATURES = [
  {
    icon: Workflow,
    title: "Durable runs",
    text: "Every step is checkpointed, so a run survives worker crashes and resumes where it stopped.",
  },
  {
    icon: ShieldCheck,
    title: "Human approval",
    text: "Protected tool calls wait for a reviewer, bound to the exact arguments the agent proposed.",
  },
  {
    icon: MessageSquareText,
    title: "Ask in plain language",
    text: "Describe what you need and the router hands it to the published agent that fits.",
  },
];

/** The page a visitor sees before connecting: what AgentOS is, the sign-in form and service health. */
function Welcome({ onConnect }: { onConnect: (s: Session) => void }) {
  return (
    <div className="welcome">
      <section className="welcome-hero" aria-labelledby="welcome-title">
        <Logo size={44} />
        <p className="eyebrow">AgentOS workspace</p>
        <h1 id="welcome-title">Run AI agents you can trust in production.</h1>
        <p className="welcome-lead">
          Publish an agent with a model, tools and limits. AgentOS runs it durably, asks a person before risky
          actions and records every step.
        </p>
        <ul className="feature-list">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <li key={title}>
              <span className="feature-icon">
                <Icon size={17} />
              </span>
              <span>
                <strong>{title}</strong>
                <small>{text}</small>
              </span>
            </li>
          ))}
        </ul>
      </section>
      <div className="welcome-side">
        <Connect onConnect={onConnect} inbox={false} />
        <ServiceSummary />
      </div>
    </div>
  );
}

function App() {
  const [path, setPath] = useState(location.pathname);
  const [session, setSession] = useState<Session | null>(null);
  const [restoring, setRestoring] = useState(() => savedCredentials() !== null);
  const [now, setNow] = useState(() => Date.now());
  const [menu, setMenu] = useState(false);
  useEffect(() => {
    const saved = savedCredentials();
    if (!saved) return;
    open(saved)
      .then(setSession)
      .catch(() => sessionStorage.removeItem(SAVED_SESSION))
      .finally(() => setRestoring(false));
  }, []);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15000);
    return () => clearInterval(timer);
  }, []);
  const secondsLeft = session ? tokenSecondsLeft(session.token, now) : null;
  const [theme, setTheme] = useState<Theme>(() => {
    const t = localStorage.getItem("agentos-theme");
    return t === "light" || t === "dark" ? t : "system";
  });
  const [systemDark, setSystemDark] = useState(matchMedia("(prefers-color-scheme: dark)").matches);
  const cache = useQueryClient(),
    content = useRef<HTMLElement>(null),
    menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const onRoute = () => {
      setPath(location.pathname);
      setMenu(false);
      window.scrollTo(0, 0);
      content.current?.focus();
    };
    const media = matchMedia("(prefers-color-scheme: dark)");
    const sync = () => setSystemDark(media.matches);
    window.addEventListener("popstate", onRoute);
    media.addEventListener("change", sync);
    return () => {
      window.removeEventListener("popstate", onRoute);
      media.removeEventListener("change", sync);
    };
  }, []);
  useEffect(() => {
    if (!menu) return;
    const close = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setMenu(false);
      menuButton.current?.focus();
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [menu]);
  const dark = theme === "dark" || (theme === "system" && systemDark);
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("agentos-theme", theme);
  }, [theme, dark]);
  const parts = path.split("/").filter(Boolean),
    base = parts.length ? "/" + parts[0] : "/";
  const route = routes.find((r) => r.path === base);
  const detail =
    parts.length === 2 &&
    ["runs", "agents"].includes(parts[0]) &&
    /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(parts[1]);
  const valid = route && (parts.length < 2 || detail);
  const title = valid
    ? detail
      ? base === "/runs"
        ? "Run details"
        : "Agent configuration"
      : route.label
    : "Page unavailable";
  useEffect(() => {
    document.title = title + " · AgentOS";
  }, [title]);
  function disconnect() {
    if (session) cache.removeQueries({ queryKey: [session.key] });
    sessionStorage.removeItem(SAVED_SESSION);
    setSession(null);
  }
  let page;
  if (!valid)
    page = (
      <>
        <Heading title={title} description="This address does not match a page in the workspace." />
        <a className="text-link" href="/">
          Return to overview
        </a>
      </>
    );
  else if (base === "/system-health") page = <Health />;
  else if (base === "/settings")
    page = (
      <>
        <Heading title="Settings" description="How the dashboard looks, and the workspace you are connected to." />
        <Panel title="Appearance">
          <div className="settings-row">
            <span>
              <label htmlFor="theme">Workspace theme</label>
              <small>System preference follows your operating system.</small>
            </span>
            <select id="theme" value={theme} onChange={(e) => setTheme(e.target.value as Theme)}>
              <option value="system">System preference</option>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
            </select>
          </div>
        </Panel>
        {session ? (
          <Panel title="Workspace connection">
            <dl className="facts">
              <dt>Tenant</dt>
              <dd className="mono">{session.tenant}</dd>
              <dt>Role</dt>
              <dd>{session.workspace.role}</dd>
              <dt>Concurrent runs</dt>
              <dd>{session.workspace.concurrency_limit}</dd>
              <dt>Pending run limit</dt>
              <dd>{session.workspace.pending_limit}</dd>
              <dt>Submissions per minute</dt>
              <dd>{session.workspace.submissions_per_minute}</dd>
              {secondsLeft !== null && (
                <>
                  <dt>Access token</dt>
                  <dd>{secondsLeft > 0 ? "Expires in " + timeLeft(secondsLeft) : "Expired"}</dd>
                </>
              )}
            </dl>
          </Panel>
        ) : (
          <Connect onConnect={setSession} inbox={false} />
        )}
      </>
    );
  else if (!session && restoring)
    page = (
      <p className="feedback" role="status">
        Restoring your workspace connection…
      </p>
    );
  else if (!session && base === "/") page = <Welcome onConnect={setSession} />;
  else if (!session)
    page = (
      <>
        <Heading
          title={title}
          description={
            base === "/approvals"
              ? "Reviewers connect here to decide on tool calls waiting for approval."
              : "Connect to a workspace to open this page."
          }
        />
        <div className="connect-only">
          <Connect onConnect={setSession} inbox={base === "/approvals"} />
        </div>
      </>
    );
  else if (base === "/agents")
    page = detail ? <AgentDetail session={session} id={parts[1]} /> : <Agents session={session} />;
  else if (base === "/runs")
    page = detail ? <RunDetail session={session} id={parts[1]} /> : <Runs session={session} />;
  else if (base === "/workers") page = <Workers session={session} />;
  else if (base === "/analytics") page = <Analytics session={session} />;
  else if (base === "/approvals") page = <Approvals session={session} />;
  else if (base === "/tools") page = <Tools session={session} />;
  else if (base === "/webhooks") page = <Webhooks session={session} />;
  else if (base === "/schedules") page = <Schedules session={session} />;
  else if (base === "/ask") page = <Ask session={session} />;
  else page = <Overview session={session} />;
  const expiring = secondsLeft !== null && secondsLeft < 300;
  return (
    <div
      className="shell"
      data-menu={menu ? "open" : "closed"}
      onClick={(e) => {
        const a = (e.target as HTMLElement).closest("a");
        if (
          !a ||
          e.defaultPrevented ||
          e.ctrlKey ||
          e.metaKey ||
          e.shiftKey ||
          e.altKey ||
          e.button !== 0 ||
          a.origin !== location.origin ||
          a.target ||
          a.hash ||
          a.pathname === "/docs"
        )
          return;
        e.preventDefault();
        setMenu(false);
        navigate(a.pathname + a.search);
      }}
    >
      <a className="skip" href="#workspace">
        Skip to content
      </a>
      <aside className="sidebar" id="sidebar">
        <div className="sidebar-inner">
          <div className="sidebar-top">
            <a className="brand" href="/" aria-label="AgentOS overview">
              <Wordmark />
            </a>
            <button className="icon-button menu-close" aria-label="Close navigation" onClick={() => setMenu(false)}>
              <X size={18} />
            </button>
          </div>
          {session && (
            <div className="workspace-card">
              <span className="workspace-avatar" aria-hidden="true">
                {session.workspace.slug.slice(0, 1).toUpperCase()}
              </span>
              <span className="workspace-meta">
                <strong className="workspace-name">{session.workspace.slug}</strong>
                <small>{session.workspace.role}</small>
              </span>
            </div>
          )}
          <nav aria-label="Workspace">
            {groups.map((group) => (
              <div className="nav-group" key={group.label}>
                <span className="nav-label" aria-hidden="true">
                  {group.label}
                </span>
                {group.routes.map(({ path: p, label, icon: Icon }) => (
                  <a
                    href={p}
                    key={p}
                    aria-current={base === p ? "page" : undefined}
                    className={base === p ? "selected" : ""}
                  >
                    <Icon size={17} />
                    <span className="nav-text">{label}</span>
                    {p === "/approvals" && session && <PendingBadge session={session} />}
                  </a>
                ))}
              </div>
            ))}
          </nav>
          <a className="api-link" href="/docs">
            <BookOpen size={17} />
            API reference
          </a>
        </div>
      </aside>
      <div className="scrim" aria-hidden="true" onClick={() => setMenu(false)} />
      <main id="workspace" tabIndex={-1} ref={content}>
        <header className="topbar">
          <button
            ref={menuButton}
            className="icon-button menu-button"
            aria-label="Open navigation"
            aria-expanded={menu}
            aria-controls="sidebar"
            onClick={() => setMenu(true)}
          >
            <Menu size={19} />
          </button>
          <a className="topbar-brand" href="/" aria-label="AgentOS overview">
            <Logo size={26} />
          </a>
          <div className="crumbs">
            <span>{session ? session.workspace.slug : "Workspace"}</span>
            <span aria-hidden="true">/</span>
            <b>{title}</b>
          </div>
          <div className="session-tools">
            {session && secondsLeft !== null && (
              <span
                className={"token-chip" + (expiring ? " expiring" : "")}
                title={
                  "The access token " +
                  (secondsLeft > 0 ? "expires at " : "expired at ") +
                  new Date(now + secondsLeft * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
                }
              >
                <KeyRound size={14} />
                {timeLeft(secondsLeft)}
              </span>
            )}
            <button
              className="icon-button ghost"
              aria-label={dark ? "Use light theme" : "Use dark theme"}
              title={dark ? "Use light theme" : "Use dark theme"}
              onClick={() => setTheme(dark ? "light" : "dark")}
            >
              {dark ? <Sun size={17} /> : <Moon size={17} />}
            </button>
            {session && (
              <button className="icon-button ghost" aria-label="Disconnect" title="Disconnect" onClick={disconnect}>
                <LogOut size={17} />
              </button>
            )}
          </div>
        </header>
        {expiring && (
          <div className="token-banner" role="alert">
            <TriangleAlert size={17} />
            <span>
              {secondsLeft > 0
                ? `Your access token expires in ${Math.max(1, Math.ceil(secondsLeft / 60))} min. Issue a new one with the operator token command and reconnect.`
                : "Your access token has expired. Issue a new one with the operator token command and reconnect."}
            </span>
            <button className="refresh" onClick={disconnect}>
              Reconnect
            </button>
          </div>
        )}
        {session && <BudgetBanner s={session} />}
        <section className="content" key={(session?.key ?? "guest") + path}>
          {page}
        </section>
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={new QueryClient()}>
    <App />
  </QueryClientProvider>,
);
