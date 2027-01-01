"use client";

import { ArrowUp, Plus, Square } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Approvals, chatUrl, objectiveUrl, TaskProgress, WaitNote, waitingFor } from "@/components/blocks";
import { Markdown } from "@/components/Markdown";
import { engineState, useOverview } from "@/components/Shell";
import { ActionButton, Dialog, Elapsed, Empty, ErrorNote, Field, Pending, StateBadge, StateIcon, Switch, Time } from "@/components/ui";
import { refresh, send, useAction, useApi } from "@/lib/api";
import { upper } from "@/lib/format";
import { onActivity } from "@/lib/live";
import { label } from "@/lib/text";
import type { Chat, ChatMessage, ObjectiveSummary, Proposal, State } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./chat.module.css";

export default function ChatPage() {
  const id = useSearchParams().get("id");
  const { data: state } = useOverview();
  const { data: chats } = useApi<(Chat & { answering: boolean })[]>("/api/chats");
  if (!state) return null;
  if (!state.projects.length) {
    return (
      <div className="page">
        <h1>{t.chat.title}</h1>
        <Empty>
          {t.chat.noProjects} <Link href="/projects/?add=1">{t.create.toProjects}</Link>
        </Empty>
      </div>
    );
  }
  return (
    <div className={`${css.page} ${id ? css.open : ""}`}>
      <div className={css.list}>
        <Link className="btn" href="/chat/" aria-current={id ? undefined : "page"}>
          <Plus size={16} aria-hidden />
          {t.chat.fresh}
        </Link>
        <nav aria-label={t.chat.list}>
          {chats?.map((chat) => (
            <Link key={chat.id} href={chatUrl(chat.id)} aria-current={chat.id === id ? "page" : undefined}>
              <span className="clip">{chat.title}</span>
              <span className="hint clip">
                {chat.project_name}, {chat.answering ? t.chat.thinking : <Time value={chat.updated_at} />}
              </span>
            </Link>
          ))}
          {chats?.length === 0 && <Empty>{t.chat.none}</Empty>}
        </nav>
      </div>
      {id ? <Conversation key={id} id={id} state={state} /> : <Fresh state={state} />}
    </div>
  );
}

/** Before the first message: about which project, and with whom. */
function Fresh({ state }: { state: State }) {
  const router = useRouter();
  const [project, setProject] = useState(state.projects[0]?.id ?? "");
  const [agent, setAgent] = useState("");
  const { data: hidden } = useApi<{ files: number }>(project && `/api/projects/${project}/uncommitted`);
  const begin = async (text: string) => {
    const chat = await send<Chat>("/api/chats", { project_id: project, text, agent_id: agent || null });
    router.push(chatUrl(chat.id));
  };
  return (
    <div className={css.talk}>
      <div className={css.fresh}>
        <h1>{t.chat.title}</h1>
        <SystemLine state={state} />
        <p className="muted">{t.chat.intro}</p>
        <div className={css.choice}>
          <Field name={t.chat.project} hint={hidden?.files ? t.create.uncommitted(hidden.files) : undefined}>
            <select className="input" value={project} onChange={(e) => setProject(e.target.value)}>
              {state.projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </Field>
          <Field name={t.chat.agent}>
            <AgentSelect state={state} value={agent} onChange={setAgent} />
          </Field>
        </div>
        {!able(state).length && (
          <Empty>
            {t.chat.noAgents} <Link href="/agents/">{t.chat.toAgents}</Link>
          </Empty>
        )}
      </div>
      <Composer say={begin} draft="new" examples={t.chat.examples} />
    </div>
  );
}

/** What goes on in NEXUS as a whole, without asking anybody. */
function SystemLine({ state }: { state: State }) {
  const { running, paused } = state.system;
  const ready = state.agents.filter((a) => !a.obstacle).length;
  return (
    <div className={css.system} role="group" aria-label={t.chat.system}>
      <Link href="/agents/#diagnostics" className={css.engine}>
        <StateIcon code={!running ? "failed" : paused ? "paused" : "available"} />
        {engineState(state)}
      </Link>
      <span>{t.chat.ready(ready, state.agents.length)}</span>
      <span>{t.chat.activeRuns(state.active_runs.length)}</span>
      {state.approvals.length ? (
        <Link href="/approvals/">{t.chat.decisions(state.approvals.length)}</Link>
      ) : (
        <span>{t.chat.decisions(0)}</span>
      )}
    </div>
  );
}

/** Programs that answer by themselves and are not paid by use. */
const able = (state: State) =>
  state.agents.filter((a) => a.automated && state.pools.find((p) => p.id === a.pool_id)?.billing !== "api");

function AgentSelect(props: { state: State; value: string; onChange: (id: string) => void; named?: boolean }) {
  const { state, value, onChange, named, ...rest } = props;
  return (
    <select
      {...rest}
      className="input"
      aria-label={named ? t.chat.agent : undefined}
      value={value}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">{t.chat.anyAgent}</option>
      {able(state).map((a) => (
        <option key={a.id} value={a.id}>
          {a.name}
          {a.obstacle && ` (${a.obstacle})`}
        </option>
      ))}
    </select>
  );
}

function Conversation({ id, state }: { id: string; state: State }) {
  const path = `/api/chats/${id}`;
  const { data, error } = useApi<Chat & { messages: ChatMessage[] }>(path);
  const chat = data?.id === id ? data : undefined; // while it loads, there is still the one before
  const last = chat?.messages.at(-1);
  const active = last && last.state !== "finished" ? last.id : undefined;
  useEffect(() => onActivity((seen) => void (active && active in seen && refresh((x) => x === path))), [active, path]);
  useStayAtEnd(chat);
  const change = useAction();
  const [renaming, setRenaming] = useState(false);
  const router = useRouter();

  if (!chat) {
    return (
      <div className={css.talk}>
        <Pending error={error} missing={t.chat.missing} />
      </div>
    );
  }
  return (
    <div className={css.talk}>
      <header className={css.head}>
        <Link className={css.back} href="/chat/">
          {t.chat.all}
        </Link>
        <h1>{chat.title}</h1>
        <div className="row wrap">
          <Link className="muted" href={`/projects/?id=${chat.project_id}`}>
            {chat.project_name}
          </Link>
          <span className={css.who}>
            <AgentSelect
              named
              state={state}
              value={chat.agent_id ?? ""}
              onChange={(agent_id) => void change.run(() => send(path, { agent_id }, "PATCH"))}
            />
          </span>
          <button type="button" className="btn small quiet" onClick={() => setRenaming(true)}>
            {t.chat.rename}
          </button>
          <ActionButton
            className="btn small quiet"
            action={() => send(path, {}, "DELETE")}
            confirm={{ title: t.chat.remove, text: t.chat.removeText, danger: true }}
            onDone={() => router.push("/chat/")}
          >
            {t.chat.remove}
          </ActionButton>
        </div>
        <SystemLine state={state} />
        <ErrorNote>{change.error}</ErrorNote>
      </header>
      <ol className={css.messages} aria-live="polite">
        {chat.messages.map((message, i) => (
          <li key={message.id} className={message.role === "user" ? css.mine : css.theirs} data-role={message.role}>
            {message.role === "user" ? (
              <>
                <span className="visually-hidden">{t.chat.you}</span>
                {message.text}
              </>
            ) : (
              <Answer message={message} next={chat.messages[i + 1]} state={state} path={path} />
            )}
          </li>
        ))}
      </ol>
      <Composer say={(text) => send(`${path}/messages`, { text })} draft={id} stop={active && (() => send(`${path}/stop`))} />
      {renaming && <Rename chat={chat} path={path} onClose={() => setRenaming(false)} />}
    </div>
  );
}

/** New text stays in view, unless somebody has scrolled up to read. */
function useStayAtEnd(content: unknown) {
  const near = useRef(true);
  useEffect(() => {
    const look = () => {
      near.current = document.documentElement.scrollHeight - innerHeight - scrollY < 120;
    };
    addEventListener("scroll", look, { passive: true });
    return () => removeEventListener("scroll", look);
  }, []);
  useLayoutEffect(() => {
    if (near.current) scrollTo({ top: document.documentElement.scrollHeight });
  }, [content]);
}

function Answer(props: { message: ChatMessage; next?: ChatMessage; state: State; path: string }) {
  const { message, next, state, path } = props;
  const { steps } = message;
  const running = message.state !== "finished";
  const failed = !running && message.outcome !== "completed";
  const agent = state.agents.find((a) => a.id === message.agent_id)?.name ?? message.agent_id;
  return (
    <>
      <div className={css.by}>
        <strong>{agent}</strong>
        <span className="faint">
          {running ? <Elapsed from={message.created_at} to={null} /> : <Time value={message.finished_at} />}
        </span>
      </div>
      {steps.length > 0 && (
        <details className={css.steps}>
          <summary>{t.chat.steps(steps.length)}</summary>
          <ol>
            {steps.map((step, i) => (
              <li key={i} className={step.kind === "tool" ? "mono" : undefined}>
                {step.text}
              </li>
            ))}
          </ol>
        </details>
      )}
      {message.text && <Markdown text={message.text} />}
      {running && (
        <p className={css.now} role="status">
          <span className={css.dots} aria-hidden />
          <span className="clip">
            {message.state === "created" ? t.chat.preparing : (steps.findLast((s) => s.kind === "tool")?.text ?? t.chat.thinking)}
          </span>
        </p>
      )}
      {!running && !failed && !message.text && !message.proposal && <Empty>{t.chat.noText}</Empty>}
      {failed && (
        <div className={css.failed}>
          <p>
            {upper(label("outcome", message.outcome))}
            {message.error && `: ${message.error}`}
          </p>
          {next?.role === "agent" && (
            <p className="muted">
              {t.chat.goesOn(state.agents.find((a) => a.id === next.agent_id)?.name ?? next.agent_id ?? "")}
            </p>
          )}
          {!next && (
            <ActionButton className="btn small" action={() => send(`${path}/again`)}>
              {t.chat.again}
            </ActionButton>
          )}
        </div>
      )}
      {message.proposal && <ProposalCard message={message} proposal={message.proposal} state={state} />}
    </>
  );
}

/** What an agent suggests. Once the user has agreed, the same card follows the work to its end. */
function ProposalCard({ message, proposal, state }: { message: ChatMessage; proposal: Proposal; state: State }) {
  const objective = state.objectives.find((o) => o.id === message.objective_id);
  const started = !!message.objective_id;
  return (
    <article className={css.proposal} data-proposal={started ? "started" : "open"}>
      {started ? (
        <>
          <header>
            <span className="hint">{t.chat.proposal}</span>
            <h3>{objective?.title ?? proposal.title}</h3>
            {objective && (
              <StateBadge section="objective_state" code={objective.waits ? "waiting" : objective.state} held={objective.held} />
            )}
          </header>
          <Followed id={message.objective_id ?? ""} objective={objective} state={state} />
          {proposal.description && <Markdown text={objective?.description ?? proposal.description} />}
          <Plan proposal={proposal} />
        </>
      ) : (
        <Confirmation message={message} proposal={proposal} />
      )}
    </article>
  );
}

/** How the work goes that came out of a proposal. */
function Followed({ id, objective, state }: { id: string; objective?: ObjectiveSummary; state: State }) {
  const waiting = state.approvals.filter((a) => a.objective_id === id);
  const open = !!objective && !["accepted", "cancelled"].includes(objective.state);
  return (
    <>
      {objective && <TaskProgress counts={objective.tasks} open={open} detailed />}
      {objective && !waiting.length && <WaitNote>{waitingFor(objective, false, state.system.paused)}</WaitNote>}
      <Approvals list={waiting} pools={state.pools} place="objective" />
      <div>
        <Link href={objectiveUrl(id)}>{t.chat.toObjective}</Link>
      </div>
    </>
  );
}

/** Nothing starts before the user has seen the plan here and agreed to it. */
function Confirmation({ message, proposal }: { message: ChatMessage; proposal: Proposal }) {
  const [title, setTitle] = useState(proposal.title);
  const [description, setDescription] = useState(proposal.description);
  const [autonomy, setAutonomy] = useState<Autonomy>("supervised");
  const [adjusting, setAdjusting] = useState(false);
  const planned = !!proposal.tasks?.length;
  const next = planned
    ? autonomy === "manual" ? t.chat.approveFirst : t.chat.startsNow
    : autonomy === "autonomous" ? t.chat.plannerStarts : t.chat.plannerFirst;
  // An empty text would not remove the description: the server would take the one that was proposed.
  const complete = title.trim() !== "" && (description.trim() !== "" || !proposal.description);
  const restore = () => {
    setTitle(proposal.title);
    setDescription(proposal.description);
    setAdjusting(false);
  };
  return (
    <>
      <header>
        <span className="hint">{t.chat.proposal}</span>
        <h3>{title.trim() || proposal.title}</h3>
      </header>
      {adjusting ? (
        <div className="stack">
          <Field name={t.chat.goalTitle}>
            <input className="input" required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
          </Field>
          <Field name={t.chat.goalDescription}>
            <textarea className="input" rows={5} value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
        </div>
      ) : (
        description && <Markdown text={description} />
      )}
      <div>
        <button type="button" className="btn small" onClick={adjusting ? restore : () => setAdjusting(true)}>
          {adjusting ? t.chat.asProposed : t.chat.adjust}
        </button>
      </div>
      <Plan proposal={proposal} />
      <div className={css.autonomy}>
        <span className="muted">{t.chat.autonomy}</span>
        <Switch label={t.chat.autonomy} value={autonomy} onChange={setAutonomy} options={AUTONOMY} />
        <p className="hint">{label("autonomy_help", autonomy)}</p>
      </div>
      <p className="hint">
        {next} {t.chat.change}
      </p>
      <div>
        <ActionButton
          className="btn primary"
          aria-label={t.chat.acceptHelp}
          disabled={!complete}
          action={() => send(`/api/proposals/${message.id}`, { title: title.trim(), description: description.trim(), autonomy })}
        >
          {t.chat.accept}
        </ActionButton>
      </div>
    </>
  );
}

type Autonomy = "supervised" | "manual" | "autonomous";
const AUTONOMY: Record<Autonomy, string> = {
  supervised: upper(label("autonomy", "supervised")),
  manual: upper(label("autonomy", "manual")),
  autonomous: upper(label("autonomy", "autonomous")),
};

/** The tasks with what has to be true at the end. The commands that check it are one click away. */
function Plan({ proposal: { tasks } }: { proposal: Proposal }) {
  if (!tasks?.length) return <p className="hint">{t.chat.noPlan}</p>;
  const all = (part: "criteria" | "checks") => tasks.reduce((n, task) => n + task[part].length, 0);
  return (
    <div className="stack">
      <p className="muted">{t.chat.plan(tasks.length, all("criteria"), all("checks"))}</p>
      <ol className={css.tasks}>
        {tasks.map((task) => (
          <li key={task.key}>
            <span>
              {task.title} <span className="faint mono">{task.key}</span>
              {task.depends_on.length > 0 && <span className="faint"> {t.chat.after(task.depends_on.join(", "))}</span>}
            </span>
            <ul>
              {task.criteria.map((c) => (
                <li key={c.id}>
                  {c.text}
                  {!c.check && <span className="faint"> ({t.task.byReview})</span>}
                </li>
              ))}
            </ul>
            <details>
              <summary>{t.chat.description}</summary>
              {task.description && <Markdown text={task.description} />}
              {task.checks.map((check) => (
                <code key={check.id}>{check.run}</code>
              ))}
            </details>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** What was typed in each conversation and not sent yet. */
const drafts = new Map<string, string>();

function Composer(props: {
  say: (text: string) => Promise<unknown>;
  draft: string;
  stop?: false | "" | (() => Promise<unknown>);
  examples?: string[];
}) {
  const { say, draft, stop, examples } = props;
  const { run, busy, error } = useAction();
  const [text, setText] = useState(drafts.get(draft) ?? "");
  const write = (value: string) => {
    drafts.set(draft, value);
    setText(value);
  };
  const ready = !busy && !stop && text.trim() !== "";
  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (!ready) return;
    const sent = text;
    write("");
    void run(() => say(sent)).then((ok) => ok || write(sent));
  };
  return (
    <form className={css.composer} onSubmit={submit}>
      {examples && !text && (
        <div className="row wrap">
          {examples.map((example) => (
            <button key={example} type="button" className="btn small" onClick={() => write(example)}>
              {example}
            </button>
          ))}
        </div>
      )}
      <ErrorNote>{error}</ErrorNote>
      <div className={css.box}>
        <textarea
          rows={1}
          autoFocus
          aria-label={t.chat.message}
          placeholder={t.chat.placeholder}
          title={t.chat.keys}
          value={text}
          onChange={(e) => write(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
            e.preventDefault();
            submit();
          }}
        />
        {stop ? (
          <button type="button" className="btn icon" aria-label={t.chat.stop} title={t.chat.stop} disabled={busy} onClick={() => run(stop)}>
            <Square size={14} />
          </button>
        ) : (
          <button type="submit" className="btn primary icon" aria-label={t.chat.send} title={t.chat.send} disabled={!ready}>
            <ArrowUp size={16} />
          </button>
        )}
      </div>
    </form>
  );
}

function Rename({ chat, path, onClose }: { chat: Chat; path: string; onClose: () => void }) {
  const { run, busy, error } = useAction();
  const [title, setTitle] = useState(chat.title);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (await run(() => send(path, { title }, "PATCH"))) onClose();
  };
  return (
    <Dialog title={t.chat.rename} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <Field name={t.chat.name}>
          <input className="input" required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy || !title.trim()}>
            {t.common.save}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
