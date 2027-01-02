import { useEffect, useRef, useState } from "react";
import type { HandoffCard } from "../api/types";
import { ru } from "../i18n/ru";

interface HandoffDialogProps {
  fromTitle: string;
  toTitle: string;
  card: HandoffCard | null;
  error: string | null;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (card: HandoffCard) => void;
}

const lines = (text: string) => text.split("\n").filter((line) => line.trim() !== "");

/** What the next agent gets to know (А4, А5). The user sees it before anything is switched and may correct it. */
export function HandoffDialog({ fromTitle, toTitle, card, error, busy, onCancel, onConfirm }: HandoffDialogProps) {
  const ref = useRef<HTMLDialogElement | null>(null);
  const [goal, setGoal] = useState("");
  const [instructions, setInstructions] = useState("");
  const [nextStep, setNextStep] = useState("");

  useEffect(() => {
    ref.current?.showModal();
  }, []);

  useEffect(() => {
    if (!card) return;
    setGoal(card.goal);
    setInstructions(card.instructions.join("\n"));
    setNextStep(card.next_step);
  }, [card]);

  const facts: [string, string[]][] = card
    ? [
        [ru.handoff.files, card.files],
        [ru.handoff.checks, card.checks],
        [ru.handoff.failed, card.failed_attempts],
        [ru.handoff.plan, card.plan.map((p) => `${ru.handoff.planState[p.state]} ${p.text}`)],
        [ru.handoff.notes, card.agent_notes],
      ]
    : [];

  return (
    <dialog
      ref={ref}
      className="handoff"
      aria-label={ru.handoff.title(toTitle)}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <h2>{ru.handoff.title(toTitle)}</h2>
      <p className="turn-time">{ru.handoff.hint(fromTitle, toTitle)}</p>
      {!card && !error && <p>{ru.handoff.loading}</p>}
      {card && (
        <div className="handoff-body">
          <label>
            {ru.handoff.goal}
            <textarea className="input" rows={3} value={goal} onChange={(e) => setGoal(e.target.value)} />
          </label>
          <label>
            {ru.handoff.instructions}
            <textarea
              className="input"
              rows={3}
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
            />
          </label>
          <label>
            {ru.handoff.nextStep}
            <input
              className="input"
              value={nextStep}
              placeholder={ru.handoff.nextStepEmpty}
              onChange={(e) => setNextStep(e.target.value)}
            />
          </label>
          {facts
            .filter(([, items]) => items.length > 0)
            .map(([title, items]) => (
              <details key={title}>
                <summary>
                  {title} ({items.length})
                </summary>
                <ul>
                  {items.map((item, i) => (
                    <li key={i}>{item}</li>
                  ))}
                </ul>
              </details>
            ))}
          <div className="handoff-lost">
            <strong>{ru.handoff.lost}</strong> {card.not_transferred.join("; ")}
          </div>
          <span className="turn-time">{ru.handoff.size(card.tokens)}</span>
        </div>
      )}
      {error && (
        <div className="composer-error" role="alert">
          {error}
        </div>
      )}
      <div className="perm-actions">
        <button
          type="button"
          className="btn btn-primary"
          disabled={!card || busy}
          onClick={() =>
            card && onConfirm({ ...card, goal, instructions: lines(instructions), next_step: nextStep.trim() })
          }
        >
          {ru.limits.continueWith(toTitle)}
        </button>
        <button type="button" className="btn" disabled={busy} onClick={onCancel}>
          {ru.cancel}
        </button>
      </div>
    </dialog>
  );
}
