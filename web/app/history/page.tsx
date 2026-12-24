"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Feed } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { ErrorNote, Pending, Switch } from "@/components/ui";
import { get, useAction, useApi } from "@/lib/api";
import type { HistoryEvent, ObjectiveSummary } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

const PAGE = 100;

/** Both lists are newest first. If they do not touch, events are missing in between and `known` is dropped. */
function join(known: HistoryEvent[], newest: HistoryEvent[]): HistoryEvent[] {
  const last = newest.at(-1);
  if (!last || !known[0] || last.id > known[0].id) return newest;
  return [...newest, ...known.filter((e) => e.id < last.id)];
}

export default function HistoryPage() {
  const { data: state } = useOverview();
  const { data: objectives } = useApi<ObjectiveSummary[]>("/api/objectives");
  const params = useSearchParams();
  const [project, setProject] = useState(params.get("project") ?? "");
  const [objective, setObjective] = useState(params.get("objective") ?? "");
  const [amount, setAmount] = useState<"main" | "all">("main");
  const place = objective ? `&objective_id=${objective}` : project ? `&project_id=${project}` : "";
  const filter = `${place}${amount === "main" ? "&main=true" : ""}`;
  return (
    <div className="page">
      <header>
        <h1>{t.history.title}</h1>
        <div className={css.filters}>
          <Switch label={t.history.show} value={amount} onChange={setAmount} options={t.history.amount} />
          <label>
            {t.history.project}
            <select
              className="input"
              value={project}
              onChange={(e) => {
                setProject(e.target.value);
                setObjective("");
              }}
            >
              <option value="">{t.history.all}</option>
              {state?.projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {t.history.objective}
            <select className="input" value={objective} onChange={(e) => setObjective(e.target.value)}>
              <option value="">{t.history.all}</option>
              {objectives
                ?.filter((o) => !project || o.project_id === project)
                .map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.title}
                  </option>
                ))}
            </select>
          </label>
        </div>
      </header>
      <Events key={filter} filter={filter} />
    </div>
  );
}

function Events({ filter }: { filter: string }) {
  const { data: newest, error } = useApi<HistoryEvent[]>(`/api/events?limit=${PAGE}${filter}`, { keepPreviousData: false });
  const [known, setKnown] = useState<HistoryEvent[]>([]);
  const [complete, setComplete] = useState(false);
  const older = useAction();
  useEffect(() => {
    if (newest) setKnown((before) => join(before, newest));
  }, [newest]);
  if (!newest) return <Pending error={error} />;
  const load = () =>
    older.run(async () => {
      const found = await get<HistoryEvent[]>(`/api/events?limit=${PAGE}${filter}&before=${known.at(-1)?.id}`);
      setKnown((before) => [...before, ...found]);
      setComplete(found.length < PAGE);
    });
  return (
    <>
      <Feed events={known} />
      <ErrorNote>{older.error}</ErrorNote>
      {!complete && known.length >= PAGE && (
        <div>
          <button type="button" className="btn" disabled={older.busy} onClick={load}>
            {t.common.more}
          </button>
        </div>
      )}
    </>
  );
}
