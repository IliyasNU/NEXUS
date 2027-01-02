import { useState } from "react";
import { isDesktopHost, requestRepair } from "../api/bridge";
import type { Agent, RepairCode } from "../api/types";
import { ru } from "../i18n/ru";

export const REPAIRS: readonly RepairCode[] = ["git", "claude", "claude_login", "codex", "codex_login"];

/** What is missing, in the order in which it makes sense to repair it. */
export function missingCodes(agents: readonly Agent[]): RepairCode[] {
  const codes = new Set(agents.flatMap((a) => a.missing));
  return REPAIRS.filter((code) => codes.has(code));
}

interface MissingProps {
  codes: readonly RepairCode[];
  onChecked: () => Promise<void>;
  onClose: (() => void) | null;
}

/** W5: plain words and a button. What comes from where is said before the click, and nothing happens without one. */
export function Missing({ codes, onChecked, onClose }: MissingProps) {
  const [busy, setBusy] = useState<RepairCode | "check" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const repair = async (code: RepairCode) => {
    setBusy(code);
    setProblem(await requestRepair(code));
    await onChecked().catch(() => undefined);
    setBusy(null);
  };

  const check = async () => {
    setBusy("check");
    setProblem(null);
    await onChecked().catch((err: unknown) => setProblem(err instanceof Error ? err.message : String(err)));
    setBusy(null);
  };

  return (
    <section className="missing" aria-label={ru.missing.title}>
      <h2>{codes.length > 0 ? ru.missing.title : ru.missing.allGood}</h2>
      {codes.map((code) => (
        <article key={code} className="missing-card" data-missing={code}>
          <div>
            <strong>{ru.missing.items[code].title}</strong>
            <p>{ru.missing.items[code].why}</p>
            <p className="turn-time">{ru.missing.items[code].source}</p>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy !== null || !isDesktopHost()}
            onClick={() => void repair(code)}
          >
            {busy === code ? ru.missing.items[code].busy : ru.missing.items[code].action}
          </button>
        </article>
      ))}
      {problem && (
        <div className="composer-error" role="alert">
          {problem}
        </div>
      )}
      <div className="perm-actions">
        <button type="button" className="btn" disabled={busy !== null} onClick={() => void check()}>
          {busy === "check" ? ru.missing.checking : ru.missing.checkAgain}
        </button>
        {onClose && (
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            {ru.close}
          </button>
        )}
      </div>
    </section>
  );
}
