"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useOverview } from "@/components/Shell";
import { ErrorNote, Field, Pending } from "@/components/ui";
import { send, useAction, useApi } from "@/lib/api";
import { t } from "@/strings/ru";
import css from "../pages.module.css";

const orbit = "http://localhost:8000";
const words = t.orbit;

export default function Integrations() {
  const { data: state } = useOverview();
  const access = useApi<{ project_id: string | null }>("/api/orbit");
  const { run, busy, error } = useAction();
  const [selected, setSelected] = useState("");
  const [note, setNote] = useState("");
  const [waiting, setWaiting] = useState(false);
  const cancel = useRef<() => void>(() => {});
  useEffect(() => () => cancel.current(), []);
  if (!state || !access.data) return <Pending error={access.error} />;
  const current = state.projects.find((p) => p.id === access.data?.project_id);
  const target = state.projects.find((p) => p.id === selected) ?? current ?? state.projects[0];

  function connect() {
    if (!target) return;
    const host = (window as Window & { chrome?: { webview?: { postMessage: (value: string) => void } } }).chrome?.webview;
    if (host) {
      host.postMessage("orbit-integrations");
      setNote(words.browser);
      return;
    }
    const child = window.open(orbit + "/?nexus=connect", "_blank");
    if (!child) return setNote(words.blocked);
    setWaiting(true);
    setNote(words.wait);
    let issued = false;
    const finish = (message: string) => {
      cancel.current();
      setWaiting(false);
      setNote(message);
    };
    const listener = (event: MessageEvent) => {
      if (event.origin !== orbit || event.source !== child) return;
      if (event.data?.type === "orbit:linked" && issued) finish(words.linked);
      if (event.data?.type !== "orbit:ready" || issued) return;
      issued = true;
      void run(async () => {
        const { key } = await send<{ key: string }>("/api/orbit/" + target.id);
        child.postMessage({ type: "nexus:grant", key }, orbit);
      }).then((ok) => { if (!ok) finish(""); });
    };
    window.addEventListener("message", listener);
    const timer = window.setInterval(() => {
      if (child.closed) finish(words.retry);
    }, 1000);
    const timeout = window.setTimeout(() => finish(words.retry), 120000);
    cancel.current = () => {
      window.removeEventListener("message", listener);
      clearInterval(timer);
      clearTimeout(timeout);
    };
  }

  return (
    <div className="page">
      <header><h1>{words.title}</h1></header>
      <section className={css.form}>
        <h2>ORBIT</h2>
        <p>{words.description}</p>
        <p className="hint">{words.scope}</p>
        {current && <p>{words.active} <strong>{current.name}</strong></p>}
        {target ? <>
          <Field name={words.project}>
            <select className="input" disabled={waiting || busy} value={target.id} onChange={(e) => setSelected(e.target.value)}>
              {state.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </Field>
          {current && <p className="hint">{words.rotate}</p>}
          <div className="row wrap">
            <button className="btn primary" onClick={connect} disabled={busy || waiting}>
              {current ? words.reconnect : words.connect}
            </button>
            {waiting && !busy && <button className="btn" onClick={() => {
              cancel.current(); setWaiting(false); setNote("");
            }}>{words.cancel}</button>}
            {current && <button className="btn danger" disabled={busy || waiting} onClick={() => void run(async () => {
              await send("/api/orbit", {}, "DELETE");
              setNote(words.off);
            })}>{words.disconnect}</button>}
          </div>
        </> : <Link href="/projects/?add=1">{t.projects.add}</Link>}
        <p role="status">{note}</p>
        <ErrorNote>{error}</ErrorNote>
      </section>
    </div>
  );
}
