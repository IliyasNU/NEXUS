import type {
  HandoffCard,
  JournalEvent,
  MessageDeliveryHow,
  MessageDeliveryState,
  MessageMode,
  NoticeLevel,
  PermissionAnswer,
  PermissionRisk,
  PlanItemState,
  ToolKind,
  TurnOutcome,
  TurnStatusKind,
} from "./types";

export interface UserMessageItem {
  kind: "user_message";
  id: string;
  messageId: string | null;
  clientId: string;
  text: string;
  mode: MessageMode;
  state: MessageDeliveryState;
  how?: MessageDeliveryHow;
  reason?: string;
  at: string;
  seq: number | null;
}

export interface TextBlock {
  blockId: string;
  text: string;
  done: boolean;
}

export interface ToolStep {
  toolId: string;
  kind: ToolKind;
  title: string;
  command?: string;
  cwd?: string;
  paths?: string[];
  finished: boolean;
  ok?: boolean;
  exitCode?: number | null;
  output?: string;
}

export interface FileEditEntry {
  path: string;
  added: number;
  deleted: number;
}

export interface PermissionEntry {
  permissionId: string;
  agent: string;
  action: string;
  command?: string;
  cwd?: string;
  paths: string[];
  url?: string;
  reason: string;
  risk: PermissionRisk;
  answered?: {
    answer: PermissionAnswer;
    by: "user" | "rule";
  };
}

export interface PlanItem {
  text: string;
  state: PlanItemState;
}

export interface TurnCheck {
  command: string;
  exit_code: number;
}

export interface TurnFinishedInfo {
  outcome: TurnOutcome;
  summary: string;
  files: string[];
  checks: TurnCheck[];
  unverified: string[];
  tokens?: {
    agent: number;
    nexus: number;
  };
}

export interface UnknownEventEntry {
  id: string;
  eventType: string;
  data: Record<string, unknown>;
  at: string;
  seq: number | null;
}

/** A turn is shown in the order in which things happened. */
export type TurnPart =
  | { kind: "text"; id: string; block: TextBlock }
  | { kind: "tools"; id: string; tools: ToolStep[] }
  | { kind: "permission"; id: string; permission: PermissionEntry }
  | { kind: "message"; id: string; message: UserMessageItem };

export interface TurnItem {
  kind: "turn";
  id: string;
  turnId: string;
  agent: string;
  model?: string;
  startedAt: string;
  status?: TurnStatusKind;
  statusText?: string;
  parts: TurnPart[];
  plan: PlanItem[];
  blocks: TextBlock[];
  tools: ToolStep[];
  files: FileEditEntry[];
  permissions: PermissionEntry[];
  limitReached?: {
    agent: string;
    resetsAt?: string | null;
  };
  finished?: TurnFinishedInfo;
  unknownEvents: UnknownEventEntry[];
}

export interface NoticeItem {
  kind: "notice";
  id: string;
  level: NoticeLevel;
  code?: string;
  text: string;
  at: string;
}

export interface AgentSwitchedItem {
  kind: "agent_switched";
  id: string;
  from: string;
  to: string;
  card: HandoffCard;
  notTransferred: string[];
  by: "user" | "auto";
  at: string;
}

export interface UndoDoneItem {
  kind: "undo_done";
  id: string;
  turnId: string;
  files: string[];
  skipped: string[];
  at: string;
}

export interface StandaloneUnknownItem {
  kind: "unknown";
  id: string;
  eventType: string;
  data: Record<string, unknown>;
  at: string;
  seq: number | null;
}

export type TimelineItem =
  | UserMessageItem
  | TurnItem
  | NoticeItem
  | AgentSwitchedItem
  | UndoDoneItem
  | StandaloneUnknownItem;

export interface OptimisticMessage {
  clientId: string;
  text: string;
  mode: MessageMode;
  at: string;
  failedReason?: string;
}

export interface ChatTimeline {
  items: TimelineItem[];
  queuedMessages: UserMessageItem[];
  hasActiveTurn: boolean;
  pendingPermissions: PermissionEntry[];
  hasMessages: boolean;
}

function asString(v: unknown, fallback = ""): string {
  return typeof v === "string" ? v : fallback;
}

function asOptionalString(v: unknown): string | undefined {
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

function asNumber(v: unknown, fallback = 0): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

function asStringArray(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
}

/**
 * Pure deterministic builder from contract 4 journal events + ephemeral streaming events.
 * Unknown event types and unknown fields never throw; unknown events become safe fallback items.
 */
export function buildTimeline(
  events: readonly JournalEvent[],
  streamingBlocks: ReadonlyMap<string, { turnId: string | null; text: string }>,
  optimistic: readonly OptimisticMessage[],
): ChatTimeline {
  const items: TimelineItem[] = [];
  const messagesById = new Map<string, UserMessageItem>();
  const messagesByClientId = new Map<string, UserMessageItem>();
  const turnsById = new Map<string, TurnItem>();
  const permissionsById = new Map<string, PermissionEntry>();

  let openTurn: TurnItem | null = null;

  const addBlock = (turn: TurnItem, block: TextBlock) => {
    turn.blocks.push(block);
    turn.parts.push({ kind: "text", id: `text:${block.blockId}`, block });
  };

  const addTool = (turn: TurnItem, tool: ToolStep) => {
    turn.tools.push(tool);
    const last = turn.parts[turn.parts.length - 1];
    if (last?.kind === "tools") last.tools.push(tool);
    else turn.parts.push({ kind: "tools", id: `tools:${tool.toolId}`, tools: [tool] });
  };

  /** What was said while the agent worked stands where it was said. Everything else stands between the turns. */
  const placeMessage = (msg: UserMessageItem) => {
    if (msg.mode === "now" && openTurn) {
      openTurn.parts.push({ kind: "message", id: msg.id, message: msg });
    } else {
      items.push(msg);
    }
  };

  /** A message that has begun a turn of its own stands right before that turn. */
  const moveBefore = (msg: UserMessageItem, turnId: string | null) => {
    const own = turnId ? turnsById.get(turnId) : undefined;
    for (const turn of turnsById.values()) {
      const inside = turn.parts.findIndex((p) => p.kind === "message" && p.message === msg);
      if (inside !== -1) turn.parts.splice(inside, 1);
    }
    const at = items.indexOf(msg);
    if (at !== -1) items.splice(at, 1);
    const before = own ? items.indexOf(own) : -1;
    if (before === -1) items.push(msg);
    else items.splice(before, 0, msg);
  };

  const ensureTurn = (turnId: string, at: string, agent = ""): TurnItem => {
    let turn = turnsById.get(turnId);
    if (!turn) {
      turn = {
        kind: "turn",
        id: `turn:${turnId}`,
        turnId,
        agent,
        startedAt: at,
        parts: [],
        plan: [],
        blocks: [],
        tools: [],
        files: [],
        permissions: [],
        unknownEvents: [],
      };
      turnsById.set(turnId, turn);
      items.push(turn);
    }
    return turn;
  };

  for (let i = 0; i < events.length; i++) {
    const ev = events[i];
    if (!ev) continue;
    const d = ev.data ?? {};
    const turnId = ev.turn_id ?? (typeof d.turn_id === "string" ? d.turn_id : null);

    switch (ev.type) {
      case "message.added": {
        const messageId = asString(d.message_id, `msg-${ev.seq ?? i}`);
        const clientId = asString(d.client_id, messageId);
        const existing = messagesById.get(messageId) ?? messagesByClientId.get(clientId);
        if (existing) {
          existing.messageId = messageId;
          existing.text = asString(d.text, existing.text);
          break;
        }
        const mode: MessageMode = d.mode === "queue" ? "queue" : "now";
        const msg: UserMessageItem = {
          kind: "user_message",
          id: `msg:${messageId}`,
          messageId,
          clientId,
          text: asString(d.text),
          mode,
          state: mode === "queue" ? "queued" : "delivered",
          at: ev.at,
          seq: ev.seq,
        };
        messagesById.set(messageId, msg);
        messagesByClientId.set(clientId, msg);
        placeMessage(msg);
        break;
      }

      case "message.state": {
        const messageId = asString(d.message_id);
        const msg = messagesById.get(messageId);
        if (!msg) break;
        const st = asString(d.state);
        if (st === "queued" || st === "delivered" || st === "failed" || st === "removed") {
          msg.state = st;
        }
        const how = asString(d.how);
        if (how === "steered" || how === "next_turn" || how === "after_stop") {
          msg.how = how;
        }
        if (typeof d.reason === "string") {
          msg.reason = d.reason;
        }
        if (msg.state === "delivered" && how && how !== "steered") moveBefore(msg, turnId);
        break;
      }

      case "turn.started": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at, asString(d.agent));
        turn.agent = asString(d.agent, turn.agent);
        turn.model = asOptionalString(d.model) ?? turn.model;
        openTurn = turn;
        break;
      }

      case "turn.status": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const st = asString(d.status);
        if (
          st === "thinking" ||
          st === "command" ||
          st === "network" ||
          st === "permission" ||
          st === "limit"
        ) {
          turn.status = st;
        }
        turn.statusText = asString(d.text, turn.statusText ?? "");
        break;
      }

      case "text.done": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const blockId = asString(d.block_id, `block-${ev.seq ?? i}`);
        const text = asString(d.text);
        const existing = turn.blocks.find((b) => b.blockId === blockId);
        if (existing) {
          existing.text = text;
          existing.done = true;
        } else {
          addBlock(turn, { blockId, text, done: true });
        }
        break;
      }

      case "text.delta":
      case "text.snapshot": {
        // Ephemeral streaming updates normally live in streamingBlocks,
        // but if included in events array, apply safely too.
        const tid = turnId;
        if (!tid) break;
        const turn = ensureTurn(tid, ev.at);
        const blockId = asString(d.block_id, "stream");
        const chunk = asString(d.text);
        const existing = turn.blocks.find((b) => b.blockId === blockId);
        if (existing) {
          if (!existing.done) {
            existing.text = ev.type === "text.snapshot" ? chunk : existing.text + chunk;
          }
        } else {
          addBlock(turn, { blockId, text: chunk, done: false });
        }
        break;
      }

      case "plan.updated": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        if (Array.isArray(d.items)) {
          turn.plan = d.items
            .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === "object"))
            .map((x) => {
              const st = asString(x.state);
              const state: PlanItemState =
                st === "active" || st === "done" ? st : "pending";
              return { text: asString(x.text), state };
            });
        }
        break;
      }

      case "tool.started": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const toolId = asString(d.tool_id, `tool-${ev.seq ?? i}`);
        const rawKind = asString(d.kind);
        const kind: ToolKind =
          rawKind === "read" ||
          rawKind === "edit" ||
          rawKind === "command" ||
          rawKind === "search"
            ? rawKind
            : "other";
        const existing = turn.tools.find((t) => t.toolId === toolId);
        if (!existing) {
          addTool(turn, {
            toolId,
            kind,
            title: asString(d.title, "Шаг"),
            command: asOptionalString(d.command),
            cwd: asOptionalString(d.cwd),
            paths: Array.isArray(d.paths) ? asStringArray(d.paths) : undefined,
            finished: false,
          });
        }
        break;
      }

      case "tool.finished": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const toolId = asString(d.tool_id, `tool-${ev.seq ?? i}`);
        let tool = turn.tools.find((t) => t.toolId === toolId);
        if (!tool) {
          tool = {
            toolId,
            kind: "other",
            title: "Действие",
            finished: true,
          };
          addTool(turn, tool);
        }
        tool.finished = true;
        tool.ok = Boolean(d.ok);
        tool.exitCode = typeof d.exit_code === "number" ? d.exit_code : null;
        if (typeof d.output === "string") {
          tool.output = d.output;
        }
        break;
      }

      case "file.changed": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const filePath = asString(d.path);
        if (!filePath) break;
        const added = asNumber(d.added);
        const deleted = asNumber(d.deleted);
        const existing = turn.files.find((f) => f.path === filePath);
        if (existing) {
          existing.added = added;
          existing.deleted = deleted;
        } else {
          turn.files.push({ path: filePath, added, deleted });
        }
        break;
      }

      case "permission.asked": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at, asString(d.agent));
        const permissionId = asString(d.permission_id, `perm-${ev.seq ?? i}`);
        const rawRisk = asString(d.risk);
        const risk: PermissionRisk =
          rawRisk === "delete" ||
          rawRisk === "outside" ||
          rawRisk === "network" ||
          rawRisk === "install" ||
          rawRisk === "money"
            ? rawRisk
            : "unknown";
        if (!permissionsById.has(permissionId)) {
          const entry: PermissionEntry = {
            permissionId,
            agent: asString(d.agent, turn.agent),
            action: asString(d.action, "Запрос действия"),
            command: asOptionalString(d.command),
            cwd: asOptionalString(d.cwd),
            paths: asStringArray(d.paths),
            url: asOptionalString(d.url),
            reason: asString(d.reason),
            risk,
          };
          permissionsById.set(permissionId, entry);
          turn.permissions.push(entry);
          turn.parts.push({ kind: "permission", id: `permission:${permissionId}`, permission: entry });
        }
        break;
      }

      case "permission.answered": {
        const permissionId = asString(d.permission_id);
        const entry = permissionsById.get(permissionId);
        if (!entry) break;
        const ans = asString(d.answer);
        const answer: PermissionAnswer =
          ans === "once" || ans === "project" ? ans : "no";
        const by: "user" | "rule" = d.by === "rule" ? "rule" : "user";
        entry.answered = { answer, by };
        break;
      }

      case "limit.reached": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at, asString(d.agent));
        turn.status = "limit";
        turn.limitReached = {
          agent: asString(d.agent, turn.agent),
          resetsAt: typeof d.resets_at === "string" ? d.resets_at : null,
        };
        break;
      }

      case "turn.finished": {
        const tid = turnId ?? `seq-${ev.seq ?? i}`;
        const turn = ensureTurn(tid, ev.at);
        const rawOutcome = asString(d.outcome);
        const outcome: TurnOutcome =
          rawOutcome === "completed" ||
          rawOutcome === "stopped" ||
          rawOutcome === "failed" ||
          rawOutcome === "limit" ||
          rawOutcome === "interrupted"
            ? rawOutcome
            : "completed";
        const checks: TurnCheck[] = Array.isArray(d.checks)
          ? d.checks
              .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === "object"))
              .map((c) => ({
                command: asString(c.command),
                exit_code: asNumber(c.exit_code),
              }))
          : [];
        const rawTokens =
          d.tokens && typeof d.tokens === "object"
            ? (d.tokens as Record<string, unknown>)
            : null;
        turn.finished = {
          outcome,
          summary: asString(d.summary),
          files: asStringArray(d.files),
          checks,
          unverified: asStringArray(d.unverified),
          tokens: rawTokens
            ? {
                agent: asNumber(rawTokens.agent),
                nexus: asNumber(rawTokens.nexus),
              }
            : undefined,
        };
        if (openTurn === turn) openTurn = null;
        break;
      }

      case "notice": {
        const rawLevel = asString(d.level);
        const level: NoticeLevel =
          rawLevel === "warning" || rawLevel === "error" ? rawLevel : "info";
        items.push({
          kind: "notice",
          id: `notice:${ev.seq ?? i}`,
          level,
          code: asOptionalString(d.code),
          text: asString(d.text),
          at: ev.at,
        });
        break;
      }

      case "agent.switched": {
        const card = (d.card ?? {}) as HandoffCard;
        items.push({
          kind: "agent_switched",
          id: `switch:${ev.seq ?? i}`,
          from: asString(d.from),
          to: asString(d.to),
          card,
          notTransferred: asStringArray(d.not_transferred),
          by: d.by === "auto" ? "auto" : "user",
          at: ev.at,
        });
        break;
      }

      case "undo.done": {
        items.push({
          kind: "undo_done",
          id: `undo:${ev.seq ?? i}`,
          turnId: asString(d.turn_id),
          files: asStringArray(d.files),
          skipped: asStringArray(d.skipped),
          at: ev.at,
        });
        break;
      }

      case "project.changed":
      case "chat.changed":
      case "limits.changed": {
        // Global state updates handled at root level, not conversation timeline items.
        break;
      }

      default: {
        // Contract v3: unknown event types never crash; show safely as-is and continue.
        const entry: UnknownEventEntry = {
          id: `unknown:${ev.seq ?? i}:${ev.type}`,
          eventType: ev.type,
          data: d,
          at: ev.at,
          seq: ev.seq,
        };
        if (turnId && turnsById.has(turnId)) {
          turnsById.get(turnId)!.unknownEvents.push(entry);
        } else {
          items.push({
            kind: "unknown",
            ...entry,
          });
        }
        break;
      }
    }
  }

  // Merge active ephemeral streaming blocks (text.delta / text.snapshot) without mutating finalized blocks.
  for (const [blockId, stream] of streamingBlocks) {
    const turn = stream.turnId ? turnsById.get(stream.turnId) : undefined;
    if (!turn) continue;
    const existing = turn.blocks.find((b) => b.blockId === blockId);
    if (existing) {
      if (!existing.done) {
        existing.text = stream.text;
      }
    } else {
      addBlock(turn, { blockId, text: stream.text, done: false });
    }
  }

  // Append optimistic messages that haven't appeared in the journal yet.
  for (const opt of optimistic) {
    if (messagesByClientId.has(opt.clientId)) continue;
    placeMessage({
      kind: "user_message",
      id: `opt:${opt.clientId}`,
      messageId: null,
      clientId: opt.clientId,
      text: opt.text,
      mode: opt.mode,
      state: opt.failedReason ? "failed" : "sending",
      reason: opt.failedReason,
      at: opt.at,
      seq: null,
    });
  }

  const messages = [...messagesById.values()];
  const queuedMessages = messages.filter((msg) => msg.state === "queued");
  const hasActiveTurn = items.some(
    (item) => item.kind === "turn" && !item.finished,
  );
  const pendingPermissions = Array.from(permissionsById.values()).filter((p) => !p.answered);
  const hasMessages = messages.length > 0;

  return {
    items,
    queuedMessages,
    hasActiveTurn,
    pendingPermissions,
    hasMessages,
  };
}
