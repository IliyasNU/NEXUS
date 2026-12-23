import type { Check, Task } from "./types";

/** A task while somebody edits it. A criterion and the command that checks it are one row. */
export interface TaskDraft {
  key: string;
  title: string;
  description: string;
  depends_on: string[];
  criteria: { id?: string; text: string; command: string; check?: Check }[];
  agent: string;
  review: boolean;
  /** Checks that belong to no criterion. They stay as they are. */
  others: Check[];
}

export const newTask = (number: number): TaskDraft => ({
  key: `task-${number}`,
  title: "",
  description: "",
  depends_on: [],
  criteria: [{ text: "", command: "" }],
  agent: "",
  review: false,
  others: [],
});

export function draftOf(task: Task): TaskDraft {
  const used = new Set(task.criteria.map((c) => c.check));
  return {
    ...newTask(1),
    key: task.key,
    title: task.title,
    description: task.description,
    criteria: task.criteria.map((c) => {
      const check = task.checks.find((x) => x.id === c.check);
      return { id: c.id, text: c.text, command: check?.run ?? "", check };
    }),
    agent: task.pinned_agent ?? "",
    review: task.review,
    others: task.checks.filter((c) => !used.has(c.id)),
  };
}

/** Criteria and checks in the form of a plan. A command alone says as well what has to be true. Empty rows are dropped. */
export function criteriaOf(draft: TaskDraft) {
  const rows = draft.criteria
    .map((r) => ({ ...r, command: r.command.trim(), text: r.text.trim() || r.command.trim() }))
    .filter((r) => r.text);
  const checks = new Map(draft.others.map((c) => [c.id, c]));
  for (const row of rows) if (row.check?.run === row.command) checks.set(row.check.id, row.check);
  const taken = new Set(rows.map((r) => r.id));
  const criteria = rows.map((row) => {
    let id = row.id ?? "";
    for (let n = 1; !id; n++) if (!taken.has(`c${n}`)) id = `c${n}`;
    taken.add(id);
    if (!row.command) return { id, text: row.text, check: null };
    let check = row.check?.run === row.command ? row.check : [...checks.values()].find((c) => c.run === row.command);
    if (!check) {
      let name = id;
      while (checks.has(name)) name += "-new";
      check = { id: name, run: row.command, timeout: row.check?.timeout ?? 300 };
      checks.set(name, check);
    }
    return { id, text: row.text, check: check.id };
  });
  return { criteria, checks: [...checks.values()] };
}

/** One task as part of a new plan. */
export function specOf(draft: TaskDraft) {
  return {
    key: draft.key.trim(),
    title: draft.title.trim(),
    description: draft.description.trim(),
    depends_on: draft.depends_on,
    agent: draft.agent || null,
    review: draft.review || null,
    ...criteriaOf(draft),
  };
}
