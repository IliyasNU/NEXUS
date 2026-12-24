"use client";

import {
  Check,
  CircleDashed,
  Clock3,
  Eye,
  GitMerge,
  type LucideIcon,
  Minus,
  OctagonAlert,
  Pause,
  PencilLine,
  Stamp,
  TriangleAlert,
  X,
} from "lucide-react";
import {
  type ComponentProps,
  cloneElement,
  type ReactElement,
  type ReactNode,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useAction } from "@/lib/api";
import { between, fullTime, when } from "@/lib/format";
import { label, tone } from "@/lib/text";
import { t } from "@/strings/ru";
import css from "./ui.module.css";

const ICONS: Record<string, LucideIcon> = {
  draft: PencilLine,
  pending: CircleDashed,
  created: CircleDashed,
  ready: Clock3,
  reviewing: Eye,
  integrating: GitMerge,
  paused: Pause,
  cancelled: Minus,
  plan_review: Stamp,
  acceptance: Stamp,
  waiting: Clock3,
  unverified: CircleDashed,
  unknown: CircleDashed,
};
const WORKING = new Set(["running", "verifying", "planning", "active"]);

/** A state as icon and word. The colour only repeats what both say. */
export function StateIcon({ code, size = 14 }: { code: string; size?: number }) {
  const kind = tone(code);
  if (WORKING.has(code)) return <span className={`${css[kind]} ${css.pulse}`} aria-hidden />;
  const fallback = { good: Check, critical: OctagonAlert, warn: TriangleAlert, active: CircleDashed };
  const Icon = ICONS[code] ?? fallback[kind as keyof typeof fallback] ?? Minus;
  return (
    <span className={css[kind]} aria-hidden>
      <Icon size={size} strokeWidth={2.25} />
    </span>
  );
}

const OVER = ["done", "accepted", "cancelled"];

export function StateBadge(props: { section: Parameters<typeof label>[0]; code: string; held?: boolean }) {
  const held = props.held && !OVER.includes(props.code); // what was cancelled during a pause is no longer paused
  const code = held ? "paused" : props.code;
  return (
    <span className={css.state} data-state={code}>
      <StateIcon code={code} />
      {held ? label("task_state", "paused") : label(props.section, code)}
    </span>
  );
}

export function Section(props: { title: ReactNode; help?: string; actions?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <section className={css.section} aria-labelledby={id}>
      <header>
        <h2 id={id}>{props.title}</h2>
        {props.actions}
        {props.help && <p className="hint">{props.help}</p>}
      </header>
      {props.children}
    </section>
  );
}

export const Empty = ({ children }: { children: ReactNode }) => <p className={css.empty}>{children}</p>;

export function ErrorNote({ children }: { children?: ReactNode }) {
  return children ? (
    <p className={css.error} role="alert">
      <OctagonAlert size={16} aria-hidden />
      <span>{children}</span>
    </p>
  ) : null;
}

/** What to show while an answer is missing. Returns nothing once there is data. */
export function Pending({ error, missing }: { error?: { status?: number; message: string }; missing?: string }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 400);
    return () => clearTimeout(timer);
  }, []);
  if (error) return <ErrorNote>{error.status === 404 && missing ? missing : error.message}</ErrorNote>;
  return slow ? <Empty>{t.common.loading}</Empty> : null;
}

export function Time({ value, exact }: { value: string | null | undefined; exact?: boolean }) {
  return value ? (
    <time dateTime={value} title={fullTime(value)} className="num">
      {when(value, exact)}
    </time>
  ) : null;
}

/** How long something took, or has been taking until now. */
export function Elapsed({ from, to }: { from: string | null; to: string | null }) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (to || !from) return;
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [from, to]);
  return <span className="num">{between(from, to)}</span>;
}

export function Dialog(props: { title: ReactNode; onClose: () => void; wide?: boolean; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const pressedOutside = useRef(false);
  const id = useId();
  // Closed while it is still in the page, a dialog gives the focus back to the button that opened it.
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={`${css.dialog} ${props.wide ? css.wide : ""}`}
      aria-labelledby={id}
      onCancel={(event) => {
        event.preventDefault();
        props.onClose();
      }}
      onPointerDown={(event) => {
        pressedOutside.current = event.target === ref.current;
      }}
      onClick={(event) => {
        // Selecting text can end outside as well. And a form would lose what was typed.
        const outside = pressedOutside.current && event.target === ref.current;
        if (outside && !ref.current?.querySelector("form")) props.onClose();
      }}
    >
      <header>
        <h2 id={id}>{props.title}</h2>
        <button type="button" className="btn quiet icon" onClick={props.onClose} aria-label={t.common.close}>
          <X size={16} />
        </button>
      </header>
      <div className={css.dialogBody}>{props.children}</div>
    </dialog>
  );
}

/** A button that runs a command. With `confirm`, it asks first. A refusal appears next to it. */
export function ActionButton({
  action,
  confirm,
  onDone,
  className = "btn",
  children,
  ...rest
}: {
  action: () => Promise<unknown>;
  confirm?: { title: string; text: string; danger?: boolean };
  onDone?: () => void;
} & ComponentProps<"button">) {
  const { run, busy, error, clear } = useAction();
  const [asking, setAsking] = useState(false);
  const go = async () => {
    if (await run(action)) {
      setAsking(false);
      onDone?.();
    }
  };
  const stop = () => {
    setAsking(false);
    clear(); // it was read in the question already
  };
  return (
    <>
      <button
        type="button"
        className={className}
        disabled={busy && !asking}
        {...rest}
        onClick={() => (confirm ? setAsking(true) : go())}
      >
        {children}
      </button>
      {error && !asking && (
        <Dialog title={children} onClose={clear}>
          <ErrorNote>{error}</ErrorNote>
        </Dialog>
      )}
      {asking && confirm && (
        <Dialog title={confirm.title} onClose={stop}>
          <p>{confirm.text}</p>
          <ErrorNote>{error}</ErrorNote>
          <div className="row">
            <button type="button" className={`btn ${confirm.danger ? "danger" : "primary"}`} disabled={busy} onClick={go}>
              {children}
            </button>
            <button type="button" className="btn quiet" onClick={stop}>
              {t.common.close}
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

/** A setting that is saved with the click. It changes at once, and back if the server refuses. */
export function Toggle(props: { checked: boolean; save: (value: boolean) => Promise<unknown>; children: ReactNode }) {
  const { run, busy, error, clear } = useAction();
  const [wanted, setWanted] = useState<boolean>();
  useEffect(() => setWanted(undefined), [props.checked]);
  return (
    <>
      <label className="check">
        <input
          type="checkbox"
          disabled={busy}
          checked={wanted ?? props.checked}
          onChange={async (event) => {
            const value = event.target.checked;
            setWanted(value);
            if (!(await run(() => props.save(value)))) setWanted(undefined);
          }}
        />
        {props.children}
      </label>
      {error && (
        <Dialog title={props.children} onClose={clear}>
          <ErrorNote>{error}</ErrorNote>
        </Dialog>
      )}
    </>
  );
}

export function Field(props: { name: string; hint?: string; children: ReactElement<{ "aria-describedby"?: string }> }) {
  const id = useId();
  return (
    <div className="field">
      <label className="field">
        <span className="name">{props.name}</span>
        {props.hint ? cloneElement(props.children, { "aria-describedby": id }) : props.children}
      </label>
      {props.hint && (
        <span className="hint" id={id}>
          {props.hint}
        </span>
      )}
    </div>
  );
}

export function Switch<T extends string>(props: {
  label: string;
  value: T;
  options: Record<T, string>;
  onChange: (value: T) => void;
}) {
  return (
    <span className="switch" role="group" aria-label={props.label}>
      {(Object.entries(props.options) as [T, string][]).map(([value, name]) => (
        <button key={value} type="button" aria-pressed={value === props.value} onClick={() => props.onChange(value)}>
          {name}
        </button>
      ))}
    </span>
  );
}

/** One mark per criterion, so that progress shows without reading. */
export function Pips({ statuses }: { statuses: string[] }) {
  const done = statuses.filter((s) => s === "passed").length;
  return (
    <span className="row" style={{ gap: 6 }}>
      <span className={css.pips} aria-hidden>
        {statuses.map((status, i) => (
          <i key={i} className={css[status]} />
        ))}
      </span>
      <span className="num">{t.common.of(done, statuses.length)}</span>
    </span>
  );
}

/** Used share of a limit. The colour turns when NEXUS stops starting work, and again when nothing is left. */
export function Meter({ used, limit, name }: { used: number; limit: number; name: string }) {
  const level = used >= 1 ? css.full : used >= limit ? css.high : "";
  return (
    <div
      className={`${css.meter} ${level}`}
      role="meter"
      aria-label={name}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(used * 100)}
    >
      <i style={{ width: `${Math.min(100, Math.max(used > 0 ? 1 : 0, used * 100))}%` }} />
    </div>
  );
}

export function CopyButton({ text, children, small }: { text: string; children?: ReactNode; small?: boolean }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className={`btn ${small ? "small quiet" : ""}`}
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? t.common.copied : (children ?? t.common.copy)}
    </button>
  );
}
