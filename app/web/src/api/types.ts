/** Contract v3 types for NEXUS 2 Window <-> Service API. */

export type ThemeMode = "system" | "dark" | "light";
export type ChatState = "idle" | "working" | "asking" | "waiting" | "limit";
export type AgentSteer = "native" | "after_turn" | "none";
export type MessageMode = "now" | "queue";
export type MessageDeliveryState = "sending" | "queued" | "delivered" | "failed" | "removed";
export type MessageDeliveryHow = "steered" | "next_turn" | "after_stop";
export type TurnStatusKind = "thinking" | "command" | "network" | "permission" | "limit";
export type ToolKind = "read" | "edit" | "command" | "search" | "other";
export type PermissionAnswer = "once" | "project" | "no";
export type PermissionRisk = "delete" | "outside" | "network" | "install" | "money" | "unknown";
export type TurnOutcome = "completed" | "stopped" | "failed" | "limit" | "interrupted";
export type PlanItemState = "pending" | "active" | "done";
export type NoticeLevel = "info" | "warning" | "error";
export type RepairCode = "git" | "claude" | "claude_login" | "codex" | "codex_login";

export interface Project {
  id: string;
  name: string;
  path: string;
  trusted: boolean;
}

export interface AutoContinue {
  on: boolean;
  share: number;
}

export interface Chat {
  id: string;
  project_id: string;
  title: string;
  agent: string;
  state: ChatState;
  waits_for?: string | null;
  archived: boolean;
  deleted_at: string | null;
  purge_at: string | null;
  updated_at: string;
  auto_continue: AutoContinue;
}

export interface LimitWindow {
  group_id: string;
  group: string;
  window: string;
  used: number | null;
  resets_at: string | null;
}

export interface Agent {
  id: string;
  title: string;
  installed: boolean;
  version: string | null;
  signed_in: boolean;
  missing: string[];
  /** `false`: planned, but switched off. Such an agent is not shown anywhere. */
  enabled?: boolean;
  steer: AgentSteer;
  limits: LimitWindow[] | null;
}

export interface Settings {
  check_updates: boolean;
  theme: ThemeMode;
}

export interface ServiceInfo {
  /** Names of variables that would make the agents cost money. They do not get them. */
  billing_keys?: string[];
  version: string;
  seq: number;
}

export interface StateResponse {
  projects: Project[];
  chats: Chat[];
  agents: Agent[];
  settings: Settings;
  service: ServiceInfo;
}

export interface JournalEvent {
  seq: number | null;
  chat_id: string | null;
  turn_id: string | null;
  at: string;
  type: string;
  data: Record<string, unknown>;
}

export interface EventsResponse {
  events: JournalEvent[];
  has_more: boolean;
}

export interface SendMessageResponse {
  message_id: string;
  state: Exclude<MessageDeliveryState, "sending">;
}

export interface ChangedFile {
  path: string;
  old_path?: string | null;
  status: "added" | "modified" | "deleted" | "renamed";
  added: number;
  deleted: number;
  binary: boolean;
  diff: string;
  cut: boolean;
}

export interface ChangesResponse {
  turn_id: string | null;
  files: ChangedFile[];
  /** `none`: no snapshot, nothing changed, or the turn still runs. */
  undo?: "possible" | "done" | "none";
}

export interface UndoResponse {
  turn_id: string;
  files: string[];
  skipped: string[];
}

export interface HandoffPlanItem {
  text: string;
  state: PlanItemState;
}

export interface HandoffCard {
  goal: string;
  instructions: string[];
  plan: HandoffPlanItem[];
  files: string[];
  checks: string[];
  failed_attempts: string[];
  agent_notes: string[];
  next_step: string;
  not_transferred: string[];
  tokens: number;
}

export interface ApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}
