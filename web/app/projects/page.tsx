"use client";

import { Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import { ObjectiveRow, Rows } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { ActionButton, Dialog, Empty, ErrorNote, Field, Pending, Section, Time } from "@/components/ui";
import { send, useAction, useApi } from "@/lib/api";
import { codes, label } from "@/lib/text";
import type { MemoryEntry, ObjectiveSummary, Project } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

export default function ProjectsPage() {
  const { data: state } = useOverview();
  const params = useSearchParams();
  const router = useRouter();
  const adding = params.has("add");
  const project = state?.projects.find((p) => p.id === params.get("id")) ?? state?.projects[0];
  return (
    <div className="page">
      <header>
        <h1>{t.projects.title}</h1>
        <Link className="btn" href="/projects/?add=1" style={{ marginLeft: "auto" }}>
          <Plus size={15} aria-hidden />
          {t.projects.add}
        </Link>
      </header>
      {!project && <Empty>{t.projects.empty}</Empty>}
      {project && (
        <div className={css.columns}>
          <nav className={css.pick} aria-label={t.projects.title}>
            {state?.projects.map((p) => (
              <Link key={p.id} href={`/projects/?id=${p.id}`} aria-current={p.id === project.id ? "true" : undefined}>
                <span className="clip" style={{ fontWeight: 500 }}>
                  {p.name}
                </span>
                <code className="clip faint" title={p.repo_path}>
                  {p.repo_path}
                </code>
              </Link>
            ))}
          </nav>
          <div className="stack" style={{ gap: 32 }}>
            <Settings key={JSON.stringify({ ...project, memory_entries: 0 })} project={project} />
            <Memory project={project} />
            <Objectives project={project} />
          </div>
        </div>
      )}
      {adding && <AddProject onClose={() => router.replace("/projects/")} />}
    </div>
  );
}

function AddProject({ onClose }: { onClose: () => void }) {
  const { run, busy, error } = useAction();
  const [value, setValue] = useState({ path: "", name: "", branch: "", setup: "", commands: "" });
  const [create, setCreate] = useState(false);
  const router = useRouter();
  const input = (key: keyof typeof value) => ({
    value: value[key],
    onChange: (e: { target: { value: string } }) => setValue({ ...value, [key]: e.target.value }),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const added = await send<Project>("/api/projects", {
        path: value.path.trim(),
        name: value.name.trim() || null,
        branch: value.branch.trim() || null,
        settings: { setup: lines(value.setup), commands: lines(value.commands) },
        create,
      });
      router.replace(`/projects/?id=${added.id}`);
    });
  };
  return (
    <Dialog title={t.projects.add} onClose={onClose}>
      <form className="stack" style={{ gap: 16 }} onSubmit={submit}>
        <Field name={t.projects.path} hint={t.projects.pathHelp}>
          <input className="input mono" required {...input("path")} />
        </Field>
        <label className="check">
          <input type="checkbox" checked={create} onChange={(e) => setCreate(e.target.checked)} />
          {t.projects.create}
        </label>
        <div className={css.two}>
          <Field name={t.projects.name} hint={t.projects.nameHelp}>
            <input className="input" {...input("name")} />
          </Field>
          <Field name={t.projects.branch} hint={t.projects.branchHelp}>
            <input className="input mono" {...input("branch")} />
          </Field>
        </div>
        <Field name={t.projects.setup} hint={t.projects.setupHelp}>
          <textarea className="input mono" rows={2} spellCheck={false} {...input("setup")} />
        </Field>
        <Field name={t.projects.commands} hint={t.projects.commandsHelp}>
          <textarea className="input mono" rows={2} spellCheck={false} {...input("commands")} />
        </Field>
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy}>
            {t.projects.add}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function Settings({ project }: { project: Project }) {
  const { run, busy, error } = useAction();
  const { setup = [], commands = [] } = project.settings;
  const router = useRouter();
  const [value, setValue] = useState({
    name: project.name,
    path: project.repo_path,
    branch: project.default_branch,
    setup: setup.join("\n"),
    commands: commands.join("\n"),
  });
  const input = (key: keyof typeof value) => ({
    value: value[key],
    onChange: (e: { target: { value: string } }) => setValue({ ...value, [key]: e.target.value }),
  });
  const saved = {
    name: project.name,
    path: project.repo_path,
    branch: project.default_branch,
    settings: { setup, commands },
  };
  const wanted = {
    name: value.name.trim(),
    path: value.path.trim(),
    branch: value.branch.trim(),
    settings: { setup: lines(value.setup), commands: lines(value.commands) },
  };
  const save = (event: FormEvent) => {
    event.preventDefault();
    const path = wanted.path === saved.path ? undefined : wanted.path; // only a move has to be checked
    void run(() => send(`/api/projects/${project.id}`, { ...wanted, path }, "PATCH"));
  };
  return (
    <Section
      title={t.projects.settings}
      actions={
        <ActionButton
          className="btn small"
          action={() => send(`/api/projects/${project.id}`, {}, "DELETE")}
          confirm={{ title: `${t.projects.remove}: ${project.name}?`, text: t.projects.removeText, danger: true }}
          onDone={() => router.replace("/projects/")}
        >
          {t.projects.remove}
        </ActionButton>
      }
    >
      <form className="stack" style={{ gap: 16 }} onSubmit={save}>
        <div className={css.two}>
          <Field name={t.projects.name}>
            <input className="input" required {...input("name")} />
          </Field>
          <Field name={t.projects.branch} hint={t.projects.branchChange}>
            <input className="input mono" required {...input("branch")} />
          </Field>
        </div>
        <Field name={t.projects.path} hint={t.projects.pathChange}>
          <input className="input mono" required {...input("path")} />
        </Field>
        <div className={css.two}>
          <Field name={t.projects.setup} hint={t.projects.setupHelp}>
            <textarea className="input mono" spellCheck={false} {...input("setup")} />
          </Field>
          <Field name={t.projects.commands} hint={t.projects.commandsHelp}>
            <textarea className="input mono" spellCheck={false} {...input("commands")} />
          </Field>
        </div>
        <ErrorNote>{error}</ErrorNote>
        {JSON.stringify(wanted) !== JSON.stringify(saved) && (
          <div>
            <button type="submit" className="btn primary" disabled={busy}>
              {t.common.save}
            </button>
          </div>
        )}
      </form>
    </Section>
  );
}

/** All of them. The overview has only the latest ones. */
function Objectives({ project }: { project: Project }) {
  const { data, error } = useApi<ObjectiveSummary[]>(`/api/objectives?project_id=${project.id}`, { keepPreviousData: false });
  return (
    <Section
      title={t.projects.objectives}
      actions={
        <Link className="btn small" href={`/new/?project=${project.id}`}>
          {t.shell.newObjective}
        </Link>
      }
    >
      {!data && <Pending error={error} />}
      {data?.length === 0 && <Empty>{t.projects.noObjectives}</Empty>}
      {data && data.length > 0 && (
        <Rows>
          {data.map((o) => (
            <li key={o.id}>
              <ObjectiveRow objective={o} />
            </li>
          ))}
        </Rows>
      )}
    </Section>
  );
}

function Memory({ project }: { project: Project }) {
  const { data } = useApi<MemoryEntry[]>(`/api/projects/${project.id}/memory`);
  const { run, busy, error } = useAction();
  const [kind, setKind] = useState("decision");
  const [text, setText] = useState("");
  const active = data?.filter((m) => m.status === "active") ?? [];
  const retired = data?.filter((m) => m.status === "retired") ?? [];
  const add = async (event: FormEvent) => {
    event.preventDefault();
    if (await run(() => send(`/api/projects/${project.id}/memory`, { kind, text }))) setText("");
  };
  return (
    <Section title={t.projects.memory} help={t.projects.memoryHelp}>
      {data && !active.length && <Empty>{t.projects.memoryEmpty}</Empty>}
      <ul className={css.memory}>
        {active.map((m) => (
          <Entry key={m.id} entry={m} />
        ))}
      </ul>
      <form onSubmit={add} className="row wrap" style={{ alignItems: "end" }}>
        <Field name={t.projects.memoryKind}>
          <select className="input" value={kind} onChange={(e) => setKind(e.target.value)}>
            {codes("memory_kind").map((code) => (
              <option key={code} value={code}>
                {label("memory_kind", code)}
              </option>
            ))}
          </select>
        </Field>
        <div className="grow" style={{ minWidth: 260 }}>
          <Field name={t.projects.memoryText}>
            <input className="input" required value={text} onChange={(e) => setText(e.target.value)} />
          </Field>
        </div>
        <button type="submit" className="btn" disabled={busy || !text.trim()} style={{ minHeight: 34 }}>
          {t.projects.memoryAdd}
        </button>
      </form>
      <ErrorNote>{error}</ErrorNote>
      {retired.length > 0 && (
        <details>
          <summary className="hint" style={{ cursor: "pointer" }}>
            {t.projects.retired}: {retired.length}
          </summary>
          <ul className={css.memory}>
            {retired.map((m) => (
              <Entry key={m.id} entry={m} />
            ))}
          </ul>
        </details>
      )}
    </Section>
  );
}

function Entry({ entry }: { entry: MemoryEntry }) {
  const [text, setText] = useState<string>();
  const { run, busy, error } = useAction();
  const change = (part: { text?: string; status?: string }) => send(`/api/memory/${entry.id}`, part, "PATCH");
  const active = entry.status === "active";
  const author = entry.author.replace(/^agent:/, "");
  return (
    <li>
      <span className="muted">{label("memory_kind", entry.kind)}</span>
      <div>
        {text === undefined ? (
          <p className="prose">{entry.text}</p>
        ) : (
          <textarea
            className="input"
            aria-label={t.projects.memoryText}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        )}
        <p className="hint">
          {author === "human" ? t.projects.human : author}, <Time value={entry.updated_at} />
        </p>
        <ErrorNote>{error}</ErrorNote>
      </div>
      <div className="row" style={{ alignSelf: "start" }}>
        {text === undefined ? (
          <>
            {active && (
              <button type="button" className="btn small quiet" onClick={() => setText(entry.text)}>
                {t.common.edit}
              </button>
            )}
            <ActionButton
              className="btn small quiet"
              action={() => change({ status: active ? "retired" : "active" })}
            >
              {active ? t.projects.retire : t.projects.restore}
            </ActionButton>
          </>
        ) : (
          <>
            <button
              type="button"
              className="btn small"
              disabled={busy || !text.trim()}
              onClick={async () => (await run(() => change({ text }))) && setText(undefined)}
            >
              {t.common.save}
            </button>
            <button type="button" className="btn small quiet" onClick={() => setText(undefined)}>
              {t.common.cancel}
            </button>
          </>
        )}
      </div>
    </li>
  );
}
