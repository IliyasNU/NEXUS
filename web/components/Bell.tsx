"use client";

import { Bell as On, BellOff as Off } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { label } from "@/lib/text";
import type { Approval } from "@/lib/types";
import { t } from "@/strings/ru";
import { objectiveUrl } from "./blocks";
import { Dialog, ErrorNote } from "./ui";

const KEY = "notify";

/** NEXUS Desktop shows what it gets as a Windows notification, also while its window is only in the tray. */
const desktop = () =>
  (window as Window & { chrome?: { webview?: { postMessage: (message: unknown) => void } } }).chrome?.webview;
const permitted = () => globalThis.Notification?.permission === "granted";

/** Has the browser tell the user when something new waits for a decision while they look at something else. */
export function Bell({ approvals }: { approvals?: Approval[] }) {
  const router = useRouter();
  const [on, setOn] = useState(() => localStorage.getItem(KEY) === "on" && (permitted() || !!desktop()));
  const [refused, setRefused] = useState(false);
  const known = useRef<Set<string>>(undefined);

  useEffect(() => {
    if (!approvals) return;
    const before = known.current;
    known.current = new Set(approvals.map((a) => a.id));
    if (!before || !on || document.hasFocus()) return;
    for (const a of approvals.filter((a) => !before.has(a.id))) {
      const body = [a.objective_title, a.task_key].filter(Boolean).join(", ");
      const title = label("approval", a.kind);
      const target = a.objective_id ? objectiveUrl(a.objective_id, a.task_id) : "/approvals/";
      desktop()?.postMessage({ type: "notify", title, body, url: new URL(target, location.origin).href });
      if (!permitted()) continue;
      const note = new Notification(title, { body, tag: a.id, icon: "/icon.svg" });
      note.onclick = () => {
        note.close();
        window.focus();
        router.push(target);
      };
    }
  }, [approvals, on, router]);

  if (!("Notification" in globalThis) && !desktop()) return null; // not on this address, or not in this browser
  const Icon = on ? On : Off;
  const change = async () => {
    // The desktop needs no permission of the browser part, and there is nobody to ask for it.
    const wanted = !on && (!!desktop() || (await Notification.requestPermission()) === "granted");
    setRefused(!on && !wanted);
    setOn(wanted);
    if (wanted) localStorage.setItem(KEY, "on");
    else localStorage.removeItem(KEY);
  };
  return (
    <>
      <button
        type="button"
        className="btn quiet icon"
        style={{ marginLeft: "auto" }}
        aria-pressed={on}
        aria-label={t.shell.notify}
        title={on ? t.shell.notifyOn : t.shell.notifyOff}
        onClick={change}
      >
        <Icon size={16} />
      </button>
      {refused && (
        <Dialog title={t.shell.notify} onClose={() => setRefused(false)}>
          <ErrorNote>{t.shell.notifyRefused}</ErrorNote>
        </Dialog>
      )}
    </>
  );
}
