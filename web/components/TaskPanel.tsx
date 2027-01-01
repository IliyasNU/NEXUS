"use client";

import { X } from "lucide-react";
import Link from "next/link";
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { send, useAction, useApi } from "@/lib/api";
import { criteriaOf, draftOf } from "@/lib/draft";
import { between, upper } from "@/lib/format";
import { label } from "@/lib/text";
import type { Agent, CheckResult, Objective, Pool, Review, Run, Task, TaskHistory } from "@/lib/types";
import { t } from "@/strings/ru";
import { Approvals, actorOf, runUrl, WorkerOptions } from "./blocks";
import { DiffDialog } from "./Diff";
import { runResult } from "./Relay";
import { TaskEditor } from "./TaskEditor";
import css from "./task.module.css";
import { ActionButton, Dialog, Empty, ErrorNote, Section, StateBadge, StateIcon, Time } from "./ui";

interface Props {
  task: Task;
  objective: Objective;
  agents: Agent[];
  pools: Pool[];
  /** The global pause. */
  paused: boolean;
  onClose: () => void;
}

export function TaskPanel({ task, objective, agents, pools, paused, onClose }: Props) {
  const { data: history } = useApi<TaskHistory>(`/api/tasks/${task.id}`);
  const [showing, setShowing] = useState<"diff" | "editor">();
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    // In a narrow window the panel is below the graph, where nobody would notice that it has opened.
    const { top = 0 } = panel.current?.getBoundingClientRect() ?? {};
    if (top > innerHeight / 2) panel.current?.scrollIntoView({ behavior: "smooth" });
  }, []);
  const pending = objective.approvals.filter((a) => a.task_id === task.id && a.state === "pending");
  const names = new Map(objective.tasks.map((x) => [x.id, x.key]));
  const open = !["done", "cancelled"].includes(task.state);
  const last = history?.verifications.findLast((v) => v.purpose === "task");
  const passed = task.criteria.filter((c) => c.status === "passed").length;
  const held = task.held || objective.held;
  const why = task.held ? t.task.held : objective.held ? t.task.heldAbove : paused ? t.task.systemPaused : task.why;
  return (
    <aside ref={panel} className={css.panel} aria-label={task.title} data-task={task.key}>
      <header>
        <div className="row">
          <code className="muted">{task.key}</code>
          <StateBadge section="task_state" code={task.state} held={task.held} />
          <button
            type="button"
            className="btn quiet icon"
            style={{ marginLeft: "auto" }}
            onClick={onClose}
            aria-label={t.task.deselect}
          >
            <X size={16} />
          </button>
        </div>
        <h2>{task.title}</h2>
        {task.runs.length > 0 && (
          <p className="hint num">
            {t.task.failures}: {task.failures} · {t.task.continuations}: {task.continuations}
          </p>
        )}
      </header>

      {pending.length > 0 ? (
        <Approvals list={pending} pools={pools} place="task" />
      ) : (
        open &&
        why && (
          <div className={css.why} data-why>
            <strong>{task.state === "blocked" || held || paused ? t.task.stopped : t.task.waits}</strong>
            <p>{upper(why)}</p>
          </div>
        )
      )}

      {open && (
        <div className="row wrap">
          {task.state === "draft" ? (
            <button type="button" className="btn small" onClick={() => setShowing("editor")}>
              {t.common.edit}
            </button>
          ) : (
            <ActionButton
              className="btn small"
              action={() => send(`/api/tasks/${task.id}/${task.held ? "resume" : "pause"}`)}
            >
              {task.held ? t.task.resume : t.task.pause}
            </ActionButton>
          )}
          <ActionButton
            className="btn small"
            action={() => send(`/api/tasks/${task.id}/cancel`)}
            confirm={{ title: t.task.cancelTitle, text: t.task.cancelText, danger: true }}
          >
            {t.task.cancel}
          </ActionButton>
          {task.head_commit && task.head_commit !== task.base_commit && (
            <button type="button" className="btn small" onClick={() => setShowing("diff")}>
              {t.task.changes}
            </button>
          )}
          <Assignee task={task} agents={agents} />
        </div>
      )}
      {!open && task.head_commit && (
        <div>
          <button type="button" className="btn small" onClick={() => setShowing("diff")}>
            {t.task.showChanges}
          </button>
        </div>
      )}

      <Section title={t.task.criteria}>
        {task.criteria.length > 0 && (
          <div className="row">
            <progress className={css.share} max={task.criteria.length} value={passed} aria-label={t.task.criteriaDone} />
            <span className="num">{t.common.of(passed, task.criteria.length)}</span>
          </div>
        )}
        {task.criteria.length === 0 && <Empty>{t.task.noCriteria}</Empty>}
        {!task.criteria_current && last && open && <p className="hint">{t.task.criteriaStale}</p>}
        <ul className={css.criteria}>
          {task.criteria.map((c) => {
            const result = last?.results.find((r) => r.id === c.check);
            return (
              <li key={c.id} data-criterion={c.status}>
                <span title={label("criterion_status", c.status)}>
                  <StateIcon code={c.status} />
                </span>
                <div>
                  {c.text}
                  <span className="visually-hidden">, {label("criterion_status", c.status)}</span>
                  <div>{c.command ? <code>{c.command}</code> : <span className="hint">{t.task.byReview}</span>}</div>
                  {result && !result.passed && <Output result={result} />}
                </div>
              </li>
            );
          })}
        </ul>
      </Section>

      <Section title={t.task.history}>
        <History task={task} objective={objective} history={history} />
      </Section>

      <Section title={t.task.description}>
        {task.description && <p className="prose">{task.description}</p>}
        <dl className="hint">
          {task.depends_on.length > 0 && (
            <Fact name={t.task.dependsOn}>{task.depends_on.map((id) => names.get(id)).join(", ")}</Fact>
          )}
          {task.needs.length > 0 && <Fact name={t.task.needs}>{task.needs.join(", ")}</Fact>}
          {task.paths.length > 0 && <Fact name={t.task.paths}>{task.paths.join(", ")}</Fact>}
        </dl>
      </Section>

      {showing === "diff" && (
        <DiffDialog source={`task/${task.id}`} title={`${t.diff.title}: ${task.title}`} onClose={() => setShowing(undefined)} />
      )}
      {showing === "editor" && <EditDialog task={task} agents={agents} onClose={() => setShowing(undefined)} />}
    </aside>
  );
}

const Fact = ({ name, children }: { name: string; children: ReactNode }) => (
  <div>
    <dt style={{ display: "inline" }}>{name}: </dt>
    <dd style={{ display: "inline" }}>
      <code>{children}</code>
    </dd>
  </div>
);

const Output = ({ result }: { result: CheckResult }) => (
  <details>
    <summary>{t.task.output}</summary>
    <pre className={css.output}>{result.output.trim() || `exit ${result.exit_code}`}</pre>
  </details>
);

/** Hands the task to a particular agent. If another one is working, it has to stop first, so NEXUS asks. */
function Assignee({ task, agents }: { task: Task; agents: Agent[] }) {
  const { run, busy, error, clear } = useAction();
  const [wanted, setWanted] = useState<string>();
  const obstacle = agents.find((a) => a.id === wanted)?.obstacle;
  const assign = (id: string) => send(`/api/tasks/${task.id}/reassign`, { agent_id: id || null });
  const choose = (id: string) => (id && task.state === "running" ? setWanted(id) : run(() => assign(id)));
  return (
    <>
      <label className={css.pick}>
        <span className="muted">{t.task.agent}</span>
        <select
          className="input"
          disabled={busy}
          value={task.pinned_agent ?? ""}
          onChange={(e) => choose(e.target.value)}
        >
          <WorkerOptions agents={agents} current={task.pinned_agent ?? ""} />
        </select>
      </label>
      {(wanted || error) && (
        <Dialog
          title={t.task.reassign}
          onClose={() => {
            setWanted(undefined);
            clear();
          }}
        >
          {wanted && <p>{t.task.reassignText(wanted)}</p>}
          {wanted && obstacle && <p>{t.task.reassignWaits(wanted, obstacle)}</p>}
          <ErrorNote>{error}</ErrorNote>
          {wanted && (
            <div className="row">
              <button
                type="button"
                className="btn primary"
                disabled={busy}
                onClick={async () => (await run(() => assign(wanted))) && setWanted(undefined)}
              >
                {t.task.reassign}
              </button>
              <button type="button" className="btn quiet" onClick={() => setWanted(undefined)}>
                {t.common.cancel}
              </button>
            </div>
          )}
        </Dialog>
      )}
    </>
  );
}

function EditDialog({ task, agents, onClose }: { task: Task; agents: Agent[]; onClose: () => void }) {
  const [draft, setDraft] = useState(() => draftOf(task));
  const { run, busy, error } = useAction();
  const save = async (event: FormEvent) => {
    event.preventDefault();
    const saved = await run(async () => {
      const { title, description } = draft;
      // Sent only as a decision. Otherwise NEXUS adds a review if a new criterion has no command.
      const review = draft.review === task.review ? undefined : draft.review;
      await send(`/api/tasks/${task.id}`, { title, description, review, ...criteriaOf(draft) }, "PATCH");
      if (draft.agent !== (task.pinned_agent ?? "")) {
        await send(`/api/tasks/${task.id}/reassign`, { agent_id: draft.agent || null });
      }
    });
    if (saved) onClose();
  };
  return (
    <Dialog title={`${t.common.edit}: ${task.key}`} onClose={onClose}>
      <form onSubmit={save} className="stack">
        <TaskEditor value={draft} onChange={setDraft} agents={agents} />
        <ErrorNote>{error}</ErrorNote>
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy}>
            {t.editor.save}
          </button>
          <button type="button" className="btn quiet" onClick={onClose}>
            {t.common.cancel}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function History({ task, objective, history }: { task: Task; objective: Objective; history?: TaskHistory }) {
  const runs = objective.runs.filter((r) => r.task_id === task.id);
  const own = history?.reviews.filter((r) => !r.run_id) ?? []; // decisions of the user, who needs no run
  if (!runs.length) return <Empty>{t.task.noHistory}</Empty>;
  const steps = [
    ...runs.map((run) => ({ at: run.created_at, run, review: undefined })),
    ...own.map((review) => ({ at: review.created_at, run: undefined, review })),
  ].sort((a, b) => a.at.localeCompare(b.at));
  return (
    <ol className={css.history}>
      {steps.map(({ run, review: decision }) => {
        if (decision) {
          return (
            <li key={decision.id}>
              <span style={{ marginTop: 3 }}>
                <StateIcon code={decision.verdict} />
              </span>
              <div style={{ minWidth: 0 }}>
                <div className={css.head}>
                  <span>{t.task.ownReview}</span>
                  <span className="faint">
                    <Time value={decision.created_at} />
                  </span>
                </div>
                <ReviewResult review={decision} />
              </div>
            </li>
          );
        }
        const packet = history?.handoffs.find((h) => h.to_run_id === run.id);
        const before = objective.runs.find((r) => r.id === packet?.from_run_id);
        const saved = history?.checkpoints.filter((c) => c.run_id === run.id).length ?? 0;
        const checked = history?.verifications.find((v) => v.run_id === run.id);
        const review = history?.reviews.find((r) => r.run_id === run.id);
        return (
          <li key={run.id}>
            <span style={{ marginTop: 3 }}>
              <StateIcon code={stateOf(run, checked?.passed)} />
            </span>
            <div style={{ minWidth: 0 }}>
              <div className={css.head}>
                <Link href={runUrl(run.id)}>
                  {upper(label("run_kind", run.kind))}, {actorOf(run)}
                </Link>
                <span>{runResult(run, objective.verdicts)}</span>
                <span className="faint">
                  <Time value={run.started_at ?? run.created_at} />
                </span>
              </div>
              <div className="hint">
                {before && (
                  <>
                    {t.task.received(actorOf(before))}, <Link href={`${runUrl(run.id)}&view=brief`}>{t.task.packet}</Link>.{" "}
                  </>
                )}
                {between(run.started_at ?? run.created_at, run.finished_at)}
                {saved > 0 && `, ${t.task.checkpoint(saved)}`}
              </div>
              {run.error && run.kind !== "verify" && <p className="hint">{run.error.split("\n")[0]}</p>}
              {review && <ReviewResult review={review} />}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function stateOf(run: Run, passed?: boolean): string {
  if (run.state !== "finished") return "running";
  if (run.outcome === "completed" && passed === false) return "partly";
  return run.outcome ?? "unknown";
}

export function ReviewResult({ review }: { review: Review }) {
  return (
    <div>
      <p>
        {upper(label("verdict", review.verdict))}, <span className="muted">{label("independence", review.independence)}</span>
      </p>
      <p className="prose muted">{review.summary}</p>
      <ul className={css.findings}>
        {review.findings.map((f, i) => (
          <li key={i}>
            <span className="muted">{upper(label("severity", f.severity))}</span>{" "}
            {f.file && (
              <code>
                {f.file}
                {f.line ? `:${f.line}` : ""}
              </code>
            )}
            <div className="prose">{f.text}</div>
          </li>
        ))}
      </ul>
    </div>
  );
}
