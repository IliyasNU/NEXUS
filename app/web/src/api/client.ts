import { MOCK, getCredentials } from "./bridge";
import type {
  Agent,
  AutoContinue,
  ChangesResponse,
  Chat,
  EventsResponse,
  HandoffCard,
  JournalEvent,
  MessageMode,
  PermissionAnswer,
  Project,
  SendMessageResponse,
  Settings,
  StateResponse,
  UndoResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details?: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details?: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  userAction?: boolean;
  signal?: AbortSignal;
}

async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const creds = getCredentials();
  if (!creds) {
    throw new ApiError(0, "no_session", "Нет подключения к службе NEXUS 2");
  }

  const headers: Record<string, string> = {
    Authorization: `Bearer ${creds.key}`,
  };
  if (options.userAction) {
    headers["X-User-Key"] = creds.userKey;
  }
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  let res: Response;
  try {
    res = await fetch(path, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      credentials: "same-origin",
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(0, "network_error", "Нет связи со службой NEXUS 2");
  }

  if (res.status === 204) {
    return undefined as T;
  }

  const text = await res.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!res.ok) {
    const errObj =
      parsed && typeof parsed === "object" && "error" in parsed
        ? (parsed as { error?: { code?: string; message?: string; details?: Record<string, unknown> } }).error
        : undefined;
    throw new ApiError(
      res.status,
      errObj?.code ?? `http_${res.status}`,
      errObj?.message ?? `Ошибка службы (${res.status})`,
      errObj?.details,
    );
  }

  return parsed as T;
}

export const api = {
  getState: (signal?: AbortSignal) => apiRequest<StateResponse>("/api/state", { signal }),

  createProject: (path: string) =>
    apiRequest<Project>("/api/projects", { method: "POST", body: { path } }),

  trustProject: (projectId: string) =>
    apiRequest<Project>(`/api/projects/${encodeURIComponent(projectId)}/trust`, {
      method: "POST",
      userAction: true,
    }),

  createChat: (projectId: string, agent: string) =>
    apiRequest<Chat>("/api/chats", {
      method: "POST",
      body: { project_id: projectId, agent },
    }),

  patchChat: (chatId: string, patch: { title?: string; archived?: boolean; agent?: string }) =>
    apiRequest<Chat>(`/api/chats/${encodeURIComponent(chatId)}`, {
      method: "PATCH",
      body: patch,
    }),

  setAutoContinue: (chatId: string, config: AutoContinue) =>
    apiRequest<Chat>(`/api/chats/${encodeURIComponent(chatId)}/auto-continue`, {
      method: "PUT",
      body: config,
      userAction: true,
    }),

  deleteChat: (chatId: string) =>
    apiRequest<Chat>(`/api/chats/${encodeURIComponent(chatId)}`, { method: "DELETE" }),

  restoreChat: (chatId: string) =>
    apiRequest<Chat>(`/api/chats/${encodeURIComponent(chatId)}/restore`, { method: "POST" }),

  getEvents: (chatId: string, params?: { before?: number; limit?: number }, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    if (params?.before !== undefined) qs.set("before", String(params.before));
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<EventsResponse>(`/api/chats/${encodeURIComponent(chatId)}/events${suffix}`, {
      signal,
    });
  },

  sendMessage: (chatId: string, payload: { client_id: string; text: string; mode: MessageMode }) =>
    apiRequest<SendMessageResponse>(`/api/chats/${encodeURIComponent(chatId)}/messages`, {
      method: "POST",
      body: payload,
    }),

  deleteQueuedMessage: (chatId: string, messageId: string) =>
    apiRequest<void>(
      `/api/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}`,
      { method: "DELETE" },
    ),

  stopChat: (chatId: string) =>
    apiRequest<void>(`/api/chats/${encodeURIComponent(chatId)}/stop`, { method: "POST" }),

  continueChat: (chatId: string) =>
    apiRequest<void>(`/api/chats/${encodeURIComponent(chatId)}/continue`, { method: "POST" }),

  answerPermission: (permissionId: string, answer: PermissionAnswer, note?: string) =>
    apiRequest<void>(`/api/permissions/${encodeURIComponent(permissionId)}`, {
      method: "POST",
      body: note?.trim() ? { answer, note: note.trim() } : { answer },
      userAction: true,
    }),

  getChanges: (chatId: string, turnId?: string, signal?: AbortSignal) => {
    const qs = turnId ? `?turn=${encodeURIComponent(turnId)}` : "";
    return apiRequest<ChangesResponse>(`/api/chats/${encodeURIComponent(chatId)}/changes${qs}`, {
      signal,
    });
  },

  undoTurn: (chatId: string, turnId: string, skipConflicts = false) =>
    apiRequest<UndoResponse>(`/api/chats/${encodeURIComponent(chatId)}/undo`, {
      method: "POST",
      body: { turn_id: turnId, skip_conflicts: skipConflicts },
      userAction: true,
    }),

  getHandoff: (chatId: string, toAgent: string) =>
    apiRequest<HandoffCard>(
      `/api/chats/${encodeURIComponent(chatId)}/handoff?to=${encodeURIComponent(toAgent)}`,
    ),

  switchAgent: (chatId: string, to: string, card: HandoffCard) =>
    apiRequest<Chat>(`/api/chats/${encodeURIComponent(chatId)}/switch`, {
      method: "POST",
      body: { to, card },
      userAction: true,
    }),

  checkAgents: () => apiRequest<{ agents: Agent[] }>("/api/agents/check", { method: "POST" }),

  getSettings: () => apiRequest<Settings>("/api/settings"),

  patchSettings: (patch: Partial<Settings>) =>
    apiRequest<Settings>("/api/settings", {
      method: "PATCH",
      body: patch,
      userAction: true,
    }),
};

export type StreamStatus = "connecting" | "connected" | "disconnected";

export interface StreamHandlers {
  onStatus: (status: StreamStatus, attempt?: number) => void;
  onEvent: (event: JournalEvent) => void;
  onReconnected?: () => void;
}

/**
 * Contract v3 SSE reader over fetch() + ReadableStream (because EventSource
 * cannot send Authorization: Bearer). Resumes cleanly from the last seen seq.
 */
export function startEventStream(
  initialSeq: number,
  handlers: StreamHandlers,
): { stop: () => void; updateSeq: (seq: number) => void } {
  let lastSeq = initialSeq;
  let stopped = false;
  let controller: AbortController | null = null;
  let retryTimer: number | null = null;
  let attempt = 0;
  let hasConnectedOnce = false;

  const scheduleReconnect = () => {
    if (stopped) return;
    attempt += 1;
    handlers.onStatus("disconnected", attempt);
    const delay = Math.min(500 * Math.pow(1.8, Math.min(attempt - 1, 4)), 4000);
    retryTimer = window.setTimeout(() => {
      retryTimer = null;
      void connect();
    }, delay);
  };

  const connect = async () => {
    if (stopped) return;
    const creds = getCredentials();
    if (!creds) {
      scheduleReconnect();
      return;
    }

    controller = new AbortController();
    if (!hasConnectedOnce) {
      handlers.onStatus("connecting", attempt);
    }

    try {
      const res = await fetch(`/api/stream?after=${encodeURIComponent(String(lastSeq))}`, {
        method: "GET",
        headers: {
          Authorization: `Bearer ${creds.key}`,
          Accept: "text/event-stream",
        },
        credentials: "same-origin",
        cache: "no-store",
        signal: controller.signal,
      });

      if (!res.ok || !res.body) {
        scheduleReconnect();
        return;
      }

      const wasReconnect = hasConnectedOnce && attempt > 0;
      hasConnectedOnce = true;
      attempt = 0;
      handlers.onStatus("connected", 0);
      if (wasReconnect) {
        handlers.onReconnected?.();
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let dataLines: string[] = [];
      let eventId: string | null = null;

      const dispatchFrame = () => {
        if (dataLines.length === 0) {
          eventId = null;
          return;
        }
        const raw = dataLines.join("\n");
        dataLines = [];
        const idStr = eventId;
        eventId = null;

        try {
          const ev = JSON.parse(raw) as JournalEvent;
          if (ev && typeof ev === "object" && typeof ev.type === "string") {
            const seqFromId = idStr !== null ? Number(idStr) : NaN;
            const effectiveSeq =
              typeof ev.seq === "number"
                ? ev.seq
                : Number.isFinite(seqFromId) && seqFromId > 0
                  ? seqFromId
                  : null;
            if (effectiveSeq !== null && effectiveSeq > lastSeq) {
              lastSeq = effectiveSeq;
            }
            handlers.onEvent(ev);
          }
        } catch {
          // Malformed SSE frame is ignored safely without breaking the stream.
        }
      };

      while (!stopped) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        let nlIdx = buffer.indexOf("\n");
        while (nlIdx !== -1) {
          const rawLine = buffer.slice(0, nlIdx);
          buffer = buffer.slice(nlIdx + 1);
          const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;

          if (line === "") {
            dispatchFrame();
          } else if (line.startsWith(":")) {
            // Heartbeat comment
          } else if (line.startsWith("data:")) {
            const payload = line.slice(5);
            dataLines.push(payload.startsWith(" ") ? payload.slice(1) : payload);
          } else if (line.startsWith("id:")) {
            const val = line.slice(3).trim();
            eventId = val || null;
          }
          nlIdx = buffer.indexOf("\n");
        }
      }

      if (!stopped) {
        scheduleReconnect();
      }
    } catch (err) {
      if (stopped || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      scheduleReconnect();
    }
  };

  void connect();

  return {
    stop() {
      stopped = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
      controller?.abort();
      controller = null;
    },
    updateSeq(seq: number) {
      if (seq > lastSeq) lastSeq = seq;
    },
  };
}

/** Dev-only helpers for mock server scenario triggers (never called in production). */
export const mockApi = {
  triggerScenario: async (action: string, payload?: Record<string, unknown>) => {
    const creds = getCredentials();
    if (!MOCK || !creds?.isMock) return;
    await fetch(`/__mock__/${encodeURIComponent(action)}`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${creds.key}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload ?? {}),
      credentials: "same-origin",
    });
  },
};
