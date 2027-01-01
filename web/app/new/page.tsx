"use client";

import { Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";
import { objectiveUrl } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { TaskEditor } from "@/components/TaskEditor";
import { Empty, ErrorNote, Field, Switch } from "@/components/ui";
import { send, useAction, useApi } from "@/lib/api";
import { newTask, specOf, type TaskDraft } from "@/lib/draft";
import { upper } from "@/lib/format";
import { codes, label } from "@/lib/text";
import { PLAN_EXAMPLE, t } from "@/strings/ru";
import css from "../pages.module.css";
import Drafts, { dropDraft, example } from "./Drafts";

type Mode = "agent" | "tasks" | "yaml";

export default function NewObjective() {
  const { data: state } = useOverview();
  const asked = useSearchParams().get("project");
  const router = useRouter();
  const { run, busy, error } = useAction();
  const [project, setProject] = useState(asked ?? state?.projects[0]?.id ?? "");
  const [draftId, setDraftId] = useState("");
  const preset = useSearchParams().get("example") === "hello" ? example(project) : null;
  const [mode, setMode] = useState<Mode>(preset?.mode ?? "agent");
  const [title, setTitle] = useState(preset?.title ?? "");
  const [description, setDescription] = useState(preset?.description ?? "");
  const fromOrbit = useSearchParams().get("from") === "orbit";
  const [received, setReceived] = useState(false);
  useEffect(() => {
    if (!fromOrbit || !window.opener) return;
    const source = window.opener;
    const origin = "http://localhost:8000";
    const receive = (event: MessageEvent) => {
      if (event.origin !== origin || event.source !== source || event.data?.type !== "orbit:draft") return;
      const text = event.data.text;
      if (typeof text !== "string" || !text.trim() || text.length > 4000) return;
      const first = text.trim().split("\n")[0]!.slice(0, 200);
      setTitle((value) => value || first);
      setDescription((value) => value || (first === text ? "" : text));
      setReceived(true);
      source.postMessage({ type: "nexus:received" }, origin);
      window.removeEventListener("message", receive);
    };
    window.addEventListener("message", receive);
    source.postMessage({ type: "nexus:ready" }, origin);
    return () => window.removeEventListener("message", receive);
  }, [fromOrbit]);
  const [autonomy, setAutonomy] = useState("supervised");
  const [checks, setChecks] = useState(preset?.checks ?? "");
  const [tasks, setTasks] = useState<TaskDraft[]>(preset?.tasks ?? [newTask(1)]);
  const [yaml, setYaml] = useState("");
  const { data: hidden } = useApi<{ files: number }>(project && `/api/projects/${project}/uncommitted`);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const spec = {
        title,
        description,
        autonomy,
        checks: lines(checks).map((command, i) => ({ id: `check-${i + 1}`, run: command })),
        tasks: mode === "tasks" ? tasks.map(specOf) : null,
      };
      const body = mode === "yaml" ? { plan_yaml: yaml } : { spec };
      const created = await send<{ id: string }>(`/api/projects/${project}/objectives`, body);
      if (draftId) dropDraft(draftId);
      router.push(objectiveUrl(created.id));
    });
  };

  if (!state?.projects.length) {
    return (
      <div className="page">
        <h1>{t.create.title}</h1>
        <Empty>
          {t.create.noProjects} <Link href="/projects/?add=1">{t.create.toProjects}</Link>
        </Empty>
      </div>
    );
  }
  return (
    <div className="page">
      <header>
        <h1>{t.create.title}</h1>
      </header>
      <form className={css.form} onSubmit={submit}>
        {received && <p role="status">{t.orbit.draft}</p>}
        <Field name={t.create.project} hint={hidden?.files ? t.create.uncommitted(hidden.files) : undefined}>
          <select className="input" value={project} onChange={(e) => { setProject(e.target.value); setDraftId(""); }}>
            {state.projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Drafts key={project} id={draftId} busy={busy} saved={setDraftId}
          value={{ project, mode, title, description, tasks, checks, autonomy, yaml }}
          restore={(draft, id) => {
            setDraftId(id);
            setReceived(false);
            setTitle(draft.title);
            setDescription(draft.description);
            setMode(draft.mode);
            setTasks(draft.tasks);
            setChecks(draft.checks);
            setAutonomy(draft.autonomy);
            setYaml(draft.yaml);
          }}
        />
        <div className="field">
          <span className="name">{t.create.mode}</span>
          <div>
            <Switch label={t.create.mode} value={mode} onChange={setMode} options={t.create.modes} />
          </div>
          <span className="hint">{t.create.modeHelp[mode]}</span>
          {mode === "yaml" && !yaml.trim() && (
            <div>
              <button type="button" className="btn small" onClick={() => setYaml(PLAN_EXAMPLE)}>
                {t.create.yamlExample}
              </button>
            </div>
          )}
        </div>

        {mode === "yaml" ? (
          <Field name={t.create.yaml}>
            <textarea
              className="input mono"
              rows={24}
              spellCheck={false}
              required
              value={yaml}
              onChange={(e) => setYaml(e.target.value)}
            />
          </Field>
        ) : (
          <>
            <Field name={t.create.name}>
              <input className="input" required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
            </Field>
            <Field name={t.create.description} hint={t.create.descriptionHelp}>
              <textarea
                className="input"
                rows={7}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </Field>
            {mode === "tasks" &&
              tasks.map((task, i) => (
                <div key={i} className={css.taskCard}>
                  <TaskEditor
                    value={task}
                    onChange={(value) => setTasks(replaced(tasks, i, value))}
                    agents={state.agents}
                    others={tasks.filter((x) => x !== task).map((x) => x.key)}
                  >
                    {tasks.length > 1 && (
                      <button
                        type="button"
                        className="btn small quiet"
                        onClick={() => setTasks(without(tasks, i))}
                        style={{ marginLeft: "auto" }}
                      >
                        {t.editor.removeTask}
                      </button>
                    )}
                  </TaskEditor>
                </div>
              ))}
            {mode === "tasks" && (
              <div>
                <button
                  type="button"
                  className="btn"
                  onClick={() => setTasks([...tasks, newTask(freeNumber(tasks))])}
                >
                  <Plus size={15} aria-hidden />
                  {t.editor.addTask}
                </button>
              </div>
            )}
            <Field name={t.create.checks} hint={t.create.checksHelp}>
              <textarea
                className="input mono"
                rows={3}
                spellCheck={false}
                placeholder={t.create.checksExample}
                value={checks}
                onChange={(e) => setChecks(e.target.value)}
              />
            </Field>
            <fieldset className="field" style={{ border: 0, padding: 0, margin: 0 }}>
              <legend className="name" style={{ padding: 0, marginBottom: 5 }}>
                {t.create.autonomy}
              </legend>
              <div className={css.choices}>
                {codes("autonomy").map((code) => (
                  <label key={code}>
                    <input
                      type="radio"
                      name="autonomy"
                      checked={autonomy === code}
                      onChange={() => setAutonomy(code)}
                    />
                    <span>{upper(label("autonomy", code))}</span>
                    <span className="hint">{label("autonomy_help", code)}</span>
                  </label>
                ))}
              </div>
            </fieldset>
          </>
        )}
        <p className="hint">{t.create.drafts.usage}</p>
        <ErrorNote>{error}</ErrorNote>
        <div>
          <button type="submit" className="btn primary" disabled={busy}>
            {t.create.submit}
          </button>
        </div>
      </form>
    </div>
  );
}

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

/** Keeps dependencies intact when the key of a task changes. */
function replaced(tasks: TaskDraft[], index: number, value: TaskDraft): TaskDraft[] {
  const old = tasks[index]?.key;
  return tasks.map((task, i) =>
    i === index ? value : { ...task, depends_on: task.depends_on.map((key) => (key === old ? value.key : key)) },
  );
}

function without(tasks: TaskDraft[], index: number): TaskDraft[] {
  const gone = tasks[index]?.key;
  return tasks
    .filter((_, i) => i !== index)
    .map((task) => ({ ...task, depends_on: task.depends_on.filter((key) => key !== gone) }));
}

function freeNumber(tasks: TaskDraft[]): number {
  let number = tasks.length + 1;
  while (tasks.some((task) => task.key === `task-${number}`)) number++;
  return number;
}
