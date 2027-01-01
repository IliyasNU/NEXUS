"use client";

import Link from "next/link";
import { Fragment, type ReactNode, useState } from "react";
import { send, useAction } from "@/lib/api";
import { compact, count, dayOf, fullTime, money, percent, timeOf, upper } from "@/lib/format";
import { label } from "@/lib/text";
import type { ActiveChat, ActiveRun, Agent, AgentUsage, Approval, HistoryEvent, ObjectiveSummary, Pool, Run } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./blocks.module.css";
import { DiffDialog } from "./Diff";
import { ActionButton, Elapsed, Empty, ErrorNote, Field, Meter, StateBadge, StateIcon, Time } from "./ui";

export const objectiveUrl = (id: string, task?: string | null) => `/objective/?id=${id}${task ? `&task=${task}` : ""}`;
export const runUrl = (id: string) => `/run/?id=${id}`;
export const chatUrl = (id: string) => `/chat/?id=${id}`;

/** Who worked: an agent, or NEXUS itself for checks. */
export const actorOf = (run: Pick<Run, "agent_id">) => run.agent_id ?? t.common.checks;

export function Rows({ children }: { children: ReactNode }) {
  return <ul className={css.rows}>{children}</ul>;
}

/** Where a request is shown. It names only what is not already on the page. */
type Place = "list" | "objective" | "task";

/** What was typed for each request. The card moves when its task is opened, and the text has to come along. */
const typed = new Map<string, string>();

/** The only place where a request is decided. Agents have no way to call this. */
export function ApprovalCard({ approval, pool, place }: { approval: Approval; pool?: Pool; place: Place }) {
  const { run, busy, error } = useAction();
  const { kind, detail } = approval;
  const [comment, setText] = useState(typed.get(approval.id) ?? "");
  const [returning, setReturning] = useState(kind !== "blocked" && comment !== "");
  const [looking, setLooking] = useState(false);
  const setComment = (value: string) => {
    typed.set(approval.id, value);
    setText(value);
  };
  const decide = (approve: boolean) => send(`/api/approvals/${approval.id}`, { approve, comment });
  const target = objectiveUrl(approval.objective_id ?? "", approval.task_id);
  const changes = { review: `task/${approval.task_id}`, accept: `objective/${approval.objective_id}` }[kind as string];
  const usd = money(Number(detail.usd ?? 0));
  const planner = detail.planned_by === "human" ? null : String(detail.planned_by);

  let text = approval.why;
  if (kind === "plan") {
    text = t.approval.plan.text(Number(detail.tasks), planner);
  } else if (kind === "accept") {
    text = t.approval.accept.text(String(detail.branch));
  } else if (kind === "spend") {
    text = t.approval.spend.text(pool?.label ?? String(detail.pool_id), usd, money(pool?.spent_usd ?? 0));
  }

  const yes = kind === "spend" ? t.approval.spend.yes(usd) : t.approval[kind].yes;
  // Somebody has to say what should be different, or the work would come back unchanged.
  const reason = { plan: planner ? t.approval.plan.need : "", review: t.approval.review.need, accept: t.approval.accept.need }[
    kind as string
  ];
  const cancels = !reason && kind !== "spend";
  const no = cancels
    ? approval.task_id
      ? t.approval.blocked.noTask
      : t.approval.blocked.noObjective
    : t.approval[kind as "plan" | "review" | "accept" | "spend"].no;

  return (
    <article className={css.approval} data-approval={kind}>
      <header>
        <h3>{label("approval", kind)}</h3>
        {place !== "task" && (place === "list" || approval.task_key) && (
          <Link href={target}>
            {[place === "list" && approval.objective_title, approval.task_key].filter(Boolean).join(", ")}
          </Link>
        )}
        <span className="faint">
          <Time value={approval.created_at} />
        </span>
      </header>
      {text && <p className="muted">{upper(text)}</p>}
      {/* The page of the task shows this next to its criteria. */}
      {place !== "task" &&
        approval.failing?.map((check) => (
          <div key={check.run} className="hint">
            {t.approval.failing} <code>{check.run}</code>
            {check.output && (
              <details>
                <summary>{t.task.output}</summary>
                <pre className={css.output}>{check.output}</pre>
              </details>
            )}
          </div>
        ))}
      {approval.judge && approval.judge.length > 0 && (
        <div className="hint">
          {t.approval.judge}
          <ul className={css.judge}>
            {approval.judge.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </div>
      )}
      {kind === "blocked" && (
        <div className={css.hintField}>
          <Field name={t.approval.blocked.need}>
            <textarea className="input" value={comment} onChange={(e) => setComment(e.target.value)} rows={1} />
          </Field>
        </div>
      )}
      {returning && reason && (
        <Field name={reason}>
          <textarea
            className="input"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            autoFocus
          />
        </Field>
      )}
      <ErrorNote>{error}</ErrorNote>
      <div className={css.actions}>
        {returning && reason ? (
          <>
            <button
              type="button"
              className="btn primary"
              disabled={busy || !comment.trim()}
              onClick={() => run(() => decide(false))}
            >
              {no}
            </button>
            <button type="button" className="btn quiet" onClick={() => setReturning(false)}>
              {t.common.cancel}
            </button>
          </>
        ) : (
          <>
            <button type="button" className="btn primary" disabled={busy} onClick={() => run(() => decide(true))}>
              {yes}
            </button>
            {cancels ? (
              <ActionButton
                action={() => decide(false)}
                confirm={{ title: no, text: approval.task_id ? t.task.cancelText : t.objective.cancelText, danger: true }}
              >
                {no}
              </ActionButton>
            ) : (
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => (reason ? setReturning(true) : run(() => decide(false)))}
              >
                {no}
              </button>
            )}
            {changes && (
              <button type="button" className="btn quiet" onClick={() => setLooking(true)}>
                {t.approval.changes}
              </button>
            )}
            {detail.code === "setup_broken" && (
              <Link className="btn quiet" href={`/projects/?id=${approval.project_id}`}>
                {t.approval.settings}
              </Link>
            )}
            {place === "list" && (
              <Link className="btn quiet" href={target}>
                {t.approval.open}
              </Link>
            )}
          </>
        )}
      </div>
      {looking && changes && (
        <DiffDialog
          source={changes}
          title={`${t.diff.title}: ${approval.task_key ?? approval.objective_title}`}
          onClose={() => setLooking(false)}
        />
      )}
    </article>
  );
}

export function Approvals({ list, pools, place = "list" }: { list: Approval[]; pools?: Pool[]; place?: Place }) {
  return (
    <div className={css.approvals}>
      {list.map((a) => (
        <ApprovalCard key={a.id} approval={a} pool={pools?.find((p) => p.id === a.detail.pool_id)} place={place} />
      ))}
    </div>
  );
}

/** What agents used, as far as their programs report it. */
export function UsageTable({ rows }: { rows: AgentUsage[] }) {
  const priced = rows.some((u) => u.cost_usd !== null);
  const tokens = (u: AgentUsage) => {
    const total = u.input_tokens + u.output_tokens;
    return total ? compact(total) : u.unreported ? t.common.unknown : "";
  };
  return (
    <>
      <table className="table">
        <thead>
          <tr>
            <th>{t.usage.agent}</th>
            <th className="right">{t.usage.runs}</th>
            <th className="right">{t.usage.tokens}</th>
            {priced && <th className="right">{t.usage.cost}</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((u) => (
            <tr key={u.agent_id}>
              <td>{u.agent_id}</td>
              <td className="right num">{u.runs}</td>
              <td
                className="right num"
                title={t.run.tokenDetail(count(u.input_tokens), count(u.cached_tokens), count(u.output_tokens))}
              >
                {tokens(u)}
                {u.simulated && ` (${t.common.simulated})`}
              </td>
              {priced && <td className="right num">{u.cost_usd === null ? "" : money(u.cost_usd)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
      {priced && <p className="hint">{t.usage.note}</p>}
    </>
  );
}

/** What the tasks of an objective are doing, in the order in which a bar shows it. */
const PARTS = {
  done: ["done"],
  working: ["running", "verifying", "reviewing", "integrating"],
  stuck: ["blocked"],
  left: ["draft", "pending", "ready"],
};
type Part = keyof typeof PARTS;
/** With more tasks than this, a segment for each would be too thin to count. */
const SEGMENTS = 24;

export const countTasks = (tasks: { state: string }[]) =>
  tasks.reduce<Record<string, number>>((counts, { state }) => ({ ...counts, [state]: (counts[state] ?? 0) + 1 }), {});

/** How far the tasks of an objective are, as one bar and in words. `detailed` also says what the segments mean. */
export function TaskProgress(props: { counts: Record<string, number>; open: boolean; detailed?: boolean }) {
  const { counts, open, detailed } = props;
  const names = Object.keys(PARTS) as Part[];
  const parts = names.map((name) => ({ name, n: PARTS[name].reduce((sum, state) => sum + (counts[state] ?? 0), 0) }));
  const total = parts.reduce((sum, part) => sum + part.n, 0);
  const cancelled = counts.cancelled ? t.overview.tasksCancelled(counts.cancelled) : "";
  if (!total) return <span className="faint">{open ? t.overview.noTasks : cancelled}</span>;
  const done = parts[0]?.n ?? 0;
  const share = Math.floor((done / total) * 100); // 100 only when nothing is left
  const bar = parts.flatMap(({ name, n }) =>
    total <= SEGMENTS
      ? Array.from({ length: n }, (_, i) => <i key={`${name}${i}`} className={css[name]} />)
      : n > 0
        ? [<i key={name} className={css[name]} style={{ flexGrow: n }} />]
        : [],
  );
  const words = t.overview.tasksDone(done, total);
  const meter = { role: "progressbar", "aria-label": t.overview.progress, "aria-valuenow": share, "aria-valuetext": words };
  return (
    <span className={`${css.progress} ${detailed ? css.detailed : ""}`} data-progress={share}>
      <span className={css.bar} {...(detailed ? meter : { "aria-hidden": true })}>
        {bar}
      </span>
      <span className={`${css.numbers} num`}>
        <span className={detailed ? undefined : "muted"}>{words}</span>
        <strong>{percent(share / 100)}</strong>
      </span>
      {detailed && (
        <span className={css.legend}>
          {parts.map(({ name, n }) => (
            <span key={name} className={n ? undefined : "faint"} data-part={name}>
              <i className={css[name]} aria-hidden />
              {t.overview.parts[name]} <b className="num">{n}</b>
            </span>
          ))}
          {cancelled && <span className="faint">{cancelled}</span>}
        </span>
      )}
    </span>
  );
}

/** Why an open objective does not move. Nothing if it does. */
export function waitingFor(objective: Pick<ObjectiveSummary, "state" | "held" | "why">, asked: boolean, paused: boolean): string {
  if (["accepted", "cancelled"].includes(objective.state)) return "";
  if (asked) return t.overview.waits.decision;
  if (objective.held) return t.overview.waits.held;
  return paused ? t.overview.waits.system : objective.why;
}

export const WaitNote = ({ children }: { children: string }) =>
  children ? (
    <p className={css.waitNote} data-waits>
      <span className="muted">{t.overview.waitsFor}:</span> {children}
    </p>
  ) : null;

export function ObjectiveRow({ objective, project }: { objective: ObjectiveSummary; project?: string }) {
  return (
    <Link className={css.objective} href={objectiveUrl(objective.id)}>
      <StateBadge section="objective_state" code={objective.waits ? "waiting" : objective.state} held={objective.held} />
      <span className={css.name}>
        <span className="clip" style={{ display: "block", fontWeight: 500 }}>
          {objective.title}
        </span>
        {project && <span className="faint">{project}</span>}
        {objective.why && <span className={css.waits}>{upper(objective.why)}</span>}
      </span>
      <TaskProgress counts={objective.tasks} open={!["accepted", "cancelled"].includes(objective.state)} />
      <span className="faint" style={{ textAlign: "right" }}>
        <Time value={objective.updated_at} />
      </span>
    </Link>
  );
}

export function ActiveRunRow({ run }: { run: ActiveRun }) {
  return (
    <Link className={css.running} href={runUrl(run.id)}>
      <span className="clip" style={{ fontWeight: 500 }}>
        {actorOf(run)}
      </span>
      <span className={css.what}>
        <span className="clip" style={{ display: "block" }}>
          {label("run_kind", run.kind)}, {run.task_key ?? t.common.wholeObjective}
          <span className="faint"> {run.objective_title}</span>
        </span>
        {run.activity && <code className={`${css.activity} clip`}>{run.activity.text.split("\n")[0]}</code>}
      </span>
      <span className="muted">
        <Elapsed from={run.started_at ?? run.created_at} to={null} />
      </span>
    </Link>
  );
}

export function ActiveChatRow({ chat, agents }: { chat: ActiveChat; agents: Agent[] }) {
  return (
    <Link className={css.running} href={chatUrl(chat.chat_id)}>
      <span className="clip" style={{ fontWeight: 500 }}>
        {agents.find((a) => a.id === chat.agent_id)?.name ?? chat.agent_id}
      </span>
      <span className={css.what}>
        <span className="clip" style={{ display: "block" }}>
          {t.overview.answers}: {chat.chat_title}
          <span className="faint"> {chat.project_name}</span>
        </span>
        {chat.last_step && <code className={`${css.activity} clip`}>{chat.last_step.split("\n")[0]}</code>}
      </span>
      <span className="muted">
        <Elapsed from={chat.started_at ?? chat.created_at} to={null} />
      </span>
    </Link>
  );
}

const STATE_ICONS: Record<Agent["runtime_state"], string> = {
  working: "running",
  idle: "available",
  paused: "paused",
  waiting_quota: "waiting",
  unavailable: "unavailable",
  disabled: "cancelled",
};

/** Who does what now, what the others wait for, and how their last run ended. */
export function AgentStatus({ agent, named }: { agent: Agent; named?: boolean }) {
  const { runtime_state: state, current_work: work, last_run: last } = agent;
  const outside = state === "working" && agent.adapter === "manual";
  const reason = state === "working" || state === "disabled" ? "" : agent.problem || agent.obstacle;
  const failed = last && last.outcome !== "completed";
  return (
    <div className={`${css.status} ${named ? css.named : ""}`} data-agent-status={agent.id} data-runtime={state}>
      {named && (
        <strong className="clip" title={agent.name}>
          {agent.id}
        </strong>
      )}
      <span className={css.stateWord}>
        <StateIcon code={outside ? "waiting" : STATE_ICONS[state]} />
        {outside ? t.agents.states.outside : t.agents.states[state]}
      </span>
      <div className={css.what}>
        {work ? (
          <>
            {/* Who it is stays outside of the link: the list of active runs has that one. */}
            <Link href={work.chat_id ? chatUrl(work.chat_id) : runUrl(work.id)}>
              {work.kind === "chat"
                ? t.agents.chatWork
                : `${label("run_kind", work.kind)}, ${work.task_key ?? t.common.wholeObjective}`}
            </Link>{" "}
            <span className="muted">{work.chat_title ?? work.objective_title}</span>
          </>
        ) : (
          <>
            {reason && <p>{upper(reason)}</p>}
            <p className="hint">
              {last ? (
                <>
                  {t.agents.lastRun}:{" "}
                  <Link href={runUrl(last.id)}>
                    {label("run_kind", last.kind)}, {last.task_key ?? t.common.wholeObjective}
                  </Link>
                  , <span className={failed ? css.failed : undefined}>{label("outcome", last.outcome)}</span>
                  {last.finished_at && (
                    <>
                      , <Time value={last.finished_at} />
                    </>
                  )}
                  {failed && last.error && `. ${upper(last.error.split("\n")[0] ?? "")}`}
                </>
              ) : (
                t.agents.neverRan
              )}
            </p>
          </>
        )}
      </div>
    </div>
  );
}

/** Everybody who can take a task. Whoever has it stays in the list, even when switched off since. */
export function WorkerOptions({ agents, current }: { agents: Agent[]; current: string }) {
  return (
    <>
      <option value="">{t.task.anyAgent}</option>
      {agents
        .filter((a) => a.id === current || (a.enabled && a.capabilities.includes("work")))
        .map((a) => (
          <option key={a.id} value={a.id}>
            {[a.id, a.obstacle].filter(Boolean).join(", ")}
          </option>
        ))}
    </>
  );
}

/** What happened, newest first. The short form leaves out where. */
export function Feed({ events, short }: { events: HistoryEvent[]; short?: boolean }) {
  if (!events.length) return <Empty>{t.history.empty}</Empty>;
  return (
    <ol className={`${css.feed} ${short ? css.short : ""}`}>
      {events.map((e, i) => {
        const day = dayOf(e.ts);
        const where = [e.objective_title ?? e.project_name, e.task_key].filter(Boolean).join(", ");
        const target = e.run_id ? runUrl(e.run_id) : e.objective_id ? objectiveUrl(e.objective_id, e.task_id) : null;
        return (
          <Fragment key={e.id}>
            {day !== (i ? dayOf(events[i - 1]?.ts ?? "") : dayOf(new Date())) && <li className={css.day}>{day}</li>}
            <li>
              <time dateTime={e.ts} title={fullTime(e.ts)} className="num">
                {timeOf(e.ts, !short)}
              </time>
              {short ? (
                <span className={css.text}>
                  {upper(e.text)} {target && e.task_key && <Link href={target}>{e.task_key}</Link>}
                </span>
              ) : (
                <>
                  <span className={css.text}>{upper(e.text)}</span>
                  {target ? (
                    <Link className={`${css.where} clip`} href={target}>
                      {where}
                    </Link>
                  ) : (
                    <span className={`${css.where} clip`}>{where}</span>
                  )}
                </>
              )}
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}

/** What is left of a subscription or a budget, as far as the provider reports it. */
export function PoolStatus({ pool, limit, children }: { pool: Pool; limit: number; children?: ReactNode }) {
  return (
    <div className={css.pool} data-pool={pool.id}>
      <header>
        <strong style={{ fontWeight: 500 }}>{pool.label}</strong>
        <StateBadge section="pool_state" code={pool.state} />
      </header>
      {pool.windows.map((w) => (
        <div key={w.name} className={css.window} style={w.current ? undefined : { opacity: 0.55 }}>
          <span className="muted">
            {label("window", w.name)}
            {w.resets_at && (
              <span className="faint">, {w.current ? <Resets at={w.resets_at} /> : t.agents.stale}</span>
            )}
          </span>
          <span className="num">{w.used === null ? t.common.unknown : percent(w.used)}</span>
          <div>
            <Meter used={w.used ?? 0} limit={limit} name={`${pool.label}, ${label("window", w.name)}`} />
          </div>
        </div>
      ))}
      {pool.state === "exhausted" && pool.resets_at && (
        <p className="hint">
          <Resets at={pool.resets_at} />
          {pool.reset_source && `, ${label("reset_source", pool.reset_source)}`}
        </p>
      )}
      {pool.billing === "api" && (
        <p className="hint">
          {pool.authorized_usd ? t.agents.spent(money(pool.spent_usd), money(pool.authorized_usd)) : t.agents.noMoney}
        </p>
      )}
      {!pool.windows.length && pool.billing === "subscription" && <p className="hint">{t.agents.noWindows}</p>}
      {children}
    </div>
  );
}

function Resets({ at }: { at: string }) {
  return (
    <>
      {t.agents.resets} <Time value={at} />
    </>
  );
}
