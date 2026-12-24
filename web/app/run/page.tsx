"use client";

import {
  CircleCheck,
  CircleX,
  Gauge,
  Info,
  ListChecks,
  type LucideIcon,
  MessageSquare,
  Play,
  Square,
  SquareCheck,
  Terminal,
  TriangleAlert,
} from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { type ChangeEvent, type FormEvent, useEffect, useRef, useState } from "react";
import { actorOf, objectiveUrl, runUrl } from "@/components/blocks";
import { DiffView } from "@/components/Diff";
import { useOverview } from "@/components/Shell";
import { ReviewResult } from "@/components/TaskPanel";
import {
  ActionButton,
  CopyButton,
  Elapsed,
  Empty,
  ErrorNote,
  Field,
  Pending,
  Section,
  StateBadge,
  StateIcon,
  Switch,
  Time,
} from "@/components/ui";
import { ApiError, download, get, getLog, send, useAction, useApi } from "@/lib/api";
import { bytes, commit, count, money, percent, upper } from "@/lib/format";
import { onActivity } from "@/lib/live";
import { label } from "@/lib/text";
import type { Handoff, RunDetail, RunEvent } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

type View = "events" | "brief" | "changes" | "log";

export default function RunPage() {
  const params = useSearchParams();
  const id = params.get("id");
  const { data: run, error } = useApi<RunDetail>(id && `/api/runs/${id}`);
  const { data: state } = useOverview();
  if (!run || run.id !== id) {
    return (
      <div className="page">
        <Pending error={id ? error : { message: t.run.missing }} missing={t.run.missing} />
      </div>
    );
  }
  const adapter = state?.agents.find((a) => a.id === run.agent_id)?.adapter;
  const settings = state?.projects.find((p) => p.id === run.project_id)?.settings;
  return (
    <OneRun
      key={run.id}
      run={run}
      byHand={adapter === "manual"}
      hasSetup={Boolean(settings?.setup?.length)}
      asked={params.get("view") as View | null}
    />
  );
}

function OneRun(props: { run: RunDetail; byHand: boolean; hasSetup: boolean; asked: View | null }) {
  const { run, byHand, asked } = props;
  const isCheck = run.kind === "verify";
  const setupFailed = run.outcome === "setup_failed"; // the agent was never started, only this has something to tell
  const [view, setView] = useState<View>(asked ?? (setupFailed ? "log" : "events"));
  const active = run.state !== "finished";
  const words: Partial<Record<View, string>> = isCheck
    ? { events: t.run.result, log: t.run.log }
    : {
        ...(byHand ? {} : { events: t.run.events }),
        ...(run.handoff ? { brief: t.run.brief } : {}),
        ...(run.kind === "work" ? { changes: t.run.changes } : {}),
        ...(byHand ? {} : { log: t.run.log }),
      };
  const shown = view in words ? view : (Object.keys(words)[0] as View);
  return (
    <div className="page">
      <header>
        <p className={css.crumb}>
          <Link href={objectiveUrl(run.objective_id, run.task_id)}>
            {run.objective_title}
            {run.task_key && `, ${run.task_key}`}
          </Link>
        </p>
        <h1>
          {upper(label("run_kind", run.kind))}, {actorOf(run)}
        </h1>
        {run.verification ? (
          <span className="row" style={{ gap: 6 }}>
            <StateIcon code={run.verification.passed ? "passed" : "partly"} />
            {t.run.checksPassed(run.verification.results.filter((r) => r.passed).length, run.verification.results.length)}
          </span>
        ) : (
          <StateBadge section={active ? "run_state" : "outcome"} code={active ? run.state : (run.outcome ?? "")} />
        )}
        {run.stop_intent && active && <span className="muted">{label("stop_intent", run.stop_intent)}</span>}
        {active && run.kind === "work" && !byHand && (
          <div className="row wrap" style={{ marginLeft: "auto" }}>
            <Link className="btn" href={objectiveUrl(run.objective_id, run.task_id)}>
              {t.run.manage}
            </Link>
            <ActionButton
              action={() => send(`/api/runs/${run.id}/simulate-quota`)}
              confirm={{ title: t.run.drill, text: t.run.drillText }}
            >
              {t.run.drill}
            </ActionButton>
          </div>
        )}
      </header>
      {active && byHand && run.state === "running" && <Manual run={run} />}
      <div className={css.split}>
        <div className="stack" style={{ gap: 16 }}>
          <div>
            <Switch label={t.run.events} value={shown} onChange={setView} options={words as Record<View, string>} />
          </div>
          {shown === "events" && (isCheck ? <CheckResults run={run} /> : <Events run={run} />)}
          {shown === "brief" && run.handoff && <Brief id={run.handoff.id} />}
          {/* The key makes it read the changes once more when the run has ended. */}
          {shown === "changes" && <DiffView key={run.state} source={`run/${run.id}`} live={active} />}
          {shown === "log" && <Log run={run} setup={run.kind === "work" && (props.hasSetup || setupFailed)} />}
        </div>
        <Facts run={run} />
      </div>
    </div>
  );
}

function Facts({ run }: { run: RunDetail }) {
  const { usage } = run;
  const total = (usage.input_tokens ?? 0) + (usage.output_tokens ?? 0);
  return (
    <aside className="stack" style={{ gap: 24 }}>
      <dl className={css.facts}>
        <dt>{t.run.started}</dt>
        <dd>
          <Time value={run.started_at ?? run.created_at} exact />
        </dd>
        <dt>{t.run.length}</dt>
        <dd>
          <Elapsed from={run.started_at ?? run.created_at} to={run.finished_at} />
        </dd>
        {run.handoff?.from_run_id && (
          <>
            <dt>{t.run.from}</dt>
            <dd>
              <Link href={runUrl(run.handoff.from_run_id)}>{run.handoff.from_agent}</Link>,{" "}
              {label("outcome", run.handoff.reason)}
            </dd>
          </>
        )}
        <dt>{t.run.commits}</dt>
        <dd>
          <code>
            {commit(run.start_commit)}
            {run.end_commit !== run.start_commit && ` → ${commit(run.end_commit)}`}
          </code>
        </dd>
        {total > 0 && (
          <>
            <dt>{t.run.tokens}</dt>
            <dd>
              {t.run.tokenDetail(
                count(usage.input_tokens ?? 0),
                count(usage.cached_tokens ?? 0),
                count(usage.output_tokens ?? 0),
              )}
              {usage.source === "simulated" && ` (${t.common.simulated})`}
            </dd>
          </>
        )}
        {usage.cost_usd != null && (
          <>
            <dt>{t.run.cost}</dt>
            <dd>{money(usage.cost_usd)}</dd>
          </>
        )}
      </dl>
      {run.error && run.kind !== "verify" && (
        <Section title={t.run.error}>
          {run.outcome === "setup_failed" ? (
            <p className="prose">
              {t.run.setupHelp} <Link href={`/projects/?id=${run.project_id}`}>{t.approval.settings}</Link>
            </p>
          ) : (
            <p className="prose">{run.error}</p>
          )}
        </Section>
      )}
      {run.summary && !structured(run.summary) && (
        <Section title={t.run.summary}>
          <p className="prose">{run.summary}</p>
        </Section>
      )}
      {run.review && (
        <Section title={t.run.result}>
          <ReviewResult review={run.review} />
        </Section>
      )}
      {run.candidates.length > 0 && (
        <Section title={t.run.choice}>
          <table className="table">
            <tbody>
              {run.candidates.map((c) => (
                <tr key={c.agent_id}>
                  <td>{c.agent_id}</td>
                  <td>
                    {c.agent_id === run.agent_id ? (
                      <strong style={{ fontWeight: 500 }}>{t.run.chosen}</strong>
                    ) : (
                      <span className="muted">{c.why || (c.demoted ? t.run.demoted : t.run.notChosen)}</span>
                    )}
                    {c.eligible && <div className="hint">{reasonsFor(c)}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}
    </aside>
  );
}

/** What spoke for an agent. What NEXUS did not know then is called unknown. */
function reasonsFor(c: RunDetail["candidates"][number]): string {
  const words = t.run.reasons;
  return [
    c.tried === undefined ? "" : c.tried ? words.record(c.passed, c.tried) : words.noRecord,
    c.headroom == null ? words.noHeadroom : words.headroom(percent(c.headroom)),
    c.skills == null ? "" : words.skills(percent(c.skills)),
    c.other_provider ? words.otherProvider : "",
  ]
    .filter(Boolean)
    .join(", ");
}

function CheckResults({ run }: { run: RunDetail }) {
  if (!run.verification) return <Empty>{t.run.noEvents}</Empty>;
  return (
    <ul className="stack">
      {run.verification.results.map((r) => (
        <li key={r.id}>
          <div className="row">
            <StateIcon code={r.passed ? "passed" : "failed"} />
            <code>{r.run}</code>
            <span className="faint">{label("criterion_status", r.passed ? "passed" : "failed")}</span>
          </div>
          {r.output.trim() && (
            <details open={!r.passed}>
              <summary className="hint">{t.task.output}</summary>
              <pre className={css.text}>{r.output.trim()}</pre>
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}

function Brief({ id }: { id: string }) {
  const { data, error } = useApi<Handoff>(`/api/handoffs/${id}`);
  if (!data) return <Pending error={error} />;
  return (
    <>
      <div className="row">
        <p className="hint grow">{t.run.briefHelp}</p>
        <CopyButton text={data.brief} small />
      </div>
      <pre className={css.text}>{data.brief}</pre>
    </>
  );
}

const STREAMS = { stdout: t.run.log, stderr: t.run.stderr };
const TAIL = 100_000;

function Log({ run, setup }: { run: RunDetail; setup: boolean }) {
  const options: Record<string, string> = setup ? { setup: t.run.setup, ...STREAMS } : STREAMS;
  const [stream, setStream] = useState(run.outcome === "setup_failed" ? "setup" : "stdout");
  const [log, setLog] = useState<{ text: string; size: number }>();
  const address = `/api/runs/${run.id}/log?stream=${stream}`;
  const seen = run.state === "finished";
  const { data: state } = useOverview();
  useEffect(() => {
    let current = true;
    const load = async () => {
      const found = await getLog(`${address}&tail=${TAIL}`).catch(() => undefined);
      if (current && found) setLog(found);
    };
    void load();
    const timer = seen ? undefined : setInterval(load, 2000);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [address, seen]);
  return (
    <>
      <div>
        <Switch label={t.run.log} value={stream} onChange={setStream} options={options} />
      </div>
      {log && log.size > TAIL && (
        <div className="row">
          <span className="hint">{t.run.logCut(bytes(TAIL), bytes(log.size))}</span>
          <ActionButton
            className="btn small quiet"
            action={() => download(`${address}&whole=true`, `${run.id}-${stream}.log`)}
          >
            {t.run.logWhole}
          </ActionButton>
        </div>
      )}
      {log?.text ? (
        <pre className={css.text}>{log.text}</pre>
      ) : (
        log && <Empty>{seen ? t.run.noLog(state?.system.keep_logs_days ?? 0) : t.run.noEvents}</Empty>
      )}
    </>
  );
}

/** Reads what an agent does while it does it: first everything so far, then only what is new. */
function useRunEvents(run: RunDetail) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState<ApiError>();
  const finished = run.state === "finished";
  useEffect(() => {
    let position = 0;
    let busy = false;
    let again = false;
    let current = true;
    const load = async () => {
      if (busy) {
        again = true;
        return;
      }
      busy = true;
      try {
        do {
          again = false;
          const found = await get<RunEvent[]>(`/api/runs/${run.id}/events?after=${position}&limit=1000`);
          if (!current) return;
          position = found.at(-1)?.seq ?? position;
          if (found.length) setEvents((known) => [...known, ...found]);
          if (found.length === 1000) again = true;
        } while (again);
        setError(undefined);
      } catch (problem) {
        if (problem instanceof ApiError) setError(problem);
      } finally {
        busy = false;
      }
    };
    void load();
    const stop = finished ? undefined : onActivity((activity) => void (run.id in activity && load()));
    return () => {
      current = false;
      stop?.();
      setEvents([]);
    };
  }, [run.id, finished]);
  return { events, error };
}

const ICONS: Record<string, LucideIcon> = {
  session: Play,
  message: MessageSquare,
  tool: Terminal,
  todo: ListChecks,
  quota: Gauge,
  usage: Gauge,
  limit: TriangleAlert,
  billing: TriangleAlert,
  auth: TriangleAlert,
  transient: TriangleAlert,
  error: CircleX,
  final: CircleCheck,
};

function Events({ run }: { run: RunDetail }) {
  const { events, error } = useRunEvents(run);
  const [follow, setFollow] = useState(true);
  const end = useRef<HTMLDivElement>(null);
  const active = run.state !== "finished";
  useEffect(() => {
    if (active && follow) end.current?.scrollIntoView({ block: "nearest" });
  }, [events, active, follow]);
  const last = events.findLast((e) => e.kind === "message")?.text.trim();
  const repeated = (e: RunEvent) => e.kind === "final" && e.text.trim() === last; // some programs end with it again
  const shown = events.filter(
    (e) => e.kind !== "usage" && !repeated(e) && (e.text || e.kind === "todo" || e.kind === "quota"),
  );
  if (!shown.length) return error ? <Pending error={error} /> : <Empty>{t.run.noEvents}</Empty>;
  return (
    <>
      {active && (
        <label className="check">
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
          {t.run.follow}
        </label>
      )}
      <ol className={css.events}>
        {shown.map((event) => (
          <EventRow key={event.seq} event={event} />
        ))}
      </ol>
      <div ref={end} />
    </>
  );
}

function EventRow({ event }: { event: RunEvent }) {
  const failed = event.data.ok === false;
  const Icon = event.kind === "tool_result" ? (failed ? CircleX : CircleCheck) : (ICONS[event.kind] ?? Info);
  return (
    <li data-kind={event.kind}>
      <Time value={event.ts} exact />
      <Icon size={14} aria-hidden className={failed ? css.bad : undefined} />
      <EventBody event={event} failed={failed} />
    </li>
  );
}

function EventBody({ event, failed }: { event: RunEvent; failed: boolean }) {
  if (event.kind === "todo") {
    const items = (event.data.items ?? []) as { text: string; done: boolean }[];
    return (
      <ul className={css.todo}>
        {items.map((item, i) => (
          <li key={i} className={item.done ? css.done : undefined}>
            {item.done ? <SquareCheck size={13} aria-hidden /> : <Square size={13} aria-hidden />}
            {item.text}
          </li>
        ))}
      </ul>
    );
  }
  if (event.kind === "quota") {
    const windows = (event.data.windows ?? []) as { name: string; used: number | null }[];
    return (
      <span className={css.note}>
        {t.agents.spentShare}:{" "}
        {windows.map((w) => `${label("window", w.name)} ${w.used === null ? "?" : percent(w.used)}`).join(", ")}
      </span>
    );
  }
  const answer = event.kind === "tool" || event.kind === "tool_result" ? undefined : structured(event.text);
  if (answer) {
    return (
      <details>
        <summary>{t.run.json}</summary>
        <pre>{answer}</pre>
      </details>
    );
  }
  const [first = "", ...rest] = event.text.trimEnd().split("\n");
  if (event.kind === "tool_result") {
    if (!rest.length && first.length < 160) return <code className={failed ? css.bad : "faint"}>{first}</code>;
    return (
      <details open={failed}>
        <summary>
          <code className={failed ? css.bad : undefined}>{first.slice(0, 160) || "…"}</code>
        </summary>
        <pre>{event.text}</pre>
      </details>
    );
  }
  if (event.kind === "tool") return <code className={css.tool}>{event.text}</code>;
  const quiet = !["message", "final", "error", "limit", "billing", "auth"].includes(event.kind);
  return <div className={`prose ${quiet ? css.note : css.message}`}>{event.text}</div>;
}

/** Plans and reviews come as JSON, which people read elsewhere in its proper form. Here it is at least laid out. */
function structured(text: string): string | undefined {
  if (!text.trimStart().startsWith("{")) return undefined;
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return undefined;
  }
}

async function base64(file: File): Promise<string> {
  const url = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
  return url.slice(url.indexOf(",") + 1);
}

/** Work that ChatGPT dots, Claude Duet or a person does: take the package out, bring the result back. */
function Manual({ run }: { run: RunDetail }) {
  const words = t.run.manual;
  const { run: act, busy, error } = useAction();
  const { data: handoff } = useApi<Handoff>(run.handoff && `/api/handoffs/${run.handoff.id}`);
  const [summary, setSummary] = useState("");
  const [complete, setComplete] = useState(true);
  const [file, setFile] = useState<File>();
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      const zip = file && /\.zip$/i.test(file.name);
      await send(`/api/runs/${run.id}/submit`, {
        summary,
        complete,
        archive_base64: zip ? await base64(file) : "",
        patch: file && !zip ? await file.text() : "",
      });
    });
  };
  return (
    <section className={css.manual} aria-label={words.title}>
      <h2>{words.title}</h2>
      <p className="muted prose">{words.text}</p>
      <div className="row wrap">
        <ActionButton className="btn primary" action={() => download(`/api/runs/${run.id}/bundle`)}>
          {words.download}
        </ActionButton>
        {handoff && <CopyButton text={handoff.brief}>{words.copyBrief}</CopyButton>}
      </div>
      <form onSubmit={submit}>
        <Field name={words.summary}>
          <textarea className="input" required value={summary} onChange={(e) => setSummary(e.target.value)} />
        </Field>
        <Field name={words.file}>
          <input
            type="file"
            accept=".zip,.patch,.diff"
            onChange={(e: ChangeEvent<HTMLInputElement>) => setFile(e.target.files?.[0])}
          />
        </Field>
        <label className="check">
          <input type="checkbox" checked={complete} onChange={(e) => setComplete(e.target.checked)} />
          <span>
            {words.complete}
            <br />
            <span className="hint">{words.completeHelp}</span>
          </span>
        </label>
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy || !summary.trim()}>
            {words.submit}
          </button>
        </div>
      </form>
    </section>
  );
}
