"use client";

import { Plus, X } from "lucide-react";
import type { ReactNode } from "react";
import type { TaskDraft } from "@/lib/draft";
import type { Agent } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./task.module.css";
import { Field } from "./ui";

/** The fields of one task. `others` are the keys it can depend on; without them it belongs to an existing plan. */
export function TaskEditor(props: {
  value: TaskDraft;
  onChange: (value: TaskDraft) => void;
  agents: Agent[];
  others?: string[];
  children?: ReactNode;
}) {
  const { value, agents, others } = props;
  const set = (part: Partial<TaskDraft>) => props.onChange({ ...value, ...part });
  const setRow = (index: number, part: Partial<TaskDraft["criteria"][number]>) =>
    set({ criteria: value.criteria.map((row, i) => (i === index ? { ...row, ...part } : row)) });
  return (
    <div className={css.editor}>
      <div className={others ? css.keyTitle : undefined}>
        {others && (
          <Field name={t.editor.key} hint={t.editor.keyHelp}>
            <input className="input mono" value={value.key} onChange={(e) => set({ key: e.target.value })} required />
          </Field>
        )}
        <Field name={t.editor.title}>
          <input className="input" value={value.title} onChange={(e) => set({ title: e.target.value })} required />
        </Field>
      </div>
      <Field name={t.editor.description}>
        <textarea
          className="input"
          rows={5}
          value={value.description}
          onChange={(e) => set({ description: e.target.value })}
        />
      </Field>

      <fieldset className="field" style={{ border: 0, padding: 0, margin: 0 }}>
        <legend className="name">{t.editor.criteria}</legend>
        <p className="hint">{t.editor.criterionCheckHelp}</p>
        {value.criteria.map((row, i) => (
          <div key={i} className={css.criterion}>
            <input
              className="input"
              aria-label={t.editor.criterionText}
              placeholder={t.editor.criterionText}
              value={row.text}
              onChange={(e) => setRow(i, { text: e.target.value })}
            />
            <input
              className="input mono"
              aria-label={t.editor.criterionCheck}
              placeholder={t.editor.criterionCheck}
              value={row.command}
              onChange={(e) => setRow(i, { command: e.target.value })}
            />
            <button
              type="button"
              className="btn quiet icon"
              aria-label={t.common.remove}
              onClick={() => set({ criteria: value.criteria.filter((_, n) => n !== i) })}
            >
              <X size={15} />
            </button>
          </div>
        ))}
        <div>
          <button
            type="button"
            className="btn small quiet"
            onClick={() => set({ criteria: [...value.criteria, { text: "", command: "" }] })}
          >
            <Plus size={14} aria-hidden />
            {t.editor.addCriterion}
          </button>
        </div>
      </fieldset>

      {others && others.length > 0 && (
        <fieldset className="field" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="name">{t.editor.dependsOn}</legend>
          <div className={css.chips}>
            {others.map((key) => (
              <label key={key} className="check">
                <input
                  type="checkbox"
                  checked={value.depends_on.includes(key)}
                  onChange={(e) =>
                    set({
                      depends_on: e.target.checked
                        ? [...value.depends_on, key]
                        : value.depends_on.filter((x) => x !== key),
                    })
                  }
                />
                <code>{key}</code>
              </label>
            ))}
          </div>
        </fieldset>
      )}

      <div className="row wrap" style={{ gap: 20 }}>
        <label className={css.pick}>
          {t.editor.agent}
          <select className="input" value={value.agent} onChange={(e) => set({ agent: e.target.value })}>
            <option value="">{t.task.anyAgent}</option>
            {agents
              .filter((a) => a.capabilities.includes("work"))
              .map((a) => (
                <option key={a.id} value={a.id}>
                  {a.id}
                </option>
              ))}
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={value.review} onChange={(e) => set({ review: e.target.checked })} />
          {t.editor.review}
        </label>
        {props.children}
      </div>
    </div>
  );
}
