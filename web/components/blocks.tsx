"use client";

import Link from "next/link";
import { Fragment, type ReactNode, useState } from "react";
import { send, useAction } from "@/lib/api";
import { compact, count, dayOf, fullTime, money, percent, timeOf, upper } from "@/lib/format";
import { label } from "@/lib/text";
import type { ActiveRun, Agent, AgentUsage, Approval, HistoryEvent, ObjectiveSummary, Pool, Run } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./blocks.module.css";
import { DiffDialog } from "./Diff";
import { ActionButton, Elapsed, Empty, ErrorNote, Field, Meter, StateBadge, Time } from "./ui";

export const objectiveUrl = (id: string, task?: string | null) => `/objective/?id=${id}${task ? `&task=${task}` : ""}`;
export const runUrl = (id: string) => `/run/?id=${id}`;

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

/** How far the tasks of an objective are, as one bar and in words. */
export function TaskProgress({ counts, open }: { counts: Record<string, number>; open: boolean }) {
  const sum = (...states: string[]) => states.reduce((n, state) => n + (counts[state] ?? 0), 0);
  const parts = {
    done: sum("done"),
    working: sum("running", "verifying", "reviewing", "integrating"),
    stuck: sum("blocked"),
    left: sum("draft", "pending", "ready"),
  };
  const total = parts.done + parts.working + parts.stuck + parts.left;
  if (!total) {
    const cancelled = counts.cancelled ? t.overview.tasksCancelled(counts.cancelled) : "";
    return <span className="faint">{open ? t.overview.noTasks : cancelled}</span>;
  }
  return (
    <span className={css.progress}>
      <span className={css.bar} aria-hidden>
        {(Object.keys(parts) as (keyof typeof parts)[]).map(
          (part) => parts[part] > 0 && <i key={part} className={css[part]} style={{ flexGrow: parts[part], flexBasis: 0 }} />,
        )}
      </span>
      <span className="num muted">{t.overview.tasksDone(parts.done, total)}</span>
    </span>
  );
}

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
