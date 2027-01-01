import { useEffect, useState } from "react";
import { Bookmark, FilePlus2, Trash2 } from "lucide-react";
import { newTask, type TaskDraft } from "@/lib/draft";
import { t } from "@/strings/ru";

export type Draft = {
  project: string;
  mode: "agent" | "tasks" | "yaml";
  title: string;
  description: string;
  autonomy: string;
  checks: string;
  tasks: TaskDraft[];
  yaml: string;
};

type Saved = Draft & { id: string };
const prefix = "nexus-draft-v1:";
const words = t.create.drafts;

export function dropDraft(id: string) {
  localStorage.removeItem(prefix + id);
}

function readDrafts(): Saved[] {
  const list: Saved[] = [];
  for (const key of Object.keys(localStorage)) {
    if (!key.startsWith(prefix)) continue;
    try {
      const data = JSON.parse(localStorage.getItem(key) ?? "null");
      if (data && key === prefix + data.id && Array.isArray(data.tasks)) list.push(data);
    } catch { /* An unreadable entry does not prevent starting another objective. */ }
  }
  return list;
}

export function example(project: string): Draft {
  const a = words.example;
  return {
    project, mode: "tasks", title: a.title, description: a.summary, autonomy: "supervised", yaml: "",
    checks: "python3 -m unittest -v",
    tasks: [
      { ...newTask(1), title: a.first, description: a.firstText,
        criteria: [{ text: a.greeting, command: 'python3 hello.py Мир | grep -Fxq "Привет, Мир!"' }] },
      { ...newTask(2), title: a.second, description: a.secondText, depends_on: ["task-1"],
        criteria: [{ text: a.tests, command: "python3 -m unittest -v test_hello" }] },
    ],
  };
}

export default function Drafts({ value, id, restore, saved, busy }: {
  value: Draft;
  id: string;
  restore: (draft: Draft, id: string) => void;
  saved: (id: string) => void;
  busy: boolean;
}) {
  const [list, setList] = useState(readDrafts);
  const [message, setMessage] = useState("");
  const projectDrafts = list.filter((d) => d.project === value.project);
  const existing = projectDrafts.find((d) => d.id === id);
  const synced = existing && JSON.stringify({ ...value, id }) === JSON.stringify(existing);
  const clean = !value.title && !value.description && !value.checks && !value.yaml &&
    JSON.stringify(value.tasks) === JSON.stringify([newTask(1)]);
  const save = () => {
    const current = { ...value, id: existing?.id ?? crypto.randomUUID() };
    try {
      localStorage.setItem(prefix + current.id, JSON.stringify(current));
      saved(current.id);
      setList(readDrafts());
      setMessage(words.saved);
    } catch { setMessage(words.failed); }
  };
  const open = (draft: Draft, key: string) => {
    if (!clean && !synced && !window.confirm(words.replace)) return;
    restore(draft, key);
    setMessage("");
  };
  useEffect(() => {
    if (!synced && message === words.saved) setMessage("");
  }, [synced, message]);
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="row wrap">
        <button className="btn small" type="button" disabled={busy || clean} onClick={save}>
          <Bookmark size={14} aria-hidden />{existing ? words.update : words.save}
        </button>
        <button type="button" className="btn small quiet" disabled={busy} onClick={() => open(example(value.project), "")}>
          <FilePlus2 size={14} aria-hidden />{words.sample}
        </button>
        {!clean && <button type="button" className="btn small quiet" disabled={busy} onClick={() => open({
          project: value.project, mode: "agent", title: "", description: "", autonomy: "supervised",
          checks: "", tasks: [newTask(1)], yaml: "",
        }, "")}>{words.blank}</button>}
        <span className="hint" role="status">{message}</span>
      </div>
      {projectDrafts.length > 0 && (
        <details>
          <summary style={{ cursor: "pointer" }}>{words.list} ({projectDrafts.length})</summary>
          {projectDrafts.map((draft) => {
            const name = (draft.mode === "yaml" ? draft.yaml : draft.title).trim().split("\n")[0] || words.unnamed;
            return <div key={draft.id} className="row" style={{ paddingTop: 6 }}>
              <button type="button" className="btn small" disabled={busy} onClick={() => open(draft, draft.id)}>
                <span className="clip">{name.slice(0, 64)}</span>
              </button>
              <button type="button" className="btn small quiet" aria-label={words.remove + name} disabled={busy} onClick={() => {
                if (!window.confirm(words.confirm)) return;
                dropDraft(draft.id);
                if (draft.id === id) saved("");
                setList(readDrafts());
                setMessage("");
              }}><Trash2 size={14} aria-hidden /></button>
            </div>;
          })}
        </details>
      )}
    </div>
  );
}
