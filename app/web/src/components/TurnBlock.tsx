import { memo, useState } from "react";
import type { ToolStep, TurnItem } from "../api/journal";
import type { Agent, AutoContinue, PermissionAnswer } from "../api/types";
import { formatTime, ru } from "../i18n/ru";
import { Markdown } from "./Markdown";
import { PermissionCard } from "./PermissionCard";
import { UserMessageRow } from "./UserMessageRow";

interface TurnBlockProps {
  turn: TurnItem;
  agents: readonly Agent[];
  autoContinue: AutoContinue;
  onRemoveQueued: (messageId: string) => Promise<void>;
  onAnswerPermission: (permissionId: string, answer: PermissionAnswer, note?: string) => Promise<void>;
  onOpenChanges: (turnId?: string) => void;
  onUpdateAutoContinue: (config: AutoContinue) => Promise<void>;
  onRequestSwitchAgent: (toAgentId: string) => void;
}

/** What the agent did between two things it said. One step is shown by its name, several are folded. */
function Steps({ tools, running }: { tools: readonly ToolStep[]; running: boolean }) {
  const last = tools[tools.length - 1];
  return (
    <details className="steps-box">
      <summary>
        {tools.length === 1 || running ? last?.title : ru.chat.stepsSummary(tools.length, false)}
        {tools.some((t) => t.finished && !t.ok) && <span className="step-fail"> · {ru.chat.stepFailed}</span>}
      </summary>
      <div className="steps-list">
        {tools.map((step) => (
          <div key={step.toolId} className="step-row">
            <div className="step-top">
              <span className="step-kind">{ru.toolKind[step.kind]}</span>
              <span>{step.title}</span>
              {step.finished && (
                <span className={step.ok ? "step-ok" : "step-fail"}>
                  {step.ok ? "готово" : step.exitCode != null ? `код ${step.exitCode}` : "ошибка"}
                </span>
              )}
            </div>
            {step.command && <code className="step-cmd">{step.command}</code>}
            {step.output && <pre className="step-out">{step.output}</pre>}
          </div>
        ))}
      </div>
    </details>
  );
}

export const TurnBlock = memo(function TurnBlock({
  turn,
  agents,
  autoContinue,
  onRemoveQueued,
  onAnswerPermission,
  onOpenChanges,
  onUpdateAutoContinue,
  onRequestSwitchAgent,
}: TurnBlockProps) {
  const [waitedNotice, setWaitedNotice] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);

  const agentObj = agents.find((a) => a.id === turn.agent);
  const agentTitle = agentObj?.title ?? (turn.agent || "Агент");
  const isRunning = !turn.finished;
  const lastText = turn.blocks[turn.blocks.length - 1]?.text;

  const otherAgent = agents.find((a) => a.id !== turn.agent && a.installed);
  const otherHasNoLimits = otherAgent ? otherAgent.limits === null || otherAgent.limits.length === 0 : false;

  const toggleAutoContinue = async (on: boolean) => {
    setAutoBusy(true);
    try {
      await onUpdateAutoContinue({ on, share: autoContinue.share || 0.5 });
    } finally {
      setAutoBusy(false);
    }
  };

  const changeAutoShare = async (share: number) => {
    setAutoBusy(true);
    try {
      await onUpdateAutoContinue({ on: autoContinue.on, share });
    } finally {
      setAutoBusy(false);
    }
  };

  return (
    <article className="turn-card" data-turn-id={turn.turnId}>
      <header className="turn-head">
        <span className="turn-agent">{agentTitle}</span>
        {turn.model && <span className="turn-model">{turn.model}</span>}
        <span className="turn-time">{formatTime(turn.startedAt)}</span>
      </header>

      {turn.plan.length > 0 && (
        <details className="plan-box">
          <summary>
            {ru.chat.planSummary(
              turn.plan.filter((p) => p.state === "done").length,
              turn.plan.length,
            )}
          </summary>
          <ul className="plan-list">
            {turn.plan.map((item, idx) => (
              <li key={idx} className={`plan-item ${item.state}`}>
                {item.state === "done" ? "✓ " : item.state === "active" ? "→ " : "· "}
                {item.text}
              </li>
            ))}
          </ul>
        </details>
      )}

      {turn.parts.map((part, index) => {
        switch (part.kind) {
          case "text":
            return <Markdown key={part.id} text={part.block.text} />;
          case "message":
            return <UserMessageRow key={part.id} item={part.message} onRemoveQueued={onRemoveQueued} />;
          case "permission":
            return (
              <PermissionCard
                key={part.id}
                permission={part.permission}
                agentTitle={agents.find((a) => a.id === part.permission.agent)?.title ?? agentTitle}
                onAnswer={onAnswerPermission}
              />
            );
          case "tools":
            return <Steps key={part.id} tools={part.tools} running={isRunning && index === turn.parts.length - 1} />;
        }
      })}

      {turn.files.length > 0 && (
        <div className="file-edits-row" aria-label={ru.chat.filesEdited(turn.files.length)}>
          {turn.files.map((f) => (
            <button
              key={f.path}
              type="button"
              className="file-chip"
              onClick={() => onOpenChanges(turn.turnId)}
              title={f.path}
            >
              <span className="mono">{f.path}</span>
              {f.added > 0 && <span className="diff-add">+{f.added}</span>}
              {f.deleted > 0 && <span className="diff-del">-{f.deleted}</span>}
            </button>
          ))}
        </div>
      )}

      {turn.limitReached && (
        <section className="limit-card" aria-label={ru.limits.reachedTitle(agentTitle)}>
          <div className="limit-card-head">
            <span className="limit-card-title">{ru.limits.reachedTitle(agentTitle)}</span>
            {turn.limitReached.resetsAt && (
              <span className="turn-time">сброс через {ru.limits.resetsAt(turn.limitReached.resetsAt)}</span>
            )}
          </div>
          <p>{ru.limits.reachedHint}</p>
          <div className="perm-actions">
            {otherAgent && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={isRunning}
                onClick={() => onRequestSwitchAgent(otherAgent.id)}
              >
                {ru.limits.continueWith(otherAgent.title)}
              </button>
            )}
            <button
              type="button"
              className="btn"
              onClick={() => setWaitedNotice(true)}
            >
              {ru.limits.waitReset}
            </button>
          </div>
          {waitedNotice && (
            <span className="turn-time">
              Задача сохранена. Когда лимит сбросится, нажмите «Продолжить очередь» или отправьте сообщение.
            </span>
          )}
          <div className="limit-auto-box">
            <label className="toggle-row">
              <input
                type="checkbox"
                checked={autoContinue.on}
                disabled={autoBusy}
                onChange={(e) => void toggleAutoContinue(e.target.checked)}
              />
              <span>{ru.limits.autoContinueLabel}</span>
            </label>
            {autoContinue.on && (
              <label className="toggle-row">
                <span>{ru.limits.autoContinueShare(autoContinue.share)}</span>
                <input
                  type="range"
                  min={10}
                  max={90}
                  step={10}
                  value={Math.round(autoContinue.share * 100)}
                  disabled={autoBusy}
                  onChange={(e) => void changeAutoShare(Number(e.target.value) / 100)}
                />
              </label>
            )}
            {autoContinue.on && otherHasNoLimits && (
              <span className="proof-unverified">{ru.limits.autoContinueNoData}</span>
            )}
          </div>
        </section>
      )}

      {turn.unknownEvents.map((u) => (
        <details key={u.id} className="unknown-card">
          <summary>
            {ru.chat.unknownEvent(u.eventType)} — {ru.chat.unknownEventHint}
          </summary>
          <pre>{JSON.stringify(u.data, null, 2)}</pre>
        </details>
      ))}

      {isRunning && (
        <div className="turn-status-line" role="status">
          <span className={`status-spinner ${turn.status ?? "thinking"}`} aria-hidden="true" />
          <span>
            {turn.statusText || (turn.status ? ru.turnStatus[turn.status] : ru.turnStatus.thinking)}
          </span>
        </div>
      )}

      {turn.finished && (
        <footer className="proof-card" aria-label="Итог хода">
          <div className="proof-head">
            <span className={`outcome-badge ${turn.finished.outcome}`}>
              {ru.outcome[turn.finished.outcome]}
            </span>
            {turn.finished.files.length > 0 && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => onOpenChanges(turn.turnId)}
              >
                {ru.proof.openDiff} ({turn.finished.files.length})
              </button>
            )}
          </div>

          {turn.finished.summary && turn.finished.summary !== lastText && <p>{turn.finished.summary}</p>}

          <div className="proof-checks">
            {turn.finished.checks.length > 0 ? (
              turn.finished.checks.map((chk, idx) => (
                <div key={idx} className="check-row">
                  <span className={chk.exit_code === 0 ? "step-ok" : "step-fail"}>
                    {chk.exit_code === 0 ? "✓" : `✗ (${chk.exit_code})`}
                  </span>
                  <code className="mono">{chk.command}</code>
                </div>
              ))
            ) : turn.finished.unverified.length === 0 ? (
              <span className="turn-time">{ru.proof.noChecks}</span>
            ) : null}
          </div>

          {turn.finished.unverified.length > 0 && (
            <div className="proof-unverified">
              {ru.proof.unverified}: {turn.finished.unverified.join("; ")}
            </div>
          )}

          {turn.finished.tokens && (
            <div className="proof-tokens">
              {ru.proof.tokens(turn.finished.tokens.agent, turn.finished.tokens.nexus)}
            </div>
          )}
        </footer>
      )}
    </article>
  );
});
