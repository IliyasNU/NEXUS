"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Approvals, countTasks, TaskProgress, UsageTable, WaitNote, waitingFor } from "@/components/blocks";
import { DiffDialog } from "@/components/Diff";
import { TaskGraph, TaskList } from "@/components/Graph";
import { RelayTimeline, RunTable } from "@/components/Relay";
import { useOverview } from "@/components/Shell";
import { TaskPanel } from "@/components/TaskPanel";
import { ActionButton, CopyButton, Empty, Pending, Section, StateBadge, StateIcon, Switch, Time } from "@/components/ui";
import { download, send, useApi } from "@/lib/api";
import { label } from "@/lib/text";
import type { Objective } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

export default function ObjectivePage() {
  const params = useSearchParams();
  const router = useRouter();
  const id = params.get("id");
  const { data, error } = useApi<Objective>(id && `/api/objectives/${id}`);
  const { data: state } = useOverview();
  // On a phone the graph would be either too small to read or in the way of scrolling.
  const [tasksAs, setTasksAs] = useState<"graph" | "list">(() => (innerWidth < 600 ? "list" : "graph"));
  const [runsAs, setRunsAs] = useState<"relay" | "table">("relay");
  const [showDiff, setShowDiff] = useState(false);
  // A refresh that fails leaves everything as it is, above all what somebody is typing.
  if (!data || data.id !== id) {
    return (
      <div className="page">
        <Pending error={id ? error : { message: t.objective.missing }} missing={t.objective.missing} />
      </div>
    );
  }
  const task = data.tasks.find((x) => x.id === params.get("task"));
  const select = (taskId: string | null) =>
    router.replace(`/objective/?id=${data.id}${taskId ? `&task=${taskId}` : ""}`, { scroll: false });
  const pending = data.approvals.filter((a) => a.state === "pending" && !(task && a.task_id === task.id));
  const open = !["accepted", "cancelled"].includes(data.state);
  const view = { objective: data, selected: task?.id ?? null, onSelect: select };
  const act = (action: string) => () => send(`/api/objectives/${data.id}/${action}`);
  const paused = state?.system.paused ?? false;
  const asked = data.approvals.some((a) => a.state === "pending");
  // The request itself, right above, says more than that there is one.
  const waits = pending.length ? "" : waitingFor(data, asked, paused);
  return (
    <div className="page">
      <header>
        <p className={css.crumb}>
          <Link href={`/projects/?id=${data.project_id}`}>{data.project_name}</Link>
        </p>
        <h1>{data.title}</h1>
        <StateBadge section="objective_state" code={data.waits ? "waiting" : data.state} held={data.held} />
        <div className="row wrap" style={{ marginLeft: "auto" }}>
          {data.runs.length > 0 && (
            <ActionButton className="btn quiet" action={() => download(`/api/objectives/${data.id}/report`)}>
              {t.objective.report}
            </ActionButton>
          )}
          {data.head_commit !== data.base_commit && (
            <button type="button" className="btn" onClick={() => setShowDiff(true)}>
              {t.objective.allChanges}
            </button>
          )}
          {open && (
            <>
              <ActionButton action={act(data.held ? "resume" : "pause")}>
                {data.held ? t.objective.resume : t.objective.pause}
              </ActionButton>
              <ActionButton
                action={act("cancel")}
                confirm={{ title: t.objective.cancel, text: t.objective.cancelText, danger: true }}
              >
                {t.objective.cancel}
              </ActionButton>
            </>
          )}
        </div>
      </header>
      {pending.length > 0 && <Approvals list={pending} pools={state?.pools} place="objective" />}
      {data.tasks.length > 0 && (
        <section className={css.progress} aria-label={t.overview.progress}>
          <TaskProgress counts={countTasks(data.tasks)} open={open} detailed />
        </section>
      )}
      <WaitNote>{waits}</WaitNote>
      <div className={css.split}>
        <div className="stack" style={{ gap: 28 }}>
          <Section
            title={t.objective.graph}
            actions={
              data.tasks.length > 0 && (
                <Switch
                  label={t.objective.graph}
                  value={tasksAs}
                  onChange={setTasksAs}
                  options={{ graph: t.objective.asGraph, list: t.objective.asList }}
                />
              )
            }
          >
            {data.tasks.length === 0 ? (
              <Empty>{data.state === "planning" && !waits ? t.objective.planning : t.overview.noTasks}</Empty>
            ) : tasksAs === "graph" ? (
              <TaskGraph {...view} />
            ) : (
              <TaskList {...view} />
            )}
          </Section>
          <Section
            title={t.objective.relay}
            help={runsAs === "relay" ? t.objective.relayHelp : undefined}
            actions={
              data.runs.length > 0 && (
                <Switch
                  label={t.objective.relay}
                  value={runsAs}
                  onChange={setRunsAs}
                  options={{ relay: t.objective.asTimeline, table: t.objective.asTable }}
                />
              )
            }
          >
            {data.runs.length === 0 ? (
              <Empty>{t.objective.noRuns}</Empty>
            ) : runsAs === "relay" ? (
              <RelayTimeline objective={data} task={task?.id ?? null} />
            ) : (
              <RunTable objective={data} task={task?.id ?? null} />
            )}
          </Section>
        </div>
        {task ? (
          <TaskPanel
            key={task.id}
            task={task}
            objective={data}
            agents={state?.agents ?? []}
            pools={state?.pools ?? []}
            paused={paused}
            onClose={() => select(null)}
          />
        ) : (
          <About objective={data} repository={state?.projects.find((p) => p.id === data.project_id)?.repo_path ?? ""} />
        )}
      </div>
      {showDiff && (
        <DiffDialog
          source={`objective/${data.id}`}
          title={`${t.diff.title}: ${data.title}`}
          onClose={() => setShowDiff(false)}
        />
      )}
    </div>
  );
}

function About({ objective, repository }: { objective: Objective; repository: string }) {
  const final = objective.final_check;
  const merge = `git -C '${repository.replaceAll("'", "'\\''")}' merge ${objective.published_branch}`;
  return (
    <aside className="stack" style={{ gap: 24 }}>
      <Section title={t.objective.about}>
        {objective.description && <p className="prose">{objective.description}</p>}
        <dl className={css.facts}>
          <dt>{t.objective.autonomy}</dt>
          <dd title={label("autonomy_help", objective.autonomy)}>{label("autonomy", objective.autonomy)}</dd>
          <dt>{t.objective.created}</dt>
          <dd>
            <Time value={objective.created_at} />
          </dd>
          {objective.published_branch && (
            <>
              <dt>{t.objective.branch}</dt>
              <dd>
                <code>{objective.published_branch}</code>
              </dd>
              <dt>{t.objective.merge}</dt>
              <dd>
                <code>{merge}</code> <CopyButton small text={merge} />
              </dd>
            </>
          )}
        </dl>
      </Section>
      {objective.checks.length > 0 && (
        <Section title={t.objective.finalCheck}>
          <ul className="stack" style={{ gap: 6 }}>
            {objective.checks.map((check) => {
              const result = final?.results.find((r) => r.id === check.id);
              return (
                <li key={check.id} className="row" style={{ alignItems: "baseline" }}>
                  <StateIcon code={result ? (result.passed ? "passed" : "failed") : "unverified"} />
                  <span className="grow">
                    <code>{check.run}</code>
                    {result && !result.passed && (
                      <details>
                        <summary className="hint">{t.task.output}</summary>
                        <pre className={css.text}>{result.output}</pre>
                      </details>
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
        </Section>
      )}
      {objective.usage.length > 0 && (
        <Section title={t.usage.title}>
          <UsageTable rows={objective.usage} />
        </Section>
      )}
      {objective.tasks.length > 0 && <p className="hint">{t.objective.selectTask}</p>}
    </aside>
  );
}
