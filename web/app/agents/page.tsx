"use client";

import { Plus, RefreshCw } from "lucide-react";
import Link from "next/link";
import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { AgentStatus, objectiveUrl, PoolStatus, runUrl, UsageTable } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { ActionButton, CopyButton, Dialog, Empty, ErrorNote, Field, Pending, Section, StateIcon, Time, Toggle } from "@/components/ui";
import { get, send, useAction, useApi } from "@/lib/api";
import { bytes, count, duration, percent, upper } from "@/lib/format";
import { adapterTitle, codes, label } from "@/lib/text";
import type { AdapterInfo, Agent, AgentUsage, Diagnostics, Pool, State } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

const ROLES = codes("role");
const words = t.agents;

export default function AgentsPage() {
  const { data: state } = useOverview();
  const { data: adapters, error, mutate } = useApi<AdapterInfo[]>("/api/adapters");
  const usage = useApi<AgentUsage[]>("/api/usage?days=7");
  const [dialog, setDialog] = useState<"agent" | "pool">();
  const [found, setFound] = useState<number>();
  if (!state) return null;
  return (
    <div className="page">
      <header>
        <h1>{words.title}</h1>
      </header>

      <Section
        title={words.pools}
        help={words.poolsHelp}
        actions={
          <button type="button" className="btn small" onClick={() => setDialog("pool")}>
            <Plus size={14} aria-hidden />
            {words.addPool}
          </button>
        }
      >
        {!state.pools.length && <Empty>{words.noPools}</Empty>}
        <div className={css.pools}>
          {state.pools.map((pool) => (
            <PoolStatus key={pool.id} pool={pool} limit={state.system.quota_soft_limit}>
              <PoolActions pool={pool} />
            </PoolStatus>
          ))}
        </div>
      </Section>

      <Section
        title={words.agents}
        actions={
          <>
            <ActionButton
              className="btn small"
              action={async () => {
                setFound((await send<Agent[]>("/api/agents/detect")).length);
                void mutate();
              }}
            >
              {words.detect}
            </ActionButton>
            <button type="button" className="btn small" onClick={() => setDialog("agent")} disabled={!state.pools.length}>
              <Plus size={14} aria-hidden />
              {words.add}
            </button>
            {found !== undefined && <span className="muted">{words.detected(found)}</span>}
          </>
        }
      >
        {!state.agents.length && <Empty>{words.noAgents}</Empty>}
        <ul>
          {state.agents.map((agent) => (
            <AgentRow key={agent.id} agent={agent} pool={state.pools.find((p) => p.id === agent.pool_id)} />
          ))}
        </ul>
      </Section>

      <Section title={t.usage.week}>
        {usage.data ? (
          <div style={{ maxWidth: 640 }}>
            {usage.data.length ? <UsageTable rows={usage.data} /> : <Empty>{t.usage.none}</Empty>}
          </div>
        ) : (
          <Pending error={usage.error} />
        )}
      </Section>

      <Section title={words.adapters} help={words.adaptersHelp}>
        {adapters ? <Adapters list={adapters} /> : <Pending error={error} />}
      </Section>

      <System state={state} />
      {dialog === "agent" && adapters && (
        <AddAgent adapters={adapters} pools={state.pools} onClose={() => setDialog(undefined)} />
      )}
      {dialog === "pool" && <AddPool onClose={() => setDialog(undefined)} />}
    </div>
  );
}

function PoolActions({ pool }: { pool: Pool }) {
  const { run, busy, error } = useAction();
  const [usd, setUsd] = useState(String(pool.authorized_usd || ""));
  const [editing, setEditing] = useState(false);
  return (
    <>
      {pool.observed_at && (
        <p className="hint">
          {words.observed} <Time value={pool.observed_at} />
        </p>
      )}
      <div className="row">
        {pool.state === "exhausted" && (
          <ActionButton className="btn small" action={() => send(`/api/pools/${pool.id}/available`)}>
            {words.available}
          </ActionButton>
        )}
        <button type="button" className={`btn small quiet ${css.flush}`} onClick={() => setEditing(true)}>
          {t.common.edit}
        </button>
      </div>
      {pool.billing === "api" && (
        <form
          className={css.inline}
          onSubmit={(event) => {
            event.preventDefault();
            void run(() => send(`/api/pools/${pool.id}/authorize`, { usd: Number(usd) }));
          }}
        >
          <label className={css.inline}>
            {words.authorize}
            <input
              className="input"
              type="number"
              min={0}
              step="any"
              required
              value={usd}
              onChange={(e) => setUsd(e.target.value)}
            />
          </label>
          <button type="submit" className="btn small" disabled={busy}>
            {words.authorizeSubmit}
          </button>
        </form>
      )}
      <ErrorNote>{error}</ErrorNote>
      {editing && <EditPool pool={pool} onClose={() => setEditing(false)} />}
    </>
  );
}

function EditPool({ pool, onClose }: { pool: Pool; onClose: () => void }) {
  const [label, setLabel] = useState(pool.label);
  return (
    <EditForm
      title={pool.id}
      save={() => send(`/api/pools/${pool.id}`, { label }, "PATCH")}
      remove={{ name: words.removePool, text: words.removePoolText, action: () => send(`/api/pools/${pool.id}`, {}, "DELETE") }}
      onClose={onClose}
    >
      <Field name={words.poolLabel}>
        <input className="input" required value={label} onChange={(e) => setLabel(e.target.value)} />
      </Field>
    </EditForm>
  );
}

/** What can be changed about an agent or a pool, and the way to get rid of it. */
function EditForm(props: {
  title: string;
  save: () => Promise<unknown>;
  remove: { name: string; text: string; action: () => Promise<unknown> };
  onClose: () => void;
  children: ReactNode;
}) {
  const { run, busy, error } = useAction();
  const { name, text, action } = props.remove;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (await run(props.save)) props.onClose();
  };
  return (
    <Dialog title={`${t.common.edit}: ${props.title}`} onClose={props.onClose}>
      <form className="stack" style={{ gap: 16 }} onSubmit={submit}>
        {props.children}
        <ErrorNote>{error}</ErrorNote>
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy}>
            {t.common.save}
          </button>
          <button type="button" className="btn quiet" onClick={props.onClose}>
            {t.common.cancel}
          </button>
          <span style={{ marginLeft: "auto" }}>
            <ActionButton action={action} confirm={{ title: `${name}?`, text, danger: true }} onDone={props.onClose}>
              {name}
            </ActionButton>
          </span>
        </div>
      </form>
    </Dialog>
  );
}

function AgentRow({ agent, pool }: { agent: Agent; pool?: Pool }) {
  const change = (part: object) => send(`/api/agents/${agent.id}`, part, "PATCH");
  const skills = agent.capabilities.filter((c) => !ROLES.includes(c));
  const [editing, setEditing] = useState(false);
  const others = (role: string) => agent.capabilities.filter((c) => c !== role);
  return (
    <li className={`${css.agent} ${agent.enabled ? "" : css.off}`} data-agent={agent.id}>
      <div style={{ minWidth: 0 }}>
        <div className="row">
          <StateIcon code={agent.health === "ready" ? "available" : agent.health} />
          <strong style={{ fontWeight: 500 }}>{agent.id}</strong>
          {agent.name !== agent.id && <span className="muted">{agent.name}</span>}
        </div>
        <p className="hint">
          {agent.problem || label("health", agent.health)}
          {agent.version && `, ${agent.version}`}
          {agent.probed_at && (
            <>
              , {words.probed} <Time value={agent.probed_at} />
            </>
          )}
        </p>
        {agent.remedy && (
          <p className="hint">
            <code>{agent.remedy}</code>
          </p>
        )}
      </div>
      <dl className="hint">
        <Line name={words.adapter}>
          {[adapterTitle(agent.adapter, agent.adapter_title), agent.config.model, agent.config.effort].filter(Boolean).join(", ")}
        </Line>
        <Line name={words.pool}>{pool?.label ?? agent.pool_id}</Line>
        <Line name={words.integration}>{label("adapter_status", agent.integration)}</Line>
        {skills.length > 0 && <Line name={t.task.needs}>{skills.join(", ")}</Line>}
        {agent.adapter === "mcp" && (
          <Line name={words.connect}>
            <code>nexus mcp --agent {agent.id}</code> <CopyButton small text={`nexus mcp --agent ${agent.id}`} />
          </Line>
        )}
      </dl>
      <div className="stack" style={{ gap: 6 }}>
        <div className="row" style={{ gap: 14 }}>
          {ROLES.map((role) => (
            <Toggle
              key={role}
              checked={agent.capabilities.includes(role)}
              save={(on) => change({ capabilities: on ? [...others(role), role] : others(role) })}
            >
              {label("role", role)}
            </Toggle>
          ))}
        </div>
        <div className="row" style={{ gap: 14 }}>
          <NumberSetting
            name={words.parallel}
            value={agent.max_parallel}
            min={1}
            max={32}
            save={(max_parallel) => change({ max_parallel })}
          />
          <NumberSetting name={words.priority} value={agent.priority} min={0} save={(priority) => change({ priority })} />
        </div>
      </div>
      <div className="row">
        <ActionButton className="btn small" action={() => send(`/api/agents/${agent.id}/probe`)}>
          {words.probe}
        </ActionButton>
        <button type="button" className="btn small" onClick={() => setEditing(true)}>
          {t.common.edit}
        </button>
        <Toggle checked={agent.enabled} save={(enabled) => change({ enabled })}>
          {words.enabled}
        </Toggle>
      </div>
      <div className={css.now}>
        <AgentStatus agent={agent} />
      </div>
      {editing && <EditAgent agent={agent} onClose={() => setEditing(false)} />}
    </li>
  );
}

function EditAgent({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const { model, effort } = agent.config;
  const [value, setValue] = useState({
    name: agent.name,
    model: String(model ?? ""),
    effort: String(effort ?? ""),
    skills: agent.capabilities.filter((c) => !ROLES.includes(c)).join(", "),
  });
  const input = (key: keyof typeof value) => ({
    value: value[key],
    onChange: (e: { target: { value: string } }) => setValue({ ...value, [key]: e.target.value }),
  });
  const save = () => {
    const skills = value.skills.split(",").map((s) => s.trim());
    const capabilities = [...agent.capabilities.filter((c) => ROLES.includes(c)), ...skills.filter(Boolean)];
    const config = { model: value.model.trim() || null, effort: value.effort.trim() || null };
    const body = { name: value.name, capabilities, ...(agent.automated && { config }) };
    return send(`/api/agents/${agent.id}`, body, "PATCH");
  };
  return (
    <EditForm
      title={agent.id}
      save={save}
      remove={{ name: words.removeAgent, text: words.removeAgentText, action: () => send(`/api/agents/${agent.id}`, {}, "DELETE") }}
      onClose={onClose}
    >
      <Field name={words.shownAs}>
        <input className="input" required {...input("name")} />
      </Field>
      {agent.automated && (
        <div className={css.two}>
          <Field name={words.model} hint={words.modelHelp}>
            <input className="input mono" {...input("model")} />
          </Field>
          <Field name={words.effort} hint={words.effortHelp}>
            <input className="input mono" {...input("effort")} />
          </Field>
        </div>
      )}
      <Field name={t.task.needs} hint={words.skillsHelp}>
        <input className="input" {...input("skills")} />
      </Field>
    </EditForm>
  );
}

const Line = ({ name, children }: { name: string; children: ReactNode }) => (
  <div>
    <dt style={{ display: "inline" }}>{name}: </dt>
    <dd style={{ display: "inline", color: "var(--ink-2)" }}>{children}</dd>
  </div>
);

/** Saves what was typed when the user leaves the field or presses Enter. Until then it shows what is stored. */
function NumberSetting(props: {
  name: string;
  value: number;
  min: number;
  max?: number;
  save: (value: number) => Promise<unknown>;
}) {
  const { run, error, clear } = useAction();
  const [text, setText] = useState<string>();
  const commit = async () => {
    const value = Math.trunc(Number(text));
    const valid = text?.trim() && Number.isFinite(value) && value >= props.min;
    if (valid && value !== props.value) await run(() => props.save(value));
    setText(undefined);
  };
  return (
    <>
      <label className={css.inline}>
        {props.name}
        <input
          className="input"
          style={{ width: 56 }}
          type="number"
          min={props.min}
          max={props.max}
          value={text ?? props.value}
          onChange={(e) => setText(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => e.key === "Enter" && commit()}
        />
      </label>
      {error && (
        <Dialog title={props.name} onClose={clear}>
          <ErrorNote>{error}</ErrorNote>
        </Dialog>
      )}
    </>
  );
}

function Adapters({ list }: { list: AdapterInfo[] }) {
  return (
    <div className="scroll">
      <table className="table" style={{ minWidth: 760 }}>
        <thead>
          <tr>
            <th>{words.adapter}</th>
            <th>{words.onThisMachine}</th>
            <th>{words.integration}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {list.map((a) => (
            <tr key={a.name}>
              <td style={{ whiteSpace: "nowrap" }}>{adapterTitle(a.name, a.title)}</td>
              <td>
                {a.automated ? label("probe", a.probe.status) : ""}
                {a.probe.version && <span className="muted">, {a.probe.version}</span>}
                {a.automated && a.probe.status !== "ready" && (
                  <p className="hint">
                    <code>{a.probe.status === "not_installed" ? a.install_hint : a.login_hint}</code>
                  </p>
                )}
              </td>
              <td>{label("adapter_status", a.status)}</td>
              <td className="muted">{label("adapter_note", a.name)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function System({ state }: { state: State }) {
  const { isolation, max_parallel_runs, quota_soft_limit, keep_logs_days, version, paused, running, errors_count } = state.system;
  const isolated = isolation.works && isolation.mode !== "none";
  const { found, error, busy, read } = useDiagnostics([running, paused, errors_count].join());
  const place = useRef<HTMLDivElement>(null);
  const loaded = found !== undefined;
  useEffect(() => {
    // The browser looks for the place before the page has any content.
    if (location.hash === "#diagnostics") place.current?.scrollIntoView();
  }, [loaded]);
  const own = words.diagnostics;
  return (
    <div id="diagnostics" ref={place} className={css.diagnostics}>
      <Section
        title={words.system}
        actions={
          <>
            <button type="button" className="btn small" disabled={busy} onClick={read}>
              <RefreshCw size={14} aria-hidden />
              {own.refresh}
            </button>
            {found && (
              <span className="hint">
                {own.read} <Time value={found.at} exact />
              </span>
            )}
          </>
        }
      >
        <ErrorNote>{error}</ErrorNote>
        <dl className={css.facts}>
          <dt>{own.engine}</dt>
          <dd className="row">
            <StateIcon code={!running ? "failed" : paused ? "paused" : "available"} />
            <span>{!running ? t.shell.engineOff : paused ? own.paused : t.shell.engineOn}</span>
          </dd>
          {found && <Health data={found.data} />}
          <dt>{words.isolation}</dt>
          <dd className="row">
            <StateIcon code={isolated ? "available" : "partly"} />
            <span>{isolated ? words.isolationOn : isolation.mode === "none" ? words.isolationNone : words.isolationOff(isolation.detail)}</span>
          </dd>
          <dt>{words.parallelRuns}</dt>
          <dd>{max_parallel_runs}</dd>
          <dt>{words.softLimit}</dt>
          <dd>{percent(quota_soft_limit)}</dd>
          <dt>{words.keepLogs}</dt>
          <dd>{words.keptLogs(keep_logs_days)}</dd>
          <dt>{words.version}</dt>
          <dd>{version}</dd>
        </dl>
        {found ? <Troubles data={found.data} /> : !error && <Pending />}
      </Section>
    </div>
  );
}

/** Reads the diagnostics once, when asked, and when `cause` changes. With each event they would be too expensive. */
function useDiagnostics(cause: string) {
  const [found, setFound] = useState<{ data: Diagnostics; at: string }>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);
  const read = useCallback(async () => {
    const turn = ++latest.current;
    setBusy(true);
    try {
      const data = await get<Diagnostics>("/api/diagnostics");
      if (turn !== latest.current) return; // a later question has been asked, and its answer counts
      setFound({ data, at: new Date().toISOString() });
      setError(undefined);
    } catch (problem) {
      if (turn === latest.current) setError(problem instanceof Error ? problem.message : String(problem));
    } finally {
      if (turn === latest.current) setBusy(false);
    }
  }, []);
  useEffect(() => {
    void read();
    return () => void latest.current++;
  }, [read, cause]);
  return { found, error, busy, read };
}

const sizeOf = (value: number) =>
  value < 1e9 ? bytes(value) : words.diagnostics.gigabytes(Math.round(value / 1e8) / 10);

function Health({ data: { db, disk, counts } }: { data: Diagnostics }) {
  const own = words.diagnostics;
  return (
    <>
      <dt>{own.database}</dt>
      <dd className="row" data-database={db.integrity_ok ? "ok" : "damaged"}>
        <StateIcon code={db.integrity_ok ? "available" : "failed"} />
        <span>
          {own.schema(db.backend, db.schema_version)}, {db.integrity_ok ? own.intact : own.damaged(db.integrity_detail)}
        </span>
      </dd>
      <dt>{own.disk}</dt>
      <dd className="row">
        <StateIcon code={disk.free_bytes < 1e9 ? "partly" : "available"} />
        <span>
          {own.free(sizeOf(disk.free_bytes))}, {own.home(sizeOf(disk.home_bytes))}
        </span>
      </dd>
      <dt>{own.load}</dt>
      <dd>{own.loads(counts.active_runs, counts.active_chats, counts.pending_approvals)}</dd>
    </>
  );
}

function Troubles({ data }: { data: Diagnostics }) {
  const own = words.diagnostics;
  return (
    <>
      <h3>{own.stalled}</h3>
      {data.stalled_runs.length ? (
        <ul className={css.troubles} data-stalled>
          {data.stalled_runs.map((run) => (
            <li key={run.id}>
              <Link href={runUrl(run.id)}>
                {[label("run_kind", run.kind), run.task_key, run.agent_id].filter(Boolean).join(", ")}
              </Link>{" "}
              <span className="muted">{run.objective_title}</span>
              <p>
                {upper(own.reasons[run.reason] ?? run.reason)}, {own.stalledFor(duration(run.age_seconds * 1000))}
              </p>
            </li>
          ))}
        </ul>
      ) : (
        <Empty>{own.noStalled}</Empty>
      )}
      <h3>{own.errors}</h3>
      {data.recent_errors.length ? (
        <ul className={css.troubles} data-errors>
          {data.recent_errors.map((e) => (
            <li key={e.id}>
              <span className="faint">
                <Time value={e.ts} exact />
              </span>{" "}
              {e.objective_id && (
                <Link href={objectiveUrl(e.objective_id, e.task_id)}>
                  {[e.objective_title, e.task_key].filter(Boolean).join(", ")}
                </Link>
              )}
              <p>{e.text}</p>
            </li>
          ))}
        </ul>
      ) : (
        <Empty>{own.noErrors}</Empty>
      )}
      {data.log_tail.length > 0 && (
        <details>
          <summary className="muted">
            {own.log} ({count(data.log_tail.length)})
          </summary>
          <pre className={css.log}>{data.log_tail.join("\n")}</pre>
        </details>
      )}
    </>
  );
}

function AddAgent({ adapters, pools, onClose }: { adapters: AdapterInfo[]; pools: Pool[]; onClose: () => void }) {
  const { run, busy, error } = useAction();
  const [value, setValue] = useState({
    id: "",
    adapter: adapters[0]?.name ?? "",
    pool_id: pools[0]?.id ?? "",
    model: "",
  });
  const input = (key: keyof typeof value) => ({
    value: value[key],
    onChange: (e: { target: { value: string } }) => setValue({ ...value, [key]: e.target.value }),
  });
  const chosen = adapters.find((a) => a.name === value.adapter);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const { model, ...rest } = value;
    const body = { ...rest, id: rest.id.trim(), config: model.trim() ? { model: model.trim() } : {} };
    if (await run(() => send("/api/agents", body))) onClose();
  };
  return (
    <Dialog title={words.add} onClose={onClose}>
      <form className="stack" style={{ gap: 16 }} onSubmit={submit}>
        <Field name={words.adapter} hint={label("adapter_note", value.adapter)}>
          <select className="input" {...input("adapter")}>
            {adapters.map((a) => (
              <option key={a.name} value={a.name}>
                {adapterTitle(a.name, a.title)}
              </option>
            ))}
          </select>
        </Field>
        <div className={css.two}>
          <Field name={words.id} hint={words.idHelp}>
            <input className="input mono" required pattern="[a-z0-9][a-z0-9._\-]*" {...input("id")} />
          </Field>
          <Field name={words.pool}>
            <select className="input" {...input("pool_id")}>
              {pools.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </Field>
        </div>
        {chosen?.automated && (
          <Field name={words.model} hint={words.modelHelp}>
            <input className="input mono" {...input("model")} />
          </Field>
        )}
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy}>
            {words.add}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function AddPool({ onClose }: { onClose: () => void }) {
  const { run, busy, error } = useAction();
  const [value, setValue] = useState({ id: "", provider: "", label: "", billing: "subscription" });
  const input = (key: keyof typeof value) => ({
    value: value[key],
    onChange: (e: { target: { value: string } }) => setValue({ ...value, [key]: e.target.value }),
  });
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (await run(() => send("/api/pools", value))) onClose();
  };
  return (
    <Dialog title={words.addPool} onClose={onClose}>
      <form className="stack" style={{ gap: 16 }} onSubmit={submit}>
        <Field name={words.poolLabel}>
          <input className="input" required {...input("label")} />
        </Field>
        <div className={css.two}>
          <Field name={words.id} hint={words.idHelp}>
            <input className="input mono" required pattern="[a-z0-9][a-z0-9._\-]*" {...input("id")} />
          </Field>
          <Field name={words.provider}>
            <input className="input" required {...input("provider")} />
          </Field>
        </div>
        <Field name={words.billing}>
          <select className="input" {...input("billing")}>
            {codes("billing").map((code) => (
              <option key={code} value={code}>
                {label("billing", code)}
              </option>
            ))}
          </select>
        </Field>
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy}>
            {words.addPool}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
