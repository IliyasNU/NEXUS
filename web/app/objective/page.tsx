"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Approvals } from "@/components/blocks";
import { DiffDialog } from "@/components/Diff";
import { TaskGraph, TaskList } from "@/components/Graph";
import { RelayTimeline, RunTable } from "@/components/Relay";
import { useOverview } from "@/components/Shell";
import { TaskPanel } from "@/components/TaskPanel";
import { ActionButton, Empty, Pending, Section, StateBadge, StateIcon, Switch, Time } from "@/components/ui";
import { send, useApi } from "@/lib/api";
import { compact, count, money } from "@/lib/format";
import { label } from "@/lib/text";
import type { AgentUsage, Objective } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

export default function ObjectivePage() {
  const params = useSearchParams();
  const router = useRouter();
  const id = params.get("id");
  const { data, error } = useApi<Objective>(id && `/api/objectives/${id}`);
  const { data: state } = useOverview();
  const [tasksAs, setTasksAs] = useState<"graph" | "list">("graph");
  const [runsAs, setRunsAs] = useState<"relay" | "table">("relay");
  const [showDiff, setShowDiff] = useState(false);
  if (!data || error || data.id !== id) {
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
  return (
    <div className="page">
      <header>
        <p className={css.crumb}>
          <Link href={`/projects/?id=${data.project_id}`}>{data.project_name}</Link>
        </p>
        <h1>{data.title}</h1>
        <StateBadge section="objective_state" code={data.state} held={data.held} />
        <div className="row wrap" style={{ marginLeft: "auto" }}>
          {data.runs.length > 0 && (
            <a className="btn quiet" href={`/api/objectives/${data.id}/report`} download>
              {t.objective.report}
            </a>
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
              <Empty>{data.state === "planning" ? t.objective.planning : t.overview.noTasks}</Empty>
            ) : tasksAs === "graph" ? (
              <TaskGraph {...view} />
            ) : (
              <TaskList {...view} />
            )}
          </Section>
          <Section
            title={t.objective.relay}
            help={t.objective.relayHelp}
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
          <TaskPanel key={task.id} task={task} objective={data} agents={state?.agents ?? []} onClose={() => select(null)} />
        ) : (
          <About objective={data} />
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

function About({ objective }: { objective: Objective }) {
  const final = objective.final_check;
  const used = (u: AgentUsage) => u.input_tokens + u.output_tokens;
  const priced = objective.usage.some((u) => u.cost_usd !== null);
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
        <Section title={t.objective.usage} help={priced ? t.objective.usageNote : undefined}>
          <table className="table">
            <thead>
              <tr>
                <th>{t.run.agent}</th>
                <th className="right">{t.objective.runsCount}</th>
                <th className="right">{t.objective.tokens}</th>
                {priced && <th className="right">{t.objective.cost}</th>}
              </tr>
            </thead>
            <tbody>
              {objective.usage.map((u) => (
                <tr key={u.agent_id}>
                  <td>{u.agent_id}</td>
                  <td className="right num">{u.runs}</td>
                  <td
                    className="right num"
                    title={t.run.tokenDetail(count(u.input_tokens), count(u.cached_tokens), count(u.output_tokens))}
                  >
                    {used(u) ? compact(used(u)) : u.unreported ? t.common.unknown : ""}
                    {u.simulated && ` (${t.common.simulated})`}
                  </td>
                  {priced && <td className="right num">{u.cost_usd === null ? "" : money(u.cost_usd)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}
      {objective.tasks.length > 0 && <p className="hint">{t.objective.selectTask}</p>}
    </aside>
  );
}
