"use client";

import {
  Activity,
  Bot,
  Cable,
  FolderGit2,
  History,
  LayoutDashboard,
  MessageSquare,
  Moon,
  Pause,
  Play,
  Plus,
  Stamp,
  Sun,
  TriangleAlert,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { type FormEvent, type ReactNode, Suspense, useEffect, useState } from "react";
import { get, refresh, send, signIn, useAction, useApi } from "@/lib/api";
import { bytes } from "@/lib/format";
import { Live, useConnection } from "@/lib/live";
import type { State } from "@/lib/types";
import { t } from "@/strings/ru";
import { Bell } from "./Bell";
import css from "./shell.module.css";
import { ActionButton, ErrorNote, Field, Pending, StateIcon } from "./ui";

const PAGES = [
  { href: "/", name: t.shell.overview, icon: LayoutDashboard },
  { href: "/chat/", name: t.shell.chat, icon: MessageSquare },
  { href: "/approvals/", name: t.shell.approvals, icon: Stamp },
  { href: "/projects/", name: t.shell.projects, icon: FolderGit2 },
  { href: "/agents/", name: t.shell.agents, icon: Bot },
  { href: "/integrations/", name: t.orbit.title, icon: Cable },
  { href: "/history/", name: t.shell.history, icon: History },
];

const OTHER_PAGES: Record<string, string> = {
  "/new/": t.shell.newObjective,
  "/objective/": t.history.objective,
  "/run/": t.shell.run,
};

export const useOverview = () => useApi<State>("/api/state");

/** Signs in with the key from the link, which `nexus serve` prints. The part after # never leaves the browser. */
function signInFromLink(): void {
  const key = new URLSearchParams(location.hash.slice(1)).get("token");
  if (!key) return;
  history.replaceState(null, "", location.pathname + location.search);
  signIn(key);
  refresh();
}

export function Shell({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    signInFromLink();
    setReady(true);
    // In a tab that shows NEXUS already, the link changes only the part after #, and the page stays.
    addEventListener("hashchange", signInFromLink);
    return () => removeEventListener("hashchange", signInFromLink);
  }, []);
  return ready ? (
    <Suspense>
      <SignedIn>{children}</SignedIn>
    </Suspense>
  ) : null;
}

function SignedIn({ children }: { children: ReactNode }) {
  const { data, error } = useOverview();
  if (error?.status === 401) return <Login />;
  return (
    <Live>
      <a className={`btn ${css.skip}`} href="#content">
        {t.shell.skip}
      </a>
      <div className={css.shell}>
        <Side state={data} />
        <main id="content" className={css.main} tabIndex={-1}>
          <Notices state={data} />
          {data ? (
            children
          ) : (
            <div className="page">
              <Pending error={error} />
            </div>
          )}
        </main>
      </div>
    </Live>
  );
}

function Side({ state }: { state?: State }) {
  const path = usePathname();
  const shown = useSearchParams().get("id");
  const offline = useConnection() === "offline";
  const waiting = state?.approvals.length ?? 0;
  const active = state?.objectives.filter((o) => !["accepted", "cancelled"].includes(o.state)) ?? [];
  const place =
    (path === "/objective/" && state?.objectives.find((o) => o.id === shown)?.title) ||
    PAGES.find((p) => p.href === path)?.name ||
    OTHER_PAGES[path];
  useEffect(() => {
    document.title = `${waiting ? `(${waiting}) ` : ""}${place ? `${place} · ` : ""}NEXUS`;
  }, [waiting, place]);
  return (
    <div className={css.side}>
      <Link href="/" className={css.brand}>
        <Mark />
        NEXUS
      </Link>
      <Link href="/new/" className="btn primary">
        <Plus size={16} aria-hidden />
        {t.shell.newObjective}
      </Link>
      <nav className={css.nav} aria-label={t.shell.nav}>
        {PAGES.map(({ href, name, icon: Icon }) => (
          <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>
            <Icon size={16} aria-hidden />
            <span>{name}</span>
            {href === "/approvals/" && waiting > 0 && <span className={css.badge}>{waiting}</span>}
          </Link>
        ))}
      </nav>
      {active.length > 0 && (
        <div className={css.group}>
          <h2>{t.shell.active}</h2>
          <nav className={css.nav} aria-label={t.shell.active}>
            {active.slice(0, 12).map((o) => (
              <Link
                key={o.id}
                href={`/objective/?id=${o.id}`}
                aria-current={path === "/objective/" && shown === o.id ? "page" : undefined}
              >
                <StateIcon code={o.held ? "paused" : o.waits ? "waiting" : o.state} />
                <span className="clip">{o.title}</span>
              </Link>
            ))}
          </nav>
        </div>
      )}
      <div className={css.foot}>
        {state && (
          <div className={css.engine}>
            <i className={`${css.dot} ${offline || !state.system.running ? css.off : state.system.paused ? css.held : ""}`} />
            <span>{offline ? t.shell.noConnection : engineState(state)}</span>
            <PauseButton paused={state.system.paused} />
          </div>
        )}
        <div className={css.tools}>
          {state && <DiagnosticsLink errors={state.system.errors_count} />}
          <Bell approvals={state?.approvals} />
          <ThemeButton />
        </div>
      </div>
    </div>
  );
}

/** The service in one word. */
export const engineState = ({ system }: State) =>
  !system.running ? t.shell.engineOff : system.paused ? t.shell.enginePaused : t.shell.engineOn;

/** Stops all agents with a checkpoint, or lets them go on. */
function PauseButton({ paused }: { paused: boolean }) {
  const Icon = paused ? Play : Pause;
  const help = paused ? t.shell.resumeAll : t.shell.pauseAll;
  return (
    <ActionButton
      className={`btn small ${css.pause}`}
      aria-label={help}
      title={help}
      action={() => send(`/api/system/${paused ? "resume" : "pause"}`)}
    >
      <Icon size={14} aria-hidden />
      <span>{paused ? t.shell.resume : t.shell.pause}</span>
    </ActionButton>
  );
}

function DiagnosticsLink({ errors }: { errors: number }) {
  const help = errors ? `${t.shell.diagnostics}: ${t.shell.errors(errors)}` : t.shell.diagnostics;
  return (
    <Link
      href="/agents/#diagnostics"
      className={`btn small quiet ${css.diagnostics} ${errors ? css.alarm : ""}`}
      aria-label={help}
      title={help}
    >
      <Activity size={16} aria-hidden />
      <span>{t.shell.diagnostics}</span>
      {errors > 0 && <b>{errors > 99 ? "99+" : errors}</b>}
    </Link>
  );
}

/** Two lanes and the handover between them: the same figure as in the timeline of an objective. */
function Mark() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" strokeWidth="2.75" strokeLinecap="round" aria-hidden>
      <path d="M3 15V3M15 15V3" stroke="currentColor" />
      <path d="M3 3l12 12" stroke="var(--accent)" />
    </svg>
  );
}

function ThemeButton() {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme ?? "dark");
  const next = theme === "dark" ? "light" : "dark";
  const name = next === "light" ? t.shell.toLight : t.shell.toDark;
  return (
    <button
      type="button"
      className="btn quiet icon"
      aria-label={name}
      title={name}
      onClick={() => {
        document.documentElement.dataset.theme = next;
        localStorage.setItem("theme", next);
        setTheme(next);
      }}
    >
      {next === "light" ? <Sun size={16} /> : <Moon size={16} />}
    </button>
  );
}

function Notices({ state }: { state?: State }) {
  const connection = useConnection();
  const text =
    connection === "offline"
      ? t.shell.offline
      : state && !state.system.running
        ? t.shell.engineOffHelp
        : state && state.system.disk_free < 1e9
          ? t.shell.diskFull(bytes(state.system.disk_free))
          : undefined;
  return (
    <>
      {text && (
        <p className={css.notice} role="status">
          <TriangleAlert size={16} color="var(--warn)" aria-hidden />
          {text}
        </p>
      )}
      {state?.system.paused && (
        <div className={css.notice} data-paused>
          <Pause size={16} color="var(--warn)" aria-hidden />
          <span role="status">{t.shell.pausedHelp}</span>
          <PauseButton paused />
        </div>
      )}
    </>
  );
}

function Login() {
  const { run, busy, error } = useAction();
  const [token, setToken] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const key = token.split("token=").pop() ?? ""; // the whole link works too
    void run(async () => {
      signIn(key);
      await get("/api/state"); // refuses a wrong key
      refresh();
    });
  };
  return (
    <div className={css.login}>
      <form onSubmit={submit}>
        <h1>{t.login.title}</h1>
        <p className="muted">
          {t.login.text} <code>nexus link</code>
          {t.login.orKey}
        </p>
        <Field name={t.login.token}>
          <input
            className="input mono"
            type="password"
            autoComplete="current-password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        </Field>
        <ErrorNote>{error}</ErrorNote>
        <button type="submit" className="btn primary" disabled={busy || !token}>
          {t.login.submit}
        </button>
      </form>
    </div>
  );
}
