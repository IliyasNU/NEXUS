import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { initBridge, notifyHost, onOpenChat } from "./api/bridge";
import { ApiError, api, startEventStream, type StreamStatus } from "./api/client";
import { buildTimeline, type OptimisticMessage } from "./api/journal";
import type {
  Agent,
  AutoContinue,
  ChangesResponse,
  Chat,
  HandoffCard,
  JournalEvent,
  LimitWindow,
  MessageMode,
  PermissionAnswer,
  Project,
  Settings,
  ThemeMode,
} from "./api/types";
import { ChangesPanel } from "./components/ChangesPanel";
import { Composer, type CannotSteerPending } from "./components/Composer";
import { IconDiff, IconMenu, IconMoon, IconSun } from "./components/Icons";
import { HandoffDialog } from "./components/HandoffDialog";
import { LimitsBar } from "./components/LimitsBar";
import { Missing, missingCodes } from "./components/Missing";
import { MessageList } from "./components/MessageList";
import { Sidebar } from "./components/Sidebar";
import { ru } from "./i18n/ru";

interface ChatEventCache {
  events: JournalEvent[];
  hasMore: boolean;
  loaded: boolean;
}

type StreamingMap = Map<string, { turnId: string | null; text: string }>;

const MAX_ACTIVE_EVENTS = 600;
const TRIM_ACTIVE_TO = 400;
const TRIM_INACTIVE_TO = 100;

function makeClientId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `cid-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function mergeEventsAscending(existing: JournalEvent[], incoming: JournalEvent[]): JournalEvent[] {
  const seenSeq = new Set<number>();
  const out: JournalEvent[] = [];
  for (const ev of existing) {
    if (ev.seq !== null) seenSeq.add(ev.seq);
    out.push(ev);
  }
  for (const ev of incoming) {
    if (ev.seq !== null) {
      if (seenSeq.has(ev.seq)) continue;
      seenSeq.add(ev.seq);
    }
    out.push(ev);
  }
  out.sort((a, b) => (a.seq ?? Number.MAX_SAFE_INTEGER) - (b.seq ?? Number.MAX_SAFE_INTEGER));
  return out;
}

/** An agent that is planned but switched off is neither in the limits nor in the choice. */
function isOffered(agent: Agent): boolean {
  return agent.enabled !== false;
}

export function App() {
  const [bootError, setBootError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);

  const [projects, setProjects] = useState<Project[]>([]);
  const [chats, setChats] = useState<Chat[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [settings, setSettings] = useState<Settings>({ check_updates: true, theme: "dark" });

  const [activeChatId, setActiveChatId] = useState<string | null>(null);
  const [streamStatus, setStreamStatus] = useState<StreamStatus>("connecting");
  const [streamAttempt, setStreamAttempt] = useState(0);

  const [eventCaches, setEventCaches] = useState<Record<string, ChatEventCache>>({});
  const [streamingByChat, setStreamingByChat] = useState<Record<string, StreamingMap>>({});
  const [optimisticByChat, setOptimisticByChat] = useState<Record<string, OptimisticMessage[]>>({});
  const [loadingOlder, setLoadingOlder] = useState(false);

  const [composerError, setComposerError] = useState<string | null>(null);
  const [cannotSteer, setCannotSteer] = useState<CannotSteerPending | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [changesOpen, setChangesOpen] = useState(false);
  const [changesLoading, setChangesLoading] = useState(false);
  const [changesError, setChangesError] = useState<string | null>(null);
  const [changesData, setChangesData] = useState<ChangesResponse | null>(null);

  const [undoing, setUndoing] = useState(false);
  const [undoConflicts, setUndoConflicts] = useState<string[] | null>(null);
  const [handoff, setHandoff] = useState<{ to: string; card: HandoffCard | null; error: string | null } | null>(null);
  const [switching, setSwitching] = useState(false);

  const [billingKeys, setBillingKeys] = useState<string[]>([]);
  const [missingOpen, setMissingOpen] = useState(false);
  const chatStateRef = useRef(new Map<string, Chat["state"]>());

  const activeChatIdRef = useRef<string | null>(null);
  activeChatIdRef.current = activeChatId;

  const streamControlRef = useRef<{ stop: () => void; updateSeq: (seq: number) => void } | null>(null);

  // Sync theme attribute on root element.
  useEffect(() => {
    const light = window.matchMedia("(prefers-color-scheme: light)");
    const apply = () => {
      const system = light.matches ? "light" : "dark";
      document.documentElement.dataset.theme = settings.theme === "system" ? system : settings.theme;
    };
    apply();
    light.addEventListener("change", apply);
    return () => light.removeEventListener("change", apply);
  }, [settings.theme]);

  // Apply incoming SSE event to React state cleanly.
  const handleStreamEvent = useCallback((ev: JournalEvent) => {
    const d = ev.data ?? {};

    if (ev.type === "project.changed") {
      const proj = d as unknown as Project;
      if (proj && typeof proj.id === "string") {
        setProjects((prev) => {
          const idx = prev.findIndex((p) => p.id === proj.id);
          if (idx === -1) return [...prev, proj];
          const next = prev.slice();
          next[idx] = proj;
          return next;
        });
      }
      return;
    }

    if (ev.type === "chat.changed") {
      const chat = d as unknown as Chat;
      if (chat && typeof chat.id === "string") {
        const before = chatStateRef.current.get(chat.id);
        chatStateRef.current.set(chat.id, chat.state);
        const what =
          chat.state === "asking" || chat.state === "limit"
            ? ru.notify[chat.state]
            : chat.state === "idle" && (before === "working" || before === "asking")
              ? ru.notify.done
              : null;
        if (what && before !== undefined && before !== chat.state && !chat.deleted_at) {
          notifyHost(what, chat.title || ru.chat.untitled, chat.id);
        }
        setChats((prev) => {
          const idx = prev.findIndex((c) => c.id === chat.id);
          if (idx === -1) return [chat, ...prev];
          const next = prev.slice();
          next[idx] = chat;
          return next;
        });
      }
      return;
    }

    if (ev.type === "limits.changed") {
      const agentId = typeof d.agent === "string" ? d.agent : null;
      if (agentId) {
        const windows = Array.isArray(d.windows) ? (d.windows as LimitWindow[]) : null;
        setAgents((prev) =>
          prev.map((a) => (a.id === agentId ? { ...a, limits: windows } : a)),
        );
      }
      return;
    }

    const chatId = ev.chat_id;
    if (!chatId) return;

    // Ephemeral text streaming events (not stored in journal, no seq).
    if (ev.type === "text.delta" || ev.type === "text.snapshot") {
      const blockId = typeof d.block_id === "string" ? d.block_id : "stream";
      const chunk = typeof d.text === "string" ? d.text : "";
      setStreamingByChat((prev) => {
        const current = new Map(prev[chatId] ?? []);
        const prevEntry = current.get(blockId);
        const nextText =
          ev.type === "text.snapshot" ? chunk : (prevEntry?.text ?? "") + chunk;
        current.set(blockId, { turnId: ev.turn_id ?? prevEntry?.turnId ?? null, text: nextText });
        return { ...prev, [chatId]: current };
      });
      return;
    }

    if (ev.type === "text.done") {
      const blockId = typeof d.block_id === "string" ? d.block_id : null;
      if (blockId) {
        setStreamingByChat((prev) => {
          const current = prev[chatId];
          if (!current || !current.has(blockId)) return prev;
          const next = new Map(current);
          next.delete(blockId);
          return { ...prev, [chatId]: next };
        });
      }
    }

    if (ev.type === "message.added") {
      const clientId = typeof d.client_id === "string" ? d.client_id : null;
      if (clientId) {
        setOptimisticByChat((prev) => {
          const list = prev[chatId];
          if (!list || !list.some((m) => m.clientId === clientId)) return prev;
          return { ...prev, [chatId]: list.filter((m) => m.clientId !== clientId) };
        });
      }
    }

    // Append journal event to chat cache (with bounded memory for 8h runs — W4).
    setEventCaches((prev) => {
      const existing = prev[chatId] ?? { events: [], hasMore: true, loaded: false };
      // What arrives while the history of the open chat is being read is kept and merged.
      if (!existing.loaded && chatId !== activeChatIdRef.current) return prev;
      let merged = mergeEventsAscending(existing.events, [ev]);
      let hasMore = existing.hasMore;
      if (merged.length > MAX_ACTIVE_EVENTS) {
        merged = merged.slice(merged.length - TRIM_ACTIVE_TO);
        hasMore = true;
      }
      return {
        ...prev,
        [chatId]: {
          events: merged,
          hasMore,
          loaded: existing.loaded,
        },
      };
    });
  }, []);

  // Boot: bridge credentials -> /api/state -> /api/stream?after=seq
  const boot = useCallback(async () => {
    setBootError(null);
    try {
      await initBridge();
      const state = await api.getState();
      setProjects(state.projects);
      setChats(state.chats);
      setBillingKeys(state.service.billing_keys ?? []);
      chatStateRef.current = new Map(state.chats.map((c) => [c.id, c.state]));
      setAgents(state.agents.filter(isOffered));
      setSettings(state.settings);

      const firstChat = state.chats.find((c) => !c.deleted_at) ?? null;
      setActiveChatId((prev) => prev ?? firstChat?.id ?? null);
      setReady(true);

      streamControlRef.current?.stop();
      streamControlRef.current = startEventStream(state.service.seq, {
        onStatus: (st, attempt = 0) => {
          setStreamStatus(st);
          setStreamAttempt(attempt);
        },
        onEvent: handleStreamEvent,
        onReconnected: () => {
          void api.getState().then((fresh) => {
            setProjects(fresh.projects);
            setChats(fresh.chats);
            setAgents(fresh.agents.filter(isOffered));
            setSettings(fresh.settings);
          });
        },
      });
    } catch (err) {
      setBootError(err instanceof Error ? err.message : "Не удалось подключиться к службе");
    }
  }, [handleStreamEvent]);

  useEffect(() => onOpenChat(setActiveChatId), []);

  const handleCheckAgents = useCallback(async () => {
    const found = await api.checkAgents();
    setAgents(found.agents.filter(isOffered));
  }, []);

  useEffect(() => {
    void boot();
    return () => {
      streamControlRef.current?.stop();
      streamControlRef.current = null;
    };
  }, [boot]);

  // Load latest 100 events when activeChatId changes, and trim inactive caches (W3, W4).
  useEffect(() => {
    if (!ready || !activeChatId) return;
    setComposerError(null);
    setCannotSteer(null);

    // Trim inactive chat caches to bound memory over long sessions (W4).
    setEventCaches((prev) => {
      let changed = false;
      const next: Record<string, ChatEventCache> = { ...prev };
      for (const [cid, entry] of Object.entries(prev)) {
        if (cid !== activeChatId && entry.events.length > TRIM_INACTIVE_TO + 20) {
          next[cid] = {
            events: entry.events.slice(entry.events.length - TRIM_INACTIVE_TO),
            hasMore: true,
            loaded: true,
          };
          changed = true;
        }
      }
      return changed ? next : prev;
    });

    if (eventCaches[activeChatId]?.loaded) return;

    const ac = new AbortController();
    void api
      .getEvents(activeChatId, { limit: 100 }, ac.signal)
      .then((res) => {
        setEventCaches((prev) => ({
          ...prev,
          [activeChatId]: {
            events: mergeEventsAscending(res.events, prev[activeChatId]?.events ?? []),
            hasMore: res.has_more,
            loaded: true,
          },
        }));
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setComposerError(err instanceof Error ? err.message : "Не удалось загрузить историю чата");
      });

    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, activeChatId]);

  const activeChat = useMemo(
    () => chats.find((c) => c.id === activeChatId && !c.deleted_at) ?? null,
    [chats, activeChatId],
  );

  const activeProject = useMemo(
    () => (activeChat ? projects.find((p) => p.id === activeChat.project_id) ?? null : null),
    [projects, activeChat],
  );

  const activeCache = activeChatId ? eventCaches[activeChatId] : undefined;

  const timeline = useMemo(() => {
    if (!activeChatId) {
      return buildTimeline([], new Map(), []);
    }
    return buildTimeline(
      activeCache?.events ?? [],
      streamingByChat[activeChatId] ?? new Map(),
      optimisticByChat[activeChatId] ?? [],
    );
  }, [activeChatId, activeCache?.events, streamingByChat, optimisticByChat]);

  // Count distinct changed files in current chat for subtle header button badge.
  const changedFilesCount = useMemo(() => {
    const paths = new Set<string>();
    for (const item of timeline.items) {
      if (item.kind === "turn") {
        for (const f of item.files) paths.add(f.path);
        for (const p of item.finished?.files ?? []) paths.add(p);
      }
    }
    return paths.size;
  }, [timeline.items]);

  // Load diffs when Changes panel is opened.
  const openChanges = useCallback(
    (turnId?: string) => {
      if (!activeChatId) return;
      setChangesOpen(true);
      setChangesLoading(true);
      setChangesError(null);
      setUndoConflicts(null);
      void api
        .getChanges(activeChatId, turnId)
        .then((res) => setChangesData(res))
        .catch((err) =>
          setChangesError(err instanceof Error ? err.message : "Не удалось загрузить изменения"),
        )
        .finally(() => setChangesLoading(false));
    },
    [activeChatId],
  );

  const handleUndo = useCallback(
    async (turnId: string, skipConflicts: boolean) => {
      if (!activeChatId) return;
      setUndoing(true);
      setChangesError(null);
      try {
        await api.undoTurn(activeChatId, turnId, skipConflicts);
        openChanges(turnId);
      } catch (err) {
        const files = err instanceof ApiError && err.code === "edited_since" ? err.details?.files : null;
        if (Array.isArray(files)) setUndoConflicts(files as string[]);
        else setChangesError(err instanceof Error ? err.message : "Не удалось отменить изменения");
      } finally {
        setUndoing(false);
      }
    },
    [activeChatId, openChanges],
  );

  const toggleTheme = useCallback(async () => {
    const nextTheme: ThemeMode = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    setSettings((prev) => ({ ...prev, theme: nextTheme }));
    try {
      const updated = await api.patchSettings({ theme: nextTheme });
      setSettings(updated);
    } catch {
      // Keep local choice even if temporarily offline.
    }
  }, [settings.theme]);

  // Global keyboard shortcuts (keyboard-only accessibility).
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (changesOpen) setChangesOpen(false);
        else if (sidebarOpen) setSidebarOpen(false);
      } else if (e.altKey && (e.key === "d" || e.key === "D" || e.key === "в" || e.key === "В")) {
        e.preventDefault();
        if (changesOpen) setChangesOpen(false);
        else openChanges();
      } else if (e.altKey && (e.key === "t" || e.key === "T" || e.key === "е" || e.key === "Е")) {
        e.preventDefault();
        void toggleTheme();
      } else if (e.altKey && (e.key === "s" || e.key === "S" || e.key === "ы" || e.key === "Ы")) {
        e.preventDefault();
        setSidebarOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [changesOpen, sidebarOpen, openChanges, toggleTheme]);

  const handleLoadOlder = useCallback(() => {
    if (!activeChatId || loadingOlder) return;
    const cache = eventCaches[activeChatId];
    if (!cache || !cache.hasMore) return;
    const oldestSeq = cache.events.find((e) => e.seq !== null)?.seq;
    if (oldestSeq === null || oldestSeq === undefined) return;

    setLoadingOlder(true);
    void api
      .getEvents(activeChatId, { before: oldestSeq, limit: 100 })
      .then((res) => {
        setEventCaches((prev) => {
          const cur = prev[activeChatId];
          if (!cur) return prev;
          return {
            ...prev,
            [activeChatId]: {
              events: mergeEventsAscending(res.events, cur.events),
              hasMore: res.has_more,
              loaded: true,
            },
          };
        });
      })
      .finally(() => setLoadingOlder(false));
  }, [activeChatId, eventCaches, loadingOlder]);

  const handleCreateChat = useCallback(
    async (projectId: string) => {
      const defaultAgent = agents.find((a) => a.installed && a.signed_in)?.id ?? agents[0]?.id ?? "claude";
      const chat = await api.createChat(projectId, defaultAgent);
      setChats((prev) => (prev.some((c) => c.id === chat.id) ? prev : [chat, ...prev]));
      setEventCaches((prev) => ({
        ...prev,
        [chat.id]: { events: [], hasMore: false, loaded: true },
      }));
      setActiveChatId(chat.id);
      setChangesOpen(false);
    },
    [agents],
  );

  const handleAddProject = useCallback(async (path: string) => {
    const project = await api.createProject(path);
    setProjects((prev) => (prev.some((p) => p.id === project.id) ? prev : [...prev, project]));
  }, []);

  const handleTrustProject = useCallback(async () => {
    if (!activeProject) return;
    const updated = await api.trustProject(activeProject.id);
    setProjects((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
  }, [activeProject]);

  const handleSend = useCallback(
    async (text: string, mode: MessageMode): Promise<"sent" | "asking" | "refused"> => {
      if (!activeChat) return "refused";
      setComposerError(null);
      setCannotSteer(null);

      const clientId = makeClientId();
      const opt: OptimisticMessage = {
        clientId,
        text,
        mode,
        at: new Date().toISOString(),
      };
      setOptimisticByChat((prev) => ({
        ...prev,
        [activeChat.id]: [...(prev[activeChat.id] ?? []), opt],
      }));

      try {
        await api.sendMessage(activeChat.id, { client_id: clientId, text, mode });
        return "sent";
      } catch (err) {
        if (
          err instanceof ApiError &&
          (err.code.toLowerCase() === "cannot_steer" || err.code.toLowerCase() === "cannotsteer")
        ) {
          // Never silently pick queue or stop — show the two explicit buttons to the user!
          setOptimisticByChat((prev) => ({
            ...prev,
            [activeChat.id]: (prev[activeChat.id] ?? []).filter((m) => m.clientId !== clientId),
          }));
          const title = agents.find((a) => a.id === activeChat.agent)?.title ?? activeChat.agent;
          setCannotSteer({ text, agentTitle: title });
          return "asking";
        }

        const reason = err instanceof Error ? err.message : "Не удалось отправить сообщение";
        setOptimisticByChat((prev) => ({
          ...prev,
          [activeChat.id]: (prev[activeChat.id] ?? []).filter((m) => m.clientId !== clientId),
        }));
        setComposerError(reason);
        return "refused";
      }
    },
    [activeChat, agents],
  );

  const handleResolveCannotSteer = useCallback(
    async (choice: "queue" | "stop_and_say" | "cancel") => {
      if (!activeChat || !cannotSteer) return;
      const savedText = cannotSteer.text;
      if (choice === "cancel") {
        setCannotSteer(null);
        return;
      }
      setComposerError(null);
      try {
        if (choice === "queue") {
          setCannotSteer(null);
          await handleSend(savedText, "queue");
        } else {
          await api.stopChat(activeChat.id);
          setCannotSteer(null);
          await handleSend(savedText, "now");
        }
      } catch (err) {
        setComposerError(err instanceof Error ? err.message : "Не удалось выполнить действие");
      }
    },
    [activeChat, cannotSteer, handleSend],
  );

  const handleStop = useCallback(async () => {
    if (!activeChat) return;
    setComposerError(null);
    try {
      await api.stopChat(activeChat.id);
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "Не удалось остановить агента");
    }
  }, [activeChat]);

  const handleContinueQueue = useCallback(async () => {
    if (!activeChat) return;
    setComposerError(null);
    try {
      await api.continueChat(activeChat.id);
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "Не удалось продолжить очередь");
    }
  }, [activeChat]);

  const handleRemoveQueued = useCallback(
    async (messageId: string) => {
      if (!activeChat) return;
      await api.deleteQueuedMessage(activeChat.id, messageId);
    },
    [activeChat],
  );

  const handleAnswerPermission = useCallback(
    async (permissionId: string, answer: PermissionAnswer, note?: string) => {
      await api.answerPermission(permissionId, answer, note);
    },
    [],
  );

  const handleUpdateAutoContinue = useCallback(
    async (config: AutoContinue) => {
      if (!activeChat) return;
      const updated = await api.setAutoContinue(activeChat.id, config);
      setChats((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    },
    [activeChat],
  );

  const openHandoff = useCallback(
    (to: string) => {
      if (!activeChat) return;
      setHandoff({ to, card: null, error: null });
      api
        .getHandoff(activeChat.id, to)
        .then((card) => setHandoff((cur) => (cur?.to === to ? { to, card, error: null } : cur)))
        .catch((err: unknown) =>
          setHandoff((cur) =>
            cur?.to === to
              ? { to, card: null, error: err instanceof Error ? err.message : "Карточка не собралась" }
              : cur,
          ),
        );
    },
    [activeChat],
  );

  const handleSwitch = useCallback(
    async (card: HandoffCard) => {
      if (!activeChat || !handoff) return;
      setSwitching(true);
      try {
        const updated = await api.switchAgent(activeChat.id, handoff.to, card);
        setChats((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
        setHandoff(null);
      } catch (err) {
        setHandoff({ ...handoff, card, error: err instanceof Error ? err.message : "Не удалось сменить агента" });
      } finally {
        setSwitching(false);
      }
    },
    [activeChat, handoff],
  );

  const handleDeleteChat = useCallback(async (chatId: string) => {
    setComposerError(null);
    try {
      const updated = await api.deleteChat(chatId);
      setChats((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "Не удалось удалить чат");
    }
  }, []);

  const handleRestoreChat = useCallback(async (chatId: string) => {
    const updated = await api.restoreChat(chatId);
    setChats((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    setActiveChatId(chatId);
  }, []);

  const handleChangeAgent = useCallback(
    async (nextAgentId: string) => {
      if (!activeChat || nextAgentId === activeChat.agent) return;
      setComposerError(null);
      if (timeline.hasMessages) {
        openHandoff(nextAgentId);
        return;
      }
      try {
        const updated = await api.patchChat(activeChat.id, { agent: nextAgentId });
        setChats((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
      } catch (err) {
        if (err instanceof ApiError && err.code === "use_switch") {
          openHandoff(nextAgentId);
        } else {
          setComposerError(err instanceof Error ? err.message : "Не удалось сменить агента");
        }
      }
    },
    [activeChat, timeline.hasMessages, openHandoff],
  );

  if (bootError) {
    return (
      <main className="center-screen">
        <h1>{ru.appName}</h1>
        <p>{bootError}</p>
        <button type="button" className="btn btn-primary" onClick={() => void boot()}>
          {ru.retry}
        </button>
      </main>
    );
  }

  if (!ready) {
    return (
      <main className="center-screen">
        <p>{ru.loading}</p>
      </main>
    );
  }

  const missing = missingCodes(agents);
  const nobody = agents.length > 0 && !agents.some((a) => a.installed && a.signed_in);

  const waitingForChat =
    activeChat?.state === "waiting" && activeChat.waits_for
      ? chats.find((c) => c.id === activeChat.waits_for) ?? null
      : null;

  return (
    <div className="shell">
      <Sidebar
        open={sidebarOpen}
        projects={projects}
        chats={chats}
        agents={agents}
        activeChatId={activeChat?.id ?? null}
        onClose={() => setSidebarOpen(false)}
        onSelectChat={(id) => {
          setActiveChatId(id);
          setChangesOpen(false);
        }}
        onCreateChat={handleCreateChat}
        onAddProject={handleAddProject}
        onDeleteChat={handleDeleteChat}
        onRestoreChat={handleRestoreChat}
        missingCount={missing.length}
        onShowMissing={() => setMissingOpen(true)}
      />

      <main className="main">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="btn btn-ghost btn-icon mobile-menu-btn"
              aria-label={ru.sidebar.openMenu}
              onClick={() => setSidebarOpen(true)}
            >
              <IconMenu />
            </button>
            <h1 className="topbar-title">{activeChat ? activeChat.title || ru.chat.untitled : ru.appName}</h1>
            {activeProject && (
              <span className="topbar-project" title={activeProject.path}>
                {activeProject.name}
              </span>
            )}
          </div>

          <div className="topbar-right">
            {activeChat && (
              <button
                type="button"
                className="btn btn-sm"
                aria-pressed={changesOpen}
                title="Alt+D"
                onClick={() => (changesOpen ? setChangesOpen(false) : openChanges())}
              >
                <IconDiff size={14} />
                {ru.chat.changesButton(changedFilesCount)}
              </button>
            )}
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label={
                settings.theme === "dark" ? ru.theme.switchToLight : ru.theme.switchToDark
              }
              title={
                settings.theme === "dark"
                  ? `${ru.theme.switchToLight} (Alt+T)`
                  : `${ru.theme.switchToDark} (Alt+T)`
              }
              onClick={() => void toggleTheme()}
            >
              {settings.theme === "dark" ? <IconSun /> : <IconMoon />}
            </button>
          </div>
        </header>

        <LimitsBar agents={agents} />

        {streamStatus === "disconnected" && (
          <div className="banner banner-warn" role="status" data-banner="disconnected">
            <span className="banner-text">
              {ru.connection.disconnected(streamAttempt)} {ru.connection.reconnectedHint}
            </span>
          </div>
        )}

        {billingKeys.length > 0 && (
          <div className="banner banner-warn" role="status" data-banner="billing">
            <span className="banner-text">{ru.billing.banner(billingKeys)}</span>
            <button type="button" className="btn btn-sm" onClick={() => setBillingKeys([])}>
              {ru.close}
            </button>
          </div>
        )}

        {activeProject && !activeProject.trusted && (
          <div className="banner banner-warn" role="status" data-banner="untrusted">
            <span className="banner-text">{ru.trust.banner}</span>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => void handleTrustProject()}
            >
              {ru.trust.action}
            </button>
          </div>
        )}

        {waitingForChat && (
          <div className="banner banner-info" role="status" data-banner="folder-lock">
            <span className="banner-text">{ru.chat.waitsFor(waitingForChat.title)}</span>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setActiveChatId(waitingForChat.id)}
            >
              {ru.chat.goToChat}
            </button>
          </div>
        )}

        {missingOpen || nobody ? (
          <Missing
            codes={missing}
            onChecked={handleCheckAgents}
            onClose={nobody ? null : () => setMissingOpen(false)}
          />
        ) : activeChat ? (
          <>
            <MessageList
              chatId={activeChat.id}
              items={timeline.items}
              agents={agents}
              autoContinue={activeChat.auto_continue}
              hasMore={activeCache?.hasMore ?? false}
              loadingOlder={loadingOlder}
              onLoadOlder={handleLoadOlder}
              onRemoveQueued={handleRemoveQueued}
              onAnswerPermission={handleAnswerPermission}
              onOpenChanges={openChanges}
              onUpdateAutoContinue={handleUpdateAutoContinue}
              onRequestSwitchAgent={openHandoff}
            />

            <Composer
              chatId={activeChat.id}
              chatState={activeChat.state}
              currentAgentId={activeChat.agent}
              agents={agents}
              hasMessages={timeline.hasMessages}
              queuedCount={timeline.queuedMessages.length}
              cannotSteer={cannotSteer}
              error={composerError}
              autoContinue={activeChat.auto_continue}
              onUpdateAutoContinue={handleUpdateAutoContinue}
              onSend={handleSend}
              onStop={handleStop}
              onContinueQueue={handleContinueQueue}
              onChangeAgent={handleChangeAgent}
              onResolveCannotSteer={handleResolveCannotSteer}
            />
          </>
        ) : (
          <div className="center-screen">
            <p>{ru.chat.selectOrCreate}</p>
          </div>
        )}
      </main>

      {handoff && activeChat && (
        <HandoffDialog
          fromTitle={agents.find((a) => a.id === activeChat.agent)?.title ?? activeChat.agent}
          toTitle={agents.find((a) => a.id === handoff.to)?.title ?? handoff.to}
          card={handoff.card}
          error={handoff.error}
          busy={switching}
          onCancel={() => setHandoff(null)}
          onConfirm={(card) => void handleSwitch(card)}
        />
      )}

      <ChangesPanel
        open={changesOpen}
        loading={changesLoading}
        error={changesError}
        changes={changesData}
        conflicts={undoConflicts}
        undoing={undoing}
        onUndo={(turnId, skip) => void handleUndo(turnId, skip)}
        onKeep={() => setUndoConflicts(null)}
        onClose={() => setChangesOpen(false)}
      />
    </div>
  );
}
