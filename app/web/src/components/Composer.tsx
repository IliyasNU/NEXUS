import { memo, useEffect, useRef, useState } from "react";
import type { Agent, ChatState, MessageMode, AutoContinue } from "../api/types";
import { ru } from "../i18n/ru";
import { IconSend, IconStop } from "./Icons";

export interface CannotSteerPending {
  text: string;
  agentTitle: string;
}

interface ComposerProps {
  chatId: string;
  chatState: ChatState;
  currentAgentId: string;
  agents: readonly Agent[];
  hasMessages: boolean;
  queuedCount: number;
  cannotSteer: CannotSteerPending | null;
  error: string | null;
  autoContinue: AutoContinue;
  onUpdateAutoContinue: (config: AutoContinue) => Promise<void>;
  onSend: (text: string, mode: MessageMode) => Promise<"sent" | "asking" | "refused">;
  onStop: () => Promise<void>;
  onContinueQueue: () => Promise<void>;
  onChangeAgent: (agentId: string) => Promise<void>;
  onResolveCannotSteer: (choice: "queue" | "stop_and_say" | "cancel") => Promise<void>;
}

/** Per-chat unsent drafts held in memory so switching chats never drops typed text. */
const draftMap = new Map<string, string>();

/**
 * Bottom composer: textarea is NEVER disabled (requirement Р1).
 * Isolated with React.memo + local text state so typing causes zero MessageList re-renders (W3).
 */
export const Composer = memo(function Composer({
  chatId,
  chatState,
  currentAgentId,
  agents,
  hasMessages,
  queuedCount,
  cannotSteer,
  error,
  autoContinue,
  onUpdateAutoContinue,
  onSend,
  onStop,
  onContinueQueue,
  onChangeAgent,
  onResolveCannotSteer,
}: ComposerProps) {
  const [text, setText] = useState(() => draftMap.get(chatId) ?? "");
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [resolvingSteer, setResolvingSteer] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    setText(draftMap.get(chatId) ?? "");
  }, [chatId]);

  const updateText = (val: string) => {
    draftMap.set(chatId, val);
    setText(val);
    const el = textareaRef.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
    }
  };

  const handleSend = async (mode: MessageMode) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    setSending(true);
    const snapshot = text;
    updateText("");
    try {
      // Not taken: the words go back into the field, unless the question "queue or stop" holds them.
      if ((await onSend(snapshot, mode)) === "refused" && !(draftMap.get(chatId) ?? "")) updateText(snapshot);
    } finally {
      setSending(false);
      textareaRef.current?.focus();
    }
  };

  const handleStop = async () => {
    if (stopping) return;
    setStopping(true);
    try {
      await onStop();
    } finally {
      setStopping(false);
    }
  };

  const handleCannotSteer = async (choice: "queue" | "stop_and_say" | "cancel") => {
    if (resolvingSteer) return;
    const savedText = cannotSteer?.text ?? "";
    setResolvingSteer(true);
    try {
      await onResolveCannotSteer(choice);
      if (choice === "cancel" && savedText) {
        updateText(savedText);
        textareaRef.current?.focus();
      }
    } finally {
      setResolvingSteer(false);
    }
  };

  const isWorking = chatState === "working" || chatState === "asking" || chatState === "waiting";
  const other = agents.find((a) => a.id !== currentAgentId && a.installed && a.signed_in);
  const hasText = text.trim().length > 0;

  return (
    <div className="composer-wrap">
      <div className="composer-inner">
        {cannotSteer && (
          <section className="cannot-steer-bar" role="alertdialog" aria-label="Агент не принимает сообщения на ходу">
            <div>{ru.composer.cannotSteerTitle(cannotSteer.agentTitle)}</div>
            <div className="cannot-steer-quote">{cannotSteer.text}</div>
            <div className="cannot-steer-actions">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={resolvingSteer}
                onClick={() => void handleCannotSteer("queue")}
              >
                {ru.composer.cannotSteerQueue}
              </button>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                disabled={resolvingSteer}
                onClick={() => void handleCannotSteer("stop_and_say")}
              >
                {ru.composer.cannotSteerStopAndSay}
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={resolvingSteer}
                onClick={() => void handleCannotSteer("cancel")}
              >
                {ru.cancel}
              </button>
            </div>
          </section>
        )}

        {queuedCount > 0 && (
          <div className="queue-bar">
            <span>{ru.composer.queuedBanner(queuedCount)}</span>
            {!isWorking && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => void onContinueQueue()}
              >
                {ru.chat.continueQueue(queuedCount)}
              </button>
            )}
          </div>
        )}

        {error && (
          <div className="composer-error" role="alert">
            {error}
          </div>
        )}

        <div className="composer-box">
          <textarea
            ref={textareaRef}
            className="composer-textarea"
            rows={2}
            aria-label={ru.composer.label}
            placeholder={ru.composer.placeholder}
            value={text}
            onChange={(e) => updateText(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                void handleSend("queue");
              } else if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleSend("now");
              } else if (e.key === "Escape" && cannotSteer) {
                e.preventDefault();
                void handleCannotSteer("cancel");
              }
            }}
          />

          <div className="composer-bar">
            <div className="composer-left">
              <label className="sr-only" htmlFor="agent-select">
                {ru.composer.agentLabel}
              </label>
              <select
                id="agent-select"
                className="select"
                aria-label={ru.composer.agentLabel}
                value={currentAgentId}
                title={hasMessages ? ru.chat.switchAgentHint : undefined}
                onChange={(e) => void onChangeAgent(e.target.value)}
              >
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.title}
                    {!a.installed ? " (не установлен)" : !a.signed_in ? " (нет входа)" : ""}
                  </option>
                ))}
              </select>
              {other && (
                <label className="toggle-row auto-toggle" title={ru.limits.autoHint(other.title, autoContinue.share)}>
                  <input
                    type="checkbox"
                    checked={autoContinue.on}
                    onChange={(e) => void onUpdateAutoContinue({ ...autoContinue, on: e.target.checked })}
                  />
                  <span>{ru.limits.autoShort}</span>
                </label>
              )}
            </div>

            <div className="composer-right">
              <button
                type="button"
                className="btn btn-sm"
                disabled={!hasText || sending}
                onClick={() => void handleSend("queue")}
                title="Ctrl+Enter"
              >
                {ru.composer.queue}
              </button>

              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={!hasText || sending}
                onClick={() => void handleSend("now")}
                title="Enter"
              >
                <IconSend size={13} />
                {ru.composer.sayNow}
              </button>

              <button
                type="button"
                className={isWorking ? "btn btn-danger btn-sm" : "btn btn-sm"}
                disabled={!isWorking || stopping}
                onClick={() => void handleStop()}
                aria-label={ru.composer.stop}
              >
                <IconStop size={11} />
                {ru.composer.stop}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
});
