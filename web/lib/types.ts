/** What the API returns. The server side is src/nexus/queries.py. */

export type Tone = "active" | "attention" | "good" | "warn" | "critical" | "idle";

export interface Project {
  id: string;
  name: string;
  repo_path: string;
  default_branch: string;
  settings: { setup?: string[]; commands?: string[] };
  memory_entries: number;
}

export interface Agent {
  id: string;
  name: string;
  adapter: string;
  adapter_title: string;
  automated: boolean;
  integration: string;
  pool_id: string;
  capabilities: string[];
  config: Record<string, unknown>;
  enabled: boolean;
  max_parallel: number;
  priority: number;
  health: "unknown" | "ready" | "unavailable";
  health_detail: string | null;
  /** Why it cannot work, and the command that helps. Both may be empty. */
  problem: string;
  remedy: string;
  /** Why it would not begin now, for example because its limit is used up. */
  obstacle: string;
  version: string | null;
  probed_at: string | null;
  /** What it does at this moment, or why it does nothing. */
  runtime_state: "working" | "idle" | "paused" | "waiting_quota" | "unavailable" | "disabled";
  current_work: CurrentWork | null;
  last_run: LastRun | null;
}

/** A run, or an answer in a conversation. */
export interface CurrentWork {
  kind: Run["kind"] | "chat";
  id: string;
  objective_id: string | null;
  objective_title: string | null;
  task_id: string | null;
  task_key: string | null;
  chat_id: string | null;
  chat_title: string | null;
  started_at: string | null;
  activity: string | null;
}

export interface LastRun {
  id: string;
  kind: Run["kind"];
  outcome: string | null;
  error: string;
  finished_at: string | null;
  task_key: string | null;
  objective_title: string | null;
}

export interface QuotaWindow {
  name: string;
  used: number | null;
  resets_at: string | null;
  current: boolean;
}

export interface Pool {
  id: string;
  provider: string;
  label: string;
  billing: "subscription" | "api" | "none";
  authorized_usd: number;
  spent_usd: number;
  state: "unknown" | "available" | "exhausted";
  reason: string | null;
  resets_at: string | null;
  reset_source: string | null;
  windows: QuotaWindow[];
  observed_at: string | null;
}

export interface ObjectiveSummary {
  id: string;
  project_id: string;
  title: string;
  description: string;
  state: string;
  held: boolean;
  autonomy: string;
  created_at: string;
  updated_at: string;
  published_branch: string | null;
  tasks: Record<string, number>;
  /** What it waits for, if nothing happens. */
  why: string;
  /** Nothing happens although nobody has stopped it. */
  waits: boolean;
}

export interface Run {
  id: string;
  objective_id: string;
  task_id: string | null;
  kind: "work" | "verify" | "review" | "plan";
  purpose: string;
  seq: number;
  agent_id: string | null;
  executor: "supervised" | "external";
  state: "created" | "running" | "finished";
  outcome: string | null;
  stop_intent: string | null;
  start_commit: string | null;
  end_commit: string | null;
  usage: {
    input_tokens?: number;
    cached_tokens?: number;
    output_tokens?: number;
    cost_usd?: number | null;
    source?: string;
  };
  summary: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface ActiveRun extends Run {
  activity: { ts: string; kind: string; text: string } | null;
  project_name: string;
  objective_title: string;
  task_key: string | null;
}

/** An answer that is being written in a conversation. */
export interface ActiveChat {
  id: string;
  chat_id: string;
  chat_title: string;
  project_id: string;
  project_name: string;
  agent_id: string | null;
  state: "created" | "running";
  created_at: string;
  started_at: string | null;
  last_step: string | null;
}

export interface Approval {
  id: string;
  kind: "plan" | "review" | "accept" | "spend" | "blocked";
  project_id: string | null;
  objective_id: string | null;
  task_id: string | null;
  project_name?: string;
  objective_title?: string;
  task_key?: string;
  detail: Record<string, unknown>;
  why: string;
  /** For a request for help: what does not pass. For a review: what no command can tell. Only while it is pending. */
  failing?: { run: string; output: string }[];
  judge?: string[];
  state: "pending" | "approved" | "rejected" | "withdrawn";
  comment: string | null;
  created_at: string;
  decided_at: string | null;
}

export interface Chat {
  id: string;
  project_id: string;
  project_name: string;
  title: string;
  /** Whom the user has chosen. Without one, NEXUS chooses. */
  agent_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "agent";
  text: string;
  agent_id: string | null;
  state: "created" | "running" | "finished";
  outcome: string | null;
  error: string;
  steps: { kind: "tool" | "message"; text: string }[];
  /** An objective the agent suggests, and what became of it. */
  proposal: Proposal | null;
  objective_id: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Proposal {
  title: string;
  description: string;
  tasks: Pick<Task, "key" | "title" | "description" | "criteria" | "checks" | "depends_on">[] | null;
}

export interface State {
  projects: Project[];
  agents: Agent[];
  pools: Pool[];
  objectives: ObjectiveSummary[];
  approvals: Approval[];
  active_runs: ActiveRun[];
  active_chats: ActiveChat[];
  system: {
    version: string;
    running: boolean;
    /** Nobody starts anything until the user resumes. */
    paused: boolean;
    /** Errors of NEXUS itself in the last 24 hours. */
    errors_count: number;
    isolation: { mode: string; works: boolean; detail: string };
    max_parallel_runs: number;
    quota_soft_limit: number;
    /** After how many days the raw output of a run is deleted. 0: never. */
    keep_logs_days: number;
    disk_free: number;
  };
}

/** The answer of /api/diagnostics. It checks the whole database, so it is read only when somebody looks. */
export interface Diagnostics {
  version: string;
  running: boolean;
  paused: boolean;
  db: { backend: string; schema_version: number; integrity_ok: boolean; integrity_detail: string };
  disk: { free_bytes: number; home_bytes: number };
  isolation: { mode: string; works: boolean; detail: string };
  counts: Record<
    | "projects"
    | "objectives"
    | "active_objectives"
    | "tasks"
    | "active_runs"
    | "active_chats"
    | "pending_approvals"
    | "agents"
    | "pools",
    number
  >;
  stalled_runs: {
    id: string;
    kind: Run["kind"];
    agent_id: string | null;
    objective_title: string | null;
    task_key: string | null;
    age_seconds: number;
    reason: "stuck_created" | "lease_expired" | "supervisor_dead" | "run_timeout" | "idle_timeout";
  }[];
  recent_errors: {
    id: number;
    ts: string;
    text: string;
    objective_id: string | null;
    objective_title: string | null;
    task_id: string | null;
    task_key: string | null;
  }[];
  agents: Agent[];
  /** The end of serve.log, without keys. */
  log_tail: string[];
}

export interface Check {
  id: string;
  run: string;
  timeout: number;
}

export interface Criterion {
  id: string;
  text: string;
  check: string | null;
  status: "passed" | "failed" | "unverified";
  command: string | null;
}

export interface Task {
  id: string;
  objective_id: string;
  key: string;
  title: string;
  description: string;
  state: string;
  held: boolean;
  needs: string[];
  paths: string[];
  checks: Check[];
  criteria: Criterion[];
  criteria_current: boolean;
  priority: number;
  review: boolean;
  pinned_agent: string | null;
  base_commit: string | null;
  head_commit: string | null;
  failures: number;
  continuations: number;
  why: string;
  depends_on: string[];
  runs: string[];
}

export interface Transfer {
  id: string;
  task_id: string;
  from_run_id: string;
  to_run_id: string;
  reason: string;
}

export interface CheckResult {
  id: string;
  run: string;
  passed: boolean;
  exit_code: number | null;
  seconds: number;
  output: string;
}

export interface Verification {
  id: string;
  run_id: string;
  purpose: string;
  commit_sha: string;
  passed: boolean;
  results: CheckResult[];
  created_at: string;
}

export interface AgentUsage {
  agent_id: string;
  runs: number;
  unreported: number;
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
  simulated: boolean;
}

export interface Objective extends Omit<ObjectiveSummary, "tasks"> {
  project_name: string;
  base_commit: string;
  head_commit: string;
  checks: Check[];
  tasks: Task[];
  runs: Run[];
  handoffs: Transfer[];
  verdicts: Record<string, { passed: number; total: number }>;
  final_check: Verification | null;
  approvals: Approval[];
  usage: AgentUsage[];
}

export interface Finding {
  severity: string;
  file: string;
  line?: number | null;
  text: string;
}

export interface Review {
  id: string;
  run_id: string | null;
  reviewer: string;
  independence: string;
  verdict: "approve" | "request_changes";
  summary: string;
  findings: Finding[];
  created_at: string;
}

export interface Checkpoint {
  id: string;
  run_id: string;
  seq: number;
  commit_sha: string;
  reason: string;
  stats: { files: number; added: number; deleted: number };
  created_at: string;
}

export interface TaskHistory {
  checkpoints: Checkpoint[];
  handoffs: { id: string; from_run_id: string | null; to_run_id: string; reason: string; created_at: string }[];
  verifications: Verification[];
  reviews: Review[];
}

export interface RunDetail extends Run {
  project_id: string;
  workspace: string | null;
  task_key: string | null;
  task_title: string | null;
  objective_title: string;
  candidates: {
    agent_id: string;
    eligible: boolean;
    why: string;
    score: number;
    passed: number;
    tried?: number; // not recorded by early versions
    headroom: number | null;
    skills: number | null;
    other_provider: boolean;
    demoted: boolean;
    priority: number;
  }[];
  handoff: { id: string; reason: string; from_run_id: string | null; from_agent: string | null } | null;
  verification: Verification | null;
  review: Review | null;
}

export interface RunEvent {
  run_id: string;
  seq: number;
  ts: string;
  kind: string;
  text: string;
  data: Record<string, unknown>;
}

export interface Handoff {
  id: string;
  brief: string;
  sha256: string;
  commit_sha: string;
  reason: string;
  to_agent: string;
  from_run_id: string | null;
  to_run_id: string;
  created_at: string;
}

export interface ChangedFile {
  path: string;
  status: string;
  added: number;
  deleted: number;
  diff: string;
  /** Only the beginning was sent. The rest comes when somebody asks for this file alone. */
  cut: boolean;
}

export interface Changes {
  old: string;
  new: string;
  files: ChangedFile[];
}

export interface HistoryEvent {
  id: number;
  ts: string;
  type: string;
  actor: string;
  text: string;
  project_id: string | null;
  objective_id: string | null;
  task_id: string | null;
  run_id: string | null;
  project_name: string | null;
  objective_title: string | null;
  task_key: string | null;
}

export interface MemoryEntry {
  id: string;
  kind: string;
  text: string;
  author: string;
  status: "active" | "retired";
  created_at: string;
  updated_at: string;
}

export interface AdapterInfo {
  name: string;
  title: string;
  provider: string;
  automated: boolean;
  status: string;
  structured_output: boolean;
  usage: boolean;
  quota: boolean;
  cost: boolean;
  install_hint: string;
  login_hint: string;
  probe: { status: string; version: string | null; detail: string };
}
