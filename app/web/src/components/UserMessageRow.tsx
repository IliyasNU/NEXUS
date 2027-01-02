import { useState } from "react";
import type { UserMessageItem } from "../api/journal";
import { formatTime, ru } from "../i18n/ru";
import { IconClose } from "./Icons";

export function UserMessageRow({
  item,
  onRemoveQueued,
}: {
  item: UserMessageItem;
  onRemoveQueued: (messageId: string) => Promise<void>;
}) {
  const [removing, setRemoving] = useState(false);

  const handleRemove = async () => {
    if (!item.messageId || removing) return;
    setRemoving(true);
    try {
      await onRemoveQueued(item.messageId);
    } finally {
      setRemoving(false);
    }
  };

  return (
    <div className="user-msg-row" data-message-id={item.messageId ?? item.clientId} data-state={item.state}>
      <div className={`user-bubble ${item.state}`}>
        <span className="sr-only">{ru.chat.you}: </span>
        {item.text}
      </div>
      <div className="user-meta">
        <span className={`msg-status-pill ${item.state}`}>
          {ru.messageState[item.state]}
          {item.how && item.how !== "next_turn" ? ` · ${ru.messageHow[item.how]}` : ""}
          {item.reason ? ` — ${item.reason}` : ""}
        </span>
        {item.state === "queued" && item.messageId && (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            aria-label={ru.composer.removeFromQueue}
            title={ru.composer.removeFromQueue}
            disabled={removing}
            onClick={() => void handleRemove()}
          >
            <IconClose size={12} />
            Убрать
          </button>
        )}
        <span>{formatTime(item.at)}</span>
      </div>
    </div>
  );
}
