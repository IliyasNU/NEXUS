import { memo } from "react";
import type { ChangesResponse } from "../api/types";
import { ru } from "../i18n/ru";
import { IconClose } from "./Icons";

interface ChangesPanelProps {
  conflicts: readonly string[] | null;
  undoing: boolean;
  onUndo: (turnId: string, skipConflicts: boolean) => void;
  onKeep: () => void;
  open: boolean;
  loading: boolean;
  error: string | null;
  changes: ChangesResponse | null;
  onClose: () => void;
}

/** Right-side changes panel, hidden by default. Renders diffs safely as pure text nodes. */
export const ChangesPanel = memo(function ChangesPanel({
  open,
  loading,
  error,
  changes,
  conflicts,
  undoing,
  onUndo,
  onKeep,
  onClose,
}: ChangesPanelProps) {
  if (!open) return null;

  return (
    <aside className="changes-drawer" aria-label={ru.changes.title}>
      <div className="changes-head">
        <span>{ru.changes.title}</span>
        <button
          type="button"
          className="btn btn-ghost btn-icon"
          aria-label={ru.close}
          onClick={onClose}
        >
          <IconClose />
        </button>
      </div>

      <div className="changes-scroll">
        {loading && <span className="turn-time">Загрузка изменений…</span>}
        {error && <span className="composer-error">{error}</span>}
        {!loading && !error && (!changes || changes.files.length === 0) && (
          <p className="turn-time">{ru.changes.empty}</p>
        )}

        {changes?.turn_id && changes.undo === "possible" && !conflicts && (
          <div className="undo-box">
            <button
              type="button"
              className="btn btn-danger btn-sm"
              disabled={undoing}
              onClick={() => changes.turn_id && onUndo(changes.turn_id, false)}
            >
              {undoing ? ru.changes.undoing : ru.changes.undo}
            </button>
            <span className="turn-time">{ru.changes.hint}</span>
          </div>
        )}
        {changes?.undo === "done" && <p className="turn-time">{ru.changes.undone}</p>}
        {changes?.turn_id && conflicts && (
          <div className="undo-box" role="alertdialog" aria-label={ru.changes.conflictTitle}>
            <strong>{ru.changes.conflictTitle}</strong>
            <ul>
              {conflicts.map((path) => (
                <li key={path} className="mono">
                  {path}
                </li>
              ))}
            </ul>
            <div className="perm-actions">
              <button
                type="button"
                className="btn btn-danger btn-sm"
                disabled={undoing}
                onClick={() => changes.turn_id && onUndo(changes.turn_id, true)}
              >
                {ru.changes.conflictSkip}
              </button>
              <button type="button" className="btn btn-sm" disabled={undoing} onClick={onKeep}>
                {ru.cancel}
              </button>
            </div>
          </div>
        )}

        {changes?.files.map((file) => (
          <article key={file.path} className="diff-card">
            <header className="diff-card-head">
              <span className="diff-path mono" title={file.path}>
                {file.old_path ? `${file.old_path} → ${file.path}` : file.path}
              </span>
              <span>
                <span className="turn-time">{ru.changes.status[file.status]} </span>
                {file.added > 0 && <span className="diff-add">+{file.added} </span>}
                {file.deleted > 0 && <span className="diff-del">-{file.deleted}</span>}
              </span>
            </header>

            {file.binary ? (
              <div className="diff-body">{ru.changes.binary}</div>
            ) : (
              <pre className="diff-body">
                {file.diff.split("\n").map((line, i) => {
                  const cls = line.startsWith("+") && !line.startsWith("+++")
                    ? "diff-line-add"
                    : line.startsWith("-") && !line.startsWith("---")
                      ? "diff-line-del"
                      : line.startsWith("@@")
                        ? "diff-line-hunk"
                        : undefined;
                  return (
                    <div key={i} className={cls}>
                      {line}
                    </div>
                  );
                })}
                {file.cut && <div className="turn-time">{ru.changes.cut}</div>}
              </pre>
            )}
          </article>
        ))}
      </div>
    </aside>
  );
});
