"use client";

import "@xyflow/react/dist/base.css";
import dagre from "@dagrejs/dagre";
import { Controls, type Edge, Handle, type Node, type NodeProps, Position, ReactFlow, useReactFlow } from "@xyflow/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { tone } from "@/lib/text";
import type { Objective, Task } from "@/lib/types";
import { t } from "@/strings/ru";
import { Rows } from "./blocks";
import css from "./graph.module.css";
import { Pips, StateBadge } from "./ui";

const WIDTH = 236;
const HEIGHT = 84;
const TALLEST = 560;
const MARGIN = 20;

type Direction = "LR" | "TB";
type TaskNode = Node<{ task: Task; agent: string | null; direction: Direction; onSelect: (id: string) => void }, "task">;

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

/** From left to right, or from top to bottom if that leaves the text larger. */
function layout(objective: Objective, available: number) {
  const tasks = objective.tasks;
  const scale = (x: { width: number; height: number }) =>
    Math.min(1, (available - 2 * MARGIN) / x.width, (TALLEST - 2 * MARGIN) / x.height);
  const across = arrange(tasks, "LR");
  const down = arrange(tasks, "TB");
  const best = scale(down) > scale(across) + 0.05 ? down : across;
  const { graph, direction } = best;
  const done = new Set(tasks.filter((x) => x.state === "done").map((x) => x.id));
  const nodes: TaskNode[] = tasks.map((task) => {
    const { x, y } = graph.node(task.id);
    return {
      id: task.id,
      type: "task",
      position: { x: x - WIDTH / 2, y: y - HEIGHT / 2 },
      data: { task, agent: agentOf(objective, task), direction, onSelect: () => undefined },
    };
  });
  const edges: Edge[] = tasks.flatMap((task) =>
    task.depends_on.map((before) => ({
      id: `${before}-${task.id}`,
      source: before,
      target: task.id,
      className: done.has(before) ? "done" : undefined,
      focusable: false,
    })),
  );
  return { nodes, edges, direction, height: Math.ceil(best.height * scale(best)) + 2 * MARGIN };
}

function TaskBox({ data: { task, agent, direction, onSelect }, selected }: NodeProps<TaskNode>) {
  const [start, end] = direction === "LR" ? [Position.Left, Position.Right] : [Position.Top, Position.Bottom];
  return (
    <button
      type="button"
      className={`${css.node} ${css[tone(task.state)] ?? ""} ${selected ? css.selected : ""}`}
      aria-pressed={selected}
      onClick={() => onSelect(task.id)}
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

/** Brings everything into view again when the plan or the size of the area changes. */
function Refit({ shape }: { shape: string }) {
  const { fitView } = useReactFlow();
  useEffect(() => void fitView(FIT), [shape, fitView]);
  return null;
}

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
  const { nodes, edges, direction, height } = useMemo(() => layout(objective, width || 800), [objective, width]);
  const shape = [direction, width, height, ...edges.map((e) => e.id)].join();
  return (
    <div className={css.graph} style={{ height }} ref={area}>
      <ReactFlow
        nodes={nodes.map((n) => ({ ...n, selected: n.id === selected, data: { ...n.data, onSelect } }))}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={FIT}
        minZoom={0.2}
        maxZoom={1.25}
        nodesDraggable={false}
        nodesConnectable={false}
        nodesFocusable={false}
        preventScrolling={false}
        zoomOnScroll={false}
        onPaneClick={() => onSelect(null)}
        ariaLabelConfig={WORDS}
        proOptions={{ hideAttribution: true }}
      >
        {nodes.length > 4 && <Controls showInteractive={false} position="bottom-right" />}
        <Refit shape={shape} />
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
