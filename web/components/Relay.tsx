"use client";

import Link from "next/link";
import { type FocusEvent, type PointerEvent, useEffect, useMemo, useRef, useState } from "react";
import { between, duration, when } from "@/lib/format";
import { placeRuns } from "@/lib/relay";
import { label, tone } from "@/lib/text";
import type { Objective, Run, Tone } from "@/lib/types";
import { t } from "@/strings/ru";
import { actorOf, runUrl } from "./blocks";
import css from "./relay.module.css";
import { Empty, StateBadge, Time } from "./ui";

/** Colour says how a run ended. Ordinary work that ended as planned stays neutral. */
export function runTone(run: Run, verdicts: Objective["verdicts"]): Tone {
  if (run.state !== "finished") return "active";
  const verdict = verdicts[run.id];
  if (verdict && run.outcome === "completed") return verdict.passed === verdict.total ? "good" : "warn";
  const kind = tone(run.outcome ?? "");
  return kind === "good" ? "idle" : kind;
}

/** The end of a run in words, for checks with their result. */
export function runResult(run: Run, verdicts: Objective["verdicts"]): string {
  const verdict = verdicts[run.id];
  if (verdict && run.outcome === "completed") return t.common.of(verdict.passed, verdict.total);
  return run.state === "finished" ? label("outcome", run.outcome) : label("run_state", run.state);
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

/** Who worked when, and who took over from whom. */
export function RelayTimeline({ objective, task }: { objective: Objective; task: string | null }) {
  const track = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [tip, setTip] = useState<{ run: Run; x: number; y: number }>();
  const now = useNow(objective.runs.some((r) => r.state !== "finished"));
  const keys = useMemo(() => new Map(objective.tasks.map((x) => [x.id, x.key])), [objective.tasks]);

  useEffect(() => {
    const element = track.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setWidth(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const relay = useMemo(() => placeRuns(objective, Math.max(300, width - 20), now), [objective, width, now]);
  // A long history begins at its end, where the work is.
  useEffect(() => {
    if (width) track.current?.scrollTo({ left: track.current.scrollWidth });
  }, [width]);
  const point = (run: Run) => (event: PointerEvent | FocusEvent) => {
    const box = event.currentTarget.getBoundingClientRect();
    setTip({ run, x: "clientX" in event ? event.clientX : box.left, y: box.bottom });
  };

  return (
    <div>
      <div className={css.relay} data-relay>
        <div className={css.names} style={{ height: relay.height }}>
          {relay.lanes.map((lane) => (
            <div
              key={lane.agent ?? ""}
              className={`${css.name} ${lane.agent ? "" : css.checks}`}
              style={{ height: lane.height }}
            >
              <span className="clip">{lane.agent ?? t.objective.checksLane}</span>
            </div>
          ))}
        </div>
        <div className={css.track} ref={track}>
          <div className={css.canvas} style={{ width: relay.width + 8, height: relay.height }}>
            {relay.gaps.map((gap) => (
              <div
                key={gap.left}
                className={css.gap}
                style={{ left: gap.left, width: gap.width }}
                title={t.objective.idleGap(duration(gap.length))}
              />
            ))}
            {relay.lanes.map((lane) => (
              <div key={lane.top} className={css.lane} style={{ top: lane.top, height: lane.height }} />
            ))}
            <svg className={css.links} width={relay.width} height={relay.height} aria-hidden>
              {objective.handoffs.map((h) => {
                const from = relay.bars.get(h.from_run_id);
                const to = relay.bars.get(h.to_run_id);
                if (!from || !to) return null;
                const [x1, y1, x2, y2] = [from.left + from.width, from.top + 22, to.left, to.top + 22];
                const bend = Math.max(10, (x2 - x1) / 2);
                return (
                  <g key={h.id} opacity={task && task !== h.task_id ? 0.3 : 1}>
                    <path d={`M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`} />
                    <circle cx={x1} cy={y1} r={3} />
                    <circle cx={x2} cy={y2} r={3} />
                  </g>
                );
              })}
            </svg>
            {[...relay.bars.values()].map(({ run, left, top, width: size, room }) => (
              <Link
                key={run.id}
                href={runUrl(run.id)}
                className={`${css.run} ${css[runTone(run, objective.verdicts)] ?? ""} ${task && task !== run.task_id ? css.quiet : ""}`}
                style={{ left, top, width: Math.max(size, 5) }}
                aria-label={describe(run, objective, keys)}
                onPointerMove={point(run)}
                onPointerLeave={() => setTip(undefined)}
                onFocus={point(run)}
                onBlur={() => setTip(undefined)}
              >
                <span className={css.text} style={{ width: Math.max(0, room) }}>
                  {caption(run, objective, keys)}
                </span>
                <span className={css.mark} />
              </Link>
            ))}
            {relay.ticks.map((tick) => (
              <span key={tick.left} className={`${css.tick} num`} style={{ left: tick.left }}>
                {when(new Date(tick.time).toISOString())}
              </span>
            ))}
          </div>
        </div>
      </div>
      <ul className={css.legend}>
        {(["active", "idle", "warn", "critical", "good"] as Tone[]).map((kind) => (
          <li key={kind} className={css[kind]}>
            <span className={css.mark} />
            {t.objective.legend[kind as keyof typeof t.objective.legend]}
          </li>
        ))}
      </ul>
      {tip && <Tip {...tip} objective={objective} keys={keys} />}
    </div>
  );
}

function caption(run: Run, objective: Objective, keys: Map<string, string>): string {
  if (run.kind === "verify") return runResult(run, objective.verdicts);
  const task = keys.get(run.task_id ?? "");
  return run.kind === "work" ? (task ?? "") : `${label("run_kind", run.kind)}${task ? ` ${task}` : ""}`;
}

function describe(run: Run, objective: Objective, keys: Map<string, string>): string {
  const task = keys.get(run.task_id ?? "") ?? t.common.wholeObjective;
  return `${label("run_kind", run.kind)}, ${task}, ${actorOf(run)}: ${runResult(run, objective.verdicts)}`;
}

function Tip({ run, x, y, objective, keys }: { run: Run; x: number; y: number; objective: Objective; keys: Map<string, string> }) {
  const reason = objective.handoffs.find((h) => h.to_run_id === run.id);
  const before = reason && objective.runs.find((r) => r.id === reason.from_run_id);
  return (
    <div className={css.tip} style={{ left: Math.min(x + 12, innerWidth - 352), top: Math.min(y + 8, innerHeight - 130) }}>
      <strong>
        {label("run_kind", run.kind)}, {keys.get(run.task_id ?? "") ?? t.common.wholeObjective}
      </strong>
      <span>
        {actorOf(run)}: {runResult(run, objective.verdicts)}
      </span>
      <span className="muted">
        {when(run.started_at ?? run.created_at, true)}, {between(run.started_at ?? run.created_at, run.finished_at)}
      </span>
      {before && (
        <span className="muted">
          {t.run.from} {actorOf(before)}: {label("outcome", reason.reason)}
        </span>
      )}
    </div>
  );
}

/** The same runs as a table. */
export function RunTable({ objective, task }: { objective: Objective; task: string | null }) {
  const keys = new Map(objective.tasks.map((x) => [x.id, x.key]));
  const runs = objective.runs.filter((r) => !task || r.task_id === task).toReversed();
  if (!runs.length) return <Empty>{t.objective.noRuns}</Empty>;
  return (
    <div className="scroll">
      <table className="table">
        <thead>
          <tr>
            <th>{t.run.kind}</th>
            <th>{t.run.task}</th>
            <th>{t.run.agent}</th>
            <th>{t.run.outcome}</th>
            <th className="right">{t.run.started}</th>
            <th className="right">{t.run.length}</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id}>
              <td>
                <Link href={runUrl(run.id)}>{label("run_kind", run.kind)}</Link>
              </td>
              <td>{run.task_id ? <code>{keys.get(run.task_id)}</code> : t.common.wholeObjective}</td>
              <td>{actorOf(run)}</td>
              <td>
                {objective.verdicts[run.id] && run.outcome === "completed" ? (
                  runResult(run, objective.verdicts)
                ) : (
                  <StateBadge
                    section={run.state === "finished" ? "outcome" : "run_state"}
                    code={run.state === "finished" ? (run.outcome ?? "") : run.state}
                  />
                )}
              </td>
              <td className="right">
                <Time value={run.started_at ?? run.created_at} exact />
              </td>
              <td className="right num">{between(run.started_at ?? run.created_at, run.finished_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
