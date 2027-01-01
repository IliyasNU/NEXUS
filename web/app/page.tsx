"use client";

import Link from "next/link";
import { ArrowUpRight, FileCode2, PencilLine } from "lucide-react";
import { useState } from "react";
import { ActiveChatRow, ActiveRunRow, AgentStatus, Approvals, Feed, ObjectiveRow, PoolStatus, Rows, runUrl } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { ActionButton, Empty, Section } from "@/components/ui";
import { send, useApi } from "@/lib/api";
import type { Agent, HistoryEvent, State } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./pages.module.css";

const FINISHED = ["accepted", "cancelled"];
const LATEST = 40; // how many finished objectives /api/state has
const FIRST = 2; // more would push away who is working

export default function Overview() {
  const { data: state } = useOverview();
  if (!state) return null;
  const projects = new Map(state.projects.map((p) => [p.id, p.name]));
  const byHand = new Set(state.agents.filter((a) => a.adapter === "manual").map((a) => a.id));
  const waiting = state.active_runs.filter((r) => byHand.has(r.agent_id ?? "") && r.state === "running");
  const working = state.active_runs.filter((r) => !waiting.includes(r));
  const open = state.objectives.filter((o) => !FINISHED.includes(o.state));
  const finished = state.objectives.filter((o) => FINISHED.includes(o.state));
  const incomplete = !state.agents.length || !state.projects.length || !state.objectives.length;
  return (
    <div className="page">
      <header>
        <h1>{t.overview.title}</h1>
      </header>
      {incomplete && (state.projects.length && state.agents.length ? <Welcome state={state} /> : <FirstSteps state={state} />)}
      {!incomplete && (
        <div className={css.overview}>
          <div className="stack" style={{ gap: 28 }}>
            <Section title={t.overview.needsYou}>
              {!state.approvals.length && !waiting.length && <Empty>{t.overview.nothingNeeded}</Empty>}
              <Approvals list={state.approvals.slice(0, FIRST)} pools={state.pools} />
              {state.approvals.length > FIRST && (
                <Link href="/approvals/">{t.overview.allDecisions(state.approvals.length)}</Link>
              )}
              {waiting.length > 0 && (
                <Rows>
                  {waiting.map((run) => (
                    <li key={run.id} className="row" style={{ padding: "8px 4px" }}>
                      <span className="grow">
                        {t.overview.handOut}: {run.agent_id}, <code>{run.task_key}</code>{" "}
                        <span className="faint">{run.objective_title}</span>
                      </span>
                      <Link className="btn small" href={runUrl(run.id)}>
                        {t.overview.setup.open}
                      </Link>
                    </li>
                  ))}
                </Rows>
              )}
            </Section>
            <Section title={t.overview.running}>
              {working.length + state.active_chats.length ? (
                <Rows>
                  {state.active_chats.map((chat) => (
                    <li key={chat.id}>
                      <ActiveChatRow chat={chat} agents={state.agents} />
                    </li>
                  ))}
                  {working.map((run) => (
                    <li key={run.id}>
                      <ActiveRunRow run={run} />
                    </li>
                  ))}
                </Rows>
              ) : (
                <Empty>{state.system.paused ? t.overview.idlePaused : t.overview.idle}</Empty>
              )}
            </Section>
            <Section title={t.overview.objectives}>
              {open.length ? (
                <Rows>
                  {open.map((o) => (
                    <li key={o.id}>
                      <ObjectiveRow objective={o} project={projects.get(o.project_id)} />
                    </li>
                  ))}
                </Rows>
              ) : (
                <Empty>{t.overview.noObjectives}</Empty>
              )}
            </Section>
            <Section title={t.overview.team} actions={<Link href="/agents/">{t.overview.toTeam}</Link>}>
              <Rows>
                {state.agents.map((agent) => (
                  <li key={agent.id}>
                    <AgentStatus agent={agent} named />
                  </li>
                ))}
              </Rows>
            </Section>
            {finished.length > 0 && (
              <Section title={t.overview.finished}>
                <Rows>
                  {finished.map((o) => (
                    <li key={o.id}>
                      <ObjectiveRow objective={o} project={projects.get(o.project_id)} />
                    </li>
                  ))}
                </Rows>
                {finished.length >= LATEST && <p className="hint">{t.overview.olderFinished(finished.length)}</p>}
              </Section>
            )}
          </div>
          <Side state={state} />
        </div>
      )}
    </div>
  );
}

function Side({ state }: { state: State }) {
  const { data: events } = useApi<HistoryEvent[]>("/api/events?limit=14");
  return (
    <div className="stack" style={{ gap: 28 }}>
      <Section title={t.overview.resources}>
        <div>
          {state.pools.map((pool) => (
            <PoolStatus key={pool.id} pool={pool} limit={state.system.quota_soft_limit} />
          ))}
        </div>
        {!state.pools.length && <Empty>{t.overview.noResources}</Empty>}
      </Section>
      <Section title={t.overview.feed}>
        <Feed events={events ?? []} short />
        <Link href="/history/">{t.overview.allHistory}</Link>
      </Section>
    </div>
  );
}

function Welcome({ state }: { state: State }) {
  const words = t.overview.welcome;
  const [id, setId] = useState(state.projects[0]?.id);
  const project = state.projects.find((p) => p.id === id) ?? state.projects[0]!;
  const { data } = useApi<{ project_id: string | null }>("/api/orbit");
  const openOrbit = () => {
    const host = (window as Window & { chrome?: { webview?: { postMessage: (v: string) => void } } }).chrome?.webview;
    if (host) host.postMessage("orbit");
    else window.open("http://localhost:8000/", "_blank", "noopener,noreferrer");
  };
  return <div className={css.overview}>
    <div className="stack" style={{ gap: 20 }}>
      <div className="row wrap">
        <label className="muted" htmlFor="starter-project">{words.project}</label>
        <select id="starter-project" className="input" style={{ width: "auto", maxWidth: "100%" }} value={project.id} onChange={(e) => setId(e.target.value)}>
          {state.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <code className="faint clip">{project.default_branch}</code>
        {data?.project_id === project.id && <button className="btn small quiet" onClick={openOrbit} style={{ marginLeft: "auto" }}>
          {words.orbit}<ArrowUpRight size={15} aria-hidden />
        </button>}
      </div>
      <section className={css.welcome}>
        <PencilLine size={24} color="var(--accent-ink)" aria-hidden />
        <h2>{words.plan}</h2>
        <p className="muted">{words.intro}</p>
        <Link className="btn primary" href={"/new/?project=" + project.id}>{words.write}</Link>
      </section>
      <section className={css.welcome}>
        <FileCode2 size={24} color="var(--accent-ink)" aria-hidden />
        <h2>{words.example}</h2>
        <p className="muted">{words.detail}</p>
        <Link className="btn" href={"/new/?example=hello&project=" + project.id}>{words.preview}</Link>
      </section>
      <p className="hint">{words.note} {words.drafts}</p>
    </div>
    <Section title={words.team}>
      {state.agents.map((agent) => {
        const ready = !agent.obstacle && !agent.problem && agent.health === "ready";
        return <div className={css.member} key={agent.id}>
          <strong>{agent.adapter_title}</strong>
          <span style={{ color: ready ? "var(--good-ink)" : "var(--ink-3)" }}>
            {agent.obstacle || agent.problem || (ready ? words.ready : words.unknown)}
          </span>
        </div>;
      })}
      <Link href="/agents/">{words.manage}</Link>
    </Section>
  </div>;
}

function FirstSteps({ state }: { state: State }) {
  const words = t.overview.setup;
  const [found, setFound] = useState<number>();
  const detect = async () => setFound((await send<Agent[]>("/api/agents/detect")).length);
  const steps = [
    {
      ready: state.agents.length > 0,
      title: words.agents,
      text: found === 0 ? words.nothingFound : words.agentsText,
      action: found === 0 ? <Go href="/agents/" /> : <ActionButton action={detect}>{words.detect}</ActionButton>,
    },
    { ready: state.projects.length > 0, title: words.project, text: words.projectText, action: <Go href="/projects/?add=1" /> },
    { ready: state.objectives.length > 0, title: words.objective, text: words.objectiveText, action: <Go href="/new/" /> },
  ];
  return (
    <Section title={words.title}>
      <ol className={css.steps}>
        {steps.map((step) => (
          <li key={step.title} className={step.ready ? css.ready : undefined}>
            <span>
              <strong style={{ fontWeight: 500 }}>{step.title}</strong>
              <br />
              <span className="muted">{step.text}</span>
            </span>
            {!step.ready && step.action}
          </li>
        ))}
      </ol>
    </Section>
  );
}

const Go = ({ href }: { href: string }) => (
  <Link className="btn" href={href}>
    {t.overview.setup.open}
  </Link>
);
