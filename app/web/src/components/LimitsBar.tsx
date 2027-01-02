import { memo } from "react";
import type { Agent, LimitWindow } from "../api/types";
import { ru } from "../i18n/ru";

interface LimitsBarProps {
  agents: readonly Agent[];
}

function formatWindowPill(win: LimitWindow) {
  const key = `${win.group_id}:${win.window}`;
  const groupPrefix = win.group_id !== "default" && win.group ? `${win.group} · ` : "";
  const winLabel = ru.limits.windowName(win.window);
  const reset = ru.limits.resetsAt(win.resets_at);

  if (win.used === null) {
    return (
      <span key={key} className="limit-pill nodata" title={reset || undefined}>
        <span>
          {groupPrefix}
          {winLabel}: {ru.limits.noData}
        </span>
      </span>
    );
  }

  const pct = Math.round(Math.max(0, Math.min(1, win.used)) * 100);
  const tone = pct >= 100 ? "full" : pct >= 80 ? "high" : "";

  return (
    <span key={key} className={`limit-pill ${tone}`} title={reset ? `Сброс через ${reset}` : undefined}>
      <span>
        {groupPrefix}
        {winLabel} {pct}%
      </span>
      {reset && <span className="limit-reset">· {reset}</span>}
    </span>
  );
}

/** Subtle non-intrusive limits strip: 5h, 7d, reset time, and honest "нет данных" instead of 0. */
export const LimitsBar = memo(function LimitsBar({ agents }: LimitsBarProps) {
  if (agents.length === 0) return null;

  return (
    <section className="limits-strip" aria-label={ru.limits.title}>
      {agents.map((agent) => (
        <div key={agent.id} className="limit-agent">
          <span className="limit-agent-name">{agent.title}</span>
          {agent.limits === null || agent.limits.length === 0 ? (
            <span className="limit-pill nodata">{ru.limits.noData}</span>
          ) : (
            agent.limits.map(formatWindowPill)
          )}
        </div>
      ))}
    </section>
  );
});
