"use client";

import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { follow, refresh } from "./api";

export type Connection = "connecting" | "online" | "offline";
type Activity = Record<string, number>;

const ConnectionContext = createContext<Connection>("connecting");
export const useConnection = () => useContext(ConnectionContext);

const listeners = new Set<(activity: Activity) => void>();

/** Calls back when agents have produced new output. */
export function onActivity(listener: (activity: Activity) => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

function throttle(work: () => void, wait: number) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return {
    call: () => {
      timer ??= setTimeout(() => {
        timer = undefined;
        work();
      }, wait);
    },
    stop: () => clearTimeout(timer),
  };
}

/** Hidden tabs only count what waits for the user, because the title shows it. */
const HIDDEN_INTERVAL = 30_000;

/** Follows the server's event stream and refreshes what is on screen. */
export function Live({ children }: { children: ReactNode }) {
  const [connection, setConnection] = useState<Connection>("connecting");

  useEffect(() => {
    const everything = throttle(refresh, 250);
    const overview = throttle(() => refresh((path) => path === "/api/state"), 1000);
    let abort = new AbortController();
    let counting: ReturnType<typeof setInterval> | undefined;

    const receive = (event: string, data: string) => {
      if (event === "hello") {
        setConnection("online");
        everything.call(); // whatever happened while nobody was listening
        return;
      }
      const { events, activity } = JSON.parse(data) as { events: unknown[]; activity: Activity };
      if (events.length) everything.call();
      if (Object.keys(activity).length) {
        overview.call();
        for (const listener of listeners) listener(activity);
      }
    };
    const connect = async ({ signal }: AbortController) => {
      while (!signal.aborted) {
        await follow("/api/stream", signal, receive).catch(() => undefined);
        if (signal.aborted) return;
        setConnection("offline");
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    };
    // A browser allows six connections per server, and every open tab would hold one.
    const visibility = () => {
      abort.abort();
      abort = new AbortController();
      clearInterval(counting);
      if (document.hidden) counting = setInterval(overview.call, HIDDEN_INTERVAL);
      else void connect(abort);
    };
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      clearInterval(counting);
      abort.abort();
      everything.stop();
      overview.stop();
    };
  }, []);

  return <ConnectionContext value={connection}>{children}</ConnectionContext>;
}
