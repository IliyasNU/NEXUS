"use client";

import "@xyflow/react/dist/base.css";
import dagre from "@dagrejs/dagre";
import { Controls, type Edge, Handle, MarkerType, type Node, type NodeProps, Position, ReactFlow } from "@xyflow/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { tone } from "@/lib/text";
import type { Objective, Task } from "@/lib/types";
import { t } from "@/strings/ru";
import { Rows } from "./blocks";
import css from "./graph.module.css";
import { Pips, StateBadge } from "./ui";

const WIDTH = 236;
const HEIGHT = 84;
const TALLEST = 900;
const SMALLEST = 0.6; // a graph that would need less is shown in part, and larger
const READABLE = 0.8;
const MARGIN = 20;
/** Where the user has to look first if not everything fits. */
const URGENT = ["blocked", "running", "verifying", "reviewing", "integrating", "ready", "pending", "draft"];

type Direction = "LR" | "TB";
type TaskNode = Node<
  { task: Task; agent: string | null; direction: Direction; onSelect: (id: string) => void; onFocus: (id: string) => void },
  "task"
>;

/** Who works on a task now, or worked on it last. */
function agentOf(objective: Objective, task: Task): string | null {
  return objective.runs.findLast((r) => r.task_id === task.id && r.kind === "work")?.agent_id ?? task.pinned_agent;
}

function arrange(tasks: Task[], direction: Direction) {
  const graph = new dagre.graphlib.Graph()
    .setGraph({ rankdir: direction, nodesep: 20, ranksep: direction === "LR" ? 56 : 40 })
    .setDefaultEdgeLabel(() => ({}));
  for (const task of tasks) graph.setNode(task.id, { width: WIDTH, height: HEIGHT });
  for (const task of tasks) for (const before of task.depends_on) graph.setEdge(before, task.id);
  dagre.layout(graph);
  const { width = WIDTH, height = HEIGHT } = graph.graph();
  return { graph, direction, width, height };
}

function clampAxis(room: number, size: number, focus: number, zoom: number) {
  return size * zoom <= room - 2 * MARGIN + 1
    ? (room - size * zoom) / 2
    : Math.min(MARGIN, Math.max(room - MARGIN - size * zoom, room / 2 - focus * zoom));
}

/** From left to right, or from top to bottom if that leaves the text larger. What is too large for that stays
 * readable and can be moved with the mouse. */
function layout(objective: Objective, available: number) {
  const tasks = objective.tasks;
  const scale = (x: { width: number; height: number }) =>
    Math.min(1, (available - 2 * MARGIN) / x.width, (TALLEST - 2 * MARGIN) / x.height);
  const across = arrange(tasks, "LR");
  const down = arrange(tasks, "TB");
  const best = scale(down) > scale(across) + 0.05 ? down : across;
  const { graph, direction } = best;
  const whole = scale(best) >= SMALLEST;
  const zoom = whole ? scale(best) : READABLE;
  const height = Math.min(TALLEST, Math.ceil(best.height * zoom) + 2 * MARGIN);
  const rank = (task: Task) => URGENT.indexOf(task.state) >>> 0; // what is finished comes last
  const first = graph.node(tasks.toSorted((a, b) => rank(a) - rank(b))[0]?.id ?? "") ?? { x: 0, y: 0 };
  const view = {
    x: clampAxis(available, best.width, first.x, zoom),
    y: clampAxis(height, best.height, first.y, zoom),
    zoom,
  };
  const done = new Set(tasks.filter((x) => x.state === "done").map((x) => x.id));
  const nodes: TaskNode[] = tasks.map((task) => {
    const { x, y } = graph.node(task.id);
    return {
      id: task.id,
      type: "task",
      position: { x: x - WIDTH / 2, y: y - HEIGHT / 2 },
      width: WIDTH, // otherwise it is hidden for a moment after every refresh, until it has been measured
      height: HEIGHT,
      data: {
        task,
        agent: agentOf(objective, task),
        direction,
        onSelect: () => undefined,
        onFocus: () => undefined,
      },
    };
  });
  const edges: Edge[] = tasks.flatMap((task) =>
    task.depends_on.map((before) => {
      const color = done.has(before) ? "var(--good)" : "var(--ink-3)";
      return {
        id: `${before}-${task.id}`,
        source: before,
        target: task.id,
        style: { stroke: color },
        markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16, color },
        focusable: false,
      };
    }),
  );
  return { nodes, edges, height, view, whole, boardWidth: best.width, boardHeight: best.height };
}

function TaskBox({ data: { task, agent, direction, onSelect, onFocus }, selected }: NodeProps<TaskNode>) {
  const [start, end] = direction === "LR" ? [Position.Left, Position.Right] : [Position.Top, Position.Bottom];
  return (
    <button
      type="button"
      className={`${css.node} ${css[tone(task.state)] ?? ""} ${selected ? css.selected : ""}`}
      aria-pressed={selected}
      onClick={() => onSelect(task.id)}
      // Only for the keyboard. Moved under a pressed mouse button, a task would not get the click.
      onFocus={(event) => event.currentTarget.matches(":focus-visible") && onFocus(task.id)}
    >
      <Handle type="target" position={start} isConnectable={false} />
      <span className={css.top}>
        <code className="clip muted">{task.key}</code>
        <StateBadge section="task_state" code={task.state} held={task.held} />
      </span>
      <span className={`${css.title} clip`}>{task.title}</span>
      <span className={css.bottom}>
        <span className="clip muted">{agent}</span>
        {task.criteria.length > 0 && <Pips statuses={task.criteria.map((c) => c.status)} />}
      </span>
      <Handle type="source" position={end} isConnectable={false} />
    </button>
  );
}

const nodeTypes = { task: TaskBox };
const WORDS = {
  "controls.ariaLabel": t.graph.controls,
  "controls.zoomIn.ariaLabel": t.graph.zoomIn,
  "controls.zoomOut.ariaLabel": t.graph.zoomOut,
  "controls.fitView.ariaLabel": t.graph.fit,
};
const FIT = { maxZoom: 1, padding: `${MARGIN}px` } as const;

interface Props {
  objective: Objective;
  selected: string | null;
  onSelect: (id: string | null) => void;
}

/** What depends on what. Click a task to see its details. */
export function TaskGraph({ objective, selected, onSelect }: Props) {
  const area = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = area.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setWidth(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const room = width || 800;
  const { nodes, edges, height, view, whole, boardWidth, boardHeight } = useMemo(
    () => layout(objective, room),
    [objective, room],
  );
  // Everything comes into view again when the plan or the size of the area changes, but not with every new state.
  const shape = [width, height, ...nodes.map((n) => [n.id, n.position.x, n.position.y])].join();
  const [seen, setSeen] = useState(shape);
  const [viewport, setViewport] = useState(view);
  if (seen !== shape) {
    setSeen(shape);
    setViewport(view);
  }
  const onFocus = (id: string) => {
    const node = nodes.find((n) => n.id === id);
    if (!node) return;
    setViewport((vp) => {
      const { x, y, zoom } = vp;
      const left = node.position.x * zoom + x;
      const top = node.position.y * zoom + y;
      const right = left + WIDTH * zoom;
      const bottom = top + HEIGHT * zoom;
      if (left >= MARGIN && right <= room - MARGIN && top >= MARGIN && bottom <= height - MARGIN) return vp;
      return {
        x: clampAxis(room, boardWidth, node.position.x + WIDTH / 2, zoom),
        y: clampAxis(height, boardHeight, node.position.y + HEIGHT / 2, zoom),
        zoom,
      };
    });
  };
  return (
    <div className={css.graph} style={{ height }} ref={area}>
      {!whole && <p className={`hint ${css.partial}`}>{t.graph.partial}</p>}
      <ReactFlow
        nodes={nodes.map((n) => ({ ...n, selected: n.id === selected, data: { ...n.data, onSelect, onFocus } }))}
        edges={edges}
        nodeTypes={nodeTypes}
        viewport={viewport}
        onViewportChange={setViewport}
        minZoom={0.2}
        maxZoom={1.25}
        panOnDrag={!whole || viewport.zoom > view.zoom}
        nodesDraggable={false}
        nodesConnectable={false}
        nodesFocusable={false}
        preventScrolling={false}
        zoomOnScroll={false}
        onPaneClick={() => onSelect(null)}
        ariaLabelConfig={WORDS}
        proOptions={{ hideAttribution: true }}
      >
        {nodes.length > 4 && <Controls showInteractive={false} position="bottom-right" fitViewOptions={FIT} />}
      </ReactFlow>
    </div>
  );
}

export function TaskList({ objective, selected, onSelect }: Props) {
  const keys = new Map(objective.tasks.map((x) => [x.id, x.key]));
  return (
    <Rows>
      {objective.tasks.map((task) => (
        <li key={task.id}>
          <button type="button" className={css.item} aria-pressed={task.id === selected} onClick={() => onSelect(task.id)}>
            <StateBadge section="task_state" code={task.state} held={task.held} />
            <span className="clip">
              <code className="muted">{task.key}</code> {task.title}
              {task.depends_on.length > 0 && (
                <span className="faint">
                  {" "}
                  {t.task.dependsOn.toLowerCase()} {task.depends_on.map((id) => keys.get(id)).join(", ")}
                </span>
              )}
            </span>
            <span className="clip muted">{agentOf(objective, task)}</span>
            {task.criteria.length > 0 ? <Pips statuses={task.criteria.map((c) => c.status)} /> : <span />}
          </button>
        </li>
      ))}
    </Rows>
  );
}
