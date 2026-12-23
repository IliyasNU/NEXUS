import type { Objective, Run } from "./types";

/** Bars are at least this wide, pauses exactly `GAP`. Everything else is to scale. */
const START = 8;
const MIN = 15;
const GAP = 30;
const PAUSE = 5_000;

export const ROW = 40;
export const AXIS = 22;

export interface Bar {
  run: Run;
  left: number;
  width: number;
  top: number;
  /** Room for the text until the next bar in the same row. */
  room: number;
}

export interface Relay {
  lanes: { agent: string | null; top: number; height: number }[];
  bars: Map<string, Bar>;
  gaps: { left: number; width: number; length: number }[];
  ticks: { left: number; time: number }[];
  width: number;
  height: number;
}

/**
 * Places the runs of an objective: one lane per agent and one for the checks, time from left to right.
 *
 * Checks take seconds and work takes minutes or hours. So the axis is divided at every start and end:
 * parts where somebody worked are to scale, except that very short ones keep a minimum width, and
 * pauses shrink to a fixed width.
 */
export function placeRuns(objective: Objective, available: number, now: number): Relay {
  const spans = objective.runs.map((run) => {
    const start = Date.parse(run.started_at ?? run.created_at);
    return { run, start, end: Math.max(start + 1, run.finished_at ? Date.parse(run.finished_at) : now) };
  });
  const moments = [...new Set(spans.flatMap((s) => [s.start, s.end]))].sort((a, b) => a - b);
  const parts = moments.slice(1).map((end, i) => {
    const start = moments[i] as number;
    const busy = spans.some((s) => s.start < end && s.end > start);
    return { start, end, length: end - start, pause: !busy && end - start > PAUSE };
  });

  // Share the width: whatever would be too narrow gets the minimum, the rest divides what is left.
  const pauses = parts.filter((p) => p.pause).length * GAP;
  let scaled = parts.filter((p) => !p.pause);
  let room = Math.max(available - pauses, scaled.length * MIN * 1.5);
  const fixed = new Set<(typeof parts)[number]>();
  for (;;) {
    const total = scaled.reduce((sum, p) => sum + p.length, 0);
    const narrow = scaled.filter((p) => (p.length / total) * room < MIN);
    if (!narrow.length || narrow.length === scaled.length) break;
    for (const p of narrow) fixed.add(p);
    room -= narrow.length * MIN;
    scaled = scaled.filter((p) => !fixed.has(p));
  }
  const total = scaled.reduce((sum, p) => sum + p.length, 0) || 1;
  const at = new Map<number, number>([[moments[0] ?? now, START]]);
  const gaps: Relay["gaps"] = [];
  const ticks: Relay["ticks"] = moments.length ? [{ left: START, time: moments[0] as number }] : [];
  let x = START;
  for (const p of parts) {
    const width = p.pause ? GAP : fixed.has(p) ? MIN : (p.length / total) * room;
    if (p.pause) gaps.push({ left: x, width, length: p.length });
    x += width;
    at.set(p.end, x);
    if (p.pause) ticks.push({ left: x, time: p.end });
  }

  const agents = [...new Set(spans.filter((s) => s.run.agent_id).map((s) => s.run.agent_id))];
  const lanes: Relay["lanes"] = [];
  const bars: Relay["bars"] = new Map();
  let top = 0;
  for (const agent of [...agents, null]) {
    const own = spans.filter((s) => s.run.agent_id === agent);
    if (!own.length) continue;
    const rows: { free: number; last?: Bar }[] = [];
    for (const { run, start, end } of own) {
      // Runs at the same time go below each other.
      let index = rows.findIndex((r) => r.free <= start);
      if (index < 0) index = rows.push({ free: 0 }) - 1;
      const row = rows[index] as (typeof rows)[number];
      const left = at.get(start) ?? 0;
      const bar = { run, left, width: (at.get(end) ?? 0) - left - 2, top: top + index * ROW + 7, room: x - left };
      if (row.last) row.last.room = left - row.last.left - 6;
      row.last = bar;
      row.free = end;
      bars.set(run.id, bar);
    }
    lanes.push({ agent, top, height: rows.length * ROW });
    top += rows.length * ROW;
  }
  return { lanes, bars, gaps, ticks: spread(ticks), width: x, height: top + AXIS };
}

/** Leaves out times that would run into each other. */
function spread(ticks: Relay["ticks"]): Relay["ticks"] {
  let last = Number.NEGATIVE_INFINITY;
  return ticks.filter((tick) => {
    if (tick.left - last < 52) return false;
    last = tick.left;
    return true;
  });
}
