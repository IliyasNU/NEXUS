import { useState } from "react";
import type { PermissionEntry } from "../api/journal";
import type { PermissionAnswer, PermissionRisk } from "../api/types";
import { ru } from "../i18n/ru";
import { IconShield } from "./Icons";

/** The service refuses «всегда» for these (`only_once`), so it is not offered. */
const ONLY_ONCE: ReadonlySet<PermissionRisk> = new Set(["delete", "outside", "install", "money"]);

interface PermissionCardProps {
  permission: PermissionEntry;
  agentTitle: string;
  onAnswer: (permissionId: string, answer: PermissionAnswer, note?: string) => Promise<void>;
}

/** Inline permission card inside the conversation (requirement Б3). */
export function PermissionCard({ permission, agentTitle, onAnswer }: PermissionCardProps) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (permission.answered) {
    const { answer, by } = permission.answered;
    // The service itself only closes a request nobody waits for any more.
    const answerLabel = by === "rule" ? ru.permission.withdrawn : ru.permission.answered[answer];
    return (
      <div className="perm-card resolved" data-permission-id={permission.permissionId} data-state="answered">
        <div className="perm-head">
          <span className="perm-title">
            <IconShield size={14} />
            {permission.command ?? ru.permission.actionName(permission.action)}
          </span>
          <span className="turn-time">
            {answerLabel}
          </span>
        </div>
      </div>
    );
  }

  const submit = async (answer: PermissionAnswer) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onAnswer(permission.permissionId, answer, note);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отправить ответ");
      setBusy(false);
    }
  };

  return (
    <section
      className="perm-card"
      aria-label={ru.permission.title}
      data-permission-id={permission.permissionId}
      data-state="pending"
    >
      <div className="perm-head">
        <span className="perm-title">
          <IconShield />
          {ru.permission.title}
        </span>
        <span className={`risk-badge ${permission.risk}`}>
          {ru.permission.risk[permission.risk]}
        </span>
      </div>

      <div className="perm-grid">
        <span className="perm-label">{ru.permission.who}</span>
        <span>{agentTitle}</span>

        <span className="perm-label">{ru.permission.action}</span>
        <span>{ru.permission.actionName(permission.action)}</span>

        {permission.url && (
          <>
            <span className="perm-label">{ru.permission.url}</span>
            <code className="perm-code">{permission.url}</code>
          </>
        )}

        {permission.command && (
          <>
            <span className="perm-label">{ru.permission.command}</span>
            <code className="perm-code">{permission.command}</code>
          </>
        )}

        {permission.paths.length > 0 && (
          <>
            <span className="perm-label">{ru.permission.paths}</span>
            <code className="perm-code">{permission.paths.join("\n")}</code>
          </>
        )}

        {permission.reason && (
          <>
            <span className="perm-label">{ru.permission.reason}</span>
            <span>{permission.reason}</span>
          </>
        )}
      </div>

      <input
        type="text"
        className="input"
        placeholder={ru.permission.notePlaceholder}
        aria-label={ru.permission.notePlaceholder}
        value={note}
        onChange={(e) => setNote(e.target.value)}
        disabled={busy}
      />

      {error && <div className="composer-error">{error}</div>}

      <div className="perm-actions">
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy}
          onClick={() => void submit("once")}
        >
          {ru.permission.allowOnce}
        </button>
        {!ONLY_ONCE.has(permission.risk) && (
          <button type="button" className="btn" disabled={busy} onClick={() => void submit("project")}>
            {ru.permission.allowProject}
          </button>
        )}
        <button
          type="button"
          className="btn btn-danger"
          disabled={busy}
          onClick={() => void submit("no")}
        >
          {ru.permission.deny}
        </button>
      </div>
    </section>
  );
}
