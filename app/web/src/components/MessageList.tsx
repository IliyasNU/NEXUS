import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { TimelineItem } from "../api/journal";
import type { Agent, AutoContinue, PermissionAnswer } from "../api/types";
import { ru } from "../i18n/ru";
import { TurnBlock } from "./TurnBlock";
import { UserMessageRow } from "./UserMessageRow";

interface MessageListProps {
  chatId: string;
  items: readonly TimelineItem[];
  agents: readonly Agent[];
  autoContinue: AutoContinue;
  hasMore: boolean;
  loadingOlder: boolean;
  onLoadOlder: () => void;
  onRemoveQueued: (messageId: string) => Promise<void>;
  onAnswerPermission: (permissionId: string, answer: PermissionAnswer, note?: string) => Promise<void>;
  onOpenChanges: (turnId?: string) => void;
  onUpdateAutoContinue: (config: AutoContinue) => Promise<void>;
  onRequestSwitchAgent: (toAgentId: string) => void;
}

/** Max DOM items mounted at once so 5,000+ message chats stay fast and low-memory (W3, W4). */
const DOM_WINDOW_SIZE = 120;
const DOM_STEP = 80;

export const MessageList = memo(function MessageList({
  chatId,
  items,
  agents,
  autoContinue,
  hasMore,
  loadingOlder,
  onLoadOlder,
  onRemoveQueued,
  onAnswerPermission,
  onOpenChanges,
  onUpdateAutoContinue,
  onRequestSwitchAgent,
}: MessageListProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const [windowCount, setWindowCount] = useState(DOM_WINDOW_SIZE);

  // Reset scroll stickiness & DOM window when switching chats.
  useEffect(() => {
    stickToBottomRef.current = true;
    setWindowCount(DOM_WINDOW_SIZE);
  }, [chatId]);

  const total = items.length;
  const hiddenAbove = Math.max(0, total - windowCount);
  const visibleItems = hiddenAbove > 0 ? items.slice(hiddenAbove) : items;

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = distanceFromBottom < 96;

    // Expand DOM slice smoothly when user scrolls near the top of loaded items.
    if (el.scrollTop < 120 && hiddenAbove > 0) {
      setWindowCount((prev) => Math.min(total, prev + DOM_STEP));
    }
  };

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [chatId, total, items]);

  const agentTitle = (id: string) => agents.find((a) => a.id === id)?.title ?? id;

  return (
    <div
      ref={scrollRef}
      className="messages-scroll"
      onScroll={onScroll}
      role="log"
      aria-live="polite"
      aria-label="История разговора"
    >
      <div className="messages-inner">
        {hasMore && hiddenAbove === 0 && (
          <div className="load-older-wrap">
            <button
              type="button"
              className="btn btn-sm"
              disabled={loadingOlder}
              onClick={onLoadOlder}
            >
              {loadingOlder ? ru.chat.loadingOlder : ru.chat.loadOlder}
            </button>
          </div>
        )}

        {hiddenAbove > 0 && (
          <div className="window-spacer">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setWindowCount((prev) => Math.min(total, prev + DOM_STEP))}
            >
              Показать ещё сообщения выше (скрыто {hiddenAbove})
            </button>
          </div>
        )}

        {items.length === 0 && (
          <div className="empty-chat">
            <h2>{ru.chat.emptyTitle}</h2>
            <p>{ru.chat.emptyHint}</p>
          </div>
        )}

        {visibleItems.map((item) => {
          switch (item.kind) {
            case "user_message":
              return (
                <UserMessageRow
                  key={item.id}
                  item={item}
                  onRemoveQueued={onRemoveQueued}
                />
              );

            case "turn":
              return (
                <TurnBlock
                  key={item.id}
                  turn={item}
                  agents={agents}
                  autoContinue={autoContinue}
                  onRemoveQueued={onRemoveQueued}
                  onAnswerPermission={onAnswerPermission}
                  onOpenChanges={onOpenChanges}
                  onUpdateAutoContinue={onUpdateAutoContinue}
                  onRequestSwitchAgent={onRequestSwitchAgent}
                />
              );

            case "notice":
              return (
                <div key={item.id} className={`notice-card ${item.level}`} role="status">
                  <span>{item.text}</span>
                </div>
              );

            case "agent_switched":
              return (
                <div key={item.id} className="system-event-card">
                  <strong>{ru.chat.switchedText(agentTitle(item.from), agentTitle(item.to), item.by)}</strong>
                  {item.notTransferred.length > 0 && (
                    <div>Не перенесено: {item.notTransferred.join(", ")}</div>
                  )}
                </div>
              );

            case "undo_done":
              return (
                <div key={item.id} className="system-event-card">
                  {ru.chat.undoDone(item.files.length, item.skipped.length)}
                </div>
              );

            case "unknown":
              return (
                <details key={item.id} className="unknown-card">
                  <summary>
                    {ru.chat.unknownEvent(item.eventType)} — {ru.chat.unknownEventHint}
                  </summary>
                  <pre>{JSON.stringify(item.data, null, 2)}</pre>
                </details>
              );
          }
        })}
      </div>
    </div>
  );
});
